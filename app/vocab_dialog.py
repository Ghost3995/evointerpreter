"""v3.48 📓 生詞本視窗：這場／全部／學會的，本機辭典解釋（背景查），例句，我會了、刪除、複習、匯出 CSV。

一般視窗（show，不是 exec，#70），開著時字幕照常更新；資料只在這台電腦。
v3.68：「今天該複習幾個」（間隔複習，`VocabBook.due_today`）、🔊 用本機英文語音念單字和例句（只從自己的喇叭，
沒裝語音包時提示，按了才到 📦 下載，U27）、匯出 Anki（帶例句）。
"""
from __future__ import annotations

import html
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import i18n, window_memory
from . import vocab_book as vb
from .diagnostics import get_logger

_log = get_logger("vocab")

HEADERS = ["生詞", "解釋（本機辭典）", "次數", "例句"]
VIEWS = (("session", "這場會議"), ("all", "全部（還沒學會的）"), ("known", "學會的"))


class _Relay(QObject):
    gloss = Signal(str, str)
    glossed = Signal()


def _dict_installed() -> bool:
    try:
        from . import term_dicts

        return bool(term_dicts.usable())
    except Exception:  # noqa: BLE001
        return False


def _dict_on_disk() -> bool:
    """v4.0.10：辭典下載過（停用中也算）→ 不要再叫人下載。"""
    try:
        from . import term_dicts

        return bool(term_dicts.installed())
    except Exception:  # noqa: BLE001
        return False


