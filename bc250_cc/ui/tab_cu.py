"""GPU 40-CU / WGP Unlock Manager tab with interactive 4x5 shader engine matrix."""

import threading
from typing import List
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ..configs import count_active_cus, load_cu_masks_config
from ..constants import DEFAULT_CU_MASKS, STOCK_CU_MASKS
from ..helper import run_privileged


SHADER_ROWS = [
    ("SE0.SH0", 0),
    ("SE0.SH1", 1),
    ("SE1.SH0", 2),
    ("SE1.SH1", 3),
]


class CuUnlockTab(Gtk.ScrolledWindow):
    def __init__(self, app_window):
        super().__init__()
        self.app_win = app_window
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self._masks: List[int] = load_cu_masks_config()
        self._buttons: List[List[Gtk.ToggleButton]] = []
        self._updating = False

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(16)
        root.set_margin_bottom(20)
        root.set_margin_start(18)
        root.set_margin_end(18)
        self.set_child(root)

        # ---- Header Info ----
        banner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        banner.add_css_class("stat-card")
        t = Gtk.Label(label="BC-250 RDNA 2 Compute Unit Topology (4 Shader Arrays × 5 WGPs = 40 CUs)", xalign=0.0)
        t.add_css_class("heading")
        sub = Gtk.Label(
            label=(
                "Stock BC-250 firmware enables WGP0–WGP2 (24 CUs, mask 0x07 per row) and disables WGP3–WGP4 (+16 CUs). "
                "Toggle individual WGPs below — if a specific unlocked WGP produces graphical artifacts under stress, "
                "disable just that WGP (losing only 2 CUs) and keep the rest unlocked!"
            ),
            xalign=0.0,
            wrap=True,
        )
        sub.add_css_class("dim-label")
        banner.append(t)
        banner.append(sub)
        root.append(banner)

        # ---- Summary Badges ----
        sum_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.lbl_cu_count = Gtk.Label()
        self.lbl_cu_count.add_css_class("badge-ok")
        self.lbl_mask_csv = Gtk.Label()
        self.lbl_mask_csv.add_css_class("mono")
        sum_row.append(self.lbl_cu_count)
        sum_row.append(self.lbl_mask_csv)
        root.append(sum_row)

        # ---- Interactive 4x5 WGP Grid ----
        grid_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        grid_card.add_css_class("chart-card")

        grid = Gtk.Grid(column_spacing=8, row_spacing=8)
        grid.set_halign(Gtk.Align.START)

        # Column headers
        grid.attach(Gtk.Label(label="Array"), 0, 0, 1, 1)
        for wgp in range(5):
            tag = "Stock" if wgp < 3 else "Unlock"
            hl = Gtk.Label(label=f"WGP{wgp}\nCU{wgp*2}-{wgp*2+1} ({tag})")
            hl.add_css_class("stat-title")
            grid.attach(hl, wgp + 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Mask"), 6, 0, 1, 1)

        self._row_mask_lbls: List[Gtk.Label] = []
        for r_idx, (row_name, _) in enumerate(SHADER_ROWS):
            rl = Gtk.Label(label=row_name, xalign=0.0)
            rl.add_css_class("mono")
            grid.attach(rl, 0, r_idx + 1, 1, 1)

            row_btns: List[Gtk.ToggleButton] = []
            for wgp in range(5):
                btn = Gtk.ToggleButton(label=f"{row_name}.{wgp}\n2 CU")
                btn.add_css_class("wgp-btn")
                if wgp >= 3:
                    btn.add_css_class("unlocked")
                btn.connect("toggled", self._on_wgp_toggled, r_idx, wgp)
                grid.attach(btn, wgp + 1, r_idx + 1, 1, 1)
                row_btns.append(btn)
            self._buttons.append(row_btns)

            ml = Gtk.Label(label="0x1f")
            ml.add_css_class("mono")
            ml.set_margin_start(8)
            grid.attach(ml, 6, r_idx + 1, 1, 1)
            self._row_mask_lbls.append(ml)

        grid_card.append(grid)
        root.append(grid_card)

        # ---- Quick Presets & Actions ----
        preset_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_all40 = Gtk.Button(label="Unlock All 40 CUs (0x1f)")
        btn_all40.connect("clicked", lambda _b: self.load_masks(list(DEFAULT_CU_MASKS)))
        preset_row.append(btn_all40)

        btn_36 = Gtk.Button(label="Safe 36 CUs (Drop WGP4 on SE1)")
        btn_36.connect("clicked", lambda _b: self.load_masks([0x1F, 0x1F, 0x0F, 0x0F]))
        preset_row.append(btn_36)

        btn_stock = Gtk.Button(label="Stock 24 CUs (0x07)")
        btn_stock.connect("clicked", lambda _b: self.load_masks(list(STOCK_CU_MASKS)))
        preset_row.append(btn_stock)
        root.append(preset_row)

        act_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_live = Gtk.Button(label="Apply Live Only (Test)")
        btn_live.connect("clicked", lambda _b: self._apply(persist=False, live=True))
        act_row.append(btn_live)

        btn_both = Gtk.Button(label="Apply Live & Save Boot Profile")
        btn_both.add_css_class("suggested-action")
        btn_both.connect("clicked", lambda _b: self._apply(persist=True, live=True))
        act_row.append(btn_both)

        btn_reload = Gtk.Button(label="Reload from Disk")
        btn_reload.connect("clicked", lambda _b: self.load_masks(load_cu_masks_config()))
        act_row.append(btn_reload)
        root.append(act_row)

        self.load_masks(self._masks)

    def get_masks(self) -> List[int]:
        return list(self._masks)

    def load_masks(self, masks: List[int]) -> None:
        self._updating = True
        self._masks = [int(m) & 0x1F for m in masks[:4]]
        while len(self._masks) < 4:
            self._masks.append(0x1F)
        for r_idx in range(4):
            m = self._masks[r_idx]
            for wgp in range(5):
                self._buttons[r_idx][wgp].set_active(bool(m & (1 << wgp)))
            self._row_mask_lbls[r_idx].set_text(f"0x{m:02x}")
        self._updating = False
        self._refresh_summary()

    def _on_wgp_toggled(self, btn: Gtk.ToggleButton, r_idx: int, wgp: int) -> None:
        if self._updating:
            return
        if btn.get_active():
            self._masks[r_idx] |= (1 << wgp)
        else:
            self._masks[r_idx] &= ~(1 << wgp)
        self._row_mask_lbls[r_idx].set_text(f"0x{self._masks[r_idx]:02x}")
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        cus = count_active_cus(self._masks)
        wgps = cus // 2
        self.lbl_cu_count.set_text(f"{cus} / 40 CUs ({wgps} WGPs)")
        csv = ",".join(f"0x{m:02x}" for m in self._masks)
        self.lbl_mask_csv.set_text(f"BC250_WGP_MASKS={csv}")

    def _apply(self, persist: bool, live: bool) -> None:
        masks_snapshot = list(self._masks)
        if count_active_cus(masks_snapshot) == 0:
            self.app_win.show_toast("Refusing to disable all 40 CUs (GPU would hang)!")
            return
        self.app_win.show_toast("Applying WGP/CU topology…")

        def worker():
            ok, out = run_privileged("apply-cu", {"masks": masks_snapshot, "persist": persist, "apply_live": live})
            self.app_win.safe_idle(self.app_win.show_toast, out.splitlines()[-1] if out else ("Done" if ok else "Failed"))

        threading.Thread(target=worker, daemon=True).start()
