"""v3.45 測試：開會自動開始＋效能自我檢查（開會自動開始，預設關，第一次設定精靈問一次，U1：
偵測加入 Teams 會議自動開始、結束自動停止並存逐字稿；內建效能自我檢查（進回報包，不含會議內容））

全部在鎖著的螢幕也能跑（不用真的 Teams、不用真的麥克風）：
A 要不要開始／停止（純邏輯、假時鐘）：連續 4 秒才開始、放開 8 秒才停止、裝置測試幾秒不算、只停自動開始的、
  會議中自己按停止就不再自動開始、模型還沒準備好等準備好、設定關掉什麼都不做。
B 怎麼認 Teams 在用麥克風：新版（市集套件）、舊版（NonPackaged 路徑）、其他程式不算。
C 真的登錄變更通知（測試自己的暫存機碼）：寫一次值就醒一次，沒變化不會醒（不輪詢，U11），停得掉。
D 真的 OverlayBridge：設定開著 → 偵測到會議送出開始、會議結束送出停止、狀態列說明；使用者自己按的不搶；
  設定關掉 → 背景執行緒停掉；設定視窗、第一次設定精靈的勾選（預設不勾、看影片的用途不顯示）。
E 效能自我檢查：數字算得對、慢的時候給建議；真的管線停止時寫一行到 logs\\perf.jsonl，裡面沒有句子（U15）；回報包附上。
舊版（3.44）沒有這些：A 就失敗。
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import threading
import time
import winreg
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import hotkeys as hk  # noqa: E402

try:
    from app import meeting_watch as mw
    from app import perf_check as pc
except ImportError:  # 3.44 以前沒有
    mw = pc = None

_tmp = tempfile.TemporaryDirectory()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(_tmp.name), Path(_tmp.name) / "config.json"
TEST_STORE = r"Software\TeamsLiveTranslatorTest\ConsentStore\microphone"

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def pump(sec):
    app = QApplication.instance()
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_until(pred, sec=3.0):
    end = time.time() + sec
    while time.time() < end:
        QApplication.instance().processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- A 邏輯
def section_logic():
    print("[A] 要不要自動開始／停止")
    check("有開會自動開始（app/meeting_watch.py）與效能自我檢查（app/perf_check.py）", mw is not None and pc is not None, "3.44 以前沒有")
    if mw is None:
        return
    c = Clock()
    a = mw.AutoMeeting(c)
    check("麥克風開始被 Teams 用 → 要在幾秒後再判斷", a.mic(True) == mw.START_AFTER_S)
    c.t += mw.START_AFTER_S - 1
    check(f"未滿 {mw.START_AFTER_S:.0f} 秒不開始（裝置測試、進會議前的預覽）", a.decide(True, False, True) == "")
    c.t += 1
    check(f"連續 {mw.START_AFTER_S:.0f} 秒 → 自動開始", a.decide(True, False, True) == "start")
    check("已經在監聽就不再送開始", a.decide(True, True, True) == "")
    a.mic(False)
    c.t += mw.STOP_AFTER_S - 1
    check(f"麥克風放開未滿 {mw.STOP_AFTER_S:.0f} 秒不停止（換耳機、重新連線）", a.decide(True, True, True) == "")
    c.t += 1
    check(f"放開 {mw.STOP_AFTER_S:.0f} 秒 → 自動停止（自動開始的那一場）", a.decide(True, True, True) == "stop")
    check("停了就不會再送停止", a.decide(True, False, True) == "")

    a = mw.AutoMeeting(c)
    a.mic(True)
    c.t += 2
    a.mic(False)
    c.t += 20
    check("只用了 2 秒（裝置測試）→ 從頭到尾不開始也不停止", a.decide(True, False, True) == "")

    a = mw.AutoMeeting(c)
    a.note_user_toggle(True)  # 使用者會議前自己按了開始
    a.mic(True)
    c.t += 10
    check("使用者自己開始的：不重複開始", a.decide(True, True, True) == "")
    a.mic(False)
    c.t += 10
    check("使用者自己開始的那一場，會議結束不幫他停（只停自動開始的）", a.decide(True, True, True) == "")

    a = mw.AutoMeeting(c)
    a.mic(True)
    c.t += 5
    check("自動開始", a.decide(True, False, True) == "start")
    a.note_user_toggle(False)  # 會議中使用者自己按停止
    c.t += 30
    check("會議中自己按了停止 → 這場會議不再自動開始（使用者優先）", a.decide(True, False, True) == "")
    a.mic(False)
    c.t += 10
    check("會議結束時沒在監聽 → 不送停止", a.decide(True, False, True) == "")
    a.mic(True)
    c.t += 5
    check("下一場會議又會自動開始", a.decide(True, False, True) == "start")

    a = mw.AutoMeeting(c)
    a.mic(True)
    c.t += 5
    check("模型還在準備 → 先不開始", a.decide(True, False, False) == "")
    check("準備好之後（同一場會議）→ 開始", a.decide(True, False, True) == "start")
    a = mw.AutoMeeting(c)
    a.mic(True)
    c.t += 5
    check("設定關掉 → 什麼都不做（U1）", a.decide(False, False, True) == "")


# ---------------------------------------------------------------- B 認 Teams
def section_detect():
    print("[B] 怎麼認 Teams 在用麥克風")
    if mw is None:
        check("有偵測", False)
        return
    np_teams = r"C:#Users#someone#AppData#Local#Microsoft#Teams#current#Teams.exe"
    cases = [
        ([("MSTeams_8wekyb3d8bbwe", True, 1339, 0)], True, "新版 Teams 正在用（開始時間有、停止時間 0）"),
        ([("MSTeams_8wekyb3d8bbwe", True, 1339, 1340)], False, "新版 Teams 用完了（有停止時間）"),
        ([("MSTeams_8wekyb3d8bbwe", True, 0, 0)], False, "從沒用過"),
        ([(np_teams, False, 1339, 0)], True, "舊版 Teams（NonPackaged 路徑）正在用"),
        ([(r"C:#Program Files#Zoom#bin#Zoom.exe", False, 1339, 0)], False, "Zoom 在用麥克風不算（藍圖只說 Teams）"),
        ([("Microsoft.WindowsSoundRecorder_8wekyb3d8bbwe", True, 1339, 0)], False, "錄音機不算"),
        ([(r"C:#x#NotTeams.exe", False, 1339, 0)], False, "名字只是結尾像的程式不算"),
    ]
    for entries, want, why in cases:
        check(why, mw.teams_mic_in_use(entries) == want)


# ---------------------------------------------------------------- C 真的登錄通知
def _set(name, start, stop, packaged=True):
    path = TEST_STORE + ("\\" + name if packaged else "\\NonPackaged\\" + name)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as k:
        winreg.SetValueEx(k, "LastUsedTimeStart", 0, winreg.REG_QWORD, start)
        winreg.SetValueEx(k, "LastUsedTimeStop", 0, winreg.REG_QWORD, stop)


def _drop_store():
    def rm(root, path):
        try:
            with winreg.OpenKey(root, path, 0, winreg.KEY_ALL_ACCESS) as k:
                while True:
                    try:
                        sub = winreg.EnumKey(k, 0)
                    except OSError:
                        break
                    rm(root, path + "\\" + sub)
            winreg.DeleteKey(root, path)
        except OSError:
            pass

    rm(winreg.HKEY_CURRENT_USER, r"Software\TeamsLiveTranslatorTest")


def section_watch():
    print("[C] 真的登錄變更通知（測試用的暫存機碼，不碰 Windows 的紀錄）")
    if mw is None:
        check("有登錄通知", False)
        return
    _drop_store()
    _set("Microsoft.WindowsSoundRecorder_8wekyb3d8bbwe", 5, 6)
    events = []
    w = mw.MicWatcher(events.append, store=TEST_STORE)
    try:
        check("開始監看", w.start() and w.available)
        time.sleep(0.3)
        check("一開始 Teams 沒在用 → 回報一次「沒在用」", events == [False], events)
        idle = w.wakeups
        time.sleep(1.5)
        check("沒有變化就不會醒來（不輪詢，U11）", w.wakeups == idle, (idle, w.wakeups))
        _set("MSTeams_8wekyb3d8bbwe", 1339, 0)
        ok = wait_until(lambda: events[-1:] == [True], 2)
        check("Teams 開始用麥克風 → 馬上通知（登錄變更）", ok, events)
        _set("Microsoft.WindowsSoundRecorder_8wekyb3d8bbwe", 7, 0)
        time.sleep(0.4)
        check("別的程式改變不會重複通知（狀態沒變）", events == [False, True], events)
        _set("MSTeams_8wekyb3d8bbwe", 1339, 1400)
        check("Teams 放開麥克風 → 通知", wait_until(lambda: events[-1:] == [False], 2), events)
        _set(r"C:#Users#x#AppData#Local#Microsoft#Teams#current#Teams.exe", 1339, 0, packaged=False)
        check("舊版 Teams 在 NonPackaged 底下也看得到（子機碼也監看）", wait_until(lambda: events[-1:] == [True], 2), events)
    finally:
        t0 = time.time()
        w.stop()
        took = time.time() - t0
        _drop_store()
    check("停止監看馬上停（背景執行緒結束）", took < 1.0 and w._thread is None, f"{took:.2f}s")
    missing = mw.MicWatcher(lambda v: None, store=r"Software\TeamsLiveTranslatorTest\NoSuchKey")
    check("機碼不存在（舊版 Windows）→ 說不能用，不當掉", missing.start() is False)
    missing.stop()


# ---------------------------------------------------------------- D 真的 OverlayBridge
def section_bridge():
    print("[D] 真的 OverlayBridge、設定視窗、第一次設定精靈")
    if mw is None:
        check("主視窗有開會自動開始", False)
        return
    from app import first_run_wizard as wz
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication(sys.argv)
    check("預設關（U1）", cfg_mod.AppConfig().auto_start_meeting is False)
    old = (mw.MIC_STORE, mw.START_AFTER_S, mw.STOP_AFTER_S)
    mw.MIC_STORE, mw.START_AFTER_S, mw.STOP_AFTER_S = TEST_STORE, 0.3, 0.5
    _drop_store()
    _set("MSTeams_8wekyb3d8bbwe", 1, 2)
    b = None
    try:
        cfg = cfg_mod.AppConfig(auto_start_meeting=False)
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        b = ui.OverlayBridge(cfg)
        check("設定關著：不監看", b._mic_watch is None)
        reqs = []
        b.start_requested.connect(lambda: (reqs.append("start"), b.set_running_state(True)))
        b.stop_requested.connect(lambda: (reqs.append("stop"), b.set_running_state(False)))
        b.set_ready_state(True)

        def apply(**kw):
            new = copy.deepcopy(b._cfg)
            for k, v in kw.items():
                setattr(new, k, v)
            b._apply_new_config(new)
            app.processEvents()

        _set("MSTeams_8wekyb3d8bbwe", 1339, 0)
        pump(1.0)
        check("設定關著：在會議裡也不會自動開始", reqs == [], reqs)
        apply(auto_start_meeting=True)
        check("打開設定 → 開始監看", b._mic_watch is not None and b._mic_watch.available)
        check("打開時已經在會議裡 → 自動開始", wait_until(lambda: reqs == ["start"], 2), reqs)
        check("狀態列說明是自動開始、可以關", "自動開始" in b._status_text, b._status_text)
        _set("MSTeams_8wekyb3d8bbwe", 1339, 1400)
        check("會議結束 → 自動停止", wait_until(lambda: reqs == ["start", "stop"], 2), reqs)
        check("狀態列說明逐字稿已存好", "逐字稿" in b._status_text, b._status_text)

        reqs.clear()
        b.toggleRunning()  # 使用者自己按開始
        _set("MSTeams_8wekyb3d8bbwe", 1500, 0)
        pump(0.6)
        _set("MSTeams_8wekyb3d8bbwe", 1500, 1600)
        pump(0.9)
        check("使用者自己開始的那一場：會議開始不重複開始、結束不幫他停", reqs == ["start"], reqs)
        b.toggleRunning()
        reqs.clear()
        _set("MSTeams_8wekyb3d8bbwe", 1700, 0)
        check("下一場會議自動開始", wait_until(lambda: reqs == ["start"], 2), reqs)
        b.toggleRunning()  # 會議中自己按停止
        pump(1.0)
        check("會議中自己按停止 → 不會又自動開始", reqs == ["start", "stop"], reqs)
        _set("MSTeams_8wekyb3d8bbwe", 1700, 1800)
        pump(0.8)
        reqs.clear()
        b.set_ready_state(False)
        _set("MSTeams_8wekyb3d8bbwe", 1900, 0)
        pump(0.7)
        check("模型還在準備 → 先不開始", reqs == [], reqs)
        b.set_ready_state(True)
        check("準備好了 → 開始", wait_until(lambda: reqs == ["start"], 2), reqs)
        b.toggleRunning()
        _set("MSTeams_8wekyb3d8bbwe", 1900, 2000)
        pump(0.8)
        watch = b._mic_watch
        apply(auto_start_meeting=False)
        check("關掉設定 → 停止監看（背景執行緒結束）", b._mic_watch is None and watch._thread is None)

        sd = ui.SettingsDialog(b._cfg)
        check("設定視窗帶出目前的值（關）", not sd.chk_auto_start_meeting.isChecked())
        sd.chk_auto_start_meeting.setChecked(True)
        check("勾了按確定 → 存得進去", sd.build_updated_config().auto_start_meeting is True)
        sd.deleteLater()
        b.cleanup()
        check("關程式 → 監看停掉", b._mic_watch is None)
    finally:
        mw.MIC_STORE, mw.START_AFTER_S, mw.STOP_AFTER_S = old
        _drop_store()
        if b is not None:
            b.cleanup()
            b.deleteLater()
            app.processEvents()

    base = cfg_mod.AppConfig()
    check("精靈：勾了 → 開", wz.apply_wizard_choices(base, "meeting", "en", "zh-TW", True, True).auto_start_meeting is True)
    on = copy.deepcopy(base)
    on.auto_start_meeting = True
    check("精靈：沒勾 → 關", wz.apply_wizard_choices(on, "two_way", "en", "zh-TW", False, False).auto_start_meeting is False)
    check("精靈：看影片的用途不動這個設定", wz.apply_wizard_choices(on, "video", "en", "zh-TW", False, None).auto_start_meeting is True)
    w = wz.FirstRunWizard(base, first_run=True) if _wizard_ok(wz) else None
    if w is not None:
        check("精靈第一頁有這個勾選、預設不勾", w.chk_auto_start is not None and not w.chk_auto_start.isChecked())
        w._usage_btns["video"].setChecked(True)
        check("選「看影片」→ 勾選藏起來", w.chk_auto_start.isHidden())
        w._usage_btns["meeting"].setChecked(True)
        check("選回「開會」→ 勾選出現", not w.chk_auto_start.isHidden())
        w.deleteLater()


def _wizard_ok(wz):
    import inspect

    try:
        inspect.signature(wz.FirstRunWizard).bind(cfg_mod.AppConfig(), first_run=True)
        return True
    except TypeError:
        check("精靈可以用 (cfg, first_run=) 建立", False, inspect.signature(wz.FirstRunWizard))
        return False


# ---------------------------------------------------------------- E 效能自我檢查
class FakeTranslator:
    def translate(self, text, detected_lang="auto", is_interim=False):
        time.sleep(0.05)
        return "<" + text + ">"

    def cfg_target_language(self):
        return "zh-TW"

    def current_backend_label(self):
        return "fake-mt"


def section_perf():
    print("[E] 效能自我檢查")
    if pc is None:
        check("有效能自我檢查", False)
        return
    c = Clock()
    cpu = {"t": 0.0}
    s = pc.SessionPerf(c, lambda: cpu["t"])
    for d in (0.8, 1.0, 1.2, 1.1, 0.9, 1.0, 4.0, 1.3, 1.0, 0.95):
        s.final(d, asr_s=0.3, mt_s=0.2)
    s.note("audio_dropped")
    c.t += 600
    cpu["t"] = 300.0
    sm = s.summary("CUDA float16", "AI 離線翻譯", 8, "3.45.0")
    check("句數、中位數、超過 3 秒的句數算得對", (sm["finals"], sm["delay_med"], sm["over3s"]) == (10, 1.0, 1), sm)
    check("CPU 平均用了幾核（300 CPU 秒 / 600 秒 = 0.5）", sm["cpu_cores"] == 0.5, sm["cpu_cores"])
    check("10 分鐘、計數照記", sm["minutes"] == 10.0 and sm["counts"] == {"audio_dropped": 1})
    check("九成在 3 秒內 → 正常", pc.verdict(sm)[0] == "ok", pc.verdict(sm))
    slow = dict(sm, delay_p90=4.2, asr_p90=3.1, mt_p90=0.4, asr_backend="CPU int8 (base)")
    lvl, hints = pc.verdict(slow)
    check("慢的時候：說偏慢，並指出是辨識在 CPU 上（給內顯加速包的建議）", lvl == "slow" and any("內顯" in h for h in hints), (lvl, hints))
    lvl, hints = pc.verdict(dict(sm, delay_p90=6.0, asr_p90=0.3, mt_p90=4.0))
    check("翻譯慢 → 很慢、建議換翻譯方式", lvl == "very_slow" and any("翻譯" in h for h in hints), hints)
    check("句子太少不下結論", pc.verdict(dict(sm, finals=3))[0] == "few")
    many = pc.SessionPerf(c)
    for _ in range(pc.MAX_SAMPLES + 50):
        many.final(1.0)
    check(f"一場最多記 {pc.MAX_SAMPLES} 句（長會議不會一直長）", len(many.delays) == pc.MAX_SAMPLES)

    logs = Path(_tmp.name) / "logs"
    for i in range(pc.KEEP_LINES + 5):
        pc.append_log(dict(sm, finals=i + 1), logs)
    lines = (logs / pc.PERF_LOG_NAME).read_text(encoding="utf-8").splitlines()
    check(f"perf.jsonl 只留最近 {pc.KEEP_LINES} 場", len(lines) == pc.KEEP_LINES and json.loads(lines[-1])["finals"] == pc.KEEP_LINES + 5)
    check("latest 讀到最後一場", pc.latest(logs)["finals"] == pc.KEEP_LINES + 5)
    check("給人看的說明有結論與數字", "效能自我檢查" in pc.describe(sm) and "1.00" in pc.describe(sm))

    # 真的管線（假辨識、假翻譯）：停止時寫一行，沒有句子
    from app import diagnostics
    from app import feedback
    from app import pipeline as pl
    from app.vad_asr import SegmentedEvent

    QApplication.instance() or QApplication(sys.argv)
    pipe = pl.TranslationPipeline(cfg_mod.AppConfig(translator_provider="auto_best", progressive_commit=False, smart_preview=False,
                                                    translate_interim=False, target_language="zh-TW", source_language="en"))
    pipe._translator = FakeTranslator()
    cur = {"text": ""}

    def asr(audio, is_final=False, language=None, voiced_s=-1.0, **k):
        time.sleep(0.05)
        return cur["text"], "en"

    pipe._asr.transcribe = asr
    pipe._resolve_speaker = lambda ev, text, commit=True: ("spk_1", "A", "#fff")
    done = []
    pipe.subtitle_ready.connect(lambda it: done.append(it.utterance_id) if it.is_final else None)
    pipe._perf.reset()
    pipe._stop_event.clear()
    t = threading.Thread(target=pipe._final_translator_worker, daemon=True)
    t.start()
    secret = "Project Kestrel price is forty two"
    try:
        for uid in range(1, 7):
            cur["text"] = f"{secret} number {uid}."
            ev = SegmentedEvent(uid, np.zeros(1600, np.float32), True, time.time() - 1.0, time.time())
            ev.t_voice_end = time.time() - 0.3
            pipe._handle_event("peer", ev, False, False)
            wait_until(lambda u=uid: u in done, 3)
    finally:
        pipe._stop_event.set()
        t.join(timeout=3)
    sm = pipe.perf_summary()
    check("真的管線：每句定稿都記到（6 句）", sm["finals"] == 6, sm)
    check("講完到譯文出現 ≈ 0.3 秒＋辨識＋翻譯（0.35–1.5 秒）", sm["delay_med"] is not None and 0.35 <= sm["delay_med"] <= 1.5, sm["delay_med"])
    check("辨識、翻譯時間都有記", (sm["asr_med"] or 0) >= 0.04 and (sm["mt_med"] or 0) >= 0.04, (sm["asr_med"], sm["mt_med"]))
    old_logs = diagnostics.LOGS_DIR
    diagnostics.LOGS_DIR = logs
    try:
        (logs / pc.PERF_LOG_NAME).unlink()
        pipe._write_perf_check()
        txt = (logs / pc.PERF_LOG_NAME).read_text(encoding="utf-8")
        check("停止時寫一行到 perf.jsonl", len(txt.splitlines()) == 1 and json.loads(txt)["finals"] == 6)
        check("裡面沒有會議內容（只有數字與引擎名稱，U15）", "Kestrel" not in txt and "forty" not in txt, txt[:200])
        got = feedback.collect_logs(logs)
        check("回報包附上 perf.jsonl", "perf.jsonl" in got and '"finals": 6' in got["perf.jsonl"], list(got))
        diag = feedback.build_diagnostics(cfg_mod.AppConfig())
        check("回報的診斷資訊有最近一場的效能自我檢查", "效能自我檢查" in diag and "講完到譯文出現" in diag, diag[-300:])
    finally:
        diagnostics.LOGS_DIR = old_logs
    src = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    stop = src[src.index("    def _do_stop"):]
    stop = stop[:stop.index("\n    def ", 10)]
    check("停止監聽時寫效能紀錄（真的停止流程有呼叫）", "self._write_perf_check()" in stop)


def main():
    QApplication.instance() or QApplication(sys.argv)
    for section in (section_logic, section_detect, section_watch, section_bridge, section_perf):
        try:
            section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    _drop_store()
    print("ALL_V345_PASSED" if OK else "V345_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
