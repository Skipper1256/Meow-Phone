# NightScreen.ps1  -  screens off when you're away from the desk, so the Meow Phone agent can mine
#
# Part of Meow Phone. With "Mine only while NightScreen has the screens off" in the agent's Auto mode,
# the agent mines while this script has the screens dark and stops as soon as you're back.
# It writes "on" / "dark" to %LOCALAPPDATA%\NightScreen\screen_state.txt every few seconds.
#
# Your settings go in nightscreen.settings.ps1 next to this file (install-nightscreen.ps1 makes it;
# updates never overwrite it). Without chair/bed sensors it simply uses keyboard and mouse idle time.
#
# With chair + bed sensors (ESPHome boards with the web server on):
#   - Chair empty 5 min                     -> screens off
#   - Chair empty 1 min AND you're in bed   -> screens off (faster)
# If the chair sensor is offline / not set:
#   - In bed for 1 min                      -> screens off (bed is the fallback)
#   - No sensors / not in bed               -> screens off after 10 min of no mouse/keyboard
#
# A sensor only counts as offline after 3 failed checks in a row (one missed reply
# is ignored and the last known state is kept). It tries each address in order, so list
# the IP first and the .local name second. Offline / back-online events go to a log file
# and, optionally, to ntfy.
#
# Screens off = the monitor is switched off over its cable with NirSoft ControlMyMonitor (DDC/CI,
# like pressing its power button), so nothing on the PC (the miner, the graphics driver,
# mouse jitter) can wake it. A black cover also goes over every monitor. If ControlMyMonitor
# isn't found or the command fails, it falls back to Windows' own screen timeout.
# Getting back in the chair or pressing Esc switches the monitor back on the same way
# (some monitors, e.g. some OLEDs, ignore "on" after a power-off: then use the power button,
# or set $DdcOffValue = 4).
#
# If something keeps waking the screens (mouse jitter), the black cover stays up. The cover
# only goes away when you press Esc or sit in the chair.
# Esc (any time the screens are dark, cover or not) brings them back and restarts the timers.
#
# The PC is kept awake while this runs (screens can still turn off).
#
# Test without sensors (skips the waits, stops by itself after 2 minutes):
#   powershell -ExecutionPolicy Bypass -File NightScreen.ps1 -Test
# Safe test - screens never actually go dark, it only prints what it would do:
#   powershell -ExecutionPolicy Bypass -File NightScreen.ps1 -Test -DryRun

param([switch]$Test, [switch]$DryRun)

# Only allow one copy to run at a time
$createdNew = $false
$script:instanceLock = New-Object System.Threading.Mutex($true, "Local\NightScreenSingleInstance", [ref]$createdNew)
if (-not $createdNew) { try { Write-Host "NightScreen is already running - exiting." } catch { }; exit }

# ---- Settings (defaults - change them in nightscreen.settings.ps1, not here) ----
$ChairHosts          = @()   # chair sensor, e.g. @("192.168.1.142", "chair-sensor.local"); empty = no chair sensor
$BedHosts            = @()   # bed sensor,   e.g. @("192.168.1.194", "mattress-sensor.local"); empty = no bed sensor
$EmptyMinutes        = 5     # chair empty this long -> screens off
$InBedMinutes        = 1     # in bed (and chair empty) this long -> screens off
$IdleFallbackMinutes = 10    # no sensors usable: no input this long -> screens off
$OfflineAfterFails   = 3     # failed checks in a row before a sensor counts as offline
$CheckEverySeconds   = 5     # how often to check sensors / input
$NormalScreenMinutes = 12    # Windows' own screen timeout while you're around (restored when screens come back)
$DarkScreenMinutes   = 1     # Windows' screen timeout while "dark" (backup if the DDC command doesn't work)
$WakesBeforeOverlay  = 3     # screen wake-ups allowed before the black cover
$WakeWindowMinutes   = 10    # ...within this many minutes
$NtfyUrl             = ""    # e.g. "https://ntfy.sh/your-topic" - leave empty to skip

# Monitor power over the cable (DDC/CI) with NirSoft ControlMyMonitor (freeware, nirsoft.net).
# Optional (without it, Windows' own screen timeout is used). Turn on DDC/CI in the monitor's own menu.
# Leave the path empty to look next to this script and in C:\Tools.
$ControlMyMonitor    = ""
$DdcMonitors         = @("Primary")   # which monitors: "Primary", or names from ControlMyMonitor (e.g. "\\.\DISPLAY2\Monitor0")
$DdcOffValue         = 5              # VCP D6: 5 = power off (like the power button), 4 = off/standby. Use 4 if 5 won't come back on by itself
$DdcOnValue          = 1              # VCP D6: 1 = on

