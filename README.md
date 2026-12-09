# Meow Phone (beta)

Control and watch a **Meowcoin (MEWC, MeowPow)** GPU mining PC from your Android phone. There are two parts:

- **The agent** runs on the mining PC (Windows or Linux). It starts and stops the miner, applies GPU overclocks, watches temperatures, and works out earnings. It serves a small dashboard on your network.
- **The Meow Phone app** (Android 8+) is that dashboard on your phone, with pairing by QR code, several rigs and notifications. You can also just open the agent's address in any browser.

> ## ⚠️ This is a beta
> So far it has only been tested on **one setup: Windows 11, an NVIDIA RTX 4070 Super, and meowpowminer, with only a locked core clock** (no clock offsets, no memory clock, no power limit change).
>
> Everything else is **untested** and may not work: other NVIDIA cards, AMD cards, SRBMiner, custom miners, Linux, solo mining, watercooling sensors, NightScreen, Home Assistant, alerts, the GPU tuning lookup, ASIC estimates and the collector server. Start with the safety limits on, watch the first runs, and please report what works and what doesn't in **Issues**.
>
> Mining makes your GPU run hot for hours. You use this at your own risk.

---

## Contents

1. [Privacy: what stays on your PC](#1-privacy-what-stays-on-your-pc)
2. [Before you start: antivirus exclusion (required)](#2-before-you-start-antivirus-exclusion-required)
3. [Quick start on Windows](#3-quick-start-on-windows)
4. [The phone app](#4-the-phone-app)
5. [Setting up the miner](#5-setting-up-the-miner)
6. [GPU overclock profiles](#6-gpu-overclock-profiles)
7. [Auto mode](#7-auto-mode)
8. [The settings screen (Basic and Advanced)](#8-the-settings-screen-basic-and-advanced)
9. [config.json: every setting explained](#9-configjson-every-setting-explained)
10. [Command-line options and flags](#10-command-line-options-and-flags)
11. [Optional extras](#11-optional-extras)
12. [Files the agent creates](#12-files-the-agent-creates)
13. [Building it yourself / your own fork](#13-building-it-yourself--your-own-fork)
14. [Troubleshooting](#14-troubleshooting)
15. [Known limitations](#15-known-limitations)

---

## 1. Privacy: what stays on your PC

**Everything you set up and everything the agent records stays on your mining PC.** That includes your settings, access token, wallet address, earnings log, overclock results, alert history and backups. None of it is sent anywhere by default. There is no account, no telemetry and no analytics.

The agent does fetch **public** information so it can show prices and earnings. These requests carry nothing about you or your rig, apart from your internet IP address, as any web request does:

| What | From | When |
|---|---|---|
| MEWC price | nonkyc.io, CoinGecko, Coinbase, Kraken (whichever answers) | every few minutes |
| Exchange rates for USD / EUR / GBP | Bank of Canada, Coinbase | a few times a day |
| MEWC network difficulty / hashrate | your own node if you set one up, otherwise WhatToMine | every few minutes |
| zpool and scrypt coin estimates | zpool.ca, WhatToMine | **only** if you add ASICs |
| GPU tuning lookups | hashrate.no, WhatToMine | **only** if you add their API keys, and only when you open the tab |
| Updates | GitHub (this repository) | **only** when you tap *Check for updates* |

Everything that **sends** data stays **off** until you set it up yourself:

- **Sharing your overclock results** is under **Settings → Advanced → Share overclock results**. It's off by default. Even when it's on, nothing is sent until you tap **Submit** on a result, twice. Results go only to a collector server **you** choose (for example your own, see [§11](#overclock-results-and-the-collector-server)). A submission holds the GPU model, VRAM, driver, miner, settings and measured numbers, and never your wallet, pool, rig name, IP or profile commands.
- **Alerts** (ntfy, Matrix, Uptime Kuma, Home Assistant/MQTT) only go to servers whose addresses you type in.
- **Phone notifications:** the phone asks your own agent; nothing goes through anyone else's server.

**Keep the agent on your own network.** Its port (8787) is protected by an access token, but it is **not** meant to be opened to the internet. To use it away from home, use a VPN such as Tailscale or Headscale. *Settings → Advanced → Who can connect → Only over Tailscale* locks it to that.

---

## 2. Before you start: antivirus exclusion (required)

Windows Security (and most antivirus programs) treats **crypto miners as "potentially unwanted"**. It quietly deletes or blocks them, and sometimes the agent that starts them too. Typical signs: the miner file disappears, the miner "crashes" right away, or the agent says the miner path doesn't exist.

**Before you download the miner, exclude the folder you'll keep the agent and miner in.** For example, use one folder `C:\Mining` with the agent in it and the miner in a sub-folder.

**Windows Security:**
1. Create the folder first (e.g. `C:\Mining`).
2. Open **Windows Security → Virus & threat protection → Manage settings** (under *Virus & threat protection settings*).
3. Scroll to **Exclusions → Add or remove exclusions → Add an exclusion → Folder**, and pick `C:\Mining`.
4. Now download or unzip the agent and the miner **into** that folder.

**Or in PowerShell as Administrator:**

```powershell
New-Item -ItemType Directory -Force C:\Mining | Out-Null
Add-MpPreference -ExclusionPath "C:\Mining"
```

- If the browser blocks the miner download, it's the same reason. Download it with the exclusion already in place, or unzip it straight into the excluded folder.
- If you use another antivirus, add the same folder to its exclusions.
- Only exclude the folder that holds the agent and the miner, and only put files there that you downloaded from their official pages.

Linux doesn't need this.

---

## 3. Quick start on Windows

You need:
- A Windows 10/11 PC with an NVIDIA GPU (AMD is untested). The NVIDIA driver installs `nvidia-smi`, which the agent uses.
- A MEWC wallet address.
- A miner. The tested one is **meowpowminer**; SRBMiner-MULTI is supported but untested in this beta.
- An Android phone (optional; any browser on your network works too).

Steps:

1. **Make the excluded folder first** (see [§2](#2-before-you-start-antivirus-exclusion-required)), e.g. `C:\Mining`.
2. From the newest **Release** of this repository (marked *Pre-release*), download `meow-phone-agent.exe` into `C:\Mining`. Optionally also download `install-autostart.ps1`.
3. Download your miner into a sub-folder, e.g. `C:\Mining\meowpowminer\`.
4. **Run `meow-phone-agent.exe` as Administrator** (right-click → *Run as administrator*). Admin rights are only needed for GPU tuning; mining works without them. On the first start it:
   - creates `config.json` next to the exe, with **fresh default settings** and a new random access token;
   - prints the dashboard address, the token and a **QR code** for pairing your phone;
   - puts an icon in the tray. Closing the window to the tray keeps it running; *Quit* in the tray menu stops it.
   - Windows Firewall may ask about network access: allow it on **Private** networks so your phone can reach it.
5. **Pair your phone:** install `MeowPhone.apk` (see [§4](#4-the-phone-app)), open it, tap **Scan QR code**, and scan the code in the agent's window (or tray icon → *Pair a phone*). Or open the printed address in a browser and type the token.
6. In the app, open **Settings → Basic → Miner**. Set the miner type, the miner's path, your pool (or solo) address, your wallet and a worker name. Then **Save**. See [§5](#5-setting-up-the-miner).
7. Tap **Start**. The dashboard shows the hashrate within a minute or two.
8. Optional: run `install-autostart.ps1` once as Administrator (from the same folder) to start the agent at every log on with admin rights. It also allows port 8787 through the firewall for *Private* networks.

**Linux:** download `meow-phone-agent-linux.zip`, unzip it, and run the installer from that folder:

```sh
unzip meow-phone-agent-linux.zip && cd meow-phone-agent
sudo ./install-linux.sh              # installs what's needed and starts the agent at every boot (as root, so GPU tuning works)
```

Other options: `sudo ./install-linux.sh --no-service` (set up only; start it yourself with `./run-agent.sh`), `./install-linux.sh --user` (no root: starts when you log in, without GPU tuning), `sudo ./install-linux.sh --uninstall`.

| Distro family | Package manager | Start at boot |
|---|---|---|
| Ubuntu, Debian, Linux Mint, Pop!_OS, Zorin, elementary | apt | systemd |
| Fedora, RHEL, Rocky, Alma, Nobara | dnf | systemd |
| Arch, Manjaro, EndeavourOS, CachyOS | pacman | systemd |
| openSUSE Leap / Tumbleweed | zypper | systemd |
| Alpine, Gentoo, Artix | apk / (manual) | OpenRC |
| Void, others | xbps / (manual) | cron `@reboot` |

The installer needs nothing but Python 3.8+ (it installs it if missing). The optional modules (Home Assistant/MQTT, QR codes, QUADRO USB) go into a private `.venv` folder next to the agent, so the system Python isn't touched (newer Debian, Ubuntu, Fedora and Arch refuse system-wide `pip install`). If port 8787 is blocked by `ufw` or `firewalld`, it's opened to your home network only. You can still run `python3 meowphone_agent.py` directly without installing anything.

On a desktop, idle and full-screen game detection work on X11 and on GNOME Wayland (Ubuntu, Fedora, Debian), including Steam/Proton games, and also when the agent runs as root from the service. Long game names in `block_processes` now match too (for Wine/Proton games, use the `.exe` name).

---

## 4. The phone app

- **Installing:** download `MeowPhone.apk` from the release on your phone and open it. Android asks you to allow installing from your browser or Files app, once. Android 8 or newer is needed.
- **Pairing:** *Scan QR code* (uses Google Play services' scanner, so no camera permission is needed) or type the address and token.
- **Several rigs:** add each one; switch between them at the top. Each rig has its own token.
- **Notifications:** *Settings → Phone notifications*. Only **Safety stop** is ticked at first; tick any others you want (block found, stuck hashrate, crashes, node problems and so on). Android only lets apps check in the background about every 15 minutes, so use ntfy or Matrix for instant alerts.
- **Updating the app:** install the newer APK over the old one. If Android says the app conflicts with an existing one, that copy was signed with a different key (see [§13](#13-building-it-yourself--your-own-fork)); uninstall the old app first.
- **Security:** the token is a password for your rig. *Settings → Advanced → Make a new access token* replaces it; the device you do it from switches automatically and shows a new QR code for the others.

---

## 5. Setting up the miner

*Settings → Basic → Miner* (or `miner` in `config.json`, see [§9](#9-configjson-every-setting-explained)).

### meowpowminer (the tested setup)

| Setting | Example |
|---|---|
| GPU miner | `meowpowminer` |
| Miner program path | `C:/Mining/meowpowminer/meowpowminer.exe` |
| Pool or solo address | `stratum+tcp://pool.example.com:3333` |
| MEWC wallet address | your address |
| Worker name | `rig1` |

The agent starts it like this (you don't type this, it's for reference):

```
meowpowminer.exe -U -P stratum+tcp://WALLET.WORKER@pool:port [-P fallback] --api-bind 127.0.0.1:-21550 [--cu-devices 0 1]
```

- `-U` is CUDA (NVIDIA), `-G` is OpenCL (AMD), and `-X` is both (only when mixing brands, Advanced).
- `--api-bind 127.0.0.1:-PORT` is a read-only stats API on this PC only; the agent reads the hashrate from it.
- `--cu-devices` / `--cl-devices` are only added when you pick specific GPUs.
- **Solo with meowpowminer, straight to your node:** use `http://RPCUSER:RPCPASS@127.0.0.1:8819` as the address.

### SRBMiner-MULTI (supported, untested in this beta)

The agent starts it with:
```
SRBMiner-MULTI --algorithm meowpow --pool POOL[,FALLBACK] --wallet WALLET.WORKER --password x --api-enable --api-port 21550 --disable-cpu [--gpu-id 0,1] [overclock flags] [extra arguments]
```

SRBMiner sets overclocks itself (see [§6](#6-gpu-overclock-profiles)).

> SRBMiner has a built-in dev fee: for a short time it mines for its developers. On a small solo setup that can look like the miner "hanging". That's one reason the tested setup is meowpowminer.

### Custom miner

Set *GPU miner* to `custom` and write the whole command in *Custom command* (Advanced). These placeholders get filled in: `{wallet}` `{worker}` `{pool}` `{api_port}`. Set *Stats API* to the kind your miner offers (or `none`).

### Pool or solo

- **Pool:** any `stratum+tcp://` address. Set a **fallback pool** if you like; it's used if the main one fails.
- **Solo:** point the miner at a stratum running on this PC (`127.0.0.1`), and fill in *Solo node & stratum*. The agent then starts `meowcoind` and a stratum proxy (e.g. Meowcoin-Stratum-Proxy) for you, waits for the node to sync, and shows the node's health. While the node or stratum is down, it mines on the fallback pool and switches back by itself.
- *Pool or solo* (`miner.target`): `auto` decides from the address (this PC = solo).

---

## 6. GPU overclock profiles

A **profile** is a named set of overclock settings. You make profiles in Settings, then pick one per GPU on the dashboard. The agent applies the chosen profile when mining starts and puts the card back to normal when mining stops.

### Where to put the core clock (step by step in the app)

1. Open the app (or the dashboard in a browser) and tap **Settings** (top right).
2. Stay on the **Basic** tab and scroll down to **GPU → Overclock profiles**. Each profile is a box with labelled fields.
3. Tap **+ Add a profile**. In the new box, fill in:
   - **Profile name:** anything, e.g. `Core lock 1800`.
   - **Core clock lock (MHz):** the speed to lock the GPU core at, e.g. `1800`. **This is the only setting the beta has been tested with.**
   - Leave every other field **empty**. Empty means "don't touch this setting".
4. Tap **Save** at the bottom.
5. Close Settings. On the dashboard's **GPU** card, each GPU has a **Profile** drop-down: pick `Core lock 1800`.
6. Start mining (or stop and start, if it was already mining). The agent applies the profile, and the GPU card shows the clocks.
7. For the clock lock and power limit to apply, **the agent must run as Administrator**. If it isn't, the agent's log (dashboard → Log) warns you.

The fields in a profile:

| Field | Unit | What it does | Who can apply it |
|---|---|---|---|
| Power limit | W | Caps the card's power draw (e.g. `200`). | Every miner (nvidia-smi, admin) |
| Core clock lock | MHz | Locks the core at this speed (e.g. `1800`). **Tested.** | Every miner (nvidia-smi, admin) |
| Memory clock lock | MHz | Locks the memory clock (e.g. `9501`). | Every miner, newer NVIDIA cards (nvidia-smi, admin) |
| Core offset | ± MHz | Adds to / subtracts from the core clock (e.g. `150`, `-100`). | SRBMiner, or MSI Afterburner while it runs |
| Memory offset | ± MHz | Adds to the memory clock (e.g. `1000`). | SRBMiner, or MSI Afterburner while it runs |
| Fan | % | Fixed fan speed (e.g. `60`). Leave empty on watercooled cards. | SRBMiner, or MSI Afterburner |
| Command when mining starts / stops | (optional) | Runs a program, e.g. switch an MSI Afterburner profile: `"C:\Program Files (x86)\MSI Afterburner\MSIAfterburner.exe" -Profile2`. | Any |

Tips:
- Start with a lower clock, watch temperature, power and the hashrate for a while, and change **one** value at a time.
- *Remove this profile* deletes one (tap twice).
- **Copy all profiles** copies them as text lines (`name | power limit | core offset | memory offset | core clock | memory clock | fan | start command | stop command`) to move them to another rig. *Paste profile lines* adds them back, and lines copied from the GPU tuning tab work there too.
- In `config.json` they're the `gpu.profiles` list (see [§9](#gpu)).

**Who can apply what:**

| Setting | SRBMiner | meowpowminer / custom (NVIDIA) | AMD without SRBMiner |
|---|---|---|---|
| Power limit | ✔ (its own flag) | ✔ nvidia-smi `-pl` (needs admin) | Linux as root only |
| Core clock (lock) | ✔ | ✔ nvidia-smi `-lgc` (needs admin) | ✖ |
| Memory clock (lock) | ✔ | ✔ nvidia-smi `-lmc` (needs admin, newer cards) | ✖ |
| Core / memory offset | ✔ | ✖ use MSI Afterburner | ✖ |
| Fan | ✔ | ✖ use MSI Afterburner | ✖ |

- **Offsets with meowpowminer:** nvidia-smi can't set clock offsets. If **MSI Afterburner** is running, the agent leaves offsets to it, so set them there. If it isn't running, the offsets are **ignored** and the dashboard says so in red.
- **The flags SRBMiner gets**, one value per GPU, comma-separated: `--gpu-plimit0`, `--gpu-coffset0`, `--gpu-moffset0`, `--gpu-cclock0`, `--gpu-mclock0`, `--gpu-fan0`.
- **Commands:** *command when mining starts / stops* run any program, for example `"C:\Program Files (x86)\MSI Afterburner\MSIAfterburner.exe" -Profile2` to switch Afterburner profiles.
- **GPU tuning tab:** looks up MEWC hashrates and overclocks for your card on hashrate.no (free API key) and WhatToMine (API token). You can copy a tune as a profile line or add it to the rig. It records **your own** results too. See [§11](#gpu-tuning-tab).

---

## 7. Auto mode

Switch the rig to **Auto** on the dashboard and it mines only when all of these allow it:

- **Schedule** (*Mine during*): all hours, cheap electricity only, or overnight 11 pm–7 am.
- **Idle:** no keyboard or mouse use for *idle minutes* (default 10).
- **Not busy:** nothing full screen (games, videos), and none of the programs in *Pause while these programs run* is running.
- **Profit:** optional, *only mine when profitable* at the current electricity price, with an optional minimum per day.
- **NightScreen:** optional, *mine only while NightScreen has the screens off*. If NightScreen isn't running, the idle and full-screen checks are used instead.
- **MQTT conditions** (Advanced): optional, e.g. only when a Home Assistant sensor says `on`.
- **Safety:** always. GPU temperature, and with watercooling, coolant, flow, pump and stale sensors. A safety stop always stops mining, in Manual mode too.

*Minimum seconds between start/stop* (Advanced, default 120) stops it flapping on and off.

---

## 8. The settings screen (Basic and Advanced)

**Basic** has what most rigs need:
- your rigs and pairing
- miner
- auto mode
- GPU and profiles
- solo node and stratum
- ASIC estimates
- watercooling and sensor names
- safety
- electricity and currency
- earnings
- alerts and the daily summary
- phone notifications
- GPU tuning lookup keys
- Home Assistant
- backups and updates

**Advanced** holds options most people never need or don't want on by default:
- Tailscale-only access, the GitHub token and repo for updates, and the update interval
- mixing NVIDIA and AMD, the nvidia-smi path and the VRAM reserve
- extra miner arguments, the custom command and the stats API, plus the "hashrate stuck at 0" alert time
- MQTT conditions, the NightScreen file and the minimum time between start and stop
- node-health thresholds, pool stats and Uptime Kuma
- lookup caching
- **sharing overclock results**
- making a new access token

Saving writes `config.json` (keeping a backup) and applies the changes straight away. Secrets you saved (GitHub token, Matrix token, API keys, collector token) show as `(hidden)`; leave them that way to keep them.

---

## 9. config.json: every setting explained

`config.json` lives next to the agent (or wherever `--config` points). The agent creates it with the defaults below on the first start, and adds any new settings from updates by itself. You normally change it through *Settings*, but you can edit it in a text editor while the agent is stopped.

- In paths, use forward slashes (`C:/Mining/miner.exe`) or double backslashes (`C:\\Mining\\miner.exe`). If you paste single backslashes or curly quotes, the agent repairs them and keeps a `.bak` copy.
- If the file has a mistake, the agent shows the line and waits instead of starting.
- `config.example.json` in the Linux zip and in this repo is the full default file.

### Top level

| Key | Default | Meaning |
|---|---|---|
| `listen` | `"0.0.0.0"` | Network address the dashboard listens on. `0.0.0.0` = all; `127.0.0.1` = this PC only. |
| `port` | `8787` | Dashboard / API port. Also `--port`. |
| `token` | created on first run | Access token (password) for the app and dashboard. Make a new one in Settings → Advanced. |
| `rig_name` | `"My rig"` | Name shown in the app, tray and alerts. |
| `poll_seconds` | `5` | How often readings update (Advanced). |
| `access` | `"lan"` | `lan` = anyone on your network with the token; `tailscale` = only Tailscale addresses (100.x) and this PC (Advanced). |
| `minimize_to_tray` | `true` | Windows: minimising the console hides it to the tray icon. |
| `start_hidden` | `false` | Windows: start hidden in the tray. |
| `update_repo` | `""` | GitHub `owner/repo` for updates. Empty = the repo this copy was built from (Advanced). |
| `update_token` | `""` | Only for a private repo: a GitHub token that can read it (Advanced). |
| `show_windows` | `false` | Windows: show the miner, node and stratum in their own windows instead of hidden. |
| `mode` | `"manual"` | `manual` or `auto` (the dashboard switch). |

### `miner`

| Key | Default | Meaning |
|---|---|---|
| `type` | `"srbminer"` | `srbminer`, `meowpowminer`, `custom`, or `none` (ASIC estimates only). The tested setup is `meowpowminer`. |
| `path` | `C:/Miners/SRBMiner-Multi/SRBMiner-MULTI.exe` (Windows) | Full path to the miner program. |
| `pool` | `"stratum+tcp://127.0.0.1:3333"` | Pool address, or your solo stratum, or for meowpowminer solo `http://user:pass@127.0.0.1:8819`. |
| `wallet` | `""` | Your MEWC address. |
| `worker` | `"rig1"` | Worker name (added as `wallet.worker`). |
| `password` | `"x"` | Pool password. |
| `fallback_pool` | `""` | Backup pool: the miner fails over to it, and it's used while your solo node/stratum is down. |
| `target` | `"auto"` | `auto` (this PC = solo), `pool`, or `solo`. |
| `extra_args` | `""` | Extra arguments added to the miner's command (Advanced). |
| `custom_command` | `""` | Whole command for `type: custom`, with `{wallet}` `{worker}` `{pool}` `{api_port}` (Advanced). |
| `api` | `"auto"` | Stats API to read: `auto`, `srbminer`, `ethminer` (meowpowminer), `none` (Advanced). |
| `api_port` | `21550` | Port for the miner's local stats API (Advanced). |
| `watchdog_minutes` | `3` | Alert if the hashrate stays at 0 this long (0 = off). Alert only, no automatic restart (Advanced). |
| `warmup_seconds` | `120` | Ignore the hashrate this long after a start (DAG building) before judging it. |
| `auto_restart` | `true` | Restart the miner if it crashes. Gives up and alerts you if it keeps crashing (more than 5 times in a short while). |

### `auto` (auto mode)

| Key | Default | Meaning |
|---|---|---|
| `schedule` | `"always"` | `always`, `cheap` (follows your electricity plan's cheap hours), `night` (11 pm–7 am). |
| `require_profit` | `false` | Only mine while profitable at the current electricity price. |
| `min_net_per_day` | `0` | With `require_profit`: minimum net per day, in your currency. |
| `idle_minutes` | `10` | Mine only after this many minutes without keyboard/mouse use (0 = off). |
| `pause_on_fullscreen` | `true` | Pause while something is full screen (games, videos). |
| `block_processes` | `[]` | Pause while any of these programs runs, e.g. `["FAHClient.exe"]`. |
| `nightscreen` | `"off"` | `off`, or `dark` = mine only while NightScreen has the screens off (see [§11](#nightscreen)). |
| `nightscreen_file` | `""` | NightScreen's state file; empty = `%LOCALAPPDATA%\NightScreen\screen_state.txt` (Advanced). |
| `mqtt_conditions` | `[]` | Only mine when MQTT topics have these values, e.g. `[{"topic": "home/bed/occupied", "value": "ON"}]` (needs `mqtt`, Advanced). |
| `min_switch_seconds` | `120` | Minimum time between auto starts and stops (Advanced). |

### `gpu`

| Key | Default | Meaning |
|---|---|---|
| `vendor` | `"auto"` | `auto` (NVIDIA if there is one, otherwise AMD), `nvidia`, or `amd` (untested). One brand per rig. |
| `mixed_brands` | `false` | Use NVIDIA and AMD together (Advanced, untested). |
| `devices` | `""` | GPUs to mine on: empty = all, or numbers like `"0,1"`. NVIDIA cards are numbered first, then AMD. |
| `nvidia_smi` | `"nvidia-smi"` | Path to nvidia-smi if it isn't on PATH (Advanced). |
| `reset_on_stop` | `true` | Reset power limit and clock locks when mining stops. |
| `vram_reserve_mb` | `850` (Windows) / `100` | GPU memory the system keeps back, for the "is there enough memory for the DAG" check (Advanced). |
| `profiles` | one `Stock` profile | Overclock profiles; each has `name`, `power_limit`, `core_offset`, `mem_offset`, `core_clock`, `mem_clock`, `fan`, `command`, `stop_command`. Empty = leave alone. See [§6](#6-gpu-overclock-profiles). |
| `active_profile` | `""` | Profile used by GPUs without their own choice. |
| `assign` | `{}` | Profile per GPU, e.g. `{"0": "Core lock 1800"}` (set from the dashboard). |
| `index` | `0` | Old single-GPU setting, kept for older configs. |

### `solo` (solo node and stratum)

Only used when the miner points at a stratum on this PC.

| Key | Default | Meaning |
|---|---|---|
| `node_path` | `C:/Meowcoin/daemon/meowcoind.exe` (Windows) | Path to `meowcoind`. |
| `node_args` | `-server=1 -rpcuser={rpcuser} … -miningaddress={wallet}` | Node arguments; `{rpcuser}` `{rpcpass}` `{rpcport}` `{wallet}` are filled in from `node`. |
| `datadir` | `""` | Node data folder (empty = the node's default). |
| `wait_for_sync` | `true` | Don't start mining until the node is fully synced. |
| `stratum_command` | Meowcoin-Stratum-Proxy command | Command that starts your solo stratum; `{stratum_port}` `{rpcport}` `{rpcuser}` `{rpcpass}` `{wallet}` are filled in. |
| `stratum_port` | `3333` | Port the stratum listens on (your miner's pool address uses it). |
| `keep_running` | `true` | Keep the node and stratum running when mining stops (faster restarts). |
| `health_checks` | `true` | Alerts for node problems: no peers, falling behind, no new blocks, low disk, node quit. |
| `health_no_peers_minutes` | `5` | Alert after this long without peers. |
| `health_behind_blocks` | `5` | Alert when this many blocks behind the network. |
| `health_stale_tip_minutes` | `20` | Alert when no new block arrives for this long (Advanced). |
| `health_disk_min_gb` | `5` | Alert when the blockchain drive has less free space than this (Advanced). |

### `node` (Meowcoin node RPC, for earnings and solo)

| Key | Default | Meaning |
|---|---|---|
| `url` | `"http://127.0.0.1:8819"` | Node RPC address. Used for difficulty, block reward, blocks found and solo mining. Empty = don't use a node. |
| `user` | `"meowphone"` | RPC user. |
| `password` | `""` | RPC password; generated on first run if empty. |
| `wallet` | `true` | Count blocks found from the node's wallet. |

### `cooling` (watercooling sensors, optional)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Read watercooling sensors (and use them for safety). |
| `source` | `"auto"` | `auto`, `hwinfo` (Windows, HWiNFO's sensor reporting), `aquasuite_xml` (aquasuite data export), `quadro_usb` (Aquacomputer QUADRO over its USB cable), `hwmon` (Linux driver), `none`. |
| `aquasuite_xml_path` | `"C:/aquasuite/export.xml"` | aquasuite export file. Stops counting as fresh if not updated for 20 s. |
| `hwinfo_filter` | `""` | HWiNFO: only sensors whose name contains this (e.g. `QUADRO`). |
| `hwmon_root` | `"/sys/class/hwmon"` | Linux hwmon folder. |
| `labels` | `{}` | Your names for sensors (set in *Cooling sensors* in Settings). |
| `hidden` | `[]` | Sensors you hid. |
| `coolant_sensor` / `flow_sensor` / `pump_sensors` | empty | Which sensors are coolant temperature, flow and pumps, for safety limits. |

### `safety`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Stop mining when a limit is crossed (in Manual mode too). Leave on. |
| `gpu_temp_max` | `83` | Max GPU temperature (°C). |
| `coolant_temp_max` | `45` | Max coolant temperature (°C), with cooling on. |
| `flow_min_lph` | `0` | Min flow (L/h); 0 = off. |
| `pump_rpm_min` | `0` | Min pump speed (RPM); 0 = off. |
| `stale_sensor_seconds` | `60` | Stop if the sensors stop updating for this long; 0 = off. |
| `resume_margin` | `3` | How far back under a limit before mining may resume (°C; ×10 for L/h, ×100 for RPM). |

### `economics` (prices, electricity, earnings)

| Key | Default | Meaning |
|---|---|---|
| `currency` | `"CAD"` | `CAD`, `USD`, `EUR` or `GBP`. Everything is shown in it, and rates you type are in it. |
| `plan` | `"flat"` | `flat` (your own rate), or Ontario plans: `tou` (Time-of-Use), `ulo` (Ultra-Low Overnight), `tier1`, `tier2`. |
| `flat_rate` | `0.118` | Flat electricity price per kWh, all-in, in your currency. |
| `extra_per_kwh` | `0` | Ontario plans: delivery and other charges per kWh, in your currency. |
| `hst` | `true` | Ontario plans: add 13 % HST. |
| `oer` | `true` | Ontario plans: subtract the 15.7 % Ontario Electricity Rebate. |
| `system_overhead_w` | `0` | Extra PC power while mining (CPU, pumps, fans) added to the GPU's watts for costs. |
| `manual_price_cad` | `0` | Fixed MEWC price in CAD; 0 = live price. |
| `block_reward` | `1500` | MEWC per block, used when the node doesn't say (Advanced). |
| `block_time_seconds` | `120` | MeowPow target block time for estimates. |
| `network_source` | `"auto"` | Where network hashrate comes from: `auto` (your node, then WhatToMine), `whattomine`, or `node`. |
| `manual_network_mhs` | `0` | Fixed network hashrate (MH/s) instead; 0 = off. |
| `scrypt_block_time_seconds` | `120` | ASIC estimates: MEWC's scrypt block time. |
| `zpool_fee_pct` | `0.5` | ASIC estimates: zpool fee %. |
| `price_source` | `"coingecko"` | Kept for older configs; prices now come from several sources automatically. |

### `asics` (earnings estimates only)

A list; each ASIC is `{"name": "…", "algo": "scrypt" or "sha256", "payout": "merged" or "zpool", "hashrate": number, "watts": number}`. Hashrate is in GH/s for scrypt and TH/s for SHA-256. Scrypt counts LTC + DOGE + MEWC merged mining; SHA-256 counts MEWC paid by zpool. Nothing is controlled or polled; it's only for estimates. Default: none.

### `pool_stats` (optional)

| Key | Default | Meaning |
|---|---|---|
| `url` | `""` | Your pool's stats API URL for your wallet (Advanced). |
| `balance_path` / `paid_path` / `hashrate_path` | `""` | Where the numbers are in its JSON, e.g. `data.balance`. |
| `unit` | `"MEWC"` | Unit the pool reports in. |

### Alerts

| Key | Default | Meaning |
|---|---|---|
| `ntfy.url` | `""` | ntfy topic URL, e.g. `https://ntfy.sh/your-topic` (pick a long random topic name) or your own server. |
| `ntfy.token` | `""` | ntfy access token, if your topic is protected. |
| `ntfy.events` | block, safety, crash, auto, stuck, node, summary | Which alerts go to ntfy. All kinds: `safety`, `block`, `stuck`, `crash`, `node`, `dag` (not enough GPU memory), `fallback`, `auto`, `summary`. |
| `matrix.homeserver` | `""` | Matrix homeserver URL. |
| `matrix.room_id` | `""` | Room ID (`!abc…:server`). |
| `matrix.access_token` | `""` | Access token of a bot account in that room. |
| `matrix.events` | block, safety, crash, stuck, node, summary | Which alerts go to Matrix. |
| `kuma.push_url` | `""` | Uptime Kuma *Push* monitor URL; pinged every minute with the hashrate, so Kuma warns you if the PC or agent goes down (Advanced). |
| `summary.enabled` | `true` | Daily summary: hours mined, MEWC, blocks, power cost, problems. Sent only to the alert channels you set up. |
| `summary.time` | `"08:00"` | When to send it (24 h, this PC's time). |

Every alert is also written to the agent's console and to `logs/alerts.log` (next to the agent).

### `mqtt` (Home Assistant, optional)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Publish sensors and a mining switch to Home Assistant through MQTT discovery. Needs `paho-mqtt` (built into the exe). |
| `host` / `port` | `""` / `1883` | Your MQTT broker. |
| `user` / `password` | `""` | Broker login. |
| `base_topic` | `"meow_phone"` | Topic prefix. |
| `discovery_prefix` | `"homeassistant"` | Home Assistant's discovery prefix. |

### `lookup` (GPU tuning tab)

| Key | Default | Meaning |
|---|---|---|
| `hashrate_no_key` | `""` | Free hashrate.no API key (log in at hashrate.no → Account → API key). Free plan: 100 calls a month; one lookup uses 2. |
| `whattomine_token` | `""` | WhatToMine API token; used when hashrate.no doesn't list MEWC for a card. |
| `cache_hours` | `12` | Reuse lookups this long, to save API calls (Advanced). |

### `oc_share` (sharing overclock results, Advanced, off by default)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Show the **Submit** button under GPU tuning → Your results. Nothing is ever sent automatically. |
| `url` | `""` | Collector server address (yours, see [§11](#overclock-results-and-the-collector-server)). Its averaged results also show in the GPU tuning tab. |
| `token` | `""` | The collector's submit token. |
| `min_minutes` | `10` | A result needs this much mining time before it can be submitted. |

---

## 10. Command-line options and flags

### The agent (`meow-phone-agent.exe` or `python3 meowphone_agent.py`)

| Option | Meaning |
|---|---|
| *(none)* | Use `config.json` next to the agent (created with defaults on first run). |
| `--config PATH` | Use another config file. Backups, earnings and results are kept next to it (logs stay next to the agent). |
| `--port N` | Listen on this port instead of `port` from the config. |
| `--demo` | Simulate a rig (no miner, GPU or sensors needed) to try the app. Uses `config.demo.json` unless `--config` is given. |
| `--print-token` | Print the access token and exit. |

Examples:
```
meow-phone-agent.exe --demo
meow-phone-agent.exe --config D:\Rigs\rig2.json --port 8788
python3 meowphone_agent.py --print-token
```

### `install-autostart.ps1` (Windows, run as Administrator)

No options. Put it next to `meow-phone-agent.exe` and run it once. It adds a scheduled task "Meow Phone agent" that starts the agent at log on with admin rights, and a firewall rule for port 8787 on *Private* networks. To remove them: Task Scheduler → delete *Meow Phone agent*, and Windows Defender Firewall → Inbound rules → delete *Meow Phone agent*.

### NightScreen (optional, see [§11](#nightscreen))

| Command | Option | Meaning |
|---|---|---|
| `install-nightscreen.ps1` | *(none)* | Install or update, and start it. If ControlMyMonitor isn't found it **asks** whether to download it (default no). |
| | `-Download` | Download ControlMyMonitor without asking. |
| | `-NoDownload` | Never download anything. |
| | `-Uninstall` | Remove the scheduled task (files are left alone). |
| | `-TaskName NAME` | Use another task name (default `NightScreen`). |
| `install-nightscreen-no-download.ps1` | `-Uninstall`, `-TaskName NAME` | Same installer, but without any download code. |
| `NightScreen.ps1` | `-Test` | Test without sensors: skips the waits and stops by itself after 2 minutes. |
| | `-DryRun` | With `-Test`: never actually turns the screens off, only prints what it would do. |

Run them with `powershell -ExecutionPolicy Bypass -File <script> [options]`.

### Collector server (`meowphone_collector.py`, optional)

| Option | Default | Meaning |
|---|---|---|
| `--host` | `0.0.0.0` | Address to listen on. |
| `--port` | `8788` | Port. |
| `--data-dir` | `./data` next to the script | Where results are stored. |
| `--submit-token` | env `MEOWPHONE_SUBMIT_TOKEN` | Token needed to submit. **Strongly recommended.** |
| `--read-token` | env `MEOWPHONE_READ_TOKEN` | Token needed to read; empty = anyone who can reach it can read. |
| `--max-per-hour` | `30` | Submissions allowed per hour from one address. |

### Flags the agent passes to the miner

Shown in [§5](#5-setting-up-the-miner) and [§6](#6-gpu-overclock-profiles); add your own with *Extra arguments* (`miner.extra_args`, Advanced).

---

## 11. Optional extras

All of these are off until you set them up.

### Watercooling
Set *Watercooling → Read watercooling sensors* and pick the source:
- **HWiNFO:** Windows, with *Settings → HWiNFO Gadget → Report value in Gadget* on for the sensors you want.
- **aquasuite XML export.**
- **Aquacomputer QUADRO over USB:** needs its USB cable plugged in.
- **Linux hwmon.**

Name the sensors in *Cooling sensors*, pick which are coolant, flow and pumps, then set limits under *Safety*. If the sensors stop updating for `stale_sensor_seconds`, mining stops.

### NightScreen
Optional Windows script (in the release's `nightscreen.zip`). It switches your monitor off when you leave the desk: by chair or bed sensors (ESPHome boards) if you have them, otherwise after 10 minutes of no keyboard or mouse use. It uses NirSoft **ControlMyMonitor** (free) to switch the monitor off over its cable, so nothing on the PC can wake it.
- Unzip it, run the installer once (no admin needed), and put your sensor addresses in `nightscreen.settings.ps1` if you have any.
- Esc brings the screens back.
- Then in the app: *Auto mode → NightScreen → Mine only while NightScreen has the screens off*.
- **The agent doesn't need NightScreen.** If NightScreen isn't running, auto mode falls back to the normal idle and full-screen checks.
- ControlMyMonitor is NirSoft freeware and isn't included. `nightscreen.zip`'s installer can download it from nirsoft.net if you say yes; `nightscreen-no-download.zip` never downloads anything.

### Alerts and the daily summary
- **ntfy:** set a topic URL and tick which alerts.
- **Matrix:** homeserver, room ID and a bot's access token.
- **Phone notifications:** in the app, polled about every 15 minutes.
- **Uptime Kuma:** a push URL (Advanced).
- **Daily summary:** at 08:00 by default. *Send a test alert* and *Send the daily summary now* check your setup.

### Home Assistant
Turn on *Home Assistant via MQTT* with your broker's address. Sensors (hashrate, temperatures, power, earnings) and switches for mining and auto mode appear in Home Assistant by themselves.

### GPU tuning tab
The tab at the top of the app shows MEWC hashrate, power and profit for your GPU, or any other GPU you type in.
- **Sources:** hashrate.no (free key), then WhatToMine when hashrate.no doesn't list MEWC for that card (token), then your collector server, then your own rig.
- **Overclocks:** sorted by profit, hashrate or efficiency. **Copy profile line**, **Copy SRBMiner flags** or **Add to this rig**.
- **Your results** lists what the agent measured for each profile on your own rig: hashrate, power, real clocks, temperatures, rejected shares and crashes. It's stored on your PC only, with a search box (e.g. `hr>30 temp<70 miner:meow`).

### Overclock results and the collector server
`meowphone_collector.py` (from the release) is a small server you can run on any always-on machine with Python 3. Nothing needs installing:

```bash
python3 meowphone_collector.py --port 8788 --submit-token SOME-LONG-SECRET
```

- On each rig, set it up under **Settings → Advanced → Share overclock results**: tick *Show the Submit button*, and enter the server address and the token.
- Submitting stays manual: tap **Submit** on a result, twice.
- **Storage:** results are kept per GPU in `data/MEWC/<gpu>.jsonl`, with `data/summary.csv` (averaged tunes) and `data/all.csv` (every submission).
- **The server's web page** searches and sorts everything (e.g. `4070 brand:asus hr>33 power<200 memtemp<90 date>=2026-12-01`).
- **Its API** is `/api/results?gpu=4070s` and `/api/search?q=…`.
- **Access:** keep it on your network or put it behind a reverse proxy with https. It never stores IP addresses.

### Backups
*Settings → Backup & restore* downloads your settings as a file, keeps automatic backups before changes, and restores them. Backups include your token and passwords, so keep them private.

### Updates
*Settings → Updates → Check for updates* looks at this repository's releases, **betas included**, and installs a newer agent (it restarts itself and resumes mining). Nothing is checked automatically. The app is updated by installing the newer APK.

---

## 12. Files the agent creates

Next to `config.json` (and `logs/` next to the agent itself):

| File / folder | What it is |
|---|---|
| `config.json` | Your settings (and `config.json.bak` after an automatic repair). |
| `state.json` | Small runtime state (mode, last summary, resume after update). |
| `earnings.json` | Your earnings log (Earnings card; downloadable as CSV). |
| `oc_results.json` | Your measured overclock results. |
| `lookup_cache.json`, `lookup_raw.json` | GPU tuning lookups (cache, and the last raw answers for troubleshooting). |
| `backups/` | Automatic settings backups. |
| `logs/` (next to the agent) | `alerts.log` and miner/node logs. |

To start completely fresh, stop the agent and delete `config.json` (and the others if you like). A new token is made on the next start.

---

## 13. Building it yourself / your own fork

Everything is built by GitHub Actions; no tools are needed on your PC.

1. Fork this repository, or create a new one and push these folders (or upload the project zip; the workflow unpacks the newest one).
2. Keep the workflow at `.github/workflows/main.yml`. Every push to `main` builds:
   - `MeowPhone.apk`
   - `meow-phone-agent.exe` (PyInstaller)
   - `meow-phone-agent-linux.zip`
   - the NightScreen zips

   It publishes them as a **pre-release** named *Meow Phone beta N* (tag `beta-N`).
3. The agent built there checks **your** repository for updates (the build writes the repo name into it).

### Signing the phone app

Android only installs an update over an app signed with the **same key**. The key must never be in the repository. Add it as **GitHub Secrets** instead (*Settings → Secrets and variables → Actions → New repository secret*):

| Secret | Value |
|---|---|
| `ANDROID_KEYSTORE_B64` | Your keystore file, base64-encoded |
| `ANDROID_KEYSTORE_PASSWORD` | Keystore password |
| `ANDROID_KEY_ALIAS` | Key alias |
| `ANDROID_KEY_PASSWORD` | Key password (if different from the keystore's) |

Make a keystore once with Java's `keytool`:
```
keytool -genkeypair -v -keystore meowphone.keystore -alias meowphone -keyalg RSA -keysize 4096 -validity 10000
```
Then base64 it on Windows PowerShell:
```powershell
[Convert]::ToBase64String([IO.File]::ReadAllBytes("meowphone.keystore")) | Set-Clipboard
```
On Linux: `base64 -w0 meowphone.keystore`.

Keep the keystore and passwords somewhere safe, but **not** in the repo. Without these secrets the build still works, but the APK is signed with a throwaway key, so phones have to uninstall the old app before installing each new build.

---

## 14. Troubleshooting

| Problem | Try |
|---|---|
| Miner file disappears / "path doesn't exist" / instant crash | Antivirus: see [§2](#2-before-you-start-antivirus-exclusion-required). Then re-download the miner into the excluded folder. |
| Phone can't connect | Same network? Firewall allowed on *Private*? Right address and port (from the agent's window)? Token typed exactly (the app turns off autocorrect)? Access set to Tailscale-only? |
| Overclock doesn't apply / "permission" warnings | Run the agent as Administrator (or use `install-autostart.ps1`). Offsets need SRBMiner or MSI Afterburner (see [§6](#6-gpu-overclock-profiles)). |
| "Not enough GPU memory" / DAG alert | Close GPU-heavy programs (browsers with hardware acceleration, overlays, wallpaper apps), or use a card with more VRAM. The DAG grows every few days. |
| Hashrate 0 / stuck alert | Check the miner's own window (*Show the miner in its own window*) or `logs/`. Check the pool address and wallet. |
| Safety stop | The dashboard says which limit. Mining resumes when it's back under the limit by `resume_margin`. |
| Config error on start | The agent shows the line. Fix it, or delete `config.json` to start fresh. |
| App update won't install | Signed with a different key: uninstall the old app first (see [§13](#13-building-it-yourself--your-own-fork)). |
| GPU tuning tab shows nothing | Add a hashrate.no key or WhatToMine token. Check `lookup_raw.json` for what came back. |

---

## 15. Known limitations

- **Beta:** tested on one setup only (Windows 11, RTX 4070 Super, meowpowminer, core clock lock).
- nvidia-smi can't set clock offsets or the fan; those need SRBMiner or MSI Afterburner.
- Locking the memory clock with nvidia-smi only works on some (newer) NVIDIA cards.
- AMD support is untested. On Windows, AMD readings need HWiNFO running.
- With NVIDIA and AMD in one PC (Advanced), the miner's GPU numbering may differ from the dashboard's.
- Phone notifications arrive up to ~15 minutes late (an Android limit); use ntfy or Matrix for instant alerts.
- hashrate.no doesn't document its API's fields; lookups may need adjusting if they change.
- Ontario electricity plans use the rates from Nov 1, 2026; use a flat rate elsewhere.

---

## License

Meow Phone is released under the **MIT License**. Copyright (c) 2026 Patrick Leitch. See [`LICENSE`](LICENSE).

It's provided "as is", without warranty of any kind: mining runs your hardware hard, and you use it at your own risk.

Third-party parts (the libraries bundled in the exe and the app, and programs it can download or work with, such as NirSoft ControlMyMonitor) keep their own licenses. See [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md).
