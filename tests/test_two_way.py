"""v3.8.0 雙向對話（對方＋我）驗收測試。

A. 邏輯（不需模型）：反向語言、反向翻譯設定、防回音（暫停時間窗、相似句判斷）、精靈套用、字幕卡移除。
B. 真實語音、真實管線（TranslationPipeline 的 ASR／翻譯執行緒，兩路音訊以即時速度交錯餵入）：
   對方（系統音訊）講英文，同時麥克風收到對方聲音的回音（喇叭外放）；對方講完後「我」用中文回答。
   B1 假翻譯器（驗證方向路由）：對方 → 繁中、我 → 英文；標籤／顏色／編號正確；回音沒有變成「我」的句子；
      逐字稿依時間交錯並帶「對方／我」標籤。
   B2 關閉「暫停麥克風」只留相似句過濾：回音句被丟棄（或已顯示的未完成字幕卡被移除）。
   B3 真實離線翻譯（en_zt／zt_en 已安裝時）：兩個方向都譯成正確語言。
   需求：Windows 語音（Zira、Hanhan）、Whisper large-v3-turbo（或 TLT_E2E_MODEL 指定）；缺少時略過 B。

執行：.\\.venv\\Scripts\\python.exe tests\\test_two_way.py
"""
import difflib
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from app import two_way  # noqa: E402
from app.config import AppConfig  # noqa: E402

OK = True
CJK = re.compile(r"[一-鿿]")


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


