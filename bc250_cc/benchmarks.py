"""Built-in Benchmarks, Stress Tests, and Safety Watchdog for AMD BC-250."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import fcntl
import glob
import hashlib
import multiprocessing
import os
import struct
import threading
import time
from typing import Callable, List, Optional

from .constants import BC250_PCI_VENDOR, CPU_VID_SAFE_MAX_MV, GPU_VOLT_MAX
from .telemetry import TelemetryCollector, TelemetrySnapshot


@dataclass
class BenchmarkResult:
    test_type: str
    duration_s: float
    status: str  # PASS / ABORTED / FAILED
    reason: str
    score: float
    score_unit: str
    avg_cpu_ghz: float
    avg_gpu_ghz: float
    peak_cpu_temp_c: float
    peak_gpu_temp_c: float
    peak_power_w: float
    avg_power_w: float
    peak_cpu_mv: int
    peak_gpu_mv: int
    clock_stretch_pct: float


def _find_amd_render_node() -> Optional[str]:
    for p in sorted(glob.glob("/dev/dri/renderD*")):
        rname = os.path.basename(p)
        vpath = f"/sys/class/drm/{rname}/device/vendor"
        try:
            if open(vpath, "r").read().strip().lower() == BC250_PCI_VENDOR:
                return p
        except OSError:
            continue
    for p in sorted(glob.glob("/dev/dri/renderD*")):
        return p
    return None


def _cpu_worker_proc(stop_evt, counter, seed: int) -> None:
    """Deterministic multi-process CPU compute workload (SHA-256)."""
    data = f"bc250-bench-{seed}".encode() * 16
    local_ops = 0
    while not stop_evt.is_set():
        h = data
        for _ in range(250):
            h = hashlib.sha256(h).digest()
        local_ops += 250
        if local_ops >= 1000:
            with counter.get_lock():
                counter.value += local_ops
            local_ops = 0
    if local_ops:
        with counter.get_lock():
            counter.value += local_ops


def _gpu_shader_worker_proc(stop_evt, frame_counter, err_queue, resolution: int = 1536, iterations: int = 2400) -> None:
    """Headless GBM + EGL + GLES2 heavy fragment shader benchmark/stress runner."""
    gfd = None
    try:
        gbm = ctypes.CDLL("libgbm.so.1")
        egl = ctypes.CDLL("libEGL.so.1")
        gl = ctypes.CDLL("libGLESv2.so.2")

        gbm.gbm_create_device.restype = ctypes.c_void_p
        egl.eglGetPlatformDisplay.restype = ctypes.c_void_p
        egl.eglGetPlatformDisplay.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        egl.eglCreateContext.restype = ctypes.c_void_p
        egl.eglCreateContext.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        egl.eglInitialize.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        egl.eglChooseConfig.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        egl.eglMakeCurrent.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        gl.glCreateShader.restype = ctypes.c_uint
        gl.glCreateProgram.restype = ctypes.c_uint
        gl.glCheckFramebufferStatus.restype = ctypes.c_uint

        render_node = _find_amd_render_node()
        if not render_node:
            raise RuntimeError("No /dev/dri/renderD* node available")

        gfd = os.open(render_node, os.O_RDWR)
        gdev = gbm.gbm_create_device(gfd)
        if not gdev:
            raise RuntimeError("gbm_create_device failed")
        dpy = egl.eglGetPlatformDisplay(0x31D7, gdev, None)
        if not dpy:
            raise RuntimeError("eglGetPlatformDisplay failed")
        maj, minv = ctypes.c_int(), ctypes.c_int()
        if not egl.eglInitialize(dpy, ctypes.byref(maj), ctypes.byref(minv)):
            raise RuntimeError("eglInitialize failed")
        egl.eglBindAPI(0x30A0)
        cfg = ctypes.c_void_p()
        ncfg = ctypes.c_int()
        cfg_attr = (ctypes.c_int * 3)(0x3040, 0x0004, 0x3038)
        if not egl.eglChooseConfig(dpy, cfg_attr, ctypes.byref(cfg), 1, ctypes.byref(ncfg)) or ncfg.value == 0:
            raise RuntimeError("eglChooseConfig failed")
        ctx = egl.eglCreateContext(dpy, cfg, None, (ctypes.c_int * 3)(0x3098, 2, 0x3038))
        if not ctx or not egl.eglMakeCurrent(dpy, None, None, ctx):
            raise RuntimeError("eglMakeCurrent failed")

        fbo = ctypes.c_uint()
        rb = ctypes.c_uint()
        gl.glGenFramebuffers(1, ctypes.byref(fbo))
        gl.glBindFramebuffer(0x8D40, fbo)
        gl.glGenRenderbuffers(1, ctypes.byref(rb))
        gl.glBindRenderbuffer(0x8D41, rb)
        gl.glRenderbufferStorage(0x8D41, 0x8058, resolution, resolution)
        gl.glFramebufferRenderbuffer(0x8D40, 0x8CE0, 0x8D41, rb)
        if gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5:
            raise RuntimeError("GLES2 framebuffer incomplete")
        gl.glViewport(0, 0, resolution, resolution)

        def compile_shader(stype: int, src: str) -> int:
            sh = gl.glCreateShader(stype)
            b = ctypes.c_char_p(src.encode())
            gl.glShaderSource(sh, 1, ctypes.byref(b), None)
            gl.glCompileShader(sh)
            ok = ctypes.c_int(0)
            gl.glGetShaderiv(sh, 0x8B81, ctypes.byref(ok))
            if not ok.value:
                raise RuntimeError("GLES2 shader compilation failed")
            return sh

        vs_src = "attribute vec2 p; varying vec2 uv; void main(){ uv = p*0.5+0.5; gl_Position=vec4(p,0.0,1.0); }"
        fs_src = (
            "precision highp float; varying vec2 uv; uniform float t;\n"
            "void main(){\n"
            "  vec4 c = vec4(uv, sin(t), 1.0);\n"
            f"  for(int i=0; i<{iterations}; i++) {{\n"
            "    c = sin(c * 1.013 + vec4(0.17, 0.29, 0.43, 0.07)) * 0.5 + 0.5;\n"
            "    c = fract(c * 1.73205 + c.gbar * 0.37);\n"
            "  }\n"
            "  gl_FragColor = c;\n"
            "}"
        )
        prog = gl.glCreateProgram()
        gl.glAttachShader(prog, compile_shader(0x8B31, vs_src))
        gl.glAttachShader(prog, compile_shader(0x8B30, fs_src))
        gl.glBindAttribLocation(prog, 0, b"p")
        gl.glLinkProgram(prog)
        linked = ctypes.c_int(0)
        gl.glGetProgramiv(prog, 0x8B82, ctypes.byref(linked))
        if not linked.value:
            raise RuntimeError("GLES2 program link failed")
        gl.glUseProgram(prog)

        loc_t = gl.glGetUniformLocation(prog, b"t")
        verts = (ctypes.c_float * 8)(-1.0, -1.0, 1.0, -1.0, -1.0, 1.0, 1.0, 1.0)
        gl.glEnableVertexAttribArray(0)
        gl.glVertexAttribPointer(0, 2, 0x1406, 0, 0, verts)

        t_val = 0.0
        while not stop_evt.is_set():
            gl.glUniform1f(loc_t, ctypes.c_float(t_val))
            gl.glDrawArrays(5, 0, 4)
            gl.glFinish()
            t_val += 0.016
            with frame_counter.get_lock():
                frame_counter.value += 1
    except Exception as exc:
        err_queue.put(str(exc))
    finally:
        if gfd is not None:
            try:
                os.close(gfd)
            except OSError:
                pass


def _mem_stress_worker_proc(stop_evt, ops_counter, err_queue, block_mib: int = 512) -> None:
    """Unified memory stress: reserves GTT buffer + writes and fully verifies RAM pattern blocks."""
    rfd = None
    try:
        ioc_rw = (3 << 30) | (32 << 16) | (ord("d") << 8) | 0x40
        render_node = _find_amd_render_node()
        if render_node:
            try:
                rfd = os.open(render_node, os.O_RDWR)
                gtt_bytes = min(block_mib, 1024) * 1024 * 1024
                buf = bytearray(struct.pack("<QQQQ", gtt_bytes, 4096, 2, 0))
                fcntl.ioctl(rfd, ioc_rw, buf)
            except OSError:
                pass

        chunk_bytes = 64 * 1024 * 1024
        step = 4 * 1024 * 1024
        arr = bytearray(chunk_bytes)
        pattern = 0x5A
        while not stop_evt.is_set():
            mv = memoryview(arr)
            pat_b = bytes([pattern]) * step
            for off in range(0, chunk_bytes, step):
                if stop_evt.is_set():
                    break
                mv[off : off + step] = pat_b
                if mv[off : off + step] != pat_b:
                    raise RuntimeError("Unified memory pattern verification mismatch!")
                with ops_counter.get_lock():
                    ops_counter.value += 4
            pattern = (pattern + 17) & 0xFF
    except Exception as exc:
        err_queue.put(str(exc))
    finally:
        if rfd is not None:
            try:
                os.close(rfd)
            except OSError:
                pass


class BenchmarkRunner:
    """Orchestrates CPU, GPU, Memory, and Combined benchmarks/stress tests with thermal/VID watchdog."""

    TEST_TYPES = [
        "CPU Multi-Core Benchmark",
        "CPU Single-Core Benchmark",
        "GPU 3D Shader Benchmark",
        "Unified Memory Stress",
        "Combined CPU+GPU Torture",
    ]

    def __init__(self):
        self._stop_req = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._procs_lock = threading.Lock()
        self._active_procs: List[multiprocessing.Process] = []
        self._active_mp_stop = None

    @property
    def is_running(self) -> bool:
        return self._running

    def stop(self, wait: bool = False, timeout: float = 3.0) -> None:
        self._stop_req.set()
        with self._procs_lock:
            if self._active_mp_stop is not None:
                try:
                    self._active_mp_stop.set()
                except Exception:
                    pass
        if wait and self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        if wait:
            self._force_cleanup_procs()

    def _force_cleanup_procs(self) -> None:
        with self._procs_lock:
            procs = list(self._active_procs)
        for p in procs:
            if p.is_alive():
                p.terminate()
                p.join(timeout=1.0)
            if p.is_alive():
                p.kill()
                p.join(timeout=0.5)

    def start(
        self,
        test_type: str,
        duration_s: int,
        abort_temp_c: float,
        collector: Optional[TelemetryCollector],
        on_progress: Callable[[float, TelemetrySnapshot, float], None],
        on_complete: Callable[[BenchmarkResult], None],
    ) -> None:
        if self._running:
            return
        self._stop_req.clear()
        self._running = True
        self._thread = threading.Thread(
            target=self._run_worker,
            args=(test_type, duration_s, abort_temp_c, on_progress, on_complete),
            name="bc250-bench",
            daemon=True,
        )
        self._thread.start()

    def _run_worker(
        self,
        test_type: str,
        duration_s: int,
        abort_temp_c: float,
        on_progress: Callable[[float, TelemetrySnapshot, float], None],
        on_complete: Callable[[BenchmarkResult], None],
    ) -> None:
        # Dedicated collector avoids any concurrency race with main UI's 1Hz/4Hz timers
        bench_collector = TelemetryCollector(enable_fps=False)
        ctx = multiprocessing.get_context("spawn")
        mp_stop = ctx.Event()
        cpu_ops = ctx.Value("Q", 0)
        gpu_frames = ctx.Value("Q", 0)
        mem_mib = ctx.Value("Q", 0)
        err_q = ctx.Queue()
        procs: List[multiprocessing.Process] = []

        n_threads = os.cpu_count() or 8
        status = "PASS"
        reason = "Completed successfully"
        score_unit = "pts"

        cpu_ghzs: List[float] = []
        gpu_ghzs: List[float] = []
        powers: List[float] = []
        stretches: List[float] = []
        peak_cpu_t = 0.0
        peak_gpu_t = 0.0
        peak_pwr = 0.0
        peak_cpu_mv = 0
        peak_gpu_mv = 0

        t0 = time.monotonic()
        try:
            with self._procs_lock:
                self._active_mp_stop = mp_stop

            if test_type == "CPU Multi-Core Benchmark":
                score_unit = "kOps/s"
                for i in range(n_threads):
                    p = ctx.Process(target=_cpu_worker_proc, args=(mp_stop, cpu_ops, i))
                    p.start()
                    procs.append(p)
            elif test_type == "CPU Single-Core Benchmark":
                score_unit = "kOps/s"
                p = ctx.Process(target=_cpu_worker_proc, args=(mp_stop, cpu_ops, 0))
                p.start()
                procs.append(p)
            elif test_type == "GPU 3D Shader Benchmark":
                score_unit = "FPS-Score"
                p = ctx.Process(target=_gpu_shader_worker_proc, args=(mp_stop, gpu_frames, err_q, 1536, 2200))
                p.start()
                procs.append(p)
            elif test_type == "Unified Memory Stress":
                score_unit = "MiB/s"
                p = ctx.Process(target=_mem_stress_worker_proc, args=(mp_stop, mem_mib, err_q, 512))
                p.start()
                procs.append(p)
            elif test_type == "Combined CPU+GPU Torture":
                score_unit = "pts"
                cpu_workers = max(2, n_threads - 2)
                for i in range(cpu_workers):
                    p = ctx.Process(target=_cpu_worker_proc, args=(mp_stop, cpu_ops, i))
                    p.start()
                    procs.append(p)
                gp = ctx.Process(target=_gpu_shader_worker_proc, args=(mp_stop, gpu_frames, err_q, 1536, 2200))
                gp.start()
                procs.append(gp)

            with self._procs_lock:
                self._active_procs = list(procs)

            while not self._stop_req.is_set():
                elapsed = time.monotonic() - t0
                if duration_s > 0 and elapsed >= duration_s:
                    break

                if not err_q.empty():
                    status = "FAILED"
                    reason = f"Worker error: {err_q.get_nowait()}"
                    break

                # Detect silent worker crashes (SIGSEGV/SIGILL/OOM from unstable OC/UV)
                dead = [p for p in procs if not p.is_alive()]
                if dead:
                    if not err_q.empty():
                        reason = f"Worker error: {err_q.get_nowait()}"
                    else:
                        reason = f"Worker crashed unexpectedly (exitcode={dead[0].exitcode}) — possible OC/UV instability"
                    status = "FAILED"
                    break

                bench_collector.sample_fast()
                time.sleep(0.25)
                if self._stop_req.is_set():
                    break
                bench_collector.sample_fast()
                time.sleep(0.25)

                snap = bench_collector.read_snapshot()
                if snap.cpu_max_ghz > 0:
                    cpu_ghzs.append(snap.cpu_max_ghz)
                if snap.gpu_ghz is not None:
                    gpu_ghzs.append(snap.gpu_ghz)
                if snap.socket_power_w is not None:
                    powers.append(snap.socket_power_w)
                    peak_pwr = max(peak_pwr, snap.socket_power_w)
                if snap.cpu_temp_c is not None:
                    peak_cpu_t = max(peak_cpu_t, snap.cpu_temp_c)
                if snap.gpu_temp_c is not None:
                    peak_gpu_t = max(peak_gpu_t, snap.gpu_temp_c)
                if snap.cpu_mv is not None:
                    peak_cpu_mv = max(peak_cpu_mv, snap.cpu_mv)
                if snap.gpu_mv is not None:
                    peak_gpu_mv = max(peak_gpu_mv, snap.gpu_mv)
                stretches.append(snap.clock_stretch_pct)

                # Safety watchdog checks (CPU temp, GPU temp, SoC temp, CPU VID, GPU VID)
                if snap.cpu_temp_c is not None and snap.cpu_temp_c >= abort_temp_c:
                    status = "ABORTED"
                    reason = f"Thermal watchdog abort: CPU reached {snap.cpu_temp_c:.1f}°C (>= {abort_temp_c:.0f}°C)"
                    break
                if snap.gpu_temp_c is not None and snap.gpu_temp_c >= abort_temp_c:
                    status = "ABORTED"
                    reason = f"Thermal watchdog abort: GPU reached {snap.gpu_temp_c:.1f}°C (>= {abort_temp_c:.0f}°C)"
                    break
                if snap.soc_temp_c is not None and snap.soc_temp_c >= abort_temp_c:
                    status = "ABORTED"
                    reason = f"Thermal watchdog abort: SoC reached {snap.soc_temp_c:.1f}°C (>= {abort_temp_c:.0f}°C)"
                    break
                if snap.cpu_mv is not None and snap.cpu_mv > CPU_VID_SAFE_MAX_MV:
                    status = "ABORTED"
                    reason = f"Voltage watchdog abort: CPU VID {snap.cpu_mv} mV > {CPU_VID_SAFE_MAX_MV} mV"
                    break
                if snap.gpu_mv is not None and snap.gpu_mv > GPU_VOLT_MAX:
                    status = "ABORTED"
                    reason = f"Voltage watchdog abort: GPU VDDGFX {snap.gpu_mv} mV > {GPU_VOLT_MAX} mV"
                    break

                elapsed = max(0.1, time.monotonic() - t0)
                live_score = self._compute_score(test_type, elapsed, cpu_ops.value, gpu_frames.value, mem_mib.value)
                frac = min(1.0, elapsed / duration_s) if duration_s > 0 else 0.0
                on_progress(frac, snap, live_score)

            if self._stop_req.is_set() and status == "PASS":
                status = "ABORTED"
                reason = "Stopped by user"

        except Exception as exc:
            status = "FAILED"
            reason = f"Benchmark error: {exc}"
        finally:
            mp_stop.set()
            for p in procs:
                p.join(timeout=1.5)
                if p.is_alive():
                    p.terminate()
                    p.join(timeout=1.0)
                if p.is_alive():
                    p.kill()
                    p.join(timeout=0.5)
            with self._procs_lock:
                self._active_procs = []
                self._active_mp_stop = None
            bench_collector.close()
            self._running = False

        elapsed = max(0.1, time.monotonic() - t0)
        final_score = self._compute_score(test_type, elapsed, cpu_ops.value, gpu_frames.value, mem_mib.value)
        res = BenchmarkResult(
            test_type=test_type,
            duration_s=round(elapsed, 1),
            status=status,
            reason=reason,
            score=round(final_score, 2),
            score_unit=score_unit,
            avg_cpu_ghz=round(sum(cpu_ghzs) / len(cpu_ghzs), 3) if cpu_ghzs else 0.0,
            avg_gpu_ghz=round(sum(gpu_ghzs) / len(gpu_ghzs), 3) if gpu_ghzs else 0.0,
            peak_cpu_temp_c=round(peak_cpu_t, 1),
            peak_gpu_temp_c=round(peak_gpu_t, 1),
            peak_power_w=round(peak_pwr, 1),
            avg_power_w=round(sum(powers) / len(powers), 1) if powers else 0.0,
            peak_cpu_mv=peak_cpu_mv,
            peak_gpu_mv=peak_gpu_mv,
            clock_stretch_pct=round(sum(stretches) / len(stretches), 1) if stretches else 0.0,
        )
        on_complete(res)

    @staticmethod
    def _compute_score(test_type: str, elapsed: float, cpu_ops: int, gpu_frames: int, mem_mib: int) -> float:
        if test_type in ("CPU Multi-Core Benchmark", "CPU Single-Core Benchmark"):
            return (cpu_ops / 1000.0) / elapsed
        if test_type == "GPU 3D Shader Benchmark":
            return (gpu_frames * 10.0) / elapsed
        if test_type == "Unified Memory Stress":
            return mem_mib / elapsed
        if test_type == "Combined CPU+GPU Torture":
            return ((cpu_ops / 1000.0) + (gpu_frames * 25.0)) / elapsed
        return 0.0
