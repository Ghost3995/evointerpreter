"""v3.19 字幕出現「1, 2, 3, … 42, 44, 44.」，譯文更糟（「23, 223, 23, 232…」一直重複）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_counting_halluc.py
- 原文：Whisper 在音樂／靜音時會「數數」（實際看過一句被標成韓文的「1, 2, … 20, 18.」）。
  過濾規則：整句八成以上是數字、至少 10 個，而且 ≥ 30 個或比語音秒數講得出來的還多（每秒 > 3 個）。
  真人測麥克風「1, 2, 3 … 10, test test check」、數兩輪 1…10 要留著（實際逐字稿有 13 句這種）。
- 譯文：純數字不送翻譯（原樣顯示）；任何引擎的譯文陷入重複迴圈（同一段數字／中文一直重複、原文沒有）→ 從迴圈起點截掉。
  原文自己重複的（No, no, no…）照原文次數放行；英文 the/a 這種常見字不算。
"""
from __future__ import annotations

import sys
import threading
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import translator as tr_mod  # noqa: E402
from app import vad_asr  # noqa: E402

ok = True

# 原文與譯文
SRC = ("1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, "
       "31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 44, 44.")
LOOPED = ("1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 23, 25, 223, 23, 223, "
          "25, 23, 23, 223, 23, 223, 23, 232, 23, 23, 23, 23, 23, 232, 23, 23, 23, 232 32、33、34、35、36、37、38、39、40、"
          "41、42、44、44。")


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    ok &= bool(cond)


def section_asr():
    print("[ASR 數數幻覺]")
    H = getattr(vad_asr, "_is_hallucination")
    check("截圖那句（1…44, 44.）丟掉", H(SRC, 20.0, -0.3, voiced_s=9.0))
    check("不知道語音秒數也丟（interim）", H(SRC, 20.0, -0.3))
    check("2026-11-30 那句「1 … 20, 18.」語音只有 3 秒 → 丟掉",
          H("1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 18.", 9.0, -0.4, voiced_s=3.0))
    check("真人數兩輪 1…10（20 個、說了 8 秒）留著",
          not H("One, two, three, four, five, six, seven, eight, nine, ten. One, two, three, four, five, six, seven, eight, "
                "nine, ten.", 9.0, -0.3, voiced_s=8.0))
    check("不知道秒數時，數兩輪 1…10 也留著（只丟 30 個以上）",
          not H("1, 2, 3, 4, 5, 6, 7, 8, 9, 10. 1, 2, 3, 4, 5, 6, 7, 8, 9, 10.", 9.0, -0.3))
    check("1 秒內數到 12 → 講不出來 → 丟掉", H("1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12.", 3.0, -0.3, voiced_s=1.0))
    check("英文數字一樣抓（one two three…）",
          H("One, two, three, four, five, six, seven, eight, nine, ten, eleven, twelve.", 2.0, -0.3, voiced_s=1.5))
    # 真人測麥克風要留著
    check("測麥克風「1…10. 1…10, test check」留著",
          not H("1, 2, 3, 4 5 6 7 8 9 10. 1,2,3,4,5,6,7,8,9,10. 1-2,1 to test, 1-to test, check,check,check", 10.0, -0.3, voiced_s=8.0))
    check("慢慢數到 10 留著", not H("1, 2, 3, 4, 5, 6, 7, 8, 9, 10.", 6.0, -0.3, voiced_s=5.0))
    check("一般帶數字的句子留著", not H("We shipped 300 units in Q3 and 450 in Q4, about 20 percent more than 2025.", 5.0, -0.3, voiced_s=4.5))
    check("報電話號碼（數字少於 10 個）留著", not H("Call me at 0912 345 678.", 2.0, -0.3, voiced_s=1.8))


def section_mt():
    print("[譯文：純數字不送、重複迴圈截掉]")
    no = getattr(tr_mod, "numbers_only", None)
    trim = getattr(tr_mod, "trim_repetition_loop", None)
    check("有 numbers_only / trim_repetition_loop", no is not None and trim is not None)
    if no is None or trim is None:
        return
    check("截圖原文是純數字", no(SRC))
    check("「2026.」是純數字", no("2026."))
    check("「Q3 2026」不是", not no("Q3 2026"))
    check("空字串不是", not no("  "))
    got = trim(LOOPED, "")
    check("截圖譯文截在迴圈起點（…24, 25）", got == "1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25", got)
    zh_loop = "我們下週再討論，" + "這個問題、" * 9 + "好的。"
    got = trim(zh_loop, "We'll discuss it next week.")
    check("中文小段一直重複也截", got.startswith("我們下週再討論，這個問題") and got.count("這個問題") <= 1, got)
    keep = "不、不、不、不、不、不，我不去。"
    check("原文自己重複（No ×6）照放", trim(keep, "No, no, no, no, no, no, I won't go.") == keep)
    normal = "我們在 2025 年、2026 年、2027 年都有計畫，第一季、第二季、第三季、第四季都要交貨。"
    check("正常長句不動", trim(normal, "We have plans in 2025, 2026 and 2027, with deliveries in Q1, Q2, Q3 and Q4.") == normal)
    en = "The team said the test, the report, the sample and the plan are all on the list for the review."
    check("英文 the 重複不算迴圈", trim(en, "團隊說測試、報告、樣品和計畫都在審查清單上。") == en)


class _FakeTranslator(tr_mod.LiveTranslator):
    """只測 translate() 外層：引擎換成假的，記錄有沒有被叫到。"""

    def __init__(self, engine_out: str) -> None:  # noqa: D107 — 不跑真正的初始化（不載模型、不連網）
        self._abort_flag = threading.Event()
        self._lock = threading.RLock()
        self._context = deque(maxlen=4)
        self.calls = 0
        self._engine_out = engine_out

    def _translate_engine(self, text, detected_lang="auto", is_interim=False):
        self.calls += 1
        return self._engine_out


def section_wrapper():
    print("[Translator.translate 接線]")
    t = _FakeTranslator(LOOPED)
    out = t.translate(SRC, "en")
    check("純數字原文不送引擎、原樣顯示", t.calls == 0 and out == SRC, (t.calls, out[:80]))
    t = _FakeTranslator(LOOPED)
    out = t.translate("Count with me: " + SRC, "en")
    check("引擎譯文迴圈被截掉", t.calls == 1 and "223" not in out and out.endswith("25"), out[-80:])
    t = _FakeTranslator("黑洞是太空中的物理實體。")
    out = t.translate("A black hole is a physical object in space.", "en")
    check("一般句子照常", out == "黑洞是太空中的物理實體。", out)


def main():
    section_asr()
    section_mt()
    section_wrapper()
    print("ALL_COUNTING_HALLUC_PASSED" if ok else "SOME_COUNTING_HALLUC_FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
