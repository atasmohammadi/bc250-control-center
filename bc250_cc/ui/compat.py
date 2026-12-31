"""Compatibility helpers for Libadwaita 1.0–1.6+ and GTK 4 across older & newer Linux distros.

Allows BC-250 Control Center to run seamlessly on:
- Arch / CachyOS / Fedora / Ubuntu 24.04+ (Libadwaita 1.4–1.6+)
- Debian 12 / Ubuntu 22.04 / Linux Mint 21 (Libadwaita 1.1–1.3)
"""

from __future__ import annotations

from typing import Callable, List, Optional, Tuple
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk


class CompatSwitchRow:
    """Wrapper giving a uniform .row / .get_active() / .set_active() interface across Adw 1.0–1.6+."""

    def __init__(self, title: str, subtitle: str = ""):
        if hasattr(Adw, "SwitchRow"):
            self._is_native = True
            self.widget = Adw.SwitchRow(title=title, subtitle=subtitle)
            self._switch = None
        else:
            self._is_native = False
            row = Adw.ActionRow(title=title, subtitle=subtitle)
            sw = Gtk.Switch()
            sw.set_valign(Gtk.Align.CENTER)
            row.add_suffix(sw)
            row.set_activatable_widget(sw)
            self.widget = row
            self._switch = sw

    def get_active(self) -> bool:
        return self.widget.get_active() if self._is_native else self._switch.get_active()

    def set_active(self, active: bool) -> None:
        if self._is_native:
            self.widget.set_active(active)
        else:
            self._switch.set_active(active)

    def connect_active(self, callback: Callable[..., None]) -> None:
        target = self.widget if self._is_native else self._switch
        target.connect("notify::active", callback)


def make_switch_row(title: str, subtitle: str = "") -> CompatSwitchRow:
    return CompatSwitchRow(title=title, subtitle=subtitle)


def build_split_shell(
    app_title: str,
    version_str: str,
    nav_list: Gtk.ListBox,
    content_header_widget: Gtk.Widget,
    content_stack: Gtk.Stack,
) -> Tuple[Gtk.Widget, Callable[[str], None]]:
    """Build sidebar + content split shell using Adw.NavigationSplitView (1.4+) or Gtk.Box fallback (1.0–1.3)."""
    if hasattr(Adw, "NavigationSplitView") and hasattr(Adw, "ToolbarView") and hasattr(Adw, "NavigationPage"):
        split = Adw.NavigationSplitView()
        split.set_min_sidebar_width(210)
        split.set_max_sidebar_width(250)

        sb_tb = Adw.ToolbarView()
        sb_hdr = Adw.HeaderBar()
        sb_hdr.set_show_end_title_buttons(False)
        sb_hdr.set_title_widget(Adw.WindowTitle(title="BC-250 CC", subtitle=version_str))
        sb_tb.add_top_bar(sb_hdr)
        sb_scroll = Gtk.ScrolledWindow()
        sb_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sb_scroll.set_child(nav_list)
        sb_tb.set_content(sb_scroll)
        split.set_sidebar(Adw.NavigationPage(child=sb_tb, title=app_title))

        ct_tb = Adw.ToolbarView()
        ct_hdr = Adw.HeaderBar()
        ct_hdr.set_title_widget(content_header_widget)
        ct_tb.add_top_bar(ct_hdr)
        ct_tb.set_content(content_stack)
        content_page = Adw.NavigationPage(child=ct_tb, title="Dashboard")
        split.set_content(content_page)
        return split, content_page.set_title

    # Fallback for Libadwaita 1.0–1.3 (Debian 12, Ubuntu 22.04, etc.)
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    hdr = Adw.HeaderBar()
    hdr.set_title_widget(content_header_widget)
    outer.append(hdr)

    body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    body.set_vexpand(True)
    sb_scroll = Gtk.ScrolledWindow()
    sb_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    sb_scroll.set_size_request(220, -1)
    sb_scroll.set_child(nav_list)
    body.append(sb_scroll)
    body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
    content_stack.set_hexpand(True)
    content_stack.set_vexpand(True)
    body.append(content_stack)
    outer.append(body)
    return outer, lambda _t: None


def show_dialog(
    parent: Gtk.Window,
    heading: str,
    body: str,
    responses: List[Tuple[str, str, Optional[str]]],  # (id, label, "suggested"|"destructive"|None)
    on_response: Callable[[str], None],
    extra_child: Optional[Gtk.Widget] = None,
) -> None:
    """Present a modal confirmation/input dialog cleanly across Libadwaita 1.0–1.6+."""
    if hasattr(Adw, "AlertDialog"):
        dlg = Adw.AlertDialog(heading=heading, body=body)
        if extra_child is not None:
            dlg.set_extra_child(extra_child)
        for rid, lbl, style in responses:
            dlg.add_response(rid, lbl)
            if style == "suggested":
                dlg.set_response_appearance(rid, Adw.ResponseAppearance.SUGGESTED)
            elif style == "destructive":
                dlg.set_response_appearance(rid, Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda _d, r: on_response(r))
        dlg.present(parent)
        return

    if hasattr(Adw, "MessageDialog"):
        dlg = Adw.MessageDialog(transient_for=parent, heading=heading, body=body)
        if extra_child is not None:
            dlg.set_extra_child(extra_child)
        for rid, lbl, style in responses:
            dlg.add_response(rid, lbl)
            if style == "suggested":
                dlg.set_response_appearance(rid, Adw.ResponseAppearance.SUGGESTED)
            elif style == "destructive":
                dlg.set_response_appearance(rid, Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda _d, r: on_response(r))
        dlg.present()
        return

    # Pure GTK4 fallback (Libadwaita 1.0–1.1)
    win = Gtk.Window(transient_for=parent, modal=True, title=heading)
    win.set_default_size(420, -1)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.set_margin_top(16)
    box.set_margin_bottom(16)
    box.set_margin_start(16)
    box.set_margin_end(16)
    lbl = Gtk.Label(label=body, wrap=True, xalign=0.0)
    box.append(lbl)
    if extra_child is not None:
        box.append(extra_child)
    responded = [False]
    btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
    for rid, lbl_txt, style in responses:
        b = Gtk.Button(label=lbl_txt)
        if style == "suggested":
            b.add_css_class("suggested-action")
        elif style == "destructive":
            b.add_css_class("destructive-action")

        def _clicked(_b, r=rid):
            if responded[0]:
                return
            responded[0] = True
            try:
                on_response(r)
            finally:
                win.close()

        b.connect("clicked", _clicked)
        btn_row.append(b)
    box.append(btn_row)
    win.set_child(box)
    win.present()
