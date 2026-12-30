"""v3.30 回歸測試：內顯語音辨識引擎補上每個詞的時間（原文顏色導讀 U19 在內顯上也對得準）。

3.29 的內顯引擎沒有每個詞的時間，導讀只能照說話速度前進（U18）。3.30 打開 whisper.cpp 的 DTW 對齊
（跟 faster-whisper 的 word_timestamps 同一種算法）。實測 t_dtw 是「這個符號講完」的時間，不是開始。

A 規則：符號 → 詞（英文併詞、中文一個字拆成幾個符號、時間不對就不給）、哪些模型開得了、結構對不對得上
B App 的辨識流程（假的引擎）：只有暫時結果、而且導讀開著才帶詞時間；引擎沒給就是 None（U18）
C 這台真的內顯：SAPI 念句子當標準答案量誤差、每次結果一樣、定稿與 3.29 一樣、small、關掉的模型、記憶體
"""
from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import numpy as np  # noqa: E402

import app.config as cfg_mod  # noqa: E402

REAL_PACKS = cfg_mod.OFFLINE_MODELS_DIR
_TMP = Path(tempfile.mkdtemp(prefix="tlt_330_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

from app import igpu_asr as ig  # noqa: E402
from app import vad_asr as va  # noqa: E402
from app import whisper_cpp as wc  # noqa: E402
from app.config import AppConfig  # noqa: E402

ig.MARKER_PATH = _TMP / "igpu_asr.loading"  # 測試絕不碰真的當機記號
FAILS: list = []
SKIPPED: list = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:500]}"), flush=True)
    if not cond:
        FAILS.append(name)


def flat(words):
    return [(w.word, round(w.start, 2), round(w.end, 2)) for w in words]


# ------------------------------------------------------------------ A
def section_rules():
    print("A. 規則：符號 → 詞")
    en = [(b" Good", 22), (b" morning", 56), (b" every", 100), (b"one", 140), (b",", 148), (b" the", 168)]
    check("英文：空格開頭才是新的詞，標點與後半截併進前一個詞；開始＝前一個符號講完",
          flat(wc.words_from_tokens(en, "en")) == [(" Good", 0.0, 0.22), (" morning", 0.22, 0.56), (" everyone,", 0.56, 1.48), (" the", 1.48, 1.68)],
          flat(wc.words_from_tokens(en, "en")))
    zao = "早".encode("utf-8")
    zh = [("大".encode(), 30), ("家".encode(), 52), (zao[:2], 60), (zao[2:], 78), ("安".encode(), 110), ("，".encode(), 112)]
    got = flat(wc.words_from_tokens(zh, "zh"))
    check("中文：一個字算一個詞；拆成兩個符號的字湊齊才算，時間從第一個符號算到最後一個",
          got == [("大", 0.0, 0.3), ("家", 0.3, 0.52), ("早", 0.52, 0.78), ("安", 0.78, 1.1), ("，", 1.1, 1.12)], got)
    check("中文夾英文：照中文的規則一段一個詞（跟 faster-whisper 一樣）",
          [w.word for w in wc.words_from_tokens([("用".encode(), 10), (b" Kub", 30), (b"ernetes", 60)], "zh")] == ["用", " Kub", "ernetes"])
    check("第二段從上一段講完的時間接著算", flat(wc.words_from_tokens([(b" next", 250)], "en", 200)) == [(" next", 2.0, 2.5)])
    check("時間沒算出來（-1）→ 不給", wc.words_from_tokens([(b" a", 10), (b" b", -1)], "en") == [])
    check("時間往回走 → 不給", wc.words_from_tokens([(b" a", 50), (b" b", 40)], "en") == []
          and wc.words_from_tokens([(b" a", 50)], "en", 80) == [])
    check("沒有符號 → 空的", wc.words_from_tokens([], "en") == [])
    tail = wc.words_from_tokens([(b" ok", 10), (zao[:1], 20)], "zh")
    check("最後一個字的位元組沒湊齊 → 那個字不給，前面的照給", [w.word for w in tail] == [" ok"], flat(tail))
    check("同一個時間的兩個詞（講很快）可以", len(wc.words_from_tokens([(b" a", 10), (b" b", 10)], "en")) == 2)
    check("哪些模型開得了：base、small 有寫死的注意力頭",
          (wc.dtw_preset_for("ggml-base-q5_1.bin"), wc.dtw_preset_for("ggml-small-q5_1.bin"), wc.dtw_preset_for("ggml-tiny.bin"),
           wc.dtw_preset_for("ggml-medium-q5_0.bin")) == (6, 8, 4, 10))
    check("認不出大小、只有英文的模型、不是 ggml 檔 → 不開",
          (wc.dtw_preset_for("ggml-large-v3-turbo-q5_0.bin"), wc.dtw_preset_for("ggml-base.en.bin"), wc.dtw_preset_for("model.bin"),
           wc.dtw_preset_for("ggml-whatever.bin")) == (0, 0, 0, 0))
    check("模型放在有「base」字樣的資料夾不會被誤判", wc.dtw_preset_for(r"C:\base\ggml-large-v3.bin") == 0)
    good = wc._CtxParams(True, True, 0, False, 0, -1, 0, None, wc.DTW_MEM_DEFAULT)
    check("預設值對得上 → 可以開", wc.ctx_layout_problem(good) == "")
    for name, bad in (("dtw_n_top", wc._CtxParams(True, True, 0, False, 0, 0, 0, None, wc.DTW_MEM_DEFAULT)),
                      ("記憶體大小", wc._CtxParams(True, True, 0, False, 0, -1, 0, None, 1234)),
                      ("預設就開著", wc._CtxParams(True, True, 0, True, 0, -1, 0, None, wc.DTW_MEM_DEFAULT))):
        check(f"預設值對不上（{name}）→ 講出來，不開", wc.ctx_layout_problem(bad) != "")
    import ctypes

    check("結構大小：context 參數 48 位元組、符號資料 56 位元組（whisper.h f24588a，Win64）",
          (ctypes.sizeof(wc._CtxParams), ctypes.sizeof(wc._TokenData)) == (48, 56), (ctypes.sizeof(wc._CtxParams), ctypes.sizeof(wc._TokenData)))
    check("t_dtw 在符號資料的第 40 個位元組", wc._TokenData.t_dtw.offset == 40 and wc._CtxParams.dtw_mem_size.offset == 40)


