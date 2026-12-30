"""v3.58 會後紀錄包（藍圖 3.58）：會開完一鍵拿到整理好的 Word、可以直接貼的文字，交代給我的事存成行事曆 .ics。

材料只用這場已經有的東西，不另外叫 AI：
- 會後摘要（3.13，`<逐字稿>_summary.md`）：會議重點、決議、待辦、待釐清問題
- 會議助理（3.17，`<逐字稿>_assistant.md`）：重點、待辦（負責人、期限）
- 逐字稿本身（雙語）；提到我的句子用 3.44 點名的同一套比對（`meeting_helper.mentions`）

我的待辦＝負責人是我的名字（Teams 偵測到的本人名稱＋設定裡自己填的名字，`meeting_helper.name_variants`）。
只有講了期限、而且看得懂是哪一天的，才放進 .ics（沒期限的列在「我的待辦」，不進行事曆）。
日期以會議那天為準算（「下週五」＝會議那週的下一週的星期五）。只寫本機檔案，不寄信、不開別的程式（開 .ics 是使用者按的）。
"""
from __future__ import annotations

import calendar
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

from . import meeting_assistant as ma
from . import meeting_helper as mh
from . import meeting_summary as ms
from . import subtitle_export as se
from . import transcript_store as ts

NL = "\n"
MAX_MENTIONS = 30  # 「提到你的地方」最多列幾句
UNKNOWN = {"", "未指定", "無", "不明", "待定", "unassigned", "none", "n/a", "tbd", "unknown", "-", "—"}


@dataclass
class PackTodo:
    task: str
    owner: str = ""
    due: str = ""
    due_date: Optional[date] = None
    mine: bool = False


@dataclass
class Pack:
    title: str
    meeting_day: date
    highlights: List[str] = field(default_factory=list)
    decisions: List[str] = field(default_factory=list)
    questions: List[str] = field(default_factory=list)
    todos: List[PackTodo] = field(default_factory=list)
    mentions: List[str] = field(default_factory=list)
    has_summary: bool = False
    has_assistant: bool = False
    knows_me: bool = False

    @property
    def my_todos(self) -> List[PackTodo]:
        return [t for t in self.todos if t.mine]

    @property
    def calendar_todos(self) -> List[PackTodo]:
        return [t for t in self.my_todos if t.due_date is not None]


# ---------------------------------------------------------------------------
# 期限 → 日期
# ---------------------------------------------------------------------------

_ZH_WD = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_EN_WD = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_EN_MON = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
_ISO_RE = re.compile(r"(20\d\d)\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
_MD_RE = re.compile(r"(?<![\d.])(\d{1,2})\s*(?:/|月)\s*(\d{1,2})(?!\d)")
_ZH_WD_RE = re.compile(r"(下下|下個?|這個?|本|今)?\s*(?:週|周|星期|禮拜|礼拜)([一二三四五六日天])")
_EN_WD_RE = re.compile(r"\b(next\s+|this\s+)?(mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:rs?|rsday)?|fri(?:day)?"
                       r"|sat(?:urday)?|sun(?:day)?)\b", re.I)
_EN_MON_RE = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b"
                        r"|\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", re.I)


def _safe_date(y: int, m: int, d: int) -> Optional[date]:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _month_day(m: int, d: int, ref: date) -> Optional[date]:
    """沒寫年份：會議那年；比會議早兩個月以上就當明年（12 月的會講「1/5」）。"""
    got = _safe_date(ref.year, m, d)
    if got is not None and got < ref - timedelta(days=60):
        got = _safe_date(ref.year + 1, m, d)
    return got


def _weekday(idx: int, ref: date, which: str) -> date:
    monday = ref - timedelta(days=ref.weekday())
    if which == "next":
        return monday + timedelta(days=7 + idx)
    if which == "nextnext":
        return monday + timedelta(days=14 + idx)
    if which == "this":
        return monday + timedelta(days=idx)
    # 只講星期幾：今天或之後最近的那一天
    return ref + timedelta(days=(idx - ref.weekday()) % 7)


