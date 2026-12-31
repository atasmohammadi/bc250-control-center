"""Privileged backend CLI (bc250-cc-helper) and pkexec client wrapper."""

from __future__ import annotations

import argparse
import glob
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

from .configs import (
    format_cu_masks_conf,
    format_fan_curve_json,
    format_governor_toml,
    format_smu_oc_config,
    load_smu_oc_config,
    validate_cu_masks,
)
from .constants import (
    COLDBOOT_8CORE_SCRIPT,
    COLDBOOT_8CORE_SERVICE,
    COLDBOOT_8CORE_UNLOCK_PY,
    CU_MANAGER_BIN,
    CU_MANAGER_CONF,
    FAN_CURVE_CONF,
    FAN_CURVE_SCRIPT,
    FAN_CURVE_SERVICE,
    FAN_PWM_MIN_PCT,
    GOVERNOR_CONF,
    GOVERNOR_SERVICE_NAME,
    SMU_OC_CONF,
    SMU_OC_SERVICE,
)
from .provisioner import (
    COLDBOOT_8CORE_SERVICE_CONTENT,
    FAN_CURVE_DAEMON_CONTENT,
    FAN_CURVE_SERVICE_CONTENT,
    UNLOCK_CORES_PY_CONTENT,
    atomic_write_file,
    install_fan_daemon_script,
    provision_nct6687_driver,
    provision_system_components,
    render_coldboot_8core_script,
    render_smu_oc_service,
    systemctl_bin,
    validate_root_executable,
    which_extended,
)
from .smu import Bc250Smu

_MAX_STDIN_BYTES = 1024 * 1024  # 1 MiB cap on JSON payloads
_SAFE_ROOT_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


def _find_helper_command() -> List[str]:
    """Prefer system-installed Polkit-authorized helper paths before user/checkout copies."""
    for cand in (
        Path("/usr/bin/bc250-cc-helper"),
        Path("/usr/local/bin/bc250-cc-helper"),
    ):
        if cand.exists():
            return [str(cand)]
    installed = shutil.which("bc250-cc-helper")
    if installed:
        return [installed]
    for cand in (
        Path.home() / ".local" / "bin" / "bc250-cc-helper",
        Path(__file__).resolve().parent.parent / "bin" / "bc250-cc-helper",
    ):
        if cand.exists():
            return [str(cand)]
    return [sys.executable, "-m", "bc250_cc.helper"]


def _resolve_system_helper_bin() -> str:
    for cand in ("/usr/bin/bc250-cc-helper", "/usr/local/bin/bc250-cc-helper"):
        if os.path.exists(cand):
            return validate_root_executable(cand)
    return validate_root_executable(sys.argv[0])


def run_privileged(action: str, payload: Optional[Dict[str, Any]] = None, timeout: int = 60) -> Tuple[bool, str]:
    """Invoke privileged helper via pkexec (or directly if already root)."""
    cmd = _find_helper_command() + [action]
    if os.geteuid() != 0:
        pkexec = shutil.which("pkexec")
        if pkexec:
            cmd = [pkexec] + cmd
        else:
            cmd = ["sudo"] + cmd
    stdin_data = json.dumps(payload or {}, allow_nan=False)
    try:
        proc = subprocess.run(cmd, input=stdin_data, capture_output=True, text=True, timeout=timeout)
        out = (proc.stdout + "\n" + proc.stderr).strip()
        return proc.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, "Privileged operation timed out."
    except Exception as exc:
        return False, str(exc)


def _require_int(data: Dict[str, Any], key: str) -> int:
    val = data.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"Field '{key}' must be an integer (got {val!r})")
    return int(round(val))


def _is_service_active(svc: str) -> bool:
    sc = systemctl_bin()
    if not sc:
        return False
    res = subprocess.run([sc, "is-active", "--quiet", svc], check=False)
    return res.returncode == 0


