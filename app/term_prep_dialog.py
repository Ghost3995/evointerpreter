"""v3.42 會前一鍵備詞視窗：拖進（或選擇）會議邀請、議程、簡報，或貼上文字 → 列出候選詞 → 勾選 → 加入專有名詞。

入口：系統匣「📋 會前備詞…」、設定 → 專有名詞表「📋 會前備詞…」。讀檔在背景執行緒（`ui_async.run_off_ui`）。
v3.60：讀了 .pptx／.docx 時多一個「📖 做中英對照 Word」（系統匣開的才有；翻譯在背景，視窗可以先關，`deck_preview`）。
只加使用者勾的詞；人名、型號、縮寫預設勾，一般英文字組成的大寫詞組與引號裡的詞預設不勾。
log 只記數量（U15）。
"""
from __future__ import annotations

import logging
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import deck_preview, i18n, term_prep, window_memory

_log = logging.getLogger(__name__)

COL_TERM, COL_KIND, COL_COUNT, COL_VALUE = range(4)
FILE_FILTER = "會議文件 (*.pptx *.docx *.xlsx *.ics *.eml *.txt *.md *.csv);;所有檔案 (*.*)"


class TermPrepDialog(QDialog):
    def __init__(
        self,
        glossary: Dict[str, str],
        on_add: Callable[[List[Tuple[str, str]]], int],
        stylesheet: str = "",
        parent: Optional[QWidget] = None,
        run_off_ui: Optional[Callable] = None,
        on_deck: Optional[Callable] = None,
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # U35
        self._glossary = glossary
        self._on_add = on_add
        self._run_off_ui = run_off_ui  # 測試傳 None＝直接呼叫
        self._on_deck = on_deck  # v3.60：做中英對照（None＝不顯示按鈕）
        self._deck_paths: List[str] = []
        self._sources: List[term_prep.Source] = []
        self._names: List[str] = []
        self._candidates: List[term_prep.Candidate] = []
        self._skipped = 0
        self.added = 0
        self.setWindowTitle("會前備詞")
        self.setAcceptDrops(True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self.resize(720, 560)

        root = QVBoxLayout(self)
        intro = QLabel(
            "把會議邀請、議程或簡報拖進來（.pptx、.docx、.xlsx、.ics、.eml、.txt），或貼上文字。"
            "勾選要加入專有名詞的詞：語音辨識與翻譯就會照著用。"
            + ("英文簡報、文件（.pptx、.docx）還可以整份翻成中英對照的 Word，會前先讀。" if on_deck is not None else "")
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        row = QHBoxLayout()
        self.btn_files = QPushButton("📂 選擇檔案…")
        self.btn_files.setAutoDefault(False)
        self.btn_files.setToolTip("可以一次選好幾個檔；也可以直接把檔案拖進這個視窗。")
        self.btn_files.clicked.connect(self._pick_files)
        row.addWidget(self.btn_files)
        self.lbl_sources = QLabel("還沒有讀任何文件")
        self.lbl_sources.setWordWrap(True)
        row.addWidget(self.lbl_sources, 1)
        root.addLayout(row)

        self.txt_paste = QPlainTextEdit()
        self.txt_paste.setPlaceholderText("或在這裡貼上邀請、議程的文字，再按「從貼上的文字找詞」")
        self.txt_paste.setMaximumHeight(90)
        root.addWidget(self.txt_paste)
        row2 = QHBoxLayout()
        self.btn_paste = QPushButton("🔍 從貼上的文字找詞")
        self.btn_paste.setAutoDefault(False)
        self.btn_paste.clicked.connect(self._use_paste)
        row2.addWidget(self.btn_paste)
        self.btn_deck = QPushButton("📖 做中英對照 Word")
        self.btn_deck.setObjectName("btnDeckPreview")
        self.btn_deck.setAutoDefault(False)
        self.btn_deck.setToolTip("把讀進來的 .pptx／.docx 整份翻好，存成原檔旁邊的「檔名_雙語.docx」：每張投影片一個表格，"
                                 "左邊原文、右邊譯文，備忘稿也翻。用你目前的翻譯設定；會送到網路的翻譯先問你。")
        self.btn_deck.clicked.connect(self._make_deck)
        self.btn_deck.setVisible(on_deck is not None)
        self.btn_deck.setEnabled(False)
        row2.addWidget(self.btn_deck)
        row2.addStretch(1)
        self.btn_all = QPushButton("全選")
        self.btn_none = QPushButton("全不選")
        for b in (self.btn_all, self.btn_none):
            b.setAutoDefault(False)
            row2.addWidget(b)
        self.btn_all.clicked.connect(lambda: self._set_all(True))
        self.btn_none.clicked.connect(lambda: self._set_all(False))
        root.addLayout(row2)

        self.tbl = QTableWidget(0, 4)
        self.tbl.setObjectName("termPrepTable")
        self.tbl.setHorizontalHeaderLabels(["詞", "類型", "次數", "加入後的寫法（可改）"])
        hdr = self.tbl.horizontalHeader()
        hdr.setSectionResizeMode(COL_TERM, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(COL_KIND, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(COL_COUNT, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(COL_VALUE, QHeaderView.ResizeMode.Stretch)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tbl.setToolTip("勾選要加入的詞。右邊的寫法預設跟原文一樣（保留不翻譯）；要翻成別的寫法可以直接改。")
        self.tbl.itemChanged.connect(lambda *_: self._update_status())
        root.addWidget(self.tbl, 1)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.btn_add = QPushButton("加入詞彙表")
        self.btn_add.setDefault(True)
        self.btn_add.clicked.connect(self.add_checked)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_add)
        bottom.addWidget(self.btn_cancel)
        root.addLayout(bottom)
        self._update_status()

    # ------------------------------------------------------------ 讀入
    def _off_ui(self, fn):
        return self._run_off_ui(fn, name="term-prep") if self._run_off_ui is not None else fn()

    def _pick_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, i18n.t("選擇會議文件"), "", i18n.t(FILE_FILTER))
        if paths:
            self.load_paths(paths)

    def load_paths(self, paths: Sequence[str]) -> List[str]:
        """讀入檔案；回傳讀不了的檔的原因（也顯示在視窗上）。"""
        errors: List[str] = []
        for p in paths:
            try:
                src = self._off_ui(lambda p=p: term_prep.read_file(p))
            except term_prep.PrepError as exc:
                errors.append(f"{_basename(p)}：{i18n.t(str(exc))}")
                continue
            except Exception as exc:  # noqa: BLE001 — 讀不了的檔不能讓視窗掛掉
                _log.warning("Term prep: a file could not be read: %s", type(exc).__name__)  # 只寫種類：錯誤內容可能帶檔名或文件文字
                errors.append(f"{_basename(p)}：{i18n.t('讀取失敗')}")
                continue
            self._sources.append(src)
            self._names.append(_basename(p))
            if deck_preview.is_deck(p) and p not in self._deck_paths:
                self._deck_paths.append(str(p))
        self._refresh(errors)
        return errors

    def load_text(self, text: str) -> None:
        if not (text or "").strip():
            return
        self._sources.append(term_prep.from_text(text))
        self._names.append(i18n.t("貼上的文字"))
        self._refresh([])

    def _use_paste(self) -> None:
        self.load_text(self.txt_paste.toPlainText())
        self.txt_paste.clear()

    def dragEnterEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 (Qt API)
        md = event.mimeData()
        if md.hasUrls():
            paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
            if paths:
                self.load_paths(paths)
                event.acceptProposedAction()
                return
        if md.hasText():
            self.load_text(md.text())
            event.acceptProposedAction()

    # ------------------------------------------------------------ 表格
    def _refresh(self, errors: List[str]) -> None:
        keep = self._current_choices()  # 已經改過的勾選和寫法留著
        self._candidates, self._skipped = term_prep.extract_from(self._sources, self._glossary.keys())
        self.tbl.blockSignals(True)
        self.tbl.setRowCount(0)
        for c in self._candidates:
            r = self.tbl.rowCount()
            self.tbl.insertRow(r)
            it = QTableWidgetItem(c.term)
            it.setFlags((it.flags() | Qt.ItemFlag.ItemIsUserCheckable) & ~Qt.ItemFlag.ItemIsEditable)
            prev = keep.get(c.term)
            checked = prev[0] if prev else c.checked
            it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            if c.example:
                it.setToolTip(c.example)
            self.tbl.setItem(r, COL_TERM, it)
            k = QTableWidgetItem(i18n.t(term_prep.KIND_LABEL[c.kind]))
            k.setFlags(k.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl.setItem(r, COL_KIND, k)
            n = QTableWidgetItem(str(c.count))
            n.setFlags(n.flags() & ~Qt.ItemFlag.ItemIsEditable)
            n.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl.setItem(r, COL_COUNT, n)
            self.tbl.setItem(r, COL_VALUE, QTableWidgetItem(prev[1] if prev else c.term))
        self.tbl.blockSignals(False)
        names = "、".join(self._names[-4:]) + ("…" if len(self._names) > 4 else "")
        line = i18n.pick(f"已讀：{names}", f"Read: {names}") if self._names else i18n.t("還沒有讀任何文件")
        if errors:
            line += "\n" + "\n".join(errors)
        self.lbl_sources.setText(line)
        self._update_status()
        _log.info("Term prep: %d sources, %d candidates, %d already in glossary, %d unreadable",
                  len(self._sources), len(self._candidates), self._skipped, len(errors))

    def _current_choices(self) -> Dict[str, Tuple[bool, str]]:
        out: Dict[str, Tuple[bool, str]] = {}
        for r in range(self.tbl.rowCount()):
            it, v = self.tbl.item(r, COL_TERM), self.tbl.item(r, COL_VALUE)
            if it is not None:
                out[it.text()] = (it.checkState() == Qt.CheckState.Checked, v.text() if v is not None else it.text())
        return out

    def _set_all(self, on: bool) -> None:
        self.tbl.blockSignals(True)
        for r in range(self.tbl.rowCount()):
            it = self.tbl.item(r, COL_TERM)
            if it is not None:
                it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.tbl.blockSignals(False)
        self._update_status()

    def checked_items(self) -> List[Tuple[str, str]]:
        out = []
        for r in range(self.tbl.rowCount()):
            it, v = self.tbl.item(r, COL_TERM), self.tbl.item(r, COL_VALUE)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                val = (v.text() if v is not None else "").strip() or it.text()
                out.append((it.text(), val))
        return out

    def _update_status(self) -> None:
        n = len(self.checked_items())
        total = self.tbl.rowCount()
        if not total and not self._sources:
            self.lbl_status.setText("")
        else:
            lim = term_prep.HOTWORD_LIMIT
            zh = f"找到 {total} 個詞，勾了 {n} 個"
            en = f"Found {total} terms, {n} ticked"
            if self._skipped:
                zh += f"（另有 {self._skipped} 個已在詞彙表）"
                en += f" ({self._skipped} more are already in the glossary)"
            zh += f"。勾的詞會排在詞彙表最前面：語音辨識一次最多參考前 {lim} 個。"
            en += f". Ticked terms go to the top of the glossary: speech recognition uses the first {lim}."
            self.lbl_status.setText(i18n.pick(zh, en))
        self.btn_add.setEnabled(n > 0)
        self.btn_deck.setEnabled(bool(self._deck_paths))

    # ------------------------------------------------------------ v3.60 中英對照
    def _confirm_cloud(self, engine: str, names: List[str]) -> bool:
        """會送到網路的翻譯：先問（U9）。按「不要」什麼都不送。"""
        files = "、".join(names[:3]) + ("…" if len(names) > 3 else "")
        text = i18n.pick(f"做中英對照會把「{files}」的文字送到{engine}翻譯。要送出嗎？",
                         f"Making the bilingual copy sends the text of \"{files}\" to {engine}. Send it?")
        ans = QMessageBox.question(self, i18n.t("送到網路翻譯？"), text,
                                   QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        return ans == QMessageBox.StandardButton.Yes

    def _make_deck(self) -> str:
        if self._on_deck is None or not self._deck_paths:
            return ""
        msg = str(self._on_deck(list(self._deck_paths), self._confirm_cloud) or "")
        self.lbl_status.setText(msg)
        return msg

    # ------------------------------------------------------------ 加入
    def add_checked(self) -> int:
        items = self.checked_items()
        if not items:
            return 0
        self.added = int(self._on_add(items) or 0)
        _log.info("Term prep: %d ticked, %d added to glossary", len(items), self.added)
        self.accept()
        return self.added


def _basename(p: str) -> str:
    return str(p).replace("\\", "/").rsplit("/", 1)[-1]
