#!/usr/bin/env bash
# Nightly SQLite backup (consistent online copy), keeps the last 7 locally.
# Optional: also upload to Cloud Storage if BACKUP_BUCKET=gs://... is set in /etc/email-agent/backup.env
set -euo pipefail
DB=/opt/email-agent/data/email_agent.db
DIR=/var/backups/email-agent
[[ -f /etc/email-agent/backup.env ]] && source /etc/email-agent/backup.env

out="$DIR/email_agent-$(date +%F).db"
sqlite3 "$DB" ".backup '$out'"
gzip -f "$out"
ls -1t "$DIR"/email_agent-*.db.gz | tail -n +8 | xargs -r rm -f

if [[ -n "${BACKUP_BUCKET:-}" ]]; then
  gcloud storage cp "$out.gz" "$BACKUP_BUCKET/" --quiet
fi
echo "Backup written: $out.gz"
