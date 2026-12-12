#!/bin/sh
# Meow Phone agent: Linux installer (Fedora, Ubuntu, Debian, Mint, Pop!_OS, Arch, openSUSE, Rocky/Alma and more)
#
#   sudo ./install-linux.sh                install and start at every boot as a service (as root, so GPU tuning works)
#        ./install-linux.sh --user         no root: start when you log in, as your user (no GPU tuning / overclocks)
#   sudo ./install-linux.sh --no-service   set up this folder only; start it yourself with ./run-agent.sh
#   sudo ./install-linux.sh --uninstall    remove the service and firewall rule (the agent's folder and settings stay)
#        ./install-linux.sh --user --uninstall
#   --dir FOLDER                           install into FOLDER instead of the default
#
# The service runs the agent from /opt/meow-phone-agent (--user: ~/.local/share/meow-phone-agent). The files are
# copied there, so the unzipped download folder can be deleted afterwards.
# Run it again from a newer zip to update: settings (config.json), earnings and logs are kept.
# "Permission denied"? Run it through sh:  sudo sh install-linux.sh
# Everything it runs is written to install.log next to this script: send that file if something goes wrong.

set -u
umask 022

SVC=meow-phone-agent                    # don't call this NAME: /etc/os-release sets NAME too (the old installer's bug)
DESC="Meow Phone agent"
PORT_DEFAULT=8787
LAN_NETS="192.168.0.0/16 10.0.0.0/8 172.16.0.0/12"

HERE=$(cd "$(dirname "$0")" 2>/dev/null && pwd -P) || HERE=$(pwd -P)
SELF="$HERE/$(basename "$0")"
SRC=$HERE
[ -f "$SRC/meowphone_agent.py" ] || { [ -f "$HERE/../meowphone_agent.py" ] && SRC=$(cd "$HERE/.." && pwd -P); }

# ------------------------------------------------------------------------------------------------ output
if [ -t 1 ] && [ "${TERM:-dumb}" != dumb ]; then
  C_Y=$(printf '\033[1;33m'); C_G=$(printf '\033[1;32m'); C_R=$(printf '\033[1;31m'); C_0=$(printf '\033[0m')
else
  C_Y=; C_G=; C_R=; C_0=
fi
LOG=/dev/null
log()  { printf '%s\n' "$*" >> "$LOG" 2>/dev/null; }
step() { printf '\n%s%s%s\n' "$C_Y" "$*" "$C_0"; log ""; log "== $*"; }
ok()   { printf '%s%s%s\n' "$C_G" "$*" "$C_0"; log "OK: $*"; }
info() { printf '%s\n' "$*"; log "$*"; }
warn() { printf '%sWarning:%s %s\n' "$C_R" "$C_0" "$*" >&2; log "WARNING: $*"; }
die()  {
  printf '\n%sInstall failed:%s %s\n' "$C_R" "$C_0" "$*" >&2; log "FAILED: $*"
  [ "$LOG" != /dev/null ] && printf 'Everything the installer ran is in %s (send that file when asking for help).\n' "$LOG" >&2
  exit 1
}
run()  { log "\$ $*"; "$@" >> "$LOG" 2>&1; }            # run a command; its output goes to the log only
q()    { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }   # quote for sh
usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$SELF"; }
home_of() {
  h=$(getent passwd "$1" 2>/dev/null | cut -d: -f6)
  [ -n "$h" ] || h=$(awk -F: -v u="$1" '$1 == u { print $6 }' /etc/passwd 2>/dev/null)
  printf '%s' "$h"
}

