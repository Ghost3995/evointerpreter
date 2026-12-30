"""v3.9.0 A2～A6 自動恢復驗收測試（全部模擬，不需要硬體、不需要管理員權限、不碰真實裝置）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_auto_recovery.py   （約 40 秒）
A3 停擺救回：有聲音卻超過 15 秒沒有辨識結果 → 重接擷取；有結果／安靜／斷續講話不觸發；連續觸發時拉長間隔
A2 睡眠喚醒：真實 WM_POWERBROADCAST 送到 Qt 視窗 → 原生事件過濾器 → pipeline 重接擷取（連發只處理一次）
A4 恢復提示：接回後狀態列「✅ 已恢復（x 秒）」；超過 30 秒接不回只通知一次（沒有任何裝置事件時也會準時通知）；
   很快接回不通知
A5 恢復紀錄：每次恢復寫 logs\\recovery.jsonl（種類、原因、秒數）；設定「關於與支持」顯示累計次數（中／英）
A6 Teams 重開（真實子行程＋假的音訊擷取元件）、網路斷線（立即失敗／黑洞逾時／恢復）、本機 LLM 關閉再開
pipeline 段落用真的 TranslationPipeline＋真的 WasapiPyAudioCapture，只把 PortAudio 與裝置事件換成假的
（與 test_audio_recovery.py 相同的假物件）。
"""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from app import config as cfg_mod  # noqa: E402

_tmp = Path(tempfile.mkdtemp())
cfg_mod.USER_DATA_DIR = _tmp
cfg_mod.CONFIG_PATH = _tmp / "config.json"

import httpx  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from app import audio_capture as ac  # noqa: E402
from app import i18n, recovery  # noqa: E402
from app import pipeline as pl  # noqa: E402
from app import translator as trmod  # noqa: E402
from app.recovery import RECOVERY_LOG, StallDetector  # noqa: E402
from app.vad_asr import SegmentedEvent  # noqa: E402
from test_audio_recovery import R, FakePaModule, FakeSystem, FakeWatcher, default_change, dev_event, wait_until  # noqa: E402

import test_audio_recovery as tar  # noqa: E402

FRAME = 512 / 16000


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}")
    return bool(cond)


tar.check = lambda *a, **k: True  # 只借用假物件，不用它的計分


_APP = None


def wait_ev(pred, timeout=3.0):
    """等條件成立，同時處理 Qt 事件（pipeline 從背景執行緒發出的訊號要靠事件迴圈送達）。"""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if _APP is not None:
            _APP.processEvents()
        if pred():
            return True
        time.sleep(0.02)
    if _APP is not None:
        _APP.processEvents()
    return bool(pred())


def pump(seconds):
    wait_ev(lambda: False, seconds)


def log_entries(kind=None):
    return [e for e in RECOVERY_LOG.entries() if kind is None or e.get("kind") == kind]


# ---------------------------------------------------------------- A3 邏輯
def stall_logic() -> bool:
    ok = True
    print("[A3 stall detector logic (simulated clock)]")

    def run(det, seconds, rms_fn, result_every=0.0, t0=0.0):
        fired, t, last_res = [], t0, t0
        while t < t0 + seconds:
            if result_every and t - last_res >= result_every:
                det.on_result()
                last_res = t
            th = det.on_frame(t, rms_fn(t))
            if th:
                fired.append((round(t, 1), th))
            t += FRAME
        return fired

    det = StallDetector()
    f = run(det, 14.8, lambda t: 0.05)
    ok &= check("continuous sound, no result for 14.8 s -> not yet", not f, f)
    f = run(det, 0.5, lambda t: 0.05, t0=14.8)
    ok &= check("... 15 s reached -> rescue once (threshold 15)", len(f) == 1 and f[0][1] == 15.0, f)
    det = StallDetector()
    ok &= check("sound with a recognition result every 5 s -> never", not run(det, 120, lambda t: 0.05, result_every=5.0))
    ok &= check("silence -> never", not run(StallDetector(), 120, lambda t: 0.0))
    ok &= check("speech 1 s then 5 s pause (normal turn-taking) -> never",
                not run(StallDetector(), 120, lambda t: 0.05 if (t % 6.0) < 1.0 else 0.0))
    ok &= check("sound only 30% of the time (no pause > 4 s) -> never",
                not run(StallDetector(), 120, lambda t: 0.05 if (t % 1.0) < 0.3 else 0.0))
    det = StallDetector()
    f = run(det, 400, lambda t: 0.05)
    ths = [x[1] for x in f]
    ok &= check("still no result after rescues -> backoff 15 / 60 / 300 s (e.g. music)", ths[:3] == [15.0, 60.0, 300.0], f)
    det.on_result()
    f = run(det, 16, lambda t: 0.05, t0=1000)
    ok &= check("a recognition result resets the backoff to 15 s", len(f) == 1 and f[0][1] == 15.0, f)
    return ok


