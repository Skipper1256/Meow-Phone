#!/usr/bin/env python3
"""
Meow Phone agent: runs on the mining PC (Windows or Linux) and exposes a small web API + dashboard.

  * starts / stops the MeowPow GPU miner (SRBMiner-MULTI, meowpowminer, or any custom command)
  * solo mining: if the miner isn't pointed at a pool, starts your Meowcoin node (meowcoind) and a solo stratum first
  * overclocks at startup: SRBMiner's own --gpu-* flags, or nvidia-smi (power limit + clock locks) for other miners
  * reads the GPU through nvidia-smi (temps, power, clocks, fan, utilisation)
  * earnings estimates for ASICs you enter by hand: scrypt (LTC + DOGE + MEWC merged) and SHA-256 paid out in MEWC via zpool
  * reads watercooling sensors: Aquacomputer QUADRO/OCTO/D5 via Linux hwmon, HWiNFO (Windows) or aquasuite XML export
  * safety cutoffs (GPU temp, coolant temp, flow, pump RPM), auto mode (schedule / profit / blocking apps / MQTT)
  * solo (node + wallet RPC) and pool earnings, network stats, prices (Coinbase + Kraken + CoinGecko; MEWC from nonkyc.io), Ontario TOU power cost
  * ntfy push alerts and Home Assistant MQTT discovery

Only the Python standard library is required. paho-mqtt is optional (for MQTT / Home Assistant).
Run:  python meowphone_agent.py            (creates config.json next to this file on first run)
      python meowphone_agent.py --demo     (simulated rig, to try the dashboard without hardware)
"""
import argparse, base64, collections, copy, datetime as dt, glob, hashlib, hmac, json, math, os, platform, random, re
import secrets, shlex, shutil, socket, subprocess, sys, threading, time, traceback, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IS_WIN = platform.system() == "Windows"
FROZEN = getattr(sys, "frozen", False)
BASE_DIR = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
RES_DIR = getattr(sys, "_MEIPASS", BASE_DIR)

def _build_number():
    """GitHub Actions writes the run number to build.txt; 0 for a copy that wasn't built there."""
    for d in (RES_DIR, BASE_DIR):
        try: return int(open(os.path.join(d, "build.txt")).read().strip())
        except Exception: pass
    return 0
BUILD = _build_number()

def _built_repo():
    """GitHub Actions writes the repo it was built from to repo.txt, so updates come from there unless set in settings."""
    for d in (RES_DIR, BASE_DIR):
        try: return open(os.path.join(d, "repo.txt")).read().strip()
        except Exception: pass
    return ""
BUILT_REPO = _built_repo()
VERSION = "0.%d-beta" % BUILD
NO_WINDOW = 0x08000000 if IS_WIN else 0
NEW_GROUP = 0x00000200 if IS_WIN else 0

def is_admin():
    """Windows: running as administrator? Linux: root? Overclocking and clock resets need it."""
    try:
        if IS_WIN:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        return os.geteuid() == 0
    except Exception:
        return True

NEW_CONSOLE = 0x00000010 if IS_WIN else 0
LOG_DIR = os.path.join(BASE_DIR, "logs")

def spawn(cmd, show=False):
    """Start a program. Hidden: output is captured for the app. show=True (Windows): it gets its own window like a
    normal double-click, and the app reads its log file instead. Returns (Popen, captured)."""
    cwd = os.path.dirname(cmd[0]) or None
    if show and IS_WIN:
        return subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, creationflags=NEW_CONSOLE), False
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=cwd,
                            creationflags=miner_flags(), bufsize=1, text=True, encoding="utf-8", errors="replace"), True

def tail_file(path, lines, proc, from_end=True):
    """Copy new lines of a log file into `lines` while `proc` runs (for programs shown in their own window)."""
    f, t0 = None, time.time()
    while proc.poll() is None:
        try:
            if f is None:
                if not os.path.exists(path): time.sleep(1); continue
                f = open(path, encoding="utf-8", errors="replace")
                if from_end and os.path.getmtime(path) < t0: f.seek(0, 2)
            line = f.readline()
            if not line: time.sleep(0.5); continue
            line = ANSI.sub("", line.rstrip())
            if line: lines.append([time.time(), line])
        except Exception: time.sleep(1)
    if f: f.close()

def stop_gracefully(p, captured, wait=10):
    """Ask a program to quit the way a person would (Ctrl+C in its window / Ctrl+Break), so it can clean up and undo
    its overclock; force it only if it doesn't exit. Returns True when it closed by itself."""
    if IS_WIN:
        try:
            if captured:
                import signal
                os.kill(p.pid, signal.CTRL_BREAK_EVENT)
            else:   # its own window: a tiny helper attaches to that window and presses Ctrl+C
                helper = [sys.executable] + ([] if FROZEN else [os.path.abspath(__file__)]) + ["--send-ctrl-c", str(p.pid)]
                subprocess.run(helper, creationflags=NO_WINDOW, timeout=10, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            p.wait(wait); return True
        except Exception: pass
    try:
        p.terminate()
        try: p.wait(wait)
        except subprocess.TimeoutExpired: p.kill(); p.wait(5)
    except Exception as e: LOG.add("warn", "stop: %s" % e)
    return False

def _send_ctrl_c(pid):
    import ctypes
    k = ctypes.windll.kernel32
    k.FreeConsole()
    if not k.AttachConsole(pid): sys.exit(1)
    k.SetConsoleCtrlHandler(None, True)        # don't stop ourselves
    k.GenerateConsoleCtrlEvent(0, 0)           # Ctrl+C to everything in that window
    time.sleep(0.5); sys.exit(0)

def miner_flags():
    """The miner shares the agent's (already open) console so it can be asked to quit with Ctrl+Break and restore
    its own tuning; it only gets a hidden console of its own when the agent has none."""
    if not IS_WIN: return 0
    try:
        import ctypes
        if ctypes.windll.kernel32.GetConsoleWindow(): return NEW_GROUP
    except Exception: pass
    return NO_WINDOW | NEW_GROUP

DEFAULT_CONFIG = {
    "listen": "0.0.0.0", "port": 8787, "token": "", "rig_name": "My rig", "poll_seconds": 5,
    "access": "lan",
    "minimize_to_tray": True, "start_hidden": False,   # Windows console window: minimise hides it to the tray icon                   # lan = anyone on your network with the token | tailscale = only Tailscale (100.x) and this PC
    "update_repo": "",                 # GitHub "owner/repo" whose releases have meow-phone-agent.exe / meow-phone-agent-linux.zip
    "update_token": "",                # only for a private repo: a GitHub token that can read it
    "show_windows": False,   # Windows: run the miner, node and stratum in their own windows instead of hidden
    "miner": {
        "type": "srbminer",            # srbminer | meowpowminer | custom | none (ASICs only)
        "path": "C:/Miners/SRBMiner-Multi/SRBMiner-MULTI.exe" if IS_WIN else "/opt/srbminer/SRBMiner-MULTI",
        "pool": "stratum+tcp://127.0.0.1:3333", "wallet": "", "worker": "rig1", "password": "x",
        "extra_args": "", "custom_command": "", "api": "auto", "api_port": 21550,
        "target": "auto",              # auto (decide from the pool address) | pool | solo
        "watchdog_minutes": 3, "warmup_seconds": 120, "auto_restart": True,
        "fallback_pool": "",           # used while the solo node/stratum is down, and as the miner's failover pool
    },
    "mode": "manual",                  # manual | auto
    "auto": {
        "schedule": "always",          # always | cheap | night   (cheap/night follow the electricity plan)
        "require_profit": False, "min_net_per_day": 0.0,
        "block_processes": [],      # e.g. "FAHClient.exe" (full-screen games are already caught by pause_on_fullscreen)
        "mqtt_conditions": [],         # e.g. [{"topic": "home/bed/occupied", "value": "ON"}]
        "min_switch_seconds": 120,
        # The PC counts as in use (no mining in auto mode) when the keyboard/mouse was used in the last idle_minutes,
        # a game from block_processes is running, or something is full screen (catches games not in the list). 0 = off.
        "idle_minutes": 10, "pause_on_fullscreen": True,
        # NightScreen (screens off when you leave the desk / go to bed): "dark" = mine only while it has the screens off
        "nightscreen": "off", "nightscreen_file": "",
    },
    "gpu": {
        "index": 0, "nvidia_smi": "nvidia-smi", "reset_on_stop": True, "active_profile": "",
        "vendor": "auto",              # auto (NVIDIA if there is one, else AMD) | nvidia | amd: one brand per rig...
        "mixed_brands": False,         # ...unless this is on (Settings > Advanced): NVIDIA and AMD together
        "devices": "",                 # GPUs to mine on: "" = all NVIDIA GPUs, or indexes like "0,1"
        "vram_reserve_mb": 850 if IS_WIN else 100,   # memory Windows keeps back that a miner can't use (for the DAG check)
        "assign": {},                  # per-GPU profile: {"1": "Stock"}; GPUs not listed use active_profile
        # Applied when mining starts. SRBMiner gets them as its own flags (--gpu-coffset0 / --gpu-cclock0 / --gpu-mclock0 /
        # --gpu-moffset0 / --gpu-plimit0 / --gpu-fan0); other miners get power limit and clock locks through nvidia-smi
        # (nvidia-smi can't set offsets, so those only apply with SRBMiner). Empty = leave alone.
        "profiles": [
            {"name": "Stock", "power_limit": "", "core_offset": "", "mem_offset": "", "core_clock": "", "mem_clock": "", "fan": "",
             "command": "", "stop_command": ""},
        ],
    },
    # Solo mining: started only when the miner isn't pointed at a pool.
    "solo": {
        "node_path": "C:/Meowcoin/daemon/meowcoind.exe" if IS_WIN else "/usr/local/bin/meowcoind",
        "node_args": "-server=1 -rpcuser={rpcuser} -rpcpassword={rpcpass} -rpcport={rpcport} -rpcallowip=127.0.0.1 -miningaddress={wallet}",
        "datadir": "", "wait_for_sync": True,
        # Meowcoin-Stratum-Proxy (github.com/JustAResearcher/Meowcoin-Stratum-Proxy). Its RPC port defaults to 8332, so pass the node's.
        "stratum_command": ("C:/Meowcoin/meowcoin-stratum-proxy.exe" if IS_WIN else "python3 /opt/Meowcoin-Stratum-Proxy/stratum_proxy.py") +
                           " --address {wallet} --rpc-host 127.0.0.1 --rpc-port {rpcport} --rpc-user {rpcuser} --rpc-pass {rpcpass} --stratum-port {stratum_port}",
        "stratum_port": 3333, "keep_running": True,
        # node health checks (every minute, alerts once per problem): no peers, falling behind, no new block, low disk, node gone
        "health_checks": True, "health_no_peers_minutes": 5, "health_behind_blocks": 5, "health_stale_tip_minutes": 20,
        "health_disk_min_gb": 5,
    },
    "cooling": {
        "enabled": False, "source": "auto",   # auto | hwmon | hwinfo | aquasuite_xml | quadro_usb | none
        # quadro_usb: read an Aquacomputer QUADRO straight over its USB cable (no aquasuite/HWiNFO needed). Optional: only
        # works when the QUADRO's USB is plugged into the PC (a QUADRO running from its own memory without USB can't be read).
        "hwmon_root": "/sys/class/hwmon", "aquasuite_xml_path": "C:/aquasuite/export.xml", "hwinfo_filter": "",
        "labels": {}, "hidden": [], "coolant_sensor": "", "flow_sensor": "", "pump_sensors": [],
    },
    "safety": {"enabled": True, "gpu_temp_max": 83, "coolant_temp_max": 45, "flow_min_lph": 0, "pump_rpm_min": 0,
               "stale_sensor_seconds": 60, "resume_margin": 3},
    # Earnings estimates only (nothing is polled or controlled). algo: scrypt | sha256
    # payout: merged (scrypt: LTC + DOGE + MEWC) | zpool (paid in MEWC). hashrate: GH/s for scrypt, TH/s for SHA-256
    "asics": [],
    "node": {"url": "http://127.0.0.1:8819", "user": "meowphone", "password": "", "wallet": True},
    "pool_stats": {"url": "", "balance_path": "", "paid_path": "", "hashrate_path": "", "unit": "MEWC"},
    "economics": {"currency": "CAD",      # CAD | USD | EUR | GBP: everything is shown in it, and rates you type are in it
                  "price_source": "coingecko", "manual_price_cad": 0.0, "block_reward": 1500, "block_time_seconds": 120, "scrypt_block_time_seconds": 120, "zpool_fee_pct": 0.5,
                  "network_source": "auto", "manual_network_mhs": 0.0, "system_overhead_w": 0,
                  "plan": "flat", "flat_rate": 0.118, "extra_per_kwh": 0.0, "hst": True, "oer": True},
    "mqtt": {"enabled": False, "host": "", "port": 1883, "user": "", "password": "",
             "base_topic": "meow_phone", "discovery_prefix": "homeassistant"},
    "ntfy": {"url": "", "token": "", "events": ["block", "safety", "crash", "auto", "stuck", "node", "summary"]},
    # Matrix room alerts (e.g. your own Synapse): homeserver URL, an access token for a bot/user, and the room ID (!abc:server)
    "matrix": {"homeserver": "", "access_token": "", "room_id": "", "events": ["block", "safety", "crash", "stuck", "node", "summary"]},
    "kuma": {"push_url": ""},          # Uptime Kuma "Push" monitor URL: pinged every minute while the agent runs
    "summary": {"enabled": True, "time": "08:00"},   # daily summary (ntfy / Matrix / phone app) at this local time
    "lookup": {"hashrate_no_key": "", "whattomine_token": "", "cache_hours": 12},   # GPU tuning lookup tab
    # Your own overclock results: always recorded locally; sent to a collector server only when you tap Submit (twice)
    "oc_share": {"enabled": False, "url": "", "token": "", "min_minutes": 10},
}

# ------------------------------------------------------------------ utilities
SECRETS = (("update_token",), ("matrix", "access_token"), ("lookup", "hashrate_no_key"), ("lookup", "whattomine_token"), ("oc_share", "token"))

def deep_merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out

def fnum(v):
    try:
        if v is None: return None
        s = str(v).strip()
        if "," in s and ("." in s or re.fullmatch(r"-?\d{1,3}(,\d{3})+", s)): s = s.replace(",", "")   # 60,000.5 / 1,500
        else: s = s.replace(",", ".")                                                                     # 0,85 (decimal comma)
        if not s or s.upper().strip("[]") in ("N/A", "NOT SUPPORTED", "UNKNOWN ERROR"): return None
        x = float(re.sub(r"[^0-9eE+\-.]", "", s) or "nan")
        return None if math.isnan(x) else x
    except Exception:
        return None

def http_json(url, data=None, headers=None, timeout=10, method=None):
    h = {"User-Agent": "meow-phone/" + VERSION, "Accept": "application/json"}
    h.update(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode(); h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "null")

def run_cmd(args, timeout=10, shell=False, env=None):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, shell=shell, creationflags=NO_WINDOW, env=env)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, "not found: %s" % (args if isinstance(args, str) else args[0])
    except Exception as e:
        return 1, str(e)

# Characters that sneak in when a path or command is pasted from a phone, chat app or web page.
PASTE_FIX = str.maketrans({"\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2033": '"', "\u2018": "'", "\u2019": "'",
                           "\u00a0": " ", "\u2007": " ", "\u202f": " ", "\u200b": None, "\u200c": None, "\u200d": None,
                           "\ufeff": None, "\u2013": "-", "\u2014": "-"})
PATH_FIELDS = (("miner", "path"), ("solo", "node_path"), ("solo", "datadir"), ("cooling", "aquasuite_xml_path"))
CMD_FIELDS = (("miner", "extra_args"), ("miner", "custom_command"), ("solo", "node_args"), ("solo", "stratum_command"))

def clean_path(v):
    """A single path: trim, drop quotes around it ("Copy as path" adds them), fix pasted characters."""
    if not isinstance(v, str): return v
    v = v.translate(PASTE_FIX).strip()
    while len(v) > 1 and v[0] == v[-1] and v[0] in "\"'": v = v[1:-1].strip()
    return v

def clean_paths(cfg):
    for sec, key in PATH_FIELDS:
        if isinstance(cfg.get(sec), dict) and key in cfg[sec]: cfg[sec][key] = clean_path(cfg[sec][key])
    for sec, key in CMD_FIELDS:
        if isinstance(cfg.get(sec), dict) and isinstance(cfg[sec].get(key), str):
            cfg[sec][key] = cfg[sec][key].translate(PASTE_FIX).strip()
    return cfg

def split_cmd(text):
    """Split a command line; on Windows keep backslashes and drop the quotes around quoted paths."""
    parts = shlex.split(text or "", posix=not IS_WIN)
    return [x[1:-1] if len(x) > 1 and x[0] == x[-1] and x[0] in "\"'" else x for x in parts]

def json_path(obj, path):
    cur = obj
    for part in [p for p in re.split(r"[./]", path or "") if p]:
        if isinstance(cur, list):
            try: cur = cur[int(part)]
            except Exception: return None
        elif isinstance(cur, dict): cur = cur.get(part)
        else: return None
    return cur

def find_key(obj, pred, depth=0):
    """First value in nested JSON whose key path matches pred(path_list)."""
    if depth > 8: return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(v, (dict, list)) and pred([str(k).lower()]): return v
        for k, v in obj.items():
            r = find_key(v, lambda p, k=k: pred([str(k).lower()] + p), depth + 1)
            if r is not None: return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_key(v, pred, depth + 1)
            if r is not None: return r
    return None

class EventLog:
    def __init__(self, n=400): self.items, self.lock = collections.deque(maxlen=n), threading.Lock()
    def add(self, level, msg):
        with self.lock: self.items.append({"t": time.time(), "level": level, "msg": msg})
        print(time.strftime("%H:%M:%S"), level.upper(), msg, flush=True)
    def list(self):
        with self.lock: return list(self.items)

LOG = EventLog()

# ------------------------------------------------------------------ Ontario electricity (OEB RPP, Hydro One)
ON_RATES = {"from": "Nov 1, 2026", "tou": {"off": 9.1, "mid": 14.6, "on": 18.9},
            "ulo": {"ulo": 3.7, "wknd": 9.1, "mid": 14.6, "on": 37.7}, "tier": {"t1": 11.2, "t2": 13.2}, "hst": 13.0, "oer": 15.7}
ON_NAMES = {"off": "Off-peak", "mid": "Mid-peak", "on": "On-peak", "ulo": "Ultra-low overnight", "wknd": "Weekend off-peak",
            "t1": "Tier 1", "t2": "Tier 2", "flat": "Flat rate"}

def _nth_dow(y, m, dow, n):
    d = dt.date(y, m, 1); c = 0
    while True:
        if d.weekday() == dow:
            c += 1
            if c == n: return d
        d += dt.timedelta(days=1)

def _easter(y):
    a, b, c = y % 19, y // 100, y % 100; d, e = b // 4, b % 4; f = (b + 8) // 25; g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30; i, k = c // 4, c % 4; l = (32 + 2 * e + 2 * i - h - k) % 7; m = (a + 11 * h + 22 * l) // 451
    return dt.date(y, (h + l - 7 * m + 114) // 31, (h + l - 7 * m + 114) % 31 + 1)

_HOL = {}
def on_holidays(y):
    if y in _HOL: return _HOL[y]
    s = set()
    for m, d in ((1, 1), (7, 1)):
        x = dt.date(y, m, d); s.add(x)
        if x.weekday() == 5: s.add(x + dt.timedelta(days=2))
        if x.weekday() == 6: s.add(x + dt.timedelta(days=1))
    xmas = dt.date(y, 12, 25); s |= {xmas, dt.date(y, 12, 26)}
    if xmas.weekday() == 5: s |= {dt.date(y, 12, 27), dt.date(y, 12, 28)}
    elif xmas.weekday() == 4: s.add(dt.date(y, 12, 28))
    elif xmas.weekday() == 6: s.add(dt.date(y, 12, 27))
    s.add(_nth_dow(y, 2, 0, 3)); s.add(_easter(y) - dt.timedelta(days=2))
    v = dt.date(y, 5, 24)
    while v.weekday() != 0: v -= dt.timedelta(days=1)
    s |= {v, _nth_dow(y, 8, 0, 1), _nth_dow(y, 9, 0, 1), _nth_dow(y, 10, 0, 2)}
    _HOL[y] = s
    return s

def on_period(t, plan):
    h, wknd = t.hour, t.weekday() >= 5 or t.date() in on_holidays(t.year)
    if plan == "tou":
        if wknd or h < 7 or h >= 19: return "off"
        winter, edge = t.month >= 11 or t.month <= 4, (7 <= h < 11) or (17 <= h < 19)
        return ("on" if edge else "mid") if winter else ("mid" if edge else "on")
    if plan == "ulo":
        if h >= 23 or h < 7: return "ulo"
        if wknd: return "wknd"
        return "on" if 16 <= h < 21 else "mid"
    return {"tier1": "t1", "tier2": "t2"}.get(plan, "flat")

def on_allin(per, e):
    if e.get("plan", "flat") == "flat": return float(e.get("flat_rate", 0.118))
    cents = (ON_RATES["tou"] if e["plan"] == "tou" else ON_RATES["ulo"] if e["plan"] == "ulo" else ON_RATES["tier"])[per]
    mult = 1 + (ON_RATES["hst"] / 100 if e.get("hst") else 0) - (ON_RATES["oer"] / 100 if e.get("oer") else 0)
    return (cents / 100 + float(e.get("extra_per_kwh", 0))) * mult

def on_scheduled(t, plan, schedule):
    if schedule == "night": return t.hour >= 23 or t.hour < 7
    if schedule != "cheap" or plan in ("flat", "tier1", "tier2"): return True
    per = on_period(t, plan)
    return per == "off" if plan == "tou" else per in ("ulo", "wknd")

def on_cost(watts, e, schedule="always", start=None):
    t = (start or dt.datetime.now()).replace(minute=0, second=0, microsecond=0)
    kwh = cost = hrs = 0.0
    for i in range(168):
        x = t + dt.timedelta(hours=i)
        if on_scheduled(x, e.get("plan", "flat"), schedule):
            per = on_period(x, e.get("plan", "flat")); kwh += watts / 1000; cost += watts / 1000 * on_allin(per, e); hrs += 1
    return {"kwh_day": kwh / 7, "cost_day": cost / 7, "hours_day": hrs / 7, "frac": hrs / 168,
            "avg_rate": cost / kwh if kwh else on_allin(on_period(t, e.get("plan", "flat")), e)}

def on_now(e):
    t = dt.datetime.now(); per = on_period(t, e.get("plan", "flat")); n = t.replace(minute=0, second=0, microsecond=0)
    for _ in range(168):
        n += dt.timedelta(hours=1)
        if on_period(n, e.get("plan", "flat")) != per: break
    return {"period": per, "name": ON_NAMES.get(per, per), "rate": on_allin(per, e), "until": n.timestamp()}

# ------------------------------------------------------------------ GPU (nvidia-smi)
FULL_FIELDS = ["index", "name", "temperature.gpu", "temperature.memory", "power.draw", "power.limit", "power.default_limit",
               "clocks.gr", "clocks.mem", "clocks.max.gr", "fan.speed", "utilization.gpu", "memory.used", "memory.total", "pstate",
               "memory.free", "pci.bus_id"]
SAFE_FIELDS = ["index", "name", "temperature.gpu", "power.draw", "power.limit", "clocks.gr", "clocks.mem", "fan.speed",
               "utilization.gpu", "memory.used", "memory.total", "pstate"]

def gpu_devices(cfg):
    """Selected GPU indexes from settings ("" or "all" = every GPU; NVIDIA cards are numbered first, then AMD)."""
    d = str(cfg["gpu"].get("devices", "") or "").strip().lower()
    if not d or d == "all": return None
    return [int(x) for x in re.split(r"[,\s]+", d) if x.strip().isdigit()]

def _norm_gpu(g):
    used, total = g.get("memory.used"), g.get("memory.total")
    free = g.get("memory.free")
    if free is None and used is not None and total is not None: free = total - used
    return {"index": int(g.get("index") or 0), "name": g.get("name"), "bus": g.get("pci.bus_id"), "temp": g.get("temperature.gpu"),
            "mem_temp": g.get("temperature.memory"), "power": g.get("power.draw"), "power_limit": g.get("power.limit"),
            "power_default": g.get("power.default_limit"), "core_clock": g.get("clocks.gr"), "mem_clock": g.get("clocks.mem"),
            "max_clock": g.get("clocks.max.gr"), "fan": g.get("fan.speed"), "util": g.get("utilization.gpu"),
            "vram_used": used, "vram_total": total, "vram_free": free, "pstate": g.get("pstate"), "hotspot": None}

def summarize_gpus(chosen, all_count):
    """One summary for the dashboard header and the economics: power adds up, temperature is the hottest card."""
    if not chosen: return None
    if len(chosen) == 1: return dict(chosen[0], count=1, all_count=all_count, list=chosen)
    def tot(k): vals = [g[k] for g in chosen if g.get(k) is not None]; return round(sum(vals), 1) if vals else None
    def top(k): vals = [g[k] for g in chosen if g.get(k) is not None]; return max(vals) if vals else None
    def avg(k): vals = [g[k] for g in chosen if g.get(k) is not None]; return round(sum(vals) / len(vals)) if vals else None
    first = chosen[0].get("name") or "GPU"
    same = all((g.get("name") or "GPU") == first for g in chosen)
    return {"name": first + (" ×%d" % len(chosen) if same else " + %d more" % (len(chosen) - 1)),
            "temp": top("temp"), "mem_temp": top("mem_temp"), "hotspot": top("hotspot"), "power": tot("power"), "power_limit": tot("power_limit"),
            "power_default": tot("power_default"), "core_clock": avg("core_clock"), "mem_clock": avg("mem_clock"),
            "max_clock": top("max_clock"), "fan": top("fan"), "util": avg("util"), "vram_used": tot("vram_used"),
            "vram_total": tot("vram_total"), "vram_free": min((g["vram_free"] for g in chosen if g.get("vram_free") is not None), default=None),
            "pstate": chosen[0].get("pstate"), "count": len(chosen), "all_count": all_count, "list": chosen}

CUR_SYMBOL = {"CAD": "$", "USD": "US$", "EUR": "€", "GBP": "£"}

def toronto_now():
    """Current time in America/Toronto (zoneinfo when available, else the Canada/US DST rule)."""
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/Toronto")).replace(tzinfo=None)
    except Exception:
        u = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None); y = u.year
        start = dt.datetime(y, 3, 8 + (6 - dt.date(y, 3, 8).weekday()) % 7, 7)     # 2nd Sunday of March, 2:00 EST = 7:00 UTC
        end = dt.datetime(y, 11, 1 + (6 - dt.date(y, 11, 1).weekday()) % 7, 6)     # 1st Sunday of November, 2:00 EDT = 6:00 UTC
        return u + dt.timedelta(hours=-4 if start <= u < end else -5)

