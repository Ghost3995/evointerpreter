"""v3.60 會前簡報預習：會前拿到的英文 .pptx／.docx，整份在背景翻好，做成中英對照的 Word 先讀。

入口：「📋 會前備詞」視窗讀了 .pptx／.docx 之後的「📖 做中英對照 Word」（同一次也找專有名詞，3.42）。
- 讀檔：跟 3.42 一樣用正規表示式讀 zip 裡的 XML（不加新套件，QuickUpdate 就能更新；不展開實體；大小上限同 term_prep）。
  .pptx 照簡報裡的投影片順序（presentation.xml），每張：標題、內文段落（表格儲存格也算）、備忘稿（從投影片的關聯找，
  不是照檔名）；頁碼／日期／頁尾不翻。.docx：段落照順序，標題樣式（heading N／Title，中文 Word 的樣式代號是數字，
  所以從 styles.xml 查名字）開新的一節。
- 翻譯：使用者目前的翻譯設定（_FileEngine.translate，跟即時定稿同一條路：詞彙表、使用者教過的改法）；同一段文字只翻一次；
  只有數字符號、或已經是目標語言的段落不翻；很長的段落切成句子再翻。即時監聽時暫停（跟影片字幕一樣，共用翻譯）。
- 會送到網路的翻譯（免費線上、雲端 API，或智慧自動但這台沒有 AI 離線翻譯）→ 每次按之前先問（U9）；
  做到一半才變成要送（停用了 AI 離線翻譯、改了翻譯引擎）→ 停下來先問，沒回答就不送（v4.0.10）。
  沒同意時由 `LiveTranslator.local_only()` 在翻譯層擋：AI 離線翻譯還在啟動、逾時、當掉、翻不合格都不會改送線上。
- 輸出：原檔旁邊 `<檔名>_雙語.docx`（英文介面 `_bilingual.docx`），已經有就加 (2)，絕不覆蓋；每張投影片一節，兩欄表格
  左原文右譯文、一段對一段，備忘稿另一個表格。先寫 .part 再換名，取消或失敗不留半個檔。
- log 只記數量（U15）。
"""
from __future__ import annotations

import html
import logging
import os
import re
import threading
import zipfile
from dataclasses import dataclass, field, replace
from io import BytesIO
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from . import i18n, term_prep
from . import transcript_store as ts

_log = logging.getLogger(__name__)

DECK_EXTS = (".pptx", ".docx")
MAX_UNITS = 4000  # 段落數上限（一般簡報幾百段）
MAX_PIECE_CHARS = 500  # 比這長的段落切句再翻（AI 離線翻譯一次翻太長容易漏）
FAIL_MARK = "（翻譯失敗"


def is_deck(path) -> bool:
    return str(path).lower().endswith(DECK_EXTS)


@dataclass
class Unit:
    text: str
    kind: str = "body"  # title / body / note / heading
    translation: str = ""
    skipped: bool = False  # 沒翻（數字符號、已經是目標語言）


@dataclass
class Section:
    number: int = 0  # 投影片第幾張（.docx 為 0）
    heading: str = ""
    units: List[Unit] = field(default_factory=list)  # 投影片／這一節的內容
    notes: List[Unit] = field(default_factory=list)  # 備忘稿


# ---------------------------------------------------------------- 讀檔
_A_PARA = re.compile(r"<a:p(?:\s[^>]*)?>(.*?)</a:p>", re.S)
_A_TEXT = re.compile(r"<a:t(?:\s[^>]*)?>([^<]*)</a:t>|<a:(?:br|tab)\b[^>]*/>")
_P_SHAPE = re.compile(r"<p:sp>.*?</p:sp>|<p:sp\s[^>]*>.*?</p:sp>", re.S)
_P_PH = re.compile(r'<p:ph\b[^>]*?type="([A-Za-z]+)"')
_REL = re.compile(r"<Relationship\b([^>]*)/?>")
_SKIP_PH = {"sldNum", "dt", "ftr", "hdr", "sldImg"}


def _attr(s: str, name: str) -> str:
    m = re.search(rf'\b{name}="([^"]*)"', s)
    return html.unescape(m.group(1)) if m else ""


