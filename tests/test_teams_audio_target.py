"""v3.9.0「Teams 專屬音訊」鎖定真正播放聲音的行程（音訊工作階段）驗收測試。

背景（2026-12-04 真實 1:1 Teams 通話實測）：鎖 ms-teams.exe 根行程 0 / 5981 段有聲音、鎖其 WebView2 直接子行程
9 / 5980 —— PROCESS_LOOPBACK「含子行程樹」只含直接子行程，新版 Teams 的聲音在更深的 WebView2 行程。

A. 邏輯（假行程快照，重現實測的 Teams 行程樹）：select_target_pid 挑出孫行程的工作階段、Active／峰值優先、
   不在樹下但名稱為 ms-teams* 的行程也算、不屬於 Teams 的工作階段（Chrome 播的音樂）不算。
B. 實機（用本測試自己的行程重現拓撲：假根行程 → 子行程 → 孫行程以預設播放裝置播放小聲測試音，真實 C# helper）：
   B1 音訊工作階段列舉找得到孫行程的工作階段
   B2 舊作法（鎖根行程）幾乎收不到聲音（記錄 bug）；新挑選鎖到孫行程且 helper 收得到聲音
   B3 先開始擷取、孫行程之後才開始播放 → OnSessionCreated 事件觸發改鎖孫行程並收到聲音（等事件，不輪詢）
C. 實機（v4.0.9，#133）：標成「通訊」的播放串流（Teams 會議就是這種）。Windows 的行程擷取只會收到無聲，
   所以要自己改收播放裝置，而且不能把別的程式的聲音當成 Teams。以前的測試音是一般聲音，沒有測到這件事。
執行：.\\.venv\\Scripts\\python.exe tests\\test_teams_audio_target.py
"""
import logging
import math
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import audio_capture as ac  # noqa: E402

try:
    from app import audio_sessions as S  # noqa: E402
except ImportError as exc:  # 舊版沒有此模組
    S = None
    print(f"  (app.audio_sessions 無法匯入：{exc})")

OK = True


def check(name, cond, detail=""):
    global OK
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + ("" if cond else f"  -> {detail}"), flush=True)
    OK &= bool(cond)
    return bool(cond)


