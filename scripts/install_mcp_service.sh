#!/usr/bin/env bash
# Installs the WROLPi MCP server of this repo (/opt/wrolpi/mcp) into /opt/wrolpi-mcp/venv, and its systemd service.
# Uses the internet only when its source is not what is installed, so re-running it offline (every upgrade does)
# succeeds.

# Re-execute this script if it wasn't called with sudo.
if [ $EUID != 0 ]; then
  sudo "$0" "$@"
  exit $?
fi

set -x
set -e

SOURCE=/opt/wrolpi/mcp
MCP_DIR=/opt/wrolpi-mcp
VENV=${MCP_DIR}/venv
# The hash of the source which is installed.  Written only after pip has installed that source.
INSTALLED=${MCP_DIR}/installed.sha256

# A hash of everything pip builds the package from.
source_hash() {
  (cd ${SOURCE} && find pyproject.toml README.md LICENSE wrolpi_mcp -type f ! -name '*.pyc' -print0 | sort -z |
    xargs -0 sha256sum | sha256sum | cut -d' ' -f1)
}

mkdir -p ${MCP_DIR}
[ -x ${VENV}/bin/python3 ] || python3 -m venv ${VENV}
HASH=$(source_hash)
if [ "$(cat ${INSTALLED} 2>/dev/null)" != "${HASH}" ] || [ ! -x ${VENV}/bin/wrolpi-mcp ]; then
  # Its dependencies first.  Then the package itself, forced: pip keeps an installed wrolpi-mcp whose version matches
  # the new source's.  It is replaced only once the new source is built, so an install that cannot reach the internet
  # leaves the working one.
  ${VENV}/bin/pip3 install ${SOURCE}
  ${VENV}/bin/pip3 install --force-reinstall --no-deps ${SOURCE}
  echo "${HASH}" >${INSTALLED}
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
