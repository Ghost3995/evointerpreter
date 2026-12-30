"""v3.21 念給對方聽：語音包、文字→音標、聲音路由、念句子佇列、介面接線。

執行：.\\.venv\\Scripts\\python.exe tests\\test_voice_out.py
- 不需要語音包也能跑（假的 espeak／TTS／串流）；tests\\_artifacts\\kokoro\\packs 有真的語音包時，另外實測合成速度與音標。
- 不會從喇叭發出聲音、不會改 Windows 音效設定。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import queue
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import app.config as cfg_mod  # noqa: E402

_tmp = Path(tempfile.mkdtemp())
cfg_mod.USER_DATA_DIR = _tmp
cfg_mod.CONFIG_PATH = _tmp / "config.json"

import numpy as np  # noqa: E402

from app import offline_nmt  # noqa: E402,F401 — 先載入：清單大小在載入時算（測試會換掉固定網址清單）
from app import voice_out as vo  # noqa: E402
from app.config import AppConfig  # noqa: E402

FAILS: list = []
REAL_PACKS = ROOT / "tests" / "_artifacts" / "kokoro" / "packs"


def check(name, cond, detail=""):
    extra = ("  -> " + str(detail)[:240]) if not cond and str(detail) else ""
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{extra}")
    if not cond:
        FAILS.append(name)
    return bool(cond)


def section_text():
    print("[念之前整理文字]")
    check("拿掉詞彙表中文註解", vo.speakable_text("ETA 預計時間（ETA） is Friday") == "ETA ETA is Friday", vo.speakable_text("ETA 預計時間（ETA） is Friday"))
    check("預覽符號拿掉", vo.speakable_text("We will ship⋯") == "We will ship")
    check("全中文 → 不念", vo.speakable_text("我們下週出貨") == "")
    check("英文句是英文", vo.is_english_line("We need to confirm the schedule."))
    check("中文句不是英文", not vo.is_english_line("我們需要確認時程 OK"))
    check("夾一兩個英文縮寫的中文不是英文", not vo.is_english_line("這個 BOM 要更新"))
    check("空字串不是英文", not vo.is_english_line(""))


class FakeEspeak:
    def __init__(self):
        self.calls = []

    def phonemes(self, text, lang="en-us"):
        self.calls.append((text, lang))
        return text.lower().replace(" ", "_")


def section_phonemize():
    print("[文字 → 音標（標點保留、數字中間的點不切）]")
    vocab = {c: i for i, c in enumerate("abcdefghijklmnopqrstuvwxyz_0123456789 ,.!?;:—()\"")}
    es = FakeEspeak()
    out = vo.phonemize(es, "Hello, world!", "en-us", vocab)
    check("逗號、驚嘆號接回原位", out == "hello, world!", out)
    es.calls.clear()
    vo.phonemize(es, "Version 2.3 costs 1,250 at 10:30.", "en-us", vocab)
    check("2.3、1,250、10:30 不被當標點切開", [c[0] for c in es.calls] == ["Version 2.3 costs 1,250 at 10:30"], es.calls)
    out = vo.phonemize(es, "team—Alice (incl. tax)", "en-us", vocab)
    check("破折號前後不多空白、左括號前有空白", out == "team—alice (incl. tax)", out)
    out = vo.phonemize(es, "aéb", "en-us", vocab)
    check("不在模型字表的字元丟掉", out == "ab", out)
    chunks = vo.split_phonemes("ab, " * 300, 100)
    check("太長在標點切開、每段不超過上限", all(len(c) <= 100 for c in chunks) and len(chunks) > 5, [len(c) for c in chunks][:5])
    check("短的不切", vo.split_phonemes("hello.", 100) == ["hello."])
    a = np.concatenate([np.zeros(2400), np.ones(2400) * 0.5, np.zeros(4800)]).astype(np.float32)
    t = vo.trim_silence(a)
    check("頭尾靜音修掉（留一點點）", 2400 <= t.size <= 2400 + 2 * int(0.05 * vo.SAMPLE_RATE) + 2, t.size)
    r = vo.resample(np.ones(24000, dtype=np.float32), 24000, 48000)
    check("24k → 48k 長度加倍", r.size == 48000 and r.dtype == np.float32)


def _fake_artifacts(tmp: Path):
    """做一組假的語音包檔案（小檔，SHA256 自己算），換掉 voice_out 的固定網址清單。"""
    model = b"MODEL" * 100
    voices = b"VOICES" * 50
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("espeakng_loader/__init__.py", "x")
        zf.writestr("espeakng_loader/espeak-ng.dll", b"DLL")
        zf.writestr("espeakng_loader/espeak-ng-data/phontab", b"PH")
        zf.writestr("espeakng_loader/espeak-ng-data/en_dict", b"EN")
        zf.writestr("espeakng_loader/../evil.txt", b"EVIL")
    wheel = buf.getvalue()
    files = {"m.onnx": model, "v.bin": voices, "e.whl": wheel}
    arts = {}
    for name, data in files.items():
        arts[name] = vo.Artifact(name, f"https://example.invalid/{name}", hashlib.sha256(data).hexdigest(), len(data))
    return files, arts


def section_pack():
    print("[語音包：下載、驗證、解壓、狀態]")
    import httpx

    files, arts = _fake_artifacts(_tmp)
    saved = (vo.MODEL, vo.VOICES, vo.ESPEAK, vo.ARTIFACTS)
    vo.MODEL, vo.VOICES, vo.ESPEAK = arts["m.onnx"], arts["v.bin"], arts["e.whl"]
    vo.ARTIFACTS = (vo.MODEL, vo.VOICES, vo.ESPEAK)
    served = []

    def handler(req: httpx.Request):
        name = req.url.path.rsplit("/", 1)[-1]
        served.append(name)
        return httpx.Response(200, content=files[name])

    try:
        base = _tmp / "packs1"
        pack = vo.VoicePack(base)
        check("還沒裝", not pack.is_installed())
        prog = []
        with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
            pack.install(lambda f, s: prog.append(f), threading.Event(), client=cli)
        check("裝好了", pack.is_installed())
        check("三個檔都下載", sorted(served) == ["e.whl", "m.onnx", "v.bin"], served)
        check("espeak DLL 與資料解出來", (pack.espeak_dir / "espeak-ng.dll").is_file()
              and (pack.espeak_dir / "espeak-ng-data" / "en_dict").is_file())
        check("wheel 裡不要的檔案、路徑跳脫都不解", not (pack.espeak_dir / "__init__.py").exists()
              and not (base / "evil.txt").exists() and not (pack.dir / "evil.txt").exists())
        check("下載暫存資料夾清掉", not (pack.dir / ".download").exists())
        check("進度遞增到解壓", prog and prog[-1] >= 0.98 and prog == sorted(prog), prog[-3:])
        served.clear()
        with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
            pack.install(lambda f, s: None, threading.Event(), client=cli)
        check("已下載的模型不重抓（只抓 wheel）", served == ["e.whl"], served)

        files["v.bin"] = b"TAMPERED" * 10 + files["v.bin"][80:]  # 同大小、內容被改
        base2 = _tmp / "packs2"
        pack2 = vo.VoicePack(base2)
        err = ""
        try:
            with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
                pack2.install(lambda f, s: None, threading.Event(), client=cli)
        except RuntimeError as e:
            err = str(e)
        check("SHA256 不符 → 失敗、不算安裝", "SHA256" in err and not pack2.is_installed(), err)
        check("壞掉的檔案刪掉", not pack2.voices_path.exists())

        (pack.manifest_path).write_text(json.dumps({"model_sha256": "old", "espeak": vo.ESPEAK.name}), encoding="utf-8")
        check("模型版本不同就要重新下載", not pack.is_installed())
        pack.uninstall()
        check("刪除後資料夾不在", not pack.dir.exists())

        print("[語音包放在離線包清單]")
        spec = next((s for s in offline_nmt.OFFLINE_PACK_CATALOG if s.pack_id == vo.VOICE_PACK_ID), None)
        check("清單裡有「念給對方聽」", spec is not None and spec.kind == "voice")
        mgr = offline_nmt.OfflineNmtManager(_tmp / "packs3")
        row = next((p for p in mgr.list_packs() if p["pack_id"] == vo.VOICE_PACK_ID), None)
        check("清單列出大小與未下載", row is not None and not row["installed"] and row["size_mb"] > 100, row)
        calls = []
        mgr.voice.install = lambda prog, cancel: (calls.append(1), prog(0.5, "下載中 50%"))
        ok = mgr.download_pack(vo.VOICE_PACK_ID)
        st = next(p for p in mgr.list_packs() if p["pack_id"] == vo.VOICE_PACK_ID)
        check("下載走語音包自己的 install", ok and calls == [1] and "已就緒" in st["status_text"], st["status_text"])
        mgr.voice.install = lambda prog, cancel: (_ for _ in ()).throw(RuntimeError("檔案驗證失敗（SHA256 不符）：x"))
        ok = mgr.download_pack(vo.VOICE_PACK_ID)
        st = next(p for p in mgr.list_packs() if p["pack_id"] == vo.VOICE_PACK_ID)
        check("失敗顯示原因", not ok and st["status_text"].startswith("失敗："), st["status_text"])
    finally:
        vo.MODEL, vo.VOICES, vo.ESPEAK, vo.ARTIFACTS = saved


def section_router():
    print("[聲音路由：語音片段與麥克風轉送混在一起]")
    r = vo.VoiceRouter(passthrough=True)
    r.mode, r.out_rate, r.out_channels = "cable", 48000, 2
    mic = (np.ones(960, dtype=np.float32) * 0.25).tobytes()
    for _ in range(3):
        r._mic_cb(mic, 960, None, 0, 1, 48000)
    out = np.frombuffer(r._out_cb(None, 960, None, 0)[0], dtype=np.float32)
    check("沒在念：送出麥克風（雙聲道）", out.size == 1920 and abs(out.mean() - 0.25) < 1e-6, out[:4])
    for _ in range(100):  # 2 秒的麥克風，緩衝最多 0.25 秒
        r._mic_cb(mic, 960, None, 0, 1, 48000)
    check("麥克風轉送最多積 0.25 秒（延遲不會越積越大）", r._mic_len <= int(vo.MIC_BUFFER_MAX_S * 48000), r._mic_len)
    st = (np.ones(2000, dtype=np.float32) * 0.5)
    r._clip_done.clear()
    r._clip_pos = 0
    r._clip = st
    out = np.frombuffer(r._out_cb(None, 960, None, 0)[0], dtype=np.float32)
    check("在念：只送語音、麥克風那段丟掉", abs(out.mean() - 0.5) < 1e-6 and r._mic_len <= int(vo.MIC_BUFFER_MAX_S * 48000) - 960 + 960)
    r._out_cb(None, 960, None, 0)
    out = np.frombuffer(r._out_cb(None, 960, None, 0)[0], dtype=np.float32)
    check("念完標記結束、之後回到麥克風", r._clip_done.is_set() and r._clip is None)
    r.passthrough = False
    r._mic_buf.clear()
    r._mic_len = 0
    r._mic_cb(mic, 960, None, 0, 1, 48000)
    check("關掉轉送就不收麥克風", r._mic_len == 0)
    r2 = vo.VoiceRouter()
    check("串流沒開時 play 回 False（不會卡住）", r2.play(np.ones(100, dtype=np.float32)) is False)
    stereo = np.stack([np.ones(480) * 0.2, np.ones(480) * 0.6], axis=1).astype(np.float32).ravel().tobytes()
    r.passthrough = True
    r._mic_cb(stereo, 480, None, 0, 2, 48000)
    check("雙聲道麥克風轉成單聲道", abs(r._take_mic(480).mean() - 0.4) < 1e-6)

    print("[喇叭播放時，自己的聲音不辨識]")
    from app import pipeline as pl

    p = pl.TranslationPipeline.__new__(pl.TranslationPipeline)
    p._running = False
    p._audio_queue = queue.Queue()
    vo._SELF_UNTIL[0] = time.monotonic() + 5
    p._put_frame(("peer", np.ones(512, dtype=np.float32), 1.0))
    ch, fr, ts = p._audio_queue.get_nowait()
    check("念的時候收到的聲音換成靜音（時間照走）", ch == "peer" and ts == 1.0 and not fr.any())
    vo._SELF_UNTIL[0] = 0.0
    p._put_frame(("peer", np.ones(512, dtype=np.float32), 2.0))
    check("念完就恢復", p._audio_queue.get_nowait()[1].all())


class FakeTts:
    def __init__(self, fail=False):
        self.fail = fail
        self.texts = []
        self.gate = threading.Event()
        self.gate.set()

    def synth(self, text, voice, speed):
        self.gate.wait(5)
        if self.fail:
            raise ValueError("boom")
        self.texts.append((text, voice, speed))
        return np.ones(2400, dtype=np.float32)


class FakeRouter:
    def __init__(self, ok=True):
        self.ok = ok
        self.played = []

    def play(self, audio, wait=True):
        self.played.append(audio.size)
        return self.ok

    def cancel(self):
        pass


def _wait(cond, t=5.0):
    end = time.time() + t
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


def section_speaker():
    print("[念句子佇列]")
    tts, router, states = FakeTts(), FakeRouter(), []
    sp = vo.VoiceSpeaker(None, router, on_state=lambda s, d: states.append(s), tts_factory=lambda: tts)
    sp.voice, sp.speed = "am_michael", 1.2
    sp.start()
    check("全中文不排", sp.say("我們下週出貨") is False)
    check("英文排進去", sp.say("We will ship next week.") is True)
    check("合成並播放", _wait(lambda: router.played and states[-1] == "idle"), states)
    check("用設定的語音與語速", tts.texts[-1] == ("We will ship next week.", "am_michael", 1.2), tts.texts)
    check("狀態順序：載入→合成→播放→閒置", states[:4] == ["loading", "synth", "playing", "idle"], states)
    tts.gate.clear()
    sp.say("First one.")
    _wait(lambda: states[-1] == "synth")
    sp.say("Second.", replace=False)
    sp.say("Third.", replace=True)
    tts.gate.set()
    _wait(lambda: len(tts.texts) >= 3)
    time.sleep(0.2)
    check("「念最新一句」蓋掉還沒念的（Second 沒念）", [t[0] for t in tts.texts[1:]] == ["First one.", "Third."], tts.texts)
    sp.stop()
    states.clear()
    bad = vo.VoiceSpeaker(None, FakeRouter(ok=False), on_state=lambda s, d: states.append((s, d)), tts_factory=lambda: FakeTts())
    bad.start()
    bad.say("Hello there.")
    check("播放裝置沒開 → 回報錯誤", _wait(lambda: ("error", "no_device") in states), states)
    bad.stop()
    states.clear()
    boom = vo.VoiceSpeaker(None, FakeRouter(), on_state=lambda s, d: states.append((s, d)), tts_factory=lambda: FakeTts(fail=True))
    boom.start()
    boom.say("Hello there.")
    check("合成失敗 → 回報錯誤、執行緒還活著", _wait(lambda: ("error", "ValueError") in states) and boom._thread.is_alive(), states)
    boom.say("Again.")
    check("之後還能再念", _wait(lambda: states.count(("error", "ValueError")) == 2), states)
    boom.stop()


def section_bridge():
    print("[介面接線：最新一句、自動念、右鍵、快捷鍵、狀態列、雙向前的模式]")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication(sys.argv)
    from app import hotkeys as hk
    from app import two_way
    from app import ui_overlay as ui
    from app.pipeline import SubtitleItem

    check("快捷鍵動作有「念出我最新一句」", "speak_last" in hk.DEFAULT_HOTKEYS)
    check("預設不綁鍵（不搶其他程式的組合鍵）", hk.DEFAULT_HOTKEYS.get("speak_last") == "")
    b = ui.OverlayBridge(AppConfig(audio_mode="two_way", source_language="en", target_language="zh-TW"))
    try:
        b._offline_mgr = offline_nmt.OfflineNmtManager(_tmp / "packs_bridge")
        check("快捷鍵接到 speakLatest", b._hotkey_callbacks().get("speak_last") == b.speakLatest)
        said = []

        class FakeSpeaker:
            voice, speed = "af_heart", 1.0

            def say(self, text, replace=True):
                said.append((text, replace))
                return True

            def stop(self):
                pass

        me = two_way.ME_UTT_OFFSET + 3
        b._cfg.voice_out_enabled = True
        b.on_subtitle_update(SubtitleItem(me, "", "zh", "我們下週出貨", "We will ship next week.", True))
        b.on_subtitle_update(SubtitleItem(7, "", "en", "Sounds good.", "聽起來不錯。", True))
        b.on_subtitle_update(SubtitleItem(8, "", "en", "OK", "Okay then.", True))
        check("雙向對話只記「我」說的英文", b._voice_latest == (me, "We will ship next week."), b._voice_latest)
        b.speakLatest()
        check("語音包沒裝 → 提示並打開語音包清單", "語音包" in b._status_text, b._status_text)
        b._voice_pack().is_installed = lambda: True
        b._sync_voice_out = lambda: None
        b._voice_speaker = FakeSpeaker()
        b.speakLatest()
        check("🔊／快捷鍵念出最新一句", said == [("We will ship next week.", True)], said)
        b._cfg.voice_out_auto = True
        b.on_subtitle_update(SubtitleItem(me + 1, "", "zh", "好", "Sure, see you then.", True))
        b.on_subtitle_update(SubtitleItem(me + 1, "", "zh", "好", "Sure, see you then.", True))
        check("開了自動念：我說完就念、同一句不念兩次", said[1:] == [("Sure, see you then.", False)], said)
        b._cfg.voice_out_auto = False
        b._cfg.voice_out_enabled = False
        b.on_subtitle_update(SubtitleItem(me + 2, "", "zh", "再見", "Bye.", True))
        check("關掉念給對方聽就不記", b._voice_latest[0] == me + 1)
        b._voice_speaker = None
        b.speakLatest()
        check("沒開時按 🔊 → 告訴使用者去哪裡開", "設定" in b._status_text, b._status_text)
        b._cfg.voice_out_enabled = True

        menu = b.build_card_menu(5, "我們下週出貨", "We will ship next week.", False)
        act = next((a for a in menu.actions() if a.objectName() == "speakSentence"), None)
        check("右鍵有「🔊 念給對方聽」", act is not None and act.isEnabled())
        menu = b.build_card_menu(6, "Sounds good.", "聽起來不錯。", False)
        act = next((a for a in menu.actions() if a.objectName() == "speakSentence"), None)
        check("譯文是中文時念英文原文", act is not None and act.isEnabled())
        menu = b.build_card_menu(6, "我們", "我們", False)
        act = next((a for a in menu.actions() if a.objectName() == "speakSentence"), None)
        check("沒有英文 → 灰掉", act is not None and not act.isEnabled())
        b._cfg.voice_out_enabled = False
        menu = b.build_card_menu(6, "x", "We ship.", False)
        check("沒開念給對方聽就不出現", not any(a.objectName() == "speakSentence" for a in menu.actions()))
        b._cfg.voice_out_enabled = True

        b._detected_lang = "EN"
        lab = b.detectedLangLabel
        check("狀態列雙向兩個方向都顯示", "對方" in lab and "我" in lab and "🔊" in lab and lab.count("→") == 2, lab)
        b._cfg.audio_mode = "system_loopback"
        check("一般模式維持單一方向", b.detectedLangLabel.count("→") == 1, b.detectedLangLabel)

        b._on_voice_state("loading", "")
        check("載入中：按鈕顯示忙碌", b.voiceOutBusy and "載入" in b._status_text)
        b._voice_router = SimpleNamespace(mode="speaker", cancel=lambda: said.append(("CANCEL", None)), stop=lambda: None)
        b._on_voice_state("playing", "Hello")
        check("沒有 VB-CABLE 第一次念：提示勾「包含電腦音效」", "包含電腦音效" in b._status_text, b._status_text)
        b._on_voice_state("playing", "Hello again")
        check("之後只顯示在念什麼", b._status_text.endswith("Hello again"), b._status_text)
        b.speakLatest()
        check("正在念時按 🔊 → 停止", said[-1] == ("CANCEL", None), said[-1])
        b._on_voice_state("idle", "")
        check("念完不忙碌", not b.voiceOutBusy)
        b._voice_router = None

        print("[雙向對話：關掉時回到切換前的模式，重開 App 也記得]")
        b._cfg.audio_mode = "microphone"
        b.toggleTwoWay()
        check("切到雙向", b._cfg.audio_mode == "two_way")
        check("切換前的模式存進設定", b._cfg.pre_two_way_mode == "microphone", b._cfg.pre_two_way_mode)
        saved = json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8"))
        check("寫進設定檔", saved.get("pre_two_way_mode") == "microphone", saved.get("pre_two_way_mode"))
        b2 = ui.OverlayBridge(AppConfig.load())
        b2.toggleTwoWay()
        check("新開的 App 關掉雙向 → 回到麥克風（以前回到系統音訊）", b2._cfg.audio_mode == "microphone", b2._cfg.audio_mode)
        b2.cleanup()
    finally:
        b.cleanup()

    print("[設定視窗：念給對方聽的欄位存取]")
    dlg = ui.SettingsDialog(AppConfig(voice_out_enabled=True, voice_out_voice="bm_george", voice_out_speed=1.2,
                                      voice_out_auto=True, voice_out_passthrough=False))
    check("讀進設定", dlg.chk_voice_out.isChecked() and dlg.cmb_voice.currentData() == "bm_george"
          and abs(dlg.spn_voice_speed.value() - 1.2) < 1e-6 and dlg.chk_voice_auto.isChecked()
          and not dlg.chk_voice_passthrough.isChecked())
    dlg.chk_voice_out.setChecked(False)
    dlg.cmb_voice.setCurrentIndex(dlg.cmb_voice.findData("af_heart"))
    dlg.spn_voice_speed.setValue(0.9)
    new = dlg.build_updated_config()
    check("存回設定", (new.voice_out_enabled, new.voice_out_voice, new.voice_out_speed, new.voice_out_auto,
                     new.voice_out_passthrough) == (False, "af_heart", 0.9, True, False),
          (new.voice_out_enabled, new.voice_out_voice, new.voice_out_speed))
    dlg.set_voice_hooks({"status": lambda: "語音包：已安裝；VB-CABLE：已安裝", "test": lambda v, s: f"試聽 {v} {s}"})
    check("狀態文字顯示", "VB-CABLE" in dlg.lbl_voice_status.text())
    dlg._on_voice_test()
    check("試聽用目前選的語音與語速", dlg.lbl_voice_status.text() == "試聽 af_heart 0.9", dlg.lbl_voice_status.text())
    dlg.deleteLater()


def section_real():
    print("[真的語音包（tests\\_artifacts\\kokoro\\packs）]")
    pack = vo.VoicePack(REAL_PACKS)
    if not pack.is_installed():
        print("  SKIP  沒有真的語音包（跑 tools\\tts_bench.py 會裝一份）")
        return
    t0 = time.perf_counter()
    tts = vo.KokoroTts(pack)
    load = time.perf_counter() - t0
    check("載入 < 5 秒", load < 5, f"{load:.2f}s")
    ph = tts.phonemes("Hello, world!", "af_heart")
    check("音標跟 kokoro-onnx 一樣", ph == "həlˈoʊ, wˈɜːld!", ph)
    check("英式語音用英式音標", tts.phonemes("schedule", "bf_emma") != tts.phonemes("schedule", "af_heart"))
    tts.synth("Warm up.")
    for voice, _n, _l in vo.VOICE_CHOICES:
        t0 = time.perf_counter()
        a = tts.synth("Can you send me the latest test report before Friday?", voice)
        dt = time.perf_counter() - t0
        dur = a.size / vo.SAMPLE_RATE
        check(f"{voice}：2–5 秒語音、合成比播放快", 2.0 < dur < 5.0 and dt < dur and 0.05 < float(np.abs(a).max()) <= 1.0,
              f"{dur:.2f}s audio in {dt:.2f}s")
    a = tts.synth(" ".join(["We will confirm the shipping schedule with the customer next week."] * 12))
    check("超過模型上限的長文切段念完", a.size / vo.SAMPLE_RATE > 30, a.size / vo.SAMPLE_RATE)
    slow = tts.synth("Okay, next slide.", speed=0.8).size
    fast = tts.synth("Okay, next slide.", speed=1.4).size
    check("語速有作用", slow > fast * 1.3, (slow, fast))
    check("這台電腦能偵測 VB-CABLE（不出錯）", isinstance(vo.cable_installed(), bool))


def section_device():
    print("[真的播放裝置（播靜音，不會出聲）]")
    from app.audio_capture import _GATE

    r = vo.VoiceRouter(passthrough=False)
    r.start()
    try:
        ok = _wait(lambda: r.mode != "", 5)
        check("找到播放裝置並開好", ok, r.mode)
        if not ok:
            return
        print(f"  info  mode={r.mode} rate={r.out_rate} ch={r.out_channels}")
        seen = []
        t = threading.Thread(target=lambda: seen.append(r.play(np.zeros(int(0.4 * vo.SAMPLE_RATE), dtype=np.float32))))
        t0 = time.perf_counter()
        t.start()
        if r.mode == "speaker":
            check("喇叭模式念的時候，自己的聲音算靜音", _wait(lambda: vo.self_audio_active(), 2))
        t.join(5)
        dt = time.perf_counter() - t0
        check("播完才回來（0.4 秒語音）", seen == [True] and 0.3 < dt < 3.0, (seen, round(dt, 2)))
        if r.mode == "speaker":
            check("播完後尾音保護很快結束", _wait(lambda: not vo.self_audio_active(), 2))
        _GATE.request_refresh()
        check("裝置變更（重新列舉）後自動重開", _wait(lambda: r.mode != "" and not r._reopen.is_set(), 5))
        seen.clear()
        threading.Thread(target=lambda: seen.append(r.play(np.zeros(2400, dtype=np.float32)))).start()
        check("重開後還能念", _wait(lambda: seen == [True], 5), seen)
    finally:
        r.stop()
    check("停止後執行緒結束", r._thread is None)

    print("[模擬 VB-CABLE 模式：輸出串流＋麥克風轉送串流都開得起來（輸出靜音）]")
    saved = vo.find_cable
    vo.find_cable = lambda outs: next((d for d in outs if not d[1].startswith(vo.CABLE_RECORDING)), None)
    r = vo.VoiceRouter(passthrough=True)
    got = []
    real_mic_cb = r._mic_cb
    r._mic_cb = lambda *a: (got.append(1), real_mic_cb(*a))[1]
    r._take_mic = lambda n: np.zeros(n, dtype=np.float32)  # 不把麥克風真的播出來
    r.start()
    try:
        check("cable 模式開好", _wait(lambda: r.mode == "cable", 5), r.mode)
        check("麥克風轉送有收到聲音框", _wait(lambda: len(got) > 5, 5), len(got))
        seen = []
        threading.Thread(target=lambda: seen.append(r.play(np.zeros(4800, dtype=np.float32)))).start()
        check("cable 模式念完回來", _wait(lambda: seen == [True], 5), seen)
        check("cable 模式不把系統音訊當自己的聲音", not vo.self_audio_active())
    finally:
        r.stop()
        vo.find_cable = saved


def main() -> int:
    section_text()
    section_phonemize()
    section_pack()
    section_router()
    section_speaker()
    section_bridge()
    section_real()
    section_device()
    if FAILS:
        print(f"FAILED {len(FAILS)}: {FAILS}")
        return 1
    print("ALL_VOICE_OUT_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
