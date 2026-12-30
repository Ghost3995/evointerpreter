"""v3.15 越用越聰明：使用者糾正過的字幕記下來，之後自動套用（全部只存在這台電腦，不上傳）。

三種記憶（learned.json，與 config.json 同資料夾）：
- asr_fixes：辨識錯字 → 正確寫法（例「應體」→「硬體」），每次辨識結果都套用（即時與定稿都套）。
- tm：翻譯記憶，整句原文（正規化後）→ 使用者改過的譯文；同一句再出現時直接用，不送翻譯引擎。
- mt_fixes：譯文用詞 → 使用者要的用詞（例「建筑」→「版本」），每次譯文都套用。

學習來自 `diff_changes()`：比對使用者改前改後的句子，只取短的替換（≤ MAX_SPAN），
中日韓文字至少 2 個字（單字替換會往前後擴張成 2 個字，避免把所有「應」都換掉），英文以整個單字為單位。
"""

from __future__ import annotations

import difflib
import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import config as cfg_mod
from . import safe_file
from .diagnostics import get_logger

_log = get_logger("tlt.learning")

KINDS = ("asr_fixes", "tm", "mt_fixes")
MAX_SPAN = 16  # 一次替換最長幾個字元（超過視為整句改寫，只進翻譯記憶）
MAX_TM = 3000
MAX_FIXES = 1000
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\-]*|[぀-ヿ㐀-鿿가-힯]|\s+|.", re.DOTALL)


def normalize_sentence(text: str) -> str:
    """翻譯記憶的鍵：忽略大小寫、標點、多餘空白（「Good morning, everyone!」＝「good morning everyone」）。"""
    t = re.sub(r"[^\w぀-ヿ㐀-鿿가-힯]+", " ", text.casefold())
    return re.sub(r"\s+", " ", t).strip()


def _tokens(text: str) -> List[str]:
    return _TOKEN.findall(text)


@dataclass(frozen=True)
class Change:
    kind: str  # asr_fixes／tm／mt_fixes
    src: str
    dst: str

    def describe(self) -> str:
        if self.kind == "asr_fixes":
            return f"以後辨識成「{self.src}」都改成「{self.dst}」"
        if self.kind == "mt_fixes":
            return f"以後譯文裡的「{self.src}」都改成「{self.dst}」"
        return f"這句以後都翻成「{self.dst}」"


def _is_word(tok: str) -> bool:
    return bool(re.match(r"[A-Za-z0-9]", tok))


_COMMON_WORD = re.compile(r"[a-z][a-z'\-]*")


def is_common_word(text: str) -> bool:
    """全小寫的單一英文字（bill、time、right）多半是一般用字：單獨拿來全域替換會改壞正常句子。"""
    return bool(_COMMON_WORD.fullmatch(text.strip()))


def confusion_problem(misheard: str, term: str) -> str:
    """快速加詞「常誤聽為」的條目能不能收；回傳空字串＝可以，否則是給使用者看的原因。"""
    m = misheard.strip()
    if not m or m.casefold() == term.strip().casefold():
        return "跟專有名詞一樣"
    if len(m) > MAX_SPAN:
        return "太長"
    if _CJK.search(m) and len(m) < 2:
        return "中文至少要 2 個字"
    if is_common_word(m):
        return "一般小寫英文字需要上下文（請照字幕上的寫法，或用右鍵「修正這句」）"
    return ""


def _widen_latin(a: List[str], b: List[str], i1: int, i2: int, j1: int, j2: int) -> Optional[Tuple[int, int, int, int]]:
    """一般小寫英文字的替換帶上前一個（沒有就後一個）相同的字當上下文：bill→build 學成 new bill→new build。"""
    k, m = i1 - 1, j1 - 1
    while k >= 0 and m >= 0 and a[k] == b[m] and not _is_word(a[k]):
        k, m = k - 1, m - 1
    if k >= 0 and m >= 0 and a[k] == b[m] and _is_word(a[k]):
        return k, i2, m, j2
    k, m = i2, j2
    while k < len(a) and m < len(b) and a[k] == b[m] and not _is_word(a[k]):
        k, m = k + 1, m + 1
    if k < len(a) and m < len(b) and a[k] == b[m] and _is_word(a[k]):
        return i1, k + 1, j1, m + 1
    return None


