# -*- coding: utf-8 -*-
"""v4.0.9：2026-12-30 真實 Teams 會議的三個問題。鎖螢幕可跑：不開視窗、不播聲音、不連網路。

A #133 鎖定 Teams 後收不到聲音：Windows 不讓別的程式單獨擷取「通訊」類的聲音，擷取程式照常啟動、資料全是無聲。
  目標明明在出聲、我們卻整段無聲 → 改收它用的播放裝置，別的程式的聲音換成無聲（真的聲音在 test_teams_audio_target C 段）
B #132 會議一開始抓不到名字：工具列的「輔助字幕」按鈕排在字幕面板前面，被當成字幕區，60 秒內讀不到字幕
  （真的跨行程 UI Automation 在 test_names_106 B 段，視窗裡先放按鈕）
C #134 同一個人講話，第一句很短（「好。」「沒問題」）就沒有名字，要到第二、三句才有
"""
from __future__ import annotations

import os
import sys
import threading
import time
import types
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"
ROOT = Path(os.environ.get("TLT_TEST_APP_ROOT") or Path(__file__).resolve().parents[1])  # 拿舊版程式來對照時用
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import numpy as np  # noqa: E402

from app import audio_capture as ac, audio_sessions as S, i18n, uia_speakers as us  # noqa: E402

PASSES = 0
FAILS: list = []


def check(name: str, ok, info=None) -> None:
    global PASSES
    if ok:
        PASSES += 1
        print(f"  ok   {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL {name}: {info}"[:600])


# ---------------------------------------------------------------- A
class FakeHelper:
    """擷取程式的替身：每 20 ms 給一段資料；silent=True 給無聲（Teams 會議時 Windows 給的就是這個）。"""

    def __init__(self, silent: bool):
        self.dead = threading.Event()
        chunk = (np.zeros(1920, np.int16) if silent else (3000 * np.sin(np.arange(1920) / 5)).astype(np.int16)).tobytes()
        outer = self

        class Out:
            def read(self, _n):
                return b"" if outer.dead.wait(0.02) else chunk

        class Err:
            sent = False

            def readline(self):
                if not self.sent:
                    self.sent = True
                    return b"READY\n"
                outer.dead.wait()
                return b""

        self.stdout, self.stderr, self.stdin = Out(), Err(), types.SimpleNamespace(close=lambda: None)

    def poll(self):
        return 0 if self.dead.is_set() else None

    def terminate(self):
        self.dead.set()

    def wait(self, timeout=None):
        return 0


class FakeMeter:
    def __init__(self, box):
        self.box, self.device, self.closed, self.has_target = box, "", False, True
        self.poked = 0
        box["meters"].append(self)

    def poke(self):
        self.poked += 1

    def sample(self, now, loud=False):
        self.device, self.has_target = self.box["device"], self.box.get("has_target", True)
        return self.box["level"]

    def close(self):
        self.closed = True


class FakeEndpoint:
    """播放裝置擷取的替身：測試自己呼叫 on_frame 送聲音。"""

    def __init__(self, **kw):
        self.kw, self.current_device_name = kw, kw["preferred_name"] or "預設喇叭"
        self.started = self.stopped = False
        self.outage, self.preferred = None, []

    def start(self):
        self.started = True
        self.kw["on_status"](f"系統音訊：{self.current_device_name}（即時收音中）")

    def stop(self):
        self.stopped = True

    def mark_outage(self, *a, **k):
        self.outage = (a, k)

    def prefer_device(self, name):
        self.preferred.append(name)


def run_capture(silent, level, secs, box=None):
    """啟動 Teams 專屬音訊，跑 secs 秒（換成播放裝置就提早回來）→ (擷取物件, 紀錄)。"""
    box = box if box is not None else {}
    box.update(level=level, device="耳機", meters=[], endpoints=[], popen=0, frames=[], status=[], errors=[], levels=[])
    orig = ac.resolve_audio_helper_exe, ac.find_root_pid_for_pid, ac.subprocess.Popen, ac._is_pid_alive

    def popen(*_a, **_k):
        box["popen"] += 1
        return FakeHelper(silent)

    ac.resolve_audio_helper_exe = lambda: Path(sys.executable)
    ac.find_root_pid_for_pid = lambda pid: pid
    ac.subprocess.Popen, ac._is_pid_alive = popen, lambda pid: True
    cap = ac.TeamsProcessLoopbackCapture("ms-teams.exe", explicit_pid=4321, on_frame=lambda f: box["frames"].append(f.copy()),
                                         on_level=box["levels"].append, on_status=box["status"].append, on_error=box["errors"].append,
                                         display_label="Teams")
    cap._start_session_watch = lambda: None  # 這裡不碰真的音訊裝置
    cap._pick_target = lambda: 4321
    cap._meter_factory = lambda: FakeMeter(box)
    cap._endpoint_factory = lambda **kw: box["endpoints"].append(FakeEndpoint(**kw)) or box["endpoints"][-1]
    try:
        cap.start()
        end = time.monotonic() + secs
        while time.monotonic() < end and not (box["endpoints"] and box["endpoints"][0].started):
            time.sleep(0.02)
    finally:
        ac.resolve_audio_helper_exe, ac.find_root_pid_for_pid, ac.subprocess.Popen, ac._is_pid_alive = orig
    return cap, box


