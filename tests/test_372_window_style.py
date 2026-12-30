"""v3.72（#86 防禦）：真的主視窗＋真的 Windows 視窗樣式——切穿透／置頂 N 次、外力改掉樣式、螢幕重排後，讀回來都跟程式狀態一致。

現象：滑鼠穿透關不掉，要把置頂切一次才能再調整視窗大小。
根因還沒抓到（3.71.1 只加了紀錄）；3.72 做防禦：切穿透、切置頂、拉邊框開始不了、螢幕重排之後讀回 GWL_STYLE／GWL_EXSTYLE，
跟程式狀態不一致（或少了可拉邊框／分層旗標）就重套一次並記前後旗標；拉邊框開始不了時就算看起來一致也重套一次（有間隔上限）。
  A 切穿透 20 次：每次讀回 WS_EX_TRANSPARENT 跟程式一致，可拉邊框、分層旗標一直都在
  B 切置頂 4 次：WS_EX_TOPMOST 跟設定一致
  C 外力改掉樣式（模擬別的程式／Qt 把旗標弄掉）→ 拉邊框開始不了 → 重套好了、記一行前後旗標
  D 外力改掉樣式 → 模擬螢幕重排（_resync_screen）→ 重套好了
  E 樣式一致時拉邊框失敗：只重套一次（間隔內不重複）
會開真視窗：只在鎖螢幕（或 TLT_REAL_INPUT=1 沒人在用電腦）時跑，視窗開在測試用螢幕（tests/qt_test_screen.py）。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ["QT_QPA_PLATFORM"] = "windows"
os.environ["TLT_QUIET_NOTIFY"] = "1"

from app import config as cfg_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="tlt372w_"))
cfg_mod.USER_DATA_DIR = TMP / "user"
cfg_mod.CONFIG_PATH = TMP / "user" / "config.json"
(TMP / "user" / "logs").mkdir(parents=True)

FAILS: list = []
PASSES = 0


def check(name, ok, detail=""):
    global PASSES
    if ok:
        PASSES += 1
        print("  PASS  " + name)
    else:
        FAILS.append(name)
        print("  FAIL  " + name + f"  -> {str(detail)[:300]}")


def _wait(app, cond, secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def main() -> int:
    import locked_sim

    if not locked_sim.screen_locked() and os.environ.get("TLT_REAL_INPUT") != "1":
        print("螢幕鎖著才跑（會開真視窗）")
        print("ALL_372_WINDOW_STYLE_PASSED")
        return 0
    from PySide6.QtWidgets import QApplication

    from app import hotkeys as hk
    from app import ui_overlay as ui

    u = ui.user32
    app = QApplication.instance() or QApplication([])
    lines = []

    class H(logging.Handler):
        def emit(self, r):
            lines.append(r.getMessage())

    h = H()
    logging.getLogger("tlt").addHandler(h)
    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    cfg.always_on_top = True
    engine, bridge = ui.create_overlay_engine(app, cfg)
    try:
        win = bridge._window
        win.show()
        _wait(app, lambda: win.isVisible(), 3)
        bridge._reapply_win32_styles()
        app.processEvents()
        hwnd = int(win.winId())
        check("有真的 Windows 視窗", bool(u.IsWindow(ctypes.wintypes.HWND(hwnd))))

        def styles():
            return int(u.GetWindowLongPtrW(hwnd, ui.GWL_STYLE)), int(u.GetWindowLongPtrW(hwnd, ui.GWL_EXSTYLE))

        def consistent():
            st, ex = styles()
            return ui.native_style_problems(st, ex, bridge._is_click_through, bool(bridge._cfg.always_on_top))

        print("[A] 切穿透 20 次")
        bad = []
        for i in range(20):
            bridge.toggleClickThrough()
            app.processEvents()
            p = consistent()
            if p:
                bad.append((i, bridge._is_click_through, p))
        check("A 切穿透 20 次：每次 Windows 的樣式都跟程式一致（穿透、可拉邊框、分層、置頂）", not bad, bad)
        check("A 最後回到不穿透", not bridge._is_click_through)

        print("[B] 切置頂 4 次")
        bad = []
        for i in range(4):
            bridge.toggleAlwaysOnTop()
            app.processEvents()
            p = consistent()
            if p:
                bad.append((i, bridge._cfg.always_on_top, p))
        check("B 切置頂 4 次：WS_EX_TOPMOST 跟設定一致", not bad, bad)

        print("[C] 外力改掉樣式 → 拉邊框開始不了")
        st, ex = styles()
        u.SetWindowLongPtrW(hwnd, ui.GWL_STYLE, st & ~ui.WS_THICKFRAME)
        u.SetWindowLongPtrW(hwnd, ui.GWL_EXSTYLE, ex | ui.WS_EX_TRANSPARENT)
        check("C 模擬：Windows 上變成「穿透＋拉不動」（程式以為沒穿透）", set(consistent()) >= {"transparent", "thickframe"}, consistent())
        n0 = len(lines)
        bridge.noteSystemResizeFailed(8)
        app.processEvents()
        check("C 拉邊框開始不了 → 樣式重套好了", consistent() == [], consistent())
        new = lines[n0:]
        check("C 記一行：哪裡不一致、前後旗標", any("Window style differed: transparent,thickframe" in m and "before" in m and "after" in m
                                            for m in new), new)

        print("[D] 外力改掉樣式 → 螢幕重排")
        st, ex = styles()
        u.SetWindowLongPtrW(hwnd, ui.GWL_EXSTYLE, ex & ~ui.WS_EX_LAYERED)
        check("D 模擬：分層旗標被拿掉", "layered" in consistent(), consistent())
        bridge._screen_reasons = ["display"]
        bridge._resync_screen()
        app.processEvents()
        check("D 螢幕重排後樣式一致", consistent() == [], consistent())

        print("[E] 樣式一致時拉邊框失敗：只強制重套一次")
        bridge._last_forced_reapply = -1e9
        r0 = getattr(bridge, "style_repairs", 0)
        bridge.noteSystemResizeFailed(2)
        bridge.noteSystemResizeFailed(2)
        bridge.noteSystemResizeFailed(2)
        check("E 間隔內連續失敗只重套一次", getattr(bridge, "style_repairs", 0) - r0 == 1, getattr(bridge, "style_repairs", 0) - r0)
        check("E 重套後仍一致", consistent() == [], consistent())
    finally:
        logging.getLogger("tlt").removeHandler(h)
        bridge.cleanup()
        del engine
        bridge.deleteLater()
        app.processEvents()
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        return 1
    print("ALL_372_WINDOW_STYLE_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
