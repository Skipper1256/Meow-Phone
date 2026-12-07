# install-nightscreen.ps1  -  set up NightScreen for Meow Phone (no admin needed)
#
#   powershell -ExecutionPolicy Bypass -File install-nightscreen.ps1             install / update and start it
#   powershell -ExecutionPolicy Bypass -File install-nightscreen.ps1 -Uninstall  remove the scheduled task
# >>> DOWNLOAD
#   add -Download to fetch ControlMyMonitor without asking, -NoDownload to never fetch it
# <<< DOWNLOAD
#
# What it does:
#   1. Makes nightscreen.settings.ps1 from the example (only if you don't have one yet).
#   2. Looks for NirSoft ControlMyMonitor (freeware, nirsoft.net) next to this script, in .\ControlMyMonitor
#      and in C:\Tools. It's optional: without it NightScreen uses Windows' own screen timeout.
# >>> DOWNLOAD
#      If it isn't found, it asks whether to download it from nirsoft.net into .\ControlMyMonitor.
# <<< DOWNLOAD
#   3. Adds a scheduled task "NightScreen": starts when you log on, runs hidden, no time limit,
#      restarts every minute if it ever stops. Then starts it.
# Run it again after updating Meow Phone; your settings file is kept.

# >>> DOWNLOAD
param([switch]$Uninstall, [string]$TaskName = "NightScreen", [switch]$Download, [switch]$NoDownload)
# <<< DOWNLOAD
# OFFLINE: param([switch]$Uninstall, [string]$TaskName = "NightScreen")

$ErrorActionPreference = "Stop"
$here   = $PSScriptRoot
$script = Join-Path $here "NightScreen.ps1"

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed the '$TaskName' task. Your files are untouched."
    } else { Write-Host "There's no '$TaskName' task." }
    exit
}

if (-not (Test-Path $script)) { Write-Host "NightScreen.ps1 isn't next to this installer ($here)."; exit 1 }

# 1. settings
$settings = Join-Path $here "nightscreen.settings.ps1"
if (-not (Test-Path $settings)) {
    Copy-Item (Join-Path $here "nightscreen.settings.example.ps1") $settings
    Write-Host "Made nightscreen.settings.ps1 - add your chair/bed sensor addresses there if you have them."
} else { Write-Host "Keeping your nightscreen.settings.ps1." }

# 2. ControlMyMonitor (optional)
$dest = Join-Path $here "ControlMyMonitor"
function Find-Cmm {
    @((Join-Path $here "ControlMyMonitor.exe"), (Join-Path $dest "ControlMyMonitor.exe"),
      "C:\Tools\ControlMyMonitor\ControlMyMonitor.exe", "C:\Tools\ControlMyMonitor.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}
$have = Find-Cmm
# >>> DOWNLOAD
if (-not $have -and -not $NoDownload) {
    $get = [bool]$Download
    if (-not $get -and [Environment]::UserInteractive) {
        try { $get = (Read-Host "ControlMyMonitor wasn't found. Download it from nirsoft.net now? [y/N]") -match '^(y|yes)$' } catch { $get = $false }
    }
    if ($get) {
        $zip = Join-Path $env:TEMP "controlmymonitor.zip"
        try {
            Write-Host "Downloading ControlMyMonitor from nirsoft.net..."
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri "https://www.nirsoft.net/utils/controlmymonitor.zip" -OutFile $zip
            New-Item -ItemType Directory -Force -Path $dest | Out-Null
            Expand-Archive -Path $zip -DestinationPath $dest -Force
            Remove-Item $zip -ErrorAction SilentlyContinue
        } catch { Write-Host "Download failed: $($_.Exception.Message)" }
        $have = Find-Cmm
    }
}
# <<< DOWNLOAD
if ($have) {
    Write-Host "ControlMyMonitor: $have"
} else {
    Write-Host "ControlMyMonitor not found (optional). NightScreen will use Windows' own screen timeout."
    Write-Host "To switch the monitor off over its cable, get it from https://www.nirsoft.net/utils/control_my_monitor.html"
    Write-Host "and unzip it into $dest (or C:\Tools\ControlMyMonitor), then restart the NightScreen task."
}

# 3. scheduled task (current user, only while logged on, so the black cover and Esc key work)
$user     = "$env:USERDOMAIN\$env:USERNAME"
$action   = New-ScheduledTaskAction -Execute "powershell.exe" `
              -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`"" -WorkingDirectory $here
$trigger  = New-ScheduledTaskTrigger -AtLogOn -User $user
$set      = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
              -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $set -Principal $principal `
    -Description "NightScreen for Meow Phone: screens off when you're away so the rig can mine" -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host ""
Write-Host "NightScreen is running and will start every time you log on."
Write-Host "Log: $env:LOCALAPPDATA\NightScreen\nightscreen.log"
Write-Host "In the Meow Phone app: Settings > Auto mode > NightScreen > 'Mine only while NightScreen has the screens off'."
Write-Host "If you had an older NightScreen task under another name, disable it in Task Scheduler."
