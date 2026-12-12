<#
Meow Phone agent: Windows installer

Easiest: double-click install-windows.cmd (it asks for administrator rights).
Or from PowerShell, in the folder with meow-phone-agent.exe:

  powershell -ExecutionPolicy Bypass -File .\install-windows.ps1              start the agent at every log on (as administrator,
                                                                              so GPU tuning works), allow the phone through the
                                                                              firewall on Private networks, and start it now
  powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -NoStart     the same, without starting it now
  powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -Uninstall   remove the log-on task and the firewall rule
                                                                              (the agent, config.json and logs stay)
  -AddDefenderExclusion   also add this folder to Microsoft Defender's exclusions (see README section 2)

Put it in the same folder as meow-phone-agent.exe (e.g. C:\Mining). It makes the same scheduled task as
install-autostart.ps1 ("Meow Phone agent"), so it replaces that script; running either one is fine.
Everything it does is written to install-windows.log in the same folder.
#>
[CmdletBinding()]
param(
    [switch]$Uninstall,
    [switch]$NoStart,
    [switch]$AddDefenderExclusion,
    [string]$ForUser = "",      # set when the script re-runs itself as administrator: the user who started it
    [switch]$Elevated           # set when the script re-runs itself as administrator
)

$ErrorActionPreference = "Stop"
$TaskName = "Meow Phone agent"
$RuleName = "Meow Phone agent"
$ExeName  = "meow-phone-agent.exe"
$dir = $PSScriptRoot
$exe = Join-Path $dir $ExeName

function Say([string]$text)  { Write-Host $text -ForegroundColor Yellow }
function Ok([string]$text)   { Write-Host $text -ForegroundColor Green }
function Warn([string]$text) { Write-Host ("Warning: " + $text) -ForegroundColor Red }
function Done([int]$code) {
    try { Stop-Transcript | Out-Null } catch { }
    if ($Elevated) { Read-Host "`nPress Enter to close" | Out-Null }   # this window was opened for the UAC prompt
    exit $code
}
function Fail([string]$text) {
    Write-Host ("`nInstall failed: " + $text) -ForegroundColor Red
    Write-Host "Everything the installer did is in $(Join-Path $dir 'install-windows.log')"
    Done 1
}

# ------------------------------------------------------------------------------------------------ administrator
$me = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    if ($Elevated) { Write-Host "Couldn't get administrator rights." -ForegroundColor Red; exit 1 }
    # Re-run as administrator. Pass on who asked: with another account's password in the UAC prompt,
    # the elevated copy runs as that account, but the task must start for this one.
    $who = "$env:USERDOMAIN\$env:USERNAME"
    $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-Elevated", "-ForUser", "`"$who`"")
    if ($Uninstall) { $argList += "-Uninstall" }
    if ($NoStart) { $argList += "-NoStart" }
    if ($AddDefenderExclusion) { $argList += "-AddDefenderExclusion" }
    Write-Host "Administrator rights are needed: Windows will ask for them now."
    try {
        $shell = (Get-Process -Id $PID).Path
        $p = Start-Process -FilePath $shell -ArgumentList $argList -Verb RunAs -Wait -PassThru
    } catch {
        Write-Host "Administrator rights weren't given (the Windows prompt was declined), so nothing was changed." -ForegroundColor Red
        exit 1
    }
    exit 0      # the administrator window showed the result
}

$user = if ($ForUser) { $ForUser } else { "$env:USERDOMAIN\$env:USERNAME" }
try { Start-Transcript -Path (Join-Path $dir "install-windows.log") -Force | Out-Null } catch { }

# The agent's port: 8787 unless config.json says otherwise
$port = 8787
$cfgPath = Join-Path $dir "config.json"
if (Test-Path $cfgPath) {
    try {
        $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
        if ($cfg.port) { $port = [int]$cfg.port }
    } catch { }     # not valid JSON right now (e.g. a pasted C:\ path): the agent fixes that itself on its next start
}

# ------------------------------------------------------------------------------------------------ uninstall
if ($Uninstall) {
    Say "Removing the Meow Phone agent log-on task and firewall rule"
    try {
        if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
            Write-Host "  removed the scheduled task '$TaskName'"
        } else { Write-Host "  no scheduled task '$TaskName' (already removed)" }
        $rules = @(Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue)
        if ($rules.Count -gt 0) { $rules | Remove-NetFirewallRule; Write-Host "  removed the firewall rule '$RuleName'" }
        else { Write-Host "  no firewall rule '$RuleName' (already removed)" }
    } catch { Fail $_.Exception.Message }
    if (Get-Process -Name "meow-phone-agent" -ErrorAction SilentlyContinue) {
        Write-Host "The agent is still running: quit it from its tray icon (Quit) so it can stop the miner cleanly."
    }
    Ok "Done. meow-phone-agent.exe, config.json and the logs in $dir are untouched."
    Done 0
}

