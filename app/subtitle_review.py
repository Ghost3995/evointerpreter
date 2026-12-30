"""v3.66 影片字幕工作室：整部片翻完後，在雙語表格裡校對（藍圖 3.66）。

- 一句一列：時間、講者、原文、譯文；原文和譯文可以直接改。上方「🔍 找字」只顯示含那個字的句子。
- 改了一個詞（例如人名），其他句子也有同一個錯字 → 提示列「其他 N 句也有「X」→ 全部改成「Y」」，按了才改。
- 存檔格式：雙語（譯文在上）／雙語（原文在上）／只有譯文；選的格式下次做的影片也照用。
- 「💾 存檔」：換掉這部影片的 .srt（沒被別的程式改過才換，否則另存一份）、逐字稿中心那一場一起改；
  下方列出改過的字（例：以後辨識成「X」都改成「Y」），勾著的記進糾正記憶，下次辨識／翻譯自動照你的寫法。
- 沒存就關 → 先問（存檔／不存／取消）。對話框不阻塞（show／open，#70）。
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import i18n, learning, video_subs, window_memory
from .diagnostics import get_logger
from .subtitle_export import SubtitleEntry

_log = get_logger("subtitle_review")

COL_TIME, COL_SPEAKER, COL_ORIG, COL_TR = 0, 1, 2, 3
LEARN_KINDS = ("asr_fixes", "mt_fixes")  # 整句的翻譯記憶不記：一部片的句子幾乎不會再出現，只會把記憶塞滿


def _z(zh: str, en: str) -> str:
    return i18n.pick(zh, en)


def clock(t: float) -> str:
    t = max(0.0, float(t))
    h, rem = divmod(int(t), 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class SubtitleReviewDialog(QDialog):
    def __init__(self, job: video_subs.VideoJob, save: Callable[[List[SubtitleEntry], str], object],
                 layout_changed: Optional[Callable[[str], None]] = None, memory: Optional[learning.LearnedMemory] = None,
                 stylesheet: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)
        self.setWindowTitle(f"📝 校對字幕 — {job.name}")
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self._job = job
        self._save_fn = save
        self._layout_changed = layout_changed
        self._mem = memory
        self._base: List[SubtitleEntry] = [SubtitleEntry(e.start, e.end, e.original, e.translation, e.speaker, e.language)
                                           for e in (job.entries or [])]
        self._filling = False
        self._pending_fix: Optional[Tuple[int, str, str, List[int]]] = None  # (欄, 原來的字, 改成, 其他列)
        self._learn_keep: Dict[Tuple[str, str, str], bool] = {}
        self.saved_to = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        self.lbl_intro = QLabel("雙擊原文或譯文就能改。改好按「💾 存檔」，會換掉這部影片的字幕檔，逐字稿中心那一場也一起改。")
        self.lbl_intro.setWordWrap(True)
        lay.addWidget(self.lbl_intro)

        top = QHBoxLayout()
        self.ed_find = QLineEdit()
        self.ed_find.setPlaceholderText("🔍 找字（只顯示有這個字的句子）")
        self.ed_find.textChanged.connect(self._apply_filter)
        top.addWidget(self.ed_find, 1)
        top.addWidget(QLabel("存檔格式："))
        self.cmb_layout = QComboBox()
        for key in video_subs.LAYOUTS:
            self.cmb_layout.addItem(video_subs.LAYOUT_LABELS[key], key)
        self.cmb_layout.setCurrentIndex(max(0, self.cmb_layout.findData(video_subs.norm_layout(job.layout))))
        self.cmb_layout.currentIndexChanged.connect(self._on_layout)
        top.addWidget(self.cmb_layout)
        lay.addLayout(top)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([i18n.t(h) for h in ("時間", "講者", "原文", "譯文")])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(COL_TIME, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_SPEAKER, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_ORIG, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_TR, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
                                   | QAbstractItemView.EditTrigger.AnyKeyPressed)
        self.table.setProperty("i18n_skip", True)  # 字幕內容是資料，不翻譯
        self.table.itemChanged.connect(self._on_item_changed)
        lay.addWidget(self.table, 1)

        # 「其他句也一起改」提示列
        self.fix_bar = QWidget()
        fb = QHBoxLayout(self.fix_bar)
        fb.setContentsMargins(0, 0, 0, 0)
        self.lbl_fix = QLabel("")
        self.lbl_fix.setWordWrap(True)
        self.lbl_fix.setProperty("i18n_skip", True)
        self.btn_fix_all = QPushButton("全部一起改")
        self.btn_fix_all.clicked.connect(self.apply_fix_all)
        self.btn_fix_no = QPushButton("不用了")
        self.btn_fix_no.clicked.connect(self._hide_fix)
        fb.addWidget(self.lbl_fix, 1)
        fb.addWidget(self.btn_fix_all)
        fb.addWidget(self.btn_fix_no)
        self.fix_bar.setVisible(False)
        lay.addWidget(self.fix_bar)

        self.chk_learn = QCheckBox("改過的字記進糾正記憶（下次辨識和翻譯自動照你的寫法）")
        self.chk_learn.setChecked(memory is not None)
        self.chk_learn.setEnabled(memory is not None)
        self.chk_learn.toggled.connect(lambda on: self.lst_learn.setEnabled(on))
        lay.addWidget(self.chk_learn)
        self.lst_learn = QListWidget()
        self.lst_learn.setMaximumHeight(96)
        self.lst_learn.setProperty("i18n_skip", True)
        self.lst_learn.itemChanged.connect(self._on_learn_tick)
        lay.addWidget(self.lst_learn)

        row = QHBoxLayout()
        self.lbl_state = QLabel("")
        self.lbl_state.setProperty("i18n_skip", True)
        self.lbl_state.setWordWrap(True)
        row.addWidget(self.lbl_state, 1)
        self.btn_save = QPushButton("💾 存檔")
        self.btn_save.clicked.connect(self.save)
        self.btn_close = QPushButton("關閉")
        self.btn_close.clicked.connect(self.close)
        row.addWidget(self.btn_save)
        row.addWidget(self.btn_close)
        lay.addLayout(row)
        self._ask_box: Optional[QMessageBox] = None
        self._fill()
        self.resize(900, 560)

    # ---- 資料
    def _fill(self) -> None:
        self._filling = True
        try:
            self.table.setRowCount(len(self._base))
            for r, e in enumerate(self._base):
                for c, text, editable in ((COL_TIME, clock(e.start), False), (COL_SPEAKER, e.speaker, False),
                                          (COL_ORIG, e.original, True), (COL_TR, e.translation, True)):
                    it = QTableWidgetItem(text)
                    flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                    if editable:
                        flags |= Qt.ItemFlag.ItemIsEditable
                    it.setFlags(flags)
                    self.table.setItem(r, c, it)
            self.table.resizeRowsToContents()
        finally:
            self._filling = False
        self._refresh_state()

    def text(self, row: int, col: int) -> str:
        it = self.table.item(row, col)
        return it.text() if it is not None else ""

    def current_entries(self) -> List[SubtitleEntry]:
        out = []
        for r, e in enumerate(self._base):
            out.append(SubtitleEntry(e.start, e.end, self.text(r, COL_ORIG).strip(), self.text(r, COL_TR).strip(), e.speaker, e.language))
        return out

    def changed_rows(self) -> List[int]:
        return [r for r, e in enumerate(self._base)
                if self.text(r, COL_ORIG).strip() != e.original.strip() or self.text(r, COL_TR).strip() != e.translation.strip()]

    def dirty(self) -> bool:
        return bool(self.changed_rows())

    def proposals(self) -> List[learning.Change]:
        """改過的字（同一個改法只列一次）。整句翻譯記憶不列（LEARN_KINDS）。"""
        seen, out = set(), []
        for r in self.changed_rows():
            e = self._base[r]
            for c in learning.LearnedMemory.propose(e.original, self.text(r, COL_ORIG).strip(), e.translation, self.text(r, COL_TR).strip()):
                key = (c.kind, c.src, c.dst)
                if c.kind in LEARN_KINDS and key not in seen:
                    seen.add(key)
                    out.append(c)
        return out

    def chosen_changes(self) -> List[learning.Change]:
        out = []
        for i in range(self.lst_learn.count()):
            it = self.lst_learn.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(it.data(Qt.ItemDataRole.UserRole))
        return out

    # ---- 編輯
    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling:
            return
        r, c = item.row(), item.column()
        if c not in (COL_ORIG, COL_TR) or r >= len(self._base):
            return
        e = self._base[r]
        old = e.original if c == COL_ORIG else e.translation
        self._offer_fix_all(r, c, old, item.text())
        self._refresh_state()

    def _offer_fix_all(self, row: int, col: int, old: str, new: str) -> None:
        self._pending_fix = None
        self.fix_bar.setVisible(False)
        pairs = learning.diff_changes(old, new)
        if len(pairs) != 1:
            return
        src, dst = pairs[0]
        texts = [self.text(r, col) for r in range(len(self._base))]
        others = video_subs.same_fix_rows(texts, src, skip=row)
        if not others:
            return
        self._pending_fix = (col, src, dst, others)
        self.lbl_fix.setText(_z(f"其他 {len(others)} 句也有「{src}」→ 全部改成「{dst}」？",
                                f"{len(others)} other lines also have \"{src}\" → change them all to \"{dst}\"?"))
        self.fix_bar.setVisible(True)

    def apply_fix_all(self) -> int:
        if self._pending_fix is None:
            return 0
        col, src, dst, rows = self._pending_fix
        self._pending_fix = None
        self._filling = True
        n = 0
        try:
            for r in rows:
                it = self.table.item(r, col)
                new = video_subs.replace_in(it.text(), src, dst)
                if new != it.text():
                    it.setText(new)
                    n += 1
        finally:
            self._filling = False
        self.fix_bar.setVisible(False)
        self.table.resizeRowsToContents()
        self._refresh_state()
        _log.info("Subtitle review: fixed %d more lines at once", n)
        return n

    def _hide_fix(self) -> None:
        self._pending_fix = None
        self.fix_bar.setVisible(False)

    def _apply_filter(self, text: str) -> None:
        q = text.strip().lower()
        for r in range(self.table.rowCount()):
            hit = not q or q in self.text(r, COL_ORIG).lower() or q in self.text(r, COL_TR).lower()
            self.table.setRowHidden(r, not hit)

    def _on_layout(self) -> None:
        key = self.layout_key()
        if self._layout_changed is not None:
            self._layout_changed(key)
        self._refresh_state()

    def layout_key(self) -> str:
        return video_subs.norm_layout(str(self.cmb_layout.currentData() or "tr_top"))

    def _on_learn_tick(self, item: QListWidgetItem) -> None:
        c = item.data(Qt.ItemDataRole.UserRole)
        if c is not None:
            self._learn_keep[(c.kind, c.src, c.dst)] = item.checkState() == Qt.CheckState.Checked

    def _refresh_state(self) -> None:
        props = self.proposals()
        self.lst_learn.blockSignals(True)
        self.lst_learn.clear()
        for c in props:
            it = QListWidgetItem(i18n.t(c.describe()))
            it.setData(Qt.ItemDataRole.UserRole, c)
            it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            keep = self._learn_keep.get((c.kind, c.src, c.dst), True)
            it.setCheckState(Qt.CheckState.Checked if keep else Qt.CheckState.Unchecked)
            self.lst_learn.addItem(it)
        self.lst_learn.blockSignals(False)
        self.lst_learn.setVisible(bool(props))
        n = len(self.changed_rows())
        layout_moved = self.layout_key() != video_subs.norm_layout(self._job.layout)
        if n:
            self.lbl_state.setText(_z(f"改了 {n} 句，還沒存檔", f"{n} lines changed, not saved yet"))
        elif layout_moved:
            self.lbl_state.setText(_z("格式換了，還沒存檔", "Format changed, not saved yet"))
        else:
            self.lbl_state.setText("")
        self.btn_save.setEnabled(bool(n) or layout_moved)

    # ---- 存檔
    def save(self) -> bool:
        entries = self.current_entries()
        chosen = self.chosen_changes() if (self.chk_learn.isChecked() and self._mem is not None) else []
        try:
            out = self._save_fn(entries, self.layout_key())
        except OSError as exc:
            self.lbl_state.setText(_z(f"存不了：{exc.__class__.__name__}（檔案是不是被別的程式打開？）",
                                      f"Could not save: {exc.__class__.__name__} (is the file open in another program?)"))
            return False
        learned = self._mem.learn(chosen) if chosen else 0
        self.saved_to = out
        self._base = entries
        self._learn_keep.clear()
        self._hide_fix()
        self._refresh_state()
        name = getattr(out, "name", str(out))
        self.lbl_state.setText(_z(f"已存檔：{name}" + (f"；記進糾正記憶 {learned} 條" if learned else ""),
                                  f"Saved: {name}" + (f"; {learned} corrections remembered" if learned else "")))
        return True

    def closeEvent(self, e) -> None:  # noqa: N802
        if not self.dirty() or self._ask_box is not None:
            super().closeEvent(e)
            return
        e.ignore()
        box = QMessageBox(QMessageBox.Icon.Question, i18n.t("校對字幕"),
                          _z(f"改了 {len(self.changed_rows())} 句還沒存檔，要存嗎？",
                             f"{len(self.changed_rows())} changed lines are not saved. Save them?"),
                          QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                          self)
        box.setDefaultButton(QMessageBox.StandardButton.Save)
        self._ask_box = box
        box.finished.connect(self._after_ask)
        box.open()  # 不用 exec（#70）

    def _after_ask(self, code: int) -> None:
        box, self._ask_box = self._ask_box, None
        if box is not None:
            box.deleteLater()
        if code == QMessageBox.StandardButton.Save:
            if not self.save():
                return
        elif code == QMessageBox.StandardButton.Discard:
            self._filling = True
            self._fill()
            self._filling = False
        else:
            return
        self.close()