# ------------------------------------------------------------------------------------------------ options
MODE=service; ACTION=install; DEST=
while [ $# -gt 0 ]; do
  case $1 in
    --service|--system) MODE=service ;;
    --user) MODE=user ;;
    --no-service|--here) MODE=none ;;
    --uninstall|--remove) ACTION=uninstall ;;
    --dir) [ $# -ge 2 ] || { echo "--dir needs a folder"; exit 1; }; DEST=$2; shift ;;
    --dir=*) DEST=${1#--dir=} ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1 (see ./install-linux.sh --help)"; exit 1 ;;
  esac
  shift
done
if [ -n "$DEST" ]; then case $DEST in /*) ;; *) DEST="$(pwd -P)/$DEST" ;; esac; fi
[ "$ACTION" = uninstall ] && [ "$MODE" = none ] && MODE=service

is_root() { [ "$(id -u)" -eq 0 ]; }
ELEV=
if ! is_root; then
  if command -v sudo >/dev/null 2>&1; then ELEV=sudo; elif command -v doas >/dev/null 2>&1; then ELEV=doas; fi
fi
AS_ROOT=$ELEV                                            # prefix for commands that need root ("" when we are root)

# The service (and removing it) needs root: ask for it now instead of failing halfway
if [ "$MODE" = service ] && ! is_root; then
  [ -n "$ELEV" ] || { echo "Run this as root (the service needs it), or use --user to install it for your user only."; exit 1; }
  set --
  [ "$ACTION" = uninstall ] && set -- --uninstall
  [ -n "$DEST" ] && set -- "$@" --dir "$DEST"
  echo "The service needs root: asking $ELEV for your password."
  exec $ELEV sh "$SELF" "$@"
fi
if [ "$MODE" = user ] && is_root; then
  echo "--user installs for the user who runs it: run it without sudo (or drop --user to install the root service)."; exit 1
fi

if [ "$ACTION" = install ] && [ ! -f "$SRC/meowphone_agent.py" ]; then
  echo "meowphone_agent.py isn't next to this script. Unzip meow-phone-agent-linux.zip and run the script from that folder."; exit 1
fi

# Where the agent lives
if [ -n "$DEST" ]; then T=$DEST
elif [ "$MODE" = service ]; then T=/opt/meow-phone-agent
elif [ "$MODE" = user ]; then T="${XDG_DATA_HOME:-$HOME/.local/share}/meow-phone-agent"
else T=$SRC; fi
[ "$T" = / ] || T=${T%/}
if [ "$MODE" != none ]; then
  case $T in /?*) ;; *) echo "The install folder must be a full path (now: $T)"; exit 1 ;; esac
  case $T in
    *[!A-Za-z0-9._/@+-]*) echo "Pick an install folder without spaces or special characters (now: $T), e.g. --dir /opt/meow-phone-agent"; exit 1 ;;
  esac
fi
VENV="$T/.venv"

# Log file: next to this script, or a private temp file if this folder isn't writable
LOG="$HERE/install.log"
if ! { : > "$LOG"; } 2>/dev/null; then LOG=$(mktemp "${TMPDIR:-/tmp}/meow-phone-install.XXXXXX" 2>/dev/null) || LOG=/dev/null; fi
if is_root && [ -n "${SUDO_UID:-}" ] && [ "$LOG" != /dev/null ]; then chown "$SUDO_UID" "$LOG" 2>/dev/null; fi

OS_PRETTY=; OS_IDS=
if [ -r /etc/os-release ]; then          # read in a subshell: it sets NAME, ID, VERSION... which must not leak in here
  OS_PRETTY=$( . /etc/os-release 2>/dev/null; printf '%s' "${PRETTY_NAME:-${NAME:-}}" )
  OS_IDS=$( . /etc/os-release 2>/dev/null; printf '%s %s' "${ID:-}" "${ID_LIKE:-}" )
fi
[ -n "$OS_PRETTY" ] || OS_PRETTY="$(uname -s) (unknown distribution)"
IMMUTABLE=; [ -e /run/ostree-booted ] && IMMUTABLE=1        # Fedora Silverblue/Kinoite, Bazzite, Bluefin: no dnf install

if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then INIT=systemd
elif command -v rc-update >/dev/null 2>&1 && command -v openrc-run >/dev/null 2>&1; then INIT=openrc
else INIT=none; fi

SELINUX=
command -v getenforce >/dev/null 2>&1 && SELINUX=$(getenforce 2>/dev/null)

{
  echo "Meow Phone agent installer, $(date 2>/dev/null)"
  echo "action=$ACTION mode=$MODE source=$SRC target=$T"
  echo "os=$OS_PRETTY ($OS_IDS) kernel=$(uname -r) arch=$(uname -m) init=$INIT selinux=${SELINUX:-none} immutable=${IMMUTABLE:-no}"
  echo "user=$(id -un 2>/dev/null) uid=$(id -u) sudo_user=${SUDO_USER:-} sh=$(readlink /proc/$$/exe 2>/dev/null)"
} >> "$LOG" 2>/dev/null

PORT=$PORT_DEFAULT
read_port() {     # the agent's port from config.json (8787 when there's none yet)
  p=
  if [ -f "$T/config.json" ]; then
    for py in "$VENV/bin/python" python3; do
      p=$("$py" -c 'import json, sys; print(int(json.load(open(sys.argv[1], encoding="utf-8-sig")).get("port") or 0))' \
          "$T/config.json" 2>/dev/null) && break
    done
  fi
  case $p in ''|0|*[!0-9]*) p=$PORT_DEFAULT ;; esac
  PORT=$p
}

# ------------------------------------------------------------------------------------------------ services
# The old installer loaded /etc/os-release, whose NAME replaced its service name: it made "Ubuntu.service",
# "Fedora Linux.service" (not a valid name, so the install stopped there), "/etc/init.d/Alpine Linux"... Find those.
old_units() {     # old_units DIR : unit files in DIR made for the agent, other than ours
  for f in "$1"/*.service; do
    [ -f "$f" ] || continue
    [ "$(basename "$f")" = "$SVC.service" ] && continue
    grep -q '^Description=Meow Phone agent' "$f" 2>/dev/null && printf '%s\n' "$f"
  done
}

remove_unit_files() {   # remove_unit_files DIR [--user] < list of unit files
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    u=$(basename "$f")
    if [ "${2:-}" = --user ]; then run systemctl --user disable --now "$u"; else run systemctl disable --now "$u"; fi
    rm -f "$f"
    for l in "$1"/*.wants/"$u"; do [ -L "$l" ] && rm -f "$l"; done
    info "  removed the old service file $f"
  done
}

clean_crontab() {       # @reboot lines from the old installer or from the cron fallback
  command -v crontab >/dev/null 2>&1 || return 0
  cur=$(crontab -l 2>/dev/null) || return 0
  printf '%s\n' "$cur" | grep -q -e 'run-agent\.sh' -e 'meowphone_agent\.py' || return 0
  printf '%s\n' "$cur" | grep -v -e 'run-agent\.sh' -e 'meowphone_agent\.py' | crontab - &&
    info "  removed the @reboot line from $(id -un)'s crontab"
}

remove_old_system() {   # leftovers of the old installer, whatever they were called
  if command -v systemctl >/dev/null 2>&1; then
    old=$(old_units /etc/systemd/system)
    if [ -n "$old" ]; then
      printf '%s\n' "$old" | remove_unit_files /etc/systemd/system
      run systemctl daemon-reload
    fi
  fi
  for f in /etc/init.d/*; do
    [ -f "$f" ] && [ "$(basename "$f")" != "$SVC" ] && grep -q 'Meow Phone agent' "$f" 2>/dev/null || continue
    n=$(basename "$f")
    run rc-service "$n" stop; run rc-update del "$n" default; rm -f "$f"; info "  removed the old OpenRC service $f"
  done
  clean_crontab
}

remove_system_service() {
  if command -v systemctl >/dev/null 2>&1 && [ -f "/etc/systemd/system/$SVC.service" ]; then
    run systemctl disable --now "$SVC"; rm -f "/etc/systemd/system/$SVC.service"; run systemctl daemon-reload
    info "  removed the $SVC service"
  fi
  if [ -f "/etc/init.d/$SVC" ]; then
    run rc-service "$SVC" stop; run rc-update del "$SVC" default; rm -f "/etc/init.d/$SVC"; info "  removed the $SVC OpenRC service"
  fi
  remove_old_system
}

remove_user_service() {
  d="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  if [ -d "$d" ] && command -v systemctl >/dev/null 2>&1; then
    if [ -f "$d/$SVC.service" ]; then
      run systemctl --user disable --now "$SVC"; rm -f "$d/$SVC.service"; info "  removed the $SVC user service"
    fi
    old_units "$d" | remove_unit_files "$d" --user
    run systemctl --user daemon-reload
  fi
  clean_crontab
}

user_service_of() {     # does USER have a --user install? (checked from a root install)
  [ -n "${1:-}" ] || return 1
  grep -qs '^Description=Meow Phone agent' "$(home_of "$1")/.config/systemd/user/"*.service
}

other_agent() {   # PID and command line of another running copy of the agent, if any
  for d in /proc/[0-9]*; do
    c=$(tr '\0' ' ' < "$d/cmdline" 2>/dev/null) || continue
    case $c in *python*meowphone_agent.py*) printf '%s  %s\n' "${d#/proc/}" "$c"; return 0 ;; esac
  done
  return 1
}

# ------------------------------------------------------------------------------------------------ firewall
firewalld_on() { command -v firewall-cmd >/dev/null 2>&1 && $AS_ROOT firewall-cmd --state >/dev/null 2>&1; }
ufw_on()       { command -v ufw >/dev/null 2>&1 && $AS_ROOT ufw status 2>/dev/null | grep -q 'Status: active'; }
rich_rule()    { printf 'rule family="ipv4" source address="%s" port port="%s" protocol="tcp" accept' "$1" "$2"; }

open_port() {
  if firewalld_on; then
    zones=$($AS_ROOT firewall-cmd --get-active-zones 2>/dev/null | awk '/^[^ \t]/ { print $1 }')
    [ -n "$zones" ] || zones=$($AS_ROOT firewall-cmd --get-default-zone 2>/dev/null)
    for z in $zones; do
      for n in $LAN_NETS; do run $AS_ROOT firewall-cmd --permanent --zone="$z" --add-rich-rule="$(rich_rule "$n" "$PORT")"; done
    done
    if run $AS_ROOT firewall-cmd --reload; then ok "firewalld (zone $(echo $zones)): port $PORT open to your home network only"
    else warn "couldn't open port $PORT in firewalld: the phone may not reach the agent (see $LOG)"; fi
  elif ufw_on; then
    for n in $LAN_NETS; do run $AS_ROOT ufw allow from "$n" to any port "$PORT" proto tcp; done
    ok "ufw: port $PORT open to your home network only"
  else
    info "No firewalld or ufw running: nothing to open"
  fi
}

close_port() {
  if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    for z in $(firewall-cmd --get-zones 2>/dev/null); do
      for n in $LAN_NETS; do
        firewall-cmd --permanent --zone="$z" --query-rich-rule="$(rich_rule "$n" "$PORT")" >/dev/null 2>&1 &&
          run firewall-cmd --permanent --zone="$z" --remove-rich-rule="$(rich_rule "$n" "$PORT")"
      done
    done
    run firewall-cmd --reload && info "  closed port $PORT in firewalld"
  fi
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "^$PORT/tcp"; then
    for n in $LAN_NETS; do run ufw delete allow from "$n" to any port "$PORT" proto tcp; done
    info "  closed port $PORT in ufw"
  fi
}

# ================================================================================================ uninstall
if [ "$ACTION" = uninstall ]; then
  read_port
  if [ "$MODE" = user ]; then
    step "Removing the Meow Phone agent user service"
    remove_user_service
    ok "Done. The agent's folder ($T, with config.json) is still there: delete it yourself if you don't need it."
    if still=$(other_agent); then info "A copy of the agent is still running (started by hand?): $still"; info "  Stop it with:  kill ${still%% *}"; fi
  else
    step "Removing the Meow Phone agent service"
    remove_system_service
    close_port
    ok "Done. The agent's folder ($T, with config.json) is still there. To delete it too:  sudo rm -rf $(q "$T")"
    if still=$(other_agent); then info "A copy of the agent is still running (started by hand?): $still"; info "  Stop it with:  sudo kill ${still%% *}"; fi
    if user_service_of "${SUDO_USER:-}"; then
      info "You also have the --user version: remove it with  ./install-linux.sh --user --uninstall  (without sudo)"
    fi
  fi
  exit 0
fi

# ================================================================================================ install
printf '%sMeow Phone agent installer%s  (%s)\n' "$C_Y" "$C_0" "$OS_PRETTY"
info "Agent folder: $T"
[ "$LOG" != /dev/null ] && info "Log: $LOG"

# ------------------------------------------------------------------------------------------------ packages
PM=none
if [ -n "$IMMUTABLE" ]; then
  info "Image-based system (Silverblue, Kinoite, Bazzite...): system packages are left alone"
elif ! is_root && [ -z "$ELEV" ]; then
  info "No sudo: system packages are left alone"
elif command -v apt-get >/dev/null 2>&1; then PM=apt
elif command -v dnf >/dev/null 2>&1; then PM=dnf
elif command -v yum >/dev/null 2>&1; then PM=yum
elif command -v pacman >/dev/null 2>&1; then PM=pacman
elif command -v zypper >/dev/null 2>&1; then PM=zypper
elif command -v apk >/dev/null 2>&1; then PM=apk
elif command -v xbps-install >/dev/null 2>&1; then PM=xbps
fi
log "package manager: $PM"

APT_UPDATED=
pm_install() {    # pm_install PACKAGE... (one transaction)
  case $PM in
    apt)
      [ -n "$APT_UPDATED" ] || { run $AS_ROOT apt-get -o DPkg::Lock::Timeout=120 update; APT_UPDATED=1; }
      run $AS_ROOT env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 install -y --no-install-recommends "$@" ;;
    dnf|yum) run $AS_ROOT "$PM" install -y "$@" ;;
    pacman) run $AS_ROOT pacman -S --needed --noconfirm "$@" ;;
    zypper) run $AS_ROOT zypper --non-interactive install --no-recommends "$@" ;;
    apk) run $AS_ROOT apk add "$@" ;;
    xbps) run $AS_ROOT xbps-install -Sy "$@" ;;
    *) return 1 ;;
  esac
}
want() {          # optional packages, one at a time (names differ by distro, and some aren't in every repo)
  for p in "$@"; do
    if pm_install "$p"; then info "  + $p"; else info "  - $p (not available here, skipped)"; fi
  done
}

# ---- Python 3.8 or newer (the agent itself needs nothing else)
PY=
find_python() {
  for c in python3 python3.16 python3.15 python3.14 python3.13 python3.12 python3.11 python3.10 python3.9 python3.8; do
    if [ -x "/usr/bin/$c" ]; then p="/usr/bin/$c"; else p=$(command -v "$c" 2>/dev/null) || continue; fi
    if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then PY=$p; return 0; fi
  done
  return 1
}
step "Python"
if ! find_python; then
  info "Installing Python 3 ($PM)..."
  case $PM in
    apt) pm_install python3 python3-venv ;;
    dnf|yum) pm_install python3; find_python || pm_install python3.11 || pm_install python39 ;;
    pacman) pm_install python ;;
    zypper) pm_install python3; find_python || pm_install python311 ;;
    apk) pm_install python3 ;;
    xbps) pm_install python3 ;;
  esac
  find_python || die "Python 3.8 or newer is needed and couldn't be installed. Install it with your package manager, then run this again."
fi
PYV=$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
ok "Python $PYV ($PY)"
# Debian, Ubuntu and Mint keep venv/pip in a separate package
if [ "$PM" = apt ] && ! "$PY" -c 'import ensurepip' >/dev/null 2>&1; then
  info "Installing python3-venv..."
  pm_install python3-venv || pm_install "python$PYV-venv" || true
fi

# ---- Optional helpers (not for --user: that mode shouldn't need sudo)
if [ "$PM" != none ] && [ "$MODE" != user ]; then
  step "Optional helpers (can take a minute)"
  if [ -d /usr/share/xsessions ] || [ -d /usr/share/wayland-sessions ]; then   # a desktop: idle and full-screen game detection
    command -v xprop >/dev/null 2>&1 || case $PM in
      apt) want x11-utils ;; pacman) want xorg-xprop ;; *) want xprop ;; esac
    command -v xprintidle >/dev/null 2>&1 || case $PM in
      apt|dnf|yum|zypper|xbps) want xprintidle ;; esac       # Arch: in the AUR only
  fi
  command -v lspci >/dev/null 2>&1 || want pciutils           # AMD card names
  case $PM in                                                  # Aquacomputer QUADRO over USB
    apt|zypper) want libhidapi-hidraw0 ;; *) want hidapi ;;
  esac
fi

# ---- NVIDIA: the agent reads the GPU through nvidia-smi
if grep -qs 0x10de /sys/bus/pci/devices/*/vendor && ! command -v nvidia-smi >/dev/null 2>&1; then
  warn "an NVIDIA card is installed but nvidia-smi isn't, and the agent needs it to see the GPU:"
  case " $OS_IDS " in
    *" fedora "*|*" rhel "*|*" centos "*) info "  Fedora: enable RPM Fusion, then  sudo dnf install akmod-nvidia xorg-x11-drv-nvidia-cuda  (and reboot)" ;;
    *" ubuntu "*) info "  Ubuntu: Software & Updates > Additional Drivers (or  sudo ubuntu-drivers install), then reboot" ;;
    *" debian "*) info "  Debian: sudo apt install nvidia-driver nvidia-smi  (non-free repo), then reboot" ;;
    *" arch "*) info "  Arch: sudo pacman -S nvidia-utils" ;;
    *suse*) info "  openSUSE: sudo zypper install nvidia-compute-utils-G06" ;;
    *) info "  Install your distribution's NVIDIA driver and its nvidia-smi tool" ;;
  esac