# ---------------------------------------------------------------- pipeline 整合
class Rig:
    """真的 TranslationPipeline＋真的 WasapiPyAudioCapture（假 PortAudio／裝置事件）。"""

    def __init__(self):
        self.S = FakeSystem()
        self.S.render = {"耳機 (WH-1000XM5)": 0.05}
        self.S.default_render = "耳機 (WH-1000XM5)"
        self.W = FakeWatcher()
        S, W = self.S, self.W
        self._orig_cls = pl.WasapiPyAudioCapture
        pl.WasapiPyAudioCapture = lambda *a, **k: ac.WasapiPyAudioCapture(*a, pa_module=FakePaModule(S), watcher=W, **k)
        cfg = cfg_mod.AppConfig()
        cfg.audio_mode = "system_loopback"
        cfg.enable_speaker_diarization = False
        cfg.capture_chat_speaker_names = False
        self.pipe = pl.TranslationPipeline(cfg)
        self.status, self.alerts = [], []
        self.pipe.status_changed.connect(self.status.append)
        self.pipe.recovery_alert.connect(self.alerts.append)

    def start(self):
        p = self.pipe
        p._stop_event.clear()
        p._running = True
        p._start_audio_capture()
        return wait_ev(lambda: p._capture is not None and p._capture.open_count >= 1, 3.0)

    def stop(self):
        p = self.pipe
        p._running = False
        p._stop_event.set()
        p._stop_audio_capture()
        p.shutdown()
        pl.WasapiPyAudioCapture = self._orig_cls
        return wait_ev(lambda: ac._GATE._live == 0, 2.0)


