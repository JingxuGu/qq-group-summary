$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$archive = Join-Path ([IO.Path]::GetTempPath()) ("qq-summary-lab-" + [guid]::NewGuid() + ".tar.gz")
Push-Location $root
try {
    tar.exe -czf $archive --exclude=__pycache__ app web prompts deploy/lab deploy/linux pyproject.toml .env.example config.example.yaml koishi/src koishi/package.json koishi/package-lock.json koishi/tsconfig.json
    if ($LASTEXITCODE -ne 0) { throw 'Failed to package application' }
    Write-Output $archive
} finally {
    Pop-Location
}
