# The WROLPi MCP server for AI assistants, from this repo (mcp/).
FROM python:3.13-trixie
ENV DOCKER=true
ENV PYTHONUNBUFFERED=1

COPY mcp /opt/wrolpi-mcp
RUN pip3 install --no-cache-dir /opt/wrolpi-mcp

USER nobody
ENTRYPOINT ["wrolpi-mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "9089"]
