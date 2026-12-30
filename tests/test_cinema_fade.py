"""電影模式「滑鼠離開淡出、回來恢復」回歸測試。

執行：.\\.venv\\Scripts\\python.exe tests\\test_cinema_fade.py
注意：會實際移動滑鼠游標約 4 秒（結束後移回原位）；設定檔隔離於暫存目錄。
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

import app.config as cfg_mod  # noqa: E402

tmp = tempfile.mkdtemp()
cfg_mod.USER_DATA_DIR = Path(tmp)
cfg_mod.CONFIG_PATH = Path(tmp) / "config.json"

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QCursor, QGuiApplication  # noqa: E402
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)


def verdict(cond, detail=""):
    """PASS / FAIL / SKIP。測試點被其他程式視窗蓋住時（例如 Claude 視窗在最上層），滑鼠事件本來就不屬於字幕框：記為 SKIP 不算失敗"""
    if cond:
        return "PASS"
    if isinstance(detail, tuple) and detail and str(detail[-1]).startswith(("covered by", "moved by")):
        return "SKIP"
    return "FAIL"


def check(name, cond, detail=""):
    v = verdict(cond, detail)
    if v == "SKIP":
        print(f"  SKIP  {name}  -> test point {detail[-1]}")
        return True
    print(f"  {v}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


def moved_by_user(cur, expected):
    if abs(cur.x() - expected.x()) > 2 or abs(cur.y() - expected.y()) > 2:
        return f"moved by the user (cursor at {cur.x()},{cur.y()}, expected {expected.x()},{expected.y()})"
    return ""


def outside_detail(cur, expected):
    """v3.9.0：淡出檢查的測試點本來就在字幕框外，「被別的視窗蓋住」是正常狀態、不能當 SKIP 理由
    （舊版用 owner_at(outside) 永遠得到 covered by → 這項永遠 SKIP、永遠不會 FAIL）；只有使用者動了滑鼠才 SKIP。"""
    return moved_by_user(cur, expected) or f"cursor parked outside at {cur.x()},{cur.y()}"


def logic_self_check():
    """不動滑鼠的判定邏輯自我檢查：淡出失敗時必須能 FAIL，使用者動了滑鼠才 SKIP；框內三項維持 covered/moved → SKIP。"""
    p = QPoint(5000, 5000)
    ok = verdict(False, (1.0, 0.6, 1.0, outside_detail(p, p))) == "FAIL"
    ok &= verdict(False, (1.0, 0.6, 1.0, outside_detail(QPoint(10, 10), p))) == "SKIP"
    ok &= verdict(True, (0.0, 0.0, 0.0, outside_detail(p, p))) == "PASS"
    ok &= verdict(False, (1.0, 0.6, 1.0, "covered by 'Claude'")) == "SKIP"
    ok &= verdict(False, (1.0, 0.6, 1.0, "moved by the user (cursor at 1,1)")) == "SKIP"
    ok &= verdict(False, (1.0, 0.6, 1.0, "ours")) == "FAIL"
    return ok


def main() -> int:
    app = QApplication(sys.argv)
    from app.ui_overlay import create_overlay_engine

    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    cfg.subtitle_overlay_opacity = 0.60
    cfg.always_on_top = True  # 避免其他程式視窗蓋住測試點（實際使用時遮住的部分本來就收不到滑鼠）
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def owner_at(pt):
        import ctypes
        import ctypes.wintypes as W

        u = ctypes.windll.user32
        u.WindowFromPoint.argtypes = [W.POINT]
        u.WindowFromPoint.restype = W.HWND
        u.GetAncestor.restype = W.HWND
        dpr = win.devicePixelRatio()
        h = u.GetAncestor(u.WindowFromPoint(W.POINT(int(pt.x() * dpr), int(pt.y() * dpr))), 2)
        if int(h or 0) == int(win.winId()):
            return "ours"
        buf = ctypes.create_unicode_buffer(128)
        u.GetWindowTextW(h, buf, 128)
        return f"covered by {buf.value!r}"

    def state():
        return float(win.property("cinFade")), float(win.property("effOpacity")), float(tb.property("opacity"))

    def where(expected, pt):
        """使用者在測試期間動了滑鼠（游標不在測試放的位置）→ 結果不可信，記為 SKIP。"""
        return moved_by_user(QCursor.pos(), expected) or owner_at(pt)

    ok = check("fade-out verdict logic can FAIL (only a user mouse move skips it)", logic_self_check())
    orig = QCursor.pos()
    out = ROOT / "tests" / "_artifacts"
    out.mkdir(parents=True, exist_ok=True)
    try:
        bridge.toggleSubtitleMode()
        pump(1.0)
        tb = win.findChild(object, "cinemaToolbarCard")
        g = win.geometry()
        inside = QPoint(g.x() + g.width() // 2, g.y() + g.height() // 2)
        # 選一個沒被其他程式視窗（例如置頂的 Claude 視窗）遮住的測試點
        cands = [QPoint(g.x() + x, g.y() + y) for y in range(12, g.height() - 12, 20) for x in range(20, g.width() - 30, 40)]
        free = [c for c in cands if all(owner_at(c + QPoint(d, 0)) == "ours" for d in (0, 4, 8))]
        if free:
            inside = free[len(free) // 2]
        # v3.9.0：框外測試點必須落在某個螢幕的可用區域（避開工作列；螢幕外 SetCursorPos 會被夾回，被誤判成使用者動了滑鼠）
        outs = [QPoint(g.x() + g.width() // 2, g.bottom() + 120), QPoint(g.x() + g.width() // 2, g.y() - 120),
                QPoint(g.x() - 120, g.y() + g.height() // 2), QPoint(g.right() + 120, g.y() + g.height() // 2)]
        outside = next((p for p in outs if QGuiApplication.screenAt(p) is not None and QGuiApplication.screenAt(p).availableGeometry().contains(p)), outs[0])

        QCursor.setPos(outside)
        pump(0.3)
        for dx in (0, 4, 8):  # 真實滑鼠移入會連續產生多個移動事件；單次 SetCursorPos 不一定立即送出 WM_MOUSEMOVE
            QCursor.setPos(inside + QPoint(dx, 0))
            pump(0.1)
        pump(0.9)
        f, e, t = state()
        ok &= check("hovered: frame/toolbar shown, opacity = configured 60%", f > 0.99 and abs(e - 0.60) < 0.01 and t > 0.99, (f, e, t, where(inside + QPoint(8, 0), inside)))
        win.grabWindow().save(str(out / "cinema_hover_in.png"))

        QCursor.setPos(outside)
        pump(1.2)
        f, e, t = state()
        ok &= check("left: faded out, background ~0% (alpha floor keeps hit-test)", f < 0.01 and e < 0.02 and t < 0.01, (f, e, t, outside_detail(QCursor.pos(), outside)))
        win.grabWindow().save(str(out / "cinema_hover_out.png"))

        for dx in (0, 4, 8):  # 模擬實際滑鼠移入時連續的移動事件
            QCursor.setPos(inside + QPoint(dx, 0))
            pump(0.1)
        pump(0.8)
        f, e, t = state()
        ok &= check("returned: frame, toolbar and opacity restored together", f > 0.99 and abs(e - 0.60) < 0.01 and t > 0.99, (f, e, t, where(inside + QPoint(8, 0), inside)))

        bridge.toggleSubtitleMode()
        pump(0.5)
        f, e, _ = state()
        ok &= check("HUD mode never fades", f > 0.99 and abs(e - cfg.overlay_opacity) < 0.01, (f, e, where(inside + QPoint(8, 0), inside)))
    finally:
        QCursor.setPos(orig)
        bridge.cleanup()
        del engine
        bridge.deleteLater()
        app.processEvents()

    print("ALL_CINEMA_FADE_CHECKS_PASSED" if ok else "CINEMA_FADE_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
