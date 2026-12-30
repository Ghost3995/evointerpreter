"""繁簡轉換（v3.9.0）：使用 Windows 內建 LCMapStringEx，不另外引入套件。

只做逐字對應（不處理詞彙差異，例如「軟體／软件」）。用途：比對文字（Teams 字幕可能是簡體、
我們的辨識輸出是繁體）；v3.9.0 起也用於「講中文、目標繁中」不送翻譯時，把雲端 STT／Whisper 偶爾輸出的
簡體原文逐字轉成繁體再顯示（translator.translate）。非 Windows 或呼叫失敗時原樣回傳。
"""
from __future__ import annotations

import re

import ctypes
import sys

LCMAP_SIMPLIFIED_CHINESE = 0x02000000
LCMAP_TRADITIONAL_CHINESE = 0x04000000

_fn = None
if sys.platform == "win32":
    try:
        _fn = ctypes.windll.kernel32.LCMapStringEx
        _fn.argtypes = [
            ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_int,
            ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ]
        _fn.restype = ctypes.c_int
    except (AttributeError, OSError):
        _fn = None


def _map(text: str, flag: str, locale: str) -> str:
    if not text or _fn is None:
        return text or ""
    flags = LCMAP_SIMPLIFIED_CHINESE if flag == "s" else LCMAP_TRADITIONAL_CHINESE
    # v3.9.0：LCMapStringEx 以 UTF-16 單位計長度；len(text) 是 Python 字元數，遇到表情符號、CJK 擴充 B 等
    # 非 BMP 字（一字佔 2 個 UTF-16 單位）會只轉前段、後面被截掉。改用 UTF-16 長度，並依實際回傳單位數解碼。
    n = len(text.encode("utf-16-le")) // 2
    buf = ctypes.create_unicode_buffer(n * 2 + 8)
    got = _fn(locale, flags, text, n, buf, len(buf), None, None, None)
    if got <= 0:
        return text
    return ctypes.wstring_at(buf, got)


def to_simplified(text: str) -> str:
    # v3.20.1：LCMapStringEx 把「麽」留著（簡體是「么」：什么、怎么）
    return _map(text, "s", "zh-CN").replace("麽", "么")


def to_traditional(text: str) -> str:
    return _map(text, "t", "zh-TW")


# LCMapStringEx 轉繁時會改動、但在台灣繁體本身就是正確用字的字（轉了反而錯）：症狀→癥狀、岩石→巖石、狐狸→狐貍、
# 苟且→茍且、芸芸→蕓蕓、凶手→兇手、琅琅→瑯瑯、佣金→傭金，以及台灣慣用的「台」（台灣→臺灣）。
_TW_KEEP = frozenset("台症岩狸苟芸凶琅佣")

# v3.24：在 Big5 裡、但台灣繁體文字幾乎不會出現的簡體字（出現過「今天复活一下子」沒轉繁體：复 在 Big5 裡，
# 舊判斷以為整句已是繁體）。有這些字就當成簡體句來轉。台、准、岩、症、几、凶等台灣也常用的字不在內。
_SIMP_IN_BIG5 = frozenset("复万与丰价优体儿党厂吨听坏宁庄异怀怜惊扰据机极构气洁种网胜确离触赶适虫蚕荐苹忏扑岭腊踊茧")

# v3.24：連續 5 個以上英文詞＝一整句英文（中英夾雜的「這個 project 的 deadline」不算）
_EN_CLAUSE_RE = re.compile(r"(?:[A-Za-z][A-Za-z']*[\s,.;:!?\-]+){4,}[A-Za-z][A-Za-z']*")


def has_english_clause(text: str) -> bool:
    return bool(_EN_CLAUSE_RE.search(text or ""))


def mixed_language_flip(text: str) -> bool:
    """v3.24 一段辨識結果裡同時有一整句英文和一段中文（≥4 個漢字）：多半是 Whisper 中途把中文聽成英文
    （看中文影片，字幕突然吐出 "CCU is the best for you... doctor talking about..." 再接回中文）。"""
    return has_english_clause(text) and sum(1 for c in (text or "") if "\u4e00" <= c <= "\u9fff") >= 4


# v3.20.1：簡體句子裡一對多的字（LCMapStringEx 不轉）：口語裡幾乎都是這個意思；例外放在下面的詞彙表。
_S2T_CHARS = {"么": "麼", "并": "並", "后": "後", "里": "裡", "于": "於", "云": "雲"}

