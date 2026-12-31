"""Fresh-install script & systemd service provisioner and system status inspector for AMD BC-250."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
from typing import Dict, List, Optional

from .configs import (
    format_cu_masks_conf,
    format_fan_curve_json,
    format_governor_toml,
    format_smu_oc_config,
    save_hud_config,
)
from .constants import (
    COLDBOOT_8CORE_SCRIPT,
    COLDBOOT_8CORE_SERVICE,
    COLDBOOT_8CORE_UNLOCK_PY,
    CU_MANAGER_BIN,
    CU_MANAGER_CONF,
    CU_MANAGER_SERVICE,
    DEFAULT_CU_MASKS,
    DEFAULT_FAN_CURVE,
    DEFAULT_GOVERNOR,
    DEFAULT_HUD_CONFIG,
    DEFAULT_SMU_OC,
    FAN_CURVE_CONF,
    FAN_CURVE_SCRIPT,
    FAN_CURVE_SERVICE,
    GOVERNOR_CONF,
    GOVERNOR_SERVICE_NAME,
    SMU_OC_CONF,
    SMU_OC_SERVICE,
    USER_HUD_CONF,
    USER_HUD_SCRIPT,
    USER_HUD_SERVICE,
)

_EXTENDED_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def find_bundled_script(filename: str) -> Optional[Path]:
    """Locate bundled script across source checkout, /usr/local/lib, /usr/lib, or package data."""
    candidates = [
        project_root() / "scripts" / filename,
        Path(__file__).resolve().parent / "scripts" / filename,
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


def which_extended(binary: str) -> Optional[str]:
    search = os.environ.get("PATH", "") + ":" + _EXTENDED_PATH
    return shutil.which(binary, path=search)


def systemctl_bin() -> Optional[str]:
    return which_extended("systemctl")


def atomic_write_file(path: Path, content: str, mode: int = 0o644, backup: bool = False) -> None:
    """Secure, symlink-safe atomic file writer with fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.exists() and not path.is_symlink() and str(path.parent) != "/etc/systemd/system":
        bak = path.with_suffix(path.suffix + ".bak")
        try:
            shutil.copy2(path, bak)
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_copy_file(src: Path, dst: Path, mode: int = 0o755) -> None:
    atomic_write_file(dst, src.read_text(), mode=mode, backup=False)


