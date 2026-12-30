"""v3.52 回歸測試：按住說話（藍圖 3.52；雙向對話時按住快捷鍵才收我的聲音，放開就把英文念給對方）。

A 狀態：按下、放開、重複按下不算、左右 Ctrl／Shift／Alt 同一個鍵；原始輸入的位元組 → (鍵碼, 放開)
B Windows：按住期間向 Windows 登記鍵盤原始輸入到真的視窗、放開取消；WM_INPUT 經過原生事件過濾器交給放開處理
C 管線（真的切句、假 VAD）：沒按就什麼都不送（說話也不會有字幕）；按住才收；放開那一下馬上定稿（不等 0.75 秒停頓）；
  按住時不經防回音閘；設定關掉或不是雙向對話 → 跟 3.51 一樣
D 真視窗：快捷鍵按下 → 開始收、狀態列說明；鍵放開 → 停止；別的鍵放開不算；放開得太快（已經放開）→ 馬上停；
  最多按住 60 秒自動放開；沒開／不是雙向 → 只說明怎麼用；開著時定稿句一定念（不看「自動念」），不轉送真麥克風
E 設定：勾選框、快捷鍵動作（預設不綁鍵，U12）、英文介面字串

全部鎖螢幕可跑（不按真的鍵：WM_HOTKEY 的處理直接呼叫、按鍵狀態用假的）。執行：.\\.venv\\Scripts\\python.exe tests\\test_352.py
"""
from __future__ import annotations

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

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import hotkeys as hk  # noqa: E402
from app import two_way  # noqa: E402

try:
    from app import push_to_talk as ptt
except ImportError:  # 3.51 以前沒有
    ptt = None

_tmp = tempfile.TemporaryDirectory()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(_tmp.name), Path(_tmp.name) / "config.json"

OK = True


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


def wait_until(pred, sec=3.0):
    end = time.time() + sec
    while time.time() < end:
        QApplication.instance().processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


def section_a():
    print("[A] 狀態與原始輸入解析")
    if ptt is None:
        check("有 app.push_to_talk", False)
        return
    t = [100.0]
    st = ptt.PttState(clock=lambda: t[0])
    check("按下", st.press(0x77) and st.held and st.vk == 0x77)
    check("按著又來一次按下不算", not st.press(0x77) and st.presses == 1)
    check("別的鍵放開不算、按下不算", not st.matches_release(0x41, True) and not st.matches_release(0x77, False))
    check("同一個鍵放開才算", st.matches_release(0x77, True))
    t[0] += 2.5
    check("放開回傳按住秒數", st.release() == 2.5 and not st.held)
    check("沒按著放開 → None", st.release() is None)
    st.press(0x11)
    check("左 Ctrl（0xA2）放開＝Ctrl", st.matches_release(0xA2, True))
    t[0] += 0.1
    st.release()
    check("太短的一按記成誤觸", st.short_taps == 1)
    st.press(0x77)
    st.release(auto=True)
    check("自動放開另外記", st.auto_releases == 1)
    raw = ptt.RAWINPUT_KB()
    raw.header.dwType = ptt.RIM_TYPEKEYBOARD
    raw.header.dwSize = ctypes.sizeof(raw)
    raw.keyboard.VKey = 0x77
    raw.keyboard.Flags = ptt.RI_KEY_BREAK
    check("鍵盤原始輸入 → (F8, 放開)", ptt.parse_keyboard(bytes(raw)) == (0x77, True))
    raw.keyboard.Flags = 0
    check("按下 → (F8, 沒放開)", ptt.parse_keyboard(bytes(raw)) == (0x77, False))
    raw.header.dwType = 0
    check("滑鼠的原始輸入 → None", ptt.parse_keyboard(bytes(raw)) is None)
    check("太短的資料 → None", ptt.parse_keyboard(b"\x01\x00") is None)