def _a_text(xml: str) -> str:
    out = []
    for m in _A_TEXT.finditer(xml):
        out.append(html.unescape(m.group(1)) if m.group(1) is not None else " ")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _rels(zf: zipfile.ZipFile, names: set, path: str) -> Dict[str, str]:
    """某個 XML 的關聯：Id → 解析後的 zip 內路徑。"""
    folder, base = path.rsplit("/", 1)
    rel = f"{folder}/_rels/{base}.rels"
    if rel not in names:
        return {}
    out = {}
    for m in _REL.finditer(_read(zf, rel)):
        rid, target = _attr(m.group(1), "Id"), _attr(m.group(1), "Target")
        if not rid or not target or _attr(m.group(1), "TargetMode") == "External":
            continue
        parts = folder.split("/")
        for seg in target.split("/"):
            if seg == "..":
                parts = parts[:-1]
            elif seg and seg != ".":
                parts.append(seg)
        out[rid] = "/".join(parts) if not target.startswith("/") else target.lstrip("/")
    return out


def _read(zf: zipfile.ZipFile, name: str) -> str:
    info = zf.getinfo(name)
    if info.file_size > term_prep.MAX_MEMBER_BYTES:
        raise term_prep.PrepError("檔案裡的文字部分太大，讀不出來。")
    try:
        return zf.read(info).decode("utf-8", "replace")
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError) as exc:  # RuntimeError：加密的檔
        raise term_prep.PrepError("檔案壞掉或有密碼保護，讀不出來。") from exc


def _open_zip(data: bytes) -> Tuple[zipfile.ZipFile, set]:
    try:
        zf = zipfile.ZipFile(BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise term_prep.PrepError("檔案壞掉或不是 Office 檔，讀不出來。") from exc
    infos = zf.infolist()
    if len(infos) > 5000:
        raise term_prep.PrepError("檔案裡的項目太多，讀不出來。")
    return zf, {i.filename for i in infos}


def _slide_units(xml: str, placeholder_only: str = "") -> List[Unit]:
    """一張投影片（或備忘稿）的段落。placeholder_only="body"：備忘稿只要內文框（不要投影片縮圖、頁碼）。"""
    units: List[Unit] = []
    title_spans: List[Tuple[int, int]] = []
    skip_spans: List[Tuple[int, int]] = []
    for m in _P_SHAPE.finditer(xml):
        ph = _P_PH.search(m.group(0).split("</p:nvSpPr>", 1)[0])
        typ = ph.group(1) if ph else ""
        if typ in ("title", "ctrTitle"):
            title_spans.append(m.span())
        elif typ in _SKIP_PH or (placeholder_only and typ != placeholder_only):
            skip_spans.append(m.span())
    title_parts: List[str] = []
    for m in _A_PARA.finditer(xml):
        pos = m.start()
        if any(a <= pos < b for a, b in skip_spans):
            continue
        text = _a_text(m.group(1))
        if not text:
            continue
        if any(a <= pos < b for a, b in title_spans):
            title_parts.append(text)
            continue
        units.append(Unit(text, "note" if placeholder_only else "body"))
    if title_parts:
        units.insert(0, Unit(" ".join(title_parts), "title"))
    return units


def read_pptx(data: bytes) -> List[Section]:
    zf, names = _open_zip(data)
    if not any(n.startswith("ppt/") for n in names):
        raise term_prep.PrepError("這不是 PowerPoint 檔（.pptx），讀不出來。")
    order: List[str] = []
    if "ppt/presentation.xml" in names:
        rels = _rels(zf, names, "ppt/presentation.xml")
        pres = _read(zf, "ppt/presentation.xml")
        for m in re.finditer(r"<p:sldId\b([^>]*)/?>", pres):
            target = rels.get(_attr(m.group(1), "r:id"))
            if target and target in names and target not in order:
                order.append(target)
    if not order:  # 沒有清單：照檔名的數字
        order = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=term_prep._num_key)
    sections: List[Section] = []
    count = 0
    for i, path in enumerate(order[:term_prep.MAX_MEMBERS], start=1):
        sec = Section(number=i, units=_slide_units(_read(zf, path)))
        for target in _rels(zf, names, path).values():
            if "/notesSlides/" in target and target in names:
                sec.notes = _slide_units(_read(zf, target), placeholder_only="body")
                break
        if sec.units and sec.units[0].kind == "title":
            sec.heading = sec.units[0].text
        count += len(sec.units) + len(sec.notes)
        if count > MAX_UNITS:
            raise term_prep.PrepError("簡報太長（段落超過上限），請分成幾個檔再做。")
        sections.append(sec)
    return sections