$SettingsFile = Join-Path $PSScriptRoot "nightscreen.settings.ps1"
if (Test-Path $SettingsFile) { . $SettingsFile }
# ---------------------------------------------------------------------------


Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class NightScreen {
    [StructLayout(LayoutKind.Sequential)]
    struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
    [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);
    [DllImport("kernel32.dll")] static extern uint GetTickCount();
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);
    [DllImport("kernel32.dll")] static extern uint SetThreadExecutionState(uint esFlags);

    public static double IdleSeconds() {
        LASTINPUTINFO l = new LASTINPUTINFO();
        l.cbSize = (uint)Marshal.SizeOf(l);
        GetLastInputInfo(ref l);
        return unchecked(GetTickCount() - l.dwTime) / 1000.0;
    }
    public static void MonitorsOff() {
        PostMessage((IntPtr)0xFFFF, 0x0112, (IntPtr)0xF170, (IntPtr)2);   // SC_MONITORPOWER off
    }
    [DllImport("user32.dll")] static extern void mouse_event(uint dwFlags, int dx, int dy, uint dwData, UIntPtr dwExtraInfo);
    // Wake the monitors: "monitor on" message plus a 1-pixel mouse nudge (moved back right away)
    public static void MonitorsOn() {
        mouse_event(0x0001, 1, 0, 0, UIntPtr.Zero);                         // MOUSEEVENTF_MOVE
        mouse_event(0x0001, -1, 0, 0, UIntPtr.Zero);
    }
    public static void KeepAwake() {
        SetThreadExecutionState(0x80000000 | 0x00000001);                 // ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    }
}
"@

# Global Esc hotkey: works even if the black cover doesn't have keyboard focus.
# Only registered while the screens are dark, so Esc works normally otherwise.
$script:escLoadError = $null
try {
    Add-Type -ReferencedAssemblies System.Windows.Forms -ErrorAction Stop -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Windows.Forms;
public class EscHotkey : NativeWindow {
    [DllImport("user32.dll", SetLastError = true)] static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);
    [DllImport("user32.dll")] static extern bool UnregisterHotKey(IntPtr hWnd, int id);
    public bool Pressed;
    bool registered;
    public bool Registered { get { return registered; } }
    public int LastError;
    public EscHotkey() { CreateHandle(new CreateParams()); }
    public void On() {
        if (!registered) {
            registered = RegisterHotKey(Handle, 1, 0x4000, 0x1B);   // MOD_NOREPEAT, VK_ESCAPE
            LastError = registered ? 0 : Marshal.GetLastWin32Error();
        }
    }
    public void Off() { if (registered) { UnregisterHotKey(Handle, 1); registered = false; } }
    protected override void WndProc(ref Message m) {
        if (m.Msg == 0x0312) Pressed = true;   // WM_HOTKEY
        base.WndProc(ref m);
    }
}
"@
    $script:escKey = New-Object EscHotkey -ErrorAction Stop
} catch {
    $script:escLoadError = $_.Exception.Message
    # Stand-in so the rest of the script still runs (Esc just won't work)
    $script:escKey = [pscustomobject]@{ Pressed = $false; Registered = $false; LastError = -1 }
    $script:escKey | Add-Member -MemberType ScriptMethod -Name On  -Value { }
    $script:escKey | Add-Member -MemberType ScriptMethod -Name Off -Value { }
}

# ---- Logging / alerts -----------------------------------------------------
$LogDir  = Join-Path $env:LOCALAPPDATA "NightScreen"
$LogFile = Join-Path $LogDir "nightscreen.log"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Write-Log([string]$msg, [switch]$Alert) {
    $line = "{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    Add-Content -Path $LogFile -Value $line
    # Only print when there's a real console window; the hidden (headless) one can vanish and crash Write-Host
    if (-not $script:noConsole) {
        try { Write-Host $line } catch { $script:noConsole = $true }
    }
    if ($Alert -and $NtfyUrl) {
        try { Invoke-RestMethod -Method Post -Uri $NtfyUrl -Body "NightScreen: $msg" -TimeoutSec 5 | Out-Null } catch { }
    }
}

if ($script:escLoadError) { Write-Log "ESC HOTKEY FAILED TO LOAD: $($script:escLoadError)" }

