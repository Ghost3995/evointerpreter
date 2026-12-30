"""v3.53 回歸測試：快捷鍵被別的程式占用（#74；藍圖 3.53 的快捷鍵衝突部分，真 Teams 會議驗收要使用者開會才能做）。

這台的紀錄：Ctrl+Alt+T（切換滑鼠穿透）和 Ctrl+Alt+G（快速加入專有名詞）每次啟動都註冊失敗，116 次，每次都跳系統匣通知。
Windows 不會說是哪個程式占用的，所以：
A 建議一組同一個鍵、沒被占用的組合（先多加 Shift，再換修飾鍵），不撞到本程式其他動作，不建議無效的組合
B 真視窗：啟動時被占用 → 通知列說一次（不跳系統匣），「換成沒被占用的組合」按了才改（U12）並重新註冊；
  「不用了」記住這幾組，下次啟動不再提
C 設定的快捷鍵分頁：被占用的那組直接寫出可以改成哪一組

用本測試自己先註冊一組組合鍵來模擬「別的程式占用」，鎖螢幕可跑。執行：.\\.venv\\Scripts\\python.exe tests\\test_353.py
"""
from __future__ import annotations

import ctypes
import gc
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import hotkeys as hk  # noqa: E402

_tmp = tempfile.TemporaryDirectory()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(_tmp.name), Path(_tmp.name) / "config.json"

OK = True
TAKEN = "Ctrl+Alt+Shift+F11"  # 測試自己先佔住，當作「別的程式」
_HOLD_ID = 0x5E11


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:400]) if not cond else ''}", flush=True)


def pump(sec):
    app = QApplication.instance()
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def section_a():
    print("[A] 建議沒被占用的組合")
    sf = getattr(hk, "suggest_free", None)
    if sf is None:
        check("有 hotkeys.suggest_free", False)
        return
    free = lambda s: True  # noqa: E731
    check("先多加 Shift、同一個鍵", sf("Ctrl+Alt+T", available=free) == "Ctrl+Alt+Shift+T", sf("Ctrl+Alt+T", available=free))
    busy = {"Ctrl+Alt+Shift+G"}
    check("加 Shift 也被占用 → 換修飾鍵（Ctrl+Shift）", sf("Ctrl+Alt+G", available=lambda s: s not in busy) == "Ctrl+Shift+G")
    check("不撞到本程式其他動作", sf("Ctrl+Alt+T", taken=["Ctrl+Alt+Shift+T"], available=free) == "Ctrl+Shift+T",
          sf("Ctrl+Alt+T", taken=["Ctrl+Alt+Shift+T"], available=free))
    check("全部被占用 → 空字串（不亂改）", sf("Ctrl+Alt+T", available=lambda s: False) == "")
    check("建議的一定是有效組合", all(not hk.validate(sf(s, available=free)) for s in ("Ctrl+Alt+T", "Ctrl+Alt+G", "Alt+F8", "Win+Alt+K")))
    check("無法解析 → 空字串", sf("", available=free) == "" and sf("Ctrl+", available=free) == "")


