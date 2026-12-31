"""v3.34 給對方看（雙向升級 ②③）：我說的話的譯文 → 一鍵複製（貼到 Teams 聊天）、乾淨的字幕分享視窗。

- `text_for_peer` / `PeerFeed`：哪些句子算「給對方看」（只收定稿；雙向對話只收「我」說的），留最近幾句。
- `fit_lines`：字幕分享視窗的排版（字級跟著視窗大小，放不下先縮字、再放不下才少顯示一句舊的）。
- `PeerWindow`：一般的最上層視窗（Teams「分享 → 視窗」選得到），深色底只有譯文：沒有原文、講者、時間、還沒定稿的字。

這裡不碰剪貼簿、不送任何按鍵、不連網路；複製由 OverlayBridge 做，貼上與送出永遠是使用者自己按。
"""

from __future__ import annotations

import ctypes
from typing import List, Optional, Sequence, Tuple

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter
from PySide6.QtWidgets import QWidget

from . import bidi, two_way

FAIL_PREFIX = "（翻譯失敗"  # pipeline 在翻譯出錯時放進譯文欄的說明，不是譯文
KEEP_LINES = 40
LINES_MIN, LINES_MAX, LINES_DEFAULT = 1, 4, 2

WINDOW_TITLE = "Live Subtitles"  # 對方在分享畫面上看得到標題列，用英文；不經過介面翻譯
EMPTY_HINT = "Live subtitles will appear here."
# 拉丁字用 Segoe UI；中日韓的字照這句話的文字挑字型（不挑的話日文會落到細明體、句號跑到正中間）
FONT_LATIN = "Segoe UI"
FONTS_ZH = ("Microsoft JhengHei UI", "Microsoft YaHei UI", "Yu Gothic UI", "Malgun Gothic")
FONTS_JA = ("Yu Gothic UI", "Meiryo", "Microsoft JhengHei UI")
FONTS_KO = ("Malgun Gothic", "Microsoft JhengHei UI")
FONTS_AR = ("Segoe UI", "Tahoma", "Arial")
MIN_PX, MAX_PX = 16, 96
ROWS_PER_SENTENCE = 2  # 估字級時一句預留幾行
MARGIN = 18
GAP_FACTOR = 0.35  # 句與句之間的距離＝字級的幾倍
DEFAULT_SIZE = (900, 240)
MIN_SIZE = (360, 110)

BG = QColor("#0E1216")
FG_NEW = QColor("#FFFFFF")
FG_OLD = QColor("#9FB0BF")
FG_HINT = QColor("#5C6B78")


def clamp_lines(n) -> int:
    try:
        return max(LINES_MIN, min(LINES_MAX, int(n)))
    except (TypeError, ValueError):
        return LINES_DEFAULT


def text_for_peer(audio_mode: str, item, live: bool = False) -> str:
    """這一句要不要給對方看；要的話回傳給對方看的那段字（譯文，整理成一行），不要回傳空字串。
    live=True（v3.36）：句子還在講，回傳「已經定稿的段落」的譯文（`translation`，字幕上的白字）；
    還沒定稿的預翻譯（`pending`，橘字）永遠不給對方看。"""
    if not getattr(item, "is_final", False) and not live:
        return ""
    if audio_mode == "two_way" and not two_way.is_me_utt(int(item.utterance_id)):
        return ""  # 雙向對話：對方說的話的譯文是給我看的，不是給對方看的
    text = " ".join((getattr(item, "translation", "") or "").split())
    if not text or text.startswith(FAIL_PREFIX):
        return ""
    return text


