"""v3.48 會議生詞本（藍圖 3.48：「會中較難英文詞自動收集，附本機辭典解釋與原句，會後複習或匯出，全程本機」）。

哪些字算「生詞」（`hard_words`）：英文原句裡的一般字（不是人名、產品名：大寫開頭而小寫形不是一般字的跳過），
是真的英文字（`words_en_common.txt`，SCOWL size 50），但不是基本字（`words_en_basic.txt`，SCOWL size 10+20）；
4 個字母以上、沒有撇號（don't、it's）、不是口語填充詞或髒話、不在使用者的詞彙表裡。
用 AMI 四場會議挑過大小：每場 20–50 個（crocodile、intuition、kinetic、titanium、transcription…）。

只有英文原句（對方講的；雙向對話「我」講的不算），只存在這台電腦（`USER_DATA_DIR/vocab_book.json`），
log 只有數字（U15）。解釋只查本機辭典（`term_dicts.lookup`，不連網；沒裝辭典就沒有解釋，提示到 📦 下載，U27）。

v3.68 間隔複習（藍圖 3.68「生詞本加間隔複習（今天該複習幾個）」）：每個字有一個盒子（box）和下次該複習的日子（due）。
記得 → 盒子往上一格，隔 `INTERVALS_DAYS` 天再出現（以這台電腦的日期算，從當天 0 點起）；還不熟 → 回到第 0 格、今天再來。
「今天的複習」= 到期的舊字（due 在今天結束前）+ 新字最多 `NEW_PER_DAY` 個（聽到次數多的先）；新字一天只排這麼多，
免得一場會議收了 40 個字隔天全部擠進來。沒有到期的字時可以「多練一輪」（3.48 的順序）。
Anki 匯出（`export_anki`）：Anki 2.1.55 起的檔頭（#separator、#html、#tags、#columns），正面是字和例句（字加粗），
背面是解釋和例句的翻譯，例句最多 `MAX_EXAMPLES` 句。
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set

from . import safe_file, term_prep
from .diagnostics import get_logger

_log = get_logger("vocab")

DATA = Path(__file__).resolve().parent / "data"
BOOK_NAME = "vocab_book.json"
MAX_WORDS = 3000  # 超過時刪最久沒出現、還沒學會的
MAX_EXAMPLES = 3  # 每個字留幾個例句（最先聽到的）
MAX_EXAMPLE_CHARS = 300
MIN_LETTERS = 4
SAVE_EVERY = 20  # 每收到幾個新字存一次（不用計時器；停止與關程式也會存）
INTERVALS_DAYS = (1, 2, 4, 7, 15, 30, 60)  # v3.68：第 1、2…格記得之後隔幾天再複習
NEW_PER_DAY = 10  # v3.68：每天最多排進幾個沒複習過的字
ANKI_TAG = "TLT-vocab"

# 口語、填充詞、英式／口語拼法（SCOWL 50 有但不值得背）、髒話
SKIP = set("""
okay yeah yep yup nope gonna wanna gotta kinda sorta dunno lemme gimme alright hmm hmmm umm uhh ahh ooh wow whoa
ooops oops huh mmm shh cheers bloody damn damned dammit hell shit crap fuck fucking bitch ass arse bollocks bugger
blah yay hey hiya bra tampon nipple cripple anti amen
""".split())
# 現代常用、SCOWL 20 沒收的字（會議裡天天講，不算生詞）
EXTRA_BASIC = set("""
email emails website online offline anytime screenshot laptop smartphone toolbar toolkit backup download upload login
logout internet app apps whiteboard recap okay feedback update updates webcam headset wifi password username ebook
""".split()) | term_prep._EXTRA_COMMON  # noqa: SLF001
# 還原成原形只用文法變化（-s、-ed、-ing），不去掉 -ment、-ness 這類（procurement 不是 procure）
_GRAMMAR = (("ies", "y"), ("es", ""), ("s", ""), ("ied", "y"), ("ed", "e"), ("ed", ""), ("ing", "e"), ("ing", ""))

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z'’]*(?:-[A-Za-z]+)*")
_SENT_START_RE = re.compile(r"(^|[.!?]\s+)$")

_BASIC: Optional[Set[str]] = None


def basic_words() -> Set[str]:
    global _BASIC
    if _BASIC is None:
        words: Set[str] = set()
        try:
            for ln in (DATA / "words_en_basic.txt").read_text(encoding="ascii", errors="ignore").splitlines():
                if ln and not ln.startswith("#"):
                    words.add(ln.strip())
        except OSError:
            pass
        _BASIC = words | EXTRA_BASIC
    return _BASIC


def base_form(w: str) -> str:
    """把一般的變化形還原成字表裡的字（meetings → meeting、prioritized → prioritize）；還原不了就原樣。"""
    common = term_prep.common_words()
    for suf, rep in _GRAMMAR:
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            b = w[: -len(suf)] + rep
            if b in common:
                return b
            if suf in ("ed", "ing") and len(b) >= 4 and b[-1] == b[-2] and term_prep.derivable(b[:-1], common):  # clapping → clap
                return b[:-1]
    if w in common:
        return w
    if w.endswith(("ies", "ied")) and len(w) > 5:  # 字表沒有、但兩個形都會出現的（disfluencies／disfluency）
        return w[:-3] + "y"
    if w.endswith("s") and not w.endswith("ss") and len(w) > 5:
        return w[:-1]
    return w


def is_hard(word: str) -> bool:
    w = word.lower()
    if len(w) < MIN_LETTERS or not w.isalpha() or w in SKIP:
        return False
    common = term_prep.common_words()
    if not term_prep.derivable(w, common):  # 不是一般英文字（人名、錯字、聽錯的、很專門的字）
        return False
    return not term_prep.derivable(w, basic_words())


def hard_words(text: str, known: Iterable[str] = ()) -> List[str]:
    """一句英文裡的生詞（還原後的字，照出現順序、不重複）。known＝不要收的（學會的、詞彙表裡的；小寫）。"""
    skip = {k.lower() for k in known}
    out: List[str] = []
    for m in _TOKEN_RE.finditer(text or ""):
        tok = m.group(0)
        if "'" in tok or "’" in tok:
            continue
        parts = tok.split("-")
        for i, part in enumerate(parts):
            if part[:1].isupper():
                first = i == 0 and _SENT_START_RE.search(text[: m.start()]) is not None
                if not first or part[1:].lower() != part[1:]:  # 句中大寫＝名字；全大寫＝縮寫
                    continue
            w = part.lower()
            if not is_hard(w):
                continue
            b = base_form(w)
            if b in skip or w in skip or b in SKIP or b in out:
                continue
            out.append(b)
    return out


def _is_english(item) -> bool:
    lang = (getattr(item, "language", "") or "").lower()
    text = getattr(item, "original", "") or ""
    letters = sum(c.isascii() and c.isalpha() for c in text)
    return lang.startswith("en") and letters >= max(3, len(text.replace(" ", "")) // 2)


class VocabBook:
    """生詞本。資料只在這台電腦；所有方法都可以從任何執行緒呼叫。"""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self._clock = clock
        self._lock = threading.RLock()
        self.words: Dict[str, dict] = {}
        self.session: List[str] = []  # 這場會議新收到或又出現的字（順序）
        self._unsaved = 0
        self.daily = {"date": "", "new": 0}  # v3.68：今天已經開始學的新字數
        self._busy = False  # v3.74（#102）：開啟時檔案被鎖住、還沒讀到原本的內容 → 讀到併好之前不寫檔
        self._load()

    # -- 存讀 --------------------------------------------------------------
    def _load(self, wait_s: float = safe_file.DATA_WAIT_S) -> None:
        self._busy = False
        try:
            data = json.loads(safe_file.read_text(self.path, wait_s))
        except FileNotFoundError:
            return
        except safe_file.FileBusy as exc:
            self._busy = True
            _log.warning("Vocabulary book cannot be read now (%s); left untouched, merged when it can be read", exc)
            return
        except ValueError:
            _log.warning("Vocabulary book unreadable; starting empty (kept as %s.broken.json)", self.path.stem)
            try:
                os.replace(self.path, self.path.with_name(f"{self.path.stem}.broken.json"))
            except OSError:
                pass
            return
        words = data.get("words") if isinstance(data, dict) else None
        if not isinstance(words, dict):
            return
        d = data.get("daily")
        if isinstance(d, dict) and isinstance(d.get("date"), str):
            try:
                self.daily = {"date": d["date"][:10], "new": max(0, int(d.get("new") or 0))}
            except (TypeError, ValueError):
                pass
        for k, e in list(words.items())[: MAX_WORDS * 2]:
            if isinstance(k, str) and isinstance(e, dict) and k.isalpha():
                ex = [x for x in (e.get("examples") or []) if isinstance(x, dict)][:MAX_EXAMPLES]
                self.words[k] = {
                    "word": str(e.get("word") or k)[:40], "count": int(e.get("count") or 1),
                    "first": float(e.get("first") or 0), "last": float(e.get("last") or 0),
                    "known": bool(e.get("known")), "gloss": str(e.get("gloss") or "")[:200],
                    "seen": int(e.get("seen") or 0), "ok": int(e.get("ok") or 0),
                    # v3.68：3.48 的檔沒有 box／due；複習過的字當作今天到期（第 0 格），沒複習過的是新字
                    "box": max(0, min(len(INTERVALS_DAYS), int(e.get("box") or 0))),
                    "due": float(e.get("due") or 0), "rev": float(e.get("rev") or 0),
                    "examples": [{"o": str(x.get("o") or "")[:MAX_EXAMPLE_CHARS], "t": str(x.get("t") or "")[:MAX_EXAMPLE_CHARS],
                                  "ts": float(x.get("ts") or 0)} for x in ex],
                }

    def reload(self) -> None:
        """v3.64 搬家匯入後重讀（這場收集的字如果還在就留在這場）。"""
        with self._lock:
            self.words = {}
            self._load()
            self.session = [k for k in self.session if k in self.words]
            self._unsaved = 0

    def _merge_original(self) -> bool:
        """v3.74（#102）：開啟時沒讀到的原檔現在讀得到就跟這次收集的併在一起。還是讀不到回 False。"""
        if not self._busy:
            return True
        mine, daily = self.words, self.daily
        self.words, self.daily = {}, {"date": "", "new": 0}
        self._load(wait_s=0.0)
        for k, e in mine.items():
            old = self.words.get(k)
            if old is None:
                self.words[k] = e
                continue
            old["count"] += e["count"]
            old["first"] = min(old["first"] or e["first"], e["first"])
            old["last"] = max(old["last"], e["last"])
            old["known"] = old["known"] or e["known"]
            old["gloss"] = old["gloss"] or e["gloss"]
            old["seen"] += e["seen"]
            old["ok"] += e["ok"]
            if e["rev"] > old["rev"]:
                old.update(box=e["box"], due=e["due"], rev=e["rev"])
            have = {x["o"] for x in old["examples"]}
            old["examples"] = (old["examples"] + [x for x in e["examples"] if x["o"] not in have])[:MAX_EXAMPLES]
        if daily["date"] == self.daily["date"]:
            self.daily["new"] += daily["new"]
        elif daily["date"] > self.daily["date"]:
            self.daily = daily
        self._trim()
        return not self._busy

    def recover(self) -> None:
        """開始監聽時呼叫：開啟時沒讀到的原檔讀得到了就併好存檔；平常什麼都不做。"""
        if self._busy:
            self.save()

    def save(self) -> None:
        with self._lock:
            if not self._merge_original():
                _log.warning("Vocabulary book still cannot be read; kept in memory, not saved")
                return
            data = {"version": 2, "words": self.words, "daily": dict(self.daily)}
            text = json.dumps(data, ensure_ascii=False)
            self._unsaved = 0
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".part")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            _log.warning("Vocabulary book not saved: %s", type(exc).__name__)

    # -- 收集 --------------------------------------------------------------
    def new_session(self) -> None:
        with self._lock:
            self.session = []

    def add_item(self, item, known_terms: Iterable[str] = ()) -> List[str]:
        """一句定稿（SubtitleItem）：英文原句才收；回傳這句收到的字。"""
        if not _is_english(item):
            return []
        return self.add_sentence(item.original, getattr(item, "translation", "") or "", known_terms)

    def add_sentence(self, original: str, translation: str = "", known_terms: Iterable[str] = ()) -> List[str]:
        with self._lock:
            known = {k for k, e in self.words.items() if e.get("known")}
        found = hard_words(original, known | {t.lower() for t in known_terms})
        if not found:
            return []
        now = self._clock()
        with self._lock:
            for w in found:
                e = self.words.get(w)
                if e is None:
                    e = self.words[w] = {"word": w, "count": 0, "first": now, "last": now, "known": False, "gloss": "",
                                         "seen": 0, "ok": 0, "box": 0, "due": 0.0, "rev": 0.0, "examples": []}
                    self._unsaved += 1
                e["count"] += 1
                e["last"] = now
                if len(e["examples"]) < MAX_EXAMPLES and all(x["o"] != original for x in e["examples"]):
                    e["examples"].append({"o": original[:MAX_EXAMPLE_CHARS], "t": translation[:MAX_EXAMPLE_CHARS], "ts": now})
                if w not in self.session:
                    self.session.append(w)
            self._trim()
            due = self._unsaved >= SAVE_EVERY
        if due:
            self.save()
        return found

    def _trim(self) -> None:
        if len(self.words) <= MAX_WORDS:
            return
        drop = sorted((k for k, e in self.words.items() if not e.get("known") and k not in self.session),
                      key=lambda k: self.words[k]["last"])
        for k in drop[: len(self.words) - MAX_WORDS]:
            del self.words[k]

    # -- 使用者動作 --------------------------------------------------------
    def set_known(self, word: str, known: bool = True) -> None:
        with self._lock:
            if word in self.words:
                self.words[word]["known"] = known
        self.save()

    def delete(self, word: str) -> None:
        with self._lock:
            self.words.pop(word, None)
            if word in self.session:
                self.session.remove(word)
        self.save()

    def reviewed(self, word: str, remembered: bool) -> None:
        """v3.68：記得 → 上一格、隔 INTERVALS_DAYS 天（從今天 0 點算）；還不熟 → 第 0 格、今天到期（這輪最後再看一次）。"""
        now = self._clock()
        with self._lock:
            e = self.words.get(word)
            if e is None:
                return
            if e["seen"] == 0:
                self._roll_day(now)
                self.daily["new"] += 1
            e["seen"] += 1
            e["ok"] += 1 if remembered else 0
            e["rev"] = now
            if remembered:
                e["box"] = min(len(INTERVALS_DAYS), e.get("box", 0) + 1)
                e["due"] = day_start(now) + INTERVALS_DAYS[e["box"] - 1] * 86400
            else:
                e["box"] = 0
                e["due"] = now
        self.save()

    def _roll_day(self, now: float) -> None:
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        if self.daily.get("date") != today:
            self.daily = {"date": today, "new": 0}

    # -- v3.68 今天的複習 ---------------------------------------------------
    def due_today(self) -> List[str]:
        """今天該複習的字：到期的舊字（早到期的、記得比例低的先）＋ 今天還能學的新字（聽到次數多的先）。"""
        now = self._clock()
        end = day_start(now) + 86400
        with self._lock:
            self._roll_day(now)
            live = [(k, e) for k, e in self.words.items() if not e["known"]]
            old = sorted((k for k, e in live if e["seen"] > 0 and e.get("due", 0) < end),
                         key=lambda k: (self.words[k].get("due", 0), self.words[k]["ok"] / max(1, self.words[k]["seen"])))
            sess = set(self.session)
            new = sorted((k for k, e in live if e["seen"] == 0),
                         key=lambda k: (-self.words[k]["count"], k not in sess, -self.words[k]["last"]))
            left = max(0, NEW_PER_DAY - int(self.daily.get("new", 0)))
            return old + new[:left]

    def today_counts(self) -> tuple:
        """(到期的舊字, 今天還排得進的新字)。"""
        keys = self.due_today()
        with self._lock:
            old = sum(1 for k in keys if self.words[k]["seen"] > 0)
        return old, len(keys) - old

    def next_due(self) -> Optional[float]:
        """下一個到期的日子（今天沒有字要複習時告訴使用者哪天再來）；沒有 → None。"""
        with self._lock:
            ds = [e["due"] for e in self.words.values() if not e["known"] and e["seen"] > 0]
        return min(ds) if ds else None

    def set_gloss(self, word: str, gloss: str) -> None:
        with self._lock:
            if word in self.words:
                self.words[word]["gloss"] = gloss[:200]

    # -- 給畫面 ------------------------------------------------------------
    def entries(self, which: str = "all") -> List[dict]:
        """which：session（這場）／all（全部，學會的除外）／learning（還不熟：沒學會）／known（學會的）。"""
        with self._lock:
            if which == "session":
                keys = [k for k in self.session if k in self.words]
            else:
                keys = sorted(self.words, key=lambda k: -self.words[k]["last"])
            out = []
            for k in keys:
                e = self.words[k]
                if which == "known" and not e["known"]:
                    continue
                if which in ("all", "learning", "session") and e["known"]:
                    continue
                out.append(dict(e, key=k, examples=[dict(x) for x in e["examples"]]))
        return out

    def review_order(self) -> List[str]:
        """複習順序：還沒學會的，記得比例低、看得少的先；同分時這場的先。"""
        with self._lock:
            keys = [k for k, e in self.words.items() if not e["known"]]
            sess = set(self.session)
            return sorted(keys, key=lambda k: (self.words[k]["ok"] / max(1, self.words[k]["seen"]),
                                               self.words[k]["seen"], k not in sess, -self.words[k]["last"]))

    def export_csv(self, which: str = "all") -> str:
        """CSV（UTF-8 加 BOM 由寫檔的人處理）：生詞、解釋、例句、例句譯文、次數 — Anki／Excel 都能匯入。"""
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(["word", "meaning", "example", "example_translation", "count"])
        for e in self.entries(which):
            ex = e["examples"][0] if e["examples"] else {"o": "", "t": ""}
            w.writerow([e["word"], e["gloss"], ex["o"], ex["t"], e["count"]])
        return buf.getvalue()


    def export_anki(self, which: str = "all") -> str:
        """v3.68 Anki 文字檔（Anki 2.1.55 起認得檔頭）：正面 = 字 + 例句（字加粗），背面 = 解釋 + 例句翻譯。"""
        import html as _html

        def para(sentence: str, word: str) -> str:
            return "".join(f"<b>{_html.escape(t)}</b>" if hit else _html.escape(t) for t, hit in highlight(sentence, word))

        buf = io.StringIO()
        buf.write("#separator:tab\n#html:true\n#tags:" + ANKI_TAG + "\n#columns:Front\tBack\n")
        w = csv.writer(buf, delimiter="\t", lineterminator="\n")
        for e in self.entries(which):
            exs = [x for x in e["examples"] if x.get("o")]
            front = f"<b>{_html.escape(e['word'])}</b>" + "".join(
                f"<br><br>{para(x['o'], e['key'])}" for x in exs)
            gloss = (e.get("gloss") or "").strip("—").strip()
            back = (_html.escape(gloss) if gloss else "") + "".join(
                f"<br><br>{_html.escape(x['t'])}" for x in exs if x.get("t") and x["t"] != x["o"])
            w.writerow([_clean_cell(front), _clean_cell(back.removeprefix("<br><br>") if not gloss else back)])
        return buf.getvalue()