# ------------------------------------------------------------------ B
class FakeModel:
    """假的內顯引擎：記下每次被要求的 word_timestamps。"""

    def __init__(self, give_words=True):
        self.asked: list = []
        self.give = give_words

    def transcribe(self, audio, word_timestamps=False, **_k):
        self.asked.append(bool(word_timestamps))
        seg = wc.Segment(" Good morning everyone", -0.2, 0.01)
        if word_timestamps and self.give:
            seg.words = [wc.Word(" Good", 0.0, 0.22), wc.Word(" morning", 0.22, 0.56), wc.Word(" everyone", 0.56, 1.4)]
        return [seg], wc.Info("en")

    def detect_language(self, _a):
        return "en", 1.0, [("en", 1.0)]

    def close(self):
        pass


def section_flow():
    print("B. App 的辨識流程（假的引擎）")
    saved = ig.load_model
    box = {"model": FakeModel()}
    ig.load_model = lambda *_a, **_k: (box["model"], "內顯 Vulkan（AMD Radeon(TM) Graphics，base）")
    try:
        audio = np.zeros(2 * 16000, np.float32)
        asr = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model="base", whisper_device="igpu", source_language="en"),
                            lambda *_: None)
        asr.transcribe(audio, is_final=False)
        check("導讀沒開：不要求詞時間，last_words 是 None", box["model"].asked[-1:] == [False] and asr.last_words is None, box["model"].asked)
        asr.want_words = True
        text, _ = asr.transcribe(audio, is_final=False)
        check("導讀開著的暫時結果：要求詞時間，並且帶回來", box["model"].asked[-1:] == [True]
              and asr.last_words == [(" Good", 0.0, 0.22), (" morning", 0.22, 0.56), (" everyone", 0.56, 1.4)], asr.last_words)
        check("文字不受影響", text == "Good morning everyone", text)
        asr.transcribe(audio, is_final=True, voiced_s=2.0)
        check("定稿不要求詞時間（導讀只用暫時結果的）", box["model"].asked[-1:] == [False] and asr.last_words is None, box["model"].asked)
        box["model"] = FakeModel(give_words=False)
        asr2 = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model="base", whisper_device="igpu", source_language="en"),
                             lambda *_: None)
        asr2.want_words = True
        text2, _ = asr2.transcribe(audio, is_final=False)
        check("引擎沒給詞時間（模型開不了 DTW）→ last_words 是 None、字照出（導讀退回照速度前進，U18）",
              asr2.last_words is None and text2 == "Good morning everyone", (asr2.last_words, text2))
    finally:
        ig.load_model = saved


