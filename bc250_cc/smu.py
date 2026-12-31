"""Self-contained AMD BC-250 (Cyan Skillfish) SMU PCI transport, CPU OC/UV, and 8-core unlock."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import glob
import os
import struct
import threading
import time
from typing import Iterator, Optional, Tuple

from .constants import (
    BC250_GNB_BDF,
    BC250_PCI_DEVICE,
    BC250_PCI_VENDOR,
    CPU_FREQ_MAX,
    CPU_FREQ_MIN,
    CPU_SCALE_MAX,
    CPU_SCALE_MIN,
    CPU_TEMP_MAX,
    CPU_TEMP_MIN,
    CPU_VID_SAFE_MAX_MV,
)

# SMU Queue 3 mailbox registers (Cyan Skillfish)
Q3_CMD = 0x03B10A20
Q3_RSP = 0x03B10A80
Q3_ARG = 0x03B10A88

# Core presence mask SMN register and unlock message
CORE_MASK_REG = 0x5A870
SMU_MSG_WRITE_CORE_MASK_FF = 0x98

# SMU mailbox return statuses
SMU_RETURN_OK = 0x01
SMU_RETURN_FAILED = 0xFF
SMU_RETURN_UNKNOWN_CMD = 0xFE
SMU_RETURN_REJECTED_PREREQ = 0xFD
SMU_RETURN_REJECTED_BUSY = 0xFC
SMU_DONE_STATUSES = {
    SMU_RETURN_OK,
    SMU_RETURN_FAILED,
    SMU_RETURN_UNKNOWN_CMD,
    SMU_RETURN_REJECTED_PREREQ,
    SMU_RETURN_REJECTED_BUSY,
}


def pack_u32(value: int) -> int:
    return int(value) & 0xFFFFFFFF


def pack_s16(value: int) -> int:
    return struct.unpack("<I", struct.pack("<h", int(value)) + b"\x00\x00")[0]


def vid_to_mv(vid: int) -> int:
    return int(round(((float(vid) * -0.00625) + 1.55) * 1000.0))


def mv_to_vid(mv: int) -> int:
    return int(round((1.55 - (float(mv) / 1000.0)) / 0.00625))


def verify_bc250_pci(bdf: str = BC250_GNB_BDF) -> None:
    """Verify AMD host bridge (0x1022) and BC-250 GPU (1002:13fe) before raw PCI config access."""
    host_vendor_path = f"/sys/bus/pci/devices/{bdf}/vendor"
    try:
        host_vendor = open(host_vendor_path, "r").read().strip().lower()
    except OSError as exc:
        raise RuntimeError(f"PCI host bridge {bdf} not accessible: {exc}") from exc
    if host_vendor != "0x1022":
        raise RuntimeError(f"Refusing raw SMU access: {bdf} vendor is {host_vendor}, expected AMD 0x1022")

    found_bc250 = False
    for vp in glob.glob("/sys/bus/pci/devices/*/vendor"):
        dev_dir = os.path.dirname(vp)
        try:
            ven = open(vp, "r").read().strip().lower()
            did = open(os.path.join(dev_dir, "device"), "r").read().strip().lower()
            if ven == BC250_PCI_VENDOR and did == BC250_PCI_DEVICE:
                found_bc250 = True
                break
        except OSError:
            continue
    if not found_bc250:
        raise RuntimeError("Refusing raw SMU access: AMD BC-250 (1002:13fe) PCI device not detected")


class Bc250Smu:
    """Thread-safe, timeout-bounded flock-synchronized PCI config SMU interface for AMD BC-250."""

    def __init__(self, bdf: str = BC250_GNB_BDF, use_flock: bool = True, timeout_s: float = 2.0):
        self._bdf = bdf
        self._config_path = f"/sys/bus/pci/devices/{bdf}/config"
        self._use_flock = use_flock
        self._timeout_s = timeout_s
        self._fd: Optional[int] = None
        self._thread_lock = threading.RLock()
        self._in_tx = False

    def __enter__(self) -> "Bc250Smu":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> None:
        with self._thread_lock:
            if self._fd is None:
                if os.geteuid() != 0:
                    raise PermissionError("Root privileges required to access PCI SMU config space")
                verify_bc250_pci(self._bdf)
                self._fd = os.open(self._config_path, os.O_RDWR | os.O_CLOEXEC)

    def close(self) -> None:
        with self._thread_lock:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    @contextmanager
    def _transaction(self) -> Iterator[int]:
        with self._thread_lock:
            fd = self._fd
            if fd is None:
                raise RuntimeError("SMU transport not opened")
            if not self._use_flock or self._in_tx:
                yield fd
                return
            deadline = time.monotonic() + self._timeout_s
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Timed out waiting for PCI config flock (SMU busy)")
                    time.sleep(0.005)
            self._in_tx = True
            try:
                yield fd
            finally:
                self._in_tx = False
                fcntl.flock(fd, fcntl.LOCK_UN)

    def _read32(self, fd: int, offset: int) -> int:
        return struct.unpack("<I", os.pread(fd, 4, offset))[0]

    def _write32(self, fd: int, offset: int, value: int) -> None:
        os.pwrite(fd, struct.pack("<I", value & 0xFFFFFFFF), offset)

    def read_smn(self, reg: int) -> int:
        with self._transaction() as fd:
            self._write32(fd, 0xB8, reg)
            return self._read32(fd, 0xBC)

    def write_smn(self, reg: int, value: int) -> None:
        with self._transaction() as fd:
            self._write32(fd, 0xB8, reg)
            self._write32(fd, 0xBC, value)

    def send_q3(self, msg_id: int, arg: int = 0, arg_high: int = 0, check_status: bool = True) -> int:
        """Send a Queue 3 SMU message and return the response arg register."""
        with self._transaction() as fd:
            # Wait for any previous mailbox command to finish; 0 is in-progress/busy
            # (except on cold virgin boot before any Q3 command has ever been issued).
            deadline = time.monotonic() + self._timeout_s
            ready = False
            zero_since: Optional[float] = None
            while time.monotonic() < deadline:
                self._write32(fd, 0xB8, Q3_RSP)
                st = self._read32(fd, 0xBC)
                if st in SMU_DONE_STATUSES:
                    ready = True
                    break
                if st == 0:
                    now = time.monotonic()
                    if zero_since is None:
                        zero_since = now
                    elif now - zero_since >= 0.08:
                        # Stable 0 across 80ms while holding flock -> virgin uninitialized mailbox
                        ready = True
                        break
                else:
                    zero_since = None
                time.sleep(0.002)

            if not ready:
                raise TimeoutError(f"SMU Q3 mailbox busy before sending msg 0x{msg_id:02X}")

            self._write32(fd, 0xB8, Q3_RSP)
            self._write32(fd, 0xBC, 0)
            self._write32(fd, 0xB8, Q3_ARG)
            self._write32(fd, 0xBC, pack_u32(arg))
            self._write32(fd, 0xB8, Q3_ARG + 4)
            self._write32(fd, 0xBC, pack_u32(arg_high))
            self._write32(fd, 0xB8, Q3_CMD)
            self._write32(fd, 0xBC, pack_u32(msg_id))

            status = 0
            completed = False
            deadline = time.monotonic() + self._timeout_s
            while time.monotonic() < deadline:
                self._write32(fd, 0xB8, Q3_RSP)
                status = self._read32(fd, 0xBC)
                if status in SMU_DONE_STATUSES:
                    completed = True
                    break
                time.sleep(0.002)

            if not completed:
                raise TimeoutError(f"SMU Q3 msg 0x{msg_id:02X} timed out (last status 0x{status:02X})")

            if check_status and status != SMU_RETURN_OK:
                raise RuntimeError(f"SMU Q3 msg 0x{msg_id:02X} failed with status 0x{status:02X}")

            self._write32(fd, 0xB8, Q3_ARG)
            return self._read32(fd, 0xBC)

    def check_communication(self) -> bool:
        rsp = self.send_q3(0x01, arg=123)
        if rsp != 124:
            raise RuntimeError(f"Unexpected SMU test response: {rsp} (expected 124)")
        return True

    def get_cpu_voltage_mv(self) -> int:
        return self.send_q3(0x36)

    def get_gpu_voltage_mv(self) -> int:
        return self.send_q3(0x37)

    def get_core_freq_mhz(self, core_id: int) -> int:
        return self.send_q3(0x43, arg=core_id)

    def apply_cpu_oc(self, frequency_mhz: int, scale: int, max_temp_c: int) -> Optional[int]:
        if isinstance(frequency_mhz, bool) or not (CPU_FREQ_MIN <= frequency_mhz <= CPU_FREQ_MAX):
            raise ValueError(f"CPU frequency {frequency_mhz} MHz out of range [{CPU_FREQ_MIN}, {CPU_FREQ_MAX}]")
        if isinstance(scale, bool) or not (CPU_SCALE_MIN <= scale <= CPU_SCALE_MAX):
            raise ValueError(f"F-VID scale {scale} out of range [{CPU_SCALE_MIN}, {CPU_SCALE_MAX}]")
        if isinstance(max_temp_c, bool) or not (CPU_TEMP_MIN <= max_temp_c <= CPU_TEMP_MAX):
            raise ValueError(f"Max temperature {max_temp_c}°C out of range [{CPU_TEMP_MIN}, {CPU_TEMP_MAX}]")

        gpu_tjmax = min(max_temp_c, 90)
        with self._transaction():
            self.check_communication()
            self.send_q3(0x8B, arg=max_temp_c)          # CPU max temperature
            self.send_q3(0x8C, arg=gpu_tjmax)           # GPU max temperature (capped <= 90C)
            self.send_q3(0x9A, arg=1)                   # Disable extra CPU/GPU voltage
            self.send_q3(0x50, arg=pack_s16(scale))     # Scale F-VID curve
            self.send_q3(0x8F, arg=frequency_mhz)       # Max CPU boost clock
            try:
                vid_mv = self.get_cpu_voltage_mv()
            except Exception:
                vid_mv = None

        if vid_mv is not None and 200 <= vid_mv <= 2000 and vid_mv > CPU_VID_SAFE_MAX_MV:
            raise RuntimeError(
                f"SAFETY WARNING: Post-apply CPU VID {vid_mv} mV exceeds {CPU_VID_SAFE_MAX_MV} mV! "
                "Lower frequency or apply stronger negative F-VID scale immediately."
            )
        return vid_mv

    def read_core_presence_mask(self) -> int:
        return self.read_smn(CORE_MASK_REG)

    def unlock_8_cores(self, force: bool = False) -> Tuple[int, int, bool]:
        """Write core presence mask 0xFF via SMU Q3 0x98.

        Returns (before_mask, after_mask, reboot_needed).
        """
        with self._transaction():
            before = self.read_core_presence_mask()
            if (before & 0xFF) == 0xFF:
                return before, before, False
            if (before & 0xFF) != 0x77 and not force:
                raise RuntimeError(
                    f"Non-0x77 core presence mask (0x{before:08X}) detected; enable Force (-f) to proceed at your own risk"
                )
            self.send_q3(SMU_MSG_WRITE_CORE_MASK_FF, arg=CORE_MASK_REG)
            time.sleep(0.2)
            after = self.read_core_presence_mask()
            if (after & 0xFF) != 0xFF:
                raise RuntimeError(f"Core mask write did not stick (still 0x{after:08X})")
            return before, after, True
