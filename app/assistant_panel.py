"""v3.17 會議助理視窗：顯示會議中整理出的重點與待辦，一鍵複製到 Teams／Email。"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QMimeData, QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QTextBrowser,
                               QVBoxLayout, QWidget)

from . import window_memory
from . import meeting_assistant as ma
from .i18n_qt import put as i18n_put
from . import meeting_summary as ms

INTRO = ("會議進行中，用你已設定的 AI（本機 LM Studio／Ollama，或雲端 API）每隔一陣子整理重點與待辦。"
         "只整理這場會議，不會自動寄出任何東西。")


def cloud_confirm_text(ep: ms.SummaryEndpoint) -> str:
    return (f"會議助理會在這場會議中，每隔一陣子把新的逐字稿傳送到雲端服務整理重點：\n{ep.label}\n\n"
            "會議內容會離開這台電腦，並依該服務的條款處理。這場會議要開啟嗎？\n（每場會議都會再問一次）")


class _Relay(QObject):
    changed = Signal()


class AssistantPanel(QDialog):
    def __init__(self, assistant: ma.LiveAssistant, zh: Callable[[], bool], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self._a = assistant
        self._zh = zh
        self.setWindowTitle("會議助理 — 重點與待辦")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.resize(460, 520)
        self.relay = _Relay()
        self.relay.changed.connect(self.refresh, Qt.ConnectionType.QueuedConnection)

        lay = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        intro.setStyleSheet("color: gray;")
        lay.addWidget(intro)
        self.chk_on = QCheckBox("會議中自動整理")
        self.chk_on.setObjectName("assistantEnable")
        lay.addWidget(self.chk_on)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("assistantStatus")
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)
        self.view = QTextBrowser()
        self.view.setObjectName("assistantNotes")
        self.view.setOpenLinks(False)
        lay.addWidget(self.view, 1)

        row = QHBoxLayout()
        self.btn_now = QPushButton("立即整理")
        self.btn_now.setToolTip("把還沒整理的句子馬上整理一次")
        self.btn_teams = QPushButton("複製到 Teams")
        self.btn_teams.setToolTip("複製成有標題和項目符號的格式，到 Teams 聊天或 Outlook 直接貼上")
        self.btn_email = QPushButton("寄 Email…")
        self.btn_email.setToolTip("開啟郵件程式的新郵件（主旨與內容已填好），不會自動寄出")
        self.btn_text = QPushButton("複製純文字")
        for b, name in ((self.btn_now, "assistantNow"), (self.btn_teams, "assistantTeams"), (self.btn_email, "assistantEmail"),
                        (self.btn_text, "assistantText")):
            b.setObjectName(name)
            row.addWidget(b)
        lay.addLayout(row)

        self.chk_on.toggled.connect(self._toggle)
        self.btn_now.clicked.connect(self._a.update_now)
        self.btn_teams.clicked.connect(self.copy_rich)
        self.btn_text.clicked.connect(self.copy_plain)
        self.btn_email.clicked.connect(self.open_email)
        self.open_url = QDesktopServices.openUrl  # 測試可換掉
        self.refresh()

    # ------------------------------------------------------------------
    def notify_changed(self) -> None:
        """LiveAssistant 的回呼（可能在背景執行緒）→ 轉回主執行緒更新畫面。"""
        self.relay.changed.emit()

    def _toggle(self, on: bool) -> None:
        if on == self._a.enabled:
            return
        problem = self._a.enable(on)  # 找 LLM 要查模型清單：在背景（LiveAssistant run_blocking），畫面不卡
        if problem:
            self.chk_on.blockSignals(True)
            self.chk_on.setChecked(False)
            self.chk_on.blockSignals(False)
        self.refresh()

    def refresh(self) -> None:
        zh = self._zh()
        a = self._a
        if self.chk_on.isChecked() != a.enabled:
            self.chk_on.blockSignals(True)
            self.chk_on.setChecked(a.enabled)
            self.chk_on.blockSignals(False)
        waiting = len(a.pending)
        extra = f"（{waiting} 句等待整理）" if a.enabled and waiting and not a.busy else ""
        i18n_put(self.lbl_status, (a.status or ("勾選上面開始整理" if not a.enabled else "")) + extra)
        if a.notes.empty():
            self.view.setHtml("<p style='color:gray'>" + ("還沒有內容。會議中累積幾句話後會自動整理；也可以按「立即整理」。"
                                                       if a.enabled else "還沒有內容。") + "</p>")
        else:
            self.view.setHtml(ma.as_html(a.notes, zh))
        has = not a.notes.empty()
        for b in (self.btn_teams, self.btn_email, self.btn_text):
            b.setEnabled(has)
        self.btn_now.setEnabled(a.enabled and not a.busy and bool(a.pending))

    def copy_rich(self) -> None:
        zh = self._zh()
        mime = QMimeData()
        mime.setHtml(ma.as_html(self._a.notes, zh))
        mime.setText(ma.as_plain(self._a.notes, zh))
        QApplication.clipboard().setMimeData(mime)
        i18n_put(self.lbl_status, "已複製，到 Teams 或 Outlook 按 Ctrl+V 貼上")

    def copy_plain(self) -> None:
        QApplication.clipboard().setText(ma.as_plain(self._a.notes, self._zh()))
        i18n_put(self.lbl_status, "已複製純文字")

    def open_email(self) -> None:
        zh = self._zh()
        body = ma.as_plain(self._a.notes, zh)
        url, complete = ma.mailto_url(ma.email_subject(zh), body)
        if not complete:
            self.copy_rich()
            i18n_put(self.lbl_status, "內容太長放不進郵件連結：已複製，在新郵件裡按 Ctrl+V 貼上")
        if not self.open_url(QUrl(url)):
            self.copy_rich()
            i18n_put(self.lbl_status, "找不到預設的郵件程式：內容已複製，請貼到郵件裡")


def ask_cloud(parent: Optional[QWidget], ep: ms.SummaryEndpoint) -> bool:
    box = QMessageBox(QMessageBox.Icon.Question, "傳送到雲端？", cloud_confirm_text(ep),
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, parent)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    ok = box.exec() == QMessageBox.StandardButton.Yes
    box.deleteLater()
    return ok
