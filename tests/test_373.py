# -*- coding: utf-8 -*-
"""v3.73：3.72 檢查報告的修正（#91–#94）。全部鎖螢幕可跑（不開真視窗）。

A #91 Teams 聊天頁：英文「Chat | 租用戶 | 帳號」、日文「チャット | …」等各語言，租用戶（公司）名稱不是一對一對象
B #92 3.72 整字比對漏判的影音標題（Podcasts 複數、TEDx、直播台 Live）；同時放反例
C #93 新介面字 12 種語言要齊（3.72 的 3 句只有英文）
D #94 講者監看的麥克風：連續用 4 秒才算通話（Teams 裝置測試、會前預覽不算）
E run_all 的已知失敗清單（Release gate：清單外任何紅燈都不能發版）＋每支開真視窗的測試開跑前再確認螢幕鎖著
F 沒鎖螢幕時真視窗測試的防打擾規則
G #97 一般模式開窗停在工具列還沒排好時的高度（存 340 開出 613），切模式把錯的高度存回設定

舊版（3.72.0）跑這支要失敗。
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAILS: list = []
PASSES = 0


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}  -> {detail!r}"[:500])


TENANT = "CONTOSO INFORMATION INC."
ACCOUNT = "Alex.Chen@contoso.com"


def section_chat_titles():
    print("A. #91 Teams 聊天頁：租用戶名稱不是一對一對象（各介面語言）")
    from app import uia_speakers as us

    # 檢查報告的原例：英文介面
    t = f"Chat | {TENANT} | {ACCOUNT} | Microsoft Teams"
    got = us.extract_peer_from_window_title(t, "Teams")
    check("A1 「Chat | CONTOSO INFORMATION INC. | 帳號 | Microsoft Teams」不是一對一對象（3.72 回傳公司名）", got == "", got)
    snap = us.parse_uia_observations(t, "Teams", [], source_kind="meeting")
    check("A1 解析後也沒有一對一對象", snap.single_peer == "", snap.single_peer)
    for word in ("Chat", "聊天", "チャット", "채팅", "Trò chuyện", "แชท", "Obrolan", "Conversation"):
        t = f"{word} | {TENANT} | {ACCOUNT} | Microsoft Teams"
        check(f"A2 {word} 頁：認得是聊天頁", us.is_teams_chat_title(t), t)
        got = (us.extract_peer_from_window_title(t, "Teams"), us.title_peer_candidate(t, "Teams"))
        check(f"A2 {word} 頁：租用戶不是人", got == ("", ""), got)
        p = f"{word} | Nora Kao | {TENANT} | {ACCOUNT} | Microsoft Teams"
        got = (us.extract_peer_from_window_title(p, "Teams"), us.title_peer_candidate(p, "Teams"))
        check(f"A3 {word} 頁點開一對一：對象照舊是 Nora Kao", "Nora Kao" in got and all(g in ("", "Nora Kao") for g in got), got)
        # #100：租用戶名稱沒有公司／INC. 之類的字，照標題結構認（帳號 email 前一段＝租用戶）
        for tenant in ("FABRIKAM", "範例科技", "Contoso"):
            t = f"{word} | {tenant} | {ACCOUNT} | Microsoft Teams"
            got = (us.extract_peer_from_window_title(t, "Teams"), us.title_peer_candidate(t, "Teams"))
            check(f"A2b {word} 頁：沒有組織字的租用戶「{tenant}」不是人", got == ("", ""), got)
            check(f"A2b {word} 頁「{tenant}」：解析後沒有一對一對象",
                  us.parse_uia_observations(t, "Teams", [], source_kind="meeting").single_peer == "")
            for peer in ("Nora Kao", "陳小明"):
                p = f"{word} | {peer} | {tenant} | {ACCOUNT} | Microsoft Teams"
                got = (us.extract_peer_from_window_title(p, "Teams"), us.title_peer_candidate(p, "Teams"))
                check(f"A3b {word} 頁點開 {peer}（租用戶 {tenant}）：對象是 {peer}", got == (peer, peer), got)
    t = f"Nora Kao | Contoso | {ACCOUNT} | Microsoft Teams"
    check("A3c 一對一通話視窗「Nora Kao | 租用戶 | 帳號」照舊", us.title_peer_candidate(t, "Teams") == "Nora Kao", us.title_peer_candidate(t, "Teams"))
    t = f"Chat | nora.kao@example.com | Contoso | {ACCOUNT} | Microsoft Teams"
    check("A3d 外部對象用 email 當名稱：不當人名，也不會改抓到租用戶", us.title_peer_candidate(t, "Teams") == ""
          and us.extract_peer_from_window_title(t, "Teams") == "", us.title_peer_candidate(t, "Teams"))
    for org in ("Fabrikam Ltd", "康途股份有限公司", "Contoso Corp."):
        t = f"Chat | {org} | Microsoft Teams"
        got = us.extract_peer_from_window_title(t, "Teams")
        check(f"A4 Chat | {org}：不是人", got == "", got)
    t = f"Chat | {ACCOUNT} | Microsoft Teams"
    check("A4 Chat | 帳號 email：不是一對一對象", us.extract_peer_from_window_title(t, "Teams") == "",
          us.extract_peer_from_window_title(t, "Teams"))
    check("A5 不是聊天頁的「Call with Nora Kao」照舊", us.extract_peer_from_window_title("Call with Nora Kao | Microsoft Teams", "Teams") == "Nora Kao")
    check("A5 會議標題不是聊天頁", not us.is_teams_chat_title("週會 | Microsoft Teams"))
    # 通話中停在日文聊天頁：聊天對象不當講者（3.72 只認中英文）
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    mon.call_confirm_s = 0
    now = time.time()
    jp = f"チャット | Nora Kao | {TENANT} | {ACCOUNT} | Microsoft Teams"
    mon._record_snapshot(us.UiaSpeakerSnapshot(timestamp=now, app_name="Teams", window_title=jp, source_kind="meeting",
                                                hwnd=2, single_peer="Nora Kao"))
    mon.set_in_call(True)
    name, src, _k, _r = mon.match_speaker_for_window(now - 1, now, "")
    check("A6 通話中停在日文聊天頁：對象不當講者", name == "" and src == "", (name, src))


def section_media_titles():
    print("B. #92 影音標題：複數、TEDx、直播台；反例不能被當影片")
    from app import uia_speakers as us

    media = [
        "Spotify – Podcasts - Google Chrome",
        "Simon Sinek | TEDxPugetSound - Google Chrome",
        "The power of vulnerability | TEDxHouston - Microsoft Edge",
        "CNN Live TV - Google Chrome",
        "NHK WORLD-JAPAN Live - Google Chrome",
        "Al Jazeera English | Live - Google Chrome",
        "Top Tech Podcasts 2026 - Google Chrome",
        "Twitch Streams - Google Chrome",
        "Watch BBC News Live - Google Chrome",
        "(3) Sky News Live - Personal - Microsoft Edge",
        "Ideas worth spreading | TED - Google Chrome",
    ]
    for t in media:
        kind = us._classify_window("chrome.exe", t)[1]
        check(f"B1 影音：{t}", kind == "media_host", kind)
    normal = [
        "Posted items - Started - Google Chrome",
        "Delivery status - Google Chrome",
        "Live demo - Google Slides - Google Chrome",
        "Outlook – live.com - Google Chrome",
        "Visual Studio Live Share - Google Chrome",
        "Startup podcasting tips - Google Chrome",
        "Tedious work log - Google Chrome",
        "Teddy bear shop - Google Chrome",
        "Delivered orders - Google Chrome",
        "Oliver Twist - Wikipedia - Google Chrome",
        "Zoomable map - Google Chrome",
        # #99（檢查員 B1）：同時有 live 和泛用字、但不是直播
        "Where People Live in the World - Google Chrome",
        "News: how we live now - Google Chrome",
        "Live stream API docs - Google Chrome",
        "Hello World - Live Server - Google Chrome",
        "Teds Woodworking - Google Chrome",
        "Ted's Woodworking - Google Chrome",
        "Where people live - BBC News - Google Chrome",
        "CNN: the way we live - Google Chrome",
        "Live updates: election results | CNN - Google Chrome",
        "Sky Live channel list - Google Chrome",
        "My dog twitches - Google Chrome",
        "Men's slacks - Google Chrome",
        "Camera zooms explained - Google Chrome",
    ]
    for t in normal:
        kind = us._classify_window("chrome.exe", t)[1]
        check(f"B2 一般網頁：{t}", kind == "general_app", kind)
    t = "Hello World - Live Server - Google Chrome"
    app, kind = us._classify_window("chrome.exe", t)
    snap = us.parse_uia_observations(t, app, [], source_kind=kind)
    check("B3 一般網頁不會變出講者名「Live Server」", "Live Server" not in repr(snap).replace(repr(t), ""), repr(snap)[:300])


def section_i18n():
    print("C. #93 3.72 新加的 3 句介面字：12 種語言都有")
    from app import i18n
    from app.ui_overlay import OverlayBridge

    keys = ["改成「中」", OverlayBridge.SENSITIVITY_HINT, "語者靈敏度已改成「中」（設定裡可以改回）"]
    for lang in i18n.TABLE_LANGS:
        path = ROOT / "app" / f"i18n_{lang}.json"
        st = json.loads(path.read_text(encoding="utf-8"))["strings"]
        miss = [k[:12] for k in keys if not st.get(k)]
        check(f"C1 {lang}：3 句都有翻譯", not miss, miss)
    for lang in [x for x in i18n.TABLE_LANGS if x != "en"]:
        i18n.set_language(lang)
        en = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))["strings"]
        got = [i18n.t(k) for k in keys]
        check(f"C2 {lang}：畫面上顯示的不是英文", all(g and g != en[k] for g, k in zip(got, keys)), [g[:20] for g in got])
    i18n.set_language("zh")
    src = (ROOT / "tests" / "test_340.py").read_text(encoding="utf-8")
    check("C3 test_340 有「新版本新增的字 12 種要齊」的規則", "KNOWN_GAPS_372" in src)


class _FakeTimer:
    made: list = []

    def __init__(self, secs, fn, args=()):
        self.secs, self.fn, self.args, self.cancelled, self.started = secs, fn, args, False, False
        self.daemon = False
        _FakeTimer.made.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn(*self.args)


def section_mic_confirm():
    print("D. #94 講者監看：麥克風連續用 4 秒才算通話")
    from app import meeting_watch as mw
    from app import uia_speakers as us

    check("D0 跟 3.45 自動開始一樣是 4 秒", getattr(us, "CALL_CONFIRM_S", None) == mw.START_AFTER_S == 4.0,
          getattr(us, "CALL_CONFIRM_S", None))
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    calls: list = []
    mon.on_call_change = calls.append
    _FakeTimer.made = []
    mon._timer_factory = _FakeTimer
    mon.set_in_call(True)
    check("D1 剛用麥克風（裝置測試、會前預覽）→ 還不算通話", not mon.in_call() and calls == [], (mon.in_call(), calls))
    check("D1 用的是一次性的 4 秒計時（不是輪詢）", len(_FakeTimer.made) == 1 and _FakeTimer.made[0].secs == 4.0
          and _FakeTimer.made[0].started, [(t.secs, t.started) for t in _FakeTimer.made])
    mon.set_in_call(False)
    check("D2 4 秒內放開 → 計時取消、從頭到尾不算通話", _FakeTimer.made[0].cancelled and not mon.in_call() and calls == [], calls)
    _FakeTimer.made[0].fire()
    check("D2 取消的計時就算晚到也不會算通話", not mon.in_call() and calls == [], calls)
    mon.set_in_call(True)
    mon.set_in_call(True)
    check("D3 一直在用：不重複開計時", len(_FakeTimer.made) == 2, len(_FakeTimer.made))
    _FakeTimer.made[1].fire()
    check("D3 連續用滿 4 秒 → 算通話、通知一次", mon.in_call() and calls == [True], calls)
    mon.set_in_call(False)
    check("D4 放開 → 馬上不算通話", not mon.in_call() and calls == [True, False], calls)
    # 真的計時（很短）：只是確認接線，不靠它判斷
    mon2 = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    mon2.call_confirm_s = 0.05
    ev = threading.Event()
    mon2.on_call_change = lambda v: ev.set()
    mon2.set_in_call(True)
    check("D5 真的單次計時：時間到才算通話", not mon2.in_call() and ev.wait(2.0) and mon2.in_call())
    # 開始監看時麥克風已在用：一樣等 4 秒
    made = []

    class W:
        def __init__(self, cb):
            made.append(self)

        def start(self):
            return True

        def stop(self):
            pass

        def current(self):
            return True

    _FakeTimer.made = []
    mon3 = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False, mic_watcher_factory=W)
    mon3._timer_factory = _FakeTimer
    mon3._start_mic_watch()
    check("D6 開始監看時麥克風已在用：也要等 4 秒", not mon3.in_call() and len(_FakeTimer.made) == 1, mon3.in_call())
    mon3._stop_mic_watch()
    check("D6 停止監看 → 等待中的計時取消", _FakeTimer.made[0].cancelled)


def section_known_failures():
    print("E. run_all：已知失敗清單、開真視窗前再確認鎖螢幕")
    import ast

    src = (ROOT / "tests" / "run_all.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    keep = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name == "known_failure")
            or (isinstance(n, (ast.Assign, ast.AnnAssign)) and "KNOWN_FAILURES" in ast.unparse(n))]
    ns: dict = {}
    try:
        exec(compile(ast.Module(body=keep, type_ignores=[]), "run_all_part", "exec"), ns)  # noqa: S102 — 自己的檔案
    except Exception as exc:  # noqa: BLE001
        check("E run_all 有 known_failure／KNOWN_FAILURES", False, exc)
        return
    kf = ns.get("known_failure")
    check("E run_all 有 known_failure／KNOWN_FAILURES", kf is not None and "KNOWN_FAILURES" in ns)
    if kf is None:
        return
    check("E0 發版時清單是空的（目標全綠）", ns["KNOWN_FAILURES"] == {}, list(ns["KNOWN_FAILURES"]))
    known = {"test_x.py": {"reason": "Qt 6.12 的已知問題", "owner": "開發工作串", "checks": ["[A] 鎖螢幕不畫", "[B] 字型"]}}
    check("E1 每一行 FAIL 都在清單上 → 已知", kf("test_x.py", ["FAIL  [A] 鎖螢幕不畫 1", "FAIL  [B] 字型寬"], known))
    check("E2 多一行沒列的 → 不是已知（擋發版）", not kf("test_x.py", ["FAIL  [A] 鎖螢幕不畫 1", "FAIL  [C] 新的"], known))
    check("E3 不在清單上的測試 → 不是已知", not kf("test_y.py", ["FAIL  [A] 鎖螢幕不畫 1"], known))
    check("E4 沒寫原因或負責人 → 不算", not kf("test_x.py", ["FAIL  [A] 鎖螢幕不畫"],
                                              {"test_x.py": {"reason": "", "owner": "x", "checks": ["[A]"]}}))
    check("E5 沒有 FAIL 行（崩潰、逾時）→ 不是已知", not kf("test_x.py", [], known))
    check("E6 帶參數的名稱（test_x.py --logic）也對得到", kf("test_x.py --logic", ["FAIL  [A] 鎖螢幕不畫"], known))
    check("E7 每支開真視窗的測試開跑前再看一次鎖螢幕（跑到一半解鎖 → 不開、不算全過）",
          "screen_locked()" in src and '"UNRUN"' in src and 'r[1] == "UNRUN"' in src)


def section_present_rules():
    print("F. 沒鎖螢幕時的真視窗測試：只開在測試用螢幕、不搶焦點、不動游標、不拿走快捷鍵")
    import subprocess

    import ast

    import input_watch as iw

    rect = (-2050, -1091, -610, 1469)  # 直放外接螢幕的範圍
    check("F1 沒有事情 → 沒問題", iw.judge((100, 100), (100, 100), rect, [], []) == [])
    check("F2 使用者自己在主螢幕動滑鼠 → 不算測試的錯", iw.judge((100, 100), (900, 400), rect, [], []) == [])
    check("F3 游標從主螢幕被搬到測試用螢幕 → 失敗", bool(iw.judge((100, 100), (-1800, 0), rect, [], [])))
    ra_src = (ROOT / "tests" / "run_all.py").read_text(encoding="utf-8")
    check("F3d 鎖著開跑的真視窗測試：跑到一半解鎖就停掉（UNRUN，不留在使用者眼前）",
          "stop_if_unlocked" in ra_src and "UNLOCKED_RC" in ra_src and "taskkill" in ra_src)
    fns = [n for n in ast.parse(ra_src).body if (isinstance(n, ast.FunctionDef) and n.name in ("run", "_kill_tree", "locked_main_screen"))
           or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "UNLOCKED_RC" for t in n.targets))]

    class FakeLock:
        locked = True

        def screen_locked(self):
            return self.locked

    fake = FakeLock()
    rn: dict = {"os": os, "subprocess": subprocess, "time": time, "ROOT": ROOT, "locked_sim": fake}
    exec(compile(ast.Module(body=fns, type_ignores=[]), "run_all_run", "exec"), rn)  # noqa: S102 — 自己的檔案
    saved = os.environ.pop("TLT_LOCKED_SCREEN", None)
    try:
        check("F3e 預設：鎖著也開在測試用螢幕，不開在主螢幕", rn["locked_main_screen"]() is False)
        os.environ["TLT_LOCKED_SCREEN"] = "main"
        check("F3f 設了 TLT_LOCKED_SCREEN=main 而且鎖著 → 才開在主螢幕", rn["locked_main_screen"]() is True)
        fake.locked = False
        check("F3g 沒鎖 → 設了也不開在主螢幕", rn["locked_main_screen"]() is False)
        fake.locked = True
    finally:
        os.environ.pop("TLT_LOCKED_SCREEN", None)
        if saved is not None:
            os.environ["TLT_LOCKED_SCREEN"] = saved
    import locked_sim as ls

    class FakePower:
        def __init__(self):
            self.log = []

        def create(self, _reason):
            self.log.append("create")
            return 7

        def set(self, h, kind):
            self.log.append(("set", h, kind))

        def clear(self, h, kind):
            self.log.append(("clear", h, kind))

        def close(self, h):
            self.log.append(("close", h))

    power, nudges = FakePower(), []
    disp = ls.DisplayOn(api=power, locked=fake.screen_locked, nudge=lambda: nudges.append(1))
    fake.locked = False
    check("F3j 沒鎖（有人在用電腦）→ 不送任何輸入、不要求螢幕亮著", disp.wake() is False and not nudges and not power.log)
    fake.locked = True
    disp.wake()
    disp.wake()
    check("F3k 鎖著 → 每支前喚醒螢幕，電源要求只建一次（含螢幕）",
          len(nudges) == 2 and power.log.count("create") == 1 and ("set", 7, 0) in power.log, (nudges, power.log))
    disp.close()
    check("F3l 跑完放掉電源要求", power.log[-1] == ("close", 7) and ("clear", 7, 0) in power.log, power.log)
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    threading.Timer(1.5, lambda: setattr(fake, "locked", False)).start()
    rc, _out, dt = rn["run"](sleeper, timeout=50, stop_if_unlocked=True)
    check("F3h 真的跑一支：中途解鎖 → 幾秒內停掉、回 UNLOCKED_RC", rc == rn["UNLOCKED_RC"] and dt < 10, (rc, dt))
    fake.locked = True
    rc, out, _dt = rn["run"]([sys.executable, "-c", "print('ok')"], timeout=50, stop_if_unlocked=True)
    check("F3i 一直鎖著 → 照常跑完、輸出拿得到", rc == 0 and "ok" in out, (rc, out))
    check("F3b 使用者自己動過滑鼠（GetLastInputInfo 變了）→ 游標移到測試用螢幕不算測試的錯",
          iw.judge((100, 100), (-1800, 0), rect, [], [], user_input=True) == [])
    check("F3c 使用者動過滑鼠，但測試搶了前景 → 還是失敗", bool(iw.judge((1, 1), (1, 1), rect, [7], [], user_input=True)))
    check("F4 測試的行程變成前景 → 失敗", bool(iw.judge((1, 1), (1, 1), rect, [1234], [])))
    check("F5 測試視窗收到 WM_ACTIVATE → 失敗", bool(iw.judge((1, 1), (1, 1), rect, [], ["99 test_x.py hwnd=0x1"])))
    check("F6 沒有測試用螢幕時不看游標位置", iw.judge((100, 100), (-1800, 0), None, [], []) == [])

    src = (ROOT / "tests" / "run_all.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    keep = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name == "lock_only")
            or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("REAL_CURSOR_TESTS", "LOCK_ONLY", "_C_CURSOR_RE")
                                                  for t in n.targets))]
    ns: dict = {"re": __import__("re"), "ROOT": ROOT}
    exec(compile(ast.Module(body=keep, type_ignores=[]), "run_all_part", "exec"), ns)  # noqa: S102 — 自己的檔案
    lo = ns["lock_only"]
    for name in ("test_337.py", "test_339.py", "test_cinema_pin_chip.py"):
        check(f"F7 {name} 用 QWidget 版 QTest.mouseMove（C++ 裡動游標）→ 只在鎖螢幕跑", bool(lo(name)), lo(name))
    for name in ("test_cinema_fade.py", "test_cinema_toolbar_space.py", "test_hotkeys.py"):
        check(f"F8 {name} 只在鎖螢幕跑", bool(lo(name)), lo(name))
    for name in ("test_window_resize.py", "test_334.py", "test_361.py"):
        check(f"F9 {name} 可以在測試用螢幕上跑", lo(name) == "", lo(name))
    check("F10 有人在用電腦時每支真視窗測試前後都檢查（input_watch）", "input_watch.InputWatch(" in src and "打擾使用者" in src)
    check("F10b 沒鎖螢幕預設在測試用螢幕開真視窗，TLT_PRESENT_WINDOWS=0 可退回一個都不開",
          'os.environ.get("TLT_PRESENT_WINDOWS") != "0"' in src and "not PRESENT_WINDOWS" in src)

    # 替身：在子行程裡（像測試行程一樣）裝上，確認 ctypes 呼叫被攔、Qt 的 activate／游標是空的
    code = r"""
