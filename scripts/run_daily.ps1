param(
    [string]$Engine = "",
    [switch]$Mock
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$LogDir = Join-Path $ProjectRoot "logs"
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir | Out-Null
}

$Today = Get-Date -Format "yyyy-MM-dd"
$LogFile = Join-Path $LogDir "$Today.log"

$ArgsList = @("run", "anime-bday")
if ($Engine -ne "") {
    $ArgsList += @("--engine", $Engine)
}
if ($Mock) {
    $ArgsList += "--mock"
}

"=== [$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Starting Anime Birthday 9-Grid Pipeline (uv) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8
& uv @ArgsList 2>&1 | Tee-Object -FilePath $LogFile -Append
$ExitCode = $LASTEXITCODE
"=== [$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Finished with exit code $ExitCode ===" | Out-File -FilePath $LogFile -Append -Encoding utf8
exit $ExitCode
