#!/usr/bin/env python3
import ctypes
import ctypes.util
import fcntl
import glob
import json
import os
import struct
import sys
import threading
import time


def _load_gtk_layer_shell():
    """Load libgtk-layer-shell before libwayland-client across all distros (runtime .so.0 or .so)."""
    candidates = ["libgtk-layer-shell.so.0"]
    found = ctypes.util.find_library("gtk-layer-shell")
    if found and found not in candidates:
        candidates.append(found)
    candidates.append("libgtk-layer-shell.so")
    for lib in candidates:
        try:
            ctypes.CDLL(lib)
            return
        except OSError:
            continue
    sys.exit("bc250-hud: libgtk-layer-shell.so.0 not found. Install gtk-layer-shell to use the Wayland HUD.")


_load_gtk_layer_shell()

import cairo
import gi
gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, GLib, Gtk, GtkLayerShell


# Linux DRM ioctl helpers (x86_64)
_IOC_WRITE = 1
_IOC_READ = 2


def _iow(t, nr, size):
    return (_IOC_WRITE << 30) | (size << 16) | (t << 8) | nr


def _iowr(t, nr, size):
    return ((_IOC_WRITE | _IOC_READ) << 30) | (size << 16) | (t << 8) | nr


_DRM_IOCTL_SET_CLIENT_CAP = _iow(ord("d"), 0x0D, 16)
_DRM_IOCTL_WAIT_VBLANK = _iowr(ord("d"), 0x3A, 24)
_DRM_IOCTL_AMDGPU_INFO = _iow(ord("d"), 0x45, 32)
_DRM_IOCTL_MODE_GETRESOURCES = _iowr(ord("d"), 0xA0, 64)
_DRM_IOCTL_MODE_GETCRTC = _iowr(ord("d"), 0xA1, 104)
_DRM_IOCTL_MODE_GETPROPERTY = _iowr(ord("d"), 0xAA, 64)
_DRM_IOCTL_MODE_GETPLANERESOURCES = _iowr(ord("d"), 0xB5, 16)
_DRM_IOCTL_MODE_GETPLANE = _iowr(ord("d"), 0xB6, 32)
_DRM_IOCTL_MODE_OBJ_GETPROPERTIES = _iowr(ord("d"), 0xB9, 32)

_DRM_VBLANK_RELATIVE = 0x1
_DRM_CLIENT_CAP_UNIVERSAL_PLANES = 2
_DRM_MODE_OBJECT_PLANE = 0xEEEEEEEE
_AMDGPU_INFO_READ_MMR_REG = 0x15
_GRBM_STATUS_DWORD_OFFSET = 0x2004
_GRBM_GUI_ACTIVE_BIT = 0x80000000


HUD_CONFIG_PATH = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"),
    "bc250-hud.json",
)

DEFAULT_HUD_CONFIG = {
    "position": "top-right",  # top-right, top-left, bottom-right, bottom-left
    "margin_x": 6,
    "margin_y": 6,
    "font_size": 9,
    "opacity": 0.72,
    "border_radius": 5,
    "text_color": "#eef2f7",
    "update_ms": 1000,
    "show_fps": True,
    "show_cpu_pct": True,
    "show_cpu_ghz": True,
    "show_cpu_temp": True,
    "show_gpu_pct": True,
    "show_gpu_ghz": True,
    "show_gpu_temp": True,
    "show_vram": True,
    "show_vram_temp": True,
    "show_ram": True,
    "show_mem": True,
    "show_mem_pct": True,
    "show_vrm_temp": True,
    "show_soc_temp": False,
    "show_fan_pct": True,
    "show_fan_rpm": False,
    "show_power": True,
}


def _safe_int(val, default, lo, hi):
    if isinstance(val, bool):
        return default
    try:
        return max(lo, min(hi, int(round(float(val)))))
    except (TypeError, ValueError):
        return default


def _safe_float(val, default, lo, hi):
    if isinstance(val, bool):
        return default
    try:
        v = float(val)
        if v != v or v in (float("inf"), float("-inf")):
            return default
        return max(lo, min(hi, v))
    except (TypeError, ValueError):
        return default


