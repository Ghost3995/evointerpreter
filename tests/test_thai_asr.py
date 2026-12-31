"""v4.0.11 泰文辨識（登記表 #138、#139、#140），不開視窗、不載入模型。

A 防重複的設定（small 以上的模型）：泰文只拿掉「3 個符號不能再出現一次」、保留 repetition_penalty；其他語言一個字都不變；
  自動偵測聽出是泰文才放寬（用真的 faster-whisper transcribe()，確認它開始寫字時才讀設定）；放寬後卡在重複 → 照原本的限制重寫一次。
B 卡在重複的判斷（內顯辨識、雲端辨識）：泰文正常的長句不會被整句丟掉，真的重複還是抓得到；中英日韓的數字不變。
C 泰文沒有句尾標點不算「沒講完」（以前每句多等 0.4 秒）。

量測（真的模型、公開語料）另外做，數字在 CLAUDE.md；這裡守的是接線。
執行：.\\.venv\\Scripts\\python.exe tests\\test_thai_asr.py
"""
from __future__ import annotations

import sys
import types
import zlib
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np  # noqa: E402

from app import half_sentence, vad_asr, whisper_cpp  # noqa: E402
from app.config import SOURCE_LANGUAGES, AppConfig  # noqa: E402

PASSES = 0
FAILS: list = []
AUDIO = np.zeros(16000 * 3, np.float32)
# 公開語料 FLEURS 風格的一般句子（自己寫的），同一個詞會再出現
TH_OK = "รางวัลภาพยนตร์ยอดเยี่ยม ผู้กำกับยอดเยี่ยม การถ่ายทำยอดเยี่ยม และเพลงประกอบยอดเยี่ยม"
TH_LONG = ("การประชุมวันนี้จะพูดถึงกำหนดการส่งสินค้า งบประมาณของไตรมาสหน้า และปัญหาที่ลูกค้าแจ้งเข้ามา "
           "ทีมงานจะต้องตรวจสอบรายละเอียดทั้งหมดก่อนวันศุกร์ เพื่อให้ทุกฝ่ายเตรียมเอกสารได้ทันเวลา "
           "หากมีคำถามเพิ่มเติมกรุณาส่งอีเมลมาที่ฝ่ายประสานงาน แล้วเราจะตอบกลับภายในหนึ่งวันทำการ "
           "นอกจากนี้ฝ่ายผลิตขอให้ยืนยันจำนวนสินค้าอีกครั้งก่อนเริ่มเดินเครื่องในสัปดาห์หน้า")
TH_LOOP = "การประชุมวันนี้ " + "ยอดเยี่ยมที่สุด" * 25


def check(name: str, ok, info=None) -> None:
    global PASSES
    if ok:
        PASSES += 1
        print(f"  ok   {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL {name}: {info}"[:600])


def seg(text):
    return types.SimpleNamespace(text=text, no_speech_prob=0.0, avg_logprob=-0.2, words=[types.SimpleNamespace(word=text, start=0.0, end=1.0)])


class FakeModel:
    """假的 faster-whisper：先回傳語言，拿第一段時才照 info.transcription_options 寫字（跟真的一樣）。"""

    def __init__(self, heard="th", texts=None):
        self.heard, self.texts, self.calls, self.used = heard, texts or {}, [], []

    def transcribe(self, _audio, **kw):
        self.calls.append(kw)
        opts = types.SimpleNamespace(no_repeat_ngram_size=kw["no_repeat_ngram_size"])

        def gen():
            self.used.append(opts.no_repeat_ngram_size)
            yield seg(self.texts.get(opts.no_repeat_ngram_size, TH_OK))

        return gen(), types.SimpleNamespace(language=kw["language"] or self.heard, transcription_options=opts, all_language_probs=None)


def asr_with(model, lang):
    a = vad_asr.WhisperASR.__new__(vad_asr.WhisperASR)
    a._cfg = AppConfig(source_language=lang, glossary={})
    a._run_words, a.want_words, a._recent_zh = None, True, deque(maxlen=3)
    a._ensure_model = lambda: model
    a._backend_label = "CUDA int8_float16 (GPU)"
    a._cfg.whisper_model = "large-v3-turbo"
    return a


