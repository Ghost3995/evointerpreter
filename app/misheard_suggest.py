"""v3.25 加詞視窗「常誤聽為」的候選：從最近的字幕原文裡，找出聽起來或拼起來像這個專有名詞的寫法。

只是候選（勾選框，預設都不勾）：使用者勾了才會寫進辨識修正，程式不會自己填、不會自己學。
全部在本機比對，不連網。一般小寫英文單字（bill、time）不列（learning.confusion_problem 的規則）。

英文：把字幕切成詞，取跟專有名詞差不多長的連續幾個詞，比「發音骨架」（去母音、清濁音不分：Cooper Netties ≈ Kubernetes）
      或拼字相似度。中文：同樣字數的連續漢字，每個字都同音或近音（台灣口音不分的聲母韻母），而且至少一個字不同。
"""
from __future__ import annotations

import difflib
import re
from typing import Dict, Iterable, List, Tuple

from . import zh_script
from .learning import confusion_problem

MAX_SUGGEST = 6
SPELL_RATIO = 0.72  # 拼字相似度門檻（去掉空白、小寫後）
MAX_WINDOW_WORDS = 4

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9'\-]*")
_HAN_RUN = re.compile(r"[㐀-鿿]+")
_HAN = re.compile(r"[㐀-鿿]")
_LATIN = re.compile(r"[A-Za-z]")
# 候選的頭尾不能是這些字（the Avex、is Zip 這種是「詞＋旁邊的字」，不是另一種寫法）
_EDGE_WORDS = frozenset("a an the is are was were be of to in on at for and or but with by it this that as i we you he she they".split())


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def sound_key(text: str) -> str:
    """英文的發音骨架：常見同音拼法歸一、清濁音不分、去掉第一個字母以外的母音、疊字縮成一個。"""
    w = _squash(text)
    w = w.replace("ph", "f").replace("ck", "k").replace("gh", "").replace("wh", "w").replace("qu", "kw")
    w = re.sub(r"c(?=[eiy])", "s", w).replace("c", "k").replace("q", "k").replace("x", "ks")
    w = w.translate(str.maketrans("bdgvzj", "ptkfss"))
    if not w:
        return ""
    head, rest = w[:1], re.sub(r"[aeiouyhw]", "", w[1:])
    if head in "aeiouy":
        head = "a"
    return re.sub(r"(.)\1+", r"\1", head + rest)


def _en_score(cand: str, term: str) -> float:
    a, b = _squash(cand), _squash(term)
    if not a or not b or a == b or min(len(a), len(b)) < 3:
        return 0.0
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    ka, kb = sound_key(cand), sound_key(term)
    if ka and ka == kb and len(kb) >= 3:
        return max(ratio, 0.9)
    key_ratio = difflib.SequenceMatcher(None, ka, kb).ratio() if len(kb) >= 4 else 0.0
    if key_ratio >= 0.85 and ratio >= 0.5:  # 骨架只差一個音、拼字也有一半像（Kuber Netis）
        return max(ratio, 0.8)
    return ratio if ratio >= SPELL_RATIO else 0.0


def _english(term: str, texts: Iterable[str]) -> Dict[str, Tuple[float, int]]:
    n = max(1, len(_WORD.findall(term)))
    sizes = [k for k in range(max(1, n - 1), min(MAX_WINDOW_WORDS, n + 2) + 1)]
    found: Dict[str, Tuple[float, int]] = {}
    term_words = [w.casefold() for w in _WORD.findall(term)]
    for text in texts:
        words = [m for m in _WORD.finditer(text or "")]
        low = [m.group(0).casefold() for m in words]
        for size in sizes:
            for i in range(len(words) - size + 1):
                win = low[i:i + size]
                if size > 1 and (win[0] in _EDGE_WORDS or win[-1] in _EDGE_WORDS):
                    continue
                # 裡面本來就有這個詞（The chancellor、chancellor spoke）：那是詞加上下文，不是聽錯
                if any(win[k:k + len(term_words)] == term_words for k in range(size - len(term_words) + 1)):
                    continue
                # 連續的詞：中間只能是空白（跨標點、跨中文的不算一個寫法）
                span = text[words[i].start():words[i + size - 1].end()]
                if size > 1 and re.search(r"[^A-Za-z0-9'\- ]", span):
                    continue
                score = _en_score(span, term)
                if score <= 0.0 or confusion_problem(span, term):
                    continue
                key = next((k for k in found if k.casefold() == span.casefold()), span)
                old = found.get(key, (0.0, 0))
                found[key] = (max(old[0], score), old[1] + 1)
    return found


def _chinese(term: str, texts: Iterable[str]) -> Dict[str, Tuple[float, int]]:
    from .phrase_fix import _get_zh

    zh = _get_zh()
    want = zh_script.to_simplified(term)
    n = len(want)
    if n < 2 or not all(_HAN.match(c) for c in want):
        return {}
    want_read = [zh.readings.get(c, set()) for c in want]
    found: Dict[str, Tuple[float, int]] = {}
    for text in texts:
        for run in _HAN_RUN.finditer(text or ""):
            shown = run.group(0)
            simp = zh_script.to_simplified(shown)
            if len(simp) != len(shown):  # 轉換後字數變了就不對位置：跳過
                continue
            for i in range(len(simp) - n + 1):
                win = simp[i:i + n]
                if win == want:
                    continue
                same = 0
                for c, w, wr in zip(win, want, want_read):
                    if c == w:
                        same += 1
                    elif not (wr and zh.readings.get(c, set()) & wr):
                        break
                else:
                    cand = shown[i:i + n]
                    if confusion_problem(cand, term):
                        continue
                    old = found.get(cand, (0.0, 0))
                    found[cand] = (0.9 + 0.1 * same / n, old[1] + 1)
    return found


def suggest(term: str, texts: Iterable[str], exclude: Iterable[str] = ()) -> List[str]:
    """回傳最多 MAX_SUGGEST 個「字幕裡出現過、像這個詞」的寫法（最像、出現最多次的在前）。沒有就回空的。"""
    term = (term or "").strip()
    if len(term) < 2:
        return []
    texts = [t for t in texts if t]
    if _HAN.search(term) and not _LATIN.search(term):
        found = _chinese(term, texts)
    elif _LATIN.search(term) and not _HAN.search(term):
        found = _english(term, texts)
    else:
        return []
    skip = {e.strip().casefold() for e in exclude if e and e.strip()} | {term.casefold()}
    ranked = sorted(((k, v) for k, v in found.items() if k.casefold() not in skip), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))
    out: List[str] = []
    for cand, _ in ranked:
        # 「Cooper Netties」已列就不再列它的一部分或多帶一個詞的版本
        if any(cand.casefold() in o.casefold() or o.casefold() in cand.casefold() for o in out):
            continue
        out.append(cand)
        if len(out) >= MAX_SUGGEST:
            break
    return out