def load_hud_config(path=HUD_CONFIG_PATH):
    cfg = dict(DEFAULT_HUD_CONFIG)
    try:
        if os.path.exists(path):
            with open(path, "r") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
    except Exception:
        pass
    pos = str(cfg.get("position", "top-right"))
    if pos not in ("top-right", "top-left", "bottom-right", "bottom-left"):
        pos = "top-right"
    cfg["position"] = pos
    cfg["margin_x"] = _safe_int(cfg.get("margin_x"), 6, 0, 128)
    cfg["margin_y"] = _safe_int(cfg.get("margin_y"), 6, 0, 128)
    cfg["font_size"] = _safe_int(cfg.get("font_size"), 9, 7, 20)
    cfg["opacity"] = round(_safe_float(cfg.get("opacity"), 0.72, 0.0, 1.0), 2)
    cfg["border_radius"] = _safe_int(cfg.get("border_radius"), 5, 0, 20)
    cfg["update_ms"] = _safe_int(cfg.get("update_ms"), 1000, 250, 5000)
    col = str(cfg.get("text_color", "#eef2f7")).strip()
    if not (len(col) == 7 and col.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in col[1:])):
        col = "#eef2f7"
    cfg["text_color"] = col
    for k, dv in DEFAULT_HUD_CONFIG.items():
        if k.startswith("show_"):
            cfg[k] = bool(cfg.get(k, dv))
    return cfg


def read_text(path):
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except OSError:
        return None


def read_int(path):
    txt = read_text(path)
    if txt is None:
        return None
    try:
        return int(txt)
    except ValueError:
        return None


def find_hwmon():
    paths = {"k10temp": None, "amdgpu": None, "nct": None, "vram": None}
    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        name = read_text(os.path.join(d, "name"))
        if name in ("k10temp", "amdgpu") and paths[name] is None:
            paths[name] = d
        elif name in ("nct6686", "nct6687", "nct6683") and paths["nct"] is None:
            paths["nct"] = d
        elif name in ("bc250_memory", "bc250-memory") and paths["vram"] is None:
            paths["vram"] = d
    return paths


def find_drm_device():
    for p in sorted(glob.glob("/sys/class/drm/card*/device/mem_info_vram_used")):
        dev_dir = os.path.dirname(p)
        card_name = os.path.basename(os.path.dirname(dev_dir))
        return dev_dir, f"/dev/dri/{card_name}"
    return None, None