fi

# ------------------------------------------------------------------------------------------------ an older copy?
if [ "$MODE" = user ] && [ -f "/etc/systemd/system/$SVC.service" ]; then
  die "the root service is already installed. Keep it, or remove it first with  sudo ./install-linux.sh --uninstall"
fi
step "Earlier installs"
case $MODE in
  service)
    remove_system_service
    if user_service_of "${SUDO_USER:-}"; then
      warn "you also installed it with --user: remove that with  ./install-linux.sh --user --uninstall  (without sudo), or both will want the same port"
    fi ;;
  user) remove_user_service ;;
  none) if is_root; then remove_old_system; fi ;;
esac
info "Checked"

# ------------------------------------------------------------------------------------------------ files
build_of() { cat "$1/build.txt" 2>/dev/null | tr -cd '0-9'; }
if [ "$T" != "$SRC" ]; then
  step "Copying the agent to $T"
  mkdir -p "$T" || die "couldn't create $T"
  new_build=$(build_of "$SRC"); old_build=$(build_of "$T")
  if [ -f "$T/meowphone_agent.py" ] && [ -n "$old_build" ] && [ "${new_build:-0}" -lt "$old_build" ]; then
    warn "$T already has a newer agent (build $old_build; this zip is build ${new_build:-0}): keeping the newer one"
  else
    { cp "$SRC/meowphone_agent.py" "$T/meowphone_agent.py.new" && mv -f "$T/meowphone_agent.py.new" "$T/meowphone_agent.py"; } ||
      die "couldn't copy meowphone_agent.py to $T"
    { rm -rf "$T/ui.new" && cp -R "$SRC/ui" "$T/ui.new" && rm -rf "$T/ui" && mv "$T/ui.new" "$T/ui"; } || die "couldn't copy ui/ to $T"
    for f in config.example.json build.txt repo.txt; do [ -f "$SRC/$f" ] && cp "$SRC/$f" "$T/$f"; done
  fi
  if [ "$SELF" != "$T/install-linux.sh" ]; then cp "$SELF" "$T/install-linux.sh" && chmod 755 "$T/install-linux.sh"; fi
  # The old installer ran the agent in the download folder: bring its settings, earnings and backups along
  if [ ! -f "$T/config.json" ] && [ -f "$SRC/config.json" ]; then
    for f in config.json state.json earnings.json oc_results.json lookup_cache.json lookup_raw.json; do
      [ -f "$SRC/$f" ] && cp "$SRC/$f" "$T/$f"
    done
    [ -d "$SRC/backups" ] && cp -R "$SRC/backups" "$T/"
    info "Brought your settings over from $SRC/config.json"
  fi
  if is_root && command -v restorecon >/dev/null 2>&1; then run restorecon -R "$T"; fi   # SELinux labels (Fedora)
  ok "Copied"
