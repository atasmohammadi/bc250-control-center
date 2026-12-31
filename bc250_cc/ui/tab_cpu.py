"""CPU Overclock, Undervolt (F-VID Curve Scale), Per-Core Clocks, and 8-Core Cold-Boot Unlock tab."""

import os
import threading
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ..configs import load_smu_oc_config
from ..constants import (
    CPU_FREQ_MAX,
    CPU_FREQ_MIN,
    CPU_SCALE_MAX,
    CPU_SCALE_MIN,
    CPU_TEMP_MAX,
    CPU_TEMP_MIN,
    CPU_VID_SAFE_MAX_MV,
    CPU_VID_WARN_MV,
)
from ..helper import run_privileged
from ..provisioner import inspect_all_components
from ..telemetry import TelemetrySnapshot
from .compat import make_switch_row, show_dialog
from .graphs import PerCoreBarChart


class CpuTab(Gtk.ScrolledWindow):
    def __init__(self, app_window):
        super().__init__()
        self.app_win = app_window
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(16)
        root.set_margin_bottom(20)
        root.set_margin_start(18)
        root.set_margin_end(18)
        self.set_child(root)

        # ---- Voltage Safety Banner ----
        banner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        banner.add_css_class("warn-banner")
        b_title = Gtk.Label(
            label="⚠ BC-250 CPU Overclock & Undervolt Safety Guard",
            xalign=0.0,
        )
        b_title.add_css_class("heading")
        b_body = Gtk.Label(
            label=(
                "Never exceed 1325 mV CPU Core Voltage (VID). On BC-250, raising boost frequency above 3500 MHz "
                "without applying a negative F-VID curve scale (undervolt) can push VID past safe limits. "
                "Recommended starting point: 3700 MHz @ Scale -14, Max Temp 90°C."
            ),
            xalign=0.0,
            wrap=True,
        )
        banner.append(b_title)
        banner.append(b_body)
        root.append(banner)

        # ---- Live Per-Core Effective Clocks ----
        core_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        core_card.add_css_class("chart-card")
        self.live_cpu_line = Gtk.Label(label="Live: --", xalign=0.0)
        self.live_cpu_line.add_css_class("mono")
        self.core_chart = PerCoreBarChart(height=135)
        core_card.append(self.live_cpu_line)
        core_card.append(self.core_chart)
        root.append(core_card)

        # ---- Sliders Group ----
        cfg = load_smu_oc_config()

        grp = Adw.PreferencesGroup(
            title="CPU SMU Overclock &amp; Undervolt (/etc/bc250-smu-oc.conf)",
            description="Applied live via SMU Queue 3 (0x8F boost clock, 0x50 F-VID curve scale, 0x8B/0x8C TJmax).",
        )
        root.append(grp)

        # Frequency slider
        self.freq_adj = Gtk.Adjustment(value=cfg["frequency"], lower=CPU_FREQ_MIN, upper=CPU_FREQ_MAX, step_increment=25, page_increment=100)
        self.freq_val_lbl = Gtk.Label()
        self.freq_val_lbl.add_css_class("mono")
        grp.add(self._slider_row("Max Boost Frequency", "Target peak CPU boost clock (3.50 – 4.50 GHz)", self.freq_adj, self.freq_val_lbl, lambda v: f"{int(round(v))} MHz ({round(v)/1000:.2f} GHz)"))

        # F-VID Scale slider
        self.scale_adj = Gtk.Adjustment(value=cfg["scale"], lower=CPU_SCALE_MIN, upper=CPU_SCALE_MAX, step_increment=1, page_increment=5)
        self.scale_val_lbl = Gtk.Label()
        self.scale_val_lbl.add_css_class("mono")
        grp.add(self._slider_row("F-VID Curve Scale (Undervolt)", "More negative = lower voltage &amp; heat (e.g. -14 to -20)", self.scale_adj, self.scale_val_lbl, lambda v: f"{int(round(v))}"))

        # Max Temp slider
        self.temp_adj = Gtk.Adjustment(value=cfg["max_temperature"], lower=CPU_TEMP_MIN, upper=CPU_TEMP_MAX, step_increment=1, page_increment=5)
        self.temp_val_lbl = Gtk.Label()
        self.temp_val_lbl.add_css_class("mono")
        grp.add(self._slider_row("Thermal Limit (TJmax)", "SMU CPU/GPU throttle temperature ceiling (90°C recommended)", self.temp_adj, self.temp_val_lbl, lambda v: f"{int(round(v))} °C"))

        # Safety acknowledgment for high freq + zero scale
        self.risk_check = Gtk.CheckButton(label="Override zero-undervolt safety block (not recommended above 3500 MHz)")
        root.append(self.risk_check)

        # Action Buttons
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.btn_apply_live = Gtk.Button(label="Apply Live Only (Test)")
        self.btn_apply_live.connect("clicked", lambda _b: self._apply_cpu(persist=False))
        btn_row.append(self.btn_apply_live)

        self.btn_apply_persist = Gtk.Button(label="Apply & Save for Boot")
        self.btn_apply_persist.add_css_class("suggested-action")
        self.btn_apply_persist.connect("clicked", lambda _b: self._apply_cpu(persist=True))
        btn_row.append(self.btn_apply_persist)

        btn_reload = Gtk.Button(label="Reload from Disk")
        btn_reload.connect("clicked", lambda _b: self.load_from_dict(load_smu_oc_config()))
        btn_row.append(btn_reload)
        root.append(btn_row)

        # ---- Cold-Boot 8-Core CPU Unlock Section ----
        grp8 = Adw.PreferencesGroup(
            title="8-Core / 16-Thread Cold-Boot Unlock (bc250-8core-unlock.service)",
            description="Writes SMU core presence mask 0x77 → 0xFF and performs a single warm reboot on cold power-on (180s boot-loop guard).",
        )
        root.append(grp8)

        threads = os.cpu_count() or 0
        self.row_8c_status = Adw.ActionRow(
            title="Current CPU Core State",
            subtitle=f"{threads // 2} Cores / {threads} Threads detected ({'8-Core UNLOCKED' if threads >= 16 else 'Stock 6-Core'})",
        )
        self.badge_8c = Gtk.Label(label="8c/16t ACTIVE" if threads >= 16 else "6c/12t STOCK")
        self.badge_8c.add_css_class("badge-ok" if threads >= 16 else "badge-warn")
        self.badge_8c.set_valign(Gtk.Align.CENTER)
        self.row_8c_status.add_suffix(self.badge_8c)
        grp8.add(self.row_8c_status)

        self.sw_8c_auto = make_switch_row(
            title="Auto-Unlock on Cold Boot",
            subtitle="Enable bc250-8core-unlock.service to automatically write 0xFF and warm-reboot after cold power loss",
        )
        self.sw_8c_force = make_switch_row(
            title="Pass Force Flag (-f)",
            subtitle="Allow unlocking even if factory presence mask is not 0x77 (at your own risk)",
        )
        self.sw_8c_force.set_active(False)

        # Load current 8-core service state off the GTK main thread
        def _load_8c_state():
            for comp in inspect_all_components():
                if comp.key == "8core":
                    self.app_win.safe_idle(self.sw_8c_auto.set_active, comp.enabled == "enabled")
                    break

        threading.Thread(target=_load_8c_state, daemon=True).start()

        grp8.add(self.sw_8c_auto.widget)
        grp8.add(self.sw_8c_force.widget)

        row_8c_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_save_8c = Gtk.Button(label="Save 8-Core Boot Service Setting")
        btn_save_8c.connect("clicked", self._on_save_8core_service)
        row_8c_btns.append(btn_save_8c)

        btn_unlock_now = Gtk.Button(label="Unlock 8 Cores Now & Reboot…")
        btn_unlock_now.add_css_class("destructive-action")
        btn_unlock_now.connect("clicked", self._on_unlock_now)
        row_8c_btns.append(btn_unlock_now)
        root.append(row_8c_btns)

    def _slider_row(self, title: str, subtitle: str, adj: Gtk.Adjustment, val_lbl: Gtk.Label, fmt) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.set_valign(Gtk.Align.CENTER)
        scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj)
        scale.set_size_request(240, -1)
        scale.set_draw_value(False)
        val_lbl.set_size_request(145, -1)
        val_lbl.set_xalign(1.0)

        def update_lbl(*_a):
            val_lbl.set_text(fmt(adj.get_value()))

        adj.connect("value-changed", update_lbl)
        update_lbl()
        box.append(scale)
        box.append(val_lbl)
        row.add_suffix(box)
        return row

    def get_config_dict(self) -> dict:
        return {
            "frequency": int(round(self.freq_adj.get_value())),
            "scale": int(round(self.scale_adj.get_value())),
            "max_temperature": int(round(self.temp_adj.get_value())),
        }

    def load_from_dict(self, cfg: dict) -> None:
        self.freq_adj.set_value(cfg.get("frequency", 3700))
        self.scale_adj.set_value(cfg.get("scale", -14))
        self.temp_adj.set_value(cfg.get("max_temperature", 90))

    def _apply_cpu(self, persist: bool) -> None:
        cfg = self.get_config_dict()
        if cfg["frequency"] > 3500 and cfg["scale"] == 0 and not self.risk_check.get_active():
            self.app_win.show_toast("Blocked: Set negative F-VID scale (undervolt) when overclocking above 3500 MHz!")
            return
        cfg["persist"] = persist
        self._run_bg("apply-cpu", cfg)

    def _on_save_8core_service(self, _btn) -> None:
        self._run_bg(
            "configure-8core-service",
            {"enabled": self.sw_8c_auto.get_active(), "force": self.sw_8c_force.get_active()},
        )

    def _on_unlock_now(self, _btn) -> None:
        def on_resp(resp: str):
            if resp in ("write_only", "reboot"):
                self._run_bg(
                    "unlock-8core",
                    {"force": self.sw_8c_force.get_active(), "reboot": resp == "reboot"},
                )

        show_dialog(
            parent=self.app_win,
            heading="Unlock 8 CPU Cores & Warm Reboot?",
            body="This writes SMU core mask 0xFF and immediately triggers a warm reboot so AGESA brings up all 8 cores (16 threads).",
            responses=[
                ("cancel", "Cancel", None),
                ("write_only", "Write Mask Only", None),
                ("reboot", "Unlock & Reboot Now", "destructive"),
            ],
            on_response=on_resp,
        )

    def _run_bg(self, action: str, payload: dict) -> None:
        self.app_win.show_toast(f"Applying {action}…")

        def worker():
            ok, out = run_privileged(action, payload)
            self.app_win.safe_idle(self.app_win.show_toast, out.splitlines()[-1] if out else ("Done" if ok else "Failed"))

        threading.Thread(target=worker, daemon=True).start()

    def update_telemetry(self, snap: TelemetrySnapshot) -> None:
        t_s = f"{snap.cpu_temp_c:.1f}°C" if snap.cpu_temp_c is not None else "--"
        mv_s = f"{snap.cpu_mv} mV" if snap.cpu_mv is not None else "--"
        warn = ""
        if snap.cpu_mv is not None and snap.cpu_mv > CPU_VID_SAFE_MAX_MV:
            warn = "  [DANGER: VID > 1325 mV!]"
        elif snap.cpu_mv is not None and snap.cpu_mv > CPU_VID_WARN_MV:
            warn = "  [WARN: High VID]"
        self.live_cpu_line.set_text(
            f"Peak: {snap.cpu_max_ghz:.2f} GHz  |  Avg: {snap.cpu_avg_ghz:.2f} GHz  |  "
            f"Target: {snap.cpu_target_ghz:.2f} GHz  |  Stretch: {snap.clock_stretch_pct:.1f}%  |  "
            f"Temp: {t_s}  |  VID: {mv_s}{warn}"
        )
        self.core_chart.update_cores(snap.core_eff_mhz, snap.core_target_mhz)
