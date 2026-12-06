# Third-party notices

Meow Phone's own code is under the MIT License (see `LICENSE`). The parts below belong to other people and are
covered by their own licenses, not by Meow Phone's MIT License.

## Bundled in the release builds

`meow-phone-agent.exe` is built with PyInstaller and contains these Python packages:

| Component | License | Project |
|---|---|---|
| Python | PSF License | python.org |
| PyInstaller (bootloader) | GPL-2.0 with the PyInstaller bootloader exception (allows bundling any program) | pyinstaller.org |
| pystray | LGPL-3.0 | github.com/moses-palmer/pystray |
| Pillow | MIT-CMU (HPND) | python-pillow.org |
| qrcode | BSD | github.com/lincolnloop/python-qrcode |
| paho-mqtt | EPL-2.0 / EDL-1.0 | eclipse.dev/paho |
| hidapi (cython-hidapi) | BSD / GPL-3.0 / HIDAPI license (your choice; used here under BSD) | github.com/trezor/cython-hidapi |
| tzdata | Apache-2.0 | github.com/python/tzdata |

pystray is LGPL-3.0: you may replace it with your own build of it. The agent's full source code is in this repository,
so you can rebuild the exe with a modified pystray (see README, "Building it yourself").

`MeowPhone.apk` contains:

| Component | License | Project |
|---|---|---|
| AndroidX WorkManager and other AndroidX libraries | Apache-2.0 | developer.android.com/jetpack/androidx |
| Google Play services code scanner (ML Kit) | Google APIs / Android Software Development Kit terms | developers.google.com/ml-kit |

The Gradle wrapper (`android/gradle/wrapper`) is Apache-2.0 (gradle.org).

## Not included: downloaded or installed by you

| Component | Notes |
|---|---|
| **ControlMyMonitor** (NirSoft, freeware) | Not included. The NightScreen installer (`install-nightscreen.ps1`) can download it from nirsoft.net, only if you agree; `install-nightscreen-no-download.ps1` never downloads it. It's covered by NirSoft's own license (nirsoft.net), not by Meow Phone's MIT License. |
| Your miner (meowpowminer, SRBMiner-MULTI, or another) | Not included. Download it from its official page; it's covered by its own license (SRBMiner includes a developer fee). |
| Meowcoin Core (`meowcoind`) and a stratum proxy | Not included; optional, for solo mining. Covered by their own licenses. |
| HWiNFO, aquasuite, MSI Afterburner, Home Assistant, ntfy, Matrix, Uptime Kuma | Not included; optional programs or services Meow Phone can work with. |

Online data sources the agent reads public information from (nonkyc.io, CoinGecko, Coinbase, Kraken, the Bank of
Canada, WhatToMine, zpool, hashrate.no, GitHub) are used under their own terms; API keys you add are yours.

Meow Phone is not affiliated with or endorsed by any of the above, or by the Meowcoin project.
