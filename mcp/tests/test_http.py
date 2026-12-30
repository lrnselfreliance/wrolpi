"""The streamable HTTP transport: MCP over HTTP, and links built from the address each client used."""
import asyncio
import contextlib
import json

import httpx
import pytest

from wrolpi_mcp import http_app, render, server
from wrolpi_mcp.config import API_BASE_URL

from .conftest import ARCHIVE_FG, REPO, VIDEO_FG, json_route

MCP_HEADERS = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}


@contextlib.asynccontextmanager
async def mcp_client():
    """An httpx client posting to a freshly built HTTP app, with its lifespan (the session managers) running."""
    app = http_app.build_app(server.HTTP_SERVERS)
    inner = app.app
    async with inner.router.lifespan_context(inner):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
            yield client


async def rpc(client: httpx.AsyncClient, method: str, params: dict | None = None, headers: dict | None = None,
              path: str = '/mcp'):
    body = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}}
    resp = await client.post(path, json=body, headers={**MCP_HEADERS, **(headers or {})})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def call_tool(client, name: str, arguments: dict, headers: dict, path: str = '/mcp') -> str:
    result = await rpc(client, 'tools/call', {'name': name, 'arguments': arguments}, headers, path)
    return result['result']['content'][0]['text']


async def test_initialize_and_list_tools():
    async with mcp_client() as client:
        init = await rpc(client, 'initialize', {
            'protocolVersion': '2025-06-18', 'capabilities': {},
            'clientInfo': {'name': 'test', 'version': '1'},
        }, {'Host': 'wrolpi.local'})
        assert init['result']['serverInfo']['name'] == 'WROLPi'

        tools = await rpc(client, 'tools/list', headers={'Host': 'wrolpi.local'})
        assert len(tools['result']['tools']) == len(await server.mcp.list_tools())


@pytest.mark.parametrize('headers,link_base,https_port', [
    # A client on another computer, over the plain-HTTP port: links use the WROLPi's default HTTPS port.
    ({'Host': '192.0.2.10:8089'}, 'https://192.0.2.10', 443),
    # A client on the WROLPi itself.
    ({'Host': 'localhost:8089'}, 'https://localhost', 443),
    # Through Caddy's HTTPS site at the default port.
    ({'Host': '127.0.0.1:9089', 'X-Forwarded-Host': 'wrolpi.local', 'X-Forwarded-Proto': 'https'},
     'https://wrolpi.local', 443),
    # Through Caddy's HTTPS site on a Docker WROLPi, whose web app is on 8443.
    ({'Host': 'mcp:9089', 'X-Forwarded-Host': '192.0.2.20:8443', 'X-Forwarded-Proto': 'https'},
     'https://192.0.2.20:8443', 443),
    # Through Caddy's plain-HTTP site on a Docker WROLPi: the web app's port comes from WROLPI_LINK_HTTPS_PORT.
    ({'Host': 'mcp:9089', 'X-Forwarded-Host': '192.0.2.20:8089', 'X-Forwarded-Proto': 'http'},
     'https://192.0.2.20:8443', 8443),
    ({'Host': '[fd00::8]:8089'}, 'https://[fd00::8]', 443),
])
async def test_links_follow_client_address(api, monkeypatch, headers, link_base, https_port):
    monkeypatch.setattr(http_app, 'LINK_HTTPS_PORT', https_port)
    json_route(api, 'GET', '/api/videos/11', {'file_group': VIDEO_FG})
    async with mcp_client() as client:
        text = await call_tool(client, 'get_file', {'file_group_id': 11}, headers)
    assert f'LINK: {link_base}/videos/11' in text
    # The request's link base does not leak out of the request.
    assert render.link_base() == API_BASE_URL


async def test_concurrent_clients_get_their_own_links(api):
    """Two clients on different addresses, in flight at the same time, each get links to their own address."""
    gate = asyncio.Event()
    started = 0

    async def slow_video(request):
        nonlocal started
        started += 1
        if started == 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), 5)
        return httpx.Response(200, json={'file_group': VIDEO_FG})

    api.get('/api/videos/11').mock(side_effect=slow_video)
    async with mcp_client() as client:
        first, second = await asyncio.gather(
            call_tool(client, 'get_file', {'file_group_id': 11}, {'Host': '192.0.2.10:8089'}),
            call_tool(client, 'get_file', {'file_group_id': 11}, {'Host': 'localhost:8089'}),
        )
    assert 'LINK: https://192.0.2.10/videos/11' in first
    assert 'LINK: https://localhost/videos/11' in second


async def test_link_url_overrides_client_address(api, monkeypatch):
    monkeypatch.setattr(render, 'LINK_URL', 'https://library.example')
    json_route(api, 'GET', '/api/archive/22', {'file_group': ARCHIVE_FG, 'history': []})
    async with mcp_client() as client:
        text = await call_tool(client, 'get_file', {'file_group_id': 22, 'kind': 'archive'},
                               {'Host': '192.0.2.10:8089'})
    assert 'LINK: https://library.example/archives/22' in text


async def test_allowed_hosts(monkeypatch):
    """WROLPI_MCP_ALLOWED_HOSTS turns the Host check back on."""
    monkeypatch.setattr(http_app, 'ALLOWED_HOSTS', ['wrolpi.local:*'])
    async with mcp_client() as client:
        await rpc(client, 'tools/list', headers={'Host': 'wrolpi.local:8089'})
        body = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}}
        resp = await client.post('/mcp', content=json.dumps(body), headers={**MCP_HEADERS, 'Host': 'evil.example'})
        assert resp.status_code == 421


def test_link_base_from_headers_bad_host():
    assert http_app.link_base_from_headers({}) is None
    assert http_app.link_base_from_headers({'host': ''}) is None
    assert http_app.link_base_from_headers({'host': 'bad:port:x'}) is None


async def test_repos_path_offers_only_the_repo_tools(api):
    """/mcp/repos is for small models: only the four repo tools.  /mcp has every tool, those four included."""
    repo_tools = {'list_repos', 'browse_repo', 'read_repo_file', 'search_repo'}
    async with mcp_client() as client:
        init = await rpc(client, 'initialize', {
            'protocolVersion': '2025-06-18', 'capabilities': {},
            'clientInfo': {'name': 'test', 'version': '1'},
        }, {'Host': 'wrolpi.local'}, '/mcp/repos')
        assert init['result']['serverInfo']['name'] == 'WROLPi Repos'
        assert 'git repositories' in init['result']['instructions']

        small = await rpc(client, 'tools/list', headers={'Host': 'wrolpi.local'}, path='/mcp/repos')
        assert {i['name'] for i in small['result']['tools']} == repo_tools
        full = await rpc(client, 'tools/list', headers={'Host': 'wrolpi.local'})
        assert repo_tools < {i['name'] for i in full['result']['tools']}
        assert len(full['result']['tools']) == len(await server.mcp.list_tools())


async def test_repos_path_links_follow_client_address(api):
    json_route(api, 'GET', '/api/repos/', {'repos': [REPO]})
    async with mcp_client() as client:
        text = await call_tool(client, 'list_repos', {}, {'Host': '192.0.2.10:8089'}, '/mcp/repos')
    assert 'LINK: https://192.0.2.10/repos/5' in text
