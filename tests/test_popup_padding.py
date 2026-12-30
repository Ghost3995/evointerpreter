"""v3.24 下拉選單／選單上下留白一致（來源、目標語言選單上下留白相同，
但「系統音訊」「智慧自動」「線上自動」最後一個選項離底部框線太窄；要求全面檢查所有視窗與選單）。

執行：.\.venv\Scripts\python.exe tests\test_popup_padding.py   （真的視窗，需解鎖螢幕）
- 主視窗（一般／電影模式）每個 StitchCombo：打開清單，量清單視窗實際高度、內容高度、第一項上方與最後一項下方的留白。
- 設定視窗（QDialog）每個 QComboBox 的下拉清單、所有右鍵／工具列 QMenu：第一項上方與最後一項下方留白相同。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import gc
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtCore import QObject, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtQuick import QQuickItem, QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import app.config as cfg_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="tlt_popuppad_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

from app.ui_overlay import create_overlay_engine  # noqa: E402

ok = True
user32 = ctypes.windll.user32
TOL = 1.5  # 像素
INK_TOL = 2.5  # 字形本身上下不完全對稱（中文字、圖示），容許 2.5 邏輯像素


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:600]}"), flush=True)
    ok &= bool(cond)


def pump(app, sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def combos(win):
    found = []

    def walk(it):
        for c in it.childItems():
            if c.property("itemsModel") is not None and c.property("currentVal") is not None:
                found.append(c)
            walk(c)

    walk(win.contentItem())
    return found


def ink_gaps(img, dpr):
    """畫面上第一行字上方、最後一行字下方到框線的距離（邏輯像素）：只看中間 15%～85% 寬，避開框線與圓角。"""
    w, h = img.width(), img.height()
    edge = int(3 * dpr) + 1
    bg = img.pixelColor(w // 2, edge)

    def ink(y):
        for x in range(int(w * 0.15), int(w * 0.85)):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 120:
                return True
        return False

    rows = [y for y in range(edge, h - edge) if ink(y)]
    if not rows:
        return None
    return round(rows[0] / dpr, 1), round((h - 1 - rows[-1]) / dpr, 1)


def qml_popup_metrics(app, win, b):
    c = b.mapToScene(QPointF(b.width() / 2, b.height() / 2))
    QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(c.x()), int(c.y())))
    pump(app, 0.4)
    pop = b.findChild(QObject, "scPopup")
    lv = b.findChild(QQuickItem, "scList") or pop.findChild(QQuickItem, "scList")
    m = {
        "name": b.property("currentVal"), "count": b.property("count"),
        "popup_h": pop.property("height"), "top_pad": pop.property("topPadding"), "bottom_pad": pop.property("bottomPadding"),
        "lv_y": lv.property("y"), "lv_h": lv.property("height"), "content_h": lv.property("contentHeight"),
        "visible": pop.property("visible"),
    }
    w = lv.window()
    if w is not None:
        m["win_h"] = w.height()
        m["lv_in_win"] = lv.mapToScene(QPointF(0, 0)).y()
        m["dpr"] = w.devicePixelRatio()
        img = w.grabWindow()
        m["ink"] = ink_gaps(img, m["dpr"])
        img.save(str(_TMP / f"pop_{m['name']}.png"))
        m["png"] = str(_TMP / f"pop_{m['name']}.png")
    # 最後一項的底部（在清單裡的座標）
    items = [it for it in lv.property("contentItem").childItems() if it.property("visible") and it.height() > 0]
    if items:
        first = min(items, key=lambda it: it.y())
        last = max(items, key=lambda it: it.y())
        m["first_top"] = m["lv_y"] + first.y() - lv.property("contentY")
        m["last_bottom"] = m["lv_y"] + last.y() + last.height() - lv.property("contentY")
    QTest.keyClick(win, Qt.Key.Key_Escape)
    pump(app, 0.2)
    if pop.property("visible"):
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(c.x()), int(c.y())))
        pump(app, 0.2)
    return m


def probe_qml(app, win, label):
    boxes = [b for b in combos(win) if b.isVisible() and b.width() > 0]
    if label == "一般模式":
        check(f"[{label}] 找到下拉選單", len(boxes) >= 3, len(boxes))
    bad = []
    for b in boxes:
        m = qml_popup_metrics(app, win, b)
        print("    ", {k: (round(v, 1) if isinstance(v, float) else v) for k, v in m.items()})
        if not m["visible"] and "first_top" not in m:
            bad.append((m["name"], "清單沒打開"))
            continue
        top = m.get("first_top", 0)
        bottom = m["popup_h"] - m.get("last_bottom", m["popup_h"])
        scrolls = m["content_h"] > m["lv_h"] + TOL
        if not scrolls and abs(top - bottom) > TOL:
            bad.append((m["name"], f"上 {top:.1f} 下 {bottom:.1f}"))
        if m.get("ink") and abs(m["ink"][0] - m["ink"][1]) > INK_TOL:
            bad.append((m["name"], f"畫面上第一行字上方 {m['ink'][0]} 、最後一行字下方 {m['ink'][1]}（邏輯像素）"))
        row_h = m["content_h"] / max(1, m["count"])
        if scrolls and m["lv_h"] + row_h <= 294 + TOL:
            bad.append((m["name"], f"沒到上限卻要捲動（清單 {m['lv_h']:.1f} < 內容 {m['content_h']:.1f}）"))
    check(f"[{label}] 每個下拉清單上下留白相同、沒被截掉", not bad, bad)


def combo_gaps(app, cmb):
    """QComboBox 下拉清單：第一項上方、最後一項下方到清單框的距離（邏輯像素）。"""
    if cmb.count() == 0:
        return None
    cmb.showPopup()
    pump(app, 0.15)
    view = cmb.view()
    box = view.window()
    top_left = view.viewport().mapTo(box, QPoint(0, 0))
    first = view.visualRect(cmb.model().index(0, cmb.modelColumn()))
    last = view.visualRect(cmb.model().index(cmb.count() - 1, cmb.modelColumn()))
    scrolls = view.verticalScrollBar().maximum() > 0
    res = (top_left.y() + first.top(), box.height() - (top_left.y() + last.bottom() + 1), scrolls, box.height())
    box.grab().save(str(_TMP / f"combo_{cmb.objectName() or id(cmb)}.png"))
    cmb.hidePopup()
    pump(app, 0.05)
    return res


def menu_gaps(app, menu):
    acts = [a for a in menu.actions() if a.isVisible() and not a.isSeparator()]
    if not acts:
        return None
    menu.popup(QPoint(300, 200))
    pump(app, 0.15)
    g1, g2 = menu.actionGeometry(acts[0]), menu.actionGeometry(acts[-1])
    res = (g1.top(), menu.height() - (g2.bottom() + 1), menu.height())
    menu.grab().save(str(_TMP / f"menu_{id(menu)}.png"))
    menu.hide()
    pump(app, 0.05)
    return res


def probe_widgets(app, bridge, cfg):
    from PySide6.QtWidgets import QComboBox
    from app import ui_overlay as uo
    from app.first_run_wizard import FirstRunWizard
    from app.report_dialog import ReportDialog
    from app.transcript_center import TranscriptCenter

    css = uo.build_dialog_stylesheet(cfg.theme_skin, 13)
    dialogs = []
    for name, make in (("設定", lambda: uo.SettingsDialog(cfg)),
                       ("首次設定精靈", lambda: FirstRunWizard(cfg, stylesheet=css)),
                       ("回報問題", lambda: ReportDialog(cfg, stylesheet=css)),
                       ("逐字稿中心", lambda: TranscriptCenter(_TMP, stylesheet=css)),
                       ("指定說話者", lambda: uo.SpeakerRenameDialog("語者 1", ["Alice Chen", "Bob Lin"]))):
        try:
            dialogs.append((name, make()))
        except Exception as exc:  # noqa: BLE001
            check(f"建立 {name} 視窗", False, repr(exc))
    bad, n = [], 0
    for name, dlg in dialogs:
        dlg.move(40, 40)
        dlg.show()
        pump(app, 0.3)
        for cmb in dlg.findChildren(QComboBox):
            if not cmb.isVisibleTo(dlg):
                continue
            g = combo_gaps(app, cmb)
            if g is None:
                # v3.28（#54）：以前空的清單直接跳過——選好翻譯模型再回來拉不出清單就是這樣漏掉的。看得到、可以按的下拉選單不能是空的。
                if cmb.isEnabled():
                    bad.append((name, cmb.objectName() or cmb.currentText()[:12] or "?", "清單是空的，按箭頭拉不出東西"))
                continue
            n += 1
            print(f"    {name} {cmb.objectName() or cmb.currentText()[:12]}: 上 {g[0]} 下 {g[1]} 捲動 {g[2]}")
            top, bottom, scrolls, h = g
            if not scrolls and abs(top - bottom) > TOL:
                bad.append((name, cmb.objectName() or cmb.currentText()[:12], f"上 {top} 下 {bottom}"))
        dlg.close()
        dlg.deleteLater()
        pump(app, 0.1)
    print(f"  INFO  量了 {n} 個視窗內的下拉清單")
    check("各視窗的下拉清單（設定、精靈、回報、逐字稿中心、指定說話者）上下留白相同", not bad and n >= 15, (n, bad))
    menus = [("字幕卡右鍵", bridge.build_card_menu(1, "Hello there", "你好", False)),
             ("系統匣", bridge._tray.contextMenu()),
             ("語者合併", uo.build_speaker_merge_menu([{"speaker_id": "a", "display_name": "Alice", "color": "#f00", "sample_count": 3},
                                                     {"speaker_id": "b", "display_name": "Bob", "color": "#0f0", "sample_count": 2}], "x", lambda _d: None))]
    bad = []
    for name, menu in menus:
        g = menu_gaps(app, menu) if menu is not None else None
        print(f"  INFO  {name} 選單 上/下/高 = {g}")
        if g is None or abs(g[0] - g[1]) > TOL:
            bad.append((name, g))
    check("右鍵、系統匣、語者合併選單上下留白相同", not bad, bad)


def main():
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication.instance() or QApplication(sys.argv)
    cfg = cfg_mod.AppConfig()
    cfg.window_width, cfg.window_height = 1200, 640
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    try:
        bridge.set_ready_state(True)
        pump(app, 1.2)
        probe_qml(app, win, "一般模式")
        bridge.toggleSubtitleMode()
        pump(app, 1.0)
        probe_qml(app, win, "電影模式")
        bridge.toggleSubtitleMode()
        pump(app, 0.6)
        probe_widgets(app, bridge, cfg)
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
    print("  INFO  截圖在", _TMP)
    print("ALL_POPUP_PADDING_PASSED" if ok else "POPUP_PADDING_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
