param(
    [string]$TaskName = "AnimeBirthdayDailyPipeline"
)

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "已卸载 Windows 定时任务：$TaskName"
