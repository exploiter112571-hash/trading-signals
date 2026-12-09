# Registers the Windows task "Pipeline WSL at startup". It starts WSL (and with it
# systemd, cron and the pipeline) as soon as Windows boots, even before anyone logs
# in, e.g. after a Windows Update restart. 'sleep infinity' holds a wsl.exe session
# open so WSL does not idle-shut-down. S4U = runs as this user without storing the
# password. Complements deploy/start-wsl-ibgateway.vbs (Startup folder, runs at login).
#
# Run once from an ADMINISTRATOR PowerShell:
#   powershell -ExecutionPolicy Bypass -File \\wsl$\Ubuntu\home\roboslayer777\pipeline\deploy\register-startup-task.ps1
# Remove with:
#   Unregister-ScheduledTask -TaskName "Pipeline WSL at startup" -Confirm:$false
$ErrorActionPreference = "Stop"
$name = "Pipeline WSL at startup"
$action    = New-ScheduledTaskAction -Execute "wsl.exe" -Argument "-d Ubuntu --exec sleep infinity"
$trigger   = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$env:USERNAME" -LogonType S4U -RunLevel Limited
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
             -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
             -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $name
Start-Sleep -Seconds 15
$i = Get-ScheduledTaskInfo -TaskName $name
Write-Host "Registered '$name'. State: $((Get-ScheduledTask -TaskName $name).State); last result: $($i.LastTaskResult) (267009 = running, which is what you want)."
