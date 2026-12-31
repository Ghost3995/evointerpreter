"""由右到左的文字（v4.0.11 阿拉伯文）：判斷、整行方向、斷句標點。只看字，不看設定。

- 一行字的方向由「第一個有方向的字」決定（Qt、Word、播放器都這樣）。譯文前面加了 `[講者]`，或句子用英文品牌名開頭，
  整行就變成由左到右：句點、「⋯」跑到錯的那一邊，詞的順序也反了。所以字母以阿拉伯文為主的行，畫面上最前面加一個看不見的 RLM（U+200F，在 QML 裡加），字幕檔整行包起來。
- 畫面（QML）用同一套規則：`SubtitleOverlay.qml` 的 isRtl()；兩邊的例子一起測（tests/test_arabic.py）。
"""
from __future__ import annotations

RLM = "\u200f"  # 看不見的「由右到左」記號
RLE, PDF = "\u202b", "\u202c"  # 字幕檔：把一整行包成由右到左（播放器自己的預設方向是由左到右）

_ARABIC = ((0x0600, 0x06FF), (0x0750, 0x077F), (0x0870, 0x08FF), (0xFB50, 0xFDFF), (0xFE70, 0xFEFC))  # 只有阿拉伯字母（不用 unicodedata：小更新只換 app/，多用一個模組要重做完整安裝檔）
_RANGES = ((0x0590, 0x08FF), (0xFB1D, 0xFDFF), (0xFE70, 0xFEFC))  # 希伯來、阿拉伯（含擴充與相容字形）
# 波斯文、烏爾都文才有的字母：看到就不要當成阿拉伯文
_NOT_ARABIC = frozenset("\u067e\u0686\u0698\u06af\u0679\u0688\u0691\u06ba\u06be\u06c1\u06d2\u06d3\u06cc\u06a9")


def is_rtl_char(ch: str) -> bool:
    o = ord(ch)
    return any(a <= o <= b for a, b in _RANGES) and ch.isalpha()


def is_rtl(text: str) -> bool:
    """這一行要不要由右到左排：由右到左的字母不少於其他字母（夾幾個英文品牌名照樣算）。"""
    rtl = other = 0
    for ch in text or "":
        if is_rtl_char(ch):
            rtl += 1
        elif ch.isalpha():
            other += 1
    return rtl > 0 and rtl >= other


def wrap_line(text: str) -> str:
    """字幕檔用：由右到左的行整行包起來。其他文字原樣回傳。"""
    return RLE + text + PDF if is_rtl(text) and not text.startswith(RLE) else text


def arabic_letters(text: str) -> int:
    return sum(1 for ch in text or "" if ch.isalpha() and any(a <= ord(ch) <= b for a, b in _ARABIC))


def looks_arabic(text: str) -> bool:
    """來源是自動偵測、引擎又沒說是什麼語言時，從字看是不是阿拉伯文（波斯文、烏爾都文不算）。"""
    return arabic_letters(text) >= 2 and is_rtl(text) and not any(ch in _NOT_ARABIC for ch in text)