def pipeline_tests(app) -> bool:
    ok = True
    rig = Rig()
    p = rig.pipe
    p._stall = StallDetector(stall_s=1.0, backoff=(1.0, 3.0))  # 縮短時間（邏輯同 15／60／300 秒，見上一段）
    ok &= check("pipeline capture started on the fake device", rig.start(), p._capture and p._capture.open_count)

    print("[A3 stall rescue in the pipeline]")
    first = p._capture
    ok &= check("sound but no recognition result -> capture reconnected",
                wait_ev(lambda: p._capture is not first and p._capture is not None and p._capture.open_count >= 1, 4.0))
    ok &= check("status bar: 'sound but N s no result, reconnecting'", any("沒有辨識結果，正在重新連接音訊" in s for s in rig.status), rig.status[-4:])
    ok &= check("status bar: '✅ 已恢復（x 秒）' after reconnect", wait_ev(lambda: any(s.startswith("✅ 已恢復（") for s in rig.status), 2.0), rig.status[-4:])
    e = log_entries("stall")
    ok &= check("recovery log: kind=stall with reason and seconds", len(e) >= 1 and "沒有辨識結果" in e[0]["reason"] and e[0]["seconds"] >= 0, e)
    ok &= check("no tray notification for a quick recovery", not rig.alerts, rig.alerts)

    # 辨識結果會重置偵測（_handle_event 的接線）
    import app.pipeline as pl_mod

    pl_mod.INTERIM_MAX_LAG_S = 1e9  # 全套測試機器忙時辨識執行緒落後 >0.35 秒會略過預覽句（v3.14），這裡要測接線不測落後
    p._stall._level = 2
    p._asr.transcribe = lambda audio, is_final=True, language=None, voiced_s=-1.0: ("", "auto")
    ev = SegmentedEvent(utterance_id=1, audio=np.zeros(16000, np.float32), is_final=False, t_start=0.0, t_end=1.0)
    p._handle_event("peer", ev, False, False)
    ok &= check("empty ASR output does not count as a result", p._stall._level == 2)
    p._asr.transcribe = lambda audio, is_final=True, language=None, voiced_s=-1.0: ("大家好，我們開始開會吧", "zh")
    # 收音還在跑：重置之後新的音框可能馬上又開一段計時，所以在重置當下記錄狀態（不是事後看）
    seen_reset = []
    orig_on_result = p._stall.on_result

    def _rec_on_result():
        orig_on_result()
        seen_reset.append((p._stall._level, p._stall._span_start))

    p._stall.on_result = _rec_on_result
    p._handle_event("peer", ev, False, False)
    ok &= check("a recognition result resets the stall detector", seen_reset[:1] == [(0, None)], seen_reset)
    seen = {}
    p._asr.transcribe = lambda audio, is_final=True, language=None, voiced_s=-1.0: (seen.setdefault("v", voiced_s), ("", "auto"))[1]
    p._handle_event("peer", SegmentedEvent(utterance_id=2, audio=np.zeros(16000, np.float32), is_final=True, t_start=0.0, t_end=1.0,
                                           voiced_s=0.42), False, False)
    ok &= check("v3.11: the segment's VAD voiced seconds reach ASR (hallucination filter input)", seen.get("v") == 0.42, seen)
    p._stall = StallDetector(stall_s=1e9, backoff=(1e9,))  # 之後的段落不要再觸發停擺

    print("[A2 sleep/wake]")
    from app.ui_overlay import GlobalHotkeyFilter

    got = []
    w = QWidget()
    w.setWindowTitle("power test")
    w.show()
    app.processEvents()
    flt = GlobalHotkeyFilter(target_hwnd=int(w.winId()), on_power=got.append)
    app.installNativeEventFilter(flt)
    send = ctypes.windll.user32.SendMessageW
    send.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    for wp in (0x0004, 0x0012, 0x0007, 0x8013):  # 睡眠、自動喚醒、使用者喚醒、電源設定變更（忽略）
        send(int(w.winId()), 0x0218, wp, 0)
    for _ in range(10):
        app.processEvents()
        pump(0.01)
    app.removeNativeEventFilter(flt)
    w.close()
    ok &= check("real WM_POWERBROADCAST -> filter reports suspend/resume (power-setting change ignored)",
                got == ["suspend", "resume", "resume"], got)
    before = p._capture
    n_logs = len(log_entries("sleep_wake"))
    rig.status.clear()
    for kind in got:
        p.on_power_event(kind)
    ok &= check("resume while running -> capture reconnected",
                wait_ev(lambda: p._capture is not before and p._capture is not None and p._capture.open_count >= 1, 3.0))
    ok &= check("status bar: resumed-from-sleep hint, then '✅ 已恢復'",
                any(s.startswith("💤") for s in rig.status) and wait_ev(lambda: any(s.startswith("✅ 已恢復（") for s in rig.status), 2.0), rig.status)
    pump(0.3)
    ok &= check("two resume messages -> handled once, logged once (sleep_wake)", len(log_entries("sleep_wake")) == n_logs + 1, log_entries("sleep_wake"))
    p._running = False
    cur = p._capture
    p._last_resume = -1e9
    p.on_power_event("resume")
    pump(0.3)
    ok &= check("resume while not translating -> nothing restarted", p._capture is cur)
    p._running = True

    print("[A4 device outage: recovered hint and 30 s notice]")
    orig_notice = recovery.NOTICE_AFTER_S
    recovery.NOTICE_AFTER_S = 0.8  # 30 秒 → 0.8 秒（同一段程式）
    try:
        rig.status.clear()
        n_dev = len(log_entries("device"))
        with rig.S.lock:
            rig.S.render.clear()
            rig.S.default_render = ""
        ok &= check("headset gone -> waiting for a device", wait_ev(lambda: p._capture.is_waiting_for_device, 3.0), rig.status[-3:])
        ok &= check("not recovered for > 30 s (no device event at all) -> one tray notification on time",
                    wait_ev(lambda: len(rig.alerts) == 1, 2.0), rig.alerts)
        pump(1.5)
        ok &= check("... only once", len(rig.alerts) == 1, rig.alerts)
        ok &= check("notification text asks to check the headset", "請檢查耳機" in (rig.alerts or [""])[0], rig.alerts)
        with rig.S.lock:
            rig.S.render["耳機 (WH-1000XM5)"] = 0.05
            rig.S.default_render = "耳機 (WH-1000XM5)"
        rig.W.fire(dev_event("耳機 (WH-1000XM5)", R, 1))
        ok &= check("headset back -> '✅ 已恢復（x 秒）' on the status bar",
                    wait_ev(lambda: any(s.startswith("✅ 已恢復（") and "WH-1000XM5" in s for s in rig.status), 3.0), rig.status[-3:])
        e = log_entries("device")
        ok &= check("recovery log: kind=device, seconds >= outage", len(e) == n_dev + 1 and e[-1]["seconds"] >= 2.0, e[-1:])
        # 很快接回（預設裝置切換）→ 不通知
        rig.alerts.clear()
        with rig.S.lock:
            rig.S.render["喇叭 (Realtek)"] = 0.05
            rig.S.default_render = "喇叭 (Realtek)"
        rig.W.fire(default_change(R, "喇叭 (Realtek)"))
        ok &= check("default device switched -> reconnected", wait_ev(lambda: p._capture.current_device_name == "喇叭 (Realtek)", 3.0))
        pump(1.2)
        ok &= check("quick recovery -> no tray notification", not rig.alerts, rig.alerts)
    finally:
        recovery.NOTICE_AFTER_S = orig_notice
    ok &= check("pipeline stopped, PortAudio released", rig.stop(), ac._GATE._live)
    return ok