class PeerFeed:
    """最近幾句「給對方看」的譯文。同一句再送來（修正、合併後重送）就地更新，不會變成兩句。
    v3.36：每一筆多記「定稿了沒」。還在講的句子（已定稿的段落）排在最後面；
    複製用的「最新一句」只看定稿的句子。"""

    def __init__(self, keep: int = KEEP_LINES) -> None:
        self._keep = max(1, int(keep))
        self._lines: List[Tuple[int, str, bool]] = []  # (句子編號, 譯文, 整句定稿了沒)

    def _index(self, uid: int) -> int:
        for i, row in enumerate(self._lines):
            if row[0] == uid:
                return i
        return -1

    def on_final(self, audio_mode: str, item) -> bool:
        """回傳內容有沒有變。"""
        text = text_for_peer(audio_mode, item)
        if not text:
            return False
        uid = int(item.utterance_id)
        i = self._index(uid)
        if i >= 0:
            if self._lines[i][1:] == (text, True):
                return False
            self._lines[i] = (uid, text, True)
            return True
        # 新的定稿句排在「還在講的句子」前面：還在講的一定比剛講完的晚
        pos = len(self._lines)
        while pos > 0 and not self._lines[pos - 1][2]:
            pos -= 1
        self._lines.insert(pos, (uid, text, True))
        del self._lines[: max(0, len(self._lines) - self._keep)]
        return True

    def on_live(self, audio_mode: str, item) -> bool:
        """v3.36 句子還在講：已經定稿的段落先記下來。回傳內容有沒有變。
        整句已經定稿之後才到的暫時結果不理它（不能把完整的句子蓋回半句）。"""
        if getattr(item, "is_final", False):
            return False
        text = text_for_peer(audio_mode, item, live=True)
        if not text:
            return False
        uid = int(item.utterance_id)
        i = self._index(uid)
        if i >= 0:
            if self._lines[i][2] or self._lines[i][1] == text:
                return False
            self._lines[i] = (uid, text, False)
            return True
        self._lines.append((uid, text, False))
        del self._lines[: max(0, len(self._lines) - self._keep)]
        return True

    def remove(self, utt_id: int) -> bool:
        n = len(self._lines)
        self._lines = [row for row in self._lines if row[0] != int(utt_id)]
        return len(self._lines) != n

    def clear(self) -> bool:
        had = bool(self._lines)
        self._lines = []
        return had

    @property
    def latest(self) -> Tuple[int, str]:
        """最新一句「整句定稿」的譯文（複製用）：還在講的句子不算。"""
        for uid, text, final in reversed(self._lines):
            if final:
                return uid, text
        return -1, ""

    def tail(self, n: int, live: bool = True) -> List[str]:
        """最後 n 句（視窗用）。live=False：只算整句定稿的（3.34 的樣子）。"""
        rows = [t for _u, t, final in self._lines if live or final]
        return rows[-max(1, int(n)):]

    def __len__(self) -> int:
        return len(self._lines)


def families_for(text: str) -> List[str]:
    """這句話用哪幾個字型（依序找字）：有假名＝日文、有諺文＝韓文、以阿拉伯文為主＝阿拉伯文，其餘照中文。"""
    if bidi.is_rtl(text):
        return [*FONTS_AR, *FONTS_ZH]
    if any("぀" <= c <= "ヿ" for c in text):
        return [FONT_LATIN, *FONTS_JA]
    if any("가" <= c <= "힣" for c in text):
        return [FONT_LATIN, *FONTS_KO]
    return [FONT_LATIN, *FONTS_ZH]


def _font(px: int, text: str = "") -> QFont:
    f = QFont()
    f.setFamilies(families_for(text))
    f.setPixelSize(int(px))
    f.setWeight(QFont.Weight.DemiBold)
    return f


WRAP_FLAGS = int(Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap)


def _heights(texts: Sequence[str], width: int, px: int) -> List[int]:
    box = QRect(0, 0, max(1, width), 100000)
    return [QFontMetrics(_font(px, t)).boundingRect(box, WRAP_FLAGS, t).height() for t in texts]


def _total(heights: Sequence[int], px: int) -> int:
    return sum(heights) + int(px * GAP_FACTOR) * max(0, len(heights) - 1)


def fit_lines(texts: Sequence[str], width: int, height: int, lines: int = LINES_DEFAULT) -> Tuple[int, List[Tuple[str, int]]]:
    """排版：回傳 (字級 px, [(文字, 這句的高度 px), ...])，最新一句在最後。

    只看最後 `lines` 句。字級先照視窗高度估（每句預留 ROWS_PER_SENTENCE 行），放不下就縮到放得下，
    縮到 MIN_PX 還放不下才從最舊的開始少顯示；最新一句永遠在（真的太長就讓它超出上緣）。"""
    lines = clamp_lines(lines)
    shown = [t for t in list(texts)[-lines:] if t]
    w, h = max(1, int(width) - 2 * MARGIN), max(1, int(height) - 2 * MARGIN)
    start = max(MIN_PX, min(MAX_PX, int(h / (lines * ROWS_PER_SENTENCE * 1.35))))
    if not shown:
        return start, []
    while True:
        lo, hi, best = MIN_PX, start, 0
        while lo <= hi:  # 放得下的最大字級
            mid = (lo + hi) // 2
            if _total(_heights(shown, w, mid), mid) <= h:
                best, lo = mid, mid + 1
            else:
                hi = mid - 1
        if best or len(shown) == 1:
            px = best or MIN_PX
            return px, list(zip(shown, _heights(shown, w, px)))
        shown = shown[1:]


