"""CSV Telemetry Recorder and SQLite Tuning/Benchmark History Database."""

from __future__ import annotations

from contextlib import contextmanager
import csv
from dataclasses import asdict, dataclass
import datetime
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional

from .constants import USER_DATA_DIR, USER_DB_PATH, USER_LOGS_DIR
from .telemetry import TelemetrySnapshot


class TelemetryCsvLogger:
    """Streams live 1 Hz telemetry snapshots to a timestamped CSV file."""

    FIELDS = [
        "iso_time",
        "epoch",
        "profile",
        "fps",
        "cpu_pct",
        "cpu_max_ghz",
        "cpu_avg_ghz",
        "cpu_target_ghz",
        "cpu_temp_c",
        "cpu_mv",
        "gpu_pct",
        "gpu_ghz",
        "gpu_temp_c",
        "soc_temp_c",
        "vrm_temp_c",
        "vram_temp_c",
        "gpu_mv",
        "socket_power_w",
        "gfx_power_w",
        "vram_gib",
        "ram_gib",
        "mem_used_gib",
        "mem_pct",
        "fan_rpm",
        "fan_pwm_pct",
    ]

    def __init__(self, logs_dir: Path = USER_LOGS_DIR):
        self.logs_dir = logs_dir
        self._file = None
        self._writer = None
        self.current_path: Optional[Path] = None
        self.rows_written: int = 0

    @property
    def is_recording(self) -> bool:
        return self._file is not None

    def start(self, tag: str = "session") -> Path:
        self.stop()
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_tag = "".join(c if c.isalnum() or c in "-_" else "_" for c in tag)[:32]
        path = self.logs_dir / f"telemetry_{safe_tag}_{ts}.csv"
        idx = 1
        while path.exists():
            path = self.logs_dir / f"telemetry_{safe_tag}_{ts}_{idx}.csv"
            idx += 1
        self._file = open(path, "w", newline="")
        self._writer = csv.DictWriter(self._file, fieldnames=self.FIELDS)
        self._writer.writeheader()
        self._file.flush()
        self.current_path = path
        self.rows_written = 0
        return path

    def write(self, snap: TelemetrySnapshot, profile: str = "") -> None:
        if not self._writer:
            return
        self._writer.writerow(
            {
                "iso_time": datetime.datetime.fromtimestamp(snap.timestamp).isoformat(timespec="seconds"),
                "epoch": f"{snap.timestamp:.2f}",
                "profile": profile,
                "fps": "" if snap.fps is None else f"{snap.fps:.1f}",
                "cpu_pct": f"{snap.cpu_pct:.1f}",
                "cpu_max_ghz": f"{snap.cpu_max_ghz:.3f}",
                "cpu_avg_ghz": f"{snap.cpu_avg_ghz:.3f}",
                "cpu_target_ghz": f"{snap.cpu_target_ghz:.3f}",
                "cpu_temp_c": "" if snap.cpu_temp_c is None else f"{snap.cpu_temp_c:.1f}",
                "cpu_mv": "" if snap.cpu_mv is None else str(snap.cpu_mv),
                "gpu_pct": "" if snap.gpu_pct is None else f"{snap.gpu_pct:.1f}",
                "gpu_ghz": "" if snap.gpu_ghz is None else f"{snap.gpu_ghz:.3f}",
                "gpu_temp_c": "" if snap.gpu_temp_c is None else f"{snap.gpu_temp_c:.1f}",
                "soc_temp_c": "" if snap.soc_temp_c is None else f"{snap.soc_temp_c:.1f}",
                "vrm_temp_c": "" if snap.vrm_temp_c is None else f"{snap.vrm_temp_c:.1f}",
                "vram_temp_c": "" if snap.vram_temp_c is None else f"{snap.vram_temp_c:.1f}",
                "gpu_mv": "" if snap.gpu_mv is None else str(snap.gpu_mv),
                "socket_power_w": "" if snap.socket_power_w is None else f"{snap.socket_power_w:.1f}",
                "gfx_power_w": "" if snap.gfx_power_w is None else f"{snap.gfx_power_w:.1f}",
                "vram_gib": f"{snap.vram_gib:.3f}",
                "ram_gib": f"{snap.ram_gib:.3f}",
                "mem_used_gib": f"{snap.mem_used_gib:.3f}",
                "mem_pct": f"{snap.mem_pct:.1f}",
                "fan_rpm": "" if snap.fan_rpm is None else str(snap.fan_rpm),
                "fan_pwm_pct": "" if snap.fan_pwm_pct is None else f"{snap.fan_pwm_pct:.1f}",
            }
        )
        self.rows_written += 1
        if self.rows_written % 5 == 0 and self._file:
            self._file.flush()

    def stop(self) -> Optional[Path]:
        path = self.current_path
        if self._file:
            try:
                self._file.flush()
                self._file.close()
            except OSError:
                pass
        self._file = None
        self._writer = None
        self.current_path = None
        return path

    def list_logs(self) -> List[Path]:
        if not self.logs_dir.exists():
            return []
        return sorted(self.logs_dir.glob("telemetry_*.csv"), reverse=True)