fi

# ------------------------------------------------------------------------------------------------ private Python
step "Python modules (MQTT / Home Assistant, QR codes, QUADRO USB)"
VPY="$VENV/bin/python"
make_venv() {
  if [ -x "$VPY" ] && [ "$("$VPY" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)" = "$PYV" ]; then return 0; fi
  rm -rf "$VENV"
  if run "$PY" -m venv "$VENV" && "$VPY" -m pip --version >/dev/null 2>&1; then return 0; fi
  rm -rf "$VENV"
  run "$PY" -m venv --without-pip "$VENV" && [ -x "$VPY" ] && return 0
  rm -rf "$VENV"; return 1
}
if make_venv; then
  if "$VPY" -m pip --version >/dev/null 2>&1; then
    NOPIP=
    for m in paho-mqtt:paho.mqtt.client qrcode:qrcode hidapi:hid; do
      pkg=${m%%:*}; mod=${m#*:}
      if "$VPY" -c "import $mod" >/dev/null 2>&1; then info "  = $pkg (already there)"
      elif [ -n "$NOPIP" ]; then info "  - $pkg (skipped)"
      elif run env PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore "$VPY" -m pip install --timeout 15 --retries 1 "$pkg"; then
        info "  + $pkg"
      else
        info "  - $pkg (skipped: no internet, or no build for this system)"
        [ "$pkg" = paho-mqtt ] && NOPIP=1                    # a pure-Python package failed: pip can't reach PyPI
      fi
    done
  else
    info "  pip isn't available for this Python: the agent runs without the optional modules"
  fi
else
  VPY=$PY
  warn "couldn't make a private Python in $VENV: using $PY without the optional modules"
fi

rm -f "$T/run-agent.sh"
cat > "$T/run-agent.sh" <<EOF || die "couldn't write $T/run-agent.sh"
#!/bin/sh
# Starts the Meow Phone agent with its private Python. Options are passed on, e.g. --demo or --print-token.
cd $(q "$T") || exit 1
exec $(q "$VPY") $(q "$T/meowphone_agent.py") "\$@"
EOF
chmod 755 "$T/run-agent.sh"

# ------------------------------------------------------------------------------------------------ settings
# Making config.json now (with its access token) lets the installer show the pairing code at the end.
# It holds the token and any passwords you enter: only its owner may read it.
if [ ! -f "$T/config.json" ]; then
  ( umask 077; cd "$T" && "$VPY" "$T/meowphone_agent.py" --print-token ) > /dev/null 2>> "$LOG" ||
    die "the agent couldn't start to create its config.json (see $LOG)"
fi
chmod 600 "$T/config.json" 2>/dev/null
read_port

# In-place setup run with sudo: give the folder's owner back what root just made in it
if [ "$MODE" = none ] && is_root; then
  owner=$(stat -c %u "$T" 2>/dev/null || echo 0)
  if [ "$owner" != 0 ]; then
    for f in "$VENV" "$T/run-agent.sh" "$T/config.json" "$T/logs" "$LOG"; do [ -e "$f" ] && chown -R "$owner" "$f"; done
  fi
fi

# ------------------------------------------------------------------------------------------------ firewall
if [ "$MODE" != user ]; then
  if is_root || [ -n "$ELEV" ]; then step "Firewall"; open_port; fi
elif command -v firewall-cmd >/dev/null 2>&1 || command -v ufw >/dev/null 2>&1; then
  info "If your phone can't reach the agent, open port $PORT to your home network:"
  if command -v firewall-cmd >/dev/null 2>&1; then
    info "  sudo firewall-cmd --permanent --add-rich-rule='$(rich_rule 192.168.0.0/16 "$PORT")' && sudo firewall-cmd --reload"
  else
    info "  sudo ufw allow from 192.168.0.0/16 to any port $PORT proto tcp"
  fi
fi

# ------------------------------------------------------------------------------------------------ start at boot / log in
probe() {         # is something accepting connections on the agent's port?
  "$VPY" -c 'import socket, sys
s = socket.socket(); s.settimeout(1)
sys.exit(0 if s.connect_ex(("127.0.0.1", int(sys.argv[1]))) == 0 else 1)' "$PORT" 2>/dev/null
}
BUSY=
if probe; then
  BUSY=$(other_agent || echo "another program")
  warn "port $PORT is already in use by: $BUSY"
  if [ "$MODE" = none ]; then info "  Stop that one (or use another port: ./run-agent.sh --port 8788) before starting this copy."
  else info "  Stop that one (Ctrl+C in its window, or sudo kill <PID>). The service retries every 10 s and takes over by itself."; fi
fi

wait_ready() {    # up to 30 s for the agent to answer on its port
  i=0
  while [ $i -lt 30 ]; do
    probe && return 0
    sleep 1; i=$((i + 1))
  done
  return 1
}
restarts() { systemctl $1 show -p NRestarts "$SVC" 2>/dev/null | sed -n 's/^NRestarts=//p'; }
fail_service() {  # fail_service [--user]: show why, then stop
  printf '\n' >&2
  if [ "${1:-}" = --user ]; then
    systemctl --user status "$SVC" --no-pager -l 2>&1 | head -n 15 >&2
    journalctl --user -u "$SVC" -n 40 --no-pager 2>&1 | tee -a "$LOG" >&2
  else
    systemctl status "$SVC" --no-pager -l 2>&1 | head -n 15 >&2
    journalctl -u "$SVC" -n 40 --no-pager 2>&1 | tee -a "$LOG" >&2
    if [ "$SELINUX" = Enforcing ]; then
      info "SELinux is on: if the log shows 'Permission denied', run  sudo ausearch -m avc -ts recent" >&2
      (ausearch -m avc -ts recent 2>/dev/null | tail -n 20) >> "$LOG" 2>&1
    fi
  fi
  die "the service was installed but the agent didn't start (its log is above)"
}
check_systemd() { # check_systemd [--user]: running, answering, and not crash-looping?
  [ -n "$BUSY" ] && return 0
  wait_ready || fail_service ${1:-}
  sleep 3
  systemctl ${1:-} is-active --quiet "$SVC" && [ "$(restarts "${1:-}")" = 0 ] || fail_service ${1:-}
}
cron_boot() {     # cron_boot WHO: the fallback without systemd/OpenRC
  command -v crontab >/dev/null 2>&1 || die "no systemd, OpenRC or cron found: start $T/run-agent.sh from your init system yourself"
  mkdir -p "$T/logs"
  ( crontab -l 2>/dev/null | grep -v -e 'run-agent\.sh' -e 'meowphone_agent\.py'
    echo "@reboot $T/run-agent.sh >> $T/logs/boot.log 2>&1" ) | crontab - || die "couldn't add the @reboot line to $1 crontab"
  ( umask 077; cd "$T" && nohup "$T/run-agent.sh" >> "$T/logs/boot.log" 2>&1 & )
  if [ -z "$BUSY" ]; then wait_ready || die "the agent didn't start: see $T/logs/boot.log"; fi
}

STARTED=
case $MODE in
  service)
    step "Service (starts at every boot, as root)"
    if [ "$INIT" = systemd ]; then
      cat > "/etc/systemd/system/$SVC.service" <<EOF || die "couldn't write /etc/systemd/system/$SVC.service"