def validate_root_executable(path_str: str) -> str:
    """Verify ExecStart binary is an absolute, root-owned, non-group/world-writable file under /usr."""
    if not path_str or any(c in path_str for c in "\n\r\t "):
        raise ValueError(f"Unsafe ExecStart path: {path_str!r}")
    p = Path(path_str)
    if not p.is_absolute():
        raise ValueError(f"ExecStart must be absolute: {path_str!r}")
    resolved = p.resolve()
    allowed_prefixes = ("/usr/local/bin/", "/usr/local/lib/", "/usr/bin/", "/usr/lib/", "/usr/share/")
    if not str(resolved).startswith(allowed_prefixes):
        raise ValueError(
            f"Refusing to put non-system path {resolved} into a root systemd service. "
            "Install BC-250 Control Center system-wide via ./install.sh first."
        )
    st = os.stat(resolved)
    if st.st_uid != 0 or (st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
        raise ValueError(f"Refusing unsafe ExecStart {resolved}: must be root-owned and not group/world writable")
    return str(p)


def _service_state(name: str, user: bool = False) -> Dict[str, str]:
    sc = systemctl_bin()
    if not sc:
        return {"active": "no-systemd", "enabled": "no-systemd"}
    base = [sc, "--user"] if user else [sc]
    active = "unknown"
    enabled = "unknown"
    try:
        r = subprocess.run(base + ["is-active", name], capture_output=True, text=True, timeout=3)
        active = r.stdout.strip() or r.stderr.strip() or "inactive"
    except Exception:
        active = "unavailable"
    try:
        r = subprocess.run(base + ["is-enabled", name], capture_output=True, text=True, timeout=3)
        enabled = r.stdout.strip() or r.stderr.strip() or "disabled"
    except Exception:
        enabled = "unavailable"
    return {"active": active, "enabled": enabled}


@dataclass
class ComponentStatus:
    key: str
    title: str
    installed: bool
    active: str
    enabled: str
    details: str
    service_name: str
    is_user_service: bool = False


def inspect_all_components() -> List[ComponentStatus]:
    out: List[ComponentStatus] = []

    st = _service_state("bc250-8core-unlock.service")
    has_8c = COLDBOOT_8CORE_SCRIPT.exists() and COLDBOOT_8CORE_SERVICE.exists()
    out.append(
        ComponentStatus(
            key="8core",
            title="Cold-Boot 8-Core CPU Unlock",
            installed=has_8c,
            active=st["active"],
            enabled=st["enabled"],
            details=f"Script: {COLDBOOT_8CORE_SCRIPT} | Threads now: {os.cpu_count()}",
            service_name="bc250-8core-unlock.service",
        )
    )

    st = _service_state("bc250-smu-oc.service")
    has_oc = SMU_OC_CONF.exists() and SMU_OC_SERVICE.exists()
    out.append(
        ComponentStatus(
            key="smu_oc",
            title="CPU SMU Overclock & Undervolt",
            installed=has_oc,
            active=st["active"],
            enabled=st["enabled"],
            details=f"Config: {SMU_OC_CONF}",
            service_name="bc250-smu-oc.service",
        )
    )

    st = _service_state(GOVERNOR_SERVICE_NAME)
    gov_bin = which_extended("cyan-skillfish-governor-smu")
    has_gov = bool(gov_bin) and GOVERNOR_CONF.exists()
    out.append(
        ComponentStatus(
            key="governor",
            title="GPU Governor (cyan-skillfish-governor-smu)",
            installed=has_gov,
            active=st["active"],
            enabled=st["enabled"],
            details=f"Binary: {gov_bin or 'NOT INSTALLED'} | Config: {GOVERNOR_CONF}",
            service_name=GOVERNOR_SERVICE_NAME,
        )
    )

    st = _service_state("bc250-cu-live-manager.service")
    umr_bin = which_extended("umr")
    has_cu = CU_MANAGER_BIN.exists() and CU_MANAGER_SERVICE.exists() and bool(umr_bin)
    out.append(
        ComponentStatus(
            key="cu_unlock",
            title="GPU 40-CU / WGP Live Manager",
            installed=has_cu,
            active=st["active"],
            enabled=st["enabled"],
            details=f"umr: {umr_bin or 'NOT INSTALLED'} | Config: {CU_MANAGER_CONF}",
            service_name="bc250-cu-live-manager.service",
        )
    )

    st = _service_state("bc250-fan-curve.service")
    has_fan = FAN_CURVE_SCRIPT.exists() and FAN_CURVE_SERVICE.exists()
    out.append(
        ComponentStatus(
            key="fan_curve",
            title="Dynamic PWM Fan Curve Service",
            installed=has_fan,
            active=st["active"],
            enabled=st["enabled"],
            details=f"Script: {FAN_CURVE_SCRIPT} | Config: {FAN_CURVE_CONF}",
            service_name="bc250-fan-curve.service",
        )
    )

    st = _service_state("bc250-hud.service", user=True)
    has_hud = USER_HUD_SCRIPT.exists()
    out.append(
        ComponentStatus(
            key="hud",
            title="Always-On Wayland Performance HUD",
            installed=has_hud,
            active=st["active"],
            enabled=st["enabled"],
            details=f"Script: {USER_HUD_SCRIPT} | Config: {USER_HUD_CONF}",
            service_name="bc250-hud.service",
            is_user_service=True,
        )
    )

    return out


# ---------------- Generated Exact Scripts & Unit Files ----------------

UNLOCK_CORES_PY_CONTENT = '''#!/usr/bin/env python3
"""Unlock AMD BC-250 factory-disabled CPU cores (6c/12t -> 8c/16t) via SMU Q3 0x98."""
import fcntl
import glob
import os
import struct
import sys
import time

MASK_REG = 0x5A870
MSG_WRITE_FF = 0x98
Q3_CMD, Q3_RSP, Q3_ARG = 0x03B10A20, 0x03B10A80, 0x03B10A88
DONE = {0x01, 0xFF, 0xFE, 0xFD, 0xFC}

if os.geteuid() != 0:
    sys.exit("needs root")

# Verify BC-250 hardware before touching PCI config space
host_ven = open("/sys/bus/pci/devices/0000:00:00.0/vendor").read().strip().lower()
if host_ven != "0x1022":
    sys.exit(f"refusing SMU access: host bridge vendor is {host_ven}, expected 0x1022")
found_gpu = False
for vp in glob.glob("/sys/bus/pci/devices/*/vendor"):
    d = os.path.dirname(vp)
    try:
        if open(vp).read().strip().lower() == "0x1002" and open(os.path.join(d, "device")).read().strip().lower() == "0x13fe":
            found_gpu = True
            break
    except OSError:
        continue
if not found_gpu:
    sys.exit("refusing SMU access: AMD BC-250 (1002:13fe) not detected")

fd = os.open("/sys/bus/pci/devices/0000:00:00.0/config", os.O_RDWR)


def smu_rd(reg):
    os.pwrite(fd, struct.pack("<I", reg), 0xB8)
    return struct.unpack("<I", os.pread(fd, 4, 0xBC))[0]


def smu_wr(reg, val):
    os.pwrite(fd, struct.pack("<I", reg), 0xB8)
    os.pwrite(fd, struct.pack("<I", val), 0xBC)


def send(msg, arg, budget=5.0):
    end = time.monotonic() + budget
    ready = False
    zero_since = None
    while time.monotonic() < end:
        st = smu_rd(Q3_RSP)
        if st in DONE:
            ready = True
            break
        if st == 0:
            now = time.monotonic()
            if zero_since is None:
                zero_since = now
            elif now - zero_since >= 0.08:
                ready = True
                break
        else:
            zero_since = None
        time.sleep(0.002)
    if not ready:
        raise RuntimeError("SMU mailbox busy before command - aborting")
    smu_wr(Q3_RSP, 0)
    smu_wr(Q3_ARG, arg)
    smu_wr(Q3_ARG + 4, 0)
    smu_wr(Q3_CMD, msg)
    end = time.monotonic() + budget
    while time.monotonic() < end:
        st = smu_rd(Q3_RSP)
        if st in DONE:
            return st
        time.sleep(0.002)
    raise RuntimeError("mailbox timeout - abort, do not retry")


try:
    fcntl.flock(fd, fcntl.LOCK_EX)
    before = smu_rd(MASK_REG)
    print(f"core presence mask: 0x{before:08X}")
    if before & 0xFF == 0xFF:
        print("already 0xFF - reboot to pick up all 8 cores")
        raise SystemExit(0)
    if before & 0xFF != 0x77 and "-f" not in sys.argv:
        sys.exit("non-0x77 presence mask detected; pass -f to proceed at your own risk")
    st = send(MSG_WRITE_FF, MASK_REG)
    if st != 0x01:
        sys.exit(f"Q3 0x98 returned 0x{st:02X} - is the governor stopped?")
    time.sleep(0.2)
    after = smu_rd(MASK_REG)
    print(f"after write       : 0x{after:08X}")
    if after & 0xFF != 0xFF:
        sys.exit("mask did not take")
    print("OK. reboot to bring up all 8 cores (16 threads).")
finally:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    os.close(fd)
'''


def render_coldboot_8core_script(force: bool = False) -> str:
    flag = " -f" if force else ""
    return f'''#!/usr/bin/env bash
set -euo pipefail

STAMP="/var/lib/bc250-8core-attempt"
THREADS="$(nproc)"

if [ "$THREADS" -ge 16 ]; then
    rm -f "$STAMP"
    echo "bc250-8core: already running with $THREADS threads."
    exit 0
fi

NOW="$(date +%s)"
if [ -f "$STAMP" ]; then
    LAST="$(cat "$STAMP" 2>/dev/null || echo 0)"
    if [[ "$LAST" =~ ^[0-9]+$ ]] && [ "$NOW" -ge "$LAST" ] && [ $((NOW - LAST)) -lt 180 ]; then
        echo "bc250-8core: previous unlock attempt was $((NOW - LAST))s ago (<180s); skipping reboot to avoid boot loop."
        exit 0
    fi
fi

mkdir -p /var/lib
echo "$NOW" > "$STAMP"
sync "$STAMP" 2>/dev/null || sync

/usr/bin/systemctl stop cyan-skillfish-governor-smu.service 2>/dev/null || true
if /usr/bin/python3 {COLDBOOT_8CORE_UNLOCK_PY}{flag}; then
    echo "bc250-8core: mask written (0xFF), triggering warm reboot..."
    exec /usr/bin/systemctl reboot --no-block
else
    echo "bc250-8core: unlock script failed; continuing boot without reboot." >&2
    exit 1
fi
'''


COLDBOOT_8CORE_SERVICE_CONTENT = f"""[Unit]
Description=BC-250 Cold-Boot 8-Core CPU Unlock
DefaultDependencies=no
After=local-fs.target
Before=cyan-skillfish-governor-smu.service bc250-smu-oc.service sddm.service

[Service]
Type=oneshot
ExecStart={COLDBOOT_8CORE_SCRIPT}

[Install]
WantedBy=multi-user.target
"""


def render_smu_oc_service(helper_bin: str) -> str:
    safe_bin = validate_root_executable(helper_bin)
    return f"""[Unit]
Description=AMD BC-250 CPU Overclock
After=bc250-8core-unlock.service
Before=cyan-skillfish-governor-smu.service

[Service]
Type=oneshot
ExecStart={safe_bin} apply-cpu-from-conf
Restart=no

[Install]
WantedBy=multi-user.target
"""


CU_SERVICE_CONTENT = f"""[Unit]
Description=BC-250 CU saved enumeration and dispatch
After=systemd-udev-settle.service
Wants=systemd-udev-settle.service

[Service]
Type=oneshot
EnvironmentFile=-{CU_MANAGER_CONF}
ExecStartPre=/usr/bin/bash -c 'for _ in {{1..30}}; do compgen -G "/dev/dri/renderD*" >/dev/null && exit 0; sleep 1; done; exit 1'
ExecStart={CU_MANAGER_BIN} --yes apply-service
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
"""


FAN_CURVE_DAEMON_CONTENT = '''#!/usr/bin/env python3
"""BC-250 Dynamic PWM Fan Curve Daemon (reads /etc/bc250-fan-curve.json with 100% failsafe)."""
import glob
import json
import os
import signal
import sys
import time

CONFIG_PATH = "/etc/bc250-fan-curve.json"
DEFAULT_CURVE = [
    (45.0, 90),
    (55.0, 140),
    (62.0, 191),
    (70.0, 255),
]
MIN_SAFE_PWM = 51       # 20% minimum duty (never turn fan completely off)
EMERGENCY_TEMP_C = 88.0 # Force 100% PWM regardless of custom curve
DEFAULT_POLL = 1.5
DEFAULT_HYST = 2.0


def load_config():
    try:
        with open(CONFIG_PATH, "r") as f:
            data = json.load(f)
        pts = sorted(
            [(float(p["temp"]), max(MIN_SAFE_PWM, min(255, int(p["pwm"])))) for p in data.get("curve", [])],
            key=lambda x: x[0],
        )
        if len(pts) < 2:
            pts = DEFAULT_CURVE
        poll = max(0.5, min(5.0, float(data.get("poll_seconds", DEFAULT_POLL))))
        hyst = max(0.5, min(10.0, float(data.get("hysteresis_c", DEFAULT_HYST))))
        return pts, poll, hyst
    except Exception:
        return DEFAULT_CURVE, DEFAULT_POLL, DEFAULT_HYST


def read_int(path):
    try:
        with open(path, "r") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def read_text(path):
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except OSError:
        return None


def write_int(path, val):
    with open(path, "w") as f:
        f.write(str(val))


def find_hwmons():
    found = {}
    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        name = read_text(os.path.join(d, "name"))
        if name in ("k10temp", "amdgpu") and name not in found:
            found[name] = d
        elif name in ("nct6686", "nct6687") and "nct" not in found:
            found["nct"] = d
    return found


def interp_pwm(curve, temp_c):
    if temp_c >= EMERGENCY_TEMP_C:
        return 255
    if temp_c <= curve[0][0]:
        return max(MIN_SAFE_PWM, curve[0][1])
    if temp_c >= curve[-1][0]:
        return max(MIN_SAFE_PWM, curve[-1][1])
    for (t0, p0), (t1, p1) in zip(curve, curve[1:]):
        if t0 <= temp_c <= t1:
            frac = (temp_c - t0) / max(1e-6, t1 - t0)
            return max(MIN_SAFE_PWM, min(255, int(round(p0 + frac * (p1 - p0)))))
    return 255


def main():
    hw = find_hwmons()
    nct = hw.get("nct")
    if not nct:
        print("bc250-fan-curve: nct6686/nct6687 hwmon not found", file=sys.stderr)
        sys.exit(1)

    channels = {"2"}
    for p in glob.glob(os.path.join(nct, "fan*_input")):
        rpm = read_int(p)
        if rpm and rpm > 0:
            idx = os.path.basename(p).replace("fan", "").replace("_input", "")
            if os.path.exists(os.path.join(nct, f"pwm{idx}")):
                channels.add(idx)

    channels = sorted(channels, key=int)
    print(f"bc250-fan-curve: controlling pwm channels {channels} on {nct}", flush=True)

    def set_all_pwm(val):
        val = max(MIN_SAFE_PWM, min(255, int(val)))
        for ch in channels:
            try:
                en_path = os.path.join(nct, f"pwm{ch}_enable")
                if os.path.exists(en_path):
                    write_int(en_path, 1)
                write_int(os.path.join(nct, f"pwm{ch}"), val)
            except OSError as e:
                print(f"bc250-fan-curve: write pwm{ch} failed: {e}", file=sys.stderr)

    def handle_exit(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, handle_exit)
    signal.signal(signal.SIGINT, handle_exit)
    signal.signal(signal.SIGHUP, handle_exit)

    effective_temp = None
    last_pwm = None
    last_mtime = None
    curve, poll_s, hyst_c = load_config()
    loop_count = 0

    try:
        while True:
            # Re-discover missing thermal sensors (e.g. amdgpu appearing late during boot)
            if ("amdgpu" not in hw or "k10temp" not in hw) and loop_count % 5 == 0:
                refreshed = find_hwmons()
                for k in ("k10temp", "amdgpu"):
                    if k in refreshed and k not in hw:
                        hw[k] = refreshed[k]
                        print(f"bc250-fan-curve: discovered late hwmon {k} at {hw[k]}", flush=True)
            loop_count += 1

            try:
                mt = os.path.getmtime(CONFIG_PATH) if os.path.exists(CONFIG_PATH) else None
                if mt != last_mtime:
                    curve, poll_s, hyst_c = load_config()
                    last_mtime = mt
            except OSError:
                pass

            temps = []
            if "k10temp" in hw:
                t = read_int(os.path.join(hw["k10temp"], "temp1_input"))
                if t is not None:
                    temps.append(t / 1000.0)
            if "amdgpu" in hw:
                t = read_int(os.path.join(hw["amdgpu"], "temp1_input"))
                if t is not None:
                    temps.append(t / 1000.0)

            if not temps:
                target_pwm = 255
            else:
                raw_temp = max(temps)
                if raw_temp >= EMERGENCY_TEMP_C:
                    effective_temp = raw_temp
                    target_pwm = 255
                else:
                    if effective_temp is None or raw_temp >= effective_temp:
                        effective_temp = raw_temp
                    elif raw_temp <= effective_temp - hyst_c:
                        effective_temp = raw_temp
                    target_pwm = interp_pwm(curve, effective_temp)

            if target_pwm != last_pwm:
                set_all_pwm(target_pwm)
                last_pwm = target_pwm

            time.sleep(poll_s)
    finally:
        print("bc250-fan-curve: exiting, restoring 100% failsafe PWM (255)", flush=True)
        set_all_pwm(255)


if __name__ == "__main__":
    main()
'''


FAN_CURVE_SERVICE_CONTENT = f"""[Unit]
Description=BC-250 Dynamic PWM Fan Curve Service
After=systemd-modules-load.service
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStart=/usr/bin/python3 {FAN_CURVE_SCRIPT}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
"""


HUD_USER_SERVICE_CONTENT = """[Unit]
Description=BC-250 Always-Visible Desktop HUD
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 %h/.local/bin/bc250-hud.py
Restart=on-failure
RestartSec=2

[Install]
WantedBy=graphical-session.target
"""


def provision_nct6687_driver() -> List[str]:
    """Configure nct6687 (blacklisting read-only nct6683) on fresh BC-250 installs when module exists."""
    log: List[str] = []
    modinfo = which_extended("modinfo")
    if not modinfo:
        return log
    chk = subprocess.run([modinfo, "nct6687"], capture_output=True, text=True, check=False)
    if chk.returncode != 0:
        log.append("NOTE: nct6687 kernel module not found — install nct6687d-dkms (or a CachyOS/Bazzite kernel) for PWM fan control.")
        return log

    atomic_write_file(Path("/etc/modprobe.d/nct6683-blacklist.conf"), "blacklist nct6683\n", 0o644)
    atomic_write_file(Path("/etc/modprobe.d/nct6687.conf"), "options nct6687 force=true\n", 0o644)
    atomic_write_file(Path("/etc/modules-load.d/nct6687.conf"), "nct6687\n", 0o644)
    log.append("Configured nct6687 kernel module (/etc/modprobe.d/nct6687.conf + nct6683 blacklist)")

    modprobe = which_extended("modprobe")
    rmmod = which_extended("rmmod")
    if modprobe and not Path("/sys/module/nct6687").exists():
        if rmmod and Path("/sys/module/nct6683").exists():
            subprocess.run([rmmod, "nct6683"], capture_output=True, check=False)
        res = subprocess.run([modprobe, "nct6687", "force=true"], capture_output=True, text=True, check=False)
        if res.returncode == 0:
            log.append("Loaded nct6687 kernel module (force=true)")
    return log


def install_fan_daemon_script() -> str:
    bundled_fan = find_bundled_script("bc250-fan-curve.py")
    if bundled_fan:
        atomic_copy_file(bundled_fan, FAN_CURVE_SCRIPT, 0o755)
        return f"Installed {FAN_CURVE_SCRIPT} from bundled script"
    atomic_write_file(FAN_CURVE_SCRIPT, FAN_CURVE_DAEMON_CONTENT, 0o755)
    return f"Installed {FAN_CURVE_SCRIPT}"


def provision_system_components(
    enable_8core: bool = True,
    force_8core: bool = False,
    enable_smu_oc: bool = True,
    enable_cu: bool = True,
    enable_fan: bool = True,
    enable_governor: bool = True,
    helper_bin: str = "/usr/local/bin/bc250-cc-helper",
) -> List[str]:
    """Install/update all BC-250 scripts, configs (if missing), and systemd services. Must run as root."""
    if os.geteuid() != 0:
        raise PermissionError("Root privileges required for system provisioning")

    log: List[str] = []
    sc = systemctl_bin()

    # 1. Cold-boot 8-core CPU unlock
    atomic_write_file(COLDBOOT_8CORE_UNLOCK_PY, UNLOCK_CORES_PY_CONTENT, 0o755)
    atomic_write_file(COLDBOOT_8CORE_SCRIPT, render_coldboot_8core_script(force=force_8core), 0o755)
    atomic_write_file(COLDBOOT_8CORE_SERVICE, COLDBOOT_8CORE_SERVICE_CONTENT, 0o644)
    log.append(f"Installed {COLDBOOT_8CORE_SCRIPT} and {COLDBOOT_8CORE_SERVICE} (force={force_8core})")

    # 2. CPU SMU OC
    if not SMU_OC_CONF.exists():
        atomic_write_file(SMU_OC_CONF, format_smu_oc_config(DEFAULT_SMU_OC), 0o644)
        log.append(f"Created default {SMU_OC_CONF}")
    atomic_write_file(SMU_OC_SERVICE, render_smu_oc_service(helper_bin), 0o644)
    log.append(f"Installed {SMU_OC_SERVICE}")

    # 3. GPU 40-CU Live Manager
    bundled_cu = find_bundled_script("bc250-cu-live-manager.sh")
    umr_bin = which_extended("umr")
    if bundled_cu:
        atomic_copy_file(bundled_cu, CU_MANAGER_BIN, 0o755)
        log.append(f"Installed {CU_MANAGER_BIN}")
    else:
        log.append("WARN: bundled bc250-cu-live-manager.sh not found; skipped installing CU binary.")
    if not CU_MANAGER_CONF.exists():
        atomic_write_file(CU_MANAGER_CONF, format_cu_masks_conf(DEFAULT_CU_MASKS), 0o644)
        log.append(f"Created default {CU_MANAGER_CONF}")
    if CU_MANAGER_BIN.exists():
        atomic_write_file(CU_MANAGER_SERVICE, CU_SERVICE_CONTENT, 0o644)
        log.append(f"Installed {CU_MANAGER_SERVICE}")

    # 4. Dynamic PWM Fan Curve + nct6687 kernel module config
    log.extend(provision_nct6687_driver())
    log.append(install_fan_daemon_script())
    if not FAN_CURVE_CONF.exists():
        atomic_write_file(FAN_CURVE_CONF, format_fan_curve_json(DEFAULT_FAN_CURVE), 0o644)
        log.append(f"Created default {FAN_CURVE_CONF}")
    atomic_write_file(FAN_CURVE_SERVICE, FAN_CURVE_SERVICE_CONTENT, 0o644)
    log.append(f"Installed {FAN_CURVE_SERVICE}")

    # 5. GPU Governor config
    if not GOVERNOR_CONF.exists():
        atomic_write_file(GOVERNOR_CONF, format_governor_toml(DEFAULT_GOVERNOR), 0o644)
        log.append(f"Created default {GOVERNOR_CONF}")

    if not sc:
        log.append("NOTE: systemd (systemctl) not detected; scripts and configs were installed, enable them via your init system.")
        return log

    subprocess.run([sc, "daemon-reload"], check=False)

    toggles = [
        ("bc250-8core-unlock.service", enable_8core, False),
        ("bc250-smu-oc.service", enable_smu_oc, False),
        ("bc250-fan-curve.service", enable_fan, True),
    ]
    if CU_MANAGER_BIN.exists() and umr_bin:
        toggles.append(("bc250-cu-live-manager.service", enable_cu, False))
    elif enable_cu:
        log.append("NOTE: umr binary not found — install umr before enabling bc250-cu-live-manager.service.")

    if which_extended("cyan-skillfish-governor-smu"):
        toggles.append((GOVERNOR_SERVICE_NAME, enable_governor, True))
    else:
        log.append("NOTE: cyan-skillfish-governor-smu binary not found — install it to enable GPU governor.")

    for svc, en, start_now in toggles:
        action = "enable" if en else "disable"
        subprocess.run([sc, action, svc], check=False)
        log.append(f"systemctl {action} {svc}")
        if en and start_now:
            subprocess.run([sc, "restart", svc], check=False)
            log.append(f"systemctl restart {svc}")

    return log


def provision_user_hud(enable: bool = True, hud_config: Optional[Dict[str, object]] = None) -> List[str]:
    """Install/update the user-level always-on Wayland HUD and its default JSON config (no root needed)."""
    log: List[str] = []
    src = find_bundled_script("bc250-hud.py")
    if src:
        atomic_copy_file(src, USER_HUD_SCRIPT, 0o755)
        log.append(f"Installed {USER_HUD_SCRIPT}")
    else:
        log.append("WARN: bundled bc250-hud.py not found.")
        return log

    if hud_config is not None:
        save_hud_config(hud_config, USER_HUD_CONF)
        log.append(f"Saved {USER_HUD_CONF}")
    elif not USER_HUD_CONF.exists():
        save_hud_config(DEFAULT_HUD_CONFIG, USER_HUD_CONF)
        log.append(f"Created default {USER_HUD_CONF}")

    atomic_write_file(USER_HUD_SERVICE, HUD_USER_SERVICE_CONTENT, 0o644)
    log.append(f"Installed {USER_HUD_SERVICE}")

    sc = systemctl_bin()
    if not sc:
        log.append("NOTE: systemd --user not available; start HUD manually via ~/.local/bin/bc250-hud.py")
        return log

    subprocess.run([sc, "--user", "daemon-reload"], check=False)
    if enable:
        subprocess.run([sc, "--user", "enable", "--now", "bc250-hud.service"], check=False)
        subprocess.run([sc, "--user", "restart", "bc250-hud.service"], check=False)
        log.append("Enabled and started bc250-hud.service")
    else:
        subprocess.run([sc, "--user", "disable", "--now", "bc250-hud.service"], check=False)
        log.append("Disabled bc250-hud.service")
    return log
