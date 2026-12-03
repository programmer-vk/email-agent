# Deploy the current code to the VM in one step:
#   package → upload → update.sh (backup DB, replace code, install requirements, migrate, restart)
#
#   powershell -ExecutionPolicy Bypass -File deploy\deploy.ps1
#
# Never touches the VM's .env or database. Optional: -Vm, -Zone to override.
param(
    [string]$Vm = "email-agent",
    [string]$Zone = "us-central1-a"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$tgz = Join-Path $root "email-agent.tgz"
$ssh = @("--zone=$Zone", "--strict-host-key-checking=no", "--quiet")

Write-Host "1/3 Packaging..." -ForegroundColor Cyan
& powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "package.ps1")
if ($LASTEXITCODE) { throw "Packaging failed" }

Write-Host "2/3 Uploading to $Vm..." -ForegroundColor Cyan
& gcloud compute scp $tgz "${Vm}:" @ssh
if ($LASTEXITCODE) { throw "Upload failed" }

Write-Host "3/3 Installing and restarting on $Vm..." -ForegroundColor Cyan
& gcloud compute ssh $Vm @ssh --command="sudo bash /opt/email-agent/deploy/update.sh ~/email-agent.tgz && rm -f ~/email-agent.tgz"
if ($LASTEXITCODE) { throw "Update on the VM failed (see output above)" }

Remove-Item $tgz -ErrorAction SilentlyContinue
Write-Host "Deployed. Reload the app in your browser." -ForegroundColor Green
