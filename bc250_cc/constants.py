"""Paths, hardware safety limits, defaults, and built-in tuning presets for AMD BC-250."""

from __future__ import annotations

import copy
import os
from pathlib import Path

# Hardware identifiers
BC250_PCI_VENDOR = "0x1002"
BC250_PCI_DEVICE = "0x13fe"
BC250_GNB_BDF = "0000:00:00.0"

# System config & script paths (exact paths used on BC-250 Linux setups)
SMU_OC_CONF = Path("/etc/bc250-smu-oc.conf")
SMU_OC_SERVICE = Path("/etc/systemd/system/bc250-smu-oc.service")

COLDBOOT_8CORE_SCRIPT = Path("/usr/local/sbin/bc250-coldboot-8core.sh")
COLDBOOT_8CORE_UNLOCK_PY = Path("/usr/local/sbin/bc250-unlock-cores.py")
COLDBOOT_8CORE_SERVICE = Path("/etc/systemd/system/bc250-8core-unlock.service")
COLDBOOT_STAMP = Path("/var/lib/bc250-8core-attempt")

CU_MANAGER_BIN = Path("/usr/local/bin/bc250-cu-live-manager")
CU_MANAGER_CONF = Path("/etc/bc250-cu-live-manager.conf")
CU_MANAGER_SERVICE = Path("/etc/systemd/system/bc250-cu-live-manager.service")

GOVERNOR_CONF = Path("/etc/cyan-skillfish-governor-smu/config.toml")
GOVERNOR_SERVICE_NAME = "cyan-skillfish-governor-smu.service"

FAN_CURVE_SCRIPT = Path("/usr/local/sbin/bc250-fan-curve.py")
FAN_CURVE_CONF = Path("/etc/bc250-fan-curve.json")
FAN_CURVE_SERVICE = Path("/etc/systemd/system/bc250-fan-curve.service")

# User-level paths
USER_DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "bc250-control-center"
USER_LOGS_DIR = USER_DATA_DIR / "logs"
USER_PROFILES_FILE = USER_DATA_DIR / "profiles.json"
USER_DB_PATH = USER_DATA_DIR / "tuning_history.db"
USER_HUD_SCRIPT = Path.home() / ".local" / "bin" / "bc250-hud.py"
USER_HUD_CONF = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "bc250-hud.json"
USER_HUD_SERVICE = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "systemd" / "user" / "bc250-hud.service"

# Hardware safety limits (BC-250 / Cyan Skillfish)
CPU_FREQ_MIN = 3500
CPU_FREQ_MAX = 4500
CPU_SCALE_MIN = -50
CPU_SCALE_MAX = 0
CPU_TEMP_MIN = 60
CPU_TEMP_MAX = 100
CPU_VID_SAFE_MAX_MV = 1325
CPU_VID_WARN_MV = 1300

GPU_FREQ_MIN = 300
GPU_FREQ_MAX = 2300
GPU_VOLT_MIN = 650
GPU_VOLT_MAX = 1129
GPU_VOLT_WARN_MV = 1050

FAN_TEMP_MIN = 30
FAN_TEMP_MAX = 95
FAN_PWM_MIN_PCT = 20
FAN_PWM_MAX_PCT = 100

# Default configurations (safe GPU-focused gaming defaults for AMD BC-250)
DEFAULT_SMU_OC = {
    "frequency": 3600,
    "scale": -16,
    "max_temperature": 90,
}

DEFAULT_GOVERNOR = {
    "timing": {
        "intervals": {"sample": 250, "adjust": 100_000},
        "ramp-rates": {"normal": 1, "burst": 50},
        "burst-samples": 60,
        "down-events": 5,
    },
    "gpu-usage": {
        "fix-metrics": True,
        "fix-freq": True,
        "method": "busy-flag",
        "temp-read": "drm",
        "flush-every": 10,
    },
    "gpu": {"set-method": "smu"},
    "dbus": {"enabled": True},
    "frequency-range": {"min": 500, "max": 2050},
    "frequency-thresholds": {"adjust": 10},
    "load-target": {"upper": 0.65, "lower": 0.50},
    "temperature": {"throttling": 88, "throttling_recovery": 84},
    "safe-points": [
        {"frequency": 500, "voltage": 700},
        {"frequency": 1000, "voltage": 790},
        {"frequency": 1175, "voltage": 835},
        {"frequency": 1500, "voltage": 885},
        {"frequency": 1600, "voltage": 900},
        {"frequency": 1700, "voltage": 915},
        {"frequency": 1850, "voltage": 930},
        {"frequency": 2000, "voltage": 960},
        {"frequency": 2050, "voltage": 975},
    ],
}

DEFAULT_FAN_CURVE = {
    "poll_seconds": 1.5,
    "hysteresis_c": 2.0,
    "emergency_temp_c": 88.0,
    "pwm_channels": [],  # Empty = auto-detect active spinning fans + PWM2
    "curve": [
        {"temp": 45.0, "pwm": 90},
        {"temp": 55.0, "pwm": 140},
        {"temp": 62.0, "pwm": 191},
        {"temp": 70.0, "pwm": 255},
    ],
}

DEFAULT_CU_MASKS = [0x1F, 0x1F, 0x1F, 0x1F]  # 40 CUs (20 WGPs)
STOCK_CU_MASKS = [0x07, 0x07, 0x07, 0x07]    # 24 CUs (12 WGPs)