def real_transcribe_model(heard):
    """真的 faster_whisper.WhisperModel.transcribe（不載入模型）：只換掉編碼、偵測語言、斷詞器和寫字那一步。"""
    import faster_whisper.transcribe as T

    m = T.WhisperModel.__new__(T.WhisperModel)
    m.logger = T.get_logger()
    m.feature_extractor = T.FeatureExtractor()
    m.model = types.SimpleNamespace(is_multilingual=True)
    m.hf_tokenizer, m.max_length, m.frames_per_second, m.time_precision = None, 448, 100, 0.02
    m.encode = lambda f: None
    m.detect_language = lambda *a, **k: (heard, 0.99, [(heard, 0.99)])
    m.used = []

    def generate(_features, _tokenizer, options, *_a, **_k):
        m.used.append((options.no_repeat_ngram_size, options.repetition_penalty))
        yield seg(TH_OK)

    m.generate_segments = generate
    m.calls = 0
    real = m.transcribe

    def counted(*a, **k):
        m.calls += 1
        return real(*a, **k)

    m.transcribe = counted
    return m, T


def section_a():
    print("[A] 防重複的設定")
    m = FakeModel()
    asr_with(m, "th").transcribe(AUDIO, True, voiced_s=2.0)
    check("A1 泰文：3 個符號不能重複的限制拿掉", m.used == [0], m.used)
    check("A2 泰文：repetition_penalty 還在（一起拿掉會卡在重複）", [c["repetition_penalty"] for c in m.calls] == [1.15], m.calls)
    for lang, _label in SOURCE_LANGUAGES:
        if lang in ("auto", "th"):
            continue
        m = FakeModel()
        asr_with(m, lang).transcribe(AUDIO, True, voiced_s=2.0)
        if lang in vad_asr.LOOSE_NGRAM_LANGS:
            check(f"A3 {lang}：實測有變好，也放寬", m.used == [0], m.used)
        else:
            check(f"A3 {lang}：限制跟以前一樣", set(m.used) == {3} and all(c["repetition_penalty"] == 1.15 for c in m.calls), m.used)
    m = FakeModel()
    asr_with(m, "th").transcribe(AUDIO, False)
    check("A4 講到一半的暫時結果也放寬（不然定稿前後字會跳）", m.used == [0], m.used)

    for label, model, want in (("CUDA int8_float16 (GPU)", "large-v3-turbo", 0), ("CPU int8", "small", 0), ("CPU int8", "base", 3), ("CPU int8", "tiny", 3),
                               ("CPU int8（這台沒有 NVIDIA，暫用 base）", "large-v3-turbo", 3), ("極省記憶體 CPU INT8 (base)", "large-v3-turbo", 3)):
        for lang in ("th", "auto"):
            m = FakeModel()
            a = asr_with(m, lang)
            a._cfg.whisper_model, a._backend_label = model, label
            a.transcribe(AUDIO, True, voiced_s=2.0)
            check(f"A4b 真的在跑的模型 {vad_asr.running_model(label, a._cfg)}（{label[:14]}、來源 {lang}）→ 限制 {want}", m.used == [want], m.used)

    T0 = None
    for heard, want in (("th", 0), ("en", 3), ("ja", 3), ("zh", 3)):
        m, T = real_transcribe_model(heard)
        T0 = T0 or T.Tokenizer
        T.Tokenizer = lambda *a, **k: types.SimpleNamespace(encode=lambda s: [], non_speech_tokens=(), sot=0, sot_prev=0, transcribe=0, translate=0, no_speech=0, sot_lm=0)
        try:
            a = asr_with(m, "auto")
            a._run_whisper(m, AUDIO, a._cfg, True, None)
        finally:
            T.Tokenizer = T0
        check(f"A5 自動偵測聽到 {heard}（真的 transcribe()）：限制 {want}、只編碼一次", m.used == [(want, 1.15)] and m.calls == 1, (m.used, m.calls))

    m = FakeModel(texts={0: TH_LOOP, 3: TH_OK})
    a = asr_with(m, "th")
    a.want_words = True
    out, _lang = a.transcribe(AUDIO, True, voiced_s=2.0)
    check("A6 放寬後卡在重複 → 照原本的限制重寫，用那一次的字", m.used == [0, 3] and out == TH_OK, (m.used, out))
    m = FakeModel(texts={0: TH_LOOP, 3: TH_OK})
    a = asr_with(m, "th")
    a.transcribe(AUDIO, False)
    check("A7 重寫時每個詞的時間也換成那一次的（導讀不會對錯字）", a.last_words and [w[0] for w in a.last_words] == [TH_OK], a.last_words)
    for text in ("โอ้" + "ว" * 20, "ว้าว ว้าว ว้าว ว้าว", "اوه اوه اوه اوه اوه"):
        m = FakeModel(texts={0: text, 3: ""})
        out, _lang = asr_with(m, "th").transcribe(AUDIO, True, voiced_s=0.0)
        check(f"A7b 動物叫聲、警笛寫成的短重複（{text[:9]}…）→ 也照原本的限制重寫", m.used == [0, 3] and out == "", (m.used, out))
    check("A7c 真的會講的連說兩三次不算", not vad_asr.looks_looped("ใช่ ใช่ ใช่ เราจะส่งพรุ่งนี้") and not vad_asr.looks_looped("نعم نعم سنرسلها غدا"))
    m = FakeModel(texts={0: TH_LONG})
    out, _lang = asr_with(m, "th").transcribe(AUDIO, True, voiced_s=2.0)
    check("A8 正常的長句不會被當成重複再跑一次", m.used == [0] and out == TH_LONG, m.used)
    m = FakeModel(heard="th")
    m_no_opts = types.SimpleNamespace(transcribe=lambda _a, **k: (iter([seg(TH_OK)]), types.SimpleNamespace(language="th")))
    out, _lang = asr_with(m_no_opts, "auto").transcribe(AUDIO, True, voiced_s=2.0)
    check("A9 引擎沒有回傳設定（內顯辨識）→ 照舊，不出錯", out == TH_OK, out)


