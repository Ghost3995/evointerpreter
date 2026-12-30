"""v3.20.1 電影模式滑鼠一移進去，工具列出現、自適應字幕縮到工具列下方，這沒關係；
但滑鼠離開、工具列淡出後，字幕還縮在下面——工具列淡出只是變透明，位置還占著。

執行：.\\.venv\\Scripts\\python.exe tests\\test_cinema_toolbar_space.py   （真的視窗、會移動滑鼠約 10 秒）
螢幕鎖著時（v3.38）：游標照樣真的移過去（App 用 GetCursorPos 看到的是真的位置），Windows 不會產生的移入／移出訊息
改由測試送給那個視窗（WM_MOUSEMOVE／WM_MOUSELEAVE，見 tests/locked_sim.py）。
- 工具列開著：滑鼠在外 → 字幕區從視窗頂端開始（撐滿）；滑鼠移入 → 字幕區讓到工具列下面；再離開 → 又撐滿、字級長回來
- 工具列收起（只剩角落小按鈕）：滑鼠進出字幕區都不變
- 手動字級（自適應關）：視窗照字長高時要連工具列出現的空間一起算，滑鼠進出不會每次都長高
"""
from __future__ import annotations

import gc
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtCore import QPoint, QPointF  # noqa: E402
from PySide6.QtGui import QCursor, QGuiApplication  # noqa: E402
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import app.config as cfg_mod  # noqa: E402
import locked_sim  # noqa: E402

SIM = locked_sim.use_sim()

