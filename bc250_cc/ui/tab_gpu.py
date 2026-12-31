"""GPU Governor & Interactive Draggable Voltage/Frequency Curve Editor tab."""

import copy
import threading
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ..configs import load_governor_config
from ..constants import (
    DEFAULT_GOVERNOR,
    GPU_FREQ_MAX,
    GPU_FREQ_MIN,
    GPU_VOLT_MAX,
    GPU_VOLT_MIN,
)
from ..helper import run_privileged
from ..telemetry import TelemetrySnapshot
from .compat import make_switch_row
from .graphs import InteractiveCurveEditor


class GpuTab(Gtk.ScrolledWindow):
    def __init__(self, app_window):
        super().__init__()
        self.app_win = app_window
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self._cfg = load_governor_config()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(16)
        root.set_margin_bottom(20)
        root.set_margin_start(18)
        root.set_margin_end(18)
        self.set_child(root)

        # ---- Live GPU Readout Bar ----
        self.live_lbl = Gtk.Label(label="Live GPU: --", xalign=0.0)
        self.live_lbl.add_css_class("mono")
        root.append(self.live_lbl)

        # ---- Interactive Draggable V/F Curve Editor ----
        curve_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        curve_card.add_css_class("chart-card")
        self.vf_editor = InteractiveCurveEditor(
            title="GPU Voltage / Frequency Safe-Points Curve (MHz vs mV)",
            x_label="Frequency",
            y_label="Voltage",
            x_min=GPU_FREQ_MIN,
            x_max=GPU_FREQ_MAX,
            y_min=GPU_VOLT_MIN,
            y_max=GPU_VOLT_MAX,
            x_step=25.0,
            y_step=5.0,
            x_unit="MHz",
            y_unit="mV",
            line_color="#a855f7",
            zones=[
                (650, 990, (0.12, 0.72, 0.42, 0.06)),
                (990, 1060, (0.95, 0.75, 0.15, 0.08)),
                (1060, 1130, (0.95, 0.25, 0.25, 0.12)),
            ],
            on_changed=self._on_curve_changed,
            height=290,
        )
        curve_card.append(self.vf_editor)

        # Quick curve point controls
        pt_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.pts_summary = Gtk.Label(label="", xalign=0.0, wrap=True)
        self.pts_summary.add_css_class("mono")
        self.pts_summary.set_hexpand(True)
        pt_bar.append(self.pts_summary)

        btn_uv_all = Gtk.Button(label="-15 mV All")
        btn_uv_all.set_tooltip_text("Shift entire V/F curve down by 15 mV")
        btn_uv_all.connect("clicked", lambda _b: self._shift_curve_mv(-15))
        pt_bar.append(btn_uv_all)

        btn_ov_all = Gtk.Button(label="+15 mV All")
        btn_ov_all.set_tooltip_text("Shift entire V/F curve up by 15 mV")
        btn_ov_all.connect("clicked", lambda _b: self._shift_curve_mv(15))
        pt_bar.append(btn_ov_all)

        btn_reset_curve = Gtk.Button(label="Default Curve")
        btn_reset_curve.connect("clicked", self._on_reset_curve)
        pt_bar.append(btn_reset_curve)
        curve_card.append(pt_bar)
        root.append(curve_card)

        # ---- Frequency & Thermal Sliders ----
        grp_main = Adw.PreferencesGroup(
            title="GPU Governor Frequency, Load &amp; Thermal Controls",
            description="Configured in /etc/cyan-skillfish-governor-smu/config.toml.",
        )
        root.append(grp_main)

        self.adj_min_mhz = Gtk.Adjustment(value=self._cfg["frequency-range"]["min"], lower=GPU_FREQ_MIN, upper=1500, step_increment=25, page_increment=100)
        self.adj_max_mhz = Gtk.Adjustment(value=self._cfg["frequency-range"]["max"], lower=1000, upper=GPU_FREQ_MAX, step_increment=25, page_increment=100)
        self.adj_load_lo = Gtk.Adjustment(value=self._cfg["load-target"]["lower"] * 100, lower=10, upper=85, step_increment=1, page_increment=5)
        self.adj_load_hi = Gtk.Adjustment(value=self._cfg["load-target"]["upper"] * 100, lower=20, upper=95, step_increment=1, page_increment=5)
        self.adj_throt = Gtk.Adjustment(value=self._cfg["temperature"]["throttling"], lower=65, upper=98, step_increment=1, page_increment=5)
        self.adj_recov = Gtk.Adjustment(value=self._cfg["temperature"]["throttling_recovery"], lower=55, upper=90, step_increment=1, page_increment=5)

        grp_main.add(self._slider_row("Min GPU Clock", "Idle / low-load clock floor", self.adj_min_mhz, lambda v: f"{v:.0f} MHz ({v/1000:.2f} GHz)"))
        grp_main.add(self._slider_row("Max GPU Clock", "Peak dynamic boost clock ceiling", self.adj_max_mhz, lambda v: f"{v:.0f} MHz ({v/1000:.2f} GHz)"))
        grp_main.add(self._slider_row("Target Load Lower", "Clock down below this GPU load", self.adj_load_lo, lambda v: f"{v:.0f}%"))
        grp_main.add(self._slider_row("Target Load Upper", "Boost up above this GPU load", self.adj_load_hi, lambda v: f"{v:.0f}%"))
        grp_main.add(self._slider_row("Throttle Temperature", "Begin reducing GPU clock above this temp", self.adj_throt, lambda v: f"{v:.0f} °C"))
        grp_main.add(self._slider_row("Recovery Temperature", "Resume full boosting once cooled below this temp", self.adj_recov, lambda v: f"{v:.0f} °C"))

        # ---- Advanced Timing / Ramp Expander ----
        exp = Adw.ExpanderRow(
            title="Advanced Governor Ramp &amp; Sampling Parameters",
            subtitle="Ramp rates, burst samples, down events, and intervals",
        )
        grp_adv = Adw.PreferencesGroup()
        grp_adv.add(exp)
        root.append(grp_adv)

        self.adj_ramp_norm = Gtk.Adjustment(value=self._cfg["timing"]["ramp-rates"]["normal"], lower=1, upper=25, step_increment=1)
        self.adj_ramp_burst = Gtk.Adjustment(value=self._cfg["timing"]["ramp-rates"]["burst"], lower=5, upper=200, step_increment=5)
        self.adj_burst_smp = Gtk.Adjustment(value=self._cfg["timing"]["burst-samples"], lower=5, upper=200, step_increment=5)
        self.adj_down_evt = Gtk.Adjustment(value=self._cfg["timing"]["down-events"], lower=1, upper=30, step_increment=1)
        self.adj_sample_us = Gtk.Adjustment(value=self._cfg["timing"]["intervals"]["sample"], lower=50, upper=2000, step_increment=50)
        self.adj_adjust_us = Gtk.Adjustment(value=self._cfg["timing"]["intervals"]["adjust"], lower=20000, upper=500000, step_increment=10000)

        self.sw_fix_freq = make_switch_row(
            title="Fix Sysfs GPU Frequency (fix-freq)",
            subtitle="Overlays true SMU GPU clock onto hwmon freq1_input (recommended on BC-250)",
        )
        self.sw_fix_freq.set_active(bool(self._cfg.get("gpu-usage", {}).get("fix-freq", True)))
        exp.add_row(self.sw_fix_freq.widget)

        exp.add_row(self._slider_row("Normal Ramp Rate", "MHz/step normal scaling", self.adj_ramp_norm, lambda v: f"{v:.0f}"))
        exp.add_row(self._slider_row("Burst Ramp Rate", "MHz/step fast burst boost", self.adj_ramp_burst, lambda v: f"{v:.0f}"))
        exp.add_row(self._slider_row("Burst Samples", "Consecutive high-load samples for burst", self.adj_burst_smp, lambda v: f"{v:.0f}"))
        exp.add_row(self._slider_row("Down Events", "Consecutive low-load intervals before stepping down", self.adj_down_evt, lambda v: f"{v:.0f}"))
        exp.add_row(self._slider_row("Sample Interval", "Polling period in microseconds", self.adj_sample_us, lambda v: f"{v:.0f} µs"))
        exp.add_row(self._slider_row("Adjust Interval", "Frequency adjust period in ms", self.adj_adjust_us, lambda v: f"{v/1000:.0f} ms"))

        # ---- Action Buttons ----
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_apply = Gtk.Button(label="Apply & Restart GPU Governor")
        btn_apply.add_css_class("suggested-action")
        btn_apply.connect("clicked", self._on_apply)
        btn_row.append(btn_apply)

        btn_reload = Gtk.Button(label="Reload from Disk")
        btn_reload.connect("clicked", lambda _b: self.load_from_dict(load_governor_config()))
        btn_row.append(btn_reload)
        root.append(btn_row)

        self._sync_curve_to_widget()

    def _slider_row(self, title: str, subtitle: str, adj: Gtk.Adjustment, fmt) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.set_valign(Gtk.Align.CENTER)
        scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj)
        scale.set_size_request(230, -1)
        scale.set_draw_value(False)
        lbl = Gtk.Label(xalign=1.0)
        lbl.add_css_class("mono")
        lbl.set_size_request(140, -1)

        def upd(*_a):
            lbl.set_text(fmt(adj.get_value()))

        adj.connect("value-changed", upd)
        upd()
        box.append(scale)
        box.append(lbl)
        row.add_suffix(box)
        return row

    def _sync_curve_to_widget(self) -> None:
        pts = [(p["frequency"], p["voltage"]) for p in self._cfg.get("safe-points", DEFAULT_GOVERNOR["safe-points"])]
        self.vf_editor.set_points(pts, notify=False)
        self._update_pts_summary(self.vf_editor.points)

    def _update_pts_summary(self, pts) -> None:
        s = "  |  ".join(f"{int(x)}MHz:{int(y)}mV" for x, y in pts)
        self.pts_summary.set_text(f"Safe-Points ({len(pts)}): {s}")

    def _on_curve_changed(self, pts) -> None:
        self._cfg["safe-points"] = [{"frequency": int(round(x)), "voltage": int(round(y))} for x, y in pts]
        self._update_pts_summary(pts)

    def _shift_curve_mv(self, delta_mv: int) -> None:
        pts = [
            (x, max(GPU_VOLT_MIN, min(GPU_VOLT_MAX, y + delta_mv)))
            for x, y in self.vf_editor.points
        ]
        self.vf_editor.set_points(pts, notify=True)

    def _on_reset_curve(self, _btn) -> None:
        pts = [(p["frequency"], p["voltage"]) for p in DEFAULT_GOVERNOR["safe-points"]]
        self.vf_editor.set_points(pts, notify=True)

    def get_config_dict(self) -> dict:
        c = copy.deepcopy(self._cfg)
        c["frequency-range"]["min"] = int(round(self.adj_min_mhz.get_value()))
        c["frequency-range"]["max"] = max(c["frequency-range"]["min"] + 100, int(round(self.adj_max_mhz.get_value())))
        lo = round(self.adj_load_lo.get_value() / 100.0, 2)
        hi = max(lo + 0.05, round(self.adj_load_hi.get_value() / 100.0, 2))
        c["load-target"]["lower"] = lo
        c["load-target"]["upper"] = min(0.98, hi)
        c["temperature"]["throttling"] = int(round(self.adj_throt.get_value()))
        c["temperature"]["throttling_recovery"] = min(c["temperature"]["throttling"] - 2, int(round(self.adj_recov.get_value())))
        c["timing"]["ramp-rates"]["normal"] = int(round(self.adj_ramp_norm.get_value()))
        c["timing"]["ramp-rates"]["burst"] = int(round(self.adj_ramp_burst.get_value()))
        c["timing"]["burst-samples"] = int(round(self.adj_burst_smp.get_value()))
        c["timing"]["down-events"] = int(round(self.adj_down_evt.get_value()))
        c["timing"]["intervals"]["sample"] = int(round(self.adj_sample_us.get_value()))
        c["timing"]["intervals"]["adjust"] = int(round(self.adj_adjust_us.get_value()))
        c["gpu-usage"]["fix-freq"] = self.sw_fix_freq.get_active()
        c["safe-points"] = [{"frequency": int(round(x)), "voltage": int(round(y))} for x, y in self.vf_editor.points]
        return c

    def load_from_dict(self, cfg: dict) -> None:
        self._cfg = copy.deepcopy(cfg)
        self.adj_min_mhz.set_value(cfg["frequency-range"]["min"])
        self.adj_max_mhz.set_value(cfg["frequency-range"]["max"])
        self.adj_load_lo.set_value(cfg["load-target"]["lower"] * 100.0)
        self.adj_load_hi.set_value(cfg["load-target"]["upper"] * 100.0)
        self.adj_throt.set_value(cfg["temperature"]["throttling"])
        self.adj_recov.set_value(cfg["temperature"]["throttling_recovery"])
        self.adj_ramp_norm.set_value(cfg["timing"]["ramp-rates"]["normal"])
        self.adj_ramp_burst.set_value(cfg["timing"]["ramp-rates"]["burst"])
        self.adj_burst_smp.set_value(cfg["timing"]["burst-samples"])
        self.adj_down_evt.set_value(cfg["timing"]["down-events"])
        self.adj_sample_us.set_value(cfg["timing"]["intervals"]["sample"])
        self.adj_adjust_us.set_value(cfg["timing"]["intervals"]["adjust"])
        self.sw_fix_freq.set_active(bool(cfg.get("gpu-usage", {}).get("fix-freq", True)))
        self._sync_curve_to_widget()

    def _on_apply(self, _btn) -> None:
        cfg = self.get_config_dict()
        self.app_win.show_toast("Saving GPU governor config & restarting service…")

        def worker():
            ok, out = run_privileged("apply-governor", cfg)
            self.app_win.safe_idle(self.app_win.show_toast, out.splitlines()[-1] if out else ("Done" if ok else "Failed"))

        threading.Thread(target=worker, daemon=True).start()

    def update_telemetry(self, snap: TelemetrySnapshot) -> None:
        mhz = snap.gpu_ghz * 1000.0 if snap.gpu_ghz is not None else None
        mv = snap.gpu_mv
        self.vf_editor.set_live_point(mhz, mv)
        g_pct = f"{snap.gpu_pct:.0f}%" if snap.gpu_pct is not None else "--%"
        g_ghz = f"{snap.gpu_ghz:.2f} GHz ({mhz:.0f} MHz)" if mhz is not None else "--"
        g_mv = f"{mv} mV" if mv is not None else "--"
        g_t = f"{snap.gpu_temp_c:.1f}°C" if snap.gpu_temp_c is not None else "--"
        g_w = f"{snap.gfx_power_w:.1f}W" if snap.gfx_power_w is not None else "--"
        self.live_lbl.set_text(f"Live GPU:  Load {g_pct}  |  Clock {g_ghz}  |  VDDGFX {g_mv}  |  Temp {g_t}  |  GFX Pwr {g_w}")
