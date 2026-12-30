"""v3.75 一鍵更新視窗：說明 → 下載（可取消、可續傳）→ 核對 → 安裝並重新開啟。一般視窗、不阻塞（#70）；下載在背景執行緒。"""
from __future__ import annotations

import threading
from typing import Callable, Optional

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from . import i18n, self_update, window_memory
from . import signed_update as su
from .config import APP_VERSION
from .diagnostics import get_logger

_log = get_logger("tlt.update")


class UpdateDialog(QDialog):
    _progress = Signal(int, int)
    _finished = Signal(object, object)  # (鎖住並核對過的安裝檔或 None, 例外或 None)
    _exited = Signal(int)
    installFailed = Signal()  # 安裝程式沒做完就停了，程式繼續用

    def __init__(self, manifest: su.Manifest, blocked: Callable[[], bool], stylesheet: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)  # U35
        self._m = manifest
        self._blocked = blocked  # 監聽中、影片字幕製作中、還開著別的視窗（設定改到一半）→ 不安裝
        self._cancel = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.installing = False  # 安裝程式已經啟動，隨時會關掉我們
        self._act: Callable[[], None] = self.start_download
        self.setWindowTitle(i18n.t("更新到新版本"))
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self.resize(480, 210)
        root = QVBoxLayout(self)
        self.lbl = QLabel()
        self.lbl.setObjectName("updateText")
        self.lbl.setWordWrap(True)
        self.lbl.setTextFormat(Qt.TextFormat.PlainText)
        root.addWidget(self.lbl)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.hide()
        root.addWidget(self.bar)
        root.addStretch()
        row = QHBoxLayout()
        self.btn_page = QPushButton(i18n.t("開啟下載頁面"))
        self.btn_page.setObjectName("updatePage")
        self.btn_page.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self_update.PAGE_URL)))
        row.addWidget(self.btn_page)
        row.addStretch()
        self.btn_later = QPushButton()
        self.btn_later.setObjectName("updateLater")
        self.btn_later.clicked.connect(self.close)
        row.addWidget(self.btn_later)
        self.btn_go = QPushButton()
        self.btn_go.setObjectName("updateGo")
        self.btn_go.clicked.connect(lambda: self._act())
        row.addWidget(self.btn_go)
        root.addLayout(row)
        self._progress.connect(self._on_progress)
        self._finished.connect(self._on_finished)
        self._exited.connect(self._on_installer_exit)
        self._show(i18n.t("有新版本 v{new}，目前是 v{cur}。要下載 {mb} MB，裝好後程式會自動重新開啟。你的設定和紀錄都會保留。").format(
            new=manifest.version, cur=APP_VERSION, mb=self._mb(manifest.size)), "下載並更新", self.start_download)

    @staticmethod
    def _mb(n: int) -> int:
        return max(1, round(n / 1_000_000))

    def _show(self, text: str, go: str = "", act: Optional[Callable[[], None]] = None, later: str = "以後再說") -> None:
        self.lbl.setText(text)
        self.btn_go.setVisible(bool(go))
        if go and act:
            self.btn_go.setText(i18n.t(go))
            self._act = act
        self.btn_later.setVisible(bool(later))
        if later:
            self.btn_later.setText(i18n.t(later))

    def manifest_version(self) -> str:
        return self._m.version

    def busy(self) -> bool:
        return self.installing or (self._thread is not None and self._thread.is_alive())

    def start_download(self) -> None:
        if self.busy():
            return
        need = self_update.short_of_space(self._m)
        if need:
            self._show(i18n.t("磁碟空間不夠，需要約 {gb} GB。請清出空間後再試一次。").format(gb=f"{need / 1000:.1f}"), "再試一次", self.start_download)
            return
        cancel = self._cancel = threading.Event()  # 每次下載各用一個：取消後馬上再按也不會互相影響
        self.bar.show()
        self._on_progress(0, self._m.size)
        self._show(self.lbl.text(), later="取消下載")

        def job() -> None:
            try:
                last = [-1]

                def prog(a: int, b: int) -> None:
                    if a * 200 // b != last[0]:
                        last[0] = a * 200 // b
                        self._progress.emit(a, b)

                self._finished.emit(self_update.prepare(self_update.download(self._m, prog, cancel), self._m, cancel), None)
            except Exception as exc:  # noqa: BLE001 — 交給畫面說明
                self._finished.emit(None, exc)

        self._thread = threading.Thread(target=job, name="UpdateDownload", daemon=True)
        self._thread.start()

    def _on_progress(self, done: int, total: int) -> None:
        self.bar.setValue(done * 1000 // max(1, total))
        self.lbl.setText(i18n.t("正在下載… {done} / {total} MB").format(done=round(done / 1_000_000), total=self._mb(total)))

    def _on_finished(self, locked, exc) -> None:
        if self._thread is not None:
            self._thread.join(5)
        self.bar.hide()
        if locked is not None and self._cancel.is_set():  # 最後一塊收完才按取消：一樣不裝
            locked.close()
            exc = su.UpdateCancelled()
        if exc is None:
            self._install(locked)
        elif isinstance(exc, su.UpdateCancelled):
            self._show(i18n.t("下載已取消。"), "繼續下載", self.start_download)
        elif isinstance(exc, su.UpdateRejected):
            _log.warning("Update file rejected: %s", exc)
            self._show(i18n.t("這個檔案沒有通過安全檢查，已經刪除，沒有安裝。"), "再試一次", self.start_download)
        elif isinstance(exc, su.UpdateBusy):
            _log.info("Update file in use: %s", exc)
            self._show(i18n.t("安裝檔正被其他程式使用，可能是防毒軟體在掃描。請等一下再按「再試一次」，不用重新下載。"), "再試一次", self.start_download)
        elif isinstance(exc, (su.InstallerGone, FileNotFoundError)):
            _log.info("Update file is gone")
            self._show(i18n.t("安裝檔不見了，可能被防毒軟體移走。按「再試一次」會重新下載。"), "再試一次", self.start_download)
        else:
            _log.info("Update download stopped: %s", type(exc).__name__)
            self._show(i18n.t("下載中斷了。按「繼續下載」會從剛才的地方接著下載。"), "繼續下載", self.start_download)

    def _install(self, locked: su.LockedInstaller) -> None:
        if self._blocked():
            locked.close()
            self._show(i18n.t("下載好了。請先停止監聽和影片字幕製作，並關閉其他視窗（例如設定），再按「立即安裝」。"), "立即安裝", self.install_now)
            self._bring_up()
            return
        try:
            proc = self_update.start_installer(locked)
        except OSError as exc:
            _log.warning("Installer could not start: %s", type(exc).__name__)
            self._on_installer_exit(-1)
            return
        self.installing = True
        _log.info("Installing v%s", self._m.version)
        self._show(i18n.t("正在安裝，程式會先關閉，裝好後自動重新開啟…"), later="")
        self.btn_page.setEnabled(False)
        threading.Thread(target=lambda: self._exited.emit(proc.wait()), name="UpdateInstall", daemon=True).start()

    def install_now(self) -> None:
        if not self._blocked():
            self.start_download()  # 檔案已經在：只重新核對，不會再下載

    def _on_installer_exit(self, code: int) -> None:
        """正常時安裝程式會先關掉我們，走不到這裡；走到＝它在那之前就停了。"""
        self.installing = False
        _log.warning("Installer ended before replacing the app (exit %s)", code)
        self.btn_page.setEnabled(True)
        self._show(i18n.t("安裝沒有完成，目前的版本可以繼續使用。"), "再試一次", self.start_download)
        self._bring_up()
        self.installFailed.emit()

    def _bring_up(self) -> None:
        if not self.isVisible():
            self.show()

    def reject(self) -> None:
        """關掉視窗（✕、取消下載、Esc 都會走到這裡）＝不下載了；已下載的部分留著，下次接著下載。
        只寫在 closeEvent 不夠：Esc 只呼叫 reject()，視窗不見了下載卻繼續，下載完還會裝起來。"""
        self._cancel.set()
        super().reject()

    def shutdown(self) -> None:
        self._cancel.set()
        if self._thread is not None:
            self._thread.join(3)
