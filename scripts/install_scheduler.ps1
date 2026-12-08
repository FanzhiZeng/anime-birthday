param(
    [string]$Time = "08:00",
    [string]$TaskName = "AnimeBirthdayDailyPipeline"
)

$ErrorActionPreference = "Stop"
$RunScript = Join-Path $PSScriptRoot "run_daily.ps1"

$Action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$RunScript`""

$Trigger = New-ScheduledTaskTrigger -Daily -At $Time
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "Daily anime character birthday 9-grid generator (Codex + GPT Image)" `
    -Force | Out-Null

Write-Host "已注册 Windows 每日定时任务：$TaskName（每天 $Time 自动运行）"
Write-Host "如需手动立即测试，可运行：Start-ScheduledTask -TaskName $TaskName"
