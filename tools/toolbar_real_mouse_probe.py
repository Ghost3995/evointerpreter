"""v3.39 工具列排列：用真的滑鼠（系統游標＋系統按鍵事件）實際操作一次，螢幕要解鎖。

tests/test_339.py 用 QTest 送事件；這支讓 Windows 自己產生滑鼠訊息：QCursor.setPos 移動真的游標，
mouse_event 按下／放開左鍵。兩種模式各跑：按 🔒 解鎖 → 把 drag 框框拖到 before 框框左半邊 →
滑到 close 框框右上角按 × → 按 🔒 鎖上；檢查存下的順序和勾選，並把視窗畫面存到 tests/_artifacts/toolbar_real_*.png。
不會碰使用者的設定（暫存資料夾）。用法：python tools/toolbar_real_mouse_probe.py
"""
from __future__ import annotations

import ctypes
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import app.config as cfg_mod  # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="tlt_tbreal_"))
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = _tmp, _tmp / "config.json"

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QCursor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import test_339 as T  # noqa: E402
from app import hotkeys as hk  # noqa: E402

LEFTDOWN, LEFTUP = 0x0002, 0x0004
_u32 = ctypes.windll.user32
results: list[tuple[bool, str]] = []


def check(name, ok, detail=""):
    results.append((bool(ok), name))
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"  -> {detail}"))
    return ok


def screen_locked() -> bool:
    try:
        from locked_sim import screen_locked as sl
        return bool(sl())
    except Exception:
        return False


class RealWin(T.Win):
    def gpos(self, p: QPoint) -> QPoint:
        return self.win.mapToGlobal(p)

    def move(self, p):
        QCursor.setPos(self.gpos(p))
        T.pump(self.app, 0.12)

    def click(self, p):
        self.move(p)
        _u32.mouse_event(LEFTDOWN, 0, 0, 0, 0)
        T.pump(self.app, 0.05)
        _u32.mouse_event(LEFTUP, 0, 0, 0, 0)
        T.pump(self.app, 0.25)

    def drag(self, a, b):
        self.move(a)
        _u32.mouse_event(LEFTDOWN, 0, 0, 0, 0)
        T.pump(self.app, 0.08)
        for i in range(1, 13):
            QCursor.setPos(self.gpos(QPoint(a.x() + (b.x() - a.x()) * i // 12, a.y() + (b.y() - a.y()) * i // 12)))
            T.pump(self.app, 0.04)
        T.pump(self.app, 0.15)
        _u32.mouse_event(LEFTUP, 0, 0, 0, 0)
        T.pump(self.app, 0.3)


def run_mode(app, cinema: bool, drag_key: str, before_key: str, close_key: str, close_fields: list[str]):
    mode = "電影模式" if cinema else "一般模式"
    print(f"[{mode}]")
    cfg = cfg_mod.AppConfig()
    cfg.wizard_done = True
    cfg.subtitle_mode = cinema
    cfg.close_action = "exit"
    cfg.always_on_top = True  # 測試視窗要在別的視窗（瀏覽器等）上面，真的滑鼠才點得到
    cfg.window_w, cfg.window_h = 1500, 700
    cfg.subtitle_w, cfg.subtitle_h = 1500, 420
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    w = RealWin(app, cfg)
    try:
        w.win.setPosition(w.win.x(), w.win.y()); w.win.raise_()
        w.win.requestActivate()
        T.pump(app, 0.6)
        w.layout(cinema)
        bx = w.boxes(cinema)
        if cinema:  # 電影模式的工具列要滑鼠在視窗裡才出現
            w.move(w.pt(bx[drag_key]))
            T.pump(app, 0.6)
        w.click(w.pt(bx["lock"]))
        w.layout(cinema)
        check(f"{mode}：真的滑鼠按 🔒 → 解鎖", w.ev("toolbarUnlocked") is True, w.ev("toolbarUnlocked"))
        xb = w.find("cinemaTbClose" if cinema else "normalTbClose")
        w.move(w.pt(bx[close_key], 0.5, 0.6))
        check(f"{mode}：真的滑鼠滑到框框上 → × 出現", xb.isVisible())
        w.win.grabWindow().save(str(ROOT / "tests" / "_artifacts" / f"toolbar_real_{'cinema' if cinema else 'normal'}_hover.png"))
        w.drag(w.pt(bx[drag_key]), w.pt(bx[before_key], 0.15, 0.5))
        w.layout(cinema)
        order = w.shown_order(cinema)
        saved = list(getattr(w.bridge._cfg, "sub_tb_order" if cinema else "tb_order"))
        ok = drag_key in order and before_key in order and order.index(drag_key) == order.index(before_key) - 1
        check(f"{mode}：真的滑鼠拖曳 → 「{drag_key}」放到「{before_key}」前面、順序存起來", ok and saved and saved.index(drag_key) == saved.index(before_key) - 1,
              (order[:8], saved[:8]))
        w.layout(cinema)
        bx = w.boxes(cinema)
        w.move(w.pt(bx[close_key], 0.5, 0.6))
        w.click(w.pt(xb, 0.5, 0.5))
        w.layout(cinema)
        check(f"{mode}：真的滑鼠按 × → 框框拿掉、設定取消勾選",
              not bx[close_key].isVisible() and all(getattr(w.bridge._cfg, f) is False for f in close_fields),
              [(f, getattr(w.bridge._cfg, f)) for f in close_fields])
        w.win.grabWindow().save(str(ROOT / "tests" / "_artifacts" / f"toolbar_real_{'cinema' if cinema else 'normal'}_after.png"))
        w.click(w.pt(w.boxes(cinema)["lock"]))
        check(f"{mode}：再按 🔒 → 鎖上", w.ev("toolbarUnlocked") is False)
    finally:
        w.close()


def main() -> int:
    if screen_locked():
        print("SCREEN_LOCKED: unlock and rerun")
        return 2
    app = QApplication.instance() or QApplication(sys.argv)
    old = QCursor.pos()
    try:
        run_mode(app, False, "history", "audio_source", "speakers", ["tb_show_speakers"])
        run_mode(app, True, "dictionary", "lines", "langs", ["sub_tb_show_langs", "sub_tb_show_swap"])
    finally:
        QCursor.setPos(old)
    bad = [n for ok, n in results if not ok]
    print("ALL_TOOLBAR_REAL_MOUSE_PASSED" if not bad else f"TOOLBAR_REAL_MOUSE_FAILED ({len(bad)})")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
