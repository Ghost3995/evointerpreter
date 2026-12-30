"""v3.46 影片檔雙語字幕的小視窗：列出排隊中的影片、進度、取消、打開資料夾。

一般視窗（show，不是 exec，#70），關掉視窗工作照常在背景做；可以把影片檔拖進來。記住位置與大小（U35）。
"""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import i18n, video_subs, window_memory

STATE_TEXT = {
    "queued": "排隊中",
    "waiting": "等待中",
    "running": "翻譯中",
    "paused": "暫停（正在即時監聽）",
    "done": "完成",
    "failed": "失敗",
    "cancelled": "已取消",
}
WAIT_TEXT = {
    "listening": "正在即時監聽：影片字幕先暫停，停止監聽後自動接著做。",
    "not_ready": "語音辨識模型還在準備，好了就開始。",
}
INTRO_TEXT = ("把影片或會議錄影拖到這裡（或字幕視窗上），整部翻好後在影片旁邊存成同名的雙語 .srt，PotPlayer 等播放器會自動載入；"
              "已經有同名字幕就另存「片名.語言.srt」，不會覆蓋。同時分好講者，存成逐字稿中心裡的一場，可以搜尋、匯出、做摘要與待辦。")
FILE_FILTER = "影片或聲音檔 (" + " ".join("*" + e for e in sorted(video_subs.MEDIA_EXTS)) + ")"


