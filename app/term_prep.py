"""v3.42 會前一鍵備詞：從會議邀請、議程、簡報或貼上的文字挑出人名、產品名／型號與縮寫，讓使用者勾選後加入專有名詞。

3.38 實測：雲端辨識拿到詞彙表後，19 個台灣人名認對的次數 5–7 → 18；麻煩的是要一個一個手動加。這裡把開會前手上就有的
文件讀一遍，列出候選詞（只列，不自動加），使用者勾了才加入。

- 讀檔（全在本機，不連網）：.docx／.pptx／.xlsx 是 zip 裡的 XML，用正規表示式取文字（不加新套件，QuickUpdate 照常；
  也不用 XML 解析器，打包裡沒有 xml.etree，而且不展開實體）；.ics（Teams／Outlook 邀請）取主旨、說明與出席者名字；
  .eml 取主旨、寄件者／收件者名字、內文，附件裡的 .ics／.docx／.pptx 一起讀；.txt／.md／.csv 直接讀。
  大小有上限（`MAX_FILE_BYTES`、`MAX_MEMBER_BYTES`、`MAX_TEXT_CHARS`），壓縮炸彈讀不進來。
- 挑詞（`extract`）：出席者名單＝人名（預設勾）；「與會者：」「Attendees:」這類標籤後面的名字；中文名＋職稱
  （陳大文經理）；縮寫（PTZ、EVT）；型號（ZPH520、ZP342+）；駝峰式產品名（SmartHub）；一般英文字典裡沒有的
  大寫開頭字（Contoso、Wei Chen）。字典裡都有的大寫詞組（John Smith、Sales Review）只在句中出現時列出、預設不勾。
  Teams 邀請固定的說明文字、網址、email 先拿掉。已在詞彙表的詞不列（另外算數量）。
- 加入（`merge_glossary`）：勾的詞排到詞彙表最前面——語音辨識（faster-whisper hotwords、雲端 prompt）一次只參考
  前 24 個詞，排在後面等於沒用。已有的詞不覆蓋使用者的寫法。
log 只記數量，不記詞或內文（U15）。
"""
from __future__ import annotations

import email
import html
import re
import zipfile
from dataclasses import dataclass, field
from email import policy
from email.utils import getaddresses
from io import BytesIO
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .term_suggest import COMMON as _SUGGEST_COMMON, clean_roster_name

DATA = Path(__file__).resolve().parent / "data"

SUPPORTED_EXTS = (".docx", ".pptx", ".xlsx", ".ics", ".eml", ".txt", ".md", ".csv")
MAX_FILE_BYTES = 40 * 1024 * 1024  # 簡報常有圖片，整個檔可以大；文字部分另有上限
MAX_MEMBER_BYTES = 16 * 1024 * 1024  # zip 裡單一個 XML 解開後的上限（壓縮炸彈）
MAX_MEMBERS = 400
MAX_TEXT_CHARS = 600_000
MAX_CANDIDATES = 200
HOTWORD_LIMIT = 24
LONG_WORD = 15  # vad_asr：hotwords／雲端 prompt 只取詞彙表前 24 個

KIND_PERSON = "person"
KIND_PRODUCT = "product"
KIND_ACRONYM = "acronym"
KIND_NAME = "name"
KIND_LABEL = {KIND_PERSON: "人名", KIND_PRODUCT: "產品／型號", KIND_ACRONYM: "縮寫", KIND_NAME: "專有名詞"}
_KIND_ORDER = {KIND_PERSON: 0, KIND_PRODUCT: 1, KIND_ACRONYM: 2, KIND_NAME: 3}


class PrepError(Exception):
    """讀不了的檔（格式不支援、太大、壞掉）；訊息給使用者看。"""


@dataclass
class Source:
    """一份文件讀出來的東西：內文＋結構化的人名（邀請的出席者、email 收件者）。"""

    text: str = ""
    people: List[str] = field(default_factory=list)

    def extend(self, other: "Source") -> None:
        if other.text:
            self.text = (self.text + "\n" + other.text) if self.text else other.text
        for p in other.people:
            if p not in self.people:
                self.people.append(p)


@dataclass
class Candidate:
    term: str
    kind: str
    count: int = 1
    example: str = ""
    checked: bool = True
    first: int = 0  # 第一次出現的位置（排序用）


# ---------------------------------------------------------------- 讀檔

