#!/usr/bin/env bash
# Deletes and recreates all WROLPi Python virtual environments.
# This script requires internet access for pip install.
#
# Usage: reset_virtual_environments.sh [-y|--yes]
#   -y, --yes   Skip the confirmation prompt.  Used by automated upgrades
#               (wrolpi-upgrade.service), which run without a tty -- the
#               interactive prompt would otherwise loop forever on EOF.

ASSUME_YES=false
for arg in "$@"; do
  case "${arg}" in
  -y | --yes) ASSUME_YES=true ;;
  esac
done

# Re-execute this script if it wasn't called with sudo.
if [ $EUID != 0 ]; then
  sudo "$0" "$@"
  exit $?
fi

source /opt/wrolpi/wrolpi/scripts/lib.sh

if [ "${ASSUME_YES}" != true ]; then
  yes_or_no "This script requires internet access. Do you want to continue?" || exit 0
fi

set -e
set -x

echo "Stopping WROLPi services..."
systemctl stop wrolpi-api.service || :
systemctl stop wrolpi-controller.service || :
systemctl stop wrolpi-help.service || :
systemctl stop wrolpi-mcp.service || :

# Reset main API venv
echo "Resetting /opt/wrolpi/venv..."
rm -rf /opt/wrolpi/venv
python3 -m venv /opt/wrolpi/venv
/opt/wrolpi/scripts/install_python_requirements.sh /opt/wrolpi/venv/bin/pip3 /opt/wrolpi/requirements.txt

# Reset Controller venv
echo "Resetting /opt/wrolpi/controller/venv..."
rm -rf /opt/wrolpi/controller/venv
python3 -m venv /opt/wrolpi/controller/venv
/opt/wrolpi/scripts/install_python_requirements.sh /opt/wrolpi/controller/venv/bin/pip /opt/wrolpi/controller/requirements.txt

# Reset Help venv
echo "Resetting /opt/wrolpi-help/venv..."
rm -rf /opt/wrolpi-help/venv
python3 -m venv /opt/wrolpi-help/venv
/opt/wrolpi-help/venv/bin/pip3 install --upgrade pip
/opt/wrolpi-help/venv/bin/pip3 install -r /opt/wrolpi-help/requirements.txt

# Reset MCP venv
echo "Resetting /opt/wrolpi-mcp/venv..."
rm -rf /opt/wrolpi-mcp/venv /opt/wrolpi-mcp/installed.ref
/opt/wrolpi/scripts/install_mcp_service.sh

# Fix ownership
chown -R wrolpi:wrolpi /opt/wrolpi /opt/wrolpi-help

echo "Restarting WROLPi services..."
systemctl start wrolpi-controller.service || :
systemctl start wrolpi-api.service || :
systemctl start wrolpi-help.service || :
systemctl start wrolpi-mcp.service || :

echo "Virtual environments have been reset."
