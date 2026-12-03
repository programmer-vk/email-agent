# Phase 7: Go live on GCP (free e2-micro) + Gmail push

Result: the agent runs 24/7 at `https://<name>.duckdns.org`. Gmail tells it about new mail within seconds through Pub/Sub. In **live** mode, urgent alerts go out in under a minute and drafts are written right away.

```
Gmail ──watch──► Pub/Sub topic "gmail-push" ◄──pull every 10 s── worker (VM) ──► sync → JEV → draft / alert
Browser ──https──► Caddy (auto HTTPS) ──► Streamlit 127.0.0.1:8501 (VM)
DuckDNS ◄── VM updates its IP every 5 min
```

Commands run in **Google Cloud Shell**: the `>_` icon at the top right of console.cloud.google.com. It has `gcloud` built in, so you install nothing.
Replace `PROJECT_ID` with your project ID (the one that has the Gmail OAuth client) and `myagent` with your DuckDNS name.

---

## 1. DuckDNS name (2 min)
1. Go to https://www.duckdns.org and sign in with Google.
2. Add a subdomain, e.g. `myagent`. You get `myagent.duckdns.org`. Leave the IP as is; the VM updates it.
3. Copy the **token** shown at the top of the page. `setup.sh` asks for it.

## 2. VM + firewall (Cloud Shell)
```bash
gcloud config set project PROJECT_ID
gcloud services enable compute.googleapis.com pubsub.googleapis.com

gcloud compute instances create email-agent \
  --zone=us-central1-a --machine-type=e2-micro \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --boot-disk-size=30GB --boot-disk-type=pd-standard \
  --scopes=cloud-platform --tags=http-server,https-server

gcloud compute firewall-rules create allow-web --allow=tcp:80,tcp:443 \
  --target-tags=http-server,https-server     # "already exists" is fine
```
To stay free:
- **e2-micro** only.
- **US region** only: us-central1, us-west1 or us-east1.
- **pd-standard** disk of 30 GB or less.
- **One** VM.

## 3. Pub/Sub for Gmail push (Cloud Shell)
```bash
gcloud pubsub topics create gmail-push
# Gmail's own service account must be allowed to publish to the topic
gcloud pubsub topics add-iam-policy-binding gmail-push \
  --member=serviceAccount:gmail-api-push@system.gserviceaccount.com --role=roles/pubsub.publisher

gcloud pubsub subscriptions create gmail-push-sub --topic=gmail-push \
  --ack-deadline=30 --message-retention-duration=1d

# The VM's service account may read the subscription
SA=$(gcloud compute instances describe email-agent --zone=us-central1-a --format='value(serviceAccounts[0].email)')
gcloud pubsub subscriptions add-iam-policy-binding gmail-push-sub \
  --member=serviceAccount:$SA --role=roles/pubsub.subscriber
```
The topic must be in the same project as the Gmail OAuth client. This usage is well within the Pub/Sub free tier.

## 4. Budget alert (1 min, console)
In **Billing**, go to **Budgets & alerts** and click **Create budget**: amount ₹100, alerts at 50% / 90% / 100%. You get an email if anything ever starts costing money.

## 5. Google OAuth client: add the new address
In **APIs & Services**, go to **Credentials** and open your OAuth client (Web application):
- **Authorized JavaScript origins**: add `https://myagent.duckdns.org`
- **Authorized redirect URIs**: add `https://myagent.duckdns.org/` (with the trailing slash)

Keep the localhost entries for local development. If Google asks for an *authorized domain* (OAuth consent screen → Branding), add `myagent.duckdns.org`.

## 6. Server .env (on your PC)
Copy your `.env` to `.env.server` and change or add:
```ini
APP_BASE_URL=https://myagent.duckdns.org
GMAIL_PUBSUB_TOPIC=projects/PROJECT_ID/topics/gmail-push
GMAIL_PUBSUB_SUBSCRIPTION=projects/PROJECT_ID/subscriptions/gmail-push-sub
```
Keep the same `APP_ENCRYPTION_KEY` if you copy your current database (step 7). Gmail connections and users then keep working.

