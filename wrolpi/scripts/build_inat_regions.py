#!/usr/bin/env python3
"""Build the iNaturalist species packs: one `inat-<region>-<version>.species.db` for each map region, and a signed
manifest, for the CDN.

Usage:
    python wrolpi/scripts/build_inat_regions.py <work_dir> <output_dir> [--regions us-west,us-central]
                                                [--dwca FILE] [--taxa FILE] [--taxonomy FILE] [--cdn-base URL]
                                                [--version YYYYMMDD] [--reuse-split] [--no-sign]
    python wrolpi/scripts/build_inat_regions.py --sign <output_dir>

Run by the maintainers, monthly, on a machine with the Internet and ~200 GB free.  WROLPi devices never contact
iNaturalist or Wikidata; they download these packs.

Sources:
  - iNaturalist Research-grade Observations, the Darwin Core Archive iNaturalist publishes weekly for GBIF (~30 GB zip,
    `observations.csv` inside is ~120 GB).  Only observations under CC0, CC BY or CC BY-NC; the packs are therefore
    CC BY-NC 4.0.  https://doi.org/10.15468/ab3s5x
  - iNaturalist's taxa table (Open Data on AWS, ~40 MB), for rolling subspecies up to their species and for groups.
  - iNaturalist's taxonomy Darwin Core Archive (~80 MB): each species' English common name, the one iNaturalist
    shows.  Taxonomic information carries no license.
  - Wikidata (P3151, the iNaturalist taxon id): each species' English Wikipedia article, and a common name for species
    iNaturalist has none for.  Answers are cached in <work_dir>, so a monthly build only asks about new species.

Steps:
  1. Download the sources into <work_dir> (skipped when the file there is already the published size).
  2. One streamed pass over the observations (or, with --reuse-split, the work files of the last build): keep those
     with coordinates, roll each up to its species, and append it to the work file of every region whose bbox
     contains it (map regions overlap, some widely), and once to the planet's.
  3. Ask Wikidata about every species found.
  4. For each region: count, grid and compress (see modules/map/species.py) into its species.db.
     The planet (`inat-planet-<version>.species.db`) is built like a region, from each observation once; its work
     is split into PLANET_BUCKETS files by species, built one at a time, so it fits in memory.
  5. sha256 + signed meta4 of each pack, and the signed manifest.json.  Upload <output_dir> to the CDN base.
     With --no-sign, the manifest has the hashes but nothing is signed: `--sign <output_dir>` signs them later, on the
     machine with the key, from manifest.json alone (release/inat-build.sh and release/inat-publish.sh do this monthly).
"""
import argparse
import collections
import csv
import datetime
import gzip
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import zipfile
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple, Union

import requests

# Add project root to path so we can import the map module.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from modules.map.catalog import MAP_REGIONS
from modules.map.species import (GROUPS, HIGH_GRID, LOOKUP_GRID, LOW_GRID, PLANET, SCHEMA, SPECIES_DB_SUFFIX, cell_id,
                                 encode_cells, encode_months, month_bit, pack_name, parse_pack_name)
from wrolpi.scripts.build_map_regions import format_size, generate_meta4, sha256_file, sign_hash, sign_manifest, \
    write_meta4

DWCA_URL = 'https://static.inaturalist.org/observations/gbif-observations-dwca.zip'
TAXA_URL = 'https://inaturalist-open-data.s3.amazonaws.com/taxa.csv.gz'
TAXONOMY_URL = 'https://www.inaturalist.org/taxa/inaturalist-taxonomy.dwca.zip'
DEFAULT_CDN_BASE = 'https://wrolpi.nyc3.cdn.digitaloceanspaces.com/maps/inat'
SPARQL_URL = 'https://query.wikidata.org/sparql'
USER_AGENT = 'WROLPi'
SPARQL_BATCH_SIZE = 300
SPARQL_DELAY = 1  # seconds between batches.

LICENSE = 'CC BY-NC 4.0'
ATTRIBUTION = ('Observations: iNaturalist contributors, iNaturalist Research-grade Observations '
               '(https://doi.org/10.15468/ab3s5x). Common names: iNaturalist. Articles: Wikidata.')

# An observation is precise when iNaturalist withheld nothing and its uncertainty is at most this.  Only precise
# observations make the high grid dots and the species' bbox; the low grid and the counts use every observation.
PRECISE_METERS = 5000

