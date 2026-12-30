"""v3.19 截圖（開發用）：逐字稿中心（範例資料，不用使用者的逐字稿）→ tests/_artifacts/shots_319/。

執行：.\\.venv\\Scripts\\python.exe tools\\shot_319.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_transcript_center as tc_test  # noqa: E402  (範例逐字稿)
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.config import AppConfig  # noqa: E402
from app.transcript_center import TranscriptCenter  # noqa: E402
from app.ui_overlay import build_dialog_stylesheet  # noqa: E402

OUT = ROOT / "tests" / "_artifacts" / "shots_319"


def pump(app, n=20):
    for _ in range(n):
        app.processEvents()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication(sys.argv)
    cfg = AppConfig()
    _, _, _, _, ui_px = cfg.effective_fonts()
    d = tc_test.make_folder()
    rows = [("Let's go through the action items from last week.", "我們來看上週的待辦事項。", "Kevin"),
            ("The supplier confirmed the new battery samples ship on Monday.", "供應商確認新的電池樣品週一出貨。", "Alice"),
            ("Can we move the design review to Thursday afternoon?", "設計審查可以改到週四下午嗎？", "王小明"),
            ("Thursday works for me. I'll send the invite.", "週四我可以，我會發邀請。", "Kevin"),
            ("We still need the thermal test report before the launch meeting.", "上市會議前我們還需要熱測試報告。", "Alice")]
    from datetime import datetime

    tc_test.T0 = datetime(2026, 12, 5, 14, 30, 2).timestamp()  # 範例時間跟檔名一致
    tc_test.write_jsonl(d / "teams_transcript_20261205_143000.jsonl",
                        [tc_test.row(i, o, t, s, s) for i, (o, t, s) in enumerate(rows * 4)])
    w = TranscriptCenter(d, stylesheet=build_dialog_stylesheet(cfg.theme_skin, ui_px), summarize=lambda p: None)
    w.resize(1100, 620)
    w.present()
    pump(app)
    w.grab().save(str(OUT / "center_sessions.png"))
    w.txt_search.setText("供應商")
    w.run_search()
    w.list.setCurrentRow(0)
    pump(app)
    w.grab().save(str(OUT / "center_search.png"))
    w.close()
    print("saved", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
