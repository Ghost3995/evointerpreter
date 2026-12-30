"""v3.50 框選翻譯的畫面：凍結螢幕框選（RegionCapture）與結果視窗（RegionResultDialog）。

- 框選：按下的那一刻把每個螢幕抓一張（只在記憶體），每個螢幕蓋一個全螢幕的無框視窗顯示那張凍結的畫面，
  使用者拖一個框（任何方向），放開就把那一塊裁下來；Esc 或右鍵取消。框太小（手滑點一下）不算，繼續框。
  每個螢幕用自己的縮放比例（devicePixelRatio）換算，裁到的是實際像素。凍結畫面在框選結束後就丟掉，不寫檔（U15）。
- 結果視窗：一般視窗（show，不是 exec，#70），慢的事（OCR、翻譯）在背景執行緒做，結果用 Qt 訊號送回。
  每段原文（小字、灰）＋譯文；複製譯文／原文／雙語；「再框一次」；框到的人名、術語勾選後加入專有名詞（排最前面）。
  記住大小（U35）；位置放在框的旁邊（`region_translate.result_position`）。
"""
from __future__ import annotations

import html
import threading
from typing import Callable, List, Optional, Sequence, Tuple

from PySide6.QtCore import QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeyEvent, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import i18n, region_translate as rt, window_memory
from .diagnostics import get_logger

_log = get_logger("tlt.region")

DIM_ALPHA = 110
MAX_TERMS = 12


def qimage_gray(img: QImage) -> Tuple[int, int, bytes]:
    """QImage → (寬, 高, 灰階位元組)，給 OCR。"""
    import numpy as np

    g = img.convertToFormat(QImage.Format.Format_Grayscale8)
    w, h, bpl = g.width(), g.height(), g.bytesPerLine()
    if w <= 0 or h <= 0:
        return 0, 0, b""
    arr = np.frombuffer(g.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)[:, :w]
    return w, h, np.ascontiguousarray(arr).tobytes()


def grab_screen(screen) -> QPixmap:
    """抓一個螢幕目前的畫面（實際像素；devicePixelRatio 跟螢幕一樣）。"""
    return screen.grabWindow(0)


class RegionSelector(QWidget):
    """一個螢幕上的凍結畫面＋拖曳框。座標都是這個視窗的邏輯座標。"""

    selected = Signal(object, object)  # (QRect 邏輯座標、相對這個螢幕, QImage 裁下來的實際像素)
    cancelled = Signal()

    def __init__(self, pixmap: QPixmap, geometry: QRect, hint: str = "") -> None:
        super().__init__(None)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setObjectName("regionSelector")
        self._pix = pixmap
        self._hint = hint
        self._start: Optional[QPoint] = None
        self._end: Optional[QPoint] = None
        self.setGeometry(geometry)

    def dpr(self) -> float:
        d = float(self._pix.devicePixelRatio() or 1.0)
        if d == 1.0 and self.width() > 0 and self._pix.width() > self.width():
            d = self._pix.width() / float(self.width())  # 抓到的是實際像素但沒標比例
        return d

    def rect_now(self) -> QRect:
        if self._start is None or self._end is None:
            return QRect()
        x, y, w, h = rt.normalize_rect(self._start.x(), self._start.y(), self._end.x(), self._end.y())
        return QRect(x, y, w, h)

    def crop(self, r: QRect) -> QImage:
        d = self.dpr()
        src = QRect(int(r.x() * d), int(r.y() * d), max(1, int(r.width() * d)), max(1, int(r.height() * d)))
        return self._pix.copy(src).toImage()

    # -- 事件 --
    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.drawPixmap(self.rect(), self._pix)
        p.fillRect(self.rect(), QColor(0, 0, 0, DIM_ALPHA))
        r = self.rect_now()
        if r.width() > 0 and r.height() > 0:
            d = self.dpr()
            p.drawPixmap(r, self._pix, QRect(int(r.x() * d), int(r.y() * d), int(r.width() * d), int(r.height() * d)))
            p.setPen(QPen(QColor("#4FC3F7"), 2))
            p.drawRect(r.adjusted(0, 0, -1, -1))
        if self._hint and self._start is None:
            p.setPen(QColor("#FFFFFF"))
            f = p.font()
            f.setPixelSize(18)
            p.setFont(f)
            p.drawText(self.rect().adjusted(0, 40, 0, 0), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, self._hint)
        p.end()

    def mousePressEvent(self, ev: QMouseEvent) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.RightButton:
            self.cancelled.emit()
            return
        if ev.button() == Qt.MouseButton.LeftButton:
            self._start = self._end = ev.position().toPoint()
            self.update()

    def mouseMoveEvent(self, ev: QMouseEvent) -> None:  # noqa: N802
        if self._start is not None:
            self._end = ev.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, ev: QMouseEvent) -> None:  # noqa: N802
        if ev.button() != Qt.MouseButton.LeftButton or self._start is None:
            return
        self._end = ev.position().toPoint()
        r = self.rect_now()
        if not rt.region_ok(r.width(), r.height()):
            self._start = self._end = None  # 手滑點一下：不算，繼續框
            self.update()
            return
        self.selected.emit(r, self.crop(r))

    def keyPressEvent(self, ev: QKeyEvent) -> None:  # noqa: N802
        if ev.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            return
        super().keyPressEvent(ev)