# Keys of the in-memory sets: species * KEY_SPAN + cell.  The high grid has 9,000 x 18,000 cells.
KEY_SPAN = 1 << 28

# The planet is every observation once.  Its work is split into this many files by species, and built a file at a time,
# so its sets fit in memory (all at once they would be ~25 GB).
PLANET_BUCKETS = 8
PLANET_BBOX = (-180.0, -90.0, 180.0, 90.0)


# --- sources ----------------------------------------------------------------------------------------------------------


def download(url: str, destination: Path):
    """Download a file, unless `destination` already is the size the server reports."""
    response = requests.head(url, allow_redirects=True, headers={'User-Agent': USER_AGENT}, timeout=60)
    response.raise_for_status()
    size = int(response.headers.get('Content-Length') or 0)
    if destination.is_file() and size and destination.stat().st_size == size:
        print(f'Already downloaded: {destination.name} ({format_size(size)})')
        return
    print(f'Downloading {url} ({format_size(size)})...', flush=True)
    partial = destination.with_name(f'{destination.name}.partial')
    subprocess.run(['aria2c', '-q', '-x4', '-s4', '-U', USER_AGENT, '--file-allocation=none', '--allow-overwrite=true',
                    '-d', str(destination.parent), '-o', partial.name, url], check=True)
    partial.rename(destination)


def dwca_version(dwca_path: Path) -> str:
    """YYYYMMDD of the archive's publication date (eml.xml `pubDate`)."""
    with zipfile.ZipFile(dwca_path) as zf:
        eml = zf.read('eml.xml').decode()
    match = re.search(r'<pubDate>\s*(\d{4})-(\d{2})-(\d{2})', eml)
    if not match:
        raise ValueError(f'No pubDate in {dwca_path}')
    return ''.join(match.groups())


def load_english_names(taxonomy_path: Path) -> Dict[int, List[str]]:
    """Each taxon's English names from iNaturalist's taxonomy archive, in the order it lists them.

    The archive has no "preferred" column, and its order is not by preference among the names without a place; but
    the first listed is the name iNaturalist shows for the birds and butterflies checked (American Robin, not the later
    alias "Robin Redbreast"; Monarch Butterfly, not "Wanderer"), so it is the common name.  Every name is searchable."""
    names = collections.defaultdict(list)
    with zipfile.ZipFile(taxonomy_path) as zf, zf.open('VernacularNames-english.csv') as fh:
        for row in csv.DictReader(io.TextIOWrapper(fh, encoding='utf-8', newline='')):
            name = row['vernacularName'].strip()
            if not name or not row['id'].isdigit():
                continue
            listed = names[int(row['id'])]
            if name.lower() not in (i.lower() for i in listed):
                listed.append(name)
    return dict(names)


class Taxa:
    """iNaturalist's taxa table: each species of a taxon, and each species' group."""

    def __init__(self, rows: Dict[int, Tuple[str, str, str]]):
        # taxon_id -> (ancestry "1/2/3", rank, name)
        self.rows = rows
        self._species = dict()

    @classmethod
    def load(cls, taxa_path: Path) -> 'Taxa':
        rows = dict()
        with gzip.open(taxa_path, 'rt', newline='') as fh:
            for row in csv.DictReader(fh, delimiter='\t'):
                rows[int(row['taxon_id'])] = (row['ancestry'] or '', row['rank'], row['name'])
        return cls(rows)

    def species_of(self, taxon_id: int) -> Optional[int]:
        """The species of a taxon: itself, the species above a subspecies/variety/..., or None above species."""
        try:
            return self._species[taxon_id]
        except KeyError:
            pass
        species = None
        row = self.rows.get(taxon_id)
        if row:
            if row[1] == 'species':
                species = taxon_id
            else:
                for ancestor in reversed(row[0].split('/') if row[0] else []):
                    ancestor_row = self.rows.get(int(ancestor))
                    if ancestor_row and ancestor_row[1] == 'species':
                        species = int(ancestor)
                        break
        self._species[taxon_id] = species
        return species

    def group_of(self, taxon_id: int) -> int:
        ancestry = set(self.rows[taxon_id][0].split('/'))
        for group_taxon_id, code, _ in GROUPS:
            if str(group_taxon_id) in ancestry:
                return code
        return 0

    def name_of(self, taxon_id: int) -> str:
        return self.rows[taxon_id][2]


