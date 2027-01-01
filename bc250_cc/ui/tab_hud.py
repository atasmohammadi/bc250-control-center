"""Always-On Wayland Overlay HUD customization, live preview, and user service control tab."""

from __future__ import annotations

import copy
import subprocess
import threading
from typing import Dict, Optional
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ..configs import load_hud_config, sanitize_hud_config, save_hud_config
from ..constants import DEFAULT_HUD_CONFIG, USER_HUD_CONF, USER_HUD_SCRIPT
from ..provisioner import inspect_all_components, provision_user_hud, systemctl_bin
from ..telemetry import TelemetrySnapshot
from .compat import CompatSwitchRow, make_switch_row


_POSITIONS = [
    ("top-right", "Top Right"),
    ("top-left", "Top Left"),
    ("bottom-right", "Bottom Right"),
    ("bottom-left", "Bottom Left"),
]

_COLOR_PRESETS = [
    ("White", "#eef2f7"),
    ("Sky", "#7dd3fc"),
    ("Mint", "#5eeea0"),
    ("Amber", "#ffd866"),
    ("Rose", "#fda4af"),
]

_METRIC_ROWS = [
    ("show_fps", "Presented FPS", "Zero-injection DRM KMS vblank flip counter"),
    ("show_cpu_pct", "CPU Utilization (%)", "Total CPU busy percentage across all threads"),
    ("show_cpu_ghz", "CPU Clock (GHz)", "Peak active CPU frequency in GHz"),
    ("show_cpu_temp", "CPU Temperature (°C)", "k10temp Tctl package temperature"),
    ("show_gpu_pct", "GPU Utilization (%)", "RDNA 2 GFX engine busy percentage"),
    ("show_gpu_ghz", "GPU Clock (GHz)", "True un-halved GFXCLK frequency in GHz"),
    ("show_gpu_temp", "GPU Temperature (°C)", "amdgpu die temperature"),
    ("show_vram", "GPU VRAM Usage (GiB)", "Dedicated UMA carveout + dynamic GTT GPU memory"),
    ("show_vram_temp", "VRAM Temperature (°C, Auto-Detect)", "Displays GDDR6 temp automatically when bc250-memory-dkms or amdgpu mem sensor is present"),
    ("show_ram", "System RAM Usage (GiB)", "OS &amp; CPU memory excluding GPU GTT"),
    ("show_mem", "Total Unified Memory (GiB)", "Combined VRAM + System RAM used"),
    ("show_mem_pct", "Total Memory Percentage (%)", "Percentage of usable 16 GB unified GDDR6 pool"),
    ("show_vrm_temp", "VRM MOS Temperature (°C)", "Onboard nct6686/nct6687 VRM MOSFET thermistor readout"),
    ("show_soc_temp", "SoC Temperature (°C)", "AMD APU SoC die temperature from gpu_metrics"),
    ("show_fan_pct", "Fan PWM Speed (%)", "Onboard nct6686/nct6687 fan duty percentage"),
    ("show_fan_rpm", "Fan Speed (RPM)", "Spinning fan tachometer readout (e.g. 2350R)"),
    ("show_power", "Socket Power (W)", "Total APU package power draw in Watts"),
]