def boc_rate_day(now=None):
    """The Bank of Canada day to use: today in Toronto, or Friday on a weekend."""
    d = (now or toronto_now()).date()
    return d - dt.timedelta(days=max(0, d.weekday() - 4))

def boc_rates(now=None):
    """Bank of Canada daily rates (Valet API), as units of USD / EUR / GBP per 1 CAD.
    Uses the rate day's rates; if they aren't published yet (the Bank posts them in the afternoon) or it was a holiday,
    the latest day before it."""
    want = boc_rate_day(now)
    d = http_json("https://www.bankofcanada.ca/valet/observations/FXUSDCAD,FXEURCAD,FXGBPCAD/json?recent=10", timeout=12)
    obs = [o for o in d.get("observations", []) if o.get("d") and o["d"] <= want.isoformat()]
    if not obs: raise RuntimeError("no Bank of Canada rates on or before %s" % want)
    o = max(obs, key=lambda o: o["d"])
    out = {}
    for cur in ("USD", "EUR", "GBP"):
        v = fnum((o.get("FX%sCAD" % cur) or {}).get("v"))          # CAD per 1 unit of that currency
        if v: out[cur] = 1.0 / v
    return out, o["d"], want.isoformat()

def meowpow_difficulty(raw, nethash, block_time=120):
    """MeowPow difficulty the usual way (like 32), whatever unit the source used. Network hashrate ≈ difficulty × 2^32 /
    block time, so a value that's ~2^32 too big (hash-based, as some APIs give it) is scaled down, and a missing or
    unrelated one (e.g. the scrypt side's) is worked out from the network hashrate."""
    expected = nethash * block_time / 2 ** 32 if nethash else None
    if raw is None: return round(expected, 4) if expected else None
    if expected:
        ratio = raw / expected if expected else 0
        if 0.01 < ratio < 100: return raw
        if 2 ** 32 / 100 < ratio < 2 ** 32 * 100: return raw / 2 ** 32
        return round(expected, 4)
    return raw / 2 ** 32 if raw > 1e7 else raw

# MeowPow DAG: ethash sizes, but from epoch 110 the node uses epoch*4 (Meowcoin src/crypto/ethash/lib/ethash/ethash.cpp)
MEWC_EPOCH_BLOCKS, MEWC_CHAIN_BLOCK_S, DAG_OVERHEAD_MB = 7500, 60, 192

def mewc_dag(height):
    """(epoch, DAG MiB, light cache MiB, what a miner needs MiB) at this block height. Matches SRBMiner's own figure."""
    epoch = int(height) // MEWC_EPOCH_BLOCKS
    e = epoch * 4 if epoch >= 110 else epoch
    dag, cache = 1024 + 8 * e, 16 + e / 8
    return epoch, dag, cache, round(dag + cache + DAG_OVERHEAD_MB)

