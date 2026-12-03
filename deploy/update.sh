#!/usr/bin/env bash
# Deploy a new version: unpack the uploaded tarball over /opt/email-agent (keeps .env and data/),
# install requirements, migrate, restart.
#   sudo bash /opt/email-agent/deploy/update.sh ~/email-agent.tgz
set -euo pipefail
TGZ="${1:?usage: sudo bash deploy/update.sh <path to email-agent.tgz>}"
APP=/opt/email-agent
[[ $EUID -eq 0 ]] || { echo "Run with sudo."; exit 1; }

/usr/local/bin/email-agent-backup || echo "backup skipped"
tar -xzf "$TGZ" -C $APP
chown -R emailagent:emailagent $APP
sudo -u emailagent $APP/.venv/bin/pip install -q -r $APP/requirements.txt
sudo -u emailagent bash -c "cd $APP && .venv/bin/python -m agent.cli init-db"
systemctl restart email-agent-worker email-agent-web
systemctl --no-pager --lines=0 status email-agent-web email-agent-worker | grep -E '●|Active'
echo "Updated."