[Unit]
Description=$DESC (MEWC mining)
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$T
ExecStart=$VPY $T/meowphone_agent.py
Environment=PYTHONUNBUFFERED=1
UMask=0077
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
      if command -v restorecon >/dev/null 2>&1; then run restorecon "/etc/systemd/system/$SVC.service"; fi
      run systemctl daemon-reload || die "systemctl daemon-reload failed"
      run systemctl enable "$SVC" || die "couldn't enable the $SVC service"
      run systemctl restart "$SVC" || fail_service
      check_systemd
      if [ -n "$BUSY" ]; then ok "Installed: it starts at every boot, and takes over port $PORT once the other copy stops."
      else ok "Running, and it starts at every boot."; fi
      info "  Status: systemctl status $SVC     Log: journalctl -u $SVC -f"
    elif [ "$INIT" = openrc ]; then
      mkdir -p "$T/logs"
      cat > "/etc/init.d/$SVC" <<EOF || die "couldn't write /etc/init.d/$SVC"
#!/sbin/openrc-run
description="$DESC (MEWC mining)"
command="$VPY"
command_args="$T/meowphone_agent.py"
directory="$T"
supervisor=supervise-daemon
respawn_delay=10
respawn_max=0
umask=077
output_log="$T/logs/service.log"
error_log="$T/logs/service.log"
depend() { need net; after firewall; }
EOF
      chmod 755 "/etc/init.d/$SVC"
      run rc-update add "$SVC" default || die "couldn't add the $SVC service"
      run rc-service "$SVC" restart || die "couldn't start the $SVC service (see $T/logs/service.log)"
      if [ -z "$BUSY" ]; then wait_ready || die "the agent didn't start: see $T/logs/service.log"; fi
      ok "Running (OpenRC), and it starts at every boot."
      info "  Status: rc-service $SVC status     Log: $T/logs/service.log"
    else
      cron_boot "root's"
      ok "Running. No systemd or OpenRC here, so root's crontab starts it at boot (@reboot)."
    fi
    STARTED=1 ;;
  user)
    step "User service (starts when you log in)"
    if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
      d="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
      mkdir -p "$d"
      cat > "$d/$SVC.service" <<EOF || die "couldn't write $d/$SVC.service"