class RegionCapture(QObject):
    """每個螢幕一個 RegionSelector；任何一個框好或取消，全部關掉。"""

    finished = Signal(object, object)  # (QImage 或 None, QRect 全域邏輯座標或 None)

    def __init__(self, screens: Optional[Sequence] = None, grab: Optional[Callable] = None, hint: str = "") -> None:
        super().__init__()
        self._screens = list(screens) if screens is not None else list(QGuiApplication.screens())
        self._grab = grab or grab_screen
        self._hint = hint
        self.selectors: List[RegionSelector] = []
        self.active = False

    def start(self) -> bool:
        if self.active:
            return False
        shots = []
        for sc in self._screens:  # 先全部抓完再蓋上去（不然後面的螢幕會抓到前面蓋上去的凍結畫面）
            try:
                pix = self._grab(sc)
            except Exception:  # noqa: BLE001
                pix = None
            if pix is not None and not pix.isNull():
                shots.append((sc, pix))
        if not shots:
            return False
        self.active = True
        for sc, pix in shots:
            sel = RegionSelector(pix, sc.geometry(), self._hint)
            sel.selected.connect(lambda r, img, s=sel: self._done(s, r, img))
            sel.cancelled.connect(lambda: self._done(None, None, None))
            self.selectors.append(sel)
            sel.show()
            sel.raise_()
            sel.activateWindow()
        return True

    def _done(self, sel, r, img) -> None:
        if not self.active:
            return
        self.active = False
        glob = None
        if sel is not None and r is not None:
            g = sel.geometry()
            glob = QRect(g.x() + r.x(), g.y() + r.y(), r.width(), r.height())
        for s in self.selectors:
            s._pix = QPixmap()  # 凍結畫面不留
            s.close()
        self.selectors = []
        self.finished.emit(img if glob is not None else None, glob)


class _Relay(QObject):
    done = Signal(int, object)