# ---------------------------------------------------------------- A. 邏輯
def unit_tests():
    print("[A] 邏輯")
    check("反向語言：英→繁中 的我＝中文、對方＝英文", two_way.reverse_language("en", "zh-TW") == ("zh", "en"))
    check("反向語言：自動偵測時對方預設英文", two_way.reverse_language("auto", "zh-TW") == ("zh", "en"))
    check("反向語言：日→英", two_way.reverse_language("ja", "en") == ("en", "ja"))

    cfg = AppConfig()
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    r = two_way.reverse_translation_config(cfg)
    check("反向翻譯設定：繁中 → 英文（來源標 zh-TW，離線才會用 zt_* 包）", (r.source_language, r.target_language) == ("zh-TW", "en"))
    check("反向翻譯設定不改原設定", (cfg.source_language, cfg.target_language) == ("en", "zh-TW"))
    cfg.source_language = "auto"
    check("自動偵測：跟著最近辨識到的對方語言", two_way.reverse_translation_config(cfg, "ja").target_language == "ja")
    check("自動偵測：還沒辨識到時用英文", two_way.reverse_translation_config(cfg, "").target_language == "en")
    check("自動偵測：對方講中文時不會中翻中", two_way.reverse_translation_config(cfg, "zh").target_language == "en")
    cfg.source_language, cfg.target_language = "zh", "en"
    r = two_way.reverse_translation_config(cfg)
    check("中→英 的反向：英文 → 繁中（依慣用中文）", (r.source_language, r.target_language) == ("en", "zh-TW"))
    cfg.last_zh_target = "zh-CN"
    check("慣用簡中時反向譯成簡中", two_way.reverse_translation_config(cfg).target_language == "zh-CN")
    check("麥克風辨識語言＝我的語言", two_way.me_asr_language(AppConfig()) == "zh")
    check("我的句子編號判斷", two_way.is_me_utt(two_way.ME_UTT_OFFSET + 3) and not two_way.is_me_utt(42))

    g = two_way.EchoGuard()
    g.mark_peer_speaking(100.0)
    check("對方說話中與 0.6 秒尾音內暫停麥克風", g.mic_blocked(100.3) and g.mic_blocked(100.59))
    check("尾音過後恢復", not g.mic_blocked(100.61))
    g.note_peer_text(1, "The new build is ready for testing.", now=10.0)
    check("回音：與對方的話相同", g.is_echo("the new build is ready for testing", now=12.0))
    check("回音：只收到後半段", g.is_echo("is ready for testing", now=12.0))
    check("回音：辨識略有差異", g.is_echo("The new bill is ready for testing", now=12.0))
    check("不是回音：我說的不同內容", not g.is_echo("好的，我下週會確認測試結果", now=12.0))
    check("不是回音：太短的句子不判斷", not g.is_echo("ok", now=12.0))
    check("超過 12 秒不再比對", not g.is_echo("the new build is ready for testing", now=23.0))
    g.note_peer_text(1, "The new build is ready.", now=13.0)
    check("同一句的新結果取代舊的", sum(1 for _t, u, _p in g._recent if u == 1) == 1)
    g.note_peer_text(-2, "新版本已經準備好進行測試", now=13.0)
    check("回音：與對方的譯文相同（麥克風把回音辨識成我的語言）", g.is_echo("新版本已經準備好進行測試了", now=14.0))

    # v3.14：對方講完 1 秒內我就回話，第一個子句不能被尾音靜音吃掉
    if not hasattr(two_way, "MicGate"):
        check("v3.14 MicGate 存在（對方講完馬上回話不丟第一個子句）", False)
    else:
        g = two_way.EchoGuard()
        gate = two_way.MicGate()
        frames_in, frames_out = [], []
        for k in range(100):  # 每 20 ms 一個音框，0～2 秒；對方講到 1.0 秒，我從 1.3 秒開始講
            ts = k * 0.02
            if ts <= 1.0:
                g.mark_peer_speaking(ts)
            fr = np.full(4, 1.0 if ts >= 1.3 else 0.5, np.float32)  # 1.0＝我，0.5＝回音
            frames_in.append(fr)
            frames_out.extend(gate.push(ts, fr, g.mic_blocked(ts), g.peer_last_speech()))
        check("音框數量不變", len(frames_out) == len(frames_in), (len(frames_out), len(frames_in)))
        mine = sum(1 for f in frames_out if f[0] == 1.0)
        echo = sum(1 for f in frames_out if f[0] == 0.5 and f.any())
        check("對方講完 0.3 秒內我開口：我的聲音全部保留", mine == sum(1 for f in frames_in if f[0] == 1.0), mine)
        kept_echo_ts = [k * 0.02 for k, f in enumerate(frames_out) if f.any() and f[0] == 0.5]
        check("對方說話期間與 0.25 秒回音尾巴仍是靜音", all(t >= 1.0 + two_way.ECHO_TAIL_S - 1e-9 for t in kept_echo_ts), kept_echo_ts[:3])
        check("回音尾巴之後、尾音結束前的聲音照樣送出（之後由相似句過濾）", echo <= int(0.35 / 0.02) + 1, echo)
        g2 = two_way.EchoGuard()
        gate2 = two_way.MicGate()
        out2 = []
        for k in range(100):
            ts = k * 0.02
            if ts <= 1.0 or 1.4 <= ts <= 1.6:  # 對方停 0.4 秒又繼續講
                g2.mark_peer_speaking(ts)
            out2.extend(gate2.push(ts, np.ones(4, np.float32), g2.mic_blocked(ts), g2.peer_last_speech()))
        loud = [k * 0.02 for k, f in enumerate(out2) if f.any()]
        check("對方只是短暫停頓又繼續講：中間的麥克風聲音不送出", all(t >= 1.6 + two_way.ECHO_TAIL_S - 1e-9 or 1.25 <= t < 1.4 for t in loud), loud[:5])

    from app.first_run_wizard import USAGE_TWO_WAY, USAGE_MEETING, apply_wizard_choices

    w = apply_wizard_choices(AppConfig(), USAGE_TWO_WAY, "en", "zh-TW", first_run=True)
    check("精靈選雙向對話 → 音源＝雙向、顯示講者標籤", w.audio_mode == "two_way" and w.show_speaker_name and w.subtitle_show_speaker_name)
    w2 = apply_wizard_choices(w, USAGE_MEETING, "en", "zh-TW", first_run=False)
    check("v3.11 精靈從雙向改回開會 → 電影模式名字還原為預設（不顯示）",
          w2.audio_mode != "two_way" and w2.subtitle_show_speaker_name is False and w2.pre_two_way_names == [], (w2.subtitle_show_speaker_name, w2.pre_two_way_names))
    check("精靈選開會 → 系統音訊", apply_wizard_choices(AppConfig(), USAGE_MEETING, "en", "zh-TW", first_run=True).audio_mode == "system_loopback")

    from PySide6.QtCore import QCoreApplication

    QCoreApplication.instance() or QCoreApplication([])
    from app.pipeline import SubtitleItem
    from app.ui_overlay import SubtitleListModel

    m = SubtitleListModel(3)
    for i, fin in ((1, True), (2, True), (3, True), (two_way.ME_UTT_OFFSET + 1, False)):
        m.upsert(SubtitleItem(i, "00:00:0%d" % (i % 10), "en", f"o{i}", f"t{i}", fin))
    m.remove_utterance(two_way.ME_UTT_OFFSET + 1)
    ids = [m.data(m.index(r, 0), m.UtteranceIdRole) for r in range(m.rowCount())]
    check("回音字幕卡移除後補回較舊的句子", ids == [3, 2, 1], ids)
    m.remove_utterance(3)
    check("已定稿的字幕卡不會被移除", m.rowCount() == 3)


