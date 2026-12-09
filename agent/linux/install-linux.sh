#!/bin/sh
# Meow Phone agent: set up on Linux (any common distro) and optionally start it at boot.
#
#   sudo ./install-linux.sh              install what's needed, start at boot as a service (root, so GPU tuning works)
#   sudo ./install-linux.sh --no-service install what's needed only; run it yourself with ./run-agent.sh
#        ./install-linux.sh --user       no root: start at log in as your user (no GPU tuning / overclocks)
#   sudo ./install-linux.sh --uninstall  remove the service (your config.json and logs stay)
#
# Works with: Ubuntu, Debian, Linux Mint, Pop!_OS, Zorin, elementary (apt) · Fedora, RHEL, Rocky, Alma, Nobara (dnf)
#             Arch, Manjaro, EndeavourOS, CachyOS, SteamOS dev mode (pacman) · openSUSE (zypper) · Alpine (apk) · Void (xbps)
# Start at boot: systemd (almost every distro), OpenRC (Alpine, Gentoo, Artix) or, without either, a cron @reboot entry.
#
# Python packages go into a private folder next to the agent (.venv), so nothing is installed into the system Python
# (newer Debian, Ubuntu, Fedora and Arch refuse system-wide pip installs anyway).
set -eu

DIR=$(cd "$(dirname "$0")" && pwd)
[ -f "$DIR/meowphone_agent.py" ] || DIR=$(cd "$DIR/.." && pwd)        # also works from the repo's agent/linux folder
[ -f "$DIR/meowphone_agent.py" ] || { echo "Put this script next to meowphone_agent.py"; exit 1; }
NAME=meow-phone-agent
MODE=service
case "${1:-}" in
  --no-service) MODE=none ;;
  --user) MODE=user ;;
  --uninstall) MODE=uninstall ;;
  ""|--service) ;;
  -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
  *) echo "Unknown option: $1 (see --help)"; exit 1 ;;
esac

say() { printf '\033[1;33m%s\033[0m\n' "$*"; }
ok()  { printf '\033[1;32m%s\033[0m\n' "$*"; }
is_root() { [ "$(id -u)" = 0 ]; }
SUDO=""; is_root || { command -v sudo >/dev/null 2>&1 && SUDO=sudo; }

# ---------------------------------------------------------------- uninstall
if [ "$MODE" = uninstall ]; then
  if command -v systemctl >/dev/null 2>&1; then
    $SUDO systemctl disable --now "$NAME" 2>/dev/null || true
    $SUDO rm -f "/etc/systemd/system/$NAME.service"; $SUDO systemctl daemon-reload 2>/dev/null || true
    systemctl --user disable --now "$NAME" 2>/dev/null || true; rm -f "$HOME/.config/systemd/user/$NAME.service"
  fi
  if [ -f "/etc/init.d/$NAME" ]; then $SUDO rc-update del "$NAME" default 2>/dev/null || true; $SUDO rm -f "/etc/init.d/$NAME"; fi
  if crontab -l 2>/dev/null | grep -q "$DIR/run-agent.sh"; then crontab -l | grep -v "$DIR/run-agent.sh" | crontab -; fi
  ok "Removed the start-at-boot entry. The agent's folder (with config.json) is untouched."; exit 0
fi

# ---------------------------------------------------------------- packages
. /etc/os-release 2>/dev/null || true
say "Linux: ${PRETTY_NAME:-unknown}"
if [ "$MODE" = user ] && ! is_root && [ -z "$SUDO" ]; then say "No sudo: skipping system packages (python3 must already be installed)"; PM=none
elif command -v apt-get >/dev/null 2>&1; then PM=apt
elif command -v dnf >/dev/null 2>&1; then PM=dnf
elif command -v yum >/dev/null 2>&1; then PM=yum
elif command -v pacman >/dev/null 2>&1; then PM=pacman
elif command -v zypper >/dev/null 2>&1; then PM=zypper
elif command -v apk >/dev/null 2>&1; then PM=apk
elif command -v xbps-install >/dev/null 2>&1; then PM=xbps
else PM=none; fi