_W_PARA = re.compile(r"<w:p(?:\s[^>]*)?>(.*?)</w:p>|<w:p(?:\s[^>]*)?/>", re.S)
_W_TEXT = re.compile(r"<w:t(?:\s[^>]*)?>([^<]*)</w:t>|<w:(?:tab|br|cr)\b[^>]*/>")


def _heading_styles(zf: zipfile.ZipFile, names: set) -> set:
    """styles.xml：名字是 heading N／Title 的樣式代號（中文 Word 的代號是數字，名字還是 heading 1）。"""
    ids = {"Title", "Subtitle"} | {f"Heading{i}" for i in range(1, 10)}
    if "word/styles.xml" in names:
        for m in re.finditer(r"<w:style\b([^>]*)>(.*?)</w:style>", _read(zf, "word/styles.xml"), re.S):
            sid = _attr(m.group(1), "w:styleId")
            nm = re.search(r'<w:name w:val="([^"]*)"', m.group(2))
            if sid and nm and re.fullmatch(r"(?i)heading \d|title", nm.group(1).strip()):
                ids.add(sid)
    return ids


def read_docx(data: bytes) -> List[Section]:
    zf, names = _open_zip(data)
    if "word/document.xml" not in names:
        raise term_prep.PrepError("這不是 Word 檔（.docx），讀不出來。")
    heads = _heading_styles(zf, names)
    sections: List[Section] = [Section()]
    count = 0
    for m in _W_PARA.finditer(_read(zf, "word/document.xml")):
        inner = m.group(1) or ""
        text = re.sub(r"\s+", " ", "".join(html.unescape(t.group(1)) if t.group(1) is not None else " "
                                            for t in _W_TEXT.finditer(inner))).strip()
        if not text:
            continue
        sty = re.search(r'<w:pStyle w:val="([^"]*)"', inner)
        is_head = (sty is not None and sty.group(1) in heads) or "<w:outlineLvl " in inner.split("</w:pPr>", 1)[0]
        if is_head:
            sections.append(Section(heading=text, units=[Unit(text, "heading")]))
        else:
            sections[-1].units.append(Unit(text))
        count += 1
        if count > MAX_UNITS:
            raise term_prep.PrepError("文件太長（段落超過上限），請分成幾個檔再做。")
    return [s for s in sections if s.units]


def read_deck(path) -> List[Section]:
    p = Path(path)
    ext = p.suffix.lower()
    if ext not in DECK_EXTS:
        raise term_prep.PrepError("中英對照只支援 .pptx、.docx。")
    try:
        if p.stat().st_size > term_prep.MAX_FILE_BYTES:
            raise term_prep.PrepError("檔案太大（超過 40 MB），讀不出來。")
        data = p.read_bytes()
    except OSError as exc:
        raise term_prep.PrepError("檔案打不開（可能正被其他程式使用）。") from exc
    return read_pptx(data) if ext == ".pptx" else read_docx(data)


# ---------------------------------------------------------------- 翻譯
_KANA = re.compile(r"[぀-ヿ]")
_HANGUL = re.compile(r"[가-힯]")
_HAN = re.compile(r"[㐀-鿿]")
_LETTER = re.compile(r"[^\W\d_]", re.U)


def guess_lang(text: str) -> str:
    if _KANA.search(text):
        return "ja"
    if _HANGUL.search(text):
        return "ko"
    # 漢字數 ≥ 英文字數 → 中文（台灣的簡報常是「Kestrel 2027 產品路線圖」「NXT-220 EVT 進度」這種中文夾型號；
    # 實測照字母數算會被當成英文送去翻，AI 離線翻譯回原句 → 翻譯失敗）
    han = len(_HAN.findall(text))
    words = len(re.findall(r"[A-Za-z]+", text))
    if han and han >= words:
        return "zh"
    return "en"