# ---------------------------------------------------------------- B. 真實語音
PEER_SENTENCES = [
    "Good morning, the new build is ready for testing, and the hardware team fixed the power issue.",
    "Could you check the schedule and tell me when the samples will be ready?",
]
ME_SENTENCES = ["好的，我會確認時程，樣品下週五可以準備好。"]
ECHO_GAIN, ECHO_DELAY_S = 0.35, 0.08


class FakeTranslator:
    """假翻譯器：回傳「<目標語>原文」，驗證每一句走的是哪個方向。"""

    instances = []

    def __init__(self, cfg, offline_mgr=None):
        self._cfg = cfg
        FakeTranslator.instances.append(self)

    def translate(self, text, detected_lang="auto", is_interim=False):
        time.sleep(0.05)
        return f"<{self._cfg.target_language}>{text}"

    def update_config(self, cfg):
        self._cfg = cfg

    def cfg_target_language(self):
        return self._cfg.target_language

    def current_backend_label(self):
        return "fake"

    def reset_context(self):
        pass

    def abort_inflight(self):
        pass

    def reset_abort(self):
        pass

    def new_session(self):  # v3.26：開始監聽時管線會呼叫（這一場停用的本機 LLM 重新算）
        pass

    def close(self):
        pass


def synth(tmp: Path, voice: str, sentences) -> np.ndarray:
    from test_progressive_commit import build_audio

    sub = tmp / voice.replace(" ", "_")
    sub.mkdir()
    audio, _clauses, _ends = build_audio(sub, voice, sentences)
    return audio


def build_tracks(peer_speech: np.ndarray, me_speech: np.ndarray, gap_s=None):
    """對方軌：英文；麥克風軌：對方聲音的回音（衰減＋延遲）＋對方講完 1.5 秒後我用中文回答。
    gap_s（v3.14）：改成對方最後一個字講完後 gap_s 秒我就開口（合成音檔結尾有 3 秒靜音）。"""
    sr = 16000
    peer_len = len(peer_speech)
    total = peer_len + int(1.5 * sr) + len(me_speech) + 3 * sr
    peer = np.zeros(total, np.float32)
    peer[:peer_len] = peer_speech
    mic = np.zeros(total, np.float32)
    d = int(ECHO_DELAY_S * sr)
    mic[d : d + peer_len] += ECHO_GAIN * peer_speech[: total - d]
    if gap_s is None:
        me_start = peer_len + int(1.5 * sr)
    else:  # 合成音檔：開頭 0.5 秒靜音；最後一句後面接 SENTENCE_GAP_S 停頓＋3 秒靜音
        from test_progressive_commit import SENTENCE_GAP_S

        me_start = peer_len - 3 * sr - int(SENTENCE_GAP_S * sr) + int(gap_s * sr) - sr // 2
    mic[me_start : me_start + len(me_speech)] += me_speech
    return peer, mic, me_start / sr


