"""v3.64 團隊詞彙包與搬家的視窗（邏輯在 `team_pack.py`）。

- `TeamTermsDialog(mode="export")`：設定 → 專業詞彙表「📤 分享給同事…」：列出詞彙表，勾要分享的（內建工程詞預設不勾，
  同事也有），存成 .tltterms 或 .csv。
- `TeamTermsDialog(mode="import")`：「📥 匯入同事的詞彙…」：選（或拖進）同事給的檔 → 新的詞預設勾；
  你已經有的詞（寫法一樣或不一樣）不能勾、寫「保留你的」→ 按「加入」把勾的詞加到表格**後面**（設定按「確定」才存）。
- `MoveDialog`：系統匣「🚚 搬到新電腦…」：匯出搬家包／匯入搬家包（匯入前先問、監聽中或設定視窗開著時不能匯入）。
選檔、確認都可以換成測試用的函式（`pick_path`、`confirm`）。
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import i18n, team_pack, window_memory
from .config import MANUFACTURING_GLOSSARY

_log = logging.getLogger(__name__)

TERMS_FILTER = "EI 團隊詞彙包 (*.tltterms);;CSV (*.csv)"
TERMS_OPEN_FILTER = "團隊詞彙包 (*.tltterms *.csv *.json);;所有檔案 (*.*)"
MOVE_FILTER = "EI 搬家包 (*.tltmove)"
STATUS_TEXT = {"new": "新的", "same": "已經有了（一樣）"}


def _z(zh: str, en: str) -> str:
    return i18n.pick(zh, en)


class TeamTermsDialog(QDialog):
    def __init__(
        self,
        glossary: Dict[str, str],
        mode: str = "export",
        on_add: Optional[Callable[[List[Tuple[str, str]]], int]] = None,
        stylesheet: str = "",
        parent: Optional[QWidget] = None,
        pick_path: Optional[Callable[[bool, str], str]] = None,
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # U35
        self.mode = mode
        self._glossary = dict(glossary)
        self._on_add = on_add
        self._pick = pick_path or self._pick_with_dialog
        self.rows: List[team_pack.ImportRow] = []
        self.added = 0
        self.saved_path = ""
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self.setAcceptDrops(mode == "import")
        self.resize(680, 520)
        root = QVBoxLayout(self)
        if mode == "export":
            self.setWindowTitle("分享詞彙給同事")
            intro = QLabel("勾選要分享的詞，存成檔案傳給同事（LINE、Email、共用資料夾都可以）。"
                           "同事在設定 → 專業詞彙表按「📥 匯入同事的詞彙…」，勾一勾就加進去。"
                           "內建的工程詞同事也有，預設不勾。")
        else:
            self.setWindowTitle("匯入同事的詞彙")
            intro = QLabel("選擇同事給的檔案（.tltterms 或 .csv），或直接拖進這個視窗。"
                           "你已經有的詞一律保留你的寫法；新的詞加在詞彙表後面（你排在前面的詞照樣優先給語音辨識用）。")
        intro.setWordWrap(True)
        root.addWidget(intro)

        top = QHBoxLayout()
        if mode == "import":
            self.btn_open = QPushButton("📂 選擇同事給的檔案…")
            self.btn_open.setAutoDefault(False)
            self.btn_open.clicked.connect(self._open_file)
            top.addWidget(self.btn_open)
        self.btn_all = QPushButton("全選")
        self.btn_none = QPushButton("全不選")
        for b in (self.btn_all, self.btn_none):
            b.setAutoDefault(False)
        self.btn_all.clicked.connect(lambda: self._tick_all(True))
        self.btn_none.clicked.connect(lambda: self._tick_all(False))
        top.addWidget(self.btn_all)
        top.addWidget(self.btn_none)
        top.addStretch()
        root.addLayout(top)

        cols = ["原文詞彙", "譯法"] if mode == "export" else ["原文詞彙", "同事的譯法", "狀態"]
        self.tbl = QTableWidget(0, len(cols))
        self.tbl.setHorizontalHeaderLabels([i18n.t(c) for c in cols])
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.itemChanged.connect(lambda _it: self._update_count())
        root.addWidget(self.tbl)

        self.lbl = QLabel("")
        self.lbl.setWordWrap(True)
        self.lbl.setProperty("i18n_skip", True)
        root.addWidget(self.lbl)

        bottom = QHBoxLayout()
        bottom.addStretch()
        self.btn_go = QPushButton("💾 存成檔案…" if mode == "export" else "加入勾選的詞")
        self.btn_go.setObjectName("teamTermsGo")
        self.btn_go.clicked.connect(self._save if mode == "export" else self._add)
        self.btn_close = QPushButton("關閉")
        self.btn_close.setAutoDefault(False)
        self.btn_close.clicked.connect(self.close)
        bottom.addWidget(self.btn_go)
        bottom.addWidget(self.btn_close)
        root.addLayout(bottom)

        if mode == "export":
            self._fill_export()
        self._update_count()

    # ------------------------------------------------------------ 表格
    def _item(self, text: str, check: Optional[bool] = None, enabled: bool = True) -> QTableWidgetItem:
        it = QTableWidgetItem(text)
        flags = Qt.ItemFlag.ItemIsSelectable
        if enabled:
            flags |= Qt.ItemFlag.ItemIsEnabled
        if check is not None:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
            it.setCheckState(Qt.CheckState.Checked if check else Qt.CheckState.Unchecked)
        it.setFlags(flags)
        return it

    def _fill_export(self) -> None:
        self.tbl.blockSignals(True)
        self.tbl.setRowCount(0)
        for k, v in self._glossary.items():
            r = self.tbl.rowCount()
            self.tbl.insertRow(r)
            builtin = MANUFACTURING_GLOSSARY.get(k) == v
            self.tbl.setItem(r, 0, self._item(k + (_z("（內建）", " (built-in)") if builtin else ""), check=not builtin))
            self.tbl.item(r, 0).setData(Qt.ItemDataRole.UserRole, k)
            self.tbl.setItem(r, 1, self._item(v))
        self.tbl.blockSignals(False)

    def load_rows(self, items: List[Tuple[str, str]]) -> None:
        self.rows = team_pack.plan_import(self._glossary, items)
        self.tbl.blockSignals(True)
        self.tbl.setRowCount(0)
        for row in self.rows:
            r = self.tbl.rowCount()
            self.tbl.insertRow(r)
            new = row.status == "new"
            self.tbl.setItem(r, 0, self._item(row.term, check=new, enabled=new))
            self.tbl.item(r, 0).setData(Qt.ItemDataRole.UserRole, row.term)
            self.tbl.setItem(r, 1, self._item(row.value, enabled=new))
            st = _z(f"你已經有：{row.own}（保留你的）", f"You have: {row.own} (yours is kept)") if row.status == "mine" \
                else i18n.t(STATUS_TEXT[row.status])
            self.tbl.setItem(r, 2, self._item(st, enabled=new))
            self.tbl.item(r, 2).setData(Qt.ItemDataRole.UserRole + 1, True)
        self.tbl.blockSignals(False)
        self._update_count()

    def checked_items(self) -> List[Tuple[str, str]]:
        out = []
        for r in range(self.tbl.rowCount()):
            it = self.tbl.item(r, 0)
            if it is not None and it.checkState() == Qt.CheckState.Checked and it.flags() & Qt.ItemFlag.ItemIsEnabled:
                out.append((str(it.data(Qt.ItemDataRole.UserRole)), self.tbl.item(r, 1).text()))
        return out

    def _tick_all(self, on: bool) -> None:
        self.tbl.blockSignals(True)
        for r in range(self.tbl.rowCount()):
            it = self.tbl.item(r, 0)
            if it is not None and it.flags() & Qt.ItemFlag.ItemIsEnabled:
                it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.tbl.blockSignals(False)
        self._update_count()

    def _update_count(self) -> None:
        n = len(self.checked_items())
        self.btn_go.setEnabled(n > 0)
        if self.mode == "export":
            self.lbl.setText(_z(f"勾了 {n} 個詞。", f"{n} terms ticked."))
        elif self.rows:
            mine = sum(1 for r in self.rows if r.status != "new")
            self.lbl.setText(_z(f"檔案裡有 {len(self.rows)} 個詞：勾了 {n} 個新的；{mine} 個你已經有了（保留你的寫法）。",
                                f"{len(self.rows)} terms in the file: {n} new ticked; {mine} you already have (your wording is kept)."))
        else:
            self.lbl.setText("")

    # ------------------------------------------------------------ 動作
    def _pick_with_dialog(self, save: bool, suggested: str) -> str:
        if save:
            path, _f = QFileDialog.getSaveFileName(self, i18n.t("存成團隊詞彙包"), suggested, i18n.t(TERMS_FILTER))
        else:
            path, _f = QFileDialog.getOpenFileName(self, i18n.t("選擇同事給的詞彙檔"), "", i18n.t(TERMS_OPEN_FILTER))
        return path or ""

    def _save(self) -> str:
        items = self.checked_items()
        if not items:
            return ""
        path = self._pick(True, team_pack.default_terms_name())
        if not path:
            return ""
        p = Path(path)
        if p.suffix.lower() not in (".csv", team_pack.TERMS_EXT):
            p = p.with_name(p.name + team_pack.TERMS_EXT)
        try:
            n = team_pack.write_terms(p, items)
        except OSError:
            self.lbl.setText(_z("存不進去（資料夾可能是唯讀的）。", "Could not save (the folder may be read-only)."))
            return ""
        self.saved_path = str(p)
        self.lbl.setText(_z(f"已存 {n} 個詞：{p}", f"Saved {n} terms: {p}"))
        return str(p)

    def _open_file(self) -> None:
        path = self._pick(False, "")
        if path:
            self.load_path(path)

    def load_path(self, path: str) -> bool:
        try:
            items = team_pack.read_terms(Path(path))
        except team_pack.TeamPackError as exc:
            self.rows = []
            self.tbl.setRowCount(0)
            self.lbl.setText(i18n.t(str(exc)))
            self.btn_go.setEnabled(False)
            return False
        self.load_rows(items)
        _log.info("Team terms file read: %d terms, %d new", len(self.rows), sum(1 for r in self.rows if r.status == "new"))
        return True

    def _add(self) -> int:
        items = self.checked_items()
        if not items or self._on_add is None:
            return 0
        n = self._on_add(items)
        self.added += n
        for t, v in items:
            self._glossary.setdefault(t, v)
        self.load_rows([(r.term, r.value) for r in self.rows])
        self.lbl.setText(_z(f"加了 {n} 個詞到詞彙表最後面（按設定的「確定」才會存）。",
                            f"Added {n} terms to the end of the glossary (saved when you press OK in Settings)."))
        return n

    def dragEnterEvent(self, e) -> None:  # noqa: N802
        if self.mode == "import" and e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:  # noqa: N802
        urls = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if urls:
            self.load_path(urls[0])
            e.acceptProposedAction()


class MoveDialog(QDialog):
    """🚚 搬到新電腦：匯出（這台）／匯入（新電腦）。"""

    def __init__(
        self,
        places: Callable[[], team_pack.Places],
        can_import: Callable[[], str],
        after_import: Callable[[dict], None],
        stylesheet: str = "",
        parent: Optional[QWidget] = None,
        pick_path: Optional[Callable[[bool, str], str]] = None,
        confirm: Optional[Callable[[str], bool]] = None,
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # U35
        self._places = places
        self._can_import = can_import
        self._after_import = after_import
        self._pick = pick_path or self._pick_with_dialog
        self._confirm = confirm or self._confirm_with_box
        self.setWindowTitle("搬到新電腦")
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self.resize(560, 360)
        root = QVBoxLayout(self)
        a = QLabel("【這台】把設定（含專業詞彙表）、糾正記憶、生詞本存成一個搬家包，用隨身碟或雲端硬碟帶到新電腦。\n"
                   "不包含：API 金鑰（加密過，只有這台解得開，到新電腦要重填）、逐字稿與會議紀錄（要搬請自己複製資料夾）。")
        a.setWordWrap(True)
        root.addWidget(a)
        self.btn_export = QPushButton("📦 匯出搬家包…")
        self.btn_export.setObjectName("moveExport")
        self.btn_export.clicked.connect(self.do_export)
        root.addWidget(self.btn_export, 0, Qt.AlignmentFlag.AlignLeft)
        b = QLabel("【新電腦】選擇搬家包匯入。音訊裝置、視窗位置、顯示卡這些這台才有意義的設定保留新電腦的；"
                   "糾正記憶與生詞本是合併，新電腦已經有的不改。匯入前會先把新電腦原本的檔案備份起來。")
        b.setWordWrap(True)
        root.addWidget(b)
        self.btn_import = QPushButton("📥 匯入搬家包…")
        self.btn_import.setObjectName("moveImport")
        self.btn_import.clicked.connect(self.do_import)
        root.addWidget(self.btn_import, 0, Qt.AlignmentFlag.AlignLeft)
        self.lbl = QLabel("")
        self.lbl.setWordWrap(True)
        self.lbl.setProperty("i18n_skip", True)
        self.lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.lbl)
        root.addStretch()
        row = QHBoxLayout()
        row.addStretch()
        close = QPushButton("關閉")
        close.clicked.connect(self.close)
        row.addWidget(close)
        root.addLayout(row)

    def _pick_with_dialog(self, save: bool, suggested: str) -> str:
        if save:
            path, _f = QFileDialog.getSaveFileName(self, i18n.t("存成搬家包"), suggested, i18n.t(MOVE_FILTER))
        else:
            path, _f = QFileDialog.getOpenFileName(self, i18n.t("選擇搬家包"), "", i18n.t(MOVE_FILTER))
        return path or ""

    def _confirm_with_box(self, text: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, i18n.t("匯入搬家包？"), text,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def do_export(self) -> str:
        path = self._pick(True, team_pack.default_move_name())
        if not path:
            return ""
        p = Path(path)
        if p.suffix.lower() != team_pack.MOVE_EXT:
            p = p.with_name(p.name + team_pack.MOVE_EXT)
        try:
            pack = team_pack.export_move(p, self._places())
        except team_pack.TeamPackError as exc:
            self.lbl.setText(i18n.t(str(exc)))
            return ""
        except OSError:
            self.lbl.setText(_z("存不進去（資料夾可能是唯讀的）。", "Could not save (the folder may be read-only)."))
            return ""
        s = pack.summary()
        keys = _z(f"API 金鑰 {s['keys_removed']} 個沒有放進去，到新電腦要重填。", f"{s['keys_removed']} API key(s) left out: enter them again on the new PC.") \
            if s["keys_removed"] else ""
        self.lbl.setText(_z(f"已存：{p}\n專業詞彙 {s['glossary']} 個、糾正記憶 {s['learned']} 筆、生詞 {s['vocab']} 個。",
                            f"Saved: {p}\n{s['glossary']} glossary terms, {s['learned']} learned fixes, {s['vocab']} vocabulary words.")
                         + ("\n" + keys if keys else ""))
        return str(p)

    def do_import(self) -> bool:
        why = self._can_import()
        if why:
            self.lbl.setText(i18n.t(why))
            return False
        path = self._pick(False, "")
        if not path:
            return False
        try:
            pack = team_pack.read_move(Path(path))
        except team_pack.TeamPackError as exc:
            self.lbl.setText(i18n.t(str(exc)))
            return False
        s = pack.summary()
        made = str(pack.manifest.get("created") or "?")
        text = _z(f"搬家包（{made}，EI {pack.manifest.get('app_version', '?')}）：專業詞彙 {s['glossary']} 個、"
                  f"糾正記憶 {s['learned']} 筆、生詞 {s['vocab']} 個。\n\n"
                  "這台的設定會換成搬家包的（音訊裝置、視窗位置、顯示卡、API 金鑰保留這台的）；"
                  "糾正記憶與生詞本合併。這台原本的檔案會先備份。要匯入嗎？",
                  f"Move pack ({made}, EI {pack.manifest.get('app_version', '?')}): {s['glossary']} glossary terms, "
                  f"{s['learned']} learned fixes, {s['vocab']} vocabulary words.\n\n"
                  "This PC's settings will be replaced by the pack's (audio devices, window positions, graphics card and API keys stay as they are here); "
                  "learned fixes and the vocabulary book are merged. This PC's files are backed up first. Import?")
        if not self._confirm(text):
            self.lbl.setText(_z("沒有匯入。", "Not imported."))
            return False
        try:
            result = team_pack.apply_move(pack, self._places())
        except OSError:
            self.lbl.setText(_z("寫不進去，沒有匯入完成（原本的檔案在備份資料夾）。", "Could not write the files; import not finished (your files are in the backup folder)."))
            return False
        self._after_import(result)
        keys = _z("到 ⚙ 設定重填 API 金鑰（如果有用雲端服務）。", "Enter your API keys again in ⚙ Settings (if you use cloud services).") \
            if s["keys_removed"] else ""
        bk = _z(f"\n這台原本的檔案備份在：{result['backup']}", f"\nThis PC's previous files are backed up in: {result['backup']}") if result.get("backup") else ""
        self.lbl.setText(_z(f"匯入好了：設定已套用，糾正記憶加了 {result['learned_added']} 筆、生詞加了 {result['vocab_added']} 個。",
                            f"Imported: settings applied, {result['learned_added']} learned fixes and {result['vocab_added']} vocabulary words added.")
                         + (" " + keys if keys else "") + bk)
        return True