def dag_report(height, gpus, mining, reserve_mb):
    """Does the DAG fit on each mining GPU, and for roughly how long as it grows (4 x 8 MiB per epoch, ~5 days).
    mining: True/False for every card, or the set of card indexes the running miner is using (their DAG is already in memory)."""
    if not height or not gpus: return None
    epoch, dag, cache, need = mewc_dag(height)
    grow = 8 * 4 + 0.5                                   # MiB per epoch
    days_per_epoch = MEWC_EPOCH_BLOCKS * MEWC_CHAIN_BLOCK_S / 86400
    to_next = (MEWC_EPOCH_BLOCKS - int(height) % MEWC_EPOCH_BLOCKS) * MEWC_CHAIN_BLOCK_S / 86400
    cards = []
    for g in gpus:
        free = g.get("vram_free")
        if free is None: continue
        on = (g["index"] in mining) if isinstance(mining, (set, frozenset, list, tuple)) else bool(mining)
        if on:
            # The miner is running on this card, so the DAG is already in memory and fits: never "short" here.
            # What's free is room for the DAG to grow; when that runs out the card is "tight" (it may not fit after a coming epoch).
            head = free - reserve_mb
            epochs_left = max(0, int(head // grow))
            st = "tight" if epochs_left < 6 else "ok"
            cards.append({"index": g["index"], "name": g.get("name"), "free_mb": free, "total_mb": g.get("vram_total"), "headroom_mb": round(head),
                          "status": st, "short_mb": 0, "mining": True, "days_left": round(to_next + epochs_left * days_per_epoch)})
            continue
        head = free - reserve_mb - need                   # not mining yet: the whole DAG has to fit in what's free
        st = "short" if head < 0 else "tight" if head < grow * 6 else "ok"
        epochs_left = max(0, int(head // grow)) if head >= 0 else 0
        cards.append({"index": g["index"], "name": g.get("name"), "free_mb": free, "total_mb": g.get("vram_total"), "headroom_mb": round(head),
                      "status": st, "short_mb": round(-head) if head < 0 else 0, "mining": False,
                      "days_left": round(to_next + epochs_left * days_per_epoch) if head >= 0 else 0})
    return {"epoch": epoch, "dag_mb": round(dag), "cache_mb": round(cache), "need_mb": need, "grow_mb_per_epoch": grow,
            "days_per_epoch": round(days_per_epoch, 1), "next_epoch_days": round(to_next, 1), "reserve_mb": reserve_mb,
            "mining": mining, "gpus": cards, "worst": min(cards, key=lambda c: c["headroom_mb"]) if cards else None}

# ------------------------------------------------------------------ AMD GPUs (untested on real cards)
# Linux: the amdgpu driver's sysfs files (no tools needed). Windows: AMD has no command-line tool like nvidia-smi, so the
# live readings come from HWiNFO's sensor reporting (the same HWiNFO Gadget setting the cooling uses); names, VRAM and
# the card's maker come from Windows' device list.
BOARD_BRANDS = {"1043": "ASUS", "1462": "MSI", "1458": "Gigabyte", "3842": "EVGA", "19da": "Zotac", "1569": "Palit", "10b0": "Gainward",
                "10de": "NVIDIA", "196e": "PNY", "1b4c": "Galax/KFA2", "7377": "Colorful", "1682": "XFX", "148c": "PowerColor",
                "1da2": "Sapphire", "1849": "ASRock", "1002": "AMD", "17aa": "Lenovo", "1028": "Dell", "103c": "HP", "1d05": "Tongfang",
                "1acc": "Point of View", "174b": "Sapphire (PC Partner)", "16f3": "Inno3D", "1b0a": "Biostar", "1565": "Biostar", "19f1": "Manli",
                "1e57": "Afox", "1771": "Elsa", "107d": "Leadtek", "1bf0": "Yeston", "1f4c": "Maxsun", "1aaf": "Peladn"}

def board_brand(sub_vendor):
    """PCI subsystem vendor (e.g. 0x1043) -> the card's maker (ASUS)."""
    v = str(sub_vendor or "").lower().replace("0x", "")[-4:]
    return BOARD_BRANDS.get(v, ("maker %s" % v) if v else "")

def _sysfs(path, div=None):
    try:
        s = open(path).read().strip()
        return float(s) / div if div else s
    except Exception: return None

_AMD_NAMES = None
def _amd_product_names():
    """rocm-smi's card names, by card number (asked once; empty if ROCm isn't installed)."""
    global _AMD_NAMES
    if _AMD_NAMES is None:
        _AMD_NAMES = {}
        rc, o = run_cmd(["rocm-smi", "--showproductname", "--json"], timeout=10)
        try:
            for k, v in (json.loads(o) if rc == 0 else {}).items():
                n = v.get("Card Series") or v.get("Card series") or v.get("Card SKU") or ""
                if k.startswith("card") and n and n.lower() not in ("n/a", "unknown"): _AMD_NAMES[k[4:]] = n if n.lower().startswith("amd") else "AMD " + n
        except Exception: pass
    return _AMD_NAMES

def read_amd_linux(root="/sys/class/drm"):
    out = []
    for card in sorted(glob.glob(os.path.join(root, "card[0-9]*")), key=lambda p: int(re.sub(r"\D", "", os.path.basename(p)) or 0)):
        dev = os.path.join(card, "device")
        if "-" in os.path.basename(card) or _sysfs(os.path.join(dev, "vendor")) != "0x1002": continue
        hw = (glob.glob(os.path.join(dev, "hwmon", "hwmon*")) or [None])[0]
        temps = {}
        if hw:
            for f in glob.glob(os.path.join(hw, "temp*_input")):
                lbl = (_sysfs(f.replace("_input", "_label")) or os.path.basename(f)).lower()
                temps[lbl] = _sysfs(f, 1000)
        pw = (_sysfs(os.path.join(hw, "power1_average"), 1e6) or _sysfs(os.path.join(hw, "power1_input"), 1e6)) if hw else None
        pwm = _sysfs(os.path.join(hw, "pwm1"), 1) if hw else None
        used, total = _sysfs(os.path.join(dev, "mem_info_vram_used"), 1048576), _sysfs(os.path.join(dev, "mem_info_vram_total"), 1048576)
        name = _sysfs(os.path.join(dev, "product_name")) or _amd_product_names().get(os.path.basename(card)[4:], "")
        if not name:      # lspci: "... [AMD/ATI] Navi 21 [Radeon RX 6800/6800 XT / 6900 XT]" -> "AMD Radeon RX 6800/6800 XT / 6900 XT"
            rc, o = run_cmd(["lspci", "-s", (os.path.basename(os.path.realpath(dev)))], timeout=5)
            br = re.findall(r"\[([^\]]+)\]", o) if rc == 0 else []
            name = ("AMD " + br[-1]) if br and "radeon" in br[-1].lower() else (br[-1] if br else "")
        out.append({"name": name or "AMD GPU %s" % (_sysfs(os.path.join(dev, "device")) or ""), "bus": os.path.basename(os.path.realpath(dev)),
                    "temp": temps.get("edge") or next(iter(temps.values()), None), "hotspot": temps.get("junction"), "mem_temp": temps.get("mem"),
                    "power": pw, "power_limit": _sysfs(os.path.join(hw, "power1_cap"), 1e6) if hw else None,
                    "power_default": _sysfs(os.path.join(hw, "power1_cap_default"), 1e6) if hw else None,
                    "core_clock": _sysfs(os.path.join(hw, "freq1_input"), 1e6) if hw else None, "mem_clock": _sysfs(os.path.join(hw, "freq2_input"), 1e6) if hw else None,
                    "max_clock": None, "fan": round(pwm / 255 * 100) if pwm is not None else None, "util": _sysfs(os.path.join(dev, "gpu_busy_percent"), 1),
                    "vram_used": used, "vram_total": total, "vram_free": (total - used) if used is not None and total is not None else None,
                    "pstate": None, "brand": board_brand(_sysfs(os.path.join(dev, "subsystem_vendor"))), "hwmon": hw})
    return out

_WIN_ADAPTERS = None
def windows_adapters():
    """Display adapters Windows knows: name, PCI ids and VRAM (once; the list rarely changes)."""
    global _WIN_ADAPTERS
    if _WIN_ADAPTERS is not None: return _WIN_ADAPTERS
    ps = ("$k='HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Class\\{4d36e968-e325-11ce-bfc1-08002be10318}';"
          "Get-ChildItem $k -ErrorAction SilentlyContinue | ForEach-Object { $p=Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue;"
          "if($p.MatchingDeviceId){ [pscustomobject]@{name=$p.DriverDesc; id=$p.MatchingDeviceId; mem=$p.'HardwareInformation.qwMemorySize'; drv=$p.DriverVersion} } } | ConvertTo-Json -Compress")
    rc, o = run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=20)
    try:
        d = json.loads(o) if rc == 0 and o.strip() else []
        _WIN_ADAPTERS = d if isinstance(d, list) else [d]
    except Exception: _WIN_ADAPTERS = []
    return _WIN_ADAPTERS

def read_amd_windows():
    ads = [a for a in windows_adapters() if "ven_1002" in str(a.get("id", "")).lower()]
    if not ads: return []
    try: hw = read_hwinfo("")
    except Exception: hw = {}
    groups = collections.OrderedDict()
    for s in hw.values():
        g = s.get("group", "")
        if "radeon" in g.lower() or ("amd" in g.lower() and "gpu" in g.lower()): groups.setdefault(g, []).append(s)
    out = []
    for i, a in enumerate(ads):
        sens = list(groups.values())[i] if i < len(groups) else []
        def find(*words, unit=None):
            for s in sens:
                l = s["label"].lower()
                if all(w in l for w in words) and (unit is None or unit in s.get("unit", "").lower()): return s["value"]
            return None
        sub = re.search(r"subsys_[0-9a-f]{4}([0-9a-f]{4})", str(a.get("id", "")).lower())
        total = (fnum(a.get("mem")) or 0) / 1048576 or None
        used = find("memory", "usage", unit="mb") or find("d3d", "dedicated", unit="mb")
        out.append({"name": a.get("name") or "AMD Radeon", "bus": None, "temp": find("gpu temperature") or find("temperature", unit="c"),
                    "hotspot": find("hot spot") or find("junction"), "mem_temp": find("memory", "temperature") or find("memory junction"),
                    "power": find("asic power") or find("gpu power") or find("power", unit="w"), "power_limit": None, "power_default": None,
                    "core_clock": find("gpu clock") or find("core clock"), "mem_clock": find("memory clock"), "max_clock": None,
                    "fan": find("fan", unit="%"), "util": find("utilization") or find("gpu load"),
                    "vram_used": used, "vram_total": total, "vram_free": (total - used) if total and used is not None else None, "pstate": None,
                    "brand": board_brand(sub.group(1) if sub else ""), "driver": a.get("drv"), "no_sensors": not sens})
    return out

class GPU:
    def __init__(self, cfg): self.cfg, self.fields, self.error, self.all = cfg, FULL_FIELDS, "", []

    def read(self):
        """Every NVIDIA GPU (nvidia-smi) and AMD GPU (sysfs / HWiNFO). NVIDIA cards are numbered first, AMD after them.
        Returns a summary of the selected ones (with each card in "list")."""
        smi = self.cfg["gpu"]["nvidia_smi"]
        nv, err = [], ""
        for fields in (self.fields, SAFE_FIELDS):
            rc, out = run_cmd([smi, "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits"], timeout=8)
            if rc == 0 and out.strip():
                self.fields = fields
                for line in out.strip().splitlines():
                    vals = [v.strip() for v in line.split(",")]
                    if len(vals) < len(fields): continue
                    g = _norm_gpu({f: (v if f in ("name", "pstate", "pci.bus_id") else fnum(v)) for f, v in zip(fields, vals)})
                    g.update(vendor="nvidia", vendor_index=g["index"]); nv.append(g)
                break
            err = out.strip()[:200]
        if nv: self._nv_inventory(nv)
        amd, gc = [], self.cfg["gpu"]
        mixed, want = bool(gc.get("mixed_brands")), (gc.get("vendor") or "auto").lower()
        if want == "amd" and not mixed: nv = []                 # AMD only: NVIDIA cards are left alone
        if mixed or want == "amd" or (want == "auto" and not nv):
            try: amd = read_amd_linux() if not IS_WIN else read_amd_windows()
            except Exception as ex: err = (err + "; " if err else "") + "AMD: %s" % str(ex)[:100]
            for i, g in enumerate(amd): g.update(vendor="amd", vendor_index=i, index=len(nv) + i)
        gpus = nv + amd
        self.error = "" if gpus else err
        if not gpus: return None
        self.all = gpus
        sel = gpu_devices(self.cfg)
        chosen = [g for g in gpus if sel is None or g["index"] in sel] or gpus[:1]
        return summarize_gpus(chosen, len(gpus))

    def _nv_inventory(self, nv):
        """Card maker (from the PCI subsystem id), driver and VBIOS: asked once, they don't change while running."""
        if getattr(self, "_inv", None) is None:
            rc, out = run_cmd([self.cfg["gpu"]["nvidia_smi"], "--query-gpu=index,pci.sub_device_id,driver_version,vbios_version",
                               "--format=csv,noheader"], timeout=8)
            self._inv = {}
            if rc == 0:
                for line in out.strip().splitlines():
                    v = [x.strip() for x in line.split(",")]
                    if len(v) >= 4 and v[0].isdigit(): self._inv[int(v[0])] = {"brand": board_brand(v[1]), "driver": v[2], "vbios": v[3]}
        for g in nv: g.update(self._inv.get(g["index"], {}))

    def vendor_of(self, idx):
        g = next((x for x in self.all if x["index"] == idx), None)
        return (g or {}).get("vendor", "nvidia"), (g or {}).get("vendor_index", idx), g

    def selected(self):
        sel = gpu_devices(self.cfg)
        if sel is not None: return sel
        return [g["index"] for g in self.all] or [int(self.cfg["gpu"].get("index", 0))]

    def _smi(self, idx, *args, quiet=False):
        v, vi, _ = self.vendor_of(idx)
        if v != "nvidia": return True
        rc, out = run_cmd([self.cfg["gpu"]["nvidia_smi"], "-i", str(vi)] + list(args), timeout=15)
        if not (quiet and rc == 0): LOG.add("info" if rc == 0 else "warn", "nvidia-smi -i %s %s: %s" % (idx, " ".join(args), out.strip()[:160] or "ok"))
        return rc == 0

    @staticmethod
    def _lock(v):
        v = str(v).strip()
        return v if "," in v else "%s,%s" % (v, v)

    def apply_profile(self, profiles, miner_type, afterburner=False):
        """profiles: {gpu index: profile}. Tuning for miners that can't do it themselves (SRBMiner gets flags instead).
        Offsets can't be set with nvidia-smi: with MSI Afterburner running they're left to it, otherwise ignored."""
        ok, cmds = True, []
        for idx, p in profiles.items():
            if not p: continue
            vendor, _, g = self.vendor_of(idx)
            if miner_type != "srbminer" and vendor == "amd":
                pl = fnum(p.get("power_limit"))
                if pl and g and g.get("hwmon"):       # Linux, as root: the amdgpu power cap is the one setting with a plain file
                    try:
                        with open(os.path.join(g["hwmon"], "power1_cap"), "w") as f: f.write(str(int(pl * 1e6)))
                        LOG.add("info", "GPU %s (AMD): power limit %d W" % (idx, pl))
                    except OSError as ex: LOG.add("warn", "GPU %s (AMD): power limit not set (%s; needs root)" % (idx, ex)); ok = False
                if any(fnum(p.get(k)) for k in ("core_offset", "mem_offset", "core_clock", "mem_clock", "fan")) or (pl and not (g and g.get("hwmon"))):
                    LOG.add("info" if afterburner else "warn", "GPU %s (AMD): clocks%s %s" % (idx, "" if (g and g.get("hwmon")) else ", power limit",
                            "left to MSI Afterburner (running)" if afterburner else "not set: use SRBMiner, MSI Afterburner or AMD Adrenalin"))
            elif miner_type != "srbminer":
                if fnum(p.get("core_offset")) or fnum(p.get("mem_offset")):
                    LOG.add("info" if afterburner else "warn", "GPU %s: core/memory offsets %s" % (idx,
                            "left to MSI Afterburner (running)" if afterburner else "ignored: MSI Afterburner isn't running and nvidia-smi can't set offsets"))
                if fnum(p.get("power_limit")): ok &= self._smi(idx, "-pl", str(int(fnum(p["power_limit"]))))
                if str(p.get("core_clock") or "").strip(): ok &= self._smi(idx, "-lgc", self._lock(p["core_clock"]))
                if str(p.get("mem_clock") or "").strip(): ok &= self._smi(idx, "-lmc", self._lock(p["mem_clock"]))
                if fnum(p.get("fan")) is not None: LOG.add("info", "GPU %s: fan speed is only set by SRBMiner; skipped" % idx)
            if p.get("command") and p["command"] not in cmds: cmds.append(p["command"])
        for c in cmds:     # each profile's command runs once, even if several GPUs use that profile
            rc, out = run_cmd(c.replace("{gpus}", ",".join(str(i) for i in profiles)), timeout=30, shell=True)
            LOG.add("info" if rc == 0 else "warn", "profile command: %s" % (out.strip()[:160] or "ok")); ok &= rc == 0
        if not ok: LOG.add("warn", "Some tuning steps failed. Overclocking needs the agent to run as Administrator/root.")
        return ok

    def reset(self, indexes=None):
        if not is_admin(): return
        defaults = {g["index"]: g.get("power_default") for g in self.all}
        for idx in (indexes or self.selected()):
            v, _, g = self.vendor_of(idx)
            if v == "amd":
                if g and g.get("hwmon") and defaults.get(idx):
                    try:
                        with open(os.path.join(g["hwmon"], "power1_cap"), "w") as f: f.write(str(int(defaults[idx] * 1e6)))
                    except OSError: pass
                continue
            self._smi(idx, "-rgc", quiet=True); self._smi(idx, "-rmc", quiet=True)
            if defaults.get(idx): self._smi(idx, "-pl", str(int(defaults[idx])), quiet=True)
        LOG.add("info", "GPU clocks and power limit reset")

    def run_stop_commands(self, profiles):
        """Each profile's "command when mining stops" (e.g. switch an MSI Afterburner profile back), once per profile."""
        done = []
        for p in profiles.values():
            c = (p or {}).get("stop_command")
            if c and c not in done:
                done.append(c); rc, out = run_cmd(c, timeout=30, shell=True)
                LOG.add("info" if rc == 0 else "warn", "profile stop command: %s" % (out.strip()[:160] or "ok"))

SRB_KEYS = (("core_offset", "--gpu-coffset0"), ("core_clock", "--gpu-cclock0"), ("mem_clock", "--gpu-mclock0"),
            ("mem_offset", "--gpu-moffset0"), ("power_limit", "--gpu-plimit0"), ("fan", "--gpu-fan0"))

def srb_oc_args(profiles):
    """SRBMiner-MULTI NVIDIA tuning flags for algorithm slot 0. profiles: one per mining GPU, in SRBMiner's GPU order.
    Several GPUs become comma lists (--gpu-coffset0 300,250). Offsets can fill a gap with 0 (= no change); a setting
    that only some GPUs have, and that has no harmless "unchanged" value (clocks, power limit, fan), is left out."""
    if isinstance(profiles, dict): profiles = [profiles]
    out = []
    for key, flag in SRB_KEYS:
        vals = [str((p or {}).get(key) if (p or {}).get(key) is not None else "").strip() for p in profiles]
        if not any(vals): continue
        if not all(vals):
            if key in ("core_offset", "mem_offset"): vals = [v or "0" for v in vals]
            else:
                LOG.add("warn", "%s is only set for some GPUs; SRBMiner needs it for all of them, so it was left out" % key.replace("_", " "))
                continue
        out += [flag, ",".join(vals)]
    return out

def classify(label, unit, sid=""):
    s = (label + " " + unit + " " + sid).lower()
    if "flow" in s or "l/h" in s or "lph" in s: return "flow"
    if "°c" in s or "degc" in s or unit.strip().upper() == "C" or s.startswith("temp") or "temp" in sid.lower(): return "temp"
    if "rpm" in s or re.search(r"\bfan\d", sid.lower() or ""): return "rpm"
    if "%" in s or "pwm" in s: return "percent"
    if unit.lower() in ("w", "watt") or "power" in sid.lower(): return "power"
    return "other"

def read_hwmon(root):
    out = {}
    for d in sorted(glob.glob(os.path.join(root, "hwmon*"))):
        try: name = open(os.path.join(d, "name")).read().strip()
        except Exception: continue
        if name not in ("quadro", "octo", "d5next", "highflownext", "highflow", "aquaero", "farbwerk360", "aquastreamxt",
                        "aquastreamult", "leakshield", "poweradjust3", "mpsflow"): continue
        def rd(f, div=1.0):
            try: return float(open(os.path.join(d, f)).read().strip()) / div
            except Exception: return None
        def lbl(f, default):
            try: return open(os.path.join(d, f)).read().strip()
            except Exception: return default
        for f in sorted(glob.glob(os.path.join(d, "temp*_input"))):
            b = os.path.basename(f)[:-6]; v = rd(os.path.basename(f), 1000)
            if v is None or v < -50 or v > 150: continue        # unplugged sensors read nonsense
            out["%s.%s" % (name, b)] = {"label": lbl(b + "_label", "%s %s" % (name, b)), "value": round(v, 2), "unit": "°C", "kind": "temp"}
        for f in sorted(glob.glob(os.path.join(d, "fan*_input"))):
            b = os.path.basename(f)[:-6]; label = lbl(b + "_label", "%s %s" % (name, b)); v = rd(os.path.basename(f))
            if v is None: continue
            is_flow = "flow" in label.lower() or (name == "quadro" and b == "fan5") or (name == "octo" and b == "fan9")
            if is_flow:
                out["%s.%s" % (name, b)] = {"label": label, "value": round(v / 10, 1), "unit": "L/h", "kind": "flow"}  # driver reports dL/h
            else:
                out["%s.%s" % (name, b)] = {"label": label, "value": v, "unit": "RPM", "kind": "rpm"}
        for f in sorted(glob.glob(os.path.join(d, "pwm[0-9]"))):
            b = os.path.basename(f); v = rd(b)
            if v is not None: out["%s.%s" % (name, b)] = {"label": "%s %s" % (name, b), "value": round(v / 255 * 100), "unit": "%", "kind": "percent"}
        for f in sorted(glob.glob(os.path.join(d, "power*_input"))):
            b = os.path.basename(f)[:-6]; v = rd(os.path.basename(f), 1e6)
            if v is not None: out["%s.%s" % (name, b)] = {"label": lbl(b + "_label", "%s %s" % (name, b)), "value": round(v, 2), "unit": "W", "kind": "power"}
    return out

def read_hwinfo(filter_text=""):
    """HWiNFO > Settings > HWiNFO Gadget: tick 'Enable reporting to Gadget' and report the sensors you want."""
    import winreg  # noqa: only on Windows
    out = {}
    try: key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\HWiNFO64\VSB")
    except OSError: return out
    vals, i = {}, 0
    while True:
        try: n, v, _ = winreg.EnumValue(key, i); vals[n] = v; i += 1
        except OSError: break
    j = 0
    while ("Label%d" % j) in vals:
        label, sensor = str(vals.get("Label%d" % j, "")), str(vals.get("Sensor%d" % j, ""))
        text = str(vals.get("Value%d" % j, "")); raw = fnum(vals.get("ValueRaw%d" % j, text))
        unit = re.sub(r"^[\s0-9.,\-]+", "", text).strip()
        if raw is not None and (not filter_text or filter_text.lower() in (sensor + " " + label).lower()):
            sid = "hwinfo.%d" % j
            out[sid] = {"label": label, "group": sensor, "value": raw, "unit": unit, "kind": classify(label, unit)}
        j += 1
    return out

def read_aquasuite_xml(path):
    """aquasuite > Data log > Automatic data export (XML file). Reads name/value/unit pairs wherever they appear."""
    out = {}
    try: root = ET.parse(path).getroot()
    except Exception as e: raise RuntimeError("can't read aquasuite export: %s" % e)
    strip = lambda t: t.split("}", 1)[-1].lower()
    n = 0
    for el in root.iter():
        kids = {strip(c.tag): (c.text or "").strip() for c in el}
        attrs = {k.split("}", 1)[-1].lower(): v for k, v in el.attrib.items()}
        name = kids.get("name") or kids.get("caption") or kids.get("title") or attrs.get("name")
        value = kids.get("value") or kids.get("rawvalue") or attrs.get("value")
        if name and value is not None and fnum(value) is not None:
            unit = kids.get("unit") or attrs.get("unit") or ""
            out["aq.%d" % n] = {"label": name, "value": fnum(value), "unit": unit, "kind": classify(name, unit)}; n += 1
    return out

# Aquacomputer QUADRO over USB HID, same report layout as the Linux aquacomputer_d5next driver
QUADRO_VID, QUADRO_PID, QUADRO_REPORT = 0x0C70, 0xF00D, 0xDC
QUADRO_TEMPS, QUADRO_FLOW, QUADRO_FANS = 0x34, 0x6E, (0x70, 0x7D, 0x8A, 0x97)   # fan block: +0 percent, +8 speed
_quadro = {"dev": None}

def read_quadro_usb():
    """Temps (4), fan/pump speeds (4) and flow from a USB-connected QUADRO. Needs the 'hidapi' Python package."""
    try: import hid
    except ImportError: raise RuntimeError("QUADRO over USB needs the hidapi package (pip install hidapi); the Windows exe includes it")
    if _quadro["dev"] is None:
        if not hid.enumerate(QUADRO_VID, QUADRO_PID):
            raise RuntimeError("no QUADRO found on USB: is its USB cable plugged into this PC? (Running from its own memory can't be read)")
        d = hid.device(); d.open(QUADRO_VID, QUADRO_PID); _quadro["dev"] = d
    d, buf = _quadro["dev"], []
    try:
        for _ in range(6):                     # wait for a full sensor report (report 1)
            buf = d.read(QUADRO_REPORT, 1500)
            if len(buf) >= QUADRO_FANS[-1] + 10 and buf[0] == 1: break
    except Exception as e:
        try: d.close()
        except Exception: pass
        _quadro["dev"] = None; raise RuntimeError("QUADRO read failed: %s" % e)
    if len(buf) < QUADRO_FANS[-1] + 10: raise RuntimeError("no sensor report from the QUADRO")
    be = lambda o: (buf[o] << 8) | buf[o + 1]
    out = {}
    for i in range(4):
        v = be(QUADRO_TEMPS + 2 * i)
        if v != 0x7FFF: out["quadro.temp%d" % (i + 1)] = {"label": "Sensor %d" % (i + 1), "value": v / 100.0, "unit": "°C", "kind": "temp"}
    for i, off in enumerate(QUADRO_FANS):
        out["quadro.fan%d" % (i + 1)] = {"label": "Fan %d" % (i + 1), "value": be(off + 8), "unit": "RPM", "kind": "rpm"}
    out["quadro.flow"] = {"label": "Flow", "value": be(QUADRO_FLOW) / 10.0, "unit": "L/h", "kind": "flow"}
    return out

class Cooling:
    def __init__(self, cfg): self.cfg, self.error, self.last_ok, self.source, self._procs = cfg, "", 0, "", (0, "")

    def _running(self, name):
        """Is a program with this name running? (Windows; checked at most every 15 s.)"""
        if not IS_WIN: return True
        if time.time() - self._procs[0] > 15:
            rc, out = run_cmd(["tasklist", "/fo", "csv", "/nh"], timeout=10)
            self._procs = (time.time(), out.lower() if rc == 0 else "")
        return not self._procs[1] or name.lower() in self._procs[1]

    def read(self):
        c = self.cfg["cooling"]
        if not c.get("enabled"): self.source = "off"; return {}
        src = c.get("source", "auto")
        if src == "auto": src = "hwinfo" if IS_WIN else "hwmon"
        self.source = src
        try:
            data = (read_hwmon(c["hwmon_root"]) if src == "hwmon" else read_hwinfo(c.get("hwinfo_filter", "")) if src == "hwinfo"
                    else read_aquasuite_xml(c["aquasuite_xml_path"]) if src == "aquasuite_xml"
                    else read_quadro_usb() if src == "quadro_usb" else {})
            self.error = "" if data else "no sensors found from %s" % src
            if data:
                # "fresh" means the source is still producing new readings, not just that old values can be read:
                # aquasuite leaves its last export file behind and HWiNFO can leave its last values when it closes.
                if src == "aquasuite_xml":
                    fresh = os.path.getmtime(c["aquasuite_xml_path"])
                    if time.time() - fresh > 20:
                        self.error = "aquasuite export isn't updating (last written %ds ago). Is aquasuite running?" % (time.time() - fresh)
                elif src == "hwinfo" and not self._running("hwinfo"):
                    fresh, self.error = self.last_ok or 1, "HWiNFO isn't running, so these readings are old"
                else:
                    fresh = time.time()
                self.last_ok = fresh or self.last_ok
        except Exception as e:
            data, self.error = {}, str(e)
        labels, hidden = c.get("labels", {}), set(c.get("hidden", []))
        for sid, s in data.items():
            s["id"] = sid; s["name"] = labels.get(sid) or s["label"]; s["hidden"] = sid in hidden
            if sid in c.get("pump_sensors", []): s["role"] = "pump"
            if sid == c.get("coolant_sensor"): s["role"] = "coolant"
            if sid == c.get("flow_sensor"): s["role"] = "flow"
        return data

# ------------------------------------------------------------------ miner
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

class Miner:
    def __init__(self, cfg):
        self.cfg, self.proc, self.started, self.lines = cfg, None, 0, collections.deque(maxlen=600)
        self.lock, self.stopping, self.exit_code, self.oc_args, self.devices, self.pool_override = threading.Lock(), False, None, [], [], None

    def running(self): return self.proc is not None and self.proc.poll() is None

    def command(self, pool=None):
        """pool: use this pool instead of the configured one (fallback while the solo node/stratum is down)."""
        m = dict(self.cfg["miner"]); m["pool"] = pool or m["pool"]
        devs = self.devices
        info = getattr(self, "gpu_info", {}) or {}
        using = devs or list(info)                                   # GPUs that will mine
        vendors = {info.get(d, ("nvidia",))[0] for d in using} or {"nvidia"}
        vidx = lambda v: [str(info.get(d, (v, d))[1]) for d in devs if info.get(d, ("nvidia",))[0] == v]
        if devs and len({v[0] for v in info.values()}) > 1:   # NVIDIA + AMD in the PC: SRBMiner numbers cards in PCI bus order (check its startup list)
            order = sorted(info, key=lambda d: (info[d][2] or "~", d))
            srb_ids = [str(order.index(d)) for d in devs if d in order]
        else:
            srb_ids = [str(info.get(d, ("nvidia", d))[1]) for d in devs]
        subs = {"wallet": m["wallet"], "worker": m["worker"], "pool": m["pool"], "password": m["password"], "api_port": str(m["api_port"])}
        fmt = lambda s: re.sub(r"\{(\w+)\}", lambda x: subs.get(x.group(1), x.group(0)), s)
        user = m["wallet"] + ("." + m["worker"] if m["worker"] else "")
        extra = split_cmd(fmt(m.get("extra_args", "")))
        fb = fmt(m.get("fallback_pool") or "").strip() if not pool else ""
        if m["type"] == "srbminer":    # SRBMiner fails over along comma-separated pool / wallet / password lists
            pools, users, pws = [fmt(m["pool"])], [user], [m["password"]]
            if fb: pools.append(fb); users.append(user); pws.append(m["password"])
            return ([m["path"], "--algorithm", "meowpow", "--pool", ",".join(pools), "--wallet", ",".join(users), "--password", ",".join(pws),
                     "--api-enable", "--api-port", str(m["api_port"]), "--disable-cpu"] +
                    (["--gpu-id", ",".join(srb_ids)] if devs else []) + self.oc_args + extra)
        if m["type"] == "meowpowminer":   # pool may be a full -P URL, e.g. stratum+tcp://{wallet}.{worker}@host:port
            url = fmt(m["pool"])
            if "@" not in url and "://" in url and m["wallet"]:
                sch, rest = url.split("://", 1); url = "%s://%s@%s" % (sch, user, rest)
            # CUDA for NVIDIA (-U), OpenCL for AMD (-G), both at once (-X)
            cmd = [m["path"], "-X" if len(vendors) > 1 else ("-G" if vendors == {"amd"} else "-U"), "-P", url]
            if fb:                       # meowpowminer moves to the next -P when one stops answering
                if "@" not in fb and "://" in fb and m["wallet"]:
                    sch, rest = fb.split("://", 1); fb = "%s://%s@%s" % (sch, user, rest)
                cmd += ["-P", fb]
            if devs and vidx("nvidia"): cmd += ["--cu-devices"] + vidx("nvidia")
            if devs and vidx("amd"): cmd += ["--cl-devices"] + vidx("amd")
            return cmd + ["--api-bind", "127.0.0.1:-%s" % m["api_port"]] + extra
        if m["type"] == "none": return []
        cmd = fmt(m.get("custom_command", ""))
        return split_cmd(cmd) if cmd else []

    def start(self):
        with self.lock:
            if self.running(): return True
            cmd = self.command(self.pool_override)
            if not cmd or not cmd[0]: LOG.add("error", "Miner command is empty: set the miner path in settings."); return False
            if os.path.isabs(cmd[0]) and not os.path.exists(cmd[0]):
                LOG.add("error", "Miner not found at %s" % cmd[0]); return False
            api_port = int(self.cfg["miner"].get("api_port") or 0)
            if api_port and port_open("127.0.0.1", api_port, 0.5):
                LOG.add("error", "Another miner is already running (port %s is in use). Close it first, then press Start." % api_port)
                return False
            show = bool(self.cfg.get("show_windows")) and IS_WIN
            log_path = None
            if show and self.cfg["miner"]["type"] == "srbminer":
                os.makedirs(LOG_DIR, exist_ok=True); log_path = os.path.join(LOG_DIR, "srbminer.log")
                cmd = cmd + ["--log-file", log_path, "--log-file-mode", "0"]
            try:
                self.proc, self.captured = spawn(cmd, show)
            except Exception as e:
                LOG.add("error", "Couldn't start miner: %s" % e); return False
            self.started, self.stopping, self.exit_code = time.time(), False, None
            threading.Thread(target=self._pump, args=(self.proc, log_path), daemon=True).start()
            LOG.add("info", "Miner started (pid %s)%s" % (self.proc.pid, " in its own window" if show else ""))
            return True

    def _pump(self, proc, log_path=None):
        if proc.stdout:
            for line in proc.stdout:
                line = ANSI.sub("", line.rstrip())
                if line: self.lines.append([time.time(), line])
        elif log_path:
            self.lines.append([time.time(), "(SRBMiner is in its own window; showing its log file)"])
            tail_file(log_path, self.lines, proc, from_end=False)
        else:
            self.lines.append([time.time(), "(the miner is in its own window)"])
        self.exit_code = proc.wait()

    def stop(self):
        with self.lock:
            if not self.running(): self.proc = None; return
            self.stopping = True; p = self.proc
            graceful = stop_gracefully(p, getattr(self, "captured", True))
            LOG.add("info", "Miner stopped" + (" (closed cleanly)" if IS_WIN and graceful else "")); self.proc = None

    def stats(self):
        m = self.cfg["miner"]; api = m.get("api", "auto")
        if api == "auto": api = {"srbminer": "srbminer", "meowpowminer": "ethminer"}.get(m["type"], "none")
        if not self.running() or api == "none": return {}
        try:
            return self._srb(m["api_port"]) if api == "srbminer" else self._eth(m["api_port"])
        except Exception as e:
            return {"api_error": str(e)[:120]}

    def _srb(self, port):
        d = http_json("http://127.0.0.1:%s/" % port, timeout=3)
        hr = find_key(d, lambda p: "hashrate" in p and p[-1] in ("total", "now") and "cpu" not in p)
        acc = find_key(d, lambda p: p[-1] == "accepted"); rej = find_key(d, lambda p: p[-1] == "rejected")
        pool = find_key(d, lambda p: p[-1] in ("pool", "url") and "pool" in "".join(p))
        per = []      # per-GPU hashrates, where SRBMiner lists them (e.g. "hashrate": {"gpu": {"gpu0": ..}})
        g = find_key(d, lambda p: p[-1] == "gpu" and "hashrate" in p)
        if isinstance(g, dict):
            for k in sorted(g, key=lambda x: int(re.sub(r"\D", "", x) or 0)):
                if k.lower() != "total" and fnum(g[k]) is not None: per.append(fnum(g[k]))
        return {"hashrate": fnum(hr), "accepted": fnum(acc), "rejected": fnum(rej), "pool": pool if isinstance(pool, str) else None, "per_gpu": per}

    def _eth(self, port):
        with socket.create_connection(("127.0.0.1", int(port)), timeout=3) as s:
            s.sendall(b'{"id":1,"jsonrpc":"2.0","method":"miner_getstat1"}\n')
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk: break
                buf += chunk
        r = json.loads(buf.decode())["result"]
        khs, acc, rej = (r[2].split(";") + ["0", "0", "0"])[:3]
        per = [fnum(x) * 1000 for x in (r[3].split(";") if len(r) > 3 and r[3] else []) if fnum(x) is not None]
        return {"hashrate": fnum(khs) * 1000 if fnum(khs) is not None else None, "accepted": fnum(acc), "rejected": fnum(rej),
                "pool": r[7] if len(r) > 7 else None, "per_gpu": per}

# ------------------------------------------------------------------ background processes (node, stratum)
class Proc:
    def __init__(self, name): self.name, self.proc, self.lines, self.started = name, None, collections.deque(maxlen=300), 0
    def running(self): return self.proc is not None and self.proc.poll() is None
    def start(self, cmd, show=False, log_file=None):
        if self.running(): return True
        if not cmd or not cmd[0]: LOG.add("error", "%s command is empty" % self.name); return False
        if os.path.isabs(cmd[0]) and not os.path.exists(cmd[0]): LOG.add("error", "%s not found at %s" % (self.name, cmd[0])); return False
        show = show and IS_WIN
        try:
            self.proc, self.captured = spawn(cmd, show)
        except Exception as e:
            LOG.add("error", "Couldn't start %s: %s" % (self.name, e)); return False
        self.started = time.time()
        threading.Thread(target=self._pump, args=(self.proc, log_file), daemon=True).start()
        LOG.add("info", "%s started (pid %s)%s" % (self.name, self.proc.pid, " in its own window" if show else "")); return True
    def _pump(self, p, log_file=None):
        if p.stdout:
            for line in p.stdout:
                line = ANSI.sub("", line.rstrip())
                if line: self.lines.append([time.time(), line])
        elif log_file:
            self.lines.append([time.time(), "(%s is in its own window; showing %s)" % (self.name, log_file)])
            tail_file(log_file, self.lines, p)
        else:
            self.lines.append([time.time(), "(%s is in its own window)" % self.name])
    def stop(self, grace=20):
        if not self.running(): self.proc = None; return
        stop_gracefully(self.proc, getattr(self, "captured", True), wait=grace)
        LOG.add("info", "%s stopped" % self.name); self.proc = None

def _host_port(url, default_port):
    u = urllib.parse.urlparse(url if "://" in url else "tcp://" + url)
    return (u.hostname or "", u.port or default_port, u.scheme)

def this_machine_ips():
    ips = {"127.0.0.1", "::1", "0.0.0.0", "localhost"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None): ips.add(info[4][0])
    except Exception: pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("10.255.255.255", 1)); ips.add(s.getsockname()[0]); s.close()
    except Exception: pass
    return ips

def port_open(host, port, timeout=1.5):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout): return True
    except Exception: return False

class Solo:
    """Decides pool vs solo from the miner's pool address, and runs meowcoind + a solo stratum when solo."""
    def __init__(self, rig):
        self.rig, self.node, self.stratum = rig, Proc("Meowcoin node"), Proc("Stratum")
        self.state, self.sync, self.info, self.node_external, self.active = "off", None, {}, False, False

    def _show(self): return bool(self.rig.cfg.get("show_windows"))

    def _node_log(self):
        """meowcoind's debug.log, shown in the app when the node has its own window."""
        d = self.rig.cfg["solo"].get("datadir") or (os.path.join(os.environ.get("APPDATA", ""), "Meowcoin") if IS_WIN
                                                    else os.path.expanduser("~/.meowcoin"))
        return os.path.join(d, "debug.log")

    def target(self):
        m = self.rig.cfg["miner"]
        if m.get("target") in ("pool", "solo"): return m["target"], "set in settings"
        host, port, scheme = _host_port(m.get("pool", ""), 3333)
        if scheme.startswith("http"): return "solo", "miner talks to the node directly"
        if not host: return "pool", "no pool address"
        local = this_machine_ips()
        try: resolved = {i[4][0] for i in socket.getaddrinfo(host, None)}
        except Exception: resolved = {host}
        if host in local or resolved & local or any(r.startswith("127.") for r in resolved):
            return "solo", "pool address %s is this PC" % host
        return "pool", "pool %s" % host

    def needs_stratum(self):
        m = self.rig.cfg["miner"]
        return not _host_port(m.get("pool", ""), 3333)[2].startswith("http")

    def rpc_ok(self):
        try: self.rig.chain.rpc("getblockcount"); return True
        except Exception: return False

    def node_cmd(self):
        c, n, m = self.rig.cfg["solo"], self.rig.cfg["node"], self.rig.cfg["miner"]
        port = _host_port(n.get("url") or "http://127.0.0.1:8819", 8819)[1]
        subs = {"rpcuser": n.get("user", ""), "rpcpass": n.get("password", ""), "rpcport": str(port), "wallet": m.get("wallet", ""),
                "datadir": c.get("datadir", ""), "stratum_port": str(c.get("stratum_port", 3333))}
        fmt = lambda t: re.sub(r"\{(\w+)\}", lambda x: subs.get(x.group(1), x.group(0)), t)
        args = split_cmd(fmt(c.get("node_args", "")))
        if c.get("datadir"): args.append("-datadir=" + c["datadir"])
        return [c.get("node_path", "")] + args, fmt

    def ensure(self):
        """Called every tick while solo mining is wanted. Returns True when the miner may start."""
        self.active = True
        c, n = self.rig.cfg["solo"], self.rig.cfg["node"]
        if not n.get("password"):
            n["password"] = secrets.token_urlsafe(16); self.rig.save_config(); LOG.add("info", "Generated an RPC password for the node")
        if not self.rpc_ok():
            if not self.node.running():
                self.node_external = False
                cmd, _ = self.node_cmd()
                self.state = "starting node"
                if not self.node.start(cmd, show=self._show(), log_file=self._node_log()): self.state = "node failed to start"; return False
            self.state = "waiting for node RPC"; return False
        if not self.node.running(): self.node_external = True
        try:
            bi = self.rig.chain.rpc("getblockchaininfo")
            self.sync = fnum(bi.get("verificationprogress"))
            self.info = {"blocks": bi.get("blocks"), "headers": bi.get("headers"), "ibd": bi.get("initialblockdownload")}
            try: self.info["peers"] = self.rig.chain.rpc("getconnectioncount")
            except Exception: pass
            if c.get("wait_for_sync", True) and (bi.get("initialblockdownload") or (self.sync or 0) < 0.9999):
                self.state = "node syncing %.2f%%" % ((self.sync or 0) * 100); return False
        except Exception as e:
            self.state = "node RPC error: %s" % str(e)[:80]; return False
        if self.needs_stratum():
            host, port, _ = _host_port(self.rig.cfg["miner"]["pool"], c.get("stratum_port", 3333))
            if not port_open(host or "127.0.0.1", port):
                if not c.get("stratum_command"):
                    self.state = "no stratum on port %s (set the stratum command, or use meowpowminer with an http:// node URL)" % port; return False
                if not self.stratum.running():
                    _, fmt = self.node_cmd()
                    if not self.stratum.start(split_cmd(fmt(c["stratum_command"])), show=self._show()):
                        self.state = "stratum failed to start"; return False
                self.state = "waiting for stratum on port %s" % port; return False
        self.state = "ready"; return True

    def shutdown(self, force=False):
        self.active = False
        if self.rig.cfg["solo"].get("keep_running", True) and not force:
            if self.state != "off": self.state = "idle (node kept running)" if self.node.running() or self.node_external else "off"
            return
        self.stratum.stop()
        if self.node.running():
            try: self.rig.chain.rpc("stop"); self.node.proc.wait(90)       # let meowcoind flush its database
            except Exception: pass
            self.node.stop()
        self.state = "off"

    def status(self):
        t, why = self.target()
        st = ("demo: node and stratum are simulated" if self.rig.demo else self.state) if t == "solo" else "not needed (pool mining)"
        return {"target": t, "why": why, "state": st, "sync": self.sync,
                "node_running": self.node.running(), "node_external": self.node_external, "stratum_running": self.stratum.running(),
                "stratum_external": t == "solo" and not self.stratum.running() and port_open("127.0.0.1", int(self.rig.cfg["solo"].get("stratum_port", 3333)), 0.3),
                "stratum_needed": self.needs_stratum(), **{k: v for k, v in self.info.items()}}

# ------------------------------------------------------------------ node health
class NodeHealth:
    """Checks the Meowcoin node once a minute and raises each problem once (and says when it's fixed)."""
    def __init__(self, rig):
        self.rig, self.state, self.since, self.raised, self.last = rig, {}, {}, set(), {}

    def _datadir(self):
        d = self.rig.cfg["solo"].get("datadir")
        return d or (os.path.join(os.environ.get("APPDATA", ""), "Meowcoin") if IS_WIN else os.path.expanduser("~/.meowcoin"))

    def check(self):
        r, c = self.rig, self.rig.cfg["solo"]
        solo = r.solo.target()[0] == "solo"
        if not c.get("health_checks", True) or r.demo: return
        now = time.time(); problems, info = {}, {"t": now}
        try:
            bi = r.chain.rpc("getblockchaininfo")
            info.update(blocks=bi.get("blocks"), headers=bi.get("headers"), ibd=bool(bi.get("initialblockdownload")),
                        sync=fnum(bi.get("verificationprogress")), size_gb=round((fnum(bi.get("size_on_disk")) or 0) / 1e9, 1) or None)
            try: info["peers"] = r.chain.rpc("getconnectioncount")
            except Exception: pass
            try:
                hdr = r.chain.rpc("getblockheader", [bi.get("bestblockhash")])
                info["tip_age_min"] = round((now - (fnum(hdr.get("time")) or now)) / 60, 1)
            except Exception: pass
            info["rpc"] = True
        except Exception as e:
            info["rpc"], info["error"] = False, str(e)[:120]
            if not solo: self.last = info; return            # pool mining and no node: nothing to watch
            problems["rpc"] = "the node isn't answering on RPC (%s)" % info["error"]
        if info.get("rpc"):
            if info.get("peers") == 0: problems["peers"] = "no peers: check the internet connection or the node's port"
            gap = (info.get("headers") or 0) - (info.get("blocks") or 0)
            if not info.get("ibd") and gap >= c.get("health_behind_blocks", 5):
                problems["behind"] = "%d blocks behind the network" % gap
            stale = c.get("health_stale_tip_minutes", 20)
            if stale and not info.get("ibd") and (info.get("tip_age_min") or 0) > stale:
                problems["stale"] = "no new block for %d minutes (the node may be stuck or cut off)" % info["tip_age_min"]
        try:
            import shutil
            dd = self._datadir()
            if os.path.isdir(dd):
                free = shutil.disk_usage(dd).free / 1e9; info["disk_free_gb"] = round(free, 1)
                if free < c.get("health_disk_min_gb", 5): problems["disk"] = "only %.1f GB free on the blockchain's drive" % free
        except Exception: pass
        if solo and r.want_running and r.solo.node.proc is not None and r.solo.node.proc.poll() is not None and not r.solo.node_external:
            problems["exited"] = "the node the agent started has quit (exit code %s)" % r.solo.node.proc.poll()
        # problems must last a little before alerting (peers: N minutes, others: 2 checks) so a blip doesn't page you
        wait = {"peers": c.get("health_no_peers_minutes", 5) * 60, "rpc": 150}
        for k in list(self.since):
            if k not in problems: self.since.pop(k)
        for k, msg in problems.items():
            self.since.setdefault(k, now)
            if k not in self.raised and now - self.since[k] >= wait.get(k, 90):
                self.raised.add(k); r.notify("node", "Node health: " + msg, "", "high")
        for k in list(self.raised):
            if k not in problems: self.raised.discard(k); LOG.add("info", "Node health: fixed (%s)" % k)
        info["problems"] = list(problems.values()); info["ok"] = not problems
        self.last = info

# ------------------------------------------------------------------ chain / pool / price
class Chain:
    def __init__(self, cfg):
        self.cfg, self.net, self.price, self.solo, self.pool, self.errors = cfg, {}, {}, {}, {}, {}
        self.coins, self.zpool, self.prices, self.price_sources = {}, {}, {}, {}   # scrypt coin networks, zpool estimates, CAD prices
        self.fx = {"CAD": 1.0}                                                    # units of each display currency per 1 CAD
        self.fx_boc, self.fx_info = {}, {}
        self.seen_tx, self.first_scan = set(), True
        self.mined_txs = None      # [(txid, unix time, amount)] of every block reward in the node's wallet

    def _prices(self, e):
        """LTC / DOGE / BTC in CAD: median of Coinbase, Kraken and CoinGecko. MEWC: nonkyc.io, CoinGecko as fallback."""
        src, fx = {"coinbase": {}, "kraken": {}, "coingecko": {}}, None
        for coin in ("BTC", "LTC", "DOGE"):
            try: src["coinbase"][coin] = fnum(http_json("https://api.coinbase.com/v2/prices/%s-CAD/spot" % coin, timeout=8)["data"]["amount"])
            except Exception as ex: self.errors["coinbase"] = str(ex)[:100]
        try:
            r = http_json("https://api.kraken.com/0/public/Ticker?pair=XBTCAD,XBTUSD,XBTEUR,XBTGBP,LTCUSD,XDGUSD", timeout=8).get("result") or {}
            last = {k: fnum(v["c"][0]) for k, v in r.items()}
            btc = {cur: next((v for k, v in last.items() if "XBT" in k and k.endswith(cur)), None) for cur in ("CAD", "USD", "EUR", "GBP")}
            btc_cad, btc_usd = btc["CAD"], btc["USD"]
            fx = btc_cad / btc_usd if btc_cad and btc_usd else None         # USD -> CAD from Kraken's own BTC pairs
            if btc_cad:                                                     # fallback display rates (Bank of Canada wins below)
                for cur in ("USD", "EUR", "GBP"):
                    if btc[cur]: self.fx[cur] = btc[cur] / btc_cad
            src["kraken"]["BTC"] = btc_cad
            for coin, tag in (("LTC", "LTC"), ("DOGE", "XDG")):
                usd = next((v for k, v in last.items() if tag in k and k.endswith("USD")), None)
                if usd and fx: src["kraken"][coin] = usd * fx
            self.errors.pop("kraken", None)
        except Exception as ex: self.errors["kraken"] = str(ex)[:100]
        try:
            d = http_json("https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,litecoin,dogecoin,meowcoin&vs_currencies=cad,usd&include_24hr_change=true", timeout=10)
            for coin, cid in (("BTC", "bitcoin"), ("LTC", "litecoin"), ("DOGE", "dogecoin")):
                src["coingecko"][coin] = fnum((d.get(cid) or {}).get("cad"))
            m = d.get("meowcoin") or {}
            if m.get("cad") and not e.get("manual_price_cad"):
                self.price = {"cad": m["cad"], "usd": m.get("usd"), "change24h": m.get("cad_24h_change"), "source": "CoinGecko", "t": time.time()}
            self.errors.pop("coingecko", None)
        except Exception as ex: self.errors["coingecko"] = str(ex)[:100]
        # MEWC: nonkyc.io (MEWC/USDT) first, converted to CAD; CoinGecko stays as the fallback set above
        if not fx:
            try: fx = fnum(http_json("https://api.coinbase.com/v2/prices/USDT-CAD/spot", timeout=8)["data"]["amount"])
            except Exception: fx = None
        nk = None
        for url in ("https://api.nonkyc.io/api/v2/market/getbysymbol/MEWC_USDT", "https://api.nonkyc.io/api/v2/ticker/MEWC_USDT",
                    "https://api.nonkyc.io/api/v2/tickers"):
            try:
                d = http_json(url, timeout=8)
                if isinstance(d, list): d = next((t for t in d if str(t.get("ticker_id") or t.get("symbol") or "").upper().replace("/", "_") == "MEWC_USDT"), {})
                v = find_key(d, lambda k: k[-1] in ("lastprice", "last_price", "lastpricenumber", "last"))
                ch = find_key(d, lambda k: k[-1] in ("changepercent", "change_percent", "pricechangepercent"))
                if fnum(v):
                    nk = {"usd": fnum(v), "change24h": fnum(ch)}; break
            except Exception as ex: self.errors["nonkyc"] = str(ex)[:100]
        if nk and fx and not e.get("manual_price_cad"):
            self.price = {"cad": nk["usd"] * fx, "usd": nk["usd"], "change24h": nk["change24h"] if nk["change24h"] is not None else self.price.get("change24h"),
                          "source": "nonkyc.io", "t": time.time()}
            self.errors.pop("nonkyc", None)
        if e.get("manual_price_cad"): self.price = {"cad": float(e["manual_price_cad"]), "usd": None, "source": "manual", "t": time.time()}
        now = time.time()           # display currencies: Bank of Canada daily rates (checked hourly), exchanges as the fallback
        if now - self.fx_info.get("checked", 0) > 3600 or self.fx_info.get("source") != "Bank of Canada":
            try:
                rates, used, want = boc_rates()
                self.fx_boc = rates
                self.fx_info = {"source": "Bank of Canada", "date": used, "rate_day": want, "checked": now,
                                "note": "" if used == want else "today's rates aren't published yet, using %s" % used}
                self.errors.pop("fx", None)
            except Exception as ex:
                self.errors["fx"] = "Bank of Canada: %s" % str(ex)[:90]; self.fx_info = dict(self.fx_info, checked=now)
        if self.fx_boc: self.fx.update(self.fx_boc)
        elif self.fx_info.get("source") != "exchanges": self.fx_info = dict(self.fx_info, source="exchanges (Bank of Canada unavailable)")
        if len(self.fx) < 4:          # Kraken missing a pair: Coinbase's exchange rates
            try:
                rates = http_json("https://api.coinbase.com/v2/exchange-rates?currency=CAD", timeout=8)["data"]["rates"]
                for cur in ("USD", "EUR", "GBP"): self.fx.setdefault(cur, fnum(rates.get(cur)))
            except Exception as ex: self.errors["fx"] = str(ex)[:100]
        for coin in ("BTC", "LTC", "DOGE"):
            vals = sorted(v for v in (src[k].get(coin) for k in src) if v)
            if vals: self.prices[coin] = vals[len(vals) // 2] if len(vals) % 2 else (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2
        if any(src[k] for k in src): self.errors.pop("coinbase", None) if src["coinbase"] else None
        self.price_sources = src

    def rpc(self, method, params=None):
        n = self.cfg["node"]
        auth = base64.b64encode(("%s:%s" % (n["user"], n["password"])).encode()).decode()
        r = http_json(n["url"], {"jsonrpc": "1.0", "id": "rig", "method": method, "params": params or []},
                      headers={"Authorization": "Basic " + auth}, timeout=10)
        if r.get("error"): raise RuntimeError(r["error"])
        return r["result"]

    def refresh(self, notify):
        e = self.cfg["economics"]; net = {}
        if self.cfg["node"]["url"]:
            try:
                mi = self.rpc("getmininginfo")
                diff = mi.get("difficulty")
                if isinstance(diff, dict):   # dual-algo nodes may list one per algorithm: take MeowPow's
                    diff = next((fnum(v) for k, v in diff.items() if re.search(r"meow|progpow|kawpow", k, re.I) and fnum(v)), None) or \
                           next((fnum(v) for v in diff.values() if fnum(v)), None)
                else:
                    diff = fnum(next((mi[k] for k in mi if re.search(r"difficulty.*(meow|progpow|kawpow)", k, re.I)), None)) or fnum(diff)
                net.update({"height": mi.get("blocks"), "difficulty": diff, "nethash": fnum(mi.get("networkhashps")), "source": "node"})
                try:   # the block reward straight from the chain (coinbase value of the next block)
                    try: tpl = self.rpc("getblocktemplate", [{"rules": ["segwit"]}])
                    except Exception: tpl = self.rpc("getblocktemplate")
                    cv = fnum(tpl.get("coinbasevalue"))
                    if cv: net["block_reward"] = cv / 1e8
                except Exception: pass
                self.errors.pop("node", None)
            except Exception as ex: self.errors["node"] = str(ex)[:160]
        if e.get("network_source", "auto") in ("auto", "whattomine") and not net.get("nethash"):
            try:
                # hr=100 MH/s: WhatToMine's own reward estimate already accounts for MeowPow's share of blocks
                w = http_json("https://whattomine.com/coins/354.json?hr=100&p=0&fee=0&cost=0", timeout=10)
                est = fnum(w.get("estimated_rewards"))
                net.update({"nethash": net.get("nethash") or fnum(w.get("nethash")), "difficulty": net.get("difficulty") or fnum(w.get("difficulty")),
                            "block_time": fnum(w.get("block_time")), "wtm_reward": fnum(w.get("block_reward")),
                            "per_mhs_day": est / 100 if est else None,
                            "height": net.get("height") or w.get("last_block"), "source": net.get("source", "whattomine")})
                self.errors.pop("whattomine", None)
            except Exception as ex: self.errors["whattomine"] = str(ex)[:160]
        if e.get("manual_network_mhs"): net["nethash"] = float(e["manual_network_mhs"]) * 1e6; net["source"] = "manual"
        net["difficulty_raw"] = net.get("difficulty")
        net["difficulty"] = meowpow_difficulty(net.get("difficulty"), net.get("nethash"), e.get("block_time_seconds", 120))
        net.setdefault("block_time", e.get("block_time_seconds", 120)); net["block_time"] = net["block_time"] or e.get("block_time_seconds", 120)
        net["block_reward"] = float(e.get("block_reward") or 1500)      # fixed reward from settings (default 1,500 MEWC)
        if net.get("per_mhs_day") and net.get("wtm_reward"): net["per_mhs_day"] *= net["block_reward"] / net["wtm_reward"]
        if net.get("nethash"): self.net = dict(net, t=time.time())
        # scrypt merged-mining coins + zpool, only if an ASIC needs them
        asics = self.cfg.get("asics", [])
        if any(a.get("algo", "scrypt") == "scrypt" and a.get("payout", "merged") == "merged" for a in asics):
            for coin, wid in (("LTC", 4), ("DOGE", 6), ("MEWC", 455)):
                try:
                    w = http_json("https://whattomine.com/coins/%d.json" % wid, timeout=10)
                    self.coins[coin] = {"nethash": fnum(w.get("nethash")), "block_time": fnum(w.get("block_time")),
                                        "block_reward": fnum(w.get("block_reward")), "t": time.time()}
                    self.errors.pop("whattomine_" + coin, None)
                except Exception as ex: self.errors["whattomine_" + coin] = str(ex)[:120]
            if self.coins.get("MEWC"):   # MEWC's scrypt side gets about half of the blocks; use per-algo block time + node reward
                self.coins["MEWC"]["block_time"] = e.get("scrypt_block_time_seconds", 120)
                self.coins["MEWC"]["block_reward"] = float(e.get("block_reward") or 1500)
        if any(a.get("payout") == "zpool" for a in asics):
            try:
                z = http_json("https://www.zpool.ca/api/status", timeout=15)
                self.zpool = {k: {"est": fnum(v.get("estimate_last24h")) or fnum(v.get("estimate_current")), "factor": fnum(v.get("mbtc_mh_factor")) or 1}
                              for k, v in z.items() if k in ("sha256", "scrypt", "meowpow")}
                self.errors.pop("zpool", None)
            except Exception as ex: self.errors["zpool"] = str(ex)[:120]
        self._prices(e)
        # solo earnings from the node's wallet
        if self.cfg["node"]["url"] and self.cfg["node"].get("wallet", True):
            try:
                txs = self.rpc("listtransactions", ["*", 1000])
                mined = [t for t in txs if t.get("category") in ("generate", "immature")]
                total = sum(fnum(t.get("amount")) or 0 for t in mined if t.get("category") == "generate")
                imm = sum(fnum(t.get("amount")) or 0 for t in mined if t.get("category") == "immature")
                new = [t for t in mined if t.get("txid") not in self.seen_tx]
                if new and not self.first_scan:
                    for t in new: notify("block", "Block found! +%s MEWC" % t.get("amount"), "Solo block at height %s" % t.get("blockheight", "?"))
                self.seen_tx |= {t.get("txid") for t in mined}; self.first_scan = False
                last = max((t.get("time", 0) for t in mined), default=0)
                self.mined_txs = [(t.get("txid"), t.get("time") or t.get("blocktime") or 0, fnum(t.get("amount")) or 0)
                                  for t in mined if t.get("txid")]
                self.solo = {"blocks": len(mined), "mature": round(total, 4), "immature": round(imm, 4), "last_block": last, "t": time.time()}
                self.errors.pop("wallet", None)
            except Exception as ex: self.errors["wallet"] = str(ex)[:160]
        ps = self.cfg["pool_stats"]
        if ps.get("url"):
            try:
                d = http_json(ps["url"], timeout=10)
                self.pool = {"balance": fnum(json_path(d, ps.get("balance_path"))), "paid": fnum(json_path(d, ps.get("paid_path"))),
                             "hashrate": fnum(json_path(d, ps.get("hashrate_path"))), "unit": ps.get("unit", "MEWC"), "t": time.time()}
                self.errors.pop("pool", None)
            except Exception as ex: self.errors["pool"] = str(ex)[:160]

# ------------------------------------------------------------------ processes
def running_processes():
    if IS_WIN:
        rc, out = run_cmd(["tasklist", "/FO", "CSV", "/NH"], timeout=10)
        return {l.split('","')[0].strip('"').lower() for l in out.splitlines() if l.startswith('"')}
    # Linux (any distro): read /proc. `ps -o comm` cuts names to 15 characters, so long game names never matched.
    # Each process gives its short name, its full program name, and for Wine/Proton games the Windows .exe name.
    names = set()
    try: pids = [d for d in os.listdir("/proc") if d.isdigit()]
    except OSError: pids = []
    for pid in pids:
        try:
            with open("/proc/%s/comm" % pid, encoding="utf-8", errors="replace") as f: names.add(f.read().strip().lower())
            with open("/proc/%s/cmdline" % pid, "rb") as f: argv = f.read().split(b"\0")
            a0 = argv[0].decode("utf-8", "replace") if argv and argv[0] else ""
            if a0: names.add(re.split(r"[\\/]", a0)[-1].lower())
            for a in argv[1:3]:                 # wine / proton: "wine C:\\Games\\game.exe" or ".../game.exe"
                a = a.decode("utf-8", "replace")
                if a.lower().endswith(".exe"): names.add(re.split(r"[\\/]", a)[-1].lower())
        except OSError: continue
    names.discard("")
    if names: return names
    rc, out = run_cmd(["ps", "-eo", "comm="], timeout=10)     # no /proc (unusual): fall back to ps
    return {l.strip().lower() for l in out.splitlines() if l.strip()}

# ------------------------------------------------------------------ GPU tuning lookup (hashrate.no + WhatToMine)
# hashrate.no: free API key (hashrate.no/account), 100 calls a month on the free plan, so answers are cached on disk.
# Its response fields aren't documented, so they're read by name patterns; the last raw answers are kept in
# lookup_raw.json (next to config.json) and shown at /api/lookup/raw to fix the patterns if hashrate.no changes them.

def _nk(k): return re.sub(r"[^a-z0-9]", "", str(k).lower())

def gpu_key(name):
    """'NVIDIA GeForce RTX 4070 SUPER' / 'RTX 4070 Super' / '4070S' -> '4070s'."""
    n = _nk(name)
    for p in ("nvidia", "geforce", "amd", "radeon", "intel", "arc", "rtx", "gtx", "rx"):
        if n.startswith(p): n = n[len(p):]
    for p in ("nvidia", "geforce", "amd", "radeon", "intel", "arc", "rtx", "gtx", "rx"):
        if n.startswith(p): n = n[len(p):]
    return n.replace("super", "s").replace("laptopgpu", "m")

def _gpu_match(cand, key):
    c = gpu_key(cand)
    return c == key or re.sub(r"\d+gb$", "", c) == key or c == re.sub(r"\d+gb$", "", key)

def _num_unit(v):
    """135.08 / '135.08 Th/s' / '240 w' / 'Not set' -> (number or None, unit)."""
    if isinstance(v, bool) or v is None: return None, ""
    if isinstance(v, (int, float)): return float(v), ""
    m = re.match(r"\s*([-+]?\d[\d,]*\.?\d*)\s*([A-Za-z/%]*)", str(v))
    return (float(m.group(1).replace(",", "")), m.group(2)) if m else (None, "")

def _flat(d, out=None, depth=0):
    """Nested dict -> one level (first key wins), so {'settings': {'coreOffset': 300}} reads like {'coreOffset': 300}."""
    out = {} if out is None else out
    for k, v in d.items():
        if isinstance(v, dict) and depth < 4: _flat(v, out, depth + 1)
        elif _nk(k) not in out: out[_nk(k)] = v
    return out

def _pick(f, *names):
    for n in names:
        if n in f and f[n] not in (None, "", "Not set", "not set", "N/A"): return f[n]
    return None

def _walk(o, parent=None):
    if isinstance(o, dict):
        yield parent, o
        for k, v in o.items(): yield from _walk(v, k)
    elif isinstance(o, list):
        for v in o: yield from _walk(v, parent)

NAME_KEYS = ("name", "device", "devicename", "gpu", "gpuname", "model", "hardware", "card", "id", "key", "slug")
COIN_KEYS = ("coin", "ticker", "symbol", "cointicker", "coinsymbol", "currency", "tag")

def _tune(f):
    """A benchmark record (flattened) -> our tune fields."""
    def n(*k): return _num_unit(_pick(f, *k))[0]
    hr, unit = _num_unit(_pick(f, "hashrate", "speed", "hash", "hashrateraw"))
    unit = _pick(f, "hashrateunit", "unit", "units") or unit
    return {"coin": str(_pick(f, *COIN_KEYS) or "").upper(), "algo": _pick(f, "algorithm", "algo", "algoname") or "",
            "core_offset": n("coreoffset", "coreclockoffset", "coff", "occoreclockoffset"),
            "core_clock": n("coreclock", "corelock", "lockcoreclock", "coreclocklock", "cclk", "occorelock"),
            "mem_offset": n("memoryoffset", "memoffset", "memoryclockoffset", "memclockoffset", "moff"),
            "mem_clock": n("memoryclock", "memclock", "memorylock", "lockmemoryclock", "memoryclocklock", "mclk"),
            "power_limit": n("powerlimit", "pl", "plimit"),
            "fan": n("fan", "fanspeed"),
            "hashrate": hr, "unit": unit or "",
            "power": n("powerreported", "power", "watt", "watts", "powerusage", "powermeasured"),
            "efficiency": n("efficiency"),
            "revenue": n("revenue", "revenueusd", "revenue24h"), "profit": n("profit", "profitusd", "profit24h"),
            "miner": _pick(f, "miner", "minername", "software") or "", "os": _pick(f, "os", "operatingsystem") or "",
            "user": _pick(f, "user", "username", "author", "submittedby") or "", "memory": _pick(f, "memory", "memorytype", "vram") or ""}

class Lookup:
    def __init__(self, cfg_path):
        self.path = os.path.join(os.path.dirname(os.path.abspath(cfg_path)), "lookup_cache.json")
        self.raw_path = os.path.join(os.path.dirname(os.path.abspath(cfg_path)), "lookup_raw.json")
        try: self.cache = json.load(open(self.path, encoding="utf-8"))
        except Exception: self.cache = {}
        self.lock = threading.Lock()

    def _save(self):
        try:
            with open(self.path, "w", encoding="utf-8") as f: json.dump(self.cache, f)
        except OSError: pass

    def _get(self, name, url, hours, force, headers=None, data=None):
        """Cached HTTP JSON; counts hashrate.no calls per month."""
        c = self.cache.get(name)
        if c and not force and time.time() - c["t"] < hours * 3600: return c["data"], True
        d = http_json(url, data=data, headers=headers, timeout=30)
        month = time.strftime("%Y-%m")
        calls = self.cache.setdefault("calls", {})
        if "hashrate.no" in url: calls[month] = calls.get(month, 0) + 1
        self.cache[name] = {"t": time.time(), "data": d}; self._save()
        try:
            raw = json.load(open(self.raw_path, encoding="utf-8")) if os.path.exists(self.raw_path) else {}
            s = json.dumps(d)
            raw[name] = d if len(s) < 400000 else {"truncated": True, "start": s[:400000]}
            with open(self.raw_path, "w", encoding="utf-8") as f: json.dump(raw, f)
        except Exception: pass
        return d, False

    def run(self, rig, gpu_name, force=False):
        """MEWC only: hashrate and overclocks for one GPU from hashrate.no, WhatToMine as the fallback when hashrate.no
        doesn't list MEWC for that card, your collector server, and this rig's own measurement. Profit is worked out the
        same way for every row (live MEWC price and difficulty, your electricity price), so they compare fairly."""
        cfg = rig.cfg.get("lookup") or {}
        hours = fnum(cfg.get("cache_hours")) or 12
        key = gpu_key(gpu_name)
        cur, per = rig.cur()
        usd_per_cad = rig.chain.fx.get("USD") or ((rig.chain.price.get("usd") or 0) / (rig.chain.price.get("cad") or 1)) or 0.72
        rate_cad = on_now(rig._e()).get("rate") or 0
        pc = max(0.0, min(1.0, round(rate_cad * usd_per_cad, 3)))
        net, price = rig.chain.net, rig.chain.price.get("cad")

        def money(hs, watts):
            """(MEWC/day, revenue/day, profit/day in your currency) at this hashrate (H/s) and power (W)."""
            if not hs: return None, None, None
            if net.get("per_mhs_day"): mewc = hs / 1e6 * net["per_mhs_day"]
            elif net.get("nethash"): mewc = hs / net["nethash"] * 86400 / (net.get("block_time") or 60) * (net.get("block_reward") or 0)
            else: return None, None, None
            if not price: return mewc, None, None
            rev = mewc * price; cost = (watts or 0) * 24 / 1000 * rate_cad
            return round(mewc), round(rev * per, 4), (round((rev - cost) * per, 4) if watts else None)

        def to_hs(v, unit):
            if v is None: return None
            u = (unit or "").lower()
            mult = 1e12 if u.startswith("t") else 1e9 if u.startswith("g") else 1e6 if u.startswith("m") else 1e3 if u.startswith("k") else (1 if u else (1e6 if v < 1e4 else 1))
            return v * mult

        out = {"gpu": gpu_name, "key": key, "coin": "MEWC", "currency": cur, "symbol": CUR_SYMBOL.get(cur, "$") if cur != "CAD" else "C$",
               "power_cost_usd": pc, "rows": [], "tunes": [], "errors": {}, "sources": [], "miner_type": rig.cfg["miner"]["type"],
               "afterburner": "msiafterburner.exe" in rig.procs, "on_hashrate_no": False}

        def row(name, hs, watts, extra=None):
            mewc, rev, prof = money(hs, watts)
            out["rows"].append(dict({"source": name, "hashrate": hs, "power": watts, "mewc_day": mewc, "revenue_cur": rev, "profit_cur": prof}, **(extra or {})))

        hk = (cfg.get("hashrate_no_key") or "").strip()
        if hk:
            q = urllib.parse.quote(hk)
            try:
                est, cached = self._get("hrno_est_%s" % pc, "https://hashrate.no/api/v2/gpuEstimates?apiKey=%s&powerCost=%s" % (q, pc), hours, force)
                hit = None
                for pkey, d in _walk(est):
                    names = [d.get(k) for k in d if _nk(k) in NAME_KEYS and isinstance(d.get(k), str)]
                    if not (any(_gpu_match(x, key) for x in names) or (pkey and _gpu_match(pkey, key))): continue
                    for ck, e in _walk(d):
                        if e is d or not isinstance(e, dict): continue
                        f = _flat(e)
                        if str(_pick(f, *COIN_KEYS) or ck or "").upper() != "MEWC": continue
                        if _pick(f, "hashrate", "profit", "revenue") is None: continue
                        hit = _tune(f); break
                    if hit: break
                out["sources"].append("hashrate.no%s" % (" (cached)" if cached else ""))
                if hit and hit["hashrate"]:
                    out["on_hashrate_no"] = True
                    row("hashrate.no", to_hs(hit["hashrate"], hit["unit"]), hit["power"])
            except Exception as ex: out["errors"]["hashrate.no"] = str(ex)[:160]
            try:
                bm, cached = self._get("hrno_bench_mewc", "https://hashrate.no/api/v2/benchmarks?apiKey=%s&coin=MEWC" % q, hours, force)
                for pkey, d in _walk(bm):
                    f = _flat(d)
                    nm = [f[k] for k in NAME_KEYS if isinstance(f.get(k), str)]
                    if not any(_gpu_match(x, key) for x in nm): continue
                    t = _tune(f)
                    if t["coin"] and t["coin"] != "MEWC": continue
                    if t["hashrate"] is None and t["core_clock"] is None and t["mem_clock"] is None: continue
                    t["source"] = "hashrate.no"; t["hs"] = to_hs(t["hashrate"], t["unit"]); out["tunes"].append(t)
                if out["tunes"]: out["on_hashrate_no"] = True
            except Exception as ex: out["errors"]["hashrate.no benchmarks"] = str(ex)[:160]
            out["calls_this_month"] = self.cache.get("calls", {}).get(time.strftime("%Y-%m"), 0)
        else:
            out["errors"]["hashrate.no"] = "no API key yet (Settings > GPU tuning lookup)"

        # WhatToMine: used when hashrate.no doesn't list MEWC for this card (or there's no hashrate.no key)
        wt = (cfg.get("whattomine_token") or "").strip()
        if not out["on_hashrate_no"]:
            if wt:
                try:
                    gl, cached = self._get("wtm_gpus", "https://whattomine.com/api/v1/gpus", hours, force, headers={"Authorization": "Token " + wt})
                    lst = gl if isinstance(gl, list) else (gl or {}).get("data", [])
                    g = next((x for x in lst if _gpu_match(x.get("name", ""), key)), None)
                    a = next((x for x in (g or {}).get("algorithms", []) if _nk(x.get("name")) == "meowpow"), None)
                    out["sources"].append("WhatToMine%s" % (" (cached)" if cached else ""))
                    if a and a.get("hashrate"):
                        hs = fnum(a["hashrate"]); hs = hs * 1e6 if hs and hs < 1e4 else hs     # MH/s or H/s
                        row("WhatToMine", hs, fnum(a.get("power")), {"note": "hashrate.no doesn't list MEWC for this card"})
                    elif g: out["errors"]["WhatToMine"] = "no MeowPow hashrate for %s" % gpu_name
                    else: out["errors"]["WhatToMine"] = "%s isn't in WhatToMine's GPU list" % gpu_name
                except Exception as ex: out["errors"]["WhatToMine"] = str(ex)[:160]
            else:
                out["errors"]["WhatToMine"] = ("hashrate.no doesn't list MEWC for this card. " if hk else "") + \
                    "Add a WhatToMine API token in Settings > GPU tuning lookup to use WhatToMine's MeowPow numbers instead."

        # your collector server: MeowPow tunes measured on real rigs
        cu = ((rig.cfg.get("oc_share") or {}).get("url") or "").rstrip("/")
        if cu:
            try:
                h = {"Authorization": "Bearer " + rig.cfg["oc_share"]["token"]} if rig.cfg["oc_share"].get("token") else {}
                rs = http_json(cu + "/api/results?gpu=" + urllib.parse.quote(key) + "&coin=MEWC", headers=h, timeout=10)
                for x in rs.get("results", []):
                    if (x.get("coin") or "MEWC").upper() != "MEWC": continue
                    st = x.get("settings") or {}
                    t = {"coin": "MEWC", "algo": "MeowPow", "hashrate": x.get("hashrate"), "unit": "", "hs": x.get("hashrate"), "power": x.get("power"),
                         "efficiency": None, "revenue": None, "profit": None, "miner": x.get("miner", ""), "os": "", "memory": "", "source": "your server",
                         "user": "%d rig%s, %g h" % (x.get("rigs", 1), "s" if x.get("rigs", 1) != 1 else "", round((x.get("minutes") or 0) / 60, 1)),
                         "community": True, "offsets": x.get("offsets"), "rejected_pct": x.get("rejected_pct"), "crashes": x.get("crashes")}
                    t.update({k: st.get(k) for k in OC_SET_KEYS})
                    out["tunes"].append(t)
                out["sources"].append("your server")
            except Exception as ex: out["errors"]["your server"] = str(ex)[:160]

        # this rig, measured (only when the lookup is for a card this rig has)
        st = rig.snapshot or {}
        mine = [g for g in (st.get("gpus") or []) if _gpu_match(g.get("name") or "", key)]
        ph = st.get("per_gpu_hashrate") or []
        if mine and (st.get("miner") or {}).get("hashrate"):
            gl = st.get("gpus") or []
            hs = (ph[gl.index(mine[0])] if gl.index(mine[0]) < len(ph) and ph[gl.index(mine[0])] else (st["miner"]["hashrate"] if len(gl) == 1 else None))
            if hs: row("This rig (now)", hs, mine[0].get("power"), {"mine": True})

        for t in out["tunes"]:
            mewc, rev, prof = money(t.get("hs"), t.get("power"))
            t.update({"mewc_day": mewc, "revenue_cur": rev, "profit_cur": prof})
        human = lambda hs: (round(hs / 1e6, 2), "Mh/s") if hs else (None, "")
        for t in out["tunes"]: t["hashrate"], t["unit"] = human(t.get("hs"))
        for r in out["rows"]: r["hashrate"], r["unit"] = human(r.get("hashrate"))
        out["tunes"].sort(key=lambda t: (-(t["profit_cur"] if t.get("profit_cur") is not None else -1e9), -(t.get("hs") or 0)))
        if out["tunes"]:
            if out["tunes"][0].get("profit_cur") is not None: out["tunes"][0]["best"] = True
            max(out["tunes"], key=lambda t: t.get("hs") or 0)["fastest"] = True
        out["updated"] = time.time()
        return out


# ------------------------------------------------------------------ overclock results (stored locally, shared only by hand)
OC_SET_KEYS = ("power_limit", "core_offset", "mem_offset", "core_clock", "mem_clock", "fan")

class OcLog:
    """Records how each overclock profile really performs on each GPU: average hashrate, power, real clocks, shares.
    Kept in oc_results.json next to config.json. Nothing is sent anywhere unless you tap Submit (twice) in the app."""
    def __init__(self, cfg_path):
        self.path = os.path.join(os.path.dirname(os.path.abspath(cfg_path)), "oc_results.json")
        try: self.data = json.load(open(self.path, encoding="utf-8"))
        except Exception: self.data = {"results": {}}
        self.data.setdefault("results", {})
        self.last_save = time.time(); self.lock = threading.Lock(); self.shares = {}; self.driver = None

    def save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f: json.dump(self.data, f, indent=1)
            os.replace(tmp, self.path); self.last_save = time.time()
        except OSError: pass

    def _driver(self, rig):
        if self.driver is None:
            rc, out = run_cmd([rig.cfg["gpu"].get("nvidia_smi") or "nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"], timeout=10)
            self.driver = out.strip().splitlines()[0].strip() if rc == 0 and out.strip() else ""
        return self.driver

    def sample(self, rig, dt_s):
        """Called every loop while mining (after warm-up)."""
        st = rig.snapshot or {}; mi = st.get("miner") or {}
        if not mi.get("running") or not mi.get("hashrate") or rig.safety.get("tripped"): return
        if time.time() - rig.miner.started < rig.cfg["miner"].get("warmup_seconds", 120): return
        gl, ph = st.get("gpus") or [], st.get("per_gpu_hashrate") or []
        mt = rig.cfg["miner"]["type"]; ab = "msiafterburner.exe" in rig.procs
        acc, rej = mi.get("accepted") or 0, mi.get("rejected") or 0
        for i, g in enumerate(gl):
            idx = g.get("index"); hr = ph[i] if i < len(ph) and ph[i] else (mi["hashrate"] if len(gl) == 1 else None)
            if not hr: continue
            p = rig._profile(idx) or {"name": "(no profile)"}
            sets = {k: fnum(p.get(k)) for k in OC_SET_KEYS}
            offs_applied = mt == "srbminer" or not (sets["core_offset"] or sets["mem_offset"]) or ab
            key = hashlib.sha1(json.dumps([g.get("name"), mt, sets, "afterburner" if (ab and mt != "srbminer") else ""], sort_keys=True).encode()).hexdigest()[:16]
            with self.lock:
                r = self.data["results"].get(key)
                if not r:
                    r = self.data["results"][key] = {"id": key, "gpu": g.get("name"), "gpu_key": gpu_key(g.get("name") or ""), "vram_mb": g.get("vram_total"),
                        "coin": "MEWC", "algo": "MeowPow", "miner": mt, "profile": p.get("name"), "settings": sets,
                        "offsets": "applied by SRBMiner" if mt == "srbminer" else ("via MSI Afterburner (not verified)" if ab else "ignored (no Afterburner)") if (sets["core_offset"] or sets["mem_offset"]) else "none",
                        "vendor": g.get("vendor", "nvidia"), "brand": g.get("brand") or "", "vbios": g.get("vbios") or "",
                        "os": "Windows" if IS_WIN else platform.system(), "pl_default": g.get("power_default"),
                        "driver": g.get("driver") or (self._driver(rig) if g.get("vendor", "nvidia") == "nvidia" else ""),
                        "first": time.time(), "seconds": 0, "hr_sum": 0.0, "hr_max": 0.0,
                        "p_sum": 0.0, "p_n": 0, "core_sum": 0.0, "mem_sum": 0.0, "clk_n": 0, "temp_max": None,
                        "accepted": 0, "rejected": 0, "crashes": 0, "submitted": None}
                r["seconds"] += dt_s; r["hr_sum"] += hr * dt_s; r["hr_max"] = max(r["hr_max"], hr); r["last"] = time.time()
                if g.get("power"): r["p_sum"] += g["power"] * dt_s; r["p_n"] += dt_s
                if g.get("core_clock") and g.get("mem_clock"): r["core_sum"] += g["core_clock"] * dt_s; r["mem_sum"] += g["mem_clock"] * dt_s; r["clk_n"] += dt_s
                for k in ("temp", "mem_temp", "hotspot", "fan", "util"):      # averages and peaks, where the card reports them
                    if g.get(k) is not None:
                        r[k + "_sum"] = r.get(k + "_sum", 0.0) + g[k] * dt_s; r[k + "_n"] = r.get(k + "_n", 0) + dt_s
                        r[k + "_max"] = max(r.get(k + "_max") or g[k], g[k])
                if len(gl) == 1:      # shares only make sense per GPU with one card
                    la, lr = self.shares.get(key, (acc, rej))
                    if acc >= la and rej >= lr: r["accepted"] += acc - la; r["rejected"] += rej - lr
                    self.shares[key] = (acc, rej)
        if time.time() - self.last_save > 60: self.save()

    def crashed(self, rig):
        """The miner crashed: count it against the profiles in use."""
        with self.lock:
            for r in self.data["results"].values():
                if r.get("last") and time.time() - r["last"] < 120: r["crashes"] = r.get("crashes", 0) + 1
        self.save()

    @staticmethod
    def _avg(r, k):
        return round(r[k + "_sum"] / r[k + "_n"], 1) if r.get(k + "_n") else None

    @staticmethod
    def summary(r):
        sec = r["seconds"] or 1
        hr = r["hr_sum"] / sec; pw = r["p_sum"] / r["p_n"] if r.get("p_n") else None
        return {"id": r["id"], "gpu": r["gpu"], "gpu_key": r.get("gpu_key"), "vram_mb": r.get("vram_mb"), "coin": r["coin"], "algo": r["algo"],
                "miner": r["miner"], "profile": r.get("profile"), "settings": r["settings"], "offsets": r.get("offsets"), "driver": r.get("driver"),
                "vendor": r.get("vendor", "nvidia"), "brand": r.get("brand", ""), "vbios": r.get("vbios", ""), "os": r.get("os", ""),
                "pl_default": r.get("pl_default"),
                "date": time.strftime("%Y-%m-%d", time.localtime(r.get("first") or time.time())),
                "gpu_temp_avg": OcLog._avg(r, "temp"), "gpu_temp_max": r.get("temp_max"), "mem_temp_avg": OcLog._avg(r, "mem_temp"),
                "mem_temp_max": r.get("mem_temp_max"), "hotspot_max": r.get("hotspot_max"), "fan_avg": OcLog._avg(r, "fan"), "util_avg": OcLog._avg(r, "util"),
                "minutes": round(r["seconds"] / 60, 1), "hashrate": round(hr), "hashrate_max": round(r["hr_max"]),
                "power": round(pw, 1) if pw else None, "efficiency_kh_w": round(hr / 1000 / pw, 2) if pw else None,
                "core_clock_avg": round(r["core_sum"] / r["clk_n"]) if r.get("clk_n") else None,
                "mem_clock_avg": round(r["mem_sum"] / r["clk_n"]) if r.get("clk_n") else None,
                "accepted": r.get("accepted", 0), "rejected": r.get("rejected", 0), "crashes": r.get("crashes", 0),
                "first": r.get("first"), "last": r.get("last"), "submitted": r.get("submitted")}

    def list(self, min_minutes=10):
        with self.lock:
            out = [self.summary(r) for r in self.data["results"].values()]
        for x in out: x["ready"] = x["minutes"] >= min_minutes
        return sorted(out, key=lambda x: -(x["last"] or 0))

    @staticmethod
    def public(x):
        """What a submission contains: no rig name, wallet, pool, IP or profile commands."""
        keep = ("id", "date", "gpu", "gpu_key", "vendor", "brand", "vram_mb", "coin", "algo", "miner", "settings", "offsets", "driver", "vbios", "os",
                "pl_default", "minutes", "hashrate", "hashrate_max", "power", "efficiency_kh_w", "core_clock_avg", "mem_clock_avg",
                "gpu_temp_avg", "gpu_temp_max", "mem_temp_avg", "mem_temp_max", "hotspot_max", "fan_avg", "util_avg",
                "accepted", "rejected", "crashes")
        return dict({k: x.get(k) for k in keep}, client="meow-phone/" + VERSION)

    def submit(self, rig, ids):
        sh = rig.cfg.get("oc_share") or {}
        if not sh.get("enabled"): raise ValueError("sharing is off (Settings > Share overclock results)")
        url = (sh.get("url") or "").rstrip("/")
        if not url: raise ValueError("set the collector server address first")
        items = [x for x in self.list((10 if fnum(sh.get("min_minutes")) is None else fnum(sh.get("min_minutes")))) if x["id"] in ids and x["ready"]]
        if not items: raise ValueError("nothing to send (results need %g minutes of mining first)" % ((10 if fnum(sh.get("min_minutes")) is None else fnum(sh.get("min_minutes")))))
        h = {"Authorization": "Bearer " + sh["token"]} if sh.get("token") else {}
        try: res = http_json(url + "/api/submit", data={"results": [self.public(x) for x in items]}, headers=h, timeout=20, method="POST")
        except urllib.error.HTTPError as ex:
            try: msg = json.loads(ex.read().decode("utf-8", "replace")).get("error")
            except Exception: msg = None
            raise ValueError("server said %s%s" % (ex.code, ": " + msg if msg else ""))
        with self.lock:
            for x in items: self.data["results"][x["id"]]["submitted"] = time.time()
        self.save()
        return {"sent": len(items), "server": res}

    def delete(self, ids):
        with self.lock:
            for i in ids: self.data["results"].pop(i, None)
        self.save()

# ------------------------------------------------------------------ MQTT / Home Assistant (optional)
# ------------------------------------------------------------------ is someone using the PC?
def input_idle_seconds():
    """Seconds since the last keyboard/mouse input, or None if it can't be told (e.g. no desktop session)."""
    if IS_WIN:
        try:
            import ctypes
            class LII(ctypes.Structure): _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
            lii = LII(); lii.cbSize = ctypes.sizeof(LII)
            if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)): return None
            return ((ctypes.windll.kernel32.GetTickCount() - lii.dwTime) & 0xFFFFFFFF) / 1000.0
        except Exception: return None
    env, user = linux_desktop()
    if not env: return None                               # headless rig: nobody can be using it
    # X11 (and most desktops): xprintidle. GNOME on Wayland (Ubuntu, Fedora, Debian default): Mutter's idle monitor.
    rc, out = run_cmd(["xprintidle"], timeout=3, env=env) if env.get("DISPLAY") else (1, "")
    if rc == 0 and fnum(out.strip()) is not None: return fnum(out.strip()) / 1000.0
    if env.get("DBUS_SESSION_BUS_ADDRESS"):
        rc, out = run_cmd(as_desktop_user(["gdbus", "call", "--session", "--dest", "org.gnome.Mutter.IdleMonitor",
                                           "--object-path", "/org/gnome/Mutter/IdleMonitor/Core",
                                           "--method", "org.gnome.Mutter.IdleMonitor.GetIdletime"], user), timeout=3, env=env)
        m = re.search(r"(\d+)\s*,?\s*\)", out) if rc == 0 else None     # "(uint64 4523,)"
        if m: return int(m.group(1)) / 1000.0
    return None

