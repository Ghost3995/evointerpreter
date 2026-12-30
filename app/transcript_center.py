"""v3.19 逐字稿中心：過去的會議一場一場列出來、跨場搜尋、複製（可不含時間）、匯出 Word／雙語 SRT、做會後摘要。

入口：逐字稿視窗「🗂 逐字稿中心」、系統匣。讀檔與搜尋在背景（`ui_async.run_off_ui`），畫面不卡。
只讀逐字稿資料夾，不改原本的檔案。
"""
from __future__ import annotations

import html
import subprocess
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import window_memory
from . import i18n, ui_async
from . import meeting_qa as qa
from . import meeting_summary as ms
from . import transcript_store as ts
from .diagnostics import get_logger

_log = get_logger("tlt.transcripts")

def _z(zh: str, en: str) -> str:
    """執行中才組出來的句子（有數字、搜尋字）：直接依介面語言挑，不走對照表。"""
    return i18n.pick(zh, en)


QA_NO_LLM_TEXT = ("沒有找到可以用的大型語言模型（開啟 LM Studio 或 Ollama 並載入模型，或在「設定 → 翻譯」選雲端服務並填金鑰），"
                  "先用關鍵字找：")
QA_NO_CLOUD_TEXT = "沒有同意送到雲端，什麼都沒送出；先用關鍵字找："
QA_ANSWER_MAX_H = 190


def qa_cloud_text(ep: "ms.SummaryEndpoint", lines: int) -> str:
    return _z(f"「問這場會議」會把這場的逐字稿（最多 {lines} 句，只送跟問題有關的部分）和你的問題傳送到雲端服務：\n{ep.label}\n\n"
              "會議內容會離開這台電腦，並依該服務的條款處理。這場會議要使用嗎？\n（每場會議都會先問一次）",
              f"\"Ask about this meeting\" sends this meeting's transcript (up to {lines} lines; only the parts related to your question) "
              f"and your question to a cloud service:\n{ep.label}\n\nThe meeting content leaves this PC and is handled under that "
              "service's terms. Use it for this meeting?\n(You are asked once for every meeting.)")


class _QaRelay(QObject):
    endpoint = Signal(int, object, str)  # (請求編號, SummaryEndpoint 或 None, 錯誤)
    progress = Signal(int, str, int, int)  # (請求編號, 階段, 第幾段, 共幾段)
    done = Signal(int, object, str)  # (請求編號, Answer 或 None, 錯誤)


MODE_LABELS = (("bilingual", "雙語"), ("original", "只有原文"), ("translation", "只有譯文"))
PREVIEW_MAX = 3000  # 預覽最多畫幾句（複製／匯出不受限）