def _clean_cell(s: str) -> str:
    return re.sub(r"[\t\r\n]+", " ", s)


def day_start(ts: float) -> float:
    """這台電腦的日期那一天的 0 點（間隔複習以日子算，不以 24 小時算：晚上複習的字隔天早上就到期）。"""
    lt = time.localtime(ts)  # 不用 mktime：時鐘很早（1970 年初）時 Windows 的 mktime 會 OverflowError
    return float(ts) - (lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec) - (ts % 1)


def gloss_for(word: str, target_lang: str, lookup=None) -> str:
    """本機辭典的解釋（最多 3 個譯法，用「；」接）；沒裝辭典、目標不是中文或查不到 → ""。不連網。"""
    if lookup is None:
        from . import term_dicts

        lookup = term_dicts.lookup
    try:
        cands = lookup(word, target_lang)
    except Exception:  # noqa: BLE001
        return ""
    return "；".join(c.text for c in cands[:3])


def highlight(sentence: str, word: str) -> List[tuple]:
    """把例句切成 (文字, 是不是那個字) 片段，給畫面把生詞標出來（含變化形：meetings 標 meeting）。"""
    out = []
    last = 0
    for m in _TOKEN_RE.finditer(sentence or ""):
        tok = m.group(0).lower()
        if tok == word or base_form(tok) == word:
            if m.start() > last:
                out.append((sentence[last:m.start()], False))
            out.append((m.group(0), True))
            last = m.end()
    if last < len(sentence or ""):
        out.append((sentence[last:], False))
    return out