@dataclass
class TuningRunRecord:
    id: Optional[int] = None
    timestamp: str = ""
    test_type: str = ""
    duration_s: float = 0.0
    status: str = "PASS"  # PASS / ABORTED / FAILED
    score: float = 0.0
    score_unit: str = "pts"
    cpu_freq_mhz: int = 3700
    cpu_scale: int = -14
    cpu_max_temp_cfg: int = 90
    cpu_threads: int = 16
    gpu_min_mhz: int = 500
    gpu_max_mhz: int = 2000
    gpu_max_mv: int = 980
    active_cus: int = 40
    avg_cpu_ghz: float = 0.0
    avg_gpu_ghz: float = 0.0
    peak_cpu_temp_c: float = 0.0
    peak_gpu_temp_c: float = 0.0
    peak_power_w: float = 0.0
    avg_power_w: float = 0.0
    peak_cpu_mv: int = 0
    peak_gpu_mv: int = 0
    clock_stretch_pct: float = 0.0
    efficiency_score_per_w: float = 0.0
    notes: str = ""
    config_json: str = "{}"


class TuningHistoryDB:
    """Persistent SQLite database of benchmark & stress test runs for OC/UV optimization."""

    def __init__(self, db_path: Path = USER_DB_PATH):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tuning_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    test_type TEXT NOT NULL,
                    duration_s REAL NOT NULL,
                    status TEXT NOT NULL,
                    score REAL NOT NULL,
                    score_unit TEXT NOT NULL,
                    cpu_freq_mhz INTEGER,
                    cpu_scale INTEGER,
                    cpu_max_temp_cfg INTEGER,
                    cpu_threads INTEGER,
                    gpu_min_mhz INTEGER,
                    gpu_max_mhz INTEGER,
                    gpu_max_mv INTEGER,
                    active_cus INTEGER,
                    avg_cpu_ghz REAL,
                    avg_gpu_ghz REAL,
                    peak_cpu_temp_c REAL,
                    peak_gpu_temp_c REAL,
                    peak_power_w REAL,
                    avg_power_w REAL,
                    peak_cpu_mv INTEGER,
                    peak_gpu_mv INTEGER,
                    clock_stretch_pct REAL,
                    efficiency_score_per_w REAL,
                    notes TEXT,
                    config_json TEXT
                )
                """
            )

    def insert_run(self, rec: TuningRunRecord) -> int:
        if not rec.timestamp:
            rec.timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if rec.avg_power_w > 1.0 and rec.score > 0:
            rec.efficiency_score_per_w = round(rec.score / rec.avg_power_w, 3)
        d = asdict(rec)
        d.pop("id", None)
        cols = ", ".join(d.keys())
        placeholders = ", ".join("?" for _ in d)
        with self._connect() as conn:
            cur = conn.execute(f"INSERT INTO tuning_runs ({cols}) VALUES ({placeholders})", tuple(d.values()))
            return int(cur.lastrowid)

    def list_runs(self, test_type: Optional[str] = None, order_by: str = "id DESC", limit: int = 200) -> List[TuningRunRecord]:
        allowed_orders = {
            "id DESC",
            "score DESC",
            "efficiency_score_per_w DESC",
            "peak_gpu_temp_c ASC",
            "peak_cpu_temp_c ASC",
        }
        order = order_by if order_by in allowed_orders else "id DESC"
        sql = "SELECT * FROM tuning_runs"
        params: List[Any] = []
        if test_type and test_type != "All":
            sql += " WHERE test_type = ?"
            params.append(test_type)
        sql += f" ORDER BY {order} LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [TuningRunRecord(**dict(r)) for r in rows]

    def update_notes(self, run_id: int, notes: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE tuning_runs SET notes = ? WHERE id = ?", (notes, run_id))

    def delete_run(self, run_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM tuning_runs WHERE id = ?", (run_id,))

    def export_csv(self, dest: Path) -> Path:
        runs = self.list_runs(limit=10000)
        fields = list(TuningRunRecord.__dataclass_fields__.keys())
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            for r in runs:
                w.writerow(asdict(r))
        return dest

    def export_markdown(self, dest: Path) -> Path:
        runs = self.list_runs(limit=200)
        dest.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "# AMD BC-250 Tuning & Benchmark Report",
            "",
            "| Time | Test | Status | Score | Eff (/W) | CPU OC | GPU Range / Max mV | CUs | Avg CPU/GPU GHz | Peak Temps | Peak Pwr | Notes |",
            "|---|---|---|---:|---:|---|---|---:|---|---|---:|---|",
        ]
        for r in runs:
            safe_notes = (r.notes or "").replace("|", "\\|").replace("\n", " ").replace("\r", " ")
            lines.append(
                f"| {r.timestamp} | {r.test_type} | {r.status} | "
                f"{r.score:.1f} {r.score_unit} | {r.efficiency_score_per_w:.2f} | "
                f"{r.cpu_freq_mhz}MHz ({r.cpu_scale}) | {r.gpu_min_mhz}-{r.gpu_max_mhz}MHz / {r.gpu_max_mv}mV | "
                f"{r.active_cus} | {r.avg_cpu_ghz:.2f}/{r.avg_gpu_ghz:.2f} | "
                f"C:{r.peak_cpu_temp_c:.0f}° G:{r.peak_gpu_temp_c:.0f}° | {r.peak_power_w:.0f}W | {safe_notes} |"
            )
        dest.write_text("\n".join(lines) + "\n")
        return dest
