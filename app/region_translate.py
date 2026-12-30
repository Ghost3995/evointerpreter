"""v3.50 框選翻譯：框住螢幕任一塊 → 本機 OCR → 分段 → 翻譯（純邏輯，不碰 Qt 視窗）。

使用情境（藍圖 3.50）：對方分享英文簡報、聊天或網頁，只能聽不能讀。按快捷鍵或工具列 🔍 框住那一塊，
旁邊顯示中文；框到的人名、術語可勾選加入詞彙表（`term_prep.extract` + `merge_glossary`）。

規則（保持）：
- 只在使用者按的時候擷取一次；畫面只在記憶體裡，不寫檔、不留（U15）。
- 只用本機 Windows OCR（`screen_ocr.OcrWorker`）；翻譯走使用者已設好的翻譯（`pipeline.translate_text`），雲端與否照設定。
- 記錄檔只寫次數、大小、耗時，不寫框到的文字。

量測（`tools/region_ocr_bench.py`，這台只有中文 OCR 引擎 zh-Hant-TW）：簡報英文字錯率見 HANDOFF；
中文引擎讀英文常把兩個字黏在一起（afterthe），`split_merged` 用常用英文字表拆回去；字太小時先放大再辨識（`upscale_factor`）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Sequence, Set, Tuple

from .screen_ocr import OcrLine

MIN_REGION_PX = 12  # 框太小（手滑點一下）不算
UPSCALE_BELOW_PX = 22  # 字高（中位數）小於這個值先放大再辨識
UPSCALE_MAX = 3.0
OCR_MAX_SIDE = 2600  # Windows.Media.Ocr 的 MaxImageDimension
BULLETS = "•·▪●◦‣∙-–—*>"

_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯豈-﫿]")
_LATIN_TOKEN = re.compile(r"^[A-Za-z]+$")
_SENT_END = re.compile(r"[.!?。！？:：;；]$")


def _is_cjk_char(ch: str) -> bool:
    return bool(_CJK.match(ch))


def join_words(words: Sequence[str]) -> str:
    """一行的字接起來：中日韓字之間不加空白，其他加一個空白。"""
    out = ""
    for w in words:
        if not w:
            continue
        if out and not (_is_cjk_char(out[-1]) and _is_cjk_char(w[0])):
            out += " "
        out += w
    return out


# 字表沒收的短字（字表只收 3 個字母以上）與月份、星期（字表只收小寫一般字）
SHORT_WORDS = set("""
a an as at be by do go he if in is it me my no of on or so to up us we am ok hi
and are but can did for get got had has her him his how its let may new not now
off old one our out own per put say see she the too two use was way who why yes yet you
january february march april may june july august september october november december
monday tuesday wednesday thursday friday saturday sunday items item
""".split())
_VOCAB: Optional[Set[str]] = None


def _vocab() -> Set[str]:
    global _VOCAB
    if _VOCAB is None:
        from .term_prep import common_words
        from .vocab_book import basic_words

        _VOCAB = set(common_words()) | basic_words() | SHORT_WORDS
    return _VOCAB


def _known(w: str, words: Set[str]) -> bool:
    from .term_prep import derivable

    return derivable(w.lower(), words)


def split_merged(token: str, words: Optional[Set[str]] = None) -> str:
    """中文 OCR 引擎讀英文時常把兩個字黏在一起（afterthe、ofthe）。
    只有整個字不在字表、而且能切成「兩個都在字表、各 ≥ 2 個字母」時才切；有多種切法取兩邊都最長的那個。"""
    if not _LATIN_TOKEN.match(token) or len(token) < 5:
        return token
    words = words if words is not None else _vocab()
    if _known(token, words):
        return token
    if token[0].isupper() and token[1:].islower():
        return token  # Bluetooth、Kubernetes：大寫開頭的單字多半是名字，不切
    best = None
    for i in range(2, len(token) - 1):
        a, b = token[:i], token[i:]
        if len(b) < 2:
            continue
        if _known(a, words) and _known(b, words):
            score = min(len(a), len(b))
            if best is None or score > best[0]:
                best = (score, a, b)
    if best is None:
        return token
    # 只切大小寫合理的：第二段不是大寫開頭以外的混合（afterThe 也可以）
    return f"{best[1]} {best[2]}"


# OCR 常見的形近字：0↔o、1↔l、l↔i、I↔l（中文引擎讀英文時特別多：t0、wh0、foiiow、ltems）
_CONFUSE = {"0": "o", "1": "l", "l": "i", "i": "l", "I": "l", "|": "l"}
CONFUSE_MAX_POS = 4


def fix_confusions(token: str, words: Optional[Set[str]] = None) -> str:
    """字表裡沒有、而且只要換掉 1–4 個形近字就變成字表裡的字 → 換掉。
    型號（ZPH520、ZP342：大寫字母＋數字）和純數字不動。"""
    if not token or token.isdigit() or not any(c.isalpha() for c in token):
        return token
    if any(c.isdigit() for c in token) and sum(c.isupper() for c in token) >= 2:
        return token
    if not re.match(r"^[A-Za-z01|]+$", token):
        return token
    words = words if words is not None else _vocab()
    low = token.lower()
    if not any(c.isdigit() or c == "|" for c in token) and _known(low, words):
        return token
    pos = [i for i, c in enumerate(token) if c in _CONFUSE]
    if not pos or len(pos) > CONFUSE_MAX_POS * 2:
        return token
    pos = pos[: CONFUSE_MAX_POS * 2]
    best = None
    for mask in range(1, 1 << len(pos)):
        if bin(mask).count("1") > CONFUSE_MAX_POS:
            continue
        chars = list(token)
        for k, i in enumerate(pos):
            if mask >> k & 1:
                chars[i] = _CONFUSE[token[i]]
        cand = "".join(chars)
        if _known(cand.lower(), words):
            n = bin(mask).count("1")
            if best is None or n < best[0]:
                best = (n, cand)
    if best is None:
        return token
    cand = best[1]
    if token[0].isupper() or (token[0] in "l1|" and best[1][0] == "i" and len(token) > 3 and token[1:].islower()):
        cand = cand[0].upper() + cand[1:]
    return cand


def fix_line_words(words: Sequence[str], vocab: Optional[Set[str]] = None) -> List[str]:
    out: List[str] = []
    for w in words:
        core = w.strip()
        m = re.match(r"^([\"'(\[]*)([A-Za-z01|]+)([\"').,;:!?\]]*)$", core)
        if m:
            fixed = split_merged(fix_confusions(m.group(2), vocab), vocab)
            out.append(m.group(1) + fixed + m.group(3))
        else:
            out.append(core)
    return out


@dataclass
class Paragraph:
    lines: List[str] = field(default_factory=list)
    top: int = 0

    @property
    def text(self) -> str:
        s = ""
        for ln in self.lines:
            if not s:
                s = ln
            elif s.endswith("-") and len(s) > 1 and s[-2].isalpha() and ln[:1].islower():
                s = s[:-1] + ln  # 斷行連字號：multi- line → multiline
            elif _is_cjk_char(s[-1]) and _is_cjk_char(ln[0]):
                s += ln
            else:
                s += " " + ln
        return s


def _strip_bullet(text: str) -> Tuple[bool, str]:
    t = text.lstrip()
    if t[:1] and t[0] in BULLETS and (len(t) == 1 or t[1] == " " or not t[1].isalnum()):
        return True, t[1:].lstrip()
    return False, t


def paragraphs(lines: Sequence[OcrLine], vocab: Optional[Set[str]] = None) -> List[Paragraph]:
    """OCR 的行 → 段落（同一段的換行接起來再翻，不然一句被切成兩半翻）。
    新段落：行距比字高大很多、開頭是項目符號、縮排明顯不同、上一行已經句尾而且比較短。"""
    rows = sorted((ln for ln in lines if ln.words), key=lambda ln: (ln.y, ln.x))
    if vocab is None:
        try:
            vocab = _vocab()
        except Exception:
            vocab = set()
    out: List[Paragraph] = []
    prev: Optional[OcrLine] = None
    width = max((ln.right for ln in rows), default=0) - min((ln.x for ln in rows), default=0)
    for ln in rows:
        text = join_words(fix_line_words([w.text for w in ln.words], vocab))
        bullet, text = _strip_bullet(text)
        if not text:
            continue
        new = prev is None or bullet
        if not new:
            gap = ln.y - (prev.y + prev.h)
            h = max(1, min(prev.h, ln.h))
            prev_text = out[-1].lines[-1]
            if gap > 0.9 * h:
                new = True
            elif abs(ln.x - prev.x) > 2.5 * h and ln.x < prev.x:
                new = True
            elif _SENT_END.search(prev_text) and (prev.right - prev.x) < 0.7 * max(1, width):
                new = True
            elif abs(ln.h - prev.h) > 0.45 * max(ln.h, prev.h):
                new = True  # 標題和內文字級不同
        if new:
            out.append(Paragraph([text], ln.y))
        else:
            out[-1].lines.append(text)
        prev = ln
    return out


def lines_text(lines: Sequence[OcrLine]) -> str:
    """給量測工具用：段落一行一段。"""
    return "\n".join(p.text for p in paragraphs(lines))


def median_word_height(lines: Iterable[OcrLine]) -> float:
    hs = sorted(w.h for ln in lines for w in ln.words if w.h > 0)
    return float(hs[len(hs) // 2]) if hs else 0.0


def upscale_factor(word_h: float, w: int, h: int) -> float:
    """字高小於 UPSCALE_BELOW_PX 時放大到大約 30 px 高，但不超過 OCR 能收的邊長。"""
    if word_h <= 0 or word_h >= UPSCALE_BELOW_PX:
        return 1.0
    f = min(UPSCALE_MAX, 30.0 / word_h, OCR_MAX_SIDE / float(max(w, h, 1)))
    return f if f >= 1.25 else 1.0


def normalize_rect(x0: int, y0: int, x1: int, y1: int) -> Tuple[int, int, int, int]:
    """拖曳的兩個角 → (x, y, w, h)，任何方向拖都可以。"""
    x, y = min(x0, x1), min(y0, y1)
    return x, y, abs(x1 - x0), abs(y1 - y0)


def region_ok(w: int, h: int) -> bool:
    return w >= MIN_REGION_PX and h >= MIN_REGION_PX


def result_position(region: Tuple[int, int, int, int], size: Tuple[int, int],
                    screen: Tuple[int, int, int, int], gap: int = 12) -> Tuple[int, int]:
    """結果視窗放在框的右邊；放不下放左邊；再不行放下面、上面；都不行就疊在框上（貼齊螢幕）。"""
    rx, ry, rw, rh = region
    w, h = size
    sx, sy, sw, sh = screen

    def fits(x, y):
        return x >= sx and y >= sy and x + w <= sx + sw and y + h <= sy + sh

    def clamp(x, y):
        return max(sx, min(x, sx + sw - w)), max(sy, min(y, sy + sh - h))

    for x, y in ((rx + rw + gap, ry), (rx - gap - w, ry), (rx, ry + rh + gap), (rx, ry - gap - h)):
        cx, cy = clamp(x, y) if (x >= sx and x + w <= sx + sw) or (y >= sy and y + h <= sy + sh) else (x, y)
        if fits(cx, cy) and not _overlaps((cx, cy, w, h), region):
            return cx, cy
    return clamp(rx, ry)


def _overlaps(a, b) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def scale_gray(w: int, h: int, gray: bytes, f: float) -> Tuple[int, int, bytes]:
    """灰階畫面放大（Qt 平滑縮放；只在記憶體）。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    import numpy as np

    img = QImage(gray, w, h, w, QImage.Format_Grayscale8)
    nw, nh = max(1, int(round(w * f))), max(1, int(round(h * f)))
    big = img.scaled(nw, nh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_Grayscale8)
    bpl = big.bytesPerLine()
    arr = np.frombuffer(big.constBits(), dtype=np.uint8, count=bpl * nh).reshape(nh, bpl)[:, :nw]
    return nw, nh, np.ascontiguousarray(arr).tobytes()


