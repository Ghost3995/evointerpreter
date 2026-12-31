"""v3.19 逐字稿中心的資料層：把逐字稿資料夾整理成「一場一場」、跨場搜尋、各種輸出格式。

- 一場會議＝同一個時間戳的檔案（`teams_transcript_YYYYMMDD_HHMMSS.jsonl／.txt／.md`，以及會後產生的
  `_summary.md`、`_assistant.md`、`_proofread.md`）。內容優先讀 .jsonl（精準時間、改名與合併後的講者），
  沒有才讀舊版 .txt（時間推估）。
- 搜尋：不分大小寫、繁簡互通（`zh_script.to_simplified`）、原文與譯文都找；只在背景執行緒呼叫（呼叫端用
  `ui_async.run_off_ui`）。
- 輸出：純文字（可不含時間、只要原文／譯文／雙語）、Word .docx（自己組 Office Open XML，不加新套件）、
  雙語 SRT（`subtitle_export.to_srt`）。
不碰網路，不改原本的逐字稿檔案。
"""
from __future__ import annotations

import json
import re
import threading
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

from . import bidi
from . import subtitle_export as se
from .zh_script import to_simplified

TRADITIONAL = {"target": ""}  # v3.20.1：逐字稿中心依使用者的目標語言顯示中文原文的字體（zh-TW／zh-CN；其他＝不轉）


def set_target_script(target_language: str) -> None:
    TRADITIONAL["target"] = target_language if target_language in ("zh-TW", "zh-CN") else ""


def set_traditional(on: bool) -> None:
    set_target_script("zh-TW" if on else "")


def _tw_original(e: "se.SubtitleEntry") -> None:
    if TRADITIONAL["target"] and e.original:
        from .translator import chinese_original_for

        e.original = chinese_original_for(e.original, TRADITIONAL["target"], e.language or "auto")

STAMP_RE = re.compile(r"^teams_transcript_(\d{8}_\d{6})")
EXTRA_SUFFIXES = {"summary": "_summary.md", "assistant": "_assistant.md", "proofread": "_proofread.md"}
MODES = ("bilingual", "original", "translation")
MAX_HITS = 500  # 搜尋最多列幾筆（太多時請使用者打更多字）


@dataclass
class Session:
    stamp: str  # 20261205_154015
    started: datetime
    source: Optional[Path]  # .jsonl 或 .txt（讀內容用）；只有 .md 的舊場次為 None
    files: Dict[str, Path] = field(default_factory=dict)  # jsonl / txt / md / summary / assistant / proofread
    _entries: Optional[List[se.SubtitleEntry]] = None
    base: float = 0.0  # 第一句的實際時間（載入時句子時間會從 0 起算；顯示時:分:秒要加回來）

    def entries(self) -> List[se.SubtitleEntry]:
        if self._entries is None:
            try:
                self._entries = se.load_entries(self.source) if self.source else []
                for e in self._entries:
                    _tw_original(e)  # 舊逐字稿的簡體原文（目標繁中時）
                self.base = _first_time(self.source) if self._entries else 0.0
            except Exception:  # noqa: BLE001 — 壞掉的檔案當成空的一場
                self._entries = []
        return self._entries

    def clock(self, e: se.SubtitleEntry) -> str:
        self.entries()
        return clock_of(e, self.base)

    @property
    def count(self) -> int:
        return len(self.entries())

    @property
    def duration_s(self) -> float:
        es = self.entries()
        if not es:
            return 0.0
        return max(0.0, max(e.end for e in es) - min(e.start for e in es))

    def speakers(self) -> List[str]:
        seen: Dict[str, int] = {}
        for e in self.entries():
            if e.speaker:
                seen[e.speaker] = seen.get(e.speaker, 0) + 1
        return [s for s, _ in sorted(seen.items(), key=lambda kv: -kv[1])]

    def title(self, zh: bool = True) -> str:
        return self.started.strftime("%Y-%m-%d %H:%M")

    @property
    def media_name(self) -> str:
        """v3.56：從錄影檔做出來的一場 → 檔名（jsonl 第一行 {"event":"media"}）；即時監聽的場次是空字串。只讀第一行。"""
        if self.source is None or self.source.suffix.lower() != ".jsonl":
            return ""
        try:
            with self.source.open(encoding="utf-8") as f:
                d = json.loads(f.readline() or "{}")
        except (OSError, ValueError):
            return ""
        return str(d.get("name") or "") if isinstance(d, dict) and d.get("event") == "media" else ""

    def summary_line(self, zh: bool = True) -> str:
        mins = self.duration_s / 60.0
        dur = (f"{mins:.0f} 分鐘" if mins >= 1 else "不到 1 分鐘") if zh else (f"{mins:.0f} min" if mins >= 1 else "<1 min")
        parts = [self.title(zh), (f"{self.count} 句" if zh else f"{self.count} lines"), dur]
        if self.media_name:
            parts.insert(1, "🎬 " + self.media_name)
        spk = self.speakers()
        if spk:
            more = f" 等 {len(spk)} 人" if zh and len(spk) > 3 else (f" +{len(spk) - 3}" if len(spk) > 3 else "")
            parts.append("、".join(spk[:3]) + more if zh else ", ".join(spk[:3]) + more)
        extras = [k for k in ("summary", "assistant", "proofread") if k in self.files]
        if extras:
            names = {"summary": "摘要", "assistant": "重點待辦", "proofread": "校對"} if zh else \
                    {"summary": "summary", "assistant": "notes", "proofread": "proofread"}
            parts.append("📝 " + "／".join(names[k] for k in extras))
        return " · ".join(parts)


