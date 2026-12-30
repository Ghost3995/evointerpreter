"""v3.11 Whisper 幻覺過濾回歸測試（「Thank you very much」沒人說卻出現；真的有人說謝謝不能被吃掉）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_asr_hallucination.py
- 依據：tools\\asr_halluc_bench.py 用 AMI 公開會議錄音＋使用者的 large-v3-turbo 設定逐句辨識（資料只在 tests\\_artifacts\\）：
  Whisper 幻覺的 no_speech_prob 都是 0，分不出來；可靠的是「串流 VAD 在這段裡真的聽到人聲的秒數」。
  舊規則（客套句 + 長度 < 2.2 秒就丟）在 AMI 15 句真的「Thank you」裡吃掉 13 句，而且「Thank you very much」
  根本不在清單裡。
- 這裡檢查：切句器把每段的語音秒數帶出來（含停頓不算、預錄不算）、過濾規則（客套句看語音秒數、片尾類照舊、
  一般句子不受影響、interim 不知道語音秒數時沿用舊規則）。pipeline 有把語音秒數傳給 ASR 的接線測在 test_auto_recovery。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import vad_asr  # noqa: E402
from app.vad_asr import FRAME_SAMPLES, SAMPLE_RATE, _is_hallucination  # noqa: E402

ok = True
FRAME_S = FRAME_SAMPLES / SAMPLE_RATE


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    ok &= bool(cond)


def section_filter():
    print("[filter rules]")
    H = _is_hallucination
    # 沒人說話卻出現「Thank you very much」
    check("'Thank you very much.' with almost no voiced audio -> dropped", H("Thank you very much.", 0.6, -0.5, voiced_s=0.06))
    check("'Thank you so much!' with no voiced audio -> dropped", H("Thank you so much!", 0.8, -0.4, voiced_s=0.0))
    check("repeated 'Thank you. Thank you.' with no voiced audio -> dropped", H("Thank you. Thank you.", 0.9, -0.5, voiced_s=0.03))
    check("'Thank you.' with 0.19 s voiced (AMI hallucination) -> dropped", H("Thank you.", 0.51, -0.6, voiced_s=0.19))
    # 真的有人說謝謝（AMI 標註有說話、串流 VAD 也聽到）
    check("real 'Thank you.' (0.96 s, 0.48 s voiced) -> kept", not H("Thank you.", 0.96, -0.3, voiced_s=0.48))
    check("real 'Thank you.' (0.64 s, 0.42 s voiced) -> kept", not H("Thank you.", 0.64, -0.3, voiced_s=0.42))
    check("real 'Thank you very much.' (1.1 s, 0.8 s voiced) -> kept", not H("Thank you very much.", 1.1, -0.2, voiced_s=0.8))
    check("real 'Thanks.' (1.06 s, 0.8 s voiced) -> kept", not H("Thanks.", 1.06, -0.3, voiced_s=0.8))
    check("real fast 'Bye.' (TTS control, 0.22 s voiced) -> kept", not H("Bye.", 0.7, -0.3, voiced_s=0.22))
    # 一般句子不因為語音秒數少就被丟（AMI：VAD 規則套到所有句子，誤刪的真話跟擋到的幻覺一樣多）
    check("ordinary sentence with little voiced audio -> kept", not H("Thank you for the update.", 0.9, -0.4, voiced_s=0.05))
    check("ordinary sentence -> kept", not H("Let's move on to the budget.", 1.5, -0.3, voiced_s=1.2))
    # 片尾類：會議裡不會有人真的說
    check("'Thanks for watching.' -> dropped even with voiced audio", H("Thanks for watching.", 1.2, -0.3, voiced_s=0.9))
    check("'Subtitles by' -> dropped", H("Subtitles by", 1.0, -0.3, voiced_s=0.5))
    # 不知道語音秒數（interim、雲端 STT 舊呼叫端）：沿用舊規則
    check("unknown voiced: short 'Thank you.' -> dropped (old rule)", H("Thank you.", 1.0, -0.3))
    check("unknown voiced: long 'Thank you.' -> kept (old rule)", not H("Thank you.", 2.5, -0.3))
    check("unknown voiced: short 'Thank you very much.' -> dropped", H("Thank you very much.", 1.0, -0.3))
    # 其他既有規則
    check("punctuation only -> dropped", H("...", 1.0, -0.3, voiced_s=0.5))
    check("empty -> dropped", H("  ", 1.0, -0.3, voiced_s=0.5))
    check("very short + very low logprob -> dropped", H("Life is good.", 0.8, -1.3, voiced_s=0.5))
    check("Japanese outro -> dropped", H("ご視聴ありがとうございました", 1.0, -0.3, voiced_s=0.5))
    check("phrase key: punctuation/case/repeats normalised",
          vad_asr._phrase_key(" Thank you VERY much!! ") == "thank you very much" and vad_asr._phrase_key("Bye. Bye.") == "bye",
          (vad_asr._phrase_key(" Thank you VERY much!! "), vad_asr._phrase_key("Bye. Bye.")))


class FakeVAD:
    """正值樣本 = 語音（機率 0.9），其他 = 靜音。"""

    def prob(self, frame):
        return 0.9 if float(frame[0]) > 0 else 0.0

    def reset_states(self):
        pass


def section_credits():
    """v3.13：歌曲片尾名單幻覺（v3.12 錄影時雙向對話出現「詞、作曲、編曲 初音ミク」）。"""
    import app.vad_asr as va

    print("[song-credit hallucinations]")
    for text in ("詞、作曲、編曲 初音ミク", "作詞・作曲・編曲：ryo", "作词 作曲 编曲", "初音ミク"):
        check(f"dropped: {text}", va._is_hallucination(text, 2.5, -0.4, voiced_s=1.5))
    for text in ("這首歌是他作曲的", "我們下週三把樣品準備好", "The composer wrote the music"):
        check(f"kept: {text}", not va._is_hallucination(text, 2.5, -0.4, voiced_s=1.5))


def _segmenter():
    cfg = cfg_mod.AppConfig()
    cfg.enable_speaker_diarization = False
    cfg.adaptive_split = False
    cfg.vad_silence_ms = 750
    cfg.vad_threshold = 0.45
    seg = vad_asr.UtteranceSegmenter(cfg, None)
    seg._vad = FakeVAD()
    return seg


def _frames(pattern):
    out = []
    for n_frames, speech in pattern:
        for _ in range(n_frames):
            out.append(np.full(FRAME_SAMPLES, 0.1 if speech else -0.001, np.float32))
    return out


def section_segmenter():
    print("[segmenter voiced seconds]")
    seg = _segmenter()
    finals = []
    # 預錄靜音 → 15 框語音 → 3 框停頓 → 10 框語音 → 長靜音（定稿）
    for f in _frames([(20, False), (15, True), (3, False), (10, True), (40, False)]):
        finals += [e for e in seg.push_frame(f) if e.is_final]
    check("one final emitted", len(finals) == 1, len(finals))
    if finals:
        ev = finals[0]
        check("voiced_s counts only speech frames (25 x 32 ms; pause and pre-roll excluded)",
              abs(ev.voiced_s - 25 * FRAME_S) < 1e-6, (ev.voiced_s, 25 * FRAME_S))
        check("audio is longer than the voiced part", len(ev.audio) / SAMPLE_RATE > ev.voiced_s + 0.1, len(ev.audio) / SAMPLE_RATE)

    # 切換來源／停止前 flush 的半句也要帶語音秒數
    seg = _segmenter()
    for f in _frames([(5, False), (12, True), (2, False)]):
        seg.push_frame(f)
    ev = seg.flush_pending()
    check("flush_pending carries voiced_s", ev is not None and abs(ev.voiced_s - 12 * FRAME_S) < 1e-6, ev and ev.voiced_s)

    # 到達長度上限硬切：前後兩段各自計算
    seg = _segmenter()
    seg._cfg.max_utterance_s = 3.0  # 94 框
    finals = []
    for f in _frames([(3, False), (60, True), (2, False), (60, True), (40, False)]):
        finals += [e for e in seg.push_frame(f) if e.is_final]
    total = sum(e.voiced_s for e in finals)
    check("max-length cut: voiced seconds split between the two finals (sum = 120 frames)",
          len(finals) >= 2 and abs(total - 120 * FRAME_S) < 1e-6, [(round(len(e.audio) / SAMPLE_RATE, 2), round(e.voiced_s, 2)) for e in finals])
    check("default voiced_s is 'unknown' (-1) for events built elsewhere",
          vad_asr.SegmentedEvent(utterance_id=1, audio=np.zeros(10, np.float32), is_final=False, t_start=0, t_end=0).voiced_s < 0)


class _Seg:
    def __init__(self, text):
        self.text, self.no_speech_prob, self.avg_logprob = text, 0.0, -0.3


class _Info:
    language = "en"


class FakeModel:
    """有詞彙表（hotwords）時回 with_glossary，沒有時回 without；記下每次呼叫的參數。"""

    def __init__(self, with_glossary, without):
        self.with_glossary, self.without, self.calls = with_glossary, without, []

    def transcribe(self, audio, **kw):
        self.calls.append(kw)
        return [_Seg(self.with_glossary if kw.get("hotwords") else self.without)], _Info()


def _asr(model, glossary):
    cfg = cfg_mod.AppConfig()
    cfg.source_language = "en"
    cfg.asr_provider = "local_whisper"
    cfg.glossary = glossary
    asr = vad_asr.WhisperASR(cfg, lambda *_: None)
    asr._ensure_model = lambda: model
    return asr


def section_glossary_prompt():
    print("[glossary prompt -> hotwords + recheck]")
    audio = np.zeros(SAMPLE_RATE, np.float32)
    gl = {"FAE": "FAE", "BOM": "BOM"}
    # 詞彙表提示讓 Whisper 把「Um...」聽成「Thank you very much.」
    m = FakeModel("Thank you very much.", "Um...")
    text, _ = _asr(m, gl).transcribe(audio, True, voiced_s=0.6)
    check("glossary-induced 'Thank you very much.' replaced by the no-glossary result", text == "Um...", text)
    check("rechecked once without the glossary", len(m.calls) == 2 and m.calls[1].get("hotwords") is None, m.calls)
    check("glossary goes in hotwords, not the old 'Meeting vocabulary' initial_prompt",
          m.calls[0].get("hotwords") == "FAE, BOM" and not m.calls[0].get("initial_prompt"), m.calls[0])
    m = FakeModel("Thank you very much for joining.", "for joining.")
    text, _ = _asr(m, gl).transcribe(audio, True, voiced_s=1.2)
    check("glossary-induced thanks prefix removed ('Thank you very much for joining.' -> 'for joining.')", text == "for joining.", text)
    # 真的有人說謝謝：兩次都聽到，保留
    m = FakeModel("Thank you very much.", "Thank you.")
    text, _ = _asr(m, gl).transcribe(audio, True, voiced_s=0.8)
    check("real thanks (heard with and without glossary) kept", text == "Thank you very much.", text)
    # 沒有詞彙表／沒有謝謝：只跑一次
    m = FakeModel("x", "Thank you.")
    text, _ = _asr(m, {}).transcribe(audio, True, voiced_s=0.6)
    check("no glossary: single pass, real 'Thank you.' kept", text == "Thank you." and len(m.calls) == 1, (text, len(m.calls)))
    m = FakeModel("The BOM is ready.", "The bomb is ready.")
    text, _ = _asr(m, gl).transcribe(audio, True, voiced_s=1.0)
    check("normal sentence with glossary: single pass, glossary result used", text == "The BOM is ready." and len(m.calls) == 1, (text, len(m.calls)))
    # v3.14（看中文新聞，背景音樂段）：原文行一直出現「C, ETA, TB, ASAP, ELA, TBD, ASAR, TBT, ASAL, TB」
    # ＝ Whisper 把詞彙表（hotwords）念出來。預設詞彙表含 ETA／TBD／ASAP。
    dgl = dict(cfg_mod.MANUFACTURING_GLOSSARY)
    echo = "C, ETA, TB, ASAP, ELA, TBD, ASAR, TBT, ASAL, TB"
    m = FakeModel(echo, "")
    text, _ = _asr(m, dgl).transcribe(audio, False)
    check("hotword echo on music (no speech without glossary) -> dropped", text == "", text)
    m = FakeModel(echo, "那是在新聞聽音樂")
    text, _ = _asr(m, dgl).transcribe(audio, True, voiced_s=1.5)
    check("hotword echo -> no-glossary result used", text == "那是在新聞聽音樂", text)
    m = FakeModel(echo, echo)
    text, _ = _asr(m, dgl).transcribe(audio, True, voiced_s=1.5)
    check("hotword echo even without glossary -> still dropped", text == "", text)
    m = FakeModel("ETA, TBD, ASAP, ETA, TBD, ASAP", "")
    text, _ = _asr(m, dgl).transcribe(audio, False)
    check("repeated glossary list -> dropped", text == "", text)
    for real in ("We need the BOM, ETA and TBD ASAP.", "PVT 的 ETA 是下週，BOM 還是 TBD。", "FAE, please check the RMA."):
        m = FakeModel(real, "x")
        text, _ = _asr(m, dgl).transcribe(audio, True, voiced_s=2.0)
        check(f"real sentence with glossary terms kept, single pass: {real}", text == real and len(m.calls) == 1, (text, len(m.calls)))
    m = FakeModel("Okay. Okay. Okay. Okay. Okay. Okay.", "")
    text, _ = _asr(m, gl).transcribe(audio, True, voiced_s=1.0)
    check("'Okay. Okay. Okay. ...' repetition collapsed", text in ("Okay.", "Okay"), text)


def main():
    section_filter()
    section_credits()
    section_segmenter()
    section_glossary_prompt()
    print("ALL_ASR_HALLUCINATION_CHECKS_PASSED" if ok else "SOME_ASR_HALLUCINATION_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