def recognize(ocr, w: int, h: int, gray: bytes, upscale: bool = True) -> Tuple[Optional[List[OcrLine]], float]:
    """辨識框到的畫面；字太小時放大再辨識一次（座標換回原尺寸）。回傳 (行, 用的放大倍數)；OCR 不能用回 (None, 1)。"""
    f0 = min(1.0, OCR_MAX_SIDE / float(max(w, h, 1)))
    if f0 < 1.0:
        w, h, gray = scale_gray(w, h, gray, f0)
    lines = ocr.recognize(w, h, gray)
    if lines is None:
        return None, 1.0
    f = upscale_factor(median_word_height(lines), w, h) if upscale and lines else 1.0
    if f > 1.0:
        bw, bh, big = scale_gray(w, h, gray, f)
        more = ocr.recognize(bw, bh, big)
        if more:
            return more, f
    return lines, 1.0


MAX_PARAGRAPHS = 60
MAX_CHARS = 6000


@dataclass
class RegionResult:
    items: List[Tuple[str, str]] = field(default_factory=list)  # (原文段落, 譯文)；譯文空＝沒翻出來
    text: str = ""  # 框到的全部原文（給「加入詞彙表」找候選詞）
    error: str = ""  # "ocr"＝這台不能辨識畫面文字；"empty"＝框裡沒看到字；"translate"＝翻譯失敗
    ms_ocr: int = 0
    ms_mt: int = 0
    scale: float = 1.0
    truncated: bool = False