def _first_time(path: Optional[Path]) -> float:
    """第一句的時間：.jsonl＝epoch 秒；.txt＝當天秒數（跟 subtitle_export 載入時用的同一套規則）。"""
    if path is None:
        return 0.0
    if path.suffix.lower() == ".jsonl":
        best = 0.0
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(d, dict) or d.get("event") or not str(d.get("original") or d.get("translation") or "").strip():
                continue
            t = float(d.get("t_start") or 0.0)
            if t > 0 and (best == 0.0 or t < best):
                best = t
        return best
    for line in path.read_text(encoding="utf-8").splitlines():
        m = se._TXT_HEAD_RE.match(line.strip())
        if m and (m.group(6) or "").strip():
            hh, mm, ss = (int(x) for x in m.groups()[:3])
            return float(hh * 3600 + mm * 60 + ss)
    return 0.0


def list_sessions(folder: Path, include_empty: bool = False) -> List[Session]:
    """資料夾裡的場次，新的在前。只掃檔名（不讀內容）；include_empty=False 時會讀內容濾掉沒有句子的場次。"""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    groups: Dict[str, Dict[str, Path]] = {}
    for p in folder.iterdir():
        m = STAMP_RE.match(p.name)
        if not m or not p.is_file():
            continue
        stamp = m.group(1)
        rest = p.name[m.end():]
        g = groups.setdefault(stamp, {})
        kind = next((k for k, suf in EXTRA_SUFFIXES.items() if rest == suf), None)
        if kind:
            g[kind] = p
        elif rest in (".jsonl", ".txt", ".md"):
            g[rest[1:]] = p
    out: List[Session] = []
    for stamp, files in groups.items():
        try:
            started = datetime.strptime(stamp, "%Y%m%d_%H%M%S")
        except ValueError:
            continue
        src = files.get("jsonl") or files.get("txt")
        out.append(Session(stamp, started, src, files))
    out.sort(key=lambda s: s.stamp, reverse=True)
    if not include_empty:
        out = [s for s in out if s.count > 0]
    return out


def find_session(sessions: List[Session], path: Path) -> Optional[Session]:
    m = STAMP_RE.match(Path(path).name)
    return next((s for s in sessions if m and s.stamp == m.group(1)), None)


# ---------------------------------------------------------------- 搜尋
def _norm(s: str) -> str:
    return to_simplified((s or "").casefold())


@dataclass
class Hit:
    session: Session
    index: int  # 在 session.entries() 的位置
    entry: se.SubtitleEntry