# 簡體詞 → 台灣繁體詞（同長度）。也用來保護例外（皇后、公里、合併、批准…），長的詞先比對。
_S2T_PHRASES = tuple(sorted({
    "皇后": "皇后", "王后": "王后", "太后": "太后", "后妃": "后妃",
    "公里": "公里", "英里": "英里", "海里": "海里", "里程": "里程", "千里": "千里", "邻里": "鄰里", "故里": "故里", "里长": "里長",
    "合并": "合併", "吞并": "吞併", "兼并": "兼併", "并购": "併購",
    "人云亦云": "人云亦云",
    "批准": "批准", "核准": "核准", "准许": "准許", "不准": "不准", "准予": "准予",
    "头发": "頭髮", "理发": "理髮", "白发": "白髮", "发型": "髮型",
    "干净": "乾淨", "干燥": "乾燥", "干杯": "乾杯", "饼干": "餅乾", "干脆": "乾脆",
    "干部": "幹部", "干活": "幹活", "能干": "能幹", "干嘛": "幹嘛", "干什么": "幹什麼",
    "关系": "關係", "联系": "聯繫",
    "其余": "其餘", "剩余": "剩餘", "多余": "多餘", "业余": "業餘",
    "范围": "範圍", "规范": "規範", "示范": "示範", "模范": "模範",
    "制造": "製造", "制作": "製作", "制品": "製品",
    "复杂": "複雜", "重复": "重複", "复制": "複製", "复习": "複習", "回复": "回覆", "答复": "答覆", "复印": "複印",
    "放松": "放鬆", "轻松": "輕鬆",
    "奋斗": "奮鬥", "战斗": "戰鬥",
    "游戏": "遊戲", "旅游": "旅遊",
    "冲突": "衝突", "冲击": "衝擊",
    "日历": "日曆",
    "夸张": "誇張",
    "杂志": "雜誌",
    "特征": "特徵",
}.items(), key=lambda kv: -len(kv[0])))

# 沒有簡體專用字也能確定是簡體的詞（「什么」的么、「并且」的并都在 Big5 裡）。
_SIMP_MARKERS = ("什么", "怎么", "那么", "多么", "要么", "并且", "以后", "然后", "最后", "之后", "后来", "后面", "这里", "那里", "哪里")


def _is_big5(ch: str) -> bool:
    try:
        ch.encode("cp950")
        return True
    except UnicodeEncodeError:
        return False


def to_traditional_tw(text: str) -> str:
    """v3.9.0 顯示用繁體：只有文字裡確實有簡體字時才逐字轉繁。

    判斷依據：轉換會改動、且不在 Big5（cp950）裡的字＝簡體專用字（们、这、软…）。沒有這種字就視為已是繁體，
    原樣回傳——LCMapStringEx 會把不少台灣繁體正字改掉（批准→批準、症狀→癥狀、茶几→茶幾、岩石→巖石），
    Whisper 平常就輸出繁體，不能因此被改壞。轉換時保留 _TW_KEEP 內的字。"""
    out = to_traditional(text)
    if len(out) != len(text):
        return out
    simplified = any(o != n and not _is_big5(o) for o, n in zip(text, out)) or any(m in text for m in _SIMP_MARKERS) \
        or any(c in _SIMP_IN_BIG5 for c in text)
    if not simplified:
        return text
    # v3.20.1：LCMapStringEx 是逐字對照，一對多的字它不轉（么、并、后、里、于、云：「怎么处理」→「怎么處理」），
    # 也會轉錯（头发→頭發）。先套詞彙表（鎖住那幾個字），其餘的再逐字轉，最後補上這幾個常用字。
    chars = list(text)
    locked = [False] * len(text)
    for simp, trad in _S2T_PHRASES:
        start = text.find(simp)
        while start >= 0:
            span = range(start, start + len(simp))
            if not any(locked[i] for i in span):
                for i, ch in zip(span, trad):
                    chars[i] = ch
                    locked[i] = True
            start = text.find(simp, start + 1)
    pre = "".join(chars)
    out = to_traditional(pre)
    if len(out) != len(pre):
        return out
    res = []
    for i, (o, n) in enumerate(zip(pre, out)):
        if locked[i]:
            res.append(o)
        elif o in _TW_KEEP:
            res.append(o)
        else:
            res.append(_S2T_CHARS.get(n, n))
    return "".join(res)