def same_language(lang: str, target: str) -> bool:
    return lang == (target or "").split("-")[0].lower()


def pieces(text: str, limit: int = MAX_PIECE_CHARS) -> List[str]:
    """很長的段落切成句子（照句號），每塊不超過 limit；一句就超過的照原樣。"""
    if len(text) <= limit:
        return [text]
    out: List[str] = []
    cur = ""
    for s in re.split(r"(?<=[.!?。！？;；])\s+", text):
        if cur and len(cur) + 1 + len(s) > limit:
            out.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}" if cur else s
    if cur:
        out.append(cur)
    return out


def units_of(sections: List[Section]) -> List[Unit]:
    return [u for s in sections for u in s.units + s.notes]


class Cancelled(Exception):
    pass


def translate_sections(sections: List[Section], translate: Callable[[str, str], str], target: str,
                       cancel: Optional[threading.Event] = None, gate: Optional[Callable[[], None]] = None,
                       progress: Optional[Callable[[int, int], None]] = None) -> Dict[str, int]:
    """每段翻好填進 Unit.translation。同一段文字只翻一次。回傳數量（log 用，不含內容）。"""
    todo = units_of(sections)
    memo: Dict[str, str] = {}
    stats = {"units": len(todo), "translated": 0, "skipped": 0, "reused": 0, "failed": 0}
    joiner = "" if same_language("zh", target) or same_language("ja", target) else " "
    for i, u in enumerate(todo):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if gate is not None:
            gate()
            if cancel is not None and cancel.is_set():
                raise Cancelled()
        lang = guess_lang(u.text)
        if not _LETTER.search(u.text) or same_language(lang, target):
            u.skipped = True
            stats["skipped"] += 1
        elif u.text in memo:
            u.translation = memo[u.text]
            stats["reused"] += 1
        else:
            outs = []
            for piece in pieces(u.text):
                try:
                    outs.append((translate(piece, lang) or "").strip() or "（翻譯失敗：沒有譯文）")  # 空白要看得出來是沒翻到
                except Cancelled:  # 等使用者回答要不要送到網路時取消了
                    raise
                except Exception as exc:  # noqa: BLE001 一段失敗不影響別段
                    outs.append(f"{FAIL_MARK}：{str(exc)[:80]}）")
            u.translation = joiner.join(o for o in outs if o)
            if any(o.startswith(FAIL_MARK) or not o for o in outs):
                stats["failed"] += 1
            else:
                memo[u.text] = u.translation
                stats["translated"] += 1
        if progress is not None:
            progress(i + 1, len(todo))
    return stats


# ---------------------------------------------------------------- Word
_GRID = 4819  # A4 減左右邊界（transcript_store.docx_package）的一半
_BORDER = '<w:{0} w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'


