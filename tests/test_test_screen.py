"""測試視窗放到測試用螢幕。
  A 純邏輯：選哪台螢幕、怎麼搬（假的螢幕清單）
  B 真的：開一個 QWidget 視窗、一個 QML 視窗、一個對話框，用 Windows 的 MonitorFromWindow 讀回在哪台，且沒有搶走前景
     （沒有測試用螢幕的電腦 → 這段略過並說明）
  D 有人在用電腦（v3.73）：真視窗可以開在測試用螢幕，但測試與程式的 activate／游標／QTest 輸入
     都不能搶前景、不能動真的游標
這個檔案本身要用 run_all 或從 tests\\ 執行才會裝上（跟其他測試一樣），不自己呼叫 activate()。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ["TLT_QUIET_NOTIFY"] = "1"

import qt_test_screen as qs  # noqa: E402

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


def _mon(dev, maker, rect, primary):
    return {"device": dev, "maker": maker, "rect": rect, "work": rect, "primary": primary, "portrait": rect[3] > rect[2]}


def section_logic():
    print("[A] 選哪台螢幕、怎麼搬")
    strix = [_mon("\\\\.\\DISPLAY1", "BOE", (0, 0, 2560, 1600), True),
             _mon("\\\\.\\DISPLAY3", "ABC", (-2050, -1091, 1440, 2560), False),
             _mon("\\\\.\\DISPLAY2", "LHC", (-610, -1080, 3840, 1080), False)]
    m, why = qs.find_target("auto", strix)
    check("auto：直放的副螢幕（DISPLAY3）", m and m["device"] == "\\\\.\\DISPLAY3", why)
    other = [_mon("\\\\.\\DISPLAY1", "BOE", (0, 0, 2560, 1600), True), _mon("\\\\.\\DISPLAY5", "DEL", (2560, 0, 1080, 1920), False)]
    m, why = qs.find_target("auto", other)
    check("auto：換一台直放的副螢幕也找得到", m and m["device"] == "\\\\.\\DISPLAY5", why)
    m, why = qs.find_target("auto", [_mon("\\\\.\\DISPLAY1", "BOE", (0, 0, 2560, 1600), True)])
    check("auto：只有主螢幕 → 不搬，有說明", m is None and why, why)
    m, why = qs.find_target("auto", [_mon("\\\\.\\DISPLAY1", "ABC", (0, 0, 1080, 1920), True)])
    check("auto：只有主螢幕是直放的 → 不搬", m is None, why)
    check("off：不搬", qs.find_target("off", strix)[0] is None)
    check("指定裝置名", qs.find_target("\\\\.\\DISPLAY2", strix)[0]["device"] == "\\\\.\\DISPLAY2")
    check("指定製造商", qs.find_target("lhc", strix)[0]["device"] == "\\\\.\\DISPLAY2")
    check("指定的不存在 → 不搬", qs.find_target("\\\\.\\DISPLAY9", strix)[0] is None)
    r = qs.place((100, 200, 600, 400), (0, 0, 1463, 866), (-2050, -1091, 1440, 2560))
    check("相對位置不變", r == (-1950, -891, 600, 400), r)
    r = qs.place((0, 0, 3000, 900), (0, 0, 1463, 866), (-2050, -1091, 1440, 2560))
    check("太寬 → 縮到螢幕寬、靠左", r == (-2050, -1091, 1440, 900), r)
    r = qs.place((1400, 800, 600, 400), (0, 0, 1463, 866), (-2050, -1091, 1440, 2560))
    check("整個在螢幕裡", r[0] >= -2050 and r[0] + r[2] <= -2050 + 1440, r)
    # v3.73：兩台縮放不同（主螢幕 175 %、外接 100 %）→ 大小照 DPI 換算，邏輯大小不變（3.71.1–3.72 沒換算，17 支真視窗測試紅燈）
    r = qs.place((100, 200, 1890, 616), (0, 0, 2560, 1516), (-2050, -1091, 1440, 2560), 96 / 168)
    check("175 % → 100 %：1890×616 實體像素（邏輯 1080×352）變成 1080×352", r[2:] == (1080, 352), r)
    check("175 % → 100 %：相對位置也換算", r[:2] == (-2050 + 57, -1091 + 114), r)
    r = qs.place((0, 0, 600, 400), (0, 0, 1440, 2560), (0, 0, 2560, 1516), 168 / 96)
    check("100 % → 175 %：放大", r[2:] == (1050, 700), r)
    check("從 tests\\ 跑會裝上", qs.should_activate(str(ROOT / "tests" / "x.py"), {}))
    check("從 tools\\ 跑會裝上", qs.should_activate(str(ROOT / "tools" / "x.py"), {}))
    check("app 本身（entry.py）不裝", not qs.should_activate(str(ROOT / "app" / "entry.py"), {}))
    check("TLT_TEST_SCREEN=off 不裝", not qs.should_activate(str(ROOT / "tests" / "x.py"), {qs.ENV: "off"}))
    check("子行程（-c）有環境變數就裝", qs.should_activate("-c", {qs.ENV: "auto"}))


def _native(hwnd):
    u = ctypes.WinDLL("user32")
    u.MonitorFromWindow.restype = wt.HMONITOR
    u.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    u.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.c_void_p]
    mi = qs._MONITORINFOEXW()
    mi.cbSize = ctypes.sizeof(mi)
    u.GetMonitorInfoW(u.MonitorFromWindow(hwnd, 2), ctypes.byref(mi))
    return mi.szDevice


def _fg():
    u = ctypes.WinDLL("user32")
    u.GetForegroundWindow.restype = wt.HWND
    return int(u.GetForegroundWindow() or 0)


def section_real():
    print("[B] 真的視窗：在哪台螢幕、有沒有搶前景")
    target, why = qs.find_target()
    print("  測試用螢幕：" + why)
    if os.environ.get("QT_QPA_PLATFORM", "") == "offscreen":
        print("  SKIP  offscreen 平台")
        return
    if os.environ.get("TLT_NO_REAL_WINDOWS") == "1":
        print("  SKIP  有人在用電腦（TLT_NO_REAL_WINDOWS=1）：不開真視窗，螢幕鎖著才跑")
        return
    check("已經裝上（從 tests\\ 執行或 run_all）", any(isinstance(f, qs._Finder) for f in sys.meta_path)
          or os.environ.get(qs.ENV, "").lower() == "off")
    if target is None:
        print("  SKIP  這台沒有測試用螢幕：" + why)
        return
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtWidgets import QApplication, QDialog, QLabel, QWidget

    app = QApplication.instance() or QApplication([])
    fg_before = _fg()
    w = QWidget()
    w.setWindowTitle("TLT test screen probe")
    w.setGeometry(100, 100, 420, 240)
    QLabel("TLT test", w)
    w.show()
    dlg = QDialog(w)
    dlg.resize(300, 160)
    dlg.show()
    qml = Path(os.environ.get("TEMP", ".")) / "tlt_test_screen_probe.qml"
    qml.write_text('import QtQuick\nWindow { width: 500; height: 300; x: 40; y: 40; visible: true; color: "#202020" }\n',
                   encoding="utf-8")
    eng = QQmlApplicationEngine()
    eng.load(QUrl.fromLocalFile(str(qml)))
    end = time.monotonic() + 1.0
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)
    qwin = eng.rootObjects()[0] if eng.rootObjects() else None
    try:
        for name, hwnd in (("QWidget 視窗", int(w.winId())), ("對話框", int(dlg.winId())),
                           ("QML 視窗", int(qwin.winId()) if qwin is not None else 0)):
            dev = _native(hwnd) if hwnd else ""
            check(f"{name} 在測試用螢幕（Windows 讀回 {dev}）", dev.lower() == target["device"].lower(), dev)
            check(f"{name} 沒有搶前景", _fg() != hwnd, hex(_fg()))
        check("前景視窗沒有被測試換掉", _fg() == fg_before or _fg() not in (int(w.winId()), int(dlg.winId())), hex(_fg()))
        # 2026-12-16 漏網：視窗出現之後程式自己照設定檔把它擺回主螢幕（切模式、電影模式長高、螢幕重新對齊）
        pg = app.primaryScreen().availableGeometry()
        w.setGeometry(pg.x() + 50, pg.y() + 50, 400, 220)
        dlg.move(pg.x() + 80, pg.y() + 80)
        if qwin is not None:
            qwin.setX(pg.x() + 30)
            qwin.setY(pg.y() + 30)
        for _ in range(20):
            app.processEvents()
            time.sleep(0.02)
        for name, hwnd in (("QWidget 視窗", int(w.winId())), ("對話框", int(dlg.winId())),
                           ("QML 視窗", int(qwin.winId()) if qwin is not None else 0)):
            dev = _native(hwnd) if hwnd else ""
            check(f"出現後被擺到主螢幕的座標：{name} 還是在測試用螢幕（{dev}）", dev.lower() == target["device"].lower(), dev)
        # v3.73 前提：搬過去之後 Qt 的邏輯大小不變、整個在測試用螢幕的可用範圍裡（3.71.1–3.72 縮放沒換算，1080 寬變 1890 寬）
        scr = qs._qt_target_screen(type(app))
        check("Qt 找得到測試用螢幕", scr is not None)
        if scr is not None:
            ag = scr.availableGeometry()
            print(f"  測試用螢幕（Qt 邏輯座標）：{ag.x()},{ag.y()} {ag.width()}×{ag.height()}，縮放 {scr.devicePixelRatio():.2f}"
                  f"，{'直放' if ag.height() > ag.width() else '橫放'}")
            check("前提：測試用螢幕是直放（高 > 寬）", ag.height() > ag.width(), (ag.width(), ag.height()))
            for name, win, want in (("QWidget 視窗", w, (400, 220)), ("QML 視窗", qwin, (500, 300))):
                if win is None:
                    continue
                g = win.geometry()
                check(f"{name} 搬過去之後大小不變（{g.width()}×{g.height()}，要 {want[0]}×{want[1]}）",
                      (g.width(), g.height()) == want, (g.width(), g.height()))
                check(f"{name} 整個在測試用螢幕的可用範圍裡", ag.contains(g), (g, ag))
            check("對話框整個在測試用螢幕的可用範圍裡", ag.contains(dlg.geometry()), dlg.geometry())
    finally:
        dlg.close()
        w.close()
        if qwin is not None:
            qwin.close()
        del eng
        app.processEvents()


def _cursor():
    u = ctypes.WinDLL("user32")
    pt = wt.POINT()
    u.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def section_present():
    """v3.73：有人在用電腦時真視窗可以開在測試用螢幕，但不能搶鍵盤焦點、不能動游標。
    測試（與程式）呼叫的 activateWindow／requestActivate／QCursor.setPos、QTest 的滑鼠與按鍵都不能讓 Windows 的
    前景視窗換成測試視窗，也不能移動真的游標。"""
    print("[D] 有人在用電腦（TLT_SIM_INPUT=1）：測試視窗不搶焦點、不動游標")
    target, why = qs.find_target()
    if os.environ.get("QT_QPA_PLATFORM", "") == "offscreen" or target is None:
        print("  SKIP  " + ("offscreen 平台" if target else why))
        return
    if not qs.present():
        print("  SKIP  沒設 TLT_SIM_INPUT=1（run_all 在螢幕沒鎖時會設）")
        return
    from PySide6.QtCore import QPoint, Qt, QUrl
    from PySide6.QtGui import QCursor
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton, QWidget

    app = QApplication.instance() or QApplication([])
    grabs0 = qs._STATE.get("focus_grabs", 0)
    fg_before = _fg()
    cur_before = _cursor()
    w = QWidget()
    w.setWindowTitle("TLT present probe")
    w.setGeometry(120, 120, 420, 200)
    edit = QLineEdit(w)
    edit.setGeometry(10, 10, 200, 30)
    btn = QPushButton("OK", w)
    btn.setGeometry(10, 60, 80, 30)
    w.show()
    qml = Path(os.environ.get("TEMP", ".")) / "tlt_present_probe.qml"
    qml.write_text('import QtQuick\nWindow { width: 320; height: 200; visible: true; color: "#303030"\n'
                   '  MouseArea { anchors.fill: parent; hoverEnabled: true } }\n', encoding="utf-8")
    eng = QQmlApplicationEngine()
    eng.load(QUrl.fromLocalFile(str(qml)))
    qwin = eng.rootObjects()[0] if eng.rootObjects() else None

    def pump(s=0.4):
        end = time.monotonic() + s
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.02)

    pump()
    mine = {int(w.winId())} | ({int(qwin.winId())} if qwin is not None else set())
    try:
        w.raise_()
        w.activateWindow()
        if qwin is not None:
            qwin.requestActivate()
        edit.setFocus()
        QCursor.setPos(w.mapToGlobal(QPoint(30, 30)))
        u = ctypes.windll.user32  # 程式和測試直接用 ctypes 呼叫的也要攔住
        u2 = ctypes.WinDLL("user32.dll")
        u.SetForegroundWindow(int(w.winId()))
        u2.SetCursorPos(w.mapToGlobal(QPoint(40, 40)).x(), w.mapToGlobal(QPoint(40, 40)).y())
        u.keybd_event(0x12, 0, 0, 0)
        u.keybd_event(0x12, 0, 2, 0)
        hk_ok = u.RegisterHotKey(int(w.winId()), 0x7A11, 0x0002 | 0x0001 | 0x0004 | 0x4000, 0x87)  # Ctrl+Alt+Shift+F24（沒人用）
        btn.click()
        QTest.keyClicks(edit, "abc")
        if qwin is not None:  # QWindow 版的 QTest 滑鼠走 Qt 內部事件，不動游標（QWidget 版的 mouseMove 會，見 run_all LOCK_ONLY）
            QTest.mouseClick(qwin, Qt.LeftButton, Qt.NoModifier, QPoint(60, 60))
        pump(0.8)
        check("前景視窗沒有換成測試視窗", _fg() not in mine, hex(_fg()))
        check("前景視窗還是原本那個（或使用者自己換的，不是測試的）", _fg() == fg_before or _fg() not in mine, hex(_fg()))
        cur = _cursor()
        probe_pts = {(w.mapToGlobal(QPoint(30, 30)).x(), w.mapToGlobal(QPoint(30, 30)).y())}
        check("真的游標沒有被搬到測試視窗上", cur not in probe_pts and not (
            w.frameGeometry().contains(QPoint(*cur)) and cur != cur_before), (cur_before, cur))
        check("沒有測試視窗變成使用中視窗（WM_ACTIVATE）", qs._STATE.get("focus_grabs", 0) == grabs0,
              qs._STATE.get("focus_grabs", 0) - grabs0)
        check("QTest 的按鍵照樣送到元件（不靠焦點）", edit.text() == "abc", edit.text())
        blocked = qs._STATE.get("blocked_calls", {})
        check("ctypes 的 SetForegroundWindow／SetCursorPos／keybd_event 被攔下",
              all(blocked.get(k) for k in ("SetForegroundWindow", "SetCursorPos", "keybd_event")), blocked)
        check("RegisterHotKey 回報成功但沒有真的拿走快捷鍵（替身）", bool(hk_ok) and blocked.get("RegisterHotKey"), blocked)
        raw = ctypes.WinDLL("user32")  # 繞過替身直接拿函式指標：同一組合鍵在 Windows 上還沒人登記
        reg = raw._FuncPtr(("RegisterHotKey", raw))
        unreg = raw._FuncPtr(("UnregisterHotKey", raw))
        free = bool(reg(None, 0x7A12, 0x0002 | 0x0001 | 0x0004 | 0x4000, 0x87))
        if free:
            unreg(None, 0x7A12)
        check("Ctrl+Alt+Shift+F24 在 Windows 上沒有被測試視窗登記", free)
    finally:
        w.close()
        if qwin is not None:
            qwin.close()
        del eng
        app.processEvents()


def section_overlay():
    print("[B2] 真的 TLT 字幕視窗：切模式、照設定檔位置擺（2026-12-16 跳回主螢幕的就是它）")
    target, why = qs.find_target()
    if target is None or os.environ.get("TLT_NO_REAL_WINDOWS") == "1" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        print("  SKIP  " + (why if target is None else "不開真視窗"))
        return
    import tempfile

    from PySide6.QtWidgets import QApplication

    from app import config as cfg_mod
    from app import hotkeys as hk
    from app import ui_overlay as ui

    tmp = Path(tempfile.mkdtemp(prefix="tlt_testscreen_"))
    cfg_mod.USER_DATA_DIR = tmp / "user"
    cfg_mod.CONFIG_PATH = tmp / "user" / "config.json"
    (tmp / "user" / "logs").mkdir(parents=True)
    app = QApplication.instance() or QApplication([])
    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    pg = app.primaryScreen().availableGeometry()
    cfg.window_x, cfg.window_y = pg.x() + 40, pg.y() + 40  # 設定檔的位置在主螢幕（測試的設定檔就是這樣）
    cfg.subtitle_x, cfg.subtitle_y = pg.x() + 60, pg.y() + 200
    engine, bridge = ui.create_overlay_engine(app, cfg)
    try:
        win = bridge._window
        end = time.monotonic() + 1.0
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.02)
        hw = int(win.winId())
        check(f"字幕視窗出現時在測試用螢幕（{_native(hw)}）", _native(hw).lower() == target["device"].lower())
        for step in ("cinema", "normal", "resync"):
            if step == "resync":
                bridge._on_display_event("display")
            else:
                bridge._cfg.subtitle_mode = step == "cinema"
                bridge._apply_window_mode_geometry()
            end = time.monotonic() + 1.0
            while time.monotonic() < end:
                app.processEvents()
                time.sleep(0.02)
            check(f"{step} 之後還是在測試用螢幕（{_native(hw)}）", _native(hw).lower() == target["device"].lower())
    finally:
        bridge.cleanup()
        del engine
        app.processEvents()


def section_fake_player():
    print("[C] 不是 Qt 的測試視窗（置頂測試的假播放器）也在測試用螢幕")
    target, why = qs.find_target()
    if target is None:
        print("  SKIP  " + why)
        return
    if os.environ.get("TLT_NO_REAL_WINDOWS") == "1":
        print("  SKIP  有人在用電腦：不開真視窗")
        return
    import subprocess

    p = subprocess.Popen([sys.executable, "-I", str(ROOT / "tests" / "fake_player_windows.py")], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, bufsize=1)

    def cmd(line):
        p.stdin.write(line + "\n")
        p.stdin.flush()
        return p.stdout.readline().strip()

    try:
        p.stdout.readline()
        fg_before = _fg()
        cmd("show main")
        got = cmd("where main")
        check(f"假播放器主視窗一建立就在測試用螢幕（{got}）", got.lower().endswith(target["device"].lower()), got)
        cmd("geom tip 20 20 60 30")  # 測試給了主螢幕的座標
        cmd("show tip")
        got = cmd("where tip")
        check(f"給了主螢幕座標，顯示前也搬到測試用螢幕（{got}）", got.lower().endswith(target["device"].lower()), got)
        check("假播放器沒有搶前景", _fg() == fg_before, hex(_fg()))
        cmd("quit")
    finally:
        try:
            p.wait(timeout=5)
        except Exception:  # noqa: BLE001
            p.kill()


def main() -> int:
    section_logic()
    section_real()
    section_overlay()
    section_fake_player()
    section_present()
    print(f"\npassed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_TEST_SCREEN_FAILED")
        return 1
    print("ALL_TEST_SCREEN_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