class RegionResultDialog(QDialog):
    """框選翻譯的結果。run(img, rect) 在背景做 OCR＋翻譯；同一時間只做一張，新的蓋掉舊的。"""

    def __init__(self, work: Callable[[int, int, bytes], "rt.RegionResult"], copy: Callable[[str], None],
                 add_terms: Callable[[list], int], glossary: Callable[[], dict], again: Callable[[], None],
                 stylesheet: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)
        self.setWindowTitle("🔍 框選翻譯")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self._work, self._copy, self._add_terms, self._glossary, self._again = work, copy, add_terms, glossary, again
        self._relay = _Relay(self)
        self._relay.done.connect(self._on_done)
        self._seq = 0
        self.busy = False
        self.result: Optional[rt.RegionResult] = None
        self.term_boxes: List[QCheckBox] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("regionStatus")
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)
        self.view = QTextBrowser()
        self.view.setObjectName("regionView")
        self.view.setProperty("i18n_skip", True)  # 框到的字是資料，不是介面文字
        self.view.setOpenLinks(False)
        self.view.setMinimumSize(380, 160)
        lay.addWidget(self.view, 1)

        self.terms_title = QLabel("📘 框到的人名、術語（勾選後加入專有名詞，排在最前面）：")
        self.terms_title.setObjectName("regionTermsTitle")
        lay.addWidget(self.terms_title)
        self.terms_area = QScrollArea()
        self.terms_area.setWidgetResizable(True)
        self.terms_area.setMaximumHeight(96)
        self.terms_host = QWidget()
        self.terms_host.setProperty("i18n_skip", True)
        self.terms_lay = QHBoxLayout(self.terms_host)
        self.terms_lay.setContentsMargins(0, 0, 0, 0)
        self.terms_area.setWidget(self.terms_host)
        lay.addWidget(self.terms_area)

        row = QHBoxLayout()
        self.btn_copy = QPushButton("📋 複製譯文")
        self.btn_copy.setObjectName("regionCopy")
        self.btn_copy_src = QPushButton("📋 複製原文")
        self.btn_copy_src.setObjectName("regionCopySrc")
        self.btn_terms = QPushButton("📘 加入勾選的詞")
        self.btn_terms.setObjectName("regionAddTerms")
        self.btn_again = QPushButton("🔍 再框一次")
        self.btn_again.setObjectName("regionAgain")
        btn_close = QPushButton("關閉")
        for b in (self.btn_copy, self.btn_copy_src, self.btn_terms, self.btn_again):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(btn_close)
        lay.addLayout(row)
        self.btn_copy.clicked.connect(lambda: self.copy("translation"))
        self.btn_copy_src.clicked.connect(lambda: self.copy("original"))
        self.btn_terms.clicked.connect(self.add_ticked)
        self.btn_again.clicked.connect(self._again)
        btn_close.clicked.connect(self.close)
        self._show_terms([])
        self._sync_buttons()
        self.resize(560, 420)

    # -- 工作 --
    def run(self, img: QImage) -> int:
        """開始辨識＋翻譯這張圖（背景執行緒）。回傳這次的序號。"""
        self._seq += 1
        seq = self._seq
        self.busy = True
        self.result = None
        self.view.setHtml("")
        self._show_terms([])
        self.lbl_status.setText(i18n.t("⏳ 辨識畫面文字並翻譯中…"))
        self._sync_buttons()
        w, h, gray = qimage_gray(img)

        def job() -> None:
            try:
                res = self._work(w, h, gray)
            except Exception as exc:  # noqa: BLE001
                _log.warning("Region translate failed: %s", type(exc).__name__)
                res = rt.RegionResult(error="translate")
            self._relay.done.emit(seq, res)

        threading.Thread(target=job, name="RegionTranslate", daemon=True).start()
        return seq

    def _on_done(self, seq: int, res) -> None:
        if seq != self._seq:
            return  # 已經框了新的一塊
        self.busy = False
        self.result = res
        if res.error == "ocr":
            self.lbl_status.setText(i18n.t("⚠️ 這台電腦不能辨識畫面文字（Windows 沒有可用的 OCR 語言）。"))
        elif res.error == "empty":
            self.lbl_status.setText(i18n.t("框裡沒有看到文字，再框一次試試（字太小時框大一點）。"))
        elif res.error == "translate":
            self.lbl_status.setText(i18n.t("⚠️ 看到文字了，但翻譯沒有成功；先顯示原文。"))
        else:
            n = len(res.items)
            msg = i18n.pick(f"✅ {n} 段", f"✅ {n} paragraph(s)")
            if res.truncated:
                msg += i18n.pick("（字太多，只翻前面一部分）", " (too much text: only the first part)")
            self.lbl_status.setText(msg)
        self.view.setHtml(self._html(res.items))
        self._show_terms(self._candidates(res.text) if res.text else [])
        self._sync_buttons()
        _log.info("Region translate: %d paragraph(s), %d chars, OCR %d ms (x%.1f), MT %d ms, error=%s",
                  len(res.items), len(res.text), res.ms_ocr, res.scale, res.ms_mt, res.error or "none")

    @staticmethod
    def _html(items) -> str:
        parts = []
        for src, tr in items:
            s = html.escape(src)
            t = html.escape(tr) if tr else ""
            if t and t != s:
                parts.append(f"<p style='margin:0 0 2px 0; color:#8a8f98; font-size:small'>{s}</p>"
                             f"<p style='margin:0 0 12px 0'>{t}</p>")
            else:
                parts.append(f"<p style='margin:0 0 12px 0'>{s}</p>")
        return "".join(parts)

    # -- 專有名詞 --
    def _candidates(self, text: str) -> list:
        try:
            from . import term_prep

            cands, _skipped = term_prep.extract(term_prep.from_text(text), glossary=list(self._glossary() or {}))
        except Exception:  # noqa: BLE001
            return []
        return cands[:MAX_TERMS]

    def _show_terms(self, cands: list) -> None:
        while self.terms_lay.count():
            it = self.terms_lay.takeAt(0)
            if it.widget() is not None:
                it.widget().deleteLater()
        self.term_boxes = []
        for c in cands:
            cb = QCheckBox(c.term)
            cb.setChecked(bool(c.checked))
            cb.setProperty("i18n_skip", True)
            self.terms_lay.addWidget(cb)
            self.term_boxes.append(cb)
        self.terms_lay.addStretch(1)
        on = bool(cands)
        self.terms_title.setVisible(on)
        self.terms_area.setVisible(on)

    def add_ticked(self) -> int:
        items = [(cb.text(), cb.text()) for cb in self.term_boxes if cb.isChecked()]
        if not items:
            return 0
        added = int(self._add_terms(items) or 0)
        for cb in self.term_boxes:
            if cb.isChecked():
                cb.setEnabled(False)
        self.lbl_status.setText(i18n.pick(f"📘 已加入 {added} 個專有名詞", f"📘 Added {added} term(s) to the glossary"))
        self._sync_buttons()
        return added

    # -- 按鈕 --
    def copy(self, which: str) -> str:
        if not self.result or not self.result.items:
            return ""
        text = rt.plain_text(self.result.items, which)
        self._copy(text)
        self.lbl_status.setText(i18n.t("📋 已複製"))
        return text

    def _sync_buttons(self) -> None:
        has = bool(self.result and self.result.items) and not self.busy
        self.btn_copy.setEnabled(has)
        self.btn_copy_src.setEnabled(has)
        self.btn_terms.setEnabled(any(cb.isChecked() and cb.isEnabled() for cb in self.term_boxes))
        for cb in self.term_boxes:
            try:
                cb.toggled.disconnect(self._sync_buttons)
            except (RuntimeError, TypeError):
                pass
            cb.toggled.connect(self._sync_buttons)

    def place_near(self, region: QRect) -> None:
        """放在框的旁邊，不蓋住框（放不下才疊上去）。"""
        scr = QGuiApplication.screenAt(region.center()) or QGuiApplication.primaryScreen()
        if scr is None:
            return
        a = scr.availableGeometry()
        fg = self.frameGeometry()
        x, y = rt.result_position((region.x(), region.y(), region.width(), region.height()),
                                  (fg.width(), fg.height()), (a.x(), a.y(), a.width(), a.height()))
        self.move(x + (self.x() - fg.x()), y + (self.y() - fg.y()))