def run_case(tag, peer, mic, model, translator_cls=None, gate=True, offline_dir=None):
    from PySide6.QtCore import QCoreApplication, Qt

    import app.pipeline as pl
    from app.offline_nmt import OfflineNmtManager
    from app.vad_asr import FRAME_SAMPLES

    QCoreApplication.instance() or QCoreApplication([])
    cfg = AppConfig()
    cfg.audio_mode = "two_way"
    cfg.whisper_model = model
    cfg.whisper_device = "auto"
    cfg.whisper_compute_type = "float16"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.translator_provider = "offline_nmt"
    cfg.translate_interim = False
    cfg.enable_speaker_diarization = False
    cfg.speaker_change_split = False
    cfg.capture_chat_speaker_names = False
    cfg.enable_ocr_speaker_lookup = False
    cfg.progressive_commit = True
    cfg.two_way_echo_guard = True

    orig_cls = pl.LiveTranslator
    if translator_cls is not None:
        pl.LiveTranslator = translator_cls
    try:
        pipe = pl.TranslationPipeline(cfg)
        if offline_dir is not None:
            pipe._offline_nmt = OfflineNmtManager(offline_dir)
            pipe._translator = orig_cls(cfg, offline_mgr=pipe._offline_nmt)
        pipe._start_audio_capture = lambda: None
        pipe._init_transcript_files = lambda: None
        transcript = []
        pipe._append_transcript_file = lambda item: transcript.append(item)
        if not gate:
            pipe._echo.mic_blocked = lambda ts: False
        drops, blocked = [], [0]
        orig_drop, orig_blocked = pipe._drop_echo, pipe._echo.mic_blocked

        def drop_spy(utt_id, text):
            drops.append(text)
            return orig_drop(utt_id, text)

        def blocked_spy(ts):
            b = orig_blocked(ts)
            blocked[0] += int(b)
            return b

        pipe._drop_echo = drop_spy
        pipe._echo.mic_blocked = blocked_spy

        emits, removed = [], []
        lock = threading.Lock()

        def on_item(item):
            with lock:
                emits.append((time.perf_counter(), item))

        def on_removed(uid):
            with lock:
                removed.append(uid)

        pipe.subtitle_ready.connect(on_item, Qt.DirectConnection)
        pipe.subtitle_removed.connect(on_removed, Qt.DirectConnection)
        t_load = time.perf_counter()
        pipe._do_start()
        if not pipe._running:
            print("  SKIP  pipeline failed to start")
            pipe.shutdown()
            return None
        print(f"  INFO  [{tag}] {pipe._asr.backend_label} ready in {time.perf_counter() - t_load:.1f}s; feeding {len(peer) / 16000:.1f}s × 2 channels")
        frame_s = FRAME_SAMPLES / 16000
        t0 = time.perf_counter()
        for k, i in enumerate(range(0, len(peer) - FRAME_SAMPLES + 1, FRAME_SAMPLES)):
            delay = t0 + (k + 1) * frame_s - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            pipe._enqueue_audio(peer[i : i + FRAME_SAMPLES].copy())
            pipe._enqueue_mic(mic[i : i + FRAME_SAMPLES].copy())
        deadline = time.perf_counter() + 10.0
        while time.perf_counter() < deadline and (pipe._final_trans_queue.qsize() or not pipe._audio_queue.empty()):
            time.sleep(0.05)
        time.sleep(1.0)
        pipe._do_stop()
        pipe.shutdown()
    finally:
        pl.LiveTranslator = orig_cls
    finals = [it for _t, it in emits if it.is_final]
    for it in finals:
        print(f"  INFO  [{it.speaker_name}] {it.original[:60]} → {it.translation[:60]}")
    print(f"  INFO  [{tag}] 麥克風暫停 {blocked[0]} 個 frame（約 {blocked[0] * 0.032:.1f} 秒）；相似句過濾丟棄 {len(drops)} 次：{[d[:40] for d in drops]}")
    return {"finals": finals, "emits": emits, "removed": removed, "transcript": transcript, "t0": t0, "drops": drops, "blocked": blocked[0]}


def looks_like(a, b):
    na, nb = re.sub(r"\W+", "", a.lower()), re.sub(r"\W+", "", b.lower())
    return bool(na and nb) and difflib.SequenceMatcher(None, na, nb).ratio() >= 0.5