_DESKTOP = {"t": 0, "env": None, "user": None}
def linux_desktop():
    """(environment for talking to the logged-in desktop, its user name) or (None, None) on a headless rig.
    Works when the agent runs as your user and when it runs as root (a systemd service): then it borrows DISPLAY,
    XAUTHORITY and the session bus from a desktop process. Any distro, X11 or Wayland."""
    if IS_WIN: return None, None
    if time.time() - _DESKTOP["t"] < 60: return _DESKTOP["env"], _DESKTOP["user"]
    keys = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")
    env, user = None, None
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        env = dict(os.environ)
        try:
            import pwd; user = pwd.getpwuid(os.getuid()).pw_name
        except Exception: user = None
    else:
        try: pids = [d for d in os.listdir("/proc") if d.isdigit()]
        except OSError: pids = []
        for pid in pids:
            try:
                st = os.stat("/proc/%s" % pid)
                if st.st_uid < 1000 or (os.geteuid() != 0 and st.st_uid != os.geteuid()): continue
                with open("/proc/%s/environ" % pid, "rb") as f: raw = f.read().split(b"\0")
            except OSError: continue
            e = dict(x.decode("utf-8", "replace").split("=", 1) for x in raw if b"=" in x)
            if e.get("DISPLAY") or e.get("WAYLAND_DISPLAY"):
                env = dict(os.environ, **{k: e[k] for k in keys if e.get(k)})
                try:
                    import pwd; user = pwd.getpwuid(st.st_uid).pw_name
                except Exception: user = None
                break
    _DESKTOP.update(t=time.time(), env=env, user=user)
    return env, user