def search(sessions: List[Session], query: str, limit: int = MAX_HITS) -> Tuple[List[Hit], bool]:
    """回傳（符合的句子, 是否超過上限被截斷）。多個詞用空白分開＝每個詞都要出現（原文或譯文裡）。"""
    words = [_norm(w) for w in (query or "").split() if w.strip()]
    if not words:
        return [], False
    hits: List[Hit] = []
    for s in sessions:
        for i, e in enumerate(s.entries()):
            hay = _norm(e.original) + "\n" + _norm(e.translation) + "\n" + _norm(e.speaker)
            if all(w in hay for w in words):
                if len(hits) >= limit:
                    return hits, True
                hits.append(Hit(s, i, e))
    return hits, False


# ---------------------------------------------------------------- 時間
def clock_of(e: se.SubtitleEntry, base: float = 0.0) -> str:
    """句子的時:分:秒。載入後的句子時間從 0 起算，base＝第一句的實際時間（.jsonl 是 epoch；舊 .txt 是當天秒數）。"""
    t = base + e.start
    if t > 1e9:
        return time.strftime("%H:%M:%S", time.localtime(t))
    t = int(t) % 86400
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"


# ---------------------------------------------------------------- 輸出
def _texts(e: se.SubtitleEntry, mode: str) -> List[str]:
    orig, tr = e.original.strip(), e.translation.strip()
    if mode == "original":
        return [orig or tr]
    if mode == "translation":
        return [tr or orig]
    if not tr or se.same_text(orig, tr):
        return [orig] if orig else []
    return [orig, tr]


def as_text(entries: List[se.SubtitleEntry], mode: str = "bilingual", timestamps: bool = True, speakers: bool = True,
            base: float = 0.0) -> str:
    """純文字：每句一段，段落間空一行；timestamps=False 就是「複製不含時間」。"""
    blocks: List[str] = []
    for e in entries:
        lines = [x for x in _texts(e, mode) if x]
        if not lines:
            continue
        head = []
        if timestamps:
            head.append(f"[{clock_of(e, base)}]")
        if speakers and e.speaker:
            head.append(f"{e.speaker}：" if not timestamps else e.speaker)
        if head:
            if timestamps:
                blocks.append(" ".join(head) + "\n" + "\n".join(lines))
            else:
                blocks.append(head[0] + lines[0] + ("\n" + "\n".join(lines[1:]) if len(lines) > 1 else ""))
        else:
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def as_srt(entries: List[se.SubtitleEntry], mode: str = "bilingual", speakers: bool = True) -> str:
    return se.to_srt(entries, mode=mode, include_speaker=speakers)


# Word：最小可用的 Office Open XML（Word、LibreOffice、Google 文件都能開）
_CT = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
       '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
       '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
       '<Default Extension="xml" ContentType="application/xml"/>'
       '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
       '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
       '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
       '</Types>')
_RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
         '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
         '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
         '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
         '</Relationships>')
_DOC_RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
             '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
             '</Relationships>')
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_STYLES = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="{_W}">'
           '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft JhengHei"/>'
           '<w:sz w:val="22"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="60"/></w:pPr></w:pPrDefault></w:docDefaults>'
           '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
           '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/>'
           '<w:pPr><w:spacing w:after="200"/></w:pPr><w:rPr><w:b/><w:sz w:val="36"/></w:rPr></w:style>'
           '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
           '<w:pPr><w:keepNext/><w:spacing w:before="240" w:after="80"/><w:outlineLvl w:val="0"/></w:pPr>'
           '<w:rPr><w:b/><w:color w:val="1F4E79"/><w:sz w:val="28"/></w:rPr></w:style>'
           '</w:styles>')