def paragraph_language(text: str, source_language: str) -> str:
    """段落是什麼語言：中日韓看字形；其他用來源設定（自動偵測、中文時當英文）。"""
    from .translator import script_language

    s = script_language(text)
    if s:
        return s
    src = (source_language or "auto").lower()
    return "en" if src in ("auto", "zh", "zh-tw", "zh-cn", "ja", "ko") else src


def _same_language(lang: str, target: str) -> bool:
    t = (target or "").lower()
    return lang == t or (lang == "zh" and t.startswith("zh")) or t.split("-")[0] == lang


def translate_paragraphs(paras: Sequence[str], translate, source_language: str, target_language: str,
                         abort=None) -> Tuple[List[Tuple[str, str]], int]:
    """每段各翻一次（譯文記憶會重複用）。跟目標同語言的段落不翻：中文照目標字體轉。回傳 (結果, 失敗段數)。"""
    from .translator import chinese_original_for

    out: List[Tuple[str, str]] = []
    failed = 0
    for p in paras:
        if abort is not None and abort():
            break
        lang = paragraph_language(p, source_language)
        if _same_language(lang, target_language):
            out.append((p, chinese_original_for(p, target_language, lang) if lang == "zh" else p))
            continue
        try:
            tr = (translate(p, lang) or "").strip()
        except Exception:  # noqa: BLE001 — 一段失敗不影響其他段
            tr = ""
        if not tr or tr.startswith("（翻譯失敗"):
            failed += 1
        out.append((p, tr))
    return out, failed