def section_b():
    print("[B] Windows：登記原始輸入、事件過濾器")
    if ptt is None:
        check("有 app.push_to_talk", False)
        return
    from PySide6.QtWidgets import QWidget

    from app.ui_overlay import WM_HOTKEY, GlobalHotkeyFilter

    app = QApplication.instance() or QApplication(sys.argv)
    w = QWidget()
    w.resize(50, 50)
    hwnd = int(w.winId())
    check("按住時登記鍵盤原始輸入到真的視窗（不在前景也收）", ptt.listen_keyboard(hwnd, True))
    check("放開時取消登記", ptt.listen_keyboard(hwnd, False))
    got = []
    flt = GlobalHotkeyFilter(actions={}, target_hwnd=hwnd, on_raw_key=lambda vk, up: got.append((vk, up)))
    orig = ptt.read_raw_input
    ptt.read_raw_input = lambda lp: (0x77, True) if lp == 1234 else None
    try:
        msg = ctypes.wintypes.MSG()
        msg.hWnd, msg.message, msg.wParam, msg.lParam = hwnd, ptt.WM_INPUT, 0, 1234
        handled = flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))
        pump(0.05)
        check("WM_INPUT → 放開處理拿到 (鍵碼, 放開)", got == [(0x77, True)], got)
        check("WM_INPUT 不攔下（Windows 要自己清掉原始輸入）", not handled[0], handled)
        msg.message = WM_HOTKEY
        flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))
        pump(0.05)
        check("其他訊息不會叫放開處理", len(got) == 1, got)
    finally:
        ptt.read_raw_input = orig
        w.deleteLater()
        app.processEvents()


class FakeVad:
    def __init__(self):
        self.p = 0.0

    def prob(self, _frame):
        return self.p

    def reset_states(self):
        pass


def section_c():
    print("[C] 管線：沒按不送、按住才收、放開就定稿")
    import app.pipeline as pl

    QApplication.instance() or QApplication(sys.argv)
    cfg = cfg_mod.AppConfig(asr_provider="local_whisper", source_language="en", target_language="zh-TW",
                            enable_speaker_diarization=False, speaker_change_split=False)
    cfg.audio_mode = "two_way"
    cfg.ptt_enabled = True
    pipe = pl.TranslationPipeline(cfg)
    try:
        if not hasattr(pipe, "_mic_events"):
            check("pipeline._mic_events", False)
            return
        vad = FakeVad()
        pipe._mic_segmenter._vad = vad
        rng = np.random.default_rng(2)
        t = [2000.0]

        def feed(n, speech, guard=True):
            vad.p = 0.9 if speech else 0.0
            evs = []
            for _ in range(n):
                t[0] += 0.032
                evs.extend(pipe._mic_events(rng.standard_normal(512).astype(np.float32) * 0.1, t[0], t[0], guard))
            return evs

        check("開著＋雙向 → 作用中", pipe.push_to_talk_on())
        evs = feed(60, True)
        check("沒按：講話也什麼都不送（沒有暫時、沒有定稿）", evs == [] and not pipe._mic_segmenter._speaking, len(evs))
        pipe._echo.mic_blocked = lambda ts: True  # 對方正在講：平常麥克風會被防回音閘擋掉
        pipe.ptt_hold(True)
        evs = feed(40, True)
        check("按住：收聲音（不經防回音閘）", pipe._mic_segmenter._speaking and all(not e.is_final for e in evs), len(evs))
        pipe.ptt_hold(False)
        t_rel = t[0]
        evs = feed(1, False)
        fins = [e for e in evs if e.is_final]
        check("放開：下一個音框就定稿（不等 0.75 秒停頓）", len(fins) == 1 and pipe.ptt_flushes == 1, len(fins))
        check("定稿的音訊是按住那段（> 1 秒）", fins and len(fins[0].audio) / 16000 > 1.0, fins and len(fins[0].audio))
        check("定稿的時間在放開那一刻", fins and abs(fins[0].t_voice_end - fins[0].t_end) < 1e-6 and fins[0].t_end >= t_rel - 1,
              fins and (fins[0].t_end, t_rel))
        evs = feed(60, True)
        check("放開之後又沒在收", evs == [], len(evs))
        pipe.ptt_hold(True)
        evs = feed(3, True)
        pipe.ptt_hold(False)
        evs += feed(1, False)
        check("很短的一按（< 10 個音框）→ 不送定稿", not any(e.is_final for e in evs), len(evs))

        pcfg = pipe._cfg
        pcfg.ptt_enabled = False
        pipe._echo.mic_blocked = lambda ts: False
        check("設定關掉 → 不作用", not pipe.push_to_talk_on())
        evs = feed(40, True, guard=False) + feed(40, False, guard=False)
        check("設定關掉 → 跟 3.51 一樣照停頓定稿", sum(1 for e in evs if e.is_final and not getattr(e, "speculative", False)) == 1, len(evs))
        pcfg.ptt_enabled, pcfg.audio_mode = True, "system_loopback"
        check("不是雙向對話 → 不作用", not pipe.push_to_talk_on())
    finally:
        try:
            pipe.shutdown()
        except Exception:  # noqa: BLE001
            pass


