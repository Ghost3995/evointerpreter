"""v3.26：加強氣音辨識（預設關）、講者名字不可以是播放器名或片名（#49）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_326.py   （不需要顯示卡；有 tests\\_artifacts\\whisper_voice 的真人氣音時多跑一段真實素材）
"""
import inspect
import os
import socket
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# 跟程式一樣的繪圖迴圈（app\entry.py）。預設的 threaded 迴圈在螢幕關掉（鎖定後自動關螢幕）時動畫不會走，
# 導讀停在第一格，這支測試就誤報失敗（2026-12-08 發現；程式本身一直用 basic，不受影響）。
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from app import config as cfg_mod  # noqa: E402
from app import vad_asr  # noqa: E402

OK = True
N = vad_asr.FRAME_SAMPLES
SR = vad_asr.SAMPLE_RATE
RNG = np.random.default_rng(326)


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def noise(frames: int, level: float) -> list:
    """白噪音音框（氣音沒有聲帶振動，聽起來就是有起伏的噪音）；level = 音量（RMS）。"""
    return [(RNG.standard_normal(N) * level).astype(np.float32) for _ in range(frames)]


class DeafVad:
    """Silero 對氣音的反應：幾乎不給分。loud_is_speech=True 時，音量 ≥ 0.2 的音框當成一般講話（給高分）。"""

    def __init__(self, loud_is_speech: bool = False) -> None:
        self.loud = loud_is_speech

    def prob(self, frame):
        if self.loud and float(np.sqrt(np.mean(np.square(frame)))) >= 0.2:
            return 0.9
        return 0.05

    def reset_states(self):
        pass


def segmenter(assist: bool, provider: str = "local_whisper", vad=None):
    cfg = cfg_mod.AppConfig()
    cfg.enable_speaker_diarization = False
    cfg.adaptive_split = False
    cfg.breath_assist = assist
    cfg.asr_provider = provider
    seg = vad_asr.UtteranceSegmenter(cfg, None)
    seg._vad = vad or DeafVad()
    return seg


def run(seg, frames, t0: float = 100.0):
    events, speech = [], []
    for i, f in enumerate(frames):
        events += seg.push_frame(f, ts=t0 + i * N / SR)
        speech.append(seg.last_frame_speech)
    return events, speech


QUIET, WHISPER = 0.003, 0.03  # 底噪約 -50 dBFS、氣音約 -30 dBFS（高過底噪 20 dB）


def section_gate():
    print("A. 氣音補判（BreathGate）")
    check("預設關閉", cfg_mod.AppConfig().breath_assist is False)
    g = vad_asr.BreathGate()
    opened = [g.step(f) for f in noise(120, QUIET) + noise(60, WHISPER) + noise(60, QUIET)]
    check("只有底噪時不開", not any(opened[:120]))
    first = next((i for i, o in enumerate(opened[120:]) if o), -1)
    check(f"音量高過底噪 20 dB：{vad_asr.BREATH_NEED} 個音框（約 0.26 秒）後打開", first == vad_asr.BREATH_NEED - 1, first)
    check("氣音停了之後幾個音框內關上", not any(opened[180 + vad_asr.BREATH_WINDOW:]), sum(opened[180:]))
    g = vad_asr.BreathGate()
    opened = [g.step(f) for f in noise(120, QUIET) + noise(60, QUIET * 2.5)]
    check("只比底噪大 8 dB（翻紙、鍵盤等級）不開", not any(opened))
    g = vad_asr.BreathGate()
    opened = [g.step(f) for f in noise(60, 0.02)]
    check("一開始就有的聲音先當成底噪（不會開頭十幾秒什麼都過）", not any(opened), sum(opened))
    g = vad_asr.BreathGate()
    zeros = [np.zeros(N, np.float32) for _ in range(100)]
    opened = [g.step(f) for f in zeros + noise(60, 0.00002) + noise(60, 0.0005)]
    check("幾乎沒有訊號時（-94 dBFS 的雜訊），極小的聲音（-66 dBFS）不開（底噪估計有下限）", not any(opened), sum(opened))
    g = vad_asr.BreathGate()
    opened = [g.step(f) for f in noise(100, QUIET) + zeros + noise(100, QUIET)]
    check("系統播放中間停了（純 0）再回來：底噪不會被歸零、環境聲不會被當成講話", not any(opened), sum(opened))
    opened = [g.step(f) for f in zeros + noise(60, WHISPER)]
    check("純 0 之後的氣音照樣會開", any(opened))
    g = vad_asr.BreathGate()
    opened = [g.step(f) for f in noise(60, QUIET) + noise(int(40 * SR / N), WHISPER)]
    tail = opened[-int(5 * SR / N):]
    check("持續不停的聲音（風扇、背景音樂）不會一直開著：40 秒後已經關上", not any(tail), sum(tail))
    g = vad_asr.BreathGate()
    [g.step(f) for f in noise(100, WHISPER)]
    g.reset()
    check("reset 後從頭來", not any(g.step(f) for f in noise(5, WHISPER)))


def section_segmenter():
    print("B. 切句（UtteranceSegmenter）")
    stream = noise(100, QUIET) + noise(80, WHISPER) + noise(80, QUIET)
    ev_off, sp_off = run(segmenter(False), stream)
    check("設定關：氣音切不出句子（跟 3.25 一樣）", ev_off == [] and not any(sp_off))
    ev_on, sp_on = run(segmenter(True), stream)
    finals = [e for e in ev_on if e.is_final]
    check("設定開：切出一句", len(finals) == 1, len(finals))
    if finals:
        f = finals[0]
        check("這句記了補判秒數、Silero 自己聽到 0 秒", f.breath_s > 1.5 and f.silero_s == 0.0, (f.breath_s, f.silero_s))
        check("voiced_s 含補判的音框", f.voiced_s >= f.breath_s, (f.voiced_s, f.breath_s))
        check("算是「靠補判切出來的」", vad_asr.breath_rescued(True, f.breath_s, f.silero_s))
        check("句子從氣音開始前就收音（前面留 0.3 秒）", abs(len(f.audio) / SR - (80 + 10 + 5) * N / SR) < 0.5, len(f.audio) / SR)
    interims = [e for e in ev_on if not e.is_final]
    check("邊講邊出的暫時結果也帶補判秒數", bool(interims) and all(e.breath_s > 0 and e.silero_s == 0.0 for e in interims),
          [(e.breath_s, e.silero_s) for e in interims][:3])
    check("雙向對話防回音只看 Silero（補判的音框不算「對方在講話」）", not any(sp_on))
    ev_cloud, _ = run(segmenter(True, provider="openai_compatible_stt"), stream)
    check("雲端辨識不補判（按次計費、拿不到把握度）", ev_cloud == [])
    # 一般講話（Silero 聽得到）：開不開設定，切出來的句子一樣
    speech = noise(100, QUIET) + noise(80, 0.3) + noise(80, QUIET)
    a, _ = run(segmenter(False, vad=DeafVad(True)), speech)
    b, _ = run(segmenter(True, vad=DeafVad(True)), speech)
    fa, fb = [e for e in a if e.is_final], [e for e in b if e.is_final]
    check("一般講話：設定關的事件沒有補判欄位", len(fa) == 1 and fa[0].breath_s == 0.0 and fa[0].silero_s == -1.0)
    check("一般講話：設定開也切成同一句、不算補判", len(fb) == 1 and abs(len(fb[0].audio) - len(fa[0].audio)) <= 3 * N  # v3.27：句尾最多多收 6 個音框（約 0.2 秒）
          and not vad_asr.breath_rescued(True, fb[0].breath_s, fb[0].silero_s), [(len(e.audio), e.breath_s, e.silero_s) for e in fb])
    # 設定中途打開／關掉立刻生效，不用重開
    seg = segmenter(False)
    run(seg, noise(100, QUIET))
    on = cfg_mod.AppConfig()
    on.enable_speaker_diarization, on.adaptive_split, on.breath_assist = False, False, True
    seg.update_config(on)
    ev, _ = run(seg, noise(100, QUIET) + noise(80, WHISPER) + noise(80, QUIET), t0=200.0)
    check("監聽中打開設定就生效", any(e.is_final for e in ev))