def as_desktop_user(cmd, user):
    """Run a session-bus command as the desktop's user when the agent is root (the user's bus refuses root)."""
    if user and not IS_WIN and os.geteuid() == 0 and user != "root" and shutil.which("runuser"): return ["runuser", "-u", user, "--"] + cmd
    return cmd

AGENT_BOOT = int(time.time())    # lets the phone tell an agent restart (alert ids start again at 0)

def read_nightscreen(path=""):
    """NightScreen writes "on" / "dark" to screen_state.txt every few seconds; older than 30 s = not running."""
    path = path or os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "NightScreen", "screen_state.txt")
    try:
        age = time.time() - os.path.getmtime(path)
        return {"state": open(path, encoding="utf-8", errors="replace").read().strip().lower(), "age": round(age), "fresh": age < 30}
    except OSError: return {"state": None, "fresh": False}

def fullscreen_app():
    """Name of the window filling the screen (a game or a video), or None.
    Windows; Linux on X11 or XWayland (Steam/Proton games run under XWayland) through xprop."""
    if not IS_WIN: return _fullscreen_x11()
    try:
        import ctypes, ctypes.wintypes as w
        u = ctypes.windll.user32
        hwnd = u.GetForegroundWindow()
        if not hwnd: return None
        cls = ctypes.create_unicode_buffer(256); u.GetClassNameW(hwnd, cls, 256)
        if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Windows.UI.Core.CoreWindow"): return None   # desktop / taskbar
        r = w.RECT(); u.GetWindowRect(hwnd, ctypes.byref(r))
        class MI(ctypes.Structure): _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]
        mi = MI(); mi.cbSize = ctypes.sizeof(MI)
        if not u.GetMonitorInfoW(u.MonitorFromWindow(hwnd, 2), ctypes.byref(mi)): return None
        m = mi.rcMonitor
        if (r.left, r.top, r.right, r.bottom) != (m.left, m.top, m.right, m.bottom): return None
        title = ctypes.create_unicode_buffer(256); u.GetWindowTextW(hwnd, title, 256)
        if title.value.startswith("NightScreen"): return None          # NightScreen's own black cover isn't a game
        return title.value or cls.value
    except Exception: return None

def _fullscreen_x11():
    env, _ = linux_desktop()
    if not env or not env.get("DISPLAY") or not shutil.which("xprop"): return None
    rc, out = run_cmd(["xprop", "-root", "_NET_ACTIVE_WINDOW"], timeout=3, env=env)
    m = re.search(r"window id # (0x[0-9a-f]+)", out) if rc == 0 else None
    if not m or int(m.group(1), 16) == 0: return None
    rc, out = run_cmd(["xprop", "-id", m.group(1), "_NET_WM_STATE", "WM_CLASS", "_NET_WM_NAME"], timeout=3, env=env)
    if rc != 0 or "_NET_WM_STATE_FULLSCREEN" not in out: return None
    name = re.search(r'_NET_WM_NAME\([^)]*\) = "(.*)"', out) or re.search(r'WM_CLASS\([^)]*\) = "[^"]*", "(.*)"', out)
    title = name.group(1) if name else "full-screen app"
    return None if title.startswith("NightScreen") else title

class MQTT:
    def __init__(self, rig):
        self.rig, self.client, self.values, self.ok = rig, None, {}, False
        c = rig.cfg["mqtt"]
        if not c.get("enabled"): return
        try: import paho.mqtt.client as mqtt
        except ImportError: LOG.add("warn", "MQTT enabled but paho-mqtt isn't installed (pip install paho-mqtt)"); return
        try: self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="meow-phone-" + secrets.token_hex(3))
        except Exception: self.client = mqtt.Client(client_id="meow-phone-" + secrets.token_hex(3))
        if c.get("user"): self.client.username_pw_set(c["user"], c.get("password", ""))
        self.base = c.get("base_topic", "meow_phone")
        self.client.will_set(self.base + "/available", "offline", retain=True)
        self.client.on_connect = self._connected
        self.client.on_message = self._message
        try:
            self.client.connect_async(c["host"], int(c.get("port", 1883)), 60); self.client.loop_start()
        except Exception as e: LOG.add("warn", "MQTT connect failed: %s" % e)

    def _connected(self, client, *a):
        self.ok = True; c = self.rig.cfg["mqtt"]; LOG.add("info", "MQTT connected")
        client.publish(self.base + "/available", "online", retain=True)
        for t in [x["topic"] for x in self.rig.cfg["auto"].get("mqtt_conditions", [])] + [self.base + "/mining/set", self.base + "/auto/set"]:
            client.subscribe(t)
        pre, dev = c.get("discovery_prefix", "homeassistant"), {"identifiers": [self.base], "name": self.rig.cfg["rig_name"], "sw_version": VERSION}
        sensors = [("hashrate_mhs", "Hashrate", "MH/s", None), ("gpu_temp", "GPU temperature", "°C", "temperature"),
                   ("gpu_power", "GPU power", "W", "power"), ("coolant_temp", "Coolant temperature", "°C", "temperature"),
                   ("flow_lph", "Flow", "L/h", None), ("net_day", "Net per day", "CAD", "monetary"), ("mewc_day", "MEWC per day", "MEWC", None),
                   ("efficiency", "Efficiency", "kH/J", None), ("status", "Status", None, None)]
        for key, name, unit, dc in sensors:
            cfg = {"name": name, "state_topic": self.base + "/state", "value_template": "{{ value_json.%s }}" % key,
                   "unique_id": "%s_%s" % (self.base, key), "availability_topic": self.base + "/available", "device": dev}
            if unit: cfg["unit_of_measurement"] = unit
            if dc: cfg["device_class"] = dc
            if dc in ("temperature", "power"): cfg["state_class"] = "measurement"
            client.publish("%s/sensor/%s/%s/config" % (pre, self.base, key), json.dumps(cfg), retain=True)
        for key, name, topic in (("mining", "Mining", "/mining/set"), ("auto", "Auto mode", "/auto/set")):
            client.publish("%s/switch/%s/%s/config" % (pre, self.base, key), json.dumps({
                "name": name, "command_topic": self.base + topic, "state_topic": self.base + "/state",
                "value_template": "{{ 'ON' if value_json.%s else 'OFF' }}" % key, "unique_id": "%s_%s_sw" % (self.base, key),
                "availability_topic": self.base + "/available", "device": dev}), retain=True)

    def _message(self, client, userdata, msg):
        payload = msg.payload.decode(errors="replace").strip()
        if msg.topic == self.base + "/mining/set": self.rig.command("start" if payload.upper() == "ON" else "stop", "Home Assistant")
        elif msg.topic == self.base + "/auto/set": self.rig.set_mode("auto" if payload.upper() == "ON" else "manual", "Home Assistant")
        else: self.values[msg.topic] = payload

    def publish(self, st):
        if not (self.client and self.ok): return
        g, c = st.get("gpu") or {}, st.get("cooling_summary") or {}
        self.client.publish(self.base + "/state", json.dumps({
            "hashrate_mhs": round((st["miner"].get("hashrate") or 0) / 1e6, 2), "gpu_temp": g.get("temp"), "gpu_power": g.get("power"),
            "coolant_temp": c.get("coolant"), "flow_lph": c.get("flow"), "net_day": round((st.get("totals") or {}).get("net_day") or 0, 3),
            "mewc_day": round((st.get("totals") or {}).get("mewc_day") or 0, 1), "efficiency": st["miner"].get("efficiency"),
            "status": st["status"], "mining": st["miner"]["running"], "auto": st["mode"] == "auto"}))

