"""v3.15 右鍵字幕卡：修正這句（原文／譯文），勾選要記住的修正；也可管理學到的修正。"""

from __future__ import annotations

from typing import Callable, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import window_memory
from .learning import KINDS, Change, LearnedMemory

KIND_LABELS = {"asr_fixes": "辨識修正", "tm": "翻譯記憶", "mt_fixes": "譯文用詞"}


class CorrectionDialog(QDialog):
    """on_apply(new_original, new_translation, learned_changes) 由呼叫端更新畫面上的字幕卡。"""

    def __init__(
        self,
        memory: LearnedMemory,
        original: str,
        translation: str,
        on_apply: Callable[[str, str, List[Change]], None],
        on_add_term: Optional[Callable[[str, str], None]] = None,
        stylesheet: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self._mem = memory
        self._orig0, self._tr0 = original, translation
        self._on_apply = on_apply
        self._on_add_term = on_add_term
        self._checks: List[tuple[QCheckBox, Change]] = []
        self.setWindowTitle("修正這句字幕")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self.resize(620, 460)

        root = QVBoxLayout(self)
        hint = QLabel("直接改錯字或譯法，EI 會記住你的修正，之後自動套用（只存在這台電腦）。")
        hint.setWordWrap(True)
        root.addWidget(hint)
        root.addWidget(QLabel("原文："))
        self.txt_orig = QPlainTextEdit(original)
        self.txt_orig.setFixedHeight(70)
        root.addWidget(self.txt_orig)
        root.addWidget(QLabel("譯文："))
        self.txt_tr = QPlainTextEdit(translation)
        self.txt_tr.setFixedHeight(70)
        root.addWidget(self.txt_tr)

        self.lbl_learn = QLabel("要記住的修正：")
        root.addWidget(self.lbl_learn)
        self._box = QVBoxLayout()
        root.addLayout(self._box)
        self.lbl_none = QLabel("（還沒有修改）")
        self._box.addWidget(self.lbl_none)
        root.addStretch(1)

        row = QHBoxLayout()
        self.btn_term = QPushButton("加入專有名詞…")
        self.btn_term.setToolTip("從這句挑詞加進詞彙表：辨識時會優先聽成這個詞，翻譯時照你指定的譯法")
        self.btn_manage = QPushButton("學到的修正…")
        self.btn_cancel = QPushButton("取消")
        self.btn_ok = QPushButton("套用並記住")
        self.btn_ok.setObjectName("okBtn")
        self.btn_ok.setDefault(True)
        row.addWidget(self.btn_term)
        row.addWidget(self.btn_manage)
        row.addStretch(1)
        row.addWidget(self.btn_cancel)
        row.addWidget(self.btn_ok)
        root.addLayout(row)

        self.btn_term.setEnabled(on_add_term is not None)
        self.btn_term.clicked.connect(lambda: self._on_add_term and self._on_add_term(self.txt_orig.toPlainText(), self.txt_tr.toPlainText()))
        self.btn_manage.clicked.connect(self._open_manager)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self._apply)
        self.txt_orig.textChanged.connect(self._refresh)
        self.txt_tr.textChanged.connect(self._refresh)
        self._refresh()

    def proposals(self) -> List[Change]:
        return [c for chk, c in self._checks if chk.isChecked()]

    def _refresh(self) -> None:
        keep = {(c.kind, c.src, c.dst): chk.isChecked() for chk, c in self._checks}
        for chk, _c in self._checks:
            self._box.removeWidget(chk)
            chk.deleteLater()
        self._checks = []
        props = LearnedMemory.propose(self._orig0, self.txt_orig.toPlainText(), self._tr0, self.txt_tr.toPlainText())
        for c in props:
            chk = QCheckBox(c.describe())
            chk.setChecked(keep.get((c.kind, c.src, c.dst), True))
            self._box.addWidget(chk)
            self._checks.append((chk, c))
        self.lbl_none.setVisible(not props)
        changed = self.txt_orig.toPlainText().strip() != self._orig0.strip() or self.txt_tr.toPlainText().strip() != self._tr0.strip()
        self.btn_ok.setEnabled(changed)

    def _apply(self) -> None:
        chosen = self.proposals()
        if chosen:
            self._mem.learn(chosen)
        self._on_apply(self.txt_orig.toPlainText().strip(), self.txt_tr.toPlainText().strip(), chosen)
        self.accept()

    def _open_manager(self) -> None:
        dlg = LearnedDialog(self._mem, stylesheet=self.styleSheet(), parent=self)
        dlg.exec()
        dlg.deleteLater()


class LearnedDialog(QDialog):
    """列出學到的修正，可刪除單條或全部清除。"""

    def __init__(self, memory: LearnedMemory, stylesheet: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self._mem = memory
        self.setWindowTitle("學到的修正")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self.resize(680, 440)
        root = QVBoxLayout(self)
        info = QLabel("右鍵字幕卡選「修正這句」時記住的內容；只存在這台電腦，不會上傳。")
        info.setWordWrap(True)
        root.addWidget(info)
        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["類型", "原本", "改成"])
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.tbl, 1)
        row = QHBoxLayout()
        self.btn_del = QPushButton("刪除選取")
        self.btn_clear = QPushButton("全部清除")
        btn_close = QPushButton("關閉")
        row.addWidget(self.btn_del)
        row.addWidget(self.btn_clear)
        row.addStretch(1)
        row.addWidget(btn_close)
        root.addLayout(row)
        self.btn_del.clicked.connect(self._delete_selected)
        self.btn_clear.clicked.connect(self._clear)
        btn_close.clicked.connect(self.accept)
        self._fill()

    def _fill(self) -> None:
        self.tbl.setRowCount(0)
        for kind in KINDS:
            for src, dst in reversed(list(self._mem.items(kind).items())):  # 最新的在上面
                r = self.tbl.rowCount()
                self.tbl.insertRow(r)
                it = QTableWidgetItem(KIND_LABELS[kind])
                it.setData(Qt.ItemDataRole.UserRole, (kind, src))
                self.tbl.setItem(r, 0, it)
                self.tbl.setItem(r, 1, QTableWidgetItem(src))
                self.tbl.setItem(r, 2, QTableWidgetItem(dst))
        self.btn_clear.setEnabled(self.tbl.rowCount() > 0)

    def _delete_selected(self) -> None:
        rows = sorted({i.row() for i in self.tbl.selectedItems()})
        for r in rows:
            kind, src = self.tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)
            self._mem.remove(kind, src)
        self._fill()

    def _clear(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        if QMessageBox.question(self, "全部清除", "確定要清除所有學到的修正嗎？這個動作不能復原。") == QMessageBox.StandardButton.Yes:
            self._mem.clear()
            self._fill()
