"""量測幾個目前在畫面主執行緒上做的工作要多久（v3.18 Tick 依據）。

用法：.venv\\Scripts\\python.exe tools\\ui_thread_cost.py
只讀取，不改任何設定；會連一次 GitHub（更新檢查）與本機 LM Studio／Ollama（找摘要模型）。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import feedback, meeting_summary, updater  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.diagnostics import read_diagnostics_report  # noqa: E402
from app.offline_nmt import OfflineNmtManager  # noqa: E402


def timed(name, fn):
    t = time.perf_counter()
    try:
        out = fn()
        note = "ok"
    except Exception as exc:  # noqa: BLE001
        out, note = None, f"{type(exc).__name__}: {str(exc)[:80]}"
    ms = (time.perf_counter() - t) * 1000
    print(f"{name:<40} {ms:9.1f} ms  {note}")
    return out


def main() -> None:
    cfg = AppConfig.load()
    timed("OfflineNmtManager()", OfflineNmtManager)
    mgr = OfflineNmtManager()
    timed("offline pack count (cold)", mgr.installed_pack_count)
    timed("offline pack MB (cold)", mgr.total_installed_mb)
    timed("offline pack MB (cached)", mgr.total_installed_mb)
    timed("offline list_packs", mgr.list_packs)
    for i in range(2):
        timed(f"summary resolve_endpoint #{i + 1}", lambda: meeting_summary.resolve_endpoint(cfg))
    timed("update check (GitHub)", updater.check_for_update)
    timed("feedback.build_diagnostics", lambda: feedback.build_diagnostics(cfg))
    timed("read_diagnostics_report", read_diagnostics_report)


if __name__ == "__main__":
    main()
