"""v3.9.0 音訊中斷自動恢復驗收測試（藍牙耳機走出範圍再回來、預設裝置切換、裝置拔除）。

A. 邏輯（假 PortAudio＋假裝置事件，不需硬體，可重現）：
   假 PortAudio 模擬真實行為：只有「行程內第一個」PyAudio 實例會列舉裝置（之後新接的裝置看不到）、
   裝置消失時串流只是停止回呼（is_active() 變 False、不丟例外）、開啟已消失的裝置會丟例外。
   A1 穩定時不會無故重開　A2 預設裝置切換　A3 串流被系統停止（沒有任何事件）
   A4 雙向對話兩路同時持有 PortAudio 時，新接上的藍牙耳機仍能被重新列舉到
   A5 所有裝置都消失 → 等待、不結束執行緒、不空轉；裝置接上 → 恢復
   A6 指定裝置：預設切換不影響；指定裝置斷線 → 改用預設；接回 → 回到指定裝置
   A7 開啟暫時失敗 → 退避重試後恢復　A8 等待中停止很快結束　A9 裝置事件合併（藍牙一次連發十幾個通知只派送一次）
   每段結束確認 PortAudio 實例全部釋放（沒有洩漏）。
B. 實機（真實 Windows 裝置事件＋真實 WASAPI，--logic 略過；需要 2 個以上播放裝置）：
   以 IPolicyConfig 切換預設播放裝置、停用再啟用裝置（等同拔除／接回，模擬藍牙走出範圍再回來），
   同時以 winsound 播放小聲測試音，確認「系統音訊」擷取在 3 秒內跟到新裝置並收到聲音；
   Teams 專屬擷取（C# 行程迴路，擷取本測試行程的聲音）在切換後持續收到聲音；麥克風跟隨預設錄音裝置。
   結束一定還原原本的預設裝置並重新啟用被停用的裝置。

執行：.\\.venv\\Scripts\\python.exe tests\\test_audio_recovery.py [--logic]
"""
import ctypes
import ctypes.wintypes as wt
import math
import os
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
from app import device_watch as dw  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