need() {   # required packages (stop if they fail)
  case $PM in
    apt) $SUDO apt-get update -qq && $SUDO apt-get install -y python3 python3-venv ;;
    dnf|yum) $SUDO $PM install -y python3 ;;
    pacman) $SUDO pacman -Sy --needed --noconfirm python ;;
    zypper) $SUDO zypper --non-interactive install python3 ;;
    apk) $SUDO apk add python3 py3-pip ;;
    xbps) $SUDO xbps-install -Sy python3 ;;
    none) command -v python3 >/dev/null 2>&1 || { echo "Install Python 3.8+ with your package manager, then run this again"; exit 1; } ;;
  esac
}
want() {   # optional extras, one at a time (names differ by distro, and some aren't in every repo: that's fine)
  for p in "$@"; do
    case $PM in
      apt) $SUDO apt-get install -y "$p" ;;
      dnf|yum) $SUDO $PM install -y "$p" ;;
      pacman) $SUDO pacman -S --needed --noconfirm "$p" ;;
      zypper) $SUDO zypper --non-interactive install "$p" ;;
      apk) $SUDO apk add "$p" ;;
      xbps) $SUDO xbps-install -y "$p" ;;
      none) return 0 ;;
    esac >/dev/null 2>&1 && echo "  + $p" || echo "  - $p (not available here, skipped)"
  done
}
if command -v python3 >/dev/null 2>&1 && python3 -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 8))' 2>/dev/null; then
  ok "Python $(python3 -c 'import platform; print(platform.python_version())') is already installed"
else say "Installing Python ($PM)"; need; fi
say "Optional helpers: idle and full-screen detection on desktops, USB sensors"
case $PM in
  apt) want xprintidle x11-utils libhidapi-hidraw0 ;;
  dnf|yum) want xprintidle xprop hidapi ;;
  pacman) want xorg-xprop hidapi ;;                      # xprintidle is in the AUR: install it yourself if you want it
  zypper) want xprintidle xprop libhidapi-hidraw0 ;;
  apk) want xprop hidapi ;;
  xbps) want xprintidle xprop hidapi ;;
esac

