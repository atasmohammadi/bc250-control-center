"""Custom high-DPI Cairo telemetry charts and interactive draggable curve editors for GTK4."""

from __future__ import annotations

from collections import deque
import math
from typing import Callable, Deque, Dict, List, Optional, Sequence, Tuple

import cairo
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk


def _finite(v: Optional[float]) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _hex_to_rgb(hex_color: str) -> Tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0


class TelemetryChart(Gtk.DrawingArea):
    """Smooth multi-series rolling telemetry chart with translucent area fills."""

    def __init__(
        self,
        title: str,
        series: List[Tuple[str, str, str]],  # (key, label, hex_color)
        y_min: float = 0.0,
        y_max: float = 100.0,
        y_unit: str = "",
        auto_scale: bool = False,
        max_points: int = 300,
        height: int = 190,
        hide_if_empty: Sequence[str] = (),
    ):
        super().__init__()
        self.title = title
        self.series = series
        self.y_min = y_min
        self.y_max = y_max
        self.y_unit = y_unit
        self.auto_scale = auto_scale
        self.max_points = max_points
        self.visible_points = 120
        self.hide_if_empty = set(hide_if_empty)
        self.data: Dict[str, Deque[Optional[float]]] = {
            k: deque(maxlen=max_points) for k, _, _ in series
        }
        self.set_content_height(height)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def set_window_seconds(self, seconds: int) -> None:
        self.visible_points = max(30, min(self.max_points, int(seconds)))
        self.queue_draw()

    def push(self, values: Dict[str, Optional[float]]) -> None:
        for key, _, _ in self.series:
            self.data[key].append(_finite(values.get(key)))
        self.queue_draw()

    def clear(self) -> None:
        for dq in self.data.values():
            dq.clear()
        self.queue_draw()

    def _draw(self, area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        pad_l, pad_r, pad_t, pad_b = 48.0, 14.0, 32.0, 22.0
        pw = max(10.0, w - pad_l - pad_r)
        ph = max(10.0, h - pad_t - pad_b)

        # Background
        cr.set_source_rgba(0.065, 0.075, 0.105, 1.0)
        cr.rectangle(0, 0, w, h)
        cr.fill()

        # Title + live legend
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(11.5)
        cr.set_source_rgba(0.92, 0.94, 0.98, 0.92)
        cr.move_to(10, 18)
        cr.show_text(self.title)

        # Determine Y bounds
        ymin, ymax = self.y_min, self.y_max
        if self.auto_scale:
            vals = [v for dq in self.data.values() for v in list(dq)[-self.visible_points :] if v is not None and math.isfinite(v)]
            if vals:
                vmax = max(vals)
                ymax = max(self.y_max, math.ceil(vmax * 1.15 / 10.0) * 10.0)

        # Gridlines
        cr.set_line_width(1.0)
        cr.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(9.5)
        steps = 4
        for i in range(steps + 1):
            frac = i / steps
            y = pad_t + ph * (1.0 - frac)
            val = ymin + (ymax - ymin) * frac
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.07)
            cr.move_to(pad_l, y)
            cr.line_to(pad_l + pw, y)
            cr.stroke()

            cr.set_source_rgba(0.75, 0.80, 0.88, 0.65)
            lbl = f"{val:.1f}{self.y_unit}" if (ymax - ymin) <= 6 else f"{val:.0f}{self.y_unit}"
            ext = cr.text_extents(lbl)
            cr.move_to(pad_l - ext.width - 6, y + 3.5)
            cr.show_text(lbl)

        # Vertical guide lines
        for i in range(1, 5):
            x = pad_l + pw * (i / 5.0)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.04)
            cr.move_to(x, pad_t)
            cr.line_to(x, pad_t + ph)
            cr.stroke()

        # Draw legend on top right
        lx = w - 10
        cr.set_font_size(10.0)
        for key, label, color in reversed(self.series):
            dq = self.data[key]
            cur = dq[-1] if dq else None
            if cur is None and key in self.hide_if_empty and not any(v is not None for v in dq):
                continue
            val_str = "--" if cur is None else (f"{cur:.2f}" if (ymax - ymin) <= 6 else f"{cur:.0f}")
            txt = f"{label}: {val_str}{self.y_unit}"
            ext = cr.text_extents(txt)
            lx -= ext.width + 18
            r, g, b = _hex_to_rgb(color)
            cr.set_source_rgba(r, g, b, 0.95)
            cr.arc(lx + 4, 14, 3.5, 0, math.tau)
            cr.fill()
            cr.set_source_rgba(0.88, 0.91, 0.96, 0.88)
            cr.move_to(lx + 11, 17.5)
            cr.show_text(txt)

        # Plot border
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.12)
        cr.rectangle(pad_l, pad_t, pw, ph)
        cr.stroke()

        # Draw series curves
        n_vis = self.visible_points
        for key, _, color in self.series:
            pts_raw = list(self.data[key])[-n_vis:]
            if len(pts_raw) < 2:
                continue
            r, g, b = _hex_to_rgb(color)
            coords: List[Tuple[float, float]] = []
            offset = n_vis - len(pts_raw)
            for idx, v in enumerate(pts_raw):
                if v is None:
                    continue
                x = pad_l + pw * ((offset + idx) / max(1, n_vis - 1))
                norm = max(0.0, min(1.0, (v - ymin) / max(1e-6, ymax - ymin)))
                y = pad_t + ph * (1.0 - norm)
                coords.append((x, y))
            if len(coords) < 2:
                continue

            # Translucent area fill
            pat = cairo.LinearGradient(0, pad_t, 0, pad_t + ph)
            pat.add_color_stop_rgba(0.0, r, g, b, 0.24)
            pat.add_color_stop_rgba(1.0, r, g, b, 0.01)
            cr.move_to(coords[0][0], pad_t + ph)
            for x, y in coords:
                cr.line_to(x, y)
            cr.line_to(coords[-1][0], pad_t + ph)
            cr.close_path()
            cr.set_source(pat)
            cr.fill()

            # Stroke line
            cr.set_source_rgba(r, g, b, 0.96)
            cr.set_line_width(1.8)
            cr.move_to(*coords[0])
            for x, y in coords[1:]:
                cr.line_to(x, y)
            cr.stroke()

            # Current value dot
            cr.arc(coords[-1][0], coords[-1][1], 3.0, 0, math.tau)
            cr.fill()

        # Time window label
        cr.set_source_rgba(0.7, 0.75, 0.85, 0.55)
        cr.set_font_size(9.0)
        cr.move_to(pad_l, h - 6)
        cr.show_text(f"-{n_vis}s")
        cr.move_to(pad_l + pw - 22, h - 6)
        cr.show_text("now")


