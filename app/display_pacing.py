"""v3.14：字幕顯示節奏（看語速調整停留時間、短句合併）。

純邏輯、不碰 Qt，`SubtitleListModel` 呼叫；時間一律由呼叫端傳入（monotonic 秒），測試可用假時鐘。

規則（v3.14）：
- 已定稿（白字）的句子至少留在畫面 `need_s()` 秒才會被新句子擠掉；`need_s` 依句長算閱讀時間，
  語速越快（最近 20 秒的譯文字數／秒）越短，但永遠不少於 `MIN_DWELL_S`。
- 新句子還沒有可讀的譯文（只有「即時辨識中」）時，不擠掉還沒讀完的白字。
- v3.23（電影模式選了一句，偶爾被推成兩句）：畫面行數永遠不超過使用者設定的句數（`MAX_EXTRA` = 0）。
  舊白字還沒讀完時，新句子先等（有可讀譯文時最多等 `DEFER_READABLE_MAX_S` 秒），絕不落後超過一句。
- 同一講者 1 秒內接著講的短句合併成一張卡（最多 `MERGE_MAX_PARTS` 段）。
"""

from __future__ import annotations

import re
from collections import deque
from typing import Deque, List, Optional, Sequence, Tuple

MIN_DWELL_S = 1.2  # 1.75 倍速測試的目標：每一行至少看得到 1.2 秒
MAX_DWELL_S = 4.0
BASE_DWELL_S = 0.5
READ_CPS = 17.0  # 一般字幕閱讀速度（拉丁字元／秒）；中日韓字元以 CJK_WEIGHT 換算
CJK_WEIGHT = 2.3
PACE_WINDOW_S = 20.0
NORMAL_PACE = 12.0  # 一般語速下的譯文加權字數／秒；超過就按比例縮短停留
MIN_PACE_FACTOR = 0.5
MAX_EXTRA = 0  # v3.23：不再多顯示一行舊句子（使用者設定的句數是鐵則，U1）
DEFER_READABLE_MAX_S = 0.8  # 新句子已經有可讀譯文時，最多等舊白字這麼久就換上
MERGE_WINDOW_S = 1.0
MERGE_MAX_W = 24.0  # 前一句加權字數不超過這個才算「短句」（約 10 個中文字或 4～5 個英文字）
MERGE_MAX_PARTS = 3


def is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (
        0x3040 <= o <= 0x30FF  # 假名
        or 0x3400 <= o <= 0x4DBF
        or 0x4E00 <= o <= 0x9FFF
        or 0xAC00 <= o <= 0xD7AF  # 韓文
        or 0xF900 <= o <= 0xFAFF
        or 0xFF00 <= o <= 0xFFEF  # 全形標點
        or 0x3000 <= o <= 0x303F
    )


def is_hangul(ch: str) -> bool:
    o = ord(ch)
    return 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F


def read_weight(text: str) -> float:
    """閱讀負擔：拉丁字元 1、中日韓字元 CJK_WEIGHT，空白不算。"""
    w = 0.0
    for ch in text or "":
        if ch.isspace():
            continue
        w += CJK_WEIGHT if is_cjk(ch) else 1.0
    return w


def join_text(a: str, b: str) -> str:
    """合併兩段字幕：兩邊都是中日文字時直接接，否則中間放一個空白（v3.23：韓文詞之間本來就有空白，不能黏在一起）。"""
    a = (a or "").rstrip()
    b = (b or "").lstrip()
    if not a:
        return b
    if not b:
        return a
    if is_cjk(a[-1]) and is_cjk(b[0]) and not (is_hangul(a[-1]) or is_hangul(b[0])):
        return a + b
    return a + " " + b


GUIDE_FRESH_WORDS = 3  # 原文顏色導讀：最新的幾個詞全亮
GUIDE_FRESH_CJK = 4


def fresh_start(prev: str, cur: str) -> int:
    """原文顏色導讀：回傳 cur 裡「剛辨識到」那段的起點（字元索引）；之前的字半透明。
    剛辨識到＝這次新增或改寫的部分，且至少包含最後 GUIDE_FRESH_WORDS 個詞（中日韓 GUIDE_FRESH_CJK 個字）。"""
    cur = cur or ""
    if not prev or not cur:
        return 0
    n = 0
    for a, b in zip(prev.lower(), cur.lower()):
        if a != b:
            break
        n += 1
    while 0 < n < len(cur) and not cur[n - 1].isspace() and not cur[n].isspace() and not is_cjk(cur[n - 1]) and not is_cjk(cur[n]):
        n -= 1  # 改寫在詞中間：退到詞首
    while n < len(cur) and cur[n].isspace():
        n += 1
    return max(0, min(n, fresh_tail_start(cur)))


