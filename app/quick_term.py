"""快速加入專有名詞：點選字幕中的詞 → （選填譯法）→ Enter。

入口：右鍵字幕卡片、全域快捷鍵 Ctrl+Alt+G（帶入剪貼簿文字或最新一句字幕）、逐字稿視窗選取文字後右鍵。
譯法留空 = 保留原文不翻譯（縮寫、產品代號最常見）。詞彙表同時用於 Whisper 辨識提示與所有翻譯引擎。
"""
from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import i18n, window_memory
from .i18n_qt import put as i18n_put

_TOKEN_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9.+#&'_\-]*"  # 英數詞（含 C++、Wi-Fi、v2.1）
    r"|[㐀-鿿]"  # 中文逐字（可連續點選組成詞）
    r"|[぀-ヿ]+"  # 日文假名
    r"|[가-힯]+"  # 韓文
)
_CJK_RE = re.compile(r"[㐀-鿿぀-ヿ가-힯]")


def tokenize(text: str) -> List[str]:
    return _TOKEN_RE.findall(text or "")


def join_tokens(tokens: List[str], indices: List[int]) -> str:
    """把選取的詞依原順序組起來：相鄰英數詞以空白連接，中日韓字直接相連；不相鄰的片段以空白分隔。"""
    out = ""
    prev = None
    for i in sorted(set(indices)):
        tok = tokens[i]
        if prev is None:
            out = tok
        elif i == prev + 1 and _CJK_RE.search(tok[:1]) and _CJK_RE.search(tokens[prev][-1:]):
            out += tok
        else:
            out += " " + tok
        prev = i
    return out.strip()


