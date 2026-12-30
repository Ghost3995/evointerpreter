"""v3.47 真 Teams 會議紀錄。

安裝資料夾裡的「真會議效能紀錄.cmd」用 `--meeting-log` 開 TLT；這一次執行的每一場監聽，每句定稿時寫一行數字到
logs\\meeting_log_<時間>.jsonl：講完到譯文出現、辨識、翻譯秒數，TLT（含它開的子程式）與 Teams 這段時間平均用了幾顆核心、
TLT 記憶體。停止時寫一行總結。沒有句子、名字、視窗標題（U15）；不開計時器（每句定稿時順便量，U11）。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional

FLAG = "--meeting-log"
ENV = "TLT_MEETING_LOG"
TEAMS_EXES = ("ms-teams.exe", "teams.exe", "msedgewebview2.exe")


def wanted(argv: Optional[list] = None) -> bool:
    return FLAG in (sys.argv if argv is None else argv) or os.environ.get(ENV) == "1"


def _teams_cpu_s() -> float:
    """Teams（含它的 WebView2 子程式）到現在用了幾秒 CPU。只看行程名稱，不讀視窗標題。"""
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return 0.0
    total = 0.0
    roots = []
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info.get("name") or "").lower() in ("ms-teams.exe", "teams.exe"):
                roots.append(p)
        except Exception:  # noqa: BLE001
            continue
    seen = set()
    for r in roots:
        try:
            for p in [r] + r.children(recursive=True):
                if p.pid in seen:
                    continue
                seen.add(p.pid)
                t = p.cpu_times()
                total += t.user + t.system
        except Exception:  # noqa: BLE001
            continue
    return total


class MeetingLog:
    def __init__(self, logs_dir: Path, usage=None, teams_cpu=None, clock=time.time) -> None:
        from . import perf_check

        self._usage = usage or perf_check.tree_usage
        self._teams = teams_cpu or _teams_cpu_s
        self._clock = clock
        self._lock = threading.Lock()
        self.path = Path(logs_dir) / f"meeting_log_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
        self.sessions = 0
        self._t0 = self._last_t = 0.0
        self._last_cpu = self._last_teams = 0.0
        self._counts: Dict[str, int] = {}
        self._finals = 0
        self.active = False

    def _write(self, rec: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def start(self, version: str = "", hw: Optional[dict] = None) -> None:
        with self._lock:
            self.sessions += 1
            self._t0 = self._last_t = self._clock()
            self._last_cpu = float(self._usage()[0])
            self._last_teams = float(self._teams())
            self._counts = {}
            self._finals = 0
            self.active = True
        self._write({"event": "start", "session": self.sessions, "v": version, "when": time.strftime("%Y-%m-%d %H:%M:%S"),
                     "cpu_name": str((hw or {}).get("cpu_name", ""))[:80], "gpus": list((hw or {}).get("gpus", []))[:4],
                     "cores": os.cpu_count() or 0})

    def final(self, delay_s: Optional[float], asr_s: Optional[float], mt_s: Optional[float]) -> None:
        if not self.active:
            return
        now = self._clock()
        cpu, mem = self._usage()
        teams = float(self._teams())
        with self._lock:
            dt = max(0.001, now - self._last_t)
            rec = {"t": round(now - self._t0, 1),
                   "delay": None if delay_s is None else round(float(delay_s), 2),
                   "asr": None if asr_s is None else round(float(asr_s), 2),
                   "mt": None if mt_s is None else round(float(mt_s), 2),
                   "tlt_cores": round(max(0.0, float(cpu) - self._last_cpu) / dt, 2),
                   "teams_cores": round(max(0.0, teams - self._last_teams) / dt, 2),
                   "tlt_mem_mb": int(round(float(mem)))}
            self._last_t, self._last_cpu, self._last_teams = now, float(cpu), teams
            self._finals += 1
        self._write(rec)

    def note(self, kind: str) -> None:
        if not self.active:
            return
        with self._lock:
            self._counts[kind] = self._counts.get(kind, 0) + 1

    def stop(self, summary: Optional[dict] = None) -> None:
        if not self.active:
            return
        with self._lock:
            self.active = False
            rec = {"event": "stop", "session": self.sessions, "finals": self._finals, "counts": dict(self._counts),
                   "minutes": round((self._clock() - self._t0) / 60.0, 1)}
        if summary:
            keep = ("delay_med", "delay_p90", "delay_max", "over3s", "asr_med", "asr_p90", "mt_med", "mt_p90",
                    "cpu_cores", "mem_peak_mb", "asr_backend", "mt_backend")
            rec["summary"] = {k: summary.get(k) for k in keep if k in summary}
        self._write(rec)
