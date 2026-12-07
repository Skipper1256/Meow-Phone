# NightScreen settings. install-nightscreen.ps1 copies this to nightscreen.settings.ps1 the first time;
# edit that copy (updates never overwrite it), then restart the NightScreen task (or log off and on).
# Anything you leave out keeps its default from NightScreen.ps1.

# Chair / bed presence sensors (ESPHome boards with the web server on). Put the IP first and the
# .local name second. Leave as @() if you don't have one: NightScreen then uses keyboard/mouse idle time.
$ChairHosts          = @()   # e.g. @("192.168.1.142", "chair-sensor.local")
$BedHosts            = @()   # e.g. @("192.168.1.194", "mattress-sensor.local")

$EmptyMinutes        = 5     # chair empty this long -> screens off
$InBedMinutes        = 1     # in bed (and chair empty) this long -> screens off
$IdleFallbackMinutes = 10    # no sensors usable: no keyboard/mouse this long -> screens off
$NormalScreenMinutes = 12    # Windows' own screen timeout while you're around

$NtfyUrl             = ""    # e.g. "https://ntfy.sh/your-topic" for sensor offline / crash alerts; empty = off

# Monitor power over the cable (DDC/CI). Turn DDC/CI on in the monitor's menu.
$ControlMyMonitor    = ""            # empty = look next to NightScreen.ps1 and in C:\Tools
$DdcMonitors         = @("Primary")  # or names from ControlMyMonitor, e.g. "\\.\DISPLAY2\Monitor0"
$DdcOffValue         = 5             # 5 = power off, 4 = standby (try 4 if your monitor won't come back on by itself)
$DdcOnValue          = 1