class InteractiveCurveEditor(Gtk.DrawingArea):
    """Draggable curve graph editor (used for GPU V/F curve and Fan PWM curve)."""

    def __init__(
        self,
        title: str,
        x_label: str,
        y_label: str,
        x_min: float,
        x_max: float,
        y_min: float,
        y_max: float,
        x_step: float = 25.0,
        y_step: float = 5.0,
        x_unit: str = "MHz",
        y_unit: str = "mV",
        line_color: str = "#38bdf8",
        zones: Optional[List[Tuple[float, float, Tuple[float, float, float, float]]]] = None,
        on_changed: Optional[Callable[[List[Tuple[float, float]]], None]] = None,
        height: int = 270,
    ):
        super().__init__()
        self.title = title
        self.x_label = x_label
        self.y_label = y_label
        self.x_min = x_min
        self.x_max = x_max
        self.y_min = y_min
        self.y_max = y_max
        self.x_step = max(1e-3, float(x_step))
        self.y_step = max(1e-3, float(y_step))
        self.x_unit = x_unit
        self.y_unit = y_unit
        self.line_color = line_color
        self.zones = zones or []
        self.on_changed = on_changed

        self.points: List[Tuple[float, float]] = []
        self.live_point: Optional[Tuple[float, float]] = None
        self.drag_idx: Optional[int] = None
        self.hover_idx: Optional[int] = None
        self.pad = (58.0, 22.0, 34.0, 36.0)

        self.set_content_height(height)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

        # Mouse controllers (GTK 4)
        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        drag.connect("cancel", lambda _g, _seq: self._on_drag_end(_g, 0.0, 0.0))
        self.add_controller(drag)

        click_left = Gtk.GestureClick()
        click_left.set_button(1)
        click_left.connect("pressed", self._on_left_press)
        self.add_controller(click_left)

        click_right = Gtk.GestureClick()
        click_right.set_button(3)
        click_right.connect("pressed", self._on_right_press)
        self.add_controller(click_right)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.add_controller(motion)

    def set_points(self, points: List[Tuple[float, float]], notify: bool = False) -> None:
        self.drag_idx = None
        self.hover_idx = None
        self.set_cursor_from_name(None)
        clean = [(float(x), float(y)) for x, y in points if _finite(x) is not None and _finite(y) is not None]
        self.points = sorted(clean, key=lambda p: p[0])
        self.queue_draw()
        if notify and self.on_changed:
            self.on_changed(list(self.points))

    def set_live_point(self, x: Optional[float], y: Optional[float]) -> None:
        fx, fy = _finite(x), _finite(y)
        self.live_point = (fx, fy) if (fx is not None and fy is not None) else None
        self.queue_draw()

    def _plot_rect(self, w: Optional[int] = None, h: Optional[int] = None) -> Tuple[float, float, float, float]:
        width = max(100, w if w is not None else self.get_width())
        height = max(100, h if h is not None else self.get_height())
        pl, pr, pt, pb = self.pad
        return pl, pt, max(10.0, width - pl - pr), max(10.0, height - pt - pb)

    def _to_px(self, x: float, y: float, w: Optional[int] = None, h: Optional[int] = None) -> Tuple[float, float]:
        pl, pt, pw, ph = self._plot_rect(w, h)
        nx = (x - self.x_min) / max(1e-6, self.x_max - self.x_min)
        ny = (y - self.y_min) / max(1e-6, self.y_max - self.y_min)
        return pl + nx * pw, pt + (1.0 - ny) * ph

    def _from_px(self, px: float, py: float) -> Tuple[float, float]:
        pl, pt, pw, ph = self._plot_rect()
        nx = max(0.0, min(1.0, (px - pl) / pw))
        ny = max(0.0, min(1.0, 1.0 - (py - pt) / ph))
        x = self.x_min + nx * (self.x_max - self.x_min)
        y = self.y_min + ny * (self.y_max - self.y_min)
        x = round(x / self.x_step) * self.x_step
        y = round(y / self.y_step) * self.y_step
        return max(self.x_min, min(self.x_max, x)), max(self.y_min, min(self.y_max, y))

    def _hit_test(self, px: float, py: float, radius: float = 13.0) -> Optional[int]:
        best_i = None
        best_d = radius
        for i, (x, y) in enumerate(self.points):
            cx, cy = self._to_px(x, y)
            d = math.hypot(px - cx, py - cy)
            if d <= best_d:
                best_d = d
                best_i = i
        return best_i

    def _on_motion(self, _ctrl, x: float, y: float) -> None:
        if self.drag_idx is not None:
            return
        idx = self._hit_test(x, y)
        if idx != self.hover_idx:
            self.hover_idx = idx
            self.set_cursor_from_name("grab" if idx is not None else None)
            self.queue_draw()

    def _on_leave(self, _ctrl) -> None:
        if self.drag_idx is None and self.hover_idx is not None:
            self.hover_idx = None
            self.set_cursor_from_name(None)
            self.queue_draw()

    def _on_left_press(self, _ctrl, n_press: int, x: float, y: float) -> None:
        if self.drag_idx is not None:
            return
        pl, pt, pw, ph = self._plot_rect()
        if not (pl <= x <= pl + pw and pt <= y <= pt + ph):
            return
        if n_press == 2 and self._hit_test(x, y) is None:
            vx, vy = self._from_px(x, y)
            if all(abs(p[0] - vx) >= self.x_step * 0.5 for p in self.points):
                self.points.append((vx, vy))
                self.points.sort(key=lambda p: p[0])
                self.queue_draw()
                if self.on_changed:
                    self.on_changed(list(self.points))

    def _on_right_press(self, _ctrl, _n_press: int, x: float, y: float) -> None:
        if self.drag_idx is not None:
            return
        idx = self._hit_test(x, y)
        if idx is not None and len(self.points) > 2:
            self.points.pop(idx)
            self.hover_idx = None
            self.set_cursor_from_name(None)
            self.queue_draw()
            if self.on_changed:
                self.on_changed(list(self.points))

    def _on_drag_begin(self, _gesture, start_x: float, start_y: float) -> None:
        self._drag_origin = (start_x, start_y)
        self.drag_idx = self._hit_test(start_x, start_y)
        if self.drag_idx is not None:
            self.set_cursor_from_name("grabbing")

    def _on_drag_update(self, _gesture, offset_x: float, offset_y: float) -> None:
        if self.drag_idx is None or not (0 <= self.drag_idx < len(self.points)):
            return
        px = self._drag_origin[0] + offset_x
        py = self._drag_origin[1] + offset_y
        vx, vy = self._from_px(px, py)
        lo = max(self.x_min, self.points[self.drag_idx - 1][0] + self.x_step) if self.drag_idx > 0 else self.x_min
        hi = min(self.x_max, self.points[self.drag_idx + 1][0] - self.x_step) if self.drag_idx < len(self.points) - 1 else self.x_max
        if lo <= hi:
            vx = max(lo, min(hi, vx))
        else:
            vx = self.points[self.drag_idx][0]
        self.points[self.drag_idx] = (vx, vy)
        self.queue_draw()
        if self.on_changed:
            self.on_changed(list(self.points))

    def _on_drag_end(self, _gesture, _ox: float, _oy: float) -> None:
        self.drag_idx = None
        self.hover_idx = None
        self.set_cursor_from_name(None)
        self.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        pl, pt, pw, ph = self._plot_rect()

        # Background
        cr.set_source_rgba(0.065, 0.075, 0.105, 1.0)
        cr.rectangle(0, 0, w, h)
        cr.fill()

        # Title + hint
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(12.0)
        cr.set_source_rgba(0.92, 0.94, 0.98, 0.95)
        cr.move_to(12, 20)
        cr.show_text(self.title)

        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(10.0)
        cr.set_source_rgba(0.70, 0.75, 0.85, 0.65)
        hint = "Drag points • Double-click to add • Right-click point to remove"
        ext = cr.text_extents(hint)
        cr.move_to(w - ext.width - 14, 20)
        cr.show_text(hint)

        # Optional background safety zones (e.g. GPU voltage warning bands)
        for z_low, z_high, rgba in self.zones:
            _, y_top = self._to_px(self.x_min, min(self.y_max, z_high))
            _, y_bot = self._to_px(self.x_min, max(self.y_min, z_low))
            if y_bot > y_top:
                cr.set_source_rgba(*rgba)
                cr.rectangle(pl, y_top, pw, y_bot - y_top)
                cr.fill()

        # Gridlines & axis labels
        cr.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(9.5)
        cr.set_line_width(1.0)

        for i in range(6):
            frac = i / 5.0
            y = pt + ph * (1.0 - frac)
            val = self.y_min + (self.y_max - self.y_min) * frac
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.08)
            cr.move_to(pl, y)
            cr.line_to(pl + pw, y)
            cr.stroke()
            cr.set_source_rgba(0.78, 0.83, 0.90, 0.75)
            lbl = f"{val:.0f}{self.y_unit}"
            ext = cr.text_extents(lbl)
            cr.move_to(pl - ext.width - 7, y + 3.5)
            cr.show_text(lbl)

        for i in range(6):
            frac = i / 5.0
            x = pl + pw * frac
            val = self.x_min + (self.x_max - self.x_min) * frac
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.08)
            cr.move_to(x, pt)
            cr.line_to(x, pt + ph)
            cr.stroke()
            cr.set_source_rgba(0.78, 0.83, 0.90, 0.75)
            lbl = f"{val:.0f}{self.x_unit}"
            ext = cr.text_extents(lbl)
            cr.move_to(x - ext.width / 2.0, pt + ph + 16)
            cr.show_text(lbl)

        # Border
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.14)
        cr.rectangle(pl, pt, pw, ph)
        cr.stroke()

        # Curve fill + line (with flat clamping left of first point and right of last point)
        if self.points:
            r, g, b = _hex_to_rgb(self.line_color)
            px_pts = [self._to_px(x, y) for x, y in self.points]
            left_x = pl
            right_x = pl + pw

            # Shaded area
            pat = cairo.LinearGradient(0, pt, 0, pt + ph)
            pat.add_color_stop_rgba(0.0, r, g, b, 0.25)
            pat.add_color_stop_rgba(1.0, r, g, b, 0.02)
            cr.move_to(left_x, pt + ph)
            cr.line_to(left_x, px_pts[0][1])
            for cx, cy in px_pts:
                cr.line_to(cx, cy)
            cr.line_to(right_x, px_pts[-1][1])
            cr.line_to(right_x, pt + ph)
            cr.close_path()
            cr.set_source(pat)
            cr.fill()

            # Flat clamp dashed extensions
            cr.set_source_rgba(r, g, b, 0.55)
            cr.set_line_width(1.6)
            cr.set_dash([4.0, 4.0])
            cr.move_to(left_x, px_pts[0][1])
            cr.line_to(px_pts[0][0], px_pts[0][1])
            cr.move_to(px_pts[-1][0], px_pts[-1][1])
            cr.line_to(right_x, px_pts[-1][1])
            cr.stroke()
            cr.set_dash([])

            # Main curve segments
            cr.set_source_rgba(r, g, b, 0.98)
            cr.set_line_width(2.4)
            cr.move_to(*px_pts[0])
            for cx, cy in px_pts[1:]:
                cr.line_to(cx, cy)
            cr.stroke()

            # Control points
            for i, ((vx, vy), (cx, cy)) in enumerate(zip(self.points, px_pts)):
                active = (i == self.drag_idx) or (i == self.hover_idx)
                rad = 7.5 if active else 5.5
                cr.set_source_rgba(0.08, 0.10, 0.14, 1.0)
                cr.arc(cx, cy, rad + 2.0, 0, math.tau)
                cr.fill()
                cr.set_source_rgba(1.0, 1.0, 1.0, 1.0) if active else cr.set_source_rgba(r, g, b, 1.0)
                cr.arc(cx, cy, rad, 0, math.tau)
                cr.fill()

                # Point value pill on hover/drag or every point if <= 8 points
                if active or len(self.points) <= 8:
                    badge = f"{vx:.0f}{self.x_unit} · {vy:.0f}{self.y_unit}" if active else f"{vy:.0f}"
                    cr.set_font_size(10.0 if active else 8.8)
                    ext = cr.text_extents(badge)
                    bx = max(pl + 4, min(pl + pw - ext.width - 10, cx - ext.width / 2.0))
                    by = max(pt + 16, cy - 13)
                    if active:
                        cr.set_source_rgba(0.08, 0.11, 0.16, 0.92)
                        cr.rectangle(bx - 5, by - 11, ext.width + 10, 15)
                        cr.fill()
                        cr.set_source_rgba(r, g, b, 0.9)
                        cr.set_line_width(1.0)
                        cr.rectangle(bx - 5, by - 11, ext.width + 10, 15)
                        cr.stroke()
                    cr.set_source_rgba(0.96, 0.98, 1.0, 0.95 if active else 0.72)
                    cr.move_to(bx, by)
                    cr.show_text(badge)

        # Live hardware operating point crosshair
        if self.live_point is not None:
            lx, ly = self.live_point
            clx = max(self.x_min, min(self.x_max, lx))
            cly = max(self.y_min, min(self.y_max, ly))
            cx, cy = self._to_px(clx, cly)

            cr.set_source_rgba(0.20, 0.95, 0.60, 0.35)
            cr.set_line_width(1.0)
            cr.set_dash([3.0, 3.0])
            cr.move_to(pl, cy)
            cr.line_to(pl + pw, cy)
            cr.move_to(cx, pt)
            cr.line_to(cx, pt + ph)
            cr.stroke()
            cr.set_dash([])

            cr.set_source_rgba(0.20, 0.95, 0.60, 0.28)
            cr.arc(cx, cy, 10.0, 0, math.tau)
            cr.fill()
            cr.set_source_rgba(0.25, 0.98, 0.62, 1.0)
            cr.arc(cx, cy, 4.5, 0, math.tau)
            cr.fill()


