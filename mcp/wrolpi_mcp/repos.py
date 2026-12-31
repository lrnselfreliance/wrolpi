"""Tools for the WROLPi's git Repos (offline copies of source code), made for small models: four tools, a repo named
by its name (not an ID), short results, and a hint at the end of each saying what to do next."""
from typing import Optional
from urllib.parse import urlparse

import httpx

from wrolpi_mcp import render
from wrolpi_mcp.client import api_get, api_get_text, api_post

# Lines of a file per read_repo_file page; small models have small contexts.
LINES_PER_PAGE = 150
# Lines of a directory's README shown by browse_repo.
README_LINES = 40
# Entries of one directory shown by browse_repo.
MAX_ENTRIES = 100
MAX_REPOS = 50
MAX_MATCHES = 50
# read_repo_file refuses larger files.
MAX_FILE_SIZE = 10 * 1024 * 1024
# The repo names listed when a name matches none.
MAX_NAMES_IN_HINT = 30


class RepoError(Exception):
    """A problem a model can fix by calling a tool differently; its message says how."""


def owner_name(repo: dict) -> Optional[str]:
    """"owner/name" from a repo's URL (e.g. https://github.com/owner/name.git)."""
    path = urlparse(repo.get('url') or '').path.strip('/')
    if path.endswith('.git'):
        path = path[:-4]
    return path or None


def repo_link(repo: dict) -> str:
    return render.absolute_link(f'/repos/{repo["id"]}')


def file_link(repo: dict, path: str) -> str:
    return render.absolute_link(render.media_url(f'{repo["directory"]}/{path}'))


async def all_repos() -> list:
    return (await api_get('/api/repos/')).get('repos') or []


async def find_repo(repo) -> dict:
    """The repo a model named: its ID, its name (any case), or "owner/name" from its URL."""
    wanted = str(repo).strip()
    if not wanted:
        raise RepoError('Name a repo. Use list_repos to see them.')
    repos = await all_repos()
    if wanted.isdigit():
        found = [i for i in repos if i['id'] == int(wanted)]
    else:
        lower = wanted.lower().removesuffix('.git')
        found = [i for i in repos if (i.get('name') or '').lower() == lower] \
            or [i for i in repos if (owner_name(i) or '').lower() == lower] \
            or [i for i in repos if (owner_name(i) or '').lower().split('/')[-1] == lower]
    if len(found) == 1:
        return found[0]
    if found:
        choices = ', '.join(f'{i["name"]} ({owner_name(i)})' for i in found)
        raise RepoError(f'"{wanted}" matches several repos: {choices}. Use the owner/name form.')
    names = ', '.join(sorted(i['name'] for i in repos if i.get('name'))[:MAX_NAMES_IN_HINT])
    raise RepoError(f'No repo named "{wanted}". Repos: {names or "none"}. Use list_repos to search them.')


def clean_path(path: str) -> str:
    """A path inside a repo, relative to its root.  Never leaves the repo."""
    path = (path or '').strip().strip('/')
    if any(part == '..' for part in path.split('/')):
        raise RepoError('A path cannot contain "..". Paths are relative to the repo\'s top directory.')
    return path


async def list_repos(query: str = '') -> str:
    """List the git repos (source code) on this WROLPi.  Use the repo's name with the other repo tools.

    Args:
        query: Words to find in a repo's name or README.  Empty lists every repo.
    """
    query = (query or '').strip()
    if query:
        data = await api_post('/api/repos/search', json=dict(search_str=query, limit=MAX_REPOS))
        repos, total = data.get('repos') or [], (data.get('totals') or {}).get('repos')
    else:
        repos = await all_repos()
        total = len(repos)
        repos = repos[:MAX_REPOS]
    if not repos:
        return f'No repos match "{query}". Call list_repos with no query to see every repo.' if query \
            else 'This WROLPi has no repos.'

    lines = []
    for repo in repos:
        parts = [f'- {repo["name"]}']
        if source := owner_name(repo):
            parts.append(f'({source})')
        if description := render.truncate(repo.get('description'), 150):
            parts.append(f'- {description}')
        if updated := render.format_date(repo.get('head_date')):
            parts.append(f'- last commit {updated}')
        parts.append(f'- LINK: {repo_link(repo)}')
        lines.append(' '.join(parts))
    more = f'\n({total - len(repos)} more not shown: add a query.)' if total and total > len(repos) else ''
    return '\n'.join(lines) + more + '\n\nNext: browse_repo(repo="<name>") to see a repo\'s files, or ' \
                                     'search_repo(query="<words>") to find text in every repo.'


async def browse_repo(repo: str, path: str = '') -> str:
    """List the folders and files in one folder of a git repo, and show the start of its README.

    Args:
        repo: The repo's name (from list_repos).
        path: A folder inside the repo, like "src/utils".  Empty for the top folder.
    """
    try:
        found = await find_repo(repo)
        path = clean_path(path)
    except RepoError as e:
        return str(e)
    try:
        tree = await api_get(f'/api/repos/{found["id"]}/tree', params=dict(path=path))
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (400, 404):
            return (f'No folder "{path}" in {found["name"]}, or the repo is not downloaded yet. '
                    f'Use browse_repo(repo="{found["name"]}") for its top folder.')
        raise

    entries = tree.get('entries') or []
    lines = [f'{found["name"]}/{path}'.rstrip('/') + f'  ({len(entries)} entries)  LINK: {repo_link(found)}']
    for entry in entries[:MAX_ENTRIES]:
        if entry.get('is_dir'):
            lines.append(f'  {entry["name"]}/')
        else:
            lines.append(f'  {entry["name"]}  ({render.format_size(entry.get("size"))})')
    if len(entries) > MAX_ENTRIES:
        lines.append(f'  ... {len(entries) - MAX_ENTRIES} more not shown')

    if readme := tree.get('readme_path'):
        text = await api_get_text(render.media_url(f'{found["directory"]}/{readme}'))
        readme_lines = (text or '').splitlines()
        lines.append(f'\nStart of {readme}:')
        lines.extend(readme_lines[:README_LINES])
        if len(readme_lines) > README_LINES:
            lines.append(f'(read_repo_file(repo="{found["name"]}", path="{readme}") for the rest)')

    # The file to suggest reading next: the README, else the first file that is not hidden (e.g. not .gitignore).
    files = [e['path'] for e in entries if not e.get('is_dir')]
    example = tree.get('readme_path') or next((i for i in files if not i.rsplit('/', 1)[-1].startswith('.')),
                                              files[0] if files else 'path/to/file')
    lines.append(f'\nNext: read_repo_file(repo="{found["name"]}", path="{example}") to read a file, or '
                 f'browse_repo with a folder\'s path to open it.')
    return '\n'.join(lines)


