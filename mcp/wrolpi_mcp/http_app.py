"""The streamable HTTP transport: serves the MCP at http://<host>:<port>/mcp so it can run as a service (for
example on the WROLPi itself) that any MCP client on the network connects to by URL."""
import contextlib
from typing import Optional
from urllib.parse import urlsplit

from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.types import ASGIApp, Receive, Scope, Send

from wrolpi_mcp import render
from wrolpi_mcp.config import ALLOWED_HOSTS, LINK_HTTPS_PORT


def link_base_from_headers(headers: dict[str, str]) -> Optional[str]:
    """The WROLPi base URL a client can open, built from the address it used to reach this server.

    Links are always https, at the address the client typed.  A request that reached us over HTTPS (through
    the WROLPi's Caddy) keeps its port, which is the web app's; a plain-HTTP request's port is the MCP's own, so
    links use LINK_HTTPS_PORT instead.  Caddy sets X-Forwarded-Host/Proto from the client's request."""
    host = (headers.get('x-forwarded-host') or headers.get('host') or '').split(',')[0].strip()
    if not host:
        return None
    try:
        parsed = urlsplit(f'//{host}')
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if not hostname:
        return None
    if ':' in hostname:
        hostname = f'[{hostname}]'  # IPv6

    proto = (headers.get('x-forwarded-proto') or '').split(',')[0].strip().lower()
    if proto != 'https':
        port = LINK_HTTPS_PORT
    return f'https://{hostname}' if port in (None, 443) else f'https://{hostname}:{port}'


class LinkBaseMiddleware:
    """Sets render.REQUEST_LINK_BASE for each HTTP request, so the tools it runs link to the address the
    requesting client used.  A ContextVar is per request, so concurrent clients each get their own links."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        headers = {k.decode('latin-1').lower(): v.decode('latin-1') for k, v in scope['headers']}
        token = render.REQUEST_LINK_BASE.set(link_base_from_headers(headers))
        try:
            await self.app(scope, receive, send)
        finally:
            render.REQUEST_LINK_BASE.reset(token)


def transport_security() -> TransportSecuritySettings:
    """Accept any Host unless WROLPI_MCP_ALLOWED_HOSTS lists them.  Without this the MCP library only accepts
    localhost when bound to 127.0.0.1, which refuses every client reaching the WROLPi through its Caddy."""
    if not ALLOWED_HOSTS:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    origins = [f'{scheme}://{host}' for host in ALLOWED_HOSTS for scheme in ('http', 'https')]
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=ALLOWED_HOSTS,
                                     allowed_origins=origins)


def build_app(servers: dict) -> ASGIApp:
    """One ASGI app serving each MCP server at its path ({path: server}).  Stateless with JSON responses: no
    sessions to lose when the service restarts, and any number of clients at once."""
    apps = [server.streamable_http_app(streamable_http_path=path, json_response=True, stateless_http=True,
                                       transport_security=transport_security())
            for path, server in servers.items()]

    @contextlib.asynccontextmanager
    async def lifespan(app):
        # Each server's session manager.
        async with contextlib.AsyncExitStack() as stack:
            for i in apps:
                await stack.enter_async_context(i.router.lifespan_context(i))
            yield

    app = Starlette(routes=[route for i in apps for route in i.routes], lifespan=lifespan)
    return LinkBaseMiddleware(app)