# --- regions ----------------------------------------------------------------------------------------------------------


def bbox_regions(regions: List[dict] = None) -> List[Tuple[str, Tuple[float, float, float, float]]]:
    """(region, (min_lon, min_lat, max_lon, max_lat)) of each map region that has a bbox."""
    regions = MAP_REGIONS if regions is None else regions
    return [(r['region'], tuple(float(i) for i in r['bbox'].split(','))) for r in regions if r.get('bbox')]


def regions_containing(lat: float, lon: float, regions) -> Iterator[str]:
    for name, (min_lon, min_lat, max_lon, max_lat) in regions:
        if min_lon <= lon <= max_lon and min_lat <= lat <= max_lat:
            yield name


def observation_month(event_date: str) -> int:
    """The month (1-12) of an observation's `eventDate` (ISO 8601, e.g. 2025-09-04T14:22:00+02:00), else 0."""
    month = event_date[5:7]
    if event_date[4:5] == '-' and month.isdigit() and 1 <= int(month) <= 12:
        return int(month)
    return 0


def read_observations(dwca_path: Path) -> Iterator[Tuple[float, float, int, bool, int]]:
    """(lat, lon, taxon_id, precise, month) of each observation in the archive which has coordinates."""
    csv.field_size_limit(16 * 1024 * 1024)
    with zipfile.ZipFile(dwca_path) as zf, zf.open('observations.csv') as raw:
        reader = csv.reader(io.TextIOWrapper(raw, encoding='utf-8', newline=''))
        index = {name: i for i, name in enumerate(next(reader))}
        i_lat, i_lon = index['decimalLatitude'], index['decimalLongitude']
        i_uncertainty, i_taxon, i_withheld = (index['coordinateUncertaintyInMeters'], index['taxonID'],
                                              index['informationWithheld'])
        i_date = index['eventDate']
        for row in reader:
            if not row[i_lat] or not row[i_lon] or not row[i_taxon]:
                continue
            try:
                lat, lon, taxon_id = float(row[i_lat]), float(row[i_lon]), int(row[i_taxon])
                uncertainty = float(row[i_uncertainty]) if row[i_uncertainty] else 0
            except ValueError:
                continue
            precise = not row[i_withheld] and uncertainty <= PRECISE_METERS
            yield lat, lon, taxon_id, precise, observation_month(row[i_date])


def split_by_region(observations: Iterable[Tuple[float, float, int, bool, int]], taxa: Taxa, regions,
                    work_dir: Path, planet: bool = False) -> Dict[str, List[Path]]:
    """Append each observation, as its species, to the work file of each region containing it, and with `planet` once
    to one of the planet's work files (the species decides which).

    Returns the work files of each region that received any."""
    paths = {name: work_dir / f'{name}.tsv' for name, _ in regions}
    buckets = [work_dir / f'{PLANET}-{i}.tsv' for i in range(PLANET_BUCKETS)] if planet else []
    files = {name: open(path, 'w') for name, path in paths.items()}
    bucket_files = [open(path, 'w') for path in buckets]
    used = set()
    start = time.time()
    total = kept = 0
    try:
        for lat, lon, taxon_id, precise, month in observations:
            total += 1
            if total % 10_000_000 == 0:
                print(f'  {total:,} observations, {kept:,} kept, {time.time() - start:.0f}s', flush=True)
            species = taxa.species_of(taxon_id)
            if species is None:
                continue
            line = f'{lat}\t{lon}\t{species}\t{1 if precise else 0}\t{month}\n'
            in_region = False
            for name in regions_containing(lat, lon, regions):
                in_region = True
                files[name].write(line)
                used.add(name)
            kept += in_region
            if bucket_files:
                bucket_files[species % PLANET_BUCKETS].write(line)
    finally:
        for fh in [*files.values(), *bucket_files]:
            fh.close()
    for name, path in paths.items():
        if name not in used:
            path.unlink()
    print(f'{total:,} observations, {kept:,} of a species in a region, {time.time() - start:.0f}s')
    found = {name: [path] for name, path in paths.items() if name in used}
    if buckets:
        found[PLANET] = buckets
    return found


# --- Wikidata ---------------------------------------------------------------------------------------------------------