# ---------------------------------------------------------------- A. 邏輯
def logic_tests():
    print("[A] 目標挑選邏輯（假行程樹）")
    if S is None:
        check("app.audio_sessions 存在（select_target_pid）", False, "module missing")
        return
    # 實測拓撲：ms-teams.exe(47856) → msedgewebview2(163592) → msedgewebview2(127848，通話聲音)
    #           ms-teams.exe(47856) → ms-teams.exe(69448)；ms-teams_modulehost.exe(5000) 不在樹下；chrome(182440) 播音樂
    snap = [
        (4, 0, "System"), (900, 4, "svchost.exe"), (1000, 900, "sihost.exe"),
        (47856, 1000, "ms-teams.exe"), (163592, 47856, "msedgewebview2.exe"), (127848, 163592, "msedgewebview2.exe"),
        (69448, 47856, "ms-teams.exe"), (5000, 900, "ms-teams_modulehost.exe"),
        (182000, 1000, "chrome.exe"), (182440, 182000, "chrome.exe"),
    ]
    SI = S.SessionInfo
    roots = [47856]
    sel = lambda ss, prefer=0: S.select_target_pid(ss, roots, "ms-teams", snapshot=snap, prefer_pid=prefer)  # noqa: E731
    check("WebView2 孫行程的 Active 工作階段勝過根行程子行程的 inactive 工作階段",
          sel([SI(69448, 0, "hp"), SI(127848, 1, "hp", 0.2), SI(182440, 1, "hp", 0.5)]) == 127848)
    check("Chrome 播的音樂（不屬於 Teams）不會被選", sel([SI(182440, 1, "hp", 0.9)]) == 0)
    check("系統音效（pid 0）與已結束（expired）的工作階段略過", sel([SI(0, 1, "hp", 0.5), SI(127848, 2, "hp", 0.5)]) == 0)
    check("兩個都 Active → 正在出聲的優先", sel([SI(69448, 1, "hp", 0.0), SI(127848, 1, "hp", 0.05)]) == 127848)
    check("不在 Teams 樹下的 ms-teams_modulehost.exe 也算 Teams", sel([SI(5000, 1, "hp", 0.1)]) == 5000)
    check("剛建立的工作階段（prefer_pid）在同條件下優先", sel([SI(69448, 0, "hp"), SI(127848, 0, "hp")], prefer=127848) == 127848
          and sel([SI(127848, 0, "hp"), SI(69448, 0, "hp")], prefer=69448) == 69448)
    check("belongs_to_target 追父行程鏈", S.belongs_to_target(127848, roots, "", snap) and not S.belongs_to_target(182440, roots, "ms-teams", snap))
    chain = [e for _p, e in S.parent_chain(127848, snap)]
    check("parent_chain 名稱", chain[:3] == ["msedgewebview2.exe", "msedgewebview2.exe", "ms-teams.exe"], chain)
    # 擷取端：ms-teams* 名稱規則只在根行程本身就是 ms-teams* 時啟用（測試以別的行程當 Teams 時不會誤抓真的 Teams）
    cap = ac.TeamsProcessLoopbackCapture("ms-teams.exe", on_frame=lambda f: None, on_level=lambda v: None,
                                         on_status=lambda s: None, on_error=lambda e: None)
    orig = ac.find_target_root_pids
    try:
        ac.find_target_root_pids = lambda name="ms-teams.exe": [47856]
        r1 = cap._target_roots(snap)
        ac.find_target_root_pids = lambda name="ms-teams.exe": [182000]
        r2 = cap._target_roots(snap)
        check("Teams 模式：根行程是 ms-teams.exe → 接受 ms-teams* 行程；根行程不是 → 不接受",
              r1 == ([47856], "ms-teams") and r2 == ([182000], ""), (r1, r2))
    finally:
        ac.find_target_root_pids = orig

    # 通話中短暫的通知音（ms-teams.exe 子行程）搶走目標後，通知音停止（OnStateChanged → Inactive）要改回通話的工作階段
    events = []
    w = S.SessionWatcher(lambda k, p: events.append((k, p)), lambda pids: set(pids), use_device_watch=False)
    w._watched[1] = (0, 69448, None)
    w._handle(("state", 1, S.STATE_INACTIVE))
    check("工作階段停止出聲（Inactive）會通知呼叫端", events == [("inactive", 69448)], events)

    class FakeProc:
        terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

    live = {"sessions": []}
    saved = (ac.find_target_root_pids, ac._snapshot_processes, S.list_render_sessions)
    try:
        ac.find_target_root_pids = lambda name="ms-teams.exe": [47856]
        ac._snapshot_processes = lambda: snap
        S.list_render_sessions = lambda with_peak=True: list(live["sessions"])
        cap2 = ac.TeamsProcessLoopbackCapture("ms-teams.exe", on_frame=lambda f: None, on_level=lambda v: None,
                                              on_status=lambda s: None, on_error=lambda e: None)

        def fire(kind, pid, current):
            cap2._proc, cap2._current_target, cap2._retarget_pid = FakeProc(), current, 0
            cap2._on_session_event(kind, pid)
            return cap2._retarget_pid

        live["sessions"] = [SI(127848, 1, "hp", 0.0), SI(69448, 1, "hp", 0.0)]
        r_active = fire("active", 69448, 127848)
        live["sessions"] = [SI(127848, 1, "hp", 0.0), SI(69448, 0, "hp", 0.0)]
        r_back = fire("inactive", 69448, 69448)
        live["sessions"] = [SI(69448, 1, "hp", 0.0), SI(127848, 1, "hp", 0.0)]
        r_keep = fire("devices", 0, 127848)
        check("通知音開始 → 改鎖；停止出聲 → 改回通話工作階段；其他事件同條件下保留目前目標",
              (r_active, r_back, r_keep) == (69448, 127848, 0), (r_active, r_back, r_keep))
    finally:
        ac.find_target_root_pids, ac._snapshot_processes, S.list_render_sessions = saved


# ---------------------------------------------------------------- B. 實機
NODE = r'''
import os, subprocess, sys
role = sys.argv[1]
if role in ("root", "child"):
    p = subprocess.Popen([sys.executable, __file__, "child" if role == "root" else "grand", *sys.argv[2:]])
    print(f"{role.upper()} {os.getpid()}", flush=True)
    p.wait()
else:
    import winsound
    print(f"GRAND {os.getpid()}", flush=True)
    if sys.argv[3] == "wait":
        sys.stdin.readline()
    winsound.PlaySound(sys.argv[2], winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
    print("PLAYING", flush=True)
    sys.stdin.readline()  # 測試關閉 stdin → 結束（子、根行程隨之結束）
    winsound.PlaySound(None, 0)
'''


