"""Dashboard tab: live telemetry hero cards, quick profiles, unified memory bar, and rolling graphs."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from ..configs import delete_custom_profile, load_all_profiles, save_custom_profile
from ..telemetry import TelemetrySnapshot
from .compat import show_dialog
from .graphs import TelemetryChart, UnifiedMemoryBar


def _make_stat_card(title: str) -> tuple[Gtk.Box, Gtk.Label, Gtk.Label]:
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    card.add_css_class("stat-card")
    card.set_hexpand(True)

    lbl_t = Gtk.Label(label=title, xalign=0.0)
    lbl_t.add_css_class("stat-title")

    lbl_v = Gtk.Label(label="--", xalign=0.0)
    lbl_v.add_css_class("stat-value")

    lbl_s = Gtk.Label(label="--", xalign=0.0)
    lbl_s.add_css_class("stat-sub")

    card.append(lbl_t)
    card.append(lbl_v)
    card.append(lbl_s)
    return card, lbl_v, lbl_s


class DashboardTab(Gtk.ScrolledWindow):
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

        # ---- Quick Profiles Bar ----
        prof_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        prof_lbl = Gtk.Label(label="Quick Profile:")
        prof_lbl.add_css_class("heading")
        prof_box.append(prof_lbl)

        self.profile_dropdown = Gtk.DropDown()
        self.profile_dropdown.set_hexpand(True)
        self._profile_names = []
        self._reload_profiles()
        prof_box.append(self.profile_dropdown)

        btn_apply_prof = Gtk.Button(label="Apply Profile")
        btn_apply_prof.add_css_class("suggested-action")
        btn_apply_prof.connect("clicked", self._on_apply_profile)
        prof_box.append(btn_apply_prof)

        btn_save_prof = Gtk.Button(label="Save Current…")
        btn_save_prof.connect("clicked", self._on_save_profile)
        prof_box.append(btn_save_prof)

        btn_del_prof = Gtk.Button(icon_name="user-trash-symbolic")
        btn_del_prof.set_tooltip_text("Delete selected custom profile")
        btn_del_prof.connect("clicked", self._on_delete_profile)
        prof_box.append(btn_del_prof)

        root.append(prof_box)

        self.prof_desc_label = Gtk.Label(label="", xalign=0.0)
        self.prof_desc_label.add_css_class("dim-label")
        self.profile_dropdown.connect("notify::selected", self._on_profile_selected)
        self._on_profile_selected()
        root.append(self.prof_desc_label)

        # ---- Hero Stat Cards Grid ----
        cards_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        cards_row.set_homogeneous(True)

        c_cpu, self.v_cpu, self.s_cpu = _make_stat_card("CPU (ZEN 2)")
        c_gpu, self.v_gpu, self.s_gpu = _make_stat_card("GPU (RDNA 2)")
        c_pwr, self.v_pwr, self.s_pwr = _make_stat_card("POWER & COOLING")
        c_fps, self.v_fps, self.s_fps = _make_stat_card("DISPLAY & MEMORY")

        for c in (c_cpu, c_gpu, c_pwr, c_fps):
            cards_row.append(c)
        root.append(cards_row)

        # ---- Unified 16 GB GDDR6 Memory Bar ----
        mem_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        mem_card.add_css_class("chart-card")
        mem_hdr = Gtk.Label(label="Unified 16 GB GDDR6 Memory Allocation (VRAM + System RAM, No GTT Double-Count)", xalign=0.0)
        mem_hdr.add_css_class("stat-title")
        self.mem_bar = UnifiedMemoryBar(height=38)
        mem_card.append(mem_hdr)
        mem_card.append(self.mem_bar)
        root.append(mem_card)

        # ---- Time Window Controls ----
        win_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        win_row.append(Gtk.Label(label="Live Telemetry Graphs"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        win_row.append(spacer)
        win_row.append(Gtk.Label(label="Window:"))

        self.win_buttons = []
        first_btn = None
        for secs, lbl in [(60, "1m"), (120, "2m"), (300, "5m")]:
            b = Gtk.ToggleButton(label=lbl)
            if first_btn is None:
                first_btn = b
            else:
                b.set_group(first_btn)
            if secs == 120:
                b.set_active(True)
            b.connect("toggled", self._on_window_btn, secs)
            self.win_buttons.append((b, secs))
            win_row.append(b)
        root.append(win_row)

        # ---- Rolling Multi-Channel Charts ----
        self.chart_thermals = TelemetryChart(
            title="Temperatures & Socket Power",
            series=[
                ("cpu_t", "CPU °C", "#f97316"),
                ("gpu_t", "GPU °C", "#ef4444"),
                ("soc_t", "SoC °C", "#eab308"),
                ("vrm_t", "VRM °C", "#22d3ee"),
                ("vram_t", "VRAM °C", "#ec4899"),
                ("pwr", "Pwr W", "#a855f7"),
            ],
            y_min=0.0,
            y_max=120.0,
            y_unit="",
            auto_scale=True,
            max_points=300,
            height=195,
            hide_if_empty=("vram_t",),
        )
        c1 = Gtk.Box()
        c1.add_css_class("chart-card")
        c1.append(self.chart_thermals)
        root.append(c1)

        self.chart_clocks = TelemetryChart(
            title="Clocks (GHz) & Utilization (%)",
            series=[
                ("cpu_pct", "CPU %", "#38bdf8"),
                ("gpu_pct", "GPU %", "#22c55e"),
                ("cpu_ghz_scaled", "CPU GHz×20", "#818cf8"),
                ("gpu_ghz_scaled", "GPU GHz×40", "#f472b6"),
            ],
            y_min=0.0,
            y_max=100.0,
            y_unit="%",
            auto_scale=False,
            max_points=300,
            height=195,
        )
        c2 = Gtk.Box()
        c2.add_css_class("chart-card")
        c2.append(self.chart_clocks)
        root.append(c2)

        self.chart_mem_fps = TelemetryChart(
            title="Unified Memory Allocation (GiB)",
            series=[
                ("mem_tot", "Total GiB", "#38bdf8"),
                ("vram", "VRAM GiB", "#a855f7"),
                ("ram", "RAM GiB", "#22d3ee"),
            ],
            y_min=0.0,
            y_max=16.0,
            y_unit="G",
            auto_scale=False,
            max_points=300,
            height=175,
        )
        c3 = Gtk.Box()
        c3.add_css_class("chart-card")
        c3.append(self.chart_mem_fps)
        root.append(c3)

    def _reload_profiles(self) -> None:
        self._profiles = load_all_profiles()
        self._profile_names = list(self._profiles.keys())
        self.profile_dropdown.set_model(Gtk.StringList.new(self._profile_names))
        if "Gaming (GPU OC + CPU UV) [Default]" in self._profile_names:
            self.profile_dropdown.set_selected(self._profile_names.index("Gaming (GPU OC + CPU UV) [Default]"))

    def _on_profile_selected(self, *_args) -> None:
        idx = self.profile_dropdown.get_selected()
        if 0 <= idx < len(self._profile_names):
            name = self._profile_names[idx]
            desc = self._profiles[name].get("description", "Custom user profile")
            self.prof_desc_label.set_text(desc)

    def _on_apply_profile(self, _btn) -> None:
        idx = self.profile_dropdown.get_selected()
        if not (0 <= idx < len(self._profile_names)):
            return
        name = self._profile_names[idx]
        prof = self._profiles[name]
        self.app_win.apply_full_profile(name, prof)

    def _on_save_profile(self, _btn) -> None:
        entry = Gtk.Entry()
        entry.set_placeholder_text("e.g. Gaming 4.0GHz Undervolt")

        def on_resp(resp: str):
            if resp == "save":
                name = entry.get_text().strip()
                if name:
                    snap_cfg = self.app_win.collect_current_profile_dict()
                    snap_cfg["description"] = (
                        f"Custom profile: {snap_cfg['cpu']['frequency']}MHz CPU, {snap_cfg['gpu_range']['max']}MHz GPU"
                    )
                    save_custom_profile(name, snap_cfg)
                    self._reload_profiles()
                    if name in self._profile_names:
                        self.profile_dropdown.set_selected(self._profile_names.index(name))
                    self.app_win.show_toast(f"Saved profile '{name}'")

        show_dialog(
            parent=self.app_win,
            heading="Save Current Settings as Profile",
            body="Saves current CPU OC, GPU V/F curve & governor, Fan curve, and CU masks.",
            responses=[("cancel", "Cancel", None), ("save", "Save Profile", "suggested")],
            on_response=on_resp,
            extra_child=entry,
        )

    def _on_delete_profile(self, _btn) -> None:
        idx = self.profile_dropdown.get_selected()
        if not (0 <= idx < len(self._profile_names)):
            return
        name = self._profile_names[idx]
        if not self._profiles[name].get("custom"):
            self.app_win.show_toast("Built-in profiles cannot be deleted.")
            return
        if delete_custom_profile(name):
            self._reload_profiles()
            self.app_win.show_toast(f"Deleted profile '{name}'")

    def _on_window_btn(self, btn: Gtk.ToggleButton, secs: int) -> None:
        if not btn.get_active():
            return
        for ch in (self.chart_thermals, self.chart_clocks, self.chart_mem_fps):
            ch.set_window_seconds(secs)

    def update_telemetry(self, snap: TelemetrySnapshot) -> None:
        cpu_t = f"{snap.cpu_temp_c:.0f}°C" if snap.cpu_temp_c is not None else "--"
        cpu_mv = f"{snap.cpu_mv}mV" if snap.cpu_mv is not None else "--"
        self.v_cpu.set_text(f"{snap.cpu_pct:.0f}% · {snap.cpu_max_ghz:.2f} GHz")
        stretch = f" · Stretch {snap.clock_stretch_pct:.0f}%" if snap.clock_stretch_pct >= 5 else ""
        self.s_cpu.set_text(f"{cpu_t} · {cpu_mv} · {snap.cpu_threads}T{stretch}")

        gpu_p = f"{snap.gpu_pct:.0f}%" if snap.gpu_pct is not None else "--%"
        gpu_g = f"{snap.gpu_ghz:.2f} GHz" if snap.gpu_ghz is not None else "--"
        gpu_t = f"{snap.gpu_temp_c:.0f}°C" if snap.gpu_temp_c is not None else "--"
        gpu_mv = f"{snap.gpu_mv}mV" if snap.gpu_mv is not None else "--"
        vram_t = f" · VRAM {snap.vram_temp_c:.0f}°C" if snap.vram_temp_c is not None else ""
        self.v_gpu.set_text(f"{gpu_p} · {gpu_g}")
        self.s_gpu.set_text(f"{gpu_t} · {gpu_mv} · {self.app_win.current_active_cus()} CU{vram_t}")

        pwr = f"{snap.socket_power_w:.0f} W" if snap.socket_power_w is not None else "-- W"
        fan_rpm = f"{snap.fan_rpm} RPM" if snap.fan_rpm is not None else "-- RPM"
        fan_pct = f"{snap.fan_pwm_pct:.0f}%" if snap.fan_pwm_pct is not None else "--%"
        sub_temps = []
        if snap.vrm_temp_c is not None:
            sub_temps.append(f"VRM {snap.vrm_temp_c:.0f}°C")
        if snap.soc_temp_c is not None:
            sub_temps.append(f"SoC {snap.soc_temp_c:.0f}°C")
        self.v_pwr.set_text(f"{pwr} · {fan_pct}")
        self.s_pwr.set_text(" · ".join([f"Fan {fan_rpm}"] + sub_temps))

        fps_s = f"{snap.fps:.0f} FPS" if snap.fps is not None else "-- FPS"
        hz_s = f"/{snap.display_refresh_hz}Hz" if snap.display_refresh_hz else ""
        self.v_fps.set_text(f"{fps_s} · {snap.mem_pct:.0f}% MEM")
        self.s_fps.set_text(f"VRAM {snap.vram_gib:.1f}G · RAM {snap.ram_gib:.1f}G{hz_s}")

        self.mem_bar.update_values(snap.vram_gib, snap.ram_gib, snap.mem_usable_gib)

        self.chart_thermals.push(
            {
                "cpu_t": snap.cpu_temp_c,
                "gpu_t": snap.gpu_temp_c,
                "soc_t": snap.soc_temp_c,
                "vrm_t": snap.vrm_temp_c,
                "vram_t": snap.vram_temp_c,
                "pwr": snap.socket_power_w,
            }
        )
        self.chart_clocks.push(
            {
                "cpu_pct": snap.cpu_pct,
                "gpu_pct": snap.gpu_pct,
                "cpu_ghz_scaled": min(100.0, snap.cpu_max_ghz * 20.0),
                "gpu_ghz_scaled": min(100.0, (snap.gpu_ghz or 0.0) * 40.0),
            }
        )
        self.chart_mem_fps.push(
            {
                "mem_tot": snap.mem_used_gib,
                "vram": snap.vram_gib,
                "ram": snap.ram_gib,
            }
        )
