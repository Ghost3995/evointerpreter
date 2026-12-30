"""v3.44 會議小幫手的兩個小視窗：「剛剛講了什麼」（RecapDialog）與快速回話（QuickReplyDialog）。

兩個都是一般視窗（show，不是 exec：開著時字幕照常更新，也不會卡住任何事件處理，#70 的教訓），
慢的事（找 LLM、問 LLM、翻譯）都在背景執行緒做，結果用 Qt 訊號送回畫面。記住位置與大小（U35）。
logs 只記次數與種類，不記會議內容（U15）。
"""
from __future__ import annotations

import threading
from typing import Callable, List, Optional, Tuple

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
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

from . import i18n, meeting_helper, window_memory
from . import meeting_summary as ms
from .diagnostics import get_logger

_log = get_logger("tlt.helper")

NO_LINES_TEXT = "最近 5 分鐘還沒有字幕。開始監聽、有人講話之後再按一次。"
NO_LLM_TEXT = ("「剛剛講了什麼」需要一個大型語言模型，但目前沒有找到可用的：開啟 LM Studio 或 Ollama 並載入模型（資料不離開電腦），"
               "或在「設定 → 翻譯」選 OpenAI／Gemini 等並填 API 金鑰。")
NO_CLOUD_TEXT = "沒有同意送到雲端，這場會議不整理。按「重新整理」可以再選一次。"


def cloud_confirm_text(ep: ms.SummaryEndpoint, lines: int) -> str:
    return (f"「剛剛講了什麼」會把最近 5 分鐘的逐字稿（{lines} 句）傳送到雲端服務整理重點：\n{ep.label}\n\n"
            "會議內容會離開這台電腦，並依該服務的條款處理。這場會議要使用嗎？\n（每場會議都會再問一次）")


class _Relay(QObject):
    endpoint = Signal(object, object)  # (SummaryEndpoint 或 None, 錯誤文字)
    done = Signal(int, str, str)  # (請求編號, 重點, 錯誤文字)
    translated = Signal(int, str, str, str)  # (請求編號, 譯文, 對方語言, 錯誤文字)