def diff_changes(old: str, new: str) -> List[Tuple[str, str]]:
    """改前 → 改後的短替換清單 [(錯, 對)]；整句大改（替換超過 MAX_SPAN）回傳空清單。"""
    a, b = _tokens(old.strip()), _tokens(new.strip())
    if not a or not b or a == b:
        return []
    out: List[Tuple[str, str]] = []
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        if op != "replace":
            continue  # 純刪除／純新增無法安全地套到別的句子
        # 中日韓單字：往前後擴張到 2 個字（兩邊同步），讓替換有上下文
        while (i2 - i1 < 2 or j2 - j1 < 2) and all(_CJK.match(t) for t in a[i1:i2] + b[j1:j2]):
            if i1 > 0 and j1 > 0 and a[i1 - 1] == b[j1 - 1] and _CJK.match(a[i1 - 1]):
                i1, j1 = i1 - 1, j1 - 1
            elif i2 < len(a) and j2 < len(b) and a[i2] == b[j2] and _CJK.match(a[i2]):
                i2, j2 = i2 + 1, j2 + 1
            else:
                break
        if not _CJK.search("".join(a[i1:i2])) and is_common_word("".join(a[i1:i2])):
            wide = _widen_latin(a, b, i1, i2, j1, j2)
            if wide is None:
                continue  # 沒有上下文可帶：不學（避免把所有 bill 都換掉）
            i1, i2, j1, j2 = wide
        src, dst = "".join(a[i1:i2]).strip(), "".join(b[j1:j2]).strip()
        if not src or not dst or len(src) > MAX_SPAN or len(dst) > MAX_SPAN:
            return []
        if _CJK.search(src) and len(src) < 2:
            continue
        if not _CJK.search(src) and not any(_is_word(t) for t in a[i1:i2]):
            continue  # 只改標點不學
        out.append((src, dst))
    return out


def _keep_case(found: str, dst: str) -> str:
    """句首大寫的「The bill」換成「The build」，不變成「the build」。"""
    if found[:1].isupper() and dst[:1].islower():
        return dst[:1].upper() + dst[1:]
    return dst


def _replace_all(text: str, fixes: Dict[str, str]) -> str:
    if not fixes or not text:
        return text
    for src in sorted(fixes, key=len, reverse=True):  # 長的先換，避免短詞先吃掉長詞的一部分
        dst = fixes[src]
        if _CJK.search(src):
            text = text.replace(src, dst)
        else:
            text = re.sub(r"(?<![A-Za-z0-9])" + re.escape(src) + r"(?![A-Za-z0-9])", lambda m, d=dst: _keep_case(m.group(0), d), text, flags=re.IGNORECASE)
    return text