import ctypes, os, sys
sys.path.insert(0, sys.argv[1])
import qt_test_screen as q
q.activate()
u = ctypes.windll.user32
print("fg", u.SetForegroundWindow(0), "cur", ctypes.WinDLL("user32.dll").SetCursorPos(1, 1), "kb", u.keybd_event(0, 0, 2, 0),
      "hk", u.RegisterHotKey(None, 1, 0, 0), "type", type(u.SetForegroundWindow).__name__)
u.RegisterHotKey.argtypes = []
print("gdi", type(ctypes.windll.gdi32.GetStockObject).__name__)
from PySide6.QtGui import QCursor, QWindow
from PySide6.QtWidgets import QWidget
print("qt", getattr(QWidget, "_tlt_no_activateWindow", False), getattr(QWindow, "_tlt_no_requestActivate", False),
      getattr(QCursor, "_tlt_no_setPos", False))
"""
    env = dict(os.environ, TLT_SIM_INPUT="1", TLT_TEST_SCREEN="auto", QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", code, str(ROOT / "tests")], capture_output=True, text=True, env=env,
                         encoding="utf-8", errors="replace", timeout=120).stdout
    check("F11 有人在用電腦：ctypes 的 SetForegroundWindow／SetCursorPos／keybd_event 換成替身",
          "fg 1 cur 1 kb 0" in out and "type _Blocked" in out, out.strip()[:200])
    check("F12 RegisterHotKey 換成替身（回報成功、不真的註冊；可以設 argtypes）", "hk 1" in out, out.strip()[:200])
    check("F13 其他 DLL 不受影響", "gdi _FuncPtr" in out, out.strip()[:200])
    check("F14 Qt 的 activateWindow／requestActivate／QCursor.setPos 是空的", "qt True True True" in out, out.strip()[:200])
    env.pop("TLT_SIM_INPUT")
    out = subprocess.run([sys.executable, "-c", code, str(ROOT / "tests")], capture_output=True, text=True, env=env,
                         encoding="utf-8", errors="replace", timeout=120).stdout
    check("F15 螢幕鎖著（沒有 TLT_SIM_INPUT）照舊用真的", "type _FuncPtr" in out and "qt False False False" in out,
          out.strip()[:200])


def section_startup_height():
    print("[G] #97 開窗高度＝存起來的高度（工具列排好後最小高度變小，視窗要回到存的高度）")
    import subprocess

    code = r"""
