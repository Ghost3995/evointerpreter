"""v4.0 贊助視窗（設定 → 關於與支持 → ☕）：兩個掃碼（街口、支付寶）和兩個連結（PayPal、Ko-fi）。

只在使用者按了才開，不擋任何功能、不計次、不提醒。圖片在本機；連結按了才用瀏覽器打開，程式自己不連線、不知道有沒有人贊助。"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import window_memory

DONATE_DIR = Path(__file__).resolve().parent / "donate"
QR_CODES = (("街口支付（台灣，各銀行與電子支付的 TWQR 都能掃）", "jkopay.png"), ("支付寶 Alipay", "alipay.png"))
PAYPAL_URL = "https://www.paypal.me/Ghost3995"
KOFI_URL = "https://ko-fi.com/ghost3995"
QR_PX = 230


class DonateDialog(QDialog):
    def __init__(self, *, stylesheet: str = "", parent: Optional[QWidget] = None,
                 open_url: Optional[Callable[[str], object]] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)  # U35
        self.setObjectName("donateDialog")
        self.setWindowTitle("支持開發")
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self._open_url = open_url or (lambda u: QDesktopServices.openUrl(QUrl(u)))
        lay = QVBoxLayout(self)
        lbl = QLabel("譯活完全免費，贊助與否功能都一樣。如果它幫上了你的忙，歡迎請作者喝杯咖啡，謝謝！")
        lbl.setWordWrap(True)
        lay.addWidget(lbl)
        codes = QHBoxLayout()
        self.qr_labels = []
        for title, name in QR_CODES:
            col = QVBoxLayout()
            cap = QLabel(title)
            cap.setWordWrap(True)
            cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cap.setFixedWidth(QR_PX + 40)
            img = QLabel()
            img.setObjectName("donateQr")
            img.setAlignment(Qt.AlignmentFlag.AlignCenter)
            img.setFixedSize(QR_PX + 40, QR_PX + 40)
            img.setStyleSheet("background: #ffffff; border-radius: 8px;")  # 深色外觀下掃碼也要有白邊
            pix = QPixmap(str(DONATE_DIR / name))
            if not pix.isNull():
                dpr = self.devicePixelRatioF()
                pix = pix.scaled(int(QR_PX * dpr), int(QR_PX * dpr), Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
                pix.setDevicePixelRatio(dpr)
                img.setPixmap(pix)
            self.qr_labels.append(img)
            col.addWidget(img, 0, Qt.AlignmentFlag.AlignHCenter)
            col.addWidget(cap, 0, Qt.AlignmentFlag.AlignHCenter)
            col.addStretch()
            codes.addLayout(col)
        lay.addLayout(codes)
        row = QHBoxLayout()
        self.btn_paypal = QPushButton("PayPal（海外）")
        self.btn_kofi = QPushButton("Ko-fi（可以刷卡）")
        self.btn_paypal.clicked.connect(lambda: self._open_url(PAYPAL_URL))
        self.btn_kofi.clicked.connect(lambda: self._open_url(KOFI_URL))
        self.btn_close = QPushButton("關閉")
        self.btn_close.clicked.connect(self.close)
        row.addWidget(self.btn_paypal)
        row.addWidget(self.btn_kofi)
        row.addStretch(1)
        row.addWidget(self.btn_close)
        lay.addLayout(row)