async def read_repo_file(repo: str, path: str, start_line: int = 1) -> str:
    """Read a text file from a git repo, with line numbers, a page at a time.

    Args:
        repo: The repo's name (from list_repos).
        path: The file's path inside the repo, like "src/main.py" (from browse_repo or search_repo).
        start_line: The first line to read; the result says where the next page starts.
    """
    try:
        found = await find_repo(repo)
        path = clean_path(path)
    except RepoError as e:
        return str(e)
    if not path:
        return 'Name a file. Use browse_repo to see the files.'

    parent, _, name = path.rpartition('/')
    try:
        tree = await api_get(f'/api/repos/{found["id"]}/tree', params=dict(path=parent))
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (400, 404):
            return f'No file "{path}" in {found["name"]}. Use browse_repo(repo="{found["name"]}") to see its files.'
        raise
    entry = next((i for i in tree.get('entries') or [] if i.get('name') == name), None)
    if not entry:
        return f'No file "{path}" in {found["name"]}. Use browse_repo(repo="{found["name"]}", ' \
               f'path="{parent}") to see that folder.'
    if entry.get('is_dir'):
        return f'"{path}" is a folder. Use browse_repo(repo="{found["name"]}", path="{path}") to open it.'
    if (entry.get('size') or 0) > MAX_FILE_SIZE:
        return f'"{path}" is too large to read ({render.format_size(entry.get("size"))}). ' \
               f'Use search_repo to find the part you need.'

    text = await api_get_text(render.media_url(f'{found["directory"]}/{path}'))
    if '\x00' in (text or ''):
        return f'"{path}" is not a text file. LINK: {file_link(found, path)}'
    lines = (text or '').splitlines()
    if not lines:
        return f'"{path}" is empty.'

    start = min(max(int(start_line or 1), 1), len(lines))
    end = min(start + LINES_PER_PAGE - 1, len(lines))
    width = len(str(end))
    body = '\n'.join(f'{number:>{width}}| {lines[number - 1]}' for number in range(start, end + 1))
    header = f'{found["name"]}/{path}  lines {start}-{end} of {len(lines)}  LINK: {file_link(found, path)}'
    if end < len(lines):
        footer = f'\nNext: read_repo_file(repo="{found["name"]}", path="{path}", start_line={end + 1})'
    else:
        footer = '\n(End of file.)'
    return f'{header}\n{body}{footer}'


async def search_repo(query: str, repo: str = '') -> str:
    """Find text in the files of the git repos, like "def connect" or an error message.  Plain text, not a pattern;
    case is ignored.

    Args:
        query: The text to find.
        repo: Search only this repo (its name).  Empty searches every repo.
    """
    query = (query or '').strip()
    if not query:
        return 'Give the text to search for.'
    repo_ids = []
    if (repo or '').strip():
        try:
            repo_ids = [(await find_repo(repo))['id']]
        except RepoError as e:
            return str(e)
    try:
        data = await api_post('/api/repos/grep', json=dict(search_str=query, repo_ids=repo_ids, limit=MAX_MATCHES))
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (404, 405):
            return 'This WROLPi cannot search inside repos; upgrade it.  Use browse_repo and read_repo_file instead.'
        raise

    matches, searched, total = data.get('matches') or [], data.get('searched', 0), data.get('total')
    # Repos the WROLPi did not reach: it stops at the match limit, or before its request would time out.
    unsearched = total - searched if total is not None and total > searched else 0
    if not matches:
        if unsearched:
            return (f'No "{query}" in the first {searched} of {total} repos; the search stopped before the rest. '
                    f'Name a repo to search all of it: search_repo(query="{query}", repo="<name>"). '
                    f'Use list_repos to find the repo.')
        return f'No "{query}" in {searched} repo(s). Try fewer or different words; the search is plain text.'
    coverage = f'{searched} of {total} repos' if unsearched else f'{searched} repo(s)'
    lines = [f'{len(matches)} match(es) for "{query}" in {coverage}:']
    lines.extend(f'{i["repo_name"]}  {i["path"]}:{i["line"]}: {i["text"]}' for i in matches)
    if unsearched:
        lines.append(f'(More matches may exist: {unsearched} repos were not searched. Use more specific words, or name '
                     f'a repo.)')
    elif data.get('truncated'):
        lines.append('(More matches not shown: use more specific words, or name a repo.)')
    first = matches[0]
    lines.append(f'\nNext: read around a match with read_repo_file(repo="{first["repo_name"]}", '
                 f'path="{first["path"]}", start_line={max(first["line"] - 10, 1)})')
    return '\n'.join(lines)


REPO_TOOLS = (list_repos, browse_repo, read_repo_file, search_repo)