def section_a():
    print("A. 鎖定 Teams：抓不到它的聲音時改收播放裝置（#133）")
    pids = ac.TeamsProcessLoopbackCapture._silent_pids if hasattr(ac.TeamsProcessLoopbackCapture, "_silent_pids") else set()
    saved = set(pids)
    pids.clear()
    try:
        cap, b = run_capture(True, (0.3, 0.5, 0.0), 5.0)
        ep = b["endpoints"][0] if b["endpoints"] else None
        check("A1 Teams 在出聲、收到的卻全是無聲：幾秒內改收播放裝置", ep is not None, b["status"][-2:])
        if ep is None:
            cap.stop()
            return
        check("A1 收的是 Teams 正在用的那個裝置", ep.kw["preferred_name"] == "耳機" and ep.kw["mode"] == "system_loopback", ep.kw["preferred_name"])
        want = "已鎖定「Teams」：改收播放裝置「耳機」的聲音（Windows 不讓別的程式單獨擷取它）"
        check("A2 狀態說清楚現在收的是什麼", b["status"][-1] == want, b["status"][-1])
        same = []
        for lang in ("en", "de", "es", "fr", "id", "ja", "ko", "pt", "th", "vi"):
            i18n.set_language(lang)
            got = i18n.t(want)
            if got == want or "Teams" not in got or "耳機" not in got or "{" in got or "鎖定" in got:
                same.append(lang)
        i18n.set_language("zh")
        check("A2 這句狀態 10 種語言都有", not same, same)
        voice = np.full(512, 0.1, np.float32)
        b["frames"].clear()
        ep.kw["on_frame"](voice)
        check("A3 只有 Teams 在出聲：聲音送進辨識", b["frames"] and b["frames"][-1].max() > 0.05)
        b["level"] = (0.0, 0.4, 0.4)  # Teams 側錄裝置的那個工作階段會跟著別的程式動
        time.sleep(S.EndpointGate.HOLD_S + 0.1)
        ep.kw["on_frame"](voice)
        ep.kw["on_level"](0.7)
        check("A4 只有別的程式在出聲：換成無聲、音量條也不動", b["frames"][-1].max() == 0 and b["levels"][-1] == 0.0, b["levels"][-1:])
        b["device"] = "新耳機"
        ep.kw["on_frame"](voice)
        check("A5 Teams 換了播放裝置：跟著換", ep.preferred == ["新耳機"], ep.preferred)
        n, retarget = b["meters"][-1].poked, cap._retarget_pid
        for kind in ("created", "active", "inactive"):
            cap._on_session_event(kind, 4321)
        check("A5a 收播放裝置時，Teams 新的工作階段會叫音量表馬上重看，不再換行程", b["meters"][-1].poked == n + 2
              and cap._retarget_pid == retarget, b["meters"][-1].poked)
        b["has_target"] = False
        real = time.monotonic
        try:
            ep.kw["on_frame"](voice)
            n = len(b["status"])
            ac.time = types.SimpleNamespace(monotonic=lambda: real() + 7.0, sleep=time.sleep, time=time.time)
            ep.kw["on_frame"](voice)
            gone = b["status"][n:]
            b["has_target"] = True
            ep.kw["on_frame"](voice)
        finally:
            ac.time = time
        check("A5b Teams 沒在通話（或關掉）超過 6 秒：狀態不再寫「已鎖定」，回來再寫", len(gone) == 1 and gone[0].startswith("Teams 目前無聲音")
              and b["status"][-1] == want, b["status"][n:])
        cap.stop()
        time.sleep(0.2)
        check("A6 停止時播放裝置擷取也停，音量表都關掉", ep.stopped and all(m.closed for m in b["meters"]), [m.closed for m in b["meters"]])
        cap, b = run_capture(True, (0.0, 0.0, 0.0), 2.0)
        check("A7 確認過抓不到的程式再鎖一次：不必再等，直接收播放裝置", b["endpoints"] and b["popen"] == 0, (len(b["endpoints"]), b["popen"]))
        cap.stop()
        pids.clear()
        # 不該換的情況
        cap, b = run_capture(False, (0.3, 0.5, 0.0), 2.5)
        check("A8 抓得到聲音：不換（別的程式的聲音完全進不來）", not b["endpoints"] and b["frames"])
        cap.stop()
        cap, b = run_capture(True, (0.0, 0.0, 0.0), 2.5)
        check("A9 Teams 本來就沒出聲（沒人講話）：不換", not b["endpoints"])
        cap.stop()
        cap, b = run_capture(True, (0.0, 0.5, 0.5), 2.5)
        check("A10 只有別的程式在出聲、Teams 的側錄跟著動：不換", not b["endpoints"])
        cap.stop()
        check("A11 沒有換的程式不會被記成抓不到", not pids, pids)
    finally:
        pids.clear()
        pids.update(saved)

    G = S.EndpointGate
    g = G()
    check("A12 沒有別的程式：一直放行（字頭不會被切掉）", g.update(0, 0, 0, 0) and g.update(5, 0, 0, 0) and g.update(5.1, 0.2, 0.3, 0))
    g = G()
    first = g.update(0, 0, 0.3, 0.3)
    check("A13 音樂先開始、Teams 沒出聲：擋", not first and not g.update(1, 0, 0.3, 0.3))
    check("A13 音樂中 Teams 開口：馬上放行，停了再留一小段", g.update(2, 0.2, 0.3, 0.3) and g.update(2.9, 0, 0.3, 0.3) and not g.update(3.1, 0, 0.3, 0.3))
    check("A13 音樂中間停頓一下：不放行", not g.update(4, 0, 0, 0))
    check("A13 音樂停了：恢復放行", g.update(3.1 + G.OTHER_RECENT_S + 0.1, 0, 0, 0))

    # 音量表：哪些工作階段是目標、別人剛開始出聲時提早重看、花很久的列舉隔久一點
    m = S.SessionMeter(lambda ps: {p for p in ps if p == 7}, own_pid=99)
    reads = iter([(0.0, 0.5, 0.0), (0.0, 0.5, 0.5)])
    calls = []
    m._read, m._refresh = lambda: next(reads), lambda now: calls.append(now)
    m._next = 100.0
    check("A14 Teams 的工作階段有的動有的不動、又看不到別人：重新列舉一次再決定", m.sample(10.0) == (0.0, 0.5, 0.5) and calls == [10.0], calls)


