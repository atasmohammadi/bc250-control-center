"""Configuration loaders, validators, serializers, and profile management for BC-250 Control Center."""

from __future__ import annotations

import configparser
import copy
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Dict, List

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    try:
        import tomli as tomllib  # type: ignore
    except ImportError:
        tomllib = None  # type: ignore

from .constants import (
    BUILTIN_PROFILES,
    CPU_FREQ_MAX,
    CPU_FREQ_MIN,
    CPU_SCALE_MAX,
    CPU_SCALE_MIN,
    CPU_TEMP_MAX,
    CPU_TEMP_MIN,
    CU_MANAGER_CONF,
    DEFAULT_CU_MASKS,
    DEFAULT_FAN_CURVE,
    DEFAULT_GOVERNOR,
    DEFAULT_HUD_CONFIG,
    DEFAULT_SMU_OC,
    FAN_CURVE_CONF,
    FAN_CURVE_SCRIPT,
    FAN_PWM_MAX_PCT,
    FAN_PWM_MIN_PCT,
    FAN_TEMP_MAX,
    FAN_TEMP_MIN,
    GOVERNOR_CONF,
    GPU_FREQ_MAX,
    GPU_FREQ_MIN,
    GPU_VOLT_MAX,
    GPU_VOLT_MIN,
    SMU_OC_CONF,
    USER_DATA_DIR,
    USER_HUD_CONF,
    USER_PROFILES_FILE,
)


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


# ---------------- CPU SMU OC (/etc/bc250-smu-oc.conf) ----------------

def load_smu_oc_config(path: Path = SMU_OC_CONF) -> Dict[str, int]:
    cfg = dict(DEFAULT_SMU_OC)
    if not path.exists():
        return cfg
    cp = configparser.ConfigParser()
    try:
        cp.read(path)
        if cp.has_section("overclock"):
            cfg["frequency"] = cp.getint("overclock", "frequency", fallback=cfg["frequency"])
            cfg["scale"] = cp.getint("overclock", "scale", fallback=cfg["scale"])
            cfg["max_temperature"] = cp.getint("overclock", "max_temperature", fallback=cfg["max_temperature"])
    except Exception:
        pass
    return cfg


def format_smu_oc_config(cfg: Dict[str, int]) -> str:
    freq = max(CPU_FREQ_MIN, min(CPU_FREQ_MAX, int(cfg["frequency"])))
    scale = max(CPU_SCALE_MIN, min(CPU_SCALE_MAX, int(cfg["scale"])))
    temp = max(CPU_TEMP_MIN, min(CPU_TEMP_MAX, int(cfg["max_temperature"])))
    return f"[overclock]\nfrequency = {freq}\nscale = {scale}\nmax_temperature = {temp}\n"


# ---------------- GPU Governor (/etc/cyan-skillfish-governor-smu/config.toml) ----------------

