"""v3.71.1：螢幕拔插／喚醒後主視窗整個放大（#83）、標題列語言被短句改成 JA（#84）、一句翻譯失敗的警告一直掛著（#85）、
滑鼠穿透／拉邊框卡住時沒有紀錄（#86，先加診斷）。

只跑模擬測試（不動顯示設定：不跑 DisplaySwitch／Win+P）。
  A 純邏輯（app/screen_sync.py）：Qt 與 Windows 說法不一樣才算要對齊；記住的螢幕還在就放回那台；放進螢幕範圍
  B 真的 Windows：native_screen 讀得到真的螢幕裝置名與縮放比例（跟 EnumDisplayMonitors 一樣）
  C 真的 bridge＋真的 QML 視窗（offscreen）＋假的「Windows 說」：
    重現筆電＋外接螢幕的情況（Qt 1.0、Windows 說 1.75／別台）→ 一批螢幕事件（screenRemoved＋screenAdded＋WM_DISPLAYCHANGE＋WM_DPICHANGED）
    只處理一次、走切模式同一條路（重新套用位置大小＋視窗樣式）、記一行只有裝置名與縮放比例；
    視窗藏著時不動、出現時才對齊；最大化的保持最大化；存位置時一起存螢幕名
  D 標題列語言：來源自動偵測時短句（4 個假名、"Wow."）不改標籤；夠長才改；指定來源照舊每句都跟
  E 一句翻譯失敗的警告：下一句翻好了就拿掉、放回原本的狀態；翻譯失敗的句子、還沒定稿的句子不拿掉
  F 穿透／拉邊框的診斷紀錄：切穿透記一行（Windows 真的樣式旗標）、拉邊框開始不了記一行；QML 八個邊角都走記錄的那條路
全部可在鎖螢幕跑（offscreen、假的 Windows 回答、送假的視窗訊息）。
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
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

from app import config as cfg_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="tlt3711_"))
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


class _Grab(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines: list = []

    def emit(self, record):
        self.lines.append((record.levelno, record.getMessage()))


def section_logic():
    print("[A] 純邏輯（screen_sync）")
    from app import screen_sync as ss

    check("Qt 1.0、Windows 說 1.75（筆電＋外接螢幕）→ 要對齊", ss.needs_resync("\\\\.\\DISPLAY2", 1.0, "\\\\.\\DISPLAY2", 1.75))
    check("Qt 以為在 DISPLAY1、Windows 說在 DISPLAY2 → 要對齊", ss.needs_resync("\\\\.\\DISPLAY1", 1.0, "\\\\.\\DISPLAY2", 1.0))
    check("一樣 → 不動", not ss.needs_resync("\\\\.\\DISPLAY2", 1.0, "\\\\.\\DISPLAY2", 1.0))
    check("Windows 那邊拿不到 → 不判定、不亂動", not ss.needs_resync("\\\\.\\DISPLAY2", 1.75, "", 0.0))
    check("小數誤差不算", not ss.needs_resync("A", 1.75, "A", 1.7500001))
    scr = [("\\\\.\\DISPLAY1", (0, 0, 1463, 866)), ("\\\\.\\DISPLAY2", (-610, -1080, 3840, 1080))]
    hit = ss.pick_screen_rect(scr, 1283, -613, 532, 605)
    check("沒記螢幕：中心點在哪台就哪台（使用者的位置在 DISPLAY2）", hit and hit[0] == "\\\\.\\DISPLAY2", hit)
    hit = ss.pick_screen_rect(scr, 5000, 5000, 532, 605, prefer="\\\\.\\DISPLAY2")
    check("記住的那台還在、座標跑到哪都不在（螢幕重新排列）→ 放回記住的那台", hit and hit[0] == "\\\\.\\DISPLAY2", hit)
    hit = ss.pick_screen_rect(scr, 100, 100, 532, 605, prefer="\\\\.\\DISPLAY2")
    check("記住的那台還在、座標落在別台 → 仍放回記住的那台", hit and hit[0] == "\\\\.\\DISPLAY2", hit)
    hit = ss.pick_screen_rect(scr, 1283, -613, 532, 605, prefer="\\\\.\\DISPLAY9")
    check("記住的那台拔掉了 → 照中心點找", hit and hit[0] == "\\\\.\\DISPLAY2", hit)
    check("哪都不在、也沒記 → None（呼叫端放主螢幕）", ss.pick_screen_rect(scr, 9000, 9000, 100, 100) is None)
    r = ss.clamp_into((0, 0, 1463, 866), 5000, 5000, 532, 605)
    check("放進螢幕範圍", 0 <= r[0] and r[0] + r[2] <= 1463 and 0 <= r[1] and r[1] + r[3] <= 866, r)
    r = ss.clamp_into((0, 0, 1463, 866), 0, 0, 3000, 2000)
    check("比螢幕大就縮到螢幕大小", r[2] == 1463 and r[3] == 866, r)
    check("合併等待是單次的短時間（不輪詢）", 100 <= ss.SETTLE_MS <= 2000, ss.SETTLE_MS)


def section_native():
    print("[B] 真的 Windows：視窗在哪台螢幕、縮放比例")
    from app import screen_sync as ss

    u = ctypes.windll.user32
    u.GetDesktopWindow.restype = ctypes.wintypes.HWND
    desk = u.GetDesktopWindow()
    name, dpr = ss.native_screen(int(desk or 0))
    check("讀得到螢幕裝置名（\\\\.\\DISPLAYn）", name.startswith("\\\\.\\DISPLAY"), name)
    # Qt 6 的 QScreen.name() 是型號（Example 27Q），不是裝置名：用螢幕左上角問 Windows（鎖螢幕跑真視窗時才發現）
    mons = []
    proto2 = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.wintypes.HMONITOR, ctypes.wintypes.HDC,
                                ctypes.POINTER(ctypes.wintypes.RECT), ctypes.wintypes.LPARAM)

    def cb2(hmon, hdc, rc, lp):
        mi = ss._MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(ss._MONITORINFOEXW)
        ss._user32().GetMonitorInfoW(hmon, ctypes.byref(mi))
        mons.append((mi.szDevice, mi.rcMonitor.left, mi.rcMonitor.top))
        return 1

    ctypes.windll.user32.EnumDisplayMonitors(None, None, proto2(cb2), 0)

    class _FakeGeom:
        def __init__(self, x, y):
            self._x, self._y = x, y

        def x(self):
            return self._x

        def y(self):
            return self._y

    class _FakeScreen:
        def __init__(self, x, y):
            self._g = _FakeGeom(x, y)

        def name(self):
            return "Example 27Q"  # Qt 6 給的是型號

        def geometry(self):
            return self._g

    ok = all(ss.qt_screen_device(_FakeScreen(x, y)) == dev for dev, x, y in mons)
    check("Qt 螢幕（名稱是型號）→ 用左上角換成 Windows 裝置名，每台都對", ok and bool(mons), mons)
    check("哪台都不在的位置 → 空", ss.qt_screen_device(_FakeScreen(-99999, -99999)) == "")
    check("讀得到縮放比例（> 0）", dpr > 0, dpr)
    names = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.wintypes.HMONITOR, ctypes.wintypes.HDC,
                               ctypes.POINTER(ctypes.wintypes.RECT), ctypes.wintypes.LPARAM)

    def cb(hmon, hdc, rc, lp):
        mi = ss._MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(ss._MONITORINFOEXW)
        ss._user32().GetMonitorInfoW(hmon, ctypes.byref(mi))
        names.append(mi.szDevice)
        return 1

    u.EnumDisplayMonitors(None, None, proto(cb), 0)
    check("跟 Windows 列出的螢幕一致", name in names, (name, names))
    check("沒有視窗（0）→ 空、不丟例外", ss.native_screen(0) == ("", 0.0))
    check("不存在的視窗 → 不丟例外", isinstance(ss.native_screen(0x7FFFFFF0), tuple))


def _wait(app, cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    app.processEvents()
    return cond()


def _post_native(bridge, message, hwnd):
    from app import ui_overlay as ui

    msg = ctypes.wintypes.MSG()
    msg.hWnd = hwnd
    msg.message = message
    handled = bridge._hotkey_filter.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))
    return handled, ui


def section_bridge():
    print("[C] 真的 bridge＋真的 QML 視窗：螢幕事件 → 縮放比例對齊")
    from PySide6.QtGui import QGuiApplication, QWindow
    from PySide6.QtWidgets import QApplication

    from app import hotkeys as hk
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication([])
    grab = _Grab()
    logging.getLogger("tlt").addHandler(grab)
    logging.getLogger("tlt").setLevel(logging.DEBUG)
    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    engine, bridge = ui.create_overlay_engine(app, cfg)
    try:
        win = bridge._window
        check("有真的主視窗", win is not None)
        if win is None:
            return
        win.show()
        _wait(app, lambda: win.isVisible(), 2)
        qt_name = bridge._screen_device(win.screen())  # 跟 Windows 比的是裝置名（Qt 的 name() 是型號）
        qt_label = win.screen().name()  # 存設定用 Qt 的名稱（Qt 6 是型號），還原時也用它找
        calls = {"geom": 0, "styles": 0}
        orig_geom, orig_styles = bridge._apply_window_mode_geometry, bridge._reapply_win32_styles

        def spy_geom():
            calls["geom"] += 1
            orig_geom()

        def spy_styles():
            calls["styles"] += 1
            orig_styles()

        bridge._apply_window_mode_geometry = spy_geom
        bridge._reapply_win32_styles = spy_styles
        # 筆電＋外接螢幕的情況：Qt 以為 1.0，Windows 說視窗所在的螢幕是 1.75
        bridge._native_screen = lambda hwnd: (qt_name, 1.75)
        before = bridge.screen_resyncs
        grab.lines.clear()
        app.screenRemoved.emit(app.primaryScreen())  # 外接螢幕斷線
        app.screenAdded.emit(app.primaryScreen())  # 接回來
        hwnd = int(win.winId())
        _post_native(bridge, ui.WM_DISPLAYCHANGE, 0)
        _post_native(bridge, ui.WM_DPICHANGED, hwnd)
        app.processEvents()
        check("事件一到不會馬上動（等同一批停了）", bridge.screen_resyncs == before)
        ok = _wait(app, lambda: bridge.screen_resyncs > before, 3)
        check("螢幕斷線又接回（一批事件）→ 重新對齊", ok)
        _wait(app, lambda: False, 0.9)
        check("一批事件只處理一次", bridge.screen_resyncs == before + 1, bridge.screen_resyncs - before)
        check("走切模式同一條路：重新套用位置大小", calls["geom"] >= 1, calls)
        check("也重新套用視窗樣式（置頂／穿透／可拉邊框）", calls["styles"] >= 1, calls)
        line = next((m for lv, m in grab.lines if m.startswith("Screen change (")), "")
        check("記一行：有螢幕事件種類、縮放比例、標記不一致", "screen_removed" in line and "screen_added" in line
              and "display" in line and "dpi" in line and "1.75" in line and "(mismatch)" in line, line)
        check("Windows 一直說不一樣 → 記成警告（STILL DIFFERENT）",
              any(lv >= logging.WARNING and "STILL DIFFERENT" in m for lv, m in grab.lines), grab.lines[-3:])
        check("log 只有裝置名與數字（U15：沒有視窗標題）", "Teams" not in line and "即時翻譯" not in line, line)

        # 說法一致時也照樣對齊一次（沒有不一致的標記、不是警告）
        bridge._native_screen = lambda hwnd: (qt_name, float(win.devicePixelRatio()))
        grab.lines.clear()
        before = bridge.screen_resyncs
        bridge._on_display_event("display")
        _wait(app, lambda: bridge.screen_resyncs > before, 3)
        line = next((m for lv, m in grab.lines if m.startswith("Screen change (")), "")
        check("說法一致：不標不一致、不記警告", line and "(mismatch)" not in line
              and not any(lv >= logging.WARNING and "Screen change" in m for lv, m in grab.lines), line)

        # 自己重新套用時 Qt 同步發出的 screenChanged 不會再觸發一輪
        bridge._in_resync = True
        bridge._on_display_event("window_screen")
        bridge._in_resync = False
        check("對齊途中自己引起的事件不算新的一批", not bridge._screen_timer.isActive())

        # 視窗藏著：不動，出現時才對齊
        win.hide()
        _wait(app, lambda: not win.isVisible(), 2)
        before = bridge.screen_resyncs
        geom_before = calls["geom"]
        bridge._on_display_event("screen_added")
        _wait(app, lambda: bridge._screen_dirty, 2)
        check("藏著時：記下來，不移動視窗", bridge._screen_dirty and calls["geom"] == geom_before, calls)
        win.show()
        ok = _wait(app, lambda: calls["geom"] > geom_before and not bridge._screen_dirty, 3)
        check("再出現時：對齊", ok, (calls, bridge._screen_dirty))

        # 縮小也一樣
        win.showMinimized()
        app.processEvents()
        if win.visibility() == QWindow.Visibility.Minimized:
            geom_before = calls["geom"]
            bridge._on_display_event("display")
            _wait(app, lambda: bridge._screen_dirty, 2)
            check("縮小時：不移動視窗", calls["geom"] == geom_before)
            win.showNormal()
            ok = _wait(app, lambda: calls["geom"] > geom_before, 3)
            check("還原時：對齊", ok)
        else:
            win.showNormal()
            print("  SKIP  offscreen 平台不能縮小（另一種藏起來已測）")

        # 存位置時一起存螢幕名與縮放比例
        bridge._cfg.subtitle_mode = False
        changed = bridge._save_bounds_for_mode(False, 300, 200, 700, 400)
        check("存位置時一起存螢幕名", changed and bridge._cfg.window_screen == qt_label, bridge._cfg.window_screen)
        check("也存縮放比例", bridge._cfg.window_dpr > 0, bridge._cfg.window_dpr)
        g = app.primaryScreen().availableGeometry()
        nx, ny, nw, nh = ui._clamp_window_to_screens(g.x() + 50000, g.y() + 50000, 600, 300, prefer_screen=qt_label)
        check("記住的螢幕還在、座標跑出去 → 放回那台螢幕裡", g.contains(nx, ny) and nx + nw <= g.x() + g.width(), (nx, ny, nw, nh))
        nx, ny, nw, nh = ui._clamp_window_to_screens(g.x() + 50000, g.y() + 50000, 600, 300, prefer_screen="\\\\.\\NOPE")
        check("記住的螢幕不在了 → 主螢幕", g.contains(nx, ny), (nx, ny))
        cfg2 = cfg_mod.AppConfig.factory_defaults(preserve_from=bridge._cfg)
        check("恢復全域預設保留螢幕名（跟位置一起）", cfg2.window_screen == qt_label)
        from app import team_pack

        check("團隊詞彙包不帶這台電腦的螢幕名", "window_screen" in team_pack.KEEP_HERE and "subtitle_screen" in team_pack.KEEP_HERE)

        # 最大化的保持最大化
        bridge._cfg.window_maximized = True
        win.showMaximized()
        app.processEvents()
        if win.visibility() == QWindow.Visibility.Maximized:
            before = bridge.screen_resyncs
            bridge._on_display_event("display")
            _wait(app, lambda: bridge.screen_resyncs > before, 3)
            _wait(app, lambda: False, 0.2)
            check("最大化的視窗對齊後還是最大化", win.visibility() == QWindow.Visibility.Maximized, win.visibility())
            win.showNormal()
        else:
            print("  SKIP  offscreen 平台不能最大化")
        bridge._cfg.window_maximized = False
        check("沒有重複計時器（U11：單次）", bridge._screen_timer.isSingleShot())
        check("QGuiApplication 螢幕清單還在（沒弄壞 Qt）", len(QGuiApplication.screens()) >= 1)
    finally:
        logging.getLogger("tlt").removeHandler(grab)
        bridge.cleanup()
        del engine
        bridge.deleteLater()
        app.processEvents()


def _item(lang, text, final=True, translation="譯文", utt=1):
    from app.pipeline import SubtitleItem

    return SubtitleItem(utterance_id=utt, timestamp="11:00:00", language=lang, original=text,
                        translation=translation, is_final=final)


def section_badge_and_status():
    print("[D][E] 標題列語言、一句翻譯失敗的警告")
    from PySide6.QtWidgets import QApplication

    from app import hotkeys as hk
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication([])
    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    cfg.source_language = "auto"
    cfg.target_language = "zh-TW"
    engine, bridge = ui.create_overlay_engine(app, cfg)
    try:
        bridge.on_subtitle_update(_item("zh", "那這份文件要不要先寄給大家看過再決定下一步呢", utt=1))
        check("中文長句 → ZH", bridge.detectedLangLabel.startswith("ZH"), bridge.detectedLangLabel)
        bridge.on_subtitle_update(_item("ja", "ハハハハ", utt=2))  # 笑聲：4 個假名被判成日文
        check("4 個假名的短句（被判成日文）不改標籤", bridge.detectedLangLabel.startswith("ZH"), bridge.detectedLangLabel)
        bridge.on_subtitle_update(_item("en", "Wow.", utt=3))
        check("\"Wow.\" 不改標籤", bridge.detectedLangLabel.startswith("ZH"), bridge.detectedLangLabel)
        bridge.on_subtitle_update(_item("en", "I think we should ship this on Friday", utt=4))
        check("英文長句 → EN", bridge.detectedLangLabel.startswith("EN"), bridge.detectedLangLabel)
        bridge.on_subtitle_update(_item("ja", "今日の会議はここまでにしましょう", utt=5))
        check("真的日文長句 → JA", bridge.detectedLangLabel.startswith("JA"), bridge.detectedLangLabel)
        bridge._cfg.source_language = "en"
        bridge.on_subtitle_update(_item("en", "Wow.", utt=6))
        check("指定來源語言：照舊每句都跟（短句也跟）", bridge.detectedLangLabel.startswith("EN"), bridge.detectedLangLabel)
        bridge._cfg.source_language = "auto"

        # E 一句翻譯失敗的警告
        bridge.set_status("🎧 監聽中")
        bridge.show_error("AI 離線翻譯這句沒有翻出來，下一句會繼續翻譯")
        check("翻譯失敗：狀態列顯示警告", bridge.statusText.startswith("⚠"), bridge.statusText)
        bridge.on_subtitle_update(_item("en", "next sentence still being spoken", final=False, utt=10))
        check("還沒定稿的句子不拿掉警告", bridge.statusText.startswith("⚠"), bridge.statusText)
        bridge.on_subtitle_update(_item("en", "this one failed too", translation="（翻譯失敗：x）", utt=11))
        check("下一句也翻譯失敗 → 警告留著", bridge.statusText.startswith("⚠"), bridge.statusText)
        bridge.on_subtitle_update(_item("en", "this one worked fine", translation="這句翻好了", utt=12))
        check("下一句翻好了 → 警告拿掉、放回原本的狀態", bridge.statusText == "🎧 監聽中", bridge.statusText)
        bridge.show_error("第一個錯誤")
        bridge.show_error("第二個錯誤")
        bridge.on_subtitle_update(_item("en", "fine again here", translation="好了", utt=13))
        check("連著兩個錯誤 → 放回錯誤之前的狀態（不是第一個錯誤）", bridge.statusText == "🎧 監聽中", bridge.statusText)
        bridge.show_error("又一個錯誤")
        bridge.set_status("✅ 已恢復")
        bridge.on_subtitle_update(_item("en", "and another fine one", translation="好", utt=14))
        check("錯誤之後有新的狀態 → 不動新的狀態", bridge.statusText == "✅ 已恢復", bridge.statusText)
        check("數法：中日韓一字一個、其他一個字一個", ui.lang_units("Wow.") == 1 and ui.lang_units("ハハハハ") == 4
              and ui.lang_units("I think so") == 3 and ui.lang_units("QA和需求") == 4)
        check("沒有語言的句子不改標籤", not ui.lang_badge_should_follow(_item("", "很長很長很長的一句話"), "auto"))
    finally:
        bridge.cleanup()
        del engine
        bridge.deleteLater()
        app.processEvents()


def section_diag():
    print("[F] 穿透／拉邊框的診斷紀錄")
    from PySide6.QtWidgets import QApplication

    from app import hotkeys as hk
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication([])
    grab = _Grab()
    logging.getLogger("tlt").addHandler(grab)
    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    engine, bridge = ui.create_overlay_engine(app, cfg)
    try:
        bridge.toggleClickThrough()
        bridge.toggleClickThrough()
        lines = [m for lv, m in grab.lines if m.startswith("UI click-through")]
        check("切穿透有紀錄（開、關各一行）", len(lines) == 2 and "True" in lines[0] and "False" in lines[1], lines)
        check("紀錄裡有 Windows 樣式旗標", all("transparent=" in m and "thickframe=" in m for m in lines), lines)
        bridge.noteSystemResizeFailed(8)
        check("拉邊框開始不了有紀錄", any("Window resize could not start" in m for lv, m in grab.lines))
        for _ in range(10):
            bridge.noteSystemResizeFailed(8)
        check("拉邊框失敗的紀錄有上限（不洗版）",
              sum("Window resize could not start" in m for lv, m in grab.lines) <= 5)
    finally:
        logging.getLogger("tlt").removeHandler(grab)
        bridge.cleanup()
        del engine
        bridge.deleteLater()
        app.processEvents()
    qml = (ROOT / "app" / "qml" / "SubtitleOverlay.qml").read_text(encoding="utf-8")
    check("QML 八個邊角都走會記錄的 edgeResize", qml.count("onPressed: rootWin.edgeResize(") == 8
          and "onPressed: rootWin.startSystemResize(" not in qml, qml.count("edgeResize("))
    check("edgeResize 失敗時呼叫 noteSystemResizeFailed", "bridge.noteSystemResizeFailed(edges)" in qml)


def main() -> int:
    for sec in (section_logic, section_native, section_bridge, section_badge_and_status, section_diag):
        try:
            sec()
        except Exception as e:  # noqa: BLE001 — 舊版沒有這些東西時，一段失敗不擋住其他段
            check(f"{sec.__name__} 跑完（沒有例外）", False, f"{type(e).__name__}: {e}")
    print(f"\npassed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_V3711_FAILED")
        return 1
    print("ALL_V3711_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
