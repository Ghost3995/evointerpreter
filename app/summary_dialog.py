"""v3.13 會後摘要的介面流程（逐字稿紀錄視窗的「📝 會後摘要…」按鈕）。

選逐字稿 → 找使用者已設定的 LLM（沒有就說明怎麼設定）→ 雲端每次先確認 → 背景產生（可取消）→ 開啟摘要檔。
所有對話框都可注入（測試不必真的點視窗）。
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox, QProgressDialog, QWidget

from . import i18n, learning, ui_async
from . import meeting_summary as ms
from . import proofread as pr
from .config import TRANSCRIPTS_DIR, AppConfig
from .diagnostics import get_logger

_log = get_logger("tlt.summary")


def latest_transcript(folder: Path) -> Optional[Path]:
    files = sorted(list(folder.glob("teams_transcript_*.jsonl")) + list(folder.glob("teams_transcript_*.txt")),
                   key=lambda p: (p.stat().st_mtime, p.suffix == ".jsonl"), reverse=True)
    return files[0] if files else None


def cloud_confirm_text(ep: ms.SummaryEndpoint, chars: int) -> str:
    return (f"這次摘要會把逐字稿內容（約 {chars:,} 字）傳送到雲端服務：\n{ep.label}\n\n"
            "會議內容會離開這台電腦，並依該服務的條款處理。要繼續嗎？\n（每次產生摘要都會再問一次）")


NO_LLM_TEXT = ("會後摘要需要一個大型語言模型，但目前沒有找到可用的：\n\n"
               "• 本機：開啟 LM Studio 或 Ollama 並載入模型（資料不離開電腦），或\n"
               "• 雲端：在「設定 → 翻譯」選 OpenAI／Gemini 等並填 API 金鑰，或在語音辨識填 Groq／OpenAI 金鑰。\n\n"
               "設定好之後再按一次「📝 會後摘要…」。")


class SummaryRunner(QObject):
    progressed = Signal(int, int)
    finished = Signal(object, str)  # (摘要檔路徑或 None, 錯誤訊息)

    def __init__(self, parent: QWidget, cfg: AppConfig, *,
                 pick_file: Optional[Callable[[], Optional[Path]]] = None,
                 resolver: Optional[Callable[[AppConfig], ms.SummaryEndpoint]] = None,
                 confirm: Optional[Callable[[ms.SummaryEndpoint, int], bool]] = None,
                 request=None, notify: Optional[Callable[[str, str, bool], None]] = None,
                 open_result: Optional[Callable[[Path], None]] = None, show_progress: bool = True,
                 options: Optional[Callable[[int, int], Optional[tuple]]] = None,
                 review: Optional[Callable[[list], None]] = None) -> None:
        super().__init__(parent)
        self._parent = parent
        self._cfg = cfg
        self._pick_file = pick_file or self._ask_file
        self._resolver = resolver or ms.resolve_endpoint
        self._confirm = confirm or self._ask_cloud
        self._request = request
        self._notify = notify or self._message
        self._open_result = open_result or (lambda p: subprocess.Popen(["explorer", "/select,", str(p)]))
        self._show_progress = show_progress
        self._options = options or self._ask_options  # v3.15：有 👎 標記時先問要摘要／校對哪些
        self._review = review or self._show_review
        self.proof_fixes: list = []
        self._proofreader: Optional[pr.Proofreader] = None
        self._summarizer: Optional[ms.MeetingSummarizer] = None
        self._dlg: Optional[QProgressDialog] = None
        self.thread: Optional[threading.Thread] = None
        self.result: Optional[Path] = None
        self.error = ""
        self.progressed.connect(self._on_progress)
        self.finished.connect(self._on_finished)

    # ---- 預設對話框 ----
    def _ask_file(self) -> Optional[Path]:
        TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        latest = latest_transcript(TRANSCRIPTS_DIR)
        src, _ = QFileDialog.getOpenFileName(self._parent, i18n.t("選擇要摘要的逐字稿"), str(latest or TRANSCRIPTS_DIR),
                                             i18n.t("逐字稿") + " (*.jsonl *.txt)")
        return Path(src) if src else None

    def _ask_cloud(self, ep: ms.SummaryEndpoint, chars: int) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, "傳送到雲端？", cloud_confirm_text(ep, chars),
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self._parent)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _ask_options(self, marked: int, total: int) -> Optional[tuple]:
        dlg = pr.ProofOptionsDialog(marked, total, parent=self._parent)
        ok = dlg.exec() == QDialog.DialogCode.Accepted
        choice = dlg.choice() if ok else None
        dlg.deleteLater()
        return choice

    def _show_review(self, fixes: list) -> None:
        dlg = pr.ProofreadDialog(fixes, learning.shared(), parent=self._parent)
        dlg.exec()
        if dlg.learned:
            self._notify("會後校對", f"已記住 {dlg.learned} 項修正，之後會自動套用。", False)
        dlg.deleteLater()

    def _message(self, title: str, text: str, is_error: bool) -> None:
        (QMessageBox.warning if is_error else QMessageBox.information)(self._parent, title, text)

    # ---- 流程 ----
    def start(self) -> bool:
        """回傳是否開始產生（背景執行緒）。"""
        self.proof_fixes, self._proofreader = [], None
        src = self._pick_file()
        if not src:
            return False
        try:
            entries = ms.load_entries(src)
        except Exception as exc:
            self._notify("無法讀取逐字稿", str(exc), True)
            return False
        lines = ms.transcript_lines(entries)
        if not lines:
            self._notify("會後摘要", "這份逐字稿沒有可摘要的句子。", False)
            return False
        # v3.15 會後校對：會議中右鍵標過 👎 才問（沒有標記的照舊只做摘要）
        do_summary, scope, items, picked = True, "none", [], []
        try:
            items = pr.load_items(src)
        except Exception as exc:
            _log.warning("Proofread: transcript items unreadable: %s", type(exc).__name__)
        marked = pr.marked_count(items)
        if marked:
            choice = self._options(marked, len(items))
            if not choice:
                return False
            do_summary, scope = choice
            picked = pr.select(items, scope == "all") if scope != "none" else []
            if not do_summary and not picked:
                return False
        try:  # v3.18：查本機／雲端模型清單在背景（以前每次 0.05～0.6 秒、連不上雲端更久，畫面卡住）
            ep = ui_async.run_off_ui(lambda: self._resolver(self._cfg), name="summary-endpoint")
        except ms.SummaryUnavailable:
            ep = None
        except Exception as exc:  # 查詢模型清單失敗等
            _log.warning("Summary endpoint lookup failed: %s", exc)
            ep = None
        if ep is None:
            self._notify("會後摘要", NO_LLM_TEXT, False)
            return False
        chars = (sum(len(x) for x in lines) if do_summary else 0) + (pr.prompt_chars(picked, items) if picked else 0)
        if ep.is_cloud and not self._confirm(ep, chars):
            _log.info("Meeting summary: cloud upload declined")
            return False
        self._summarizer = ms.MeetingSummarizer(ep, self._request)
        self._proofreader = pr.Proofreader(ep, self._request) if picked else None
        if self._show_progress:
            self._dlg = QProgressDialog(f"正在用 {ep.label} 產生摘要…", "取消", 0, 0, self._parent)
            self._dlg.setWindowTitle("會後摘要")
            self._dlg.setWindowModality(Qt.WindowModality.WindowModal)
            self._dlg.setMinimumDuration(0)
            self._dlg.canceled.connect(self.cancel)
            self._dlg.show()

        def work() -> None:
            try:
                path = None
                if self._proofreader is not None:
                    lang = ms.LANG_NAMES.get(self._cfg.target_language or "zh-TW", self._cfg.target_language or "zh-TW")
                    self.proof_fixes = self._proofreader.run(picked, items, lang, lambda d, t: self.progressed.emit(d, t))
                    path = pr.write_report(src, self.proof_fixes, ep, len(picked))
                    _log.info("Proofread: %d sentences checked, %d fixes (%s, cloud=%s)", len(picked), len(self.proof_fixes), ep.label, ep.is_cloud)
                if do_summary:
                    body = self._summarizer.summarize(entries, self._cfg.target_language or "zh-TW",
                                                      lambda d, t: self.progressed.emit(d, t))
                    path = ms.write_summary(src, body, ep, len(entries), zh=(self._cfg.target_language or "zh-TW").startswith("zh"))
                    _log.info("Meeting summary written (%d sentences, %s, cloud=%s)", len(entries), ep.label, ep.is_cloud)
                self.finished.emit(path, "")
            except ms.SummaryCancelled:
                self.finished.emit(None, "")
            except Exception as exc:
                _log.warning("Meeting summary failed: %s", type(exc).__name__)
                self.finished.emit(None, str(exc) or type(exc).__name__)

        self.thread = threading.Thread(target=work, name="meeting-summary", daemon=True)
        self.thread.start()
        return True

    def cancel(self) -> None:
        if self._summarizer is not None:
            self._summarizer.cancelled = True
        if self._proofreader is not None:
            self._proofreader.cancelled = True

    def _on_progress(self, done: int, total: int) -> None:
        if self._dlg is not None:
            self._dlg.setMaximum(total)
            self._dlg.setValue(done)

    def _on_finished(self, path, err: str) -> None:
        if self._dlg is not None:
            self._dlg.canceled.disconnect(self.cancel)
            self._dlg.close()
            self._dlg = None
        self.result, self.error = path, err
        if path is not None:
            self._open_result(path)
            if self.proof_fixes:
                self._review(self.proof_fixes)
            elif self._proofreader is not None:
                self._notify("會後校對", "校對完成，沒有找到明確的錯誤。", False)
        elif err:
            self._notify("會後摘要失敗", f"摘要沒有完成：\n{err}", True)