class RecapDialog(QDialog):
    """按一下：最近 5 分鐘 → 已設定的 LLM → 幾條重點。雲端每場會議先問一次（U9），取消不會鎖住功能。"""

    def __init__(self, get_lines: Callable[[], List[str]], resolve: Callable[[], ms.SummaryEndpoint],
                 cloud_ok: Callable[[], Optional[bool]], set_cloud_ok: Callable[[bool], None],
                 ask_cloud: Callable[[QWidget, ms.SummaryEndpoint, int], bool], zh: Callable[[], bool],
                 lang_name: Callable[[], str], stylesheet: str = "",
                 request: Optional[Callable[[ms.SummaryEndpoint, str, Callable[[], bool]], str]] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)
        self.setWindowTitle("🗒 剛剛講了什麼")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self._get_lines, self._resolve = get_lines, resolve
        self._cloud_ok, self._set_cloud_ok, self._ask_cloud = cloud_ok, set_cloud_ok, ask_cloud
        self._zh, self._lang_name = zh, lang_name
        self._request = request or (lambda ep, prompt, stop: ms._chat(ep, prompt, stop))
        self._relay = _Relay(self)
        self._relay.endpoint.connect(self._on_endpoint)
        self._relay.done.connect(self._on_done)
        self._seq = 0
        self._cancel = False
        self._lines: List[str] = []
        self.busy = False
        self.endpoint: Optional[ms.SummaryEndpoint] = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setObjectName("recapStatus")
        lay.addWidget(self.lbl_status)
        self.txt = QPlainTextEdit()
        self.txt.setObjectName("recapText")
        self.txt.setReadOnly(True)
        self.txt.setProperty("i18n_skip", True)  # 重點是 LLM 寫的內容，不是介面文字
        self.txt.setMinimumSize(420, 200)
        lay.addWidget(self.txt, 1)
        row = QHBoxLayout()
        self.btn_refresh = QPushButton("🔄 重新整理")
        self.btn_refresh.setObjectName("recapRefresh")
        self.btn_copy = QPushButton("📋 複製")
        self.btn_copy.setObjectName("recapCopy")
        btn_close = QPushButton("關閉")
        row.addWidget(self.btn_refresh)
        row.addWidget(self.btn_copy)
        row.addStretch(1)
        row.addWidget(btn_close)
        lay.addLayout(row)
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_copy.clicked.connect(lambda: QApplication.clipboard().setText(self.txt.toPlainText()))
        btn_close.clicked.connect(self.close)
        self.resize(520, 340)

    def _status(self, text: str) -> None:
        self.lbl_status.setText(i18n.t(text))

    def closeEvent(self, event) -> None:  # noqa: N802
        self._cancel = True  # 串流中的請求在下一段回來時停掉
        super().closeEvent(event)

    def refresh(self) -> None:
        """重新抓最近 5 分鐘並整理（開窗時、按「重新整理」）。"""
        self._cancel = False
        self._seq += 1
        self._lines = list(self._get_lines())
        if len(self._lines) < meeting_helper.RECAP_MIN_LINES:
            self.busy = False
            self.txt.setPlainText("")
            self._status(NO_LINES_TEXT)
            return
        self.busy = True
        self.btn_refresh.setEnabled(False)
        self._status("正在找可以用的大型語言模型…")
        seq = self._seq

        def find() -> None:
            try:
                ep = self._resolve()
                self._relay.endpoint.emit((seq, ep), None)
            except Exception as exc:  # noqa: BLE001
                if not isinstance(exc, ms.SummaryUnavailable):
                    _log.warning("Recap endpoint lookup failed: %s", type(exc).__name__)
                self._relay.endpoint.emit((seq, None), NO_LLM_TEXT)

        threading.Thread(target=find, name="recap-endpoint", daemon=True).start()

    def _on_endpoint(self, pair, err) -> None:
        seq, ep = pair
        if seq != self._seq:
            return
        if ep is None:
            self._finish()
            self._status(err or NO_LLM_TEXT)
            return
        self.endpoint = ep
        if ep.is_cloud:
            ok = self._cloud_ok()
            if ok is None or ok is False:
                ok = bool(self._ask_cloud(self, ep, len(self._lines)))
                self._set_cloud_ok(ok)
            if not ok:
                self._finish()
                self._status(NO_CLOUD_TEXT)
                return
        self._status(f"整理最近 5 分鐘（{len(self._lines)} 句）中…（{ep.label}）")
        prompt = meeting_helper.recap_prompt(self._lines, self._zh(), self._lang_name())

        def work() -> None:
            try:
                out = meeting_helper.tidy_recap(self._request(ep, prompt, lambda: self._cancel))
                self._relay.done.emit(seq, out, "" if out.strip() else "模型沒有回覆內容，請按「重新整理」再試一次。")
            except ms.SummaryCancelled:
                self._relay.done.emit(seq, "", "")
            except Exception as exc:  # noqa: BLE001
                _log.warning("Recap request failed: %s", type(exc).__name__)
                self._relay.done.emit(seq, "", f"整理失敗：{type(exc).__name__}。請確認模型還開著，再按「重新整理」。")

        threading.Thread(target=work, name="recap", daemon=True).start()

    def _on_done(self, seq: int, text: str, err: str) -> None:
        if seq != self._seq:
            return
        self._finish()
        if err:
            self._status(err)
            return
        self.txt.setPlainText(text)
        label = self.endpoint.label if self.endpoint else ""
        self._status(f"最近 5 分鐘（{len(self._lines)} 句）的重點（{label}）")

    def _finish(self) -> None:
        self.busy = False
        self.btn_refresh.setEnabled(True)