def speech_tests():
    print("[B] 真實語音、真實管線")
    model = os.environ.get("TLT_E2E_MODEL", "large-v3-turbo")
    with tempfile.TemporaryDirectory() as tmp:
        try:
            peer_speech = synth(Path(tmp), "Microsoft Zira Desktop", PEER_SENTENCES)
            me_speech = synth(Path(tmp), "Microsoft Hanhan Desktop", ME_SENTENCES)
        except Exception as exc:
            print(f"  SKIP  speech synthesis unavailable ({exc})")
            return
    peer, mic, me_start_s = build_tracks(peer_speech, me_speech)
    peer_text = " ".join(PEER_SENTENCES)

    # B1：假翻譯器驗證方向
    res = run_case("B1", peer, mic, model, translator_cls=FakeTranslator)
    if res is None:
        return
    finals = res["finals"]
    peers = [it for it in finals if it.speaker_name == "對方"]
    mes = [it for it in finals if it.speaker_name == "我"]
    check("B1 對方的句子：標籤、顏色、譯成繁中", peers and all(it.speaker_color == two_way.PEER_COLOR and it.translation.startswith("<zh-TW>") and not two_way.is_me_utt(it.utterance_id) for it in peers), [(it.original, it.translation) for it in peers])
    check("B1 對方內容完整辨識", looks_like(" ".join(it.original for it in peers), peer_text), " ".join(it.original for it in peers))
    check("B1 我的句子：標籤、顏色、反向譯成英文", mes and all(it.speaker_color == two_way.ME_COLOR and it.translation.startswith("<en>") and two_way.is_me_utt(it.utterance_id) for it in mes), [(it.original, it.translation) for it in mes])
    check("B1 我的句子是中文且內容正確", mes and all(CJK.search(it.original) for it in mes) and looks_like("".join(it.original for it in mes), ME_SENTENCES[0]), [it.original for it in mes])
    echo_like = [it for it in mes if looks_like(it.original, peer_text) or not CJK.search(it.original)]
    check("B1 回音沒有變成「我」的句子", not echo_like, [it.original for it in echo_like])
    live_me = [it for _t, it in res["emits"] if it.speaker_name == "我" and not two_way.is_me_utt(it.utterance_id)]
    check("B1 我的字幕卡編號不與對方衝突", not live_me)
    speech_s = (len(peer_speech) / 16000) - 3.5  # 扣掉開頭 0.5 秒與結尾 3 秒靜音
    check("B1 對方說話期間麥克風有暫停（≥ 對方講話時間的一半）", res["blocked"] * 0.032 >= 0.5 * speech_s, (res["blocked"] * 0.032, speech_s))
    check("B1 暫停之外沒有回音漏進來（相似句過濾 0 次）", not res["drops"], res["drops"])
    tr = res["transcript"]
    check("B1 逐字稿依時間交錯、帶標籤（對方先、我後）", [it.speaker_name for it in tr][:1] == ["對方"] and tr[-1].speaker_name == "我" and all(it.speaker_name in ("對方", "我") for it in tr), [it.speaker_name for it in tr])
    me_first = min((t for t, it in res["emits"] if it.speaker_name == "我"), default=None)
    check("B1 我開口後才出現我的字幕（不是對方說話時的回音）", me_first is not None and me_first - res["t0"] >= me_start_s - 0.2, (me_first and me_first - res["t0"], me_start_s))

    # B2：關掉暫停，只靠相似句過濾
    print("  INFO  B2：關閉「對方說話時暫停麥克風」，只留相似句過濾")
    res2 = run_case("B2", peer, mic, model, translator_cls=FakeTranslator, gate=False)
    if res2 is not None:
        mes2 = [it for it in res2["finals"] if it.speaker_name == "我"]
        echo2 = [it for it in mes2 if looks_like(it.original, peer_text)]
        check("B2 回音確實傳到麥克風並被相似句過濾攔下（測試不是空過）", len(res2["drops"]) >= 1, res2["drops"])
        check("B2 回音句被相似句過濾丟棄（不出現在定稿與逐字稿）", not echo2 and not [it for it in res2["transcript"] if it.speaker_name == "我" and looks_like(it.original, peer_text)], [it.original for it in echo2])
        shown_echo = {it.utterance_id for _t, it in res2["emits"] if it.speaker_name == "我" and not it.is_final and looks_like(it.original, peer_text)}
        check("B2 已顯示的回音字幕卡都有被移除", shown_echo <= set(res2["removed"]), (shown_echo, res2["removed"]))
        check("B2 我真正說的話仍保留", any(CJK.search(it.original) and looks_like(it.original, ME_SENTENCES[0]) for it in mes2), [it.original for it in mes2])

    # B4（v3.14）：對方講完 0.4 秒我就回話，第一個子句不能被防回音的尾音靜音吃掉
    peer4, mic4, me4_s = build_tracks(peer_speech, me_speech, gap_s=0.4)
    res4 = run_case("B4", peer4, mic4, model, translator_cls=FakeTranslator)
    if res4 is not None:
        mes4 = "".join(it.original for it in res4["finals"] if it.speaker_name == "我")
        check("B4 對方講完 0.4 秒就回話：我的第一個子句（好的）保留", mes4.startswith("好") and looks_like(mes4, ME_SENTENCES[0]), mes4)
        check("B4 回音沒有變成「我」的句子", not [it for it in res4["finals"] if it.speaker_name == "我" and looks_like(it.original, peer_text)])

    # B3：真實離線翻譯
    packs = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"
    if not ((packs / "en_zt").exists() and (packs / "zt_en").exists()):
        print("  SKIP  B3：離線包 en_zt／zt_en 未安裝")
        return
    res3 = run_case("B3", peer, mic, model, offline_dir=packs)
    if res3 is not None:
        p3 = [it for it in res3["finals"] if it.speaker_name == "對方"]
        m3 = [it for it in res3["finals"] if it.speaker_name == "我"]
        check("B3 對方（英文）→ 繁中譯文", p3 and all(CJK.search(it.translation) for it in p3), [it.translation for it in p3])
        check("B3 我（中文）→ 英文譯文", m3 and all(re.search(r"[A-Za-z]{3,}", it.translation) and not CJK.search(it.translation) for it in m3), [it.translation for it in m3])


def main():
    unit_tests()
    if "--logic" not in sys.argv:
        speech_tests()
    print("ALL_TWO_WAY_CHECKS_PASSED" if OK else "TWO_WAY_CHECKS_FAILED", flush=True)
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