class _Seg:
    def __init__(self, text, lp):
        self.text, self.avg_logprob, self.no_speech_prob, self.words = text, lp, 0.0, None


class _Info:
    language = "en"
    all_language_probs = None


class FakeModel:
    def __init__(self, text, lp):
        self.text, self.lp, self.calls = text, lp, 0

    def transcribe(self, audio, **kw):
        self.calls += 1
        return [_Seg(self.text, self.lp)], _Info()


def asr_with(model, glossary=None):
    cfg = cfg_mod.AppConfig()
    cfg.source_language, cfg.asr_provider, cfg.glossary = "en", "local_whisper", dict(glossary or {})
    a = vad_asr.WhisperASR(cfg, lambda *_: None)
    a._ensure_model = lambda: model
    return a


def section_transcribe():
    print("C. 辨識（WhisperASR.transcribe）")
    audio = np.zeros(SR * 3, np.float32)
    R = {"breath_s": 2.4, "silero_s": 0.1}  # 整句幾乎都是補判
    sent = "Could you send me the report before Friday?"
    m = FakeModel(sent, -0.5)
    check("補判的句子、Whisper 有把握 → 顯示", asr_with(m).transcribe(audio, True, voiced_s=2.5, **R)[0] == sent)
    m = FakeModel(sent, -0.9)
    check("補判的句子、Whisper 沒把握 → 不顯示", asr_with(m).transcribe(audio, True, voiced_s=2.5, **R)[0] == "")
    m = FakeModel("Thank you so much, ASAP.", -0.9)
    asr_with(m, {"ASAP": "盡快"}).transcribe(audio, True, voiced_s=2.5, **R)
    check("沒把握的補判句子只聽一次就丟（不為了詞彙表再聽一次，省電）", m.calls == 1, m.calls)
    m = FakeModel(sent, -0.9)
    check("一般句子（沒有補判）把握度 -0.9 照舊顯示", asr_with(m).transcribe(audio, True, voiced_s=2.5)[0] == sent)
    check("補判只佔一小段的句子（Silero 聽到 2 秒）照一般句子處理",
          asr_with(FakeModel(sent, -0.9)).transcribe(audio, True, voiced_s=2.4, breath_s=0.3, silero_s=2.1)[0] == sent)
    m = FakeModel("Thank you.", -0.3)
    check("補判的句子只有一句客套話 → 當成沒人講話（Silero 沒聽到人聲）", asr_with(m).transcribe(audio, True, voiced_s=2.5, **R)[0] == "")
    check("同一句客套話、Silero 聽到 2 秒人聲 → 保留", asr_with(FakeModel("Thank you.", -0.3)).transcribe(audio, True, voiced_s=2.0)[0] == "Thank you.")
    rescued = vad_asr.breath_rescued
    check("暫時結果：補判的音框比 Silero 多才算補判", rescued(False, 1.0, 0.1) and not rescued(False, 0.1, 0.3))
    check("定稿：Silero 聽到不到 0.4 秒就算補判", rescued(True, 0.2, 0.3) and not rescued(True, 2.0, 0.5))
    check("沒有補判的音框永遠不算", not rescued(True, 0.0, -1.0) and not rescued(False, 0.0, 0.0))
    m = FakeModel(sent, -0.9)
    check("暫時結果也擋（不先閃一下再消失）", asr_with(m).transcribe(audio, False, breath_s=1.0, silero_s=0.1)[0] == "")
    sig = inspect.signature(vad_asr.WhisperASR.transcribe).parameters
    check("新參數有預設值（舊的呼叫方式不變）", sig["breath_s"].default == 0.0 and sig["silero_s"].default == -1.0)


def section_wiring():
    print("D. 設定與接線")
    from PySide6.QtWidgets import QApplication

    from app import i18n, pipeline
    from app.ui_overlay import SettingsDialog

    plain = vad_asr.SegmentedEvent(1, np.zeros(N, np.float32), True, 0.0, 1.0, voiced_s=0.8)
    check("沒有補判的句子：呼叫辨識時不多帶參數（假的辨識器、舊介面照樣能用）", pipeline._breath_args(plain) == {})
    br = vad_asr.SegmentedEvent(1, np.zeros(N, np.float32), True, 0.0, 1.0, voiced_s=0.8, breath_s=0.7, silero_s=0.1)
    check("有補判的句子帶 breath_s／silero_s", pipeline._breath_args(br) == {"breath_s": 0.7, "silero_s": 0.1})
    src = inspect.getsource(pipeline)
    check("辨識呼叫點都接了（一般、v3.37 句尾預先辨識、v3.46 影片檔）", src.count("**_breath_args(") == 4, src.count("**_breath_args("))
    app = QApplication.instance() or QApplication(sys.argv)
    sd = SettingsDialog(cfg_mod.AppConfig())
    check("設定視窗有「加強氣音辨識」、預設沒勾", hasattr(sd, "chk_breath_assist") and not sd.chk_breath_assist.isChecked())
    check("沒勾時存出來是關", sd.build_updated_config().breath_assist is False)
    sd.chk_breath_assist.setChecked(True)
    new = sd.build_updated_config()
    check("勾了存出來是開，其他設定不動", new.breath_assist is True and new.phrase_autocorrect is True and new.vad_threshold == 0.45)
    sd.deleteLater()
    on = cfg_mod.AppConfig()
    on.breath_assist = True
    sd2 = SettingsDialog(on)
    check("已開的設定打開視窗時是勾著的", sd2.chk_breath_assist.isChecked())
    tip = sd2.chk_breath_assist.toolTip() or ""
    sd2.deleteLater()
    app.processEvents()
    for s in ("加強氣音辨識：", "有人用氣音（悄悄話）講話時也盡量辨識"):
        en = i18n.t_en(s)
        check(f"英文介面：{s}", en != s and not any("一" <= c <= "鿿" for c in en), en)
    del tip