TEAMS, MUSIC = 7, 8


class FakeWindows:
    """Windows 音量清單的替身：sessions = [[裝置, pid, 使用中, 音量]]，用真的 SessionMeter 讀。"""

    def __init__(self, sessions, enum_s=0.0):
        self.s, self.enum_s, self.clock = sessions, enum_s, 0.0  # enum_s：列舉一次要幾秒（工作階段很多的電腦）
        self.time = S.time
        self.saved = {n: getattr(S, n) for n in ("_render_devices", "_session_manager", "_session_controls", "session_pid",
                                                 "session_state", "session_peak", "_query")}
        self.dw = {n: getattr(S.dw, n) for n in ("_release", "_vcall", "create_enumerator", "co_initialize_mta", "co_uninitialize")}

    def __enter__(self):
        devs = {"耳機": 1, "喇叭": 2}
        S._render_devices = lambda _e: [(v, k) for k, v in devs.items()]

        def manager(dev):
            self.clock += self.enum_s / len(devs)
            return dev

        S._session_manager = manager
        S.time = types.SimpleNamespace(perf_counter=lambda: self.clock, monotonic=time.monotonic)
        S._session_controls = lambda mgr: [100 + i for i, x in enumerate(self.s) if devs[x[0]] == mgr]
        S.session_pid = lambda c: self.s[c - 100][1]
        S.session_state = lambda c: S.STATE_ACTIVE if self.s[c - 100][2] else 0
        S.session_peak = lambda c: self.s[c - 100][3]
        S._query = lambda c, _iid: c + 1000

        def vcall(meter, _i, _r, _a, ref):
            ref._obj.value = self.s[meter - 1100][3]

        S.dw._release, S.dw._vcall = lambda *_a: None, vcall
        S.dw.create_enumerator, S.dw.co_initialize_mta, S.dw.co_uninitialize = lambda: 0, lambda: False, lambda: None
        return self

    def __exit__(self, *_a):
        S.time = self.time
        for k, v in self.saved.items():
            setattr(S, k, v)
        for k, v in self.dw.items():
            setattr(S.dw, k, v)