def wait_until(pred, timeout=3.0, step=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return bool(pred())


# =====================================================================
# A. 假 PortAudio／假裝置事件
# =====================================================================
class FakeSystem:
    """模擬 Windows 上的音訊裝置與 PortAudio 的「只在第一次初始化時列舉」行為。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.render = {}  # 名稱 -> 測試音振幅（用來辨認收到的是哪個裝置）
        self.capture = {}
        self.default_render = ""
        self.default_capture = ""
        self.pa_refs = 0
        self.snapshot = []
        self.enum_count = 0
        self.open_fail = 0

    def build_snapshot(self):
        devs = []
        for name in self.render:
            devs.append(dict(name=name, flow="out", loop=False))
            devs.append(dict(name=f"{name} [Loopback]", flow="out", loop=True, base=name))
        for name in self.capture:
            devs.append(dict(name=name, flow="in", loop=False, base=name))
        for i, d in enumerate(devs):
            d["index"] = i
        return devs, self.default_render, self.default_capture

    def present(self, dev):
        base = dev.get("base", dev["name"])
        return base in (self.render if dev["flow"] == "out" else self.capture)

    def amp(self, dev):
        base = dev.get("base", dev["name"])
        return (self.render if dev["flow"] == "out" else self.capture).get(base, 0.0)


class FakeStream:
    def __init__(self, system, dev, cb):
        self.system, self.dev, self.cb = system, dev, cb
        self.running = False
        self.active = False
        self._t = None

    def start_stream(self):
        self.running = self.active = True
        self._t = threading.Thread(target=self._pump, daemon=True)
        self._t.start()

    def _pump(self):
        while self.running:
            with self.system.lock:
                alive = self.system.present(self.dev)
                amp = self.system.amp(self.dev)
            if not alive:  # 裝置消失：PortAudio 只是停止回呼
                self.active = False
                return
            self.cb(np.full(960 * 2, amp, dtype=np.float32).tobytes(), 960, None, 0)
            time.sleep(0.02)

    def is_active(self):
        return self.active

    def stop_stream(self):
        self.running = False
        if self._t is not None:
            self._t.join(timeout=1.0)
        self.active = False

    def close(self):
        self.stop_stream()


class FakePyAudio:
    def __init__(self, system):
        self.s = system
        with system.lock:
            if system.pa_refs == 0:
                system.snapshot = system.build_snapshot()
                system.enum_count += 1
            system.pa_refs += 1
            self.devs, self.def_out, self.def_in = system.snapshot
        self._alive = True

    def terminate(self):
        if self._alive:
            self._alive = False
            with self.s.lock:
                self.s.pa_refs -= 1

    def get_host_api_info_by_type(self, t):
        out = next((d["index"] for d in self.devs if d["flow"] == "out" and not d["loop"] and d["name"] == self.def_out), -1)
        inp = next((d["index"] for d in self.devs if d["flow"] == "in" and d["name"] == self.def_in), -1)
        return {"index": 0, "defaultOutputDevice": out, "defaultInputDevice": inp}

    def get_device_count(self):
        return len(self.devs)

    def get_device_info_by_index(self, i):
        d = self.devs[i]
        return {
            "index": i,
            "name": d["name"],
            "hostApi": 0,
            "defaultSampleRate": 48000,
            "maxInputChannels": 2 if (d["loop"] or d["flow"] == "in") else 0,
            "isLoopbackDevice": d["loop"],
        }

    def get_default_wasapi_loopback(self):
        d = next((d for d in self.devs if d["loop"] and d.get("base") == self.def_out), None)
        if d is None:
            raise LookupError("no default loopback")
        return {"index": d["index"]}

    def open(self, input_device_index=None, stream_callback=None, **kw):
        d = self.devs[input_device_index]
        with self.s.lock:
            if self.s.open_fail > 0:
                self.s.open_fail -= 1
                raise OSError("[Errno -9999] Unanticipated host error")
            if not self.s.present(d):
                raise OSError("[Errno -9996] Invalid device")
        return FakeStream(self.s, d, stream_callback)


class FakePaModule:
    paWASAPI = 13
    paFloat32 = 1
    paContinue = 0

    def __init__(self, system):
        self._s = system

    def PyAudio(self):
        return FakePyAudio(self._s)


class FakeWatcher:
    available = True

    def __init__(self):
        self.subs = {}
        self.n = 0

    def subscribe(self, fn):
        self.n += 1
        self.subs[self.n] = fn
        return self.n

    def unsubscribe(self, tok):
        self.subs.pop(tok, None)

    def fire(self, change):
        for fn in list(self.subs.values()):
            fn(change)


class Probe:
    """收集一個擷取的狀態、錯誤與收到的振幅。"""

    def __init__(self):
        self.statuses, self.errors = [], []
        self.last_amp = None
        self.frames = 0

    def on_frame(self, f):
        self.frames += 1
        m = float(np.mean(f))
        if m > 0:
            self.last_amp = round(m, 3)

    def kwargs(self):
        return dict(on_frame=self.on_frame, on_level=lambda _v: None, on_status=self.statuses.append, on_error=self.errors.append)


def default_change(flow, name):
    return dw.DeviceChange(default_changed={flow}, default_name={flow: name})


def dev_event(name, flow, state):
    return dw.DeviceChange(devices=[dw.DeviceEvent("id-" + name, name, flow, state)])


R, C = dw.FLOW_RENDER, dw.FLOW_CAPTURE


def make(system, watcher, mode="system_loopback", index=None):
    pr = Probe()
    cap = ac.WasapiPyAudioCapture(mode, index, pa_module=FakePaModule(system), watcher=watcher, **pr.kwargs())
    cap.start()
    return cap, pr


def stop_all(*caps):
    for c in caps:
        c.stop()
    leak_free = wait_until(lambda: ac._GATE._live == 0, 2.0)
    threads_dead = all(not (c._thread and c._thread.is_alive()) for c in caps)
    return leak_free and threads_dead


def logic_tests():
    print("[A] 邏輯（假 PortAudio＋假裝置事件）")
    W = FakeWatcher()

    # A1 + A2
    s = FakeSystem()
    s.render = {"喇叭 (Realtek)": 0.1, "耳機 (WF-1000XM4)": 0.2}
    s.default_render = "耳機 (WF-1000XM4)"
    cap, pr = make(s, W)
    check("A1 開始後接上預設裝置並收到聲音", wait_until(lambda: pr.last_amp == 0.2), (cap.current_device_name, pr.last_amp))
    time.sleep(1.0)
    check("A1 沒有事件時不會重開（開啟 1 次）", cap.open_count == 1, cap.open_count)
    s.default_render = "喇叭 (Realtek)"
    W.fire(default_change(R, "喇叭 (Realtek)"))
    check("A2 預設裝置切換 → 改收新裝置", wait_until(lambda: pr.last_amp == 0.1 and cap.current_device_name == "喇叭 (Realtek)"), (cap.current_device_name, pr.last_amp))
    check("A2 狀態列提示切換", any("預設音訊裝置已切換" in m for m in pr.statuses), pr.statuses[-3:])
    n = cap.open_count
    W.fire(default_change(R, "喇叭 (Realtek)"))
    time.sleep(0.4)
    check("A2 預設仍是同一裝置的事件不會重開", cap.open_count == n, cap.open_count)

    # A3：耳機走出範圍，沒有任何事件，只有串流被系統停掉
    s.default_render = "耳機 (WF-1000XM4)"
    W.fire(default_change(R, "耳機 (WF-1000XM4)"))
    wait_until(lambda: pr.last_amp == 0.2)
    with s.lock:
        del s.render["耳機 (WF-1000XM4)"]
        s.default_render = "喇叭 (Realtek)"
    check("A3 串流被系統停止（無事件）→ 自動接到剩下的裝置", wait_until(lambda: pr.last_amp == 0.1 and cap.current_device_name == "喇叭 (Realtek)"), (cap.current_device_name, pr.last_amp, pr.statuses[-2:]))
    check("A3 沒有丟錯誤給使用者", not pr.errors, pr.errors)
    # 耳機回來並成為預設
    with s.lock:
        s.render["耳機 (WF-1000XM4)"] = 0.2
        s.default_render = "耳機 (WF-1000XM4)"
    W.fire(default_change(R, "耳機 (WF-1000XM4)"))
    check("A3 耳機接回 → 自動回到耳機", wait_until(lambda: pr.last_amp == 0.2 and cap.current_device_name == "耳機 (WF-1000XM4)"), (cap.current_device_name, pr.last_amp))
    check("A1-3 停止後執行緒結束、PortAudio 全部釋放", stop_all(cap), ac._GATE._live)

    # A4：雙向對話，兩路都持有 PortAudio；開始時不存在的新藍牙耳機也要列舉得到
    s = FakeSystem()
    s.render = {"喇叭 (Realtek)": 0.1}
    s.capture = {"麥克風陣列 (Realtek)": 0.05}
    s.default_render, s.default_capture = "喇叭 (Realtek)", "麥克風陣列 (Realtek)"
    lb, prl = make(s, W, "system_loopback")
    mic, prm = make(s, W, "microphone")
    wait_until(lambda: prl.last_amp == 0.1 and prm.last_amp == 0.05)
    enum_before = s.enum_count
    with s.lock:
        s.render["PX BTX-600S 耳機"] = 0.3
        s.default_render = "PX BTX-600S 耳機"
    W.fire(default_change(R, "PX BTX-600S 耳機"))
    check("A4 兩路同時開著時仍重新列舉，接到新耳機", wait_until(lambda: prl.last_amp == 0.3 and lb.current_device_name == "PX BTX-600S 耳機"), (lb.current_device_name, prl.last_amp, s.enum_count - enum_before))
    check("A4 麥克風那一路也恢復收音", wait_until(lambda: mic.current_device_name == "麥克風陣列 (Realtek)" and prm.frames > 0), mic.current_device_name)
    f0 = prm.frames
    check("A4 麥克風重開後繼續有資料", wait_until(lambda: prm.frames > f0 + 10), prm.frames - f0)
    check("A4 停止後全部釋放", stop_all(lb, mic), ac._GATE._live)

    # A5：所有播放裝置都消失
    s = FakeSystem()
    s.render = {"耳機 (WF-1000XM4)": 0.2}
    s.default_render = "耳機 (WF-1000XM4)"
    cap, pr = make(s, W)
    wait_until(lambda: pr.last_amp == 0.2)
    with s.lock:
        s.render.clear()
        s.default_render = ""
    check("A5 沒有裝置 → 進入等待（顯示等待訊息）", wait_until(lambda: cap.is_waiting_for_device), pr.statuses[-2:])
    check("A5 等待中執行緒仍在", cap._thread.is_alive())
    n_open, n_enum = cap.open_count, s.enum_count
    time.sleep(1.0)
    check("A5 等待中不空轉（沒有重複列舉）", s.enum_count == n_enum and cap.open_count == n_open, (s.enum_count - n_enum, cap.open_count - n_open))
    check("A5 等待中 PortAudio 已釋放", ac._GATE._live == 0, ac._GATE._live)
    with s.lock:
        s.render["耳機 (WF-1000XM4)"] = 0.2
        s.default_render = "耳機 (WF-1000XM4)"
    W.fire(dev_event("耳機 (WF-1000XM4)", R, dw.STATE_ACTIVE))
    check("A5 裝置接上事件 → 恢復收音", wait_until(lambda: pr.last_amp == 0.2 and not cap.is_waiting_for_device), (cap.current_device_name, pr.statuses[-2:]))
    # A8：等待中停止
    with s.lock:
        s.render.clear()
        s.default_render = ""
    wait_until(lambda: cap.is_waiting_for_device)
    t0 = time.monotonic()
    ok_stop = stop_all(cap)
    check("A8 等待中停止 < 1.5 秒且全部釋放", ok_stop and time.monotonic() - t0 < 1.5, time.monotonic() - t0)

    # A6：指定裝置
    s = FakeSystem()
    s.render = {"喇叭 (Realtek)": 0.1, "Virtual Speaker (Acme VSpk Device)": 0.4}
    s.default_render = "喇叭 (Realtek)"
    probe_pa = FakePyAudio(s)
    vidx = next(d["index"] for d in probe_pa.devs if d["loop"] and d["base"].startswith("Virtual"))
    probe_pa.terminate()
    cap, pr = make(s, W, index=vidx)
    check("A6 使用指定裝置", wait_until(lambda: pr.last_amp == 0.4), cap.current_device_name)
    n = cap.open_count
    with s.lock:
        s.render["耳機 (WF-1000XM4)"] = 0.2
        s.default_render = "耳機 (WF-1000XM4)"
    W.fire(default_change(R, "耳機 (WF-1000XM4)"))
    time.sleep(0.5)
    check("A6 預設切換不影響指定裝置", cap.open_count == n and pr.last_amp == 0.4, (cap.open_count, pr.last_amp))
    with s.lock:
        del s.render["Virtual Speaker (Acme VSpk Device)"]
    W.fire(dev_event("Virtual Speaker (Acme VSpk Device)", R, dw.STATE_DISABLED))
    check("A6 指定裝置中斷 → 暫用預設裝置", wait_until(lambda: pr.last_amp == 0.2), (cap.current_device_name, pr.last_amp))
    with s.lock:
        s.render["Virtual Speaker (Acme VSpk Device)"] = 0.4
    W.fire(dev_event("Virtual Speaker (Acme VSpk Device)", R, dw.STATE_ACTIVE))
    check("A6 指定裝置接回 → 回到指定裝置（index 變了也找得到）", wait_until(lambda: pr.last_amp == 0.4 and cap.current_device_name.startswith("Virtual")), (cap.current_device_name, pr.last_amp))
    check("A6 停止後全部釋放", stop_all(cap), ac._GATE._live)

    # A7：開啟暫時失敗
    s = FakeSystem()
    s.render = {"耳機 (WF-1000XM4)": 0.2}
    s.default_render = "耳機 (WF-1000XM4)"
    s.open_fail = 2
    t0 = time.monotonic()
    cap, pr = make(s, W)
    check("A7 開啟失敗兩次後恢復收音", wait_until(lambda: pr.last_amp == 0.2, 8.0), (pr.errors, cap.open_count))
    check("A7 退避重試（第 2 次失敗後等約 3 秒，不是立刻狂試）", 2.5 <= time.monotonic() - t0 <= 6.0, round(time.monotonic() - t0, 2))
    check("A7 停止後全部釋放", stop_all(cap), ac._GATE._live)

    # A9：裝置事件合併（真正的 DeviceWatcher 派送迴圈，餵原始通知）
    got = []
    watcher = dw.DeviceWatcher(use_com=False, resolver=lambda batch: dw.DeviceChange(default_changed={b[2] for b in batch if b[0] == "default"}))
    watcher.subscribe(got.append)
    t0 = time.monotonic()
    for i in range(14):  # 藍牙重連：狀態變更＋三種角色的預設變更連發
        watcher.feed(("state", f"dev{i % 3}", 1) if i % 2 else ("default", "devX", R))
        time.sleep(0.03)
    wait_until(lambda: got, 3.0)
    dt = time.monotonic() - t0
    time.sleep(dw.SETTLE_S + 0.2)
    check("A9 14 個連發通知只派送 1 次", len(got) == 1 and got[0].raw_count == 14, [g.raw_count for g in got])
    check("A9 安靜期後 1 秒內派送", dt < 0.42 + dw.SETTLE_S + 0.6, round(dt, 2))
    watcher.feed(("default", "devY", C))
    check("A9 之後的新事件另外派送", wait_until(lambda: len(got) == 2, 2.0) and got[1].default_changed == {C}, len(got))
    watcher.shutdown()


# =====================================================================
# B. 實機
# =====================================================================
CLSID_PolicyConfigClient = "{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}"
IID_IPolicyConfig = "{F8679F50-850A-41CF-9C72-430F290290C8}"


class PolicyConfig:
    """未公開但穩定（Win7～11）的 IPolicyConfig：設定預設裝置、停用／啟用裝置（與「聲音」控制台相同）。"""

    def __init__(self):
        p = ctypes.c_void_p()
        hr = dw._ole32.CoCreateInstance(
            ctypes.byref(dw._guid(CLSID_PolicyConfigClient)), None, dw.CLSCTX_ALL, ctypes.byref(dw._guid(IID_IPolicyConfig)), ctypes.byref(p)
        )
        if hr != 0:
            raise OSError(f"IPolicyConfig unavailable 0x{hr & 0xFFFFFFFF:08X}")
        self.p = int(p.value)

    def set_default(self, dev_id, roles=(dw.ROLE_CONSOLE, dw.ROLE_MULTIMEDIA)):
        for role in roles:
            dw._vcall(self.p, 13, ctypes.HRESULT, [wt.LPCWSTR, ctypes.c_int], dev_id, role)

    def set_visible(self, dev_id, visible):
        dw._vcall(self.p, 14, ctypes.HRESULT, [wt.LPCWSTR, ctypes.c_int], dev_id, 1 if visible else 0)

    def close(self):
        dw.release(self.p)


def _write_tone(path, sec=2.0, freq=440.0, amp=0.04):
    n = int(48000 * sec)
    t = np.arange(n) / 48000.0
    x = (amp * np.sin(2 * math.pi * freq * t) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(x.tobytes())


class SignalProbe(Probe):
    def __init__(self):
        super().__init__()
        self.last_signal = 0.0

    def on_frame(self, f):
        self.frames += 1
        if float(np.sqrt(np.mean(f * f))) > 0.002:
            self.last_signal = time.monotonic()


def hardware_tests():
    print("[B] 實機（真實裝置事件＋WASAPI）")
    import winsound

    co = dw.co_initialize_mta()
    enum = dw.create_enumerator()
    try:
        policy = PolicyConfig()
    except OSError as exc:
        print(f"  SKIP  無法使用 IPolicyConfig：{exc}")
        return
    renders = dw.list_endpoints(enum, R)
    orig = {role: dw.default_device(enum, R, role)[0] for role in (0, 1, 2)}
    orig_cap = {role: dw.default_device(enum, C, role)[0] for role in (0, 1, 2)}
    names = dict(renders)
    a_id = orig[dw.ROLE_MULTIMEDIA]
    others = [(i, n) for i, n in renders if i != a_id and "Hands-Free" not in n]
    if not a_id or not others:
        print(f"  SKIP  需要 2 個以上播放裝置（目前 {len(renders)} 個）")
        return

    def rank(item):  # 優先用虛擬喇叭（沒有實體聲音），其次內建喇叭
        n = item[1]
        return 0 if ("Virtual" in n or "VSpk" in n) else 1 if "Realtek" in n else 2

    b_id, b_name = sorted(others, key=rank)[0]
    a_name = names[a_id]
    print(f"  原預設：{a_name}；測試用裝置：{b_name}（會切換預設、停用再啟用，結束後全部還原）", flush=True)

    tone = Path(tempfile.gettempdir()) / "tlt_recovery_tone.wav"
    _write_tone(tone)

    def play():
        winsound.PlaySound(None, 0)
        winsound.PlaySound(str(tone), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)

    watcher = dw.get_watcher()
    lb_pr = SignalProbe()
    lb = ac.WasapiPyAudioCapture("system_loopback", None, **lb_pr.kwargs())
    helper_pr = SignalProbe()
    helper = None
    if ac.resolve_audio_helper_exe().exists():
        # 目標固定為本行程：find_root_pid_for_pid 會往上找同名（python.exe）祖先，由 run_all.py 執行時會找到
        # run_all 的行程；Windows PROCESS_LOOPBACK「含子行程樹」實測只收得到目標的直接子行程（孫行程收不到，
        # 2026-12-04 實驗，見 HANDOFF §4 Q），所以從 run_all 跑時這段過去一定失敗、單獨跑才通過。
        ac.find_root_pid_for_pid = lambda pid: pid
        helper = ac.TeamsProcessLoopbackCapture("python.exe", explicit_pid=os.getpid(), display_label="test", **helper_pr.kwargs())
    b_disabled = False
    timings = {}
    try:
        lb.start()
        if helper is not None:
            helper.start()
        check("B0 系統裝置通知已註冊", watcher.available)
        play()
        check("B0 系統音訊接上原預設並收到測試音", wait_until(lambda: lb.current_device_name == a_name and time.monotonic() - lb_pr.last_signal < 0.3, 6.0), (lb.current_device_name, a_name))
        if helper is not None:
            check("B0 Teams 專屬擷取（C# 行程迴路）收到測試音", wait_until(lambda: time.monotonic() - helper_pr.last_signal < 0.3, 6.0), helper_pr.errors[-2:])

        def step(tag, expect_name, action):
            n0 = watcher.dispatch_count
            t0 = time.monotonic()
            action()
            play()
            moved = wait_until(lambda: lb.current_device_name == expect_name() and lb_pr.last_signal > t0, 5.0)
            timings[tag] = round(time.monotonic() - t0, 2)
            check(f"{tag}：系統音訊 {timings[tag]} 秒內接到「{expect_name()}」並收到聲音（≤3 秒）", moved and timings[tag] <= 3.0, (lb.current_device_name, lb_pr.statuses[-3:]))
            if helper is not None:
                ok_h = wait_until(lambda: helper_pr.last_signal > t0 + 0.2, 4.0)
                check(f"{tag}：Teams 專屬擷取切換後仍收到聲音", ok_h, helper_pr.statuses[-2:] + helper_pr.errors[-2:])
            time.sleep(dw.SETTLE_S + 0.3)
            check(f"{tag}：裝置通知合併派送（{watcher.dispatch_count - n0} 次）", 1 <= watcher.dispatch_count - n0 <= 3, watcher.dispatch_count - n0)

        step("B1 切換預設播放裝置", lambda: b_name, lambda: policy.set_default(b_id))

        def disable_b():
            nonlocal b_disabled
            policy.set_visible(b_id, False)
            b_disabled = True

        # 停用「目前使用中」的裝置＝拔除／藍牙走出範圍：Windows 改選另一個預設
        step("B2 使用中的裝置被拔除（停用）", lambda: dw.default_device(enum, R)[1], disable_b)
        check("B2 停用後不是停在已拔除的裝置", lb.current_device_name != b_name, lb.current_device_name)

        def reconnect_b():
            nonlocal b_disabled
            policy.set_visible(b_id, True)
            b_disabled = False
            policy.set_default(b_id)

        step("B3 裝置接回並成為預設（藍牙回來）", lambda: b_name, reconnect_b)
        step("B4 切回原本的預設裝置", lambda: a_name, lambda: policy.set_default(a_id))
        check("B 全程沒有擷取錯誤", not lb_pr.errors, lb_pr.errors[-3:])

        # 麥克風跟隨預設錄音裝置
        caps = [(i, n) for i, n in dw.list_endpoints(enum, C) if i != orig_cap[dw.ROLE_MULTIMEDIA]]
        if caps:
            cap_names = dict(dw.list_endpoints(enum, C))
            m_id, m_name = sorted(caps, key=rank)[0]
            mic_pr = SignalProbe()
            mic = ac.WasapiPyAudioCapture("microphone", None, **mic_pr.kwargs())
            mic.start()
            try:
                wait_until(lambda: mic.open_count >= 1, 5.0)
                t0 = time.monotonic()
                policy.set_default(m_id)
                ok_m = wait_until(lambda: mic.current_device_name == m_name, 5.0)
                check(f"B5 麥克風 {round(time.monotonic() - t0, 2)} 秒內跟到新的預設錄音裝置", ok_m, (mic.current_device_name, m_name))
                policy.set_default(orig_cap[dw.ROLE_MULTIMEDIA])
                ok_m2 = wait_until(lambda: mic.current_device_name == cap_names.get(orig_cap[dw.ROLE_MULTIMEDIA]), 5.0)
                check("B5 麥克風跟回原本的錄音裝置", ok_m2, mic.current_device_name)
                # 雙向對話：兩路同時重開（曾在 Pa_Initialize 存取違規，現以 pa_lock 序列化）
                o_lb, o_mic = lb.open_count, mic.open_count
                for _ in range(6):
                    ac._GATE.request_refresh()
                    time.sleep(0.12)
                f_lb, f_mic = lb_pr.frames, mic_pr.frames
                ok_both = wait_until(lambda: lb_pr.frames > f_lb + 20 and mic_pr.frames > f_mic + 20, 5.0)
                check(
                    "B6 兩路同時連續重開 6 次：不崩潰、兩路都繼續收音",
                    ok_both and lb.open_count > o_lb and mic.open_count > o_mic,
                    (lb.open_count - o_lb, mic.open_count - o_mic),
                )
            finally:
                mic.stop()
    finally:
        winsound.PlaySound(None, 0)
        if b_disabled:
            policy.set_visible(b_id, True)
        for role, dev_id in orig.items():
            if dev_id:
                policy.set_default(dev_id, (role,))
        for role, dev_id in orig_cap.items():
            if dev_id:
                policy.set_default(dev_id, (role,))
        lb.stop()
        if helper is not None:
            helper.stop()
        restored = all(dw.default_device(enum, R, r)[0] == d for r, d in orig.items() if d)
        restored &= all(dw.default_device(enum, C, r)[0] == d for r, d in orig_cap.items() if d)
        restored &= b_id in dict(dw.list_endpoints(enum, R))
        check("B 還原：預設播放／錄音裝置恢復原狀、測試裝置已重新啟用", restored)
        print(f"  恢復時間：{timings}", flush=True)
        policy.close()
        dw.release(enum)
        if co:
            dw.co_uninitialize()


def main():
    sys.path.insert(0, str(ROOT / "tests"))
    import listening_guard

    logic_tests()
    if "--logic" not in sys.argv:
        listening_guard.run_hardware(hardware_tests)  # v3.73（#98）：已安裝的 TLT 正在監聽就不切換裝置
    print("ALL_AUDIO_RECOVERY_CHECKS_PASSED" if OK else "AUDIO_RECOVERY_CHECKS_FAILED", flush=True)
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