def _systemctl_run(*args: str) -> Optional[subprocess.CompletedProcess]:
    sc = systemctl_bin()
    if not sc:
        return None
    return subprocess.run([sc, *args], capture_output=True, text=True, check=False)


# ---------------- Privileged Action Handlers (run as root) ----------------

def _cleanup_governor_bind_mounts() -> None:
    """Unmount stale cyan-skillfish-governor-smu /dev/shm bind mounts before restart."""
    umount = which_extended("umount")
    if umount:
        try:
            mounts = Path("/proc/mounts").read_text().splitlines()
        except OSError:
            mounts = []
        targets = [
            parts[1]
            for line in mounts
            for parts in [line.split()]
            if len(parts) >= 2 and (parts[1].endswith("/gpu_metrics") or parts[1].endswith("/freq1_input"))
        ]
        for t in targets:
            subprocess.run([umount, "-l", t], capture_output=True, check=False)
    for shm in ("/dev/shm/patched_gpu_metrics", "/dev/shm/patched_freq_metrics"):
        try:
            os.unlink(shm)
        except OSError:
            pass


def _restart_governor_cleanly() -> Optional[subprocess.CompletedProcess]:
    sc = systemctl_bin()
    if not sc:
        return None
    subprocess.run([sc, "stop", GOVERNOR_SERVICE_NAME], capture_output=True, text=True, check=False)
    _cleanup_governor_bind_mounts()
    return subprocess.run([sc, "start", GOVERNOR_SERVICE_NAME], capture_output=True, text=True, check=False)


def _apply_cpu_oc_safely(freq: int, scale: int, max_temp: int) -> Optional[int]:
    """Pause GPU governor if running so SMU Q3/SMN access cannot race, then always restore it."""
    gov_was_active = _is_service_active(GOVERNOR_SERVICE_NAME)
    if gov_was_active:
        _systemctl_run("stop", GOVERNOR_SERVICE_NAME)
        _cleanup_governor_bind_mounts()
    try:
        with Bc250Smu(use_flock=True) as smu:
            return smu.apply_cpu_oc(freq, scale, max_temp)
    finally:
        if gov_was_active:
            _systemctl_run("start", GOVERNOR_SERVICE_NAME)


def _handle_apply_cpu(data: Dict[str, Any]) -> str:
    freq = _require_int(data, "frequency")
    scale = _require_int(data, "scale")
    max_temp = _require_int(data, "max_temperature")
    persist = bool(data.get("persist", True))

    vid_mv = _apply_cpu_oc_safely(freq, scale, max_temp)
    vid_note = f" (VID {vid_mv} mV)" if vid_mv is not None and 200 <= vid_mv <= 2000 else ""
    msgs = [f"Applied live CPU OC via SMU: {freq} MHz, F-VID scale {scale}, max temp {max_temp}°C{vid_note}"]

    if persist:
        atomic_write_file(SMU_OC_CONF, format_smu_oc_config({"frequency": freq, "scale": scale, "max_temperature": max_temp}), 0o644, backup=True)
        if not SMU_OC_SERVICE.exists() and systemctl_bin():
            try:
                helper = _resolve_system_helper_bin()
                atomic_write_file(SMU_OC_SERVICE, render_smu_oc_service(helper), 0o644)
                _systemctl_run("daemon-reload")
                _systemctl_run("enable", "bc250-smu-oc.service")
            except ValueError as exc:
                msgs.append(f"NOTE: Saved config, skipped systemd unit ({exc})")
        msgs.append(f"Saved persistent config to {SMU_OC_CONF}")
    return "\n".join(msgs)


def _handle_apply_cpu_from_conf(_data: Dict[str, Any]) -> str:
    cfg = load_smu_oc_config(SMU_OC_CONF)
    vid_mv = _apply_cpu_oc_safely(cfg["frequency"], cfg["scale"], cfg["max_temperature"])
    vid_note = f" (VID {vid_mv} mV)" if vid_mv is not None and 200 <= vid_mv <= 2000 else ""
    return f"Applied {cfg['frequency']} MHz @ scale {cfg['scale']}, max temp {cfg['max_temperature']}°C{vid_note}"