# ---------------------------------------------------------------- NVIDIA: the agent reads the GPU through nvidia-smi
if grep -qs 0x10de /sys/bus/pci/devices/*/vendor && ! command -v nvidia-smi >/dev/null 2>&1; then
  say "NVIDIA card found, but nvidia-smi isn't installed (the agent needs it to see the GPU):"
  case $PM in
    dnf|yum) echo "  Fedora (RPM Fusion driver):  sudo dnf install xorg-x11-drv-nvidia-cuda" ;;
    apt) echo "  Ubuntu: install the NVIDIA driver (Software & Updates > Additional Drivers); Debian: sudo apt install nvidia-smi" ;;
    pacman) echo "  Arch: sudo pacman -S nvidia-utils" ;;
    zypper) echo "  openSUSE: sudo zypper install nvidia-compute-utils-G06" ;;
    *) echo "  Install your distro's NVIDIA driver utilities package" ;;
  esac
fi

# ---------------------------------------------------------------- private Python with the optional modules
PY=$(command -v python3)
if "$PY" -m venv "$DIR/.venv" >/dev/null 2>&1 || "$PY" -m venv --without-pip "$DIR/.venv" >/dev/null 2>&1; then
  VPY="$DIR/.venv/bin/python"
  "$VPY" -m pip --version >/dev/null 2>&1 || "$VPY" -m ensurepip >/dev/null 2>&1 || true
  if "$VPY" -m pip --version >/dev/null 2>&1; then
    say "Python modules (MQTT / Home Assistant, QR codes, QUADRO USB) into $DIR/.venv"
    for m in paho-mqtt qrcode hidapi; do "$VPY" -m pip install -q "$m" >/dev/null 2>&1 && echo "  + $m" || echo "  - $m (skipped)"; done
  fi
else
  VPY="$PY"; say "Couldn't make a private Python (.venv): using the system one, without the optional modules"
fi
# The folder may have come from root (sudo unzip): let the owner of the folder keep using it
OWNER=$(stat -c %U "$DIR" 2>/dev/null || echo root)
if is_root && [ "$OWNER" != root ]; then chown -R "$OWNER" "$DIR/.venv" 2>/dev/null || true; fi

cat > "$DIR/run-agent.sh" <<EOF
#!/bin/sh
# Starts the Meow Phone agent with its private Python. Extra options are passed on (e.g. --demo, --port 8787).
cd "$DIR" && exec "$VPY" "$DIR/meowphone_agent.py" "\$@"
EOF
chmod +x "$DIR/run-agent.sh"

# ---------------------------------------------------------------- firewall (home network only)
open_port() {
  if command -v ufw >/dev/null 2>&1 && $SUDO ufw status 2>/dev/null | grep -q "Status: active"; then
    for n in 192.168.0.0/16 10.0.0.0/8 172.16.0.0/12; do $SUDO ufw allow from "$n" to any port 8787 proto tcp >/dev/null; done
    ok "ufw: port 8787 open to your home network only"
  elif command -v firewall-cmd >/dev/null 2>&1 && $SUDO firewall-cmd --state >/dev/null 2>&1; then
    for n in 192.168.0.0/16 10.0.0.0/8 172.16.0.0/12; do
      $SUDO firewall-cmd --permanent --add-rich-rule="rule family=ipv4 source address=$n port port=8787 protocol=tcp accept" >/dev/null
    done; $SUDO firewall-cmd --reload >/dev/null; ok "firewalld: port 8787 open to your home network only"
  fi
}
[ "$MODE" != none ] && { is_root || [ -n "$SUDO" ]; } && open_port || true

# ---------------------------------------------------------------- start at boot / log in
# The services start /bin/sh run-agent.sh rather than the .venv's python directly: on Fedora, RHEL and other SELinux
# systems, systemd may not run a program that lives in a home folder (status=203/EXEC), but it can run /bin/sh.
case $MODE in
  service)
    is_root || { echo "Run with sudo to install the service (or use --user, or --no-service)"; exit 1; }
    if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
      cat > "/etc/systemd/system/$NAME.service" <<EOF
[Unit]
Description=Meow Phone agent (MEWC mining)
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$DIR
ExecStart=/bin/sh $DIR/run-agent.sh
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
      systemctl daemon-reload && systemctl enable --now "$NAME"
      ok "Started. It now starts at every boot.  Status: systemctl status $NAME   Log: journalctl -u $NAME -f"
    elif command -v rc-update >/dev/null 2>&1; then
      cat > "/etc/init.d/$NAME" <<EOF
#!/sbin/openrc-run
description="Meow Phone agent (MEWC mining)"
command="/bin/sh"
command_args="$DIR/run-agent.sh"
directory="$DIR"
supervisor=supervise-daemon
respawn_delay=10
depend() { need net; }
EOF
      chmod +x "/etc/init.d/$NAME"; rc-update add "$NAME" default; rc-service "$NAME" start
      ok "Started (OpenRC). It now starts at every boot.  Status: rc-service $NAME status"
    else
      ( crontab -l 2>/dev/null | grep -v "$DIR/run-agent.sh"; echo "@reboot $DIR/run-agent.sh >> $DIR/logs/boot.log 2>&1" ) | crontab -
      mkdir -p "$DIR/logs"; nohup "$DIR/run-agent.sh" >> "$DIR/logs/boot.log" 2>&1 &
      ok "Started. No systemd/OpenRC found, so root's crontab starts it at boot (@reboot)."
    fi ;;
  user)
    if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
      mkdir -p "$HOME/.config/systemd/user"
      cat > "$HOME/.config/systemd/user/$NAME.service" <<EOF
[Unit]
Description=Meow Phone agent (MEWC mining, no GPU tuning)

[Service]
WorkingDirectory=$DIR
ExecStart=/bin/sh $DIR/run-agent.sh
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
      systemctl --user daemon-reload && systemctl --user enable --now "$NAME"
      ok "Started as your user. It starts when you log in.  Log: journalctl --user -u $NAME -f"
      echo "Tip: to keep it running while you're logged out:  sudo loginctl enable-linger $(id -un)"
    else
      ( crontab -l 2>/dev/null | grep -v "$DIR/run-agent.sh"; echo "@reboot $DIR/run-agent.sh >> $DIR/logs/boot.log 2>&1" ) | crontab -
      mkdir -p "$DIR/logs"; nohup "$DIR/run-agent.sh" >> "$DIR/logs/boot.log" 2>&1 &
      ok "Started. Your crontab starts it at boot (@reboot)."
    fi ;;
  none) ok "Ready. Start it with:  $DIR/run-agent.sh     (as root, e.g. sudo, for GPU tuning)" ;;
esac

echo
echo "Phone app: open the agent's page, or get the pairing code with:  $DIR/run-agent.sh --print-token"
