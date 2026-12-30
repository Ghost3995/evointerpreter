"""v3.44 會議小幫手（藍圖第二版第二項）。

1. 被點名、被問問題時那一句亮起來：`CallOutDetector` 看每一句定稿的原文——
   - 「name」：原文裡出現我的名字（Teams 偵測到的本人顯示名稱拆出來的名字，加上設定裡自己填的英文名／暱稱）；
   - 「ask」：被點名的那句本身是問句，或同一位講者點了我的名之後 ASK_WINDOW_S 秒內問了問題；
   - 「question」：別人的問句（設定「別人的問句也標出來」，預設關：會議裡問句很多，全亮就沒有提示的意義）。
   只看定稿（講話中的辨識還會改，亮了又暗會誤導），我自己說的話（雙向對話的麥克風）不看。
2. 「剛剛講了什麼」：最近 RECAP_WINDOW_S 秒的定稿句子 → 使用者已設定的 LLM 整理成幾條重點（`recap_prompt`、`tidy_recap`）。
3. 快速回話：打中文 → 翻成對方的語言（管線的反向翻譯器），可複製或念給對方聽（`voice_out`）。
"""
from __future__ import annotations

import re
import time
from collections import deque
from typing import Callable, Deque, Dict, Iterable, List, Optional, Tuple

ASK_WINDOW_S = 20.0  # 點名之後多久內的問句算「問你」
RECAP_WINDOW_S = 300.0  # 「剛剛講了什麼」看最近 5 分鐘（藍圖：最近 5 分鐘中文重點）
RECAP_MAX_LINES = 120  # 5 分鐘講得很密也最多送這麼多句（本機 8B 模型的提示長度）
RECAP_MIN_LINES = 1
KIND_TEXT = {"name": "🔔 叫到你", "ask": "❓ 問你", "question": "❓ 提問"}

_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z'’]*")
_CJK_RE = re.compile(r"[㐀-鿿]")
_SPLIT_NAMES_RE = re.compile(r"[,，、;；/\n]+")
_PAREN_RE = re.compile(r"[\(（\[【]([^\)）\]】]*)[\)）\]】]")
_QUESTION_END_RE = re.compile(r"(?:[?？]|[嗎吗呢][。.!！…~～]*)\s*[\"'」』”’）)]*\s*$")
_ORG_WORDS = {"inc", "ltd", "corp", "co", "llc", "gmbh", "team", "guest", "external", "admin", "it", "hr", "pm", "rd", "qa"}


def _common_en() -> set:
    try:
        from .term_prep import common_words
        return common_words()
    except Exception:  # noqa: BLE001
        return set()


def _latin_tokens(text: str) -> List[str]:
    return [t.lower().strip("'’") for t in _LATIN_RE.findall(text or "")]


def name_variants(self_name: str, extra: str = "") -> List[Tuple[str, ...]]:
    """叫我的方式（每個是一組小寫英文字，或一個中文名字串）。
    Teams 顯示名稱（「Chen, Mei-Ling」「Mei-Ling Chen (Avex)」「陳美玲 Mei-Ling」）只取不是一般英文字的名字
    （「Will」「May」這種一般字在會議裡太常出現）；設定裡自己填的名字照填的用（使用者自己決定，U1）。"""
    out: List[Tuple[str, ...]] = []
    seen = set()

    def add(v: Tuple[str, ...]) -> None:
        if v and v not in seen:
            seen.add(v)
            out.append(v)

    common = None
    raw = (self_name or "").strip()
    parts = [raw] + _PAREN_RE.findall(raw)
    for idx, part in enumerate(parts):
        part = _PAREN_RE.sub(" ", part)
        for cjk in re.findall(r"[㐀-鿿]{2,4}", part):
            add((cjk,))
            if len(cjk) == 3:
                add((cjk[1:],))  # 陳美玲 → 美玲（同事常只叫名字）
        if idx > 0:
            continue  # 括號裡的英文多半是公司或部門（Mei-Ling Chen (Contoso)），只取中文名
        if "," in part:  # 「Chen, Mei-Ling」→ 名在後
            last, _, first = part.partition(",")
            part = f"{first} {last}"
        words = [w for w in re.split(r"\s+", part) if _LATIN_RE.fullmatch(w.replace("-", "").replace(".", "") or "-")]
        words = [w.strip(".") for w in words if w.strip(".").lower() not in _ORG_WORDS]
        if not words:
            continue
        if len(words) >= 2:
            add(tuple(t for w in words for t in _latin_tokens(w)))
        if common is None:
            common = _common_en()
        # 名字（不含最後一個字＝姓）：同事通常只叫名字；姓單獨不算（Chen、Lin、Wang 在台灣的會議裡太多人了）
        given = words[:-1] if len(words) >= 2 else words
        toks = tuple(t for w in given for t in _latin_tokens(w))
        joined = "".join(toks)
        if len(joined) >= 3 and (len(toks) > 1 or joined not in common):
            add(toks)
    for name in _SPLIT_NAMES_RE.split(extra or ""):
        name = name.strip()
        if not name:
            continue
        if _CJK_RE.search(name):
            add((re.sub(r"\s+", "", name),))
        else:
            toks = tuple(_latin_tokens(name))
            if toks and len("".join(toks)) >= 2:
                add(toks)
    return out


