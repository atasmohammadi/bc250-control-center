# BC-250 Control Center

An all-in-one native **GTK 4 / Libadwaita** tuning, unlocking, provisioning, benchmarking, stress-testing, and real-time telemetry suite for the **AMD BC-250 (Cyan Skillfish)** APU on Linux.

> ### No Custom or Modded BIOS Required!
> **BC-250 Control Center works completely on stock P3.00 and P5.00 BIOS — no BIOS flashing, BIOS mods, or SPI programmers needed.**
>
> Everything is performed safely at runtime / OS boot via Linux software interfaces:
> - **8-Core / 16-Thread CPU Unlock** (`6c/12t → 8c/16t`) uses the SMU Queue 3 mailbox (`0x98`) to write the core presence mask (`0x77 → 0xFF`) and triggers a single warm reboot on cold power-on.
> - **40-CU GPU Unlock** (`24 CU → 40 CU`) writes RDNA 2 WGP dispatch registers live via `umr` (`bc250-cu-live-manager`).
> - **CPU Overclocking & Undervolting** adjusts max boost clock, F-VID undervolt curve scaling, and TJmax live via the SMU Queue 3 mailbox (`bc250-smu-oc`).
> - **GPU Clock & Voltage Curve Scaling** manages `/etc/cyan-skillfish-governor-smu/config.toml` (`500–2000+ MHz`) with `fix-freq = true` for accurate un-halved GPU frequency reporting.
> - **Dynamic PWM Fan Control** drives the onboard `nct6686`/`nct6687` fan controller with a draggable curve, hysteresis, `88°C` emergency override, and `100%` exit failsafe.
> - Even changing dedicated VRAM carveout (`UMA_SIZE=512`) works on stock BIOS via `bc250memcfg` (CMOS write, no BIOS mod).

---

## Screenshots

### Dashboard & Live Telemetry
![BC-250 Control Center Dashboard](docs/screenshots/dashboard.png)

| GPU V/F Curve & Governor | CPU OC, Undervolt & 8-Core Unlock |
|---|---|
| ![GPU V/F Curve Editor](docs/screenshots/gpu-vf-curve.png) | ![CPU OC and Per-Core Clocks](docs/screenshots/cpu-oc.png) |

| GPU 40-CU / WGP Matrix | Cooling & Dynamic Fan Curve |
|---|---|
| ![GPU 40-CU Matrix](docs/screenshots/cu-matrix.png) | ![Cooling and Fan Curve](docs/screenshots/cooling-fan.png) |

| Benchmarks & Stress Test Lab | Fresh-Install Provisioner & Services |
|---|---|
| ![Benchmark and Stress Lab](docs/screenshots/bench-stress.png) | ![Install and Services](docs/screenshots/install-services.png) |

---

## Features

- **Dashboard & Live Telemetry Graphs**
  - Live hero cards for **CPU** (%, peak/avg effective GHz, per-core clocks, clock-stretching %, temp, VID), **GPU** (%, true un-halved GHz, temp, VDDGFX, active CUs, plus auto-detected VRAM temp), **Power & Cooling** (socket W, VRM MOS & SoC temps, fan RPM & PWM %), and **Display & Memory** (live **presented FPS** via zero-injection DRM KMS vblank flip tracking).
  - Accurate **16 GB Unified GDDR6 Memory** breakdown (`VRAM`, `System RAM`, and `Total MEM + %`) — eliminates Linux GTT double-counting so `VRAM + RAM = Total` accurately out of ~15.3 GiB usable GDDR6.
  - Real-time rolling multi-channel Cairo charts (`1m / 2m / 5m` windows) and one-click tuning profiles (**Silent & Cool**, **Balanced**, **Performance**, **Stock Safe**, plus custom saved profiles).
- **CPU SMU Overclocking, Undervolting & Cold-Boot 8-Core Unlock**
  - Sliders for Max Boost (`3500–4500 MHz`), F-VID Curve Scale (`-50` to `0`), and TJmax (`60–100°C`), with a live per-core effective-vs-target clock bar chart to detect clock stretching.
  - Built-in **1325 mV VID safety guard** and PCI hardware verification (`0x1022` + `1002:13fe`) + `flock`-synchronized SMU transport that safely pauses/restores the GPU governor during SMU writes.
  - Cold-boot 8-core unlock service (`bc250-8core-unlock.service`) with a **180-second boot-loop guard** and one-click **Unlock Now & Warm Reboot**.