# ------------------------------------------------------------------ rig controller
class Rig:
    def __init__(self, cfg_path, demo=False):
        self.cfg_path, self.demo, self.lock, self.port = cfg_path, demo, threading.RLock(), 8787
        self.cfg = self.load_config()
        self.state_path = os.path.join(os.path.dirname(cfg_path), "state.json")
        self.persist = {"runtime_s": 0, "mined_since": time.time(), "accepted": 0, "rejected": 0}
        try: self.persist.update(json.load(open(self.state_path)))
        except Exception: pass
        self.gpu, self.cool, self.miner, self.chain = GPU(self.cfg), Cooling(self.cfg), Miner(self.cfg), Chain(self.cfg)
        self.solo = Solo(self); self.started_once = False; self.health = NodeHealth(self)
        self.lookup = Lookup(self.cfg_path); self.oclog = OcLog(self.cfg_path)
        self.history = collections.deque(maxlen=8640)       # 24 h at 10 s
        self.snapshot, self.sensors, self.reason = {}, {}, "starting"
        self.safety = {"tripped": False, "why": ""}
        self.want_running, self.last_switch, self.zero_since, self.last_hist, self.last_slow = False, 0, None, 0, 0
        self.session = {"acc0": 0, "rej0": 0}; self.procs = set(); self.mqtt = None
        self.stuck_alerted, self.dag, self.dag_alerted = False, None, None
        self.ledger = Ledger(os.path.join(os.path.dirname(cfg_path), "earnings.json")); self.last_tick = time.time()
        self.idle = {}; self.ns = {}
        self.summary_acc = {"since": time.time(), "mining_s": 0, "mewc": 0.0, "kwh": 0.0, "cost_cad": 0.0, "value_cad": 0.0, "blocks": 0, "mewc_found": 0.0, "alerts": 0}
        self.last_summary = self.persist.get("last_summary", "")
        if demo: self._demo_patch()

    # ---- config
    def load_config(self):
        try:
            with open(self.cfg_path, encoding="utf-8-sig") as f: user = json.load(f)   # -sig: Notepad may add a BOM
        except FileNotFoundError: user = {}
        except json.JSONDecodeError as e:
            user = self._fix_windows_paths()
            if user is not None: return self._finish_load(user)
            lines = open(self.cfg_path, encoding="utf-8-sig", errors="replace").read().splitlines()
            near = "\n".join("    %4d | %s" % (i + 1, lines[i]) for i in range(max(0, e.lineno - 3), min(len(lines), e.lineno + 1)))
            raise ConfigError("config.json has a mistake on line %d, column %d: %s\n\n%s\n\n"
                              "Usually a missing or extra comma, or a missing quote, on that line or the one above it.\n"
                              "Paths need forward slashes (C:/...) or double backslashes (C:\\\\...)."
                              % (e.lineno, e.colno, e.msg, near))
        return self._finish_load(user)

    def _fix_windows_paths(self):
        """Paths pasted from Explorer (C:\\Users\\...) aren't valid JSON. Turn them into C:/Users/... and save."""
        raw = open(self.cfg_path, encoding="utf-8-sig", errors="replace").read()
        fixed = raw.translate(PASTE_FIX)        # text copied from a phone or a web page: curly quotes, invisible spaces
        fixed = re.sub(r'"([A-Za-z]:\\[^"\n]*)"', lambda m: '"' + m.group(1).replace("\\\\", "/").replace("\\", "/") + '"', fixed)
        if fixed == raw: return None
        try: user = json.loads(fixed)
        except json.JSONDecodeError: return None
        try:
            with open(self.cfg_path + ".bak", "w", encoding="utf-8") as f: f.write(raw)
            with open(self.cfg_path, "w", encoding="utf-8") as f: f.write(fixed)
        except OSError: pass
        LOG.add("info", "Fixed config.json (Windows backslashes and/or pasted curly quotes); the old file is config.json.bak")
        return user

    def _finish_load(self, user):
        cfg = clean_paths(deep_merge(DEFAULT_CONFIG, user))
        if not cfg.get("token"):
            cfg["token"] = secrets.token_urlsafe(18); self.cfg = cfg; self.save_config()
            LOG.add("info", "Created %s with a new access token" % self.cfg_path)
        return cfg

    def save_config(self):
        tmp = self.cfg_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f: json.dump(self.cfg, f, indent=2)
        os.replace(tmp, self.cfg_path)

    def update_config(self, new):
        with self.lock:
            new.pop("token", None)
            for path in SECRETS:                     # unchanged secrets come back from the settings form as "(hidden)"
                d = new
                for k in path[:-1]: d = d.get(k) if isinstance(d, dict) else None
                if isinstance(d, dict) and d.get(path[-1]) == "(hidden)": d.pop(path[-1])
            backup_config(self.cfg_path, "before-save")
            merged = clean_paths(deep_merge(self.cfg, new))
            for k in list(self.cfg.keys()): self.cfg[k] = merged[k]
            for k in merged:
                if k not in self.cfg: self.cfg[k] = merged[k]
            self.save_config(); LOG.add("info", "Settings saved")

    def regenerate_token(self):
        with self.lock:
            backup_config(self.cfg_path, "before-new-token")
            self.cfg["token"] = secrets.token_urlsafe(18); self.save_config()
        LOG.add("warn", "Access token regenerated: phones need the new token (scan the new QR code)")
        print("\n  New access token: %s\n" % self.cfg["token"], flush=True); print_pair_qr(self)
        return self.cfg["token"]

    def restore_config(self, data, keep_token=True):
        if not isinstance(data, dict) or "miner" not in data: raise ValueError("that isn't a Meow Phone config backup")
        with self.lock:
            backup_config(self.cfg_path, "before-restore")
            tok = self.cfg["token"]
            merged = clean_paths(deep_merge(DEFAULT_CONFIG, data))
            if keep_token or not merged.get("token"): merged["token"] = tok
            for k in list(self.cfg.keys()): self.cfg.pop(k)
            self.cfg.update(merged); self.save_config()
        LOG.add("info", "Settings restored from a backup")

    # ---- alerts
    def notify(self, event, title, msg="", prio="default"):
        with ALERT_LOCK:
            ALERTS.append({"id": len(ALERTS_SEQ), "t": time.time(), "event": event, "title": title, "msg": msg, "rig": self.cfg["rig_name"]})
            ALERTS_SEQ.append(1)
        self.summary_acc["alerts"] = self.summary_acc.get("alerts", 0) + (1 if event in ALERT_EVENTS else 0)
        mx = self.cfg.get("matrix") or {}
        if mx.get("homeserver") and mx.get("access_token") and mx.get("room_id") and event in mx.get("events", []):
            threading.Thread(target=send_matrix, args=(mx, "%s: %s%s" % (self.cfg["rig_name"], title, (" – " + msg) if msg else "")), daemon=True).start()
        if event == "block":
            m = re.search(r"\+([\d.,]+)", title)     # the ledger gets blocks from the wallet itself (sync_blocks)
            self.summary_acc["blocks"] += 1; self.summary_acc["mewc_found"] += (fnum(m.group(1)) if m else 0) or 0
        LOG.add("warn" if event in ALERT_EVENTS else "info", title + (" – " + msg if msg else ""))
        if event in ALERT_EVENTS: write_alert(event, title, msg)
        n = self.cfg["ntfy"]
        if not n.get("url") or event not in n.get("events", []): return
        def send():
            try:
                h = {"Title": title.encode("ascii", "ignore").decode(), "Tags": {"block": "tada", "safety": "warning",
                     "crash": "x", "auto": "robot", "stuck": "warning", "node": "warning", "dag": "warning",
                     "fallback": "arrows_counterclockwise", "summary": "sunrise"}.get(event, "pick"), "Priority": prio}
                if n.get("token"): h["Authorization"] = "Bearer " + n["token"]
                urllib.request.urlopen(urllib.request.Request(n["url"], data=(msg or title).encode(), headers=h), timeout=10)
            except Exception as e: LOG.add("warn", "ntfy failed: %s" % e)
        threading.Thread(target=send, daemon=True).start()

    # ---- control
    def command(self, action, who="app"):
        with self.lock:
            if action == "start":
                if self.safety["tripped"]: LOG.add("warn", "Start refused: safety cutoff active (%s)" % self.safety["why"]); return False
                if self.cfg["miner"]["type"] == "none": LOG.add("warn", "No GPU miner configured"); return False
                self.want_running = True; self.started_once = False
                self.zero_since = None; self.last_switch = time.time()
                LOG.add("info", "Start requested by %s" % who)
                self._ensure_miner(); return True
            if action == "stop":
                self.want_running = False; self.miner.stop(); self._after_stop(); self.solo.shutdown(); self.last_switch = time.time()
                LOG.add("info", "Stop requested by %s" % who); return True
            if action == "restart":
                self.miner.stop(); time.sleep(2); self._prepare_oc(); return self.miner.start()
        return False

    def mining_active(self):
        return self.miner.running() or (self.want_running and self.solo.active and self.solo.state != "ready")

    def _profile(self, idx=None):
        g = self.cfg["gpu"]
        name = (g.get("assign") or {}).get(str(idx)) if idx is not None else None
        name = name or g.get("active_profile")
        return next((x for x in g["profiles"] if x.get("name") == name), None)

    def _gpu_profiles(self):
        """{gpu index: profile} for the GPUs that mine."""
        return {i: self._profile(i) for i in self.gpu.selected()}

    def oc_notes(self):
        """Why parts of an overclock profile won't apply with this miner (shown under the GPU list, in red when ignored)."""
        mt = self.cfg["miner"]["type"]
        if mt == "srbminer": return []
        ab = "msiafterburner.exe" in self.procs
        name = {"meowpowminer": "meowpowminer", "custom": "Your custom miner"}.get(mt, mt)
        out = []
        for idx, p in self._gpu_profiles().items():
            if not p: continue
            vendor, _, g = self.gpu.vendor_of(idx)
            if vendor == "amd":
                parts = [k.replace("_", " ") for k in ("core_offset", "mem_offset", "core_clock", "mem_clock", "fan") if fnum(p.get(k)) is not None]
                if fnum(p.get("power_limit")) and not (g and g.get("hwmon")): parts.insert(0, "power limit")
                if parts:
                    out.append({"level": "info" if ab else "warn", "gpu": idx, "text": "GPU %s (AMD): %s %s" % (idx, ", ".join(parts),
                        "are left to MSI Afterburner, which is running." if ab else "won't be applied: %s can't tune AMD cards. Use SRBMiner, or set them in AMD Adrenalin or MSI Afterburner." % name)})
                continue
            offs = [("core %+d" % fnum(p["core_offset"])) if fnum(p.get("core_offset")) else None,
                    ("memory %+d" % fnum(p.get("mem_offset"))) if fnum(p.get("mem_offset")) else None]
            offs = " / ".join(x for x in offs if x)
            if offs:
                if ab: out.append({"level": "info", "gpu": idx, "text": "GPU %s: offsets (%s MHz) are left to MSI Afterburner, which is running. The agent sets the power limit and clock locks." % (idx, offs)})
                else: out.append({"level": "warn", "gpu": idx, "text": "GPU %s: offsets ignored (%s MHz). %s can't set offsets and MSI Afterburner isn't running. Set them in Afterburner (and leave it running), or use SRBMiner, which sets them itself." % (idx, offs, name)})
            if fnum(p.get("fan")) is not None:
                out.append({"level": "info" if ab else "warn", "gpu": idx, "text": "GPU %s: fan %s%% %s" % (idx, int(fnum(p["fan"])),
                            "is left to MSI Afterburner." if ab else "ignored: only SRBMiner or MSI Afterburner can set the fan.")})
        return out

    def _prepare_oc(self):
        """Overclock for the configured miner: SRBMiner gets its own flags, everything else is tuned before launch."""
        profs = self._gpu_profiles()
        sel = gpu_devices(self.cfg)
        self.miner.devices = sel or []
        self.miner.gpu_info = {g["index"]: (g.get("vendor", "nvidia"), g.get("vendor_index", g["index"]), g.get("bus") or "") for g in self.gpu.all}
        srb = self.cfg["miner"]["type"] == "srbminer"
        self.miner.oc_args = srb_oc_args([profs[i] for i in sorted(profs)]) if srb else []
        if self.miner.oc_args: LOG.add("info", "SRBMiner tuning: " + " ".join(self.miner.oc_args))
        if any(profs.values()) and not self.demo:
            if not is_admin(): LOG.add("warn", "Not running as administrator: the overclock may not apply. Right-click meow-phone-agent.exe > Run as administrator.")
            if not self.procs:
                try: self.procs = running_processes()
                except Exception: pass
            self.gpu.apply_profile(profs, self.cfg["miner"]["type"], afterburner="msiafterburner.exe" in self.procs)

    def _ensure_miner(self):
        """Start the miner when wanted; for solo mining, only after the node (and stratum) are ready."""
        if not self.want_running or self.miner.running() or self.safety["tripped"] or self.miner.stopping and self.started_once: return
        if self.solo.target()[0] == "solo" and not self.demo:
            fb = (self.cfg["miner"].get("fallback_pool") or "").strip()
            if not self.solo.ensure():
                if not fb: return
                if self.miner.pool_override != fb:     # node still syncing, or node/stratum won't start: mine on the pool meanwhile
                    self.miner.pool_override = fb
                    self.notify("fallback", "Solo node/stratum not ready (%s): mining on the fallback pool" % self.solo.state, fb)
            else:
                self.miner.pool_override = None
        if self.started_once:
            if not self.cfg["miner"].get("auto_restart", True) or time.time() - self.last_switch < 15: return
            self.crashes = [t for t in getattr(self, "crashes", []) if time.time() - t < 600] + [time.time()]
            tail = self.miner.lines[-1][1] if self.miner.lines else ""
            try: self.oclog.crashed(self)       # counts against the overclock in use
            except Exception: pass
            if len(self.crashes) > 5:      # crashing over and over: stop trying and tell the user
                self.want_running = False; self.solo.shutdown()
                self.notify("crash", "Miner keeps crashing: gave up after 5 restarts in 10 minutes", tail[:140], "high"); return
            self.notify("crash", "Miner exited (code %s), restarting" % self.miner.exit_code, tail[:140])
        self._prepare_oc()
        self._dag_precheck()
        if self.miner.start(): self.started_once = True
        self.last_switch = time.time()

    def _dag_precheck(self):
        """Warn before launch when a GPU can't hold the DAG (the miner would just sit at 0 H/s)."""
        h = self.chain.net.get("height")
        if not h or self.demo: return
        self.gpu.read()
        sel = set(self.gpu.selected())
        rep = dag_report(h, [g for g in self.gpu.all if g["index"] in sel], False, self.cfg["gpu"].get("vram_reserve_mb", 850))
        # Don't warn straight away: right after a restart Windows may not have freed the old DAG yet, and a miner that
        # wasn't started by the agent may be holding it. The warning only goes out if the miner still isn't hashing in 90 s.
        self.dag_pending = [(c["index"], "needs about %s MB, %s MB free: %s MB short. Close programs using the GPU (browsers, launchers), "
                             "or plug the monitor into the motherboard." % (rep["need_mb"], c["free_mb"], c["short_mb"]))
                            for c in (rep or {}).get("gpus", []) if c["status"] == "short"]
        self.dag_pending_t = time.time()

    def set_mode(self, mode, who="app"):
        with self.lock:
            self.cfg["mode"] = "auto" if mode == "auto" else "manual"; self.save_config()
            LOG.add("info", "Mode set to %s by %s" % (self.cfg["mode"], who))


    def _after_stop(self):
        if self.demo: return
        profs = self._gpu_profiles()
        if self.cfg["gpu"].get("reset_on_stop"): self.gpu.reset(list(profs))
        self.gpu.run_stop_commands(profs)

    # ---- evaluation
    def _cooling_summary(self, sensors):
        c, out = self.cfg["cooling"], {}
        temps = [s for s in sensors.values() if s["kind"] == "temp" and not s.get("hidden")]
        cool = sensors.get(c.get("coolant_sensor")) or (temps[0] if temps else None)
        flow = sensors.get(c.get("flow_sensor")) or next((s for s in sensors.values() if s["kind"] == "flow"), None)
        pumps = [sensors[p] for p in c.get("pump_sensors", []) if p in sensors]
        if cool: out["coolant"] = cool["value"]
        if flow: out["flow"] = flow["value"]
        if pumps: out["pump_rpm"] = min(p["value"] for p in pumps)
        if temps and self.snapshot.get("gpu", {}).get("temp") is not None and cool:
            out["gpu_delta"] = round(self.snapshot["gpu"]["temp"] - cool["value"], 1)   # GPU vs water: block contact / flow health
        return out

    def _check_safety(self, gpu, cs):
        s = self.cfg["safety"]
        if not s.get("enabled"): self.safety = {"tripped": False, "why": ""}; return
        m, problems = s.get("resume_margin", 3), []
        def over(val, lim, label, unit, low=False):
            if val is None or not lim: return
            bad = val < lim if low else val > lim
            ok_again = val >= lim + (m * 10 if unit == "L/h" else m * 100 if unit == "RPM" else 0) if low else val <= lim - m
            if bad or (self.safety["tripped"] and label in self.safety["why"] and not ok_again):
                problems.append("%s %s%s (limit %s)" % (label, round(val, 1), unit, lim))
        over((gpu or {}).get("temp"), s.get("gpu_temp_max"), "GPU", "°C")
        if self.cfg["cooling"].get("enabled"):
            over(cs.get("coolant"), s.get("coolant_temp_max"), "Coolant", "°C")
            over(cs.get("flow"), s.get("flow_min_lph"), "Flow", "L/h", low=True)
            over(cs.get("pump_rpm"), s.get("pump_rpm_min"), "Pump", "RPM", low=True)
            if s.get("stale_sensor_seconds") and self.cool.last_ok and time.time() - self.cool.last_ok > s["stale_sensor_seconds"]:
                problems.append("cooling sensors stopped updating")
        if problems and not self.safety["tripped"]:
            self.safety = {"tripped": True, "why": "; ".join(problems), "t": time.time()}
            if self.miner.running():
                self.miner.stop(); self._after_stop()
            self.notify("safety", "Safety cutoff: mining stopped", self.safety["why"], "urgent")
        elif not problems and self.safety["tripped"]:
            LOG.add("info", "Safety values back to normal"); self.safety = {"tripped": False, "why": ""}
            if self.cfg["mode"] == "manual": self.want_running = False

    def _auto_decision(self, econ):
        a, e = self.cfg["auto"], self._e()
        if self.safety["tripped"]: return False, "safety cutoff"
        blocked = [p for p in a.get("block_processes", []) if p.lower() in self.procs]
        if blocked: return False, "paused for " + ", ".join(blocked)
        # NightScreen is optional. When it's chosen and running, it decides (mine only while it has the screens off).
        # When it isn't installed or isn't running, the normal keyboard/mouse idle and full-screen checks are used instead.
        use_ns = a.get("nightscreen", "off") == "dark" and self.ns.get("fresh")
        note = " (NightScreen not running, using idle checks)" if a.get("nightscreen", "off") == "dark" and not use_ns else ""
        if use_ns:
            if self.ns.get("state") != "dark": return False, "waiting for NightScreen to turn the screens off"
        else:
            if a.get("pause_on_fullscreen", True) and self.idle.get("fullscreen"):
                return False, "paused: %s is full screen%s" % (self.idle["fullscreen"][:40], note)
            if a.get("idle_minutes") and self.idle.get("seconds") is not None and self.idle["seconds"] < a["idle_minutes"] * 60:
                return False, "PC in use (keyboard/mouse %d s ago; mines after %d min idle)%s" % (self.idle["seconds"], a["idle_minutes"], note)
        for c in a.get("mqtt_conditions", []):
            v = (self.mqtt.values.get(c["topic"]) if self.mqtt else None)
            if v is None or str(v).strip().upper() != str(c.get("value", "ON")).strip().upper():
                return False, "waiting for %s = %s" % (c["topic"], c.get("value", "ON"))
        if not on_scheduled(dt.datetime.now(), e.get("plan", "flat"), a.get("schedule", "always")):
            return False, "outside scheduled hours (%s)" % on_now(e)["name"]
        if a.get("require_profit") and econ.get("net_day_now") is not None and econ["net_day_now"] < (fnum(a.get("min_net_per_day")) or 0) / self.cur()[1]:
            return False, "not profitable right now"
        return True, "all conditions met" + note

    def cur(self):
        """(code, units per CAD). Unknown rate yet: show CAD rather than a wrong number."""
        c = (self.cfg["economics"].get("currency") or "CAD").upper()
        f = self.chain.fx.get(c)
        return (c, f) if f else ("CAD", 1.0)

    def _e(self):
        """Economics settings with the rates the user typed (in their currency) turned into CAD for the math."""
        e = dict(self.cfg["economics"]); _, f = self.cur()
        if f != 1.0:
            for k in ("flat_rate", "extra_per_kwh"):
                if fnum(e.get(k)) is not None: e[k] = fnum(e[k]) / f
        return e

    def _mewc_per_day(self, hashrate):
        """(MEWC per day at this hashrate if mining 24 h, how it was worked out). WhatToMine's rate when there is one,
        otherwise your share of the network hashrate (works with just your own node)."""
        net = self.chain.net
        if not hashrate: return None, None
        if net.get("per_mhs_day"): return hashrate / 1e6 * net["per_mhs_day"], "WhatToMine reward rate"
        if net.get("nethash"):
            return hashrate / net["nethash"] * 86400 / (net.get("block_time") or 120) * (net.get("block_reward") or 0), "network share"
        return None, None

    def _economics(self, hashrate, power):
        e, net, price = self._e(), self.chain.net, self.chain.price
        watts = (power or 0) + e.get("system_overhead_w", 0)
        out = {"price_cad": price.get("cad"), "price_usd": price.get("usd"), "price_change": price.get("change24h"), "price_source": price.get("source"),
               "plan": e.get("plan"), "rate_now": on_now(e), "rates_from": ON_RATES["from"]}
        cost = on_cost(watts, e, self.cfg["auto"].get("schedule", "always") if self.cfg["mode"] == "auto" else "always")
        out.update({"kwh_day": cost["kwh_day"], "cost_day": cost["cost_day"], "hours_day": cost["hours_day"], "avg_rate": cost["avg_rate"]})
        full, how = self._mewc_per_day(hashrate)   # MEWC/day if mining 24 h
        if full: out["estimate"] = how
        if full:
            out["mewc_day"] = full * cost["frac"]; out["mewc_day_full"] = full
            out["solo_days_per_block"] = net["block_reward"] / full
            if price.get("cad"):
                out["revenue_day"] = out["mewc_day"] * price["cad"]; out["net_day"] = out["revenue_day"] - cost["cost_day"]
                out["net_day_now"] = full * price["cad"] - watts * 24 / 1000 * out["rate_now"]["rate"]
                out["breakeven_rate"] = (out["revenue_day"] / cost["kwh_day"]) if cost["kwh_day"] else None
        return out

    # ---- main loop
    def loop(self):
        self.mqtt = MQTT(self)
        while True:
            t0 = time.time()
            try: self.tick()
            except Exception: LOG.add("error", "loop: " + traceback.format_exc().splitlines()[-1])
            time.sleep(max(1, self.cfg.get("poll_seconds", 5) - (time.time() - t0)))

    def tick(self):
        now = time.time()
        if now - self.last_slow > 60:
            self.last_slow = now
            threading.Thread(target=self._slow, daemon=True).start()
        gpu = self.gpu.read()
        if self.cfg["mode"] == "auto" or now - self.idle.get("t", 0) > 30:
            self.idle = {"seconds": input_idle_seconds(), "fullscreen": fullscreen_app(), "t": now}
        self.ns = read_nightscreen(self.cfg["auto"].get("nightscreen_file"))
        sensors = self.cool.read()
        ms = self.miner.stats()
        running = self.miner.running()
        cs = self._cooling_summary(sensors)
        with self.lock:
            # crash / watchdog
            if self.want_running and not running and not self.safety["tripped"]:
                self.miner.stopping = False if not self.started_once else self.miner.stopping
                if not self.miner.stopping: self._ensure_miner()
            hr = ms.get("hashrate")
            if running and now - self.miner.started > self.cfg["miner"].get("warmup_seconds", 120):
                if not hr: self.zero_since = self.zero_since or now
                else: self.zero_since = None
                wd = self.cfg["miner"].get("watchdog_minutes", 3)
                if wd and self.zero_since and now - self.zero_since > wd * 60 and not self.stuck_alerted:
                    self.stuck_alerted = True       # alert only (no automatic restart), once per run
                    w = (self.dag or {}).get("worst") or {}
                    hint = ("GPU %s is %s MB short of memory for the DAG" % (w.get("index"), w.get("short_mb")) if w.get("status") == "short"
                            else "check the miner's output: memory errors, a stuck dev-fee round, or a pool/stratum problem")
                    self.notify("stuck", "Hashrate has been 0 for %g minutes" % wd, hint, "high")
            if not running: self.stuck_alerted = False
            # back from the fallback pool as soon as the solo node and stratum are ready
            if (running and self.miner.pool_override and self.want_running and self.solo.target()[0] == "solo" and not self.demo
                    and now - getattr(self, "solo_retry", 0) > 60):      # check the solo stack once a minute while on the fallback pool
                self.solo_retry = now
                if self.solo.ensure():
                    self.miner.pool_override = None
                    LOG.add("info", "Solo node and stratum are ready: switching from the fallback pool back to solo")
                    self.miner.stop(); self._prepare_oc(); self.miner.start(); self.miner.started = time.time()
            dt_s = min(60, now - self.last_tick); self.last_tick = now
            if running and hr:
                e2 = self._e(); per_day = self._mewc_per_day(hr)[0]     # same estimate as the Earnings card (works without WhatToMine)
                a = self.summary_acc; w = ((gpu or {}).get("power") or 0) + (e2.get("system_overhead_w") or 0)
                a["mining_s"] += dt_s; mw = (per_day or 0) * dt_s / 86400; a["mewc"] += mw
                kw = w * dt_s / 3.6e6; a["kwh"] += kw; a["cost_cad"] += kw * on_now(e2)["rate"]; a["value_cad"] += mw * (self.chain.price.get("cad") or 0)
                self.ledger.add_tick(dt_s, hr, per_day, w, on_now(e2)["rate"], self.chain.price.get("cad"))
            if running:
                self.persist["runtime_s"] += self.cfg.get("poll_seconds", 5)
                if ms.get("accepted") is not None:
                    self.persist["accepted_session"] = ms["accepted"]; self.persist["rejected_session"] = ms.get("rejected") or 0
            self.snapshot["gpu"] = gpu
            if getattr(self, "dag_pending", None) and now - self.dag_pending_t > 90:
                if running and hr: LOG.add("info", "The DAG memory check looked tight before the start, but the miner is hashing: all good")
                else:
                    for idx, msg in self.dag_pending: self.notify("dag", "GPU %s doesn't have room for the MEWC DAG" % idx, msg, "high")
                self.dag_pending = None
            if self.chain.net.get("height") and gpu:
                # while the miner process runs, its cards hold the DAG (even if the hashrate blips to 0 or isn't read yet)
                self.dag = dag_report(self.chain.net["height"], gpu.get("list") or [], set(self.gpu.selected()) if running else False,
                                      self.cfg["gpu"].get("vram_reserve_mb", 850))
                w = (self.dag or {}).get("worst")
                # a heads-up (not an error: it is mining fine right now), at most once per DAG epoch, not every day
                if w and running and hr and w.get("mining") and w["days_left"] <= 7 and self.dag_alerted != self.dag["epoch"]:
                    self.dag_alerted = self.dag["epoch"]
                    when = "at the next DAG growth" if w["days_left"] < 1 else "in about %s days" % w["days_left"]
                    self.notify("dag_info", "GPU %s is mining fine, but may run short of memory for the MEWC DAG %s" % (w["index"], when),
                                "%s MB free now; the DAG grows about %d MB every %s days. Closing programs that use the GPU gives it more room."
                                % (w["free_mb"], self.dag["grow_mb_per_epoch"], self.dag["days_per_epoch"]))
            lh, lp = self._last_mining()
            econ = self._economics(hr if running else lh, (gpu or {}).get("power") if running else (lp or (gpu or {}).get("power")))
            econ["projected"] = not running

            self._check_safety(gpu, cs)
            if self.cfg["mode"] == "auto":
                go, why = self._auto_decision(econ); self.reason = why
                if go != self.mining_active() and now - self.last_switch > self.cfg["auto"].get("min_switch_seconds", 120):
                    self.notify("auto", "Auto mode: %s mining" % ("starting" if go else "stopping"), why)
                    self.command("start" if go else "stop", "auto mode")
            else:
                self.reason = "manual"
            asic_econ = [dict(name=a.get("name") or "ASIC %d" % (i + 1), algo=a.get("algo", "scrypt"), payout=a.get("payout", "merged"),
                              hashrate=fnum(a.get("hashrate")), watts=fnum(a.get("watts")), **self._asic_econ(a))
                         for i, a in enumerate(self.cfg.get("asics", []))]
            status = ("safety stop" if self.safety["tripped"] else "mining" if self.mining_active() else
                      "waiting" if self.cfg["mode"] == "auto" else "stopped")
            eff = round(hr / 1000 / gpu["power"], 1) if hr and gpu and gpu.get("power") else None
            self.sensors = sensors
            self.snapshot = {
                "t": now, "version": VERSION, "rig": self.cfg["rig_name"], "demo": self.demo, "status": status, "mode": self.cfg["mode"],
                "reason": self.reason, "safety": self.safety, "idle": self.idle, "nightscreen": self.ns,
                "miner": {"running": self.miner.running(), "type": self.cfg["miner"]["type"], "pid": self.miner.proc.pid if self.miner.running() else None,
                          "uptime": now - self.miner.started if self.miner.running() else 0, "hashrate": hr if running else None,
                          "accepted": ms.get("accepted"), "rejected": ms.get("rejected"), "pool": ms.get("pool") or self.cfg["miner"]["pool"],
                          "api_error": ms.get("api_error"), "efficiency": eff, "total_runtime": self.persist["runtime_s"]},
                "gpu": gpu, "gpus": (gpu or {}).get("list") or [], "gpu_all": len(self.gpu.all),
                "gpu_assign": self.cfg["gpu"].get("assign") or {}, "per_gpu_hashrate": ms.get("per_gpu") or [], "dag": self.dag,
                "gpu_error": self.gpu.error, "sensors": list(sensors.values()), "cooling_summary": cs,
                "cooling_source": self.cool.source, "cooling_error": self.cool.error,
                "network": self.chain.net, "pool": self.chain.pool, "economics": econ,
                "asics": asic_econ, "coin_prices": dict(self.chain.prices, MEWC=self.chain.price.get("cad")),
                "price_sources": self.chain.price_sources, "solo": self.solo.status(), "solo_stats": self.chain.solo,
                "node_health": self.health.last,
                "totals": self._totals(econ, asic_econ),
                "currency": {"code": self.cur()[0], "per_cad": self.cur()[1], "symbol": CUR_SYMBOL.get(self.cur()[0], "$"),
                             "wanted": (self.cfg["economics"].get("currency") or "CAD").upper(), "rates": self.chain.fx,
                             "source": {k: v for k, v in self.chain.fx_info.items() if k != "checked"}},
                "errors": self.chain.errors, "profiles": [p["name"] for p in self.cfg["gpu"]["profiles"]],
                "active_profile": self.cfg["gpu"].get("active_profile"),
                "oc_notes": self.oc_notes(), "afterburner": "msiafterburner.exe" in self.procs,
            }
            if now - self.last_hist >= 10:
                self.last_hist = now
                self.history.append([round(now), round((hr or 0) / 1e6, 3) if running else 0, (gpu or {}).get("power"), (gpu or {}).get("temp"),
                                     cs.get("coolant"), cs.get("flow"), cs.get("pump_rpm")])
        try: self.oclog.sample(self, max(1, min(60, now - getattr(self, "_oc_t", now - self.cfg.get("poll_seconds", 5)))))
        except Exception as ex: LOG.add("warn", "overclock results: %s" % ex)
        self._oc_t = now
        if self.mqtt: self.mqtt.publish(self.snapshot)

    def _asic_econ(self, a):
        """Estimate only, from the hashrate and watts typed in settings."""
        e, c = self._e(), self.chain
        sc = a.get("algo", "scrypt") == "scrypt"
        H, W = (fnum(a.get("hashrate")) or 0) * (1e9 if sc else 1e12), fnum(a.get("watts")) or 0
        cost = on_cost(W, e, "always"); coins, rev = {}, 0.0
        if sc and a.get("payout", "merged") == "merged":
            for coin in ("LTC", "DOGE", "MEWC"):
                n = c.coins.get(coin) or {}
                if H and n.get("nethash") and n.get("block_time") and n.get("block_reward"):
                    amt = H / n["nethash"] * 86400 / n["block_time"] * n["block_reward"]
                    price = c.price.get("cad") if coin == "MEWC" else c.prices.get(coin)
                    coins[coin] = {"per_day": amt, "cad": amt * price if price else None}
                    rev += amt * price if price else 0
        else:
            z, btc, mp = c.zpool.get("scrypt" if sc else "sha256"), c.prices.get("BTC"), c.price.get("cad")
            if z and z.get("est") and H:
                btc_day = H / 1e6 / z["factor"] * z["est"] / 1000 * (1 - e.get("zpool_fee_pct", 0.5) / 100)
                cad = btc_day * btc if btc else None
                coins["MEWC"] = {"per_day": cad / mp if cad and mp else None, "cad": cad, "via": "zpool"}
                rev += cad or 0
        return {"coins": coins, "revenue_day": rev, "cost_day": cost["cost_day"], "kwh_day": cost["kwh_day"], "net_day": rev - cost["cost_day"]}

    def _totals(self, econ, asics):
        mewc = (econ.get("mewc_day") or 0) + sum(((a["coins"].get("MEWC") or {}).get("per_day") or 0) for a in asics)
        net = (econ.get("net_day") or 0) + sum(a.get("net_day") or 0 for a in asics)
        other = {k: sum(((a["coins"].get(k) or {}).get("per_day") or 0) for a in asics) for k in ("LTC", "DOGE")}
        return {"mewc_day": mewc, "net_day": net, "ltc_day": other["LTC"], "doge_day": other["DOGE"],
                "revenue_day": (econ.get("revenue_day") or 0) + sum(a.get("revenue_day") or 0 for a in asics),
                "cost_day": (econ.get("cost_day") or 0) + sum(a.get("cost_day") or 0 for a in asics)}

    def _last_mining(self):
        """Hashrate and power from the last time it was mining (for estimates while stopped)."""
        for h in reversed(self.history):
            if h[1]: return h[1] * 1e6, h[2]
        return None, None

    def _slow(self):
        try: self.procs = running_processes()
        except Exception: pass
        try: self.chain.refresh(self.notify)
        except Exception as e: LOG.add("warn", "chain refresh: %s" % e)
        try: self.health.check()
        except Exception as e: LOG.add("warn", "node health: %s" % e)
        k = (self.cfg.get("kuma") or {}).get("push_url")
        if k:
            st = self.snapshot or {}; hr = (st.get("miner") or {}).get("hashrate")
            kuma_ping(k, "%s%s" % (st.get("status", "starting"), " %.2f MH/s" % (hr / 1e6) if hr else ""))
        try: self._daily_summary()
        except Exception as e: LOG.add("warn", "daily summary: %s" % e)
        try:
            with open(self.state_path, "w") as f: json.dump(self.persist, f)
        except Exception: pass
        if self.chain.mined_txs is not None: self.ledger.sync_blocks(self.chain.mined_txs)
        self.ledger.save()

    def _daily_summary(self, force=False):
        sm = self.cfg.get("summary") or {}
        if not sm.get("enabled") and not force: return
        now = dt.datetime.now(); today = now.strftime("%Y-%m-%d")
        hh, mm = (int(x) for x in (str(sm.get("time") or "08:00") + ":0").split(":")[:2])
        if not force and (self.last_summary == today or (now.hour, now.minute) < (hh, mm)): return
        if not force and not self.last_summary:     # first ever start after the summary time: start counting, first summary tomorrow
            self.last_summary = today; self.persist["last_summary"] = today; return
        a, (cur, per) = self.summary_acc, self.cur()
        sym = CUR_SYMBOL.get(cur, "$") if cur != "CAD" else "C$"
        money = lambda v: ("−" if v < 0 else "") + sym + "%.2f" % abs(v * per)
        hrs = a["mining_s"] / 3600; since = dt.datetime.fromtimestamp(a["since"]).strftime("%a %H:%M")
        parts = ["%.1f h mining" % hrs, "%s MEWC estimated" % "{:,.0f}".format(a["mewc"])]
        if a["blocks"]: parts.append("%d block%s found (+%s MEWC)" % (a["blocks"], "s" if a["blocks"] > 1 else "", "{:,.0f}".format(a["mewc_found"])))
        parts.append("power %s, value %s, net %s" % (money(a["cost_cad"]), money(a["value_cad"]), money(a["value_cad"] - a["cost_cad"])))
        parts.append("%d alert%s" % (a["alerts"], "" if a["alerts"] == 1 else "s") if a["alerts"] else "no problems")
        self.notify("summary", "Daily summary since %s" % since, "; ".join(parts))
        self.last_summary = today; self.persist["last_summary"] = today
        self.summary_acc = {"since": time.time(), "mining_s": 0, "mewc": 0.0, "kwh": 0.0, "cost_cad": 0.0, "value_cad": 0.0, "blocks": 0, "mewc_found": 0.0, "alerts": 0}

    # ---- demo mode (no hardware needed)
    def _demo_patch(self):
        rig = self; base = {"temp": 41.0, "cool": 29.0}
        class FakeMiner(Miner):
            def running(s): return s.proc is not None
            def start(s):
                s.proc = type("P", (), {"pid": 4242, "poll": lambda self: None})(); s.started = time.time() - 30; s.stopping = False
                s.lines.append([time.time(), "[demo] SRBMiner-MULTI started, algorithm meowpow, pool connected"]); LOG.add("info", "Miner started (demo)"); return True
            def stop(s): s.proc = None; s.lines.append([time.time(), "[demo] miner stopped"]); LOG.add("info", "Miner stopped (demo)")
            def stats(s):
                if not s.running(): return {}
                up = time.time() - s.started
                a, b = 32.4e6 + random.uniform(-0.6e6, 0.6e6), 21.1e6 + random.uniform(-0.4e6, 0.4e6)
                return {"hashrate": a + b, "per_gpu": [a, b], "accepted": int(up / 9), "rejected": int(up / 900), "pool": "stratum+tcp://pool.example:3333"}
        class FakeGPU(GPU):
            def read(s):
                on = rig.miner.running(); base["temp"] += ((58 if on else 38) - base["temp"]) * 0.08
                a = {"index": 0, "name": "NVIDIA GeForce RTX 4070 SUPER", "bus": "00000000:02:00.0", "temp": round(base["temp"] + random.uniform(-.4, .4), 1),
                     "mem_temp": None, "power": round((141 if on else 18) + random.uniform(-3, 3), 1), "power_limit": 140.0, "power_default": 220.0,
                     "core_clock": 1800 if on else 210, "mem_clock": 11751 if on else 405, "max_clock": 3105, "fan": None,
                     "util": 100 if on else 2, "vram_used": 11100 if on else 900, "vram_total": 12282, "vram_free": 1180 if on else 11380,
                     "pstate": "P2" if on else "P8"}
                b = {"index": 1, "name": "NVIDIA GeForce RTX 3060", "bus": "00000000:05:00.0", "temp": round(base["temp"] - 3 + random.uniform(-.4, .4), 1),
                     "mem_temp": None, "power": round((105 if on else 12) + random.uniform(-2, 2), 1), "power_limit": 110.0, "power_default": 170.0,
                     "core_clock": 1650 if on else 210, "mem_clock": 7501 if on else 405, "max_clock": 2100, "fan": 55 if on else 30,
                     "util": 100 if on else 0, "vram_used": 11300 if on else 250, "vram_total": 12288, "vram_free": 988 if on else 12038,
                     "pstate": "P2" if on else "P8"}
                s.all = [a, b]
                sel = gpu_devices(rig.cfg)
                return summarize_gpus([g for g in s.all if sel is None or g["index"] in sel] or s.all[:1], 2)
            def apply_profile(s, p, t=None): LOG.add("info", "[demo] profile %s applied" % p.get("name")); return True
            def reset(s, d=None): LOG.add("info", "[demo] clocks reset")
        class FakeCooling(Cooling):
            def read(s):
                on = rig.miner.running(); base["cool"] += ((33.5 if on else 28.5) - base["cool"]) * 0.03; s.source = "demo"; s.last_ok = time.time()
                c = base["cool"]; d = {
                    "quadro.temp1": ("Sensor 1", round(c, 2), "°C", "temp"), "quadro.temp2": ("Sensor 2", round(c - 1.6, 2), "°C", "temp"),
                    "quadro.temp3": ("Sensor 3", round(c - 4.8, 2), "°C", "temp"), "quadro.temp4": ("Sensor 4", 23.1, "°C", "temp"),
                    "quadro.fan1": ("Fan 1", 740 + (120 if on else 0), "RPM", "rpm"), "quadro.fan2": ("Fan 2", 745 + (120 if on else 0), "RPM", "rpm"),
                    "quadro.fan3": ("Fan 3", 760 + (120 if on else 0), "RPM", "rpm"), "quadro.fan4": ("Fan 4", 3180, "RPM", "rpm"),
                    "quadro.fan5": ("Flow speed [dL/h]", round(168 + random.uniform(-2, 2), 1), "L/h", "flow")}
                rig.cfg["cooling"].setdefault("labels", {}).update({k: v for k, v in {"quadro.temp1": "Coolant (GPU in)", "quadro.temp2": "Coolant (rad out)",
                    "quadro.temp3": "Case air", "quadro.temp4": "Room", "quadro.fan4": "Pump (D5)", "quadro.fan5": "Flow"}.items() if k not in rig.cfg["cooling"]["labels"]})
                c_cfg = rig.cfg["cooling"]; c_cfg["enabled"] = True
                if "demo_init" not in c_cfg: c_cfg.update(pump_sensors=["quadro.fan4"], demo_init=True)
                c_cfg["coolant_sensor"] = c_cfg.get("coolant_sensor") or "quadro.temp1"; c_cfg["flow_sensor"] = c_cfg.get("flow_sensor") or "quadro.fan5"
                out = {}
                for k, (lbl, v, u, kind) in d.items():
                    out[k] = {"id": k, "label": lbl, "name": c_cfg["labels"].get(k, lbl), "value": v, "unit": u, "kind": kind, "hidden": k in c_cfg.get("hidden", [])}
                    if k in c_cfg.get("pump_sensors", []): out[k]["role"] = "pump"
                    if k == c_cfg.get("coolant_sensor"): out[k]["role"] = "coolant"
                    if k == c_cfg.get("flow_sensor"): out[k]["role"] = "flow"
                return out
        class FakeChain(Chain):
            def refresh(s, notify):
                s.net = {"nethash": 935e6, "difficulty": 26.1, "height": 2174353 + int(time.time() / 110) % 1000, "block_time": 110,
                         "block_reward": 1500, "per_mhs_day": 580.0, "source": "demo", "t": time.time()}
                s.price = {"cad": 0.0000172, "usd": 0.0000124, "change24h": 2.1, "source": "demo", "t": time.time()}
                s.fx = {"CAD": 1.0, "USD": 0.72, "EUR": 0.66, "GBP": 0.57}
                s.fx_info = {"source": "Bank of Canada (demo)", "date": str(boc_rate_day()), "rate_day": str(boc_rate_day()), "note": ""}
                s.solo = {"blocks": 3, "mature": 5000.0, "immature": 2500.0, "last_block": time.time() - 86400 * 2, "t": time.time()}
                s.mined_txs = [("demo%d" % i, time.time() - 86400 * d, 2500.0) for i, d in enumerate((0.1, 2, 2))]
                s.coins = {"LTC": {"nethash": 3.3e15, "block_time": 150, "block_reward": 6.25}, "DOGE": {"nethash": 3.1e15, "block_time": 60, "block_reward": 10000},
                           "MEWC": {"nethash": 46.5e12, "block_time": 120, "block_reward": 2500}}
                s.prices = {"LTC": 118.0, "DOGE": 0.22, "BTC": 79000.0}
                s.price_sources = {"coinbase": {"BTC": 79010, "LTC": 118.2, "DOGE": 0.221}, "kraken": {"BTC": 78990, "LTC": 117.9, "DOGE": 0.219},
                                   "coingecko": {"BTC": 79000, "LTC": 118.0, "DOGE": 0.22}}
                s.zpool = {"sha256": {"est": 0.00046, "factor": 1e6}, "scrypt": {"est": 0.0127, "factor": 1e3}}
        if not self.cfg.get("asics"):
            self.cfg["asics"] = [{"name": "Elphapex DG2 Mini", "algo": "scrypt", "payout": "merged", "hashrate": 2.4, "watts": 530},
                                 {"name": "Bitaxe Naja Duo", "algo": "sha256", "payout": "zpool", "hashrate": 4.4, "watts": 42}]
        self.miner, self.gpu, self.cool, self.chain = FakeMiner(self.cfg), FakeGPU(self.cfg), FakeCooling(self.cfg), FakeChain(self.cfg)

        self.chain.refresh(None)
        now = time.time()
        for i in range(360):  # one hour of fake history
            t = now - (360 - i) * 10; on = i > 40
            self.history.append([round(t), round(32.4 + random.uniform(-.6, .6), 3) if on else 0, 141 if on else 18, 57 if on else 39,
                                 33 + random.uniform(-.2, .2) if on else 29, 168, 3180])

