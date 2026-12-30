"""v3.55 測試：拔掉電源時提示一次「改成省電設定」（藍圖 3.55 的有感改善；按了才改，U1）。

先量再決定（效能改版一律先量）：tools/app_cpu_bench.py --lean，4 核 8 緒、不用 NVIDIA、AMI 150 秒、
新舊交錯兩輪：CPU 辨識 2.44／2.43 → 1.81／1.83 顆（−25%），內顯辨識 1.17／1.17 → 0.75／0.75 顆（−36%），
講完到譯文中位數 1.23／1.22 → 1.30／1.25 秒（九成 2.44／2.29 → 1.93／1.87）；代價：講話中沒有橘色預覽。過了「至少少 25%」的門檻。

全部鎖螢幕可跑（電池狀態用假的、插拔電源用真的 WM_POWERBROADCAST 訊息送給真視窗）：
A 判斷：GetSystemPowerStatus 讀得到；桌機（沒有電池）＝不知道；文字有實測數字與代價。
B 真視窗：監聽中拔掉電源 → 通知列提一次；不是監聽中不提；已經是省電設定不提；按了才改（只改模型與預覽，別的設定不動）；
  「不用了」記住、下次不提；插回電源還沒按 → 收起來；開始監聽時已經在用電池也提；英文介面沒有中文。
舊版（3.54）沒有：A 就失敗。執行：.\\.venv\\Scripts\\python.exe tests\\test_355.py
"""
from __future__ import annotations

import copy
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
from app import i18n, perf_check  # noqa: E402

_tmp = tempfile.TemporaryDirectory()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(_tmp.name), Path(_tmp.name) / "config.json"

OK = True
HAS = hasattr(perf_check, "on_battery")
WM_POWERBROADCAST, PBT_APMPOWERSTATUSCHANGE = 0x0218, 0x000A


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
    print("[A] 電池狀態與文字")
    if not HAS:
        check("有 perf_check.on_battery", False)
        return
    v = perf_check.on_battery()
    check("讀得到這台的電源狀態（True／False／None 其中之一）", v in (True, False, None), v)
    t = perf_check.battery_hint_text(["關掉翻譯預覽"])
    check("提示寫出改什麼、實測數字和代價", "關掉翻譯預覽" in t and "25–36%" in t and "橘色預覽" in t, t)
    i18n.set_language("en")
    e = perf_check.battery_hint_text(["關掉翻譯預覽", "語音辨識模型 large-v3-turbo → small"], zh=False)
    i18n.set_language("zh")
    check("英文提示沒有中文（逐項翻）", not i18n.has_cjk(e) and "small" in e, e)
    c = cfg_mod.AppConfig()
    check("設定預設：沒按過不用了", c.battery_hint_off is False)


def _post_power(win):
    hwnd = int(win.winId())
    ctypes.windll.user32.PostMessageW(hwnd, WM_POWERBROADCAST, PBT_APMPOWERSTATUSCHANGE, 0)
    pump(0.3)