# If anything ever crashes the script, record why (and exit with an error so Task Scheduler can restart it)
trap {
    Write-Log "CRASHED: $($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))" -Alert
    exit 1
}

function Set-ScreenTimeout([int]$minutes) {
    if ($DryRun) { return }
    & powercfg /change monitor-timeout-ac $minutes 2>&1 | Out-Null
}

# ---- Monitor power over DDC/CI (ControlMyMonitor) ---------------------------
function Find-ControlMyMonitor {
    $tries = @($ControlMyMonitor, (Join-Path $PSScriptRoot "ControlMyMonitor.exe"), (Join-Path $PSScriptRoot "ControlMyMonitor\ControlMyMonitor.exe"),
               "C:\Tools\ControlMyMonitor\ControlMyMonitor.exe", "C:\Tools\ControlMyMonitor.exe")
    foreach ($p in $tries) { if ($p -and (Test-Path $p)) { return $p } }
    return $null
}
$script:cmmPath  = Find-ControlMyMonitor
$script:ddcIsOff = $false
$script:ddcFails = 0
if ($script:cmmPath) { Write-Log "Monitor power: ControlMyMonitor ($($script:cmmPath)), off = D6 $DdcOffValue, on = D6 $DdcOnValue" }
else { Write-Log "Monitor power: ControlMyMonitor not found - using Windows' screen timeout instead (run install-nightscreen.ps1, or set `$ControlMyMonitor)" }