def _parse_toml_fallback(text: str) -> Dict[str, Any]:
    """Minimal pure-Python TOML parser fallback for Python 3.9/3.10 without tomllib/tomli."""
    root: Dict[str, Any] = {}
    current: Dict[str, Any] = root
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[[") and line.endswith("]]"):
            key = line[2:-2].strip()
            lst = root.setdefault(key, [])
            item: Dict[str, Any] = {}
            lst.append(item)
            current = item
            continue
        if line.startswith("[") and line.endswith("]"):
            sec = line[1:-1].strip()
            target = root
            for part in sec.split("."):
                target = target.setdefault(part.strip(), {})
            current = target
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            if v.lower() == "true":
                val: Any = True
            elif v.lower() == "false":
                val = False
            elif (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                val = v[1:-1]
            else:
                v_clean = v.replace("_", "")
                try:
                    val = int(v_clean)
                except ValueError:
                    try:
                        val = float(v_clean)
                    except ValueError:
                        val = v
            current[k] = val
    return root


def load_governor_config(path: Path = GOVERNOR_CONF) -> Dict[str, Any]:
    if not path.exists():
        return copy.deepcopy(DEFAULT_GOVERNOR)
    try:
        if tomllib is not None:
            with open(path, "rb") as f:
                parsed = tomllib.load(f)
        else:
            parsed = _parse_toml_fallback(path.read_text())
        merged = _deep_merge(DEFAULT_GOVERNOR, parsed)
        if "safe-points" in parsed and isinstance(parsed["safe-points"], list) and parsed["safe-points"]:
            merged["safe-points"] = sorted(
                [{"frequency": int(p["frequency"]), "voltage": int(p["voltage"])} for p in parsed["safe-points"]],
                key=lambda x: x["frequency"],
            )
        return merged
    except Exception:
        return copy.deepcopy(DEFAULT_GOVERNOR)


_ALLOWED_GPU_METHODS = {"busy-flag", "metrics", "busy-percent"}
_ALLOWED_TEMP_READS = {"drm", "hwmon", "metrics"}
_ALLOWED_SET_METHODS = {"smu", "sysfs"}


def _safe_int(val: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(val, bool):
        return default
    try:
        f = float(val)
        if not math.isfinite(f):
            return default
        return max(lo, min(hi, int(round(f))))
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float, lo: float, hi: float) -> float:
    if isinstance(val, bool):
        return default
    try:
        f = float(val)
        if not math.isfinite(f):
            return default
        return max(lo, min(hi, f))
    except (TypeError, ValueError):
        return default


def format_governor_toml(cfg: Dict[str, Any]) -> str:
    c = _deep_merge(DEFAULT_GOVERNOR, cfg if isinstance(cfg, dict) else {})
    raw_pts = c.get("safe-points", DEFAULT_GOVERNOR["safe-points"])
    pts = sorted(
        [
            {
                "frequency": _safe_int(p.get("frequency"), 1000, GPU_FREQ_MIN, GPU_FREQ_MAX),
                "voltage": _safe_int(p.get("voltage"), 800, GPU_VOLT_MIN, GPU_VOLT_MAX),
            }
            for p in (raw_pts if isinstance(raw_pts, list) else [])
            if isinstance(p, dict)
        ],
        key=lambda x: x["frequency"],
    )
    if not pts:
        pts = copy.deepcopy(DEFAULT_GOVERNOR["safe-points"])

    def b(v: Any) -> str:
        return "true" if bool(v) else "false"

    method = str(c["gpu-usage"].get("method", "busy-flag"))
    if method not in _ALLOWED_GPU_METHODS:
        method = "busy-flag"
    temp_read = str(c["gpu-usage"].get("temp-read", "drm"))
    if temp_read not in _ALLOWED_TEMP_READS:
        temp_read = "drm"
    set_method = str(c["gpu"].get("set-method", "smu"))
    if set_method not in _ALLOWED_SET_METHODS:
        set_method = "smu"

    f_min = _safe_int(c["frequency-range"].get("min"), 500, GPU_FREQ_MIN, GPU_FREQ_MAX - 100)
    f_max = _safe_int(c["frequency-range"].get("max"), 2000, f_min, GPU_FREQ_MAX)

    throt = _safe_int(c["temperature"].get("throttling"), 88, 60, 95)
    recov = _safe_int(c["temperature"].get("throttling_recovery"), 84, 50, throt - 2)

    load_lo = _safe_float(c["load-target"].get("lower"), 0.50, 0.05, 0.90)
    load_hi = _safe_float(c["load-target"].get("upper"), 0.65, min(0.95, load_lo + 0.05), 0.98)

    sample_us = _safe_int(c["timing"]["intervals"].get("sample"), 250, 50, 100_000)
    adjust_us = _safe_int(c["timing"]["intervals"].get("adjust"), 100_000, 10_000, 2_000_000)
    flush_every = _safe_int(c["gpu-usage"].get("flush-every"), 10, 1, 1000)
    ramp_norm = _safe_int(c["timing"]["ramp-rates"].get("normal"), 1, 1, 100)
    ramp_burst = _safe_int(c["timing"]["ramp-rates"].get("burst"), 50, 1, 500)
    burst_smp = _safe_int(c["timing"].get("burst-samples"), 60, 1, 1000)
    down_evt = _safe_int(c["timing"].get("down-events"), 5, 1, 200)
    freq_thresh = _safe_int(c["frequency-thresholds"].get("adjust"), 10, 1, 500)

    lines = [
        "[timing.intervals]",
        f"sample = {sample_us}",
        f"adjust = {adjust_us}",
        "",
        "[gpu-usage]",
        f'fix-metrics = {b(c["gpu-usage"].get("fix-metrics", True))}',
        f'fix-freq = {b(c["gpu-usage"].get("fix-freq", False))}',
        f'method = "{method}"',
        f'temp-read = "{temp_read}"',
        f"flush-every = {flush_every}",
        "",
        "[gpu]",
        f'set-method = "{set_method}"',
        "",
        "[dbus]",
        f'enabled = {b(c["dbus"].get("enabled", True))}',
        "",
        "[frequency-range]",
        f"min = {f_min}",
        f"max = {f_max}",
        "",
        "[timing.ramp-rates]",
        f"normal = {ramp_norm}",
        f"burst = {ramp_burst}",
        "",
        "[timing]",
        f"burst-samples = {burst_smp}",
        f"down-events = {down_evt}",
        "",
        "[frequency-thresholds]",
        f"adjust = {freq_thresh}",
        "",
        "[load-target]",
        f"upper = {load_hi:.2f}",
        f"lower = {load_lo:.2f}",
        "",
        "[temperature]",
        f"throttling = {throt}",
        f"throttling_recovery = {recov}",
        "",
    ]
    for p in pts:
        lines.extend([
            "[[safe-points]]",
            f'frequency = {p["frequency"]}',
            f'voltage = {p["voltage"]}',
            "",
        ])
    return "\n".join(lines)


# ---------------- Fan Curve (/etc/bc250-fan-curve.json) ----------------

def load_fan_curve_config(path: Path = FAN_CURVE_CONF, script_path: Path = FAN_CURVE_SCRIPT) -> Dict[str, Any]:
    if path.exists():
        try:
            with open(path, "r") as f:
                data = json.load(f)
            merged = _deep_merge(DEFAULT_FAN_CURVE, data)
            if isinstance(data.get("curve"), list) and data["curve"]:
                merged["curve"] = sorted(
                    [{"temp": float(p["temp"]), "pwm": int(p["pwm"])} for p in data["curve"]],
                    key=lambda x: x["temp"],
                )
            return merged
        except Exception:
            pass

    # Fallback: parse legacy hardcoded CURVE from /usr/local/sbin/bc250-fan-curve.py
    if script_path.exists():
        try:
            txt = script_path.read_text()
            block_m = re.search(r"(?:DEFAULT_)?CURVE\s*=\s*\[(.*?)\]", txt, re.DOTALL)
            block = block_m.group(1) if block_m else ""
            pts = []
            for m in re.finditer(r"\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+)\s*\)", block):
                pts.append({"temp": float(m.group(1)), "pwm": int(m.group(2))})
            if len(pts) >= 2:
                out = copy.deepcopy(DEFAULT_FAN_CURVE)
                out["curve"] = sorted(pts, key=lambda x: x["temp"])
                mp = re.search(r"POLL_SECONDS\s*=\s*(\d+(?:\.\d+)?)", txt)
                mh = re.search(r"HYSTERESIS_C\s*=\s*(\d+(?:\.\d+)?)", txt)
                if mp:
                    out["poll_seconds"] = float(mp.group(1))
                if mh:
                    out["hysteresis_c"] = float(mh.group(1))
                return out
        except Exception:
            pass

    return copy.deepcopy(DEFAULT_FAN_CURVE)


def format_fan_curve_json(cfg: Dict[str, Any]) -> str:
    min_pwm = int(round(FAN_PWM_MIN_PCT * 255 / 100))
    raw_pts = cfg.get("curve", DEFAULT_FAN_CURVE["curve"]) if isinstance(cfg, dict) else DEFAULT_FAN_CURVE["curve"]
    pts = sorted(
        [
            {
                "temp": round(_safe_float(p.get("temp"), 55.0, FAN_TEMP_MIN, FAN_TEMP_MAX), 1),
                "pwm": _safe_int(p.get("pwm"), 140, min_pwm, 255),
            }
            for p in (raw_pts if isinstance(raw_pts, list) else [])
            if isinstance(p, dict)
        ],
        key=lambda x: x["temp"],
    )
    if len(pts) < 2:
        pts = copy.deepcopy(DEFAULT_FAN_CURVE["curve"])
    raw_ch = cfg.get("pwm_channels", []) if isinstance(cfg, dict) else []
    clean_ch = sorted({str(c).strip() for c in raw_ch if str(c).strip().isdigit()}, key=int) if isinstance(raw_ch, list) else []
    out = {
        "poll_seconds": round(_safe_float(cfg.get("poll_seconds", 1.5), 1.5, 0.5, 5.0), 2),
        "hysteresis_c": round(_safe_float(cfg.get("hysteresis_c", 2.0), 2.0, 0.5, 10.0), 1),
        "emergency_temp_c": round(_safe_float(cfg.get("emergency_temp_c", 88.0), 88.0, 75.0, 95.0), 1),
        "pwm_channels": clean_ch,
        "curve": pts,
    }
    return json.dumps(out, indent=2, allow_nan=False) + "\n"


# ---------------- GPU 40-CU / WGP Masks (/etc/bc250-cu-live-manager.conf) ----------------

def validate_cu_masks(masks: Any) -> List[int]:
    if not isinstance(masks, list) or len(masks) != 4:
        raise ValueError("CU masks must be a list of 4 integer bitmasks (one per shader array).")
    clean: List[int] = []
    for m in masks:
        if isinstance(m, bool) or not isinstance(m, int) or not (0 <= m <= 0x1F):
            raise ValueError(f"Invalid WGP mask value: {m!r} (expected integer 0..0x1F)")
        clean.append(m)
    if count_active_cus(clean) < 2:
        raise ValueError("At least 1 WGP (2 CUs) must remain enabled to prevent GPU hang.")
    return clean


def load_cu_masks_config(path: Path = CU_MANAGER_CONF) -> List[int]:
    if not path.exists():
        return list(DEFAULT_CU_MASKS)
    try:
        for line in path.read_text().splitlines():
            line = line.strip()
            if line.startswith("BC250_WGP_MASKS="):
                raw = line.split("=", 1)[1].strip()
                parts = [int(x.strip(), 0) & 0x1F for x in raw.split(",")]
                if len(parts) == 4:
                    return parts
    except Exception:
        pass
    return list(DEFAULT_CU_MASKS)


def format_cu_masks_conf(masks: List[int]) -> str:
    clean = validate_cu_masks(masks)
    csv = ",".join(f"0x{m:02x}" for m in clean)
    return (
        "# BC-250 live manager boot profile (managed by BC-250 Control Center)\n"
        "# Format: SE0.SH0,SE0.SH1,SE1.SH0,SE1.SH1 SPI WGP masks.\n"
        f"BC250_WGP_MASKS={csv}\n"
        "UMR_ASIC=cyan_skillfish.gfx1013\n"
        "UMR_INSTANCE=\n"
        "UMR=/usr/bin/umr\n"
    )


def count_active_cus(masks: List[int]) -> int:
    """Each bit in a 5-bit WGP mask equals 1 WGP = 2 CUs (max 4 * 5 * 2 = 40 CUs)."""
    return sum(bin(int(m) & 0x1F).count("1") * 2 for m in masks[:4])


# ---------------- Always-On Wayland HUD (~/.config/bc250-hud.json) ----------------

_ALLOWED_HUD_POSITIONS = ("top-right", "top-left", "bottom-right", "bottom-left")


def sanitize_hud_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(DEFAULT_HUD_CONFIG)
    if isinstance(cfg, dict):
        for k, v in cfg.items():
            if k in out:
                out[k] = v
    pos = str(out.get("position", "top-right"))
    out["position"] = pos if pos in _ALLOWED_HUD_POSITIONS else "top-right"
    out["margin_x"] = _safe_int(out.get("margin_x"), 6, 0, 128)
    out["margin_y"] = _safe_int(out.get("margin_y"), 6, 0, 128)
    out["font_size"] = _safe_int(out.get("font_size"), 9, 7, 20)
    out["opacity"] = round(_safe_float(out.get("opacity"), 0.72, 0.0, 1.0), 2)
    out["border_radius"] = _safe_int(out.get("border_radius"), 5, 0, 20)
    out["update_ms"] = _safe_int(out.get("update_ms"), 1000, 250, 5000)
    col = str(out.get("text_color", "#eef2f7")).strip()
    if not (len(col) == 7 and col.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in col[1:])):
        col = "#eef2f7"
    out["text_color"] = col
    for k in list(DEFAULT_HUD_CONFIG.keys()):
        if k.startswith("show_"):
            out[k] = bool(out.get(k, DEFAULT_HUD_CONFIG[k]))
    return out


