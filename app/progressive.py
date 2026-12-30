"""逐段定稿（v3.6.0）：講到一半就先翻譯已經穩定的子句，定稿後不再變動。

規則（同一句話＝同一個 utterance_id）：
- 每次 interim 辨識結果與上一次比對最長共同前綴（英數以詞、中日韓以字為單位，忽略大小寫與標點）。
- 在共同前綴裡、尚未定稿的部分，找最後一個以子句標點（, . ? ! ; ， 。 等）結尾的詞：
  兩次結果都在這裡斷句，或上一次結果連它後面的下一個詞都相同；且本次結果在它之後還有內容
  （代表講者確實已經講到下一段），長度也夠（≥4 個英文詞或 ≥6 個中文字），就把這段定稿成一個 piece 送去翻譯。
- v3.14：結果尾端是句末標點（. ? ! 。 ？ ！ …）且連續兩次完全相同（講者在句尾停頓）時也定稿，
  不必等下一句開始或 final（`commit_sentence_end`，跟著「聰明預翻譯」開關）。
- v3.14 聰明預翻譯：`preview_source()` 回傳尚未定稿尾段裡「最新的完整子句」（或沒有標點但已經很長的尾段），
  只有它變了才送去預翻譯（橘字）；`preview_valid()` 判斷之前的預翻譯是否還對應目前的尾段。
- 句子結束（final）時，用模糊比對把 final 文字對齊已定稿的部分，只回傳剩下的尾段。
- 所有方法都是執行緒安全的（ASR 執行緒寫入、翻譯執行緒讀取譯文）。
"""
from __future__ import annotations

import difflib
import re
import threading
from dataclasses import dataclass, field
from typing import Optional

_CJK = "぀-ヿ㐀-䶿一-鿿豈-﫿"
_TOKEN_RE = re.compile(rf"[{_CJK}]|[^\s{_CJK}]+")
_CJK_RE = re.compile(rf"[{_CJK}]")
_BOUNDARY_CHARS = set(",.;:!?，。；：！？…")
_ABBREV = {"mr", "mrs", "ms", "dr", "vs", "etc", "eg", "ie", "st", "no", "inc", "ltd", "jr", "sr"}

MIN_WORDS = 4
MIN_CJK = 6
_SENTENCE_END = set(".?!。？！…")
PREVIEW_LONG_WORDS = 10  # 沒有標點的尾段長到這樣也先預翻譯
PREVIEW_LONG_CJK = 15
PREVIEW_GROW_WORDS = 5  # 沒有標點時，尾段再長這麼多才重新預翻譯
_MAX_STATES = 32


def _norm(tok: str) -> str:
    return re.sub(r"[\W_]+", "", tok.lower())


@dataclass
class _Tok:
    norm: str
    start: int
    end: int
    boundary: bool
    cjk: bool


def tokenize(text: str) -> list[_Tok]:
    out: list[_Tok] = []
    for m in _TOKEN_RE.finditer(text or ""):
        tok = m.group()
        n = _norm(tok)
        has_boundary = tok[-1] in _BOUNDARY_CHARS
        if not n:  # 純標點：併入前一個詞
            if out:
                out[-1].end = m.end()
                out[-1].boundary = out[-1].boundary or any(c in _BOUNDARY_CHARS for c in tok)
            continue
        if has_boundary and tok.endswith(".") and n in _ABBREV:
            has_boundary = False
        out.append(_Tok(n, m.start(), m.end(), has_boundary, bool(_CJK_RE.fullmatch(tok))))
    return out


def _long_enough(toks: list[_Tok]) -> bool:
    cjk = sum(1 for t in toks if t.cjk)
    words = len(toks) - cjk
    return words >= MIN_WORDS or cjk >= MIN_CJK or (words + cjk / 1.5) >= MIN_WORDS


@dataclass
class _UttState:
    prev: list[_Tok] = field(default_factory=list)
    committed_norms: list[str] = field(default_factory=list)
    pieces: list[str] = field(default_factory=list)
    translations: list[str] = field(default_factory=list)
    latest_original: str = ""
    done: bool = False


def _size(toks: list[_Tok]) -> float:
    cjk = sum(1 for t in toks if t.cjk)
    return (len(toks) - cjk) + cjk / 1.5