class HudTab(Gtk.ScrolledWindow):
    def __init__(self, app_window):
        super().__init__()
        self.app_win = app_window
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self._cfg = load_hud_config()
        self._last_saved_pos = self._cfg["position"]
        self._last_snap: Optional[TelemetrySnapshot] = None
        self._loading = False
        self._service_active = False

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(16)
        root.set_margin_bottom(20)
        root.set_margin_start(18)
        root.set_margin_end(18)
        self.set_child(root)

        # ---- Live Preview Card ----
        prev_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        prev_card.add_css_class("chart-card")

        prev_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        prev_title = Gtk.Label(label="LIVE OVERLAY HUD PREVIEW", xalign=0.0)
        prev_title.add_css_class("stat-title")
        prev_title.set_hexpand(True)
        prev_hdr.append(prev_title)

        self.prev_meta = Gtk.Label(label="", xalign=1.0)
        self.prev_meta.add_css_class("stat-sub")
        prev_hdr.append(self.prev_meta)
        prev_card.append(prev_hdr)

        self.preview_stage = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.preview_stage.set_size_request(-1, 52)
        self.preview_stage.set_margin_top(4)
        self.preview_stage.set_margin_bottom(4)

        self.preview_pill_box = Gtk.Box()
        self.preview_pill_box.set_valign(Gtk.Align.CENTER)
        self.preview_pill_box.set_name("hud-preview-box")
        self.preview_label = Gtk.Label(label="FPS -- | CPU --% --GHz --°C | GPU --% --GHz --°C | FAN --% | PWR --W")
        self.preview_label.set_name("hud-preview-label")
        self.preview_label.set_wrap(True)
        self.preview_label.set_xalign(0.0)
        self.preview_pill_box.append(self.preview_label)
        self.preview_stage.append(self.preview_pill_box)
        prev_card.append(self.preview_stage)

        self._preview_css = Gtk.CssProvider()
        self.preview_pill_box.get_style_context().add_provider(
            self._preview_css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.preview_label.get_style_context().add_provider(
            self._preview_css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        root.append(prev_card)

        # ---- Service Status & Actions ----
        svc_grp = Adw.PreferencesGroup(
            title="Always-On Wayland HUD Service (bc250-hud.service)",
            description=GLib.markup_escape_text(
                f"Lightweight click-through wlr-layer-shell overlay ({USER_HUD_SCRIPT}) configured by {USER_HUD_CONF}."
            ),
        )
        root.append(svc_grp)

        self.row_status = Adw.ActionRow(
            title="User Service Status",
            subtitle="Checking systemd --user bc250-hud.service…",
        )
        self.badge_svc = Gtk.Label(label="…")
        self.badge_svc.add_css_class("badge-info")
        self.badge_svc.set_valign(Gtk.Align.CENTER)
        self.row_status.add_suffix(self.badge_svc)
        svc_grp.add(self.row_status)

        self.sw_autostart = make_switch_row(
            title="Enable HUD Automatically on Login",
            subtitle="Keep bc250-hud.service enabled in your graphical Wayland session",
        )
        self.sw_autostart.set_active(True)
        svc_grp.add(self.sw_autostart.widget)

        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_apply = Gtk.Button(label="Save & Apply Live")
        btn_apply.add_css_class("suggested-action")
        btn_apply.connect("clicked", self._on_save_apply)
        action_bar.append(btn_apply)

        btn_install = Gtk.Button(label="Install / Update HUD & Service")
        btn_install.connect("clicked", self._on_install_hud)
        action_bar.append(btn_install)

        btn_restart = Gtk.Button(label="Restart HUD")
        btn_restart.connect("clicked", lambda _b: self._svc_action("restart"))
        action_bar.append(btn_restart)

        btn_stop = Gtk.Button(label="Stop HUD")
        btn_stop.connect("clicked", lambda _b: self._svc_action("stop"))
        action_bar.append(btn_stop)

        btn_reset = Gtk.Button(label="Reset Defaults")
        btn_reset.connect("clicked", self._on_reset_defaults)
        action_bar.append(btn_reset)
        root.append(action_bar)

        # ---- Position & Appearance ----
        style_grp = Adw.PreferencesGroup(
            title="Position &amp; Appearance",
            description="Changes preview immediately above; click Save &amp; Apply Live to push them to your desktop HUD.",
        )
        root.append(style_grp)

        row_pos = Adw.ActionRow(
            title="Screen Corner",
            subtitle="Anchor corner on your primary Wayland display",
        )
        self.pos_dropdown = Gtk.DropDown.new_from_strings([lbl for _, lbl in _POSITIONS])
        self.pos_dropdown.set_valign(Gtk.Align.CENTER)
        self.pos_dropdown.connect("notify::selected", self._on_control_changed)
        row_pos.add_suffix(self.pos_dropdown)
        style_grp.add(row_pos)

        self.adj_mx = Gtk.Adjustment(value=self._cfg["margin_x"], lower=0, upper=128, step_increment=2)
        self.adj_my = Gtk.Adjustment(value=self._cfg["margin_y"], lower=0, upper=128, step_increment=2)
        self.adj_font = Gtk.Adjustment(value=self._cfg["font_size"], lower=7, upper=20, step_increment=1)
        self.adj_opacity = Gtk.Adjustment(value=round(self._cfg["opacity"] * 100), lower=0, upper=100, step_increment=2)
        self.adj_radius = Gtk.Adjustment(value=self._cfg["border_radius"], lower=0, upper=20, step_increment=1)
        self.adj_interval = Gtk.Adjustment(value=self._cfg["update_ms"], lower=250, upper=3000, step_increment=250)

        style_grp.add(self._slider_row("Horizontal Margin", "Distance from the left or right screen edge", self.adj_mx, lambda v: f"{v:.0f} px"))
        style_grp.add(self._slider_row("Vertical Margin", "Distance from the top or bottom screen edge", self.adj_my, lambda v: f"{v:.0f} px"))
        style_grp.add(self._slider_row("Font Size", "Monospace text size inside the overlay bar", self.adj_font, lambda v: f"{v:.0f} px"))
        style_grp.add(self._slider_row("Background Opacity", "Translucency of the dark HUD backdrop", self.adj_opacity, lambda v: f"{v:.0f}%"))
        style_grp.add(self._slider_row("Corner Radius", "Roundness of the overlay box corners", self.adj_radius, lambda v: f"{v:.0f} px"))
        style_grp.add(self._slider_row("Refresh Interval", "How frequently metrics refresh on screen", self.adj_interval, lambda v: f"{v:.0f} ms"))

        row_col = Adw.ActionRow(
            title="Text Color",
            subtitle="Hex color (#RRGGBB) or pick a preset",
        )
        col_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        col_box.set_valign(Gtk.Align.CENTER)
        for cname, chex in _COLOR_PRESETS:
            b = Gtk.Button(label=cname)
            b.add_css_class("flat")
            b.set_tooltip_text(chex)
            b.connect("clicked", self._on_pick_color, chex)
            col_box.append(b)
        self.entry_color = Gtk.Entry()
        self.entry_color.set_width_chars(9)
        self.entry_color.set_max_length(7)
        self.entry_color.add_css_class("mono")
        self.entry_color.connect("changed", self._on_control_changed)
        col_box.append(self.entry_color)
        row_col.add_suffix(col_box)
        style_grp.add(row_col)

        # ---- Displayed Metrics ----
        metrics_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        m_lbl = Gtk.Label(label="Displayed Metrics", xalign=0.0)
        m_lbl.add_css_class("title-3")
        m_lbl.set_hexpand(True)
        metrics_hdr.append(m_lbl)

        for plabel, preset in [
            ("Default", None),
            ("Gaming Minimal", {
                "show_fps": True, "show_cpu_pct": True, "show_cpu_ghz": False, "show_cpu_temp": True,
                "show_gpu_pct": True, "show_gpu_ghz": True, "show_gpu_temp": True,
                "show_vram": False, "show_vram_temp": True, "show_ram": False, "show_mem": True, "show_mem_pct": True,
                "show_vrm_temp": False, "show_soc_temp": False,
                "show_fan_pct": True, "show_fan_rpm": False, "show_power": True,
            }),
            ("All Metrics", {k: True for k, _, _ in _METRIC_ROWS}),
        ]:
            b = Gtk.Button(label=plabel)
            b.connect("clicked", self._on_metric_preset, preset)
            metrics_hdr.append(b)
        root.append(metrics_hdr)

        metrics_grp = Adw.PreferencesGroup(
            description="Toggle any telemetry field on or off. Fan PWM % is enabled by default.",
        )
        root.append(metrics_grp)

        self._metric_switches: Dict[str, CompatSwitchRow] = {}
        for key, title, subtitle in _METRIC_ROWS:
            sw = make_switch_row(title=title, subtitle=subtitle)
            sw.connect_active(self._on_control_changed)
            metrics_grp.add(sw.widget)
            self._metric_switches[key] = sw

        self._load_into_widgets(self._cfg)
        self._refresh_service_status()

    def _slider_row(self, title: str, subtitle: str, adj: Gtk.Adjustment, fmt) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.set_valign(Gtk.Align.CENTER)
        scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj)
        scale.set_size_request(220, -1)
        scale.set_draw_value(False)
        lbl = Gtk.Label(xalign=1.0)
        lbl.add_css_class("mono")
        lbl.set_size_request(74, -1)

        def upd(*_a):
            lbl.set_text(fmt(adj.get_value()))
            self._on_control_changed()

        adj.connect("value-changed", upd)
        lbl.set_text(fmt(adj.get_value()))
        box.append(scale)
        box.append(lbl)
        row.add_suffix(box)
        return row

    def _load_into_widgets(self, cfg: dict) -> None:
        self._loading = True
        try:
            clean = sanitize_hud_config(cfg)
            self._cfg = clean
            pos_keys = [k for k, _ in _POSITIONS]
            self.pos_dropdown.set_selected(pos_keys.index(clean["position"]) if clean["position"] in pos_keys else 0)
            self.adj_mx.set_value(clean["margin_x"])
            self.adj_my.set_value(clean["margin_y"])
            self.adj_font.set_value(clean["font_size"])
            self.adj_opacity.set_value(round(clean["opacity"] * 100))
            self.adj_radius.set_value(clean["border_radius"])
            self.adj_interval.set_value(clean["update_ms"])
            self.entry_color.set_text(clean["text_color"])
            for k, sw in self._metric_switches.items():
                sw.set_active(bool(clean.get(k, DEFAULT_HUD_CONFIG[k])))
        finally:
            self._loading = False
        self._update_preview()

    def get_config_dict(self) -> dict:
        sel = self.pos_dropdown.get_selected()
        pos = _POSITIONS[sel][0] if 0 <= sel < len(_POSITIONS) else "top-right"
        raw: Dict[str, object] = {
            "position": pos,
            "margin_x": int(round(self.adj_mx.get_value())),
            "margin_y": int(round(self.adj_my.get_value())),
            "font_size": int(round(self.adj_font.get_value())),
            "opacity": round(self.adj_opacity.get_value() / 100.0, 2),
            "border_radius": int(round(self.adj_radius.get_value())),
            "text_color": self.entry_color.get_text().strip() or "#eef2f7",
            "update_ms": int(round(self.adj_interval.get_value())),
        }
        for k, sw in self._metric_switches.items():
            raw[k] = sw.get_active()
        return sanitize_hud_config(raw)

    def _on_pick_color(self, _btn, hex_color: str) -> None:
        self.entry_color.set_text(hex_color)

    def _on_metric_preset(self, _btn, preset: Optional[dict]) -> None:
        cfg = self.get_config_dict()
        if preset is None:
            for k, _, _ in _METRIC_ROWS:
                cfg[k] = DEFAULT_HUD_CONFIG[k]
        else:
            cfg.update(preset)
        self._load_into_widgets(cfg)

    def _on_control_changed(self, *_args) -> None:
        if self._loading:
            return
        self._cfg = self.get_config_dict()
        self._update_preview()

    def _format_hud_line(self, c: dict, snap: Optional[TelemetrySnapshot]) -> str:
        sections = []
        if c.get("show_fps", True):
            fps_s = f"{snap.fps:.0f}" if (snap and snap.fps is not None) else "60"
            sections.append(f"FPS {fps_s}")

        cpu_parts = []
        if c.get("show_cpu_pct", True):
            cpu_parts.append(f"{snap.cpu_pct:.0f}%" if snap else "35%")
        if c.get("show_cpu_ghz", True):
            cpu_parts.append(f"{snap.cpu_max_ghz:.2f}GHz" if (snap and snap.cpu_max_ghz > 0) else "3.60GHz")
        if c.get("show_cpu_temp", True):
            cpu_parts.append(f"{snap.cpu_temp_c:.0f}°C" if (snap and snap.cpu_temp_c is not None) else "58°C")
        if cpu_parts:
            sections.append("CPU " + " ".join(cpu_parts))

        gpu_parts = []
        if c.get("show_gpu_pct", True):
            gpu_parts.append(f"{snap.gpu_pct:.0f}%" if (snap and snap.gpu_pct is not None) else "82%")
        if c.get("show_gpu_ghz", True):
            gpu_parts.append(f"{snap.gpu_ghz:.2f}GHz" if (snap and snap.gpu_ghz is not None) else "2.00GHz")
        if c.get("show_gpu_temp", True):
            gpu_parts.append(f"{snap.gpu_temp_c:.0f}°C" if (snap and snap.gpu_temp_c is not None) else "64°C")
        if gpu_parts:
            sections.append("GPU " + " ".join(gpu_parts))

        vram_parts = []
        if c.get("show_vram", True):
            vram_parts.append(f"{snap.vram_gib:.1f}G" if snap else "3.2G")
        if c.get("show_vram_temp", True) and snap and snap.vram_temp_c is not None:
            vram_parts.append(f"{snap.vram_temp_c:.0f}°C")
        if vram_parts:
            sections.append("VRAM " + " ".join(vram_parts))
        if c.get("show_ram", True):
            sections.append(f"RAM {snap.ram_gib:.1f}G" if snap else "RAM 4.1G")
        if c.get("show_mem", True) or c.get("show_mem_pct", True):
            mparts = []
            if c.get("show_mem", True):
                mparts.append(f"{snap.mem_used_gib:.1f}G" if snap else "7.3G")
            if c.get("show_mem_pct", True):
                mparts.append(f"{snap.mem_pct:.0f}%" if snap else "48%")
            sections.append("MEM " + " ".join(mparts))

        if c.get("show_vrm_temp", True):
            if snap is None:
                sections.append("VRM 38°C")
            elif snap.vrm_temp_c is not None:
                sections.append(f"VRM {snap.vrm_temp_c:.0f}°C")

        if c.get("show_soc_temp", False):
            soc_s = f"{snap.soc_temp_c:.0f}°C" if (snap and snap.soc_temp_c is not None) else "46°C"
            sections.append(f"SOC {soc_s}")

        if c.get("show_fan_pct", True) or c.get("show_fan_rpm", False):
            fparts = []
            if c.get("show_fan_pct", True):
                fparts.append(f"{snap.fan_pwm_pct:.0f}%" if (snap and snap.fan_pwm_pct is not None) else "65%")
            if c.get("show_fan_rpm", False):
                fparts.append(f"{snap.fan_rpm}R" if (snap and snap.fan_rpm is not None) else "2100R")
            sections.append("FAN " + " ".join(fparts))

        if c.get("show_power", True):
            pw = f"{snap.socket_power_w:.0f}W" if (snap and snap.socket_power_w is not None) else "95W"
            sections.append(f"PWR {pw}")

        return " | ".join(sections) if sections else "BC-250 HUD"

    def _update_preview(self) -> None:
        c = self._cfg
        self.preview_label.set_text(self._format_hud_line(c, self._last_snap))
        self.preview_pill_box.set_halign(Gtk.Align.START if c["position"].endswith("left") else Gtk.Align.END)
        self.preview_pill_box.set_hexpand(True)
        self.prev_meta.set_text(
            f"{c['position']} · margin {c['margin_x']}×{c['margin_y']} px · {c['font_size']}px · {int(round(c['opacity'] * 100))}% · {c['update_ms']}ms"
        )
        css = f"""
        #hud-preview-box {{
            background-color: rgba(18, 20, 26, {c['opacity']:.2f});
            border-radius: {c['border_radius']}px;
            padding: 4px 8px;
            border: 1px solid rgba(255, 255, 255, 0.16);
        }}
        #hud-preview-label {{
            color: {c['text_color']};
            font-family: monospace;
            font-size: {c['font_size']}px;
            font-weight: 600;
        }}
        """.encode("utf-8")
        self._preview_css.load_from_data(css)

    def _refresh_service_status(self) -> None:
        def worker():
            for comp in inspect_all_components():
                if comp.key == "hud":
                    self.app_win.safe_idle(self._apply_service_status, comp)
                    break

        threading.Thread(target=worker, daemon=True).start()

    def _apply_service_status(self, comp) -> None:
        self._service_active = comp.active == "active"
        self.row_status.set_subtitle(GLib.markup_escape_text(comp.details))
        self.badge_svc.set_text(f"{comp.active}/{comp.enabled}")
        for cls in ("badge-ok", "badge-warn", "badge-err", "badge-info"):
            self.badge_svc.remove_css_class(cls)
        self.badge_svc.add_css_class("badge-ok" if self._service_active else "badge-warn")
        self.sw_autostart.set_active(comp.enabled == "enabled")

    def _on_save_apply(self, _btn) -> None:
        cfg = self.get_config_dict()
        pos_changed = cfg["position"] != self._last_saved_pos
        en_autostart = self.sw_autostart.get_active()
        self._cfg = cfg
        self._last_saved_pos = cfg["position"]

        def worker():
            try:
                save_hud_config(cfg, USER_HUD_CONF)
                sc = systemctl_bin()
                if sc and USER_HUD_SCRIPT.exists():
                    subprocess.run([sc, "--user", "enable" if en_autostart else "disable", "bc250-hud.service"], capture_output=True, check=False)
                    if pos_changed and self._service_active:
                        subprocess.run([sc, "--user", "restart", "bc250-hud.service"], capture_output=True, check=False)
                    msg = f"Saved HUD settings to {USER_HUD_CONF} (applied live)."
                else:
                    msg = f"Saved {USER_HUD_CONF}. Click 'Install / Update HUD & Service' to launch it."
            except Exception as exc:
                msg = f"Failed to save HUD config: {exc}"
            self.app_win.safe_idle(self.app_win.show_toast, msg)
            self._refresh_service_status()

        threading.Thread(target=worker, daemon=True).start()

    def _on_install_hud(self, _btn) -> None:
        cfg = self.get_config_dict()
        en = self.sw_autostart.get_active()
        self.app_win.show_toast("Installing / updating Wayland HUD script, config & service…")

        def worker():
            try:
                logs = provision_user_hud(enable=en, hud_config=cfg)
                self._last_saved_pos = cfg["position"]
                summary = logs[-1] if logs else "HUD installed."
            except Exception as exc:
                summary = f"HUD install failed: {exc}"
            self.app_win.safe_idle(self.app_win.show_toast, summary)
            self._refresh_service_status()

        threading.Thread(target=worker, daemon=True).start()

    def _svc_action(self, op: str) -> None:
        self.app_win.show_toast(f"Running systemctl --user {op} bc250-hud.service…")

        def worker():
            sc = systemctl_bin()
            if not sc:
                self.app_win.safe_idle(self.app_win.show_toast, "systemctl not found on this system.")
                return
            try:
                res = subprocess.run([sc, "--user", op, "bc250-hud.service"], capture_output=True, text=True, timeout=8)
                msg = (
                    f"bc250-hud.service {op} OK"
                    if res.returncode == 0
                    else (res.stderr.strip() or res.stdout.strip() or f"Failed ({res.returncode})")
                )
            except Exception as exc:
                msg = str(exc)
            self.app_win.safe_idle(self.app_win.show_toast, msg)
            self._refresh_service_status()

        threading.Thread(target=worker, daemon=True).start()

    def _on_reset_defaults(self, _btn) -> None:
        self._load_into_widgets(copy.deepcopy(DEFAULT_HUD_CONFIG))
        self._on_save_apply(_btn)

    def update_telemetry(self, snap: TelemetrySnapshot) -> None:
        self._last_snap = snap
        self.preview_label.set_text(self._format_hud_line(self._cfg, snap))
