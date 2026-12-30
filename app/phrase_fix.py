"""v3.24 成語／片語校正：辨識結果裡「差一個字的成語」「聽錯一個字的英文片語」改回正確寫法。

例：雷利風行 → 雷厲風行、為雨綢繆 → 未雨綢繆、蕩然無效 → 蕩然無存；"nip it in the butt" → "nip it in the bud"。
- 全部在本機查表，每句不到 1 毫秒，不增加延遲；設定「成語／片語自動校正」（`phrase_autocorrect`，預設開）可關。
- 中文規則（四字成語，詞庫 app/data/idioms_zh.txt，來源 chinese-xinhua，MIT）：
  1. 四個字裡三個字跟某個成語一樣、不一樣的那個字發音相同或相近（含 zh/z、n/l、an/ang、in/ing 等台灣口音），
     而且只有一個成語符合 → 改成那個成語。
  2. 發音不像的只在「前三字只出現在這個成語、前兩字本身是詞」（旗標 B，例：荡然→荡然无存）且是最後一個字、不是虛字時才改。
  聽到的字跟旁邊的字本來就成詞（本性難以改變、原文行出現）時不改。
  原本就是成語的四個字不動；一句裡同一段只改一次。
- 英文規則（app/data/phrases_en.txt，自行整理的常用片語）：
  1. 明列的常見聽錯（"for all intensive purposes" → "for all intents and purposes"）。
  2. 片語裡只有一個詞不同、而且那個詞發音相近（拼字骨架相同或非常接近）→ 改成片語。
- 使用者用「修正這句」學到的改法在這之後套用，永遠優先（鐵則 U25）。
"""
from __future__ import annotations

import difflib
import re
import threading
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

DATA = Path(__file__).resolve().parent / "data"

# 台灣口音常混的聲母、韻母（不分視為同音）
_INITIAL_EQ = (("zh", "z"), ("ch", "c"), ("sh", "s"), ("n", "l"), ("f", "h"), ("r", "l"))
_FINAL_EQ = (("ang", "an"), ("eng", "en"), ("ing", "in"), ("iang", "ian"), ("uang", "uan"), ("ong", "eng"))
_INITIALS = ("zh", "ch", "sh", "b", "p", "m", "f", "d", "t", "n", "l", "g", "k", "h", "j", "q", "x", "r", "z", "c", "s", "y", "w")


def _fold_syllable(s: str) -> str:
    ini = next((i for i in _INITIALS if s.startswith(i)), "")
    fin = s[len(ini):]
    for a, b in _INITIAL_EQ:
        if ini == a:
            ini = b
    for a, b in _FINAL_EQ:
        if fin.endswith(a):
            fin = fin[: -len(a)] + b
            break
    return ini + fin


class _Zh:
    def __init__(self) -> None:
        self.idioms: Dict[str, Tuple[str, ...]] = {}
        self.bound: Set[str] = set()
        self.index: Dict[Tuple[int, str], List[str]] = {}
        self.prefix3: Dict[str, str] = {}
        self.readings: Dict[str, Set[str]] = {}
        self.words2: Set[str] = set()
        for ln in (DATA / "idioms_zh.txt").read_text(encoding="utf-8").splitlines():
            if not ln or ln.startswith("#"):
                continue
            w, py, flag = (ln.split("\t") + ["", ""])[:3]
            self.idioms[w] = tuple(py.split())
            if flag == "B":
                self.bound.add(w)
        for w in self.idioms:
            for k in range(4):
                self.index.setdefault((k, w[:k] + "?" + w[k + 1:]), []).append(w)
        p3: Dict[str, List[str]] = {}
        for w in self.bound:
            p3.setdefault(w[:3], []).append(w)
        self.prefix3 = {p: ws[0] for p, ws in p3.items() if len(ws) == 1}
        for ln in (DATA / "zh_pinyin.txt").read_text(encoding="utf-8").splitlines():
            if not ln or ln.startswith("#"):
                continue
            c, rs = (ln.split("\t") + [""])[:2]
            self.readings[c] = {_fold_syllable(r) for r in rs.split(",") if r}
        for ln in (DATA / "zh_words2.txt").read_text(encoding="utf-8").splitlines():
            if ln and not ln.startswith("#"):
                self.words2.add(ln.strip())

    def sounds_like(self, heard: str, want_char: str, want_syl: str) -> bool:
        a = self.readings.get(heard)
        if not a:
            return False
        b = {_fold_syllable(want_syl)} | self.readings.get(want_char, set())
        return bool(a & b)

    def fix(self, s: str) -> List[Tuple[int, str]]:
        """s＝簡體文字；回傳 [(起點, 正確成語)]。"""
        out: List[Tuple[int, str]] = []
        i = 0
        while i + 4 <= len(s):
            w = s[i:i + 4]
            if not all("\u4e00" <= c <= "\u9fff" for c in w) or w in self.idioms:
                i += 1
                continue
            cands = set()
            near = False
            for k in range(4):
                for idiom in self.index.get((k, w[:k] + "?" + w[k + 1:]), ()):
                    if self.sounds_like(w[k], idiom[k], self.idioms[idiom][k]):
                        cands.add(idiom)
                        # 聽到的字跟旁邊的字本來就是一個詞（本性難以改變、自以為理由、用盡心思）→ 多半是正常的話
                        p = i + k
                        near |= s[p - 1:p + 1] in self.words2 and p - 1 >= i - 1 and not (p - 1 >= i and idiom[k - 1:k + 1] == s[p - 1:p + 1])
                        near |= s[p:p + 2] in self.words2 and not (k < 3 and idiom[k:k + 2] == s[p:p + 2])
            pick = next(iter(cands)) if len(cands) == 1 and not near else None
            if pick is None and not cands:
                b = self.prefix3.get(w[:3])
                # 發音不像：只改最後一字；前兩字本身是詞（荡然）、最後一字不是虛字、第一字沒跟前一字黏成詞（原文行出现）
                if b and b[3] != w[3] and w[:2] in self.words2 and w[3] not in _FUNCTION_CHARS and s[i - 1:i + 1] not in self.words2:
                    pick = b
            if pick:
                out.append((i, pick))
                i += 4
            else:
                i += 1
        return out