def section_d():
    print("[D] 真視窗：按下、放開、自動放開、念出來")
    if ptt is None:
        check("有 app.push_to_talk", False)
        return
    from app import voice_out
    from app.pipeline import SubtitleItem
    from app.ui_overlay import create_overlay_engine

    app = QApplication.instance() or QApplication(sys.argv)
    engine = bridge = win = None
    down = [True]
    orig_down, orig_max = ptt.KEY_IS_DOWN, ptt.MAX_HOLD_S
    ptt.KEY_IS_DOWN = lambda vk: down[0]
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.subtitle_mode = False
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        cfg.hotkeys["push_to_talk"] = "Ctrl+Alt+F8"
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        win.show()
        pump(0.3)
        if not hasattr(bridge, "_ptt_press"):
            check("bridge._ptt_press", False)
            return
        sig = []
        bridge.ptt_changed.connect(lambda held: sig.append(held))
        check("快捷鍵動作接上按住說話", bridge._hotkey_callbacks().get("push_to_talk") == bridge._ptt_press)

        bridge._cfg.ptt_enabled = False
        bridge._cfg.audio_mode = "two_way"
        bridge._ptt_press()
        check("設定沒開 → 只說明怎麼打開，不收聲音", sig == [] and "按住說話還沒開" in bridge._status_text, bridge._status_text)
        bridge._cfg.ptt_enabled = True
        bridge._cfg.audio_mode = "system_loopback"
        bridge._ptt_press()
        check("不是雙向對話 → 說明要先切雙向", sig == [] and "雙向對話" in bridge._status_text, bridge._status_text)

        bridge._cfg.audio_mode = "two_way"
        bridge._status_text = "就緒"
        bridge._ptt_press()
        check("按下 → 開始收（管線收到按住）、狀態列說明", sig == [True] and "按住說話中" in bridge._status_text, (sig, bridge._status_text))
        check("按住期間向 Windows 登記了原始輸入（真的視窗）", bridge._ptt_listening)
        bridge._on_raw_key(0x41, True)
        check("別的鍵放開 → 不停", sig == [True] and bridge._ptt.held)
        bridge._on_raw_key(0x77, False)
        check("F8 按著的重複輸入 → 不停", sig == [True])
        bridge._on_raw_key(0x77, True)
        check("F8 放開 → 停止收、狀態列回到原本", sig == [True, False] and bridge._status_text == "就緒" and not bridge._ptt_listening,
              (sig, bridge._status_text))

        down[0] = False
        sig.clear()
        bridge._ptt_press()
        check("按下時鍵已經放開（很短的一按）→ 馬上停，麥克風不會一直開著", sig == [True, False] and not bridge._ptt.held, sig)
        down[0] = True
        sig.clear()
        ptt.MAX_HOLD_S = 0.3
        bridge._ptt_press()
        ok = wait_until(lambda: sig == [True, False], 2.0)
        check("一直沒收到放開 → 最多按住的時間到就自動放開", ok and "自動放開" in bridge._status_text, (sig, bridge._status_text))
        ptt.MAX_HOLD_S = orig_max

        spoken = []
        bridge._speak = lambda text, utt_id=-1, replace=True: spoken.append((text, utt_id, replace)) or True
        me = two_way.ME_UTT_OFFSET
        bridge._cfg.voice_out_enabled = True
        bridge._cfg.voice_out_auto = False
        bridge._voice_on_final(SubtitleItem(me + 1, "10:00:00", "zh", "我們下週出貨", "We will ship next week.", True))
        check("按住說話開著：我的定稿句一定念（不看「自動念」）、排隊不蓋掉", spoken == [("We will ship next week.", me + 1, False)], spoken)
        bridge._voice_on_final(SubtitleItem(5, "10:00:01", "en", "OK.", "好。", True))
        check("對方的句子不念", len(spoken) == 1, spoken)
        bridge._cfg.ptt_enabled = False
        bridge._voice_on_final(SubtitleItem(me + 2, "10:00:02", "zh", "好", "Sure, see you then.", True))
        check("按住說話關掉、自動念也關 → 不念（3.51 的行為）", len(spoken) == 1, spoken)
        bridge._cfg.ptt_enabled = True
        bridge._cfg.voice_out_enabled = False
        bridge._status_text = ""
        bridge._voice_on_final(SubtitleItem(me + 3, "10:00:03", "zh", "好", "Sure.", True))
        check("念給對方聽沒開 → 狀態列說一次怎麼打開", "念給對方聽" in bridge._status_text, bridge._status_text)

        made = {}

        class FakeRouter:
            def __init__(self, *a, **k):
                self.passthrough = k.get("passthrough", True)
                self.mic_allowed = lambda: True
                self.mode = "cable"
                made["router"] = self

            def start(self):
                pass

            def stop(self):
                pass

            def reopen(self):
                pass

        class FakeSpeaker:
            def __init__(self, *a, **k):
                self.voice, self.speed = "", 1.0

            def start(self):
                pass

            def stop(self):
                pass

        orig_r, orig_s = voice_out.VoiceRouter, voice_out.VoiceSpeaker
        pack = bridge._voice_pack()
        orig_inst = pack.is_installed
        voice_out.VoiceRouter, voice_out.VoiceSpeaker = FakeRouter, FakeSpeaker
        pack.is_installed = lambda: True
        try:
            bridge._stop_voice_out()
            bridge._cfg.voice_out_enabled = True
            bridge._sync_voice_out()
            r = made.get("router")
            check("按住說話開著＋雙向 → 不轉送真麥克風（對方只聽英文語音）", r is not None and r.mic_allowed() is False)
            bridge._cfg.audio_mode = "system_loopback"
            check("不是雙向對話 → 照常轉送", r is not None and r.mic_allowed() is True)
            bridge._cfg.audio_mode = "two_way"
            bridge._cfg.ptt_enabled = False
            check("按住說話關掉 → 照常轉送", r is not None and r.mic_allowed() is True)
        finally:
            bridge._stop_voice_out()
            voice_out.VoiceRouter, voice_out.VoiceSpeaker = orig_r, orig_s
            pack.is_installed = orig_inst
        real = voice_out.VoiceRouter()
        real.mode = "cable"
        real.mic_allowed = lambda: False
        real._mic_cb(np.ones(480, np.float32).tobytes(), 480, None, 0, ch=1, rate=48000)
        check("轉送的麥克風回呼：不允許時一點都不收", real._mic_len == 0, real._mic_len)
        real.mic_allowed = lambda: True
        real._mic_cb(np.ones(480, np.float32).tobytes(), 480, None, 0, ch=1, rate=48000)
        check("允許時照常收", real._mic_len > 0, real._mic_len)

        bridge._cfg.ptt_enabled = True
        bridge._ptt_press()
        sig.clear()
        bridge.cleanup()
        check("關掉 App 時按著 → 放開（取消原始輸入登記）", sig == [False] and not bridge._ptt_listening, sig)
    finally:
        ptt.KEY_IS_DOWN, ptt.MAX_HOLD_S = orig_down, orig_max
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


