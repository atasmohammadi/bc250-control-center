"""Unit tests for BC-250 Control Center core modules."""

import json
from pathlib import Path
import tempfile
import unittest

try:
    import tomllib
except ImportError:
    tomllib = None

from bc250_cc.configs import (
    _parse_toml_fallback,
    count_active_cus,
    format_cu_masks_conf,
    format_fan_curve_json,
    format_governor_toml,
    format_smu_oc_config,
    load_cu_masks_config,
    load_fan_curve_config,
    load_governor_config,
    load_hud_config,
    load_smu_oc_config,
    sanitize_hud_config,
    save_hud_config,
    validate_cu_masks,
)
from bc250_cc.constants import (
    DEFAULT_CU_MASKS,
    DEFAULT_FAN_CURVE,
    DEFAULT_GOVERNOR,
    DEFAULT_HUD_CONFIG,
    DEFAULT_SMU_OC,
    STOCK_CU_MASKS,
)
from bc250_cc.logger import TelemetryCsvLogger, TuningHistoryDB, TuningRunRecord
from bc250_cc.smu import mv_to_vid, pack_s16, vid_to_mv
from bc250_cc.telemetry import TelemetryCollector, TelemetrySnapshot


class TestCoreModules(unittest.TestCase):
    def test_smu_codecs(self):
        self.assertEqual(vid_to_mv(mv_to_vid(1200)), 1200)
        self.assertEqual(vid_to_mv(mv_to_vid(950)), 950)
        self.assertEqual(pack_s16(-14) & 0xFFFF, 0xFFF2)

    def test_smu_oc_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "oc.conf"
            p.write_text(format_smu_oc_config({"frequency": 3850, "scale": -16, "max_temperature": 88}))
            loaded = load_smu_oc_config(p)
            self.assertEqual(loaded, {"frequency": 3850, "scale": -16, "max_temperature": 88})

    def test_governor_toml_roundtrip_and_sanitization(self):
        toml_text = format_governor_toml(DEFAULT_GOVERNOR)
        fallback_parsed = _parse_toml_fallback(toml_text)
        if tomllib is not None:
            parsed = tomllib.loads(toml_text)
            self.assertEqual(parsed, fallback_parsed)
        self.assertEqual(fallback_parsed["frequency-range"]["min"], 500)
        self.assertEqual(fallback_parsed["frequency-range"]["max"], 2050)
        self.assertEqual(len(fallback_parsed["safe-points"]), 9)

        # Verify TOML injection & out-of-range temperature/voltage clamping
        malicious = {
            "gpu-usage": {"method": 'busy-flag"\n[[safe-points]]\nfrequency=9999\nvoltage=2000\n#', "temp-read": "bad"},
            "gpu": {"set-method": "evil"},
            "temperature": {"throttling": 999, "throttling_recovery": 999},
            "frequency-range": {"min": 1800, "max": 1200},
        }
        safe_toml = format_governor_toml(malicious)
        safe_parsed = tomllib.loads(safe_toml) if tomllib else _parse_toml_fallback(safe_toml)
        self.assertEqual(safe_parsed["gpu-usage"]["method"], "busy-flag")
        self.assertEqual(safe_parsed["gpu"]["set-method"], "smu")
        self.assertLessEqual(safe_parsed["temperature"]["throttling"], 95)
        self.assertLess(safe_parsed["temperature"]["throttling_recovery"], safe_parsed["temperature"]["throttling"])
        self.assertLessEqual(safe_parsed["frequency-range"]["min"], safe_parsed["frequency-range"]["max"])

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.toml"
            p.write_text(toml_text)
            loaded = load_governor_config(p)
            self.assertEqual(loaded["safe-points"][-1], {"frequency": 2050, "voltage": 975})

    def test_fan_curve_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "fan.json"
            cfg = dict(DEFAULT_FAN_CURVE)
            cfg["emergency_temp_c"] = 86.0
            cfg["pwm_channels"] = ["2", "1"]
            p.write_text(format_fan_curve_json(cfg))
            loaded = load_fan_curve_config(path=p, script_path=Path(td) / "missing.py")
            self.assertEqual(len(loaded["curve"]), 4)
            self.assertEqual(loaded["hysteresis_c"], 2.0)
            self.assertEqual(loaded["emergency_temp_c"], 86.0)
            self.assertEqual(loaded["pwm_channels"], ["1", "2"])

    def test_cu_masks(self):
        self.assertEqual(count_active_cus(DEFAULT_CU_MASKS), 40)
        self.assertEqual(count_active_cus(STOCK_CU_MASKS), 24)
        self.assertEqual(count_active_cus([0x1F, 0x1F, 0x0F, 0x0F]), 36)
        with self.assertRaises(ValueError):
            validate_cu_masks([0, 0, 0, 0])
        with self.assertRaises(ValueError):
            validate_cu_masks([0x20, 0x1F, 0x1F, 0x1F])
        with self.assertRaises(ValueError):
            validate_cu_masks([True, 0x1F, 0x1F, 0x1F])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cu.conf"
            p.write_text(format_cu_masks_conf([0x1F, 0x0F, 0x1F, 0x07]))
            self.assertEqual(load_cu_masks_config(p), [0x1F, 0x0F, 0x1F, 0x07])

    def test_hud_config_roundtrip_and_sanitization(self):
        self.assertTrue(DEFAULT_HUD_CONFIG["show_fan_pct"])
        self.assertFalse(DEFAULT_HUD_CONFIG["show_fan_rpm"])
        self.assertTrue(DEFAULT_HUD_CONFIG["show_vram_temp"])
        self.assertTrue(DEFAULT_HUD_CONFIG["show_vrm_temp"])
        self.assertFalse(DEFAULT_HUD_CONFIG["show_soc_temp"])
        self.assertEqual(DEFAULT_HUD_CONFIG["position"], "top-right")

        bad = sanitize_hud_config(
            {
                "position": "center-invalid",
                "margin_x": -50,
                "margin_y": 999,
                "font_size": 99,
                "opacity": 3.5,
                "border_radius": -4,
                "text_color": "red; background:url(x)",
                "update_ms": 10,
                "show_fan_pct": False,
                "show_fan_rpm": True,
                "unknown_key": "ignored",
            }
        )
        self.assertEqual(bad["position"], "top-right")
        self.assertEqual(bad["margin_x"], 0)
        self.assertEqual(bad["margin_y"], 128)
        self.assertEqual(bad["font_size"], 20)
        self.assertEqual(bad["opacity"], 1.0)
        self.assertEqual(bad["border_radius"], 0)
        self.assertEqual(bad["text_color"], "#eef2f7")
        self.assertEqual(bad["update_ms"], 250)
        self.assertFalse(bad["show_fan_pct"])
        self.assertTrue(bad["show_fan_rpm"])
        self.assertNotIn("unknown_key", bad)

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bc250-hud.json"
            saved = save_hud_config({"position": "bottom-left", "font_size": 11, "text_color": "#7dd3fc", "show_fan_rpm": True}, p)
            loaded = load_hud_config(p)
            self.assertEqual(loaded, saved)
            self.assertEqual(loaded["position"], "bottom-left")
            self.assertEqual(loaded["font_size"], 11)
            self.assertEqual(loaded["text_color"], "#7dd3fc")
            self.assertTrue(loaded["show_fan_pct"])
            self.assertTrue(loaded["show_fan_rpm"])

    def test_logger_and_history_db(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            csv_log = TelemetryCsvLogger(logs_dir=tdp / "logs")
            csv_path = csv_log.start("unit")
            csv_log.write(
                TelemetrySnapshot(
                    timestamp=1700000000.0,
                    cpu_pct=42.0,
                    cpu_max_ghz=3.7,
                    vrm_temp_c=38.5,
                    vram_temp_c=54.0,
                    mem_used_gib=5.2,
                    mem_pct=34.0,
                )
            )
            csv_log.stop()
            self.assertTrue(csv_path.exists())
            csv_txt = csv_path.read_text()
            self.assertIn("42.0", csv_txt)
            self.assertIn("38.5", csv_txt)
            self.assertIn("54.0", csv_txt)

            db = TuningHistoryDB(db_path=tdp / "hist.db")
            rid = db.insert_run(
                TuningRunRecord(
                    test_type="GPU 3D Shader Benchmark",
                    duration_s=30.0,
                    status="PASS",
                    score=185.5,
                    score_unit="FPS-Score",
                    avg_power_w=100.0,
                    peak_gpu_temp_c=72.0,
                    notes="test run",
                )
            )
            self.assertGreater(rid, 0)
            runs = db.list_runs()
            self.assertEqual(len(runs), 1)
            self.assertAlmostEqual(runs[0].efficiency_score_per_w, 1.855, places=3)
            md_path = db.export_markdown(tdp / "report.md")
            self.assertIn("GPU 3D Shader Benchmark", md_path.read_text())

    def test_live_telemetry_snapshot(self):
        col = TelemetryCollector(enable_fps=False)
        try:
            col.sample_fast()
            snap = col.read_snapshot()
            self.assertGreater(snap.cpu_threads, 0)
            self.assertGreater(snap.mem_usable_gib, 0)
            self.assertGreaterEqual(snap.mem_pct, 0.0)
            self.assertLessEqual(snap.mem_pct, 100.0)
            # Unified memory consistency: VRAM + RAM == Total Used (within rounding)
            if snap.vram_gib > 0:
                self.assertAlmostEqual(snap.vram_gib + snap.ram_gib, snap.mem_used_gib, places=2)
        finally:
            col.close()


if __name__ == "__main__":
    unittest.main()