def parse_wikidata_bindings(bindings: List[dict]) -> Dict[str, dict]:
    """taxon_id -> {'title': enwiki title, 'common': English common name} from SPARQL results.  The first title and
    common name of a taxon win."""
    found = collections.defaultdict(dict)
    for binding in bindings:
        taxon_id = binding.get('inat', {}).get('value')
        if not taxon_id:
            continue
        entry = found[taxon_id]
        article = binding.get('article', {}).get('value')
        if article and 'title' not in entry and '/wiki/' in article:
            entry['title'] = urllib.parse.unquote(article.rsplit('/wiki/', 1)[1])
        common = binding.get('common', {}).get('value')
        if common and 'common' not in entry:
            entry['common'] = common
    return dict(found)


def query_wikidata(taxon_ids: List[str]) -> List[dict]:
    values = ' '.join(f'"{i}"' for i in taxon_ids)
    sparql = f'''SELECT ?inat ?article ?common WHERE {{
      VALUES ?inat {{ {values} }}
      ?item wdt:P3151 ?inat .
      OPTIONAL {{ ?article schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> . }}
      OPTIONAL {{ ?item wdt:P1843 ?common . FILTER(LANG(?common) = "en") }}
    }}'''
    response = requests.post(SPARQL_URL, data={'query': sparql, 'format': 'json'},
                             headers={'User-Agent': USER_AGENT, 'Accept': 'application/sparql-results+json'},
                             timeout=120)
    response.raise_for_status()
    return response.json().get('results', {}).get('bindings', [])


def _query_batch(taxon_ids: List[str], query: Callable, delay: float,
                 min_batch: int = 10) -> Tuple[List[dict], List[str]]:
    """Query a batch, splitting it in half when it fails.  Returns the bindings, and the taxa that were answered (a
    taxon in a batch that failed even at the smallest size was not)."""
    try:
        return query(taxon_ids), list(taxon_ids)
    except Exception as e:
        if len(taxon_ids) <= min_batch:
            print(f'  WARNING: Wikidata batch of {len(taxon_ids)} failed, skipping: {e}', flush=True)
            return [], []
        middle = len(taxon_ids) // 2
        time.sleep(delay)
        left, left_answered = _query_batch(taxon_ids[:middle], query, delay, min_batch)
        time.sleep(delay)
        right, right_answered = _query_batch(taxon_ids[middle:], query, delay, min_batch)
        return left + right, left_answered + right_answered


def fetch_wikidata(taxon_ids: Iterable[int], cache_path: Path, query: Callable = None,
                   delay: float = SPARQL_DELAY) -> Dict[str, dict]:
    """taxon_id (str) -> {'title', 'common'} (either may be missing) for every taxon.  Answers are cached in
    `cache_path`, a taxon without any is cached too; a failed batch is not, so the next build asks again."""
    query = query or query_wikidata
    cache = json.loads(cache_path.read_text()) if cache_path.is_file() else dict()
    todo = sorted({str(i) for i in taxon_ids} - set(cache))
    print(f'Wikidata: {len(todo):,} species to look up ({len(cache):,} cached)', flush=True)
    for start in range(0, len(todo), SPARQL_BATCH_SIZE):
        batch = todo[start:start + SPARQL_BATCH_SIZE]
        bindings, answered = _query_batch(batch, query, delay)
        found = parse_wikidata_bindings(bindings)
        for taxon_id in answered:
            cache[taxon_id] = found.get(taxon_id, dict())
        if answered:
            cache_path.write_text(json.dumps(cache))
        if start + SPARQL_BATCH_SIZE < len(todo):
            time.sleep(delay)
    return cache


# --- packs ------------------------------------------------------------------------------------------------------------


def species_in(region_path: Path) -> set:
    with open(region_path) as fh:
        return {int(line.split('\t', 3)[2]) for line in fh}