def parse_due(text: str, ref: date) -> Optional[date]:
    """期限文字 → 哪一天；看不懂、不明就回 None（不猜）。"""
    t = (text or "").strip()
    low = t.lower().strip("。.()（） ")
    if low in UNKNOWN:
        return None
    m = _ISO_RE.search(t)
    if m:
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _MD_RE.search(t)
    if m:
        return _month_day(int(m.group(1)), int(m.group(2)), ref)
    m = _EN_MON_RE.search(t)
    if m:
        if m.group(1):
            return _month_day(_EN_MON[m.group(1).lower()[:3]], int(m.group(2)), ref)
        return _month_day(_EN_MON[m.group(4).lower()[:3]], int(m.group(3)), ref)
    if "後天" in t or "day after tomorrow" in low:
        return ref + timedelta(days=2)
    if "明天" in t or "明日" in t or "tomorrow" in low:
        return ref + timedelta(days=1)
    if "今天" in t or "今日" in t or "today" in low or "end of day" in low or "eod" in low.split():
        return ref
    m = _ZH_WD_RE.search(t)
    if m:
        pre = m.group(1) or ""
        which = "nextnext" if pre.startswith("下下") else "next" if pre.startswith("下") else "this" if pre else ""
        return _weekday(_ZH_WD[m.group(2)], ref, which)
    m = _EN_WD_RE.search(t)
    if m:
        pre = (m.group(1) or "").strip().lower()
        return _weekday(_EN_WD[m.group(2).lower()[:3]], ref, {"next": "next", "this": "this"}.get(pre, ""))
    if "月底" in t or "end of month" in low or "end of the month" in low:
        return date(ref.year, ref.month, calendar.monthrange(ref.year, ref.month)[1])
    if "下週" in t or "下周" in t or "next week" in low:
        return _weekday(4, ref, "next")  # 「下週」沒說哪天：下週五（工作週最後一天）
    if "週末" in t or "周末" in t or "end of week" in low or "end of the week" in low or "this week" in low:
        return _weekday(4, ref, "this") if ref.weekday() <= 4 else ref
    return None


# ---------------------------------------------------------------------------
# 讀材料
# ---------------------------------------------------------------------------

_BULLET_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.、)])\s*(?:\[[ xX]\]\s*)?")
_TAIL_PAREN_RE = re.compile(r"[（(]([^（）()]*)[）)]\s*$")


def _sections(md: str) -> dict:
    """Markdown → {標題: [條目]}（只認 ##／### 標題；其他一般行接在前一條後面）。"""
    out: dict = {}
    cur: Optional[str] = None
    for raw in (md or "").splitlines():
        line = raw.strip()
        if not line or line.startswith(">") or line.startswith("# "):
            continue
        if line.startswith("#"):
            cur = (ms._heading_of(line) or line).lstrip("# ").strip()  # 「## 會議重點」→「會議重點」
            out.setdefault(cur, [])
            continue
        if cur is None:
            continue
        item = _BULLET_RE.sub("", line).strip()
        if not item:
            continue
        if _BULLET_RE.match(line) or not out[cur]:
            out[cur].append(item)
        else:
            out[cur][-1] += " " + item
    return out


def _real(items: Iterable[str]) -> List[str]:
    return [x for x in items if x.strip().strip("。.").lower() not in UNKNOWN]


def _clean_field(v: str) -> str:
    v = (v or "").strip().strip("：:，, ")
    return "" if v.lower() in UNKNOWN else v


def parse_summary_todo(item: str) -> PackTodo:
    """「負責人：事項（期限）」（摘要的格式；也接受沒有負責人或沒有期限）。"""
    text = item.strip()
    due = ""
    m = _TAIL_PAREN_RE.search(text)
    if m:
        due = re.sub(r"^(期限|截止|due( date)?|by)\s*[:：]?\s*", "", m.group(1).strip(), flags=re.I)
        text = text[:m.start()].strip()
    owner = ""
    m = re.match(r"^([^：:]{1,24})[：:]\s*(.+)$", text)
    if m and not re.search(r"https?$", m.group(1), re.I):
        owner, text = m.group(1).strip(), m.group(2).strip()
    return PackTodo(task=text, owner=_clean_field(owner), due=_clean_field(due))


def parse_assistant_todo(item: str) -> PackTodo:
    """會議助理的格式：「事項（@負責人，期限 X）」／「task (@owner, due X)」。"""
    text = item.strip()
    owner = due = ""
    m = _TAIL_PAREN_RE.search(text)
    if m and ("@" in m.group(1) or re.search(r"期限|due", m.group(1), re.I)):
        for part in re.split(r"[，,]\s*", m.group(1)):
            part = part.strip()
            if part.startswith("@"):
                owner = part[1:]
            elif re.match(r"^(期限|due)\b", part, re.I) or part.startswith("期限"):
                due = re.sub(r"^(期限|due)\s*", "", part, flags=re.I)
        text = text[:m.start()].strip()
    return PackTodo(task=text, owner=_clean_field(owner), due=_clean_field(due))


def _merge_todos(first: List[PackTodo], more: List[PackTodo]) -> List[PackTodo]:
    out = list(first)
    for t in more:
        hit = next((o for o in out if ma._similar(o.task, t.task)), None)
        if hit is None:
            out.append(t)
            continue
        hit.owner = hit.owner or t.owner
        hit.due = hit.due or t.due
    return out