def eta_text(sec: float) -> str:
    """v3.59：大約還要多久（分鐘為單位，不給假的精確）。"""
    m = int(math.ceil(max(0.0, sec) / 60.0))
    if m <= 1:
        return i18n.t("不到 1 分鐘")
    if m < 60:
        return i18n.t("約剩 {m} 分鐘").format(m=m)
    return i18n.t("約剩 {h} 小時 {m} 分").format(h=m // 60, m=m % 60)


def state_label(job: video_subs.VideoJob, now=None) -> str:
    base = i18n.t(STATE_TEXT.get(job.state, job.state))
    if job.state in ("running", "paused"):
        eta = job.eta_s(now)
        if eta is not None:
            return f"{base} {int(job.progress * 100)}%・{eta_text(eta)}"
        return f"{base} {int(job.progress * 100)}%"
    if job.state == "queued" and job.resume is not None:
        return i18n.t("排隊中（從 {p}% 接著做）").format(p=int(job.progress * 100))
    if job.state == "done":
        if job.transcript_path is not None:  # v3.56
            if job.speakers:
                return i18n.t("完成（{n} 句、{k} 位講者，已存進逐字稿中心）").format(n=job.lines, k=job.speakers)
            return i18n.t("完成（{n} 句，已存進逐字稿中心）").format(n=job.lines)
        return i18n.t("完成（{n} 句）").format(n=job.lines)
    if job.state == "failed" and job.error:
        return f"{base}：{i18n.t(job.error)}"
    return base


class _Relay(QObject):
    changed = Signal(object)


def can_review(job: Optional[video_subs.VideoJob]) -> bool:
    """v3.66：這次做好、字幕還在記憶體裡的影片才能校對。"""
    return bool(job is not None and job.state == "done" and job.entries and job.out_path is not None)


class VideoSubsDialog(QDialog):
    def __init__(self, add_files: Callable[[List[str]], List[video_subs.VideoJob]], cancel: Callable[[video_subs.VideoJob], None],
                 jobs: Callable[[], List[video_subs.VideoJob]], wait_reason: Callable[[], str], stylesheet: str = "",
                 parent: Optional[QWidget] = None, summarize: Optional[Callable[[Path], None]] = None,
                 open_center: Optional[Callable[[], None]] = None, review: Optional[Callable[[video_subs.VideoJob], None]] = None,
                 layout: Optional[Callable[[], str]] = None, set_layout: Optional[Callable[[str], None]] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)
        self.setWindowTitle("🎬 影片檔雙語字幕")
        self.setAcceptDrops(True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self._add, self._cancel, self._jobs, self._wait_reason = add_files, cancel, jobs, wait_reason
        self._rows: Dict[int, int] = {}
        self._summarize, self._open_center = summarize, open_center
        self._review, self._get_layout, self._set_layout = review, layout, set_layout
        self.relay = _Relay(self)
        self.relay.changed.connect(self._on_changed, Qt.ConnectionType.QueuedConnection)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        self.lbl_intro = QLabel(INTRO_TEXT)
        self.lbl_intro.setWordWrap(True)
        lay.addWidget(self.lbl_intro)
        self.lbl_wait = QLabel("")
        self.lbl_wait.setWordWrap(True)
        lay.addWidget(self.lbl_wait)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["影片", "狀態"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setProperty("i18n_skip", True)  # 檔名是資料，不翻譯
        self.table.itemSelectionChanged.connect(self._sync_buttons)
        self.table.cellDoubleClicked.connect(lambda *_: self._review_selected())
        lay.addWidget(self.table, 1)
        # v3.66：存檔格式（之後做的影片照這個存；校對視窗裡也能換）
        fmt = QHBoxLayout()
        fmt.addWidget(QLabel("字幕檔格式："))
        self.cmb_layout = QComboBox()
        for key in video_subs.LAYOUTS:
            self.cmb_layout.addItem(video_subs.LAYOUT_LABELS[key], key)
        self.cmb_layout.setCurrentIndex(max(0, self.cmb_layout.findData(video_subs.norm_layout(layout() if layout else "tr_top"))))
        self.cmb_layout.currentIndexChanged.connect(self._on_layout)
        self.cmb_layout.setVisible(set_layout is not None)
        fmt.addWidget(self.cmb_layout)
        fmt.addStretch(1)
        lay.addLayout(fmt)
        row = QHBoxLayout()
        self.btn_add = QPushButton("➕ 加入影片…")
        self.btn_add.clicked.connect(self._pick_files)
        self.btn_cancel = QPushButton("⏹ 取消這部")
        self.btn_cancel.clicked.connect(self._cancel_selected)
        self.btn_folder = QPushButton("📂 打開資料夾")
        self.btn_folder.clicked.connect(self._open_folder)
        self.btn_center = QPushButton("🗂 逐字稿中心")  # v3.56
        self.btn_center.clicked.connect(lambda: self._open_center() if self._open_center else None)
        self.btn_center.setVisible(open_center is not None)
        self.btn_review = QPushButton("✏ 校對字幕…")  # v3.66
        self.btn_review.clicked.connect(self._review_selected)
        self.btn_review.setVisible(review is not None)
        self.btn_summary = QPushButton("📝 摘要與待辦…")
        self.btn_summary.clicked.connect(self._summary_selected)
        self.btn_summary.setVisible(summarize is not None)
        self.btn_close = QPushButton("關閉（背景照做）")
        self.btn_close.clicked.connect(self.close)
        for b in (self.btn_add, self.btn_cancel, self.btn_review, self.btn_folder, self.btn_center, self.btn_summary):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.btn_close)
        lay.addLayout(row)
        self.resize(640, 320)
        self.refresh()

    # ---- 資料
    def refresh(self) -> None:
        for job in self._jobs():
            self._on_changed(job)
        self._sync_wait()

    def _row_for(self, job: video_subs.VideoJob) -> int:
        r = self._rows.get(id(job))
        if r is None:
            r = self.table.rowCount()
            self.table.insertRow(r)
            item = QTableWidgetItem(job.name)
            item.setToolTip(str(job.path))
            self.table.setItem(r, 0, item)
            self.table.setItem(r, 1, QTableWidgetItem(""))
            self._rows[id(job)] = r
        return r

    def _on_changed(self, job: video_subs.VideoJob) -> None:
        r = self._row_for(job)
        self.table.item(r, 1).setText(state_label(job))
        self._sync_wait()
        self._sync_buttons()

    def _sync_wait(self) -> None:
        busy = any(j.state in ("queued", "waiting", "running", "paused") for j in self._jobs())
        why = self._wait_reason() if busy else ""
        self.lbl_wait.setText(i18n.t(WAIT_TEXT.get(why, "")))
        self.lbl_wait.setVisible(bool(why))

    def selected_job(self) -> Optional[video_subs.VideoJob]:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        r = rows[0].row()
        for job in self._jobs():
            if self._rows.get(id(job)) == r:
                return job
        return None

    def _sync_buttons(self) -> None:
        job = self.selected_job()
        self.btn_cancel.setEnabled(bool(job and job.state in ("queued", "waiting", "running", "paused")))
        self.btn_folder.setEnabled(job is not None)
        self.btn_summary.setEnabled(bool(job and job.transcript_path is not None and job.transcript_path.exists()))
        self.btn_review.setEnabled(can_review(job))

    # ---- 動作
    def add_paths(self, paths: List[str]) -> int:
        added = self._add(paths)
        for job in added:
            self._on_changed(job)
        if added:
            self.table.selectRow(self._rows[id(added[-1])])
        return len(added)

    def _pick_files(self) -> None:
        dlg = QFileDialog(self, i18n.t("選擇影片檔"), "", i18n.t(FILE_FILTER))
        dlg.setFileMode(QFileDialog.FileMode.ExistingFiles)
        dlg.filesSelected.connect(self.add_paths)
        dlg.finished.connect(dlg.deleteLater)
        dlg.open()  # 不用 exec（#70）

    def _cancel_selected(self) -> None:
        job = self.selected_job()
        if job is not None:
            self._cancel(job)
            self._on_changed(job)

    def _summary_selected(self) -> None:
        """v3.56：用設定好的模型替這部錄影做摘要與待辦（跟逐字稿中心的「會後摘要」同一套；雲端會先問，U9）。"""
        job = self.selected_job()
        if job is not None and job.transcript_path is not None and self._summarize is not None:
            self._summarize(job.transcript_path)

    def _review_selected(self) -> None:
        job = self.selected_job()
        if self._review is not None and can_review(job):
            self._review(job)

    def _on_layout(self) -> None:
        if self._set_layout is not None:
            self._set_layout(video_subs.norm_layout(str(self.cmb_layout.currentData() or "tr_top")))

    def sync_layout(self, key: str) -> None:
        """校對視窗換了格式 → 這裡的下拉也跟著（不再回呼）。"""
        self.cmb_layout.blockSignals(True)
        self.cmb_layout.setCurrentIndex(max(0, self.cmb_layout.findData(video_subs.norm_layout(key))))
        self.cmb_layout.blockSignals(False)

    def _open_folder(self) -> None:
        job = self.selected_job()
        if job is None:
            return
        target = job.out_path if job.out_path and job.out_path.exists() else job.path
        try:
            os.startfile(str(Path(target).parent))  # 使用者按的，打開影片所在的資料夾
        except OSError:
            pass

    # ---- 拖放
    def dragEnterEvent(self, e) -> None:  # noqa: N802
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:  # noqa: N802
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.add_paths(paths)
            e.acceptProposedAction()