def _decode(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    for enc in ("utf-8", "cp950"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", "replace")


def _ooxml_text(xml: str, ns: str, para: str = "p", text: str = "t") -> str:
    """OOXML 的文字：<ns:t> 內容，段落結尾換行，tab／換行符號變空白。不展開任何實體（只認 XML 內建的）。"""
    out: List[str] = []
    pat = re.compile(
        rf"<{ns}:{text}(?:\s[^>]*)?>([^<]*)</{ns}:{text}>|</{ns}:{para}>|<{ns}:(?:tab|br)\b[^>]*/>" if ns
        else rf"<{text}(?:\s[^>]*)?>([^<]*)</{text}>|</{para}>"
    )
    for m in pat.finditer(xml):
        if m.group(1) is not None:
            out.append(html.unescape(m.group(1)))
        elif m.group(0).startswith("</"):
            out.append("\n")
        else:
            out.append(" ")
    return "".join(out)


def _num_key(name: str) -> Tuple[int, str]:
    m = re.search(r"(\d+)\.xml$", name)
    return (int(m.group(1)) if m else 0, name)


def _read_zip(data: bytes, ext: str) -> Source:
    try:
        zf = zipfile.ZipFile(BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise PrepError("檔案壞掉或不是 Office 檔，讀不出來。") from exc
    infos = zf.infolist()
    if len(infos) > 5000:
        raise PrepError("檔案裡的項目太多，讀不出來。")
    names = {i.filename: i for i in infos}
    if ext == ".docx":
        pick = ["word/document.xml"] + sorted(n for n in names if re.fullmatch(r"word/(header|footer)\d*\.xml", n)) + [
            n for n in ("word/footnotes.xml", "word/endnotes.xml") if n in names]
        ns, para = "w", "p"
    elif ext == ".pptx":
        slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=_num_key)
        notes = sorted((n for n in names if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", n)), key=_num_key)
        pick, ns, para = slides + notes, "a", "p"
    else:  # .xlsx：共用字串表就是儲存格裡的文字
        pick, ns, para = ["xl/sharedStrings.xml"], "", "si"
    parts: List[str] = []
    total = 0
    for n in pick[:MAX_MEMBERS]:
        info = names.get(n)
        if info is None:
            continue
        if info.file_size > MAX_MEMBER_BYTES:
            raise PrepError("檔案裡的文字部分太大，讀不出來。")
        total += info.file_size
        if total > MAX_MEMBER_BYTES * 4:
            break
        try:
            xml = zf.read(info).decode("utf-8", "replace")
        except (zipfile.BadZipFile, OSError, ValueError, RuntimeError) as exc:  # RuntimeError：加密的檔
            raise PrepError("檔案壞掉或有密碼保護，讀不出來。") from exc
        parts.append(_ooxml_text(xml, ns, para))
    if not parts and ext == ".docx" and "word/document.xml" not in names:
        raise PrepError("這不是 Word 檔（.docx），讀不出來。")
    if not parts and ext == ".pptx" and not any(n.startswith("ppt/") for n in names):
        raise PrepError("這不是 PowerPoint 檔（.pptx），讀不出來。")
    return Source("\n".join(parts))


_ICS_TEXT_FIELDS = {"SUMMARY", "DESCRIPTION", "LOCATION", "COMMENT"}


def _ics_unescape(v: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def read_ics(text: str) -> Source:
    """會議邀請（iCalendar）：主旨、說明、地點，出席者與主辦人的名字（CN=）。"""
    src = Source()
    text = re.sub(r"\r+\n|\r", "\n", text or "")
    lines = re.sub(r"\n[ \t]", "", text).splitlines()  # 折行接回去
    chunks: List[str] = []
    for ln in lines:
        m = re.match(r"([A-Za-z-]+)((?:;[^:]*)?):(.*)$", ln)
        if not m:
            continue
        name, params, value = m.group(1).upper(), m.group(2), m.group(3)
        if name in _ICS_TEXT_FIELDS:
            chunks.append(_ics_unescape(value))
        elif name in ("ATTENDEE", "ORGANIZER"):
            cn = re.search(r';CN=(?:"([^"]*)"|([^;:]*))', params, re.IGNORECASE)
            nm = (cn.group(1) or cn.group(2) or "").strip() if cn else ""
            if nm and "@" not in nm and nm not in src.people:
                src.people.append(nm)
    src.text = "\n".join(chunks)
    return src


def _html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    return html.unescape(s)


def read_eml(data: bytes, depth: int = 0) -> Source:
    """一封 email：主旨、寄件者／收件者的名字、內文；附件裡的邀請（.ics）與 Office 檔一起讀。"""
    try:
        msg = email.message_from_bytes(data, policy=policy.default)
    except Exception as exc:  # noqa: BLE001 — email 套件對壞信件會丟各種例外
        raise PrepError("這封信讀不出來。") from exc
    src = Source()
    try:
        subject = str(msg.get("subject", "") or "")
    except Exception:  # noqa: BLE001
        subject = ""
    for hdr in ("from", "to", "cc"):
        try:
            values = [str(v) for v in msg.get_all(hdr, [])]
        except Exception:  # noqa: BLE001
            values = []
        for nm, addr in getaddresses(values):
            nm = nm.strip().strip('"')
            if nm and "@" not in nm and nm not in src.people:
                src.people.append(nm)
    texts = [subject]
    plain_seen = False
    htmls: List[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        fname = (part.get_filename() or "").lower()
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:  # noqa: BLE001
            continue
        if len(payload) > MAX_FILE_BYTES:
            continue
        if ctype == "text/calendar" or fname.endswith(".ics"):
            src.extend(read_ics(_decode(payload)))
        elif fname.endswith((".docx", ".pptx", ".xlsx")):
            try:
                src.extend(_read_zip(payload, Path(fname).suffix))
            except PrepError:
                pass
        elif fname.endswith(".eml") and depth < 2:
            try:
                src.extend(read_eml(payload, depth + 1))
            except PrepError:
                pass
        elif ctype == "text/plain" and not fname:
            texts.append(_decode(payload))
            plain_seen = True
        elif ctype == "text/html" and not fname:
            htmls.append(_html_to_text(_decode(payload)))
    if not plain_seen:
        texts.extend(htmls)
    src.extend(Source("\n".join(t for t in texts if t)))
    return src


def from_text(text: str) -> Source:
    """貼上的文字（也可能是整份邀請的 iCalendar 內容）。"""
    text = text or ""
    if "BEGIN:VCALENDAR" in text.upper():
        return read_ics(text)
    return Source(text)


def read_file(path) -> Source:
    p = Path(path)
    ext = p.suffix.lower()
    if ext not in SUPPORTED_EXTS:
        if ext in (".doc", ".ppt", ".xls"):
            raise PrepError("舊版 Office 格式（.doc／.ppt／.xls）讀不出來：請另存成 .docx／.pptx／.xlsx，或直接貼上文字。")
        if ext == ".msg":
            raise PrepError("Outlook 的 .msg 讀不出來：請把邀請另存成 .ics，或直接貼上邀請的文字。")
        if ext == ".pdf":
            raise PrepError("PDF 讀不出來：請複製裡面的文字貼上。")
        raise PrepError("這種檔案讀不出來：支援 .pptx、.docx、.xlsx、.ics、.eml、.txt。")
    try:
        size = p.stat().st_size
    except OSError as exc:
        raise PrepError("找不到這個檔案。") from exc
    if size > MAX_FILE_BYTES:
        raise PrepError("檔案太大（超過 40 MB），讀不出來。")
    try:
        data = p.read_bytes()
    except OSError as exc:
        raise PrepError("檔案打不開（可能正被其他程式使用）。") from exc
    if ext in (".docx", ".pptx", ".xlsx"):
        return _read_zip(data, ext)
    if ext == ".eml":
        return read_eml(data)
    text = _decode(data)
    if ext == ".ics":
        return read_ics(text)
    return from_text(text)


# ---------------------------------------------------------------- 挑詞

_WORDS: Optional[Set[str]] = None
# 會議、專案常用但 SCOWL 字表沒收的字（不然「Roadmap」「Kickoff」會被當成專有名詞）
_EXTRA_COMMON = set("""
roadmap onboarding offboarding deliverable stakeholder livestream signoff standup headcount offsite onsite followup
breakout attendee rollout scrum retro changelog hotfix handoff handover offline online app apps webinar workstream
timeline kickoff wrapup recap checklist teammate whiteboard spreadsheet dashboard backend frontend upsell downtime
uptime workaround walkthrough feedback inbox outbox username password login logout signup setup startup smartphone
""".split())
_WORDS_ZH2: Optional[Set[str]] = None


def common_words() -> Set[str]:
    global _WORDS
    if _WORDS is None:
        words: Set[str] = set()
        try:
            for ln in (DATA / "words_en_common.txt").read_text(encoding="ascii", errors="ignore").splitlines():
                if ln and not ln.startswith("#"):
                    words.add(ln.strip())
        except OSError:
            pass
        _WORDS = words | _EXTRA_COMMON
    return _WORDS


def _zh_words2() -> Set[str]:
    global _WORDS_ZH2
    if _WORDS_ZH2 is None:
        words: Set[str] = set()
        try:
            for ln in (DATA / "zh_words2.txt").read_text(encoding="utf-8").splitlines():
                if ln and not ln.startswith("#"):
                    words.add(ln.strip())
        except OSError:
            pass
        _WORDS_ZH2 = words
    return _WORDS_ZH2


def _is_common_en(word: str) -> bool:
    w = word.lower().strip("'’")
    if w.endswith(("'s", "’s")):
        w = w[:-2]
    if len(w) < 3 or len(w) >= LONG_WORD:
        return True  # 15 個字母以上的字當一般字（這麼長的人名、產品名很少；字表也就不存它們）
    return derivable(w, common_words())


def derivable(w: str, words: Set[str], depth: int = 3) -> bool:
    """w 在字表裡，或去掉規則變化／常見字首後（最多 depth 層）在字表裡。產生字表的工具也用這個判斷要不要存。"""
    if w in words:
        return True
    if depth <= 0:
        return False
    for suf, rep in _INFLECTIONS:
        if w.endswith(suf) and len(w) - len(suf) >= 3 and derivable(w[: -len(suf)] + rep, words, depth - 1):
            return True
    for pre in _PREFIXES:
        if w.startswith(pre) and len(w) - len(pre) >= 4 and derivable(w[len(pre):], words, depth - 1):
            return True
    return False


# 字表裡省掉的規則變化（同一套規則產生 words_en_common.txt：字根在表裡，變化形就不另外存）
_INFLECTIONS = (("s", ""), ("es", ""), ("ies", "y"), ("ed", ""), ("ed", "e"), ("ied", "y"), ("ing", ""), ("ing", "e"),
                ("ly", ""), ("ily", "y"), ("er", ""), ("er", "e"), ("ers", ""), ("ers", "e"), ("est", ""), ("ness", ""),
                ("less", ""), ("ful", ""), ("ment", ""), ("ments", ""), ("able", ""), ("ally", "al"))
_PREFIXES = ("un", "re", "non", "over", "under", "out", "mis", "dis", "pre", "inter", "super", "sub", "self")


# 常見、不需要加詞彙表的縮寫（會議、文件、Office 常見字）
COMMON_ACRONYMS = {a for a in _SUGGEST_COMMON if a.isupper()} | set(
    """
    PPT PPTX DOC DOCX XLS XLSX TXT CSV PNG JPG JPEG GIF URL URLS HTTP HTTPS WWW COM NET ORG HTML FAQ FAQS QA QNA TBA TBC
    ETC NB RE FW FWD CC BCC RSVP ASAP AOB EOD EOW EOM COB OOO WFH UTC GMT CST PST EST EDT PDT CET JST KST HKT TPE
    II III IV VI VII VIII IX XI XII XIII XIV XV XX
    PIN SMS VPN WIFI LAN WAN CPU GPU RAM SSD HDD IO API SDK UI UX OS
    MON TUE WED THU FRI SAT SUN JAN FEB MAR APR JUN JUL AUG SEP SEPT OCT NOV DEC
    MS TEAMS ZOOM WEBEX OUTLOOK EXCEL WORD
    VCALENDAR VEVENT VTIMEZONE TZID MAILTO DTSTART DTEND
    """.split()
)
# 大家都會唸、辨識本來就認得的產品名（列出來但預設不勾）
KNOWN_BRANDS = {
    b.casefold() for b in """
    PowerPoint SharePoint OneDrive OneNote YouTube iPhone iPad iPadOS macOS iOS LinkedIn WhatsApp GitHub GitLab JavaScript
    TypeScript PayPal WeChat WordPress PlayStation FaceTime AirPods MacBook iCloud ChatGPT OpenAI DeepMind PhD MSc BSc
    McDonald McDonald's DevOps FinTech eBay iMac AirDrop LibreOffice OpenOffice NetFlix TikTok
    """.split()
}

_ZH_SURNAMES = frozenset(
    "陳林黃張李王吳劉蔡楊許鄭謝洪郭邱曾廖賴徐周葉蘇莊呂江何蕭羅高潘簡朱鍾彭游詹胡施沈余盧梁趙顏柯翁魏孫戴范方宋鄧杜傅侯曹薛丁卓"
    "阮馬董溫唐藍石蔣古紀姚連馮歐程湯田康姜白汪鄒尤巫鐘黎涂龔嚴韓袁金童陸夏柳凃邵錢伍倪于譚駱熊任甘秦顧毛章史官萬俞雷粘"
    "饒闕凌崔尹孔辛武辜陶易段龍韋葛池孟殷麥賀祝喬齊房邢向管包谷莫祁裴樊穆苗關單車成文花"
    "陈林黄张李王吴刘蔡杨许郑谢洪郭邱曾廖赖徐周叶苏庄吕江何萧罗高潘简朱钟彭游詹胡施沈余卢梁赵颜柯翁魏孙戴范方宋邓杜傅侯曹薛"
    "马董温汤蓝蒋纪姚连冯欧程汤田康姜白汪邹尤巫钟黎龚严韩袁金童陆夏柳邵钱伍倪于谭骆熊任甘秦顾毛章史官万俞雷饶阙凌崔尹孔"
)
_ZH_COMPOUND = ("歐陽", "司馬", "諸葛", "上官", "司徒", "張簡", "范姜", "東方", "皇甫", "公孫", "慕容", "令狐", "欧阳", "司马", "诸葛")
_ZH_TITLES = sorted(
    """總經理 副總經理 執行長 董事長 副董事長 總監 副總 協理 經理 副理 襄理 處長 副處長 主任 副主任 組長 課長 部長 科長 院長
    所長 廠長 特助 專員 工程師 設計師 老師 教授 博士 醫師 律師 會計師 先生 小姐 女士 同學 學長 學姊 主席 秘書 助理
    总经理 副总经理 执行长 董事长 总监 副总 协理 经理 副理 处长 主任 组长 课长 部长 院长 厂长 特助 专员 工程师 设计师
    老师 教授 博士 医师 律师 先生 小姐 女士 同学 主席 秘书 助理""".split(),
    key=len,
    reverse=True,
)
# 名字後面常接的動作（「張志豪負責」「林美華報告」）
_ZH_FOLLOW = _ZH_TITLES + sorted("""負責 報告 說明 主持 主講 分享 處理 跟進 確認 提供 協助 安排 簡報 介紹 回覆 追蹤
    负责 报告 说明 主持 主讲 分享 处理 跟进 确认 提供 协助 安排 简报 介绍 回复 追踪""".split(), key=len, reverse=True)
# 名字中間不會出現的字（「陳列」「高的」這類不是名字）
_ZH_NOT_IN_NAME = set("的了是在和與及或為於就也都而但被把對向從與个們们这這那哪什麼么吗嗎呢吧啊年月日時时分點点號号個")
_LABEL = re.compile(
    r"^\s*(?:與會者|与会者|出席者?|參加者|参加者|參與者|参与者|與會人員|出席人員|主持人?|主講人?|主讲人?|講者|讲者|報告人|报告人|"
    r"負責人|负责人|聯絡人|联系人|窗口|受邀者|必要出席者|選擇性出席者|收件者|收件人|副本|寄件者|發件人|"
    r"attendees?|participants?|invitees?|presenters?|speakers?|hosts?|organi[sz]ers?|owners?|pic|"
    r"required(?:\s+attendees)?|optional(?:\s+attendees)?|to|cc|from|moderators?|panel(?:ists)?)\s*[:：]\s*(.+)$",
    re.IGNORECASE | re.MULTILINE,
)
# Teams／Outlook 邀請裡固定的說明文字（不是會議內容）
_BOILERPLATE = re.compile(
    r"microsoft teams|join the meeting|join on your computer|meeting id|passcode|dial[- ]in|dial in by phone|"
    r"phone conference id|find a local number|meeting options|need help|learn more|reset dial-in pin|join with a video|"
    r"video conferencing device|tenant key|for organizers|help\b.*legal|privacy and security|"
    r"加入會議|立即加入|會議識別碼|會議 ID|密碼[:：]|撥入|電話會議識別碼|尋找當地號碼|會議選項|需要協助|深入了解|重設撥入 PIN|"
    r"使用電腦或行動應用程式加入|以視訊會議裝置加入",
    re.IGNORECASE,
)
_URL = re.compile(r"(?:https?://|www\.)\S+|<[^<>@\s]+@[^<>\s]+>|\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b|mailto:\S+", re.IGNORECASE)
_ACRONYM = re.compile(r"(?<![A-Za-z0-9&-])([A-Z][A-Z0-9]{1,7})(?:s)?(?![A-Za-z0-9&]|-[A-Za-z0-9])")
_CODE = re.compile(r"(?<![\w.+\-/])([A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*\+?)(?![\w/-]|\.\d)")
_CODE_SKIP = re.compile(r"^(?:Q[1-4]|H[12]|FY\d{2,4}|CY\d{2,4}|WK?\d{1,2}|[vV]\d[\d.]*|[xX]\d+|[A-Za-z]\d|[pP]\d{1,2}|"
                        r"\d+[A-Za-z]*|[A-Za-z]{1,2}\d{1,2}(?:am|pm|AM|PM)|UTF\d+|MP[34]|H26[45]|PS[2-5]|[MS][0-9]{1,2}am)$")
_MIXED = re.compile(r"(?<![\w'’])((?:[a-z]+[A-Z]|[A-Z]{2,}[a-z]|[A-Z][a-z]+[A-Z])[A-Za-z]*)(?![\w'’])")
_CAP_SEQ = re.compile(r"(?<![\w'’-])([A-Z][a-z]+(?:[-'’][A-Za-z]+)?(?:[ \t]+[A-Z][a-z]+(?:[-'’][A-Za-z]+)?){0,4})(?![\w'’-])")
_QUOTED = re.compile(r"[「『《〈“\"]([^「」『』《》〈〉“”\"\n]{2,16})[」』》〉”\"]")
_CJK = re.compile(r"[㐀-鿿]")
_SPLIT_NAMES = re.compile(r"[;；,，、/／|｜\t]+|\s{2,}| (?:and|與|和|及) ")


def _clean_lines(text: str) -> List[str]:
    out = []
    for ln in (text or "")[:MAX_TEXT_CHARS].splitlines():
        if _BOILERPLATE.search(ln) or re.fullmatch(r"\s*[_\-=*.·•]{3,}\s*", ln):
            continue
        ln = _URL.sub(" ", ln).strip()
        if ln:
            out.append(ln)
    return out


def _is_zh_name(tok: str) -> bool:
    tok = tok.strip()
    if not (2 <= len(tok) <= 4) or not all("㐀" <= c <= "鿿" for c in tok):
        return False
    if tok[:2] in _ZH_COMPOUND:
        rest = tok[2:]
    elif tok[0] in _ZH_SURNAMES:
        rest = tok[1:]
    else:
        return False
    if not rest or len(rest) > 2 or any(c in _ZH_NOT_IN_NAME for c in rest):
        return False
    return not any(tok.endswith(t) for t in _ZH_TITLES)


def _zh_common_word(tok: str) -> bool:
    try:
        from .zh_script import to_simplified

        s = to_simplified(tok)
    except Exception:  # noqa: BLE001
        s = tok
    words = _zh_words2()
    return s in words or (len(s) == 3 and (s[:2] in words and s[1:] in words))


def _clean_person(raw: str) -> str:
    s = re.sub(r"<[^>]*>|\[[^\]]*\]", " ", raw or "")
    s = _URL.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" .;:-'\"")
    if re.fullmatch(r"[A-Za-z'’-]+, [A-Za-z'’ -]+", s):  # Outlook 的「Chen, Wei」→「Wei Chen」
        last, first = s.split(", ", 1)
        s = f"{first} {last}"
    return clean_roster_name(s)


def _looks_like_person(name: str) -> bool:
    if _CJK.search(name):
        return _is_zh_name(name)
    words = name.split()
    if not 1 <= len(words) <= 4:
        return False
    if not all(re.fullmatch(r"[A-Z][A-Za-z'’.-]*", w) for w in words):
        return False
    return len(words) >= 2 or not _is_common_en(words[0])


def _norm(term: str) -> str:
    return re.sub(r"\s+", " ", term.casefold()).strip()


class _Collector:
    def __init__(self) -> None:
        self.items: Dict[str, Candidate] = {}
        self.order = 0

    def add(self, term: str, kind: str, example: str = "", checked: bool = True) -> None:
        term = term.strip()
        if not term or len(term) > 48:
            return
        key = _norm(term)
        c = self.items.get(key)
        if c is None:
            self.order += 1
            self.items[key] = Candidate(term, kind, 1, example[:80], checked, self.order)
            return
        c.count += 1
        if _KIND_ORDER[kind] < _KIND_ORDER[c.kind] or (kind == c.kind and checked and not c.checked):
            c.kind = kind if _KIND_ORDER[kind] < _KIND_ORDER[c.kind] else c.kind
            c.checked = c.checked or checked
        if not c.example and example:
            c.example = example[:80]


def _title_case_line(ln: str) -> bool:
    words = re.findall(r"[A-Za-z][A-Za-z'’-]*", ln)
    if len(words) < 3:
        return False
    caps = sum(1 for w in words if w[0].isupper())
    return caps / len(words) > 0.6


def extract(src: Source, glossary: Iterable[str] = ()) -> Tuple[List[Candidate], int]:
    """候選詞（排好順序），以及已經在詞彙表裡、所以沒列出的數量。"""
    col = _Collector()
    for raw in src.people:
        nm = _clean_person(raw)
        if nm and (_CJK.search(nm) or any(c.isalpha() for c in nm)):
            col.add(nm, KIND_PERSON, "", True)
    lines = _clean_lines(src.text)
    for ln in lines:
        m = _LABEL.match(ln)
        if m:
            for tok in _SPLIT_NAMES.split(m.group(1)):
                nm = _clean_person(re.sub(r"[（(][^)）]*[)）]", "", tok))
                if nm and _looks_like_person(nm):
                    col.add(nm, KIND_PERSON, ln, True)
            _extract_line(m.group(1), col, ln)  # 標籤本身（Attendees、與會者）不是詞
            continue
        _extract_line(ln, col)
    gl = {_norm(g) for g in glossary if g and g.strip()}
    out: List[Candidate] = []
    skipped = 0
    for key, c in col.items.items():
        if key in gl:
            skipped += 1
            continue
        out.append(c)
    # 名字已經以「Wei Chen」列出時，不再單獨列「Chen」
    full = [c for c in out if " " in c.term]
    out = [c for c in out if " " in c.term or c.kind == KIND_PERSON
           or not any(re.search(rf"(?<!\w){re.escape(c.term)}(?!\w)", f.term) for f in full)]
    out.sort(key=lambda c: (not c.checked, _KIND_ORDER[c.kind], -c.count, c.first))
    return out[:MAX_CANDIDATES], skipped


def _zh_name_before(s: str, i: int) -> str:
    """s[i:] 開頭是「中文名＋職稱或動作」（陳大文經理、張志豪負責）→ 那個名字；不是 → ""。"""
    if s[i] not in _ZH_SURNAMES and s[i:i + 2] not in _ZH_COMPOUND:
        return ""
    for L in (3, 2, 4):
        nm = s[i:i + L]
        if len(nm) == L and _is_zh_name(nm) and any(s.startswith(t, i + L) for t in _ZH_FOLLOW):
            return nm
    return ""


def _extract_line(ln: str, col: _Collector, example: str = "") -> None:
    example = example or ln
    # 中文名＋職稱或動作：陳大文經理、王小明老師、張志豪負責
    found = []
    for i, ch in enumerate(ln):
        if i > 0 and "㐀" <= ln[i - 1] <= "鿿" and ln[i - 1] not in "與和及跟請由向給把被對讓叫找問、，":
            continue  # 前一個字也是中文：多半是詞的一部分（「高陳列」）
        nm = _zh_name_before(ln, i)
        if nm:
            found.append(nm)
            col.add(nm, KIND_PERSON, example, True)
    # 一行裡用頓號、逗號隔開的幾個中文名字（議程的出席名單、表格）
    toks = [t.strip() for t in _SPLIT_NAMES.split(ln) if t.strip()]
    zh_names = [t for t in toks if _is_zh_name(t) and not _zh_common_word(t)]
    if zh_names and (len(zh_names) + len(found) >= 2 or len(toks) == 1):
        for t in zh_names:
            col.add(t, KIND_PERSON, example, len(zh_names) + len(found) >= 2)
    for m in _QUOTED.finditer(ln):
        q = m.group(1).strip()
        if q and not re.search(r"[，。,.!?！？：:；;]", q):
            col.add(q, KIND_NAME, example, False)
    for m in _CODE.finditer(ln):
        tok = m.group(1).rstrip("-")
        if len(tok) >= 3 and any(c.isdigit() for c in tok) and not _CODE_SKIP.match(tok):
            col.add(tok, KIND_PRODUCT, example, True)
    for m in _ACRONYM.finditer(ln):
        tok = m.group(1)
        if tok in COMMON_ACRONYMS or tok.isdigit() or sum(c.isalpha() for c in tok) < 2:
            continue
        if any(c.isdigit() for c in tok):
            continue  # 有數字的是型號，上面算過
        if len(tok) >= 4 and _is_common_en(tok):
            continue  # 全大寫的一般字（AGENDA、UPDATE）
        col.add(tok, KIND_ACRONYM, example, True)
    for m in _MIXED.finditer(ln):
        tok = m.group(1)
        if len(tok) < 3 or tok.upper() in COMMON_ACRONYMS or tok.isupper():
            continue
        col.add(tok, KIND_PRODUCT, example, tok.casefold() not in KNOWN_BRANDS)
    title_line = _title_case_line(ln)
    for m in _CAP_SEQ.finditer(ln):
        words = m.group(1).split()
        start = m.start(1)
        # 頭尾的一般字去掉（「Meeting Wei Chen」→「Wei Chen」；「Contoso Team」→「Contoso」）
        while words and _is_common_en(words[0]) and any(not _is_common_en(w) for w in words[1:]):
            start += ln[start:].find(words[0]) + len(words[0])
            words = words[1:]
        while len(words) > 1 and _is_common_en(words[-1]) and any(not _is_common_en(w) for w in words[:-1]):
            words = words[:-1]
        words = [w for w in words if w not in _SUGGEST_COMMON] if len(words) == 1 else words
        if not words:
            continue
        phrase = " ".join(words)
        if any(not _is_common_en(w) for w in words) and not all(w in _SUGGEST_COMMON for w in words):
            if len(words) == 1 and (words[0].upper() in COMMON_ACRONYMS or words[0].casefold() in KNOWN_BRANDS):
                continue
            kind = KIND_PERSON if len(words) >= 2 and all(not _is_common_en(w) for w in words) and len(words) <= 3 else KIND_NAME
            col.add(phrase, kind, example, True)
            continue
        # 字典裡都有的大寫字／詞組（John Smith、the Kestrel demo）：只算句中（前面是小寫字，不是行首、不是標題式
        # 大寫的一行），而且預設不勾
        before = ln[:start].rstrip()
        if (1 <= len(words) <= 3 and not title_line and re.search(r"[a-z]$", before)
                and all(w not in _SUGGEST_COMMON for w in words)
                and not (len(words) == 1 and (words[0].upper() in COMMON_ACRONYMS or words[0] in ("I", "I'm")))):
            col.add(phrase, KIND_NAME, example, False)


def extract_from(sources: Sequence[Source], glossary: Iterable[str] = ()) -> Tuple[List[Candidate], int]:
    merged = Source()
    for s in sources:
        merged.extend(s)
    return extract(merged, glossary)


# ---------------------------------------------------------------- 加入詞彙表

def merge_glossary(glossary: Dict[str, str], items: Iterable[Tuple[str, str]]) -> Tuple[Dict[str, str], int]:
    """勾選的詞放到詞彙表最前面（語音辨識只看前 `HOTWORD_LIMIT` 個）；已有的詞移到前面但保留使用者原本的寫法。
    回傳（新的詞彙表, 新加入的數量）。"""
    existing = {_norm(k): k for k in glossary}
    front: Dict[str, str] = {}
    added = 0
    for term, value in items:
        term = (term or "").strip()
        value = (value or "").strip() or term
        if not term:
            continue
        key = existing.get(_norm(term))
        if key is not None:
            front.setdefault(key, glossary[key])
            continue
        if term not in front:
            front[term] = value
            added += 1
    out = dict(front)
    for k, v in glossary.items():
        out.setdefault(k, v)
    return out, added
