"""v3.51 半句：辨識到的字看起來「這句還沒講完」嗎？（藍圖 3.51 做法 A：還沒講完就多等一下才定稿）

只看字面，不猜意思：
- 英文等拉丁字母：最後沒有句尾標點（. ! ? …），或最後是逗號、冒號、連接詞、介系詞、冠詞（and / the / to / because…，
  Whisper 有時在半句後面也加句號，所以這些字結尾的照樣算沒講完）。
- 中文：最後是逗號、頓號，或明顯接下去的字（的、和、但是、因為、然後…）。中文辨識常常整句都沒有標點，
  沒有標點的中文不算「沒講完」（不然每一句都要多等）。
- 日文、韓文、泰文、阿拉伯文：只看逗號（v4.0.11：泰文、阿拉伯文的辨識結果幾乎沒有句尾標點）。
- 空字串、只有標點：不算。
"""
from __future__ import annotations

import re

SENT_END = "。．.!?！？…‼⁇؟۔"
_CLOSERS = "\"'”’」』）)]】》>"
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯豈-﫿]")
# 辨識出來幾乎不帶句尾標點的文字（泰文、阿拉伯文）：沒標點不代表沒講完，跟中文一樣不多等。
# 實測 large-v3-turbo：泰文 39 句 0 句有句尾標點，以前每一句都白等 HALF_HOLD_MS。
_NO_PUNCT = re.compile(r"[\u0E00-\u0E7F\u0600-\u06FF\u0750-\u077F]")
_LATIN_WORD = re.compile(r"[A-Za-z']+")
DANGLING_EN = frozenset("""
a an the and or but because if when while whereas although though unless than which whose
to of in on at for with from by into onto between through during without within across against
we i they he she my our your their his its
um uh er
""".split())  # 句尾也常出現的字（you、it、that、so、too、is、can…）不放
DANGLING_ZH = ("的", "和", "跟", "與", "或", "或者", "但", "但是", "可是", "不過", "因為", "所以", "然後", "而且", "如果",
               "就是", "還有", "以及", "在", "把", "被", "對", "給", "讓", "要", "會", "是", "從", "向", "比", "像", "等於")
_COMMAS = ",，、;；:：-–—،؛"


def unfinished(text: str) -> bool:
    t = (text or "").strip()
    while t and t[-1] in _CLOSERS:
        t = t[:-1].rstrip()
    if not t or not re.search(r"\w", t):
        return False
    last = t[-1]
    if last in _COMMAS:
        return True
    cjk_tail = bool(_CJK.match(last))
    if cjk_tail:
        if any(t.endswith(w) for w in DANGLING_ZH) and len(t) > 2:
            return True
        return False  # 中日韓沒有標點：看不出來，不多等
    if _NO_PUNCT.match(last):
        return False
    words = _LATIN_WORD.findall(t)
    if not words:
        return last not in SENT_END and not last.isdigit()
    tail = words[-1].lower()
    if tail in DANGLING_EN:
        return True  # 「…because.」：Whisper 在半句後面也常加句號
    return last not in SENT_END
