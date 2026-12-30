"""設定視窗的下拉選單 × 說明氣泡：用真的滑鼠操作每一個下拉選單（#69）。

tests/test_337.py H 用送進 Qt 的提示事件測，螢幕鎖著也能跑，但 Windows 自己的滑鼠訊息、視窗啟用、Qt 自己的提示計時都沒走到。
這支讓 Windows 自己產生滑鼠訊息（SetCursorPos 移動真的游標、mouse_event 按左鍵），螢幕要解鎖、設定視窗要在最前面。
每一個看得到的下拉選單：滑鼠停在框上（等氣泡）→ 左鍵拉開 → 慢慢移到清單的選項上 → 停 1.6 秒（氣泡 0.2 秒、Qt 提示 0.7 秒都過了）
→ 再移到另一個選項停 1.0 秒；每一步都看清單還開著沒有、氣泡有沒有出來、有沒有蓋住清單。只有按左鍵才可以收起清單。
不會碰使用者的設定（暫存資料夾）。用法：python tools/settings_combo_real_mouse_probe.py [--only 關鍵字]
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

_tmp = Path(tempfile.mkdtemp(prefix="tlt_comboreal_"))
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = _tmp, _tmp / "config.json"

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QScrollArea, QTabWidget  # noqa: E402

LEFTDOWN, LEFTUP = 0x0002, 0x0004
MAX_S = 240
_u32 = ctypes.windll.user32


def main() -> int:
    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else ""
    import locked_sim

    if locked_sim.screen_locked():
        print("SKIP：螢幕鎖著，Windows 不會產生滑鼠訊息；解鎖後再跑")
        return 2
    app = QApplication.instance() or QApplication(sys.argv)
    from app import ui_overlay as uo

    t_start = time.time()

    def pump(s: float) -> None:
        e = time.time() + s
        while time.time() < e:
            app.processEvents()
            time.sleep(0.01)

    # 2026-12-09 第一次實跑卡了 10 分鐘才被時間上限砍掉（結果只在最後印，什麼都沒留下；使用者看到設定視窗突然消失，以為 EI 當掉）。
    # 現在：每一步立刻印出來；跳出任何對話框（訊息框、下載詢問）0.5 秒後自動按取消並記下來；整支最多跑 MAX_S 秒。
    from PySide6.QtCore import QTimer

    modal_seen: list = []

    def close_modal() -> None:
        m = QApplication.activeModalWidget()
        if m is not None and m is not dlg:
            modal_seen.append(type(m).__name__ + ":" + (m.windowTitle() or "")[:20])
            print(f"    !! 跳出對話框 {modal_seen[-1]}，自動取消", flush=True)
            m.close()
        if time.time() - t_start > MAX_S:
            print("    !! 超過時間上限，結束", flush=True)
            app.exit(3)
            raise SystemExit(3)

    guard = QTimer()
    guard.setInterval(500)
    guard.timeout.connect(close_modal)
    guard.start()

    def glide(dst: QPoint, steps: int = 8, dt: float = 0.03) -> None:
        cur = ctypes.wintypes.POINT()
        _u32.GetCursorPos(ctypes.byref(cur))
        for i in range(1, steps + 1):
            _u32.SetCursorPos(int(cur.x + (dst.x() - cur.x) * i / steps), int(cur.y + (dst.y() - cur.y) * i / steps))
            pump(dt)

    def click() -> None:
        _u32.mouse_event(LEFTDOWN, 0, 0, 0, 0)
        pump(0.05)
        _u32.mouse_event(LEFTUP, 0, 0, 0, 0)

    import ctypes.wintypes  # noqa: F401

    dlg = uo.SettingsDialog(cfg_mod.AppConfig())
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    pump(0.8)
    filt = dlg.findChildren(uo._SettingsTipFilter)[0]
    rows: list[tuple] = []
    seen: set = set()
    shots = ROOT / "tests" / "_artifacts"

    def run_visible() -> None:
        for c in dlg.findChildren(QComboBox):
            if not c.isVisible() or not c.isEnabled() or c.count() < 2 or id(c) in seen:
                continue
            name = (c.objectName() or c.currentText())[:24]
            if only and only not in name:
                continue
            seen.add(id(c))
            print(f"  ... {name}", flush=True)
            for sa in dlg.findChildren(QScrollArea):
                if sa.isAncestorOf(c):
                    sa.ensureWidgetVisible(c, 40, 60)
            pump(0.2)
            filt.hide_popup()
            glide(c.mapToGlobal(QPoint(c.width() // 2, c.height() // 2)))
            pump(0.6)
            bubble_on_box = filt._popup.isVisible()
            click()
            pump(0.4)
            view = c.view()
            opened = view.isVisible()
            if not opened:
                rows.append((name, "沒拉開", bubble_on_box))
                print(f"  FAIL  {rows[-1]}", flush=True)
                continue
            steps = []
            for row in (min(1, c.count() - 1), min(3, c.count() - 1)):
                r = view.visualRect(view.model().index(row, 0))
                glide(view.viewport().mapToGlobal(r.center()), steps=10, dt=0.04)
                t0 = time.time()
                closed_at = None
                while time.time() - t0 < (1.6 if not steps else 1.0):
                    pump(0.05)
                    if not view.isVisible() and closed_at is None:
                        closed_at = round(time.time() - t0, 2)
                covers = filt._popup.isVisible() and filt._popup.frameGeometry().intersects(view.window().frameGeometry())
                steps.append((view.isVisible(), filt._popup.isVisible(), covers, closed_at))
                if not view.isVisible():
                    break
            ok = all(s[0] for s in steps)
            if not ok:
                try:
                    shots.mkdir(parents=True, exist_ok=True)
                    app.primaryScreen().grabWindow(0).save(str(shots / f"combo_real_fail_{len(rows)}.png"))
                except Exception:
                    pass
            rows.append((name, "OK" if ok else "清單被收起來", bubble_on_box, steps))
            print(("  PASS  " if ok else "  FAIL  ") + str(rows[-1]), flush=True)
            if view.isVisible():
                c.hidePopup()
            filt.hide_popup()
            pump(0.3)

    run_visible()
    for tw in dlg.findChildren(QTabWidget):
        for i in range(tw.count()):
            tw.setCurrentIndex(i)
            pump(0.3)
            run_visible()
    bad = [r for r in rows if r[1] != "OK"]
    if modal_seen:
        print("跳出過的對話框：", modal_seen)
    no_bubble = [r[0] for r in rows if r[1] == "OK" and not any(s[1] for s in r[3])]
    print(f"下拉選單 {len(rows)} 個；清單被收起來 {len(bad)} 個；清單開著但氣泡沒出來 {len(no_bubble)} 個 {no_bubble[:6]}")
    dlg.hide()
    print("COMBO_REAL_PASSED" if not bad and rows else "COMBO_REAL_FAILED")
    return 0 if not bad and rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