def _write_tone(path, sec=2.0, freq=523.0, amp=0.04):
    n = int(48000 * sec)
    x = (amp * np.sin(2 * math.pi * freq * np.arange(n) / 48000.0) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(x.tobytes())


class Tree:
    """假根行程 → 子行程 → 孫行程（孫行程播放測試音）。全部用基底 python（不經 venv 啟動器，層數固定）。"""

    def __init__(self, tmp: Path, tone: Path, wait_go: bool):
        script = tmp / "tlt_tree_node.py"
        script.write_text(NODE, encoding="utf-8")
        exe = getattr(sys, "_base_executable", sys.executable)
        self.proc = subprocess.Popen([exe, str(script), "root", str(tone), "wait" if wait_go else "now"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.pids = {}
        self.events = {k: threading.Event() for k in ("ROOT", "CHILD", "GRAND", "PLAYING")}
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            parts = line.split()
            if not parts or parts[0] not in self.events:
                continue
            if len(parts) > 1:
                self.pids[parts[0]] = int(parts[1])
            self.events[parts[0]].set()

    def go(self):
        self.proc.stdin.write("go\n")
        self.proc.stdin.flush()

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)], capture_output=True)


def measure_helper(helper: Path, pid: int, secs: float = 2.5):
    """直接以 C# helper 擷取 pid（含子行程樹）secs 秒，回傳 (有聲音的 20 ms 段數, 總段數)。"""
    proc = subprocess.Popen([str(helper), "--pid", str(pid)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    cnt = [0, 0]

    def read():
        while True:
            try:
                data = proc.stdout.read(3840)
            except (OSError, ValueError):
                return
            if not data:
                return
            cnt[1] += 1
            if np.abs(np.frombuffer(data[: len(data) // 2 * 2], dtype=np.int16)).max(initial=0) > 50:
                cnt[0] += 1

    t = threading.Thread(target=read, daemon=True)
    t.start()
    time.sleep(secs)  # 量測時間窗（這是測試的取樣，不是 app）
    try:
        proc.stdin.close()
        proc.terminate()
        proc.wait(3)
    except Exception:
        pass
    t.join(2)
    return cnt[0], cnt[1]


def hardware_tests():
    print("[B] 實機（自建三層行程樹＋預設播放裝置測試音＋真實 C# helper）")
    helper = ac.resolve_audio_helper_exe()
    if not helper.exists():
        check("找得到 TeamsAudioCapture.exe", False, helper)
        return
    tmp = Path(tempfile.mkdtemp(prefix="tlt_target_"))
    tone = tmp / "tone.wav"
    _write_tone(tone)

    # ---- B1／B2：孫行程已在播放
    tree = Tree(tmp, tone, wait_go=False)
    try:
        if not check("三層行程樹啟動並開始播放", tree.events["PLAYING"].wait(10), tree.pids):
            return
        root, grand = tree.pids["ROOT"], tree.pids["GRAND"]
        snap = ac._snapshot_processes()
        parent = {p: pp for p, pp, _e in snap}
        check("拓撲：孫行程是根行程的孫行程（不是直接子行程）",
              parent.get(grand) == tree.pids["CHILD"] and parent.get(tree.pids["CHILD"]) == root, (root, tree.pids, parent.get(grand)))
        time.sleep(0.5)  # 等工作階段建立並出聲
        sessions = S.list_render_sessions() if S else []
        mine = [s for s in sessions if s.pid == grand]
        check("B1 工作階段列舉找得到孫行程的播放工作階段", bool(mine), [(s.pid, s.state) for s in sessions][:20])
        nz_root, tot_root = measure_helper(helper, root)
        check(f"B2 舊作法：鎖根行程（含子行程樹）幾乎收不到孫行程的聲音（{nz_root}/{tot_root}）",
              tot_root > 50 and nz_root <= tot_root * 0.05, (nz_root, tot_root))
        chosen = S.select_target_pid(sessions, [root]) if S else 0
        check("B2 新挑選鎖到孫行程", chosen == grand, (chosen, grand))
        nz, tot = measure_helper(helper, chosen or root)
        check(f"B2 鎖孫行程後 helper 收得到聲音（{nz}/{tot}）", tot > 50 and nz >= tot * 0.5, (nz, tot))
    finally:
        tree.close()

    # ---- B3：先開始擷取（Teams 模式、根行程＝假根行程），孫行程之後才開始播放
    tree = Tree(tmp, tone, wait_go=True)
    orig_roots = ac.find_target_root_pids
    status, errors = [], []
    got_signal = threading.Event()
    armed = [False]

    def on_frame(f):
        if armed[0] and float(np.sqrt(np.mean(f * f))) > 0.002:
            got_signal.set()

    connected = threading.Event()

    def on_status(s):
        status.append(s)
        if s.startswith("已鎖定"):
            connected.set()

    class LogCatcher(logging.Handler):
        def __init__(self):
            super().__init__(logging.INFO)
            self.lines = []

        def emit(self, record):
            self.lines.append(record.getMessage())

    catcher = LogCatcher()
    alog = logging.getLogger("tlt.audio")
    alog.addHandler(catcher)
    old_level = alog.level
    alog.setLevel(logging.INFO)
    cap = None
    try:
        if not check("B3 三層行程樹啟動（孫行程等待指令才播放）", tree.events["GRAND"].wait(10), tree.pids):
            return
        root, grand = tree.pids["ROOT"], tree.pids["GRAND"]
        ac.find_target_root_pids = lambda name="ms-teams.exe": [root]
        cap = ac.TeamsProcessLoopbackCapture("tlt-fake-teams.exe", on_frame=on_frame, on_level=lambda v: None,
                                             on_status=on_status, on_error=errors.append, display_label="Teams")
        cap.start()
        check("B3 開始播放前先連上根行程", connected.wait(8) and any(f"PID {root}" in s for s in status), status[-3:])
        watch = getattr(cap, "_sessions_watch", None)
        check("B3 工作階段監看已註冊（IAudioSessionNotification）", watch is not None and watch.wait_ready(8) and watch.available)
        # v3.27：監看一註冊好會自己重新挑選一次（"ready"）。電腦很忙的時候這一次還沒做完、孫行程就開始播放了，
        # 它列舉時直接看到新的工作階段而改鎖（紀錄寫 ready，不是 created）——功能沒錯，是這支測試搶先了。等它做完再開始播放。
        time.sleep(1.5)
        armed[0] = True
        tree.go()
        check("B3 孫行程開始播放", tree.events["PLAYING"].wait(5))
        ok = got_signal.wait(10)
        check("B3 新工作階段事件 → 自動改鎖孫行程並收到聲音（不輪詢）", ok, (status[-4:], errors[-2:]))
        check("B3 狀態顯示鎖定孫行程 PID", any(s.startswith("已鎖定") and f"PID {grand}" in s for s in status), status[-4:])
        check("B3 改鎖過程沒有報錯", not errors, errors[-3:])
        check("B3 由 OnSessionCreated 事件觸發改鎖", any("retarget (created)" in m and str(grand) in m for m in catcher.lines),
              [m for m in catcher.lines if "target" in m])
    finally:
        if cap is not None:
            cap.stop()
        alog.removeHandler(catcher)
        alog.setLevel(old_level)
        ac.find_target_root_pids = orig_roots
        tree.close()
    # 停止後工作階段監看執行緒應已結束（已取消註冊）
    alive = [t.name for t in threading.enumerate() if t.name == "AudioSessionWatch"]
    check("停止擷取後工作階段監看執行緒已結束", not alive, alive)
    shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- C. 通訊類的聲音（#133）
PLAYER = r"""
import ctypes, os, sys, threading, time
import ctypes.wintypes as wt
sys.path.insert(0, sys.argv[1])
import numpy as np
from app import device_watch as dw
cat, freq, amp = int(sys.argv[2]), float(sys.argv[3]), 0.02
HR, PP = ctypes.HRESULT, ctypes.POINTER(ctypes.c_void_p)
class Props(ctypes.Structure):
    _fields_ = [("cb", wt.UINT), ("off", wt.BOOL), ("cat", ctypes.c_int), ("opt", ctypes.c_int)]
on, quit_ = [False], [False]
def commands():
    for line in sys.stdin:
        on[0] = line.strip() == "on"
    quit_[0] = True
threading.Thread(target=commands, daemon=True).start()
dw.co_initialize_mta()
d, a, wf, r, n = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), wt.UINT()
dw._vcall(dw.create_enumerator(), 4, HR, [ctypes.c_int, ctypes.c_int, PP], 0, 0, ctypes.byref(d))
iid = dw._guid("{726778CD-F60A-4EDA-82DE-E47610CD78AA}")  # IAudioClient2
dw._vcall(d.value, 3, HR, [ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, PP], ctypes.byref(iid), 23, None, ctypes.byref(a))
props = Props(ctypes.sizeof(Props), 0, cat, 0)
dw._vcall(a.value, 16, HR, [ctypes.c_void_p], ctypes.byref(props))  # SetClientProperties：聲音的種類
dw._vcall(a.value, 8, HR, [PP], ctypes.byref(wf))
raw = ctypes.string_at(wf.value, 18)
ch, rate = int.from_bytes(raw[2:4], "little"), int.from_bytes(raw[4:8], "little")
dw._vcall(a.value, 3, HR, [ctypes.c_int, wt.DWORD, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_void_p, ctypes.c_void_p],
          0, 0, 2000000, 0, wf, None)
dw._vcall(a.value, 4, HR, [ctypes.POINTER(wt.UINT)], ctypes.byref(n))
iid = dw._guid("{F294ACFC-3146-4483-A7BF-ADDCA7C260E2}")  # IAudioRenderClient
dw._vcall(a.value, 14, HR, [ctypes.c_void_p, PP], ctypes.byref(iid), ctypes.byref(r))
dw._vcall(a.value, 10, HR, [])
print("READY", os.getpid(), flush=True)
i = 0
while not quit_[0]:  # 沒出聲時照樣送零：跟會議中沒人講話一樣，工作階段一直是使用中
    pad = wt.UINT()
    dw._vcall(a.value, 6, HR, [ctypes.POINTER(wt.UINT)], ctypes.byref(pad))
    f = n.value - pad.value
    if f > 0:
        b = ctypes.c_void_p()
        dw._vcall(r.value, 3, HR, [wt.UINT, PP], f, ctypes.byref(b))
        w = ((amp if on[0] else 0.0) * np.sin(2 * np.pi * freq * (np.arange(i, i + f) / rate))).astype(np.float32)
        x = np.repeat(w, ch).tobytes()
        ctypes.memmove(b.value, x, len(x))
        i += f
        dw._vcall(r.value, 4, HR, [wt.UINT, wt.DWORD], f, 0)
    time.sleep(0.02)
"""
COMMUNICATIONS, ORDINARY = 3, 0  # AudioCategory_Communications／Other


class Player:
    def __init__(self, tmp: Path, category: int, freq: float):
        script = tmp / "tlt_comm_player.py"
        script.write_text(PLAYER, encoding="utf-8")
        # 用 venv 的 pythonw 啟動器會多一層行程；聲音屬於印出 READY 的那個行程
        self.proc = subprocess.Popen([sys.executable, str(script), str(ROOT), str(category), str(freq)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        line = self.proc.stdout.readline().split()
        self.pid = int(line[1]) if line[:1] == ["READY"] else 0

    def say(self, word: str):
        self.proc.stdin.write(word + "\n")
        self.proc.stdin.flush()

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


def _tone_level(frames, freq):
    """這些音訊框裡 freq 的強度（0–1 振幅）；沒有框回 0。"""
    if not frames:
        return 0.0
    x = np.concatenate(frames)
    t = np.arange(x.size) / 16000.0
    return float(2 * abs(np.mean(x * np.exp(-2j * math.pi * freq * t))))


def communications_tests():
    print("[C] 實機：標成「通訊」的聲音（Teams 會議的那一種，#133）")
    helper = ac.resolve_audio_helper_exe()
    tmp = Path(tempfile.mkdtemp(prefix="tlt_comm_"))
    TEAMS_HZ, MUSIC_HZ = 440.0, 1000.0
    frames, status, errors = [], [], []
    orig_roots, silent = ac.find_target_root_pids, getattr(ac.TeamsProcessLoopbackCapture, "_silent_pids", set())
    saved_silent = set(silent)
    teams = music = cap = None

    def new_cap():
        c = ac.TeamsProcessLoopbackCapture("tlt-fake-teams.exe", on_frame=lambda f: frames.append(f.copy()), on_level=lambda v: None,
                                           on_status=status.append, on_error=errors.append, display_label="Teams")
        c.start()
        return c

    def window(secs):
        """接下來 secs 秒收到的音訊框（這是測試的取樣，不是 app）。"""
        frames.clear()
        time.sleep(secs)
        return list(frames)

    def wait_tone(limit):
        t0 = time.monotonic()
        while time.monotonic() - t0 < limit:
            if _tone_level(window(0.4), TEAMS_HZ) > 0.003:
                return time.monotonic() - t0
        return None

    try:
        teams, music = Player(tmp, COMMUNICATIONS, TEAMS_HZ), Player(tmp, ORDINARY, MUSIC_HZ)
        if not check("C0 兩個播放程式都開好", teams.pid and music.pid, (teams.pid, music.pid)):
            return
        teams.say("on")
        time.sleep(0.3)
        nz, tot = measure_helper(helper, teams.pid, 1.5)
        print(f"  info  C0 只抓這個程式：有聲音的段數 {nz}/{tot}（Windows 11 26300 量到 0；以後 Windows 改了就不會走到 C1 的換法）")
        ac.find_target_root_pids = lambda name="ms-teams.exe": [teams.pid]
        cap = new_cap()
        took = wait_tone(12)
        check(f"C1 鎖定後收得到通訊類的聲音（{took if took is None else round(took, 1)} 秒）", took is not None, (status[-3:], errors[-2:]))
        if nz == 0:
            check("C1 狀態說明改收播放裝置", any("改收播放裝置" in s for s in status), status[-3:])
        teams.say("off")
        time.sleep(1.5)
        music.say("on")
        window(0.8)
        got = window(1.5)
        check("C2 別的程式在放音樂、Teams 沒人講話：收到的是無聲", got and _tone_level(got, MUSIC_HZ) < 0.0005, _tone_level(got, MUSIC_HZ))
        teams.say("on")
        window(0.5)
        got = window(1.0)
        check("C3 音樂還在放、Teams 有人講話：收得到 Teams", _tone_level(got, TEAMS_HZ) > 0.003, _tone_level(got, TEAMS_HZ))
        teams.say("off")
        window(1.6)
        got = window(1.0)
        check("C4 Teams 講完：又變回無聲（音樂不會一直被當成會議）", got and _tone_level(got, MUSIC_HZ) < 0.0005, _tone_level(got, MUSIC_HZ))
        teams.close()  # 會議結束、Teams 的工作階段不見了，音樂還在放
        window(1.0)
        got = window(4.0)
        check("C4b 會議結束後音樂還在放：不會被當成會議收進來", got and _tone_level(got, MUSIC_HZ) < 0.0005, _tone_level(got, MUSIC_HZ))
        t0 = time.monotonic()
        cap.stop()
        took = time.monotonic() - t0
        n = len(frames)
        time.sleep(0.3)
        check("C5 停止很快、之後沒有再送聲音", took < 2.5 and len(frames) == n, (took, len(frames) - n))
        left = [t.name for t in threading.enumerate() if t.name.startswith(("Wasapi_", "AudioSessionWatch"))]
        check("C5 沒有留下擷取執行緒", not left, left)
        music.say("off")
        teams = Player(tmp, COMMUNICATIONS, TEAMS_HZ)
        teams.say("on")
        if nz == 0:
            ac.TeamsProcessLoopbackCapture._silent_pids.add(teams.pid)  # 當成這次執行中已經確認過
            status.clear()
            cap = new_cap()
            took = wait_tone(6)
            check(f"C6 同一個程式再鎖一次：直接用播放裝置（{took if took is None else round(took, 1)} 秒）",
                  took is not None and not any("正在連接" in s for s in status), status[-3:])
        check("C7 全程沒有報錯", not errors, errors[-3:])
    finally:
        if cap is not None:
            cap.stop()
        ac.find_target_root_pids = orig_roots
        silent.clear()
        silent.update(saved_silent)
        for pl in (teams, music):
            if pl is not None:
                pl.close()
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    logic_tests()
    sys.path.insert(0, str(ROOT / "tests"))
    import listening_guard

    listening_guard.run_hardware(hardware_tests)  # v3.73（#98）：已安裝的 TLT 正在監聽就不播測試音
    listening_guard.run_hardware(communications_tests)
    print("ALL_TEAMS_AUDIO_TARGET_CHECKS_PASSED" if OK else "TEAMS_AUDIO_TARGET_CHECKS_FAILED", flush=True)
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
