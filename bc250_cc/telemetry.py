"""Real-time hardware telemetry collector for AMD BC-250 (zero root required)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import fcntl
import glob
import os
import struct
import threading
import time
from typing import Dict, List, Optional, Tuple

from .constants import BC250_PCI_DEVICE, BC250_PCI_VENDOR

# Linux DRM ioctl helpers (x86_64)
_IOC_WRITE = 1
_IOC_READ = 2


def _iow(t: int, nr: int, size: int) -> int:
    return (_IOC_WRITE << 30) | (size << 16) | (t << 8) | nr


def _iowr(t: int, nr: int, size: int) -> int:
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
_AMDGPU_INFO_SENSOR = 0x1D
_AMDGPU_SENSOR_VDDNB = 0x6
_AMDGPU_SENSOR_VDDGFX = 0x7
_GRBM_STATUS_DWORD_OFFSET = 0x2004
_GRBM_GUI_ACTIVE_BIT = 0x80000000


def read_text(path: str) -> Optional[str]:
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except OSError:
        return None


def read_int(path: str) -> Optional[int]:
    txt = read_text(path)
    if txt is None:
        return None
    try:
        return int(txt)
    except ValueError:
        return None


@dataclass
class TelemetrySnapshot:
    timestamp: float = 0.0
    fps: Optional[float] = None
    display_refresh_hz: int = 0

    cpu_pct: float = 0.0
    cpu_max_ghz: float = 0.0
    cpu_avg_ghz: float = 0.0
    cpu_target_ghz: float = 0.0
    cpu_temp_c: Optional[float] = None
    cpu_mv: Optional[int] = None
    cpu_threads: int = 0
    core_eff_mhz: List[float] = field(default_factory=list)
    core_target_mhz: List[int] = field(default_factory=list)
    core_temps_c: List[Optional[float]] = field(default_factory=list)

    gpu_pct: Optional[float] = None
    gpu_ghz: Optional[float] = None
    gpu_temp_c: Optional[float] = None
    soc_temp_c: Optional[float] = None
    vrm_temp_c: Optional[float] = None
    vram_temp_c: Optional[float] = None
    vram_avg_temp_c: Optional[float] = None
    gpu_mv: Optional[int] = None
    socket_power_w: Optional[float] = None
    gfx_power_w: Optional[float] = None
    soc_power_w: Optional[float] = None

    vram_gib: float = 0.0
    vram_carveout_gib: float = 0.0
    gtt_used_gib: float = 0.0
    ram_gib: float = 0.0
    mem_used_gib: float = 0.0
    mem_usable_gib: float = 15.34
    mem_pct: float = 0.0

    fan_rpm: Optional[int] = None
    fan_pwm_pct: Optional[float] = None
    fan_channels: Dict[str, int] = field(default_factory=dict)
    pwm_channels: Dict[str, int] = field(default_factory=dict)

    @property
    def clock_stretch_pct(self) -> float:
        if self.cpu_target_ghz > 0.5 and self.cpu_max_ghz > 0.0:
            diff = max(0.0, self.cpu_target_ghz - self.cpu_max_ghz)
            return min(100.0, 100.0 * diff / self.cpu_target_ghz)
        return 0.0


@dataclass
class HardwareInfo:
    is_bc250: bool = False
    cpu_model: str = "Unknown"
    threads: int = 0
    cores: int = 0
    drm_dev: Optional[str] = None
    drm_card: Optional[str] = None
    vram_carveout_mib: int = 0
    gtt_total_mib: int = 0
    mem_total_gib: float = 0.0
    has_nct_fan: bool = False
    nct_name: str = ""
    has_vrm_temp: bool = False
    has_vram_temp: bool = False
    vram_temp_source: str = ""
    kernel_release: str = ""
    cmdline: str = ""


def detect_bc250_hardware() -> HardwareInfo:
    info = HardwareInfo()
    info.threads = os.cpu_count() or 0
    info.cores = info.threads // 2 if info.threads >= 2 else info.threads
    try:
        info.kernel_release = os.uname().release
    except Exception:
        pass
    info.cmdline = read_text("/proc/cmdline") or ""

    cpuinfo = read_text("/proc/cpuinfo") or ""
    for line in cpuinfo.splitlines():
        if line.startswith("model name"):
            info.cpu_model = line.split(":", 1)[1].strip()
            break

    for p in sorted(glob.glob("/sys/class/drm/card*/device/vendor")):
        dev = os.path.dirname(p)
        ven = (read_text(p) or "").lower()
        did = (read_text(os.path.join(dev, "device")) or "").lower()
        card = os.path.basename(os.path.dirname(dev))
        if ven == BC250_PCI_VENDOR and did == BC250_PCI_DEVICE:
            info.is_bc250 = True
            info.drm_dev = dev
            info.drm_card = f"/dev/dri/{card}"
            break
        if info.drm_dev is None and os.path.exists(os.path.join(dev, "mem_info_vram_used")):
            info.drm_dev = dev
            info.drm_card = f"/dev/dri/{card}"

    if info.drm_dev:
        vt = read_int(os.path.join(info.drm_dev, "mem_info_vram_total"))
        gt = read_int(os.path.join(info.drm_dev, "mem_info_gtt_total"))
        if vt:
            info.vram_carveout_mib = vt // (1024 * 1024)
        if gt:
            info.gtt_total_mib = gt // (1024 * 1024)

    meminfo = read_text("/proc/meminfo") or ""
    for line in meminfo.splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2:
                info.mem_total_gib = int(parts[1]) / 1048576.0
            break

    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        name = read_text(os.path.join(d, "name")) or ""
        if name in ("nct6686", "nct6687", "nct6683") and not info.has_nct_fan:
            info.has_nct_fan = True
            info.nct_name = name
            for lp in sorted(glob.glob(os.path.join(d, "temp*_label"))):
                lbl = (read_text(lp) or "").lower()
                if "vrm" in lbl:
                    info.has_vrm_temp = True
                    break
        elif name in ("bc250_memory", "bc250-memory") and not info.has_vram_temp:
            info.has_vram_temp = True
            info.vram_temp_source = name
        elif name == "amdgpu" and not info.has_vram_temp:
            for lp in sorted(glob.glob(os.path.join(d, "temp*_label"))):
                lbl = (read_text(lp) or "").lower()
                if lbl == "mem":
                    info.has_vram_temp = True
                    info.vram_temp_source = "amdgpu:mem"
                    break

    return info


class DrmFpsMonitor:
    """Tracks presented display FPS via DRM CRTC/overlay framebuffer flips on vblank."""

    def __init__(self, card_path: Optional[str]):
        self.card_path = card_path
        self._lock = threading.Lock()
        self._flips = 0
        self._last_sample = time.monotonic()
        self._active = False
        self._refresh_hz = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if not self.card_path or not os.path.exists(self.card_path):
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="bc250-drm-fps", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def pop_fps(self) -> Tuple[Optional[float], int]:
        now = time.monotonic()
        with self._lock:
            dt = now - self._last_sample
            flips = self._flips
            active = self._active
            refresh = self._refresh_hz
            self._flips = 0
            self._last_sample = now
        if not active or dt <= 0.05:
            return None, refresh
        return flips / dt, refresh

    def _discover_display(self, fd: int):
        res = bytearray(64)
        fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETRESOURCES, res)
        _, _, _, _, _, n_crtc, _, _, *_ = struct.unpack("<QQQQIIIIIIII", res)
        if n_crtc <= 0:
            return None, None, 0, []

        crtcs = (ctypes.c_uint32 * n_crtc)()
        res2 = bytearray(
            struct.pack("<QQQQIIIIIIII", 0, ctypes.addressof(crtcs), 0, 0, 0, n_crtc, 0, 0, 0, 0, 0, 0)
        )
        fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETRESOURCES, res2)

        best_crtc, best_idx, best_refresh = None, None, -1
        cbuf = bytearray(104)
        for idx in range(n_crtc):
            cid = crtcs[idx]
            cbuf[:] = b"\x00" * 104
            struct.pack_into("<QII", cbuf, 0, 0, 0, cid)
            fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETCRTC, cbuf)
            _, _, crtc_id, fb_id, _, _, _, mode_valid = struct.unpack_from("<QIIIIIII", cbuf, 0)
            vrefresh = struct.unpack_from("<I", cbuf, 60)[0]
            if mode_valid and fb_id and vrefresh > best_refresh:
                best_refresh = vrefresh
                best_crtc = crtc_id
                best_idx = idx

        overlay_planes: List[int] = []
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
                        if self._plane_type(fd, pid) == 0:
                            overlay_planes.append(int(pid))
            except OSError:
                pass

        return best_crtc, best_idx, max(0, best_refresh), overlay_planes

    def _plane_type(self, fd: int, plane_id: int) -> Optional[int]:
        op = bytearray(struct.pack("<QQIII4x", 0, 0, 0, plane_id, _DRM_MODE_OBJECT_PLANE))
        fcntl.ioctl(fd, _DRM_IOCTL_MODE_OBJ_GETPROPERTIES, op)
        _, _, nprops, _, _ = struct.unpack("<QQIII4x", op)
        if nprops <= 0:
            return None
        props = (ctypes.c_uint32 * nprops)()
        vals = (ctypes.c_uint64 * nprops)()
        op2 = bytearray(
            struct.pack("<QQIII4x", ctypes.addressof(props), ctypes.addressof(vals), nprops, plane_id, _DRM_MODE_OBJECT_PLANE)
        )
        fcntl.ioctl(fd, _DRM_IOCTL_MODE_OBJ_GETPROPERTIES, op2)
        gp = bytearray(64)
        for i in range(nprops):
            gp[:] = b"\x00" * 64
            struct.pack_into("<QQII", gp, 0, 0, 0, props[i], 0)
            fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETPROPERTY, gp)
            if gp[24:56].split(b"\x00", 1)[0] == b"type":
                return int(vals[i])
        return None

    def _run(self) -> None:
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
                crtc_id, crtc_idx, refresh, overlay_planes = self._discover_display(fd)
                if crtc_id is None:
                    with self._lock:
                        self._active = False
                    self._stop.wait(1.0)
                    continue

                vblank_flags = _DRM_VBLANK_RELATIVE | (crtc_idx << 1)
                prev_primary = None
                prev_overlays: Dict[int, int] = {}
                with self._lock:
                    self._active = True
                    self._refresh_hz = refresh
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
                        break

                    flipped = prev_primary is not None and primary_fb != prev_primary
                    prev_primary = primary_fb

                    for pid in overlay_planes:
                        plane_buf[:] = b"\x00" * 32
                        pack_plane(plane_buf, 0, pid)
                        fcntl.ioctl(fd, _DRM_IOCTL_MODE_GETPLANE, plane_buf)
                        _, p_crtc, p_fb = unpack_plane(plane_buf, 0)
                        if p_crtc == crtc_id and p_fb != 0:
                            old_fb = prev_overlays.get(pid)
                            if old_fb is not None and p_fb != old_fb:
                                flipped = True
                            prev_overlays[pid] = p_fb
                        else:
                            prev_overlays.pop(pid, None)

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


class TelemetryCollector:
    """Collects complete CPU, GPU, Unified Memory, Fan, and FPS telemetry."""

    def __init__(self, enable_fps: bool = True):
        self._lock = threading.RLock()
        self.hw_info = detect_bc250_hardware()
        self.hwmon = self._find_hwmons()
        self._vrm_temp_path = self._find_vrm_temp_path()
        self._vram_hotspot_path, self._vram_avg_path = self._find_vram_temp_paths()
        self._snap_counter = 0
        self.drm = self.hw_info.drm_dev
        self._render_fd = self._open_render_node()
        self._prev_cpu: Optional[Tuple[int, int]] = None
        self._gpu_util_samples: List[float] = []
        self._gpu_clk_samples: List[float] = []
        self._fps_monitor = DrmFpsMonitor(self.hw_info.drm_card) if enable_fps else None
        if self._fps_monitor:
            self._fps_monitor.start()

    def close(self) -> None:
        with self._lock:
            if self._fps_monitor:
                self._fps_monitor.stop()
            if self._render_fd is not None:
                try:
                    os.close(self._render_fd)
                except OSError:
                    pass
                self._render_fd = None

    def _find_hwmons(self) -> Dict[str, Optional[str]]:
        paths: Dict[str, Optional[str]] = {"k10temp": None, "amdgpu": None, "nct": None, "vram": None}
        for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
            name = read_text(os.path.join(d, "name"))
            if name in ("k10temp", "amdgpu") and paths[name] is None:
                paths[name] = d
            elif name in ("nct6686", "nct6687", "nct6683") and paths["nct"] is None:
                paths["nct"] = d
            elif name in ("bc250_memory", "bc250-memory") and paths["vram"] is None:
                paths["vram"] = d
        return paths

    def _find_vrm_temp_path(self) -> Optional[str]:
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

    def _find_vram_temp_paths(self) -> Tuple[Optional[str], Optional[str]]:
        vdir = self.hwmon.get("vram")
        if vdir:
            hotspot = None
            avg = None
            for lp in sorted(glob.glob(os.path.join(vdir, "temp*_label"))):
                lbl = (read_text(lp) or "").lower()
                ip = lp.replace("_label", "_input")
                if not os.path.exists(ip):
                    continue
                if "hotspot" in lbl and hotspot is None:
                    hotspot = ip
                elif ("avg" in lbl or "average" in lbl) and avg is None:
                    avg = ip
            if hotspot is None:
                p1 = os.path.join(vdir, "temp1_input")
                if os.path.exists(p1):
                    hotspot = p1
            return hotspot, avg

        adir = self.hwmon.get("amdgpu")
        if adir:
            for lp in sorted(glob.glob(os.path.join(adir, "temp*_label"))):
                lbl = (read_text(lp) or "").lower()
                if lbl == "mem":
                    ip = lp.replace("_label", "_input")
                    if os.path.exists(ip):
                        return ip, None
        return None, None

    def _open_render_node(self) -> Optional[int]:
        target_dev = os.path.realpath(self.drm) if self.drm else None
        candidates = sorted(glob.glob("/dev/dri/renderD*"))
        if target_dev:
            for path in candidates:
                rname = os.path.basename(path)
                sys_dev = f"/sys/class/drm/{rname}/device"
                if os.path.exists(sys_dev) and os.path.realpath(sys_dev) == target_dev:
                    try:
                        return os.open(path, os.O_RDWR | os.O_CLOEXEC)
                    except OSError:
                        return None
        for path in candidates:
            rname = os.path.basename(path)
            ven = (read_text(f"/sys/class/drm/{rname}/device/vendor") or "").lower()
            if ven == BC250_PCI_VENDOR:
                try:
                    return os.open(path, os.O_RDWR | os.O_CLOEXEC)
                except OSError:
                    continue
        return None

    def _query_amdgpu_sensor(self, sensor_id: int) -> Optional[int]:
        with self._lock:
            fd = self._render_fd
            if fd is None:
                return None
            try:
                buf = ctypes.create_string_buffer(4)
                arg = struct.pack("<QIIIIII", ctypes.addressof(buf), 4, _AMDGPU_INFO_SENSOR, sensor_id, 0, 0, 0)
                fcntl.ioctl(fd, _DRM_IOCTL_AMDGPU_INFO, arg)
                return struct.unpack("<I", buf.raw)[0]
            except OSError:
                return None

    def _read_gpu_metrics_blob(self) -> Optional[bytes]:
        if not self.drm:
            return None
        try:
            with open(os.path.join(self.drm, "gpu_metrics"), "rb") as f:
                return f.read()
        except OSError:
            return None

    def _read_gpu_clk_mhz(self, gm_data: Optional[bytes] = None) -> Optional[float]:
        """Read accurate GPU clock in MHz.

        With cyan-skillfish-governor-smu `fix-freq = true`, hwmon freq1_input exposes
        the exact un-halved SMU GPU clock (500–2000+ MHz). Otherwise fall back to
        gpu_metrics v2.x average_gfxclk_frequency.
        """
        if self.hwmon["amdgpu"]:
            f1 = read_int(os.path.join(self.hwmon["amdgpu"], "freq1_input"))
            if f1 is not None:
                mhz = f1 / 1_000_000.0
                if mhz >= 250.0:
                    return mhz
        if gm_data and len(gm_data) >= 66:
            _, fmt_rev, _ = struct.unpack_from("<HBB", gm_data, 0)
            if fmt_rev == 2:
                avg_clk = struct.unpack_from("<H", gm_data, 64)[0]
                if avg_clk != 0xFFFF:
                    return float(avg_clk)
        return None

    def sample_fast(self) -> None:
        """Fast 4 Hz sub-sampler for smooth GPU utilization & effective GPU clock averaging."""
        data = self._read_gpu_metrics_blob()
        util = None
        if data and len(data) >= 66:
            _, fmt_rev, _ = struct.unpack_from("<HBB", data, 0)
            if fmt_rev == 2:
                act = struct.unpack_from("<H", data, 28)[0]
                if act != 0xFFFF:
                    util = max(0.0, min(100.0, act / 100.0))
        clk_mhz = self._read_gpu_clk_mhz(data)

        if util is None and self.drm:
            busy = read_text(os.path.join(self.drm, "gpu_busy_percent"))
            if busy:
                try:
                    util = max(0.0, min(100.0, float(busy)))
                except ValueError:
                    pass

        with self._lock:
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

            if util is not None:
                self._gpu_util_samples.append(util)
                if len(self._gpu_util_samples) > 8:
                    self._gpu_util_samples.pop(0)
            if clk_mhz is not None:
                self._gpu_clk_samples.append(clk_mhz)
                if len(self._gpu_clk_samples) > 8:
                    self._gpu_clk_samples.pop(0)

    def _cpu_usage_pct(self) -> float:
        line = read_text("/proc/stat")
        if not line:
            return 0.0
        parts = line.splitlines()[0].split()
        vals = [int(x) for x in parts[1:9]]
        idle = vals[3] + vals[4]
        total = sum(vals)
        if self._prev_cpu is None:
            self._prev_cpu = (idle, total)
            return 0.0
        prev_idle, prev_total = self._prev_cpu
        self._prev_cpu = (idle, total)
        dt = total - prev_total
        di = idle - prev_idle
        if dt <= 0:
            return 0.0
        return max(0.0, min(100.0, 100.0 * (dt - di) / dt))

    def _cpu_effective_mhz(self) -> List[float]:
        txt = read_text("/proc/cpuinfo") or ""
        freqs: List[float] = []
        for l in txt.splitlines():
            if l.startswith("cpu MHz"):
                try:
                    freqs.append(float(l.split(":", 1)[1]))
                except ValueError:
                    pass
        return freqs

    def read_snapshot(self) -> TelemetrySnapshot:
        with self._lock:
            return self._read_snapshot_locked()

    def _read_snapshot_locked(self) -> TelemetrySnapshot:
        snap = TelemetrySnapshot(timestamp=time.time(), cpu_threads=os.cpu_count() or 0)

        # FPS
        if self._fps_monitor:
            snap.fps, snap.display_refresh_hz = self._fps_monitor.pop_fps()

        # CPU usage & effective clocks
        snap.cpu_pct = self._cpu_usage_pct()
        eff_freqs = self._cpu_effective_mhz()
        if eff_freqs:
            # Collapse SMT sibling threads into per-physical-core max when 16 threads -> 8 cores
            n_cores = max(1, len(eff_freqs) // 2) if len(eff_freqs) in (12, 16) else len(eff_freqs)
            per_core = []
            for i in range(n_cores):
                if n_cores * 2 == len(eff_freqs):
                    per_core.append(max(eff_freqs[i], eff_freqs[i + n_cores]))
                else:
                    per_core.append(eff_freqs[i])
            snap.core_eff_mhz = per_core
            snap.cpu_max_ghz = max(eff_freqs) / 1000.0
            snap.cpu_avg_ghz = (sum(eff_freqs) / len(eff_freqs)) / 1000.0

        # CPU temp
        if self.hwmon["k10temp"]:
            t = read_int(os.path.join(self.hwmon["k10temp"], "temp1_input"))
            if t is not None:
                snap.cpu_temp_c = t / 1000.0

        # GPU hwmon (temp, power, voltages)
        if self.hwmon["amdgpu"]:
            d = self.hwmon["amdgpu"]
            gt = read_int(os.path.join(d, "temp1_input"))
            if gt is not None:
                snap.gpu_temp_c = gt / 1000.0
            pw = read_int(os.path.join(d, "power1_input")) or read_int(os.path.join(d, "power1_average"))
            if pw is not None:
                snap.socket_power_w = pw / 1_000_000.0
            mv_gfx = read_int(os.path.join(d, "in0_input"))
            if mv_gfx is not None and 200 <= mv_gfx <= 2000:
                snap.gpu_mv = mv_gfx
            mv_nb = read_int(os.path.join(d, "in1_input"))
            if mv_nb is not None and 200 <= mv_nb <= 2000:
                snap.cpu_mv = mv_nb

        if snap.gpu_mv is None:
            v = self._query_amdgpu_sensor(_AMDGPU_SENSOR_VDDGFX)
            if v is not None and 200 <= v <= 2000:
                snap.gpu_mv = v
        if snap.cpu_mv is None:
            v = self._query_amdgpu_sensor(_AMDGPU_SENSOR_VDDNB)
            if v is not None and 200 <= v <= 2000:
                snap.cpu_mv = v

        # Parse gpu_metrics v2.2 for SoC temp, core clocks/temps, power breakdown, GPU util & clock
        data = self._read_gpu_metrics_blob()
        if data and len(data) >= 104:
            _, fmt_rev, _ = struct.unpack_from("<HBB", data, 0)
            if fmt_rev == 2:
                t_soc = struct.unpack_from("<H", data, 6)[0]
                if t_soc != 0xFFFF:
                    snap.soc_temp_c = t_soc / 100.0

                p_sock = struct.unpack_from("<H", data, 40)[0]
                p_soc = struct.unpack_from("<H", data, 44)[0]
                p_gfx = struct.unpack_from("<H", data, 46)[0]
                if snap.socket_power_w is None and p_sock != 0xFFFF:
                    snap.socket_power_w = p_sock / 1000.0
                if p_soc != 0xFFFF:
                    snap.soc_power_w = p_soc / 1000.0
                if p_gfx != 0xFFFF:
                    snap.gfx_power_w = p_gfx / 1000.0

                core_clks = [int(c) for c in struct.unpack_from("<8H", data, 88) if c != 0xFFFF]
                snap.core_target_mhz = core_clks
                if core_clks:
                    snap.cpu_target_ghz = max(core_clks) / 1000.0

                raw_ctemps = struct.unpack_from("<8H", data, 8)
                snap.core_temps_c = [
                    (v / 100.0) if (v != 0xFFFF and 1000 <= v <= 12500) else None for v in raw_ctemps
                ]

                if not self._gpu_util_samples:
                    act = struct.unpack_from("<H", data, 28)[0]
                    if act != 0xFFFF:
                        self._gpu_util_samples.append(max(0.0, min(100.0, act / 100.0)))
                if not self._gpu_clk_samples:
                    c_mhz = self._read_gpu_clk_mhz(data)
                    if c_mhz is not None:
                        self._gpu_clk_samples.append(c_mhz)

        if self._gpu_util_samples:
            snap.gpu_pct = sum(self._gpu_util_samples) / len(self._gpu_util_samples)
            self._gpu_util_samples.clear()

        if self._gpu_clk_samples:
            snap.gpu_ghz = (sum(self._gpu_clk_samples) / len(self._gpu_clk_samples)) / 1000.0
            self._gpu_clk_samples.clear()
        elif self.hwmon["amdgpu"]:
            f1 = read_int(os.path.join(self.hwmon["amdgpu"], "freq1_input"))
            if f1 is not None:
                snap.gpu_ghz = f1 / 1e9

        # Accurate Unified 16 GB GDDR6 memory accounting
        meminfo = read_text("/proc/meminfo") or ""
        mi: Dict[str, int] = {}
        for l in meminfo.splitlines():
            k, _, rest = l.partition(":")
            parts = rest.strip().split()
            if parts:
                try:
                    mi[k] = int(parts[0]) * 1024
                except ValueError:
                    pass
        linux_tot = mi.get("MemTotal", 0)
        linux_avail = mi.get("MemAvailable", 0)
        linux_used = max(0, linux_tot - linux_avail)

        gib = 1024.0 ** 3
        if self.drm:
            vu = read_int(os.path.join(self.drm, "mem_info_vram_used"))
            vt = read_int(os.path.join(self.drm, "mem_info_vram_total")) or 0
            gu = read_int(os.path.join(self.drm, "mem_info_gtt_used"))
            if vu is not None and gu is not None:
                snap.vram_carveout_gib = vu / gib
                snap.gtt_used_gib = gu / gib
                snap.vram_gib = (vu + gu) / gib
                snap.ram_gib = max(0, linux_used - gu) / gib
                tot_used_b = vu + max(linux_used, gu)
                tot_usable_b = linux_tot + vt
                snap.mem_used_gib = tot_used_b / gib
                snap.mem_usable_gib = tot_usable_b / gib if tot_usable_b > 0 else 15.34
                snap.mem_pct = max(0.0, min(100.0, 100.0 * tot_used_b / tot_usable_b)) if tot_usable_b > 0 else 0.0
            else:
                snap.ram_gib = linux_used / gib
                snap.mem_used_gib = linux_used / gib
                snap.mem_usable_gib = linux_tot / gib if linux_tot > 0 else 15.34
                snap.mem_pct = 100.0 * linux_used / linux_tot if linux_tot > 0 else 0.0
        else:
            snap.ram_gib = linux_used / gib
            snap.mem_used_gib = linux_used / gib
            snap.mem_usable_gib = linux_tot / gib if linux_tot > 0 else 15.34
            snap.mem_pct = 100.0 * linux_used / linux_tot if linux_tot > 0 else 0.0

        # Fan & VRM MOS sensors (nct6686 / nct6687 / nct6683)
        if self.hwmon["nct"]:
            nct = self.hwmon["nct"]
            if self._vrm_temp_path:
                vt = read_int(self._vrm_temp_path)
                if vt is not None and 0 < vt < 150000:
                    snap.vrm_temp_c = vt / 1000.0
            for p in sorted(glob.glob(os.path.join(nct, "fan*_input"))):
                rpm = read_int(p)
                if rpm is not None and rpm > 0:
                    ch = os.path.basename(p).replace("fan", "").replace("_input", "")
                    snap.fan_channels[ch] = rpm
                    if snap.fan_rpm is None or ch == "2":
                        snap.fan_rpm = rpm
            for p in sorted(glob.glob(os.path.join(nct, "pwm[0-9]"))):
                val = read_int(p)
                if val is not None:
                    ch = os.path.basename(p).replace("pwm", "")
                    snap.pwm_channels[ch] = val
            if "2" in snap.pwm_channels:
                snap.fan_pwm_pct = 100.0 * snap.pwm_channels["2"] / 255.0
            elif snap.fan_channels:
                first_ch = next(iter(snap.fan_channels))
                if first_ch in snap.pwm_channels:
                    snap.fan_pwm_pct = 100.0 * snap.pwm_channels[first_ch] / 255.0

        # Auto-detected VRAM temperature (bc250_memory hwmon or amdgpu mem)
        self._snap_counter += 1
        if self._vram_hotspot_path is None and self._snap_counter % 30 == 0:
            refreshed = self._find_hwmons()
            if refreshed.get("vram"):
                self.hwmon["vram"] = refreshed["vram"]
                self._vram_hotspot_path, self._vram_avg_path = self._find_vram_temp_paths()
        if self._vram_hotspot_path:
            vt = read_int(self._vram_hotspot_path)
            if vt is not None and 0 < vt < 150000:
                snap.vram_temp_c = vt / 1000.0
        if self._vram_avg_path:
            va = read_int(self._vram_avg_path)
            if va is not None and 0 < va < 150000:
                snap.vram_avg_temp_c = va / 1000.0

        return snap
