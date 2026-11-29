#!/usr/bin/env python3
"""Build the iNaturalist species packs: one `inat-<region>-<version>.species.db` for each map region, and a signed
manifest, for the CDN.

Usage:
    python wrolpi/scripts/build_inat_regions.py <work_dir> <output_dir> [--regions us-west,us-central]
                                                [--dwca FILE] [--taxa FILE] [--taxonomy FILE] [--cdn-base URL]
                                                [--version YYYYMMDD] [--reuse-split] [--planet [--merge-only]]
                                                [--no-sign]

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
     contains it (map regions overlap at their edges).
  3. Ask Wikidata about every species found.
  4. For each region: count, grid and compress (see modules/map/species.py) into its species.db.
  5. With --planet, one more pack of every region merged (`inat-planet-<version>.species.db`); --merge-only makes it
     from the region packs already in <output_dir>/<version>.
  6. sha256 + signed meta4 of each pack, and the signed manifest.json.  Upload <output_dir> to the CDN base.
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
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple

import requests

# Add project root to path so we can import the map module.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from modules.map.catalog import MAP_REGIONS
from modules.map.species import (GROUPS, HIGH_GRID, LOOKUP_GRID, LOW_GRID, PLANET, SCHEMA, cell_id, decode_cells,
                                 decode_months, encode_cells, encode_months, month_bit, pack_name)
from wrolpi.scripts.build_map_regions import format_size, sign_manifest, write_meta4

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
                    work_dir: Path) -> Dict[str, Path]:
    """Append each observation, as its species, to the work file of each region containing it.

    Returns the work file of each region that received any."""
    paths = {name: work_dir / f'{name}.tsv' for name, _ in regions}
    files = {name: open(path, 'w') for name, path in paths.items()}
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
            line = None
            for name in regions_containing(lat, lon, regions):
                if line is None:
                    line = f'{lat}\t{lon}\t{species}\t{1 if precise else 0}\t{month}\n'
                    kept += 1
                files[name].write(line)
                used.add(name)
    finally:
        for fh in files.values():
            fh.close()
    for name, path in paths.items():
        if name not in used:
            path.unlink()
    print(f'{total:,} observations, {kept:,} of a species in a region, {time.time() - start:.0f}s')
    return {name: path for name, path in paths.items() if name in used}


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


def build_pack(region_path: Path, region: str, bbox, taxa: Taxa, wikidata: Dict[str, dict], version: str,
               db_path: Path, english_names: Dict[int, List[str]] = None) -> dict:
    """Write a region's species.db from its work file.  Returns its statistics.

    A species' common name is the first of iNaturalist's (`english_names`), else Wikidata's; its other names are
    searchable."""
    english_names = english_names or dict()
    counts = collections.Counter()
    low, high = set(), set()
    lookup = collections.Counter()
    # Months: of each species (twelve counts), and of each lookup cell of each species (a bit per month).
    months = collections.defaultdict(lambda: [0] * 12)
    lookup_months = collections.Counter()
    bboxes = dict()
    precise_count = 0
    with open(region_path) as fh:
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

    if db_path.exists():
        db_path.unlink()
    db = sqlite3.connect(db_path)
    try:
        db.executescript(SCHEMA)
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
            observations=sum(counts.values()),
            built=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
        )
        db.executemany('INSERT INTO meta (key, value) VALUES (?, ?)', [(k, str(v)) for k, v in meta.items()])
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
        db.execute("INSERT INTO species_fts (species_fts) VALUES ('rebuild')")
        db.commit()
        db.execute('VACUUM')
    finally:
        db.close()

    return dict(species=len(counts), observations=sum(counts.values()), precise=precise_count,
                low_dots=len(low), high_dots=len(high), lookup_rows=len(lookup), size=db_path.stat().st_size)


# Species merged into the planet pack at a time; their range cells are held in memory together.
MERGE_BATCH = 20_000


def merge_packs(region_packs: List[Path], db_path: Path, version: str) -> dict:
    """The planet pack: every region's pack merged into one.  Returns its statistics.

    A species' counts and months are summed, its range cells and bbox joined, and its names are the first a pack has.
    Each lookup cell's counts are summed and its months joined.  Map regions share their edges, so an observation
    exactly on one is counted by both regions, and twice here; that is rare enough to leave."""
    if db_path.exists():
        db_path.unlink()
    sources = [sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True) for path in region_packs]
    db = sqlite3.connect(db_path)
    try:
        db.executescript(SCHEMA)
        meta = dict(sources[0].execute('SELECT key, value FROM meta'))
        meta.update(version=version, region=PLANET, bbox='-180.0,-90.0,180.0,90.0',
                    observations=sum(int(dict(i.execute('SELECT key, value FROM meta')).get('observations', 0))
                                     for i in sources),
                    built=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'))
        db.executemany('INSERT INTO meta (key, value) VALUES (?, ?)', [(k, str(v)) for k, v in meta.items()])

        taxa = sorted({taxon for source in sources for taxon, in source.execute('SELECT taxon_id FROM species')})
        columns = ('taxon_id, name, common_name, wiki_title, grp, obs_count, min_lat, min_lon, max_lat, max_lon,'
                   ' range_low, range_high, months, other_names')
        for start in range(0, len(taxa), MERGE_BATCH):
            low, high = taxa[start], taxa[min(start + MERGE_BATCH, len(taxa)) - 1]
            merged = dict()
            for source in sources:
                for row in source.execute(f'SELECT {columns} FROM species WHERE taxon_id BETWEEN ? AND ?',
                                          (low, high)):
                    (taxon, name, common, wiki, grp, count, min_lat, min_lon, max_lat, max_lon, range_low,
                     range_high, months, other) = row
                    if taxon not in merged:
                        merged[taxon] = dict(name=name, common=common, wiki=wiki, grp=grp, count=0, bbox=None,
                                             low=set(), high=set(), months=[0] * 12, other=other)
                    species = merged[taxon]
                    species['common'] = species['common'] or common
                    species['wiki'] = species['wiki'] or wiki
                    species['other'] = species['other'] or other
                    species['count'] += count
                    if min_lat is not None:
                        b = species['bbox']
                        species['bbox'] = (min_lat, min_lon, max_lat, max_lon) if b is None else (
                            min(b[0], min_lat), min(b[1], min_lon), max(b[2], max_lat), max(b[3], max_lon))
                    if range_low:
                        species['low'].update(decode_cells(range_low))
                    if range_high:
                        species['high'].update(decode_cells(range_high))
                    species['months'] = [a + b for a, b in zip(species['months'], decode_months(months))]
            rows = []
            for taxon, i in merged.items():
                bbox = i['bbox'] or (None, None, None, None)
                if bbox[0] is not None and bbox[3] - bbox[1] > 180:
                    # Regions on both sides of the antimeridian: a min/max box would be the long way around.
                    bbox = (None, None, None, None)
                rows.append((taxon, i['name'], i['common'], i['wiki'], i['grp'], i['count'], *bbox,
                             encode_cells(i['low']), encode_cells(i['high']) if i['high'] else None,
                             encode_months(i['months']), i['other']))
            db.executemany('INSERT INTO species VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
            db.commit()

        for path in region_packs:
            db.execute('ATTACH DATABASE ? AS region', (str(path),))
            db.execute('INSERT INTO cell_species (cell, taxon_id, obs_count, months)'
                       ' SELECT cell, taxon_id, obs_count, months FROM region.cell_species WHERE true'
                       ' ON CONFLICT (cell, taxon_id) DO UPDATE SET obs_count = obs_count + excluded.obs_count,'
                       ' months = months | excluded.months')
            db.commit()
            db.execute('DETACH DATABASE region')
        db.execute("INSERT INTO species_fts (species_fts) VALUES ('rebuild')")
        db.commit()
        db.execute('VACUUM')
        species_count = db.execute('SELECT COUNT(*) FROM species').fetchone()[0]
    finally:
        db.close()
        for source in sources:
            source.close()
    return dict(species=species_count, observations=int(meta['observations']), size=db_path.stat().st_size)


def write_manifest(output_dir: Path, version: str, cdn_base: str, packs: Dict[str, Path], sign: bool = True) -> Path:
    """manifest.json: each region's pack URL, size and sha256 (from its signed meta4), then its signature."""
    regions, sizes, hashes = dict(), dict(), dict()
    for region, path in sorted(packs.items()):
        url = f'{cdn_base}/{version}/{path.name}'
        regions[region] = url
        sizes[region] = path.stat().st_size
        hashes[url] = write_meta4(str(path), url) if sign else None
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