def section_b():
    print("[B] 真視窗：拔掉電源、按了才改、不用了、插回去")
    if not HAS:
        check("有電池提示", False)
        return
    from app.ui_overlay import create_overlay_engine

    app = QApplication.instance() or QApplication(sys.argv)
    state = {"bat": False}
    real = perf_check.ON_BATTERY
    perf_check.ON_BATTERY = lambda: state["bat"]
    engine = bridge = win = None
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        cfg.whisper_model = "large-v3-turbo"
        cfg.smart_preview = True
        cfg.translate_interim = False
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        win.show()
        pump(0.5)
        bridge._notice = None
        bridge._notice_queue.clear()
        state["bat"] = True
        _post_power(win)
        check("沒在監聽：拔掉電源不提", bridge.noticeText == "", bridge.noticeText)
        bridge._notice_shown.discard("battery")
        state["bat"] = False
        bridge.set_running_state(True)
        pump(0.2)
        check("插著電開始監聽：不提", bridge.noticeText == "")
        state["bat"] = True
        _post_power(win)
        check("監聽中拔掉電源（真的 WM_POWERBROADCAST）→ 通知列提", "改用電池" in bridge.noticeText, bridge.noticeText)
        check("寫出會改什麼", "small" in bridge.noticeText and "關掉翻譯預覽" in bridge.noticeText, bridge.noticeText)
        check("按鈕：改成省電設定／不用了", bridge.noticeAction == "改成省電設定" and bridge.noticeDismiss == "不用了")
        check("還沒按之前不改（U1）", bridge._cfg.whisper_model == "large-v3-turbo" and bridge._cfg.smart_preview is True)
        before = copy.deepcopy(bridge._cfg)
        _post_power(win)
        check("同一次執行只提一次（再收到電源事件不重複排）", len(bridge._notice_queue) == 0)
        bridge.acceptNotice()
        c = bridge._cfg
        check("按了 → 模型小一號、預覽關掉", c.whisper_model == "small" and c.smart_preview is False and c.translate_interim is False,
              (c.whisper_model, c.smart_preview))
        diff = [k for k in vars(before) if k not in ("whisper_model", "smart_preview", "translate_interim")
                and getattr(before, k) != getattr(c, k)]
        check("其他設定都沒動", not diff, diff[:8])
        check("狀態列說改了什麼、可以改回", "省電設定" in bridge._status_text and "改回" in bridge._status_text, bridge._status_text)
        check("通知列收起來", bridge.noticeText == "")

        # 不用了
        bridge._cfg.whisper_model, bridge._cfg.smart_preview = "large-v3-turbo", True
        bridge._notice_shown.discard("battery")
        check("又拔電源 → 再提", bridge._battery_check() and "改用電池" in bridge.noticeText)
        bridge.dismissNotice()
        check("「不用了」→ 記住", bridge._cfg.battery_hint_off is True)
        check("存進設定檔", cfg_mod.AppConfig.load().battery_hint_off is True)
        bridge._notice_shown.discard("battery")
        check("之後不再提", not bridge._battery_check() and bridge.noticeText == "")
        check("沒改設定", bridge._cfg.whisper_model == "large-v3-turbo" and bridge._cfg.smart_preview is True)

        # 插回電源還沒按 → 收起來
        bridge._cfg.battery_hint_off = False
        bridge._notice_shown.discard("battery")
        bridge._battery_check()
        check("（準備）提示出現", "改用電池" in bridge.noticeText)
        state["bat"] = False
        _post_power(win)
        check("插回電源 → 還沒按的提示收起來", bridge.noticeText == "", bridge.noticeText)

        # 已經是省電設定
        bridge._cfg.whisper_model, bridge._cfg.smart_preview, bridge._cfg.translate_interim = "base", False, False
        bridge._notice_shown.discard("battery")
        state["bat"] = True
        check("已經是省電設定 → 不提", not bridge._battery_check() and bridge.noticeText == "")
        state["bat"] = None
        bridge._cfg.whisper_model = "large-v3-turbo"
        check("桌機（沒有電池）→ 不提", not bridge._battery_check())

        # 開始監聽時已經用電池
        state["bat"] = True
        bridge._cfg.smart_preview = True
        bridge.set_running_state(False)
        bridge._notice_shown.discard("battery")
        bridge.set_running_state(True)
        pump(0.2)
        check("開始監聽時已經在用電池 → 提一次", "改用電池" in bridge.noticeText, bridge.noticeText)
        bridge.dismissNotice()
        bridge._cfg.battery_hint_off = False

        # 英文介面
        bridge.setUiLanguage("en")
        pump(0.2)
        bridge._notice_shown.discard("battery")
        bridge._battery_check()
        check("英文介面：提示與按鈕沒有中文", bridge.noticeText and not i18n.has_cjk(bridge.noticeText + bridge.noticeAction),
              bridge.noticeText + " | " + bridge.noticeAction)
        bridge.acceptNotice()
        check("英文介面：改完的狀態列沒有中文", not i18n.has_cjk(bridge._status_text), bridge._status_text)
        bridge.setUiLanguage("zh")
    finally:
        perf_check.ON_BATTERY = real
        i18n.set_language("zh")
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


def main() -> int:
    section_a()
    section_b()
    print("ALL_V355_PASSED" if OK else "SOME_V355_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