def run(ocr, w: int, h: int, gray: bytes, translate, source_language: str, target_language: str,
        abort=None, clock=None) -> RegionResult:
    """框到的畫面 → OCR → 段落 → 翻譯。在背景執行緒呼叫（OCR 每張約 0.1 秒，翻譯看引擎）。"""
    import time

    clock = clock or time.perf_counter
    res = RegionResult()
    t0 = clock()
    lines, res.scale = recognize(ocr, w, h, gray)
    res.ms_ocr = int((clock() - t0) * 1000)
    if lines is None:
        res.error = "ocr"
        return res
    paras = [p.text for p in paragraphs(lines) if p.text.strip()]
    if not paras:
        res.error = "empty"
        return res
    total = 0
    kept = []
    for p in paras:
        if len(kept) >= MAX_PARAGRAPHS or total + len(p) > MAX_CHARS:
            res.truncated = True
            break
        kept.append(p)
        total += len(p)
    res.text = "\n".join(kept)
    t1 = clock()
    res.items, failed = translate_paragraphs(kept, translate, source_language, target_language, abort)
    res.ms_mt = int((clock() - t1) * 1000)
    need = sum(1 for p, _t in res.items if not _same_language(paragraph_language(p, source_language), target_language))
    if failed and failed == need:
        res.error = "translate"  # 要翻的段落一段都沒翻出來
    return res


def plain_text(items: Sequence[Tuple[str, str]], which: str = "translation") -> str:
    """複製用：譯文／原文／雙語（原文下一行譯文，段落之間空一行）。"""
    if which == "original":
        return "\n".join(p for p, _t in items)
    if which == "both":
        return "\n\n".join(f"{p}\n{t}" if t and t != p else p for p, t in items)
    return "\n".join(t or p for p, t in items)