- **GPU Governor & Interactive Draggable V/F Curve Editor**
  - Drag safe-points directly on the live **Frequency (MHz) vs Voltage (mV)** graph, double-click to add, right-click to delete, shift all points by `±15 mV`, view live GPU operating crosshair & voltage safety zones, and toggle `fix-freq = true`.
- **GPU 40-CU / WGP Interactive Matrix**
  - Visual **4 × 5 WGP matrix** (`SE0.SH0`–`SE1.SH1`, 20 WGPs = 40 CUs). If one unlocked WGP causes artifacts on your specific silicon, disable just that single WGP (`-2 CUs`) and keep the remaining **38 CUs** active.
- **Cooling & Interactive Fan Curve Editor (`bc250-fan-curve.py`)**
  - Bundles and installs the dynamic PWM fan curve daemon ([scripts/bc250-fan-curve.py](scripts/bc250-fan-curve.py) → `/usr/local/sbin/bc250-fan-curve.py` + `bc250-fan-curve.service`) and automatically configures the `nct6687` kernel module on fresh installs (blacklisting read-only `nct6683` and enabling `options nct6687 force=true`).
  - Drag **Temp (°C) vs Fan Duty (%)** points directly on the graph with live `max(CPU, GPU)` crosshair, Quiet/Balanced/Aggressive presets, hysteresis, poll interval, configurable **Emergency 100% Override Temp**, PWM channel selector, boot service toggle, and temporary manual speed override.
- **Benchmarks & Stress Test Lab**
  - Built-in **CPU Multi-Core**, **CPU Single-Core**, **GPU 3D Shader (GBM/EGL/GLES2)**, **Unified Memory (RAM + GTT)**, and **Combined CPU+GPU Torture** workloads.
  - Automated **Thermal & Voltage Safety Watchdog** — aborts immediately if CPU/GPU/SoC hits your temperature limit, CPU VID exceeds `1325 mV`, GPU VDDGFX exceeds `1129 mV`, or any worker crashes.
- **Tuning History Leaderboard & 1 Hz CSV Logger**
  - Every benchmark/stress run is saved to SQLite with your full CPU/GPU/CU config snapshot, peak temps, clock stretch %, and **Efficiency (`Score / Watt`)** — sort by best score, best efficiency, or coolest temps, and export **CSV** or **Markdown** reports.
  - Continuous 1 Hz telemetry CSV recorder for gameplay & thermal analysis.
- **Fresh-Install Provisioner & Always-On Wayland Overlay HUD**
  - On a brand-new Linux install, provisions all exact boot scripts & systemd services plus the lightweight click-through Wayland HUD ([scripts/bc250-hud.py](scripts/bc250-hud.py) → `~/.local/bin/bc250-hud.py`, configured by `~/.config/bc250-hud.json`) showing **FPS**, **CPU/GPU % & GHz & °C**, accurate unified **VRAM / RAM / MEM %**, **VRM MOS °C**, optional **SoC °C**, **Fan PWM %** (and optional RPM), **Socket Watts**, and **auto-detected VRAM temp** (lights up automatically if `bc250-memory-dkms` or an `amdgpu` `mem` sensor is loaded).
  - Dedicated **Overlay HUD** tab in the app with a **live preview**, corner anchor (`Top Right`, `Top Left`, `Bottom Right`, `Bottom Left`), margins, font size, background opacity, corner radius, refresh interval, text color presets/hex picker, per-metric toggles, quick presets (**Default**, **Gaming Minimal**, **All Metrics**), and one-click service install/start/restart/stop.

---

## Supported Linux Distros

Works across **Python 3.9–3.14+**, **GTK 4**, and **Libadwaita 1.0–1.6+** (includes automatic compatibility fallbacks for older Debian 12 / Ubuntu 22.04 LTS libraries):