class TranscriptCenter(QDialog):
    def __init__(self, folder: Path, *, stylesheet: str = "", parent: Optional[QWidget] = None,
                 summarize: Optional[Callable[[Path], None]] = None,
                 save_path: Optional[Callable[[str, str, str], str]] = None,
                 open_folder: Optional[Callable[[Path], None]] = None,
                 my_names: Optional[Callable[[], list]] = None,
                 resolve_llm: Optional[Callable[[], "ms.SummaryEndpoint"]] = None,
                 ask_cloud: Optional[Callable[[QWidget, "ms.SummaryEndpoint", int], bool]] = None,
                 qa_request: Optional[Callable[["ms.SummaryEndpoint", str, Callable[[], bool]], str]] = None,
                 zh_script: Optional[Callable[[], str]] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self._folder = Path(folder)
        self._cache = ts.SessionCache()
        self._sessions: List[ts.Session] = []
        self._hits: List[ts.Hit] = []
        self._current: Optional[ts.Session] = None
        self._summarize = summarize
        self._my_names = my_names or (lambda: [])
        self._stylesheet = stylesheet
        self._pack_dlg = None  # v3.58 會後紀錄包結果視窗（不是 modal）
        self._save_path = save_path or self._ask_save_path
        self._open_folder = open_folder or (lambda p: subprocess.Popen(["explorer", str(p)]))
        # v3.62 問這場會議
        self._resolve_llm = resolve_llm
        self._ask_cloud = ask_cloud or (lambda _w, _ep, _n: False)
        self._qa_request = qa_request or (lambda ep, prompt, stop: ms._chat(ep, prompt, stop, max_chars=qa.CALL_MAX_CHARS,
                                                                            max_s=qa.CALL_MAX_S))
        self._zh_script = zh_script or (lambda: "zh-TW")
        self._qa_cloud_ok: Dict[str, bool] = {}  # 每場會議（stamp）同意過才送雲端（U9）
        self._qa_seq = 0
        self._qa_bot: Optional[qa.MeetingQA] = None
        self._qa_session: Optional[ts.Session] = None
        self._qa_entries: list = []
        self._qa_question = ""
        self.qa_busy = False
        self.qa_last: Optional[qa.Answer] = None
        self._relay = _QaRelay(self)
        self._relay.endpoint.connect(self._qa_on_endpoint)
        self._relay.progress.connect(self._qa_on_progress)
        self._relay.done.connect(self._qa_on_done)
        self.setWindowTitle(i18n.t("逐字稿中心"))
        self.setObjectName("transcriptCenter")
        self.resize(980, 640)
        if stylesheet:
            self.setStyleSheet(stylesheet)

        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("搜尋所有會議：原文、譯文、講者都找（空白分開＝每個詞都要有；繁簡都可以）")
        self.txt_search.setClearButtonEnabled(True)
        self.btn_search = QPushButton("🔍 搜尋")
        self.btn_refresh = QPushButton("重新整理")
        top.addWidget(self.txt_search, 1)
        top.addWidget(self.btn_search)
        top.addWidget(self.btn_refresh)
        lay.addLayout(top)

        self.lbl_info = QLabel("")
        lay.addWidget(self.lbl_info)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.list = QListWidget()
        self.list.setObjectName("tcList")
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view = QTextBrowser()
        self.view.setObjectName("tcView")
        self.view.setOpenLinks(False)
        split.addWidget(self.list)
        split.addWidget(self.view)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        lay.addWidget(split, 1)

        ask = QHBoxLayout()
        self.txt_ask = QLineEdit()
        self.txt_ask.setObjectName("tcAsk")
        self.txt_ask.setPlaceholderText("💬 問這場會議：例如「交期最後說哪天？」「誰負責報價？」")
        self.txt_ask.setClearButtonEnabled(True)
        self.btn_ask = QPushButton("💬 問")
        self.btn_ask.setObjectName("tcAskBtn")
        self.btn_ask.setToolTip("用你已經設定的大型語言模型回答，每個答案附出處，點出處跳到那一句；沒有模型就用關鍵字找")
        ask.addWidget(self.txt_ask, 1)
        ask.addWidget(self.btn_ask)
        lay.addLayout(ask)
        self.ans = QTextBrowser()
        self.ans.setObjectName("tcAnswer")
        self.ans.setOpenLinks(False)
        self.ans.setProperty("i18n_skip", True)  # 答案與出處是會議內容，不是介面文字
        self.ans.setMaximumHeight(QA_ANSWER_MAX_H)
        self.ans.setVisible(False)
        lay.addWidget(self.ans)

        opts = QHBoxLayout()
        opts.addWidget(QLabel("內容："))
        self.cmb_mode = QComboBox()
        for val, label in MODE_LABELS:
            self.cmb_mode.addItem(label, val)
        self.chk_time = QCheckBox("含時間")
        self.chk_time.setChecked(True)
        self.chk_speaker = QCheckBox("含講者")
        self.chk_speaker.setChecked(True)
        opts.addWidget(self.cmb_mode)
        opts.addWidget(self.chk_time)
        opts.addWidget(self.chk_speaker)
        opts.addStretch(1)
        lay.addLayout(opts)

        btns = QHBoxLayout()
        self.btn_copy = QPushButton("📋 複製這場")
        self.btn_docx = QPushButton("📄 匯出 Word…")
        self.btn_srt = QPushButton("🎬 匯出字幕 .srt…")
        self.btn_summary = QPushButton("📝 會後摘要…")
        self.btn_pack = QPushButton("📦 會後紀錄包")
        self.btn_pack.setToolTip("一鍵做出整理好的 Word（重點、決議、待辦、雙語逐字稿）和可以直接貼的文字；交代給你、有期限的事存成行事曆檔")
        self.btn_folder = QPushButton("開啟資料夾")
        self.btn_close = QPushButton("關閉")
        for b in (self.btn_copy, self.btn_docx, self.btn_srt, self.btn_summary, self.btn_pack):
            btns.addWidget(b)
        btns.addStretch(1)
        btns.addWidget(self.btn_folder)
        btns.addWidget(self.btn_close)
        lay.addLayout(btns)

        self.btn_search.clicked.connect(self.run_search)
        self.txt_search.returnPressed.connect(self.run_search)
        self._searching = False
        self.txt_search.textChanged.connect(lambda t: self.show_sessions(self._current) if not t.strip() and self._searching else None)
        self.btn_refresh.clicked.connect(self.reload)
        self.list.currentRowChanged.connect(self._on_row)
        self.cmb_mode.currentIndexChanged.connect(lambda _i: self._render())
        for c in (self.chk_time, self.chk_speaker):
            c.toggled.connect(lambda _on: self._render())
        self.btn_copy.clicked.connect(self.copy_current)
        self.btn_docx.clicked.connect(lambda: self.export_current("docx"))
        self.btn_srt.clicked.connect(lambda: self.export_current("srt"))
        self.btn_summary.clicked.connect(self._summary_current)
        self.btn_pack.clicked.connect(self.make_pack)
        self.btn_folder.clicked.connect(lambda: self._open_folder(self._folder))
        self.btn_close.clicked.connect(self.close)
        self.btn_ask.clicked.connect(self.ask_current)
        self.txt_ask.returnPressed.connect(self.ask_current)
        self.ans.anchorClicked.connect(self._qa_link)
        self.btn_summary.setVisible(summarize is not None)
        self._set_buttons()

    # ------------------------------------------------------------ 資料
    def reload(self) -> None:
        self._sessions = ui_async.run_off_ui(lambda: self._cache.sessions(self._folder), name="transcripts-load")
        if self.txt_search.text().strip():
            self.run_search()
        else:
            self.show_sessions()

    def show_sessions(self, select: Optional[ts.Session] = None) -> None:
        self._hits = []
        self._searching = False
        self.list.blockSignals(True)
        self.list.clear()
        for s in self._sessions:
            line = s.summary_line(i18n.language() in ("zh", "zh-CN"))
            if i18n.language() == "zh-CN":
                line = i18n.to_cn(line)
            title = s.title()
            it = QListWidgetItem(title + chr(10) + line[len(title):].lstrip(" ·"))  # 兩行：時間／句數、長度、講者
            it.setToolTip(str(s.source.name if s.source else s.stamp))
            self.list.addItem(it)
        self.list.blockSignals(False)
        n = len(self._sessions)
        self.lbl_info.setText(_z(f"共 {n} 場會議（沒有句子的不列）", f"{n} meetings (empty ones are not listed)") if n
                              else _z("還沒有逐字稿（開始翻譯後會自動存）", "No transcripts yet (they are saved automatically once you start translating)"))
        if self._sessions:
            row = self._sessions.index(select) if select in self._sessions else 0
            self.list.setCurrentRow(row)
            self._on_row(row)
        else:
            self._current = None
            self.view.clear()
            self._set_buttons()

    def run_search(self) -> None:
        q = self.txt_search.text().strip()
        if not q:
            self.show_sessions(self._current)
            return
        if not self._sessions:
            self._sessions = ui_async.run_off_ui(lambda: self._cache.sessions(self._folder), name="transcripts-load")
        sessions = list(self._sessions)
        hits, cut = ui_async.run_off_ui(lambda: ts.search(sessions, q), name="transcripts-search")
        self._hits = hits
        self._searching = True
        self.list.blockSignals(True)
        self.list.clear()
        for h in hits:
            e = h.entry
            text = (e.translation or e.original).replace("\n", " ")
            spk = f"{e.speaker}：" if e.speaker else ""
            it = QListWidgetItem(f"{h.session.started:%m-%d %H:%M}  [{h.session.clock(e)}] {spk}{text[:60]}")
            it.setToolTip(f"{e.original}\n{e.translation}".strip())
            self.list.addItem(it)
        self.list.blockSignals(False)
        n_sess = len({h.session.stamp for h in hits})
        if hits:
            more = _z(f"（超過 {ts.MAX_HITS} 筆只列前面的，請多打幾個字）", f" (only the first {ts.MAX_HITS}; type more words)") if cut else ""
            self.lbl_info.setText(_z(f"「{q}」：{len(hits)} 句，在 {n_sess} 場會議{more}。點一下看整場。",
                                     f"\"{q}\": {len(hits)} lines in {n_sess} meetings{more}. Click one to see the whole meeting."))
            self.list.setCurrentRow(0)
            self._on_row(0)
        else:
            self.lbl_info.setText(_z(f"「{q}」：找不到。", f"\"{q}\": nothing found."))
            self._current = None
            self.view.clear()
            self._set_buttons()

    def _on_row(self, row: int) -> None:
        if self._hits:
            if 0 <= row < len(self._hits):
                h = self._hits[row]
                self._current = h.session
                self._render(focus=h.index)
            return
        if 0 <= row < len(self._sessions):
            self._current = self._sessions[row]
            self._render()

    # ------------------------------------------------------------ 顯示
    def _opts(self):
        return self.cmb_mode.currentData() or "bilingual", self.chk_time.isChecked(), self.chk_speaker.isChecked()

    def _render(self, focus: int = -1) -> None:
        self._set_buttons()
        s = self._current
        if s is None:
            self.view.clear()
            return
        mode, with_time, with_spk = self._opts()
        es = s.entries()
        rows = [f"<h3>{html.escape(s.summary_line(i18n.language() in ('zh', 'zh-CN')))}</h3>"]
        for i, e in enumerate(es[:PREVIEW_MAX]):
            lines = [x for x in ts._texts(e, mode) if x]
            if not lines:
                continue
            head = []
            if with_time:
                head.append(f"<span style='color:gray'>{s.clock(e)}</span>")
            if with_spk and e.speaker:
                head.append(f"<b>{html.escape(e.speaker)}</b>")
            body = "<br>".join(html.escape(x) if k == 0 else f"<span style='color:#9aa0a6'>{html.escape(x)}</span>"
                               for k, x in enumerate(lines))
            style = " style='background-color:rgba(255,200,0,0.28)'" if i == focus else ""
            rows.append(f"<a name='s{i}'></a><p{style}>{' '.join(head)}{'<br>' if head else ''}{body}</p>")
        if len(es) > PREVIEW_MAX:
            rest = len(es) - PREVIEW_MAX
            rows.append("<p style='color:gray'>" + _z(f"…還有 {rest} 句（複製或匯出會包含全部）",
                                                      f"…{rest} more lines (copy and export include all)") + "</p>")
        self.view.setHtml("".join(rows))
        if focus >= 0:
            self.view.scrollToAnchor(f"s{focus}")

    def _set_buttons(self) -> None:
        has = self._current is not None and self._current.count > 0
        for b in (self.btn_copy, self.btn_docx, self.btn_srt, self.btn_summary):
            b.setEnabled(has)
        self.btn_ask.setEnabled(has or self.qa_busy)
        self.btn_pack.setEnabled(has and self._current.source is not None)

    # ------------------------------------------------------------ 動作
    def current_text(self) -> str:
        if self._current is None:
            return ""
        mode, with_time, with_spk = self._opts()
        s = self._current
        return ts.as_text(s.entries(), mode, timestamps=with_time, speakers=with_spk, base=s.base)

    def copy_current(self) -> None:
        text = self.current_text()
        if text:
            QApplication.clipboard().setText(text)
            n, mode = self._current.count, self.cmb_mode.currentText()
            no_time = not self.chk_time.isChecked()
            self.lbl_info.setText(_z(f"已複製 {n} 句（{mode}{'、不含時間' if no_time else ''}）",
                                     f"Copied {n} lines ({mode}{', no timestamps' if no_time else ''})"))

    def _ask_save_path(self, title: str, default: str, filt: str) -> str:
        path, _ = QFileDialog.getSaveFileName(self, title, default, filt)
        return path

    def export_current(self, kind: str) -> Optional[Path]:
        s = self._current
        if s is None:
            return None
        mode, with_time, with_spk = self._opts()
        base = self._folder / f"teams_transcript_{s.stamp}"
        if kind == "docx":
            dst = self._save_path(_z("匯出 Word", "Export Word"), str(base.with_suffix(".docx")),
                                  _z("Word 文件 (*.docx)", "Word document (*.docx)"))
        else:
            dst = self._save_path(_z("匯出字幕", "Export subtitles"), str(base.with_suffix(".srt")),
                                  _z("SubRip 字幕 (*.srt)", "SubRip subtitles (*.srt)"))
        if not dst:
            return None
        path = Path(dst)
        ext = ".docx" if kind == "docx" else ".srt"
        if path.suffix.lower() != ext:
            path = path.with_suffix(ext)
        entries = s.entries()
        base = s.base
        try:
            if kind == "docx":
                title = _z("會議逐字稿 ", "Meeting transcript ") + s.title()
                data = ui_async.run_off_ui(lambda: ts.as_docx(entries, title, mode, with_time, with_spk, base), name="export-docx")
                path.write_bytes(data)
            else:
                path.write_text(ts.as_srt(entries, mode, with_spk), encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, _z("匯出失敗", "Export failed"), _z("無法寫入檔案：", "Could not write the file:") + f"\n{exc}")
            return None
        _log.info("Transcript exported (%s, %d lines)", kind, len(entries))
        self.lbl_info.setText(_z("已匯出：", "Exported: ") + str(path))
        return path

    def _summary_current(self) -> None:
        if self._current is not None and self._current.source is not None and self._summarize is not None:
            self._summarize(self._current.source)

    def make_pack(self):
        """v3.58：用這場已有的摘要、助理筆記、逐字稿做會後紀錄包（不另外叫 AI）。"""
        from . import meeting_pack as mp
        from .pack_dialog import PackResultDialog

        s = self._current
        if s is None or s.source is None:
            return None
        zh = i18n.language().startswith("zh")
        try:
            variants = list(self._my_names() or [])
        except Exception:  # noqa: BLE001 拿不到名字就當不知道
            variants = []
        entries, base = s.entries(), s.base
        title = (_z("會議紀錄 ", "Meeting notes ") + s.title()) + (f"（{s.media_name}）" if s.media_name else "")
        mode = self.cmb_mode.currentData() or "bilingual"
        try:
            files = ui_async.run_off_ui(lambda: mp.write_pack(s.source, title, s.started.date(), entries, base, variants, zh, mode),
                                        name="meeting-pack")
        except OSError as exc:
            QMessageBox.warning(self, _z("做不出來", "Could not make it"), _z("無法寫入檔案：", "Could not write the file:") + "\n" + str(exc))
            return None
        p = files.pack
        _log.info("Meeting pack written (summary=%s, assistant=%s, todos=%d, mine=%d, calendar=%d, lines=%d)",
                  p.has_summary, p.has_assistant, len(p.todos), len(p.my_todos), len(p.calendar_todos), len(entries))
        if self._pack_dlg is None:
            self._pack_dlg = PackResultDialog(files, stylesheet=self._stylesheet, parent=self)
        else:
            self._pack_dlg.set_files(files, zh)
        self._pack_dlg.show()
        self._pack_dlg.raise_()
        self.lbl_info.setText(_z("已做好會後紀錄包：", "Meeting pack ready: ") + str(files.docx))
        return files

    # ------------------------------------------------------------ v3.62 問這場會議
    def ask_current(self) -> None:
        """問目前選的那場；正在問時這個按鈕＝停止。"""
        if self.qa_busy:
            self._qa_stop()
            return
        q = " ".join(self.txt_ask.text().split())
        s = self._current
        if not q or s is None:
            return
        entries = s.entries()
        if not entries:
            return
        self._qa_seq += 1
        self._qa_session, self._qa_entries, self._qa_question = s, entries, q
        self.qa_last = None
        self._qa_busy(True)
        if self._resolve_llm is None:
            self._qa_keywords(QA_NO_LLM_TEXT)
            return
        self._qa_html(i18n.t("正在找可以用的大型語言模型…"))
        seq = self._qa_seq

        def find() -> None:
            try:
                self._relay.endpoint.emit(seq, self._resolve_llm(), "")
            except Exception as exc:  # noqa: BLE001
                if not isinstance(exc, ms.SummaryUnavailable):
                    _log.warning("Meeting QA endpoint lookup failed: %s", type(exc).__name__)
                self._relay.endpoint.emit(seq, None, "no_llm")

        threading.Thread(target=find, name="qa-endpoint", daemon=True).start()

    def _qa_stop(self) -> None:
        if self._qa_bot is not None:
            self._qa_bot.cancelled = True
        self._qa_seq += 1
        self._qa_busy(False)
        self._qa_html(i18n.t("已停止。"))

    def _qa_busy(self, on: bool) -> None:
        self.qa_busy = on
        self.btn_ask.setText(i18n.t("⏹ 停止") if on else i18n.t("💬 問"))
        self.txt_ask.setEnabled(not on)
        self._set_buttons()

    def _qa_on_endpoint(self, seq: int, ep, err: str) -> None:
        if seq != self._qa_seq:
            return
        if ep is None:
            self._qa_keywords(QA_NO_LLM_TEXT)
            return
        s = self._qa_session
        if ep.is_cloud and not self._qa_cloud_ok.get(s.stamp):
            ok = bool(self._ask_cloud(self, ep, len(self._qa_entries)))
            if seq != self._qa_seq:
                return
            if not ok:  # 不同意＝這次什麼都不送；下次再問會再問一次（U9：取消不會鎖住功能）
                self._qa_keywords(QA_NO_CLOUD_TEXT)
                return
            self._qa_cloud_ok[s.stamp] = True
        self._qa_ep = ep
        self._qa_html(_z(f"正在問 {ep.label}…", f"Asking {ep.label}…"))
        bot = qa.MeetingQA(lambda prompt, stop: self._qa_request(ep, prompt, stop))
        self._qa_bot = bot
        entries, q, script = self._qa_entries, self._qa_question, self._zh_script()

        def work() -> None:
            try:
                a = bot.ask(entries, q, script, progress=lambda st, i, n: self._relay.progress.emit(seq, st, i, n))
                self._relay.done.emit(seq, a, "")
            except ms.SummaryCancelled:
                self._relay.done.emit(seq, None, "cancelled")
            except Exception as exc:  # noqa: BLE001
                _log.warning("Meeting QA failed: %s", type(exc).__name__)
                self._relay.done.emit(seq, None, type(exc).__name__)

        threading.Thread(target=work, name="meeting-qa", daemon=True).start()

    def _qa_on_progress(self, seq: int, stage: str, i: int, n: int) -> None:
        if seq != self._qa_seq:
            return
        label = getattr(self, "_qa_ep", None)
        who = label.label if label is not None else ""
        if stage == "scan":
            msg = _z(f"相關的句子裡沒找到，整場一段一段找（{min(i + 1, n)}／{n}）…（{who}）",
                     f"Not in the closest lines; going through the whole meeting ({min(i + 1, n)}/{n})… ({who})")
        elif stage == "keywords":
            msg = _z(f"找相關的句子…（{who}）", f"Finding the related lines… ({who})")
        else:
            msg = _z(f"正在問 {who}…", f"Asking {who}…")
        self._qa_html(msg)

    def _qa_on_done(self, seq: int, a, err: str) -> None:
        if seq != self._qa_seq:
            return
        self._qa_busy(False)
        self._qa_bot = None
        if a is None:
            if err == "cancelled":
                self._qa_html(i18n.t("已停止。"))
                return
            self._qa_keywords(_z(f"模型沒有回答（{err}）。請確認模型還開著再問一次；先用關鍵字找：",
                                 f"The model did not answer ({err}). Check that it is still running and ask again; keyword search for now:"))
            return
        self.qa_last = a
        _log.info("Meeting QA: route=%s calls=%d lines_sent=%d cites=%d not_found=%s uncited=%s took=%.1fs",
                  a.route, a.calls, a.lines_sent, len(a.cites), a.not_found, a.uncited, a.took_s)
        lines = qa.qa_lines(self._qa_entries)
        parts = []
        if a.not_found or not a.text:
            parts.append("<p><b>" + html.escape(i18n.t("這場會議裡沒找到答案。")) + "</b></p>")
            hits = qa.keyword_hits(self._qa_entries, self._qa_question, 8)
            if hits:
                parts.append(self._qa_list(i18n.t("可能相關的句子（點一下跳過去）："), hits, lines))
        else:
            parts.append("<p><b>" + self._qa_linkify(a.text) + "</b></p>")
            if a.uncited:
                parts.append("<p style='color:#d97706'>" + html.escape(i18n.t("模型沒有標出處，請自己對照逐字稿確認。")) + "</p>")
            if a.cites:
                parts.append(self._qa_list(i18n.t("出處（點一下跳到那句）："), a.cites, lines))
        ep = getattr(self, "_qa_ep", None)
        if ep is not None:
            parts.append("<p style='color:gray'>" + html.escape(_z(f"{ep.label}・AI 回答可能有錯，請點出處對照原句",
                                                                    f"{ep.label} · AI answers can be wrong; check the source lines")) + "</p>")
        self.ans.setVisible(True)
        self.ans.setHtml("".join(parts))
        if a.cites:
            self.jump_to(a.cites[0])

    def _qa_keywords(self, note: str) -> None:
        self._qa_busy(False)
        hits = qa.keyword_hits(self._qa_entries, self._qa_question, 10)
        lines = qa.qa_lines(self._qa_entries)
        body = [f"<p>{html.escape(i18n.t(note))}</p>"]
        if hits:
            body.append(self._qa_list("", hits, lines))
        else:
            body.append("<p>" + html.escape(i18n.t("關鍵字也找不到。換個說法，或改用上面的「搜尋」。")) + "</p>")
        self.ans.setVisible(True)
        self.ans.setHtml("".join(body))
        self.qa_keyword_hits = hits

    def _qa_html(self, text: str) -> None:
        self.ans.setVisible(True)
        self.ans.setHtml(f"<p style='color:gray'>{html.escape(text)}</p>")

    @staticmethod
    def _qa_linkify(text: str) -> str:
        out = html.escape(text)
        return qa._CITE_RE.sub(lambda m: "[" + ", ".join(f"<a href='line:{n.strip()}'>{n.strip()}</a>"
                                                         for n in m.group(1).split(",")) + "]", out)

    @staticmethod
    def _qa_list(title: str, nums: List[int], lines: Dict[int, str]) -> str:
        rows = [f"<p style='color:gray'>{html.escape(title)}</p>"] if title else []
        for n in nums:
            if n in lines:
                rows.append(f"<div><a href='line:{n}'>{html.escape(lines[n])}</a></div>")
        return "".join(rows)

    def _qa_link(self, url: QUrl) -> None:
        s = url.toString()
        if s.startswith("line:") and s[5:].isdigit():
            self.jump_to(int(s[5:]))

    def jump_to(self, n: int) -> None:
        """出處：切到問的那場，捲到第 n 句（1 起算）並標起來。"""
        s = self._qa_session
        if s is None:
            return
        if not self._hits and s in self._sessions:
            self.list.blockSignals(True)
            self.list.setCurrentRow(self._sessions.index(s))
            self.list.blockSignals(False)
        self._current = s
        self.focused_line = n
        self._render(focus=n - 1)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.qa_busy:
            self._qa_stop()
        super().closeEvent(event)

    def present(self) -> None:
        """顯示（已開著就拉到前面）並重新載入。"""
        self.show()
        self.raise_()
        self.activateWindow()
        self.reload()