def _dark_title_bar(hwnd: int) -> None:
    """Windows 10 20H1 以後：標題列跟著用深色（分享出去的畫面比較乾淨）。失敗就算了。"""
    try:
        val = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 20, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


def on_any_screen(x: int, y: int, w: int, h: int) -> bool:
    """記住的位置還在不在某個螢幕上（拔掉外接螢幕後不要開在看不到的地方）。"""
    rect = QRect(int(x), int(y), int(w), int(h))
    for scr in QGuiApplication.screens():
        inter = scr.availableGeometry().intersected(rect)
        if inter.width() >= 80 and inter.height() >= 40:
            return True
    return False


class PeerWindow(QWidget):
    """字幕分享視窗：一般視窗（不置頂、不是工具視窗），Teams「分享 → 視窗」可以選它。"""

    closed = Signal()

    def __init__(self, lines: int = LINES_DEFAULT, geometry: Optional[Tuple[int, int, int, int]] = None) -> None:
        super().__init__(None, Qt.WindowType.Window)
        self.setObjectName("peerWindow")
        self.setProperty("i18n_skip", True)  # 標題是給對方看的固定英文
        self.setWindowTitle(WINDOW_TITLE)
        self.setMinimumSize(*MIN_SIZE)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._lines = clamp_lines(lines)
        self._texts: List[str] = []
        self._layout: Tuple[int, List[Tuple[str, int]]] = (MIN_PX, [])
        self.resize(*DEFAULT_SIZE)
        if geometry and geometry[2] >= MIN_SIZE[0] and geometry[3] >= MIN_SIZE[1] and on_any_screen(*geometry):
            self.setGeometry(*[int(v) for v in geometry])
        self._relayout()

    # --- 內容 ---
    def set_texts(self, texts: Sequence[str]) -> None:
        texts = [t for t in texts if t]
        if texts != self._texts:
            self._texts = texts
            self._relayout()
            self.update()

    def set_lines(self, n: int) -> None:
        n = clamp_lines(n)
        if n != self._lines:
            self._lines = n
            self._relayout()
            self.update()

    def lines(self) -> int:
        return self._lines

    def shown_texts(self) -> List[str]:
        """現在畫在視窗上的句子（排版後；最新在最後）。"""
        return [t for t, _h in self._layout[1]]

    def font_px(self) -> int:
        return self._layout[0]

    def geometry_tuple(self) -> Tuple[int, int, int, int]:
        # 縮小／最大化時記的是還原後的大小（不要把「縮到工作列」的座標存起來）
        g = self.normalGeometry() if (self.isMinimized() or self.isMaximized()) else self.geometry()
        return g.x(), g.y(), g.width(), g.height()

    def _relayout(self) -> None:
        self._layout = fit_lines(self._texts, self.width(), self.height(), self._lines)

    # --- Qt 事件 ---
    def resizeEvent(self, event) -> None:  # noqa: N802
        self._relayout()
        super().resizeEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        _dark_title_bar(int(self.winId()))
        super().showEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        event.accept()
        self.closed.emit()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), BG)
        px, rows = self._layout
        w = max(1, self.width() - 2 * MARGIN)
        if not rows:
            p.setFont(_font(max(MIN_PX, min(28, px // 2))))
            p.setPen(FG_HINT)
            p.drawText(QRect(MARGIN, MARGIN, w, max(1, self.height() - 2 * MARGIN)),
                       int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), EMPTY_HINT)
            p.end()
            return
        gap = int(px * GAP_FACTOR)
        y = self.height() - MARGIN - _total([h for _t, h in rows], px)  # 靠下排：最新一句貼著下緣
        for i, (text, h) in enumerate(rows):
            p.setFont(_font(px, text))
            # QPainter 不看文字自己的方向，只看這個設定（預設由左到右：阿拉伯文的句點會跑到右邊、詞的順序會反）
            p.setLayoutDirection(Qt.LayoutDirection.RightToLeft if bidi.is_rtl(text) else Qt.LayoutDirection.LeftToRight)
            p.setPen(FG_NEW if i == len(rows) - 1 else FG_OLD)
            p.drawText(QRect(MARGIN, y, w, h), WRAP_FLAGS, text)
            y += h + gap
        p.end()