DEFAULT_HUD_CONFIG = {
    "position": "top-right",
    "margin_x": 6,
    "margin_y": 6,
    "font_size": 9,
    "opacity": 0.72,
    "border_radius": 5,
    "text_color": "#eef2f7",
    "update_ms": 1000,
    "show_fps": True,
    "show_cpu_pct": True,
    "show_cpu_ghz": True,
    "show_cpu_temp": True,
    "show_gpu_pct": True,
    "show_gpu_ghz": True,
    "show_gpu_temp": True,
    "show_vram": True,
    "show_vram_temp": True,
    "show_ram": True,
    "show_mem": True,
    "show_mem_pct": True,
    "show_vrm_temp": True,
    "show_soc_temp": False,
    "show_fan_pct": True,
    "show_fan_rpm": False,
    "show_power": True,
}

# Built-in quick tuning presets
BUILTIN_PROFILES = {
    "Gaming (GPU OC + CPU UV) [Default]": {
        "description": "Sustained gaming sweet spot: 3.6 GHz undervolted CPU (-16), 500-2050 MHz GPU (975 mV max, 88°C/84°C throttle), 40 CUs.",
        "cpu": {"frequency": 3600, "scale": -16, "max_temperature": 90},
        "gpu_range": {"min": 500, "max": 2050, "throttling": 88, "throttling_recovery": 84},
        "gpu_safe_points": copy.deepcopy(DEFAULT_GOVERNOR["safe-points"]),
        "fan": {
            "poll_seconds": 1.5,
            "hysteresis_c": 2.0,
            "curve": copy.deepcopy(DEFAULT_FAN_CURVE["curve"]),
        },
        "cu_masks": [0x1F, 0x1F, 0x1F, 0x1F],
    },
    "Silent & Cool": {
        "description": "Low noise & cool temps: 3.5 GHz undervolted CPU (-16), 1.6 GHz capped GPU, relaxed fan curve.",
        "cpu": {"frequency": 3500, "scale": -16, "max_temperature": 80},
        "gpu_range": {"min": 500, "max": 1600, "throttling": 78, "throttling_recovery": 68},
        "gpu_safe_points": [
            {"frequency": 500, "voltage": 700},
            {"frequency": 1000, "voltage": 785},
            {"frequency": 1300, "voltage": 845},
            {"frequency": 1600, "voltage": 895},
        ],
        "fan": {
            "poll_seconds": 1.5,
            "hysteresis_c": 3.0,
            "curve": [
                {"temp": 48.0, "pwm": 77},
                {"temp": 60.0, "pwm": 115},
                {"temp": 70.0, "pwm": 166},
                {"temp": 80.0, "pwm": 255},
            ],
        },
        "cu_masks": [0x1F, 0x1F, 0x1F, 0x1F],
    },
    "Balanced": {
        "description": "Efficient daily driver: 3.6 GHz undervolted CPU (-16), 500-2000 MHz GPU (960 mV max, 88°C throttle), 40 CUs.",
        "cpu": {"frequency": 3600, "scale": -16, "max_temperature": 90},
        "gpu_range": {"min": 500, "max": 2000, "throttling": 88, "throttling_recovery": 78},
        "gpu_safe_points": [
            {"frequency": 500, "voltage": 700},
            {"frequency": 1000, "voltage": 790},
            {"frequency": 1175, "voltage": 835},
            {"frequency": 1500, "voltage": 885},
            {"frequency": 1600, "voltage": 900},
            {"frequency": 1700, "voltage": 915},
            {"frequency": 1850, "voltage": 930},
            {"frequency": 2000, "voltage": 960},
        ],
        "fan": {
            "poll_seconds": 1.5,
            "hysteresis_c": 2.0,
            "curve": copy.deepcopy(DEFAULT_FAN_CURVE["curve"]),
        },
        "cu_masks": [0x1F, 0x1F, 0x1F, 0x1F],
    },
    "Performance (High GPU OC)": {
        "description": "Push clocks higher: 3.8 GHz CPU (-14), 500-2150 MHz GPU (1040 mV max), aggressive fan curve.",
        "cpu": {"frequency": 3800, "scale": -14, "max_temperature": 90},
        "gpu_range": {"min": 500, "max": 2150, "throttling": 88, "throttling_recovery": 78},
        "gpu_safe_points": [
            {"frequency": 500, "voltage": 700},
            {"frequency": 1000, "voltage": 790},
            {"frequency": 1175, "voltage": 835},
            {"frequency": 1500, "voltage": 885},
            {"frequency": 1700, "voltage": 915},
            {"frequency": 1850, "voltage": 935},
            {"frequency": 2000, "voltage": 965},
            {"frequency": 2100, "voltage": 1005},
            {"frequency": 2150, "voltage": 1040},
        ],
        "fan": {
            "poll_seconds": 1.0,
            "hysteresis_c": 2.0,
            "curve": [
                {"temp": 40.0, "pwm": 115},
                {"temp": 50.0, "pwm": 166},
                {"temp": 58.0, "pwm": 217},
                {"temp": 65.0, "pwm": 255},
            ],
        },
        "cu_masks": [0x1F, 0x1F, 0x1F, 0x1F],
    },
    "Stock Safe": {
        "description": "Conservative stock clocks (3.5 GHz CPU, 1.5 GHz GPU, 24 stock CUs) for troubleshooting.",
        "cpu": {"frequency": 3500, "scale": -5, "max_temperature": 85},
        "gpu_range": {"min": 500, "max": 1500, "throttling": 82, "throttling_recovery": 72},
        "gpu_safe_points": [
            {"frequency": 500, "voltage": 700},
            {"frequency": 1000, "voltage": 800},
            {"frequency": 1500, "voltage": 900},
        ],
        "fan": {
            "poll_seconds": 1.5,
            "hysteresis_c": 2.0,
            "curve": copy.deepcopy(DEFAULT_FAN_CURVE["curve"]),
        },
        "cu_masks": [0x07, 0x07, 0x07, 0x07],
    },
}