function Set-MonitorPower([int]$value) {
    # Returns $true if every monitor took the command
    if (-not $script:cmmPath) { return $false }
    $ok = $true
    foreach ($m in $DdcMonitors) {
        try {
            $p = Start-Process -FilePath $script:cmmPath -ArgumentList @("/SetValue", "`"$m`"", "D6", "$value") `
                               -WindowStyle Hidden -PassThru -ErrorAction Stop
            if (-not $p.WaitForExit(8000)) { try { $p.Kill() } catch { }; $ok = $false; continue }
            if ($p.ExitCode -ne 0) { $ok = $false }
        } catch { $ok = $false }
    }
    if ($ok) { $script:ddcFails = 0 }
    else {
        $script:ddcFails++
        if ($script:ddcFails -eq 1 -or $script:ddcFails % 20 -eq 0) {
            Write-Log "ControlMyMonitor D6 $value failed (is DDC/CI on in the monitor's menu?) - Windows' screen timeout is the backup" -Alert
        }
    }
    return $ok
}

# "Screens off" = black cover on every monitor right away, the monitor switched off over DDC/CI,
# and Windows' own display timeout dropped to 1 minute as a backup.
# Tell the Meow Phone agent whether the screens are on or dark.
# Rewritten every few seconds; a stale file means NightScreen isn't running.
$script:ScreenStateFile = Join-Path $env:LOCALAPPDATA "NightScreen\screen_state.txt"
function Write-ScreenState([string]$state) {
    try { Set-Content -Path $script:ScreenStateFile -Value $state -NoNewline -ErrorAction Stop } catch { }
}

function Invoke-MonitorsOff([switch]$Again) {
    # -Again: something woke the screen while it should be dark - send the off command again
    if ($DryRun) { Write-Log "[dry run] screens would turn off now (DDC D6 $DdcOffValue)"; return }
    Write-ScreenState "dark"
    if ($script:overlays.Count -eq 0) { Show-Overlay }
    if (-not $script:ddcIsOff -or $Again) {
        if (Set-MonitorPower $DdcOffValue) { $script:ddcIsOff = $true }
    }
    if (-not $script:shortTimeout) { Set-ScreenTimeout $DarkScreenMinutes; $script:shortTimeout = $true }
}

function Restore-Screens {
    Write-ScreenState "on"
    Hide-Overlay
    if ($DryRun) { return }
    if ($script:ddcIsOff -or $script:cmmPath) { Set-MonitorPower $DdcOnValue | Out-Null }   # switch it back on over the cable
    $script:ddcIsOff = $false
    Set-ScreenTimeout $NormalScreenMinutes
    $script:shortTimeout = $false
    [NightScreen]::MonitorsOn()      # 1-pixel mouse nudge wakes them if Windows already switched them off
}

# ---- Sensors --------------------------------------------------------------
function New-Sensor([string]$name, [string[]]$hosts, [string[]]$paths) {
    $urls = foreach ($h in $hosts) { foreach ($p in $paths) { "http://$h$p" } }
    return @{ Name = $name; Urls = @($urls); GoodUrl = $null; State = $null; Fails = 0; Online = $true; Enabled = (@($urls).Count -gt 0) }
}

$Chair = New-Sensor "Chair sensor"    $ChairHosts @("/binary_sensor/chair_occupied", "/binary_sensor/Chair%20Occupied")
$Bed   = New-Sensor "Mattress sensor" $BedHosts   @("/binary_sensor/in_bed", "/binary_sensor/In%20Bed")

function Update-Sensor($s) {
    if (-not $s.Enabled) { $s.State = $null; return }     # no address set: not used
    $order = @()
    if ($s.GoodUrl) { $order += $s.GoodUrl }
    $order += $s.Urls | Where-Object { $_ -ne $s.GoodUrl }

    foreach ($u in $order) {
        try {
            $r = Invoke-RestMethod -Uri $u -TimeoutSec 2
            if ($null -ne $r.value) {
                $s.GoodUrl = $u
                $s.Fails   = 0
                $s.State   = [bool]$r.value
                if (-not $s.Online) { $s.Online = $true; Write-Log "$($s.Name) back online ($u)" -Alert }
                return
            }
        } catch { }
    }

    $s.Fails++
    if ($s.Fails -ge $OfflineAfterFails) {
        if ($s.Online) { $s.Online = $false; Write-Log "$($s.Name) OFFLINE - using fallback" -Alert }
        $s.State = $null
    }
    # Fewer failures than the limit: keep the last known state.
}

# ---- Black cover ----------------------------------------------------------
$script:overlays      = @()
$script:manualDismiss = $false

function Show-Overlay {
    if ($DryRun) { Write-Log "[dry run] black cover would appear now"; return }
    foreach ($sc in [System.Windows.Forms.Screen]::AllScreens) {
        $f = New-Object System.Windows.Forms.Form
        $f.Text            = "NightScreen cover"     # the Meow Phone agent ignores this window in its full-screen check
        $f.FormBorderStyle = 'None'
        $f.BackColor       = [System.Drawing.Color]::Black
        $f.TopMost         = $true
        $f.ShowInTaskbar   = $false
        $f.StartPosition   = 'Manual'
        $f.Bounds          = $sc.Bounds
        $f.KeyPreview      = $true
        $f.Add_KeyDown({ if ($_.KeyCode -eq 'Escape') { $script:manualDismiss = $true } })
        $f.Show()
        $f.Activate()
        $script:overlays += $f
    }
    [System.Windows.Forms.Cursor]::Hide()
}

function Hide-Overlay {
    if ($script:overlays.Count -gt 0) {
        foreach ($f in $script:overlays) { $f.Close(); $f.Dispose() }
        [System.Windows.Forms.Cursor]::Show()
    }
    $script:overlays = @()
}

# ---- Main loop ------------------------------------------------------------
[NightScreen]::KeepAwake()
$script:shortTimeout = $false
Set-ScreenTimeout $NormalScreenMinutes
Write-Log "NightScreen started (chair sensor: $(if ($Chair.Enabled) { $ChairHosts -join ', ' } else { 'none' }); bed sensor: $(if ($Bed.Enabled) { $BedHosts -join ', ' } else { 'none' }))$(if ($Test) { ' (TEST MODE)' })$(if ($DryRun) { ' (DRY RUN)' })"

$darkActive      = $false
$bedRuleBlocked  = $false
$needReblank     = $false
$chairEmptySince = $null
$bedSince        = $null
$wakes           = New-Object System.Collections.Generic.List[datetime]

$startedAt = Get-Date
while ($true) {
    $now = Get-Date

    # Test mode ends itself after 2 minutes
    if ($Test -and (($now - $startedAt).TotalMinutes -ge 2)) {
        Restore-Screens
        $script:escKey.Off()
        Write-Log "Test finished"
        break
    }

    if ($Test) {
        $chairState = $false
        $bedState   = $true
        if ($null -eq $chairEmptySince) { $chairEmptySince = $now.AddMinutes(-$EmptyMinutes) }
        if ($null -eq $bedSince)        { $bedSince        = $now.AddMinutes(-$InBedMinutes) }
    } else {
        Update-Sensor $Chair
        Update-Sensor $Bed
        $chairState = $Chair.State
        $bedState   = $Bed.State
    }

    # Bed timer
    $gotIntoBed = ($null -eq $bedSince) -and ($bedState -eq $true)
    if ($bedState -eq $true) {
        if ($null -eq $bedSince) { $bedSince = $now }
    } elseif (-not $Test) {
        $bedSince = $null
    }

    # Chair
    if ($chairState -eq $true) {
        if ($darkActive) {
            Restore-Screens                                      # sitting down isn't keyboard/mouse input, so wake them ourselves
            Write-Log "Back in chair - screens restored"
        }
        Hide-Overlay
        $darkActive = $false; $bedRuleBlocked = $false; $needReblank = $false
        $script:escKey.Off()
        $chairEmptySince = $null
        $wakes.Clear()
    } elseif ($chairState -eq $false) {
        if ($null -eq $chairEmptySince) { $chairEmptySince = $now }
    } else {
        $chairEmptySince = $null
    }

    # Getting into bed (fresh) re-enables the fast in-bed rule after an Esc
    if ($gotIntoBed) { $bedRuleBlocked = $false }

    # Esc on the cover: screens back on, timers start over from now.
    #  -> off again after 5 min of empty chair, or 1 min after you get into bed.
    if ($script:manualDismiss) {
        Hide-Overlay
        $script:manualDismiss = $false
        $darkActive = $false; $needReblank = $false
        $script:escKey.Off()
        $wakes.Clear()
        if ($chairState -eq $false) { $chairEmptySince = $now }
        if ($bedState -eq $true)    { $bedRuleBlocked = $true }   # already in bed: wait for the 5-min rule
        Restore-Screens
        Write-Log "Cover dismissed with Esc - timers restarted"
    }

    # Decide which rule applies
    $inBedLongEnough = (-not $bedRuleBlocked) -and ($null -ne $bedSince) -and (($now - $bedSince).TotalMinutes -ge $InBedMinutes)
    $mode = $null; $trigger = $false

    if ($chairState -eq $false) {
        $mode  = 'chair'
        $empty = ($now - $chairEmptySince).TotalMinutes
        $trigger = ($empty -ge $EmptyMinutes) -or (($bedState -eq $true) -and $inBedLongEnough -and ($empty -ge $InBedMinutes))
    } elseif ($null -eq $chairState) {
        if ($inBedLongEnough) {
            $mode = 'bed'; $trigger = $true
        } else {
            $mode = 'idle'; $trigger = ([NightScreen]::IdleSeconds() -ge $IdleFallbackMinutes * 60)
        }
    }

    if ($mode) {
        if (-not $darkActive) {
            if ($trigger) {
                Invoke-MonitorsOff
                $darkActive = $true
                $script:escKey.Pressed = $false
                $script:escKey.On()          # Esc now cancels, whether or not the cover is up
                if ($script:escKey.Registered) { Write-Log "Esc hotkey armed" }
                else { Write-Log "Esc hotkey NOT armed (error $($script:escKey.LastError))" }
                Write-Log "Screens off (rule: $mode)"
            }
        } else {
            $idle = [NightScreen]::IdleSeconds()
            if ($mode -eq 'idle') {
                # No sensor to say nobody's there, so input may be a real person.
                # Only re-blank after a full quiet minute (a jitter blip is followed by quiet).
                if ($idle -lt $CheckEverySeconds) { $needReblank = $true }
                elseif ($needReblank -and $idle -ge 60) { Invoke-MonitorsOff -Again; $needReblank = $false }
            } elseif ($idle -lt $CheckEverySeconds) {
                # Sensors say nobody's at the desk, so input = jitter.
                $wakes.Add($now)
                $cutoff = $now.AddMinutes(-$WakeWindowMinutes)
                $wakes.RemoveAll([Predicate[datetime]]{ param($t) $t -lt $cutoff }) | Out-Null
                if ($wakes.Count -ge $WakesBeforeOverlay -and $script:overlays.Count -eq 0) {
                    Show-Overlay
                    Write-Log "Screens keep waking - black cover on"
                }
                Invoke-MonitorsOff -Again
            }
        }
    }

    Write-ScreenState $(if ($darkActive -and -not $DryRun) { "dark" } else { "on" })

    # Wait for the next check while keeping the cover responsive
    $until = (Get-Date).AddSeconds($CheckEverySeconds)
    while ((Get-Date) -lt $until) {
        [System.Windows.Forms.Application]::DoEvents()
        if ($script:escKey.Pressed) { $script:escKey.Pressed = $false; $script:manualDismiss = $true }
        if ($script:manualDismiss) {                         # react to Esc right away
            Restore-Screens                                   # the hotkey swallows Esc, so wake the screens ourselves
            break
        }
        Start-Sleep -Milliseconds 200
    }
}
