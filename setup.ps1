param(
    [switch]$SkipDependencies
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path -LiteralPath "config.json")) {
    Copy-Item -LiteralPath "config.example.json" -Destination "config.json"
    Write-Host "Created config.json from config.example.json"
}

New-Item -ItemType Directory -Force -Path "data", "data\logs", "output" | Out-Null

if (-not $SkipDependencies) {
    python -m pip install -r requirements.txt
}

Write-Host "OpenArt Poster Studio is ready. Run start_studio.bat"