def _cell(text: str, bold: bool = False, color: str = "", shade: str = "") -> str:
    tcpr = '<w:tcW w:w="2500" w:type="pct"/>' + (f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>' if shade else "")
    return f"<w:tc><w:tcPr>{tcpr}</w:tcPr>{ts._para(ts._run(text, bold=bold, color=color), after=40)}</w:tc>"


def table_xml(rows: List[Tuple[str, str, bool]], head: Tuple[str, str]) -> str:
    """兩欄表格：第一列是欄名（每頁重複），之後每列 (原文, 譯文, 粗體)。"""
    borders = "".join(_BORDER.format(b) for b in ("top", "left", "bottom", "right", "insideH", "insideV"))
    out = [f'<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders>{borders}</w:tblBorders>'
           '<w:tblLayout w:type="fixed"/><w:tblCellMar><w:left w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/>'
           f'</w:tblCellMar></w:tblPr><w:tblGrid><w:gridCol w:w="{_GRID}"/><w:gridCol w:w="{_GRID}"/></w:tblGrid>',
           '<w:tr><w:trPr><w:tblHeader/></w:trPr>' + _cell(head[0], True, "595959", "F2F2F2") + _cell(head[1], True, "595959", "F2F2F2") + "</w:tr>"]
    for src, dst, bold in rows:
        out.append("<w:tr><w:trPr><w:cantSplit/></w:trPr>" + _cell(src, bold) + _cell(dst, bold, "1F4E79") + "</w:tr>")
    out.append("</w:tbl>")
    return "".join(out)


def _row(u: Unit) -> Tuple[str, str, bool]:
    dst = u.text if u.skipped else (u.translation or "—")
    return (u.text, dst, u.kind in ("title", "heading"))


def build_docx(sections: List[Section], name: str, is_pptx: bool) -> bytes:
    title = i18n.pick(f"{name}（中英對照）", f"{name} (bilingual)")
    body = [ts._para(ts._run(title), style="Title"),
            ts.text_para(i18n.pick("EI 自動翻譯，會前預習用；內容以原文為準。", "Machine-translated by EI for reading before the meeting; the original wins."),
                         color="808080", size=18)]
    head = (i18n.pick("原文", "Original"), i18n.pick("譯文", "Translation"))
    for s in sections:
        if is_pptx:
            label = i18n.pick(f"第 {s.number} 張", f"Slide {s.number}")
            body.append(ts.heading_para(i18n.pick(f"{label}：{s.heading}", f"{label}: {s.heading}") if s.heading else label))
        elif s.heading:
            body.append(ts.heading_para(s.heading))
        rows = [_row(u) for u in s.units]
        if rows:
            body.append(table_xml(rows, head))
        if s.notes:
            body.append(ts._para(ts._run(i18n.pick("備忘稿", "Speaker notes"), bold=True, color="595959"), after=40))
            body.append(table_xml([_row(u) for u in s.notes], head))
        body.append(ts._para("", after=120))
    return ts.docx_package(body, title)


def output_path(src: Path) -> Path:
    """原檔旁邊 `<檔名>_雙語.docx`；已經有就加 (2)、(3)…，絕不覆蓋。"""
    suffix = i18n.pick("_雙語", "_bilingual")
    base = src.with_name(f"{src.stem}{suffix}.docx")
    n = 2
    out = base
    while out.exists():
        out = base.with_name(f"{src.stem}{suffix} ({n}).docx")
        n += 1
    return out


def write_new(src: Path, data: bytes) -> Path:
    """先寫 .part 再換名；換名前有人放了同名檔 → 換下一個名字（絕不覆蓋）。"""
    for _ in range(50):
        path = output_path(src)
        part = path.with_name(path.name + ".part")
        part.write_bytes(data)
        if path.exists():
            part.unlink(missing_ok=True)
            continue
        os.replace(part, path)
        return path
    raise FileExistsError(str(src))


# ---------------------------------------------------------------- 背景排隊
@dataclass
class DeckJob:
    path: Path
    state: str = "queued"  # queued / running / paused / ask / done / failed / cancelled
    cloud_ok: str = ""  # 使用者同意送去的地方（空字串＝沒有同意送到網路）
    ask: str = ""  # state == "ask" 時：現在會送去哪裡（等使用者回答）
    done: int = 0
    total: int = 0
    out_path: Optional[Path] = None
    error: str = ""
    stats: Dict[str, int] = field(default_factory=dict)
    cancel: threading.Event = field(default_factory=threading.Event)


def run_job(job: DeckJob, translate: Callable[[str, str], str], target: str,
            gate: Optional[Callable[[DeckJob], None]] = None, on_change: Optional[Callable[[DeckJob], None]] = None) -> DeckJob:
    def changed():
        if on_change is not None:
            on_change(job)

    job.state = "running"
    changed()
    try:
        sections = read_deck(job.path)
        if not units_of(sections):
            raise term_prep.PrepError("這個檔裡沒有文字可以翻。")
        job.total = len(units_of(sections))

        def prog(i, n):
            old = job.done * 100 // max(1, job.total)
            job.done, job.total = i, n
            if i * 100 // max(1, n) != old:  # 百分比變了才通知畫面
                changed()

        job.stats = translate_sections(sections, translate, target, cancel=job.cancel,
                                       gate=(lambda: gate(job)) if gate is not None else None, progress=prog)
        data = build_docx(sections, job.path.name, job.path.suffix.lower() == ".pptx")
        try:
            job.out_path = write_new(job.path, data)
        except PermissionError:  # 原檔的資料夾不能寫（唯讀、網路磁碟）→ 存到逐字稿資料夾
            from .config import TRANSCRIPTS_DIR

            TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
            job.out_path = write_new(TRANSCRIPTS_DIR / job.path.name, data)
        job.state = "done"
        _log.info("Deck preview done: %d slides/sections, %s", len(sections),
                  ", ".join(f"{k}={v}" for k, v in job.stats.items()))
    except Cancelled:
        job.state = "cancelled"
        _log.info("Deck preview cancelled at %d/%d", job.done, job.total)
    except term_prep.PrepError as exc:
        job.state, job.error = "failed", str(exc)
        _log.info("Deck preview: file not usable")
    except Exception as exc:  # noqa: BLE001 不能讓背景執行緒死掉
        job.state, job.error = "failed", f"{type(exc).__name__}"
        _log.warning("Deck preview failed: %s", type(exc).__name__)
    changed()
    return job


ASK_RECHECK_S = 1.0


class DeckQueue:
    """一次做一份；即時監聽時、模型還沒好時暫停（跟影片字幕一樣用 Condition 等，不輪詢）。"""

    def __init__(self, engine_factory: Callable[[], object], on_change: Callable[[DeckJob], None]) -> None:
        self._engine_factory = engine_factory
        # 給畫面的是當下的複本：排在主執行緒的通知處理到時，工作可能已經做完了（不然每個進度通知都會被當成「做好了」）
        self._on_change = lambda j: on_change(replace(j))
        self.jobs: List[DeckJob] = []
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._ready = False
        self._listening = False
        self._closed = False
        self._thread: Optional[threading.Thread] = None

    def set_gate(self, ready: Optional[bool] = None, listening: Optional[bool] = None) -> None:
        with self._lock:
            if ready is not None:
                self._ready = bool(ready)
            if listening is not None:
                self._listening = bool(listening)
            self._wake.notify_all()

    def gate_open(self) -> bool:
        return self._ready and not self._listening

    def _gate(self, job: DeckJob) -> None:
        if self.gate_open() or job.cancel.is_set():
            return
        job.state = "paused"
        self._on_change(job)
        with self._lock:
            while not (self.gate_open() or job.cancel.is_set() or self._closed):
                self._wake.wait()
        if not job.cancel.is_set():
            job.state = "running"
            self._on_change(job)

    def _cloud_gate(self, job: DeckJob, eng) -> None:
        """v4.0.10（U9）：每一段送出前看現在會不會送到網路。開始時不會、做到一半變成會（停用了 AI 離線翻譯、改了翻譯引擎）
        → 停下來等使用者回答；又變成不會送（按了「啟用」）就自己接著做。取消 → 丟 Cancelled，這一段不送。"""
        where = getattr(eng, "cloud_target", None)
        if where is None:
            return
        while True:
            name = str(where() or "")
            if job.cancel.is_set() or self._closed:
                raise Cancelled()
            if not name or name == job.cloud_ok:
                break
            if job.state != "ask" or job.ask != name:
                job.state, job.ask = "ask", name
                self._on_change(job)
            with self._lock:
                if not (job.cancel.is_set() or self._closed or name == job.cloud_ok):
                    self._wake.wait(ASK_RECHECK_S)  # 只有等回答時才定時再看一次：設定改了、包啟用了不會通知這裡
        if job.state == "ask":
            job.state, job.ask = "running", ""
            self._on_change(job)
            self._gate(job)  # 等的時候可能開始監聽了
            if job.cancel.is_set() or self._closed:
                raise Cancelled()
            self._cloud_gate(job, eng)

    def _translate(self, job: DeckJob, eng, text: str, lang: str) -> str:
        """翻一段。使用者沒有同意送到網路 → 只用這台電腦翻（translate_local 在翻譯層擋住，不是只看設定）。
        翻不出來：是整個不能用了（停用、當掉重開也沒用）→ 停下來問；只是這一段不合格 → 標成失敗，接著翻下一段。"""
        from .translator import NetworkNotAllowed

        local = getattr(eng, "translate_local", None)
        while True:
            self._cloud_gate(job, eng)
            if job.cloud_ok or local is None:
                return eng.translate(text, lang)
            try:
                return local(text, lang, lambda: job.cancel.is_set() or self._closed)
            except NetworkNotAllowed:
                if job.cancel.is_set() or self._closed:
                    raise Cancelled() from None
                if not eng.cloud_target():
                    raise

    def answer_cloud(self, ok: bool) -> int:
        """使用者回答「要不要送到網路」：同意 → 正在等的和後面排隊的都照這個答案；不要 → 都取消。回傳幾份。"""
        with self._lock:
            name = next((j.ask for j in self.jobs if j.state == "ask"), "")
            hit = [j for j in self.jobs if j.state in ("queued", "ask")] if name else []
            for j in hit:
                if ok:
                    j.cloud_ok = name
                else:
                    j.cancel.set()
            self._wake.notify_all()
        return len(hit)

    def add(self, paths, cloud_ok: str = "") -> List[DeckJob]:
        """cloud_ok：按下時已經問過、使用者同意送去的地方（cloud_name 的結果）。"""
        added = []
        with self._lock:
            known = {str(j.path).lower() for j in self.jobs if j.state in ("queued", "running", "paused", "ask")}
            for p in paths:
                p = Path(p)
                if not is_deck(p) or str(p).lower() in known:
                    continue
                job = DeckJob(p, cloud_ok=cloud_ok)
                self.jobs.append(job)
                known.add(str(p).lower())
                added.append(job)
            if added and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._run, name="deck-preview", daemon=True)
                self._thread.start()
            self._wake.notify_all()
        for j in added:
            self._on_change(j)
        return added

    def busy(self) -> bool:
        return any(j.state in ("queued", "running", "paused", "ask") for j in self.jobs)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for j in self.jobs:
                j.cancel.set()
            self._wake.notify_all()
        t = self._thread
        if t is not None:
            t.join(timeout=5)
        self._thread = None

    def _next(self) -> Optional[DeckJob]:
        with self._lock:
            while not self._closed:
                for j in self.jobs:
                    if j.state == "queued":
                        if j.cancel.is_set():
                            j.state = "cancelled"
                            continue
                        return j
                self._wake.wait()
        return None

    def _run(self) -> None:
        while True:
            job = self._next()
            if job is None:
                return
            self._gate(job)
            if job.cancel.is_set():
                job.state = "cancelled"
                self._on_change(job)
                continue
            try:
                eng = self._engine_factory()
                target = eng.target_language()
            except Exception as exc:  # noqa: BLE001
                job.state, job.error = "failed", f"{type(exc).__name__}"
                self._on_change(job)
                continue

            def translate(text: str, lang: str, _job=job, _eng=eng) -> str:
                return self._translate(_job, _eng, text, lang)

            run_job(job, translate, target, gate=self._gate, on_change=self._on_change)


# ---------------------------------------------------------------- 雲端
def cloud_name(cfg, local_ai_ok: bool) -> str:
    """這次翻譯會不會送到網路：會 → 給使用者看的名稱；不會 → ""（U9：送雲端前先問）。"""
    from .translator import ONLINE_PROVIDER_KEYS

    prov = (getattr(cfg, "translator_provider", "") or "").strip()
    base = (getattr(cfg, "translator_base_url", "") or "").lower()
    local_url = any(h in base for h in ("127.0.0.1", "localhost", "[::1]"))
    if prov == "offline_nmt":
        return ""
    if prov in ("lm_studio", "ollama"):
        return "" if local_url or not base else "LM Studio／Ollama（另一台電腦）"
    if prov == "auto_best":
        return "" if local_ai_ok else "免費線上翻譯"
    if prov in ONLINE_PROVIDER_KEYS:
        return "免費線上翻譯"
    if prov == "custom" and local_url:
        return ""
    return "雲端 API"
