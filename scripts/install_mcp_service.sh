#!/usr/bin/env bash
# Installs the WROLPi MCP server (https://github.com/wrolpi/mcp) into /opt/wrolpi-mcp/venv at the commit pinned in
# scripts/wrolpi-mcp.ref, and its systemd service.  Uses the internet only when that commit is not already installed,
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
# The commit installed in the venv; compared against the pin to skip pip (and the internet) when they match.
INSTALLED_REF=${MCP_DIR}/installed.ref

mkdir -p ${MCP_DIR}
[ -x ${VENV}/bin/python3 ] || python3 -m venv ${VENV}
if [ "$(cat ${INSTALLED_REF} 2>/dev/null)" != "${REF}" ] || [ ! -x ${VENV}/bin/wrolpi-mcp ]; then
  ${VENV}/bin/pip3 install --upgrade "wrolpi-mcp @ git+https://github.com/wrolpi/mcp@${REF}"
  echo "${REF}" > ${INSTALLED_REF}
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