def _handle_unlock_8core(data: Dict[str, Any]) -> str:
    force = bool(data.get("force", False))
    reboot_now = bool(data.get("reboot", False))
    gov_was_active = _is_service_active(GOVERNOR_SERVICE_NAME)
    if gov_was_active:
        _systemctl_run("stop", GOVERNOR_SERVICE_NAME)
    reboot_triggered = False
    try:
        with Bc250Smu(use_flock=True) as smu:
            before, after, needed = smu.unlock_8_cores(force=force)
        msg = f"Core presence mask: 0x{before:08X} -> 0x{after:08X}."
        if needed and reboot_now:
            _systemctl_run("reboot", "--no-block")
            reboot_triggered = True
            msg += " Triggering warm reboot now..."
        elif needed:
            msg += " Warm reboot to bring up all 8 cores (16 threads)."
        else:
            msg += " Already unlocked (0xFF)."
        return msg
    finally:
        if gov_was_active and not reboot_triggered:
            _systemctl_run("start", GOVERNOR_SERVICE_NAME)


def _handle_configure_8core_service(data: Dict[str, Any]) -> str:
    enabled = bool(data.get("enabled", True))
    force = bool(data.get("force", False))
    atomic_write_file(COLDBOOT_8CORE_UNLOCK_PY, UNLOCK_CORES_PY_CONTENT, 0o755)
    atomic_write_file(COLDBOOT_8CORE_SCRIPT, render_coldboot_8core_script(force=force), 0o755)
    atomic_write_file(COLDBOOT_8CORE_SERVICE, COLDBOOT_8CORE_SERVICE_CONTENT, 0o644)
    _systemctl_run("daemon-reload")
    act = "enable" if enabled else "disable"
    _systemctl_run(act, "bc250-8core-unlock.service")
    return f"Cold-boot 8-core unlock service {act}d (force={force})."


def _handle_apply_governor(data: Dict[str, Any]) -> str:
    toml_str = format_governor_toml(data)
    atomic_write_file(GOVERNOR_CONF, toml_str, 0o644, backup=True)
    res = _restart_governor_cleanly()
    if res is None:
        return f"Saved {GOVERNOR_CONF} (systemd not present; restart governor manually)."
    if res.returncode != 0:
        return f"Saved {GOVERNOR_CONF}, but restart returned: {res.stderr.strip()}"
    return f"Saved {GOVERNOR_CONF} and restarted {GOVERNOR_SERVICE_NAME}."


def _handle_apply_cu(data: Dict[str, Any]) -> str:
    masks = validate_cu_masks(data.get("masks"))
    persist = bool(data.get("persist", True))
    apply_live = bool(data.get("apply_live", True))
    msgs: List[str] = []

    new_conf = format_cu_masks_conf(masks)
    orig_conf: Optional[str] = CU_MANAGER_CONF.read_text() if CU_MANAGER_CONF.exists() else None

    if persist:
        atomic_write_file(CU_MANAGER_CONF, new_conf, 0o644, backup=True)
        msgs.append(f"Saved CU masks {[hex(m) for m in masks]} to {CU_MANAGER_CONF}")

    if apply_live:
        if not CU_MANAGER_BIN.exists():
            raise RuntimeError(f"{CU_MANAGER_BIN} not installed — run Provisioning first.")
        # bc250-cu-live-manager apply-service reads /etc/bc250-cu-live-manager.conf;
        # for non-persistent live tests, stage the file temporarily and restore it immediately after.
        staged_temp = False
        if not persist:
            atomic_write_file(CU_MANAGER_CONF, new_conf, 0o644, backup=False)
            staged_temp = True
        try:
            env = dict(_SAFE_ROOT_ENV)
            env["UMR_ASIC"] = "cyan_skillfish.gfx1013"
            proc = subprocess.run(
                [str(CU_MANAGER_BIN), "--yes", "apply-service"],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "CU apply failed")
            msgs.append("Applied WGP/CU masks live via bc250-cu-live-manager.")
        finally:
            if staged_temp:
                if orig_conf is not None:
                    atomic_write_file(CU_MANAGER_CONF, orig_conf, 0o644, backup=False)
                else:
                    try:
                        CU_MANAGER_CONF.unlink()
                    except OSError:
                        pass

    return "\n".join(msgs)