_TMP = Path(tempfile.mkdtemp(prefix="tlt_cintb_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

from app.pipeline import SubtitleItem  # noqa: E402
from app.ui_overlay import create_overlay_engine  # noqa: E402

ok = True
ZH = "這或許是，而我並不確定是否能說得最清楚。"
EN = "This is maybe, and I don't know exactly that I can say the most"


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"), flush=True)
    ok &= bool(cond)


def pump(app, sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def find_obj(win, name):
    def walk(it):
        for c in it.childItems():
            if c.objectName() == name:
                return c
            r = walk(c)
            if r is not None:
                return r
        return None

    return walk(win.contentItem())


def item(uid, zh, en):
    return SubtitleItem(utterance_id=uid, timestamp="02:30:00", language="en", original=en, translation=zh, is_final=True,
                        speaker_id="spk_1", speaker_name="A", speaker_color="#F472B6")


def snap(win, vp):
    p = vp.mapToItem(win.contentItem(), QPointF(0, 0))
    return {"y": round(p.y()), "h": round(vp.height()), "zh": int(win.property("autoFitZh"))}


def owner_at(win, pt):
    import ctypes
    import ctypes.wintypes as W

    u = ctypes.windll.user32
    u.WindowFromPoint.argtypes = [W.POINT]
    u.WindowFromPoint.restype = W.HWND
    u.GetAncestor.restype = W.HWND
    dpr = win.devicePixelRatio()
    h = u.GetAncestor(u.WindowFromPoint(W.POINT(int(pt.x() * dpr), int(pt.y() * dpr))), 2)
    return int(h or 0) == int(win.winId())


def move_in(app, win):
    g = win.geometry()
    cands = [QPoint(g.x() + x, g.y() + y) for y in range(g.height() - 20, 40, -15) for x in range(40, g.width() - 40, 30)]
    free = [c for c in cands if all(owner_at(win, c + QPoint(d, 0)) for d in (0, 4, 8))]
    inside = free[len(free) // 2] if free else QPoint(g.x() + g.width() // 2, g.y() + g.height() - 30)
    for dx in (0, 4, 8):  # 單次 SetCursorPos 不一定送出 WM_MOUSEMOVE
        QCursor.setPos(inside + QPoint(dx, 0))
        if SIM:  # 鎖著：Windows 不送移入訊息，照它會送的樣子送（視窗內的實體像素座標）
            import ctypes
            import ctypes.wintypes as W

            pt = W.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            hwnd = int(win.winId())
            locked_sim.post_mouse_move(hwnd, *locked_sim.client_point(hwnd, pt.x, pt.y))
        pump(app, 0.1)
    pump(app, 2.2)


def move_out(app, win):
    g = win.geometry()
    outs = [QPoint(g.x() + g.width() // 2, g.bottom() + 120), QPoint(g.x() + g.width() // 2, g.y() - 120)]
    p = next((q for q in outs if QGuiApplication.screenAt(q) is not None and QGuiApplication.screenAt(q).availableGeometry().contains(q)), outs[0])
    QCursor.setPos(p)
    if SIM:  # 鎖著：Windows 不送移出訊息（真的滑鼠離開時 TrackMouseEvent 送的那個）
        locked_sim.post_mouse_leave(int(win.winId()))
    pump(app, 2.5)


def scenario(app, toolbar_visible, auto_fit=True):
    label = ("工具列開著" if toolbar_visible else "工具列收起") + ("" if auto_fit else "、手動字級")
    scr = QGuiApplication.primaryScreen().availableGeometry()
    cfg = cfg_mod.AppConfig()
    cfg.config_version = cfg_mod.CONFIG_VERSION
    cfg.close_action = "exit"
    cfg.subtitle_mode = True
    cfg.subtitle_toolbar_visible = toolbar_visible
    cfg.subtitle_font_auto_fit = auto_fit
    cfg.subtitle_font_px = 26
    cfg.always_on_top = True  # 避免其他程式視窗蓋住測試點
    cfg.subtitle_w, cfg.subtitle_h = 600, 170
    cfg.subtitle_x, cfg.subtitle_y = scr.x() + 200, scr.y() + 220
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    try:
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        move_out(app, win)
        bridge.on_subtitle_update(item(1, ZH, EN))
        bridge.on_subtitle_update(item(2, "但當然是其中最", "But certainly one of the most"))
        pump(app, 2.5)
        vp = find_obj(win, "subViewport")
        out1 = snap(win, vp)
        h1 = win.height()
        move_in(app, win)
        inside = snap(win, vp)
        inside["fade"] = round(float(win.property("cinFade")), 2)
        move_out(app, win)
        out2 = snap(win, vp)
        detail = (out1, inside, out2)
        if not auto_fit:
            # 視窗已依字（含工具列出現時的空間）長好；滑鼠進出不該再長高
            h2 = win.height()
            move_in(app, win)
            move_out(app, win)
            check(f"[{label}] 滑鼠進出視窗不會一直長高", win.height() == h1 == h2, (h1, h2, win.height()))
            check(f"[{label}] 字沒被切掉（工具列出現時也放得下）", inside["h"] > 0, detail)
            return
        if toolbar_visible:
            check(f"[{label}] 滑鼠在外：字幕區從視窗頂端開始（撐滿）", out1["y"] <= 8 and out1["h"] >= win.height() - 16, detail)
            check(f"[{label}] 滑鼠移入：字幕區讓到工具列下面", inside["y"] >= out1["y"] + 20 and inside["h"] < out1["h"], detail)
            check(f"[{label}] 再離開：又撐滿", out2["y"] == out1["y"] and out2["h"] == out1["h"], detail)
            check(f"[{label}] 再離開：字級長回來（不會停在縮小的大小）", out2["zh"] >= out1["zh"] - 1 and out2["zh"] >= inside["zh"], detail)
        else:
            check(f"[{label}] 滑鼠進出字幕區都不變", out1 == {k: v for k, v in inside.items() if k != "fade"} == out2 and out1["y"] <= 8, detail)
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
    orig = QCursor.pos()
    try:
        scenario(app, True)
        scenario(app, False)
        scenario(app, True, auto_fit=False)
    finally:
        QCursor.setPos(orig)
    print("ALL_CINEMA_TOOLBAR_SPACE_PASSED" if ok else "SOME_CINEMA_TOOLBAR_SPACE_FAILED")
    del app
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