def section_names():
    print("E. 講者名字不可以是播放器名或片名（#49）")
    import app.uia_speakers as us

    host = us.extract_media_host_from_title
    for title, app_name in (
        ("星際旅程5：失落國度.mkv - PotPlayer", "PotPlayer"),
        ("星際旅程5：失落國度 - PotPlayer", "PotPlayer"),
        ("PotPlayer", "PotPlayer"),
        ("Star.Voyage.Lost.Realm.2015.1080p.BluRay.x264-SPARKS.mkv - VLC media player", "VLC"),
        ("星际巡舰(2012) 2160p DTS.mkv - PotPlayer", "PotPlayer"),
        ("lecture01.mp4 - VLC media player", "VLC"),
        ("我的影片.mp4 - 媒體播放器", "媒體播放器"),
        ("星際旅程5：失落國度 預告 - YouTube - Google Chrome", "YouTube"),
        ("podcast_ep12.mp3 - mpv", "mpv"),
    ):
        got = host(title, app_name)
        check(f"不當講者：{title}", got == "", got)
        snap = us.parse_uia_observations(title, app_name, [], source_kind="media_host")
        check("  視窗快照也沒有講者名", snap.media_host == "", snap.media_host)
    for title, app_name, want in (
        ("【亮哥精選｜郭正亮】@funseeTW @郭正亮頻道 - YouTube - Google Chrome", "YouTube", "郭正亮"),
        ("Tech Deep Dive @LinusTech - YouTube - Google Chrome", "YouTube", "LinusTech"),
        ("新聞直播 - 中天新聞 - YouTube", "YouTube", "中天新聞"),
    ):
        check(f"頻道主／主持人照舊：{want}", host(title, app_name) == want, host(title, app_name))
    bad = us.is_player_or_title
    check("播放器名（大小寫、空白不同也算）", bad("potplayer") and bad("VLC media player") and bad("Media Player") and bad("媒體播放器"))
    check("跟程式名一樣", bad("SomePlayer", "x - SomePlayer", "SomePlayer"))
    check("整個標題／標題第一段／檔名（含清掉發行標籤後）都是片名",
          bad("星際旅程5：失落國度", "星際旅程5：失落國度 - PotPlayer", "PotPlayer")
          and bad("Battleship", "Battleship.2012.2160p.UHD.BluRay.x265-RARBG.mkv - VLC", "VLC")
          and bad("新聞直播", "新聞直播 - 中天新聞 - YouTube", "YouTube"))
    check("標題裡的人名不是片名", not bad("郭正亮", "【亮哥精選｜郭正亮】 - YouTube", "YouTube") and not bad("中天新聞", "新聞直播 - 中天新聞 - YouTube", "YouTube"))
    check("空的名字不能用", bad("") and bad("  "))
    # 不管哪條路認出來的（畫面文字、舊快照），交給字幕前都再擋一次
    mon = us.ChatAppSpeakerMonitor(enabled=True)
    for name, title in (("PotPlayer", "星際旅程5：失落國度 - PotPlayer"), ("星際旅程5：失落國度", "星際旅程5：失落國度.mkv - PotPlayer")):
        mon._history.clear()
        mon._record_snapshot(us.UiaSpeakerSnapshot(timestamp=10.0, app_name="PotPlayer", window_title=title, source_kind="media_host",
                                                   hwnd=1, process_name="potplayermini64.exe", media_host=name))
        got = mon.match_speaker_for_window(9.5, 10.5)
        check(f"快照裡的「{name}」不會變成講者名", got[0] == "" and got[2] == "media_host", got[:3])
    mon._history.clear()
    mon._record_snapshot(us.UiaSpeakerSnapshot(timestamp=10.0, app_name="YouTube", window_title="新聞直播 - YouTube", source_kind="media_host",
                                               hwnd=1, process_name="chrome.exe", media_host="中天新聞"))
    check("頻道名照舊交給字幕", mon.match_speaker_for_window(9.5, 10.5)[:2] == ("中天新聞", "media_host"))
    ocr = us._clean_ocr_host_candidates
    check("畫面上出現片名（也在視窗標題裡）不當講者", ocr(["星際旅程5", "00:12:31", "字幕"], "星際旅程5：失落國度 - PotPlayer") == "")
    check("畫面上的「主講人：」照舊", ocr(["主講人：王小明"], "演講 - YouTube") == "王小明")
    check("畫面上的「XX頻道」照舊", ocr(["訂閱", "郭正亮頻道"], "新聞分析 - YouTube") == "郭正亮")


class _SlowLLM:
    """假的 LM Studio：列得出模型，但翻譯請求一直不回（比逾時久）。"""

    def __init__(self, hold_s: float = 6.0):
        import json
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        outer = self
        self.posts = 0

        class H(BaseHTTPRequestHandler):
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
                self._json({"data": [{"id": "auto-model", "state": "loaded"}]})

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.posts += 1
                time.sleep(hold_s)
                try:
                    self._json({"choices": [{"message": {"content": "太慢了"}}]})
                except OSError:
                    pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


class _FakeOffline:
    class _NoHymt:
        @staticmethod
        def ready():
            return False

    hymt = _NoHymt()

    def can_translate(self, *a, **k):
        return True

    def hymt_usable(self, *a, **k):
        return False

    def translate(self, text, src, dst, **_kw):
        return f"OFFLINE:{text}", "離線 NMT (test)"

    def describe_route(self, *a, **k):
        return "離線 NMT (test)"


