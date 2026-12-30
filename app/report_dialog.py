"""App 內「回報問題／建議」視窗。

- 類型、標題、描述（附範本提示）、聯絡方式（選填）
- 附件：擷取字幕視窗畫面、加入圖片檔
- 勾選附上：診斷資訊、最近的 log（皆經 feedback.sanitize_text 遮蔽）；送出前可預覽
- 送出：開啟 GitHub Issue（預填內容；有附件時同時存回報包供拖曳上傳）、另存回報包 .zip
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtQuick import QQuickWindow
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import window_memory
from . import feedback, i18n, ui_async
from .config import APP_VERSION, PROJECT_REPO, AppConfig
from .diagnostics import get_logger

_log = get_logger("tlt.report")

_DESC_HINT = (
    "請描述：\n"
    "1. 發生了什麼事（或想要什麼功能）\n"
    "2. 你原本預期應該怎樣\n"
    "3. 怎麼做會出現（重現步驟）\n"
    "4. 發生時間（大約幾點幾分，方便對照 log）"
)


def _find_overlay_window() -> Optional[QQuickWindow]:
    for w in QGuiApplication.topLevelWindows():
        if isinstance(w, QQuickWindow) and w.isVisible():
            return w
    return None


class ReportDialog(QDialog):
    def __init__(
        self,
        cfg: AppConfig,
        stylesheet: str = "",
        backend_label: str = "",
        parent: Optional[QWidget] = None,
        grab_overlay: Optional[Callable[[], object]] = None,
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self._cfg = cfg
        self._backend_label = backend_label
        self._grab_overlay = grab_overlay
        self._images: List[Tuple[str, bytes]] = []
        self._diag_cache: Optional[str] = None
        self.setWindowTitle("回報問題 / 建議")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self.resize(680, 640)

        root = QVBoxLayout(self)
        intro = QLabel(
            "謝謝你的回報！描述越具體越容易修正。自動附上的診斷資訊與 log 已遮蔽個人資料"
            "（金鑰、Email、使用者與電腦名稱、路徑、視窗標題、講話內容），可按「預覽」確認。"
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        form = QFormLayout()
        self.cmb_type = QComboBox()
        for key, label in feedback.REPORT_TYPES:
            self.cmb_type.addItem(label, key)
        self.txt_title = QLineEdit()
        self.txt_title.setPlaceholderText("一句話說明，例如：電影模式翻譯停止")
        self.txt_desc = QPlainTextEdit()
        self.txt_desc.setPlaceholderText(_DESC_HINT)
        self.txt_desc.setMinimumHeight(150)
        self.txt_contact = QLineEdit()
        self.txt_contact.setPlaceholderText("選填：GitHub 帳號或 Email（送到 GitHub 的話，任何人都看得到）")
        form.addRow("類型：", self.cmb_type)
        form.addRow("標題：", self.txt_title)
        form.addRow("描述：", self.txt_desc)
        form.addRow("聯絡方式：", self.txt_contact)
        root.addLayout(form)

        att_row = QHBoxLayout()
        self.btn_grab = QPushButton("📷 擷取字幕視窗")
        self.btn_add_img = QPushButton("📎 加入圖片…")
        self.btn_rm_img = QPushButton("移除選取")
        att_row.addWidget(QLabel("附件："))
        att_row.addWidget(self.btn_grab)
        att_row.addWidget(self.btn_add_img)
        att_row.addWidget(self.btn_rm_img)
        att_row.addStretch()
        root.addLayout(att_row)
        self.lst_images = QListWidget()
        self.lst_images.setMaximumHeight(72)
        root.addWidget(self.lst_images)

        self.chk_diag = QCheckBox("附上診斷資訊（版本、作業系統、硬體、主要設定）")
        self.chk_diag.setChecked(True)
        self.chk_logs = QCheckBox("附上最近的 log（已遮蔽個人資料，協助找出原因）")
        self.chk_logs.setChecked(True)
        root.addWidget(self.chk_diag)
        root.addWidget(self.chk_logs)

        btns = QHBoxLayout()
        self.btn_preview = QPushButton("👁 預覽內容")
        self.btn_github = QPushButton("🐙 在 GitHub 送出")
        self.btn_zip = QPushButton("💾 另存回報包 (.zip)")
        self.btn_close = QPushButton("關閉")
        self.btn_github.setVisible(bool(PROJECT_REPO))
        self.btn_github.setToolTip(
            "開啟 GitHub 新增 Issue 頁面並預填內容（需 GitHub 帳號）。\n有附件時會同時存一份回報包，把截圖拖進 GitHub 頁面即可。\n"
            "GitHub 上的回報是公開的，任何人都看得到。"
        )
        self.btn_zip.setToolTip("把回報內容、遮蔽後的 log 與截圖存成一個 .zip，可以拖進 GitHub 的回報頁面。")
        # v3.24.1：在按鈕上方說清楚會發生什麼事（v4.0.3 起回報是公開的，不再是「打不開頁面怎麼辦」）
        self.lbl_github_hint = QLabel("💡 「在 GitHub 送出」會打開回報頁面（需要 GitHub 帳號），內容任何人都看得到，送出前請先按「預覽內容」看過。"
                                      "要附紀錄或截圖，把回報包 .zip 拖進那個頁面。")
        self.lbl_github_hint.setWordWrap(True)
        self.lbl_github_hint.setStyleSheet("color: #9aa4b2; font-size: 12px;")
        self.lbl_github_hint.setVisible(bool(PROJECT_REPO))
        root.addWidget(self.lbl_github_hint)
        btns.addWidget(self.btn_preview)
        btns.addStretch()
        btns.addWidget(self.btn_github)
        btns.addWidget(self.btn_zip)
        btns.addWidget(self.btn_close)
        root.addLayout(btns)

        self.btn_grab.clicked.connect(self._grab_window)
        self.btn_add_img.clicked.connect(self._add_images)
        self.btn_rm_img.clicked.connect(self._remove_image)
        self.btn_preview.clicked.connect(self._preview)
        self.btn_github.clicked.connect(self._send_github)
        self.btn_zip.clicked.connect(self._save_zip)
        self.btn_close.clicked.connect(self.reject)

    # ------------------------------------------------------------------ 附件
    def _refresh_list(self) -> None:
        self.lst_images.clear()
        for name, data in self._images:
            self.lst_images.addItem(f"{name}（{len(data) // 1024} KB）")

    def _grab_window(self) -> None:
        img = None
        try:
            if self._grab_overlay is not None:
                img = self._grab_overlay()
            else:
                w = _find_overlay_window()
                img = w.grabWindow() if w is not None else None
        except Exception as exc:
            _log.warning("Overlay grab failed: %s", exc)
        if img is None or img.isNull():
            QMessageBox.information(self, "擷取畫面", "找不到可擷取的字幕視窗（視窗可能已隱藏）。")
            return
        self._images.append((f"subtitle_window_{len(self._images) + 1}.png", feedback.png_bytes(img)))
        self._refresh_list()

    def _add_images(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, i18n.t("選擇圖片"), "", i18n.t("圖片") + " (*.png *.jpg *.jpeg *.bmp *.gif *.webp)")
        for p in paths:
            try:
                name, data = feedback.image_bytes_from_file(p)
                if len(data) > 15 * 1024 * 1024:
                    QMessageBox.warning(self, "圖片過大", f"{name} 超過 15 MB，已略過。")
                    continue
                self._images.append((name, data))
            except OSError as exc:
                QMessageBox.warning(self, "無法讀取圖片", str(exc))
        self._refresh_list()

    def _remove_image(self) -> None:
        row = self.lst_images.currentRow()
        if 0 <= row < len(self._images):
            del self._images[row]
            self._refresh_list()

    # ------------------------------------------------------------------ 內容
    def _diagnostics(self) -> str:
        if not self.chk_diag.isChecked():
            return ""
        if self._diag_cache is None:  # v3.18：收集診斷資訊（讀 log、偵測硬體）在背景
            cfg, label = self._cfg, self._backend_label
            self._diag_cache = ui_async.run_off_ui(lambda: feedback.build_diagnostics(cfg, label), name="diagnostics")
        return self._diag_cache

    def _logs(self) -> dict:
        return feedback.collect_logs() if self.chk_logs.isChecked() else {}

    def _validate(self) -> bool:
        if not self.txt_title.text().strip() and not self.txt_desc.toPlainText().strip():
            QMessageBox.information(self, "回報問題", "請至少填寫標題或描述。")
            self.txt_title.setFocus()
            return False
        return True

    def _markdown(self, full_logs: bool) -> str:
        return feedback.build_report_markdown(
            kind=self.cmb_type.currentData(),
            title=self.txt_title.text(),
            description=self.txt_desc.toPlainText(),
            contact=self.txt_contact.text(),
            diagnostics=self._diagnostics(),
            logs=self._logs(),
            attachments=[n for n, _ in self._images],
            full_logs=full_logs,
        )

    def _extra(self) -> dict:
        return feedback.trial_extra(self._cfg) if self.chk_logs.isChecked() else {}  # v3.70 使用摘要（只有數字）

    def _preview_text(self) -> str:
        """v4.0.3（#114）：回報包裡的每一個檔都要看得到（以前漏了 trial_summary.json）。"""
        return feedback.preview_text(self._markdown(full_logs=True), self._logs(), [n for n, _ in self._images], self._extra())

    def _preview(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("預覽將送出的內容")
        dlg.resize(760, 620)
        lay = QVBoxLayout(dlg)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(self._preview_text())
        lay.addWidget(view)
        b = QPushButton("關閉")
        b.clicked.connect(dlg.accept)
        lay.addWidget(b, alignment=Qt.AlignmentFlag.AlignRight)
        dlg.exec()

    # ------------------------------------------------------------------ 送出
    def _write_zip(self, dst: Path) -> Path:
        return feedback.write_bundle(dst, self._markdown(full_logs=True), self._logs(), self._images, extra=self._extra())

    def _save_zip(self) -> None:
        if not self._validate():
            return
        dst, _ = QFileDialog.getSaveFileName(self, i18n.t("另存回報包"), str(feedback.default_bundle_path()), i18n.t("回報包") + " (*.zip)")
        if not dst:
            return
        try:
            path = self._write_zip(Path(dst).with_suffix(".zip"))
        except OSError as exc:
            QMessageBox.warning(self, "無法儲存", str(exc))
            return
        _log.info("Report bundle saved (%d images)", len(self._images))
        subprocess.Popen(["explorer", "/select,", str(path)])
        QMessageBox.information(self, "已儲存回報包", f"已儲存：\n{path}\n\n" + feedback.HOW_TO_SEND)
        self.accept()

    def _send_github(self) -> None:
        if not self._validate():
            return
        kind = self.cmb_type.currentData()
        title = f"[{feedback.type_label(kind)}] {self.txt_title.text().strip() or i18n.pick('（未填標題）', '(no title)')} (v{APP_VERSION})"
        body = self._markdown(full_logs=False)
        if self._images:
            body += "\n> " + i18n.pick("截圖在回報包 .zip 的 screenshots 資料夾，請直接拖曳到此頁面上傳。", "The screenshots are in the screenshots folder of the report .zip; drag them into this page.") + "\n"
        url = feedback.issue_url(title, body)
        if not url:
            return
        if self._images or self.chk_logs.isChecked():
            try:
                path = self._write_zip(feedback.default_bundle_path())
                subprocess.Popen(["explorer", "/select,", str(path)])
            except OSError as exc:
                _log.warning("Report bundle for GitHub failed: %s", exc)
        QDesktopServices.openUrl(QUrl(url))
        _log.info("Opened GitHub issue form (%d images)", len(self._images))
        self.accept()
