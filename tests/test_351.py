"""v3.51 回歸測試：半句（藍圖 3.51 做法 A：停頓夠了但辨識到的字還沒講完 → 多等一下才定稿，又開口就接成同一句）。

A 看字判斷「還沒講完」（half_sentence.unfinished）：英文沒句尾標點、或停在連接詞／介系詞／冠詞上（Whisper 有時半句也加句號）；
  中文只看逗號和明顯接下去的字，沒有標點的中文不算（不然每句都多等）
B 切句：hold_check 說還沒講完 → 多等 half_hold_ms；這段時間又開口＝同一句；沒開口照樣定稿（只晚 half_hold_ms）；
  講完了、關掉（0）、判斷出錯 → 跟 3.50 一樣
C 管線：App 預設打開（HALF_HOLD_MS），兩個切句器都接上；判斷用句尾預先辨識的結果，沒有就用最新的暫時結果
D 量測工具：chrF、配對 bootstrap、兩種切法

全部不用螢幕、不用真的辨識。執行：.\\.venv\\Scripts\\python.exe tests\\test_351.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import numpy as np  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    if cond:
        print(f"  PASS  {name}")
    else:
        OK = False
        print(f"  FAIL  {name}  -> {str(detail)[:500]}")
    return bool(cond)


def section_a():
    print("[A] 看字判斷這句講完了沒")
    try:
        from app.half_sentence import unfinished
    except Exception as exc:  # noqa: BLE001
        check("有 app.half_sentence.unfinished", False, exc)
        return
    yes = ["We will ship it next", "So the budget is", "Let me check with the", "and then we go to the.",
           "because of the.", "Okay, right, we're gonna practice with the pens,", "我們下週出貨，", "我覺得這個的",
           "所以我們要", "the price is 25"]
    no = ["We will ship it next week.", "Is that right?", "Thank you.", "I think so.", "We can.", "我們下週出貨",
          "好的。", "", "...", "Okay!", "這樣可以嗎？", "「好」"]
    bad_yes = [t for t in yes if not unfinished(t)]
    bad_no = [t for t in no if unfinished(t)]
    check("沒講完的（沒句尾、停在 the/to/because…、逗號、中文的「的」「要」）", not bad_yes, bad_yes)
    check("講完的、中文沒標點、空字串、只有標點 → 不多等", not bad_no, bad_no)


class FakeVad:
    def __init__(self, probs):
        self.probs = list(probs)

    def prob(self, _frame):
        return self.probs.pop(0) if self.probs else 0.0


def run_seg(pattern, hold_ms, check_fn):
    from app.config import AppConfig
    from app.vad_asr import UtteranceSegmenter

    cfg = AppConfig(enable_speaker_diarization=False, speaker_change_split=False, asr_provider="local_whisper")
    seg = UtteranceSegmenter(cfg)
    seg._vad = FakeVad(pattern)
    if hasattr(seg, "half_hold_ms"):
        seg.half_hold_ms = hold_ms
        seg.hold_check = check_fn
    rng = np.random.default_rng(5)
    fins = []
    for i in range(len(pattern)):
        for e in seg.push_frame(rng.standard_normal(512).astype(np.float32) * 0.1, ts=1000.0 + i * 0.032):
            if e.is_final and not getattr(e, "speculative", False):
                fins.append(e)
    return seg, fins


def section_b():
    print("[B] 切句：還沒講完就多等一下")
    # 講 1.3 秒 → 停 0.9 秒（比定稿的 0.75 秒長、比 0.75＋0.4 秒短）→ 再講 1 秒 → 停 2 秒
    pat = [0.9] * 40 + [0.0] * 28 + [0.9] * 30 + [0.0] * 62
    seg, fins = run_seg(pat, 400, lambda uid: True)
    check("沒講完、停頓中又開口 → 接成同一句（一個定稿）", len(fins) == 1, len(fins))
    check("記下多等過兩次（句中、句尾）、接回來一次", getattr(seg, "holds", None) == 2 and getattr(seg, "hold_joins", None) == 1,
          (getattr(seg, "holds", None), getattr(seg, "hold_joins", None)))
    check("接成的那句音訊包含後半句（長度 > 2.2 秒）", fins and len(fins[0].audio) / 16000 > 2.2,
          fins and len(fins[0].audio) / 16000)
    _s, fins_done = run_seg(pat, 400, lambda uid: False)
    check("講完了（判斷說講完）→ 照 0.75 秒定稿，兩句", len(fins_done) == 2, len(fins_done))
    _s, fins_off = run_seg(pat, 0, lambda uid: True)
    check("關掉（0 毫秒）→ 跟 3.50 一樣兩句", len(fins_off) == 2, len(fins_off))

    def boom(uid):
        raise RuntimeError("x")

    _s, fins_err = run_seg(pat, 400, boom)
    check("判斷出錯 → 照原本的時間定稿（不會卡住）", len(fins_err) == 2, len(fins_err))
    # 沒講完但之後沒人講話：只晚 0.4 秒定稿
    pat2 = [0.9] * 40 + [0.0] * 80
    _s, f_hold = run_seg(pat2, 400, lambda uid: True)
    _s, f_plain = run_seg(pat2, 400, lambda uid: False)
    gap_hold = f_hold and (f_hold[0].t_end - f_hold[0].t_voice_end)
    gap_plain = f_plain and (f_plain[0].t_end - f_plain[0].t_voice_end)
    check("沒人接著講 → 照樣定稿，只多等 0.4 秒左右",
          len(f_hold) == 1 and len(f_plain) == 1 and 0.33 <= gap_hold - gap_plain <= 0.45, (gap_hold, gap_plain))
    # 停頓夠長（超過 0.75＋0.4 秒）→ 還是兩句
    pat3 = [0.9] * 40 + [0.0] * 40 + [0.9] * 30 + [0.0] * 62
    _s, f3 = run_seg(pat3, 400, lambda uid: True)
    check("停超過 1.15 秒才又開口 → 兩句（不會無限等）", len(f3) == 2, len(f3))
    ids = []
    _s, _f = run_seg(pat, 400, lambda uid: ids.append(uid) or True)
    check("判斷拿到的是這一句的編號", ids and len(set(ids)) == 1, ids[:5])


def section_c():
    print("[C] 管線：預設打開、用最新的字判斷")
    import app.pipeline as pl
    from app.config import AppConfig

    hold = getattr(pl, "HALF_HOLD_MS", None)
    check("App 預設多等 400 毫秒（量過：整句翻譯 chrF +2、盲評 40:2；多等不超過 0.5 秒）", hold == 400, hold)
    cfg = AppConfig(asr_provider="local_whisper", source_language="en", target_language="zh-TW")
    pipe = pl.TranslationPipeline(cfg)
    try:
        segs = [pipe._segmenter, pipe._mic_segmenter]
        check("一般與雙向的麥克風切句器都接上", all(getattr(s, "half_hold_ms", 0) == hold and callable(getattr(s, "hold_check", None))
                                                for s in segs), [getattr(s, "half_hold_ms", None) for s in segs])
        if not hasattr(pipe, "_utt_unfinished"):
            check("pipeline._utt_unfinished", False)
            return
        pipe._last_interim_text[7] = "so we will go to the"
        check("沒有預先辨識 → 看最新的暫時結果（沒講完）", pipe._utt_unfinished(7) is True)
        pipe._spec[7] = (1000, "So we will go to the market.", "en", cfg)
        check("有句尾預先辨識的結果 → 用它（講完了）", pipe._utt_unfinished(7) is False)
        check("什麼字都還沒有 → 不多等", pipe._utt_unfinished(99) is False)
    finally:
        try:
            pipe.shutdown()
        except Exception:  # noqa: BLE001
            pass


def section_d():
    print("[D] 量測工具：chrF、bootstrap、切法")
    try:
        import half_sentence_bench as hb
    except Exception as exc:  # noqa: BLE001
        check("有 tools/half_sentence_bench.py", False, exc)
        return
    s = hb.chrf_from([hb.chrf_stats("我們下週出貨", "我們下週出貨")])
    s2 = hb.chrf_from([hb.chrf_stats("我們下周出貨了", "我們下週出貨")])
    check("chrF：完全一樣 100、差一點比較低", abs(s - 100) < 1e-6 and 0 < s2 < 100, (s, s2))
    good = [hb.chrf_stats("今天天氣很好", "今天天氣很好")] * 20
    bad = [hb.chrf_stats("今天天汽不錯", "今天天氣很好")] * 20
    d, lo, hi = hb.paired_bootstrap(bad, good, n=200)
    check("配對 bootstrap：好的比較好 → 差與信賴區間都大於 0", d > 0 and lo > 0 and hi >= lo, (d, lo, hi))
    c = hb.split_comma("When the rain finally stopped after three long days, the children ran outside to play together.")
    check("逗號切法：切在靠近中間的逗號後面", c and c[0].endswith("days,"), c)
    m = hb.split_mid("The committee will review every proposal before the end of the month and announce the winners publicly.")
    check("中間切法：兩半都有 3 成以上的字", m and min(len(m[0].split()), len(m[1].split())) >= 5, m)
    check("接回兩半：英數之間留空格", hb.join_zh("型號 ZPH", "520 已出貨") == "型號 ZPH 520 已出貨")


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    print("ALL_V351_PASSED" if OK else "SOME_V351_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
