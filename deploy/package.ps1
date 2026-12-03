# Builds email-agent.tgz (code only: no .venv, data, .env, caches) for upload to the VM.
#   powershell -ExecutionPolicy Bypass -File deploy\package.ps1
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $root "email-agent.tgz"
Push-Location $root
try {
    tar --exclude=.venv --exclude=data --exclude=.env --exclude=__pycache__ --exclude=.pytest_cache `
        --exclude=email-agent.tgz --exclude=logs -czf $out agent ui deploy scripts docs requirements.txt .env.example ROADMAP.md
    Write-Host "Created $out ($([math]::Round((Get-Item $out).Length / 1KB)) KB)"
} finally {
    Pop-Location
}
