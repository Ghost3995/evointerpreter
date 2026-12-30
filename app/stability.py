"""v3.69 這台電腦的穩定紀錄（藍圖 3.69：「關於」頁看得到這台電腦的穩定紀錄；公開條件 (1) 的證據）。

只數行數與日期，不讀會議內容、不印視窗標題（U15）：
- translator.log（連同輪替留下的 translator.log.1…5，一份 3 MB，約一個月）：哪幾天有用（啟動或開始翻譯）、
  啟動幾次（「Startup: window loaded」）、上次沒有正常結束幾次（「Previous run did not end normally」）
- crash_native.log：真的閃退幾次，一場只算一次；Windows 自己處理掉的內部例外不算（`diagnostics.native_crash_view`）
- recovery.jsonl：自動恢復幾次
tools/public_readiness.py 用同一份計算。
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Iterable, List

DAYS_NEEDED = 28  # 公開條件 (1)：連續 4 週不用手動重開
_DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) \d{2}:\d{2}:\d{2}")
_REAL_CRASH_RE = re.compile(r"Fatal Python error|Fatal Qt error|access violation|stack overflow|Windows fatal exception", re.I)
ROTATED = 5  # diagnostics 的 RotatingFileHandler backupCount


def longest_streak(days: Iterable[dt.date]) -> int:
    """連續有用的天數（最長一段）。"""
    best = run = 0
    prev = None
    for d in sorted(set(days)):
        run = run + 1 if prev is not None and (d - prev).days == 1 else 1
        best = max(best, run)
        prev = d
    return best


def log_files(logs: Path) -> List[Path]:
    """translator.log 與輪替留下的舊檔，舊的在前。"""
    out = [logs / f"translator.log.{i}" for i in range(ROTATED, 0, -1)]
    out.append(logs / "translator.log")
    return [p for p in out if p.is_file()]


def collect(logs: Path) -> dict:
    days, starts, abnormal = set(), 0, 0
    for log in log_files(logs):
        try:
            with log.open(encoding="utf-8", errors="replace") as f:
                for ln in f:
                    m = _DAY_RE.match(ln)
                    if not m:
                        continue
                    if "Startup: ready to translate" in ln or "=== EvoInterpreter v" in ln or "Teams Live Translator start" in ln:
                        try:
                            days.add(dt.date.fromisoformat(m.group(1)))
                        except ValueError:
                            pass
                    if "Startup: window loaded" in ln:
                        starts += 1
                    if "Previous run did not end normally" in ln:
                        abnormal += 1
        except OSError:
            pass
    crashes, last_crash = 0, ""
    try:
        from . import diagnostics

        text = (logs / "crash_native.log").read_text(encoding="utf-8", errors="replace")
        view, _benign = diagnostics.native_crash_view(text, max_lines=100000)
        counted = False
        session = ""
        for ln in view:  # 一場只算一次（一次閃退會有好幾行）
            if ln.startswith("=== Session start"):
                session, counted = ln, False
            elif _REAL_CRASH_RE.search(ln) and not counted:
                crashes += 1
                counted = True
                m = re.search(r"(\d{4}-\d{2}-\d{2})", session)
                last_crash = m.group(1) if m else last_crash
    except (OSError, ImportError, ValueError):
        pass
    recoveries = 0
    try:
        recoveries = sum(1 for ln in (logs / "recovery.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip())
    except OSError:
        pass
    return {"days_used": len(days), "first_day": min(days).isoformat() if days else "",
            "span_days": (max(days) - min(days)).days + 1 if days else 0, "longest_streak": longest_streak(days),
            "starts": starts, "abnormal_ends": abnormal, "real_crashes": crashes, "last_crash": last_crash,
            "auto_recoveries": recoveries}


def summary_lines(r: dict) -> List[str]:
    """設定「關於與支持」顯示的文字（中文；其他語言由 i18n 樣板轉換）。"""
    if not r.get("days_used") and not r.get("starts"):
        return ["這台電腦還沒有使用紀錄"]
    lines = [f"從 {r['first_day'] or '—'} 起用了 {r['days_used']} 天（最長連續 {r['longest_streak']} 天），啟動 {r['starts']} 次",
             f"沒有正常結束 {r['abnormal_ends']} 次、閃退 {r['real_crashes']} 次、自動恢復 {r['auto_recoveries']} 次"]
    if r.get("last_crash"):
        lines.append(f"最後一次閃退：{r['last_crash']}")
    return lines
