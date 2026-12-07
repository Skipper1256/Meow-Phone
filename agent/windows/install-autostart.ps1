# Meow Phone agent: start automatically when you log in (with admin rights, so GPU tuning works)
# and allow the phone app to reach it on your home network.
# Right-click PowerShell > Run as administrator, then:  cd <folder with meow-phone-agent.exe> ; .\install-autostart.ps1
$ErrorActionPreference = "Stop"
$dir = $PSScriptRoot
$exe = Join-Path $dir "meow-phone-agent.exe"
if (-not (Test-Path $exe)) { Write-Host "Put this script in the same folder as meow-phone-agent.exe" -ForegroundColor Red; exit 1 }
$action    = New-ScheduledTaskAction -Execute $exe -WorkingDirectory $dir
$trigger   = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Highest
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "Meow Phone agent" -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
if (-not (Get-NetFirewallRule -DisplayName "Meow Phone agent" -ErrorAction SilentlyContinue)) {
  New-NetFirewallRule -DisplayName "Meow Phone agent" -Direction Inbound -Protocol TCP -LocalPort 8787 -Action Allow -Profile Private | Out-Null
}
Write-Host "Done. The agent will start when you log in. Starting it now..." -ForegroundColor Green
Start-ScheduledTask -TaskName "Meow Phone agent"