# ---------------------------------------------------------------- A5 設定頁
def about_tab_tests() -> bool:
    ok = True
    print("[A5 About tab shows the recovery count]")
    from app.ui_overlay import SettingsDialog

    n = len(RECOVERY_LOG.entries())
    sd = SettingsDialog(cfg_mod.AppConfig())
    txt = sd.lbl_recovery.text()
    sd.deleteLater()
    ok &= check(f"'累計 {n} 次' shown", f"累計 {n} 次" in txt and "最近一次：" in txt, txt)
    last = RECOVERY_LOG.entries()[-1]
    en = "\n".join(i18n.t_en(x) for x in RECOVERY_LOG.summary_lines())
    ok &= check("English: 'Auto recovery log: N in total' + last entry", f"{n} in total" in en and "Last:" in en and "(" in en, en)
    ok &= check("last entry has time, kind, reason, seconds", all(k in last for k in ("t", "kind", "reason", "seconds")), last)
    for s in ("✅ 已恢復（3 秒）｜系統音訊：Headphones (WH-1000XM5)（即時收音中）", "⚠ 有聲音但 15 秒沒有辨識結果，正在重新連接音訊…",
              "💤 電腦已從睡眠喚醒，正在重新連接音訊…", "音訊已中斷超過 30 秒仍未恢復，請檢查耳機或音訊裝置是否已連線。"):
        ok &= check(f"English text for: {s[:18]}…", not i18n.has_cjk(i18n.t_en(s)), i18n.t_en(s))
    empty = recovery.RecoveryLog(_tmp / "none" / "recovery.jsonl").summary_lines()
    ok &= check("no log yet -> 'none yet' text", len(empty) == 1 and "尚無" in empty[0], empty)
    return ok


# ---------------------------------------------------------------- A6 Teams 重開
HELPER = r'''
import struct, sys, time
sys.stderr.write("READY\n"); sys.stderr.flush()
buf = struct.pack("<h", 3000) * 2 * 960
out = sys.stdout.buffer
while True:
    try:
        out.write(buf); out.flush()
    except OSError:
        break
    time.sleep(0.02)
'''


def teams_restart_tests() -> bool:
    ok = True
    print("[A6 Teams restart (real child processes, fake audio helper)]")
    helper = _tmp / "fake_helper.py"
    helper.write_text(HELPER, encoding="utf-8")
    teams_a = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    teams_b = None
    orig = (ac.resolve_audio_helper_exe, ac.find_root_pid_for_pid, ac.find_target_root_pids, ac.subprocess.Popen)
    real_popen = subprocess.Popen

    def popen(args, *a, **k):
        if isinstance(args, list) and args and args[0] == sys.executable and "--pid" in args:
            args = [sys.executable, str(helper)] + args[1:]
        return real_popen(args, *a, **k)

    box = {"pids": []}
    ac.resolve_audio_helper_exe = lambda: Path(sys.executable)
    ac.find_root_pid_for_pid = lambda pid: pid
    ac.find_target_root_pids = lambda name: list(box["pids"])
    ac.subprocess.Popen = popen
    status, frames, rec = [], [0], []
    cap = ac.TeamsProcessLoopbackCapture(
        process_name="ms-teams.exe", explicit_pid=teams_a.pid, display_label="Teams",
        on_frame=lambda f: frames.__setitem__(0, frames[0] + 1), on_level=lambda v: None,
        on_status=status.append, on_error=lambda m: None,
    )
    cap.on_recovered = lambda *x: rec.append(x)
    try:
        cap.start()
        ok &= check("connected to Teams (READY) and receiving audio", wait_until(lambda: frames[0] > 20, 5.0), (frames, status[-2:]))
        teams_b = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        box["pids"] = [teams_b.pid]
        teams_a.kill()
        ok &= check("Teams process restarted -> status 'Teams 行程已重啟'", wait_until(lambda: any("Teams 行程已重啟" in s for s in status), 6.0), status[-3:])
        n = frames[0]
        ok &= check("reconnected to the new Teams process, audio flows again", wait_until(lambda: frames[0] > n + 20, 6.0), frames)
        ok &= check(f"status '✅ 已恢復（x 秒）｜已鎖定「Teams」音訊 (PID {teams_b.pid})'",
                    wait_until(lambda: any(s.startswith("✅ 已恢復（") and str(teams_b.pid) in s for s in status), 2.0), status[-3:])
        ok &= check("recovery recorded as teams_restart (no 'check headset' notice)",
                    len(rec) == 1 and rec[0][0] == "teams_restart" and cap.outage_notice_in() is None, rec)
    finally:
        cap.stop()
        ac.resolve_audio_helper_exe, ac.find_root_pid_for_pid, ac.find_target_root_pids, ac.subprocess.Popen = orig
        for proc in (teams_a, teams_b):
            if proc is not None and proc.poll() is None:
                proc.kill()
    return ok