def _run(text: str, bold: bool = False, color: str = "", size: int = 0) -> str:
    rtl = bidi.is_rtl(text)  # v4.0.11 阿拉伯文：Word 要另外標 w:rtl，粗體、字級也有自己的一份（bCs、szCs）
    props = (("<w:b/>" + ("<w:bCs/>" if rtl else "") if bold else "") + (f'<w:color w:val="{color}"/>' if color else "")
             + (f'<w:sz w:val="{size}"/>' + (f'<w:szCs w:val="{size}"/>' if rtl else "") if size else "") + ("<w:rtl/>" if rtl else ""))
    rpr = f"<w:rPr>{props}</w:rPr>" if props else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def _para(runs: str, style: str = "", after: int = -1) -> str:
    ppr = ((f'<w:pStyle w:val="{style}"/>' if style else "") + ("<w:bidi/>" if "<w:rtl/>" in runs else "")
           + (f'<w:spacing w:after="{after}"/>' if after >= 0 else ""))
    return f"<w:p>{f'<w:pPr>{ppr}</w:pPr>' if ppr else ''}{runs}</w:p>"


def entry_paras(entries: List[se.SubtitleEntry], mode: str = "bilingual", timestamps: bool = True,
                speakers: bool = True, base: float = 0.0) -> List[str]:
    """逐字稿的 Word 段落（v3.58 會後紀錄包也用）。"""
    body: List[str] = []
    for e in entries:
        lines = [x for x in _texts(e, mode) if x]
        if not lines:
            continue
        head = []
        if timestamps:
            head.append(_run(clock_of(e, base) + "  ", color="808080", size=18))
        if speakers and e.speaker:
            head.append(_run(e.speaker, bold=True, size=18))
        if head:
            body.append(_para("".join(head), after=0))
        for k, line in enumerate(lines):
            last = k == len(lines) - 1
            body.append(_para(_run(line, color="595959" if (k > 0) else ""), after=160 if last else 0))
    return body


def heading_para(text: str) -> str:
    return _para(_run(text), style="Heading1")


def bullet_para(text: str, mark: str = "•") -> str:
    return _para(_run(f"{mark} {text}"), after=40)


def text_para(text: str, color: str = "", size: int = 0) -> str:
    return _para(_run(text, color=color, size=size))


def as_docx(entries: List[se.SubtitleEntry], title: str, mode: str = "bilingual", timestamps: bool = True,
            speakers: bool = True, base: float = 0.0) -> bytes:
    return docx_package([_para(_run(title), style="Title")] + entry_paras(entries, mode, timestamps, speakers, base), title)


def docx_package(body: List[str], title: str) -> bytes:
    """段落 → .docx（手寫 OOXML zip，不用新套件，所以 QuickUpdate 就能更新）。"""
    doc = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{_W}"><w:body>'
           + "".join(body)
           + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" '
             'w:header="567" w:footer="567" w:gutter="0"/></w:sectPr></w:body></w:document>')
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties '
            'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{escape(title)}</dc:title><dc:creator>EvoInterpreter</dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created></cp:coreProperties>')
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CT)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("word/_rels/document.xml.rels", _DOC_RELS)
        z.writestr("word/document.xml", doc)
        z.writestr("word/styles.xml", _STYLES)
        z.writestr("docProps/core.xml", core)
    return buf.getvalue()


def card_text(original: str, translation: str, mode: str) -> str:
    """字幕卡右鍵「複製原文／譯文／雙語」。"""
    e = se.SubtitleEntry(0.0, 0.0, original or "", translation or "")
    return "\n".join(x for x in _texts(e, mode) if x)


class SessionCache:
    """逐字稿中心開著時重用已讀過的場次（檔案大小與修改時間沒變就不重讀）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._known: Dict[str, Tuple[Tuple[int, float], Session]] = {}

    def sessions(self, folder: Path) -> List[Session]:
        fresh = list_sessions(folder, include_empty=True)
        out: List[Session] = []
        with self._lock:
            for s in fresh:
                try:
                    st = s.source.stat() if s.source else None
                    sig = (st.st_size, st.st_mtime) if st else (0, 0.0)
                except OSError:
                    sig = (0, 0.0)
                old = self._known.get(s.stamp)
                if old and old[0] == sig:
                    old[1].files = s.files
                    s = old[1]
                else:
                    self._known[s.stamp] = (sig, s)
                if s.count > 0:
                    out.append(s)
        return out
