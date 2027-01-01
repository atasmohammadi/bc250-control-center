"""Fresh-Install Provisioner, Systemd Service Manager, Kernel Boot Check, and Journal Viewer tab."""

import subprocess
import threading
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ..helper import run_privileged
from ..provisioner import inspect_all_components, provision_user_hud
from .compat import make_switch_row


class ProvisionTab(Gtk.ScrolledWindow):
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

        # ---- Hardware & Boot Parameters Diagnostics ----
        hw = self.app_win.collector.hw_info
        hw_grp = Adw.PreferencesGroup(
            title="Hardware &amp; Kernel Boot Diagnostics",
            description="Verifies AMD BC-250 detection, unified GDDR6 GTT/TTM parameters, and sensors.",
        )
        root.append(hw_grp)

        r_hw = Adw.ActionRow(
            title=GLib.markup_escape_text(
                f"{hw.cpu_model}  ({'BC-250 Detected (1002:13FE)' if hw.is_bc250 else 'Non-BC-250 / Generic AMD'})"
            ),
            subtitle=GLib.markup_escape_text(
                f"Kernel {hw.kernel_release} · {hw.cores}c/{hw.threads}t · UMA {hw.vram_carveout_mib} MiB · GTT {hw.gtt_total_mib} MiB · Fan/VRM: {hw.nct_name or 'None'} · VRAM Temp: {hw.vram_temp_source or 'not loaded (optional bc250-memory-dkms)'}"
            ),
        )
        b_hw = Gtk.Label(label="BC-250 OK" if hw.is_bc250 else "UNVERIFIED")
        b_hw.add_css_class("badge-ok" if hw.is_bc250 else "badge-warn")
        b_hw.set_valign(Gtk.Align.CENTER)
        r_hw.add_suffix(b_hw)
        hw_grp.add(r_hw)

        has_gtt = "amdgpu.gttsize=" in hw.cmdline
        has_ttm = "ttm.pages_limit=" in hw.cmdline
        has_iommu = "amd_iommu=off" in hw.cmdline
        boot_ok = has_gtt and has_ttm
        r_boot = Adw.ActionRow(
            title="Unified 16 GB GDDR6 Kernel Boot Parameters",
            subtitle=(
                f"amdgpu.gttsize: {'OK' if has_gtt else 'MISSING'} · "
                f"ttm.pages_limit: {'OK' if has_ttm else 'MISSING'} · "
                f"amd_iommu=off: {'OK' if has_iommu else 'not set'}\n"
                "Recommended GRUB/kernel args: amd_iommu=off amdgpu.gttsize=14750 ttm.pages_limit=3959290 ttm.page_pool_size=3959290"
            ),
        )
        b_boot = Gtk.Label(label="OPTIMIZED" if boot_ok else "CHECK ARGS")
        b_boot.add_css_class("badge-ok" if boot_ok else "badge-warn")
        b_boot.set_valign(Gtk.Align.CENTER)
        r_boot.add_suffix(b_boot)
        hw_grp.add(r_boot)

        # ---- Fresh Install One-Click Provisioner ----
        prov_grp = Adw.PreferencesGroup(
            title="Fresh-Install Script &amp; Service Provisioner",
            description="Installs all exact BC-250 unlock, OC, CU, fan curve, governor config, and HUD services on a fresh Linux install without overwriting your existing custom configs.",
        )
        root.append(prov_grp)

        self.sw_8core = make_switch_row(title="Install &amp; Enable Cold-Boot 8-Core CPU Unlock", subtitle="/usr/local/sbin/bc250-coldboot-8core.sh + bc250-8core-unlock.service")
        self.sw_8core.set_active(True)
        self.sw_smu = make_switch_row(title="Install &amp; Enable CPU SMU Overclock Service", subtitle="/etc/bc250-smu-oc.conf + bc250-smu-oc.service")
        self.sw_smu.set_active(True)
        self.sw_cu = make_switch_row(title="Install &amp; Enable GPU 40-CU Live Manager Service", subtitle="/usr/local/bin/bc250-cu-live-manager + bc250-cu-live-manager.service")
        self.sw_cu.set_active(True)
        self.sw_fan = make_switch_row(title="Install &amp; Enable Dynamic PWM Fan Curve Service", subtitle="/usr/local/sbin/bc250-fan-curve.py + /etc/bc250-fan-curve.json")
        self.sw_fan.set_active(True)
        self.sw_gov = make_switch_row(title="Enable GPU Governor (cyan-skillfish-governor-smu)", subtitle="/etc/cyan-skillfish-governor-smu/config.toml")
        self.sw_gov.set_active(True)
        self.sw_hud = make_switch_row(title="Install &amp; Enable Always-On Wayland HUD (User Service)", subtitle="~/.local/bin/bc250-hud.py + ~/.config/bc250-hud.json (FPS, CPU/GPU GHz &amp; %, unified MEM, Fan PWM %)")
        self.sw_hud.set_active(True)

        for sw in (self.sw_8core, self.sw_smu, self.sw_cu, self.sw_fan, self.sw_gov, self.sw_hud):
            prov_grp.add(sw.widget)

        pbtn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_prov = Gtk.Button(label="Provision / Install Selected Scripts & Services")
        btn_prov.add_css_class("suggested-action")
        btn_prov.connect("clicked", self._on_provision_all)
        pbtn_row.append(btn_prov)

        btn_hud_only = Gtk.Button(label="Install / Restart Wayland HUD Only")
        btn_hud_only.connect("clicked", self._on_provision_hud)
        pbtn_row.append(btn_hud_only)

        btn_refresh = Gtk.Button(child=Adw.ButtonContent(icon_name="view-refresh-symbolic", label="Refresh Status"))
        btn_refresh.connect("clicked", lambda _b: self.refresh_status())
        pbtn_row.append(btn_refresh)
        root.append(pbtn_row)

        # ---- Live Service Manager ----
        svc_lbl = Gtk.Label(label="Installed BC-250 Services Status & Controls", xalign=0.0)
        svc_lbl.add_css_class("title-3")
        root.append(svc_lbl)

        self.svc_list = Gtk.ListBox()
        self.svc_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.svc_list.add_css_class("boxed-list")
        root.append(self.svc_list)

        # ---- Journal / Output Log Viewer ----
        log_lbl = Gtk.Label(label="Service Journal & Provisioning Output", xalign=0.0)
        log_lbl.add_css_class("heading")
        root.append(log_lbl)

        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_monospace(True)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        sc = Gtk.ScrolledWindow()
        sc.set_min_content_height(170)
        sc.set_child(self.log_view)
        sc.add_css_class("chart-card")
        root.append(sc)

        self.refresh_status()

    def _set_log(self, text: str) -> None:
        self.log_view.get_buffer().set_text(text)

    def refresh_status(self) -> None:
        def worker():
            comps = inspect_all_components()
            self.app_win.safe_idle(self._populate_services, comps)

        threading.Thread(target=worker, daemon=True).start()

    def _populate_services(self, comps) -> None:
        while True:
            child = self.svc_list.get_first_child()
            if child is None:
                break
            self.svc_list.remove(child)

        for comp in comps:
            row = Adw.ActionRow(
                title=GLib.markup_escape_text(comp.title),
                subtitle=GLib.markup_escape_text(f"{comp.service_name} · {comp.details}"),
            )
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            box.set_valign(Gtk.Align.CENTER)

            b_inst = Gtk.Label(label="INSTALLED" if comp.installed else "MISSING")
            b_inst.add_css_class("badge-ok" if comp.installed else "badge-err")
            box.append(b_inst)

            b_act = Gtk.Label(label=f"{comp.active}/{comp.enabled}")
            b_act.add_css_class("badge-info" if comp.active == "active" or comp.enabled == "enabled" else "badge-warn")
            box.append(b_act)

            for op, icon, tip in [
                ("restart", "view-refresh-symbolic", "Restart service"),
                ("stop", "media-playback-stop-symbolic", "Stop service"),
            ]:
                b = Gtk.Button(icon_name=icon)
                b.set_tooltip_text(tip)
                b.add_css_class("flat")
                b.connect("clicked", lambda _b, c=comp, o=op: self._svc_op(c, o))
                box.append(b)

            b_log = Gtk.Button(icon_name="utilities-terminal-symbolic")
            b_log.set_tooltip_text("View journal logs")
            b_log.add_css_class("flat")
            b_log.connect("clicked", lambda _b, c=comp: self._view_journal(c))
            box.append(b_log)

            row.add_suffix(box)
            self.svc_list.append(row)

    def _svc_op(self, comp, op: str) -> None:
        if comp.is_user_service:
            def uworker():
                try:
                    res = subprocess.run(["systemctl", "--user", op, comp.service_name], capture_output=True, text=True, timeout=8)
                    msg = (res.stdout + res.stderr).strip() or f"systemctl --user {op} {comp.service_name}: rc={res.returncode}"
                    self.app_win.safe_idle(self._after_priv, res.returncode == 0, msg)
                except Exception as exc:
                    self.app_win.safe_idle(self._after_priv, False, str(exc))

            threading.Thread(target=uworker, daemon=True).start()
            return

        self.app_win.show_toast(f"Running systemctl {op} {comp.service_name}…")

        def worker():
            ok, out = run_privileged("service-ctl", {"service": comp.service_name, "op": op})
            self.app_win.safe_idle(self._after_priv, ok, out)

        threading.Thread(target=worker, daemon=True).start()

    def _view_journal(self, comp) -> None:
        cmd = ["journalctl", "-n", "40", "--no-pager"]
        if comp.is_user_service:
            cmd += ["--user", "-u", comp.service_name]
        else:
            cmd += ["-u", comp.service_name]

        def worker():
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
                txt = res.stdout.strip() or res.stderr.strip() or "(No journal entries)"
            except Exception as exc:
                txt = str(exc)
            self.app_win.safe_idle(self._set_log, txt)

        threading.Thread(target=worker, daemon=True).start()

    def _on_provision_hud(self, _btn) -> None:
        en = self.sw_hud.get_active()

        def worker():
            logs = provision_user_hud(enable=en)
            self.app_win.safe_idle(self._after_priv, True, "\n".join(logs))

        threading.Thread(target=worker, daemon=True).start()

    def _on_provision_all(self, _btn) -> None:
        payload = {
            "enable_8core": self.sw_8core.get_active(),
            "force_8core": False,
            "enable_smu_oc": self.sw_smu.get_active(),
            "enable_cu": self.sw_cu.get_active(),
            "enable_fan": self.sw_fan.get_active(),
            "enable_governor": self.sw_gov.get_active(),
        }
        hud_en = self.sw_hud.get_active()
        self.app_win.show_toast("Provisioning BC-250 scripts & services…")

        def worker():
            ok, out = run_privileged("provision", payload)
            if ok:
                hud_logs = provision_user_hud(enable=hud_en)
                full_log = out + "\n" + "\n".join(hud_logs)
            else:
                full_log = out
            self.app_win.safe_idle(self._after_priv, ok, full_log)

        threading.Thread(target=worker, daemon=True).start()

    def _after_priv(self, ok: bool, out: str) -> None:
        self._set_log(out)
        self.app_win.show_toast("Operation completed." if ok else "Operation failed — check log output.")
        self.refresh_status()
