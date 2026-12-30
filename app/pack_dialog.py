"""v3.58 會後紀錄包的結果視窗：可以直接貼的文字、開 Word、把交代給我的事加進行事曆。

不是 modal（`show`，不 `exec`）；做檔案在背景（逐字稿中心呼叫 `ui_async.run_off_ui`）。
這裡不寄信、不貼上、不開別的程式：複製到剪貼簿、用預設程式打開檔案，都是使用者按的。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import i18n, window_memory
from .meeting_pack import PackFiles, status_text


def _open_default(path: Path) -> None:
    os.startfile(str(path))  # noqa: S606  使用者按的：用預設程式打開（Word、行事曆）


class PackResultDialog(QDialog):
    def __init__(self, files: PackFiles, *, stylesheet: str = "", parent: Optional[QWidget] = None,
                 open_file: Optional[Callable[[Path], None]] = None,
                 open_folder: Optional[Callable[[Path], None]] = None,
                 clipboard: Optional[Callable[[str], None]] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)  # U35
        self.setObjectName("packResult")
        self.setWindowTitle(i18n.t("會後紀錄包"))
        self.resize(640, 560)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self._open_file = open_file or _open_default
        self._open_folder = open_folder or (lambda p: subprocess.Popen(["explorer", "/select,", str(p)]))
        self._clipboard = clipboard or (lambda text: QApplication.clipboard().setText(text))
        self.files = files
        zh = i18n.language().startswith("zh")

        lay = QVBoxLayout(self)
        self.lbl_status = QLabel()
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)
        lay.addWidget(QLabel("可以直接貼到 Email 或 Teams 聊天的文字（逐字稿在 Word 檔裡）："))
        self.txt = QPlainTextEdit()
        self.txt.setObjectName("packText")
        self.txt.setProperty("i18n_skip", True)  # 會議內容，不是介面文字
        self.txt.setReadOnly(True)
        lay.addWidget(self.txt, 1)
        self.lbl_done = QLabel("")
        lay.addWidget(self.lbl_done)

        row = QHBoxLayout()
        self.btn_copy = QPushButton("📋 複製文字")
        self.btn_word = QPushButton("📄 開啟 Word")
        self.btn_ics = QPushButton("📅 加進行事曆")
        self.btn_folder = QPushButton("開啟資料夾")
        self.btn_close = QPushButton("關閉")
        for b in (self.btn_copy, self.btn_word, self.btn_ics):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.btn_folder)
        row.addWidget(self.btn_close)
        lay.addLayout(row)

        self.btn_copy.clicked.connect(self.copy_text)
        self.btn_word.clicked.connect(lambda: self._open_file(self.files.docx))
        self.btn_ics.clicked.connect(self.add_calendar)
        self.btn_folder.clicked.connect(lambda: self._open_folder(self.files.docx))
        self.btn_close.clicked.connect(self.close)
        self.set_files(files, zh)

    def set_files(self, files: PackFiles, zh: Optional[bool] = None) -> None:
        """同一場再做一次：更新內容（視窗留著）。"""
        if zh is None:
            zh = i18n.language().startswith("zh")
        self.files = files
        self.lbl_status.setText(status_text(files, zh))
        self.txt.setPlainText(files.text)
        n = len(files.pack.calendar_todos)
        self.btn_ics.setEnabled(files.ics is not None)
        self.btn_ics.setText(i18n.pick(f"📅 加進行事曆（{n} 件）", f"📅 Add to calendar ({n})") if n else i18n.t("📅 加進行事曆"))
        self.btn_ics.setToolTip(i18n.pick("交代給你、有講期限的事；沒期限的只列在 Word 和上面的文字裡",
                                          "Things assigned to you that have a date; the rest are only listed in the Word file and the text"))
        self.lbl_done.setText("")

    def copy_text(self) -> None:
        self._clipboard(self.files.text)
        self.lbl_done.setText(i18n.pick("已複製，可以貼到 Email 或 Teams 聊天", "Copied: paste it into an email or a Teams chat"))

    def add_calendar(self) -> None:
        if self.files.ics is not None:
            self._open_file(self.files.ics)
            self.lbl_done.setText(i18n.pick("已用行事曆程式打開，按它的「儲存」或「加入」才會加進去",
                                            "Opened in your calendar app: press its Save or Add to keep the items"))