[Unit]
Description=$DESC (MEWC mining, no GPU tuning)

[Service]
Type=simple
WorkingDirectory=$T
ExecStart=$VPY $T/meowphone_agent.py
Environment=PYTHONUNBUFFERED=1
UMask=0077
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
      run systemctl --user daemon-reload || die "systemctl --user daemon-reload failed"
      run systemctl --user enable "$SVC" || die "couldn't enable the $SVC user service"
      run systemctl --user restart "$SVC" || fail_service --user
      check_systemd --user
      if [ -n "$BUSY" ]; then ok "Installed: it starts when you log in, and takes over port $PORT once the other copy stops."
      else ok "Running as $(id -un), and it starts when you log in."; fi
      info "  Status: systemctl --user status $SVC     Log: journalctl --user -u $SVC -f"
      info "  To keep it running while you're logged out:  sudo loginctl enable-linger $(id -un)"
    else
      cron_boot "your"
      ok "Running. Your crontab starts it at boot (@reboot)."
    fi
    STARTED=1 ;;
  none)
    step "Ready"
    info "Start it with:  $T/run-agent.sh        (with sudo for GPU tuning and overclocks)"
    info "Try it without a miner:  $T/run-agent.sh --demo" ;;
esac

# ------------------------------------------------------------------------------------------------ pairing
if [ -n "$STARTED" ]; then
  step "Connect your phone"
  "$VPY" - "$T/config.json" <<'EOF' 2>> "$LOG" || info "Get the access token with:  sudo $T/run-agent.sh --print-token"
