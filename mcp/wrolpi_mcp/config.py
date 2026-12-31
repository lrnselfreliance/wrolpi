"""Configuration for the WROLPi MCP server, all from environment variables."""
import os

# WROLPi base URL (the same address the browser uses).  Override with WROLPI_API_URL.
API_BASE_URL = os.environ.get('WROLPI_API_URL', 'https://localhost:8443').rstrip('/')

# WROLPi serves a self-signed certificate by default, so TLS verification is off unless asked for.
VERIFY_TLS = os.environ.get('WROLPI_VERIFY_TLS', 'false').lower() in ('true', '1', 'yes')

# Seconds to wait for the WROLPi API to answer a request.  Deep searches and all-Zim searches can take
# minutes on a Raspberry Pi, and a client that gives up early leaves the WROLPi busy for the next call.
TIMEOUT = float(os.environ.get('WROLPI_TIMEOUT', '300'))

# Seconds to wait for a TCP connection; a wrong address should fail fast, not after TIMEOUT.
CONNECT_TIMEOUT = 10.0

# Default number of results a search tool returns.
DEFAULT_LIMIT = 10

# The most characters of big content (captions, page text, a document) one call returns, unless the call says
# (max_chars).  A client which cuts tool results shorter than this needs it lowered: the model would not see the
# end of a window.
MAX_CONTENT_CHARS = max(int(os.environ.get('WROLPI_MCP_MAX_CONTENT_CHARS', '50000')), 1_000)

# How MCP clients reach this server: "stdio" (the client launches it) or "http" (it runs as a service, for
# example on the WROLPi itself, and clients connect to http://<host>:<port>/mcp).
TRANSPORT = os.environ.get('WROLPI_MCP_TRANSPORT', 'stdio')
HTTP_HOST = os.environ.get('WROLPI_MCP_HOST', '127.0.0.1')
HTTP_PORT = int(os.environ.get('WROLPI_MCP_PORT', '9089'))
HTTP_PATH = '/mcp'
# Only the repo tools, for small models.
REPOS_HTTP_PATH = '/mcp/repos'
# Which tools stdio offers: "all", or only "repos".
TOOLS = os.environ.get('WROLPI_MCP_TOOLS', 'all')

# Host header values the HTTP transport accepts (comma separated, "host:port" or "host:*").  Empty accepts any
# Host: a WROLPi is reached by IP, hostname, or localhost, and its LAN is trusted.
ALLOWED_HOSTS = [i.strip() for i in os.environ.get('WROLPI_MCP_ALLOWED_HOSTS', '').split(',') if i.strip()]

# Over HTTP, links are built from the address the client used to reach this server, so each client gets links
# it can open.  WROLPI_LINK_URL fixes them to one base URL instead.
LINK_URL = os.environ.get('WROLPI_LINK_URL', '').rstrip('/') or None
# The WROLPi web app's HTTPS port, used for links when a client connects over plain HTTP (whose port is the
# MCP's, not the web app's).
LINK_HTTPS_PORT = int(os.environ.get('WROLPI_LINK_HTTPS_PORT', '443'))