# ------------------------------------------------------------------ C
def _rss_mb() -> float:
    import psutil

    return psutil.Process().memory_info().rss / 1e6


def section_real():
    print("C. 這台真的內顯（真的 DLL、真的顯示卡）")
    pack = ig.IgpuPack(REAL_PACKS, ig.PACK_ID)
    if not pack.is_installed():
        SKIPPED.append("C：這台沒有裝內顯加速包（開發環境的 offline_models/asr_igpu），真的詞時間沒有跑到")
        print("  SKIP  這台沒有裝內顯加速包")
        return
    res = ig.probe(pack.runtime_dir, pack.model_path)
    if not res.get("ok"):
        SKIPPED.append(f"C：內顯試跑沒有過（{res.get('kind')}），真的詞時間沒有跑到")
        print("  SKIP  這台沒有可用的內顯")
        return
    from tools import guide_align_bench as gab

    try:
        sents = [gab.synth(_TMP, i, voice, text) + (lang, text) for i, (lang, voice, text) in enumerate(gab.SENTENCES)]
    except Exception as exc:  # noqa: BLE001
        SKIPPED.append(f"C：這台沒有 Windows 內建語音（{type(exc).__name__}），真的詞時間沒有跑到")
        print("  SKIP  沒有 Windows 內建語音")
        return

    def mk(lang, model="base"):
        cfg = AppConfig(asr_provider="local_whisper", whisper_model=model, whisper_device="igpu", whisper_compute_type="int8",
                        source_language=lang, target_language="zh-TW")
        cfg.glossary = {}
        asr = va.WhisperASR(cfg, lambda *_: None)
        asr.warmup()
        return asr

    errs, per_lang = [], {"en": [], "zh": []}
    cost = {True: [], False: []}
    texts_ok = []
    asrs = {lang: mk(lang) for lang in ("en", "zh")}
    m = asrs["en"]._model
    check("App 載入的內顯模型有開每個詞的時間", asrs["en"].backend_label.startswith("內顯") and getattr(m, "word_times", False) is True,
          (asrs["en"].backend_label, getattr(m, "word_times", None)))
    for audio, marks, lang, text in sents:
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        asr = asrs[lang]
        n = int(len(audio) / 16000 / gab.INTERIM_S)
        for k in range(1, n + 1):
            cut = int(k * gab.INTERIM_S * 16000)
            seg = audio[:cut]
            asr.want_words = False
            t0 = time.perf_counter()
            plain, _ = asr.transcribe(seg, is_final=False)
            cost[False].append(time.perf_counter() - t0)
            asr.want_words = True
            t0 = time.perf_counter()
            with_words, _ = asr.transcribe(seg, is_final=False)
            cost[True].append(time.perf_counter() - t0)
            words = asr.last_words or []
            if with_words:
                joined = "".join(w for w, _a, _b in words).strip()
                texts_ok.append((plain == with_words, joined.replace(" ", "") == with_words.replace(" ", ""),
                                 all(b >= a for _w, a, b in words) and all(words[i][1] <= words[i + 1][1] for i in range(len(words) - 1)),
                                 bool(words) and words[-1][2] <= cut / 16000 + 0.3, "\ufffd" not in joined))
            e = gab.compare(lang, text, marks, [w for w in words if w[1] < cut / 16000 - gab.TAIL_GUARD_S])
            errs += e
            per_lang[lang] += e
    a = sorted(abs(x) * 1000 for x in errs)
    med, p90 = statistics.median(a), a[int(0.9 * (len(a) - 1))]
    print(f"        比對 {len(a)} 個詞：誤差中位 {med:.0f} 毫秒、九成 {p90:.0f} 毫秒；"
          f"每次暫時辨識中位 {statistics.median(cost[False]) * 1000:.0f} → {statistics.median(cost[True]) * 1000:.0f} 毫秒")
    check("比得到的詞夠多（4 句、每 0.6 秒一次暫時結果）", len(a) >= 300, len(a))
    check("詞開始時間的誤差：中位 100 毫秒內、九成 250 毫秒內（實測 57／125；faster-whisper CPU base 75／140）", med <= 100 and p90 <= 250, (med, p90))
    for lang, e in per_lang.items():
        am = statistics.median(abs(x) * 1000 for x in e) if e else 999
        check(f"{'英文' if lang == 'en' else '中文'}自己看也在 120 毫秒內", am <= 120, am)
    check("要不要詞時間，辨識出來的字一樣", all(t[0] for t in texts_ok), sum(1 for t in texts_ok if not t[0]))
    check("詞接起來就是整句（沒有漏字、多字）", all(t[1] for t in texts_ok), sum(1 for t in texts_ok if not t[1]))
    check("時間只會往前（開始 ≤ 結束、一個接一個）", all(t[2] for t in texts_ok))
    check("最後一個詞的結束時間不超過聲音長度", all(t[3] for t in texts_ok), sum(1 for t in texts_ok if not t[3]))
    check("中文的字沒有被切壞（沒有亂碼）", all(t[4] for t in texts_ok))
    check("要詞時間不會比較慢（中位差 50 毫秒內）", statistics.median(cost[True]) - statistics.median(cost[False]) < 0.05,
          (statistics.median(cost[False]), statistics.median(cost[True])))

    # 同一段聲音每次的詞時間一樣（3.29 的決定性要保住）
    audio0, _marks0, lang0, _t0 = sents[0]
    audio0 = np.ascontiguousarray(audio0, dtype=np.float32)
    runs = []
    for _ in range(3):
        segs, _i = m.transcribe(audio0, language="en", word_timestamps=True)
        runs.append(tuple((w.word, w.start, w.end) for s in segs for w in (s.words or [])))
    check("同一段聲音連續 3 次：詞與時間一模一樣", len(set(runs)) == 1 and len(runs[0]) >= 10, [len(r) for r in runs])
    segs, _i = m.transcribe(audio0, language="en")
    check("沒有要求詞時間 → words 是 None", all(s.words is None for s in segs))
    zh_audio = np.ascontiguousarray(sents[2][0], dtype=np.float32)
    segs, _i = m.transcribe(zh_audio, language="zh", word_timestamps=True, initial_prompt="以下是繁體中文的會議內容。")
    zw = [w for s in segs for w in (s.words or [])]
    check("中文一個字一個詞（最長不超過 2 個字），而且有十個字以上", len(zw) >= 10 and max(len(w.word.strip()) for w in zw) <= 2,
          [w.word for w in zw][:12])

    # 關掉的模型、開不了的情況
    lib = wc.lib_for(pack.runtime_dir)
    dev = ig.pick_device(lib.devices())
    off = wc.WhisperCppModel(lib, pack.model_path, dev[0], threads=2, word_times=False)
    segs_off, _i = off.transcribe(audio0, language="en", word_timestamps=True)
    segs_on, _i = m.transcribe(audio0, language="en", word_timestamps=True)
    check("沒開 DTW 的模型：要求詞時間也只是 None，字照出", off.word_times is False and segs_off and all(s.words is None for s in segs_off))
    check("開不開 DTW，定稿的字一樣", "".join(s.text for s in segs_off) == "".join(s.text for s in segs_on),
          ("".join(s.text for s in segs_off), "".join(s.text for s in segs_on)))
    off.close()

    # 連續辨識記憶體不會一直長（DTW 每次配一塊工作記憶體）
    for _ in range(20):
        m.transcribe(audio0[: 3 * 16000], language="en", word_timestamps=True)
    r0 = _rss_mb()
    for _ in range(150):
        m.transcribe(audio0[: 3 * 16000], language="en", word_timestamps=True)
    grow = _rss_mb() - r0
    check("連續 150 次辨識，記憶體多不到 40 MB", grow < 40, grow)

    if ig.IgpuPack(REAL_PACKS, ig.SMALL_PACK_ID).is_installed():
        asr_s = mk("en", "small")
        asr_s.want_words = True
        ts, _ = asr_s.transcribe(audio0[: 4 * 16000], is_final=False)
        ws = asr_s.last_words or []
        e = gab.compare("en", sents[0][3], sents[0][1], [w for w in ws if w[1] < 4.0 - gab.TAIL_GUARD_S])
        ae = statistics.median(abs(x) * 1000 for x in e) if e else 999
        check("small 模型也有詞時間，誤差中位 150 毫秒內", "small" in asr_s.backend_label and len(ws) >= 5 and ae <= 150, (asr_s.backend_label, ae, ws[:4]))
        asr_s.close()
    else:
        SKIPPED.append("C：這台沒有裝 small 模型包，small 的詞時間沒有跑到")
    for asr in asrs.values():
        asr.close()


def main() -> int:
    section_rules()
    section_flow()
    section_real()
    for s in SKIPPED:
        print("SKIPPED:", s)
    if FAILS:
        print(f"FAILED {len(FAILS)}: {FAILS}")
        return 1
    print("ALL_V330_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