# ------------------------------------------------------------------ earnings ledger (one row per day)
class Ledger:
    """Day-by-day record of mining time, estimated MEWC, solo blocks, power and money (kept in CAD, shown in any currency)."""
    COLS = ["date", "mining_hours", "avg_mhs", "mewc_estimated", "blocks_found", "mewc_found", "kwh", "power_cost_cad", "value_cad", "mewc_price_cad"]

    def __init__(self, path):
        self.path, self.days, self.blocks = path, {}, {}
        try: self.days = json.load(open(path))
        except Exception: pass
        if not isinstance(self.days, dict): self.days = {}
        self.blocks = self.days.pop("_blocks", None) or {}       # {txid: [date, amount]}: every block reward seen in the wallet
        for r in self.days.values():                              # rows written by older versions
            r.setdefault("blocks", 0); r.setdefault("mewc_found", 0.0)

    def _day(self):
        d = time.strftime("%Y-%m-%d")
        return self.days.setdefault(d, {"mining_s": 0, "mhs_s": 0.0, "mewc_est": 0.0, "blocks": 0, "mewc_found": 0.0,
                                        "kwh": 0.0, "cost_cad": 0.0, "value_cad": 0.0, "price_cad": None})

    def add_tick(self, dt_s, hashrate, mewc_per_day, watts, rate_cad, price_cad):
        r = self._day()
        r["mining_s"] += dt_s; r["mhs_s"] += (hashrate or 0) / 1e6 * dt_s
        mewc = (mewc_per_day or 0) * dt_s / 86400
        kwh = (watts or 0) * dt_s / 3.6e6
        r["mewc_est"] += mewc; r["kwh"] += kwh; r["cost_cad"] += kwh * (rate_cad or 0)
        if price_cad: r["value_cad"] += mewc * price_cad; r["price_cad"] = price_cad

    def sync_blocks(self, txs):
        """Record block rewards from the wallet on the day each block was mined. Blocks that were already in the wallet,
        or that were found while the agent was off, are counted too; nothing is counted twice."""
        changed = False
        for txid, t, amount in txs:
            if txid in self.blocks: continue
            self.blocks[txid] = [time.strftime("%Y-%m-%d", time.localtime(t or time.time())), round(amount or 0, 8)]; changed = True
        if not changed: return
        per = {}
        for d, amount in self.blocks.values():
            c = per.setdefault(d, [0, 0.0]); c[0] += 1; c[1] += amount
        for d, (n, amount) in per.items():
            r = self.days.get(d) or self.days.setdefault(d, {"mining_s": 0, "mhs_s": 0.0, "mewc_est": 0.0, "blocks": 0, "mewc_found": 0.0,
                                                             "kwh": 0.0, "cost_cad": 0.0, "value_cad": 0.0, "price_cad": None})
            r["blocks"], r["mewc_found"] = n, round(amount, 8)

    def save(self):
        try:
            tmp = self.path + ".tmp"; json.dump(dict(self.days, _blocks=self.blocks), open(tmp, "w")); os.replace(tmp, self.path)
        except OSError: pass

    def rows(self, per_cad=1.0, days=None):
        out = []
        for d in sorted(self.days)[-(days or 100000):]:
            r = self.days[d]; h = r["mining_s"] / 3600
            out.append({"date": d, "mining_hours": round(h, 2), "avg_mhs": round(r["mhs_s"] / r["mining_s"], 2) if r["mining_s"] else 0,
                        "mewc_estimated": round(r["mewc_est"], 2), "blocks_found": r["blocks"], "mewc_found": round(r["mewc_found"], 2),
                        "kwh": round(r["kwh"], 3), "power_cost": round(r["cost_cad"] * per_cad, 4), "value": round(r["value_cad"] * per_cad, 4),
                        "net": round((r["value_cad"] - r["cost_cad"]) * per_cad, 4),
                        "mewc_price": r["price_cad"] * per_cad if r["price_cad"] else None})
        return out

    def months(self, per_cad=1.0):
        m = {}
        for r in self.rows(per_cad):
            k = r["date"][:7]; t = m.setdefault(k, {"month": k, "mining_hours": 0, "mewc_estimated": 0, "blocks_found": 0, "mewc_found": 0,
                                                     "kwh": 0, "power_cost": 0, "value": 0, "net": 0})
            for f in ("mining_hours", "mewc_estimated", "blocks_found", "mewc_found", "kwh", "power_cost", "value", "net"): t[f] = round(t[f] + r[f], 4)
        return [m[k] for k in sorted(m)]

    def csv(self, cur="CAD", per_cad=1.0):
        lines = ["date,mining_hours,avg_mhs,mewc_estimated,blocks_found,mewc_found,kwh,power_cost_%s,value_%s,net_%s,mewc_price_%s" % ((cur,) * 4)]
        for r in self.rows(per_cad):
            lines.append(",".join(str(r[k] if r[k] is not None else "") for k in ("date", "mining_hours", "avg_mhs", "mewc_estimated", "blocks_found",
                                                                                     "mewc_found", "kwh", "power_cost", "value", "net", "mewc_price")))
        return "\n".join(lines) + "\n"

# ------------------------------------------------------------------ backups of config.json
def backup_dir(cfg_path): return os.path.join(os.path.dirname(os.path.abspath(cfg_path)), "backups")

def backup_config(cfg_path, why="auto", keep=15):
    """Copy config.json into backups/ next to it (keeps the newest 15)."""
    BACKUP_DIR = backup_dir(cfg_path)
    try:
        if not os.path.exists(cfg_path): return None
        os.makedirs(BACKUP_DIR, exist_ok=True)
        dst = os.path.join(BACKUP_DIR, "config-%s-%s.json" % (time.strftime("%Y%m%d-%H%M%S"), re.sub(r"\W", "", why)[:20]))
        with open(cfg_path, "rb") as a, open(dst, "wb") as b: b.write(a.read())
        old = sorted(glob.glob(os.path.join(BACKUP_DIR, "config-*.json")))
        for f in old[:-keep]: os.remove(f)
        return dst
    except OSError: return None

# ------------------------------------------------------------------ Tailscale-only access
def is_tailscale_or_local(ip):
    ip = (ip or "").split("%")[0]
    if ip.startswith("::ffff:"): ip = ip[7:]
    if ip in ("127.0.0.1", "::1"): return True
    if ip.lower().startswith("fd7a:115c:a1e0:"): return True          # Tailscale IPv6
    try:
        a, b = [int(x) for x in ip.split(".")[:2]]
        return a == 100 and 64 <= b <= 127                             # 100.64.0.0/10 (Tailscale / Headscale)
    except Exception: return False

def tailscale_ips():
    ips = set()
    for cmd in (["tailscale", "ip", "-4"], [r"C:\Program Files\Tailscale\tailscale.exe", "ip", "-4"]):
        rc, out = run_cmd(cmd, timeout=4)
        if rc == 0: ips |= {l.strip() for l in out.splitlines() if is_tailscale_or_local(l.strip())}
        if ips: break
    try: ips |= {i for i in socket.gethostbyname_ex(socket.gethostname())[2] if is_tailscale_or_local(i) and not i.startswith("127.")}
    except Exception: pass
    return sorted(ips)

