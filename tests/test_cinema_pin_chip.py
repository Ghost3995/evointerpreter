"""v3.13 電影模式右上角「鎖定最上層」、「1 2 3 句數」與「原」（只看譯文）小圖示（使用者要求：工具列收起時也能一鍵鎖定最上層並看到狀態）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_cinema_pin_chip.py   （真的 QML 視窗，需解鎖螢幕）
- 工具列收起時，右上角「🧰 顯示工具列」「⛶ 展開」旁邊有 📌 圖示，滑鼠移入才顯示（跟另外兩顆一樣）
- 點它切換 always_on_top（存檔）、圖示狀態跟著變；用工具列 / 托盤的切換，圖示也同步
- 工具列打開時小圖示收起（工具列裡有 📌 置頂）
- 用小圖示切換鎖定後，工具列的下拉選單仍在主視窗上面（v3.11 修過的上下層問題不回歸）
"""
from __future__ import annotations

import copy
import gc
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

import test_popup_zorder as pz  # noqa: E402  (同時把設定檔導到暫存資料夾)
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

cfg_mod = pz.cfg_mod
from app.ui_overlay import create_overlay_engine  # noqa: E402

check = pz.check
pump = pz.pump


def find(win, name):
    def walk(it):
        for c in it.childItems():
            if c.objectName() == name:
                return c
            r = walk(c)
            if r is not None:
                return r
        return None

    return walk(win.contentItem())


def is_top(win):
    return bool(pz.user32.GetWindowLongPtrW(int(win.winId()), pz.GWL_EXSTYLE) & pz.WS_EX_TOPMOST)


def chip_of(pin):
    it = pin
    while it is not None and it.property("radius") != 12:
        it = it.parentItem()
    return it


def hover(app, win, item):
    c = item.mapToScene(QPointF(item.width() / 2, item.height() / 2))
    pt = QPoint(int(c.x()), int(c.y()))
    QTest.mouseMove(win, QPoint(pt.x() - 30, pt.y() + 30))
    pump(app, 0.05)
    QTest.mouseMove(win, pt)
    pump(app, 0.4)
    return pt


def startup_topmost(app):
    """v3.12 錄影時發現：啟動時就設定鎖定最上層，視窗其實沒在最上層；切電影模式、設定按確定也會掉。"""
    cfg = cfg_mod.AppConfig()
    cfg.always_on_top = True
    cfg.subtitle_mode = False
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    try:
        bridge.set_ready_state(True)
        pump(app, 1.2)
        check("[startup pinned] window is topmost right after start", is_top(win))
        bridge.toggleSubtitleMode()
        pump(app, 1.0)
        check("[startup pinned] still topmost in cinema mode", is_top(win))
        bridge._apply_new_config(copy.deepcopy(bridge._cfg))
        pump(app, 0.6)
        check("[startup pinned] still topmost after settings OK", is_top(win))
    finally:
        bridge.cleanup()
        win.hide()
        win = None
        pump(app, 0.2)
        engine = None
        bridge.deleteLater()
        app.processEvents()
        bridge = None
        gc.collect()


