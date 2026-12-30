"""#106 真實 Teams 會議抓不到講者名字（2026-12-23，3.75.1）。

現場查到三件事：
1. 這次啟動的監看執行緒 UI Automation 沒開成（open() 的結果沒人看、失敗不記錄也不重試），整場只看視窗標題，字幕一次都沒讀；
2. 字幕文字在字幕區下第 4 層，每輪 0.25 秒的走訪預算在忙碌的程序裡走不到（每個節點 4–6 次跨行程呼叫、每次還要搶 GIL）；
3. 使用者沒開麥克風，Windows 沒記到 Teams 用麥克風 → 不算通話中，停在聊天頁的 Teams 主視窗一被點到前面就搶走會議視窗。

A. UI Automation 開不成：open() 記步驟與錯誤碼、可以重試；監看迴圈遞增間隔重試、失敗記 WARNING、成功記一行
B. 忙碌時照樣讀得到字幕：子行程開一個「Teams 會議視窗」（真的跨行程 UIA），本行程 2 條忙碌執行緒搶 GIL，每輪都要拿到全部配對；
   視窗裡跟真的會議一樣，先有「Participants」「Live captions」按鈕、後面才是面板（#132，v4.0.9）
C. 字幕有在變的 Teams 視窗算開會中（不靠麥克風）；殘留、沒在變的字幕面板不算；在看影片時不搶；找過沒字幕的視窗讓同程式其他視窗先試
D. 每場會議一行健康紀錄（只有數字，U15），讀不到名字時看得出卡在哪一步
E. 整條路：監看執行緒（UIA 前兩次開不成）→ 真實面板結構（tests/fixtures/teams_caption_panel_106.json，脫敏）→ 配對 → 講者綁上名字
F. 字幕比定稿晚到（現場 90 秒：32 句裡 6 句的字幕在定稿後 0.9–3.9 秒才出現）：定稿當下沒配到的句子，5 秒內用監看的新快照補配一次；
   門檻和領先差距不放寬、手動命名不覆蓋、兩人都像不補、超過 5 秒不補、停止或換來源就清掉；畫面（改名訊號）和逐字稿（speaker 事件）一致

執行：.venv\\Scripts\\python.exe tests\\test_names_106.py（B 會開一個真視窗：run_all 會放到測試用螢幕、不搶焦點；沒有測試螢幕就略過 B）
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from app import uia_speakers as us  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "teams_caption_panel_106.json"
FAILS: list = []
PASSES = 0
SKIPS: list = []


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}  -> {detail}"[:700])


class LogTap(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines: list = []

    def emit(self, rec):
        self.lines.append((rec.levelno, rec.getMessage()))

    def __enter__(self):
        self._old = us._log.level
        us._log.setLevel(logging.DEBUG)
        us._log.addHandler(self)
        return self

    def __exit__(self, *a):
        us._log.removeHandler(self)
        us._log.setLevel(self._old)


# ---------------------------------------------------------------- 真實面板結構（脫敏）→ 測試用節點
NAMES = ["Alex Chen", "Mia Wang"]
SENTENCES = ["我們今天先確認第二季的出貨時程", "上週的測試報告已經放到共用資料夾", "客戶希望下個月就能看到新版本",
             "這個問題要跟供應商再確認一次", "我建議先把預算表更新再開會", "麥克風的回音問題已經改善很多",
             "業務那邊需要更完整的比較資料", "下週三下午我們再約一次討論", "價格的部分還要等老闆決定",
             "展覽的攤位設計今天會定案", "韌體更新之後連線就穩定了", "訓練教材需要翻成英文版本",
             "這週的工作進度大概完成八成", "我們可以先做一個小規模的試用", "報價單今天下班前會寄出",
             "請大家會後把意見寫在文件上", "新進同事下週一開始報到", "倉庫的庫存數字要重新盤點",
             "網站的產品頁面已經更新完成", "明天早上九點準時開始"]


def fixture_nodes():
    """回傳 (nodes, 名字順序)：結構照現場（深度、種類、識別碼形狀、在哪個區），內容換成假的名字與句子。"""
    d = json.loads(FIXTURE.read_text(encoding="utf-8"))
    ct_of = {"Text": 50020, "Button": 50000, "Group": 50026, "ListItem": 50007, "List": 50008, "TreeItem": 50024}
    nodes, said, k, s_i = [], [], 0, 0
    import re

    for n in d["nodes"]:
        name = n["name"]
        if n["cap"] and n["d"] >= 3 and n["ct"] == "Text":
            if re.fullmatch(r"a(?: a)*", name):  # 脫敏後的拉丁名字
                name = NAMES[k % 2]
                said.append(name)
                k += 1
            else:
                name = SENTENCES[s_i % len(SENTENCES)]
                s_i += 1
        elif n["cap"] and name in ("字×6", "字×4") and n["ct"] in ("Group", "Text", "Button"):
            # 現場這幾個是字幕區自己的標題（6 字「即時輔助字幕」、4 字「即時字幕」：現場解析時它們沒有被當成名字，
            # 唯一的可能就是 _CAPTION_CONTAINER_RE 整句符合）
            name = "即時輔助字幕" if name == "字×6" else "即時字幕"
        elif "a" in name or "字" in name:
            name = "字幕設定" if n["ct"] == "Button" else "會議選項"
        nodes.append(us.UiaNodeInfo(depth=n["d"], control_type=ct_of.get(n["ct"], 50026), name=name,
                                    automation_id=n["aid"], item_status="", in_caption_zone=n["cap"], in_roster_zone=n["ros"]))
    return nodes, said, d


# ---------------------------------------------------------------- A
class FailingOle:
    """open() 用的 ole32 替身：建立 CUIAutomation 回錯誤碼（REGDB_E_CLASSNOTREG），其餘交給真的 ole32。"""

    def __init__(self, real):
        self.real = real

    def CoInitializeEx(self, *a):
        return self.real.CoInitializeEx(*a)

    def CoUninitialize(self):
        return self.real.CoUninitialize()

    def CoCreateInstance(self, clsid, *a):
        import ctypes

        if bytes(ctypes.cast(clsid, ctypes.POINTER(us._GUID)).contents) == bytes(us._CLSID_CUI_AUTOMATION):
            return -2147221164  # 0x80040154
        return self.real.CoCreateInstance(clsid, *a)


def section_a():
    print("A. UI Automation 開不成：記下哪一步與錯誤碼、會重試、成功記一行")
    real = us.ole32
    sc = us._UiaScanner()
    us.ole32 = FailingOle(real)
    try:
        ok1 = sc.open()
    finally:
        us.ole32 = real
    check("A1 建立 UI Automation 失敗：open() 回 False", ok1 is False, ok1)
    check("A1 失敗原因寫出步驟與錯誤碼", getattr(sc, "open_error", "") == "create 0x80040154", getattr(sc, "open_error", None))
    check("A1 失敗時不算可用（不會之後每輪只看標題卻當成好的）", hasattr(sc, "ready") and not sc.ready())
    ok2 = sc.open()
    check("A2 同一個掃描器再開一次就成功（重試有用）", ok2 is True and sc.ready(), (ok2, getattr(sc, "open_error", None)))
    sc.close()

    # A3 監看迴圈：前兩次開不成 → 兩行 WARNING（遞增間隔）→ 成功一行 INFO → 之後照常讀字幕
    class FlakyScanner:
        opens = 0

        def __init__(self):
            self._ok = False
            self.open_tries = 0
            self.open_error = ""
            self.cached_reads = self.walk_fallbacks = 0
            self._zones, self._discover = {}, {}

        def ready(self):
            return self._ok

        def open(self):
            FlakyScanner.opens += 1
            self.open_tries += 1
            self._ok = self.open_tries >= 3
            self.open_error = "" if self._ok else "walker 0x80004005"
            return self._ok

        def close(self):
            pass

    polled = []
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    mon._scanner_factory = FlakyScanner
    mon._start_mic_watch = lambda: None

    def fake_poll(scanner):
        polled.append(scanner.ready())
        return us.UiaSpeakerSnapshot(timestamp=time.time(), app_name="Teams", source_kind="meeting",
                                     caption_pairs=[("Alex Chen", "我們今天先確認出貨時程")] if scanner.ready() else [])

    mon._poll_windows = fake_poll
    old_retry = getattr(us, "UIA_OPEN_RETRY_S", None)
    us.UIA_OPEN_RETRY_S = (0.15, 0.3, 5.0)
    with LogTap() as tap:
        mon.set_active_mode(True) if hasattr(mon, "set_active_mode") else None
        mon._active_mode = True
        mon.start()
        end = time.time() + 6
        while time.time() < end and not (polled and polled[-1]):
            time.sleep(0.05)
        time.sleep(0.5)
        mon.stop()
    if old_retry is not None:
        us.UIA_OPEN_RETRY_S = old_retry
    warns = [m for lv, m in tap.lines if lv == logging.WARNING and "UI Automation could not start" in m]
    infos = [m for lv, m in tap.lines if lv == logging.INFO and "UI Automation ready" in m]
    check("A3 開不成的兩次各記一行 WARNING", len(warns) == 2, tap.lines[-6:])
    check("A3 WARNING 寫出第幾次、步驟與錯誤碼、多久後重試", bool(warns) and "attempt 1" in warns[0] and "walker 0x80004005" in warns[0]
          and "retrying in" in warns[0], warns[:1])
    check("A3 成功記一行（第 3 次）", len(infos) == 1 and "attempt 3" in infos[0], infos)
    check("A3 第一次失敗後不是每輪都重開（遞增間隔，不是輪詢 COM 初始化）", FlakyScanner.opens == 3, FlakyScanner.opens)
    check("A3 開成之後照常讀字幕、配得到名字", polled and polled[-1] is True
          and mon.match_speaker_for_window(time.time() - 2, time.time(), "我們今天先確認出貨時程")[0] == "Alex Chen", polled[-5:])
    st = mon.uia_status() if hasattr(mon, "uia_status") else {}
    check("A4 狀態看得到：可用、試了幾次", st.get("ready") is True and st.get("tries") == 3, st)


# ---------------------------------------------------------------- B（真的跨行程 UIA）
PROVIDER = r'''
import os, sys
os.environ.setdefault("QT_ACCESSIBILITY", "1")
from PySide6.QtWidgets import QApplication, QFrame, QGroupBox, QLabel, QPushButton, QVBoxLayout, QWidget
from PySide6.QtCore import QTimer
app = QApplication(sys.argv)
w = QWidget(); w.setWindowTitle("Weekly Sync | Microsoft Teams"); lay = QVBoxLayout(w)
for text in ("Participants", "Live captions"):  # 會議工具列的按鈕排在面板前面（#132：以前按鈕被當成字幕區）
    b = QPushButton(text); b.setAccessibleName(text); lay.addWidget(b)
cap = QGroupBox("Live captions"); cur = QVBoxLayout(cap)
for _ in range(2):  # 字幕文字在字幕區下第 4 層（跟現場一樣）
    f = QFrame(); cur.addWidget(f); cur = QVBoxLayout(f)
NAMES = %r; SENT = %r
for i in range(12):
    item = QFrame(); il = QVBoxLayout(item)
    il.addWidget(QLabel(NAMES[i %% 2])); il.addWidget(QLabel(SENT[i]))
    cur.addWidget(item)
lay.addWidget(cap)
ros = QGroupBox("Participants"); rl = QVBoxLayout(ros)
for n in NAMES: rl.addWidget(QLabel(n))
lay.addWidget(ros)
w.resize(700, 900); w.show()
def ready():
    print("READY", int(w.winId()), flush=True)
QTimer.singleShot(300, ready)
import threading
threading.Thread(target=lambda: (sys.stdin.read(), app.quit()), daemon=True).start()
app.exec()
''' % (NAMES, SENTENCES[:12])


def section_b():
    print("B. 忙碌的程序裡照樣讀得到字幕（真的跨行程 UI Automation）")
    try:
        sys.path.insert(0, str(ROOT / "tests"))
        import qt_test_screen as q

        target, why = q.find_target(os.environ.get("TLT_TEST_SCREEN"))
    except Exception as exc:  # noqa: BLE001
        target, why = None, f"{type(exc).__name__}"
    if target is None or os.environ.get("TLT_TEST_SCREEN", "").lower() == "off":
        SKIPS.append(f"B 沒有測試用螢幕（{why}），不開真視窗")
        print(f"  SKIP  B：沒有測試用螢幕（{why}）")
        return
    env = dict(os.environ, TLT_TEST_SCREEN=os.environ.get("TLT_TEST_SCREEN") or "auto", QT_ACCESSIBILITY="1")
    env.setdefault("TLT_SIM_INPUT", "1")  # 不搶焦點、不動游標
    pyfile = ROOT / "tests" / "_names_106_provider.py"
    pyfile.write_text(PROVIDER, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(pyfile)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
                            text=True, creationflags=0)
    try:
        line = ""
        end = time.time() + 30
        while time.time() < end and not line.startswith("READY"):
            line = proc.stdout.readline().strip()
        if not line.startswith("READY"):
            check("B0 子行程視窗開好", False, line)
            return
        hwnd = int(line.split()[1])
        sc = us._UiaScanner()
        sc.open()
        title = "Weekly Sync | Microsoft Teams"

        # #132：真的會議視窗很大，一輪只走得到一部分（現場第一輪走完按鈕就停）→ 這裡每輪只走一個節點，順序就不靠運氣
        slow = us._UiaScanner()
        slow.open()
        walk = slow._walk
        slow._walk = lambda q, n, *a, **k: walk(q, 1 if k.get("keep_queue") else n, *a, **k)
        got = 0
        for _ in range(40):
            got = len(slow.scan_window(hwnd, title, "Teams", source_kind="meeting", pid=proc.pid, process_name="ms-teams.exe",
                                       max_nodes=850, use_zone_cache=True).caption_pairs)
            if got == 12:
                break
        slow.close()
        check("B0 字幕按鈕排在面板前面：不會停在按鈕，照樣找到面板（#132）", got == 12, got)

        def poll():
            t = time.perf_counter()
            snap = sc.scan_window(hwnd, title, "Teams", source_kind="meeting", pid=proc.pid, process_name="ms-teams.exe",
                                  max_nodes=850, use_zone_cache=True)
            return time.perf_counter() - t, len(snap.caption_pairs)

        for _ in range(40):  # 探索（跟現場一樣可能要好幾輪）
            dt, n = poll()
            if n == 12:
                break
        idle = [poll() for _ in range(8)]
        stop = threading.Event()

        def burn():
            x = 0
            while not stop.is_set():
                x += 1

        th = [threading.Thread(target=burn, daemon=True) for _ in range(2)]
        for t in th:
            t.start()
        try:
            busy = [poll() for _ in range(8)]
        finally:
            stop.set()
        sc.close()
        print(f"  info  閒置 每輪秒數/配對 {[(round(a, 3), b) for a, b in idle]}")
        print(f"  info  忙碌 每輪秒數/配對 {[(round(a, 3), b) for a, b in busy]}")
        check("B1 閒置：每輪都拿到全部 12 組配對", all(b == 12 for _a, b in idle), idle)
        check("B2 忙碌（2 條執行緒搶 GIL）：每輪都拿到全部 12 組配對", all(b == 12 for _a, b in busy), busy)
        med = sorted(a for a, _b in busy)[len(busy) // 2]
        check("B3 忙碌時每輪中位數不超過 0.4 秒（不拖慢輪詢）", med <= 0.4, med)
        check("B4 字幕容器用一次讀完的讀法（不是逐節點走訪）", getattr(sc, "cached_reads", 0) > 0, getattr(sc, "cached_reads", None))
    finally:
        try:
            proc.stdin.close()
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()
        pyfile.unlink(missing_ok=True)


# ---------------------------------------------------------------- C
CHAT_HWND, MEET_HWND, VIDEO_HWND, TEAMS_PID, VIDEO_PID = 101, 102, 103, 5000, 6000
CHAT_TITLE = "聊天 | Mia Wang | Contoso | user@example.com | Microsoft Teams"
MEET_TITLE = "Weekly Sync | Contoso | user@example.com | Microsoft Teams"


def pick(mon, wins, fg, peaks):
    orig = us._enumerate_desktop_windows, us._foreground_hwnd
    us._enumerate_desktop_windows = lambda _pid, include_minimized=False, snapshot=None: wins
    us._foreground_hwnd = lambda: fg
    try:
        return mon._select_target_window(peaks, snapshot=[], zone_hwnds=set())
    finally:
        us._enumerate_desktop_windows, us._foreground_hwnd = orig


class ZoneScanner:
    def __init__(self, zones):
        self._zones, self._discover = zones, {}


def section_c():
    print("C. 字幕有在變的 Teams 視窗算開會中（Windows 沒記到 Teams 用麥克風時）")
    teams = [(CHAT_HWND, TEAMS_PID, TEAMS_PID, "ms-teams.exe", CHAT_TITLE, "w"),
             (MEET_HWND, TEAMS_PID, TEAMS_PID, "ms-teams.exe", MEET_TITLE, "w")]
    peaks = {TEAMS_PID: 0.2}
    pairs1 = [("Alex Chen", "我們今天先確認出貨時程")]
    pairs2 = pairs1 + [("Mia Wang", "上週的測試報告已經放到共用資料夾")]
    note = getattr(us.ChatAppSpeakerMonitor, "_note_meeting_scan", None)

    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    base = pick(mon, teams, CHAT_HWND, peaks)
    check("C0（重現）不在通話中、主視窗在前面：3.75.1 挑到聊天頁的主視窗", base and base[0] == CHAT_HWND, base)

    sc = ZoneScanner({MEET_HWND: {"title": MEET_TITLE, "t": 0, "elems": [(None, True, False)]}})
    if note:
        for pairs in (pairs1, pairs2):
            note(mon, sc, MEET_HWND, MEET_TITLE, "Teams", us.UiaSpeakerSnapshot(timestamp=time.time(), caption_pairs=pairs))
    got = pick(mon, teams, CHAT_HWND, peaks)
    check("C1 會議視窗的字幕有在變：就算主視窗在前面也挑會議視窗", got and got[0] == MEET_HWND, got)

    mon2 = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    if note:
        for _ in range(3):  # 同一份字幕看了三次（殘留、沒在更新）
            note(mon2, sc, MEET_HWND, MEET_TITLE, "Teams", us.UiaSpeakerSnapshot(timestamp=time.time(), caption_pairs=pairs2))
    got = pick(mon2, teams, CHAT_HWND, peaks)
    check("C2 字幕面板開著但沒在變（殘留）：不算開會中，照 3.75.1 的規則", got and got[0] == CHAT_HWND, got)

    video = [(VIDEO_HWND, VIDEO_PID, VIDEO_PID, "chrome.exe", "Product launch video - YouTube - Google Chrome", "w")] + teams
    got = pick(mon2, video, VIDEO_HWND, {VIDEO_PID: 0.3})
    check("C3 在看影片、Teams 字幕沒在變：挑影片（不搶）", got and got[0] == VIDEO_HWND, got)
    old_live = dict(getattr(mon, "_caption_live", {}))
    if hasattr(mon, "_caption_live"):
        mon._caption_live = {MEET_HWND: time.monotonic() - us.CAPTION_LIVE_S - 1}
    got = pick(mon, teams, CHAT_HWND, peaks)
    check("C4 字幕超過 CAPTION_LIVE_S 沒變：優先權消失", got and got[0] == CHAT_HWND, got)
    if hasattr(mon, "_caption_live"):
        mon._caption_live = old_live

    # C5 主視窗（聊天頁）找過、沒有字幕區 → 同一個 Teams 的會議視窗先試（不然會議視窗永遠輪不到）
    mon3 = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    sc3 = ZoneScanner({CHAT_HWND: {"title": CHAT_TITLE, "t": 0, "elems": [(None, False, True)]}})
    if note:
        note(mon3, sc3, CHAT_HWND, CHAT_TITLE, "Teams", us.UiaSpeakerSnapshot(timestamp=time.time()))
    got = pick(mon3, teams, CHAT_HWND, peaks)
    check("C5 主視窗找過沒有字幕區：下一輪改試會議視窗", got and got[0] == MEET_HWND, got)
    got = pick(mon3, [teams[0]], CHAT_HWND, peaks)
    check("C6 只有主視窗一個 Teams 視窗：照樣挑它（不會因為沒字幕就不看 Teams）", got and got[0] == CHAT_HWND, got)
    sc3._discover = {CHAT_HWND: {}}
    mon4 = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    if note:
        note(mon4, sc3, CHAT_HWND, CHAT_TITLE, "Teams", us.UiaSpeakerSnapshot(timestamp=time.time()))
    got = pick(mon4, teams, CHAT_HWND, peaks)
    check("C7 還在探索中：不先下結論（照舊挑主視窗）", got and got[0] == CHAT_HWND, got)

    mon5 = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    mon5._in_call = True
    got = pick(mon5, teams, CHAT_HWND, peaks)
    check("C8 #87 通話中照舊：會議視窗優先", got and got[0] == MEET_HWND, got)


# ---------------------------------------------------------------- D
def section_d():
    print("D. 每場會議一行健康紀錄（只有數字）")
    from app.pipeline import TranslationPipeline as TP

    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    now = time.time()
    with mon._lock:
        mon._history.append(us.UiaSpeakerSnapshot(timestamp=now, app_name="Teams", source_kind="meeting", window_title=MEET_TITLE,
                                                  caption_pairs=[("Alex Chen", "我們今天先確認第二季的出貨時程")]))
    note = getattr(mon, "note_final_match", None)
    for text in ("我們今天先確認第二季的出貨時程", "完全不相干的一句話在這裡", "好"):
        mon.match_speaker_for_window(now - 1, now, text)
        if note:
            note()
    mon.match_speaker_for_window(now - 1, now, "完全不相干的一句話在這裡")  # 預覽（沒呼叫 note）：不算
    with mon._lock:
        mon._history.clear()
        mon._latest = us.UiaSpeakerSnapshot(timestamp=0.0)
    mon.match_speaker_for_window(now - 100, now - 99, "沒有任何快照的一句")
    if note:
        note()

    class Dummy:
        _meeting_matches = {"live_captions": 1, "none": 3}
        _uia_monitor = mon

    with LogTap() as _tap:
        pass
    import app.pipeline as pl

    seen = []
    h = logging.Handler()
    h.emit = lambda rec: seen.append(rec.getMessage())
    pl._log.addHandler(h)
    old = pl._log.level
    pl._log.setLevel(logging.INFO)
    try:
        TP._log_meeting_matches(Dummy())
    finally:
        pl._log.removeHandler(h)
        pl._log.setLevel(old)
    line = next((m for m in seen if m.startswith("Speaker name health:")), "")
    print(f"  info  {line}")
    check("D1 停止／離開會議時記一行健康紀錄", bool(line), seen)
    check("D2 看得出每句停在哪一步：配到 1、低於門檻 1、字太少 1、沒有快照 1",
          all(x in line for x in ("caption=1", "caption_below_min=1", "no_text=1", "no_snapshot=1")), line)
    check("D3 寫出 UI Automation 開成沒、讀到幾次字幕", "uia_ready=" in line and "caption_polls=" in line and "pairs_max=" in line, line)
    check("D4 不含名字、字幕內容、視窗標題（U15）", not any(x in line for x in ("Alex", "出貨", "Weekly", "Contoso", "Teams |")), line)
    check("D5 記完歸零（下一場重新算）", (mon.take_health_line() if hasattr(mon, "take_health_line") else "x") == "")


# ---------------------------------------------------------------- E
def section_e():
    print("E. 整條路：監看執行緒 → 真實面板結構 → 配對 → 講者綁上名字")
    from app.speaker_id import SpeakerRegistry

    nodes, said, d = fixture_nodes()
    snap0 = us.parse_uia_observations("Weekly Sync | Contoso | user@example.com | Microsoft Teams", "Teams", nodes)
    check("E0 真實面板結構：每個名字都配到它下一行的字幕（不錯位）",
          [p[0] for p in snap0.caption_pairs] == said and [p[1] for p in snap0.caption_pairs] == SENTENCES[:len(said)] + SENTENCES[:max(0, len(said) - len(SENTENCES))],
          snap0.caption_pairs[:3])
    check("E0 配對數不少於現場讀到的", len(snap0.caption_pairs) >= d["live_caption_pairs"], (len(snap0.caption_pairs), d["live_caption_pairs"]))

    class FixtureScanner:
        """前兩次開不成；開成之後，會議視窗回傳真實面板結構（內容換成假的）。"""

        def __init__(self):
            self.n = 0
            self.open_tries = 0
            self.open_error = ""
            self.cached_reads = self.walk_fallbacks = 0
            self._zones = {MEET_HWND: {"title": MEET_TITLE, "t": 0, "elems": [(None, True, False)]}}
            self._discover = {}

        def ready(self):
            return self.n >= 3

        def open(self):
            self.n += 1
            self.open_tries += 1
            self.open_error = "" if self.ready() else "create 0x80040154"
            return self.ready()

        def close(self):
            pass

        def _prune_closed_windows(self):
            pass

        def get_active_audio_peaks(self, snapshot=None):
            return {TEAMS_PID: 0.2}

        def scan_window(self, hwnd, title, app_name, **kw):
            if not self.ready():
                return us.parse_uia_observations(title, app_name, [], source_kind="meeting", hwnd=hwnd)
            self.cached_reads += 1
            return us.parse_uia_observations(title, app_name, nodes, source_kind="meeting", hwnd=hwnd)

    wins = [(CHAT_HWND, TEAMS_PID, TEAMS_PID, "ms-teams.exe", CHAT_TITLE, "w"),
            (MEET_HWND, TEAMS_PID, TEAMS_PID, "ms-teams.exe", MEET_TITLE, "w")]
    orig = us._enumerate_desktop_windows, us._foreground_hwnd, us._snapshot_processes
    us._enumerate_desktop_windows = lambda _pid, include_minimized=False, snapshot=None: wins
    us._foreground_hwnd = lambda: MEET_HWND
    us._snapshot_processes = lambda: []
    old_retry = getattr(us, "UIA_OPEN_RETRY_S", None)
    us.UIA_OPEN_RETRY_S = (0.1, 0.2)
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    mon._scanner_factory = FixtureScanner
    mon._start_mic_watch = lambda: None
    mon._active_mode = True
    try:
        mon.start()
        end = time.time() + 6
        while time.time() < end:
            with mon._lock:
                got = bool(mon._latest.caption_pairs)
            if got:
                break
            time.sleep(0.05)
        time.sleep(0.5)
        reg = SpeakerRegistry(type("NoEnc", (), {"embed": lambda self, a: None})())
        rng = np.random.default_rng(106)
        voices = {n: (lambda v: v / np.linalg.norm(v))(rng.standard_normal(192)) for n in NAMES}
        shown = []
        t = time.time()
        for i, name in enumerate(said[:8]):
            text = SENTENCES[i]  # 第 i 句字幕的講者是 said[i]
            nm, src, kind, _ = mon.match_speaker_for_window(t - 2, t, asr_text=text)
            sid, disp, _c, _new = reg.identify_utterance(np.zeros(16000 * 3, dtype=np.float32), "system_loopback",
                                                         uia_name=nm, uia_source=src, source_kind=kind,
                                                         emb_hint=voices[name])
            mon.note_final_match() if hasattr(mon, "note_final_match") else None
            shown.append((name, disp, src))
        print(f"  info  {[(a, b) for a, b, _s in shown]}")
        check("E1 每句都從即時字幕配到", all(s == "live_captions" for _a, _b, s in shown), shown)
        check("E2 畫面上的講者名字就是字幕上的名字（不是語者N）", all(a == b for a, b, _s in shown), shown)
        line = mon.take_health_line() if hasattr(mon, "take_health_line") else ""
        check("E3 健康紀錄：UI Automation 試了 3 次後可用、8 句都配到", "uia_ready=True open_tries=3" in line and "caption=8" in line, line)
    finally:
        mon.stop()
        us._enumerate_desktop_windows, us._foreground_hwnd, us._snapshot_processes = orig
        if old_retry is not None:
            us.UIA_OPEN_RETRY_S = old_retry


# ---------------------------------------------------------------- F
LATE = {  # 講者聲音代號 → (字幕上的名字們, 句子, 字幕在定稿後幾秒出現)
    "A": (["Alex Chen"], "我們下週先把測試報告寄給客戶確認", 4.0),
    "B": (["Mia Wang"], "預算的部分我這邊再跟財務確認一次", 2.0),
    "C": (["Alex Chen", "Mia Wang"], "這個問題我們明天開會再一起討論", 3.0),
    "D": (["Ben Lee"], "樣品應該可以在月底之前送到台北", 7.0),
    "E": (["Ken Wu"], "請大家會後把意見填在共用文件裡", 1.0),
}


class Sig:
    def __init__(self):
        self.calls = []

    def emit(self, *a):
        self.calls.append((time.time(), a))


def section_f():
    print("F. 字幕晚到：定稿後 5 秒內補配講者名字")
    import types

    import app.pipeline as pl
    from app.pipeline import TranslationPipeline as TP
    from app.speaker_id import SpeakerRegistry

    noop = lambda *a, **k: None  # noqa: E731  1c56568／32c25fb 沒有補配：照樣跑完，該失敗的檢查就失敗
    names = ("_queue_late_name", "_late_name_check", "_apply_late_name", "_clear_late_names")
    Pipe = type("LatePipe", (), {n: getattr(TP, n, noop) for n in names} | {
        "_emit_speaker_merges": TP._emit_speaker_merges, "_record_speaker_event": TP._record_speaker_event})
    tmp = Path(os.environ.get("TEMP", ".")) / f"tlt_names106_{os.getpid()}.jsonl"
    tmp.write_text("", encoding="utf-8")

    base = {"t": None}
    opener = ("Alex Chen", "大家好我們開始今天的會議")

    def pairs_now():
        out = [opener]
        if base["t"] is not None:
            el = time.time() - base["t"]
            for key in sorted(LATE, key=lambda k: LATE[k][2]):
                who, text, at = LATE[key]
                if key == "E":
                    if base.get("e") is not None and time.time() - base["e"] >= at:
                        out += [(w, text) for w in who]
                elif el >= at:
                    out += [(w, text) for w in who]
        return out[-12:]

    class LiveScanner:
        def __init__(self):
            self.open_tries, self.open_error, self.cached_reads, self.walk_fallbacks = 1, "", 0, 0
            self._zones = {MEET_HWND: {"title": MEET_TITLE, "t": 0, "elems": [(None, True, False)]}}
            self._discover = {}
            self.polls = 0

        def ready(self):
            return True

        def open(self):
            return True

        def close(self):
            pass

        def _prune_closed_windows(self):
            pass

        def get_active_audio_peaks(self, snapshot=None):
            return {TEAMS_PID: 0.2}

        def scan_window(self, hwnd, title, app_name, **kw):
            self.polls += 1
            self.cached_reads += 1
            return us.UiaSpeakerSnapshot(timestamp=time.time(), app_name="Teams", window_title=title, source_kind="meeting",
                                         hwnd=hwnd, pid=TEAMS_PID, caption_pairs=pairs_now())

    wins = [(MEET_HWND, TEAMS_PID, TEAMS_PID, "ms-teams.exe", MEET_TITLE, "w")]
    orig = us._enumerate_desktop_windows, us._foreground_hwnd, us._snapshot_processes
    us._enumerate_desktop_windows = lambda _pid, include_minimized=False, snapshot=None: wins
    us._foreground_hwnd = lambda: MEET_HWND
    us._snapshot_processes = lambda: []
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    scanners = []
    mon._scanner_factory = lambda: scanners.append(LiveScanner()) or scanners[-1]
    mon._start_mic_watch = lambda: None
    mon._active_mode = True
    reg = SpeakerRegistry(type("NoEnc", (), {"embed": lambda self, a: None})())
    pipe = Pipe()
    pipe._uia_monitor, pipe._speaker_registry = mon, reg
    pipe._late_names, pipe._late_lock, pipe._jsonl_lock = [], threading.Lock(), threading.Lock()
    pipe.speaker_renamed, pipe.speakers_changed, pipe.speakers_merged = Sig(), Sig(), Sig()
    pipe._session_jsonl, pipe._cfg = tmp, types.SimpleNamespace(auto_save_transcript=True)
    mon.on_poll = getattr(pipe, "_late_name_check", None) if hasattr(TP, "_late_name_check") else None
    rng = np.random.default_rng(1062)
    voice = {k: (lambda v: v / np.linalg.norm(v))(rng.standard_normal(192)) for k in LATE}
    sid = {}
    try:
        mon.start()
        end = time.time() + 6
        while time.time() < end and not mon._latest.caption_pairs:
            time.sleep(0.05)
        t0 = time.time()
        base["t"] = t0
        q_cost = []
        for key in "ABCD":
            _who, text, _at = LATE[key]
            nm, src, kind, _ = mon.match_speaker_for_window(t0 - 2.0, t0, asr_text=text)
            s_id, _disp, _c, _new = reg.identify_utterance(np.zeros(16000 * 2, dtype=np.float32), "system_loopback",
                                                           uia_name=nm, uia_source=src, source_kind=kind, emb_hint=voice[key])
            sid[key] = s_id
            if key == "B":
                reg.assign_custom_name(s_id, "王經理")  # 使用者手動命名過
            q0 = time.perf_counter()
            pipe._queue_late_name(types.SimpleNamespace(t_start=t0 - 2.0, t_end=t0), s_id, text)
            q_cost.append(time.perf_counter() - q0)
            check(f"F0 定稿當下字幕還沒出來：{key} 句沒配到", not nm, nm)
        while time.time() < t0 + 8.5:
            time.sleep(0.1)
        disp = {p["speaker_id"]: p["display_name"] for p in reg.list_profiles()}
        ren = [(t - t0, a) for t, a in pipe.speaker_renamed.calls]
        print(f"  info  polls={scanners[0].polls if scanners else 0} renamed={[(round(t, 1), a[1]) for t, a in ren]}")
        a_ren = [(t, a) for t, a in ren if a[0] == sid["A"]]
        check("F1 字幕晚 4 秒：A 句的講者補上字幕的名字", disp.get(sid["A"]) == "Alex Chen", disp)
        check("F1 補名發生在字幕出現後、定稿 5 秒內", len(a_ren) == 1 and 3.9 <= a_ren[0][0] <= 5.0, a_ren)
        check("F2 使用者手動命名過：不被字幕名字覆蓋", disp.get(sid["B"]) == "王經理" and not any(a[0] == sid["B"] for _t, a in ren), disp)
        check("F3 兩人的字幕都一樣像：不補（領先差距不放寬）", disp.get(sid["C"], "").startswith("語者") and not any(a[0] == sid["C"] for _t, a in ren), disp)
        check("F4 字幕超過 5 秒才出現：不補", disp.get(sid["D"], "").startswith("語者") and not any(a[0] == sid["D"] for _t, a in ren), disp)
        prof = reg._profiles.get(reg.resolve_id(sid["A"]))
        check("F5 同一句只補一次（字幕留在畫面上也不再投票）", prof is not None and prof.name_votes == {"alex chen": 1} and len(a_ren) == 1,
              getattr(prof, "name_votes", None))
        rows = [json.loads(x) for x in tmp.read_text(encoding="utf-8").splitlines() if x.strip()]
        ev = [r for r in rows if r.get("event") == "speaker" and r.get("speaker_id") == sid["A"]]
        check("F6 畫面和逐字稿一致：改名訊號和逐字稿 speaker 事件都是同一個名字",
              bool(a_ren) and ev and ev[-1]["name"] == a_ren[0][1][1] == disp.get(sid["A"]), (ev, a_ren))
        check("F7 排進待補清單不等待（不延後字幕和翻譯）", max(q_cost) < 0.01, q_cost)
        check("F8 待補清單補完或過期就清空", not getattr(pipe, "_late_names", [1]), getattr(pipe, "_late_names", None))
        # 停止（換來源）後不補
        base["e"] = time.time()
        _who, text, _at = LATE["E"]
        nm, src, kind, _ = mon.match_speaker_for_window(base["e"] - 2.0, base["e"], asr_text=text)
        s_e, _d, _c, _n = reg.identify_utterance(np.zeros(16000 * 2, dtype=np.float32), "system_loopback",
                                                 uia_name=nm, uia_source=src, source_kind=kind, emb_hint=voice["E"])
        pipe._queue_late_name(types.SimpleNamespace(t_start=base["e"] - 2.0, t_end=base["e"]), s_e, text)
        queued = len(getattr(pipe, "_late_names", []))
        pipe._clear_late_names()  # TranslationPipeline 停止、換來源、重設講者時都呼叫它（下面 F10 檢查）
        time.sleep(2.5)
        disp = {p["speaker_id"]: p["display_name"] for p in reg.list_profiles()}
        check("F9 停止後不補：清單清掉後字幕才出現，講者維持語者N", queued == 1 and disp.get(s_e, "").startswith("語者"), (queued, disp.get(s_e)))
        line = mon.take_health_line() if hasattr(mon, "take_health_line") else ""
        print(f"  info  {line}")
        check("F9 健康紀錄記到補配的次數（只有數字）", "caption_late=" in line and "late_none=" in line and "Alex" not in line, line)
    finally:
        mon.stop()
        us._enumerate_desktop_windows, us._foreground_hwnd, us._snapshot_processes = orig
        try:
            tmp.unlink()
        except OSError:
            pass
    src = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    stop = src[src.index("    def _do_stop(self"):][:4000]
    check("F10 停止、換來源、重設講者都清掉待補清單",
          "_clear_late_names()" in stop and src.count("self._clear_late_names()") >= 3 and "on_poll = self._late_name_check" in src)
    um = (ROOT / "app" / "uia_speakers.py").read_text(encoding="utf-8")
    late = um[um.index("    def match_caption_late"):um.index("    def note_late_match")] if "def match_caption_late" in um else ""
    check("F11 門檻和領先差距跟定稿時同一組常數、不加計時器（U11）",
          "CAPTION_MATCH_MIN" in late and "CAPTION_MATCH_MARGIN" in late and getattr(pl, "LATE_CAPTION_S", 99) <= 5.0
          and "QTimer" not in src[src.index("    def _queue_late_name"):src.index("    def _record_speaker_event")] if "def _queue_late_name" in src else False)


def section_g():
    print("G. 補配名字：同時寫逐字稿不掉行、最壞情況也很快")
    import json
    import random
    import types

    from app.pipeline import TranslationPipeline as TP

    # 監看執行緒寫講者事件、別的執行緒同時寫 👍／👎：一行都不能少、也不能壞
    tmp = Path(os.environ.get("TEMP", ".")) / f"tlt_names106_g_{os.getpid()}.jsonl"
    tmp.write_text("", encoding="utf-8")
    pipe = types.SimpleNamespace(_session_jsonl=tmp, _jsonl_lock=threading.Lock(), _cfg=types.SimpleNamespace(auto_save_transcript=True))
    n = 1500

    def sentences():
        for i in range(n):
            with pipe._jsonl_lock, tmp.open("a", encoding="utf-8") as f:  # 跟 pipeline 寫句子同一種寫法
                f.write(json.dumps({"utt": i, "original": "字" * 60}, ensure_ascii=False) + "\n")

    ths = [threading.Thread(target=sentences), threading.Thread(target=lambda: [TP._record_speaker_event(pipe, {"speaker_id": f"s{i}"}) for i in range(n)])]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    rows, bad = [], 0
    for ln in tmp.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(ln))
        except ValueError:
            bad += 1
    tmp.unlink()
    check("G1 兩條執行緒同時寫逐字稿：一行都沒少、沒有壞掉的行", bad == 0 and len(rows) == 2 * n, (len(rows), bad))

    # 最壞情況：40 張快照、每張 12 則字幕，24 句在等
    rnd = random.Random(7)
    chars = "我們今天開會討論專案進度測試結果客戶問題版本發布時間安排下週處理完成確認資料報告預算設計需求"
    line = lambda k=48: "".join(rnd.choice(chars) for _ in range(k))  # noqa: E731
    feed = [(f"P{i % 5}", line()) for i in range(52)]
    now = time.time()
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    for i in range(40):
        mon._history.append(us.UiaSpeakerSnapshot(timestamp=now + i * 0.4, app_name="Teams", source_kind="meeting", caption_pairs=feed[i:i + 12]))
    texts = [feed[rnd.randrange(52)][1][3:40] if i % 2 else line(30) for i in range(24)]

    def brute(text):  # 逐張、逐則全部比（原本的算法）
        by, spk, best = {}, "", 0.0
        for snap in mon._history:
            for who, cap in snap.caption_pairs:
                sc = us.caption_similarity(text, cap)
                by[who] = max(by.get(who, 0.0), sc)
                if sc >= best and sc > 0:
                    spk, best = who, sc
        second = max((v for k, v in by.items() if k != spk), default=0.0)
        return spk if spk and best >= us.CAPTION_MATCH_MIN and best - second >= us.CAPTION_MATCH_MARGIN else ""

    caches = [{} for _ in texts]
    t0 = time.perf_counter()
    got = [mon.match_caption_late(now, now + 1, t, sc) for t, sc in zip(texts, caches)]
    first = time.perf_counter() - t0
    want = [brute(t) for t in texts]
    check("G2 去重後結果跟逐張比完全一樣（有配到的、也有配不到的）", got == want and any(got) and not all(got), (got, want))
    real, calls = us.caption_similarity, []
    us.caption_similarity = lambda a, b: calls.append(1) or real(a, b)
    try:
        mon._history.append(us.UiaSpeakerSnapshot(timestamp=now + 17, app_name="Teams", source_kind="meeting", caption_pairs=feed[40:51] + [("P9", line())]))
        t0 = time.perf_counter()
        for t, sc in zip(texts, caches):
            mon.match_caption_late(now, now + 1, t, sc)
        again = time.perf_counter() - t0
    finally:
        us.caption_similarity = real
    check("G3 下一輪只比新出現的字幕（24 句 × 1 則）", len(calls) == 24, len(calls))
    print(f"  INFO  最壞情況：第一輪 {first * 1000:.0f} 毫秒，之後每輪 {again * 1000:.0f} 毫秒")
    check("G4 最壞情況之後每輪 ≤ 60 毫秒", again <= 0.06, round(again, 3))


def section_static():
    print("S. 程式寫法")
    src = (ROOT / "app" / "uia_speakers.py").read_text(encoding="utf-8")
    loop = src[src.index("    def _run_loop(self)"):src.index("    def get_latest_info")]
    check("S1 監看迴圈不再丟掉 open() 的結果", "scanner.open()\n" not in loop and "_ensure_scanner" in loop)
    body = src[src.index("    def open(self) -> bool:"):src.index("    def close(self) -> None:")]
    check("S2 open() 失敗不再只記 debug", "_log.debug(\"UIA/Audio scanner init failed" not in body)
    check("S3 沒有新的重複計時器（U11：重試在既有輪詢迴圈裡到期才做）", "threading.Timer" not in loop and "QTimer" not in src)


def main() -> int:
    for sec in (section_a, section_b, section_c, section_d, section_e, section_f, section_g, section_static):
        try:
            sec()
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(f"{sec.__name__} 跑完沒有例外", False, repr(exc))
    print(f"passed {PASSES}, failed {len(FAILS)}, skipped {len(SKIPS)}")
    if FAILS:
        print("SOME_NAMES_106_CHECKS_FAILED")
        return 1
    print("ALL_NAMES_106_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
