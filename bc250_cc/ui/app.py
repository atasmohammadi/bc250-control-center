"""Main GTK4 + Libadwaita Application and Window for BC-250 Control Center."""

from __future__ import annotations

import copy
from pathlib import Path
import sys
import threading
import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .. import APP_ID, APP_NAME, __version__
from ..configs import count_active_cus, load_governor_config
from ..helper import run_privileged
from ..logger import TelemetryCsvLogger, TuningHistoryDB
from ..telemetry import TelemetryCollector
from .compat import build_split_shell
from .tab_bench import BenchTab
from .tab_cooling import CoolingTab
from .tab_cpu import CpuTab
from .tab_cu import CuUnlockTab
from .tab_dashboard import DashboardTab
from .tab_gpu import GpuTab
from .tab_hud import HudTab
from .tab_logs import LogsTab
from .tab_provision import ProvisionTab


class Bc250ControlWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(1180, 790)

        self.collector = TelemetryCollector(enable_fps=True)
        self.csv_logger = TelemetryCsvLogger()
        self.history_db = TuningHistoryDB()
        self.active_profile_name = "Custom"
        self._closing = False
        self._fast_id = 0
        self._slow_id = 0

        # Toast overlay wrapping NavigationSplitView (with Adw 1.0–1.3 fallback)
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        self.nav_list = Gtk.ListBox()
        self.nav_list.add_css_class("navigation-sidebar")
        self.nav_list.set_selection_mode(Gtk.SelectionMode.SINGLE)

        self.live_pill = Gtk.Label(label="Loading telemetry…")
        self.live_pill.add_css_class("mono")
        self.live_pill.add_css_class("badge-info")
        self.live_pill.set_ellipsize(Pango.EllipsizeMode.END)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)

        shell_widget, self._set_page_title = build_split_shell(
            app_title=APP_NAME,
            version_str=f"v{__version__}",
            nav_list=self.nav_list,
            content_header_widget=self.live_pill,
            content_stack=self.stack,
        )
        self.toast_overlay.set_child(shell_widget)

        # ---- Instantiate All Tabs ----
        self.tab_dashboard = DashboardTab(self)
        self.tab_cpu = CpuTab(self)
        self.tab_gpu = GpuTab(self)
        self.tab_cu = CuUnlockTab(self)
        self.tab_cooling = CoolingTab(self)
        self.tab_hud = HudTab(self)
        self.tab_bench = BenchTab(self)
        self.tab_logs = LogsTab(self)
        self.tab_provision = ProvisionTab(self)

        pages = [
            ("dashboard", "Dashboard", "utilities-system-monitor-symbolic", self.tab_dashboard),
            ("cpu", "CPU OC & 8-Core", "computer-symbolic", self.tab_cpu),
            ("gpu", "GPU V/F & Governor", "video-display-symbolic", self.tab_gpu),
            ("cu", "GPU 40-CU Matrix", "view-grid-symbolic", self.tab_cu),
            ("cooling", "Cooling & Fan Curve", "preferences-system-symbolic", self.tab_cooling),
            ("hud", "Overlay HUD", "view-fullscreen-symbolic", self.tab_hud),
            ("bench", "Bench & Stress Lab", "media-playback-start-symbolic", self.tab_bench),
            ("logs", "Tuning Log & CSV", "document-open-recent-symbolic", self.tab_logs),
            ("provision", "Install & Services", "system-run-symbolic", self.tab_provision),
        ]

        self._page_keys = []
        for key, label, icon_name, widget in pages:
            self.stack.add_named(widget, key)
            self._page_keys.append((key, label))
            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row_box.set_margin_top(6)
            row_box.set_margin_bottom(6)
            row_box.set_margin_start(6)
            row_box.set_margin_end(6)
            row_box.append(Gtk.Image.new_from_icon_name(icon_name))
            row_box.append(Gtk.Label(label=label, xalign=0.0))
            self.nav_list.append(row_box)

        self.nav_list.connect("row-selected", self._on_nav_selected)
        self.nav_list.select_row(self.nav_list.get_row_at_index(0))

        self.connect("close-request", self._on_close)

        # Start telemetry timers (4 Hz GPU sub-sampler + 1 Hz full UI update)
        self.collector.sample_fast()
        self._tick_1hz()
        self._fast_id = GLib.timeout_add(250, self._tick_fast)
        self._slow_id = GLib.timeout_add(1000, self._tick_1hz)

    def _on_nav_selected(self, _listbox, row) -> None:
        if row is None:
            return
        idx = row.get_index()
        if 0 <= idx < len(self._page_keys):
            key, title = self._page_keys[idx]
            self.stack.set_visible_child_name(key)
            self._set_page_title(title)

    def safe_idle(self, fn, *args) -> None:
        """Schedule a UI callback on the main loop only if the window is still alive."""
        def _wrapper():
            if self._closing or self.in_destruction():
                return False
            fn(*args)
            return False
        GLib.idle_add(_wrapper)

    def show_toast(self, message: str, timeout: int = 4) -> None:
        if self._closing or self.in_destruction():
            return
        t = Adw.Toast(title=GLib.markup_escape_text(str(message)), timeout=timeout)
        self.toast_overlay.add_toast(t)

    def current_active_cus(self) -> int:
        return count_active_cus(self.tab_cu.get_masks())

    def collect_current_profile_dict(self) -> dict:
        gpu = self.tab_gpu.get_config_dict()
        return {
            "cpu": self.tab_cpu.get_config_dict(),
            "gpu_range": {
                "min": gpu["frequency-range"]["min"],
                "max": gpu["frequency-range"]["max"],
                "throttling": gpu["temperature"]["throttling"],
                "throttling_recovery": gpu["temperature"]["throttling_recovery"],
            },
            "gpu_safe_points": gpu["safe-points"],
            "fan": self.tab_cooling.get_config_dict(),
            "cu_masks": self.tab_cu.get_masks(),
        }

    def apply_full_profile(self, name: str, prof: dict) -> None:
        self.active_profile_name = name
        # Update all UI tabs first
        if "cpu" in prof:
            self.tab_cpu.load_from_dict(prof["cpu"])
        if "gpu_range" in prof or "gpu_safe_points" in prof:
            g = copy.deepcopy(self.tab_gpu.get_config_dict())
            if "gpu_range" in prof:
                r = prof["gpu_range"]
                g["frequency-range"]["min"] = r.get("min", g["frequency-range"]["min"])
                g["frequency-range"]["max"] = r.get("max", g["frequency-range"]["max"])
                g["temperature"]["throttling"] = r.get("throttling", g["temperature"]["throttling"])
                g["temperature"]["throttling_recovery"] = r.get("throttling_recovery", g["temperature"]["throttling_recovery"])
            if "gpu_safe_points" in prof:
                g["safe-points"] = copy.deepcopy(prof["gpu_safe_points"])
            self.tab_gpu.load_from_dict(g)
        if "fan" in prof:
            self.tab_cooling.load_from_dict(prof["fan"])
        if "cu_masks" in prof:
            self.tab_cu.load_masks(prof["cu_masks"])

        self.show_toast(f"Applying full profile '{name}'…")
        cpu_p = self.tab_cpu.get_config_dict()
        cpu_p["persist"] = True
        gpu_p = self.tab_gpu.get_config_dict()
        fan_p = self.tab_cooling.get_config_dict()
        cu_p = {"masks": self.tab_cu.get_masks(), "persist": True, "apply_live": True}

        payload = {
            "cpu": cpu_p,
            "governor": gpu_p,
            "fan": fan_p,
            "cu": cu_p,
        }

        def worker():
            ok, out = run_privileged("apply-profile", payload)
            summary = f"Profile '{name}' applied!" if ok else (out.splitlines()[-1] if out else "Profile apply failed")
            self.safe_idle(self.show_toast, summary, 5)

        threading.Thread(target=worker, daemon=True).start()

    def _tick_fast(self) -> bool:
        if self._closing or self.in_destruction():
            return False
        self.collector.sample_fast()
        return True

    def _tick_1hz(self) -> bool:
        if self._closing or self.in_destruction():
            return False
        snap = self.collector.read_snapshot()

        fps_s = f"{snap.fps:.0f}FPS" if snap.fps is not None else "--FPS"
        gp = f"{snap.gpu_pct:.0f}%" if snap.gpu_pct is not None else "--%"
        gg = f"{snap.gpu_ghz:.2f}GHz" if snap.gpu_ghz is not None else "--"
        pw = f"{snap.socket_power_w:.0f}W" if snap.socket_power_w is not None else "--W"
        rec_dot = " ●REC" if self.csv_logger.is_recording else ""
        self.live_pill.set_text(
            f"{fps_s} | CPU {snap.cpu_pct:.0f}% {snap.cpu_max_ghz:.2f}GHz | "
            f"GPU {gp} {gg} | MEM {snap.mem_used_gib:.1f}G ({snap.mem_pct:.0f}%) | {pw}{rec_dot}"
        )

        self.tab_dashboard.update_telemetry(snap)
        self.tab_cpu.update_telemetry(snap)
        self.tab_gpu.update_telemetry(snap)
        self.tab_cooling.update_telemetry(snap)
        self.tab_hud.update_telemetry(snap)

        if self.csv_logger.is_recording:
            self.csv_logger.write(snap, profile=self.active_profile_name)
            self.tab_logs.update_recording_indicator()

        return True

    def _on_close(self, *_args) -> bool:
        self._closing = True
        if self._fast_id:
            GLib.source_remove(self._fast_id)
            self._fast_id = 0
        if self._slow_id:
            GLib.source_remove(self._slow_id)
            self._slow_id = 0
        if self.tab_bench.runner.is_running:
            self.tab_bench.runner.stop(wait=True, timeout=3.0)
        if self.csv_logger.is_recording:
            self.csv_logger.stop()
        self.collector.close()
        return False


class Bc250ControlApp(Adw.Application):
    def __init__(self):
        flags = getattr(Gio.ApplicationFlags, "DEFAULT_FLAGS", Gio.ApplicationFlags.FLAGS_NONE)
        super().__init__(application_id=APP_ID, flags=flags)

    def do_startup(self):
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        css_path = Path(__file__).parent / "style.css"
        display = Gdk.Display.get_default()
        if display is not None and css_path.exists():
            prov = Gtk.CssProvider()
            prov.load_from_path(str(css_path))
            Gtk.StyleContext.add_provider_for_display(
                display, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_activate(self):
        win = self.props.active_window
        if not win:
            win = Bc250ControlWindow(self)
        win.present()


def main() -> int:
    app = Bc250ControlApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
