"""v3.20 截圖（開發用）：設定頁「⚡ 工具列一鍵設定」→ tests/_artifacts/shots_320/。

執行：.\\.venv\\Scripts\\python.exe tools\\shot_320.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app import toolbar_presets as tbp  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.ui_overlay import SettingsDialog  # noqa: E402

OUT = ROOT / "tests" / "_artifacts" / "shots_320"


def pump(app, n=20):
    for _ in range(n):
        app.processEvents()


def grab_area(sd, name: str) -> None:
    host = sd.grp_toolbar.parentWidget()
    top = sd._tb_preset_wrap.mapTo(host, sd._tb_preset_wrap.rect().topLeft()).y() - 8
    g = sd.grp_toolbar.geometry()
    rect = QRect(0, max(0, top), host.width(), g.bottom() - top + 10)
    host.grab(rect).save(str(OUT / name))


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication(sys.argv)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.No)
    sd = SettingsDialog(AppConfig())
    sd.resize(1100, 1400)
    sd.show()
    # 切到有工具列勾選的分頁
    w = sd.grp_toolbar
    while w is not None:
        p = w.parentWidget()
        from PySide6.QtWidgets import QStackedWidget, QTabWidget

        if isinstance(p, QStackedWidget) and isinstance(p.parentWidget(), QTabWidget):
            p.parentWidget().setCurrentWidget(w)
            break
        w = p
    pump(app)
    for key, fname in ((tbp.FACTORY, "preset_factory.png"), (tbp.MEETING, "preset_meeting.png"), (tbp.MINIMAL, "preset_minimal.png")):
        sd.cmb_tb_preset.setCurrentIndex(sd.cmb_tb_preset.findData(key))
        sd._apply_tb_preset(key)
        pump(app)
        grab_area(sd, fname)
    sd.close()
    print("saved", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
