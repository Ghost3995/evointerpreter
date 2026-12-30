"""v3.15 越用越聰明：會議中常聽到、還不在詞彙表的縮寫／專有名詞，以及 Teams 名單上的名字，主動建議加入專有名詞。

只看定稿字幕（每句呼叫一次 `feed()`，不輪詢）；同一個詞要在不同句子出現 `MIN_SENTENCES` 次才建議，
詞彙表已有的、使用者按過「不用了」的（`LearnedMemory.dismissed_terms`）、這次會議已建議過的都不再提。
一次只建議一項，兩次建議至少隔 `MIN_GAP_S` 秒（用句子進來的時間比，沒有計時器）。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Set

MIN_SENTENCES = 3
MIN_GAP_S = 120.0
HIDE_AFTER_SENTENCES = 12  # 建議顯示後又過了這麼多句沒理它就收起來（這次會議不再提）
MAX_ROSTER = 12

_ACRONYM = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]{1,5}s?)(?![A-Za-z0-9])")
# 句中（不是句首）大寫開頭的英文字：人名、產品名、地名
_CAPWORD = re.compile(r"(?<=[a-z0-9,;:] )([A-Z][a-z]{2,}(?:[A-Z][a-z]+)*)\b")
_PAREN = re.compile(r"\s*[（(][^)）]*[)）]\s*$")
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")

# 太常見、不需要加詞彙表的縮寫與大寫字
COMMON = {
    "OK", "OKAY", "TV", "PC", "AM", "PM", "US", "USA", "UK", "EU", "ID", "AI", "IT", "HR", "CEO", "CFO", "CTO",
    "PS", "FYI", "VS", "NO", "SO", "AN", "OR", "IS", "TO", "OF", "IN", "ON", "AT", "BY", "IF", "MY", "WE", "HE", "ME",
    "UP", "DO", "GO", "BE", "THE", "AND", "YES", "HI", "HELLO", "COVID", "USB", "PDF", "APP", "APPS", "LOL", "DIY",
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December",
    "English", "Chinese", "Japanese", "Korean", "Taiwan", "China", "Japan", "America", "Europe",
    "God", "Mr", "Mrs", "Ms", "Dr", "The", "And", "But", "Thank", "Thanks", "Okay", "Yeah", "Yes", "Sorry", "Please",
}


@dataclass
class Suggestion:
    kind: str  # "term"（單一詞，開快速加詞對話框）／"roster"（名單上的名字，一次全部加入）
    terms: List[str]
    original: str = ""  # term：最後一次聽到的句子（給快速加詞對話框當例句）
    translation: str = ""
    shown_sentences: int = field(default=0, compare=False)

    def text(self) -> str:
        if self.kind == "roster":
            names = "、".join(self.terms[:3]) + ("…" if len(self.terms) > 3 else "")
            return f"💡 名單上的 {len(self.terms)} 個名字（{names}）還不在專有名詞，加入後名字辨識更準"
        return f"💡 常聽到「{self.terms[0]}」，加入專有名詞讓辨識與翻譯更準？"


def _norm(term: str) -> str:
    return term.casefold().strip()


def candidates(text: str) -> Set[str]:
    """一句話裡值得加詞彙表的詞（縮寫、句中大寫開頭的英文字）。"""
    out: Set[str] = set()
    for m in _ACRONYM.finditer(text):
        tok = m.group(1)
        base = tok[:-1] if tok.endswith("s") and len(tok) > 2 else tok  # EVTs → EVT
        if base not in COMMON and not base.isdigit() and any(c.isalpha() for c in base) and len(base) >= 2:
            out.add(base)
    for m in _CAPWORD.finditer(text):
        tok = m.group(1)
        if tok not in COMMON and tok.upper() not in COMMON:
            out.add(tok)
    return out


def clean_roster_name(name: str) -> str:
    """「Wei Chen (Avex)」→「Wei Chen」；太短、太長或像介面文字的不要。"""
    n = _PAREN.sub("", (name or "").strip()).strip(" ,;:-")
    if not n or len(n) > 40:
        return ""
    if _CJK.search(n):
        return n if 2 <= len(n) <= 8 else ""
    return n if len(n) >= 3 and any(c.isalpha() for c in n) else ""


class TermSuggester:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._seen: Dict[str, int] = {}  # 正規化 → 出現在幾句
        self._spelling: Dict[str, str] = {}  # 正規化 → 最近一次的寫法
        self._suggested: Set[str] = set()  # 這次會議已經建議過的（正規化）
        self._last_shown = -1e9
        self.current: Optional[Suggestion] = None

    def reset(self) -> None:
        """換一場會議（重新開始翻譯）：計數重來。"""
        self._seen.clear()
        self._spelling.clear()
        self._suggested.clear()
        self.current = None

    def _blocked(self, term: str, glossary: Iterable[str], dismissed: Iterable[str]) -> bool:
        n = _norm(term)
        return n in self._suggested or n in {_norm(g) for g in glossary} or n in {_norm(d) for d in dismissed}

    def feed(self, original: str, translation: str, glossary: Iterable[str], dismissed: Iterable[str]) -> Optional[Suggestion]:
        """每句定稿呼叫一次；有新的建議時回傳它（同時存在 current）。"""
        glossary, dismissed = list(glossary), list(dismissed)
        if self.current is not None:
            self.current.shown_sentences += 1
            if self.current.shown_sentences >= HIDE_AFTER_SENTENCES:
                self.current = None  # 沒理它：收起來，這次會議不再提
        best = None
        for tok in candidates(original or ""):
            n = _norm(tok)
            self._seen[n] = self._seen.get(n, 0) + 1
            self._spelling[n] = tok
            if self._seen[n] >= MIN_SENTENCES and not self._blocked(tok, glossary, dismissed):
                if best is None or self._seen[n] > self._seen[_norm(best)]:
                    best = tok
        if best is None or self.current is not None or self._clock() - self._last_shown < MIN_GAP_S:
            return None
        return self._show(Suggestion("term", [best], original, translation))

    def roster(self, names: Iterable[str], glossary: Iterable[str], dismissed: Iterable[str]) -> Optional[Suggestion]:
        """會議名單更新時呼叫；名單上還不在詞彙表的名字一次建議（目前有別的建議就先不提）。"""
        glossary, dismissed = list(glossary), list(dismissed)
        if self.current is not None or self._clock() - self._last_shown < MIN_GAP_S:
            return None
        picked: List[str] = []
        for raw in names:
            nm = clean_roster_name(raw)
            if nm and nm not in picked and not self._blocked(nm, glossary, dismissed):
                picked.append(nm)
        if not picked:
            return None
        return self._show(Suggestion("roster", picked[:MAX_ROSTER]))

    def _show(self, s: Suggestion) -> Suggestion:
        self._suggested.update(_norm(t) for t in s.terms)
        self._last_shown = self._clock()
        self.current = s
        return s

    def close(self) -> Optional[Suggestion]:
        s, self.current = self.current, None
        return s