def section_llm():
    print("F. 智慧自動：本機 LLM 逾時一次，這一場不再用（使用者自選的模型不排除）")
    import app.translator as tm
    from app import i18n, pipeline

    fake = _SlowLLM()
    saved = (tm.LMSTUDIO_AUTO_URL, tm.OLLAMA_AUTO_URL, tm.LLM_INTERIM_TIMEOUT_S)
    tm.LMSTUDIO_AUTO_URL = f"http://127.0.0.1:{fake.port}/v1"
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        closed = sk.getsockname()[1]
    tm.OLLAMA_AUTO_URL = f"http://127.0.0.1:{closed}/v1"
    tm.LLM_INTERIM_TIMEOUT_S = 1.0
    try:
        def make(model=""):
            cfg = cfg_mod.AppConfig()
            cfg.translator_provider, cfg.translator_model, cfg.llm_timeout_s = "auto_best", model, 3.0
            cfg.source_language, cfg.target_language, cfg.glossary = "en", "zh-TW", {}
            t = tm.LiveTranslator(cfg, offline_mgr=_FakeOffline())
            t._translate_online = lambda text, *a, **k: f"ONLINE:{text}"
            return t, cfg

        def later(t):  # 假裝過了 60 秒以上（舊的暫時略過到期、模型清單重新查）
            t._llm_skip_until = 0.0
            t._last_probe_ts = 0.0
            t._resolved_endpoint = None

        def timed(t, text, **kw):
            t0 = time.monotonic()
            out = t.translate(text, detected_lang="en", **kw)
            return out, time.monotonic() - t0

        t, cfg = make()
        check("一開始用本機 LLM", t.current_backend_label() == "auto-model" or "auto-model" in t.current_backend_label(), t.current_backend_label())
        out, dt = timed(t, "first sentence")
        check(f"第一句：等到逾時（{dt:.1f} 秒）後改用其他引擎，句子照樣有翻譯", out == "ONLINE:first sentence" and 2.5 < dt < 5.5, (out, dt))
        check("記下這一場停用的模型", t.llm_off_model == "auto-model", t.llm_off_model)
        notes = t.take_notices()
        check("狀態列說明：講出模型、幾秒、這一場不再等、什麼時候會再試",
              len(notes) == 1 and all(w in notes[0] for w in ("auto-model", "3 秒", "這一場", "重新開始監聽")), notes)
        check("說明只給一次", t.take_notices() == [])
        label = t.current_backend_label()
        check("翻譯引擎那一行也寫明本機 LLM 這場先不用", "本機 LLM 太慢，這場先不用" in label and "auto-model" not in label, label)
        later(t)
        posts = fake.posts
        out, dt = timed(t, "one minute later")
        check(f"過了 60 秒也不再去等它（{dt:.2f} 秒；3.25 會再等一次逾時）", out == "ONLINE:one minute later" and dt < 1.5 and fake.posts == posts,
              (out, dt, fake.posts - posts))
        check("沒有再跳一次說明", t.take_notices() == [])
        other = cfg_mod.AppConfig()
        for k, v in vars(cfg).items():
            setattr(other, k, v)
        other.font_size = getattr(other, "font_size", 20) + 1
        t.update_config(other)
        check("改跟翻譯無關的設定：維持停用", t.llm_off_model == "auto-model")
        t.new_session()
        check("重新開始監聽：再給它一次機會", t.llm_off_model == "" and "這場先不用" not in t.current_backend_label())
        t._llm_off_model = "auto-model"
        changed = cfg_mod.AppConfig()
        for k, v in vars(other).items():
            setattr(changed, k, v)
        changed.llm_timeout_s = 20.0
        t.update_config(changed)
        check("使用者改了翻譯設定（逾時秒數）：照新的設定再試", t.llm_off_model == "")

        # 即時預覽的短逾時不算（只有定稿等到逾時才停用整場）
        t, _ = make()
        try:
            t.translate("preview text", detected_lang="en", is_interim=True)
        except Exception:  # noqa: BLE001 — 預覽逾時不備援，往外丟是原本的行為
            pass
        check("即時預覽逾時：不停用整場（照舊暫時略過）", t.llm_off_model == "" and t._llm_skip_until > time.monotonic(), (t.llm_off_model, t._llm_skip_until))

        # 使用者在智慧自動裡指定了模型：不排除，60 秒後照樣再用
        t, _ = make("auto-model")
        out, dt = timed(t, "picked model sentence")
        check("自選模型逾時：這句改用其他引擎", out == "ONLINE:picked model sentence", (out, dt))
        check("自選模型不會被整場停用", t.llm_off_model == "" and "這場先不用" not in t.current_backend_label(), t.llm_off_model)
        notes = t.take_notices()
        check("狀態列說明：這是你指定的模型、幾秒後會再用", len(notes) == 1 and "你指定的模型" in notes[0] and "60 秒後" in notes[0], notes)
        later(t)
        posts = fake.posts
        timed(t, "after the pause")
        check("暫停時間到了就再用自選模型（有再送請求）", fake.posts == posts + 1, fake.posts - posts)

        # pipeline：翻完一句後把說明送到狀態列、更新引擎那一行
        shown, refreshed = [], []

        class P:
            class status_changed:  # noqa: N801
                emit = staticmethod(shown.append)

            def _emit_backend_info(self):
                refreshed.append(1)

        class T:
            llm_off_model = "auto-model"

            def take_notices(self):
                return ["⚠ 說明"]

        pipeline.TranslationPipeline._show_translator_notices(P(), T())
        check("pipeline 把說明送到狀態列並更新引擎那一行", shown == ["⚠ 說明"] and refreshed == [1], (shown, refreshed))
        pipeline.TranslationPipeline._show_translator_notices(P(), object())
        check("沒有 take_notices 的翻譯器（測試用假的）不出錯", len(shown) == 1)
        src = inspect.getsource(pipeline.TranslationPipeline)
        check("定稿翻譯之後、開始監聽時都接了", "self._show_translator_notices(translator)" in src and "self._translator.new_session()" in src)
        for text in (
            "⚠ 本機 LLM（qwen3.6）超過 12 秒沒回應，這一場改用其他翻譯引擎，不再等它；重新開始監聽或改翻譯設定時會再試",
            "⚠ 本機 LLM（qwen3.6）超過 12 秒沒回應，這句改用其他翻譯引擎；這是你指定的模型，60 秒後會再用它",
            "UI: D3D11 GPU | ASR: CUDA float16 (GPU) | 譯: 線上自動(Google 翻譯 (GTX))（本機 LLM 太慢，這場先不用） | 聲紋: CAM++ ONNX",
        ):
            en = i18n.t_en(text)
            check(f"英文介面：{text[:26]}…", not any("一" <= c <= "鿿" for c in en) and ("qwen3.6" in en or "not used this session" in en), en)
    finally:
        tm.LMSTUDIO_AUTO_URL, tm.OLLAMA_AUTO_URL, tm.LLM_INTERIM_TIMEOUT_S = saved
        fake.srv.shutdown()


