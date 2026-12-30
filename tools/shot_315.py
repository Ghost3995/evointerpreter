"""v3.15 截圖（開發用）：專有名詞建議列、「修正這句」對話框 → tests/_artifacts/shots_315/。

執行：.\\.venv\\Scripts\\python.exe tools\\shot_315.py   （設定檔導到暫存資料夾，不動使用者設定）
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

import test_popup_zorder as pz  # noqa: E402  (設定檔導到暫存資料夾)
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import learning  # noqa: E402
from app.correction_dialog import CorrectionDialog  # noqa: E402
from app.pipeline import SubtitleItem  # noqa: E402
from app.ui_overlay import build_dialog_stylesheet, create_overlay_engine  # noqa: E402

OUT = ROOT / "tests" / "_artifacts" / "shots_315"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    learning._shared = learning.LearnedMemory(Path(tempfile.mkdtemp()) / "learned.json")
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication.instance() or QApplication(sys.argv)
    cfg = pz.cfg_mod.AppConfig()
    cfg.subtitle_mode = False
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    try:
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        pz.pump(app, 1.0)
        lines = [("We finished the EVT build yesterday.", "我們昨天完成了 EVT 版本。"),
                 ("The EVT units ship to the lab on Monday.", "EVT 機台週一送到實驗室。"),
                 ("After EVT we start the thermal test.", "EVT 之後開始熱測試。")]
        for i, (o, t) in enumerate(lines):
            bridge.on_subtitle_update(SubtitleItem(10 + i, "10:00:0%d" % i, "en", o, t, True, speaker_name="Kevin"))
        pz.pump(app, 1.0)
        win.grabWindow().save(str(OUT / "term_suggest.png"))
        _, _, _, _, ui_px = cfg.effective_fonts()
        dlg = CorrectionDialog(learning.shared(), "The new bill is ready for the Ava team.", "新的帳單已為 Ava 團隊準備好。",
                               lambda *a: None, on_add_term=lambda o, t: None,
                               stylesheet=build_dialog_stylesheet(cfg.theme_skin, ui_px))
        dlg.txt_orig.setPlainText("The new build is ready for the Avex team.")
        dlg.txt_tr.setPlainText("新版本已為 Avex 團隊準備好。")
        dlg.show()
        pz.pump(app, 0.6)
        dlg.grab().save(str(OUT / "correction_dialog.png"))
        dlg.close()
        print("saved", OUT)
    finally:
        bridge.cleanup()
        win.hide()
        pz.pump(app, 0.2)
        bridge.deleteLater()
        app.processEvents()
    return 0


if __name__ == "__main__":
    sys.exit(main())