def build_pack(work_files: Union[Path, List[Path]], region: str, bbox, taxa: Taxa, wikidata: Dict[str, dict],
               version: str, db_path: Path, english_names: Dict[int, List[str]] = None) -> dict:
    """Write a region's species.db from its work files.  Returns its statistics.

    The work files are written into the pack one at a time, and no species may be in two of them (the planet's are
    split by species), so only one file's observations are in memory at once.  A species' common name is the first of
    iNaturalist's (`english_names`), else Wikidata's; its other names are searchable."""
    work_files = [work_files] if isinstance(work_files, Path) else list(work_files)
    if db_path.exists():
        db_path.unlink()
    db = sqlite3.connect(db_path)
    stats = collections.Counter()
    try:
        db.executescript(SCHEMA)
        for path in work_files:
            stats.update(_add_work_file(db, path, taxa, wikidata, english_names or dict()))
        meta = dict(
            version=version,
            region=region,
            bbox=','.join(str(i) for i in bbox),
            source='iNaturalist Research-grade Observations (GBIF DwC-A)',
            license=LICENSE,
            attribution=ATTRIBUTION,
            low_grid=LOW_GRID,
            high_grid=HIGH_GRID,
            lookup_grid=LOOKUP_GRID,
            precise_meters=PRECISE_METERS,
            observations=stats['observations'],
            built=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
        )
        db.executemany('INSERT INTO meta (key, value) VALUES (?, ?)', [(k, str(v)) for k, v in meta.items()])
        db.execute("INSERT INTO species_fts (species_fts) VALUES ('rebuild')")
        db.commit()
        db.execute('VACUUM')
    finally:
        db.close()
    return dict(stats, size=db_path.stat().st_size)