def fresh_tail_start(cur: str) -> int:
    """最後 GUIDE_FRESH_WORDS 個詞（中日韓 GUIDE_FRESH_CJK 個字）的起點：導讀至少留這段全亮。"""
    cur = cur or ""
    i = len(cur)
    words = cjk = 0
    while i > 0:
        ch = cur[i - 1]
        if ch.isspace():
            i -= 1
            continue
        if is_cjk(ch):
            cjk += 1
            i -= 1
        else:
            while i > 0 and not cur[i - 1].isspace() and not is_cjk(cur[i - 1]):
                i -= 1
            words += 1
        if words >= GUIDE_FRESH_WORDS or cjk >= GUIDE_FRESH_CJK or (words + cjk / 1.5) >= GUIDE_FRESH_WORDS:
            break
    return max(0, i)


def map_index(prev: str, cur: str, pos: int) -> int:
    """prev 第 pos 個字在 cur 裡對應的位置（前面的字被改寫、標點換掉、長度變了也找得到同一個字）。"""
    if pos <= 0 or not prev or not cur:
        return 0
    from difflib import SequenceMatcher

    sm = SequenceMatcher(None, prev, cur, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if i1 <= pos < i2 or (pos == i2 == len(prev)):
            if tag == "equal":
                return j1 + (pos - i1)
            return j1 + min(pos - i1, j2 - j1)  # 在改寫的那段裡：對到改寫後的同一段
    return len(cur)


def advance_fresh(prev_from: int, prev: str, cur: str) -> int:
    """v3.23 導讀只能往前：導讀走到哪個字就鎖在那個字，之後部分結果改寫前面的字、
    合併卡前一句定稿重新整理，都不能退回去。最多推進到最後幾個詞之前（尾端永遠留一段全亮）。"""
    cur = cur or ""
    k = fresh_start(prev, cur)
    if prev_from > 0:
        k = max(k, map_index(prev, cur, prev_from))
    return max(0, min(k, fresh_tail_start(cur)))


class PaceTracker:
    """最近 PACE_WINDOW_S 秒定稿的譯文加權字數，算出語速與停留時間。"""

    def __init__(self) -> None:
        self._log: Deque[Tuple[float, float]] = deque()

    def note(self, now: float, text: str) -> None:
        w = read_weight(text)
        if w > 0:
            self._log.append((now, w))
        self._drop_old(now)

    def _drop_old(self, now: float) -> None:
        while self._log and now - self._log[0][0] > PACE_WINDOW_S:
            self._log.popleft()

    def pace(self, now: float) -> float:
        """加權字數／秒；資料不到兩句時回傳 0（視為一般語速）。"""
        self._drop_old(now)
        if len(self._log) < 2:
            return 0.0
        span = max(5.0, now - self._log[0][0])
        return sum(w for _, w in self._log) / span

    def factor(self, now: float) -> float:
        p = self.pace(now)
        if p <= NORMAL_PACE:
            return 1.0
        return max(MIN_PACE_FACTOR, NORMAL_PACE / p)

    def need_s(self, now: float, text: str) -> float:
        base = min(MAX_DWELL_S, BASE_DWELL_S + read_weight(text) / READ_CPS)
        return max(MIN_DWELL_S, base * self.factor(now))

    def reset(self) -> None:
        self._log.clear()


# ---------------------------------------------------------------- v3.22.1 導讀對準實際講到的字
GUIDE_DELAY_MIN_S = 0.3
GUIDE_DELAY_MAX_S = 3.0
GUIDE_DELAY_MARGIN_S = 0.15


GUIDE_DELAY_KEEP = 12
GUIDE_DELAY_PCT = 0.5  # v3.23：取中位數（3.22.1 取最大值，導讀整體比講者晚太多；晚到的詞改由追趕補上）


def delay_from_lags(lags: Sequence[float], pct: float = GUIDE_DELAY_PCT, margin: float = GUIDE_DELAY_MARGIN_S) -> float:
    if not lags:
        return 1.0
    xs = sorted(lags)
    v = xs[min(len(xs) - 1, max(0, int(round(pct * (len(xs) - 1)))))]
    return max(GUIDE_DELAY_MIN_S, min(GUIDE_DELAY_MAX_S, v + margin))


class GuideDelay:
    """導讀比實際說話晚多少秒（固定的延遲，讓分界照講者的節奏一個詞一個詞走）。
    取最近幾次「結果送到畫面時 − 最新那個詞講完的時間」的中位數＋一點餘裕（v3.23；3.22.1 取最大值太保守，
    整體落後講者 1 秒以上）。偶爾辨識慢、詞送到時已經過了該走到的時間，由 GuidePlan 用追趕速度補上，不會瞬間跳過去。"""

    def __init__(self, keep: int = GUIDE_DELAY_KEEP) -> None:
        self._lags: Deque[float] = deque(maxlen=keep)

    def note(self, lag_s: float) -> None:
        if 0.0 <= lag_s <= 10.0:
            self._lags.append(lag_s)

    def value(self) -> float:
        return delay_from_lags(list(self._lags))


# ---------------------------------------------------------------- v3.23 導讀每一句一定跑（使用者鐵則 U23）
GUIDE_CATCHUP_S_PER_UNIT = 0.06  # 追趕速度：每個中日韓字（或約 3 個英文字母）至少 0.06 秒，約講話速度的 3～4 倍，看得出在跑
GUIDE_MIN_STEP_S = 0.04
GUIDE_FINAL_MIN_S = 0.5  # 定稿時還沒走完：至少再跑 0.5 秒
GUIDE_FINAL_MAX_S = 3.0  # 定稿後最多 3 秒內走完
GUIDE_UNTIMED_MIN_S = 0.25
GUIDE_UNTIMED_MAX_S = 1.5


_CJK_RE = re.compile("[぀-ヿ㐀-䶿一-鿿가-힯豈-﫿＀-￯　-〿]")
_SPACE_RE = re.compile("[^\S　]")


def guide_units(text: str) -> float:
    """導讀追趕用的「字量」：中日韓一字 1、其他非空白字 0.3（跟 is_cjk 同一組範圍）。"""
    if not text:
        return 0.0
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk - len(_SPACE_RE.findall(text))
    return cjk + 0.3 * other


def _remap_end(old: str, new: str, k: int) -> int:
    """舊文字前 k 個字讀到的地方，在新文字裡的位置：用最後一個「字」對位（句尾標點、空白不算），
    否則「on the menu.」的句點會對到新文字最後的句點，分界一下跳到整句結尾。"""
    while k > 0 and not old[k - 1].isalnum():
        k -= 1
    if k <= 0:
        return 0
    if new.startswith(old[:k]):  # 最常見：後面接上新的字，前面沒改
        return k
    return min(len(new), map_index(old, new, k - 1) + 1)


class GuidePlan:
    """一張卡的導讀分界路線：((字元位置, 該走到這裡的時間 epoch 秒), ...)，兩者都只往後。
    畫面（QML）照這些節點線性內插往前推；每次卡片更新都從「現在應該在的位置」重新規劃：
    - 有 Whisper 詞時間：照每個詞講完的時間＋固定延遲走；那個時間已經過了就用追趕速度補上（不瞬間跳）。
    - 沒有詞時間（雲端辨識）：往「剛辨識到」的分界推，動畫時間＝上次更新到這次的間隔。
    - 定稿：一定走到句尾才結束（鐵則 U23：導讀開著就每一句都要跑，可以快、可以慢，不能完全沒跑）；
      還沒走的部分照剩下的詞時間，沒有就用追趕速度，至少跑 GUIDE_FINAL_MIN_S、最多 GUIDE_FINAL_MAX_S。
    走到句尾的定稿卡恢復單一顏色（QML 判斷）。"""

    def __init__(self) -> None:
        self.text = ""
        self.knots: List[Tuple[float, float]] = []
        self.is_final = False
        self.settled = False  # v3.24：下一句的導讀開始了 → 這張卡立刻補滿、之後不再導讀（一次只有一句在導讀）
        self._last = 0.0

    def position(self, now: float) -> float:
        k = self.knots
        if not k:
            return 0.0
        if now <= k[0][1]:
            return k[0][0]
        for (i0, t0), (i1, t1) in zip(k, k[1:]):
            if now < t1:
                return i0 + (i1 - i0) * ((now - t0) / (t1 - t0)) if t1 > t0 else i1
        return k[-1][0]

    def finished(self, now: float) -> bool:
        return self.is_final and bool(self.knots) and self.position(now) >= len(self.text)

    def running(self, now: float) -> bool:
        """分界還沒走到句尾（還在導讀或還要繼續走）。"""
        return not self.settled and bool(self.text) and (not self.knots or self.position(now) < len(self.text) or self.knots[-1][1] > now)

    def settle(self, now: float) -> None:
        """v3.24（下一句已經在導讀，上一句還在慢慢跑）：立刻走到句尾，之後的更新也不再導讀。"""
        self.settled = True
        self.knots = [(float(len(self.text)), now)]

    def update(self, text: str, marks: Sequence[Tuple[int, float]], fresh_target: int, is_final: bool, now: float) -> List[Tuple[float, float]]:
        text = text or ""
        was_done = self.finished(now)
        pos = self.position(now)
        old = self.text
        remaining = [(i, t) for i, t in self.knots if t > now]
        if old and text != old:
            # 走到舊文字句尾＝走到舊文字最後一個字在新文字裡的位置（不是新文字的句尾：後面接上的新詞還沒講到）
            base = min(int(pos), len(old))
            pos = _remap_end(old, text, base) + (pos - base if base < len(old) else 0.0) if base > 0 else pos
            remaining = [(_remap_end(old, text, min(int(i), len(old))), t) for i, t in remaining]
        elif not old:
            pos = 0.0
        pos = max(0.0, min(float(len(text)), pos))
        gap = max(GUIDE_UNTIMED_MIN_S, min(GUIDE_UNTIMED_MAX_S, now - self._last)) if self._last else 0.6
        self._last = now
        self.text, self.is_final = text, bool(is_final)
        if self.settled:  # 下一句已經開始導讀：這張卡全亮，不再跑
            self.knots = [(float(len(text)), now)]
            return self.knots
        if is_final and was_done:  # 已經走完的定稿卡（例如「修正這句」改了原文）：不重跑
            self.knots = [(float(len(text)), now)]
            return self.knots
        if marks:
            targets = [(float(i), float(t)) for i, t in marks]
        elif is_final:
            targets = remaining
        else:
            targets = remaining + ([(float(fresh_target), now + gap)] if fresh_target > pos else [])
        if is_final:
            targets = targets + [(float(len(text)), now)]
        knots = [(pos, now)]
        for i, t in sorted(targets):
            i = min(float(len(text)), i)
            pi, pt = knots[-1]
            if i <= pi:
                continue
            need = max(GUIDE_MIN_STEP_S, guide_units(text[int(pi):int(i)]) * GUIDE_CATCHUP_S_PER_UNIT)
            knots.append((i, max(t, pt + need)))
        if is_final and len(knots) > 1:
            span = knots[-1][1] - now
            want = min(GUIDE_FINAL_MAX_S, max(GUIDE_FINAL_MIN_S, span))
            if span > 0 and abs(want - span) > 1e-6:
                knots = [(i, now + (t - now) * want / span) for i, t in knots]
        self.knots = knots
        return knots


def word_offsets(words: Sequence[Tuple[str, float, float]]) -> Tuple[str, List[Tuple[int, float]]]:
    """Whisper 的詞（文字, 開始秒, 結束秒）→（接起來的原始文字, [(這個詞結束的字元位置, 結束秒)]）。"""
    raw = ""
    out: List[Tuple[int, float]] = []
    for text, _start, end in words:
        raw += text or ""
        out.append((len(raw), float(end)))
    lead = len(raw) - len(raw.lstrip())
    return raw.strip(), [(max(0, k - lead), e) for k, e in out if k - lead > 0]


def word_marks(raw: str, offsets: Sequence[Tuple[int, float]], t0: float, original: str, delay_s: float) -> Tuple[Tuple[int, float], ...]:
    """把詞的結束位置對到畫面上的原文（辨識後還會轉繁體、改錯字、整理標點，用 map_index 找同一個字），
    回傳 ((原文字元位置, 該走到這裡的時間 epoch 秒), ...)：時間＝講完那個詞的時間＋固定延遲。位置與時間都只往後。"""
    if not raw or not original or not offsets:
        return ()
    marks: List[Tuple[int, float]] = []
    last_i, last_t = 0, 0.0
    for k, end in offsets:
        i = min(len(original), map_index(raw, original, k - 1) + 1) if k < len(raw) else len(original)
        t = t0 + end + delay_s
        if i > last_i:
            t = max(t, last_t)
            marks.append((i, t))
            last_i, last_t = i, t
    return tuple(marks)


def shift_marks(marks: Optional[Sequence[Tuple[int, float]]], offset: int) -> Tuple[Tuple[int, float], ...]:
    return tuple((i + offset, t) for i, t in (marks or ()))
