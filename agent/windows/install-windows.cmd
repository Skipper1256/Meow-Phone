@echo off
rem Meow Phone agent: double-click to install. It asks for administrator rights, then starts the agent at every log on.
rem Options are passed on to install-windows.ps1:  install-windows.cmd -Uninstall   (or -NoStart, -AddDefenderExclusion)
cd /d "%~dp0"
if not exist "%~dp0install-windows.ps1" (
  echo install-windows.ps1 must be in the same folder as this file.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1" %*
if errorlevel 1 pause
