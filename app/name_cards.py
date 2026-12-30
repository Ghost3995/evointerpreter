"""v3.25 影片名牌 → 講者名字（畫面上有「國民黨主席 鄭麗文」這種名牌時自動填講者）。

三件事：
1. find_name_cards()：從一張畫面的 OCR 結果找出名牌（職稱＋姓名）。只認得出格式的才算；
   字要夠大（網頁留言、影片標題、跑馬燈小字不算），視窗最上緣（分頁、標題列）不算。
2. NameCardWatcher：有新的辨識結果時（事件驅動，不是定時輪詢）最多每 MIN_GAP_S 秒看一次目標視窗；
   連續很多張都沒有名牌（電影、音樂）就自動拉長間隔。畫面只在記憶體，不存檔；記錄檔不寫名字。
3. 名字歸給誰由 SpeakerRegistry.vote_name_card() 決定（同一位講者兩句以上、而且他說話時只出現過這個名牌才填；
   使用者自己取的名字永遠優先）。

本機完成，不連網。會議視窗（Teams／Zoom…）不辨識（那裡有真正的與會者名單）。
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, List, Optional, Sequence, Tuple

from .screen_ocr import OcrLine, OcrWorker, capture_window_gray, stretch_contrast

_log = logging.getLogger(__name__)

MIN_NAME_H_FRAC = 0.022  # 名字那一行的字高至少是畫面高的 2.2%（1080p 約 24 px）；網頁內文、留言、影片標題都比這小
TOP_SKIP_FRAC = 0.12     # 視窗最上面這一段（瀏覽器分頁、標題列）不看
GAP_BREAK_H = 0.30       # 字距超過字高的 30%（而且是一般字距的兩倍以上）= 職稱與姓名中間的空格
MAX_TITLE_CHARS = 14

_HAN = r"㐀-鿿"
_HAN_ONLY = re.compile(rf"^[{_HAN}]+$")

# 職稱結尾（長的先比）。「記者」不列：報導署名常跟攝影、剪輯一起出現，而且多半不是正在講話的人
_ZH_TITLES = sorted("""
總統 副總統 院長 副院長 部長 次長 署長 局長 處長 司長 主委 副主委 委員 立委 議員 議長 副議長 市長 副市長 縣長 副縣長
鄉長 鎮長 區長 里長 村長 主席 副主席 黨主席 秘書長 祕書長 副秘書長 發言人 召集人 總召 大使 代表 總理 首相 總裁 副總裁
董事長 副董事長 董事 執行長 營運長 財務長 技術長 總經理 副總經理 副總 經理 協理 總監 創辦人 創始人 負責人 理事長
理事 會長 副會長 社長 校長 副校長 院士 教授 副教授 助理教授 老師 博士 醫師 醫生 主任 副主任 律師 法官 檢察官 檢察長
分析師 研究員 學者 專家 顧問 評論員 主播 主持人 特派員 教練 總教練 選手 隊長 導演 演員 歌手 作家 作者 工程師
設計師 指揮官 司令 將軍 候選人 參選人 國務卿 州長 參議員 眾議員 議員候選人 總編輯 主筆 主廚 所長 館長 站長 組長 科長 課長
""".split(), key=len, reverse=True)
_ZH_TITLE_END = re.compile("(?:" + "|".join(_ZH_TITLES) + ")$")
_ZH_TITLE_ANY = re.compile("|".join(_ZH_TITLES))
# 報導署名、製作名單：不是名牌
_ZH_CREDIT = re.compile(r"記者|攝影|剪輯|編輯|製作|報導|撰稿|編譯|翻譯|圖片|資料|來源|提供|字幕")
# 常見姓氏（含常見外國人名譯名的第一個字）；名字第一個字在這裡面才算（「行政院長 表示」的「表示」不是人名）
_ZH_SURNAMES = frozenset(
    "陳林黃張李王吳劉蔡楊許鄭謝洪郭邱曾廖賴徐周葉蘇莊呂江何蕭羅高潘簡朱鍾彭游詹胡施沈余盧梁趙顏柯翁魏孫戴范方宋鄧杜傅侯曹薛丁卓"
    "阮馬董溫唐藍石蔣古紀姚連馮歐程湯田康姜白汪鄒尤巫鐘黎涂龔嚴韓袁金童陸夏柳凃邵錢伍倪溫于譚駱熊任甘秦顧毛章史官萬俞雷粘"
    "饒張闕凌崔尹孔辛武辜陶易段龍韋葛池孟殷麥賀祝倪喬齊房邢向管包谷習普川拜賓澤岸艾安貝布梅奧歐裴樊穆苗關單車成文花莫祁"
)
_ZH_COMPOUND = ("歐陽", "司馬", "諸葛", "上官", "司徒", "張簡", "范姜", "東方", "皇甫", "尉遲", "公孫", "慕容", "令狐")
_ZH_NOT_NAME = frozenset("表示 指出 強調 回應 今天 昨天 明天 快訊 最新 獨家 直播 現場 畫面 民眾 記者 新聞 報導 受訪 質詢 致詞".split())

_EN_TITLE = re.compile(
    r"president|minister|chancellor|secretary|senator|governor|mayor|\bceo\b|\bcfo\b|\bcto\b|\bcoo\b|founder|chairman|chairwoman|"
    r"chair\b|director|professor|analyst|correspondent|editor|spokes|ambassador|economist|author|researcher|manager|officer|"
    r"head of|representative|congress|leader|commissioner|general|admiral|judge|attorney|lawyer|expert|fellow|strategist|"
    r"anchor|host|engineer|scientist|coach|captain|\bmp\b|\bdr\b|doctor|physician|surgeon|historian|journalist|columnist|"
    r"investor|partner|adviser|advisor|consultant|principal|dean|lecturer|candidate|speaker|premier|whip|envoy|chief",
    re.IGNORECASE,
)
_EN_NAME = re.compile(r"^[A-Z][a-z]+(?:[-'’][A-Z]?[a-z]+)?(?: [A-Z]\.)?(?: (?:de |van |von |bin |al-|Mc|Mac|O')?[A-Z][a-z]+(?:[-'’][A-Z]?[a-z]+)?){1,2}$")
_EN_NOT_NAME = frozenset(
    "breaking news live update updates watch report exclusive developing story world today tonight business markets weather sports "
    "channel network subscribe share like more next up coming the this that with from new now video videos home about".split()
)


@dataclass(frozen=True)
class NameCard:
    name: str
    title: str = ""


def fix_latin_ocr(text: str) -> str:
    """OCR 常把小寫 l 讀成大寫 I（RacheI、ChanceIIor）：前面是小寫字母的 I 改回 l。"""
    return re.sub(r"(?<=[a-z])I+(?=[a-z]|\b)", lambda m: "l" * len(m.group(0)), text or "")


def _segments(line: OcrLine) -> List[str]:
    """照字距把一行切成幾段（中文 OCR 一個字一個「詞」，空格只能從字距看出來）。"""
    words = line.words
    if len(words) < 2:
        return [words[0].text] if words else []
    gaps = [max(0, b.x - (a.x + a.w)) for a, b in zip(words, words[1:])]
    base = sorted(gaps)[len(gaps) // 2]  # 中位數（不多用一個標準模組：QuickUpdate 要能裝在舊的完整版上）
    limit = max(GAP_BREAK_H * line.h, 2.0 * base, 3.0)
    segs, cur = [], words[0].text
    for w, g in zip(words[1:], gaps):
        if g > limit:
            segs.append(cur)
            cur = w.text
        else:
            cur += w.text if _is_han(cur[-1:]) and _is_han(w.text[:1]) else " " + w.text
    segs.append(cur)
    return [s.strip() for s in segs if s.strip()]


def _is_han(ch: str) -> bool:
    return bool(ch) and "㐀" <= ch <= "鿿"


def common_han(ch: str) -> bool:
    """是不是常用字（Big5 常用字區 A440–C67E，5401 字）。OCR 讀壞的字多半是罕用字（「蔣萬安」讀成「爿禺女」）。"""
    try:
        b = ch.encode("big5")
    except UnicodeEncodeError:
        return False
    return len(b) == 2 and 0xA4 <= b[0] <= 0xC6


def zh_name_ok(name: str, need_surname: bool = True) -> bool:
    """像不像中文人名：2–4 個漢字、不含職稱、不是常見的非人名詞；need_surname 時第一個字要是常見姓氏。
    罕用字：常見姓氏開頭的名字最多一個（蘇姿丰），其他（外國人譯名）一個都不行——寧可沒讀到，不能讀成別的字。"""
    if not (2 <= len(name) <= 4) or not _HAN_ONLY.match(name):
        return False
    if name in _ZH_NOT_NAME or _ZH_TITLE_ANY.search(name) or _ZH_CREDIT.search(name) or len(set(name)) == 1:
        return False
    surname = name[0] in _ZH_SURNAMES or name[:2] in _ZH_COMPOUND
    if need_surname and not surname:
        return False
    rare = sum(1 for ch in name if not common_han(ch))
    return rare <= (1 if surname else 0)


def zh_title_ok(title: str) -> bool:
    return (2 <= len(title) <= MAX_TITLE_CHARS and bool(_ZH_TITLE_END.search(title)) and not _ZH_CREDIT.search(title)
            and not re.search(r"[A-Za-z0-9:：,，。！？!?]", title))


def en_name_ok(name: str) -> bool:
    if not _EN_NAME.match(name) or _EN_TITLE.search(name):
        return False
    return not any(w.lower().strip(".") in _EN_NOT_NAME for w in name.split())


def en_title_ok(title: str) -> bool:
    # OCR 常把空格放錯（Chancel lor、Chancellorofthe）：去掉空格再找一次職稱
    hit = _EN_TITLE.search(title) or _EN_TITLE.search(title.replace(" ", ""))
    return 3 <= len(title) <= 70 and bool(hit) and not re.search(r"[!?]|https?:|www\.", title)


def _one_line(line: OcrLine) -> Optional[NameCard]:
    segs = _segments(line)
    if len(segs) == 2:
        for title, name in ((segs[0], segs[1]), (segs[1], segs[0])):
            if zh_title_ok(title) and zh_name_ok(name):
                return NameCard(name, title)
    if len(segs) == 1 and _HAN_ONLY.match(segs[0]):
        # 職稱與姓名連在一起（立法委員王世堅）：整行剛好是「職稱＋常見姓氏開頭的 2–4 字」才算
        s = segs[0]
        for n in (3, 2, 4):
            title, name = s[:-n], s[-n:]
            if zh_title_ok(title) and zh_name_ok(name):
                return NameCard(name, title)
    if len(segs) <= 2:
        # 英文：「Rachel Reeves, Chancellor」「Rachel Reeves | UK Chancellor」
        text = fix_latin_ocr(" ".join(segs))
        m = re.match(r"^(.{3,40}?)\s*(?:[,|–—]| - )\s*(.{3,70})$", text)
        if m and en_name_ok(m.group(1).strip()) and en_title_ok(m.group(2).strip()):
            return NameCard(m.group(1).strip(), m.group(2).strip())
    return None


def _stacked(a: OcrLine, b: OcrLine) -> bool:
    """兩行是不是上下疊在一起的同一張名牌：垂直緊鄰、靠左對齊或置中對齊。"""
    upper, lower = (a, b) if a.y <= b.y else (b, a)
    big = max(a.h, b.h)
    v_gap = lower.y - (upper.y + upper.h)
    if v_gap < -0.3 * big or v_gap > 1.0 * big:
        return False
    left = abs(a.x - b.x) <= 1.5 * big
    centre = abs((a.x + a.right) / 2 - (b.x + b.right) / 2) <= 1.5 * big
    return left or centre


def _two_lines(name_ln: OcrLine, title_ln: OcrLine) -> Optional[NameCard]:
    n_segs, t_segs = _segments(name_ln), _segments(title_ln)
    if len(n_segs) != 1 or not t_segs or name_ln.h < 0.9 * title_ln.h:
        return None
    name, title = n_segs[0], "".join(t_segs) if _is_han(t_segs[0][:1]) else " ".join(t_segs)
    if _HAN_ONLY.match(name):
        # 名字那一行明顯比較大（名牌的排版）時，不常見的姓、外國人譯名也算
        if zh_title_ok(title) and zh_name_ok(name, need_surname=name_ln.h < 1.25 * title_ln.h):
            return NameCard(name, title)
        return None
    name, title = fix_latin_ocr(name), fix_latin_ocr(title)
    if en_name_ok(name) and en_title_ok(title):
        return NameCard(name, title)
    return None


def join_rows(lines: Sequence[OcrLine]) -> List[OcrLine]:
    """同一列上、左右緊鄰的幾段接成一行（職稱與姓名中間是全形空格時，OCR 會當成兩行）。"""
    rows: List[OcrLine] = []
    for ln in sorted((x for x in lines if x.words), key=lambda x: (x.x, x.y)):
        for i, row in enumerate(rows):
            big = max(row.h, ln.h)
            if (abs(row.y - ln.y) <= 0.35 * big and min(row.h, ln.h) >= 0.7 * big and 0 <= ln.x - row.right <= 2.5 * big):
                rows[i] = OcrLine(row.words + ln.words)
                break
        else:
            rows.append(ln)
    return rows


def find_name_cards(lines: Sequence[OcrLine], frame_w: int, frame_h: int) -> List[NameCard]:
    """一張畫面裡的名牌（可能不只一張：兩人同框）。同一個名字只回一次。"""
    if frame_h <= 0:
        return []
    min_h, top = MIN_NAME_H_FRAC * frame_h, TOP_SKIP_FRAC * frame_h
    usable = [ln for ln in join_rows(lines) if ln.y + ln.h / 2 >= top]
    out: List[NameCard] = []
    seen = set()

    def add(card: Optional[NameCard]) -> None:
        if card and card.name.lower() not in seen:
            seen.add(card.name.lower())
            out.append(card)

    for ln in usable:
        if ln.h >= min_h:
            add(_one_line(ln))
    for a in usable:
        if a.h < min_h:
            continue
        for b in usable:
            if b is not a and _stacked(a, b):
                add(_two_lines(a, b))
    return out


def drop_fragments(cards: Sequence[NameCard]) -> List[NameCard]:
    """同一張名牌被讀成長短兩種（黃國昌／黃國）時只留長的。"""
    out: List[NameCard] = []
    for c in sorted(cards, key=lambda c: -len(c.name)):
        if not any(c.name.lower() in o.name.lower() for o in out):
            out.append(c)
    return out


def read_cards(worker: OcrWorker, w: int, h: int, gray: bytes) -> List[NameCard]:
    """辨識一張畫面並找名牌：先原圖，沒找到再試拉開對比的版本（Windows OCR 對對比很敏感，兩種各有讀不到的）。"""
    lines = worker.recognize(w, h, gray)
    if lines is None:
        return []
    cards = find_name_cards(lines, w, h)
    if not cards:
        alt = stretch_contrast(w, h, gray)
        if alt is not gray:
            cards = find_name_cards(worker.recognize(w, h, alt) or [], w, h)
    return drop_fragments(cards)


# ---------------------------------------------------------------------------
# 看畫面
# ---------------------------------------------------------------------------


class NameCardWatcher:
    """有人要求時看一次目標視窗（背景執行緒等事件，不輪詢），記住最近看到的名牌與時間。"""

    MIN_GAP_S = 2.0      # 兩次擷取最少間隔
    MAX_GAP_S = 8.0      # 一直沒有名牌時拉長到這麼久
    BACKOFF_AFTER = 5    # 連續幾張沒有名牌就把間隔加倍
    KEEP_S = 120.0

    def __init__(self, capture: Callable[[int], Optional[Tuple[int, int, bytes]]] = capture_window_gray,
                 worker: Optional[OcrWorker] = None, clock: Callable[[], float] = time.time) -> None:
        self._capture = capture
        self._worker = worker or OcrWorker()
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: Deque[Tuple[float, str, str]] = deque()  # (看到的時間, 名字, 職稱)
        self._wake = threading.Event()
        self._stop = False
        self._thread: Optional[threading.Thread] = None
        self._pending: Optional[int] = None
        self._busy = False
        self._last_scan = 0.0
        self._empty_run = 0
        self.scans = 0
        self.cards_found = 0

    # -- 觸發 --
    def gap_s(self) -> float:
        with self._lock:
            return self._gap_locked()

    def _gap_locked(self) -> float:
        return min(self.MAX_GAP_S, self.MIN_GAP_S * (2 ** (self._empty_run // self.BACKOFF_AFTER)))

    def request_scan(self, hwnd: int) -> bool:
        """辨識執行緒每次有結果時呼叫：距離上次夠久、而且沒有正在看，才排一次。回傳有沒有排進去。"""
        if not hwnd:
            return False
        with self._lock:
            if self._stop or self._busy or self._pending is not None:
                return False
            now = self._clock()
            if now - self._last_scan < self._gap_locked():
                return False
            self._last_scan = now
            self._pending = int(hwnd)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="NameCardWatcher", daemon=True)
                self._thread.start()
        self._wake.set()
        return True

    def _run(self) -> None:
        while True:
            self._wake.wait()  # 沒有工作就一直睡，不定時醒來
            self._wake.clear()
            with self._lock:
                if self._stop:
                    return
                hwnd, self._pending = self._pending, None
                self._busy = hwnd is not None
            if hwnd is None:
                continue
            try:
                self.scan_now(hwnd)
            except Exception as exc:
                _log.debug("Name card scan failed: %s", type(exc).__name__)
            finally:
                with self._lock:
                    self._busy = False

    def scan_now(self, hwnd: int) -> List[NameCard]:
        """擷取＋辨識＋找名牌（同步；背景執行緒與測試用）。"""
        t_seen = self._clock()
        frame = self._capture(hwnd)
        cards: List[NameCard] = []
        if frame is not None:
            w, h, gray = frame
            cards = read_cards(self._worker, w, h, gray)
        with self._lock:
            self.scans += 1
            if cards:
                self._empty_run = 0
                self.cards_found += len(cards)
                for c in cards:
                    self._seen.append((t_seen, c.name, c.title))
            else:
                self._empty_run += 1
            while self._seen and t_seen - self._seen[0][0] > self.KEEP_S:
                self._seen.popleft()
            n = self.scans
        if n == 1 or n % 200 == 0:
            _log.info("Name card watcher: %d scans, %d cards so far (last %.0f ms)", n, self.cards_found, self._worker.last_ms)
        return cards

    # -- 查詢 --
    def names_between(self, t_start: float, t_end: float) -> List[str]:
        """這段時間內（講這句話的時候）畫面上出現過的名牌名字，不重複。
        最近看過比較完整的寫法時用完整的（這次只讀到「黃國」、之前讀到過「黃國昌」→ 算「黃國昌」）。"""
        with self._lock:
            out: List[str] = []
            for t, name, _title in self._seen:
                if t_start <= t <= t_end:
                    full = self._full_name_locked(name)
                    if full.lower() not in {o.lower() for o in out}:
                        out.append(full)
            return out

    def _full_name_locked(self, name: str) -> str:
        best = name
        for _t, other, _title in self._seen:
            if len(other) > len(best) and name.lower() in other.lower():
                best = other
        return best

    def recent_names(self, min_times: int = 2) -> List[str]:
        """最近看到至少 min_times 次的名字（給講者名單的下拉選項；只看到一次的可能是辨識錯字）。"""
        with self._lock:
            counts: dict = {}
            for _t, name, _title in self._seen:
                name = self._full_name_locked(name)
                counts[name] = counts.get(name, 0) + 1
            return [n for n, c in counts.items() if c >= min_times]

    def reset(self) -> None:
        """換了影片：之前看到的名牌不再算數，擷取間隔回到最短。"""
        with self._lock:
            self._seen.clear()
            self._empty_run = 0

    def stop(self) -> None:
        with self._lock:
            self._stop = True
            self._pending = None
        self._wake.set()
        self._worker.close()

    def resume(self) -> None:
        with self._lock:
            self._stop = False