def _add_work_file(db: sqlite3.Connection, path: Path, taxa: Taxa, wikidata: Dict[str, dict],
                   english_names: Dict[int, List[str]]) -> dict:
    """Write the species of one work file, and their lookup cells, into a pack.  Returns their statistics."""
    counts = collections.Counter()
    low, high = set(), set()
    lookup = collections.Counter()
    # Months: of each species (twelve counts), and of each lookup cell of each species (a bit per month).
    months = collections.defaultdict(lambda: [0] * 12)
    lookup_months = collections.Counter()
    bboxes = dict()
    precise_count = 0
    with open(path) as fh:
        for line in fh:
            # Work files written before months were kept have no month.
            lat, lon, species, precise, month = (line.rstrip('\n').split('\t') + ['0'])[:5]
            lat, lon, species, month = float(lat), float(lon), int(species), int(month)
            counts[species] += 1
            key = species * KEY_SPAN
            low.add(key + cell_id(lat, lon, LOW_GRID))
            lookup_key = key + cell_id(lat, lon, LOOKUP_GRID)
            lookup[lookup_key] += 1
            if month:
                months[species][month - 1] += 1
                lookup_months[lookup_key] |= month_bit(month)
            if precise == '1':
                precise_count += 1
                high.add(key + cell_id(lat, lon, HIGH_GRID))
                b = bboxes.get(species)
                bboxes[species] = (lat, lon, lat, lon) if b is None else (
                    min(b[0], lat), min(b[1], lon), max(b[2], lat), max(b[3], lon))

    low_cells, high_cells = collections.defaultdict(list), collections.defaultdict(list)
    for keys, cells in ((low, low_cells), (high, high_cells)):
        for key in keys:
            species, cell = divmod(key, KEY_SPAN)
            cells[species].append(cell)

    rows = []
    for species, count in counts.items():
        wiki = wikidata.get(str(species)) or dict()
        high_blob = encode_cells(high_cells[species]) if species in high_cells else None
        names = list(english_names.get(species) or [])
        if wiki.get('common') and wiki['common'].lower() not in (i.lower() for i in names):
            names.append(wiki['common'])
        rows.append((species, taxa.name_of(species), names[0] if names else None, wiki.get('title'),
                     taxa.group_of(species), count, *(bboxes.get(species) or (None, None, None, None)),
                     encode_cells(low_cells[species]), high_blob,
                     encode_months(months[species]) if species in months else None,
                     '; '.join(names[1:]) or None))
    db.executemany('INSERT INTO species VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
    db.executemany('INSERT INTO cell_species (cell, taxon_id, obs_count, months) VALUES (?, ?, ?, ?)',
                   ((key % KEY_SPAN, key // KEY_SPAN, n, lookup_months.get(key, 0)) for key, n in lookup.items()))
    db.commit()
    return dict(species=len(counts), observations=sum(counts.values()), precise=precise_count,
                low_dots=len(low), high_dots=len(high), lookup_rows=len(lookup))


def write_manifest(output_dir: Path, version: str, cdn_base: str, packs: Dict[str, Path], sign: bool = True) -> Path:
    """manifest.json: each region's pack URL, size and sha256 (from its signed meta4), then its signature.

    Unsigned, the manifest still has each pack's sha256, so `sign_build` can sign it where the key is."""
    regions, sizes, hashes = dict(), dict(), dict()
    for region, path in sorted(packs.items()):
        url = f'{cdn_base}/{version}/{path.name}'
        regions[region] = url
        sizes[region] = path.stat().st_size
        hashes[url] = write_meta4(str(path), url) if sign else sha256_file(str(path))
    manifest = dict(version=version, license=LICENSE, attribution=ATTRIBUTION, regions=regions, sizes=sizes,
                    sha256=hashes)
    manifest_path = output_dir / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, indent=2))
    print(f'Manifest written to: {manifest_path}')
    if sign:
        # gpg asks before replacing a signature, and no one is there to answer: it would wait forever.
        manifest_path.with_name(f'{manifest_path.name}.sig').unlink(missing_ok=True)
        sign_manifest(str(manifest_path))
    return manifest_path


SHA256_PATTERN = re.compile(r'[0-9a-f]{64}')


def sign_build(output_dir: Path, cdn_base: str = DEFAULT_CDN_BASE):
    """Sign an unsigned build (see --no-sign): a signed meta4 for each pack's hash, and the manifest.

    Needs only manifest.json; the packs can stay on the machine that built them, and are uploaded with these files.
    That manifest comes from another machine, so only what a build writes is signed: known regions, each pack at its
    own URL under `cdn_base`, a sha256 and a size.  The manifest is written again from those, and that is signed."""
    manifest_path = output_dir / 'manifest.json'
    received = json.loads(manifest_path.read_text())
    version = received.get('version')
    if not isinstance(version, str) or not re.fullmatch(r'\d{8}', version):
        raise ValueError(f'Not a version: {version!r}')
    known = {name for name, _ in bbox_regions()} | {PLANET}
    regions, sizes, hashes = dict(), dict(), dict()
    received_sizes, received_hashes = received.get('sizes') or dict(), received.get('sha256') or dict()
    for region, url in sorted((received.get('regions') or dict()).items()):
        if region not in known:
            raise ValueError(f'Unknown region: {region!r}')
        if url != f'{cdn_base}/{version}/{pack_name(region, version)}':
            raise ValueError(f'Unexpected URL for {region}: {url!r}')
        sha256, size = received_hashes.get(url), received_sizes.get(region)
        if not isinstance(sha256, str) or not SHA256_PATTERN.fullmatch(sha256):
            raise ValueError(f'No sha256 for {region}: {sha256!r}')
        if type(size) is not int or size <= 0:
            raise ValueError(f'No size for {region}: {size!r}')
        regions[region], sizes[region], hashes[url] = url, size, sha256
    if not regions:
        raise ValueError(f'No packs in {manifest_path}')

    pack_dir = output_dir / version
    pack_dir.mkdir(parents=True, exist_ok=True)
    for region, url in regions.items():
        name = pack_name(region, version)
        print(f'  Signing hash for {name}...')
        meta4 = generate_meta4(name, url, hashes[url], sizes[region], sign_hash(hashes[url]))
        (pack_dir / f'{name}.meta4').write_text(meta4)
    manifest = dict(version=version, license=LICENSE, attribution=ATTRIBUTION, regions=regions, sizes=sizes,
                    sha256=hashes)
    manifest_path.write_text(json.dumps(manifest, indent=2))
    # gpg asks before replacing a signature, and no one is there to answer: it would wait forever.
    manifest_path.with_name(f'{manifest_path.name}.sig').unlink(missing_ok=True)
    sign_manifest(str(manifest_path))


def main():
    parser = argparse.ArgumentParser(description='Build iNaturalist species packs for the map regions.')
    parser.add_argument('work_dir', nargs='?',
                        help='Downloads, work files and the Wikidata cache (kept between builds)')
    parser.add_argument('output_dir', nargs='?', help='The packs and manifest.json, to upload to --cdn-base')
    parser.add_argument('--regions', help=f'Comma separated map regions, and/or {PLANET!r} (default: all of them)')
    parser.add_argument('--dwca', help='Use this DwC-A zip instead of downloading it')
    parser.add_argument('--taxa', help='Use this taxa.csv.gz instead of downloading it')
    parser.add_argument('--taxonomy', help='Use this taxonomy DwC-A zip instead of downloading it')
    parser.add_argument('--cdn-base', default=DEFAULT_CDN_BASE)
    parser.add_argument('--version', help="The packs' version (YYYYMMDD), instead of the observations' publication "
                                          'date; to publish a rebuild of the same observations')
    parser.add_argument('--reuse-split', action='store_true',
                        help="Use the region work files of the last build instead of reading the observations")
    parser.add_argument('--no-sign', action='store_true',
                        help='Write the hashes, but no meta4 files or signatures; sign later with --sign')
    parser.add_argument('--newer-than', metavar='YYYYMMDD',
                        help='Build nothing (and write no manifest) unless the version is newer than this one, '
                             'e.g. the published version')
    parser.add_argument('--sign', metavar='OUTPUT_DIR',
                        help='Only sign the unsigned build in OUTPUT_DIR (its manifest.json); builds nothing')
    args = parser.parse_args()

    if args.sign:
        sign_build(Path(args.sign), args.cdn_base)
        return
    if not (args.work_dir and args.output_dir):
        parser.error('work_dir and output_dir are required, unless --sign')

    work_dir, output_dir = Path(args.work_dir), Path(args.output_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    regions = bbox_regions()
    planet = True
    if args.regions:
        wanted = set(args.regions.split(','))
        unknown = wanted - {name for name, _ in regions} - {PLANET}
        if unknown:
            parser.error(f'Unknown regions: {", ".join(sorted(unknown))}')
        regions = [r for r in regions if r[0] in wanted]
        planet = PLANET in wanted

    dwca_path = Path(args.dwca) if args.dwca else work_dir / 'gbif-observations-dwca.zip'
    taxa_path = Path(args.taxa) if args.taxa else work_dir / 'taxa.csv.gz'
    taxonomy_path = Path(args.taxonomy) if args.taxonomy else work_dir / 'inaturalist-taxonomy.dwca.zip'
    if not args.dwca:
        download(DWCA_URL, dwca_path)
    if not args.taxa:
        download(TAXA_URL, taxa_path)
    if not args.taxonomy:
        download(TAXONOMY_URL, taxonomy_path)
    version = args.version or dwca_version(dwca_path)
    if not re.fullmatch(r'\d{8}', version):
        parser.error(f'The version must be YYYYMMDD, not {version!r}')
    print(f'Version {version}')
    if args.newer_than and version <= args.newer_than:
        print(f'Version {version} is not newer than {args.newer_than}; nothing to build')
        return
    pack_dir = output_dir / version
    pack_dir.mkdir(parents=True, exist_ok=True)

    taxa = Taxa.load(taxa_path)
    region_dir = work_dir / 'regions'
    region_dir.mkdir(exist_ok=True)
    if args.reuse_split:
        region_paths = {name: [region_dir / f'{name}.tsv'] for name, _ in regions
                        if (region_dir / f'{name}.tsv').is_file()}
        buckets = [region_dir / f'{PLANET}-{i}.tsv' for i in range(PLANET_BUCKETS)]
        if planet and all(i.is_file() for i in buckets):
            region_paths[PLANET] = buckets
        if not region_paths:
            parser.error(f'--reuse-split: no region work files in {region_dir}')
        print(f'Reusing the work files of {len(region_paths)} regions')
    else:
        region_paths = split_by_region(read_observations(dwca_path), taxa, regions, region_dir, planet=planet)
    english_names = load_english_names(taxonomy_path)
    print(f'{len(english_names):,} taxa with English names')

    all_species = set()
    for paths in region_paths.values():
        for path in paths:
            all_species |= species_in(path)
    wikidata = fetch_wikidata(all_species, work_dir / 'wikidata.json')

    packs = dict()
    bboxes = {**dict(regions), PLANET: PLANET_BBOX}
    for region, paths in region_paths.items():
        start = time.time()
        db_path = pack_dir / pack_name(region, version)
        stats = build_pack(paths, region, bboxes[region], taxa, wikidata, version, db_path, english_names)
        packs[region] = db_path
        print(f'{region}: {stats["species"]:,} species, {stats["observations"]:,} observations, '
              f'{format_size(stats["size"])}, {time.time() - start:.0f}s', flush=True)

    # Every pack of this version, also those of an earlier run (e.g. the regions, when only the planet was built).
    for path in pack_dir.glob(f'*-{version}{SPECIES_DB_SUFFIX}'):
        if parsed := parse_pack_name(path.name):
            packs.setdefault(parsed[0], path)
    write_manifest(output_dir, version, args.cdn_base, packs, sign=not args.no_sign)
    print(f'\nUpload the contents of {output_dir} to {args.cdn_base}')


if __name__ == '__main__':
    main()