class UnifiedMemoryBar(Gtk.DrawingArea):
    """Visual stacked bar for unified 16 GB GDDR6 memory (VRAM + System RAM + Free)."""

    def __init__(self, height: int = 34):
        super().__init__()
        self.vram_gib = 0.0
        self.ram_gib = 0.0
        self.usable_gib = 15.34
        self.set_content_height(height)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def update_values(self, vram_gib: float, ram_gib: float, usable_gib: float) -> None:
        self.vram_gib = max(0.0, _finite(vram_gib) or 0.0)
        self.ram_gib = max(0.0, _finite(ram_gib) or 0.0)
        self.usable_gib = max(1.0, _finite(usable_gib) or 15.34)
        self.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        bar_h = 18.0
        y0 = 2.0
        v_frac = min(1.0, self.vram_gib / self.usable_gib)
        r_frac = min(1.0 - v_frac, self.ram_gib / self.usable_gib)

        # Track
        cr.set_source_rgba(0.14, 0.16, 0.22, 1.0)
        cr.rectangle(0, y0, w, bar_h)
        cr.fill()

        # VRAM segment (violet)
        vw = w * v_frac
        if vw > 1:
            cr.set_source_rgba(0.66, 0.35, 0.98, 0.92)
            cr.rectangle(0, y0, vw, bar_h)
            cr.fill()

        # System RAM segment (sky blue)
        rw = w * r_frac
        if rw > 1:
            cr.set_source_rgba(0.22, 0.72, 0.98, 0.92)
            cr.rectangle(vw, y0, rw, bar_h)
            cr.fill()

        # Border
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.16)
        cr.set_line_width(1.0)
        cr.rectangle(0.5, y0 + 0.5, w - 1, bar_h - 1)
        cr.stroke()

        # Legend beneath
        cr.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(9.5)
        tot = self.vram_gib + self.ram_gib
        pct = min(100.0, 100.0 * tot / self.usable_gib)
        free = max(0.0, self.usable_gib - tot)
        cr.set_source_rgba(0.84, 0.88, 0.95, 0.85)
        cr.move_to(2, h - 2)
        cr.show_text(
            f"■ VRAM {self.vram_gib:.1f}G   ■ RAM {self.ram_gib:.1f}G   ■ Free {free:.1f}G   "
            f"|  Total {tot:.1f} / {self.usable_gib:.1f} GiB ({pct:.0f}%)"
        )