# ------------------------------------------------------------------ updates from GitHub releases
def check_update(cfg):
    """Newest release (betas included) of update_repo, or of the repo this copy was built from:
    {"build", "tag", "url" of the right file, "newer"}. Only runs when you tap Check for updates."""
    repo = ((cfg.get("update_repo") or "").strip() or BUILT_REPO).strip("/")
    if not repo or "/" not in repo: raise RuntimeError("set the GitHub repo for updates (owner/repo) in Settings > Advanced")
    h = {"Accept": "application/vnd.github+json", "User-Agent": "meow-phone"}
    if cfg.get("update_token"): h["Authorization"] = "Bearer " + cfg["update_token"]
    rels = http_json("https://api.github.com/repos/%s/releases?per_page=15" % repo, headers=h, timeout=15)
    want = "meow-phone-agent.exe" if (FROZEN and IS_WIN) else "meow-phone-agent-linux.zip"
    best = None
    for r in rels if isinstance(rels, list) else []:
        if r.get("draft"): continue
        tag = r.get("tag_name") or ""; build = int(re.sub(r"\D", "", tag) or 0)
        asset = next((a for a in r.get("assets", []) if a.get("name") == want), None)
        if asset and (best is None or build > best[0]): best = (build, tag, r, asset)
    if not best: raise RuntimeError("no release in %s has %s yet" % (repo, want))
    build, tag, r, asset = best
    return {"build": build, "tag": tag, "name": r.get("name"), "current": BUILD, "newer": build > BUILD, "file": want, "repo": repo,
            "beta": bool(r.get("prerelease")), "url": asset.get("url") if cfg.get("update_token") else asset.get("browser_download_url"),
            "notes": (r.get("body") or "")[:600], "published": r.get("published_at")}

class _DropAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """GitHub sends release files from another host with a signed link: don't send the GitHub token there."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlparse(newurl).netloc != urllib.parse.urlparse(req.full_url).netloc:
            for k in list(new.headers):
                if k.lower() == "authorization": del new.headers[k]
            new.unredirected_hdrs.pop("Authorization", None)
        return new

def download(url, dst, token=""):
    h = {"User-Agent": "meow-phone", "Accept": "application/octet-stream"}
    if token: h["Authorization"] = "Bearer " + token
    opener = urllib.request.build_opener(_DropAuthOnRedirect)
    with opener.open(urllib.request.Request(url, headers=h), timeout=120) as r, open(dst, "wb") as f:
        while True:
            b = r.read(1 << 16)
            if not b: break
            f.write(b)

def install_update(cfg, info):
    """Download the new agent, swap it in after this process exits, and start it again with the same arguments."""
    if not info.get("url"): raise RuntimeError("the latest release has no %s" % info.get("file"))
    tmp = os.path.join(BASE_DIR, "update-download")
    download(info["url"], tmp, cfg.get("update_token", ""))
    if FROZEN and IS_WIN:
        exe = sys.executable; new = exe + ".new"; os.replace(tmp, new)
        args = subprocess.list2cmdline(sys.argv[1:])
        bat = os.path.join(BASE_DIR, "apply-update.cmd")
        with open(bat, "w") as f:
            f.write('@echo off\r\n:wait\r\ntasklist /fi "PID eq %d" | find "%d" >nul && (ping -n 2 127.0.0.1 >nul & goto wait)\r\n'
                    'move /y "%s" "%s.old" >nul\r\nmove /y "%s" "%s" >nul\r\nstart "" "%s" %s\r\ndel "%%~f0"\r\n'
                    % (os.getpid(), os.getpid(), exe, exe, new, exe, exe, args))
        subprocess.Popen(["cmd", "/c", bat], creationflags=0x00000008 | NEW_GROUP, close_fds=True)   # DETACHED_PROCESS
        return "restart"
    import zipfile                     # Python copy: replace meowphone_agent.py and ui/ from the Linux zip, then re-exec
    with zipfile.ZipFile(tmp) as z:
        for n in z.namelist():
            rel = n.split("/", 1)[1] if "/" in n else n
            if not rel or rel.endswith("/") or rel.startswith("config"): continue
            if rel == "meowphone_agent.py" or rel.startswith("ui/"):
                dst = os.path.join(BASE_DIR, rel); os.makedirs(os.path.dirname(dst), exist_ok=True)
                with z.open(n) as a, open(dst, "wb") as b: b.write(a.read())
    os.remove(tmp)
    return "reexec"

# ------------------------------------------------------------------ pairing (QR code)
def pair_info(rig):
    """The link a phone needs: http://<this PC>:<port>/?pair=<token>. A phone camera opens the dashboard with it;
    the app's scanner reads the address and token from it."""
    port = rig.port
    ts = tailscale_ips()
    hosts = ts if rig.cfg.get("access") == "tailscale" and ts else local_ips() + [i for i in ts if i not in local_ips()]
    links = ["http://%s:%s/?pair=%s&name=%s" % (h, port, rig.cfg["token"], urllib.parse.quote(rig.cfg["rig_name"])) for h in hosts]
    return {"links": links, "link": links[0] if links else "", "token": rig.cfg["token"], "rig": rig.cfg["rig_name"], "port": port}

def html_escape(t):
    import html
    return html.escape(str(t))

def pair_qr_svg(text):
    """The pairing QR code drawn by this PC (qrcode package, bundled in meow-phone-agent.exe). Nothing is sent anywhere."""
    try:
        import qrcode
        q = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M); q.add_data(text); q.make(fit=True)
        m = q.get_matrix()
    except Exception: return None
    n = len(m)
    d = "".join("M%d %dh1v1h-1z" % (x, y) for y, row in enumerate(m) for x, on in enumerate(row) if on)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" shape-rendering="crispEdges" role="img" aria-label="Pairing QR code">'
            '<rect width="%d" height="%d" fill="#fff"/><path d="%s" fill="#000"/></svg>') % (n, n, n, n, d)

def print_pair_qr(rig):
    info = pair_info(rig)
    try:
        import qrcode
        q = qrcode.QRCode(border=1); q.add_data(info["link"]); q.make(fit=True)
        print("  Scan with the Meow Phone app (or any phone camera) to connect:\n", flush=True)
        q.print_ascii(invert=True); print(flush=True)
    except Exception:
        print("  Pairing QR code: open http://127.0.0.1:%s/pair?token=%s on this PC (or use the tray icon)\n" % (rig.port, rig.cfg["token"]), flush=True)
    print("  Pairing link: %s\n" % info["link"], flush=True)

PAIR_PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Pair a phone</title>
<style>body{font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:95vh;margin:0;background:#fff8f2;color:#2a1205}
main{text-align:center;max-width:420px;padding:24px}#q{display:inline-block;padding:16px;background:#fff;border-radius:12px;border:1px solid #eadfd6}
code{word-break:break-all;font-size:13px;color:#6e5e54}h1{font-weight:500;font-size:22px}</style>
<main><h1>Connect your phone to %(rig)s</h1><div id=q style="width:260px;height:260px">%(svg)s</div><p>Scan this with the Meow Phone app's <b>Scan QR</b> button, or with your phone camera.</p>
<p><code>%(link)s</code></p></main>
"""

# ------------------------------------------------------------------ restarting (after an update)
def restart_self(how):
    time.sleep(1.5)
    if how == "reexec":
        try: os.execv(sys.executable, [sys.executable] + sys.argv)
        except Exception as e: LOG.add("error", "restart failed: %s (start the agent again by hand)" % e)
    os._exit(0)                      # Windows exe: apply-update.cmd swaps the file and starts the new one

# ------------------------------------------------------------------ console window + tray icon (Windows)
class Tray:
    """Tray icon while the agent runs. Hiding the console keeps the icon; closing the agent removes it."""
    def __init__(self, rig):
        self.rig, self.icon, self.hidden = rig, None, False
        try:
            import ctypes
            self.k, self.u = ctypes.windll.kernel32, ctypes.windll.user32
            self.con = self.k.GetConsoleWindow()
        except Exception: self.k = self.u = None; self.con = 0

    def show_console(self, show=True):
        if self.con: self.u.ShowWindow(self.con, 9 if show else 0); self.hidden = not show   # SW_RESTORE / SW_HIDE
        if show and self.con: self.u.SetForegroundWindow(self.con)

    def start(self):
        if not IS_WIN: return False
        try:
            import pystray
            from PIL import Image
        except ImportError:
            LOG.add("info", "Tray icon needs pystray and Pillow (the Windows exe includes them)"); return False
        icon_png = next((p for p in (os.path.join(RES_DIR, "ui", "icon.png"), os.path.join(BASE_DIR, "ui", "icon.png")) if os.path.exists(p)), None)
        img = Image.open(icon_png) if icon_png else Image.new("RGB", (64, 64), (194, 65, 12))
        r = self.rig
        url = lambda path="/": "http://127.0.0.1:%s%s?token=%s" % (r.port, path, r.cfg["token"])
        def item(text, fn, **kw): return pystray.MenuItem(text, lambda icon, it: fn(), **kw)
        menu = pystray.Menu(
            item(lambda it: "Hide console" if not self.hidden else "Show console", lambda: self.show_console(self.hidden), default=True),
            item("Open dashboard", lambda: __import__("webbrowser").open(url("/"))),
            item("Pair a phone (QR code)", lambda: __import__("webbrowser").open(url("/pair"))),
            pystray.Menu.SEPARATOR,
            item(lambda it: "Stop mining" if r.mining_active() else "Start mining",
                 lambda: r.command("stop" if r.mining_active() else "start", "tray")),
            pystray.Menu.SEPARATOR,
            item("Quit Meow Phone agent", self.quit))
        self.icon = pystray.Icon("meow-phone", img, "Meow Phone: " + r.cfg["rig_name"], menu)
        threading.Thread(target=self.icon.run, daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()
        self._on_close()
        return True

    def _watch(self):
        """Minimising the console hides it to the tray; the tooltip follows the status."""
        while True:
            time.sleep(1)
            try:
                if self.con and self.rig.cfg.get("minimize_to_tray", True) and self.u.IsIconic(self.con) and not self.hidden:
                    self.show_console(False)
                if self.icon:
                    st = self.rig.snapshot
                    hr = (st.get("miner") or {}).get("hashrate")
                    self.icon.title = ("Meow Phone: %s · %s" % (st.get("status", "starting"), "%.2f MH/s" % (hr / 1e6) if hr else "idle"))[:120]
            except Exception: pass

    def _on_close(self):
        """Closing the console window ends the agent: take the tray icon away first so no ghost icon is left behind."""
        try:
            import ctypes
            HANDLER = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
            def h(ev):
                if ev in (0, 1, 2, 5, 6):                     # Ctrl+C, Ctrl+Break, close, logoff, shutdown
                    self.remove()
                    try: self.rig.oclog.save()
                    except Exception: pass
                return False
            self._h = HANDLER(h); self.k.SetConsoleCtrlHandler(self._h, True)
        except Exception: pass

    def remove(self):
        try:
            if self.icon: self.icon.visible = False; self.icon.stop()
        except Exception: pass

    def quit(self):
        self.remove(); self.show_console(True)
        r = self.rig
        try: r.oclog.save()
        except Exception: pass
        if r.miner.running(): r.miner.stop(); r._after_stop()
        r.solo.shutdown(force=not r.cfg["solo"].get("keep_running", True))
        os._exit(0)

# ------------------------------------------------------------------ alert history (phone app polls it), Matrix, Uptime Kuma
ALERTS, ALERTS_SEQ, ALERT_LOCK = collections.deque(maxlen=300), [], threading.Lock()

def send_matrix(mx, text):
    try:
        room = urllib.parse.quote(mx["room_id"], safe="")
        url = "%s/_matrix/client/v3/rooms/%s/send/m.room.message/meowphone%d%d" % (mx["homeserver"].rstrip("/"), room, int(time.time() * 1000), random.randint(0, 999))
        http_json(url, data={"msgtype": "m.text", "body": text}, headers={"Authorization": "Bearer " + mx["access_token"]}, method="PUT", timeout=10)
    except Exception as e: LOG.add("warn", "Matrix alert failed: %s" % str(e)[:120])

def kuma_ping(url, status_text):
    base = url.split("?", 1)[0]
    try: urllib.request.urlopen(base + "?status=up&msg=" + urllib.parse.quote(status_text[:100]) + "&ping=", timeout=8).read()
    except Exception as e: LOG.add("warn", "Uptime Kuma ping failed: %s" % str(e)[:100])

# ------------------------------------------------------------------ alerts (console + logs/alerts.log)
ALERT_EVENTS = ("safety", "crash", "stuck", "dag", "node", "fallback")

def write_alert(event, title, msg=""):
    line = "%s  %-8s %s%s" % (time.strftime("%Y-%m-%d %H:%M:%S"), event.upper(), title, (" – " + msg) if msg else "")
    try: print("  ! " + line, flush=True)
    except Exception: pass
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, "alerts.log"), "a", encoding="utf-8") as f: f.write(line + "\n")
    except OSError: pass

# ------------------------------------------------------------------ HTTP API
def make_handler(rig):
    class H(BaseHTTPRequestHandler):
        server_version = "meow-phone/" + VERSION
        def log_message(self, *a): pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store"); self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.end_headers(); self.wfile.write(data)

        def _allowed(self):
            return rig.cfg.get("access", "lan") != "tailscale" or is_tailscale_or_local(self.client_address[0])

        def _authed(self):
            if not self._allowed(): return False
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            tok = (self.headers.get("Authorization") or "").replace("Bearer ", "").strip() or (q.get("token") or [""])[0]
            return hmac.compare_digest(tok.encode(), rig.cfg["token"].encode())

        def do_OPTIONS(self): self._send(204, b"")

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path in ("/", "/index.html"):
                for p in (os.path.join(RES_DIR, "ui", "index.html"), os.path.join(BASE_DIR, "ui", "index.html")):
                    if os.path.exists(p): return self._send(200, open(p, "rb").read(), "text/html; charset=utf-8")
                return self._send(404, {"error": "ui/index.html missing"})
            if not self._allowed(): return self._send(403, {"error": "this agent only accepts connections over Tailscale"})
            if path == "/api/ping": return self._send(200, {"ok": True, "version": VERSION, "rig": rig.cfg["rig_name"]})
            if not self._authed(): return self._send(401, {"error": "bad token"})
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            with rig.lock:
                if path == "/api/status": return self._send(200, rig.snapshot)
                if path == "/api/history":
                    since = time.time() - float((q.get("hours") or ["1"])[0]) * 3600
                    return self._send(200, {"cols": ["t", "mhs", "power", "gpu_temp", "coolant", "flow", "pump"],
                                            "rows": [h for h in rig.history if h[0] >= since]})
                if path == "/api/log":
                    which = (q.get("of") or ["miner"])[0]
                    src = {"miner": rig.miner.lines, "node": rig.solo.node.lines, "stratum": rig.solo.stratum.lines}.get(which, rig.miner.lines)
                    return self._send(200, list(src)[-300:])
                if path == "/api/events": return self._send(200, LOG.list()[-200:])
                if path == "/api/config":
                    c = copy.deepcopy(rig.cfg); c["token"] = "(hidden)"
                    for sp in SECRETS:
                        d = c
                        for k in sp[:-1]: d = d.get(k) if isinstance(d, dict) else None
                        if isinstance(d, dict) and d.get(sp[-1]): d[sp[-1]] = "(hidden)"
                    return self._send(200, c)
                if path == "/api/sensors": return self._send(200, list(rig.sensors.values()))
                cur, per = rig.cur()
                if path == "/api/earnings":
                    return self._send(200, {"currency": cur, "days": rig.ledger.rows(per, int((q.get("days") or ["60"])[0])), "months": rig.ledger.months(per)})
                if path in ("/api/earnings.csv", "/earnings.csv"):
                    self.send_response(200)
                    data = rig.ledger.csv(cur, per).encode()
                    self.send_header("Content-Type", "text/csv"); self.send_header("Content-Length", str(len(data)))
                    self.send_header("Content-Disposition", 'attachment; filename="meowphone-earnings-%s.csv"' % time.strftime("%Y%m%d"))
                    self.send_header("Access-Control-Allow-Origin", "*"); self.end_headers(); self.wfile.write(data); return
                if path == "/api/backup":
                    return self._send(200, dict(copy.deepcopy(rig.cfg), _backup={"version": VERSION, "rig": rig.cfg["rig_name"],
                                                                                "saved": time.strftime("%Y-%m-%d %H:%M:%S")}))
                if path == "/api/backups":
                    return self._send(200, [os.path.basename(f) for f in sorted(glob.glob(os.path.join(backup_dir(rig.cfg_path), "config-*.json")), reverse=True)])
                if path == "/api/lookup":
                    sel = set(rig.gpu.selected())         # the GPUs that mine first, then the rest, no repeats
                    names = list(dict.fromkeys([g["name"] for g in rig.gpu.all if g.get("name") and g.get("index") in sel] +
                                               [g["name"] for g in rig.gpu.all if g.get("name")]))
                    g = (q.get("gpu") or [""])[0].strip() or names[0]
                    with rig.lookup.lock: res = rig.lookup.run(rig, g, force=(q.get("refresh") or ["0"])[0] == "1")
                    res["rig_gpus"] = names; res["profiles"] = [p.get("name") for p in rig.cfg["gpu"]["profiles"]]
                    return self._send(200, res)
                if path == "/api/oc/results":
                    sh = rig.cfg.get("oc_share") or {}
                    return self._send(200, {"results": rig.oclog.list((10 if fnum(sh.get("min_minutes")) is None else fnum(sh.get("min_minutes")))), "share_enabled": bool(sh.get("enabled")),
                                            "share_url": sh.get("url") or "", "min_minutes": (10 if fnum(sh.get("min_minutes")) is None else fnum(sh.get("min_minutes")))})
                if path == "/api/oc/export":        # exactly what Submit would send, for submitting by hand
                    return self._send(200, {"results": [OcLog.public(x) for x in rig.oclog.list() if x["ready"]]})
                if path == "/api/lookup/raw":
                    try: return self._send(200, json.load(open(rig.lookup.raw_path, encoding="utf-8")))
                    except Exception as ex: return self._send(200, {"error": "nothing fetched yet (%s)" % ex})
                if path == "/api/alerts":
                    since = int((q.get("since") or ["-1"])[0])
                    with ALERT_LOCK: items = [x for x in ALERTS if x["id"] > since]
                    return self._send(200, {"last": len(ALERTS_SEQ) - 1, "boot": AGENT_BOOT, "alerts": items[-50:]})
                if path == "/api/pair":
                    info = pair_info(rig); info["svg"] = pair_qr_svg(info["link"]) if info["link"] else None
                    return self._send(200, info)
                if path == "/pair":
                    info = pair_info(rig)
                    svg = pair_qr_svg(info["link"]) or "(QR code needs the qrcode package: pip install qrcode. Type the link below instead.)"
                    return self._send(200, (PAIR_PAGE % {"rig": html_escape(rig.cfg["rig_name"]), "link": html_escape(info["link"]), "svg": svg}).encode(),
                                      "text/html; charset=utf-8")
                if path == "/api/update/check":
                    try: return self._send(200, check_update(rig.cfg))
                    except Exception as e: return self._send(200, {"error": str(e)[:200], "current": BUILD})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            if not self._authed(): return self._send(401, {"error": "bad token"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode() or "{}") if n else {}
            except Exception: return self._send(400, {"error": "bad json"})
            if path in ("/api/miner/start", "/api/miner/stop", "/api/miner/restart"):
                ok = rig.command(path.rsplit("/", 1)[1], "app"); return self._send(200, {"ok": bool(ok)})
            if path == "/api/mode": rig.set_mode(body.get("mode", "manual"), "app"); return self._send(200, {"ok": True})
            if path == "/api/profile":
                with rig.lock:
                    if body.get("gpu") is not None and str(body.get("gpu")) != "":   # one card only
                        a = rig.cfg["gpu"].setdefault("assign", {})
                        if body.get("name"): a[str(body["gpu"])] = body["name"]
                        else: a.pop(str(body["gpu"]), None)
                    else: rig.cfg["gpu"]["active_profile"] = body.get("name", "")
                    rig.save_config()
                restart = rig.miner.running()
                if restart: rig.command("restart", "profile change")   # SRBMiner flags only apply at launch
                LOG.add("info", "Profile set to %s" % body.get("name")); return self._send(200, {"ok": True})
            if path == "/api/safety/reset":
                with rig.lock: rig.safety = {"tripped": False, "why": ""}
                LOG.add("info", "Safety cutoff reset from app"); return self._send(200, {"ok": True})
            if path == "/api/config":
                if not isinstance(body, dict): return self._send(400, {"error": "expected an object"})
                rig.update_config(body); return self._send(200, {"ok": True})
            if path == "/api/token/regenerate":
                return self._send(200, {"ok": True, "token": rig.regenerate_token()})
            if path == "/api/oc/submit":
                try: return self._send(200, dict(rig.oclog.submit(rig, body.get("ids") or []), ok=True))
                except Exception as ex: return self._send(200, {"ok": False, "error": str(ex)[:200]})
            if path == "/api/oc/delete":
                rig.oclog.delete(body.get("ids") or []); return self._send(200, {"ok": True})
            if path == "/api/profile/add":       # overclock from the GPU tuning tab
                p = body.get("profile") or {}
                keys = ("name", "power_limit", "core_offset", "mem_offset", "core_clock", "mem_clock", "fan", "command", "stop_command")
                p = {k: ("" if p.get(k) is None else str(p.get(k)).replace("|", "/").strip()) for k in keys}
                if not p["name"]: return self._send(400, {"error": "profile needs a name"})
                with rig.lock:
                    backup_config(rig.cfg_path, "before-profile")
                    profs = rig.cfg["gpu"]["profiles"]
                    i = next((n for n, x in enumerate(profs) if x.get("name") == p["name"]), None)
                    if i is None: profs.append(p)
                    else: profs[i] = p
                    rig.save_config()
                LOG.add("info", "Overclock profile %s %s" % (p["name"], "added" if i is None else "updated"))
                return self._send(200, {"ok": True, "updated": i is not None})
            if path == "/api/test/alert":
                rig.notify(body.get("event") or "safety", "Test alert from %s" % rig.cfg["rig_name"], "If you see this, alerts work."); return self._send(200, {"ok": True})
            if path == "/api/summary/now":
                rig._daily_summary(force=True); return self._send(200, {"ok": True})
            if path == "/api/backup/now":
                return self._send(200, {"ok": True, "file": os.path.basename(backup_config(rig.cfg_path, "manual") or "")})
            if path == "/api/restore":
                try:
                    data = body.get("config") if isinstance(body.get("config"), dict) else body
                    if body.get("file"):            # one of the automatic backups on the PC
                        f = os.path.join(backup_dir(rig.cfg_path), os.path.basename(body["file"])); data = json.load(open(f, encoding="utf-8"))
                    data = {k: v for k, v in data.items() if k != "_backup"}
                    rig.restore_config(data, keep_token=body.get("keep_token", True)); return self._send(200, {"ok": True})
                except Exception as e: return self._send(400, {"error": str(e)[:200]})
            if path == "/api/update/install":
                try:
                    info = check_update(rig.cfg)
                    if not info["newer"] and not body.get("force"): return self._send(200, {"ok": False, "error": "already up to date"})
                    was = rig.want_running
                    rig.persist["resume_mining"] = bool(was); rig._slow()
                    if rig.miner.running(): rig.miner.stop(); rig._after_stop()
                    how = install_update(rig.cfg, info)
                    LOG.add("warn", "Updating to build %s: the agent restarts in a few seconds" % info["build"])
                    self._send(200, {"ok": True, "build": info["build"]})
                    threading.Thread(target=restart_self, args=(how,), daemon=True).start(); return
                except Exception as e: return self._send(200, {"ok": False, "error": str(e)[:200]})
            return self._send(404, {"error": "not found"})
    return H

def local_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("10.255.255.255", 1)); ips.add(s.getsockname()[0]); s.close()
    except Exception: pass
    return sorted(ips) or ["127.0.0.1"]

class ConfigError(Exception): pass

def main():
    try: _main()
    except KeyboardInterrupt: pass
    except Exception as e:
        print("\n  Meow Phone agent couldn't start:\n")
        print("  " + (str(e) if isinstance(e, ConfigError) else traceback.format_exc()).replace("\n", "\n  "))
        if FROZEN or IS_WIN:
            try: input("\n  Press Enter to close...")
            except Exception: pass
        sys.exit(1)

def _main():
    if len(sys.argv) == 3 and sys.argv[1] == "--send-ctrl-c": _send_ctrl_c(int(sys.argv[2]))
    ap = argparse.ArgumentParser(description="Meow Phone agent")
    ap.add_argument("--config", default=os.path.join(BASE_DIR, "config.json"))
    ap.add_argument("--demo", action="store_true", help="simulate a rig (no miner, GPU or sensors needed)")
    ap.add_argument("--port", type=int); ap.add_argument("--print-token", action="store_true")
    a = ap.parse_args()
    if a.demo and a.config == os.path.join(BASE_DIR, "config.json"): a.config = os.path.join(BASE_DIR, "config.demo.json")
    rig = Rig(a.config, demo=a.demo)
    if a.print_token: print(rig.cfg["token"]); return
    port = rig.port = a.port or rig.cfg["port"]
    httpd = ThreadingHTTPServer((rig.cfg["listen"], port), make_handler(rig))
    if rig.persist.pop("resume_mining", False):          # was mining before an update restart
        LOG.add("info", "Resuming mining after the update"); threading.Timer(8, lambda: rig.command("start", "update")).start()
    threading.Thread(target=rig.loop, daemon=True).start()
    print("\n  Meow Phone agent %s%s" % (VERSION, " (demo mode)" if a.demo else ""))
    for ip in local_ips(): print("  Dashboard: http://%s:%s" % (ip, port))
    print("  Access token: %s\n  Config: %s\n" % (rig.cfg["token"], a.config), flush=True)
    if rig.cfg.get("access") == "tailscale": print("  Access: Tailscale only (%s)\n" % (", ".join(tailscale_ips()) or "no Tailscale address found yet"), flush=True)
    print_pair_qr(rig)
    tray = Tray(rig)
    if tray.start() and rig.cfg.get("start_hidden"): tray.show_console(False)
    if not is_admin() and not a.demo:
        print("  NOTE: not running as administrator, so overclocking and clock resets won't work.\n"
              "        Right-click meow-phone-agent.exe > Run as administrator (install-autostart.ps1 does this for you).\n", flush=True)
    try: httpd.serve_forever()
    except KeyboardInterrupt:
        tray.remove(); rig.oclog.save()
        if rig.miner.running(): rig.miner.stop()
        rig.solo.shutdown(force=not rig.cfg["solo"].get("keep_running", True))

if __name__ == "__main__":
    main()