import json, socket, sys, urllib.parse
cfg = json.load(open(sys.argv[1], encoding="utf-8-sig"))
port, token, name = int(cfg.get("port") or 8787), cfg.get("token", ""), cfg.get("rig_name") or "My rig"
ip = "127.0.0.1"
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("10.255.255.255", 1)); ip = s.getsockname()[0]; s.close()
except Exception:
    pass
link = "http://%s:%s/?pair=%s&name=%s" % (ip, port, token, urllib.parse.quote(name))
print("  Dashboard:     http://%s:%s" % (ip, port))
print("  Access token:  %s" % token)
try:
    import qrcode
    q = qrcode.QRCode(border=1); q.add_data(link); q.make(fit=True)
    print("\n  Scan with the Meow Phone app (or any phone camera):\n")
    q.print_ascii(invert=True)
except Exception:
    print("  Pairing page:  http://127.0.0.1:%s/pair  (open it in a browser on this PC)" % port)
print("  Pairing link:  %s" % link)
EOF
  info ""
  info "Settings, logs and earnings are in $T"
  if [ "$MODE" = user ]; then info "Remove it with:  $T/install-linux.sh --user --uninstall"
  else info "Remove it with:  sudo $T/install-linux.sh --uninstall"; fi
fi
log "finished OK"
exit 0