def _handle_apply_fan(data: Dict[str, Any]) -> str:
    msgs: List[str] = []
    if bool(data.get("provision_driver", False)) or not Path("/etc/modprobe.d/nct6687.conf").exists():
        msgs.extend(provision_nct6687_driver())

    atomic_write_file(FAN_CURVE_CONF, format_fan_curve_json(data), 0o644, backup=True)
    msgs.append(f"Saved {FAN_CURVE_CONF}")

    if (
        bool(data.get("reinstall_script", False))
        or not FAN_CURVE_SCRIPT.exists()
        or "emergency_temp_c" not in FAN_CURVE_SCRIPT.read_text(errors="ignore")
    ):
        msgs.append(install_fan_daemon_script())

    enable_svc = data.get("enable_service")
    if not FAN_CURVE_SERVICE.exists() and systemctl_bin():
        atomic_write_file(FAN_CURVE_SERVICE, FAN_CURVE_SERVICE_CONTENT, 0o644)
        _systemctl_run("daemon-reload")
        _systemctl_run("enable", "bc250-fan-curve.service")
        msgs.append(f"Installed & enabled {FAN_CURVE_SERVICE}")
    elif enable_svc is not None and systemctl_bin():
        act = "enable" if bool(enable_svc) else "disable"
        _systemctl_run(act, "bc250-fan-curve.service")
        msgs.append(f"systemctl {act} bc250-fan-curve.service")

    if enable_svc is False:
        _systemctl_run("stop", "bc250-fan-curve.service")
    else:
        _systemctl_run("restart", "bc250-fan-curve.service")
        msgs.append("Restarted bc250-fan-curve.service.")
    return "\n".join(msgs)


def _handle_manual_fan(data: Dict[str, Any]) -> str:
    mode = str(data.get("mode", "auto"))
    if mode not in ("auto", "manual"):
        raise ValueError(f"Invalid fan mode: {mode!r} (expected 'auto' or 'manual')")
    if mode == "auto":
        _systemctl_run("start", "bc250-fan-curve.service")
        return "Resumed automatic PWM fan curve service."

    # Verify fan controller exists BEFORE stopping the automatic fan daemon
    nct = None
    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            name = Path(d, "name").read_text().strip()
        except OSError:
            continue
        if name in ("nct6686", "nct6687"):
            nct = d
            break
    if not nct:
        raise RuntimeError("nct6686/nct6687 fan controller not found")

    min_pwm = int(round(FAN_PWM_MIN_PCT * 255.0 / 100.0))
    pct = float(data.get("pct", 100.0))
    pwm = max(min_pwm, min(255, int(round(pct * 255.0 / 100.0))))

    _systemctl_run("stop", "bc250-fan-curve.service")
    written = []
    for ch in ("2", "1", "3", "4", "5"):
        p = Path(nct, f"pwm{ch}")
        en = Path(nct, f"pwm{ch}_enable")
        fan_p = Path(nct, f"fan{ch}_input")
        spinning = False
        if fan_p.exists():
            try:
                spinning = int(fan_p.read_text().strip() or 0) > 0
            except (OSError, ValueError):
                spinning = False
        if ch == "2" or spinning:
            try:
                if en.exists():
                    en.write_text("1")
                if p.exists():
                    p.write_text(str(pwm))
                    written.append(ch)
            except OSError:
                continue
    return f"Manual fan override active: PWM={pwm} ({100*pwm/255:.0f}%) on channels {written}."