# ---------------------------------------------------------------- v3.9.0 A4 通知：Teams 擷取／雙向去重
def outage_notice_tests() -> bool:
    ok = True
    print("[A4 30 s notice: Teams / locked-window capture, two-way dedupe]")
    cfg = cfg_mod.AppConfig()
    cfg.enable_speaker_diarization = False
    cfg.capture_chat_speaker_names = False
    p = pl.TranslationPipeline(cfg)
    alerts = []
    p.recovery_alert.connect(alerts.append)
    orig_notice = recovery.NOTICE_AFTER_S
    orig = (ac.find_root_pid_for_pid, ac.find_target_root_pids, ac.subprocess.Popen, ac.resolve_audio_helper_exe)
    caps = []
    try:
        recovery.NOTICE_AFTER_S = 0.6  # 30 秒 → 0.6 秒（同一段程式）
        ac.resolve_audio_helper_exe = lambda: Path(sys.executable)  # 不依賴已編譯的 helper exe
        # (a) 睡眠喚醒後 Teams（或準心鎖定的視窗）一直沒出現：固定等待也要準時跳通知
        ac.find_target_root_pids = lambda name: []
        status = []
        cap = ac.TeamsProcessLoopbackCapture(
            process_name="ms-teams.exe", display_label="Teams",
            on_frame=lambda f: None, on_level=lambda v: None, on_status=status.append, on_error=lambda m: None,
        )
        caps.append(cap)
        p._pending_outage = ("sleep_wake", "電腦睡眠喚醒", time.monotonic())
        p._wire_capture(cap, primary=True)
        cap.start()
        ok &= check("Teams never appears after wake -> tray notice on the deadline (not after the 1.5 s wait)",
                    wait_ev(lambda: len(alerts) == 1, 1.2), (alerts, status[-2:]))
        pump(1.8)
        ok &= check("... only once", len(alerts) == 1, alerts)
        cap.stop()
        # (a2) helper 啟動失敗（Popen 例外）的 2 秒等待也一樣
        alerts.clear()
        p._outage_alerted = False

        def bad_popen(*a, **k):
            raise OSError("helper missing")

        ac.find_target_root_pids = lambda name: [4242]
        ac.find_root_pid_for_pid = lambda pid: pid
        ac.subprocess.Popen = bad_popen
        cap2 = ac.TeamsProcessLoopbackCapture(
            process_name="ms-teams.exe", display_label="Teams",
            on_frame=lambda f: None, on_level=lambda v: None, on_status=lambda s: None, on_error=lambda m: None,
        )
        caps.append(cap2)
        p._pending_outage = ("stall", "有聲音但 15 秒沒有辨識結果", time.monotonic())
        p._wire_capture(cap2, primary=True)
        cap2.start()
        ok &= check("helper start fails repeatedly -> tray notice on the deadline (not after the 2 s wait)",
                    wait_ev(lambda: len(alerts) == 1, 1.2), alerts)
        cap2.stop()
        ac.find_root_pid_for_pid, ac.find_target_root_pids, ac.subprocess.Popen = orig[:3]
        # (a3) Teams 重啟（notify=False）不跳通知
        alerts.clear()
        p._outage_alerted = False
        ac.find_target_root_pids = lambda name: []
        cap3 = ac.TeamsProcessLoopbackCapture(
            process_name="ms-teams.exe", display_label="Teams",
            on_frame=lambda f: None, on_level=lambda v: None, on_status=lambda s: None, on_error=lambda m: None,
        )
        caps.append(cap3)
        p._wire_capture(cap3, primary=False)
        cap3.mark_outage("teams_restart", "Teams 行程已重啟", notify=False)
        cap3.start()
        pump(1.2)
        ok &= check("Teams restart outage (notify=False) stays silent", not alerts, alerts)
        cap3.stop()
        ac.find_target_root_pids = orig[1]

        # (b) 雙向模式：麥克風與系統音訊同一次耳機中斷 → 只通知一次；接回後新的中斷可以再通知
        alerts.clear()
        p._outage_alerted = False
        noop = lambda *a: None  # noqa: E731
        mic, loop = ac.BaseAudioCapture(noop, noop, noop, noop), ac.BaseAudioCapture(noop, noop, noop, noop)
        p._wire_capture(loop, primary=False)
        p._wire_capture(mic, primary=False)
        t0 = time.monotonic() - 1.0  # 已超過 0.6 秒
        loop.mark_outage("device", "音訊裝置「耳機」中斷", t0)
        mic.mark_outage("device", "音訊裝置「耳機」中斷", t0)
        ths = [threading.Thread(target=c.check_outage_notice) for c in (loop, mic)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        ok &= check("two-way: mic + loopback both out > 30 s -> exactly one tray notice",
                    wait_ev(lambda: len(alerts) >= 1, 1.0) and (pump(0.3) or len(alerts) == 1), alerts)
        loop.finish_outage()
        mic.finish_outage()
        mic.mark_outage("device", "音訊裝置「耳機」中斷", time.monotonic() - 1.0)
        mic.check_outage_notice()
        ok &= check("after recovery a new outage notifies again", wait_ev(lambda: len(alerts) == 2, 1.0), alerts)

        # (c) 通知過後沒接回就換裝置／模型（重開擷取，不是 RESCUE）→ 旗標要重置，之後的新中斷能再通知；
        #     RESCUE 帶著同一次中斷重開 → 保留，不重複通知
        ac.find_target_root_pids = lambda name: []
        p._cfg.audio_mode = "teams_process"
        p._outage_alerted = True
        p._pending_outage = ("sleep_wake", "電腦睡眠喚醒", time.monotonic())
        p._start_audio_capture()
        caps.append(p._capture)
        ok &= check("rescue restart (same outage carried over) keeps the one-notice flag", p._outage_alerted is True)
        p._stop_audio_capture()
        p._start_audio_capture()
        caps.append(p._capture)
        ok &= check("plain capture restart (device/model change) resets the notice flag", p._outage_alerted is False)
        p._stop_audio_capture()
        ac.find_target_root_pids = orig[1]
    finally:
        recovery.NOTICE_AFTER_S = orig_notice
        ac.find_root_pid_for_pid, ac.find_target_root_pids, ac.subprocess.Popen, ac.resolve_audio_helper_exe = orig
        for c in caps:
            c.stop()
        p.shutdown()
    return ok


# ---------------------------------------------------------------- A6 網路／本機 LLM
class FakeOffline:
    def __init__(self):
        self.calls = 0

    def can_translate(self, *a, **k):
        return True

    class _NoHymt:
        @staticmethod
        def ready():
            return False

    hymt = _NoHymt()

    def hymt_usable(self, *a, **k):
        return False

    def translate(self, text, src, dst, **_kw):
        self.calls += 1
        return f"OFFLINE:{text}", "離線 NMT (test)"


class Net(httpx.BaseTransport):
    """模擬網路：up＝正常回應、down＝立即連線失敗（拔網路線）、blackhole＝等到逾時（Wi-Fi 有連但沒網路）。"""

    def __init__(self):
        self.mode = "up"
        self.calls = 0
        self.hang_s = 0.6  # 代表 5 秒讀取逾時（縮短；處理邏輯相同）

    def handle_request(self, request):
        self.calls += 1
        if self.mode == "down":
            raise httpx.ConnectError("network unreachable", request=request)
        if self.mode == "blackhole":
            time.sleep(self.hang_s)
            raise httpx.ReadTimeout("timed out", request=request)
        host = request.url.host
        if "mymemory" in host:
            body = {"responseData": {"translatedText": "ONLINE"}}
        elif "clients5" in host:
            body = ["ONLINE"]
        else:
            body = [[["ONLINE", "x", None, None]]]
        return httpx.Response(200, json=body)


def network_tests() -> bool:
    ok = True
    print("[A6 network loss (auto mode, no local LLM)]")
    orig_fetch = trmod.fetch_available_models
    trmod.fetch_available_models = lambda *a, **k: ([], None)  # 沒有本機 LLM
    try:
        cfg = cfg_mod.AppConfig()
        cfg.translator_provider = "auto_best"
        cfg.source_language = "en"
        cfg.target_language = "zh-TW"
        net = Net()
        off = FakeOffline()
        tr = trmod.LiveTranslator(cfg, offline_mgr=off)
        tr._online_client = httpx.Client(transport=net)
        ok &= check("network up -> online translation", tr.translate("hello everyone") == "ONLINE")
        net.mode = "down"
        t0 = time.monotonic()
        r = tr.translate("we need to check the schedule")
        ok &= check("cable unplugged -> falls back to offline pack immediately", r.startswith("OFFLINE:") and time.monotonic() - t0 < 1.0, (r, time.monotonic() - t0))
        net.mode = "blackhole"
        t0 = time.monotonic()
        r = tr.translate("the next sentence while offline")
        dt1 = time.monotonic() - t0
        net.calls = 0
        t0 = time.monotonic()
        r2 = tr.translate("and another one")
        dt2 = time.monotonic() - t0
        ok &= check("no internet (requests hang) -> still offline result", r.startswith("OFFLINE:") and r2.startswith("OFFLINE:"), (r, r2))
        # v3.36.1：智慧自動判定線上連不上之後，接下來的句子直接走離線（以前每一句還是先等一個服務逾時）；
        # 網路回來由背景的試探發現（有句子要翻、而且離上次試探超過 ONLINE_DOWN_RETRY_S 才試，不拿使用者的句子去等）
        ok &= check("online marked down: later sentences go straight to the offline pack (no waiting)",
                    net.calls == 0 and dt2 < 0.5 and dt1 <= net.hang_s + 0.5, (net.calls, round(dt1, 2), round(dt2, 2)))
        net.mode = "up"
        old_retry = trmod.ONLINE_DOWN_RETRY_S
        trmod.ONLINE_DOWN_RETRY_S = 0.2
        try:
            tr._online_down_until = time.monotonic()  # 試探的間隔到了
            t0 = time.monotonic()
            r_first = tr.translate("network is back")  # 這一句不等：照舊離線，同時在背景試線上
            dt_first = time.monotonic() - t0
            end = time.monotonic() + 8.0
            while time.monotonic() < end and tr._online_down_until:
                time.sleep(0.05)
            r = tr.translate("network is really back")
        finally:
            trmod.ONLINE_DOWN_RETRY_S = old_retry
        ok &= check("network restored -> the sentence that triggers the probe does not wait", bool(r_first) and dt_first < 0.5,
                    (r_first, round(dt_first, 2)))
        ok &= check("network restored -> online again after the background probe", r == "ONLINE", r)

        print("[A6 network loss (explicit online service, no offline pack)]")
        cfg2 = cfg_mod.AppConfig()
        cfg2.translator_provider = "google_gtx"
        cfg2.source_language = "en"
        tr2 = trmod.LiveTranslator(cfg2, offline_mgr=FakeOffline())
        tr2._online_client = httpx.Client(transport=net)
        net.mode = "down"
        err = None
        try:
            tr2.translate("hello")
        except Exception as exc:  # pipeline 會顯示原文並在狀態列提示
            err = exc
        ok &= check("explicit online service offline -> error raised quickly (pipeline shows the original)", err is not None)
        net.mode = "up"
        ok &= check("... and translates again as soon as the network is back", tr2.translate("hello") == "ONLINE")
    finally:
        trmod.fetch_available_models = orig_fetch
    return ok


class LLM(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._json({"data": [{"id": "fake-model", "state": "loaded"}]})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._json({"choices": [{"message": {"content": "本機模型譯文"}}]})


def free_port():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def llm_tests() -> bool:
    ok = True
    print("[A6 local LLM closed and reopened (explicit LM Studio)]")
    port = free_port()
    cfg = cfg_mod.AppConfig()
    cfg.translator_provider = "lm_studio"
    cfg.translator_base_url = f"http://127.0.0.1:{port}/v1"
    cfg.translator_model = "fake-model"
    cfg.source_language = "en"
    off = FakeOffline()
    tr = trmod.LiveTranslator(cfg, offline_mgr=off)
    srv = ThreadingHTTPServer(("127.0.0.1", port), LLM)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ok &= check("LLM running -> LLM translation", tr.translate("good morning") == "本機模型譯文")
    srv.shutdown()
    srv.server_close()
    times = []
    for s in ("first sentence after LM Studio closed", "second sentence", "third sentence"):
        t0 = time.monotonic()
        try:
            r = tr.translate(s)
        except Exception as exc:  # noqa: BLE001 — v3.36.1（鐵則 U33）：選了 LM Studio 就不自己換成離線包，直接說連不上
            r = f"RAISED {exc}"
        times.append(round(time.monotonic() - t0, 2))
        ok &= check(f"LM Studio closed -> reported, no other source ({s[:12]}…)", r.startswith("RAISED LM Studio") and "智慧自動" in r, r)
    ok &= check("each sentence is reported without waiting for Windows' ~2 s connection refusal (<= 0.8 s)", max(times) <= 0.8, times)
    print(f"  info  times while LM Studio is closed: {times}")
    srv = ThreadingHTTPServer(("127.0.0.1", port), LLM)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        got = ""
        t_end = time.monotonic() + 20
        while time.monotonic() < t_end:
            try:
                got = tr.translate("LM Studio is back")
            except Exception:  # noqa: BLE001
                got = ""
            if got == "本機模型譯文":
                break
            time.sleep(0.5)
        ok &= check("LM Studio reopened -> LLM used again automatically", got == "本機模型譯文", got)
    finally:
        srv.shutdown()
        srv.server_close()

    print("[A6 auto mode: local LLM not installed / closed / reopened]")
    orig = (trmod.LMSTUDIO_AUTO_URL, trmod.OLLAMA_AUTO_URL) if hasattr(trmod, "LMSTUDIO_AUTO_URL") else None
    p_lms, p_oll = free_port(), free_port()
    trmod.LMSTUDIO_AUTO_URL = f"http://127.0.0.1:{p_lms}/v1"
    trmod.OLLAMA_AUTO_URL = f"http://127.0.0.1:{p_oll}/v1"
    try:
        cfg = cfg_mod.AppConfig()
        cfg.translator_provider = "auto_best"
        cfg.source_language = "en"
        net = Net()
        tr = trmod.LiveTranslator(cfg, offline_mgr=FakeOffline())
        tr._online_client = httpx.Client(transport=net)
        tr.translate("warm up")
        dts = []
        for i in range(3):
            tr._last_probe_ts -= 16.0  # 模擬過了 15 秒：下一句會重新偵測本機模型
            t0 = time.monotonic()
            r = tr.translate(f"sentence {i}")
            dts.append(round(time.monotonic() - t0, 2))
        ok &= check("no LM Studio / Ollama installed -> online, and the 15 s re-probe does not stall a subtitle (<= 1 s)",
                    r == "ONLINE" and max(dts) <= 1.0, (r, dts))
        srv = ThreadingHTTPServer(("127.0.0.1", p_lms), LLM)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        tr._last_probe_ts -= 16.0
        ok &= check("LM Studio started -> picked up on the next re-probe", tr.translate("hello") == "本機模型譯文")
        srv.shutdown()
        srv.server_close()
        t0 = time.monotonic()
        r = tr.translate("LM Studio just closed")
        dt = time.monotonic() - t0
        ok &= check("LM Studio closed mid-meeting -> this sentence goes online without a long wait", r == "ONLINE" and dt <= 1.0, (r, round(dt, 2)))
        ok &= check("... and the next sentence too", tr.translate("next") == "ONLINE")
    finally:
        if orig:
            trmod.LMSTUDIO_AUTO_URL, trmod.OLLAMA_AUTO_URL = orig
    return ok


def main() -> int:
    global _APP
    app = _APP = QApplication(sys.argv)
    ok = True
    ok &= stall_logic()
    ok &= pipeline_tests(app)
    ok &= about_tab_tests()
    ok &= teams_restart_tests()
    ok &= outage_notice_tests()
    ok &= network_tests()
    ok &= llm_tests()
    print("ALL_AUTO_RECOVERY_CHECKS_PASSED" if ok else "SOME_AUTO_RECOVERY_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
