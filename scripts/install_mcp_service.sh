#!/usr/bin/env bash
# Installs the WROLPi MCP server (https://github.com/wrolpi/mcp) into /opt/wrolpi-mcp/venv at the commit pinned in
# scripts/wrolpi-mcp.ref, and its systemd service.  Uses the internet only when that commit is not the installed one,
# so re-running it offline (every upgrade does) succeeds.

# Re-execute this script if it wasn't called with sudo.
if [ $EUID != 0 ]; then
  sudo "$0" "$@"
  exit $?
fi

set -x
set -e

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REF=$(grep -v '^#' "${SCRIPT_DIR}/wrolpi-mcp.ref" | tr -d '[:space:]')
MCP_DIR=/opt/wrolpi-mcp
VENV=${MCP_DIR}/venv
PACKAGE="wrolpi-mcp @ git+https://github.com/wrolpi/mcp@${REF}"

# The commit of the installed wrolpi-mcp, as pip recorded it (empty when it is not installed).
installed_commit() {
  ${VENV}/bin/python3 -c "import json, importlib.metadata as m; \
print(json.loads(m.distribution('wrolpi-mcp').read_text('direct_url.json'))['vcs_info']['commit_id'])" 2>/dev/null || :
}

mkdir -p ${MCP_DIR}
[ -x ${VENV}/bin/python3 ] || python3 -m venv ${VENV}
if [ "$(installed_commit)" != "${REF}" ] || [ ! -x ${VENV}/bin/wrolpi-mcp ]; then
  # Its dependencies first.  Then the package itself, forced: pip keeps an installed wrolpi-mcp whose version matches
  # the new commit's.  It is replaced only once the new commit is built, so an install that cannot reach GitHub leaves
  # the working one.
  ${VENV}/bin/pip3 install "${PACKAGE}"
  ${VENV}/bin/pip3 install --force-reinstall --no-deps "${PACKAGE}"
  if [ "$(installed_commit)" != "${REF}" ]; then
    echo "wrolpi-mcp ${REF} was not installed" >&2
    exit 1
  fi
  CHANGED=true
fi
chown -R wrolpi:wrolpi ${MCP_DIR}

# Install the systemd service.
cp /opt/wrolpi/etc/raspberrypios/wrolpi-mcp.service /etc/systemd/system/
systemctl daemon-reload || :
systemctl enable wrolpi-mcp.service
# A running server must load the new code.  Only if running: a stopped server stays stopped.
if [ "${CHANGED}" = true ]; then
  systemctl try-restart wrolpi-mcp.service || :
fi