class DrmFpsMonitor:
    """Tracks presented display FPS by monitoring DRM CRTC/overlay framebuffer flips on vblank."""

    def __init__(self, card_path):
        self.card_path = card_path
        self._lock = threading.Lock()
        self._flips = 0
        self._last_sample = time.monotonic()
        self._active = False
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if not self.card_path or not os.path.exists(self.card_path):
            return
        self._thread = threading.Thread(target=self._run, name="drm-fps", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def pop_fps(self):
        now = time.monotonic()
        with self._lock:
            dt = now - self._last_sample
            flips = self._flips
            active = self._active
            self._flips = 0
            self._last_sample = now
        if not active or dt <= 0.05:
            return None
        return flips / dt

    def _discover_display(self, fd):
        res = bytearray(64)
        fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETRESOURCES, res)
        _, _, _, _, _, n_crtc, _, _, *_ = struct.unpack("<QQQQIIIIIIII", res)
        if n_crtc <= 0:
            return None, None, []

        crtcs = (ctypes.c_uint32 * n_crtc)()
        res2 = bytearray(
            struct.pack(
                "<QQQQIIIIIIII",
                0,
                ctypes.addressof(crtcs),
                0,
                0,
                0,
                n_crtc,
                0,
                0,
                0,
                0,
                0,
                0,
            )
        )
        fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETRESOURCES, res2)

        best_crtc = None
        best_idx = None
        best_refresh = -1
        cbuf = bytearray(104)
        for idx in range(n_crtc):
            cid = crtcs[idx]
            cbuf[:] = b"\x00" * 104
            struct.pack_into("<QII", cbuf, 0, 0, 0, cid)
            fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETCRTC, cbuf)
            _, _, crtc_id, fb_id, _, _, _, mode_valid = struct.unpack_from("<QIIIIIII", cbuf, 0)
            vrefresh = struct.unpack_from("<I", cbuf, 60)[0]
            if mode_valid and fb_id:
                if vrefresh > best_refresh:
                    best_refresh = vrefresh
                    best_crtc = crtc_id
                    best_idx = idx

        overlay_planes = []
        if best_crtc is not None:
            try:
                fcntl.ioctl(fd, _DRM_IOCTL_SET_CLIENT_CAP, struct.pack("<QQ", _DRM_CLIENT_CAP_UNIVERSAL_PLANES, 1))
                pr = bytearray(16)
                fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETPLANERESOURCES, pr)
                _, n_planes = struct.unpack("<QI", pr[:12])
                if n_planes > 0:
                    pids = (ctypes.c_uint32 * n_planes)()
                    pr2 = bytearray(struct.pack("<QI4x", ctypes.addressof(pids), n_planes))
                    fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETPLANERESOURCES, pr2)
                    for pid in pids:
                        if self._plane_type(fd, pid) == 0:  # Overlay plane
                            overlay_planes.append(int(pid))
            except OSError:
                pass

        return best_crtc, best_idx, overlay_planes

    def _plane_type(self, fd, plane_id):
        op = bytearray(struct.pack("<QQIII4x", 0, 0, 0, plane_id, _DRM_MODE_OBJECT_PLANE))
        fcntl.ioctl(fd, _DRM_IOCTL_MODE_OBJ_GETPROPERTIES, op)
        _, _, nprops, _, _ = struct.unpack("<QQIII4x", op)
        if nprops <= 0:
            return None
        props = (ctypes.c_uint32 * nprops)()
        vals = (ctypes.c_uint64 * nprops)()
        op2 = bytearray(
            struct.pack(
                "<QQIII4x",
                ctypes.addressof(props),
                ctypes.addressof(vals),
                nprops,
                plane_id,
                _DRM_MODE_OBJECT_PLANE,
            )
        )
        fcntl.ioctl(fd, _DRM_IOCTL_MODE_OBJ_GETPROPERTIES, op2)
        gp = bytearray(64)
        for i in range(nprops):
            gp[:] = b"\x00" * 64
            struct.pack_into("<QQII", gp, 0, 0, 0, props[i], 0)
            fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETPROPERTY, gp)
            pname = gp[24:56].split(b"\x00", 1)[0]
            if pname == b"type":
                return int(vals[i])
        return None

    def _run(self):
        fd = None
        vb_buf = bytearray(24)
        crtc_buf = bytearray(104)
        plane_buf = bytearray(32)
        unpack_u32 = struct.Struct("<I").unpack_from
        pack_vb = struct.Struct("<IIQ").pack_into
        pack_crtc = struct.Struct("<QII").pack_into
        pack_plane = struct.Struct("<I").pack_into
        unpack_plane = struct.Struct("<III").unpack_from

        while not self._stop.is_set():
            try:
                if fd is None:
                    fd = os.open(self.card_path, os.O_RDWR)

                crtc_id, crtc_idx, overlay_planes = self._discover_display(fd)
                if crtc_id is None:
                    with self._lock:
                        self._active = False
                    self._stop.wait(1.0)
                    continue

                vblank_flags = _DRM_VBLANK_RELATIVE | (crtc_idx << 1)
                prev_primary_fb = None
                prev_overlay_fbs = {}
                with self._lock:
                    self._active = True
                    self._flips = 0
                    self._last_sample = time.monotonic()

                while not self._stop.is_set():
                    vb_buf[:] = b"\x00" * 24
                    pack_vb(vb_buf, 0, vblank_flags, 1, 0)
                    fcntl.ioctl(fd, _DRM_IOCTL_WAIT_VBLANK, vb_buf)

                    crtc_buf[:] = b"\x00" * 104
                    pack_crtc(crtc_buf, 0, 0, 0, crtc_id)
                    fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETCRTC, crtc_buf)
                    primary_fb = unpack_u32(crtc_buf, 16)[0]
                    if primary_fb == 0:
                        # Display went inactive / DPMS off; re-discover
                        break

                    flipped = prev_primary_fb is not None and primary_fb != prev_primary_fb
                    prev_primary_fb = primary_fb

                    for pid in overlay_planes:
                        plane_buf[:] = b"\x00" * 32
                        pack_plane(plane_buf, 0, pid)
                        fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETPLANE, plane_buf)
                        _, p_crtc, p_fb = unpack_plane(plane_buf, 0)
                        if p_crtc == crtc_id and p_fb != 0:
                            old_fb = prev_overlay_fbs.get(pid)
                            if old_fb is not None and p_fb != old_fb:
                                flipped = True
                            prev_overlay_fbs[pid] = p_fb
                        else:
                            prev_overlay_fbs.pop(pid, None)

                    if flipped:
                        with self._lock:
                            self._flips += 1
            except OSError:
                with self._lock:
                    self._active = False
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    fd = None
                self._stop.wait(1.0)

        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