# ------------------------------------------------------------------------------------------------ install
Say "Meow Phone agent installer"
Write-Host "Folder: $dir"
Write-Host "Starts for: $user"
if (-not (Test-Path $exe)) { Fail "Put this script in the same folder as $ExeName (e.g. C:\Mining), then run it again." }

# A downloaded exe carries a "came from the internet" mark: remove it so Windows doesn't block the automatic start
try { Unblock-File -Path $exe } catch { }

try {
    # The same task install-autostart.ps1 makes: at log on, as this user, with administrator rights (GPU tuning)
    $action    = New-ScheduledTaskAction -Execute $exe -WorkingDirectory $dir
    $trigger   = New-ScheduledTaskTrigger -AtLogOn -User $user
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
    $settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    Ok "Scheduled task '$TaskName': starts the agent at every log on, as administrator"
} catch { Fail ("couldn't create the scheduled task: " + $_.Exception.Message) }

try {
    # Made fresh each time, so it always matches the agent's port
    Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName $RuleName -Description "Lets the Meow Phone app reach the agent on your home network" -Direction Inbound -Protocol TCP -LocalPort $port -Action Allow -Profile Private | Out-Null
    Ok "Firewall: port $port open on Private networks (your home network)"
} catch { Warn ("couldn't add the firewall rule: " + $_.Exception.Message + ". Allow the agent when Windows asks.") }

# The firewall rule only covers Private networks: a home network marked Public blocks the phone
try {
    foreach ($n in @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | Where-Object { $_.NetworkCategory -eq "Public" })) {
        Warn ("the network '" + $n.Name + "' (" + $n.InterfaceAlias + ") is set to Public, so the phone can't reach the agent through it. If it's your home network: Settings > Network & internet > Wi-Fi or Ethernet > that network > Network profile type: Private.")
    }
} catch { }

# Antivirus (README section 2)
if ($AddDefenderExclusion) {
    try { Add-MpPreference -ExclusionPath $dir; Ok "Microsoft Defender: $dir is excluded" }
    catch { Warn ("couldn't add the Defender exclusion: " + $_.Exception.Message) }
} else {
    try {
        $excluded = @((Get-MpPreference).ExclusionPath) | Where-Object { $_ -and ($dir.TrimEnd("\") + "\").StartsWith($_.TrimEnd("\") + "\", [StringComparison]::OrdinalIgnoreCase) }
        if (-not $excluded) {
            Write-Host "Reminder: Microsoft Defender may delete or block your miner. Exclude this folder (README section 2),"
            Write-Host "          or run this again with -AddDefenderExclusion."
        }
    } catch { }     # another antivirus, or Defender is off: nothing to check
}

# ------------------------------------------------------------------------------------------------ start now
function Test-Port([int]$p) {
    $c = New-Object System.Net.Sockets.TcpClient
    try { return $c.ConnectAsync("127.0.0.1", $p).Wait(1000) } catch { return $false } finally { $c.Close() }
}
$running = @(Get-Process -Name "meow-phone-agent" -ErrorAction SilentlyContinue)
if ($running.Count -gt 0) {
    Write-Host "The agent is already running, so it isn't started a second time. From the next log on, the task starts it."
    Write-Host "(If you started it without administrator rights, quit it from its tray icon and run:  Start-ScheduledTask '$TaskName')"
} elseif ($NoStart) {
    Write-Host "Not started now (-NoStart): it starts at your next log on."
} else {
    try { Start-ScheduledTask -TaskName $TaskName } catch { Fail ("couldn't start the task: " + $_.Exception.Message) }
    Write-Host "Starting the agent..."
    $up = $false
    for ($i = 0; $i -lt 20 -and -not $up; $i++) { Start-Sleep -Seconds 1; $up = Test-Port $port }
    if ($up) { Ok "The agent is running: its window (or tray icon > Pair a phone) shows the QR code for the phone app." }
    else { Warn "the agent didn't answer on port $port yet: look at its window for a message." }
}

$ips = @()
try {
    $ips = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object {
        $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown" } | ForEach-Object { $_.IPAddress })
} catch { }
foreach ($ip in $ips) { Write-Host "  Dashboard: http://${ip}:$port" }
Write-Host ""
Write-Host "Remove it later with:  install-windows.cmd -Uninstall"
Done 0