def mentions(text: str, variants: Iterable[Tuple[str, ...]]) -> bool:
    """原文裡有沒有叫到我。英文：整個字比對、大小寫不分，連字號／空格寫法都算（Mei-Ling = Mei Ling = Meiling）；
    中文：直接找字串。"""
    text = text or ""
    words = _latin_tokens(text)
    compact = re.sub(r"\s+", "", text)
    for v in variants:
        if len(v) == 1 and _CJK_RE.search(v[0]):
            if v[0] in compact:
                return True
            continue
        target = "".join(v)
        for i in range(len(words)):
            acc = ""
            for j in range(i, min(len(words), i + 4)):
                acc += words[j]
                if acc == target:
                    return True
                if len(acc) >= len(target):
                    break
    return False


def is_question(text: str) -> bool:
    """問句：句尾問號（Whisper 會標），或中文句尾的「嗎／呢」。"""
    return bool(_QUESTION_END_RE.search((text or "").strip()))


class CallOutDetector:
    """每句定稿呼叫 check()；只記每位講者最後一次點我名字的時間（不用計時器，U11）。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._named_at: Dict[str, float] = {}

    def reset(self) -> None:
        self._named_at.clear()

    def check(self, speaker_id: str, text: str, variants: List[Tuple[str, ...]], all_questions: bool = False) -> str:
        now = self._clock()
        key = speaker_id or ""
        q = is_question(text)
        if variants and mentions(text, variants):
            self._named_at[key] = now
            return "ask" if q else "name"
        if q:
            t = self._named_at.get(key)
            if t is not None and now - t <= ASK_WINDOW_S:
                return "ask"
            if all_questions:
                return "question"
        return ""


class RecentLines:
    """最近 RECAP_WINDOW_S 秒的定稿句子（時間, 一行）。只在加句子時清掉太舊的，不用計時器。"""

    def __init__(self, clock: Callable[[], float] = time.time, window_s: float = RECAP_WINDOW_S) -> None:
        self._clock = clock
        self._window = window_s
        self._lines: Deque[Tuple[float, str]] = deque()

    def clear(self) -> None:
        self._lines.clear()

    def add(self, line: str) -> None:
        if line:
            self._lines.append((self._clock(), line))
            self._trim()

    def _trim(self) -> None:
        cut = self._clock() - self._window
        while self._lines and self._lines[0][0] < cut:
            self._lines.popleft()
        while len(self._lines) > RECAP_MAX_LINES:
            self._lines.popleft()

    def lines(self) -> List[str]:
        self._trim()
        return [ln for _t, ln in self._lines]


def recap_prompt(lines: List[str], zh: bool, lang_name: str = "") -> str:
    body = "\n".join(lines)
    if zh:
        return ("以下是一場會議最近幾分鐘的逐字稿（每行：時間、講者、原文，括號裡是機器翻譯）。\n"
                "請用繁體中文（台灣用語）寫 3 到 6 條重點，讓剛剛分心的人馬上跟上：講到什麼、決定了什麼、誰要做什麼、"
                "有沒有人在問問題或等誰回答。只寫逐字稿裡有的內容，不要猜、不要加開場白或結語。每條一行，用「• 」開頭。\n\n"
                f"逐字稿：\n{body}")
    target = lang_name or "English"
    return ("Below is the transcript of the last few minutes of a meeting (each line: time, speaker, original text, "
            "machine translation in brackets).\n"
            f"Write 3 to 6 key points in {target} so someone who was distracted can catch up at once: what was discussed, "
            "what was decided, who will do what, and whether someone asked a question or is waiting for an answer. "
            "Only use what is in the transcript; do not guess, no introduction or closing. One point per line, starting with \"• \".\n\n"
            f"Transcript:\n{body}")


def tidy_recap(text: str) -> str:
    """模型回覆 → 重點行。去掉思考過程與開場白，其他照留（不能丟內容）。"""
    try:
        from .meeting_summary import strip_thinking
        text = strip_thinking(text or "")
    except Exception:  # noqa: BLE001
        text = text or ""
    lines = [ln.rstrip() for ln in text.strip().splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    if len(lines) > 1 and not re.match(r"\s*([•\-*·●]|\d+[.、)])", lines[0]) and len(lines[0]) <= 40 \
            and lines[0].rstrip().endswith((":", "：")):
        lines.pop(0)  # 「以下是重點：」這種開場白
    out = []
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        s = re.sub(r"^([\-*·●]|\d+[.、)])\s*", "• ", s)
        if not s.startswith("•"):
            s = "• " + s
        out.append(s)
    return "\n".join(out)


def reply_ready(text: str) -> Optional[str]:
    """快速回話框的輸入：去掉頭尾空白；空的就是 None。"""
    t = (text or "").strip()
    return t or None


# ---- v3.54 被問到時給建議回答（藍圖 3.54）----
# 「❓ 問你」亮起時按一下：一句固定的保守回答（馬上有）＋已設定的 LLM 照會議內容寫的兩句（# 先照建議：保守一句＋照內容兩句，標明是建議）。沒有 LLM 時改用常用回話片語（可以自己加）。只建議：複製或念是使用者自己按。
SUGGEST_LLM_COUNT = 2
SUGGEST_MAX_CHARS = 220  # 一句建議最長（模型偶爾會寫成一段話）
USER_PHRASES_MAX = 40
HOLD_REPLY = ("我確認一下再回覆你。", "Let me check and get back to you.")
DEFAULT_PHRASES: Tuple[Tuple[str, str], ...] = (
    HOLD_REPLY,
    ("抱歉，可以再說一次嗎？", "Sorry, could you say that again?"),
    ("可以請你再多說明一點嗎？", "Could you explain that a bit more?"),
    ("可以，我這邊沒問題。", "Yes, that works for me."),
    ("我同意。", "I agree."),
    ("我需要一點時間想一下。", "I need a little time to think about it."),
    ("我會後寄信給你細節。", "I'll send you the details by email after the meeting."),
    ("我這邊沒有其他問題。", "No more questions from my side."),
)
_LEAD_RE = re.compile(r"^\s*(?:[\-*·•●]|\d+[.、)]|[(（]?\d+[)）]|[A-Ca-c][.)])\s*")
_PREFACE_RE = re.compile(r"^(here (are|is) (some|two|three|a few|my)\b|以下是)", re.I)
_SPLIT_RE = re.compile(r"\s*(?:\|\||｜｜|\s\|\s|\s—\s)\s*")


def suggest_prompt(question: str, lines: List[str], reply_lang: str, zh_gloss: bool,
                   n: int = SUGGEST_LLM_COUNT) -> str:
    """請模型寫 n 句我可以回答的短句（對方的語言），每句後面附我的語言的意思。只用逐字稿裡有的事，不編日期數字。"""
    body = "\n".join(lines[-60:])
    gloss = "Traditional Chinese (Taiwan)" if zh_gloss else "English"
    return ("I am in a meeting and was just asked the question below. Suggest "
            f"{n} different short replies I could say right now, in {reply_lang or 'English'}.\n"
            "Rules: each reply at most 25 words, natural spoken style, polite. Use only facts from the transcript; "
            "never invent dates, numbers, names or promises that are not in it — if the answer is not in the transcript, "
            "reply in a way that does not commit to specifics. Make the replies different (for example: a direct answer, "
            "and a reply that asks for clarification).\n"
            f"Output format: one reply per line, then \" || \", then what it means in {gloss}. "
            "No numbering, no introduction, no other text.\n\n"
            f"Question: {question}\n\nRecent transcript (time, speaker, original text, machine translation in brackets):\n{body}")


def parse_suggestions(text: str, n: int = SUGGEST_LLM_COUNT, skip: Iterable[str] = ()) -> List[Tuple[str, str]]:
    """模型回覆 → [(回答, 意思)]。去掉思考過程、編號、開場白、引號；太長、重複的不要。"""
    try:
        from .meeting_summary import strip_thinking
        text = strip_thinking(text or "")
    except Exception:  # noqa: BLE001
        text = text or ""
    seen = {_norm_reply(s) for s in skip if s}
    out: List[Tuple[str, str]] = []
    for raw in text.splitlines():
        s = _LEAD_RE.sub("", raw.strip()).strip()
        if not s or _PREFACE_RE.match(s) or s.endswith((":", "：")):
            continue
        parts = _SPLIT_RE.split(s, maxsplit=1)
        reply = parts[0].strip().strip("\"'“”「」*").strip()
        gloss = parts[1].strip().strip("\"'“”「」()（）*").strip() if len(parts) > 1 else ""
        if not reply or len(reply) > SUGGEST_MAX_CHARS:
            continue
        key = _norm_reply(reply)
        if key in seen:
            continue
        seen.add(key)
        out.append((reply, gloss))
        if len(out) >= n:
            break
    return out


def _norm_reply(s: str) -> str:
    return re.sub(r"[\W_]+", "", (s or "").lower())


def phrase_list(user: Iterable[str]) -> List[Tuple[str, str, bool]]:
    """常用回話片語：[(我的語言, 英文或空字串, 是不是使用者自己加的)]。使用者加的只有我的語言（要用時再翻）。"""
    out: List[Tuple[str, str, bool]] = [(zh, en, False) for zh, en in DEFAULT_PHRASES]
    seen = {zh for zh, _en in DEFAULT_PHRASES}
    for p in user or []:
        p = (p or "").strip()
        if p and p not in seen:
            seen.add(p)
            out.append((p, "", True))
    return out


def add_phrase(user: List[str], text: str) -> Tuple[List[str], bool]:
    """把一句加進使用者的常用片語（去頭尾空白、不重複、最多 USER_PHRASES_MAX 句，滿了丟最舊的）。"""
    t = (text or "").strip()
    cur = [p for p in (user or []) if isinstance(p, str) and p.strip()]
    if not t or t in cur or t in {zh for zh, _en in DEFAULT_PHRASES}:
        return cur, False
    cur.append(t)
    return cur[-USER_PHRASES_MAX:], True