def _handle_service_ctl(data: Dict[str, Any]) -> str:
    allowed = {
        "bc250-8core-unlock.service",
        "bc250-smu-oc.service",
        "bc250-cu-live-manager.service",
        "bc250-fan-curve.service",
        GOVERNOR_SERVICE_NAME,
    }
    svc = str(data.get("service", ""))
    op = str(data.get("op", ""))
    if svc not in allowed:
        raise ValueError(f"Service not allowed: {svc}")
    if op not in ("start", "stop", "restart", "enable", "disable"):
        raise ValueError(f"Operation not allowed: {op}")
    if svc == GOVERNOR_SERVICE_NAME and op in ("restart", "start"):
        proc = _restart_governor_cleanly() if op == "restart" else (_cleanup_governor_bind_mounts() or _systemctl_run("start", svc))
    else:
        proc = _systemctl_run(op, svc)
    if proc is None:
        raise RuntimeError("systemctl not found on this system")
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"systemctl {op} {svc} failed")
    return f"systemctl {op} {svc}: OK"


def _handle_provision(data: Dict[str, Any]) -> str:
    helper = _resolve_system_helper_bin()
    logs = provision_system_components(
        enable_8core=bool(data.get("enable_8core", True)),
        force_8core=bool(data.get("force_8core", False)),
        enable_smu_oc=bool(data.get("enable_smu_oc", True)),
        enable_cu=bool(data.get("enable_cu", True)),
        enable_fan=bool(data.get("enable_fan", True)),
        enable_governor=bool(data.get("enable_governor", True)),
        helper_bin=helper,
    )
    return "\n".join(logs)


def _handle_apply_profile(data: Dict[str, Any]) -> str:
    msgs: List[str] = []
    errors: List[str] = []
    steps = [
        ("cpu", _handle_apply_cpu),
        ("governor", _handle_apply_governor),
        ("fan", _handle_apply_fan),
        ("cu", _handle_apply_cu),
    ]
    for key, fn in steps:
        sub = data.get(key)
        if sub is None:
            continue
        if not isinstance(sub, dict):
            errors.append(f"{key}: expected object")
            continue
        try:
            msgs.append(fn(sub))
        except Exception as exc:
            errors.append(f"{key}: {exc}")
    if errors:
        done_prefix = ("Partial apply succeeded:\n" + "\n".join(msgs) + "\n") if msgs else ""
        raise RuntimeError(done_prefix + "Errors: " + "; ".join(errors))
    return "\n".join(msgs)


HANDLERS = {
    "apply-cpu": _handle_apply_cpu,
    "apply-cpu-from-conf": _handle_apply_cpu_from_conf,
    "apply-profile": _handle_apply_profile,
    "unlock-8core": _handle_unlock_8core,
    "configure-8core-service": _handle_configure_8core_service,
    "apply-governor": _handle_apply_governor,
    "apply-cu": _handle_apply_cu,
    "apply-fan": _handle_apply_fan,
    "manual-fan": _handle_manual_fan,
    "service-ctl": _handle_service_ctl,
    "provision": _handle_provision,
}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="BC-250 Control Center privileged helper")
    parser.add_argument("action", choices=sorted(HANDLERS.keys()))
    args = parser.parse_args(argv)

    if os.geteuid() != 0:
        print("ERROR: bc250-cc-helper must be run as root (via pkexec/sudo).", file=sys.stderr)
        return 1

    payload: Dict[str, Any] = {}
    if not sys.stdin.isatty():
        raw = sys.stdin.read(_MAX_STDIN_BYTES + 1)
        if len(raw) > _MAX_STDIN_BYTES:
            print("ERROR: JSON payload exceeds 1 MiB limit.", file=sys.stderr)
            return 1
        raw = raw.strip()
        if raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                print(f"ERROR: Invalid JSON payload: {exc}", file=sys.stderr)
                return 1
            if not isinstance(parsed, dict):
                print("ERROR: JSON payload must be an object.", file=sys.stderr)
                return 1
            payload = parsed

    try:
        out = HANDLERS[args.action](payload)
        if out:
            print(out)
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
