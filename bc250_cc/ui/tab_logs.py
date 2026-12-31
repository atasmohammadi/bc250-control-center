"""Tuning History Leaderboard, Comparison, and Continuous 1 Hz CSV Telemetry Logger tab."""

import datetime
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from ..benchmarks import BenchmarkRunner
from ..constants import USER_LOGS_DIR


class LogsTab(Gtk.ScrolledWindow):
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

        # ---- Continuous CSV Telemetry Recorder ----
        rec_grp = Adw.PreferencesGroup(
            title="Live 1 Hz Telemetry Session Recorder (CSV)",
            description=GLib.markup_escape_text(
                f"Logs FPS, clocks, temps, voltages, power, unified VRAM/RAM, and fans to {USER_LOGS_DIR}"
            ),
        )
        root.append(rec_grp)

        rec_row = Adw.ActionRow(title="Session Recording", subtitle="Record live gameplay or tuning runs to analyze in spreadsheets/Python")
        rec_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        rec_box.set_valign(Gtk.Align.CENTER)

        self.entry_tag = Gtk.Entry()
        self.entry_tag.set_placeholder_text("session tag (e.g. cyberpunk_3800mhz)")
        self.entry_tag.set_size_request(220, -1)
        rec_box.append(self.entry_tag)

        self.btn_rec = Gtk.Button(label="Start Recording")
        self.btn_rec.add_css_class("suggested-action")
        self.btn_rec.connect("clicked", self._on_toggle_rec)
        rec_box.append(self.btn_rec)

        btn_open_dir = Gtk.Button(label="Open Logs Folder")
        btn_open_dir.connect("clicked", self._on_open_folder)
        rec_box.append(btn_open_dir)

        rec_row.add_suffix(rec_box)
        rec_grp.add(rec_row)

        self.lbl_rec_status = Gtk.Label(label="Not recording.", xalign=0.0)
        self.lbl_rec_status.add_css_class("mono")
        root.append(self.lbl_rec_status)

        # ---- Benchmark & Tuning Run Leaderboard ----
        hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        hl = Gtk.Label(label="Tuning & Benchmark History Leaderboard", xalign=0.0)
        hl.add_css_class("title-3")
        hl.set_hexpand(True)
        hdr_row.append(hl)

        self.dd_filter = Gtk.DropDown.new_from_strings(["All"] + BenchmarkRunner.TEST_TYPES)
        self.dd_filter.connect("notify::selected", lambda *_a: self.refresh_all())
        hdr_row.append(self.dd_filter)

        self._sorts = [
            ("Latest First", "id DESC"),
            ("Best Score", "score DESC"),
            ("Best Efficiency (/W)", "efficiency_score_per_w DESC"),
            ("Coolest GPU", "peak_gpu_temp_c ASC"),
            ("Coolest CPU", "peak_cpu_temp_c ASC"),
        ]
        self.dd_sort = Gtk.DropDown.new_from_strings([s[0] for s in self._sorts])
        self.dd_sort.connect("notify::selected", lambda *_a: self.refresh_all())
        hdr_row.append(self.dd_sort)

        btn_exp_csv = Gtk.Button(label="Export CSV")
        btn_exp_csv.connect("clicked", self._on_export_csv)
        hdr_row.append(btn_exp_csv)

        btn_exp_md = Gtk.Button(label="Export Markdown")
        btn_exp_md.connect("clicked", self._on_export_md)
        hdr_row.append(btn_exp_md)
        root.append(hdr_row)

        self.runs_list = Gtk.ListBox()
        self.runs_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.runs_list.add_css_class("boxed-list")
        root.append(self.runs_list)

        # Saved CSV logs list
        csv_lbl = Gtk.Label(label="Recent Telemetry CSV Files", xalign=0.0)
        csv_lbl.add_css_class("heading")
        root.append(csv_lbl)

        self.csv_list = Gtk.ListBox()
        self.csv_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.csv_list.add_css_class("boxed-list")
        root.append(self.csv_list)

        self.refresh_all()

    def sync_recording_ui(self) -> None:
        logger = self.app_win.csv_logger
        if logger.is_recording:
            self.btn_rec.set_label("Stop Recording")
            self.btn_rec.remove_css_class("suggested-action")
            self.btn_rec.add_css_class("destructive-action")
            if logger.current_path:
                self.lbl_rec_status.set_text(f"● RECORDING ({logger.rows_written} samples) → {logger.current_path.name}")
        else:
            self.btn_rec.set_label("Start Recording")
            self.btn_rec.remove_css_class("destructive-action")
            self.btn_rec.add_css_class("suggested-action")
            self.lbl_rec_status.set_text("Not recording.")

    def _on_toggle_rec(self, _btn) -> None:
        logger = self.app_win.csv_logger
        if logger.is_recording:
            p = logger.stop()
            self.sync_recording_ui()
            self.lbl_rec_status.set_text(f"Stopped. Saved {p}")
            self.app_win.show_toast(f"Saved telemetry CSV: {p.name if p else ''}")
            self.refresh_all()
        else:
            tag = self.entry_tag.get_text().strip() or "session"
            p = logger.start(tag=tag)
            self.sync_recording_ui()
            self.app_win.show_toast(f"Started recording to {p.name}")

    def _on_open_folder(self, _btn) -> None:
        USER_LOGS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            Gio.AppInfo.launch_default_for_uri(USER_LOGS_DIR.as_uri(), None)
        except Exception as exc:
            self.app_win.show_toast(f"Could not open folder: {exc}")

    def _on_export_csv(self, _btn) -> None:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = USER_LOGS_DIR / f"benchmark_history_{ts}.csv"
        self.app_win.history_db.export_csv(dest)
        self.app_win.show_toast(f"Exported history CSV → {dest}")

    def _on_export_md(self, _btn) -> None:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = USER_LOGS_DIR / f"bc250_tuning_report_{ts}.md"
        self.app_win.history_db.export_markdown(dest)
        self.app_win.show_toast(f"Exported Markdown report → {dest}")

    def update_recording_indicator(self) -> None:
        logger = self.app_win.csv_logger
        if logger.is_recording and logger.current_path:
            self.lbl_rec_status.set_text(f"● RECORDING ({logger.rows_written} samples) → {logger.current_path.name}")

    def refresh_all(self) -> None:
        # Clear runs_list
        while True:
            child = self.runs_list.get_first_child()
            if child is None:
                break
            self.runs_list.remove(child)

        types = ["All"] + BenchmarkRunner.TEST_TYPES
        f_idx = self.dd_filter.get_selected()
        s_idx = self.dd_sort.get_selected()
        sel_t = types[f_idx] if 0 <= f_idx < len(types) else "All"
        sel_sort = self._sorts[s_idx][1] if 0 <= s_idx < len(self._sorts) else "id DESC"
        runs = self.app_win.history_db.list_runs(test_type=sel_t, order_by=sel_sort, limit=100)

        if not runs:
            empty = Adw.ActionRow(
                title="No benchmark or stress test runs logged yet",
                subtitle="Run a test in the Benchmarks &amp; Stress Lab tab to start building your tuning leaderboard.",
            )
            self.runs_list.append(empty)
        else:
            for r in runs:
                row = Adw.ActionRow(
                    title=GLib.markup_escape_text(f"#{r.id} · {r.test_type} — {r.score:.1f} {r.score_unit}  ({r.efficiency_score_per_w:.2f}/W)"),
                    subtitle=GLib.markup_escape_text(
                        f"{r.timestamp} · {r.duration_s:.0f}s · CPU {r.cpu_freq_mhz}MHz (scale {r.cpu_scale}) · "
                        f"GPU {r.gpu_min_mhz}-{r.gpu_max_mhz}MHz ({r.gpu_max_mv}mV) · {r.active_cus} CU · "
                        f"Avg {r.avg_cpu_ghz:.2f}/{r.avg_gpu_ghz:.2f} GHz · "
                        f"Peak C:{r.peak_cpu_temp_c:.0f}° G:{r.peak_gpu_temp_c:.0f}° · {r.peak_power_w:.0f}W"
                        + (f" · Note: {r.notes}" if r.notes else "")
                    ),
                )
                badge = Gtk.Label(label=r.status)
                badge.add_css_class("badge-ok" if r.status == "PASS" else ("badge-warn" if r.status == "ABORTED" else "badge-err"))
                badge.set_valign(Gtk.Align.CENTER)
                row.add_suffix(badge)

                btn_del = Gtk.Button(icon_name="user-trash-symbolic")
                btn_del.set_valign(Gtk.Align.CENTER)
                btn_del.add_css_class("flat")
                btn_del.connect("clicked", lambda _b, rid=r.id: self._delete_run(rid))
                row.add_suffix(btn_del)
                self.runs_list.append(row)

        # Refresh CSV files list
        while True:
            child = self.csv_list.get_first_child()
            if child is None:
                break
            self.csv_list.remove(child)

        csvs = self.app_win.csv_logger.list_logs()[:12]
        if not csvs:
            self.csv_list.append(Adw.ActionRow(title="No telemetry CSV recordings yet"))
        else:
            for p in csvs:
                try:
                    kb = p.stat().st_size / 1024.0
                except OSError:
                    continue
                self.csv_list.append(
                    Adw.ActionRow(
                        title=GLib.markup_escape_text(p.name),
                        subtitle=GLib.markup_escape_text(f"{kb:.1f} KiB · {p}"),
                    )
                )

    def _delete_run(self, run_id: int) -> None:
        self.app_win.history_db.delete_run(run_id)
        self.refresh_all()