def _merge_points(first: List[str], more: List[str]) -> List[str]:
    out = list(first)
    for p in more:
        if not any(ma._similar(o, p) for o in out):
            out.append(p)
    return out


def _pick(sections: dict, idx: int) -> List[str]:
    for h in (ms.HEADINGS_ZH[idx], ms.HEADINGS_EN[idx]):
        if h[3:] in sections:
            return _real(sections[h[3:]])
    return []


def build(transcript: Path, title: str, meeting_day: date, entries: Sequence[se.SubtitleEntry],
          variants: Sequence[Tuple[str, ...]]) -> Pack:
    """把這場的摘要、助理筆記、逐字稿整理成紀錄包內容（純邏輯，不寫檔）。"""
    pack = Pack(title=title, meeting_day=meeting_day, knows_me=bool(variants))
    sum_md = ms.summary_path(transcript)
    asst_md = ma.assistant_path(transcript)
    if sum_md.is_file():
        sec = _sections(sum_md.read_text(encoding="utf-8", errors="replace"))
        pack.has_summary = True
        pack.highlights = _pick(sec, 0)
        pack.decisions = _pick(sec, 1)
        pack.todos = [parse_summary_todo(x) for x in _pick(sec, 2)]
        pack.questions = _pick(sec, 3)
    if asst_md.is_file():
        sec = _sections(asst_md.read_text(encoding="utf-8", errors="replace"))
        pack.has_assistant = True
        pts = sec.get(ma.headings(True)[0], []) + sec.get(ma.headings(False)[0], [])
        tds = sec.get(ma.headings(True)[1], []) + sec.get(ma.headings(False)[1], [])
        pack.highlights = _merge_points(pack.highlights, _real(pts))
        pack.todos = _merge_todos(pack.todos, [parse_assistant_todo(x) for x in _real(tds)])
    pack.todos = [t for t in pack.todos if t.task]
    for t in pack.todos:
        t.due_date = parse_due(t.due, meeting_day) if t.due else None
        t.mine = bool(variants) and bool(t.owner) and mh.mentions(t.owner, variants)
    if variants:
        for e in entries:
            if mh.mentions(e.original, variants):
                pack.mentions.append(e.original.strip())
                if len(pack.mentions) >= MAX_MENTIONS:
                    break
    return pack


# ---------------------------------------------------------------------------
# 輸出
# ---------------------------------------------------------------------------


def _h(zh: bool):
    if zh:
        return {"hi": "會議重點", "dec": "決議", "todo": "待辦事項", "mine": "交代給我的事", "q": "待釐清問題",
                "men": "提到我的地方", "tr": "雙語逐字稿", "owner": "負責人", "due": "期限", "none": "（無）"}
    return {"hi": "Highlights", "dec": "Decisions", "todo": "Action items", "mine": "Assigned to me", "q": "Open questions",
            "men": "Where I was mentioned", "tr": "Bilingual transcript", "owner": "Owner", "due": "Due", "none": "(none)"}


def todo_line(t: PackTodo, zh: bool = True) -> str:
    extra = []
    if t.owner:
        extra.append(t.owner)
    if t.due:
        when = f"{t.due}" + (f" = {t.due_date:%Y-%m-%d}" if t.due_date and t.due_date.isoformat() not in t.due else "")
        extra.append(("期限 " if zh else "due ") + when)
    if not extra:
        return t.task
    return t.task + (f"（{'，'.join(extra)}）" if zh else f" ({', '.join(extra)})")


def as_text(pack: Pack, zh: bool = True) -> str:
    """可以直接貼到 Email／Teams 聊天的純文字（不含逐字稿：太長，附 Word 檔）。"""
    h = _h(zh)
    out = [pack.title, ""]
    for key, items in (("hi", pack.highlights), ("dec", pack.decisions)):
        if items:
            out += [h[key]] + [f"• {x}" for x in items] + [""]
    if pack.todos:
        out += [h["todo"]] + [f"☐ {todo_line(t, zh)}" for t in pack.todos] + [""]
    if pack.questions:
        out += [h["q"]] + [f"• {x}" for x in pack.questions] + [""]
    return "\n".join(out).strip() + "\n"


def as_docx(pack: Pack, entries: Sequence[se.SubtitleEntry], base: float, zh: bool = True, mode: str = "bilingual") -> bytes:
    h = _h(zh)
    body = [ts._para(ts._run(pack.title), style="Title")]

    def section(name: str, items: List[str], mark: str = "•") -> None:
        if items:
            body.append(ts.heading_para(name))
            body.extend(ts.bullet_para(x, mark) for x in items)

    section(h["hi"], pack.highlights)
    section(h["dec"], pack.decisions)
    if pack.my_todos:
        section(h["mine"], [todo_line(t, zh) for t in pack.my_todos], "☐")
    section(h["todo"], [todo_line(t, zh) for t in pack.todos], "☐")
    section(h["q"], pack.questions)
    section(h["men"], pack.mentions)
    if entries:
        body.append(ts.heading_para(h["tr"]))
        body.extend(ts.entry_paras(list(entries), mode, True, True, base))
    return ts.docx_package(body, pack.title)


