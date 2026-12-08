param(
    [int]$Port = 8787
)

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
uv run anime-bday-web --port $Port