class LearnedMemory:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or (cfg_mod.USER_DATA_DIR / "learned.json")
        self._lock = threading.Lock()
        self._data: Dict[str, Dict[str, str]] = {k: {} for k in KINDS}
        self._dismissed: List[str] = []  # 專有名詞建議按過「不用了」的詞（不再建議）
        self._busy = False  # v3.74（#102）：開啟時檔案被鎖住、還沒讀到原本的內容 → 讀到併好之前不寫檔
        self._load()

    # ------------------------------------------------------------------ 存取
    def _load(self, wait_s: float = safe_file.DATA_WAIT_S) -> None:
        self._busy = False
        try:
            raw = json.loads(safe_file.read_text(self.path, wait_s))
            if not isinstance(raw, dict):
                raise ValueError("root is not an object")
        except FileNotFoundError:
            return
        except safe_file.FileBusy as exc:
            self._busy = True
            _log.warning("learned.json cannot be read now (%s); left untouched, merged when it can be read", exc)
            return
        except Exception:
            _log.warning("learned.json unreadable; starting empty (kept as learned.broken.json)")
            try:
                os.replace(self.path, self.path.with_name("learned.broken.json"))
            except OSError:
                pass
            return
        for k in KINDS:
            v = raw.get(k)
            if isinstance(v, dict):
                self._data[k] = {str(a): str(b) for a, b in v.items() if str(a).strip() and str(b).strip()}
        d = raw.get("dismissed_terms")
        if isinstance(d, list):
            self._dismissed = [str(x) for x in d if str(x).strip()][-MAX_FIXES:]

    def _merge_original_locked(self) -> bool:
        """v3.74（#102）：開啟時沒讀到的原檔現在讀得到就併進來（這次學到的優先）。還是讀不到回 False。"""
        if not self._busy:
            return True
        mine, mine_dismissed = self._data, self._dismissed
        self._data, self._dismissed = {k: {} for k in KINDS}, []
        self._load(wait_s=0.0)
        for k in KINDS:
            for a, b in mine[k].items():
                self._data[k].pop(a, None)
                self._data[k][a] = b
        have = {t.casefold() for t in self._dismissed}
        self._dismissed = (self._dismissed + [t for t in mine_dismissed if t.casefold() not in have])[-MAX_FIXES:]
        return not self._busy

    def recover(self) -> None:
        """開始監聽、結束程式、搬家匯入前呼叫：開啟時沒讀到的原檔讀得到了就併好存檔；平常什麼都不做。"""
        with self._lock:
            if self._busy and self._merge_original_locked():
                try:
                    self._save_locked()
                except OSError as exc:  # 讀得到、暫時寫不進去：已經併在記憶體裡，下次學到東西時再寫
                    _log.warning("learned.json not saved yet: %s", type(exc).__name__)

    def _save_locked(self) -> None:
        if not self._merge_original_locked():
            _log.warning("learned.json still cannot be read; kept in memory, not saved")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, **self._data, "dismissed_terms": self._dismissed}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def reload(self) -> None:
        """v3.64 搬家匯入後重讀 learned.json。"""
        with self._lock:
            self._data = {k: {} for k in KINDS}
            self._dismissed = []
            self._load()

    def items(self, kind: str) -> Dict[str, str]:
        with self._lock:
            return dict(self._data[kind])

    def counts(self) -> Dict[str, int]:
        with self._lock:
            return {k: len(v) for k, v in self._data.items()}

    def remove(self, kind: str, key: str) -> None:
        with self._lock:
            if self._data[kind].pop(key, None) is not None:
                self._save_locked()

    def clear(self) -> None:
        with self._lock:
            self._data = {k: {} for k in KINDS}
            self._dismissed = []
            self._busy = False  # 使用者要清空：不用把原檔併回來
            self._save_locked()

    def dismissed_terms(self) -> List[str]:
        with self._lock:
            return list(self._dismissed)

    def dismiss_terms(self, terms: List[str]) -> None:
        """專有名詞建議按「不用了」：這些詞以後不再建議。"""
        with self._lock:
            have = {t.casefold() for t in self._dismissed}
            new = [t for t in terms if t.strip() and t.casefold() not in have]
            if new:
                self._dismissed = (self._dismissed + new)[-MAX_FIXES:]
                self._save_locked()

    # ------------------------------------------------------------------ 套用（翻譯／辨識執行緒）
    def apply_asr(self, text: str) -> str:
        with self._lock:
            fixes = self._data["asr_fixes"]
            return _replace_all(text, fixes) if fixes else text

    def apply_mt(self, text: str) -> str:
        with self._lock:
            fixes = self._data["mt_fixes"]
            return _replace_all(text, fixes) if fixes else text

    def tm_lookup(self, src: str) -> Optional[str]:
        key = normalize_sentence(src)
        if not key:
            return None
        with self._lock:
            return self._data["tm"].get(key)

    # ------------------------------------------------------------------ 學習（UI 執行緒）
    @staticmethod
    def propose(original: str, new_original: str, translation: str, new_translation: str) -> List[Change]:
        """使用者改完一句後可以學到的東西（給對話框列出、讓使用者勾選）。"""
        out: List[Change] = []
        for s, d in diff_changes(original, new_original):
            out.append(Change("asr_fixes", s, d))
        if new_translation.strip() and new_translation.strip() != translation.strip():
            for s, d in diff_changes(translation, new_translation):
                out.append(Change("mt_fixes", s, d))
            src = new_original.strip() or original.strip()
            if normalize_sentence(src):
                out.append(Change("tm", src, new_translation.strip()))
        return out

    def learn(self, changes: List[Change]) -> int:
        n = 0
        with self._lock:
            for c in changes:
                if c.kind == "tm":
                    key, cap = normalize_sentence(c.src), MAX_TM
                else:
                    key, cap = c.src, MAX_FIXES
                if not key or c.kind not in self._data:
                    continue
                bucket = self._data[c.kind]
                n += 1
                if c.kind != "tm" and bucket.get(c.dst) == key:
                    bucket.pop(c.dst, None)  # 改回原樣（之前學錯又改回來）＝兩條都不要
                    continue
                bucket.pop(key, None)
                bucket[key] = c.dst
                while len(bucket) > cap:  # 太多時丟最舊的
                    bucket.pop(next(iter(bucket)))
            if n:
                self._save_locked()
        if n:
            _log.info("Learned %d corrections (asr %d, tm %d, mt %d)", n, *[len(self._data[k]) for k in KINDS])
        return n


_shared: Optional[LearnedMemory] = None
_shared_lock = threading.Lock()


def shared() -> LearnedMemory:
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = LearnedMemory()
        return _shared
