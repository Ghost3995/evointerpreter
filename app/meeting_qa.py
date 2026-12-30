"""v3.62 問這場會議（藍圖 3.62）：在逐字稿中心對一場會議打問題，用已設定的 LLM 回答並附出處句，點了跳到那句。

為什麼：一小時的會開完只想知道「交期最後說哪天」；3.44「剛剛講了什麼」只看最近 5 分鐘，3.19 的搜尋要自己猜關鍵字
（問「交期」，逐字稿裡是 delivery date）。

做法（都在背景執行緒，`request(prompt)` 可注入）：
1. 每句編號：「[n] 時間 講者：原文 ／ 譯文」（n＝第幾句，點出處就跳到那句）。原文較準，譯文讓中文問題也找得到英文的會。
2. 整場放得下（`BUDGET_CHARS`，跟會後摘要一段的大小一樣，4k context 的本機模型也放得下）→ 整場一起問。
3. 放不下 → 先請模型列出可能出現的說法（中英文、同義詞），加上問題本身的詞，挑出最相關的句子（前後各一句一起帶），
   照時間順序放到預算內再問；那些句子裡找不到 → 整場一段一段請模型挑相關句子（`scan`），再問一次。
4. 回答每個事實要標 [n]；只有實際給過的編號算數，其他的拿掉；沒有任何出處的答案標成「沒有附出處」。
沒有可用的 LLM、或雲端不同意（U9：不同意什麼都不送）→ `keyword_hits` 用同一套比對直接列出可能相關的句子。
紀錄只寫次數與秒數，不寫問題或會議內容（U15）。
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set

from . import meeting_summary as ms
from .subtitle_export import SubtitleEntry, same_text
from .zh_script import to_simplified

BUDGET_CHARS = ms.CHUNK_CHARS  # 一次送給模型的逐字稿字數上限
LINE_MAX_CHARS = 320  # 一句太長就截（原文＋譯文）
TOP_LINES = 14  # 關鍵字挑出幾句（再加前後各一句）
NEIGHBOURS = 1
SCAN_PICK_MAX = 8  # 逐段找時每段最多挑幾句
MAX_KEYWORDS = 16
OVERLAP = True  # 逐段問時，每段的第一句是上一段的最後一句（跨段的問答不被切斷）
NOT_FOUND_ZH = "這場會議沒有提到。"
NOT_FOUND_EN = "Not mentioned in this meeting."
_NOT_FOUND_RE = re.compile(r"(沒有(明確)?(提到|提及|說到|談到)|没有(明确)?(提到|提及)|並?未(明確)?(提到|提及)|沒提到|"
                           r"not mentioned|no mention|does not mention|doesn't mention|isn't mentioned|is not mentioned)", re.I)
CALL_MAX_CHARS = 1200  # 一次回答最多幾個字（小模型偶爾停不下來：實測一題 475 秒；正常的回答 ≤ 10 秒、幾十個字）
CALL_MAX_S = 45.0
_CITE_RE = re.compile(r"[\[［【]\s*(\d+(?:\s*(?:[,，、;；]|-|–)\s*\d+)*)\s*[\]］】]")

# 問句裡不拿來比對的詞（問法本身，不是內容）
_STOP_EN = frozenset("""a an the is are was were be been do does did what when where who whom whose which why how
many much of in on at to for from by with about and or not this that these those it its they them their we our you your i me my
he she his her there here any some all did will would should could can may might has have had final finally last latest
meeting say said says tell told mentioned mention decided decide decision agree agreed""".split())
_STOP_ZH = ("什麼", "甚麼", "怎麼", "怎樣", "哪裡", "哪個", "哪些", "哪天", "幾號", "多少", "是不是", "有沒有", "會不會",
            "最後", "後來", "到底", "說了", "說的", "講了", "講的", "提到", "決定", "這場", "會議", "大家", "我們", "他們",
            "是誰", "誰", "哪", "嗎", "呢", "吧", "是", "的", "了", "有", "在", "說", "講", "要", "會", "？", "?")
_CJK_RE = re.compile(r"[㐀-鿿豈-﫿]+")
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9.\-+']*", re.I)


@dataclass
class Answer:
    text: str = ""
    cites: List[int] = field(default_factory=list)  # 出處：第幾句（1 起算）
    not_found: bool = False
    uncited: bool = False  # 有回答但沒有任何有效出處
    route: str = ""  # all / search / chunks（scan 只給量測工具比較）
    calls: int = 0
    lines_sent: int = 0
    took_s: float = 0.0


# ------------------------------------------------------------ 逐字稿 → 編號的句子
def _clock(t: float) -> str:
    return ms._clock(t)


def qa_line(n: int, e: SubtitleEntry) -> str:
    orig = (e.original or "").strip()
    tr = (e.translation or "").strip()
    body = orig if not tr or same_text(orig, tr) else (f"{orig} ／ {tr}" if orig else tr)
    body = " ".join(body.split())
    if len(body) > LINE_MAX_CHARS:
        body = body[:LINE_MAX_CHARS] + "…"
    who = f"{e.speaker}：" if e.speaker else ""
    return f"[{n}] {_clock(e.start)} {who}{body}"


def qa_lines(entries: Sequence[SubtitleEntry]) -> Dict[int, str]:
    """第 n 句（1 起算，跟逐字稿中心的順序一樣）→ 給模型看的那一行；沒有文字的句子不列。"""
    out: Dict[int, str] = {}
    for i, e in enumerate(entries):
        if (e.original or e.translation or "").strip():
            out[i + 1] = qa_line(i + 1, e)
    return out


# ------------------------------------------------------------ 比對（不用模型）
def terms(text: str, query: bool = False) -> List[str]:
    """比對用的詞：英文字（小寫，去掉 -s 字尾）、數字、中文兩字一組（繁簡互通）。query=True 時去掉問法本身的詞。"""
    s = to_simplified((text or "").casefold())
    out: List[str] = []
    for w in _WORD_RE.findall(s):
        w = w.strip(".-+'")
        if not w or (query and w in _STOP_EN) or (len(w) < 2 and not w.isdigit()):
            continue
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    for run in _CJK_RE.findall(s):
        if query:
            for sw in _STOP_ZH:
                run = run.replace(to_simplified(sw), " ")
        for part in run.split():
            if len(part) == 1:
                out.append(part)
            out.extend(part[i:i + 2] for i in range(len(part) - 1))
    return out


def rank(lines: Dict[int, str], words: Iterable[str]) -> List[int]:
    """依相關程度排序的句子編號（至少有一個詞對到才列）。罕見的詞分數高（idf）；同一個詞在一句裡只算一次。"""
    q = [w for w in dict.fromkeys(words) if w]
    if not q or not lines:
        return []
    bags = {n: set(terms(t.split(" ", 2)[-1])) for n, t in lines.items()}
    total = len(bags)
    df = {w: sum(1 for b in bags.values() if w in b) for w in q}
    idf = {w: math.log(1 + total / df[w]) for w in q if df[w]}
    scored = []
    for n, b in bags.items():
        sc = sum(idf[w] for w in idf if w in b)
        if sc > 0:
            scored.append((sc, n))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [n for _sc, n in scored]


def pack(lines: Dict[int, str], picked: Iterable[int], budget: int = BUDGET_CHARS, neighbours: int = NEIGHBOURS) -> List[int]:
    """照重要順序加入挑到的句子（連前後各 neighbours 句），超過字數就停；回傳照時間排好的編號。"""
    chosen: Set[int] = set()
    size = 0
    for n in picked:
        group = [k for k in range(n - neighbours, n + neighbours + 1) if k in lines and k not in chosen]
        add = sum(len(lines[k]) + 1 for k in group)
        if size + add > budget:
            if n in chosen or n not in lines or size + len(lines[n]) + 1 > budget:
                continue
            group, add = [n], len(lines[n]) + 1
        chosen.update(group)
        size += add
    return sorted(chosen)


def keyword_hits(entries: Sequence[SubtitleEntry], question: str, limit: int = 20) -> List[int]:
    """沒有 LLM 時：用問題裡的詞直接找（第幾句，1 起算，最相關的在前）。"""
    return rank(qa_lines(entries), terms(question, query=True))[:limit]


# ------------------------------------------------------------ 提示與解析
def _lang_rule(zh_script: str) -> str:
    if zh_script == "zh-CN":
        return "用跟問題相同的語言回答（中文請用简体中文）"
    return "用跟問題相同的語言回答（中文請用繁體中文、台灣用語）"


def keywords_prompt(question: str) -> str:
    return (
        "要在一場會議的逐字稿裡找回答下面這個問題的句子。逐字稿可能是英文、中文或兩種都有（語音辨識結果，可能有錯字）。\n"
        f"請列出 6–{MAX_KEYWORDS} 個逐字稿裡可能出現的詞：中文和英文都要，包含同義詞、口語說法、相關的數字或日期寫法。\n"
        "一行一個，不要編號、不要解釋。\n\n"
        f"問題：{question}"
    )


def parse_keywords(text: str) -> List[str]:
    out: List[str] = []
    for line in ms.strip_thinking(text or "").splitlines():
        for part in re.split(r"[,，、;；/]", line):
            w = re.sub(r"^[\s\-*•·\d.)）]+", "", part).strip().strip("「」\"'`")
            if w and len(w) <= 40 and w not in out:
                out.append(w)
    return out[:MAX_KEYWORDS * 2]


def scan_prompt(question: str, chunk: str) -> str:
    return (
        "以下是一場會議逐字稿的一段（語音辨識結果，可能有錯字），每句前面是 [編號] 和時間。\n"
        f"問題：{question}\n"
        f"列出跟回答這個問題有關的句子編號，最多 {SCAN_PICK_MAX} 個，用逗號分開，例如：12, 15。"
        "這一段沒有相關的句子就只回答「無」。不要解釋。\n\n"
        f"【逐字稿】\n{chunk}"
    )


def parse_numbers(text: str, allowed: Iterable[int]) -> List[int]:
    ok = set(allowed)
    out: List[int] = []
    for m in re.findall(r"\d+", ms.strip_thinking(text or "")):
        n = int(m)
        if n in ok and n not in out:
            out.append(n)
    return out


def answer_prompt(question: str, block: str, zh_script: str = "zh-TW", whole: bool = True) -> str:
    what = "一場會議的完整逐字稿" if whole else "一場會議逐字稿裡跟問題有關的句子（不是全部）"
    return (
        f"問題：{question}\n\n"
        f"下面是{what}（語音辨識結果，可能有錯字或人名錯誤），每句前面是 [編號] 和時間，照時間順序。\n"
        "【逐字稿】\n"
        f"{block}\n\n"
        f"請根據上面的句子回答問題「{question}」，{_lang_rule(zh_script)}，簡短（1–3 句）。\n"
        "- 每個事實後面用 [編號] 標出根據的句子，只能用上面出現過的編號，例如：交期是 3 月 15 日 [42]。\n"
        "- 句子裡有相關的說法就照實回答（說法不完整也可以，說明是誰在什麼時候說的）。\n"
        "- 同一件事前後說法不同時，以時間最後的為準，並說明之前的說法。\n"
        f"- 只有在上面完全沒有相關內容時，才只回答「{NOT_FOUND_ZH}」（英文問題回答「{NOT_FOUND_EN}」）；不要編造。"
    )


def merge_prompt(question: str, drafts: str, block: str, zh_script: str = "zh-TW") -> str:
    return (
        "同一個問題，會議逐字稿的不同段落各自找到了下面這些回答。請合成一個回答："
        f"{_lang_rule(zh_script)}，簡短（1–3 句），每個事實後面用 [編號] 標出處（只能用下面逐字稿出現過的編號）；"
        "前後說法不同時以時間最後的為準，並說明之前的說法。\n\n"
        f"問題：{question}\n\n【各段的回答】\n{drafts}\n\n【出處句】\n{block}"
    )


def parse_answer(text: str, allowed: Iterable[int], question: str = "") -> Answer:
    """抓出 [n] 出處（只留實際給過的編號）；沒提到 → not_found。無效的出處從文字裡拿掉。"""
    ok = set(allowed)
    body = ms.strip_thinking(text or "").strip()
    cites: List[int] = []

    def fix(m: "re.Match[str]") -> str:
        keep: List[int] = []
        for part in re.split(r"[,，、;；]", m.group(1)):
            span = re.split(r"\s*[-–]\s*", part.strip())
            nums = [int(x) for x in span if x.isdigit()]
            if len(nums) == 2 and 0 < nums[1] - nums[0] <= 5:
                nums = list(range(nums[0], nums[1] + 1))
            keep.extend(n for n in nums if n in ok and n not in keep)
        for n in keep:
            if n not in cites:
                cites.append(n)
        return "[" + ", ".join(str(n) for n in keep) + "]" if keep else ""

    body = _CITE_RE.sub(fix, body)
    if question and body.startswith(question.strip()):  # 小模型有時先把問題抄一遍
        body = body[len(question.strip()):].lstrip(" ：:\n")
    body = re.sub(r"[ \t]+([，。,.;；])", r"\1", body).strip()
    nf = not cites and (not body or bool(_NOT_FOUND_RE.search(body)))
    return Answer(text=body, cites=cites, not_found=nf, uncited=bool(body) and not cites and not nf)


# ------------------------------------------------------------ 問答
class MeetingQA:
    """`request(prompt, should_stop)` → 模型回的文字（背景執行緒）。取消：should_stop() 為 True 時丟 ms.SummaryCancelled。"""

    def __init__(self, request: Callable[[str, Callable[[], bool]], str]) -> None:
        self._request = request
        self.cancelled = False
        self.calls = 0
        self.runaways = 0

    def _ask(self, prompt: str) -> str:
        if self.cancelled:
            raise ms.SummaryCancelled("cancelled")
        self.calls += 1
        try:
            out = self._request(prompt, lambda: self.cancelled)
        except ms.RunawayError:  # 寫太久／太長 → 這一步當成沒有答案，接著用下一個方法
            self.runaways += 1
            return ""
        if self.cancelled:
            raise ms.SummaryCancelled("cancelled")
        return out or ""

    def _answer(self, question: str, lines: Dict[int, str], nums: List[int], whole: bool, zh_script: str) -> Answer:
        block = "\n".join(lines[n] for n in nums)
        ans = parse_answer(self._ask(answer_prompt(question, block, zh_script, whole)), nums, question)
        ans.lines_sent = len(nums)
        return ans

    def scan(self, question: str, lines: Dict[int, str], progress: Optional[Callable[[int, int], None]] = None) -> List[int]:
        chunks: List[List[int]] = []
        cur: List[int] = []
        size = 0
        for n, t in lines.items():
            if cur and size + len(t) + 1 > BUDGET_CHARS:
                chunks.append(cur)
                cur, size = [], 0
            cur.append(n)
            size += len(t) + 1
        if cur:
            chunks.append(cur)
        picked: List[int] = []
        for i, ch in enumerate(chunks):
            if progress:
                progress(i, len(chunks))
            got = parse_numbers(self._ask(scan_prompt(question, "\n".join(lines[n] for n in ch))), ch)
            picked.extend(got[:SCAN_PICK_MAX])
        if progress:
            progress(len(chunks), len(chunks))
        return picked

    def _chunks(self, lines: Dict[int, str]) -> List[List[int]]:
        chunks: List[List[int]] = []
        cur: List[int] = []
        size = 0
        for n, t in lines.items():
            if cur and size + len(t) + 1 > BUDGET_CHARS:
                chunks.append(cur)
                cur, size = [cur[-1]] if OVERLAP else [], (len(lines[cur[-1]]) + 1 if OVERLAP else 0)
            cur.append(n)
            size += len(t) + 1
        if cur:
            chunks.append(cur)
        return chunks

    def chunked(self, question: str, lines: Dict[int, str], zh_script: str,
                progress: Optional[Callable[[int, int], None]] = None) -> Answer:
        """整場一段一段直接問（每段前後文完整）；有答案的段落不只一段 → 把那幾段的答案和出處句（前後各一句）再合成一次。"""
        chunks = self._chunks(lines)
        found: List[Answer] = []
        sent = 0
        for i, ch in enumerate(chunks):
            if progress:
                progress(i, len(chunks))
            a = self._answer(question, lines, ch, False, zh_script)
            sent += len(ch)
            if not a.not_found and a.cites:
                found.append(a)
        if progress:
            progress(len(chunks), len(chunks))
        if not found:
            return Answer(not_found=True, lines_sent=sent)
        if len(found) == 1:
            found[0].lines_sent = sent
            return found[0]
        cited = [n for a in found for n in a.cites]
        nums = pack(lines, cited)
        block = "\n".join(lines[n] for n in nums)
        drafts = "\n".join(f"- {a.text}" for a in found)
        ans = parse_answer(self._ask(merge_prompt(question, drafts, block, zh_script)), nums, question)
        ans.lines_sent = sent
        return ans

    def ask(self, entries: Sequence[SubtitleEntry], question: str, zh_script: str = "zh-TW",
            progress: Optional[Callable[[str, int, int], None]] = None, route: str = "auto") -> Answer:
        """route：auto（整場放得下就整場；不然先挑句，挑句找不到再整場一段一段問）、search、chunks、scan —— 後三個給量測工具比較用。"""
        t0 = time.monotonic()
        self.calls = 0
        lines = qa_lines(entries)
        if not lines:
            return Answer(not_found=True, route="empty")
        total = sum(len(t) + 1 for t in lines.values())

        def done(a: Answer, r: str) -> Answer:
            a.route, a.calls, a.took_s = r, self.calls, round(time.monotonic() - t0, 2)
            return a

        if total <= BUDGET_CHARS and route == "auto":
            if progress:
                progress("all", 0, 1)
            return done(self._answer(question, lines, list(lines), True, zh_script), "all")
        ans: Optional[Answer] = None
        if route in ("auto", "search"):
            if progress:
                progress("keywords", 0, 1)
            words = terms(question, query=True)
            for kw in parse_keywords(self._ask(keywords_prompt(question))):
                words.extend(terms(kw, query=True))
            nums = pack(lines, rank(lines, words)[:TOP_LINES])
            if nums:
                if progress:
                    progress("search", 0, 1)
                ans = self._answer(question, lines, nums, False, zh_script)
                if not ans.not_found or route == "search":
                    return done(ans, "search")
            elif route == "search":
                return done(Answer(not_found=True), "search")
        if route in ("auto", "chunks"):
            a = self.chunked(question, lines, zh_script, (lambda i, n: progress("scan", i, n)) if progress else None)
            return done(a, "chunks")
        picked = self.scan(question, lines, (lambda i, n: progress("scan", i, n)) if progress else None)
        nums = pack(lines, picked, neighbours=0) if picked else []
        if not nums:
            return done(ans or Answer(text="", not_found=True), "scan")
        if progress:
            progress("answer", 0, 1)
        return done(self._answer(question, lines, nums, False, zh_script), "scan")