def section_timing():
    print("G. 啟動各階段計時")
    import logging

    import faster_whisper

    from app import pipeline

    class FakeWhisper:
        def __init__(self, *a, **k):
            time.sleep(0.20)

        def transcribe(self, audio, **kw):
            time.sleep(0.05)
            return [], _Info()

    def fake_probe(*a, **k):
        time.sleep(0.10)
        return True, "CUDA OK"

    lines = []

    class Grab(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    saved = (faster_whisper.WhisperModel, vad_asr.probe_cuda_whisper_safe, vad_asr.whisper_model_on_disk)
    faster_whisper.WhisperModel, vad_asr.probe_cuda_whisper_safe = FakeWhisper, fake_probe
    vad_asr.whisper_model_on_disk = lambda name: True  # v3.67：真的去查快取會把 huggingface_hub 的 import 算進「讀模型」
    grab = Grab()
    vad_asr._log.addHandler(grab)
    old_level = vad_asr._log.level
    vad_asr._log.setLevel(logging.INFO)
    try:
        cfg = cfg_mod.AppConfig()
        cfg.asr_provider, cfg.whisper_model, cfg.whisper_device, cfg.whisper_compute_type = "local_whisper", "tiny", "auto", "float16"
        asr = vad_asr.WhisperASR(cfg, lambda *_: None)
        asr.warmup()
        tm = dict(asr.load_timing)
        check("記了四段：import／顯示卡檢查／讀模型／第一次辨識", list(tm) == ["import", "cuda_probe", "model", "first_run"], tm)
        check("各段秒數對得上（檢查 0.1、讀模型 0.2、第一次辨識 0.05）",
              0.08 <= tm.get("cuda_probe", 0) < 0.19 and 0.18 <= tm.get("model", 0) < 0.35 and 0.04 <= tm.get("first_run", 0) < 0.15, tm)
        timing_lines = [x for x in lines if x.startswith("ASR load timing")]
        check("寫進 log 一行（不含任何會議內容）", len(timing_lines) == 1 and "cuda_probe" in timing_lines[0] and "model" in timing_lines[0], timing_lines)
        asr.warmup()
        check("模型已經載好再暖機：不重複記", asr.load_timing == {} and len([x for x in lines if x.startswith("ASR load timing")]) == 1, asr.load_timing)
        cfg2 = cfg_mod.AppConfig()
        cfg2.asr_provider, cfg2.whisper_model, cfg2.whisper_device, cfg2.whisper_compute_type = "local_whisper", "tiny", "cpu", "int8"
        asr2 = vad_asr.WhisperASR(cfg2, lambda *_: None)
        asr2.warmup()
        check("只用 CPU 時沒有顯示卡檢查那段", list(asr2.load_timing) == ["import", "model", "first_run"], asr2.load_timing)
    finally:
        faster_whisper.WhisperModel, vad_asr.probe_cuda_whisper_safe, vad_asr.whisper_model_on_disk = saved
        vad_asr._log.removeHandler(grab)
        vad_asr._log.setLevel(old_level)
    src = inspect.getsource(pipeline.TranslationPipeline._do_prepare)
    # v3.67：vad／speaker／uia 跟辨識模型同時載，在旁邊的執行緒各自計時（side_laps），紀錄標 ∥
    check("準備階段每一步都計時並寫一行 Prepare timing",
          all(f'lap("{k}")' in src for k in ("audio", "asr", "translator"))
          and all(f'side_laps["{k}"]' in src for k in ("vad", "speaker", "uia")) and "Prepare timing: %s | total %.1fs" in src)


def section_credit_lines():
    print("H. 中文片尾字幕句是幻覺（#51：中文來源放鈴聲音樂冒出「字幕志愿者 李宗盛」）")
    halluc = vad_asr._is_hallucination
    for text in ("字幕志愿者 李宗盛", "字幕志願者 李宗盛", "字幕由Amara.org社区提供", "字幕由 Amara.org 社群提供", "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目",
                 "請不吝點贊訂閱轉發打賞支持明鏡與點點欄目", "字幕by索兰娅", "中文字幕志愿者 杨茜茜",
                 "詞曲 李宗盛", "词曲 李宗盛", "作詞：林夕", "編曲 陳志遠。", "演唱 張學友", "詞・作曲 李宗盛", "作詞、作曲 李宗盛", "词/曲 李宗盛"):  # 加強氣音辨識開著、沒人講話 4 分鐘冒出 5 句「詞曲 李宗盛」
        for dur, lp, voiced in ((1.5, -0.3, 0.0), (6.0, -0.2, 4.0)):  # 短的、長的（把握度高、偵測到很多人聲）都要擋
            check(f"中文片尾字幕句是幻覺：{text[:14]}（{dur:g} 秒）", halluc(text, dur, lp, voiced), text)
    for text in ("這部影片的字幕是志願者做的嗎", "請幫我把字幕打開", "字幕組今天提供了新的翻譯", "他們請志願者幫忙做字幕", "我們的字幕由三個人負責校對",
                 "會議記錄由助理提供", "请大家点赞这个提案", "這份文件由李宗盛提供", "作曲很難", "這首歌的詞曲都是李宗盛寫的", "演唱會門票賣完了",
                 "翻譯 這個功能要改", "字幕太小了看不到", "字幕 太小了", "翻譯 這個要改", "演唱 很好聽", "作曲 不容易", "校對 還沒做"):
        check(f"真的在講字幕／志願者的句子要留著：{text[:14]}", not halluc(text, 3.0, -0.3, 2.5), text)


def section_normal_toolbar():
    print("I. 一般模式工具列也能加：句數、原文、字級、字型、停頓、原文週期（需求；真的視窗）")
    import copy
    import gc
    import tempfile
    from dataclasses import asdict

    from PySide6.QtCore import Q_ARG, QMetaObject, QPointF
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtWidgets import QApplication

    from app import hotkeys as hk
    from app import i18n
    from app import toolbar_presets as tp
    from app.ui_overlay import SettingsDialog, create_overlay_engine

    keys = ("lines", "original", "font_size", "font_family", "pause", "interim")
    names = {"lines": "normalTbLines", "original": "normalTbOriginal", "font_size": "normalTbFontSize",
             "font_family": "normalTbFontCombo", "pause": "normalTbPause", "interim": "normalTbInterim"}
    base = cfg_mod.AppConfig()
    if not all(hasattr(base, f"tb_show_{k}") for k in keys):
        check("一般模式工具列有這六個可以勾的項目", False, [k for k in keys if not hasattr(base, f"tb_show_{k}")])
        return
    check("六個新項目預設都不顯示（沒動過的人工具列跟以前一樣）", not any(getattr(base, f"tb_show_{k}") for k in keys))
    check("沒動過的設定仍是「出廠預設」那一組", tp.match_preset(tp.config_values(base)) == tp.FACTORY)
    check("「完整」會打開這六個；「精簡」「會議」不會",
          all(tp.preset_values(tp.FULL)[f"tb_show_{k}"] for k in keys)
          and not any(tp.preset_values(n)[f"tb_show_{k}"] for n in (tp.MINIMAL, tp.MEETING) for k in keys))
    check("透視調整條一般模式原本就有（tb_show_opacity，預設顯示）", base.tb_show_opacity is True)

    app = QApplication.instance() or QApplication([])
    tmp = tempfile.TemporaryDirectory()
    saved_paths = (cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH)
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp.name), Path(tmp.name) / "config.json"

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    engine = bridge = win = None
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.subtitle_mode = False
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}  # 測試不註冊全域快捷鍵（不跟正在跑的正式版搶）
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        win.show()
        pump(0.6)
        items = {k: win.findChild(QQuickItem, names[k]) for k in keys}
        cluster = win.findChild(QQuickItem, "controlDeck")  # v3.39：分組框拿掉，全部是一排會換行的框框
        check("工具列裡有這六個控制項", all(v is not None for v in items.values()) and cluster is not None,
              [k for k, v in items.items() if v is None])
        if not all(v is not None for v in items.values()) or cluster is None:
            return

        def shown():
            return {k for k in keys if items[k].property("visible")}

        def apply(**changes):
            new = copy.deepcopy(bridge._cfg)
            for k, v in changes.items():
                setattr(new, k, v)
            bridge._apply_new_config(new)  # 設定視窗按確定走的同一條路
            pump(0.25)

        check("預設：六個都不在工具列上", shown() == set(), shown())
        for k in keys:  # 一次只勾一個（設定組合）
            apply(**{f"tb_show_{x}": x == k for x in keys})
            check(f"只勾「{k}」→ 工具列上只多這一個", shown() == {k}, shown())
        apply(**{f"tb_show_{k}": True for k in keys})
        check("六個全勾 → 六個都出現", shown() == set(keys), shown())
        for width in (win.width(), win.minimumWidth()):
            win.setWidth(width)
            pump(0.4)
            outside = []
            for k in keys:
                it = items[k]
                x = it.mapToScene(QPointF(0, 0)).x()
                if x < -0.5 or x + it.width() > win.width() + 0.5 or it.width() <= 0 or it.height() <= 0:
                    outside.append((k, round(x), round(it.width())))
            check(f"六個全勾、視窗寬 {width}px：每一個都完整在視窗裡（放不下就換行）", not outside, outside)

        def others(c):
            d = asdict(c)
            return {k: v for k, v in d.items() if k not in touched}

        # --- 句數：一般模式 1～8，跟設定的「顯示句數」同一個欄位；不動電影模式的句數
        touched = {"max_visible_lines"}
        before = others(bridge._cfg)
        start = int(bridge._cfg.max_visible_lines)
        QMetaObject.invokeMethod(items["lines"], "valueEntered", Q_ARG(int, 3))
        check("句數：輸入 3 → 一般模式顯示 3 句", bridge._cfg.max_visible_lines == 3 and bridge.maxVisibleLines == 3, bridge._cfg.max_visible_lines)
        QMetaObject.invokeMethod(items["lines"], "stepUp")
        check("句數：按 + → 4 句", bridge._cfg.max_visible_lines == 4)
        QMetaObject.invokeMethod(items["lines"], "valueEntered", Q_ARG(int, 99))
        check("句數：最多 8 句", bridge._cfg.max_visible_lines == 8)
        QMetaObject.invokeMethod(items["lines"], "stepUp")
        check("句數：8 句再按 + 不變", bridge._cfg.max_visible_lines == 8)
        check("句數：其他設定（含電影模式的句數）完全沒動", others(bridge._cfg) == before,
              [k for k in before if others(bridge._cfg)[k] != before[k]])
        QMetaObject.invokeMethod(items["lines"], "valueEntered", Q_ARG(int, start))

        # --- 原文開關：按兩次回到原狀，其他設定不變
        touched = {"show_original"}
        before, was = others(bridge._cfg), bool(bridge._cfg.show_original)
        QMetaObject.invokeMethod(items["original"], "clicked")
        check("原文：按一下 → 切換「同時顯示原文與譯文對照」", bridge._cfg.show_original is (not was))
        QMetaObject.invokeMethod(items["original"], "clicked")
        check("原文：再按一下 → 回到原本，其他設定沒動", bridge._cfg.show_original is was and others(bridge._cfg) == before)

        # --- 字級：手動指定 → 關掉一般模式的自適應；電影模式的字級與自適應不動
        # 視窗高度可能跟著變（字變大，視窗至少要放得下一句：跟在設定頁改字體大小一樣），所以視窗位置大小不算在內
        touched = {"normal_font_px", "font_auto_fit", "window_x", "window_y", "window_w", "window_h"}
        before = others(bridge._cfg)
        check("字級前提：一般模式自適應是開的", bridge._cfg.font_auto_fit is True)
        QMetaObject.invokeMethod(items["font_size"], "valueEntered", Q_ARG(int, 30))
        pump(0.3)
        check("字級：輸入 30 → 一般模式字幕 30 px、自適應關閉",
              bridge._cfg.normal_font_px == 30 and bridge._cfg.font_auto_fit is False and bridge.effFontZh == 30 and win.property("activeFontZh") == 30,
              (bridge._cfg.normal_font_px, bridge._cfg.font_auto_fit, bridge.effFontZh, win.property("activeFontZh")))
        check("字級：原文字級跟著比例縮放", bridge.effFontOrig == round(30 * 0.62) and win.property("activeFontOrig") == round(30 * 0.62), bridge.effFontOrig)
        QMetaObject.invokeMethod(items["font_size"], "stepUp")
        check("字級：按 + → 31 px", bridge._cfg.normal_font_px == 31)
        QMetaObject.invokeMethod(items["font_size"], "valueEntered", Q_ARG(int, 500))
        check("字級：最大 64 px", bridge._cfg.normal_font_px == 64)
        check("字級：其他設定（電影模式字級、電影模式自適應、設定頁的字體大小）完全沒動", others(bridge._cfg) == before,
              [k for k in before if others(bridge._cfg)[k] != before[k]])
        bridge._cfg.subtitle_mode = True
        check("字級：電影模式的字不受一般模式手動字級影響", bridge.effFontZh != 64, bridge.effFontZh)
        bridge._cfg.subtitle_mode = False
        apply(tb_show_level=not bridge._cfg.tb_show_level)
        check("改跟字體無關的設定：手動字級留著", bridge._cfg.normal_font_px == 64)
        apply(font_mode="custom" if bridge._cfg.font_mode == "global" else bridge._cfg.font_mode, font_size_zh=26)
        check("在設定頁改了字體大小 → 照設定的（工具列手動字級不再蓋過它，U1）",
              bridge._cfg.normal_font_px == 0 and bridge.effFontZh == bridge._cfg.effective_fonts()[2], (bridge._cfg.normal_font_px, bridge.effFontZh))

        # --- 停頓、原文週期、字型
        touched = {"vad_silence_ms"}
        before, v0 = others(bridge._cfg), int(bridge._cfg.vad_silence_ms)
        QMetaObject.invokeMethod(items["pause"], "stepUp")
        check("停頓：按 + → 多 0.05 秒，其他設定沒動", bridge._cfg.vad_silence_ms == v0 + 50 and others(bridge._cfg) == before, bridge._cfg.vad_silence_ms)
        QMetaObject.invokeMethod(items["pause"], "stepDown")
        check("停頓：按 − → 回到原本", bridge._cfg.vad_silence_ms == v0)
        touched = {"interim_interval_s"}
        before, i0 = others(bridge._cfg), float(bridge._cfg.interim_interval_s)
        QMetaObject.invokeMethod(items["interim"], "stepUp")
        check("原文週期：按 + → 多 0.15 秒，其他設定沒動",
              abs(bridge._cfg.interim_interval_s - (i0 + 0.15)) < 1e-6 and others(bridge._cfg) == before, bridge._cfg.interim_interval_s)
        QMetaObject.invokeMethod(items["interim"], "stepDown")
        check("原文週期：按 − → 回到原本", abs(bridge._cfg.interim_interval_s - i0) < 1e-6)
        touched = {"subtitle_font_family"}
        before = others(bridge._cfg)
        fams = [d["value"] for d in bridge.fontFamilyItems]
        pick = next((f for f in fams if f != bridge.subtitleFontFamily), "")
        QMetaObject.invokeMethod(items["font_family"], "valueChosen", Q_ARG(str, pick))
        check("字型：選了就換（一般與電影模式共用），其他設定沒動", bool(pick) and bridge.subtitleFontFamily == pick and others(bridge._cfg) == before, pick)

        # --- 電影模式：一般模式這一組不出現在電影工具列
        bridge.toggleSubtitleMode()
        pump(0.6)
        check("切到電影模式：一般模式這一組不顯示（電影模式用它自己的勾選）", not cluster.property("visible") or cluster.mapToScene(QPointF(0, 0)).y() < -1 or cluster.height() <= 0
              or not cluster.parentItem().property("visible") or not _really_visible(cluster))
        bridge.toggleSubtitleMode()
        pump(0.5)

        # --- 設定頁：六個勾選存到同一批欄位
        sd = SettingsDialog(bridge._cfg)
        check("設定頁「主視窗工具列顯示項目」有這六個勾選", all(f"tb_show_{k}" in sd._tb_checks for k in keys))
        sd._tb_checks["tb_show_pause"].setChecked(False)
        out = sd.build_updated_config()
        check("設定頁取消勾選 → 存起來是關的，其他五個照舊", out.tb_show_pause is False and all(getattr(out, f"tb_show_{k}") for k in keys if k != "pause"))
        for chk in (sd._tb_checks[f"tb_show_{k}"] for k in keys):
            for text in (chk.text(), chk.toolTip()):
                en = i18n.t_en(text)
                check(f"英文介面：{text[:16]}…", not any("一" <= c <= "鿿" for c in en), en)
        # --- 工具列上的所有選項都要有圖示（設定裡兩個模式的工具列項目清單）
        def icon_of(label):
            head = label.split(" ", 1)[0]
            ok = (" " in label and 1 <= len(head) <= 3
                  and all(ord(c) >= 0x2190 and not ("一" <= c <= "鿿") and not ("　" <= c <= "ヿ") and not ("＀" <= c <= "￯") for c in head))
            return head if ok else ""

        specs = {"一般": sd._toolbar_specs, "電影": sd._cinema_toolbar_specs}
        for mode, rows in specs.items():
            missing = [label for _a, label, _t in rows if not icon_of(label)]
            check(f"{mode}模式工具列項目清單：{len(rows)} 項每一項都有圖示", not missing, missing)
            check(f"{mode}模式：勾選框上顯示的就是有圖示的名稱",
                  all((sd._tb_checks if mode == "一般" else sd._sub_tb_checks)[a].text() == label for a, label, _t in rows))
            en_bad = [label for _a, label, _t in rows if not i18n.t_en(label).startswith(icon_of(label) + " ")
                      or any("一" <= c <= "鿿" for c in i18n.t_en(label))]
            check(f"{mode}模式：英文介面的名稱也帶同一個圖示、沒有中文", not en_bad, en_bad)
        main_icons = {a[len("tb_show_"):]: icon_of(label) for a, label, _t in sd._toolbar_specs}
        cin_icons = {a[len("sub_tb_show_"):]: icon_of(label) for a, label, _t in sd._cinema_toolbar_specs}
        differ = {k: (main_icons[k], cin_icons[k]) for k in main_icons if k in cin_icons and main_icons[k] != cin_icons[k]}
        check("同一個功能在兩個清單用同一個圖示", not differ, differ)
        for mode, icons in (("一般", main_icons), ("電影", cin_icons)):
            dup = {i for i in icons.values() if list(icons.values()).count(i) > 1}
            check(f"{mode}模式：每一項的圖示都不一樣（看圖示就分得出來）", not dup, dup)
        sd.deleteLater()
        for text in ("一般模式同時顯示幾句字幕（1～8 句，可直接輸入；將自動記憶）",
                     "一般模式字幕中文字級（12～64 px，可直接輸入）。\n手動指定後會自動關閉「🔠 自適」；原文字級自動依比例縮放。"):
            en = i18n.t_en(text)
            check(f"英文介面：{text[:16]}…", not any("一" <= c <= "鿿" for c in en), en)
    finally:
        if bridge is not None:
            bridge.cleanup()
        if win is not None:
            win.hide()
        items = cluster = win = None
        pump(0.2)
        engine = None
        if bridge is not None:
            bridge.deleteLater()
            app.processEvents()
        bridge = None
        gc.collect()
        cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = saved_paths
        tmp.cleanup()


