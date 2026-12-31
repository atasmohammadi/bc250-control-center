"""Cooling & Interactive Draggable Fan PWM Curve tab."""

import copy
import threading
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ..configs import load_fan_curve_config
from ..constants import DEFAULT_FAN_CURVE, FAN_PWM_MAX_PCT, FAN_PWM_MIN_PCT, FAN_TEMP_MAX, FAN_TEMP_MIN
from ..helper import run_privileged
from ..provisioner import inspect_all_components
from ..telemetry import TelemetrySnapshot
from .compat import make_switch_row
from .graphs import InteractiveCurveEditor


class CoolingTab(Gtk.ScrolledWindow):
    def __init__(self, app_window):
        super().__init__()
        self.app_win = app_window
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self._cfg = load_fan_curve_config()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(16)
        root.set_margin_bottom(20)
        root.set_margin_start(18)
        root.set_margin_end(18)
        self.set_child(root)

        self.live_fan_lbl = Gtk.Label(label="Live Fan: --", xalign=0.0)
        self.live_fan_lbl.add_css_class("mono")
        root.append(self.live_fan_lbl)

        # ---- Interactive Fan Curve Canvas ----
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("chart-card")
        self.fan_editor = InteractiveCurveEditor(
            title="Dynamic PWM Fan Curve (max(CPU, GPU) °C vs Fan Duty %)",
            x_label="Temperature",
            y_label="Duty",
            x_min=FAN_TEMP_MIN,
            x_max=FAN_TEMP_MAX,
            y_min=FAN_PWM_MIN_PCT,
            y_max=FAN_PWM_MAX_PCT,
            x_step=1.0,
            y_step=5.0,
            x_unit="°C",
            y_unit="%",
            line_color="#22d3ee",
            zones=[
                (20, 50, (0.12, 0.72, 0.42, 0.05)),
                (50, 80, (0.20, 0.65, 0.95, 0.06)),
                (80, 100, (0.95, 0.55, 0.15, 0.08)),
            ],
            on_changed=self._on_curve_changed,
            height=275,
        )
        card.append(self.fan_editor)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.pts_lbl = Gtk.Label(label="", xalign=0.0, wrap=True)
        self.pts_lbl.add_css_class("mono")
        self.pts_lbl.set_hexpand(True)
        bar.append(self.pts_lbl)

        for name, pts in [
            ("Quiet", [(48, 30), (60, 45), (70, 65), (80, 100)]),
            ("Balanced", [(45, 35), (55, 55), (62, 75), (70, 100)]),
            ("Aggressive", [(40, 45), (50, 65), (58, 85), (65, 100)]),
        ]:
            b = Gtk.Button(label=name)
            b.connect("clicked", lambda _b, p=pts: self.fan_editor.set_points(p, notify=True))
            bar.append(b)
        card.append(bar)
        root.append(card)

        # ---- Curve Timing & Safety Parameters ----
        grp = Adw.PreferencesGroup(
            title="Fan Daemon Settings (/etc/bc250-fan-curve.json)",
            description="Controls onboard nct6686/nct6687 PWM headers via /usr/local/sbin/bc250-fan-curve.py with 100% exit failsafe.",
        )
        root.append(grp)

        self.row_svc_status = Adw.ActionRow(
            title="bc250-fan-curve.service Status",
            subtitle="Checking systemd service and nct6687 driver…",
        )
        self.badge_fan_svc = Gtk.Label(label="…")
        self.badge_fan_svc.add_css_class("badge-info")
        self.badge_fan_svc.set_valign(Gtk.Align.CENTER)
        self.row_svc_status.add_suffix(self.badge_fan_svc)
        grp.add(self.row_svc_status)

        self.sw_fan_boot = make_switch_row(
            title="Enable Dynamic Fan Curve on Boot",
            subtitle="Run bc250-fan-curve.service automatically at startup",
        )
        self.sw_fan_boot.set_active(True)
        grp.add(self.sw_fan_boot.widget)

        self.adj_hyst = Gtk.Adjustment(value=self._cfg.get("hysteresis_c", 2.0), lower=0.5, upper=8.0, step_increment=0.5)
        self.adj_poll = Gtk.Adjustment(value=self._cfg.get("poll_seconds", 1.5), lower=0.5, upper=5.0, step_increment=0.25)
        self.adj_emerg = Gtk.Adjustment(value=self._cfg.get("emergency_temp_c", 88.0), lower=75.0, upper=95.0, step_increment=1.0)
        grp.add(self._slider_row("Temperature Hysteresis", "Prevents rapid fan speed oscillation when cooling down", self.adj_hyst, lambda v: f"{v:.1f} °C"))
        grp.add(self._slider_row("Poll Interval", "How often CPU &amp; GPU temperatures are sampled", self.adj_poll, lambda v: f"{v:.2f} s"))
        grp.add(self._slider_row("Emergency 100% Override Temp", "Forces 100% fan duty immediately above this temperature", self.adj_emerg, lambda v: f"{v:.0f} °C"))

        row_ch = Adw.ActionRow(
            title="PWM Channels",
            subtitle="Leave blank for Auto (PWM2 + all spinning fans), or enter channels e.g. 2 or 1,2",
        )
        self.entry_channels = Gtk.Entry()
        self.entry_channels.set_placeholder_text("Auto (PWM2 + spinning)")
        self.entry_channels.set_size_request(190, -1)
        self.entry_channels.set_valign(Gtk.Align.CENTER)
        if self._cfg.get("pwm_channels"):
            self.entry_channels.set_text(",".join(str(c) for c in self._cfg["pwm_channels"]))
        row_ch.add_suffix(self.entry_channels)
        grp.add(row_ch)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_apply = Gtk.Button(label="Apply & Restart Fan Curve Service")
        btn_apply.add_css_class("suggested-action")
        btn_apply.connect("clicked", self._on_apply_curve)
        btn_row.append(btn_apply)

        btn_install_fan = Gtk.Button(label="Install / Repair Fan Script & nct6687")
        btn_install_fan.connect("clicked", self._on_reinstall_fan)
        btn_row.append(btn_install_fan)

        btn_reload = Gtk.Button(label="Reload from Disk")
        btn_reload.connect("clicked", lambda _b: self.load_from_dict(load_fan_curve_config()))
        btn_row.append(btn_reload)
        root.append(btn_row)

        self._refresh_fan_service_status()

        # ---- Temporary Manual Fan Override ----
        grp_man = Adw.PreferencesGroup(
            title="Manual Fan Speed Override (Testing / Benchmarking)",
            description="Temporarily stops the auto curve daemon and locks fan duty to a fixed percentage.",
        )
        root.append(grp_man)

        self.adj_manual = Gtk.Adjustment(value=80, lower=25, upper=100, step_increment=5)
        grp_man.add(self._slider_row("Manual Fan Duty", "Hold fans at fixed speed during noise/thermal testing", self.adj_manual, lambda v: f"{v:.0f}%"))

        man_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_set_man = Gtk.Button(label="Lock Manual Speed")
        btn_set_man.connect("clicked", lambda _b: self._set_manual("manual"))
        man_btns.append(btn_set_man)

        btn_max_fan = Gtk.Button(label="Max 100% Cooling")
        btn_max_fan.connect("clicked", self._on_max_fan)
        man_btns.append(btn_max_fan)

        btn_auto = Gtk.Button(label="Resume Auto Fan Curve")
        btn_auto.add_css_class("suggested-action")
        btn_auto.connect("clicked", lambda _b: self._set_manual("auto"))
        man_btns.append(btn_auto)
        root.append(man_btns)

        self._sync_to_editor()

    def _slider_row(self, title: str, subtitle: str, adj: Gtk.Adjustment, fmt) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.set_valign(Gtk.Align.CENTER)
        scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj)
        scale.set_size_request(230, -1)
        scale.set_draw_value(False)
        lbl = Gtk.Label(xalign=1.0)
        lbl.add_css_class("mono")
        lbl.set_size_request(90, -1)

        def upd(*_a):
            lbl.set_text(fmt(adj.get_value()))

        adj.connect("value-changed", upd)
        upd()
        box.append(scale)
        box.append(lbl)
        row.add_suffix(box)
        return row

    def _sync_to_editor(self) -> None:
        pts = [(p["temp"], round(p["pwm"] * 100.0 / 255.0)) for p in self._cfg.get("curve", DEFAULT_FAN_CURVE["curve"])]
        self.fan_editor.set_points(pts, notify=False)
        self._update_pts_label(self.fan_editor.points)

    def _update_pts_label(self, pts) -> None:
        s = "  |  ".join(f"{t:.0f}°C→{pct:.0f}%" for t, pct in pts)
        self.pts_lbl.set_text(f"Curve ({len(pts)} pts): {s}")

    def _on_curve_changed(self, pts) -> None:
        self._cfg["curve"] = [{"temp": round(t, 1), "pwm": int(round(pct * 255.0 / 100.0))} for t, pct in pts]
        self._update_pts_label(pts)

    def get_config_dict(self) -> dict:
        raw_ch = [c.strip() for c in self.entry_channels.get_text().split(",") if c.strip().isdigit()]
        return {
            "poll_seconds": round(self.adj_poll.get_value(), 2),
            "hysteresis_c": round(self.adj_hyst.get_value(), 1),
            "emergency_temp_c": round(self.adj_emerg.get_value(), 1),
            "pwm_channels": raw_ch,
            "enable_service": self.sw_fan_boot.get_active(),
            "curve": [
                {"temp": round(t, 1), "pwm": max(51, min(255, int(round(pct * 255.0 / 100.0))))}
                for t, pct in self.fan_editor.points
            ],
        }

    def load_from_dict(self, cfg: dict) -> None:
        self._cfg = copy.deepcopy(cfg)
        self.adj_hyst.set_value(cfg.get("hysteresis_c", 2.0))
        self.adj_poll.set_value(cfg.get("poll_seconds", 1.5))
        self.adj_emerg.set_value(cfg.get("emergency_temp_c", 88.0))
        self.entry_channels.set_text(",".join(str(c) for c in cfg.get("pwm_channels", [])))
        self._sync_to_editor()

    def _refresh_fan_service_status(self) -> None:
        def worker():
            for comp in inspect_all_components():
                if comp.key == "fan_curve":
                    self.app_win.safe_idle(self._apply_service_status, comp)
                    break

        threading.Thread(target=worker, daemon=True).start()

    def _apply_service_status(self, comp) -> None:
        self.row_svc_status.set_subtitle(GLib.markup_escape_text(comp.details))
        self.badge_fan_svc.set_text(f"{comp.active}/{comp.enabled}")
        for cls in ("badge-ok", "badge-warn", "badge-err", "badge-info"):
            self.badge_fan_svc.remove_css_class(cls)
        self.badge_fan_svc.add_css_class("badge-ok" if comp.active == "active" else "badge-warn")
        self.sw_fan_boot.set_active(comp.enabled == "enabled")

    def _on_apply_curve(self, _btn) -> None:
        cfg = self.get_config_dict()
        self.app_win.show_toast("Saving fan curve & restarting service…")

        def worker():
            ok, out = run_privileged("apply-fan", cfg)
            self.app_win.safe_idle(self.app_win.show_toast, out.splitlines()[-1] if out else ("Done" if ok else "Failed"))
            self._refresh_fan_service_status()

        threading.Thread(target=worker, daemon=True).start()

    def _on_reinstall_fan(self, _btn) -> None:
        cfg = self.get_config_dict()
        cfg["reinstall_script"] = True
        cfg["provision_driver"] = True
        self.app_win.show_toast("Installing fan curve script & nct6687 driver config…")

        def worker():
            ok, out = run_privileged("apply-fan", cfg)
            self.app_win.safe_idle(self.app_win.show_toast, out.splitlines()[-1] if out else ("Done" if ok else "Failed"))
            self._refresh_fan_service_status()

        threading.Thread(target=worker, daemon=True).start()

    def _on_max_fan(self, _btn) -> None:
        self.adj_manual.set_value(100)
        self._set_manual("manual")

    def _set_manual(self, mode: str) -> None:
        pct = self.adj_manual.get_value()
        self.app_win.show_toast("Updating fan speed…")

        def worker():
            ok, out = run_privileged("manual-fan", {"mode": mode, "pct": pct})
            self.app_win.safe_idle(self.app_win.show_toast, out.splitlines()[-1] if out else ("Done" if ok else "Failed"))

        threading.Thread(target=worker, daemon=True).start()

    def update_telemetry(self, snap: TelemetrySnapshot) -> None:
        temps = [t for t in (snap.cpu_temp_c, snap.gpu_temp_c) if t is not None]
        max_t = max(temps) if temps else None
        self.fan_editor.set_live_point(max_t, snap.fan_pwm_pct)
        ch_str = "  ".join(f"Fan{k}: {v} RPM" for k, v in snap.fan_channels.items()) or "No spinning fan RPM detected"
        pwm_s = f"{snap.fan_pwm_pct:.0f}%" if snap.fan_pwm_pct is not None else "--%"
        t_s = f"{max_t:.1f}°C" if max_t is not None else "--"
        self.live_fan_lbl.set_text(f"Control Temp (max CPU/GPU): {t_s}  |  Duty: {pwm_s}  |  {ch_str}")