- **Arch Linux / CachyOS / EndeavourOS / Manjaro** (`pacman` + AUR `PKGBUILD`)
- **Fedora / Nobara** (`dnf` / `dnf5` + `.rpm` spec)
- **Bazzite / Fedora Silverblue / Kinoite (Immutable `rpm-ostree`)**
- **SteamOS** (auto-falls back to `--user` when `/usr/local` is read-only)
- **Ubuntu 22.04–25.04 / Debian 12–13 / Linux Mint / Pop!_OS** (`apt-get` + `.deb` builder)
- **openSUSE Tumbleweed / Leap** (`zypper` + `.rpm` spec)
- **Void Linux & Alpine Linux** (`xbps-install` / `apk` — live GUI, tuning, benchmarks & logging work out of the box; automated boot-service provisioning requires `systemd`)

---

## Installation

### 1. Standard Install (Recommended)

```bash
git clone https://github.com/atasmohammadi/bc250-control-center.git
cd bc250-control-center
./install.sh
```

### 2. Fresh BC-250 Install (App + All Boot Scripts & Services)

Installs the app, Polkit policy, and provisions all BC-250 unlock/OC/CU/fan/governor services in one command:

```bash
./install.sh --provision
```

To also install `gtk-layer-shell` for the optional always-on top-right Wayland HUD:

```bash
./install.sh --hud-deps --provision
```

### Installer Flags

| Flag | Description |
|---|---|
| `./install.sh` | System-wide install into `/usr/local` with desktop menu icon & Polkit policy (`auth_admin_keep`) |
| `./install.sh --provision` | Also installs & enables all BC-250 boot scripts and systemd services (preserves existing `/etc` configs) |
| `./install.sh --hud-deps` | Installs `gtk-layer-shell` for the always-on Wayland performance HUD |
| `./install.sh --user` | User-only install into `~/.local` (no root needed to install GUI; ideal for SteamOS / testing) |
| `./install.sh --skip-deps` | Skips distro package manager dependency installation |

### Native Distro Packaging

- **Arch Linux / AUR:** [packaging/PKGBUILD](packaging/PKGBUILD)
- **Debian / Ubuntu `.deb`:** `./packaging/build-deb.sh` (outputs to `dist/`)
- **Fedora / openSUSE `.rpm`:** `./packaging/build-rpm.sh` (outputs to `dist/`)

### Uninstall

```bash
./uninstall.sh
```
*(Preserves your `/etc/bc250-*` configs and `~/.local/share/bc250-control-center` tuning logs.)*

---

## Complete How-To Guide (Fresh Install → Fully Tuned BC-250)

### Step 1: Recommended Unified 16 GB GDDR6 Kernel Boot Parameters

For the best unified memory behavior on Linux (using stock BIOS with `UMA_SIZE=512` via `bc250memcfg`, or stock 512 MiB carveout), add these parameters to your kernel command line (e.g. `GRUB_CMDLINE_LINUX_DEFAULT` in `/etc/default/grub`, then regenerate GRUB / systemd-boot):

```text
amd_iommu=off amdgpu.gttsize=14750 ttm.pages_limit=3959290 ttm.page_pool_size=3959290
```

This allows the GPU to dynamically use up to **14.4 GiB GTT** out of your 16 GB unified GDDR6 pool while keeping system RAM free when not gaming. The **Install & Services** tab automatically verifies whether these parameters are active.

### Step 2: Optional External Tools (GPU Governor & 40-CU Unlock)

BC-250 Control Center bundles the self-contained SMU overclocker, 8-core cold-boot unlocker, dynamic fan daemon, `bc250-cu-live-manager`, and Wayland HUD. Two optional external packages enhance GPU control:

1. **GPU Governor (`cyan-skillfish-governor-smu`)**: Enables dynamic `500–2000+ MHz` GPU scaling and accurate `fix-freq = true` clock reporting. Install from your distro/AUR or build from [filippor/cyan-skillfish-governor (smu branch)](https://github.com/filippor/cyan-skillfish-governor/tree/smu).
2. **`umr` (AMD User Mode Register Debugger)**: Required for live 40-CU / WGP unlocking (`pacman -S umr`, `dnf install umr`, or `apt install umr`).

### Step 3: Provision Boot Scripts & Services

Launch **BC-250 Control Center** from your app menu (or run `bc250-control-center`), open **Install & Services**, and click **Provision / Install Selected Scripts & Services**.

This installs and enables:
- `bc250-8core-unlock.service` → `/usr/local/sbin/bc250-coldboot-8core.sh` + `/usr/local/sbin/bc250-unlock-cores.py`
- `bc250-smu-oc.service` → `/etc/bc250-smu-oc.conf`
- `bc250-cu-live-manager.service` → `/usr/local/bin/bc250-cu-live-manager` + `/etc/bc250-cu-live-manager.conf`
- `bc250-fan-curve.service` → `/usr/local/sbin/bc250-fan-curve.py` + `/etc/bc250-fan-curve.json`
- `/etc/cyan-skillfish-governor-smu/config.toml` (with `fix-freq = true` enabled by default!)
- `bc250-hud.service` (user service) → `~/.local/bin/bc250-hud.py` + `~/.config/bc250-hud.json` (customizable live from the **Overlay HUD** tab)

### Step 4: How the Cold-Boot 8-Core Unlock Works

The BC-250's SMU core presence mask (`0x5A870`) is **volatile** — it survives warm reboots, but resets to `0x77` (6 cores / 12 threads) after full AC power loss:
- On a cold boot, `bc250-8core-unlock.service` detects `nproc < 16`, writes `0xFF` to the SMU, syncs a timestamp stamp to `/var/lib/bc250-8core-attempt`, and triggers one automatic warm reboot.
- On the warm reboot, AGESA enumerates all **8 cores / 16 threads** (`nproc == 16`) and boots normally.
- **Boot-loop protection:** If the unlock somehow fails to bring up 16 threads, the 180-second stamp guard skips rebooting so your system never gets stuck in a reboot loop.
- **Force flag (`-f`):** Disabled by default as a safety precaution. Only enable it if your board has a non-`0x77` factory presence mask and you accept the stability risk.

### Step 5: Recommended Tuning Strategy (Shared-Die Gaming Sweet Spot)

Because the BC-250's Zen 2 CPU and RDNA 2 GPU share **one silicon die and one cooler**, most modern games are **GPU-bound** and **thermally limited**:

- **Default Recommended Profile (`Gaming (GPU OC + CPU UV)`):**
  - **CPU:** `3600 MHz`, F-VID `scale = -16`, TJmax `90°C` (~1.09–1.13 V under load, low shared-die CPU heat, safe across BC-250 silicon — note: pushing below `-18` can destabilize idle Vmin on some chips).
  - **GPU:** `500–2050 MHz` sustained sweet spot via SMU, `fix-freq = true`, undervolted safe-points (`500@700mV` → `1500@885mV` → `1850@930mV` → `2000@960mV` → `2050@975mV`), throttle `88°C` / recovery `84°C` (avoids thermal-latch clock drops during long gaming sessions).
  - **CUs:** All `40 CUs` (`0x1f,0x1f,0x1f,0x1f`).
  - **Fan Curve:** `45°C→35%`, `55°C→55%`, `62°C→75%`, `70°C→100%` (with `2°C` hysteresis and automatic `88°C` 100% emergency override).
- **Pushing Higher:**
  1. Go to **CPU OC & 8-Core** or **GPU V/F & Governor** and adjust in small steps (e.g., `-2` CPU scale or `-10 mV` GPU curve, or `+50 MHz` GPU max).
  2. Click **Apply Live Only (Test)** before saving to boot!
  3. Open **Bench & Stress Lab** and run **Combined CPU+GPU Torture** (`60s`–`300s`). Watch **Clock Stretch %** (if it jumps above `5%`, your CPU undervolt is too aggressive) and temps.
  4. Check **Tuning Log & CSV** to sort your runs by **Best Score**, **Best Efficiency (`Score/W`)**, or **Coolest Temps** and export Markdown/CSV tables to compare configs!
- **If You See GPU Artifacts at 40 CUs:**
  - Open **GPU 40-CU Matrix**, disable `WGP4` on `SE1.SH0` / `SE1.SH1` (or test individual WGPs in `WGP3–4`), click **Apply Live Only**, and re-run **GPU 3D Shader Benchmark** to isolate the weak WGP while keeping 36–38 CUs active.

### Step 6: Dynamic PWM Fan Curve (`bc250-fan-curve.py`) & `nct6687` Setup

The BC-250 uses a **Nuvoton `nct6686`/`nct6687`** Super-I/O chip for fan PWM control. The mainline `nct6683` driver is **read-only**, so writable PWM control requires the `nct6687` driver (`nct6687d`, built into CachyOS/Bazzite kernels or installable via `nct6687d-dkms` on stock Arch/Fedora/Ubuntu).

When you run `./install.sh --provision` or click **Install / Repair Fan Script & nct6687** in the **Cooling & Fan Curve** tab, BC-250 Control Center automatically:
1. Configures `/etc/modprobe.d/nct6683-blacklist.conf` (`blacklist nct6683`), `/etc/modprobe.d/nct6687.conf` (`options nct6687 force=true`), and `/etc/modules-load.d/nct6687.conf` (`nct6687`), and loads `nct6687` if present in your kernel.
2. Installs [scripts/bc250-fan-curve.py](scripts/bc250-fan-curve.py) to `/usr/local/sbin/bc250-fan-curve.py`, writes `/etc/bc250-fan-curve.json`, and enables `bc250-fan-curve.service`.
3. Controls fan speed dynamically using `max(CPU temp, GPU temp)` with:
   - **Live hot-reload** whenever you tweak points in the **Cooling & Fan Curve** tab
   - **Minimum 20% PWM floor** (`51/255`) — never stops fans completely
   - **Configurable Emergency 100% Override** (default `88°C`)
   - **100% failsafe PWM** automatically restored if the daemon stops or exits

If your distro's stock kernel doesn't ship `nct6687`, install [`nct6687d`](https://github.com/Fred78290/nct6687d) (e.g. `yay -S nct6687d-dkms-git` on Arch) and then click **Install / Repair Fan Script & nct6687** in the app.

---

## Hardware Safety & Security

> **DISCLAIMER:** Overclocking, undervolting, and unlocking disabled CPU cores or GPU CUs is performed at your own risk.
> - **Never exceed `1325 mV` CPU Core Voltage (VID)** on the BC-250. Always pair CPU boost increases above `3500 MHz` with a negative F-VID scale undervolt.
> - **Built-in Protections:**
>   - GUI & helper block zero-undervolt CPU overclocks above `3500 MHz` and verify post-apply CPU VID.
>   - Stress-test watchdog automatically aborts on CPU/GPU/SoC temp limit, CPU VID `> 1325 mV`, GPU VDDGFX `> 1129 mV`, or worker crash.
>   - Fan daemon enforces a `20%` minimum PWM floor, `88°C` 100% emergency override, and restores `100%` failsafe PWM on exit/crash.
>   - The GUI runs unprivileged as your normal user; only strictly validated actions in `/usr/local/bin/bc250-cc-helper` elevate via Polkit (`pkexec`).

### Troubleshooting & Recovery

- **Reset CPU OC:** Delete `/etc/bc250-smu-oc.conf` or disable `bc250-smu-oc.service` and reboot.
- **Reset 40-CU Unlock:** Delete `/etc/bc250-cu-live-manager.conf` or select **Stock 24 CUs** in the GUI.
- **Reset Cold-Boot 8-Core Unlock:** `sudo systemctl disable bc250-8core-unlock.service` and fully power-cycle (unplug AC for 10 seconds).
- **GPU Clock Reads Half (`0.85–1.00 GHz` instead of `1.70–2.00 GHz`):** Ensure **Fix Sysfs GPU Frequency (`fix-freq`)** is enabled in the **GPU V/F & Governor** tab (under Advanced Parameters) and restart `cyan-skillfish-governor-smu.service`.

---

## License

MIT License — see [LICENSE](LICENSE).