def main():
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication.instance() or QApplication(sys.argv)
    startup_topmost(app)
    cfg = cfg_mod.AppConfig()
    cfg.always_on_top = False
    cfg.subtitle_mode = True
    cfg.subtitle_toolbar_visible = False
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    try:
        bridge.set_ready_state(True)
        pump(app, 1.2)
        pin = find(win, "cinemaChipPin")
        check("pin icon exists in the cinema corner chip", pin is not None)
        if pin is None:
            return 1
        chip = chip_of(pin)
        check("corner chip is shown while the cinema toolbar is hidden", chip is not None and chip.isVisible())
        pt = hover(app, win, pin)
        check("chip appears on hover", chip.property("opacity") > 0.5, chip.property("opacity"))
        shot = os.environ.get("TLT_PIN_SHOT")
        if shot:
            win.grabWindow().save(shot)
        check("pin shows 'not pinned' state", pin.property("pinned") is False)

        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt)
        pump(app, 0.3)
        check("click turns always-on-top on", bridge.alwaysOnTop is True and bridge._cfg.always_on_top is True)
        check("pin shows 'pinned' state", pin.property("pinned") is True)
        check("window really is topmost (WS_EX_TOPMOST)", is_top(win))
        saved = cfg_mod.AppConfig.load() if hasattr(cfg_mod.AppConfig, "load") else None
        if saved is not None:
            check("always-on-top saved to config", saved.always_on_top is True)

        bridge.toggleAlwaysOnTop()  # 工具列 📌 / 托盤走同一個 slot
        pump(app, 0.2)
        check("pin follows toolbar/tray toggle", pin.property("pinned") is False)
        check("window no longer topmost after unpinning", not is_top(win))
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt)
        pump(app, 0.3)
        check("second click pins again", bridge.alwaysOnTop is True and pin.property("pinned") is True)

        # v3.13：小「1 2 3」句數圖示，與工具列「句數」同步
        lines = [find(win, f"cinemaChipLine{n}") for n in (1, 2, 3)]
        check("1/2/3 line-count icons exist in the corner chip", all(x is not None for x in lines))
        if all(x is not None for x in lines):
            for n in (1, 3, 2):
                ptn = hover(app, win, lines[n - 1])
                QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, ptn)
                pump(app, 0.3)
                check(f"click {n} -> cinema shows {n} sentence(s) (saved)",
                      bridge.maxVisibleLines == n and bridge._cfg.subtitle_max_visible_lines == n
                      and cfg_mod.AppConfig.load().subtitle_max_visible_lines == n, bridge.maxVisibleLines)
                check(f"icon {n} is highlighted, others not",
                      [bool(x.property("current")) for x in lines] == [k == n for k in (1, 2, 3)])
            bridge.setQuickMaxVisibleLines(3)  # 工具列「句數」走同一個 slot
            pump(app, 0.2)
            check("icons follow the toolbar line-count buttons", bool(lines[2].property("current")))
            check("normal-mode line count untouched", bridge._cfg.max_visible_lines == cfg.max_visible_lines,
                  (bridge._cfg.max_visible_lines, cfg.max_visible_lines))
            bridge.setQuickMaxVisibleLines(2)
            pump(app, 0.2)
            pt = hover(app, win, pin)

        # v3.13：小「原」圖示（只看譯文），與工具列「📖 原文」、設定同步
        orig = find(win, "cinemaChipOrig")
        check("'原' (original text) icon exists in the corner chip", orig is not None)
        if orig is not None:
            check("original text shown by default", bridge.showOriginal is True and orig.property("on") is True)
            pto = hover(app, win, orig)
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pto)
            pump(app, 0.3)
            check("click '原' -> translation only (saved)",
                  bridge.showOriginal is False and cfg_mod.AppConfig.load().show_original is False and orig.property("on") is False)
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pto)
            pump(app, 0.3)
            check("click again -> original text back", bridge.showOriginal is True and orig.property("on") is True)
            pt = hover(app, win, pin)

        bridge.toggleSubtitleToolbarVisible()
        pump(app, 0.6)
        check("chip hides when the cinema toolbar is shown", not chip.isVisible())
        tbo = find(win, "cinemaTbOriginal")
        check("toolbar has the '📖 原文' button by default", tbo is not None and tbo.isVisible())
        if tbo is not None and tbo.isVisible():
            c = tbo.mapToScene(QPointF(tbo.width() / 2, tbo.height() / 2))
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(c.x()), int(c.y())))
            pump(app, 0.3)
            check("toolbar '📖 原文' toggles the same setting", bridge.showOriginal is False and "關" in str(tbo.property("labelText")),
                  (bridge.showOriginal, tbo.property("labelText")))
            bridge.toggleShowOriginal()
            pump(app, 0.2)
        # 下拉選單上下層（v3.11 修正）不回歸：用小圖示鎖定後回到一般模式，工具列的每個下拉清單都在主視窗上面
        bridge.toggleSubtitleMode()
        pump(app, 1.0)
        check("still pinned after leaving cinema mode", bridge.alwaysOnTop is True)
        check("window still topmost after leaving cinema mode (v3.12 lost it)", is_top(win))
        bridge.toggleSubtitleMode()
        pump(app, 1.0)
        check("window topmost after entering cinema mode", is_top(win))
        bridge._apply_new_config(copy.deepcopy(bridge._cfg))  # 設定視窗按「確定」
        pump(app, 0.6)
        check("window topmost after settings OK (v3.12 lost it)", is_top(win))
        bridge.toggleSubtitleMode()
        pump(app, 1.0)
        pz.probe(app, win, "pinned via corner icon")
    finally:
        bridge.cleanup()
        win.hide()
        win = None
        pump(app, 0.2)
        engine = None
        bridge.deleteLater()
        app.processEvents()
        bridge = None
        gc.collect()
    print("ALL_CINEMA_PIN_CHIP_CHECKS_PASSED" if pz.ok else "SOME_CINEMA_PIN_CHIP_CHECKS_FAILED")
    return 0 if pz.ok else 1


if __name__ == "__main__":
    sys.exit(main())