def section_b():
    print("[B] 卡在重複的判斷")
    raw = TH_LONG.encode("utf-8")
    old = len(raw) / len(zlib.compress(raw))
    check("B1 這句正常的泰文以前會被整句丟掉（舊算法超過 2.4）", old > 2.4, round(old, 2))
    check("B2 現在不會", whisper_cpp.compression_ratio(TH_LONG) < vad_asr.LOOP_RATIO, whisper_cpp.compression_ratio(TH_LONG))
    check("B3 真的卡在重複還是抓得到", whisper_cpp.compression_ratio(TH_LOOP) > 2.4 and vad_asr.looks_looped(TH_LOOP), whisper_cpp.compression_ratio(TH_LOOP))
    for text in ("Please confirm the schedule before Friday, please.", "請在週五前確認出貨時程。" * 3, "曲 曲 曲 曲 曲 曲 曲 曲", "ご確認をお願いします。", "다음 주에 다시 확인하겠습니다."):
        b = text.encode("utf-8")
        check(f"B4 中英日韓的數字不變：{text[:12]}", whisper_cpp.compression_ratio(text) == len(b) / len(zlib.compress(b)))
    segs = [{"text": TH_LONG, "compression_ratio": old}]
    check("B5 雲端辨識：泰文長句不算卡在重複（服務端給的數字也是用位元組算的）", vad_asr.cloud_prompt_trouble(TH_LONG, segs, [], None) == "", vad_asr.cloud_prompt_trouble(TH_LONG, segs, [], None))
    check("B6 雲端辨識：真的重複還是算", vad_asr.cloud_prompt_trouble(TH_LOOP, [], [], None) == "loop")
    check("B7 雲端辨識：其他語言照舊看服務端的數字", vad_asr.cloud_prompt_trouble("Please confirm the schedule.", [{"compression_ratio": 3.0}], [], None) == "loop")


def section_c():
    print("[C] 沒有句尾標點不算沒講完")
    check("C1 泰文沒有標點 → 不多等", not half_sentence.unfinished("การประชุมวันนี้จะพูดถึงกำหนดการส่งสินค้า"))
    check("C2 泰文最後是逗號 → 還沒講完", half_sentence.unfinished("การประชุมวันนี้,"))
    check("C3 英文沒有標點照舊多等", half_sentence.unfinished("We will ship the samples next"))
    check("C4 俄文、越南文照舊", half_sentence.unfinished("Мы отправим образцы на следующей") and half_sentence.unfinished("Chúng tôi sẽ gửi mẫu vào tuần"))
    check("C5 中文照舊不多等", not half_sentence.unfinished("我們下週寄出樣品"))


def main() -> int:
    section_a()
    section_b()
    section_c()
    print(f"passed {PASSES}, failed {len(FAILS)}")
    print("ALL_THAI_ASR_PASSED" if not FAILS else "FAILED")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