import os, sys, tempfile, time
from pathlib import Path
os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ["TLT_QUIET_NOTIFY"] = "1"
sys.path.insert(0, sys.argv[1])
from PySide6.QtWidgets import QApplication
import app.config as cfg_mod
d = Path(tempfile.mkdtemp(prefix="tlt373g_")); cfg_mod.USER_DATA_DIR = d; cfg_mod.CONFIG_PATH = d / "config.json"
import app.ui_overlay as uo
app = QApplication([])
def pump(s):
    e = time.monotonic() + s
    while time.monotonic() < e:
        app.processEvents(); time.sleep(0.02)
cfg = cfg_mod.AppConfig(); cfg.config_version = cfg_mod.CONFIG_VERSION; cfg.wizard_done = True; cfg.whats_new_seen = "9.99"
cfg.window_x, cfg.window_y, cfg.window_w, cfg.window_h, cfg.subtitle_mode = 60, 60, 1080, 340, False
engine, bridge = uo.create_overlay_engine(app, cfg)
win = engine.rootObjects()[0]
pump(1.2)
print("OPEN", win.width(), win.height(), win.property("minWinH"), flush=True)
bridge.toggleSubtitleMode(); pump(0.6); bridge.toggleSubtitleMode(); pump(0.6)
bridge._flush_geometry() if hasattr(bridge, "_flush_geometry") else None
print("BACK", win.height(), bridge._cfg.window_h, flush=True)
win.setHeight(520); pump(0.3)
print("USER", win.height(), win.property("_restoreH"), flush=True)
bridge.cleanup(); win.hide(); pump(0.2)
"""
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", code, str(ROOT)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    vals = {}
    for line in r.stdout.splitlines():
        parts = line.split()
        if parts and parts[0] in ("OPEN", "BACK", "USER"):
            vals[parts[0]] = parts[1:]
    o = vals.get("OPEN")
    check("G1 開窗：存 340 高就開 340 高（工具列排好後）", o is not None and int(float(o[1])) == 340 and int(float(o[2])) < 340,
          (o, r.stderr[-300:]))
    b = vals.get("BACK")
    check("G2 切電影模式再切回：高度還是 340，存回設定的也是 340", b is not None and int(float(b[0])) == 340 and int(b[1]) == 340, b)
    u = vals.get("USER")
    check("G3 使用者自己改高度後不再拉回存的高度", u is not None and int(float(u[0])) == 520 and int(u[1]) == 0, u)


def section_listening_guard():
    print("[H] #98 已安裝的 TLT 正在監聽時，測試不動音訊裝置、不播測試音")
    import listening_guard as lg

    tlt = (100, 1, "EvoInterpreter.exe")
    other = (200, 1, "chrome.exe")
    why = lg.tlt_listening
    check("H1 TLT 正在監聽（active 工作階段）→ 有原因", "正在監聽" in why(lambda: [tlt, other], lambda: {100, 200}))
    check("H2 TLT 開著、沒在監聽（別的程式在播）→ 可以跑", why(lambda: [tlt, other], lambda: {200}) == "")
    check("H3 TLT 沒開 → 可以跑", why(lambda: [other], lambda: {200}) == "")
    check("H4 Teams 專屬音訊（TLT 底下的 TeamsAudioCapture）→ 也算監聽",
          "正在監聽" in why(lambda: [tlt, (101, 100, "TeamsAudioCapture.exe")], lambda: set()))
    check("H5 別人的 TeamsAudioCapture（測試自己開的）不算", why(lambda: [tlt, (101, 300, "TeamsAudioCapture.exe")], lambda: set()) == "")

    def boom():
        raise OSError("COM")

    check("H6 TLT 開著但查不到 → 當成正在監聽（不冒險）", why(lambda: [tlt], boom) != "" and why(boom, lambda: set()) != "")
    ran = []
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        did = lg.run_hardware(lambda: ran.append(1), why=lambda: "已安裝的 TLT 正在監聽")
    check("H7 正在監聽 → 實機段一步都沒跑，輸出寫原因（run_all 讀得到）",
          not did and not ran and lg.skipped_reason("PASS x\n" + buf.getvalue()) == "已安裝的 TLT 正在監聽", buf.getvalue())
    check("H8 沒在監聽 → 照常跑", lg.run_hardware(lambda: ran.append(1), why=lambda: "") and ran == [1])
    # 會切換播放裝置、播測試音的測試都要從 run_hardware 走（新加的也要）
    bad = []
    for p in sorted((ROOT / "tests").glob("test_*.py")):
        src = p.read_text(encoding="utf-8")
        if p.name != "test_373.py" and ("PlaySound(" in src or "policy.set_default(" in src):
            direct = [ln for ln in src.splitlines() if ln.strip().startswith("hardware_tests()")]
            if "listening_guard.run_hardware(" not in src or direct:
                bad.append(p.name)
    check("H9 每一支會切換裝置或播測試音的測試都有這個保護", not bad, bad)
    # #101：測試寫了不存在的翻譯引擎名稱 → 程式當成自訂伺服器去連本機 1234 埠，結果變成看 LM Studio 有沒有開
    from app import config, translator

    valid = set(config.PROVIDER_PRESETS) | set(translator.FREE_PROVIDERS)
    rx = re.compile(r"""translator_provider["']?\s*[:=]+\s*["'](\w+)["']""")
    bad = [(p.name, m) for p in sorted((ROOT / "tests").glob("*.py")) for m in rx.findall(p.read_text(encoding="utf-8")) if m not in valid]
    check("H10 測試裡的翻譯引擎名稱都是真的有的", not bad, bad)


def main() -> int:
    for fn in (section_chat_titles, section_media_titles, section_i18n, section_mic_confirm, section_known_failures,
               section_present_rules, section_startup_height, section_listening_guard):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(f"{fn.__name__} ran without exceptions", False, repr(exc))
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_373_CHECKS_FAILED")
        return 1
    print("ALL_373_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