def clean_term(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    return t.strip(" .,;:!?，。；：！？、「」『』（）()[]\"'")


class QuickTermDialog(QDialog):
    def __init__(
        self,
        glossary: Dict[str, str],
        on_save: Callable[[str, str], None],
        original: str = "",
        translation: str = "",
        preset_term: str = "",
        stylesheet: str = "",
        parent: Optional[QWidget] = None,
        on_misheard: Optional[Callable[[List[str], str], None]] = None,
        target_lang: str = "zh-TW",
        lookup_fn: Optional[Callable[[str, str], list]] = None,
        recent_texts: Optional[List[str]] = None,
        dict_host: Optional[object] = None,
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self._target_lang = target_lang
        self._lookup_fn = lookup_fn  # v3.25：測試可換掉；None＝term_lookup.lookup
        # v3.26 本機辭典：installed()／lookup(term, target)／hint_wanted()／start_download()／set_hint_off()；None＝沒有辭典功能（跟 3.25 一樣）
        self._dict_host = dict_host
        self._recent_texts = list(recent_texts or [])  # v3.25：最近的字幕原文，用來找「常誤聽為」候選（本機比對）
        self._heard_checks: List[QCheckBox] = []
        self._glossary = glossary
        self._on_save = on_save
        self._on_misheard = on_misheard  # v3.15：「常誤聽為」寫進辨識修正（learning.asr_fixes）
        self._tokens = tokenize(original)
        self.setWindowTitle("加入專有名詞")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self.resize(560, 380 if self._tokens else 220)

        root = QVBoxLayout(self)
        if self._tokens:
            hint = QLabel("點選字幕中的詞（可連續點選多個組成詞彙），再按 Enter 加入：")
            hint.setWordWrap(True)
            root.addWidget(hint)
            self.lst_tokens = QListWidget()
            self.lst_tokens.setViewMode(QListView.ViewMode.ListMode)
            self.lst_tokens.setFlow(QListView.Flow.LeftToRight)
            self.lst_tokens.setWrapping(True)
            self.lst_tokens.setResizeMode(QListView.ResizeMode.Adjust)
            self.lst_tokens.setSpacing(3)
            self.lst_tokens.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
            self.lst_tokens.setMaximumHeight(130)
            for tok in self._tokens:
                QListWidgetItem(tok, self.lst_tokens)
            self.lst_tokens.itemSelectionChanged.connect(self._on_tokens_selected)
            root.addWidget(self.lst_tokens)
            if translation:
                lbl_tr = QLabel(f"譯文：{translation}")
                lbl_tr.setWordWrap(True)
                root.addWidget(lbl_tr)
        else:
            self.lst_tokens = None

        form = QFormLayout()
        self.txt_term = QLineEdit(clean_term(preset_term))
        self.txt_term.setPlaceholderText("例如：EVT、PCB、人名、產品代號")
        self.txt_value = QLineEdit()
        self.txt_value.setPlaceholderText("留空＝保留原文不翻譯；或輸入希望的譯法（例如 工程驗證測試）")
        form.addRow("專有名詞：", self.txt_term)
        # v3.25 線上查譯名：按了才查（按＝同意送出），只送上面那一個詞；結果點了才填，不自動填
        self.btn_lookup = QPushButton("🔎 線上查譯名")
        self.btn_lookup.setAutoDefault(False)
        self.btn_lookup.setToolTip("到 Wikidata／維基百科查常見譯名。只會送出上面「專有名詞」那一個詞，不會送出字幕或逐字稿。")
        value_row = QHBoxLayout()
        value_row.addWidget(self.txt_value, 1)
        value_row.addWidget(self.btn_lookup)
        form.addRow("譯法：", value_row)
        self.txt_misheard = QLineEdit()
        self.txt_misheard.setPlaceholderText("選填：辨識常聽錯成什麼，用逗號分隔（例如 Ava、阿佛）")
        self.txt_misheard.setToolTip("之後辨識出這些寫法會自動改成上面的專有名詞（只存在這台電腦，可在設定「管理學到的修正」刪除）")
        if on_misheard is not None:
            form.addRow("常誤聽為：", self.txt_misheard)
        else:
            self.txt_misheard.hide()
        root.addLayout(form)
        # v3.25「常誤聽為」候選：字幕裡出現過、聽起來像這個詞的寫法。只是勾選框，預設不勾；勾了才會加入
        self.box_heard = QWidget()
        heard_col = QVBoxLayout(self.box_heard)
        heard_col.setContentsMargins(0, 0, 0, 0)
        heard_col.addWidget(QLabel("最近的字幕裡像這個詞的寫法（勾選才會加進「常誤聽為」）："))
        self._heard_row = QHBoxLayout()
        self._heard_row.addStretch()
        heard_col.addLayout(self._heard_row)
        self.box_heard.hide()
        root.addWidget(self.box_heard)
        self.lbl_lookup = QLabel("")
        self.lbl_lookup.setWordWrap(True)
        self.lbl_lookup.hide()
        root.addWidget(self.lbl_lookup)
        self.lst_lookup = QListWidget()
        self.lst_lookup.setMaximumHeight(150)
        self.lst_lookup.setProperty("i18n_skip", True)
        self.lst_lookup.hide()
        self.lst_lookup.itemClicked.connect(self._pick_lookup)
        self.lst_lookup.itemActivated.connect(self._pick_lookup)
        root.addWidget(self.lst_lookup)
        # v3.26：有本機辭典時「🔎 查譯名」只查本機（不連網）；要查維基再按這顆（按了才送出那一個詞）
        self.btn_online = QPushButton("🌐 線上再查（維基）")
        self.btn_online.setAutoDefault(False)
        self.btn_online.setToolTip("到 Wikidata／維基百科查常見譯名。只會送出上面「專有名詞」那一個詞，不會送出字幕或逐字稿。")
        self.btn_online.hide()
        root.addWidget(self.btn_online, 0, Qt.AlignmentFlag.AlignLeft)
        # v3.26：還沒有本機辭典時，第一次查譯名順便問一次要不要下載（使用者按了才下載；按「不用了」就不再問）
        self.box_dict_hint = QWidget()
        hint_row = QHBoxLayout(self.box_dict_hint)
        hint_row.setContentsMargins(0, 0, 0, 0)
        self.lbl_dict_hint = QLabel("📖 下載本機辭典後，查譯名不用連網、也比較快（國教院學術名詞＋CC-CEDICT，下載約 40 MB，裝好約佔 94 MB）。")
        self.lbl_dict_hint.setWordWrap(True)
        self.btn_dict_get = QPushButton("下載辭典")
        self.btn_dict_get.setAutoDefault(False)
        self.btn_dict_skip = QPushButton("不用了")
        self.btn_dict_skip.setAutoDefault(False)
        hint_row.addWidget(self.lbl_dict_hint, 1)
        hint_row.addWidget(self.btn_dict_get)
        hint_row.addWidget(self.btn_dict_skip)
        self.box_dict_hint.hide()
        root.addWidget(self.box_dict_hint)
        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        btns = QHBoxLayout()
        self.btn_keep = QPushButton("保留原文")
        self.btn_keep.setToolTip("譯法填入與原文相同（翻譯時保留這個詞不翻）")
        self.btn_save = QPushButton("加入 (Enter)")
        self.btn_save.setDefault(True)
        self.btn_cancel = QPushButton("取消")
        btns.addWidget(self.btn_keep)
        btns.addStretch()
        btns.addWidget(self.btn_save)
        btns.addWidget(self.btn_cancel)
        root.addLayout(btns)

        self.btn_keep.clicked.connect(lambda: self.txt_value.setText(self.txt_term.text().strip()))
        self.btn_save.clicked.connect(self._save)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_lookup.clicked.connect(lambda: self._run_lookup())
        self.btn_online.clicked.connect(lambda: self._run_lookup(online=True))
        self.btn_dict_get.clicked.connect(self._get_dicts)
        self.btn_dict_skip.clicked.connect(self._skip_dicts)
        self._refresh_lookup_button()
        self.txt_term.textChanged.connect(self._refresh_status)
        self.txt_term.returnPressed.connect(self._save)
        self.txt_value.returnPressed.connect(self._save)
        self.txt_misheard.returnPressed.connect(self._save)
        self.txt_misheard.textChanged.connect(self._refresh_status)
        self._refresh_status()
        (self.txt_value if self.txt_term.text() else (self.lst_tokens or self.txt_term)).setFocus()

    def _on_tokens_selected(self) -> None:
        idx = [self.lst_tokens.row(it) for it in self.lst_tokens.selectedItems()]
        self.txt_term.setText(join_tokens(self._tokens, idx))

    def _existing_key(self, term: str) -> Optional[str]:
        low = term.lower()
        for k in self._glossary:
            if k.strip().lower() == low:
                return k
        return None

    def _refresh_status(self) -> None:
        term = clean_term(self.txt_term.text())
        key = self._existing_key(term) if term else None
        if key is not None:
            i18n_put(self.lbl_status, f"已在詞彙表：{key} → {self._glossary[key]}（加入會更新譯法）")
            if not self.txt_value.text():
                self.txt_value.setPlaceholderText(i18n.t(f"目前：{self._glossary[key]}（留空＝保留原文）"))
        else:
            i18n_put(self.lbl_status, "")
        bad = [f"「{m}」{why}" for m, why in self._misheard_items(term) if why]
        if bad:
            i18n_put(self.lbl_status, (self.lbl_status.text() + "\n" if self.lbl_status.text() else "") + "常誤聽為不收：" + "；".join(bad))
        self.btn_save.setEnabled(bool(term))
        self.btn_lookup.setEnabled(bool(term))
        self.btn_online.setEnabled(bool(term))
        self._refresh_heard(term)

    # ---- v3.25「常誤聽為」候選 ----
    def _refresh_heard(self, term: str) -> None:
        if self._on_misheard is None or not self._recent_texts:
            return
        from .misheard_suggest import suggest

        found = suggest(term, self._recent_texts) if term else []
        if found == [c.text() for c in self._heard_checks]:
            return
        ticked = {c.text() for c in self._heard_checks if c.isChecked()}
        for c in self._heard_checks:
            self._heard_row.removeWidget(c)
            c.deleteLater()
        self._heard_checks = []
        for i, text in enumerate(found):
            box = QCheckBox(text)
            box.setProperty("i18n_skip", True)  # 是字幕上的字，不翻譯
            box.setChecked(text in ticked)  # 使用者勾過的保留；新出現的一律不勾
            self._heard_row.insertWidget(i, box)
            self._heard_checks.append(box)
        self.box_heard.setVisible(bool(found))

    # ---- v3.25 線上查譯名 ----
    def _dict_ready(self) -> bool:
        """這台電腦上有沒有裝好的本機辭典（v3.26）。"""
        try:
            return bool(self._dict_host is not None and self._dict_host.installed())
        except Exception:  # noqa: BLE001 — 辭典壞了就當沒有，照舊線上查
            return False

    def _refresh_lookup_button(self) -> None:
        """有本機辭典：按鈕是「🔎 查譯名」（只查本機）；沒有：跟 3.25 一樣「🔎 線上查譯名」。"""

        if self._dict_ready():
            self.btn_lookup.setText(i18n.t("🔎 查譯名"))
            self.btn_lookup.setToolTip(i18n.t("先查這台電腦上的辭典，不連網、不送出任何東西。要查維基請再按「線上再查」。"))
        else:
            self.btn_lookup.setText(i18n.t("🔎 線上查譯名"))
            self.btn_lookup.setToolTip(i18n.t("到 Wikidata／維基百科查常見譯名。只會送出上面「專有名詞」那一個詞，不會送出字幕或逐字稿。"))

    def _run_lookup(self, online: bool = False) -> None:
        """查譯名。有本機辭典：先只查本機（不連網）；「線上再查」或沒有辭典時才把「專有名詞」欄那一個詞送去維基。

        結果列成清單，不動「譯法」；線上的結果接在本機結果後面。
        """
        from . import term_lookup, ui_async

        term = clean_term(self.txt_term.text())
        if not term or ui_async.busy():
            return
        local = (not online) and self._dict_ready()
        target = self._target_lang
        self.btn_lookup.setEnabled(False)
        self.btn_online.setEnabled(False)
        if not online:
            self.lst_lookup.clear()
            self.lst_lookup.hide()
        self._show_lookup_note("查詢中…")
        try:
            if local:
                host = self._dict_host
                found = ui_async.run_off_ui(lambda: host.lookup(term, target), name="term-dict")
            else:
                fn = self._lookup_fn or term_lookup.lookup
                found = ui_async.run_off_ui(lambda: fn(term, target), name="term-lookup")
        except term_lookup.LookupFailed as exc:
            msg = i18n.t(exc.message)
            if exc.retry_after_s:
                msg += i18n.t(f"（約 {exc.retry_after_s} 秒後可以再試）")
            self._show_lookup_note(msg, translated=True)
            self._after_lookup(local)
            return
        except Exception:  # noqa: BLE001 — 查詢失敗不能影響加詞
            self._show_lookup_note(term_lookup.MSG_BAD)
            self._after_lookup(local)
            return
        finally:
            has_term = bool(clean_term(self.txt_term.text()))
            self.btn_lookup.setEnabled(has_term)
            self.btn_online.setEnabled(has_term)
        have = {self.lst_lookup.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.lst_lookup.count())}
        added = 0
        for cand in found or []:
            if cand.text in have:
                continue
            have.add(cand.text)
            added += 1
            source = i18n.t(cand.source)
            line = cand.text + (f"　{cand.note}" if cand.note else "") + f"　〔{source}〕"
            item = QListWidgetItem(line, self.lst_lookup)
            item.setData(Qt.ItemDataRole.UserRole, cand.text)
            item.setToolTip(cand.url)
        self.lst_lookup.setVisible(self.lst_lookup.count() > 0)
        if local:
            self._show_lookup_note(f"本機辭典找到 {added} 個候選，點一個填入「譯法」（可以再改）：" if added
                                   else "本機辭典沒有這個詞，可以按「線上再查」，或直接輸入譯法。")
        elif added:
            self._show_lookup_note(f"找到 {self.lst_lookup.count()} 個候選，點一個填入「譯法」（可以再改）：")
        elif self.lst_lookup.count():
            self._show_lookup_note("線上沒有更多候選。")
        else:
            self._show_lookup_note("查無結果，請直接輸入譯法。")
        self._after_lookup(local)

    def _after_lookup(self, local: bool) -> None:
        """查完本機 → 露出「線上再查」；查完線上 → 收起來，而且還沒有辭典時問一次要不要下載。"""
        self.btn_online.setVisible(local)
        if local or self._dict_host is None:
            return
        try:
            want = bool(self._dict_host.hint_wanted())
        except Exception:  # noqa: BLE001
            want = False
        if want:
            self.box_dict_hint.show()

    def _get_dicts(self) -> None:
        """使用者按「下載辭典」：在背景下載（可以繼續加詞），完成後系統匣通知。"""

        try:
            self._dict_host.start_download()
        except Exception:  # noqa: BLE001
            return
        self.btn_dict_get.hide()
        self.btn_dict_skip.hide()
        self.lbl_dict_hint.setText(i18n.t("📖 辭典下載中，可以繼續加詞。完成後會通知，之後按「查譯名」就先查本機辭典。"))

    def _skip_dicts(self) -> None:
        try:
            self._dict_host.set_hint_off()
        except Exception:  # noqa: BLE001
            pass
        self.box_dict_hint.hide()

    def _show_lookup_note(self, text: str, translated: bool = False) -> None:

        self.lbl_lookup.setText(text if translated else i18n.t(text))
        self.lbl_lookup.show()

    def _pick_lookup(self, item: QListWidgetItem) -> None:
        value = item.data(Qt.ItemDataRole.UserRole)
        if value:
            self.txt_value.setText(str(value))
            self.txt_value.setFocus()

    def _misheard_items(self, term: str) -> List[tuple]:
        from .learning import confusion_problem

        raw = [m.strip() for m in re.split(r"[,，、;；]", self.txt_misheard.text()) if m.strip()]
        for box in self._heard_checks:  # v3.25：勾選的候選跟手打的一起（不重複）
            if box.isChecked() and box.text() not in raw:
                raw.append(box.text())
        return [(m, confusion_problem(m, term)) for m in raw]

    def _save(self) -> None:
        term = clean_term(self.txt_term.text())
        if not term:
            self.txt_term.setFocus()
            return
        value = self.txt_value.text().strip() or term
        old = self._existing_key(term)
        self._on_save(old or term, value)
        good = [m for m, why in self._misheard_items(term) if not why]
        if good and self._on_misheard is not None:
            self._on_misheard(good, old or term)
        self.accept()
