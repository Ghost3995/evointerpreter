"""v3.11 下拉選單被主視窗蓋住的回歸測試（翻譯引擎「智慧自動」選單打開後選項跑到字幕視窗後面）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_popup_zorder.py   （真的 QML 視窗，需解鎖螢幕）
StitchCombo 的下拉清單是獨立原生視窗（Popup.Window，電影字幕條很矮時才放得下）。主視窗設「鎖定最上層」
（HWND_TOPMOST）時，下拉清單視窗也必須在主視窗上面：逐一打開工具列的每個 StitchCombo，
用 Win32 z-order 檢查清單視窗排在主視窗之前（較上層），一般模式與鎖定最上層、切換鎖定後都測。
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

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import app.config as cfg_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="tlt_popupz_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

from app.ui_overlay import create_overlay_engine  # noqa: E402

ok = True
user32 = ctypes.windll.user32
user32.GetWindow.restype = wt.HWND
user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
user32.GetTopWindow.restype = wt.HWND
user32.GetTopWindow.argtypes = [wt.HWND]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
GW_HWNDNEXT, GW_OWNER, GWL_EXSTYLE, WS_EX_TOPMOST = 2, 4, -20, 0x00000008


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:400]}"), flush=True)
    ok &= bool(cond)


def pump(app, sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def z_order_own_visible() -> list:
    """本行程所有可見的頂層視窗，依 z-order 由上到下。"""
    pid = os.getpid()
    out = []
    h = user32.GetTopWindow(None)
    while h:
        p = wt.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(h):
            out.append(int(h))
        h = user32.GetWindow(h, GW_HWNDNEXT)
    return out


def combos(win):
    found = []

    def walk(it):
        for c in it.childItems():
            if c.property("itemsModel") is not None and c.property("currentVal") is not None and c.inherits("QQuickComboBox"):  # v3.39：框框加了 tbKey，類別名變成 StitchCombo_QML_N 的子類
                found.append(c)
            walk(c)

    walk(win.contentItem())
    return found


def probe(app, win, label):
    main = int(win.winId())
    boxes = [b for b in combos(win) if b.isVisible() and b.width() > 0]
    check(f"[{label}] toolbar has visible drop-down boxes", len(boxes) >= 3, len(boxes))
    bad = []
    for b in boxes:
        before = set(z_order_own_visible())
        c = b.mapToScene(QPointF(b.width() / 2, b.height() / 2))
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(c.x()), int(c.y())))
        pump(app, 0.35)
        z = z_order_own_visible()
        new = [h for h in z if h not in before]
        name = b.property("currentVal")
        if not new:
            bad.append((name, "no popup window appeared"))
        else:
            ph = new[0]
            ex_pop = user32.GetWindowLongPtrW(ph, GWL_EXSTYLE)
            if main in z and z.index(ph) > z.index(main):
                bad.append((name, "popup BELOW main window", z.index(ph), z.index(main),
                            "owner", user32.GetWindow(ph, GW_OWNER), "topmost", bool(ex_pop & WS_EX_TOPMOST)))
        QTest.keyClick(win, Qt.Key.Key_Escape)
        pump(app, 0.2)
        if set(z_order_own_visible()) - before:  # Esc 沒關掉就再點一次
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(c.x()), int(c.y())))
            pump(app, 0.2)
    check(f"[{label}] every drop-down list is above the main window", not bad, bad)


def main():
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication.instance() or QApplication(sys.argv)
    for on_top in (False, True):
        cfg = cfg_mod.AppConfig()
        cfg.always_on_top = on_top
        cfg.window_width, cfg.window_height = 1100, 640
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        try:
            bridge.set_ready_state(True)
            pump(app, 1.2)
            label = "always-on-top" if on_top else "normal"
            ex = user32.GetWindowLongPtrW(int(win.winId()), GWL_EXSTYLE)
            # 只記錄不判定：遠端桌面（Chrome Remote Desktop）連線中時 Windows 不讓這個視窗變成最上層（v3.10 也一樣），
            # 下拉清單的判定不受影響（主視窗不是最上層時清單本來就在上面；切換後的情境下面會驗）
            print(f"  INFO  [{label}] main window topmost={bool(ex & WS_EX_TOPMOST)} (setting {on_top})", flush=True)
            probe(app, win, label)
            if on_top:
                # 切換鎖定（工具列📌）再切回來後也要正常
                bridge.toggleAlwaysOnTop() if hasattr(bridge, "toggleAlwaysOnTop") else None
                pump(app, 0.3)
                bridge.toggleAlwaysOnTop() if hasattr(bridge, "toggleAlwaysOnTop") else None
                pump(app, 0.3)
                probe(app, win, "after toggling always-on-top")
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
    print("ALL_POPUP_ZORDER_CHECKS_PASSED" if ok else "SOME_POPUP_ZORDER_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