def load_hud_config(path: Path = USER_HUD_CONF) -> Dict[str, Any]:
    if not path.exists():
        return copy.deepcopy(DEFAULT_HUD_CONFIG)
    try:
        data = json.loads(path.read_text())
        return sanitize_hud_config(data if isinstance(data, dict) else {})
    except Exception:
        return copy.deepcopy(DEFAULT_HUD_CONFIG)


def save_hud_config(cfg: Dict[str, Any], path: Path = USER_HUD_CONF) -> Dict[str, Any]:
    clean = sanitize_hud_config(cfg)
    _write_user_json_atomic(path, clean)
    return clean


# ---------------- User Profiles ----------------

def _write_user_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_all_profiles() -> Dict[str, Dict[str, Any]]:
    profiles = copy.deepcopy(BUILTIN_PROFILES)
    if USER_PROFILES_FILE.exists():
        try:
            custom = json.loads(USER_PROFILES_FILE.read_text())
            if isinstance(custom, dict):
                for name, data in custom.items():
                    if isinstance(name, str) and isinstance(data, dict):
                        entry = copy.deepcopy(data)
                        entry["custom"] = True
                        profiles[name] = entry
        except Exception:
            pass
    return profiles


def save_custom_profile(name: str, profile_data: Dict[str, Any]) -> None:
    USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
    existing: Dict[str, Any] = {}
    if USER_PROFILES_FILE.exists():
        try:
            loaded = json.loads(USER_PROFILES_FILE.read_text())
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}
    existing[name] = profile_data
    _write_user_json_atomic(USER_PROFILES_FILE, existing)


def delete_custom_profile(name: str) -> bool:
    if not USER_PROFILES_FILE.exists():
        return False
    try:
        existing = json.loads(USER_PROFILES_FILE.read_text())
        if isinstance(existing, dict) and name in existing:
            del existing[name]
            _write_user_json_atomic(USER_PROFILES_FILE, existing)
            return True
    except Exception:
        pass
    return False