def section_e():
    print("[E] 設定與快捷鍵")
    from app import i18n
    from app.ui_overlay import SettingsDialog

    QApplication.instance() or QApplication(sys.argv)
    check("快捷鍵清單有「按住說話」、預設不綁鍵（U12）", "push_to_talk" in hk.DEFAULT_HOTKEYS and hk.DEFAULT_HOTKEYS["push_to_talk"] == "",
          hk.DEFAULT_HOTKEYS.get("push_to_talk"))
    check("設定預設關（U1）", cfg_mod.AppConfig().ptt_enabled is False if hasattr(cfg_mod.AppConfig(), "ptt_enabled") else False)
    cfg = cfg_mod.AppConfig()
    sd = SettingsDialog(cfg)
    try:
        chk = getattr(sd, "chk_ptt", None)
        check("設定有「按住說話」勾選框", chk is not None and chk.objectName() == "chkPtt")
        if chk is not None:
            check("帶出目前值（關）", not chk.isChecked())
            chk.setChecked(True)
            out = sd.build_updated_config()
            check("勾了存回設定", out is not None and getattr(out, "ptt_enabled", None) is True, out and getattr(out, "ptt_enabled", None))
    finally:
        sd.deleteLater()
    i18n.set_language("en")
    try:
        for zh in ("按住說話：", "🎙 按住說話中…放開就念給對方", "🎙 按住說話只在雙向對話（對方＋我）時有用：先切到雙向對話",
                   "按住說話（雙向對話：按住才收我的聲音，放開念英文給對方）"):
            en = i18n.t(zh)
            check(f"英文介面：{zh[:14]}…", en != zh and not any("一" <= c <= "鿿" for c in en), en)
    finally:
        i18n.set_language("zh")


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    section_e()
    print("ALL_V352_PASSED" if OK else "SOME_V352_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
