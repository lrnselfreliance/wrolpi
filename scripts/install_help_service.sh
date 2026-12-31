#!/usr/bin/env bash
# Installs mkdocs into /opt/wrolpi-help/venv to serve the WROLPi Help documents of this repo (/opt/wrolpi/help), and
# its systemd service.

# Re-execute this script if it wasn't called with sudo.
if [ $EUID != 0 ]; then
  sudo "$0" "$@"
  exit $?
fi

set -x
set -e

HELP_DIR=/opt/wrolpi-help
mkdir -p ${HELP_DIR}
# Older installs cloned the documents here.  Only the virtual environment is kept: the documents are served from
# /opt/wrolpi/help, and a copy here would never be updated.
rm -rf ${HELP_DIR}/.git ${HELP_DIR}/.github ${HELP_DIR}/.gitignore ${HELP_DIR}/.idea ${HELP_DIR}/mkdocs.yml \
  ${HELP_DIR}/requirements.txt
[ -L ${HELP_DIR}/docs ] || rm -rf ${HELP_DIR}/docs
# Shortcuts made by older installs open the documents at this path.
ln -sfn /opt/wrolpi/help/docs ${HELP_DIR}/docs

python3 -m venv /opt/wrolpi-help/venv
# Force re-install of mkdocs
/opt/wrolpi-help/venv/bin/pip3 uninstall -y mkdocs
/opt/wrolpi-help/venv/bin/pip3 install --upgrade -r /opt/wrolpi/help/requirements.txt

# Install the systemd service.
cp /opt/wrolpi/etc/raspberrypios/wrolpi-help.service /etc/systemd/system/
# systemd must load the unit before anything restarts the service: the unit it had may serve the directory which was
# emptied above.
systemctl daemon-reload || :
systemctl enable wrolpi-help.service
# A running server must serve the new directory.  Only if running: a stopped server stays stopped.
systemctl try-restart wrolpi-help.service || :