## 7. Upload and install
On your PC:
```powershell
cd D:\practice-projects\email-agent
powershell -ExecutionPolicy Bypass -File deploy\package.ps1     # → email-agent.tgz
```
In Cloud Shell, open **⋮ → Upload** and upload:
- `email-agent.tgz`
- `.env.server`
- optional: `data\email_agent.db`, to keep your users, invites, labels and Gmail connection.

Then run:
```bash
gcloud compute scp email-agent.tgz .env.server email-agent:~ --zone=us-central1-a
gcloud compute scp email_agent.db email-agent:~ --zone=us-central1-a     # only if you uploaded it
gcloud compute ssh email-agent --zone=us-central1-a
```
On the VM:
```bash
sudo mkdir -p /opt/email-agent/data
sudo tar -xzf ~/email-agent.tgz -C /opt/email-agent
sudo cp ~/.env.server /opt/email-agent/.env
sudo cp ~/email_agent.db /opt/email-agent/data/ 2>/dev/null || true
sudo bash /opt/email-agent/deploy/setup.sh myagent.duckdns.org Asia/Kolkata
```
`setup.sh` asks once for the DuckDNS token. It then sets up:
- 2 GB swap
- Python and Caddy
- the services: web, worker, DuckDNS updater, nightly backup
- HTTPS

**Before** you start the VM worker, **stop the worker on your PC** (Ctrl+C). If both run, each one makes drafts and alerts for the same Gmail.

If you did **not** copy the database, create the admin:
```bash
sudo -u emailagent bash -c 'cd /opt/email-agent && .venv/bin/python -m agent.cli create-admin --email you@example.com --name "Your Name"'
```

## 8. Check it works
1. Open `https://myagent.duckdns.org`. The first visit can take about 30 s while the certificate is issued. Sign in.
2. **Admin → ⚙️ Automation** should show:
   - "Worker running"
   - "📡 Gmail push is on"
   - **Gmail push status per user**, with a *watch_until* date about 7 days ahead
3. Set **Mode = live** and save.
4. From your second Gmail, send *"URGENT: production is down, need your decision in the next hour"*.
   - Within about 15–60 s: Telegram and WhatsApp alerts, and a draft in Gmail.
   - *last_push* in the push status table updates.
5. If you did not copy the database, reconnect Gmail in **My Settings** first.

## Everyday operations (on the VM)
| What | Command |
|---|---|
| Worker log (live) | `journalctl -u email-agent-worker -f` |
| Web log | `journalctl -u email-agent-web -f` |
| Restart | `sudo systemctl restart email-agent-worker email-agent-web` |
| Status | `systemctl status email-agent-worker email-agent-web caddy` |
| Deploy a new version | On your PC: `powershell -ExecutionPolicy Bypass -File deploy\deploy.ps1` (package → upload → `update.sh`). Manual: upload `email-agent.tgz`, then `sudo bash /opt/email-agent/deploy/update.sh ~/email-agent.tgz` |
| Backups | `/var/backups/email-agent/` (nightly 02:30, last 7 kept). Off-VM copy: create a US bucket, put `BACKUP_BUCKET=gs://your-bucket` in `/etc/email-agent/backup.env` |
| Run a backup now | `sudo systemctl start email-agent-backup` |

Logs are capped at 200 MB / 14 days. The services restart automatically on a crash and on reboot.

## Troubleshooting
| Symptom | Fix |
|---|---|
| Browser can't connect / no certificate | `nslookup myagent.duckdns.org` should show the VM's external IP (`gcloud compute instances list`). Check the firewall rule from step 2. `journalctl -u caddy -n 50` |
| `redirect_uri_mismatch` on Connect Gmail | Step 5: the redirect URI must be exactly `https://myagent.duckdns.org/` |
| "Gmail push is off" | `GMAIL_PUBSUB_*` missing in `/opt/email-agent/.env`. Fix it, then restart the worker |
| Push table shows an error / no *last_push* | Check step 3 bindings: `gcloud pubsub topics get-iam-policy gmail-push`. The worker still polls every 10 min (safety check), so mail is never missed |
| Worker says "Another worker is already running" | Another worker is using the same database. On the VM it takes over automatically after a crash |
| Out of memory | `free -h`. Swap should show 2 GB. Re-run `setup.sh` |

Gmail's weekly reconnect still applies while the OAuth app is in *Testing*. The day-6 reminder arrives on Telegram and WhatsApp as before.
