# CI/CD (GitHub Actions)

`.github/workflows/ci.yml` runs on every push and pull request:

| Job | What it does |
|---|---|
| **Lint + tests** (Python 3.11 and 3.12) | `ruff check .` (syntax errors, undefined names, unused imports), then the full `pytest` suite. Tests never call real services. |
| **Deploy** (only on push to `main`, after tests pass) | Packages the code, uploads it to the VM over SSH, runs `deploy/update.sh` (backup DB → unpack → install requirements → migrate → restart), then checks `https://<host>/_stcore/health`. |

Deploy needs the one-time setup below (until then the deploy job fails at the SSH step). To pause deploys: **Actions → CI → … → Disable workflow**.

## One-time setup

### 1. A restricted `deploy` user on the VM
GitHub logs in as `deploy`. That user can run **only** the update script with sudo, nothing else.

Run on the VM (`gcloud compute ssh email-agent --zone=us-central1-a`). Paste the public key (`deploy_key.pub`) where shown:
```bash
sudo useradd --create-home --shell /bin/bash deploy
sudo install -d -m 700 -o deploy -g deploy /home/deploy/.ssh
echo 'PASTE-THE-PUBLIC-KEY-HERE' | sudo tee /home/deploy/.ssh/authorized_keys
sudo chown deploy:deploy /home/deploy/.ssh/authorized_keys && sudo chmod 600 /home/deploy/.ssh/authorized_keys
echo 'deploy ALL=(root) NOPASSWD: /usr/bin/bash /opt/email-agent/deploy/update.sh /home/deploy/email-agent.tgz' \
  | sudo tee /etc/sudoers.d/email-agent-deploy
sudo chmod 440 /etc/sudoers.d/email-agent-deploy && sudo visudo -cf /etc/sudoers.d/email-agent-deploy
```
To create a key pair: `ssh-keygen -t ed25519 -N "" -C github-actions-deploy -f deploy_key`.

> Security note: whoever holds the deploy key can ship code that runs on the server. Keep it only in GitHub Secrets. To revoke it, delete `/home/deploy/.ssh/authorized_keys`.

### 2. GitHub secrets
In the repository, go to **Settings → Secrets and variables → Actions**.

| Kind | Name | Value |
|---|---|---|
| Secret | `VM_HOST` | your domain, e.g. `myagent.duckdns.org` |
| Secret | `VM_SSH_KEY` | the **private** key file `deploy_key` (whole file, including the BEGIN/END lines) |
| Secret | `VM_KNOWN_HOSTS` | output of `ssh-keyscan -t ed25519 <your domain>` (pins the server's identity) |

Optional: under **Settings → Environments → production**, add yourself as a *required reviewer*. Each deploy then waits for your click.

### 3. Delete the local private key
Once it is in GitHub Secrets, delete `deploy_key` from your PC.

## Manual deploy (still works)
`powershell -ExecutionPolicy Bypass -File deploy\deploy.ps1`