class PerCoreBarChart(Gtk.DrawingArea):
    """Shows live effective frequency of every CPU core against target boost clock."""

    def __init__(self, height: int = 125):
        super().__init__()
        self.core_eff_mhz: List[float] = []
        self.core_target_mhz: List[int] = []
        self.max_mhz = 4200.0
        self.set_content_height(height)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def update_cores(self, eff_mhz: List[float], target_mhz: List[int]) -> None:
        self.core_eff_mhz = [max(0.0, _finite(x) or 0.0) for x in eff_mhz]
        self.core_target_mhz = [max(0, int(x)) for x in target_mhz if _finite(x) is not None]
        peak = max(self.core_eff_mhz + [float(x) for x in self.core_target_mhz] + [3800.0])
        self.max_mhz = max(4000.0, math.ceil(peak / 500.0) * 500.0)
        self.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        cr.set_source_rgba(0.065, 0.075, 0.105, 1.0)
        cr.rectangle(0, 0, w, h)
        cr.fill()

        n = len(self.core_eff_mhz)
        if n == 0:
            return

        pad_l, pad_r, pad_t, pad_b = 12.0, 12.0, 24.0, 20.0
        pw = max(10.0, w - pad_l - pad_r)
        ph = max(10.0, h - pad_t - pad_b)

        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(11.0)
        cr.set_source_rgba(0.90, 0.93, 0.98, 0.90)
        cr.move_to(12, 16)
        cr.show_text(f"Per-Core Effective Clocks ({n} Physical Cores)")

        gap = 8.0
        bw = max(4.0, (pw - gap * (n - 1)) / n)
        cr.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)

        for i, mhz in enumerate(self.core_eff_mhz):
            x = pad_l + i * (bw + gap)
            # Track
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.06)
            cr.rectangle(x, pad_t, bw, ph)
            cr.fill()

            # Target tick if available
            if i < len(self.core_target_mhz) and self.core_target_mhz[i] > 0:
                tf = max(0.0, min(1.0, self.core_target_mhz[i] / self.max_mhz))
                ty = pad_t + ph * (1.0 - tf)
                cr.set_source_rgba(0.98, 0.78, 0.25, 0.8)
                cr.set_line_width(1.6)
                cr.move_to(x, ty)
                cr.line_to(x + bw, ty)
                cr.stroke()

            # Effective bar
            ef = max(0.0, min(1.0, mhz / self.max_mhz))
            bh = ph * ef
            by = pad_t + ph - bh
            cr.set_source_rgba(0.22, 0.75, 0.98, 0.88)
            cr.rectangle(x + 2, by, bw - 4, bh)
            cr.fill()

            # Value label
            cr.set_font_size(9.0)
            cr.set_source_rgba(0.92, 0.95, 1.0, 0.90)
            val_lbl = f"{mhz / 1000.0:.2f}"
            ext = cr.text_extents(val_lbl)
            cr.move_to(x + (bw - ext.width) / 2.0, max(pad_t + 10, by - 3))
            cr.show_text(val_lbl)

            # Core label
            cr.set_source_rgba(0.70, 0.76, 0.86, 0.75)
            clbl = f"C{i}"
            ext = cr.text_extents(clbl)
            cr.move_to(x + (bw - ext.width) / 2.0, h - 5)
            cr.show_text(clbl)
