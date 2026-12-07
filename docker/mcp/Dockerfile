# The WROLPi MCP server for AI assistants (https://github.com/wrolpi/mcp), at the commit every WROLPi installs.
FROM python:3.13-trixie
ENV DOCKER=true
ENV PYTHONUNBUFFERED=1

COPY scripts/wrolpi-mcp.ref /opt/wrolpi-mcp.ref
RUN pip3 install --no-cache-dir "wrolpi-mcp @ git+https://github.com/wrolpi/mcp@$(grep -v '^#' /opt/wrolpi-mcp.ref | tr -d '[:space:]')"

USER nobody
ENTRYPOINT ["wrolpi-mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "9089"]