def section_guide_button():
    print("J. 兩種模式（一般、電影）的工具列都可以加「導讀」按鈕（需求；真的視窗）")
    import copy
    import gc
    import tempfile
    from dataclasses import asdict

    from PySide6.QtCore import QMetaObject, QPointF
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtWidgets import QApplication

    from app import hotkeys as hk
    from app import i18n
    from app import toolbar_presets as tp
    from app.pipeline import SubtitleItem
    from app.ui_overlay import SettingsDialog, create_overlay_engine

    base = cfg_mod.AppConfig()
    if not (hasattr(base, "tb_show_guide") and hasattr(base, "sub_tb_show_guide")):
        check("兩種模式的工具列都有「導讀」這個可以勾的項目", False, [k for k in ("tb_show_guide", "sub_tb_show_guide") if not hasattr(base, k)])
        return
    check("兩個「導讀」項目預設都不顯示（沒動過的人工具列跟以前一樣）", base.tb_show_guide is False and base.sub_tb_show_guide is False)
    check("導讀本身預設照舊是關的", base.source_reading_guide is False)
    check("沒動過的設定仍是「出廠預設」那一組", tp.match_preset(tp.config_values(base)) == tp.FACTORY)
    check("「完整」兩邊都打開；「精簡」「會議」不會",
          tp.preset_values(tp.FULL)["tb_show_guide"] and tp.preset_values(tp.FULL)["sub_tb_show_guide"]
          and not any(tp.preset_values(n)[k] for n in (tp.MINIMAL, tp.MEETING) for k in ("tb_show_guide", "sub_tb_show_guide")))

    app = QApplication.instance() or QApplication([])
    tmp = tempfile.TemporaryDirectory()
    saved_paths = (cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH)
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp.name), Path(tmp.name) / "config.json"

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    engine = bridge = win = None
    pushed = []
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.subtitle_mode = False
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}  # 測試不註冊全域快捷鍵
        engine, bridge = create_overlay_engine(app, cfg)
        bridge.config_updated.connect(lambda c: pushed.append(bool(c.source_reading_guide)))  # 背景管線收到的設定
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        win.show()
        pump(0.6)
        nbtn = win.findChild(QQuickItem, "normalTbGuide")
        cbtn = win.findChild(QQuickItem, "cinemaTbGuide")
        check("兩個工具列各有一個「導讀」按鈕", nbtn is not None and cbtn is not None, (nbtn, cbtn))
        if nbtn is None or cbtn is None:
            return

        def apply(**changes):
            new = copy.deepcopy(bridge._cfg)
            for k, v in changes.items():
                setattr(new, k, v)
            bridge._apply_new_config(new)  # 設定視窗按確定走的同一條路
            pump(0.25)

        def others():
            return {k: v for k, v in asdict(bridge._cfg).items() if k != "source_reading_guide"}

        def press(btn):
            n = len(pushed)
            QMetaObject.invokeMethod(btn, "clicked")
            pump(0.6)  # 推送設定有去抖動（單次計時器）
            return pushed[n:]

        check("預設：兩個按鈕都不在工具列上", not nbtn.property("visible") and not cbtn.property("visible"))
        apply(tb_show_guide=True)
        check("只勾一般模式 → 一般模式工具列出現「導讀」，電影模式的不出現（各勾各的）",
              nbtn.property("visible") and _really_visible(nbtn) and not cbtn.property("visible"))
        for width in (win.width(), win.minimumWidth()):
            win.setWidth(width)
            pump(0.4)
            x = nbtn.mapToScene(QPointF(0, 0)).x()
            check(f"一般模式、視窗寬 {width}px：按鈕完整在視窗裡", x >= -0.5 and x + nbtn.width() <= win.width() + 0.5 and nbtn.width() > 0 and nbtn.height() > 0,
                  (round(x), round(nbtn.width())))
        check("按鈕上寫「導讀：關」、沒有亮起", "導讀" in str(nbtn.property("labelText")) and "關" in str(nbtn.property("labelText")) and not nbtn.property("activeState"),
              nbtn.property("labelText"))

        # --- 一般模式：按一下開、再按一下關；只動「原文顏色導讀」這一個設定
        before = others()
        got = press(nbtn)
        check("一般模式按一下 → 導讀打開（跟設定的「原文顏色導讀」同一個設定）", bridge._cfg.source_reading_guide is True and bridge.sourceReadingGuide is True)
        check("按鈕變成「導讀：開」並亮起", "開" in str(nbtn.property("labelText")) and bool(nbtn.property("activeState")), nbtn.property("labelText"))
        check("背景管線收到打開的設定（開著才向 Whisper 要詞時間，U19）", got == [True], got)
        check("其他設定完全沒動", others() == before, [k for k in before if others()[k] != before[k]])
        check("有存檔（重開還在）", cfg_mod.AppConfig.load().source_reading_guide is True)
        sd = SettingsDialog(bridge._cfg)
        check("設定視窗的「原文顏色導讀」跟著是勾的", sd.chk_reading_guide.isChecked())
        check("設定視窗兩個清單都有「導讀」勾選", "tb_show_guide" in sd._tb_checks and "sub_tb_show_guide" in sd._sub_tb_checks)
        for chk in (sd._tb_checks["tb_show_guide"], sd._sub_tb_checks["sub_tb_show_guide"]):
            for text in (chk.text(), chk.toolTip()):
                en = i18n.t_en(text)
                check(f"英文介面：{text[:16]}…", not any("一" <= c <= "鿿" for c in en), en)
        sd.deleteLater()

        # --- 用按鈕打開的導讀，真的在跑（U19／U23：照詞時間走、走到句尾）
        def card_original(prefix):
            lv = None
            stack = [win.contentItem()]
            while stack:
                node = stack.pop()
                if lv is None and "ListView" in node.metaObject().className():
                    lv = node
                stack.extend(node.childItems())
            if lv is not None:
                QMetaObject.invokeMethod(lv, "forceLayout")  # 螢幕鎖定時也排版
                app.processEvents()
            stack = [win.contentItem()]
            while stack:
                node = stack.pop()
                if node.objectName() == "cardOriginal" and str(node.property("original") or node.property("text") or "").find(prefix) >= 0:
                    return node
                stack.extend(node.childItems())
            return None

        def run_guide(utt, sentence):
            ends = [2, 4, 6, 8, len(sentence)]
            t0 = time.time() + 0.3
            dues = [t0 + 0.25 * (k + 1) for k in range(len(ends))]
            bridge.subtitle_model.upsert(SubtitleItem(utt, "", "zh", sentence, "", False, speaker_id="spk_1", speaker_name="語者 1", speaker_color="#fff",
                                                      word_marks=tuple(zip(ends, dues))))
            seen, on = [], []
            end = dues[-1] + 0.6
            while time.time() < end:
                node = card_original(sentence[:4])
                if node is not None and node.property("guideShown") is not None:
                    seen.append(float(node.property("guideShown")))
                    on.append(bool(node.property("guide")))
                app.processEvents()
                time.sleep(0.01)
            return seen, on

        seen, on = run_guide(71, "大家早安今天測試新版本")
        check("按鈕打開後：這一句的導讀有在跑（分界一路往前）", len(set(seen)) >= 4 and all(b >= a - 1e-6 for a, b in zip(seen, seen[1:])) and any(on),
              (sorted(set(round(x, 1) for x in seen))[:8], any(on)))
        check("走到句尾", bool(seen) and seen[-1] >= len("大家早安今天測試新版本") - 0.01, seen[-3:])

        got = press(nbtn)
        check("再按一下 → 導讀關閉，管線也收到", bridge._cfg.source_reading_guide is False and got == [False], got)
        check("按兩次之後其他設定還是沒動", others() == before, [k for k in before if others()[k] != before[k]])
        seen, on = run_guide(72, "下一句話不應該再有導讀了")
        check("按鈕關掉後：下一句整句同一個顏色（不導讀）", not any(on), sum(on))

        # --- 電影模式：自己的勾選、同一個設定
        bridge.toggleSubtitleMode()
        bridge._pointer_inside = True  # 滑鼠在視窗上：電影工具列顯示（離開會淡出，按鈕跟著整列隱藏）
        bridge.pointerInsideChanged.emit()
        pump(1.0)
        cin_orig = win.findChild(QQuickItem, "cinemaTbOriginal")
        check("電影工具列現在是顯示的（原文按鈕看得到）", cin_orig is not None and bool(cin_orig.property("visible")))
        check("切到電影模式、沒勾電影的 → 電影工具列沒有「導讀」", not cbtn.property("visible"))
        apply(sub_tb_show_guide=True, tb_show_guide=False)
        bridge._pointer_inside = True
        bridge.pointerInsideChanged.emit()
        pump(1.0)
        x = cbtn.mapToScene(QPointF(0, 0)).x()
        check("勾電影模式的 → 電影工具列出現「導讀」，完整在視窗裡",
              bool(cbtn.property("visible")) and x >= -0.5 and x + cbtn.width() <= win.width() + 0.5 and cbtn.width() > 0, (cbtn.property("visible"), round(x), round(cbtn.width())))
        before = others()
        got = press(cbtn)
        check("電影模式按一下 → 導讀打開，管線收到，按鈕亮起",
              bridge._cfg.source_reading_guide is True and got == [True] and bool(cbtn.property("activeState")) and "開" in str(cbtn.property("labelText")), got)
        check("電影模式：其他設定完全沒動", others() == before, [k for k in before if others()[k] != before[k]])
        got = press(cbtn)
        check("電影模式再按一下 → 關閉", bridge._cfg.source_reading_guide is False and got == [False])
        bridge.toggleSubtitleMode()
        pump(0.5)
        check("回到一般模式：一般模式沒勾就不顯示（電影的勾選不會帶過來）", not nbtn.property("visible"))
        for text in ("🔦 導讀：開", "🔦 導讀：關", "目前原文會跟著講者講到哪亮到哪：點擊關閉導讀", "點擊開啟原文顏色導讀：原文跟著講者講到哪亮到哪（要開著原文才看得到）"):
            en = i18n.t_en(text)
            check(f"英文介面：{text[:14]}…", not any("一" <= c <= "鿿" for c in en), en)
    finally:
        if bridge is not None:
            bridge.cleanup()
        if win is not None:
            win.hide()
        nbtn = cbtn = win = None
        pump(0.2)
        engine = None
        if bridge is not None:
            bridge.deleteLater()
            app.processEvents()
        bridge = None
        gc.collect()
        cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = saved_paths
        tmp.cleanup()


def _really_visible(item) -> bool:
    """這個 QML 項目和它所有上層都 visible。"""
    while item is not None:
        if not item.property("visible"):
            return False
        item = item.parentItem()
    return True


def main():
    section_credit_lines()
    section_gate()
    section_segmenter()
    section_transcribe()
    section_wiring()
    section_names()
    section_llm()
    section_timing()
    section_normal_toolbar()
    section_guide_button()
    print("ALL_V326_PASSED" if OK else "V326_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