class VocabDialog(QDialog):
    def __init__(self, book: vb.VocabBook, target: Callable[[], str], collect_on: Callable[[], bool],
                 set_collect: Callable[[bool], None], open_packs: Callable[[], None], stylesheet: str = "",
                 lookup=None, dict_installed: Optional[Callable[[], bool]] = None,
                 speak: Optional[Callable[[str], bool]] = None, voice_ready: Optional[Callable[[], bool]] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)
        self.setWindowTitle("📓 生詞本")
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self.book = book
        self._target, self._collect_on, self._set_collect, self._open_packs = target, collect_on, set_collect, open_packs
        self._lookup = lookup
        self._dict_installed = dict_installed or _dict_installed
        self._speak = speak or (lambda _t: False)
        self._voice_ready = voice_ready or (lambda: False)
        self._relay = _Relay(self)
        self._relay.gloss.connect(self._on_gloss)
        self._relay.glossed.connect(self.refresh)
        self._gloss_busy = False
        self._rows: List[dict] = []
        self._queue: List[str] = []
        self._current = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        top = QHBoxLayout()
        self.chk_collect = QCheckBox("開會時自動收集較難的英文字（附原句，只存在這台電腦）")
        self.chk_collect.setObjectName("vocabCollect")
        self.chk_collect.setChecked(bool(collect_on()))
        self.chk_collect.toggled.connect(lambda v: self._set_collect(bool(v)))
        top.addWidget(self.chk_collect, 1)
        self.cmb_view = QComboBox()
        self.cmb_view.setObjectName("vocabView")
        for key, label in VIEWS:
            self.cmb_view.addItem(label, key)
        self.cmb_view.currentIndexChanged.connect(lambda _i: self.refresh())
        top.addWidget(self.cmb_view)
        lay.addLayout(top)
        self.lbl_today = QLabel("")
        self.lbl_today.setObjectName("vocabToday")
        lay.addWidget(self.lbl_today)
        voice_row = QHBoxLayout()
        self.lbl_voice = QLabel("要聽發音，需要「念給對方聽（英文語音）」語音包（只念給你自己聽，不會傳到會議裡）。在 📦 離線包清單，按了才下載。")
        self.lbl_voice.setObjectName("vocabVoiceHint")
        self.lbl_voice.setWordWrap(True)
        self.btn_voice_pack = QPushButton("📦 下載英文語音…")
        self.btn_voice_pack.setObjectName("vocabVoicePack")
        self.btn_voice_pack.clicked.connect(lambda: self._open_packs())
        voice_row.addWidget(self.lbl_voice, 1)
        voice_row.addWidget(self.btn_voice_pack)
        lay.addLayout(voice_row)
        self.lbl_voice.setVisible(False)
        self.btn_voice_pack.setVisible(False)

        self.pages = QStackedWidget()
        lay.addWidget(self.pages, 1)
        # -- 清單 --
        page = QWidget()
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        dict_row = QHBoxLayout()
        self.lbl_dict = QLabel("沒有本機辭典，生詞沒有中文解釋（只有例句和譯文）。辭典在 📦 離線包清單，按了才下載。")
        self.lbl_dict.setObjectName("vocabDictHint")
        self.lbl_dict.setWordWrap(True)
        self.btn_dict = QPushButton("📦 下載本機辭典…")
        self.btn_dict.setObjectName("vocabDictBtn")
        self.btn_dict.clicked.connect(lambda: self._open_packs())
        dict_row.addWidget(self.lbl_dict, 1)
        dict_row.addWidget(self.btn_dict)
        pl.addLayout(dict_row)
        self.table = QTableWidget(0, 4)
        self.table.setObjectName("vocabTable")
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setProperty("i18n_skip", True)  # 字、解釋、例句是資料，不是介面文字
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(True)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(1, 180)
        self.table.setMinimumSize(640, 300)
        pl.addWidget(self.table, 1)
        self.lbl_count = QLabel("")
        self.lbl_count.setObjectName("vocabCount")
        pl.addWidget(self.lbl_count)
        self.pages.addWidget(page)
        # -- 複習 --
        rp = QWidget()
        rl = QVBoxLayout(rp)
        self.lbl_word = QLabel("")
        self.lbl_word.setObjectName("vocabReviewWord")
        self.lbl_word.setProperty("i18n_skip", True)
        self.lbl_word.setStyleSheet("font-size: 26px; font-weight: 600;")
        self.lbl_example = QLabel("")
        self.lbl_example.setObjectName("vocabReviewExample")
        self.lbl_example.setProperty("i18n_skip", True)
        self.lbl_example.setWordWrap(True)
        self.lbl_example.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_meaning = QLabel("")
        self.lbl_meaning.setObjectName("vocabReviewMeaning")
        self.lbl_meaning.setProperty("i18n_skip", True)
        self.lbl_meaning.setWordWrap(True)
        self.lbl_progress = QLabel("")
        self.lbl_progress.setObjectName("vocabReviewProgress")
        for w in (self.lbl_word, self.lbl_example, self.lbl_meaning):
            rl.addWidget(w)
        sr = QHBoxLayout()
        self.btn_rev_say_word = QPushButton("🔊 單字")
        self.btn_rev_say_word.setObjectName("vocabRevSayWord")
        self.btn_rev_say_ex = QPushButton("🔊 例句")
        self.btn_rev_say_ex.setObjectName("vocabRevSayExample")
        self.btn_rev_say_word.clicked.connect(lambda: self.say(self._current_word()))
        self.btn_rev_say_ex.clicked.connect(lambda: self.say(self._current_example()))
        sr.addWidget(self.btn_rev_say_word)
        sr.addWidget(self.btn_rev_say_ex)
        sr.addStretch(1)
        rl.addLayout(sr)
        rl.addStretch(1)
        rl.addWidget(self.lbl_progress)
        rb = QHBoxLayout()
        self.btn_show = QPushButton("👀 看解釋")
        self.btn_show.setObjectName("vocabShow")
        self.btn_remember = QPushButton("✓ 記得")
        self.btn_remember.setObjectName("vocabRemember")
        self.btn_again = QPushButton("↻ 還不熟")
        self.btn_again.setObjectName("vocabAgain")
        self.btn_back = QPushButton("← 回清單")
        self.btn_back.setObjectName("vocabBack")
        self.btn_show.clicked.connect(self._show_meaning)
        self.btn_remember.clicked.connect(lambda: self._answer(True))
        self.btn_again.clicked.connect(lambda: self._answer(False))
        self.btn_back.clicked.connect(self._end_review)
        for b in (self.btn_show, self.btn_remember, self.btn_again, self.btn_back):
            rb.addWidget(b)
        rl.addLayout(rb)
        self.pages.addWidget(rp)

        bottom = QHBoxLayout()
        self.btn_known = QPushButton("✓ 我會了")
        self.btn_known.setObjectName("vocabKnown")
        self.btn_delete = QPushButton("🗑 刪除")
        self.btn_delete.setObjectName("vocabDelete")
        self.btn_review = QPushButton("🔁 複習")
        self.btn_review.setObjectName("vocabReview")
        self.btn_say_word = QPushButton("🔊 念單字")
        self.btn_say_word.setObjectName("vocabSayWord")
        self.btn_say_ex = QPushButton("🔊 念例句")
        self.btn_say_ex.setObjectName("vocabSayExample")
        self.btn_say_word.clicked.connect(lambda: self.say(self._selected_word()))
        self.btn_say_ex.clicked.connect(lambda: self.say(self._selected_example()))
        self.btn_export = QPushButton("💾 匯出 Anki／CSV…")
        self.btn_export.setObjectName("vocabExport")
        self.btn_close = QPushButton("關閉")
        self.btn_known.clicked.connect(self._toggle_known)
        self.btn_delete.clicked.connect(self._delete)
        self.btn_review.clicked.connect(self.start_review)
        self.btn_export.clicked.connect(self._export)
        self.btn_close.clicked.connect(self.close)
        for b in (self.btn_known, self.btn_delete, self.btn_review, self.btn_say_word, self.btn_say_ex, self.btn_export):
            bottom.addWidget(b)
        bottom.addStretch(1)
        bottom.addWidget(self.btn_close)
        self.bottom_buttons = [self.btn_known, self.btn_delete, self.btn_review, self.btn_say_word, self.btn_say_ex,
                               self.btn_export]
        lay.addLayout(bottom)
        self.resize(760, 480)

    # -- 清單 --------------------------------------------------------------
    def view(self) -> str:
        return str(self.cmb_view.currentData() or "session")

    def set_view(self, key: str) -> None:
        for i in range(self.cmb_view.count()):
            if self.cmb_view.itemData(i) == key:
                self.cmb_view.setCurrentIndex(i)
        self.refresh()

    def _zh_target(self) -> bool:
        return (self._target() or "").lower().startswith("zh")

    def refresh(self) -> None:
        if self.pages.currentIndex() != 0:
            return
        self.chk_collect.blockSignals(True)
        self.chk_collect.setChecked(bool(self._collect_on()))
        self.chk_collect.blockSignals(False)
        have_dict = self._dict_installed()
        show_hint = self._zh_target() and not have_dict and not _dict_on_disk()
        self.lbl_dict.setVisible(show_hint)
        self.btn_dict.setVisible(show_hint)
        self.table.setHorizontalHeaderLabels([i18n.t(h) for h in HEADERS])  # 表頭不會被自動翻
        self._rows = self.book.entries(self.view())
        keep = {it.data(Qt.ItemDataRole.UserRole) for it in self.table.selectedItems()}
        self.table.setRowCount(len(self._rows))
        for r, e in enumerate(self._rows):
            ex = e["examples"][0] if e["examples"] else {"o": "", "t": ""}
            cells = [e["word"], e["gloss"] or ("…" if have_dict and self._zh_target() else ""), str(e["count"]),
                     ex["o"] + (f"\n{ex['t']}" if ex["t"] and ex["t"] != ex["o"] else "")]
            for c, text in enumerate(cells):
                it = QTableWidgetItem(text)
                it.setData(Qt.ItemDataRole.UserRole, e["key"])
                self.table.setItem(r, c, it)
            if e["key"] in keep:
                self.table.selectRow(r)
        self.table.resizeRowsToContents()
        n = len(self._rows)
        self.lbl_count.setText(i18n.t(f"共 {n} 個生詞") if n else i18n.t(
            "還沒有生詞：開會時聽到較難的英文字會自動收到這裡" if self.view() != "known" else "還沒有標成學會的字"))
        known_view = self.view() == "known"
        self.btn_known.setText(i18n.t("↩ 還沒學會" if known_view else "✓ 我會了"))
        old, new = self.book.today_counts()
        if old + new:
            self.btn_review.setText(i18n.t(f"🔁 今天的複習（{old + new} 個）"))
            self.lbl_today.setText(i18n.t(f"今天該複習 {old} 個、新字 {new} 個"))
        else:
            self.btn_review.setText(i18n.t("🔁 多練一輪"))
            nd = self.book.next_due()
            self.lbl_today.setText(i18n.t("今天的字都複習完了") + (
                "　" + i18n.t("下次複習：" + time.strftime("%Y-%m-%d", time.localtime(nd))) if nd else ""))
        self.btn_review.setEnabled(bool(self.book.review_order()))
        self.btn_say_word.setEnabled(n > 0)
        self.btn_say_ex.setEnabled(n > 0)
        self.btn_export.setEnabled(n > 0)
        self.btn_known.setEnabled(n > 0)
        self.btn_delete.setEnabled(n > 0)
        if have_dict and self._zh_target():
            self._start_gloss([e["key"] for e in self._rows if not e["gloss"]])

    def selected_keys(self) -> List[str]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self._rows[r]["key"] for r in rows if r < len(self._rows)]

    def _toggle_known(self) -> None:
        keys = self.selected_keys()
        for k in keys:
            self.book.set_known(k, self.view() != "known")
        self.refresh()

    def _delete(self) -> None:
        for k in self.selected_keys():
            self.book.delete(k)
        self.refresh()

    def export_to(self, path: Path) -> None:
        """副檔名 .csv → CSV（Excel）；其他 → Anki 文字檔（帶全部例句與翻譯，v3.68）。"""
        path = Path(path)
        if path.suffix.lower() == ".csv":
            path.write_text(self.book.export_csv(self.view()), encoding="utf-8-sig", newline="")
        else:
            path.write_text(self.book.export_anki(self.view()), encoding="utf-8", newline="")

    def _export(self) -> None:
        anki, csv_f = "Anki (*.txt)", "CSV (*.csv)"
        path, chosen = QFileDialog.getSaveFileName(self, i18n.t("匯出生詞本"), str(Path.home() / "vocab_anki.txt"),
                                                   f"{anki};;{csv_f}")
        if not path:
            return
        p = Path(path)
        if not p.suffix:
            p = p.with_suffix(".csv" if chosen == csv_f else ".txt")
        try:
            self.export_to(p)
            self.lbl_count.setText(i18n.t("已匯出：Anki 用「檔案 → 匯入」選這個檔") if p.suffix.lower() != ".csv"
                                   else i18n.t("已匯出（Excel、Anki 都能開）"))
        except OSError as exc:
            self.lbl_count.setText(i18n.t("匯出失敗：") + type(exc).__name__)

    # -- v3.68 念發音 -------------------------------------------------------
    def _selected_word(self) -> str:
        keys = self.selected_keys()
        e = self.book.words.get(keys[0]) if keys else None
        return (e or {}).get("word", "")

    def _selected_example(self) -> str:
        keys = self.selected_keys()
        e = self.book.words.get(keys[0]) if keys else None
        ex = (e or {}).get("examples") or []
        return ex[0]["o"] if ex else ""

    def _current_word(self) -> str:
        return (self.book.words.get(self._current) or {}).get("word", self._current)

    def _current_example(self) -> str:
        ex = (self.book.words.get(self._current) or {}).get("examples") or []
        return ex[0]["o"] if ex else ""

    def say(self, text: str) -> bool:
        """用本機英文語音念（只從自己的喇叭）；沒裝語音包 → 顯示提示和下載按鈕（按了才下載，U27）。"""
        if not (text or "").strip():
            return False
        if not self._voice_ready():
            self.lbl_voice.setVisible(True)
            self.btn_voice_pack.setVisible(True)
            return False
        self.lbl_voice.setVisible(False)
        self.btn_voice_pack.setVisible(False)
        return bool(self._speak(text))

    # -- 背景查辭典 --------------------------------------------------------
    def _start_gloss(self, keys: List[str]) -> None:
        if self._gloss_busy or not keys:
            return
        self._gloss_busy = True
        target = self._target()
        relay, lookup, book = self._relay, self._lookup, self.book

        def work() -> None:
            n = 0
            try:
                for k in keys[:200]:
                    g = vb.gloss_for(k, target, lookup) or "—"
                    book.set_gloss(k, g)
                    n += 1
                    try:
                        relay.gloss.emit(k, g)
                    except RuntimeError:  # 視窗已關
                        return
            finally:
                self._gloss_busy = False
                _log.info("Vocabulary glosses looked up: %d", n)
                try:
                    relay.glossed.emit()
                except RuntimeError:
                    pass

        threading.Thread(target=work, name="VocabGloss", daemon=True).start()

    def _on_gloss(self, key: str, gloss: str) -> None:
        for r, e in enumerate(self._rows):
            if e["key"] == key and self.table.item(r, 1) is not None:
                e["gloss"] = gloss
                self.table.item(r, 1).setText(gloss)

    # -- 複習 --------------------------------------------------------------
    def start_review(self) -> None:
        """v3.68：先做今天該複習的；今天都做完了 → 多練一輪（全部還沒學會的，3.48 的順序）。"""
        self._queue = self.book.due_today() or self.book.review_order()
        if not self._queue:
            return
        self.pages.setCurrentIndex(1)
        for b in self.bottom_buttons:
            b.setEnabled(False)
        self._next()

    def _next(self) -> None:
        if not self._queue:
            self._end_review()
            return
        self._current = self._queue.pop(0)
        e = self.book.words.get(self._current) or {}
        self.lbl_word.setText(e.get("word", self._current))
        ex = (e.get("examples") or [{"o": "", "t": ""}])[0]
        parts = "".join(f"<b><u>{html.escape(t)}</u></b>" if hit else html.escape(t) for t, hit in vb.highlight(ex["o"], self._current))
        self.lbl_example.setText(parts)
        self.lbl_meaning.setText("")
        self._meaning = (e.get("gloss") or "").strip("—") + (("\n" + ex["t"]) if ex.get("t") else "")
        self.btn_show.setEnabled(True)
        self.btn_rev_say_ex.setEnabled(bool(ex.get("o")))
        self.lbl_progress.setText(i18n.t(f"還有 {len(self._queue)} 個"))

    def _show_meaning(self) -> None:
        self.lbl_meaning.setText(self._meaning.strip() or i18n.t("（沒有解釋；裝了本機辭典才有）"))
        self.btn_show.setEnabled(False)

    def _answer(self, remembered: bool) -> None:
        if self._current:
            self.book.reviewed(self._current, remembered)
            if not remembered:
                self._queue.append(self._current)  # 還不熟：這一輪最後再看一次
        self._next()

    def _end_review(self) -> None:
        self._queue = []
        self._current = ""
        self.pages.setCurrentIndex(0)
        for b in self.bottom_buttons:
            b.setEnabled(True)
        self.refresh()