class ProgressiveCommitter:
    def __init__(self, commit_sentence_end: bool = False) -> None:
        self._lock = threading.RLock()
        self._states: dict[int, _UttState] = {}
        self.commit_sentence_end = commit_sentence_end

    @property
    def lock(self) -> threading.RLock:
        """讓呼叫端把「讀取顯示內容＋發出訊號」包在同一把鎖裡，避免舊快照晚到蓋掉新譯文。"""
        return self._lock

    def _state(self, utt_id: int) -> _UttState:
        st = self._states.get(utt_id)
        if st is None:
            st = self._states[utt_id] = _UttState()
            if len(self._states) > _MAX_STATES:
                for old in sorted(self._states)[: len(self._states) - _MAX_STATES]:
                    self._states.pop(old, None)
        return st

    def reset(self) -> None:
        with self._lock:
            self._states.clear()

    # ---- ASR 執行緒 ----
    def on_interim(self, utt_id: int, text: str) -> list[str]:
        """回傳這次新定稿的 piece（0 或 1 段）。"""
        with self._lock:
            st = self._state(utt_id)
            st.latest_original = text
            cur = tokenize(text)
            prev, st.prev = st.prev, cur
            if st.done or not prev:
                return []
            common = 0
            for a, b in zip(prev, cur):
                if a.norm != b.norm:
                    break
                common += 1
            start = len(st.committed_norms)
            # 已定稿的部分若被改寫（共同前綴縮短到定稿範圍內），只等 final 對齊，不再往下定稿
            if common <= start or [t.norm for t in cur[:start]] != st.committed_norms:
                return []
            cut = -1
            for i in range(start, common):
                if i >= len(cur) - 1:  # 本次結果在這個標點之後必須還有內容
                    # v3.14：例外是句末標點且連續兩次完全相同（講者在句尾停頓）
                    if (
                        self.commit_sentence_end
                        and i == len(cur) - 1
                        and len(prev) == len(cur) == common
                        and cur[i].boundary
                        and prev[i].boundary
                        and text[cur[i].start : cur[i].end].rstrip()[-1:] in _SENTENCE_END
                        and _long_enough(cur[start : i + 1])
                    ):
                        cut = i
                    break
                # 本次以標點結尾；且上一次也有同一個標點，或上一次已經連下一個詞都相同（講者確實往下講了）
                if cur[i].boundary and (prev[i].boundary or common > i + 1) and _long_enough(cur[start : i + 1]):
                    cut = i
            if cut < 0:
                return []
            piece = text[cur[start].start : cur[cut].end].strip()
            if not piece:
                return []
            st.committed_norms.extend(t.norm for t in cur[start : cut + 1])
            st.pieces.append(piece)
            return [piece]

    def tail(self, utt_id: int, text: str) -> str:
        """目前結果中尚未定稿的部分（給「翻譯未完成句子」模式用）。"""
        with self._lock:
            st = self._states.get(utt_id)
            if not st or not st.committed_norms:
                return text
            return self._remainder(st, text)

    def preview_source(self, utt_id: int, text: str, last: str = "") -> str:
        """v3.14 聰明預翻譯：回傳該送去預翻譯的原文（尚未定稿尾段到最後一個子句標點為止）；
        沒有新的完整子句時回傳 ""。沒有標點但尾段已經很長時，每再長 PREVIEW_GROW_WORDS 個詞回傳整個尾段。"""
        with self._lock:
            tail = self.tail(utt_id, text) if (self._states.get(utt_id) and self._states[utt_id].committed_norms) else text
        toks = tokenize(tail)
        if not toks:
            return ""
        last_norms = [t.norm for t in tokenize(last)] if last else []
        cut = -1
        for i, t in enumerate(toks):
            if t.boundary:
                cut = i
        if cut >= 0 and _long_enough(toks[: cut + 1]):
            src = tail[: toks[cut].end].strip()
            chunk = [t.norm for t in toks[: cut + 1]]
            if last_norms[: len(chunk)] != chunk:  # 上一次預翻譯還沒涵蓋這個子句
                return src
        cjk = sum(1 for t in toks if t.cjk)
        long_tail = (len(toks) - cjk) >= PREVIEW_LONG_WORDS or cjk >= PREVIEW_LONG_CJK
        if long_tail and (cut < 0 or cut < len(toks) - PREVIEW_GROW_WORDS):
            norms = [t.norm for t in toks]
            if not last_norms or norms[: len(last_norms)] != last_norms or _size(toks) - _size(tokenize(last)) >= PREVIEW_GROW_WORDS:
                return tail.strip()
        return ""

    def preview_valid(self, utt_id: int, src: str, text: str) -> bool:
        """之前預翻譯的原文 src 是否仍是目前尚未定稿尾段的開頭（已經定稿或被改寫就失效）。"""
        with self._lock:
            st = self._states.get(utt_id)
            tail = self._remainder(st, text) if (st and st.committed_norms) else text
        a = [t.norm for t in tokenize(src)]
        b = [t.norm for t in tokenize(tail)]
        return bool(a) and b[: len(a)] == a

    def on_final(self, utt_id: int, text: str) -> str:
        """句子結束：回傳尚未翻譯的尾段（可能是空字串）。"""
        with self._lock:
            st = self._state(utt_id)
            st.latest_original = text
            st.done = True
            if not st.committed_norms:
                return text
            return self._remainder(st, text)

    def peek_remainder(self, utt_id: int, text: str) -> str:
        """v3.37：如果現在用 text 定稿，on_final 會回傳哪一段（不改任何狀態；句尾預先辨識先翻用）。"""
        with self._lock:
            st = self._states.get(utt_id)
            if st is None or not st.committed_norms:
                return text
            return self._remainder(st, text)

    @staticmethod
    def _remainder(st: _UttState, text: str) -> str:
        fin = tokenize(text)
        c = st.committed_norms
        best_j, best_score = 0, -1.0
        for j in range(max(0, len(c) - 4), min(len(fin), len(c) + 4) + 1):
            score = difflib.SequenceMatcher(None, c, [t.norm for t in fin[:j]], autojunk=False).ratio()
            score -= abs(j - len(c)) * 1e-3  # 同分時選最接近已定稿長度的切點
            if score > best_score:
                best_j, best_score = j, score
        return text[fin[best_j].start :].strip() if best_j < len(fin) else ""

    # ---- 翻譯執行緒 ----
    def add_translation(self, utt_id: int, translation: str) -> None:
        with self._lock:
            self._state(utt_id).translations.append((translation or "").strip())

    def translated_count(self, utt_id: int) -> tuple[int, int]:
        """v3.39.2（#67）：(已定稿的段落數, 其中已經有譯文的段落數)。前者比較多＝有段落定稿了但白字還在翻。"""
        with self._lock:
            st = self._states.get(utt_id)
            return (len(st.pieces), len(st.translations)) if st else (0, 0)

    def pieces(self, utt_id: int) -> list:
        """v4.0.1：這句已經逐段定稿的原文。"""
        with self._lock:
            st = self._states.get(utt_id)
            return list(st.pieces) if st else []

    def has_pieces(self, utt_id: int) -> bool:
        with self._lock:
            st = self._states.get(utt_id)
            return bool(st and st.pieces)

    def show_original(self, utt_id: int, text: str) -> bool:
        """v3.41：句尾預先辨識的結果當成目前畫面上的原文（不定稿任何段落、不動比對用的上一次結果）。句子已經結束就不動。"""
        with self._lock:
            st = self._states.get(utt_id)
            if st is None or st.done:
                return False
            st.latest_original = text
            return True

    def latest_original(self, utt_id: int, fallback: str = "") -> str:
        with self._lock:
            st = self._states.get(utt_id)
            return (st.latest_original if st else "") or fallback

    def joined(self, utt_id: int, target_lang: str, extra: Optional[str] = None) -> str:
        with self._lock:
            st = self._states.get(utt_id)
            parts = list(st.translations) if st else []
        if extra:
            parts.append(extra.strip())
        return join_translations([p for p in parts if p], target_lang)

    def finish(self, utt_id: int) -> None:
        with self._lock:
            self._states.pop(utt_id, None)


def join_translations(parts: list[str], target_lang: str) -> str:
    lang = (target_lang or "").lower()
    sep = "" if lang.startswith(("zh", "ja", "yue")) else " "
    return sep.join(parts).strip()
