#Requires -RunAsAdministrator
<#
  Registers the Login Alert Service as a Windows scheduled task that starts at
  boot (before anyone logs on) and restarts itself if it stops.

  Install:    .\install-login-alert-service.ps1
  Uninstall:  .\install-login-alert-service.ps1 -Uninstall
#>
param([switch]$Uninstall)

$TaskName = 'SWIFT Login Alert Service'
$MailboxTaskName = 'SWIFT Local Mailbox'
$AppDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python   = Join-Path $AppDir '.venv\Scripts\python.exe'

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $MailboxTaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed '$TaskName' and '$MailboxTaskName'." -ForegroundColor Green
    return
}

if (-not (Test-Path $Python)) { throw "Missing $Python. Run run-app.bat once first." }
if (-not (Test-Path (Join-Path $AppDir 'config\login_alert_config.json'))) {
    throw 'Missing config\login_alert_config.json. Copy the .example.json file and fill in SMTP settings.'
}

$action    = New-ScheduledTaskAction -Execute $Python -Argument '-m login_alert_service' -WorkingDirectory $AppDir
$trigger   = New-ScheduledTaskTrigger -AtStartup
$trigger.Delay = 'PT1M'   # give PostgreSQL a minute to start
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
               -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
               -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'E-mails the administrator on every application sign-in.' -Force | Out-Null

# The local mailbox (SMTP 127.0.0.1:1025, inbox http://127.0.0.1:8025) when the config points at it.
$cfg = Get-Content (Join-Path $AppDir 'config\login_alert_config.json') -Raw | ConvertFrom-Json
if ($cfg.smtp.host -in @('127.0.0.1', 'localhost') -and $cfg.smtp.port -eq 1025) {
    $mbAction  = New-ScheduledTaskAction -Execute $Python -Argument 'tools\local_mailbox.py' -WorkingDirectory $AppDir
    $mbTrigger = New-ScheduledTaskTrigger -AtStartup
    Register-ScheduledTask -TaskName $MailboxTaskName -Action $mbAction -Trigger $mbTrigger -Settings $settings `
        -Principal $principal -Description 'Local inbox for SWIFT login alerts.' -Force | Out-Null
    Start-ScheduledTask -TaskName $MailboxTaskName
    Write-Host "Installed and started '$MailboxTaskName' (inbox: http://127.0.0.1:8025)." -ForegroundColor Green
}
Start-ScheduledTask -TaskName $TaskName

Write-Host "Installed and started '$TaskName'." -ForegroundColor Green
Write-Host "Log file: $AppDir\logs\login-alert.log"
