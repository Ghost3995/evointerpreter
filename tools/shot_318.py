"""v3.18 截圖（開發用，需要解鎖的桌面）：音訊來源選單的小圖示 → tests/_artifacts/shots_318/。

執行：.\\.venv\\Scripts\\python.exe tools\\shot_318.py   （設定檔導到暫存資料夾，不動使用者設定）
清單是獨立的彈出視窗，所以用螢幕截圖（QScreen.grabWindow）抓主視窗上方加清單的範圍。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

import test_popup_zorder as pz  # noqa: E402  (設定檔導到暫存資料夾)
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtQuick import QQuickItem, QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.ui_overlay import create_overlay_engine  # noqa: E402

OUT = ROOT / "tests" / "_artifacts" / "shots_318"
TIP = "即時切換擷取音源（切換後立即套用，不中斷翻譯）"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication.instance() or QApplication(sys.argv)
    cfg = pz.cfg_mod.AppConfig()
    cfg.subtitle_mode = False
    cfg.audio_mode = "system_loopback"
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    try:
        bridge.set_ready_state(True)
        pz.pump(app, 1.0)
        combo = next((it for it in win.findChildren(QQuickItem)
                      if it.property("tipText") in (TIP,) and it.property("itemsModel") is not None and it.isVisible()), None)
        if combo is None:
            print("source combo not found")
            return 1
        pz.pump(app, 0.3)
        img = win.grabWindow()  # 主視窗上方（目前選取的項目也有圖示）
        dpr = img.devicePixelRatio() or 1.0
        top = combo.mapToScene(QPointF(0, 0))
        img.copy(0, 0, int(img.width()), int((top.y() + combo.height() + 12) * dpr)).save(str(OUT / "toolbar.png"))
        c = combo.mapToScene(QPointF(combo.width() / 2, combo.height() / 2))
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(c.x()), int(c.y())))  # 打開清單
        pz.pump(app, 0.8)
        pops = [w for w in app.topLevelWindows() if w is not win and w.isVisible() and isinstance(w, QQuickWindow)]
        if pops:
            pops[0].grabWindow().save(str(OUT / "source_menu.png"))
        else:
            print("popup window not found")
        print("saved", OUT)
    finally:
        bridge.cleanup() if hasattr(bridge, "cleanup") else None
        del engine
        pz.pump(app, 0.3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