class Bc250Hud:
    def __init__(self):
        self.cfg = load_hud_config()
        self._cfg_mtime = self._get_cfg_mtime()
        self.hwmon = find_hwmon()
        self._vrm_temp_path = self._find_vrm_temp_path()
        self._vram_temp_path = self._find_vram_temp_path()
        self._tick_count = 0
        self.drm, self.drm_card = find_drm_device()
        self.prev_cpu = None
        self._gpu_samples = []
        self._gpu_clk_samples = []
        self._render_fd = self._open_render_node()
        self._update_timer_id = 0

        self.fps_monitor = DrmFpsMonitor(self.drm_card)
        self.fps_monitor.start()

        self.win = Gtk.Window()
        self.win.set_decorated(False)
        self.win.set_app_paintable(True)
        self._screen = self.win.get_screen()
        visual = self._screen.get_rgba_visual()
        if visual is not None:
            self.win.set_visual(visual)

        if not GtkLayerShell.is_supported():
            sys.exit("bc250-hud: Wayland wlr-layer-shell protocol is not supported by this compositor/session.")

        GtkLayerShell.init_for_window(self.win)
        GtkLayerShell.set_layer(self.win, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_namespace(self.win, "bc250-hud")
        GtkLayerShell.set_keyboard_mode(self.win, GtkLayerShell.KeyboardMode.NONE)
        GtkLayerShell.set_exclusive_zone(self.win, -1)

        self._css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            self._screen, self._css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self._apply_layout_and_style()

        box = Gtk.Box()
        box.set_name("hud-box")
        self.label = Gtk.Label()
        self.label.set_name("hud-label")
        self.label.set_xalign(0.0)
        box.add(self.label)
        self.win.add(box)

        self.win.connect("realize", self._make_click_through)
        self.win.connect("size-allocate", self._make_click_through)
        self.win.connect("destroy", self._on_destroy)

        self._sample_gpu_metrics()
        self.update_stats()
        self.win.show_all()
        self._make_click_through(self.win)
        GLib.timeout_add(250, self._sample_gpu_metrics)
        self._schedule_update_timer()

    def _get_cfg_mtime(self):
        try:
            return os.path.getmtime(HUD_CONFIG_PATH) if os.path.exists(HUD_CONFIG_PATH) else None
        except OSError:
            return None

    def _apply_layout_and_style(self):
        pos = self.cfg["position"]
        mx = self.cfg["margin_x"]
        my = self.cfg["margin_y"]

        GtkLayerShell.set_anchor(self.win, GtkLayerShell.Edge.TOP, pos.startswith("top"))
        GtkLayerShell.set_anchor(self.win, GtkLayerShell.Edge.BOTTOM, pos.startswith("bottom"))
        GtkLayerShell.set_anchor(self.win, GtkLayerShell.Edge.LEFT, pos.endswith("left"))
        GtkLayerShell.set_anchor(self.win, GtkLayerShell.Edge.RIGHT, pos.endswith("right"))
        GtkLayerShell.set_margin(self.win, GtkLayerShell.Edge.TOP, my if pos.startswith("top") else 0)
        GtkLayerShell.set_margin(self.win, GtkLayerShell.Edge.BOTTOM, my if pos.startswith("bottom") else 0)
        GtkLayerShell.set_margin(self.win, GtkLayerShell.Edge.LEFT, mx if pos.endswith("left") else 0)
        GtkLayerShell.set_margin(self.win, GtkLayerShell.Edge.RIGHT, mx if pos.endswith("right") else 0)

        css_data = f"""
        window {{
            background-color: transparent;
        }}
        #hud-box {{
            background-color: rgba(18, 20, 26, {self.cfg["opacity"]:.2f});
            border-radius: {self.cfg["border_radius"]}px;
            padding: 3px 7px;
            border: 1px solid rgba(255, 255, 255, 0.12);
        }}
        #hud-label {{
            color: {self.cfg["text_color"]};
            font-family: monospace;
            font-size: {self.cfg["font_size"]}px;
            font-weight: 600;
        }}
        """.encode("utf-8")
        self._css.load_from_data(css_data)
        if self.win.get_realized():
            self.win.queue_resize()

    def _schedule_update_timer(self):
        if self._update_timer_id:
            GLib.source_remove(self._update_timer_id)
            self._update_timer_id = 0
        self._update_timer_id = GLib.timeout_add(self.cfg["update_ms"], self.update_stats)

    def _maybe_reload_config(self):
        mt = self._get_cfg_mtime()
        if mt != self._cfg_mtime:
            old_ms = self.cfg["update_ms"]
            self.cfg = load_hud_config()
            self._cfg_mtime = mt
            self._apply_layout_and_style()
            if self.cfg["update_ms"] != old_ms:
                self._schedule_update_timer()

    def _read_fan_pwm_and_rpm(self):
        if self.hwmon.get("nct") is None:
            # Re-check once in case nct6687 loaded after HUD started
            refreshed = find_hwmon()
            if refreshed.get("nct"):
                self.hwmon["nct"] = refreshed["nct"]
        nct = self.hwmon.get("nct")
        if not nct:
            return None, None

        rpm = None
        active_ch = None
        if os.path.exists(os.path.join(nct, "fan2_input")):
            r2 = read_int(os.path.join(nct, "fan2_input"))
            if r2 is not None and r2 > 0:
                rpm = r2
                active_ch = "2"
        if active_ch is None:
            for p in sorted(glob.glob(os.path.join(nct, "fan*_input"))):
                r = read_int(p)
                if r is not None and r > 0:
                    rpm = r
                    active_ch = os.path.basename(p).replace("fan", "").replace("_input", "")
                    break

        pwm_pct = None
        for ch in ([active_ch] if active_ch else []) + ["2", "1"]:
            p_path = os.path.join(nct, f"pwm{ch}")
            val = read_int(p_path)
            if val is not None:
                pwm_pct = max(0.0, min(100.0, 100.0 * val / 255.0))
                break
        return pwm_pct, rpm

    def _find_vrm_temp_path(self):
        nct = self.hwmon.get("nct")
        if not nct:
            return None
        for lp in sorted(glob.glob(os.path.join(nct, "temp*_label"))):
            lbl = (read_text(lp) or "").lower()
            if "vrm" in lbl:
                ip = lp.replace("_label", "_input")
                if os.path.exists(ip):
                    return ip
        return None

    def _find_vram_temp_path(self):
        vdir = self.hwmon.get("vram")
        if vdir:
            for lp in sorted(glob.glob(os.path.join(vdir, "temp*_label"))):
                lbl = (read_text(lp) or "").lower()
                if "hotspot" in lbl:
                    ip = lp.replace("_label", "_input")
                    if os.path.exists(ip):
                        return ip
            p1 = os.path.join(vdir, "temp1_input")
            if os.path.exists(p1):
                return p1
        adir = self.hwmon.get("amdgpu")
        if adir:
            for lp in sorted(glob.glob(os.path.join(adir, "temp*_label"))):
                lbl = (read_text(lp) or "").lower()
                if lbl == "mem":
                    ip = lp.replace("_label", "_input")
                    if os.path.exists(ip):
                        return ip
        return None

    def _read_vrm_temp(self):
        if self._vrm_temp_path is None and self.hwmon.get("nct"):
            self._vrm_temp_path = self._find_vrm_temp_path()
        if not self._vrm_temp_path:
            return None
        val = read_int(self._vrm_temp_path)
        if val is not None and 0 < val < 150000:
            return val / 1000.0
        return None

    def _read_vram_temp(self):
        if self._vram_temp_path is None and self._tick_count % 30 == 0:
            refreshed = find_hwmon()
            if refreshed.get("vram"):
                self.hwmon["vram"] = refreshed["vram"]
                self._vram_temp_path = self._find_vram_temp_path()
        if not self._vram_temp_path:
            return None
        val = read_int(self._vram_temp_path)
        if val is not None and 0 < val < 150000:
            return val / 1000.0
        return None

    def _read_soc_temp(self):
        if not self.drm:
            return None
        try:
            with open(os.path.join(self.drm, "gpu_metrics"), "rb") as f:
                data = f.read(16)
            if len(data) >= 8:
                _, fmt_rev, _ = struct.unpack_from("<HBB", data, 0)
                if fmt_rev == 2:
                    t_soc = struct.unpack_from("<H", data, 6)[0]
                    if t_soc != 0xFFFF and 0 < t_soc < 15000:
                        return t_soc / 100.0
        except OSError:
            pass
        return None

    def _open_render_node(self):
        for path in sorted(glob.glob("/dev/dri/renderD*")):
            try:
                return os.open(path, os.O_RDWR)
            except OSError:
                continue
        return None

    def _on_destroy(self, *args):
        self.fps_monitor.stop()
        if self._render_fd is not None:
            try:
                os.close(self._render_fd)
            except OSError:
                pass
            self._render_fd = None
        Gtk.main_quit()

    def _make_click_through(self, widget, *args):
        gdk_win = widget.get_window()
        if gdk_win is not None:
            gdk_win.input_shape_combine_region(cairo.Region(), 0, 0)

    def _cpu_usage_pct(self):
        line = read_text("/proc/stat")
        if not line:
            return 0.0
        parts = line.splitlines()[0].split()
        vals = [int(x) for x in parts[1:9]]
        idle = vals[3] + vals[4]
        total = sum(vals)
        if self.prev_cpu is None:
            self.prev_cpu = (idle, total)
            return 0.0
        prev_idle, prev_total = self.prev_cpu
        self.prev_cpu = (idle, total)
        dt = total - prev_total
        di = idle - prev_idle
        if dt <= 0:
            return 0.0
        return max(0.0, min(100.0, 100.0 * (dt - di) / dt))

    def _cpu_mhz(self):
        txt = read_text("/proc/cpuinfo") or ""
        freqs = []
        for l in txt.splitlines():
            if l.startswith("cpu MHz"):
                try:
                    freqs.append(float(l.split(":", 1)[1]))
                except ValueError:
                    pass
        return (max(freqs), sum(freqs) / len(freqs)) if freqs else (0.0, 0.0)

    def _read_gpu_metrics_once(self):
        util = None
        clk_mhz = None

        # 1) Prefer hwmon freq1_input when cyan-skillfish-governor-smu fix-freq=true (>= 250 MHz)
        if self.hwmon["amdgpu"]:
            f1 = read_text(os.path.join(self.hwmon["amdgpu"], "freq1_input"))
            if f1:
                try:
                    mhz = int(f1) / 1_000_000.0
                    if mhz >= 250.0:
                        clk_mhz = mhz
                except ValueError:
                    pass

        if self.drm:
            # 2) AMD APU gpu_metrics v2.x:
            #    offset 28 = average_gfx_activity (uint16, centi-percent)
            #    offset 64 = average_gfxclk_frequency (uint16, MHz fallback)
            gm_path = os.path.join(self.drm, "gpu_metrics")
            try:
                with open(gm_path, "rb") as f:
                    data = f.read()
                if len(data) >= 66:
                    _, fmt_rev, _ = struct.unpack_from("<HBB", data, 0)
                    if fmt_rev == 2:
                        act = struct.unpack_from("<H", data, 28)[0]
                        if act != 0xFFFF:
                            util = max(0.0, min(100.0, act / 100.0))
                        if clk_mhz is None:
                            avg_clk = struct.unpack_from("<H", data, 64)[0]
                            if avg_clk != 0xFFFF:
                                clk_mhz = float(avg_clk)
            except OSError:
                pass

            # 2) Fallback for GPU utilization: sysfs gpu_busy_percent
            if util is None:
                busy = read_text(os.path.join(self.drm, "gpu_busy_percent"))
                if busy:
                    try:
                        util = max(0.0, min(100.0, float(busy)))
                    except ValueError:
                        pass

        # 3) Fallback for GPU utilization: GRBM_STATUS GUI_ACTIVE bit
        if util is None and self._render_fd is not None:
            try:
                buf = ctypes.create_string_buffer(4)
                arg = struct.pack(
                    "<QIIIIII",
                    ctypes.addressof(buf),
                    4,
                    _AMDGPU_INFO_READ_MMR_REG,
                    _GRBM_STATUS_DWORD_OFFSET,
                    1,
                    0xFFFFFFFF,
                    0,
                )
                fcntl.ioctl(self._render_fd, _DRM_IOCTL_AMDGPU_INFO, arg)
                reg = struct.unpack("<I", buf.raw)[0]
                util = 100.0 if (reg & _GRBM_GUI_ACTIVE_BIT) else 0.0
            except OSError:
                pass

        # 4) Fallback for GPU clock: hwmon freq1_input (Hz)
        if clk_mhz is None and self.hwmon["amdgpu"]:
            f1 = read_text(os.path.join(self.hwmon["amdgpu"], "freq1_input"))
            if f1:
                try:
                    clk_mhz = int(f1) / 1_000_000.0
                except ValueError:
                    pass

        return util, clk_mhz

    def _sample_gpu_metrics(self):
        util, clk_mhz = self._read_gpu_metrics_once()
        if util is not None:
            self._gpu_samples.append(util)
            if len(self._gpu_samples) > 8:
                self._gpu_samples.pop(0)
        if clk_mhz is not None:
            self._gpu_clk_samples.append(clk_mhz)
            if len(self._gpu_clk_samples) > 8:
                self._gpu_clk_samples.pop(0)
        return True

    def _unified_mem_gib(self):
        """Return (vram_gib, sys_ram_gib, total_used_gib, total_pct) without double-counting GTT.

        On BC-250 unified 16 GiB GDDR6:
        - mem_info_vram_used is from the dedicated BIOS UMA carveout (outside Linux MemTotal).
        - mem_info_gtt_used is dynamically allocated from Linux RAM (already inside MemTotal - MemAvailable).
        Therefore:
        - Total GPU memory (VRAM) = vram_used + gtt_used
        - CPU/OS System RAM       = max(0, (MemTotal - MemAvailable) - gtt_used)
        - Total Unified Used      = vram_used + max(MemTotal - MemAvailable, gtt_used) == VRAM + RAM
        - Total Unified Usable    = MemTotal + vram_total
        """
        txt = read_text("/proc/meminfo") or ""
        info = {}
        for l in txt.splitlines():
            k, _, rest = l.partition(":")
            parts = rest.strip().split()
            if parts:
                try:
                    info[k] = int(parts[0]) * 1024
                except ValueError:
                    pass
        linux_tot = info.get("MemTotal", 0)
        linux_avail = info.get("MemAvailable", 0)
        linux_used = max(0, linux_tot - linux_avail)

        vram_carveout_used = None
        vram_carveout_tot = 0
        gtt_used = None
        if self.drm:
            vu = read_text(os.path.join(self.drm, "mem_info_vram_used"))
            vt = read_text(os.path.join(self.drm, "mem_info_vram_total"))
            gu = read_text(os.path.join(self.drm, "mem_info_gtt_used"))
            if vu is not None and gu is not None:
                try:
                    vram_carveout_used = int(vu)
                    gtt_used = int(gu)
                    if vt is not None:
                        vram_carveout_tot = int(vt)
                except ValueError:
                    pass

        gib = 1024.0 ** 3
        if vram_carveout_used is not None and gtt_used is not None:
            gpu_vram = (vram_carveout_used + gtt_used) / gib
            sys_ram = max(0, linux_used - gtt_used) / gib
            total_used_bytes = vram_carveout_used + max(linux_used, gtt_used)
            total_usable_bytes = linux_tot + vram_carveout_tot
            total_pct = (
                max(0.0, min(100.0, 100.0 * total_used_bytes / total_usable_bytes))
                if total_usable_bytes > 0
                else 0.0
            )
            return gpu_vram, sys_ram, total_used_bytes / gib, total_pct

        total_pct = (
            max(0.0, min(100.0, 100.0 * linux_used / linux_tot))
            if linux_tot > 0
            else 0.0
        )
        return None, linux_used / gib, linux_used / gib, total_pct

    def update_stats(self):
        self._maybe_reload_config()
        self._tick_count += 1
        c = self.cfg
        sections = []

        if c.get("show_fps", True):
            fps = self.fps_monitor.pop_fps()
            fps_str = f"{fps:.0f}" if fps is not None else "--"
            sections.append(f"FPS {fps_str}")
        else:
            self.fps_monitor.pop_fps()

        cpu_parts = []
        if c.get("show_cpu_pct", True):
            cpu_parts.append(f"{self._cpu_usage_pct():.0f}%")
        else:
            self._cpu_usage_pct()
        if c.get("show_cpu_ghz", True):
            cpu_max_mhz, _ = self._cpu_mhz()
            cpu_parts.append(f"{cpu_max_mhz / 1000.0:.2f}GHz" if cpu_max_mhz > 0 else "--GHz")
        if c.get("show_cpu_temp", True):
            cpu_t = (
                read_text(os.path.join(self.hwmon["k10temp"], "temp1_input"))
                if self.hwmon["k10temp"]
                else None
            )
            cpu_parts.append(f"{int(cpu_t)/1000:.0f}°C" if cpu_t else "--")
        if cpu_parts:
            sections.append("CPU " + " ".join(cpu_parts))

        gpu_temp = "--"
        gpu_w = "--"
        if self.hwmon["amdgpu"]:
            d = self.hwmon["amdgpu"]
            gt = read_text(os.path.join(d, "temp1_input"))
            if gt:
                gpu_temp = f"{int(gt)/1000:.0f}°C"
            pw = read_text(os.path.join(d, "power1_input")) or read_text(
                os.path.join(d, "power1_average")
            )
            if pw:
                gpu_w = f"{int(pw)/1_000_000:.0f}W"

        if self._gpu_samples:
            gpu_pct_str = f"{sum(self._gpu_samples) / len(self._gpu_samples):.0f}%"
            self._gpu_samples.clear()
        else:
            val, _ = self._read_gpu_metrics_once()
            gpu_pct_str = f"{val:.0f}%" if val is not None else "--%"

        if self._gpu_clk_samples:
            gpu_mhz = sum(self._gpu_clk_samples) / len(self._gpu_clk_samples)
            self._gpu_clk_samples.clear()
        else:
            _, gpu_mhz = self._read_gpu_metrics_once()
        gpu_ghz_str = f"{gpu_mhz / 1000.0:.2f}GHz" if gpu_mhz is not None else "--GHz"

        gpu_parts = []
        if c.get("show_gpu_pct", True):
            gpu_parts.append(gpu_pct_str)
        if c.get("show_gpu_ghz", True):
            gpu_parts.append(gpu_ghz_str)
        if c.get("show_gpu_temp", True):
            gpu_parts.append(gpu_temp)
        if gpu_parts:
            sections.append("GPU " + " ".join(gpu_parts))

        if any(c.get(k, True) for k in ("show_vram", "show_vram_temp", "show_ram", "show_mem", "show_mem_pct")):
            gpu_vram, sys_ram, total_mem, mem_pct = self._unified_mem_gib()
            vram_temp = self._read_vram_temp() if c.get("show_vram_temp", True) else None
            vram_parts = []
            if c.get("show_vram", True):
                vram_parts.append(f"{gpu_vram:.1f}G" if gpu_vram is not None else "--")
            if c.get("show_vram_temp", True) and vram_temp is not None:
                vram_parts.append(f"{vram_temp:.0f}°C")
            if vram_parts:
                sections.append("VRAM " + " ".join(vram_parts))
            if c.get("show_ram", True):
                sections.append(f"RAM {sys_ram:.1f}G")
            if c.get("show_mem", True) or c.get("show_mem_pct", True):
                mparts = []
                if c.get("show_mem", True):
                    mparts.append(f"{total_mem:.1f}G")
                if c.get("show_mem_pct", True):
                    mparts.append(f"{mem_pct:.0f}%")
                sections.append("MEM " + " ".join(mparts))

        if c.get("show_vrm_temp", True):
            vrm_t = self._read_vrm_temp()
            if vrm_t is not None:
                sections.append(f"VRM {vrm_t:.0f}°C")

        if c.get("show_soc_temp", False):
            soc_t = self._read_soc_temp()
            sections.append(f"SOC {soc_t:.0f}°C" if soc_t is not None else "SOC --°C")

        if c.get("show_fan_pct", True) or c.get("show_fan_rpm", False):
            fan_pct, fan_rpm = self._read_fan_pwm_and_rpm()
            fparts = []
            if c.get("show_fan_pct", True):
                fparts.append(f"{fan_pct:.0f}%" if fan_pct is not None else "--%")
            if c.get("show_fan_rpm", False):
                fparts.append(f"{fan_rpm}R" if fan_rpm is not None else "--R")
            sections.append("FAN " + " ".join(fparts))

        if c.get("show_power", True):
            sections.append(f"PWR {gpu_w}")

        self.label.set_text(" | ".join(sections) if sections else "BC-250 HUD")
        return True


if __name__ == "__main__":
    Bc250Hud()
    Gtk.main()
