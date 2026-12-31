# WROLPi MCP Server

An [MCP](https://modelcontextprotocol.io) server that lets an LLM (Claude Desktop, Claude Code, or
any MCP client) search and read the contents of your [WROLPi](https://wrolpi.org): videos and their
captions, archived web pages, ebooks and documents, Zim encyclopedias, maps, tags, inventories, and
the download queue.

Every tool only reads, except `upgrade_wrolpi`, which your MCP client asks you to approve. Every result
carries a link back into the WROLPi web app.

There are two ways to use it:

* **Connect to the MCP built into your WROLPi** (nothing to install): newer WROLPis run this server as
  the `wrolpi-mcp` service. Point your MCP client at its URL; see [Connect by URL](#connect-by-url).
* **Run it on your computer** (below): your MCP client launches it, and it talks to the WROLPi's normal
  HTTP API over your network.

## Connect by URL

A WROLPi running the `wrolpi-mcp` service (see the Controller's Services list) serves the MCP at:

* `http://<wrolpi>:8089/mcp` — plain HTTP; works with every client.
* `https://<wrolpi>/mcp` — HTTPS (`https://<wrolpi>:8443/mcp` on a Docker WROLPi). The computer running the
  client must trust the WROLPi's Root CA, and the client must use the computer's trusted certificates: Unsloth
  Studio does on macOS and Windows, Claude Code does not. Use the plain HTTP address otherwise.

Use the same address you use in a browser (`wrolpi.local`, an IP, or `localhost` on the WROLPi itself):
links in the results point at that address.

Claude Code:

```bash
claude mcp add --transport http wrolpi http://wrolpi.local:8089/mcp
```

or, in a project's `.mcp.json`:

```json
{
  "mcpServers": {
    "wrolpi": {"type": "http", "url": "http://wrolpi.local:8089/mcp"}
  }
}
```

LM Studio (`mcp.json`, see [LM Studio](#lm-studio) below for where it is):

```json
{
  "mcpServers": {
    "wrolpi": {"url": "http://wrolpi.local:8089/mcp"}
  }
}
```

Unsloth Studio: add an MCP server in its settings with one of the addresses above.

### Small local models: `/mcp/repos`

Small models do worse the more tools they are offered. `http://<wrolpi>:8089/mcp/repos` (or
`https://<wrolpi>/mcp/repos`) offers only the four [repo tools](#repos), so a small model can find a repo,
browse it, search its code, and read its files.

A client that can only start a program connects by running this server on your computer instead; see below.

## Requirements

* A WROLPi reachable from this computer (for example `https://wrolpi.local:8443`).
* [uv](https://docs.astral.sh/uv/) (recommended) or Python 3.11+ with `pipx`.

## Install

Install it as a persistent command. A WROLPi is meant to work offline, and this is the install that
starts without the Internet:

```bash
uv tool install "git+https://github.com/lrnselfreliance/wrolpi#subdirectory=mcp"
# or
pipx install "git+https://github.com/lrnselfreliance/wrolpi#subdirectory=mcp"
```

To update later:

```bash
uv tool upgrade wrolpi-mcp
# or
pipx upgrade wrolpi-mcp
```

then restart the MCP client (or toggle the server off and on) so it relaunches the new version.

You can also run it without installing, straight from this repository:

```bash
uvx --from "git+https://github.com/lrnselfreliance/wrolpi#subdirectory=mcp" wrolpi-mcp
```

Avoid this form in a client config: `uvx` asks GitHub which commit is current on **every launch**, so
the server fails to start whenever the Internet is down (even with `uv --offline`). Pinning a tag does
not help; only a full commit hash (`git+https://github.com/lrnselfreliance/wrolpi@<40-char sha>#subdirectory=mcp`) starts offline.

## Configure

The server reads these environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `WROLPI_API_URL` | `https://localhost:8443` | The WROLPi's address, exactly as you type it in a browser. |
| `WROLPI_VERIFY_TLS` | `false` | Verify the TLS certificate. WROLPi uses a self-signed one by default. |
| `WROLPI_TIMEOUT` | `300` | Seconds to wait for a response. Deep searches and searching every Zim at once can take minutes on a Raspberry Pi. |
| `WROLPI_MCP_MAX_CONTENT_CHARS` | `50000` | The most characters of text one read returns. Lower it if your client cuts tool results shorter than this; a model can also ask for a smaller window in a call (`max_chars`). |

### Claude Code

```bash
claude mcp add wrolpi -e WROLPI_API_URL=https://wrolpi.local:8443 -- wrolpi-mcp
```

### Claude Desktop

Add to `claude_desktop_config.json` (Settings > Developer > Edit Config):

```json
{
  "mcpServers": {
    "wrolpi": {
      "command": "wrolpi-mcp",
      "env": {"WROLPI_API_URL": "https://wrolpi.local:8443"}
    }
  }
}
```

Claude Desktop may not see your shell's `PATH`; if the server does not start, use the full path to
`wrolpi-mcp` (`which wrolpi-mcp`).

### LM Studio

LM Studio 0.3.17 or newer can run MCP servers. Open a chat, switch to the **Program** tab in the
right-hand sidebar, click **Install > Edit mcp.json**, and add the `wrolpi` entry (the file is
`~/.lmstudio/mcp.json`, or `%USERPROFILE%\.lmstudio\mcp.json` on Windows):

```json
{
  "mcpServers": {
    "wrolpi": {
      "command": "wrolpi-mcp",
      "env": {"WROLPI_API_URL": "https://wrolpi.local:8443"}
    }
  }
}
```

Save the file, then turn the `wrolpi` server on in the Program tab for the chat. The first tool call
opens a confirmation dialog where you can allow it once or always.

Notes:

* Use a model that supports tool calling (LM Studio marks them with a tool icon). Small models
  can emit tool calls but get unreliable as the tool list grows.
* LM Studio is a GUI app and may not see the `PATH` of your shell. If the server fails to start with
  a "command not found" error, put the full path to `wrolpi-mcp` in `command` (`which wrolpi-mcp` on
  macOS/Linux, `where wrolpi-mcp` on Windows).

## Run as an HTTP service

`wrolpi-mcp --transport http` serves MCP clients over the network at `http://<host>:<port>/mcp`
instead of being launched by one. This is how a WROLPi runs it (on `127.0.0.1:9089`, behind its Caddy):

| Variable / option | Default | Meaning |
|---|---|---|
| `--transport` / `WROLPI_MCP_TRANSPORT` | `stdio` | `http` to serve over the network. |
| `--host` / `WROLPI_MCP_HOST` | `127.0.0.1` | Address to listen on. |
| `--port` / `WROLPI_MCP_PORT` | `9089` | Port to listen on. |
| `--tools` / `WROLPI_MCP_TOOLS` | `all` | stdio: `repos` offers only the repo tools. HTTP always serves every tool at `/mcp` and the repo tools at `/mcp/repos`. |
| `WROLPI_LINK_HTTPS_PORT` | `443` | The WROLPi web app's HTTPS port, for links given to clients that connected over plain HTTP. |
| `WROLPI_LINK_URL` | (unset) | Use this base URL for every link, instead of the address each client connected to. |
| `WROLPI_MCP_ALLOWED_HOSTS` | (any) | Comma-separated `Host` values to accept (`wrolpi.local:*`); unset accepts any. |

Links are `https://` at the address the client used: `X-Forwarded-Host` and `X-Forwarded-Proto` from a
reverse proxy are honored, so put it behind a proxy that sets them (Caddy does by default).

## Tools

| Tool | What it does |
|---|---|
| `search_files` | Search videos, archived pages and documents in one call. Filter by kind, channel, domain, author, subject, or tags. `deep=true` also searches captions and page text. |
| `get_file` | Details of one item by its ID. |
| `read_content` | A video's captions or comments, an archived page's text, or the text of a document or ebook: a long PDF or EPUB is read a few pages or chapters at a time, and can be searched inside: a search lists each matching passage and where to read it. |
| `search_zim`, `get_zim_entry`, `list_zim_files` | Search and read Zim encyclopedias (Wikipedia, Wiktionary, ...). |
| `list_collections` | Video channels, archived domains, and playlists. |
| `list_tags` | Every tag with its usage counts. |
| `list_files`, `read_file` | Browse the media directory and read plain-text files. |
| `list_downloads` | The download queue: what is scheduled, running, or failed. |
| `get_map_overview`, `search_places` | Downloaded map regions, pins, and place search. |
| `get_inventory` | Inventories (food storage, supplies) and their items. |
| `get_statistics`, `get_status` | Library statistics and system status. |
| `upgrade_wrolpi`, `get_upgrade_status` | Upgrade the WROLPi to a git branch (`release`, `master`, ...) and follow the upgrade's log. Not for Docker. |
| `get_database_schema`, `query_database` | Read-only SQL against the WROLPi's database. Off unless enabled on the WROLPi (below). |
| `list_repos`, `browse_repo`, `read_repo_file`, `search_repo` | The WROLPi's git repos: see [Repos](#repos). |

### Repos

The WROLPi keeps offline copies of git repositories. These four tools are made for small models: a repo is
named by its name (or `owner/name`), results are short, and each ends with the next call to make.

| Tool | What it does |
|---|---|
| `list_repos` | The repos, or those whose name or README matches a query. |
| `browse_repo` | One folder of a repo, and the start of its README. |
| `read_repo_file` | A text file with line numbers, 150 lines at a time (`start_line` for the next page). |
| `search_repo` | Find text in the files of every repo, or one repo (plain text, case ignored). Needs a WROLPi with `POST /api/repos/grep`. |

They are also served alone at `/mcp/repos` (HTTP), or with `--tools repos` (`WROLPI_MCP_TOOLS=repos`) over stdio.

### Upgrades

`upgrade_wrolpi` asks the WROLPi's Controller to upgrade to the newest code of a branch, exactly like
**Upgrade** on the Controller page. Omit the branch to upgrade the branch the WROLPi already runs. The
upgrade takes several minutes and restarts every WROLPi service, so the other tools fail meanwhile;
`get_upgrade_status` reports progress from the Controller, which stays up. A WROLPi running in Docker
cannot upgrade itself.

### Database queries (advanced)

`query_database` runs read-only SQL (SQLite) against the WROLPi's database, for questions the other
tools cannot answer ("which channels have the most unwatched videos?"). The WROLPi refuses these until
you opt in, because WROLPi's API has no login: anyone who can reach the WROLPi could read the
whole database, including viewing history. There is no switch for it in Settings. To enable it, add this
to `config/wrolpi.yaml` in the media directory:

```yaml
allow_database_query: true
```

then click **Import** for `wrolpi.yaml` on the WROLPi's Configs page (or restart the WROLPi).
To turn it off again, set it to `false` and import again; deleting the line has no effect until the
WROLPi restarts.

Queries cannot change anything: the WROLPi opens the database read-only and refuses any statement
other than a read. Each query is stopped after 10 seconds, returns at most 1000 rows to the model, and
long text values are cut short.

## Troubleshooting

**Every tool fails, or a search fails and then everything after it does.** The usual cause is one
slow request. A `deep=True` search or a search across every Zim can take minutes on a Raspberry Pi; if
the server gives up first, the WROLPi keeps working on the abandoned request and the next calls queue
behind it. Since 0.1.1 the model is told exactly this (and how to retry) instead of a bare
"Error executing tool". If it still happens, raise `WROLPI_TIMEOUT`, or ask for title-only searches.

**The model never sees an error message, only "Error executing tool".** Upgrade the server: that is how
versions before 0.1.1 reported a timeout. `uv tool upgrade wrolpi-mcp` (or `pipx upgrade wrolpi-mcp`),
then restart the client. If your config runs `uvx --from git+...`, clear its cache instead so it fetches
the latest: `uv cache clean wrolpi-mcp`.

**The server will not start while the Internet is down.** Your config runs it through
`uvx --from "git+https://github.com/lrnselfreliance/wrolpi#subdirectory=mcp"`, which must contact GitHub on every launch. Switch to
the persistent install above and set `"command": "wrolpi-mcp"`.

**"Could not reach the WROLPi".** `WROLPI_API_URL` must be the address you type in a browser,
including `https://` and the port (`https://wrolpi.local:8443`). The server's log goes to the
MCP client's log (LM Studio: **Developer > Logs**; Claude Desktop: `~/Library/Logs/Claude/mcp*.log`).

## Development

```bash
git clone https://github.com/lrnselfreliance/wrolpi
cd wrolpi/mcp
uv sync
uv run pytest
# Try the tools interactively in the MCP Inspector:
WROLPI_API_URL=https://wrolpi.local:8443 uv run mcp dev wrolpi_mcp/server.py
```

`tests/test_live.py` runs every tool against a real WROLPi when `WROLPI_LIVE_URL` is set:

```bash
WROLPI_LIVE_URL=https://wrolpi.local:8443 uv run pytest tests/test_live.py
```

## License

GPLv3, the same as WROLPi.