def build_planet(packs: Dict[str, Path], pack_dir: Path, version: str):
    """Merge the region packs into the planet pack, and add it to `packs`."""
    start = time.time()
    db_path = pack_dir / pack_name(PLANET, version)
    stats = merge_packs([path for region, path in sorted(packs.items()) if region != PLANET], db_path, version)
    packs[PLANET] = db_path
    print(f'{PLANET}: {stats["species"]:,} species, {stats["observations"]:,} observations, '
          f'{format_size(stats["size"])}, {time.time() - start:.0f}s', flush=True)


def main():
    parser = argparse.ArgumentParser(description='Build iNaturalist species packs for the map regions.')
    parser.add_argument('work_dir', help='Downloads, work files and the Wikidata cache (kept between builds)')
    parser.add_argument('output_dir', help='The packs and manifest.json, to upload to --cdn-base')
    parser.add_argument('--regions', help='Comma separated map regions (default: all)')
    parser.add_argument('--dwca', help='Use this DwC-A zip instead of downloading it')
    parser.add_argument('--taxa', help='Use this taxa.csv.gz instead of downloading it')
    parser.add_argument('--taxonomy', help='Use this taxonomy DwC-A zip instead of downloading it')
    parser.add_argument('--cdn-base', default=DEFAULT_CDN_BASE)
    parser.add_argument('--version', help="The packs' version (YYYYMMDD), instead of the observations' publication "
                                          'date; to publish a rebuild of the same observations')
    parser.add_argument('--reuse-split', action='store_true',
                        help="Use the region work files of the last build instead of reading the observations")
    parser.add_argument('--planet', action='store_true', help='Also build the planet pack: every region merged')
    parser.add_argument('--merge-only', action='store_true',
                        help='With --planet and --version: build only the planet pack, from the region packs already '
                             'in <output_dir>/<version>')
    parser.add_argument('--no-sign', action='store_true', help='Skip the meta4 files and signatures (testing)')
    args = parser.parse_args()

    work_dir, output_dir = Path(args.work_dir), Path(args.output_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    regions = bbox_regions()
    if args.regions:
        wanted = set(args.regions.split(','))
        unknown = wanted - {name for name, _ in regions}
        if unknown:
            parser.error(f'Unknown regions: {", ".join(sorted(unknown))}')
        regions = [r for r in regions if r[0] in wanted]

    if args.merge_only:
        if not (args.planet and args.version):
            parser.error('--merge-only needs --planet and --version')
        pack_dir = output_dir / args.version
        packs = {name: pack_dir / pack_name(name, args.version) for name, _ in regions
                 if (pack_dir / pack_name(name, args.version)).is_file()}
        if not packs:
            parser.error(f'--merge-only: no region packs in {pack_dir}')
        build_planet(packs, pack_dir, args.version)
        write_manifest(output_dir, args.version, args.cdn_base, packs, sign=not args.no_sign)
        print(f'\nUpload the contents of {output_dir} to {args.cdn_base}')
        return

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
    pack_dir = output_dir / version
    pack_dir.mkdir(parents=True, exist_ok=True)

    taxa = Taxa.load(taxa_path)
    region_dir = work_dir / 'regions'
    region_dir.mkdir(exist_ok=True)
    if args.reuse_split:
        region_paths = {name: region_dir / f'{name}.tsv' for name, _ in regions
                        if (region_dir / f'{name}.tsv').is_file()}
        if not region_paths:
            parser.error(f'--reuse-split: no region work files in {region_dir}')
        print(f'Reusing the work files of {len(region_paths)} regions')
    else:
        region_paths = split_by_region(read_observations(dwca_path), taxa, regions, region_dir)
    english_names = load_english_names(taxonomy_path)
    print(f'{len(english_names):,} taxa with English names')

    all_species = set()
    for path in region_paths.values():
        all_species |= species_in(path)
    wikidata = fetch_wikidata(all_species, work_dir / 'wikidata.json')

    packs = dict()
    bboxes = dict(regions)
    for region, path in region_paths.items():
        start = time.time()
        db_path = pack_dir / pack_name(region, version)
        stats = build_pack(path, region, bboxes[region], taxa, wikidata, version, db_path, english_names)
        packs[region] = db_path
        print(f'{region}: {stats["species"]:,} species, {stats["observations"]:,} observations, '
              f'{format_size(stats["size"])}, {time.time() - start:.0f}s', flush=True)

    if args.planet:
        build_planet(packs, pack_dir, version)
    write_manifest(output_dir, version, args.cdn_base, packs, sign=not args.no_sign)
    print(f'\nUpload the contents of {output_dir} to {args.cdn_base}')


if __name__ == '__main__':
    main()