def section_b():
    print("[B] 真視窗：啟動通知一次、按了才換、不用了就記住")
    from app.ui_overlay import create_overlay_engine

    app = QApplication.instance() or QApplication(sys.argv)
    mods, vk = hk.parse(TAKEN)
    held = bool(ctypes.windll.user32.RegisterHotKey(None, _HOLD_ID, mods | hk.MOD_NOREPEAT, vk))
    check("（準備）先佔住一組組合鍵當作別的程式", held)
    engine = bridge = win = None
    trays = []
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        cfg.hotkeys["clickthrough"] = TAKEN
        engine, bridge = create_overlay_engine(app, cfg)
        bridge.notify_tray = lambda *a, **k: trays.append(a)
        win = engine.rootObjects()[0]
        win.show()
        check("註冊失敗有記下來", TAKEN in bridge._hotkey_failures, bridge._hotkey_failures)
        if not hasattr(bridge, "_hotkey_conflict_notice"):
            check("bridge._hotkey_conflict_notice", False)
            return
        pump(3.0)  # 啟動後 2.5 秒才提
        check("啟動時被占用 → 通知列說哪一組、哪個功能", TAKEN in bridge.noticeText and "滑鼠穿透" in bridge.noticeText, bridge.noticeText)
        check("不再跳系統匣通知（以前每次啟動都跳）", trays == [], trays)
        check("通知列的按鈕：換成沒被占用的組合／不用了", bridge.noticeAction == "換成沒被占用的組合" and bridge.noticeDismiss == "不用了",
              (bridge.noticeAction, bridge.noticeDismiss))
        check("還沒按之前不會自己改（U12）", hk.merged(bridge._cfg.hotkeys)["clickthrough"] == TAKEN)
        bridge.acceptNotice()
        now = hk.merged(bridge._cfg.hotkeys)["clickthrough"]
        check("按了 → 換成同一個鍵、沒被占用的組合", now != TAKEN and now.endswith("F11") and not hk.validate(now), now)
        check("換完重新註冊成功", TAKEN not in bridge._hotkey_failures and now not in bridge._hotkey_failures, bridge._hotkey_failures)
        check("狀態列說改成哪一組", now in bridge._status_text, bridge._status_text)
        check("通知列收起來", bridge.noticeText == "")

        # 「不用了」：記住、下次不提
        bridge._cfg.hotkeys = dict(bridge._cfg.hotkeys, clickthrough=TAKEN)
        bridge._register_hotkeys()
        bridge._notice_shown.discard("hotkey")
        check("再次被占用 → 又會提", bridge._hotkey_conflict_notice(bridge._hotkey_failures) and TAKEN in bridge.noticeText)
        bridge.dismissNotice()
        check("按「不用了」→ 記住這組", TAKEN in (bridge._cfg.hotkey_conflicts_dismissed or []), bridge._cfg.hotkey_conflicts_dismissed)
        saved = cfg_mod.AppConfig.load() if hasattr(cfg_mod.AppConfig, "load") else None
        check("記住的有存進設定檔", saved is None or TAKEN in (getattr(saved, "hotkey_conflicts_dismissed", None) or []))
        bridge._notice_shown.discard("hotkey")
        check("下次啟動不再提這組", not bridge._hotkey_conflict_notice(bridge._hotkey_failures) and bridge.noticeText == "")
        check("沒改使用者的設定", hk.merged(bridge._cfg.hotkeys)["clickthrough"] == TAKEN)
    finally:
        ctypes.windll.user32.UnregisterHotKey(None, _HOLD_ID)
        if bridge is not None:
            bridge.cleanup()
        if win is not None:
            win.hide()
        win = None
        pump(0.2)
        engine = None  # noqa: F841
        if bridge is not None:
            bridge.deleteLater()
            app.processEvents()
        bridge = None
        gc.collect()


def section_c():
    print("[C] 設定的快捷鍵分頁寫出可以改成哪一組")
    from app.ui_overlay import SettingsDialog

    QApplication.instance() or QApplication(sys.argv)
    mods, vk = hk.parse(TAKEN)
    ctypes.windll.user32.RegisterHotKey(None, _HOLD_ID, mods | hk.MOD_NOREPEAT, vk)
    try:
        cfg = cfg_mod.AppConfig()
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        cfg.hotkeys["clickthrough"] = TAKEN
        sd = SettingsDialog(cfg)
        sd._refresh_hotkey_status()
        txt = sd.lbl_hk_status.text()
        check("被占用的那組：寫出可以改成的組合", TAKEN in txt and "可以改成" in txt and "F11" in txt.split("可以改成")[-1], txt)
        sd.deleteLater()
    finally:
        ctypes.windll.user32.UnregisterHotKey(None, _HOLD_ID)


def main() -> int:
    section_a()
    section_b()
    section_c()
    print("ALL_V353_PASSED" if OK else "SOME_V353_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
