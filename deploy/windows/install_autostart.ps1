# Registers a Windows Task Scheduler task that starts TradePilot at your logon and restarts it on failure.
#
# Written for the owner to run by hand once (docs/DEPLOY.md). It changes Windows settings, so read it
# first. It needs no administrator rights: the task runs as your own user, only while you are logged on.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\install_autostart.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\install_autostart.ps1 -Uninstall
#
# What the task does: at your logon, wait 30 seconds (network up), then run start_tradepilot.ps1
# in a hidden window. That script restarts the server itself when it stops; the task's own
# "restart on failure" (every minute, up to 999 times) restarts the script if it ever ends with an error.
# The task has no time limit and keeps running on battery.

param([switch]$Uninstall)

$ErrorActionPreference = 'Stop'
$TaskName = 'TradePilot web app'

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed the task '$TaskName'. A server that is running now keeps running until you stop it."
    exit 0
}

$Script = (Resolve-Path (Join-Path $PSScriptRoot 'start_tradepilot.ps1')).Path
$User = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Script`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$trigger.Delay = 'PT30S'
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'TradePilot: starts the web app on 127.0.0.1:8000 (deploy/windows/start_tradepilot.ps1)' `
    -Force | Out-Null
Write-Output "Registered the task '$TaskName' for $User. It starts at your next logon."
Write-Output "Start it now without logging off:  Start-ScheduledTask -TaskName '$TaskName'"
