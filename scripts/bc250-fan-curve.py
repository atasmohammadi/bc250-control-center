#!/usr/bin/env python3
"""BC-250 Dynamic PWM Fan Curve Daemon.

Controls onboard Nuvoton nct6686/nct6687 PWM fan headers based on max(CPU, GPU)
temperature using /etc/bc250-fan-curve.json (hot-reloaded automatically).

Safety guarantees:
- Minimum 20% PWM floor (PWM 51/255) — never stops cooling fans completely.
- Emergency 100% PWM thermal override (default >= 88 C).
- Restores 100% failsafe PWM (255) on SIGTERM, SIGINT, SIGHUP, or unexpected exit.
- Periodically re-discovers k10temp/amdgpu sensors if loaded late during boot.
"""
import glob
import json
import os
import signal
import sys
import time

CONFIG_PATH = "/etc/bc250-fan-curve.json"
DEFAULT_CURVE = [
    (45.0, 90),   # <= 45 C -> ~35%
    (55.0, 140),  # 55 C    -> ~55%
    (62.0, 191),  # 62 C    -> ~75%
    (70.0, 255),  # >= 70 C -> 100%
]
MIN_SAFE_PWM = 51
DEFAULT_POLL = 1.5
DEFAULT_HYST = 2.0
DEFAULT_EMERGENCY_C = 88.0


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
        emerg = max(75.0, min(95.0, float(data.get("emergency_temp_c", DEFAULT_EMERGENCY_C))))
        raw_ch = data.get("pwm_channels")
        channels = [str(c) for c in raw_ch if str(c).isdigit()] if isinstance(raw_ch, list) else []
        return pts, poll, hyst, emerg, channels
    except Exception:
        return DEFAULT_CURVE, DEFAULT_POLL, DEFAULT_HYST, DEFAULT_EMERGENCY_C, []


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


def detect_pwm_channels(nct, explicit_channels):
    if explicit_channels:
        valid = [ch for ch in explicit_channels if os.path.exists(os.path.join(nct, f"pwm{ch}"))]
        if valid:
            return sorted(set(valid), key=int)
    channels = {"2"} if os.path.exists(os.path.join(nct, "pwm2")) else set()
    for p in glob.glob(os.path.join(nct, "fan*_input")):
        rpm = read_int(p)
        if rpm and rpm > 0:
            idx = os.path.basename(p).replace("fan", "").replace("_input", "")
            if os.path.exists(os.path.join(nct, f"pwm{idx}")):
                channels.add(idx)
    return sorted(channels, key=int)


def interp_pwm(curve, temp_c, emergency_c):
    if temp_c >= emergency_c:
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
        print("bc250-fan-curve: nct6686/nct6687 hwmon not found (load nct6687 force=true)", file=sys.stderr)
        sys.exit(1)

    curve, poll_s, hyst_c, emerg_c, cfg_channels = load_config()
    channels = detect_pwm_channels(nct, cfg_channels)
    if not channels:
        print(f"bc250-fan-curve: no writable pwm* channels found on {nct}", file=sys.stderr)
        sys.exit(1)

    print(f"bc250-fan-curve: controlling pwm channels {channels} on {nct} (emergency={emerg_c:.0f}C)", flush=True)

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
    last_mtime = os.path.getmtime(CONFIG_PATH) if os.path.exists(CONFIG_PATH) else None
    loop_count = 0

    try:
        while True:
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
                    curve, poll_s, hyst_c, emerg_c, cfg_channels = load_config()
                    new_channels = detect_pwm_channels(nct, cfg_channels)
                    if new_channels:
                        channels = new_channels
                    last_mtime = mt
                    last_pwm = None  # Force re-apply after config reload
                    print(f"bc250-fan-curve: reloaded {CONFIG_PATH} (channels={channels}, emergency={emerg_c:.0f}C)", flush=True)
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
                if raw_temp >= emerg_c:
                    effective_temp = raw_temp
                    target_pwm = 255
                else:
                    if effective_temp is None or raw_temp >= effective_temp:
                        effective_temp = raw_temp
                    elif raw_temp <= effective_temp - hyst_c:
                        effective_temp = raw_temp
                    target_pwm = interp_pwm(curve, effective_temp, emerg_c)

            if target_pwm != last_pwm:
                set_all_pwm(target_pwm)
                last_pwm = target_pwm

            time.sleep(poll_s)
    finally:
        print("bc250-fan-curve: exiting, restoring 100% failsafe PWM (255)", flush=True)
        set_all_pwm(255)


if __name__ == "__main__":
    main()
