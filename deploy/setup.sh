#!/usr/bin/env bash
# One-time (and re-runnable) setup of the Gmail agent on a fresh Ubuntu 24.04 VM (GCP e2-micro).
#
#   sudo bash deploy/setup.sh <name>.duckdns.org [Asia/Kolkata]
#
# Expects the app files in /opt/email-agent (see docs/phase7-deploy.md) and
# /opt/email-agent/.env already filled in. Safe to run again after an update.
set -euo pipefail

DOMAIN="${1:?usage: sudo bash deploy/setup.sh <name>.duckdns.org [timezone]}"
TZONE="${2:-Asia/Kolkata}"
APP=/opt/email-agent
APP_USER=emailagent
CONF=/etc/email-agent

[[ $EUID -eq 0 ]] || { echo "Run with sudo."; exit 1; }
[[ -f $APP/requirements.txt ]] || { echo "App files not found in $APP"; exit 1; }
[[ -f $APP/.env ]] || { echo "$APP/.env is missing. Copy it first."; exit 1; }

echo "==> Timezone: $TZONE"
timedatectl set-timezone "$TZONE"

echo "==> Swap (2 GB): the e2-micro has only 1 GB RAM"
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  sysctl -w vm.swappiness=20 >/dev/null && echo 'vm.swappiness=20' > /etc/sysctl.d/99-swappiness.conf
fi

echo "==> Packages"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv python3-pip sqlite3 curl caddy >/dev/null

echo "==> App user and permissions"
id -u $APP_USER >/dev/null 2>&1 || useradd --system --home $APP --shell /usr/sbin/nologin $APP_USER
mkdir -p $APP/data $APP/logs /var/backups/email-agent $CONF
chown -R $APP_USER:$APP_USER $APP /var/backups/email-agent
chmod 600 $APP/.env

echo "==> Python environment"
sudo -u $APP_USER python3 -m venv $APP/.venv
sudo -u $APP_USER $APP/.venv/bin/pip install -q --upgrade pip
sudo -u $APP_USER $APP/.venv/bin/pip install -q -r $APP/requirements.txt
sudo -u $APP_USER bash -c "cd $APP && .venv/bin/python -m agent.cli init-db"

echo "==> Base URL check"
if ! grep -q "^APP_BASE_URL=https://$DOMAIN" $APP/.env; then
  echo "WARNING: set APP_BASE_URL=https://$DOMAIN in $APP/.env (Gmail sign-in and invite links use it)."
fi

echo "==> DuckDNS updater (keeps $DOMAIN pointing at this VM)"
if [[ ! -f $CONF/duckdns.env ]]; then
  read -rp "DuckDNS token (from duckdns.org, top of the page): " TOKEN
  printf 'DUCKDNS_DOMAIN=%s\nDUCKDNS_TOKEN=%s\n' "${DOMAIN%%.duckdns.org}" "$TOKEN" > $CONF/duckdns.env
  chmod 600 $CONF/duckdns.env
fi
install -m 755 $APP/deploy/duckdns.sh /usr/local/bin/email-agent-duckdns
install -m 755 $APP/deploy/backup.sh /usr/local/bin/email-agent-backup

echo "==> systemd services and timers"
for unit in email-agent-web.service email-agent-worker.service \
            email-agent-duckdns.service email-agent-duckdns.timer \
            email-agent-backup.service email-agent-backup.timer; do
  install -m 644 $APP/deploy/systemd/$unit /etc/systemd/system/$unit
done
mkdir -p /etc/systemd/journald.conf.d
install -m 644 $APP/deploy/systemd/journald-email-agent.conf /etc/systemd/journald.conf.d/email-agent.conf
systemctl restart systemd-journald
systemctl daemon-reload

echo "==> HTTPS (Caddy, automatic Let's Encrypt certificate)"
sed "s/{{DOMAIN}}/$DOMAIN/" $APP/deploy/Caddyfile > /etc/caddy/Caddyfile
systemctl start email-agent-duckdns.service || true
systemctl enable --now email-agent-duckdns.timer email-agent-backup.timer
systemctl enable email-agent-web.service email-agent-worker.service
systemctl restart email-agent-web.service email-agent-worker.service
systemctl reload caddy || systemctl restart caddy

sleep 3
systemctl --no-pager --lines=0 status email-agent-web email-agent-worker caddy | grep -E '●|Active'
echo
echo "Done. Open https://$DOMAIN  (the first visit can take ~30 s while the certificate is issued)."
echo "Logs:  journalctl -u email-agent-worker -f     journalctl -u email-agent-web -f"