class QuickReplyDialog(QDialog):
    """打我的語言 → 翻成對方的語言（管線的反向翻譯器）→ 複製或念給對方聽。只翻譯、不送出任何東西：貼上和送出是使用者自己做。"""

    def __init__(self, translate: Callable[[str], Tuple[str, str]], speak: Optional[Callable[[str], bool]],
                 can_speak: Callable[[str], bool], lang_label: Callable[[str], str], stylesheet: str = "",
                 parent: Optional[QWidget] = None, save_phrase: Optional[Callable[[str], bool]] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)
        self.setWindowTitle("💬 快速回話")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self._translate, self._speak, self._can_speak, self._lang_label = translate, speak, can_speak, lang_label
        self._save_phrase = save_phrase
        self._relay = _Relay(self)
        self._relay.translated.connect(self._on_translated)
        self._seq = 0
        self.busy = False
        self.out_lang = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        lay.addWidget(QLabel("打你想說的話（中文）："))
        self.inp = QPlainTextEdit()
        self.inp.setObjectName("replyInput")
        self.inp.setProperty("i18n_skip", True)
        self.inp.setMinimumSize(420, 80)
        lay.addWidget(self.inp, 1)
        row1 = QHBoxLayout()
        self.btn_tr = QPushButton("🌐 翻譯（Ctrl+Enter）")
        self.btn_tr.setObjectName("replyTranslate")
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("replyStatus")
        row1.addWidget(self.btn_tr)
        self.btn_save = QPushButton("⭐ 存成常用片語")  # v3.54：之後「💡 建議回答」沒有 LLM 時列出來
        self.btn_save.setObjectName("replySavePhrase")
        self.btn_save.setVisible(save_phrase is not None)
        self.btn_save.clicked.connect(self.save_phrase)
        row1.addWidget(self.btn_save)
        row1.addWidget(self.lbl_status, 1)
        lay.addLayout(row1)
        self.out = QPlainTextEdit()
        self.out.setObjectName("replyOutput")
        self.out.setProperty("i18n_skip", True)  # 譯文可以自己再改，改過的照複製／照念
        self.out.setMinimumSize(420, 80)
        lay.addWidget(self.out, 1)
        row2 = QHBoxLayout()
        self.btn_copy = QPushButton("📋 複製")
        self.btn_copy.setObjectName("replyCopy")
        self.btn_speak = QPushButton("🔊 念給對方")
        self.btn_speak.setObjectName("replySpeak")
        btn_close = QPushButton("關閉")
        row2.addWidget(self.btn_copy)
        row2.addWidget(self.btn_speak)
        row2.addStretch(1)
        row2.addWidget(btn_close)
        lay.addLayout(row2)
        self.out.textChanged.connect(self._sync_buttons)
        self.btn_tr.clicked.connect(self.translate_now)
        self.btn_copy.clicked.connect(self.copy)
        self.btn_speak.clicked.connect(self.speak)
        btn_close.clicked.connect(self.close)
        for seq in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(seq), self.inp, activated=self.translate_now)
        self._sync_buttons()
        self.resize(500, 320)

    def _sync_buttons(self) -> None:
        has = bool(self.out.toPlainText().strip())
        self.btn_copy.setEnabled(has)
        ok = has and self._speak is not None and self._can_speak(self.out_lang)
        self.btn_speak.setEnabled(ok)
        self.btn_speak.setToolTip(i18n.t("念英文給對方聽（Teams 麥克風選 CABLE Output 時對方聽得到）")
                                  if self._can_speak(self.out_lang) else i18n.t("語音只會念英文；譯文不是英文時不能念"))

    def translate_now(self) -> None:
        text = meeting_helper.reply_ready(self.inp.toPlainText())
        if text is None:
            self.lbl_status.setText(i18n.t("先打要說的話"))
            return
        self._seq += 1
        seq = self._seq
        self.busy = True
        self.btn_tr.setEnabled(False)
        self.lbl_status.setText(i18n.t("翻譯中…"))

        def work() -> None:
            try:
                out, lang = self._translate(text)
                self._relay.translated.emit(seq, out or "", lang or "", "" if (out or "").strip() else "沒有翻出來，請再試一次")
            except Exception as exc:  # noqa: BLE001
                _log.warning("Quick reply translation failed: %s", type(exc).__name__)
                self._relay.translated.emit(seq, "", "", f"翻譯失敗：{type(exc).__name__}")

        threading.Thread(target=work, name="quick-reply", daemon=True).start()

    def _on_translated(self, seq: int, text: str, lang: str, err: str) -> None:
        if seq != self._seq:
            return
        self.busy = False
        self.btn_tr.setEnabled(True)
        if err:
            self.lbl_status.setText(i18n.t(err))
        else:
            self.out_lang = lang
            self.out.setPlainText(text)
            self.lbl_status.setText(i18n.t(f"翻成：{self._lang_label(lang)}"))
        self._sync_buttons()

    def save_phrase(self) -> None:
        text = meeting_helper.reply_ready(self.inp.toPlainText())
        if text is None:
            self.lbl_status.setText(i18n.t("先打要說的話"))
            return
        ok = bool(self._save_phrase and self._save_phrase(text))
        self.lbl_status.setText(i18n.t("⭐ 已存成常用片語" if ok else "常用片語裡已經有這句了"))

    def copy(self) -> None:
        text = self.out.toPlainText().strip()
        if text:
            QApplication.clipboard().setText(text)
            self.lbl_status.setText(i18n.t("📋 已複製，到聊天視窗貼上"))

    def speak(self) -> None:
        text = self.out.toPlainText().strip()
        if text and self._speak is not None and self._speak(text):
            self.lbl_status.setText(i18n.t("🔊 念給對方聽中"))


