"""Benchmarks & Stress Test Lab tab with live telemetry chart, safety watchdog, and auto-logging."""

import json
import os
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ..benchmarks import BenchmarkResult, BenchmarkRunner
from ..configs import count_active_cus
from ..logger import TuningRunRecord
from ..telemetry import TelemetrySnapshot
from .graphs import TelemetryChart


class BenchTab(Gtk.ScrolledWindow):
    def __init__(self, app_window):
        super().__init__()
        self.app_win = app_window
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.runner = BenchmarkRunner()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(16)
        root.set_margin_bottom(20)
        root.set_margin_start(18)
        root.set_margin_end(18)
        self.set_child(root)

        # ---- Config Group ----
        grp = Adw.PreferencesGroup(
            title="Benchmark &amp; Stability Stress Lab",
            description="Every completed run is automatically logged with your exact CPU/GPU/CU tuning settings &amp; efficiency score (pts/W).",
        )
        root.append(grp)

        # Test selector
        row_test = Adw.ActionRow(title="Workload", subtitle="Select CPU, GPU 3D Shader, Unified Memory, or Combined Torture test")
        self.dd_test = Gtk.DropDown.new_from_strings(BenchmarkRunner.TEST_TYPES)
        self.dd_test.set_valign(Gtk.Align.CENTER)
        row_test.add_suffix(self.dd_test)
        grp.add(row_test)

        # Duration selector
        self._durations = [
            ("15s (Quick Bench)", 15),
            ("30s (Standard Bench)", 30),
            ("60s (Thermal Soak)", 60),
            ("180s (3m Stability)", 180),
            ("300s (5m Torture)", 300),
            ("Continuous (Manual Stop)", 0),
        ]
        row_dur = Adw.ActionRow(title="Duration", subtitle="Fixed timed benchmark or continuous thermal stress")
        self.dd_dur = Gtk.DropDown.new_from_strings([d[0] for d in self._durations])
        self.dd_dur.set_selected(1)
        self.dd_dur.set_valign(Gtk.Align.CENTER)
        row_dur.add_suffix(self.dd_dur)
        grp.add(row_dur)

        # Thermal Watchdog slider
        row_wd = Adw.ActionRow(title="Thermal Safety Abort Ceiling", subtitle="Immediately aborts stress test if CPU or GPU hits this temp")
        self.adj_abort = Gtk.Adjustment(value=95, lower=75, upper=100, step_increment=1)
        wbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        wbox.set_valign(Gtk.Align.CENTER)
        sc = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.adj_abort)
        sc.set_size_request(180, -1)
        sc.set_draw_value(False)
        self.lbl_abort = Gtk.Label(label="95 °C")
        self.lbl_abort.add_css_class("mono")
        self.adj_abort.connect("value-changed", lambda a: self.lbl_abort.set_text(f"{a.get_value():.0f} °C"))
        wbox.append(sc)
        wbox.append(self.lbl_abort)
        row_wd.add_suffix(wbox)
        grp.add(row_wd)

        # Notes entry
        row_note = Adw.ActionRow(title="Run Notes (Optional)", subtitle="Saved in tuning history to track what you changed")
        self.entry_notes = Gtk.Entry()
        self.entry_notes.set_placeholder_text("e.g. Testing -16 scale @ 3.8GHz")
        self.entry_notes.set_valign(Gtk.Align.CENTER)
        self.entry_notes.set_size_request(260, -1)
        row_note.add_suffix(self.entry_notes)
        grp.add(row_note)

        # ---- Run / Stop Controls ----
        ctrl_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.btn_start = Gtk.Button(label="Start Benchmark / Stress Test")
        self.btn_start.add_css_class("suggested-action")
        self.btn_start.connect("clicked", self._on_start)
        ctrl_row.append(self.btn_start)

        self.btn_stop = Gtk.Button(label="Stop Test")
        self.btn_stop.add_css_class("destructive-action")
        self.btn_stop.set_sensitive(False)
        self.btn_stop.connect("clicked", self._on_stop)
        ctrl_row.append(self.btn_stop)

        self.chk_auto_csv = Gtk.CheckButton(label="Also record 1Hz CSV telemetry during run")
        self.chk_auto_csv.set_active(True)
        ctrl_row.append(self.chk_auto_csv)
        root.append(ctrl_row)

        # ---- Progress & Live Result Card ----
        res_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        res_card.add_css_class("stat-card")
        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(True)
        self.progress.set_text("Idle — ready to run")
        res_card.append(self.progress)

        self.lbl_result = Gtk.Label(label="No benchmark run yet in this session.", xalign=0.0, wrap=True)
        self.lbl_result.add_css_class("mono")
        res_card.append(self.lbl_result)
        root.append(res_card)

        # ---- Live Stress Chart ----
        self.stress_chart = TelemetryChart(
            title="Live Stress Run Telemetry (CPU °C, GPU °C, Power W)",
            series=[
                ("cpu_t", "CPU °C", "#f97316"),
                ("gpu_t", "GPU °C", "#ef4444"),
                ("pwr", "Pwr W", "#a855f7"),
            ],
            y_min=0.0,
            y_max=150.0,
            y_unit="",
            auto_scale=True,
            max_points=300,
            height=220,
        )
        ch_box = Gtk.Box()
        ch_box.add_css_class("chart-card")
        ch_box.append(self.stress_chart)
        root.append(ch_box)

    def _on_start(self, _btn) -> None:
        if self.runner.is_running:
            return
        test_type = BenchmarkRunner.TEST_TYPES[self.dd_test.get_selected()]
        dur_s = self._durations[self.dd_dur.get_selected()][1]
        abort_c = self.adj_abort.get_value()

        self.stress_chart.clear()
        self.btn_start.set_sensitive(False)
        self.btn_stop.set_sensitive(True)
        self.progress.set_fraction(0.0)
        self.progress.set_text(f"Running {test_type}…")
        self.lbl_result.set_text(f"Active workload: {test_type} (thermal abort >= {abort_c:.0f}°C, VID abort > 1325mV)")

        self._started_csv_here = False
        if self.chk_auto_csv.get_active() and not self.app_win.csv_logger.is_recording:
            self.app_win.csv_logger.start(tag=test_type.lower().replace(" ", "_"))
            self._started_csv_here = True
            self.app_win.tab_logs.sync_recording_ui()

        self.runner.start(
            test_type=test_type,
            duration_s=dur_s,
            abort_temp_c=abort_c,
            collector=None,
            on_progress=lambda frac, snap, score: self.app_win.safe_idle(self._on_progress_ui, frac, snap, score),
            on_complete=lambda res: self.app_win.safe_idle(self._on_complete_ui, res),
        )

    def _on_stop(self, _btn) -> None:
        self.runner.stop()
        self.progress.set_text("Stopping…")

    def _on_progress_ui(self, frac: float, snap: TelemetrySnapshot, live_score: float) -> bool:
        if frac > 0:
            self.progress.set_fraction(frac)
            self.progress.set_text(f"{frac*100:.0f}%  |  Live Score: {live_score:.1f}")
        else:
            self.progress.pulse()
            self.progress.set_text(f"Continuous Stress  |  Live Score: {live_score:.1f}")

        ct = f"{snap.cpu_temp_c:.1f}°C" if snap.cpu_temp_c is not None else "--"
        gt = f"{snap.gpu_temp_c:.1f}°C" if snap.gpu_temp_c is not None else "--"
        pw = f"{snap.socket_power_w:.0f}W" if snap.socket_power_w is not None else "--"
        gg = f"{snap.gpu_ghz:.2f}GHz" if snap.gpu_ghz is not None else "--"
        self.lbl_result.set_text(
            f"CPU: {snap.cpu_max_ghz:.2f}GHz {ct} (Stretch {snap.clock_stretch_pct:.0f}%)  |  "
            f"GPU: {gg} {gt}  |  Power: {pw}  |  VID: {snap.cpu_mv or '--'}mV / {snap.gpu_mv or '--'}mV"
        )
        self.stress_chart.push({"cpu_t": snap.cpu_temp_c, "gpu_t": snap.gpu_temp_c, "pwr": snap.socket_power_w})
        return False

    def _on_complete_ui(self, res: BenchmarkResult) -> bool:
        self.btn_start.set_sensitive(True)
        self.btn_stop.set_sensitive(False)
        self.progress.set_fraction(1.0 if res.status == "PASS" else 0.0)
        self.progress.set_text(f"{res.status}: {res.score:.2f} {res.score_unit} ({res.duration_s:.1f}s)")

        if getattr(self, "_started_csv_here", False):
            self.app_win.csv_logger.stop()
            self._started_csv_here = False
            self.app_win.tab_logs.sync_recording_ui()

        # Snapshot current hardware config & record to SQLite Tuning History
        cpu_cfg = self.app_win.tab_cpu.get_config_dict()
        gpu_cfg = self.app_win.tab_gpu.get_config_dict()
        cu_masks = self.app_win.tab_cu.get_masks()
        max_mv = max((p["voltage"] for p in gpu_cfg.get("safe-points", [])), default=0)

        rec = TuningRunRecord(
            test_type=res.test_type,
            duration_s=res.duration_s,
            status=res.status,
            score=res.score,
            score_unit=res.score_unit,
            cpu_freq_mhz=cpu_cfg["frequency"],
            cpu_scale=cpu_cfg["scale"],
            cpu_max_temp_cfg=cpu_cfg["max_temperature"],
            cpu_threads=os.cpu_count() or 0,
            gpu_min_mhz=gpu_cfg["frequency-range"]["min"],
            gpu_max_mhz=gpu_cfg["frequency-range"]["max"],
            gpu_max_mv=max_mv,
            active_cus=count_active_cus(cu_masks),
            avg_cpu_ghz=res.avg_cpu_ghz,
            avg_gpu_ghz=res.avg_gpu_ghz,
            peak_cpu_temp_c=res.peak_cpu_temp_c,
            peak_gpu_temp_c=res.peak_gpu_temp_c,
            peak_power_w=res.peak_power_w,
            avg_power_w=res.avg_power_w,
            peak_cpu_mv=res.peak_cpu_mv,
            peak_gpu_mv=res.peak_gpu_mv,
            clock_stretch_pct=res.clock_stretch_pct,
            notes=self.entry_notes.get_text().strip(),
            config_json=json.dumps({"cpu": cpu_cfg, "gpu": gpu_cfg, "cu_masks": cu_masks}),
        )
        run_id = self.app_win.history_db.insert_run(rec)
        self.app_win.tab_logs.refresh_all()

        eff = (res.score / res.avg_power_w) if res.avg_power_w > 1 else 0.0
        self.lbl_result.set_text(
            f"[{res.status}] {res.reason}\n"
            f"Score: {res.score:.2f} {res.score_unit}  |  Efficiency: {eff:.2f} {res.score_unit}/W  |  Logged Run #{run_id}\n"
            f"Avg Clocks: CPU {res.avg_cpu_ghz:.2f}GHz (Stretch {res.clock_stretch_pct:.1f}%) · GPU {res.avg_gpu_ghz:.2f}GHz\n"
            f"Peaks: CPU {res.peak_cpu_temp_c:.1f}°C ({res.peak_cpu_mv}mV) · GPU {res.peak_gpu_temp_c:.1f}°C ({res.peak_gpu_mv}mV) · Power {res.peak_power_w:.0f}W (avg {res.avg_power_w:.0f}W)"
        )
        self.app_win.show_toast(f"Benchmark {res.status}: {res.score:.1f} {res.score_unit} (saved to Tuning Log #{run_id})")
        return False