def play(sessions, steps, m=None, g=None):
    """steps = [(秒數, 收到的聲音大不大聲, 要改的清單 {位置: (使用中, 音量)})]，每 32 毫秒一框 → 每一步後半段放行的比例。"""
    out, t = [], getattr(g, "t", 0.0)
    g = g or S.EndpointGate()
    with FakeWindows(sessions):
        m = m or S.SessionMeter(lambda ps: {p for p in ps if p == TEAMS}, own_pid=99)
        for secs, loud, change in steps:
            for i, (active, level) in change.items():
                sessions[i][2], sessions[i][3] = active, level
            n = int(secs / 0.032)
            opened = []
            for _ in range(n):
                t += 0.032
                opened.append(g.update(t, *m.sample(t, loud), loud))
            out.append(sum(opened[n // 2:]) / max(1, len(opened[n // 2:])))
        m.close()
    return out


def call_start(enum_s, music, at):
    """已經在收播放裝置，at 秒時 Teams 才開始有工作階段並馬上有人講話 → 講話的聲音被擋掉幾秒（看 12 秒）。"""
    sessions = [["耳機", TEAMS, False, 0.0], ["耳機", TEAMS, False, 0.0], ["耳機", MUSIC, music, 0.4 if music else 0.0]]
    g, lost, started, t = S.EndpointGate(), 0, False, 0.0
    with FakeWindows(sessions, enum_s):
        m = S.SessionMeter(lambda ps: {p for p in ps if p == TEAMS}, own_pid=99)
        while t < at + 12:
            t += 0.032
            if t >= at and not started:
                started = True
                sessions[0][2:], sessions[1][2:] = [True, 0.3], [True, 0.4]
                getattr(m, "poke", lambda: None)()  # SessionWatcher 的事件（接線在 A5a 測）
            loud = music or started
            if not g.update(t, *m.sample(t, loud), loud) and started:
                lost += 1
        m.close()
    return lost * 0.032


def section_a2():
    print("A2. Teams 沒在通話時，別的程式的聲音不能當成會議（檢查員找到的，用真的音量表和真的規則）")
    two = lambda: [["耳機", TEAMS, True, 0.0], ["耳機", TEAMS, True, 0.0], ["耳機", MUSIC, True, 0.0]]  # noqa: E731  Teams：播放、側錄
    r = play(two(), [(4, True, {0: (True, 0.3), 1: (True, 0.3)}), (10, True, {0: (False, 0), 1: (False, 0), 2: (True, 0.4)})])
    check("A15 會議結束（Teams 的工作階段停了）後放音樂：不收", r[0] == 1.0 and r[1] == 0.0, r)
    r = play([["耳機", MUSIC, True, 0.4]], [(10, True, {})])
    check("A16 Teams 關掉了、或還沒進會議就開始監聽，正在放音樂：不收", r == [0.0], r)
    r = play([["耳機", TEAMS, False, 0.0], ["耳機", TEAMS, False, 0.0], ["耳機", MUSIC, True, 0.4]],
             [(6, True, {}), (6, True, {0: (True, 0.3), 1: (True, 0.4)})])
    check("A17 放著音樂進會議、有人講話：開始收", r[0] == 0.0 and r[1] == 1.0, r)
    r = play([["耳機", TEAMS, False, 0.0], ["喇叭", MUSIC, True, 0.4]], [(10, True, {})])
    check("A18 音樂在另一個裝置上：也看得到，不收", r == [0.0], r)
    r = play([["耳機", TEAMS, False, 0.0], ["耳機", MUSIC, False, 0.0]], [(4, False, {}), (6, True, {1: (True, 0.4)})])
    check("A19 沒通話時別的程式才開始放：不收", r[1] == 0.0, r)
    r = play(two(), [(3, False, {}), (3, True, {0: (True, 0.3), 1: (True, 0.3)}), (3, False, {0: (True, 0), 1: (True, 0)})])
    check("A20 一般開會（沒有別的程式）：從頭到尾都放行", r == [1.0, 1.0, 1.0], r)
    # 工作階段很多的電腦：列舉一次 0.456 秒（檢查員在真的電腦上量到的），清單 9 秒才到期；會議在各種時間點開始
    for music, limit in ((False, 0.0), (True, 0.5)):
        lost = [call_start(0.456, music, 12.0 + 0.45 * k) for k in range(20)]
        check(f"A23 列舉很慢時開始通話（{'有' if music else '沒有'}音樂）：頭一句不會被擋（最久 {max(lost):.2f} 秒，上限 {limit}）", max(lost) <= limit, lost)
    with FakeWindows([["耳機", TEAMS, True, 0.3]], 0.456) as w:
        m = S.SessionMeter(lambda ps: set(ps), own_pid=99)
        for i in range(313):  # 10 秒，每一框都來一個事件
            m.poke()
            m.sample(1.0 + i * 0.032)
        m.close()
    check("A24 事件一直來：10 秒裡列舉最多佔 4 秒，收音不會停住（最多存 4 秒的聲音）", w.clock <= 4.0, w.clock)
    g = S.EndpointGate()
    r = [g.update(i * 0.032, 0.0, 0.0, 0.0, True) for i in range(40)]
    check("A21 有聲音但清單上沒有人在出聲：很快擋掉，剛開始那一小段留著（不切字頭）", r[0] and not r[-1] and sum(r) * 0.032 <= 0.3, sum(r))
    g = S.EndpointGate()
    for i in range(10):
        g.update(i * 0.032, 0.0, 0.3, 0.3)
    check("A22 Teams 只有一部分工作階段有聲音而被擋：有記次數（真的會議裡可以查）", g.muted_partial == 10 and g.frames == 10, g.muted_partial)


# ---------------------------------------------------------------- B
def section_b():
    print("B. 字幕區只認裝得下字幕的東西（#132）")
    bad = getattr(us, "_NOT_CAPTION_CONTAINER_TYPES", frozenset())
    check("B1 按鈕、勾選方塊、選單項目、文字、分割按鈕不是字幕區", {50000, 50002, 50011, 50020, 50031} <= bad, sorted(bad))
    check("B1 群組、窗格、清單、文件、自訂仍然可以是字幕區", not ({50026, 50033, 50008, 50030, 50025} & bad) and bad, sorted(bad))
    check("B2 會議工具列的按鈕叫這個名字，所以只看名字分不出來", us._CAPTION_CONTAINER_RE.search("輔助字幕"))


# ---------------------------------------------------------------- C
ME = "Me Myself"
OPEN = [("Alex Chen", "大家好我們開始今天的會議"), ("Mia Wang", "上週的測試報告已經放到共用資料夾")]


def monitor(*steps, me=ME, first=OPEN):
    """依序餵字幕快照 [(時間, 字幕清單)]；第一張（109 秒，這句開始之前）是原本就在畫面上的面板。最後的清單維持到 116 秒。"""
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    mon._self_name_locked = lambda: me
    steps = [(109.0, first), *steps]
    for k in range(18):  # 每 0.4 秒讀一次，跟真的一樣；這句 110.0–110.8 秒，說完 5 秒後才比
        t = 109.0 + 0.4 * k
        pairs = [p for at, p in steps if at <= t + 1e-6][-1]
        mon._record_snapshot(us.UiaSpeakerSnapshot(timestamp=t, app_name="Teams", window_title="W", source_kind="meeting",
                                                   hwnd=1, pid=2, caption_pairs=list(pairs)))
    return mon


def name_of(mon, text, t0=110.0):
    f = getattr(mon, "match_caption_short", None)
    return f(t0, text) if f else None


def section_c():
    print("C. 很短的句子也配得到名字（#134），但不能配錯")
    MIA = "Mia Wang"
    for text in ("好。", "沒問題", "OK", "對對對"):
        got = name_of(monitor((111.0, OPEN + [(MIA, text)])), text)
        check(f"C1 「{text}」只有一位講者講了：配到", got == MIA, got)
    got = name_of(monitor((111.0, OPEN[:1] + [(MIA, OPEN[1][1] + "，沒問題。")])), "沒問題")
    check("C2 同一則字幕後面長出來的一句也算", got == MIA, got)
    got = name_of(monitor((110.8, OPEN + [(MIA, "好")]), (111.2, OPEN + [(MIA, "好，我們先看第一項")])), "好")
    check("C3 同一個人的話被切成兩句，第一句「好」：配到他", got == MIA, got)
    for longer, short in (("這樣可以嗎？", "可以"), ("好了嗎？", "好了"), ("知道嗎？", "知道"), ("有收到嗎？", "收到")):
        got = name_of(monitor((111.0, OPEN + [("Alex Chen", longer)])), short)
        check(f"C4 別人問「{longer}」、這句是「{short}」：不配給問的人", got == "", got)
    got = name_of(monitor((111.0, OPEN + [("Alex Chen", "這樣可以嗎？")]), (112.0, OPEN + [("Alex Chen", "這樣可以嗎？"), (MIA, "可以。")])), "可以")
    check("C4 一問一答：配給回答的人", got == MIA, got)
    got = name_of(monitor((111.0, OPEN + [("Alex Chen", "知道")]), (111.8, OPEN + [("Alex Chen", "知道嗎？")])), "知道")
    check("C5 字幕逐字長出來，中途剛好一樣：不算", got == "", got)
    got = name_of(monitor((115.6, OPEN + [("Alex Chen", "知道")])), "知道")
    check("C5 字幕還在變（最近 1 秒內才出現）：不猜", got == "", got)
    got = name_of(monitor((111.0, OPEN + [(MIA, "沒問題"), ("Alex Chen", "沒問題")])), "沒問題")
    check("C6 兩個人都講了一樣的：不猜", got == "", got)
    old = OPEN + [("Alex Chen", "沒問題")]
    got = name_of(monitor((111.0, old + [(MIA, "沒問題"), ("Alex Chen", "沒問題")]), first=old), "沒問題")
    check("C6 其中一人之前也講過、舊字幕還在面板上：還是算兩個人，不猜", got == "", got)
    got = name_of(monitor((111.0, old[1:] + [(MIA, "沒問題")]), first=old), "沒問題")
    check("C6 舊字幕捲掉一行、別人之前講過：配給這次講的人", got == MIA, got)
    got = name_of(monitor((111.0, OPEN + [("Alex Chen", "好我們先看第一項")])), "好")
    check("C7 只有一個字：別人長句裡有這個字不算", got == "", got)
    check("C8 本人講的不配", name_of(monitor((111.0, OPEN + [(ME, "沒問題")])), "沒問題") == "")
    check("C8 本人和別人都講了：不猜", name_of(monitor((111.0, OPEN + [(ME, "沒問題"), (MIA, "沒問題")])), "沒問題") == "")
    check("C9 一開始就在面板上的舊字幕不算", name_of(monitor(first=OPEN + [(MIA, "沒問題")]), "沒問題") == "")
    check("C9 不知道這句之前面板上有什麼：不猜", name_of(monitor((111.0, OPEN + [(MIA, "沒問題")])), "沒問題", 109.0) == "")
    mon = monitor((110.4, OPEN + [(MIA, "沒問題")]))
    nm = mon.match_speaker_for_window(110.0, 110.8, asr_text="沒問題")[0]
    check("C10 定稿當下不用短句定名字（字幕可能還在長）", nm == "", nm)
    got = monitor((111.0, OPEN + [(MIA, "可以啊沒問題")])).match_caption_late(110.0, 110.8, "可以啊沒問題")
    check("C10 夠長的句子照舊用相似度（不受影響）", got == MIA, got)

    # 短句配到的名字只拿來顯示：真的語者清單，假的聲紋
    from app.speaker_id import SpeakerRegistry

    rng = np.random.default_rng(409)
    va, vb = ((lambda v: v / np.linalg.norm(v))(rng.standard_normal(192)) for _ in range(2))
    audio = np.zeros(16000 * 2, dtype=np.float32)

    def registry():
        return SpeakerRegistry(type("NoEnc", (), {"embed": lambda self, a: None})())

    def say(reg, voice, name=""):
        return reg.identify_utterance(audio, "system_loopback", uia_name=name, uia_source="live_captions" if name else "",
                                      source_kind="meeting", emb_hint=voice)

    reg = registry()
    if not hasattr(reg, "hint_caption_name"):
        check("C11 短句的名字只拿來顯示（hint_caption_name）", False, "沒有這個功能")
        return
    sid = say(reg, va)[0]
    check("C11 沒有名字的新講者：先顯示短句配到的名字", reg.hint_caption_name(sid, "Alex Chen") == "Alex Chen")
    _s, disp, _c, bound = say(reg, va, MIA)
    check("C11 配錯了：下一句長句配到的名字馬上蓋掉，畫面會更新", disp == MIA and bound, (disp, bound))
    reg = registry()
    sid = say(reg, va)[0]
    for _ in range(3):
        reg.hint_caption_name(sid, "Alex Chen")
    prof = reg._profiles[sid]
    check("C12 不記票、不綁定", not prof.name_votes and not prof.uia_bound_name, (prof.name_votes, prof.uia_bound_name))
    sid2, disp2, _c, _b = say(reg, vb, "Alex Chen")
    check("C12 配錯的那位不會跟真的 Alex 併在一起", sid2 != sid and disp2 == "Alex Chen", (sid, sid2))
    reg.late_caption_name(sid, MIA)
    check("C12 晚到的長句字幕也能改掉", reg._profiles[sid].display_name == MIA, reg._profiles[sid].display_name)
    reg = registry()
    sid = say(reg, va)[0]
    reg.assign_custom_name(sid, "王經理")
    check("C13 使用者命名過、字幕綁過名字、講過好幾句的語者：短句不動", reg.hint_caption_name(sid, MIA) is None
          and reg.hint_caption_name(say(reg, vb, "Alex Chen")[0], MIA) is None)
    reg = registry()
    for _ in range(4):
        sid = say(reg, va)[0]
    check("C13 講過好幾句還沒有名字：不拿一個短句來命名", reg.hint_caption_name(sid, MIA) is None)

    # 補配：短句等期限到才比一次
    import app.pipeline as pl

    TP = pl.TranslationPipeline
    asked, applied = [], []
    mon = types.SimpleNamespace(match_caption_late=lambda *a: "", note_late_match=lambda ok: None,
                                match_caption_short=lambda t0, text: asked.append(text) or MIA)
    pipe = types.SimpleNamespace(_uia_monitor=mon, _late_names=[], _late_lock=threading.Lock(),
                                 _apply_late_name=lambda spk, name, hint=False: applied.append((spk, name, hint)))
    now = time.time()
    for text in ("好。", "……", ""):
        TP._queue_late_name(pipe, types.SimpleNamespace(t_start=now - 1, t_end=now), "spk1", text)
    check("C14 很短的句子排進待補清單，沒有字的不排", len(pipe._late_names) == 1, len(pipe._late_names))
    TP._late_name_check(pipe)
    early = list(asked)
    pipe._late_names[0]["due"] = time.time() - 0.01
    TP._late_name_check(pipe)
    check("C14 期限到了才比、只比一次，名字只拿來顯示", not early and asked == ["好。"] and applied == [("spk1", MIA, True)]
          and not pipe._late_names, (early, asked, applied))


# ---------------------------------------------------------------- D
CHAT, MEET, OTHER, T_PID = 101, 102, 103, 5000
D_TITLES = {CHAT: "聊天 | Alex Chen | Contoso | user@example.com | Microsoft Teams",
            MEET: "Weekly Sync | Contoso | user@example.com | Microsoft Teams"}


def meeting(front, open_at=0.0, caps_at=0.0, lines_at=None, secs=240, sound=lambda t: True, wrong=False, mic=False):
    """真的 _poll_windows（挑視窗、找字幕區、記快照），假的視窗、時鐘和 UI Automation；Windows 沒記到 Teams 用麥克風。
    open_at：會議視窗打開的時間；caps_at：字幕面板打開；lines_at：第一句字幕（之後每 2 秒一句）。
    → (字幕面板打開後幾秒看著會議視窗, 第一句字幕後讀到字幕的比例, 沒開字幕時每輪最多掃幾個視窗)"""
    # wrong：聊天主視窗有一個認錯的字幕區（讀不到句子）；mic：Windows 有記到 Teams 用麥克風
    lines_at = caps_at if lines_at is None else lines_at
    clock = [1000.0]
    cur = lambda: clock[0] - 1000.0  # noqa: E731
    scans = []

    class Scan(us._UiaScanner):
        def ready(self):
            return True

        def _drop_zones(self, hwnd):
            self._zones.pop(hwnd, None)

        def _prune_closed_windows(self):
            pass

        def get_active_audio_peaks(self, snapshot=None):
            return {T_PID: 0.2} if sound(cur()) else {}

        def scan_window(self, hwnd, title, app_name, **_k):  # 探索花兩輪才看完整棵樹（真的要走幾百個節點）
            scans[-1] += 1
            z = self._zones.get(hwnd)
            cap = (hwnd == MEET and cur() >= caps_at) or (wrong and hwnd == CHAT)
            if z is None or (not any(e[1] for e in z["elems"]) and clock[0] - z["t"] >= us.ZONE_RETRY_S):
                if hwnd not in self._discover:
                    self._discover[hwnd] = {"title": title}
                else:
                    self._discover.pop(hwnd)
                    self._zones[hwnd] = {"title": title, "t": clock[0], "elems": [(None, False, True)] + ([(None, True, False)] if cap else [])}
            has = hwnd in {h for h, zz in self._zones.items() if any(e[1] for e in zz["elems"])}
            n = int((cur() - lines_at) / 2) + 1 if cur() >= lines_at else 0
            return us.UiaSpeakerSnapshot(timestamp=clock[0], app_name=app_name, window_title=title, source_kind="meeting", hwnd=hwnd,
                                         caption_pairs=[("Alex Chen", f"第 {i} 句") for i in range(max(0, n - 5), n)] if has and hwnd == MEET else [])

    def windows(*_a, **_k):
        w = [CHAT] + ([MEET] if cur() >= open_at else [])
        w = w[::-1] if front == MEET else w
        return [(h, T_PID, T_PID, "ms-teams.exe", D_TITLES[h], "TeamsWebView") for h in w]

    saved = {n: getattr(us, n) for n in ("time", "_enumerate_desktop_windows", "_foreground_hwnd", "_snapshot_processes", "user32")}
    us.time = types.SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0], perf_counter=time.perf_counter, sleep=time.sleep)
    us._enumerate_desktop_windows, us._snapshot_processes = windows, lambda: []
    us._foreground_hwnd = lambda: front if front != MEET or cur() >= open_at else CHAT
    us.user32 = types.SimpleNamespace(IsWindow=lambda _h: True, IsIconic=lambda _h: False)
    try:
        mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
        mon._in_call = mic
        scan = Scan()
        first, read, total = None, 0, 0
        while cur() < secs:
            clock[0] += 0.5
            scans.append(0)
            snap = mon._poll_windows(scan)
            if cur() >= caps_at and first is None and snap.hwnd == MEET and any(e[1] for e in scan._zones.get(MEET, {"elems": []})["elems"]):
                first = cur() - caps_at
            if cur() >= lines_at + 20 and sound(cur()):
                total += 1
                read += bool(snap.caption_pairs)
        return first, read / max(1, total), max(scans)
    finally:
        for k, v in saved.items():
            setattr(us, k, v)


def section_d():
    print("D. 按開始翻譯就自動找到有字幕的 Teams 會議視窗，不用鎖定（#135）")
    fronts = {CHAT: "主視窗在最前面", MEET: "會議視窗在最前面", 0: "最前面是別的程式"}
    for front, where in fronts.items():
        for open_at, caps_at, what in ((0, 0, "按開始時字幕已經開著"), (0, 40, "字幕晚 40 秒才開"), (0, 400, "字幕晚 400 秒才開"),
                                       (60, 90, "先按開始、之後才進會議開字幕")):
            first, read, most = meeting(front, open_at, caps_at, secs=caps_at + 120)
            check(f"D1 {where}、{what}：20 秒內找到，之後每輪都讀到字幕", first is not None and first <= 20 and read >= 0.99, (first, read))
    first, read, _m = meeting(CHAT, 0, 30, lines_at=100, secs=200)
    check("D2 字幕面板開著、還沒有任何一句：先找到會議視窗，第一句就讀得到", first is not None and first <= 20 and read >= 0.99, (first, read))
    first, read, _m = meeting(CHAT, 0, 30, secs=300, sound=lambda t: t % 60 < 25)
    check("D3 會議中一段一段安靜（35 秒沒人講話）：有人講話就讀得到", read >= 0.95, (first, read))
    _f, _r, most = meeting(CHAT, 0, 9999, secs=200)
    check("D4 一直沒開字幕：每輪最多多掃一個視窗", most <= 2, most)
    old = [(OTHER, T_PID, T_PID, "ms-teams.exe", "Old Review | Contoso | user@example.com | Microsoft Teams", "w"),
           (MEET, T_PID, T_PID, "ms-teams.exe", D_TITLES[MEET], "w")]
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    saved = us._enumerate_desktop_windows, us._foreground_hwnd
    us._enumerate_desktop_windows, us._foreground_hwnd = (lambda *_a, **_k: old), (lambda: OTHER)
    try:
        mon._caption_lines = {OTHER: old[0][4], MEET: old[1][4]}
        mon._caption_live = {MEET: time.monotonic()}
        kw = {"caption_hwnds": {OTHER, MEET}} if "caption_hwnds" in us.ChatAppSpeakerMonitor._select_target_window.__code__.co_varnames else {}
        got = mon._select_target_window({T_PID: 0.2}, snapshot=[], zone_hwnds={OTHER, MEET}, **kw)[0]
        check("D8 兩個會議視窗、舊的在最前面還留著停更的字幕：挑字幕正在更新的那個", got == MEET, got)
    finally:
        us._enumerate_desktop_windows, us._foreground_hwnd = saved
    for mic in (False, True):
        for front, where in fronts.items():
            for caps_at in (0, 40):
                first, read, _m = meeting(front, 0, caps_at, secs=caps_at + 150, wrong=True, mic=mic)
                check(f"D6 聊天視窗有認錯的字幕區、{where}、{'有' if mic else '沒有'}麥克風紀錄、字幕{'一開始就有' if not caps_at else '晚 40 秒開'}："
                      "照樣找到會議視窗", first is not None and first <= 20 and read >= 0.99, (first, read))
    cap = getattr(us, "is_caption_container", None) or (lambda ct, n, a: ct not in us._NOT_CAPTION_CONTAINER_TYPES and bool(
        us._CAPTION_CONTAINER_RE.search(n) or us._CAPTION_CONTAINER_RE.search(a)))
    check("D7 真的字幕區（群組，名稱整個是字幕區的名字）、AutomationId 對到的：認得", all(cap(50026, n, "") for n in (
        "即時輔助字幕", "輔助字幕", "即時字幕", "Live Captions", "live caption", "Closed captions")) and cap(50033, "", "closed-captions-renderer"))
    for ct, n in ((50026, "請把即時字幕打開"), (50007, "Alex Chen 你有開 live captions 嗎 下午 2:10"), (50026, "Live captions are not working for me"),
                  (50026, "即時輔助字幕設定說明")):
        check(f"D7 聊天內容提到字幕（{n[:12]}…）：不是字幕區", not cap(ct, n, ""))
    player = (OTHER, 6000, 6000, "chrome.exe", "Product launch video - YouTube - Google Chrome", "w")
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    saved = us._enumerate_desktop_windows, us._foreground_hwnd
    us._enumerate_desktop_windows = lambda *_a, **_k: [player] + [(h, T_PID, T_PID, "ms-teams.exe", D_TITLES[h], "w") for h in (CHAT, MEET)]
    us._foreground_hwnd = lambda: OTHER
    try:
        kw = {"caption_hwnds": {MEET}} if "caption_hwnds" in us.ChatAppSpeakerMonitor._select_target_window.__code__.co_varnames else {}
        got = mon._select_target_window({6000: 0.3}, snapshot=[], zone_hwnds={MEET}, **kw)[0]
        check("D5 在看影片、Teams 沒出聲：字幕面板還開著也不搶", got == OTHER, got)
    finally:
        us._enumerate_desktop_windows, us._foreground_hwnd = saved


def main() -> int:
    for fn in (section_a, section_a2, section_b, section_c, section_d):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 — 舊版沒有這些，也要算失敗而不是中斷
            import traceback

            traceback.print_exc()
            check(f"{fn.__name__} 跑完", False, repr(exc))
    print(f"\n{PASSES} passed, {len(FAILS)} failed")
    print("ALL_V409_PASSED" if not FAILS else f"V409_FAILED: {FAILS}")
    sys.stdout.flush()
    return 1 if FAILS else 0


if __name__ == "__main__":
    import quick_exit  # 直接結束行程，不跑 DLL 收尾

    quick_exit.end_process(main())