def _ics_escape(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _fold(line: str) -> List[str]:
    """RFC 5545：每行最多 75 個位元組，續行以一個空白開頭（不切斷 UTF-8 字元）。"""
    out, cur, size = [], "", 0
    for ch in line:
        n = len(ch.encode("utf-8"))
        limit = 75 if not out else 74
        if size + n > limit:
            out.append(cur)
            cur, size = "", 0
        cur += ch
        size += n
    out.append(cur)
    return [out[0]] + [" " + x for x in out[1:]]


def as_ics(pack: Pack, zh: bool = True, now: Optional[datetime] = None) -> str:
    """交代給我、有期限的事 → 整天的行事曆項目（Outlook／Google／Windows 行事曆都收）。"""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//EvoInterpreter//Meeting pack//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH"]
    for t in pack.calendar_todos:
        d = t.due_date
        summary = ("待辦：" if zh else "To do: ") + t.task
        desc = (f"來自會議 {pack.title}" if zh else f"From meeting {pack.title}") + (f"\n{t.owner}" if t.owner else "") + (
            NL + "期限：" + t.due if zh else NL + "Due: " + t.due)
        lines += ["BEGIN:VEVENT", f"UID:{uuid.uuid4()}@evointerpreter", f"DTSTAMP:{stamp}",
                  f"DTSTART;VALUE=DATE:{d:%Y%m%d}", f"DTEND;VALUE=DATE:{d + timedelta(days=1):%Y%m%d}",
                  f"SUMMARY:{_ics_escape(summary)}", f"DESCRIPTION:{_ics_escape(desc)}", "TRANSP:TRANSPARENT", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(x for line in lines for x in _fold(line)) + "\r\n"


@dataclass
class PackFiles:
    docx: Path
    text: str
    ics: Optional[Path]
    pack: Pack


def pack_paths(transcript: Path) -> Tuple[Path, Path]:
    return transcript.with_name(transcript.stem + "_pack.docx"), transcript.with_name(transcript.stem + "_my_todos.ics")


def _write(path: Path, data: bytes) -> None:
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    part.replace(path)


def write_pack(transcript: Path, title: str, meeting_day: date, entries: Sequence[se.SubtitleEntry], base: float,
               variants: Sequence[Tuple[str, ...]], zh: bool = True, mode: str = "bilingual") -> PackFiles:
    """寫出 Word 和（有的話）.ics，放在逐字稿旁邊；同一場再按一次就更新（這兩個檔是這個功能自己的）。"""
    pack = build(transcript, title, meeting_day, entries, variants)
    docx, ics = pack_paths(transcript)
    _write(docx, as_docx(pack, entries, base, zh, mode))
    ics_path: Optional[Path] = None
    if pack.calendar_todos:
        _write(ics, as_ics(pack, zh).encode("utf-8"))
        ics_path = ics
    elif ics.exists():
        ics.unlink()  # 上次產生、這次已經沒有的就拿掉，免得加進行事曆的是舊的
    return PackFiles(docx=docx, text=as_text(pack, zh), ics=ics_path, pack=pack)


def status_text(files: PackFiles, zh: bool = True) -> str:
    p = files.pack
    parts = []
    if zh:
        parts.append(f"重點 {len(p.highlights)}、決議 {len(p.decisions)}、待辦 {len(p.todos)}（我的 {len(p.my_todos)}，"
                     f"有期限 {len(p.calendar_todos)}）")
        if not p.has_summary:
            parts.append("這場還沒有會後摘要：按「📝 會後摘要…」產生後再做一次，重點和決議會比較完整")
        if not p.knows_me:
            parts.append("不知道你的名字，挑不出交代給你的事：在設定 → 音訊、辨識與語者填「我的英文名／暱稱」，或在 Teams 會議中監聽過")
    else:
        parts.append(f"{len(p.highlights)} highlights, {len(p.decisions)} decisions, {len(p.todos)} action items "
                     f"({len(p.my_todos)} mine, {len(p.calendar_todos)} with a date)")
        if not p.has_summary:
            parts.append("This meeting has no summary yet: press 📝 Summary… and make the pack again for highlights and decisions")
        if not p.knows_me:
            parts.append("Your name is unknown, so nothing can be picked as yours: fill in 'My English name / nickname' in settings, or listen in a Teams meeting")
    return "\n".join(parts)