# ---- v3.54 被問到時給建議回答 ----
SUGGEST_NO_LLM_TEXT = "沒有找到可用的大型語言模型：先用常用回話片語（開 LM Studio／Ollama 或在設定填雲端金鑰後，會照會議內容寫建議）"
SUGGEST_NO_CLOUD_TEXT = "沒有同意送到雲端：先用常用回話片語。按「🔄 再想幾個」可以再選一次。"


def suggest_cloud_text(ep: ms.SummaryEndpoint, lines: int) -> str:
    return (f"「建議回答」會把這個問題和最近 5 分鐘的逐字稿（{lines} 句）傳送到雲端服務，請它寫幾句回答：\n{ep.label}\n\n"
            "會議內容會離開這台電腦，並依該服務的條款處理。這場會議要使用嗎？\n（每場會議都會再問一次）")


class _SuggestRelay(QObject):
    endpoint = Signal(int, object, str)  # (請求編號, SummaryEndpoint 或 None, 錯誤文字)
    replies = Signal(int, object, str)  # (請求編號, [(回答, 意思)], 錯誤文字)
    phrase = Signal(int, int, str, str)  # (請求編號, 第幾列, 譯文, 對方語言)


class SuggestReplyDialog(QDialog):
    """「❓ 問你」→ 幾句可以直接回的話（對方的語言＋我的語言的意思），每句可以複製或念給對方。
    一句固定的保守回答馬上出現；有 LLM 再加兩句照會議內容寫的；沒有 LLM（或雲端沒同意）改列常用回話片語。
    一般視窗（show，不 exec，#70）；慢的事都在背景執行緒；雲端每場會議先問（U9）；只建議，不貼上、不送出。"""

    def __init__(self, resolve: Callable[[], ms.SummaryEndpoint], cloud_ok: Callable[[], Optional[bool]],
                 set_cloud_ok: Callable[[bool], None], ask_cloud: Callable[[QWidget, ms.SummaryEndpoint, int], bool],
                 get_lines: Callable[[], List[str]], translate: Callable[[str], Tuple[str, str]],
                 reply_lang: Callable[[], str], lang_label: Callable[[str], str], zh: Callable[[], bool],
                 copy: Callable[[str], None], speak: Optional[Callable[[str], bool]], can_speak: Callable[[str], bool],
                 get_phrases: Callable[[], List[str]], set_phrases: Callable[[List[str]], None],
                 open_typing: Optional[Callable[[], None]] = None, stylesheet: str = "",
                 request: Optional[Callable[[ms.SummaryEndpoint, str, Callable[[], bool]], str]] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)
        self.setWindowTitle("💡 建議回答")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self._resolve, self._cloud_ok, self._set_cloud_ok, self._ask_cloud = resolve, cloud_ok, set_cloud_ok, ask_cloud
        self._get_lines, self._translate, self._reply_lang, self._lang_label = get_lines, translate, reply_lang, lang_label
        self._zh, self._copy, self._speak, self._can_speak = zh, copy, speak, can_speak
        self._get_phrases, self._set_phrases, self._open_typing = get_phrases, set_phrases, open_typing
        self._request = request or (lambda ep, prompt, stop: ms._chat(ep, prompt, stop, max_s=60.0))
        self._relay = _SuggestRelay(self)
        self._relay.endpoint.connect(self._on_endpoint)
        self._relay.replies.connect(self._on_replies)
        self._relay.phrase.connect(self._on_phrase)
        self._seq = 0
        self._cancel = False
        self.question = ""
        self.lang = ""
        self.mode = ""  # "llm" / "phrases"
        self.busy = False
        self.endpoint: Optional[ms.SummaryEndpoint] = None
        self.rows: List[dict] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        self.lbl_question = QLabel("")
        self.lbl_question.setObjectName("sugQuestion")
        self.lbl_question.setWordWrap(True)
        self.lbl_question.setProperty("i18n_skip", True)  # 會議裡的句子，不是介面文字
        self.lbl_question.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.lbl_question)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("sugStatus")
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)
        self.box = QVBoxLayout()
        self.box.setSpacing(6)
        lay.addLayout(self.box, 1)
        row = QHBoxLayout()
        self.btn_more = QPushButton("🔄 再想幾個")
        self.btn_more.setObjectName("sugMore")
        self.btn_phrases = QPushButton("📖 常用片語")
        self.btn_phrases.setObjectName("sugPhrases")
        self.btn_type = QPushButton("✏ 自己打")
        self.btn_type.setObjectName("sugType")
        btn_close = QPushButton("關閉")
        for b in (self.btn_more, self.btn_phrases, self.btn_type):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(btn_close)
        lay.addLayout(row)
        self.btn_more.clicked.connect(self.again)
        self.btn_phrases.clicked.connect(self.show_phrases)
        self.btn_type.clicked.connect(lambda: self._open_typing and self._open_typing())
        self.btn_type.setVisible(open_typing is not None)
        btn_close.clicked.connect(self.close)
        self.resize(560, 360)

    # ---- 列 ----
    def _clear_rows(self) -> None:
        for r in self.rows:
            r["w"].deleteLater()
        self.rows = []

    def _add_row(self, reply: str, gloss: str, kind: str, src: str = "") -> int:
        w = QWidget()
        w.setObjectName("sugRow")
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        v = QVBoxLayout()
        v.setSpacing(1)
        lbl = QLabel(reply)
        lbl.setObjectName("sugReply")
        lbl.setWordWrap(True)
        lbl.setProperty("i18n_skip", True)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        f = lbl.font()
        f.setBold(True)
        lbl.setFont(f)
        sub = QLabel(gloss)
        sub.setObjectName("sugGloss")
        sub.setWordWrap(True)
        sub.setProperty("i18n_skip", True)
        v.addWidget(lbl)
        v.addWidget(sub)
        h.addLayout(v, 1)
        b_copy = QPushButton("📋")
        b_copy.setObjectName("sugCopy")
        b_copy.setToolTip(i18n.t("複製這句，到聊天視窗貼上"))
        b_speak = QPushButton("🔊")
        b_speak.setObjectName("sugSpeak")
        h.addWidget(b_copy)
        h.addWidget(b_speak)
        i = len(self.rows)
        b_copy.clicked.connect(lambda _=False, i=i: self.copy_row(i))
        b_speak.clicked.connect(lambda _=False, i=i: self.speak_row(i))
        b_del = None
        if kind == "user":
            b_del = QPushButton("🗑")
            b_del.setObjectName("sugDelete")
            b_del.setToolTip(i18n.t("從常用片語刪掉這句"))
            b_del.clicked.connect(lambda _=False, i=i: self.delete_row(i))
            h.addWidget(b_del)
        self.box.addWidget(w)
        self.rows.append({"reply": reply, "gloss": gloss, "kind": kind, "src": src, "lang": self.lang if reply else "",
                          "w": w, "lbl": lbl, "sub": sub, "copy": b_copy, "speak": b_speak, "del": b_del})
        self._sync_row(i)
        return i

    def _sync_row(self, i: int) -> None:
        r = self.rows[i]
        has = bool(r["reply"])
        r["copy"].setEnabled(has)
        ok = has and self._speak is not None and self._can_speak(r["lang"])
        r["speak"].setEnabled(ok)
        r["speak"].setToolTip(i18n.t("念給對方聽（Teams 麥克風選 CABLE Output 時對方聽得到）")
                              if self._can_speak(r["lang"]) else i18n.t("語音只會念英文；這句不是英文時不能念"))

    def _status(self, text: str) -> None:
        self.lbl_status.setText(i18n.t(text))

    def copy_row(self, i: int) -> None:
        if 0 <= i < len(self.rows) and self.rows[i]["reply"]:
            self._copy(self.rows[i]["reply"])
            self._status("📋 已複製，到聊天視窗貼上")

    def speak_row(self, i: int) -> None:
        if 0 <= i < len(self.rows):
            r = self.rows[i]
            if r["reply"] and self._speak is not None and self._can_speak(r["lang"]) and self._speak(r["reply"]):
                self._status("🔊 念給對方聽中")

    def delete_row(self, i: int) -> None:
        if not (0 <= i < len(self.rows)) or self.rows[i]["kind"] != "user":
            return
        src = self.rows[i]["src"]
        self._set_phrases([p for p in self._get_phrases() if p != src])
        self.rows[i]["w"].hide()
        self.rows[i]["reply"] = ""
        self._status("已從常用片語刪掉")

    # ---- 流程 ----
    def closeEvent(self, event) -> None:  # noqa: N802
        self._cancel = True
        super().closeEvent(event)

    def ask(self, question: str) -> None:
        """新的問題：先放一句保守的回答，再找 LLM 寫兩句；找不到就列常用片語。"""
        self.question = (question or "").strip()
        self.lbl_question.setText(("❓ " + self.question) if self.question else "")
        self.again()

    def again(self) -> None:
        self._cancel = False
        self._seq += 1
        seq = self._seq
        self._clear_rows()
        self.lang = self._reply_lang() or "en"
        self.mode = ""
        self._add_phrase_row(meeting_helper.HOLD_REPLY, "hold", seq)
        self.busy = True
        self.btn_more.setEnabled(False)
        self._status("正在找可以用的大型語言模型…")

        def find() -> None:
            try:
                self._relay.endpoint.emit(seq, self._resolve(), "")
            except Exception as exc:  # noqa: BLE001
                if not isinstance(exc, ms.SummaryUnavailable):
                    _log.warning("Suggest endpoint lookup failed: %s", type(exc).__name__)
                self._relay.endpoint.emit(seq, None, SUGGEST_NO_LLM_TEXT)

        threading.Thread(target=find, name="suggest-endpoint", daemon=True).start()

    def _on_endpoint(self, seq: int, ep, err: str) -> None:
        if seq != self._seq:
            return
        if ep is None:
            self._phrases(seq, err or SUGGEST_NO_LLM_TEXT)
            return
        self.endpoint = ep
        lines = list(self._get_lines())
        if ep.is_cloud:
            ok = self._cloud_ok()
            if not ok:
                ok = bool(self._ask_cloud(self, ep, len(lines)))
                self._set_cloud_ok(ok)
            if not ok:
                self._phrases(seq, SUGGEST_NO_CLOUD_TEXT)
                return
        self.mode = "llm"
        self._status(f"照會議內容想回答中…（{ep.label}）")
        prompt = meeting_helper.suggest_prompt(self.question, lines, self._lang_label(self.lang) or self.lang, self._zh())
        skip = [r["reply"] for r in self.rows]

        def work() -> None:
            try:
                out = meeting_helper.parse_suggestions(self._request(ep, prompt, lambda: self._cancel), skip=skip)
                self._relay.replies.emit(seq, out, "" if out else "模型沒有給出建議：先用常用回話片語。")
            except ms.SummaryCancelled:
                self._relay.replies.emit(seq, [], "")
            except Exception as exc:  # noqa: BLE001
                _log.warning("Suggest request failed: %s", type(exc).__name__)
                self._relay.replies.emit(seq, [], f"建議失敗：{type(exc).__name__}。先用常用回話片語。")

        threading.Thread(target=work, name="suggest", daemon=True).start()

    def _on_replies(self, seq: int, items, err: str) -> None:
        if seq != self._seq:
            return
        if not items:
            if err:
                self._phrases(seq, err)
            else:
                self._done()
            return
        for reply, gloss in items:
            self._add_row(reply, gloss, "llm")
        _log.info("Suggested replies: %d", len(items))
        self._done()
        label = self.endpoint.label if self.endpoint else ""
        self._status(f"建議（{label}）：挑一句複製或念給對方；內容請自己確認")

    def show_phrases(self) -> None:
        self._seq += 1
        self._clear_rows()
        self.lang = self._reply_lang() or "en"
        self._phrases(self._seq, "常用回話片語（自己加的片語在「✏ 自己打」→「⭐ 存成常用片語」）")

    def _phrases(self, seq: int, status: str) -> None:
        self.mode = "phrases"
        shown = {r["src"] for r in self.rows}
        for zh, en, user in meeting_helper.phrase_list(self._get_phrases()):
            if zh not in shown:
                self._add_phrase_row((zh, en), "user" if user else "phrase", seq)
        self._done()
        self._status(status)

    def _add_phrase_row(self, pair, kind: str, seq: int) -> None:
        """片語（我的語言, 英文）：對方說英文就直接用英文；其他語言在背景翻。"""
        zh, en = pair
        if en and self.lang.lower().startswith("en"):
            self._add_row(en, zh, kind, zh)
            return
        i = self._add_row("", zh, kind, zh)
        self.rows[i]["lbl"].setText(i18n.t("翻譯中…"))

        def work() -> None:
            try:
                out, lang = self._translate(zh)
            except Exception as exc:  # noqa: BLE001
                _log.warning("Suggest phrase translation failed: %s", type(exc).__name__)
                out, lang = "", ""
            self._relay.phrase.emit(seq, i, (out or "").strip(), lang or "")

        threading.Thread(target=work, name="suggest-phrase", daemon=True).start()

    def _on_phrase(self, seq: int, i: int, text: str, lang: str) -> None:
        if seq != self._seq or not (0 <= i < len(self.rows)):
            return
        r = self.rows[i]
        r["reply"], r["lang"] = text, (lang or self.lang)
        r["lbl"].setText(text or i18n.t("（沒有翻出來）"))
        self._sync_row(i)

    def _done(self) -> None:
        self.busy = False
        self.btn_more.setEnabled(True)