_FUNCTION_CHARS = set("的了是在和与也就都而及之不没有这那个们吗呢吧啊着过把被给对从向")


_WORD = re.compile(r"[A-Za-z][A-Za-z']*")


def _skeleton(w: str) -> str:
    w = w.lower().replace("ph", "f").replace("ck", "k").replace("gh", "").replace("wh", "w")
    w = re.sub(r"c(?=[eiy])", "s", w).replace("c", "k").replace("q", "k").replace("z", "s")
    head, rest = w[:1], re.sub(r"[aeiouy']", "", w[1:])
    return re.sub(r"(.)\1+", r"\1", head + rest)


def _en_alike(a: str, b: str) -> bool:
    a, b = a.lower(), b.lower()
    if a == b or min(len(a), len(b)) < 3:
        return False
    if _skeleton(a) == _skeleton(b):
        return True
    return a[0] == b[0] and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


class _En:
    def __init__(self) -> None:
        self.phrases: List[Tuple[str, ...]] = []
        self.explicit: List[Tuple[re.Pattern, str]] = []
        for ln in (DATA / "phrases_en.txt").read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            if "=>" in ln:
                bad, good = (x.strip() for x in ln.split("=>", 1))
                self.explicit.append((re.compile(r"\b" + r"\s+".join(map(re.escape, bad.split())) + r"\b", re.I), good))
            else:
                self.phrases.append(tuple(ln.lower().split()))
        self.set = set(self.phrases)
        self.by_len: Dict[int, List[Tuple[str, ...]]] = {}
        for p in self.phrases:
            self.by_len.setdefault(len(p), []).append(p)

    def fix(self, text: str) -> str:
        for pat, good in self.explicit:
            text = pat.sub(lambda m, g=good: _keep_case(m.group(0), g), text)
        toks = list(_WORD.finditer(text))
        low = [t.group(0).lower() for t in toks]
        repl: List[Tuple[int, int, str]] = []
        i = 0
        while i < len(toks):
            done = False
            for n in sorted(self.by_len, reverse=True):
                if i + n > len(toks):
                    continue
                win = tuple(low[i:i + n])
                if win in self.set:
                    continue
                hits = []
                for p in self.by_len[n]:
                    diff = [k for k in range(n) if p[k] != win[k]]
                    if len(diff) == 1 and _en_alike(win[diff[0]], p[diff[0]]):
                        hits.append((p, diff[0]))
                if len(hits) == 1:
                    p, k = hits[0]
                    t = toks[i + k]
                    repl.append((t.start(), t.end(), _keep_case(t.group(0), p[k])))
                    i += n
                    done = True
                    break
            if not done:
                i += 1
        for a, b, w in reversed(repl):
            text = text[:a] + w + text[b:]
        return text


def _keep_case(src: str, good: str) -> str:
    if src[:1].isupper():
        return good[:1].upper() + good[1:]
    return good


_lock = threading.Lock()
_zh: Optional[_Zh] = None
_en: Optional[_En] = None


def _get_zh() -> _Zh:
    global _zh
    with _lock:
        if _zh is None:
            _zh = _Zh()
        return _zh


def _get_en() -> _En:
    global _en
    with _lock:
        if _en is None:
            _en = _En()
        return _en


def correct(text: str, lang: str) -> str:
    """辨識結果校正。lang＝Whisper 判定的語言（zh／en…）；其他語言原樣回傳。"""
    if not text:
        return text
    lang = (lang or "").lower()
    if lang.startswith("zh"):
        return _correct_zh(text)
    if lang.startswith("en"):
        return _get_en().fix(text)
    return text


def _correct_zh(text: str) -> str:
    from .zh_script import to_simplified, to_traditional_tw

    s = to_simplified(text)
    if len(s) != len(text):
        return text
    fixes = _get_zh().fix(s)
    if not fixes:
        return text
    out = text
    for i, idiom in fixes:
        seg = text[i:i + 4]
        good = idiom if seg == s[i:i + 4] else to_traditional_tw(idiom)
        if len(good) == 4:
            out = out[:i] + good + out[i + 4:]
    return out
