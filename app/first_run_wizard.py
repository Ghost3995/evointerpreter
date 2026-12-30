"""首次啟動精靈（v3.7.0）：用途 → 語言（含離線包）→ 收音測試，3 步驟完成基本設定。

- 新安裝第一次開啟時由 entry 顯示；設定「關於與支持」與系統匣可重新執行。
- 介面文字以繁體中文撰寫，英文由 i18n_qt 在顯示時翻譯；執行中改變的文字一律經 `_set_text()`
  以中文寫入再翻譯，切換介面語言時才能正確來回切換。
- 收音測試與下載進度都由事件驅動（擷取執行緒／下載回呼 → Qt Signal），不使用計時器輪詢。
"""
from __future__ import annotations

import copy
import ctypes
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import window_memory
from . import i18n
from .config import PROVIDER_PRESETS, SOURCE_LANGUAGES, TARGET_LANGUAGES, AppConfig, get_skin_palette
from .diagnostics import get_logger
from .i18n_qt import translate_widget_tree
from .local_mt import HYMT_PACK_ID
from .offline_nmt import has_nvidia, hymt_download_mb, pack_spec, packs_for_route
from .two_way import reverse_language  # noqa: F401  （精靈與舊測試沿用此名稱）

_log = get_logger("tlt.wizard")

USAGE_MEETING = "meeting"
USAGE_VIDEO = "video"
USAGE_TWO_WAY = "two_way"

_USAGES = (
    (
        USAGE_MEETING,
        "🎧  開會",
        "Teams、Zoom、Google Meet 等線上會議\n翻譯對方說的話，並顯示講者名稱",
    ),
    (
        USAGE_VIDEO,
        "🎬  看影片",
        "YouTube、串流影音、線上課程\n使用精簡半透明的電影模式",
    ),
    (
        USAGE_TWO_WAY,
        "🔁  雙向對話（對方＋我）",
        "對方的話翻給我看、我說的話翻給對方\n系統音訊＝對方、麥克風＝我，字幕以標籤與顏色區分（建議戴耳機）",
    ),
)




WHATS_NEW_VERSION = "3.48"  # 和 OverlayBridge.WHATS_NEW_VERSION 一樣（精靈介紹了到這一版為止的新功能）
LEARN_TIP = ("💡 越用越準：字幕翻錯或聽錯時，在字幕上按右鍵選「修正這句」，EI 會記住你的修正，"
             "之後同樣的字會自動改好（只存在這台電腦）。")

VOCAB_TIP = ("📓 生詞本：開會時聽到較難的英文字會自動收集（附原句、本機辭典解釋），"
             "從系統匣「📓 生詞本」打開複習或匯出（只存在這台電腦）。")

def wizard_packs(usage: str, src: str, dst: str) -> List[str]:
    """精靈建議下載的離線包（雙向對話另含反向）。"""
    out = list(packs_for_route(src, dst))
    if usage == USAGE_TWO_WAY:
        mine, other = reverse_language(src, dst)
        # 中文來源：使用者偏好繁中時用繁中包（與 Whisper 繁體輸出一致）
        mine_src = "zh-TW" if dst == "zh-TW" else mine
        for p in packs_for_route(mine_src, other):
            if p not in out:
                out.append(p)
    return out


def apply_wizard_choices(cfg: AppConfig, usage: str, src: str, dst: str, first_run: bool,
                         auto_start: Optional[bool] = None) -> AppConfig:
    """依精靈選擇產生新設定（不修改傳入的 cfg）。auto_start：v3.45「加入 Teams 會議時自動開始」的勾選（None＝不動）。"""
    new = copy.deepcopy(cfg)
    if auto_start is not None:
        new.auto_start_meeting = bool(auto_start)
    new.usage_mode = usage
    new.source_language = src
    new.target_language = dst
    if dst in ("zh-TW", "zh-CN"):
        new.last_zh_target = dst
    # 雙向對話：系統音訊＝對方、麥克風＝我（v3.8.0）；其餘用途擷取系統音訊
    new.audio_mode = "two_way" if usage == USAGE_TWO_WAY else "system_loopback"
    if usage == USAGE_TWO_WAY:
        if not new.pre_two_way_names and cfg.audio_mode != "two_way":
            new.pre_two_way_names = [bool(cfg.show_speaker_name), bool(cfg.subtitle_show_speaker_name)]
        new.subtitle_show_speaker_name = True
    elif cfg.audio_mode == "two_way":
        new.restore_names_after_two_way()  # 從雙向改成其他用途：還原名稱設定（字幕模式預設不顯示）
    if usage == USAGE_VIDEO:
        new.subtitle_mode = True
    else:
        new.subtitle_mode = False
        new.show_speaker_name = True
        new.capture_chat_speaker_names = True
    if first_run:
        # v3.20：新安裝依用途套用工具列預設（開會／雙向＝會議、看影片＝精簡），不再一開始就 16 個按鈕
        from . import toolbar_presets as tbp

        tbp.apply_to_config(new, tbp.MINIMAL if usage == USAGE_VIDEO else tbp.MEETING)
        # 新安裝：智慧自動（偵測到本機 LLM 就用 → 否則免費線上 → 斷網時改用已下載的離線包）
        new.translator_provider = "auto_best"
        new.translator_base_url = PROVIDER_PRESETS["auto_best"]["base_url"]
        new.translator_model = "auto"
        new.online_service = "auto_online"
    new.wizard_done = True
    new.whats_new_seen = WHATS_NEW_VERSION  # 精靈裡介紹過了，升級的「新功能介紹」不用再跳
    return new


def _play_test_sound() -> None:
    try:
        ctypes.windll.user32.MessageBeep(0x00000040)  # MB_ICONASTERISK：經預設輸出裝置播放（非同步）
    except Exception:
        pass


class FirstRunWizard(QDialog):
    """3 步驟首次設定精靈；按「完成」後由 `result_config()` 取得新設定。"""

    _level_sig = Signal(str, float)  # ("speaker" | "mic", 0~1)
    _device_sig = Signal(str, str)
    _error_sig = Signal(str, str)
    _dl_sig = Signal()

    def __init__(
        self,
        cfg: AppConfig,
        offline_mgr=None,
        start_download: Optional[Callable[[str, Callable[[], None]], bool]] = None,
        on_ui_language: Optional[Callable[[str], None]] = None,
        stylesheet: str = "",
        skin_id: str = "obsidian_studio",
        first_run: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self._cfg = cfg
        self._mgr = offline_mgr
        self._start_download = start_download
        self._on_ui_language = on_ui_language
        self._first_run = first_run
        self._result: Optional[AppConfig] = None
        self._captures: Dict[str, object] = {}
        self._heard: Dict[str, bool] = {}
        self._started_packs: List[str] = []
        self._closed = False

        self.setWindowTitle("首次設定精靈")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setModal(True)
        self.resize(640, 520)
        pal = get_skin_palette(skin_id)
        self.setStyleSheet(
            stylesheet
            + f"""
            QPushButton#useCard {{
                text-align: left; padding: 14px 16px; border-radius: 10px;
                border: 1px solid {pal['border']}; background: {pal['bg_card']};
            }}
            QPushButton#useCard:checked {{ border: 2px solid {pal['accent']}; background: {pal['bg_card_live']}; }}
            QLabel#wizTitle {{ font-size: 18px; font-weight: bold; }}
            QLabel#wizStep {{ color: {pal['text_secondary']}; }}
            QLabel#wizHint {{ color: {pal['text_secondary']}; }}
            QLabel#wizOk {{ color: {pal['accent']}; font-weight: bold; }}
            QFrame#wizNote {{ border: 1px solid {pal['secondary']}; border-radius: 8px; }}
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        head = QHBoxLayout()
        self.lbl_step = QLabel("")
        self.lbl_step.setObjectName("wizStep")
        head.addWidget(self.lbl_step, 1)
        head.addWidget(QLabel("介面語言："))
        self.cmb_ui_lang = QComboBox()
        self.cmb_ui_lang.setProperty("i18n_skip", True)  # v3.40：語言名稱用各自的文字，不翻譯
        for code, name, _short in i18n.UI_LANGUAGES:
            self.cmb_ui_lang.addItem(name, code)
        self.cmb_ui_lang.setCurrentIndex(max(0, self.cmb_ui_lang.findData(i18n.language())))
        self.cmb_ui_lang.currentIndexChanged.connect(lambda _i: self._on_ui_lang_changed())
        head.addWidget(self.cmb_ui_lang)
        root.addLayout(head)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_usage_page())
        self.stack.addWidget(self._build_language_page())
        self.stack.addWidget(self._build_audio_page())
        root.addWidget(self.stack, 1)

        nav = QHBoxLayout()
        self.btn_skip = QPushButton("略過，稍後再設定")
        self.btn_back = QPushButton("上一步")
        self.btn_next = QPushButton("下一步")
        self.btn_next.setDefault(True)
        self.btn_next.setMinimumWidth(120)
        nav.addWidget(self.btn_skip)
        nav.addStretch()
        nav.addWidget(self.btn_back)
        nav.addWidget(self.btn_next)
        root.addLayout(nav)
        self.btn_skip.clicked.connect(self._on_skip)
        self.btn_back.clicked.connect(lambda: self._go(self.stack.currentIndex() - 1))
        self.btn_next.clicked.connect(self._on_next)

        self._level_sig.connect(self._on_level, Qt.ConnectionType.QueuedConnection)
        self._device_sig.connect(self._on_device, Qt.ConnectionType.QueuedConnection)
        self._error_sig.connect(self._on_capture_error, Qt.ConnectionType.QueuedConnection)
        self._dl_sig.connect(self._refresh_download, Qt.ConnectionType.QueuedConnection)
        self._go(0)

    # ---------- 頁面 ----------
    def _page(self, title: str, subtitle: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        t = QLabel(title)
        t.setObjectName("wizTitle")
        lay.addWidget(t)
        s = QLabel(subtitle)
        s.setObjectName("wizHint")
        s.setWordWrap(True)
        lay.addWidget(s)
        return page, lay

    def _build_usage_page(self) -> QWidget:
        page, lay = self._page("你主要想用來做什麼？", "依用途套用合適的顯示方式，之後隨時可在工具列或 ⚙ 設定調整。")
        self.grp_usage = QButtonGroup(self)
        self.grp_usage.setExclusive(True)
        self._usage_btns: Dict[str, QPushButton] = {}
        current = self._cfg.usage_mode or USAGE_MEETING
        for key, title, desc in _USAGES:
            b = QPushButton(f"{title}\n{desc}")
            b.setObjectName("useCard")
            b.setCheckable(True)
            b.setMinimumHeight(78)
            b.setChecked(key == current)
            self.grp_usage.addButton(b)
            self._usage_btns[key] = b
            lay.addWidget(b)
            b.toggled.connect(self._on_usage_changed)
        # v3.45 開會自動開始：精靈問一次（預設不勾，U1）；看影片的用途不顯示
        self.chk_auto_start = QCheckBox("加入 Teams 會議時自動開始翻譯，會議結束自動停止")
        self.chk_auto_start.setObjectName("chkAutoStartMeeting")
        self.chk_auto_start.setChecked(bool(getattr(self._cfg, "auto_start_meeting", False)))
        self.chk_auto_start.setToolTip("偵測方式：Teams 開始使用麥克風（在會議或通話裡）。之後可在 ⚙ 設定 →「音訊、辨識與語者」改。")
        lay.addWidget(self.chk_auto_start)
        self.chk_auto_start.setHidden(current == USAGE_VIDEO)
        lay.addStretch()
        return page

    def _build_language_page(self) -> QWidget:
        page, lay = self._page("要翻譯什麼語言？", "選擇對方說的語言與你想看的字幕語言。")
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.cmb_src = QComboBox()
        for code, label in SOURCE_LANGUAGES:
            self.cmb_src.addItem(label, code)
        self.cmb_dst = QComboBox()
        for code, label in TARGET_LANGUAGES:
            self.cmb_dst.addItem(label, code)
        # 新安裝：翻成介面語言（v4.0.3；以前一律英文 → 繁體中文）；重新執行時沿用目前設定
        self._langs_touched = False
        if self._first_run:
            self._suggest_languages(str(self.cmb_ui_lang.currentData() or "zh"))
        else:
            self.cmb_src.setCurrentIndex(max(0, self.cmb_src.findData(self._cfg.source_language or "en")))
            self.cmb_dst.setCurrentIndex(max(0, self.cmb_dst.findData(self._cfg.target_language or "zh-TW")))
        for box in (self.cmb_src, self.cmb_dst):
            box.activated.connect(self._mark_langs_touched)  # 只有使用者自己選才會發出，程式設定的不會
        self.lbl_src = QLabel("對方說的語言：")
        grid.addWidget(self.lbl_src, 0, 0)
        grid.addWidget(self.cmb_src, 0, 1)
        grid.addWidget(QLabel("翻譯成："), 1, 0)
        grid.addWidget(self.cmb_dst, 1, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        self.lbl_reverse = QLabel("")
        self.lbl_reverse.setObjectName("wizHint")
        self.lbl_reverse.setWordWrap(True)
        lay.addWidget(self.lbl_reverse)

        note = QFrame()
        note.setObjectName("wizNote")
        nlay = QVBoxLayout(note)
        nlay.setContentsMargins(12, 10, 12, 10)
        self.lbl_engine = QLabel("")
        self.lbl_engine.setWordWrap(True)
        nlay.addWidget(self.lbl_engine)
        self.chk_pack = QCheckBox("")
        self.chk_pack.setChecked(True)
        nlay.addWidget(self.chk_pack)
        self.lbl_pack_hint = QLabel("")
        self.lbl_pack_hint.setObjectName("wizHint")
        self.lbl_pack_hint.setWordWrap(True)
        nlay.addWidget(self.lbl_pack_hint)
        # v3.10：AI 高品質離線翻譯（有 NVIDIA 顯卡才預設勾選；CPU 版每句 1.5 秒以上）
        self._gpu = has_nvidia()
        self.chk_ai = QCheckBox("")
        self.chk_ai.setChecked(self._gpu)
        nlay.addWidget(self.chk_ai)
        self.lbl_ai_hint = QLabel("")
        self.lbl_ai_hint.setObjectName("wizHint")
        self.lbl_ai_hint.setWordWrap(True)
        nlay.addWidget(self.lbl_ai_hint)
        lay.addWidget(note)
        lay.addStretch()
        self.cmb_src.currentIndexChanged.connect(lambda _i: self._refresh_language_page())
        self.cmb_dst.currentIndexChanged.connect(lambda _i: self._refresh_language_page())
        return page

    def _meter_row(self, lay: QVBoxLayout, kind: str, title: str) -> None:
        box = QFrame()
        box.setObjectName("wizNote")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(12, 10, 12, 10)
        top = QHBoxLayout()
        top.addWidget(QLabel(title))
        dev = QLabel("")
        dev.setObjectName("wizHint")
        top.addWidget(dev, 1)
        bl.addLayout(top)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setTextVisible(False)
        bar.setFixedHeight(14)
        bl.addWidget(bar)
        st = QLabel("")
        st.setWordWrap(True)
        bl.addWidget(st)
        lay.addWidget(box)
        setattr(self, f"_box_{kind}", box)
        setattr(self, f"_dev_{kind}", dev)
        setattr(self, f"_bar_{kind}", bar)
        setattr(self, f"_st_{kind}", st)

    def _build_audio_page(self) -> QWidget:
        page, lay = self._page("收音測試", "確認程式聽得到聲音。")
        tip = QFrame()
        tip.setObjectName("wizNote")
        tl = QVBoxLayout(tip)
        tl.setContentsMargins(12, 10, 12, 10)
        self.lbl_headphone = QLabel("")
        self.lbl_headphone.setWordWrap(True)
        tl.addWidget(self.lbl_headphone)
        lay.addWidget(tip)

        self._meter_row(lay, "speaker", "🔊 電腦播放的聲音（對方）")
        row = QHBoxLayout()
        self.btn_beep = QPushButton("🔔 播放測試音")
        self.btn_beep.clicked.connect(_play_test_sound)
        row.addWidget(self.btn_beep)
        row.addStretch()
        lay.addLayout(row)
        self._meter_row(lay, "mic", "🎙 麥克風（我）")

        self._dl_box = QFrame()
        self._dl_box.setObjectName("wizNote")
        dl = QVBoxLayout(self._dl_box)
        dl.setContentsMargins(12, 10, 12, 10)
        self.lbl_dl = QLabel("")
        self.lbl_dl.setWordWrap(True)
        dl.addWidget(self.lbl_dl)
        self.bar_dl = QProgressBar()
        self.bar_dl.setRange(0, 100)
        self.bar_dl.setFixedHeight(14)
        self.bar_dl.setTextVisible(False)
        dl.addWidget(self.bar_dl)
        lay.addWidget(self._dl_box)
        self._dl_box.hide()
        # v3.47：糾正記憶只在這裡介紹（不加工具列按鈕、不加提示列）
        learn = QFrame()
        learn.setObjectName("wizNote")
        ll = QVBoxLayout(learn)
        ll.setContentsMargins(12, 10, 12, 10)
        self.lbl_learn = QLabel(LEARN_TIP)
        self.lbl_learn.setObjectName("wizLearnTip")
        self.lbl_learn.setWordWrap(True)
        ll.addWidget(self.lbl_learn)
        self.lbl_vocab = QLabel(VOCAB_TIP)  # v3.48
        self.lbl_vocab.setObjectName("wizVocabTip")
        self.lbl_vocab.setWordWrap(True)
        ll.addWidget(self.lbl_vocab)
        lay.addWidget(learn)
        lay.addStretch()
        return page

    def _suggest_languages(self, ui_lang: str) -> None:
        src, dst = i18n.languages_for_ui(ui_lang)
        self.cmb_src.setCurrentIndex(max(0, self.cmb_src.findData(src)))
        self.cmb_dst.setCurrentIndex(max(0, self.cmb_dst.findData(dst)))

    def _mark_langs_touched(self, _index: int = 0) -> None:
        self._langs_touched = True

    # ---------- 狀態 ----------
    def usage(self) -> str:
        for key, b in self._usage_btns.items():
            if b.isChecked():
                return key
        return USAGE_MEETING

    def languages(self) -> tuple[str, str]:
        return str(self.cmb_src.currentData() or "en"), str(self.cmb_dst.currentData() or "zh-TW")

    def _pack_off(self, pack_id: str) -> bool:
        """v4.0.10：裝好了但使用者在 📦 清單停用了。"""
        fn = getattr(self._mgr, "is_off", None)
        return bool(fn(pack_id)) if fn is not None else False

    def selected_packs(self) -> List[str]:
        """勾選下載且尚未安裝的離線包（AI 離線翻譯排最後：檔案大，小包先完成）。"""
        packs: List[str] = []
        if self.chk_pack.isChecked() and not self.chk_pack.isHidden():
            src, dst = self.languages()
            packs = wizard_packs(self.usage(), src, dst)
        if self.chk_ai.isChecked() and not self.chk_ai.isHidden():
            packs.append(HYMT_PACK_ID)
        if self._mgr is not None:
            packs = [p for p in packs if not self._mgr.is_installed(p)]
        return packs

    def result_config(self) -> Optional[AppConfig]:
        return self._result

    def _set_text(self, w, zh_text: str) -> None:
        """以中文寫入再依目前介面語言翻譯（切換語言時才能來回還原）。"""
        w.setText(zh_text)
        translate_widget_tree(w)

    # ---------- 事件 ----------
    def _on_ui_lang_changed(self) -> None:
        lang = str(self.cmb_ui_lang.currentData() or "zh")
        if self._on_ui_language is not None:
            self._on_ui_language(lang)  # 由 bridge 儲存設定並重新翻譯所有已開啟視窗（含本精靈）
        else:
            i18n.set_language(lang)
            translate_widget_tree(self)
        if self._first_run and not self._langs_touched:
            self._suggest_languages(lang)  # v4.0.3：還沒自己選過語言 → 字幕語言跟著介面語言
        self._refresh_texts()

    def _on_usage_changed(self, checked: bool = True) -> None:
        if checked:
            self.chk_auto_start.setVisible(self.usage() != USAGE_VIDEO)
            self._refresh_texts()

    def _go(self, idx: int) -> None:
        idx = max(0, min(self.stack.count() - 1, idx))
        if self.stack.currentIndex() == 2 and idx != 2:
            self._stop_capture()
        self.stack.setCurrentIndex(idx)
        self._refresh_texts()
        if idx == 2:
            self._start_capture()

    def _on_next(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 1:
            self._kick_downloads()
        if idx < self.stack.count() - 1:
            self._go(idx + 1)
            return
        src, dst = self.languages()
        self._result = apply_wizard_choices(self._cfg, self.usage(), src, dst, self._first_run,
                                            None if self.usage() == USAGE_VIDEO else self.chk_auto_start.isChecked())
        _log.info("Wizard finished: usage=%s %s->%s packs=%s", self.usage(), src, dst, self._started_packs)
        self.accept()

    def _on_skip(self) -> None:
        # 略過：只記錄精靈已看過，其餘維持預設
        new = copy.deepcopy(self._cfg)
        new.wizard_done = True
        new.whats_new_seen = WHATS_NEW_VERSION
        self._result = new
        _log.info("Wizard skipped at step %d", self.stack.currentIndex() + 1)
        self.accept()

    def done(self, r: int) -> None:  # noqa: D401 - Qt 覆寫：accept／reject／關閉視窗都會經過這裡
        self._closed = True
        self._stop_capture()
        super().done(r)

    def _refresh_texts(self) -> None:
        idx = self.stack.currentIndex()
        self._set_text(self.lbl_step, f"步驟 {idx + 1} / {self.stack.count()}")
        self.btn_back.setEnabled(idx > 0)
        self._set_text(self.btn_next, "完成" if idx == self.stack.count() - 1 else "下一步")
        self._refresh_language_page()
        self._refresh_audio_texts()

    def _refresh_language_page(self) -> None:
        src, dst = self.languages()
        two_way = self.usage() == USAGE_TWO_WAY
        if two_way:
            mine, other = reverse_language(src, dst)
            mine_lbl = self.cmb_src.itemText(max(0, self.cmb_src.findData(mine)))
            other_lbl = self.cmb_dst.itemText(max(0, self.cmb_dst.findData(other)))
            self._set_text(self.lbl_reverse, f"🔁 我說的話：{mine_lbl} → {other_lbl}")
        self.lbl_reverse.setVisible(two_way)
        self._set_text(
            self.lbl_engine,
            "翻譯引擎：智慧自動\n已下載 AI 離線翻譯就優先用它；否則偵測到本機 LM Studio／Ollama 就用本機模型，再來是免費線上翻譯；斷網或線上失敗時改用離線包。"
            if (self._first_run or self._cfg.translator_provider == "auto_best")
            else "翻譯引擎維持目前設定，可在 ⚙ 設定變更。",
        )
        packs = wizard_packs(self.usage(), src, dst)
        missing = [p for p in packs if self._mgr is None or not self._mgr.is_installed(p)]
        if not packs:
            self.chk_pack.hide()
            # v4.0.3：以前叫人下載萬用包，那一包 3.38.2 就移除了；英文介面預設「自動偵測 → 英文」會走到這裡
            ai = self._mgr is not None and self._mgr.is_installed(HYMT_PACK_ID)
            self._set_text(self.lbl_pack_hint, "這個語言方向沒有小型離線包；AI 高品質離線翻譯停用中，斷網時不能翻譯。" if ai and self._pack_off(HYMT_PACK_ID)
                           else "這個語言方向沒有小型離線包；斷網時會用已安裝的 AI 高品質離線翻譯。" if ai
                           else "這個語言方向沒有小型離線包。要在斷網時翻譯，請勾選下面的 AI 高品質離線翻譯。")
        elif not missing:
            self.chk_pack.hide()
            self._set_text(self.lbl_pack_hint, "需要的離線翻譯包已安裝，但有停用的；要用時到「📦 離線包」按「啟用」。"
                           if any(self._pack_off(p) for p in packs) else "✅ 需要的離線翻譯包已安裝。")
        else:
            specs = [pack_spec(p) for p in missing]
            # 包名先依介面語言翻好（切換語言時 _refresh_texts 會重寫），以「 + 」連接以免樣板比對到中文標點
            names = " + ".join(i18n.t(s.title) for s in specs if s)
            total = sum(s.size_mb for s in specs if s)
            self.chk_pack.show()
            self._set_text(self.chk_pack, f"下載離線翻譯包：{names}（約 {total:.1f} MB）")
            self._set_text(self.lbl_pack_hint, "斷網或線上服務暫時失敗時仍可翻譯；在背景下載，不影響使用。")
        if self._mgr is not None and self._mgr.is_installed(HYMT_PACK_ID):
            self.chk_ai.hide()
            self._set_text(self.lbl_ai_hint, "AI 高品質離線翻譯已安裝，但停用中；要用時到「📦 離線包」按「啟用」。"
                           if self._pack_off(HYMT_PACK_ID) else "✅ AI 高品質離線翻譯已安裝。")
        else:
            self.chk_ai.show()
            self._set_text(self.chk_ai, f"下載 AI 高品質離線翻譯（Hy-MT3，約 {hymt_download_mb() / 1024:.1f} GB）")
            self._set_text(
                self.lbl_ai_hint,
                "品質勝過免費線上翻譯、完全離線；偵測到 NVIDIA 顯卡，每句約 0.2 秒。下載期間先用其他翻譯。"
                if self._gpu
                else "沒有偵測到 NVIDIA 顯卡：要用 CPU 執行，每句約 1.5 秒以上，速度不夠時會自動改用其他翻譯。",
            )

    def _refresh_audio_texts(self) -> None:
        two_way = self.usage() == USAGE_TWO_WAY
        self._set_text(
            self.lbl_headphone,
            "🎧 請戴耳機：雙向對話會同時收對方的聲音與你的麥克風，用喇叭外放時麥克風會收到對方的聲音，造成重複翻譯。"
            if two_way
            else "🎧 建議戴耳機。請播放一段有人說話的影片或加入會議，看到下方音量條跳動就表示收音正常。",
        )
        self._box_mic.setVisible(two_way)
        for kind in ("speaker", "mic"):
            if not self._heard.get(kind):
                st = getattr(self, f"_st_{kind}")
                self._set_text(
                    st,
                    "請播放聲音，或按「播放測試音」…" if kind == "speaker" else "請對著麥克風說幾句話…",
                )

    # ---------- 收音測試 ----------
    def _start_capture(self) -> None:
        from .audio_capture import WasapiPyAudioCapture

        kinds = ["speaker"] + (["mic"] if self.usage() == USAGE_TWO_WAY else [])
        for kind in kinds:
            if kind in self._captures:
                continue
            mode = "system_loopback" if kind == "speaker" else "microphone"
            idx = self._cfg.loopback_device_index if kind == "speaker" else self._cfg.mic_device_index
            cap = WasapiPyAudioCapture(
                mode,
                idx,
                on_frame=lambda _f: None,
                on_level=lambda lv, k=kind: self._emit_safe(self._level_sig, k, float(lv)),
                on_status=lambda s, k=kind: self._emit_safe(self._device_sig, k, s),
                on_error=lambda e, k=kind: self._emit_safe(self._error_sig, k, e),
            )
            try:
                cap.start()
                self._captures[kind] = cap
            except Exception as exc:
                _log.warning("Wizard capture %s failed: %s", kind, exc)
                self._on_capture_error(kind, str(exc))

    def _stop_capture(self) -> None:
        caps, self._captures = self._captures, {}
        for cap in caps.values():
            try:
                cap.stop()
            except Exception:
                pass

    def _emit_safe(self, sig, *args) -> None:
        if self._closed:
            return
        try:
            sig.emit(*args)
        except RuntimeError:  # 視窗已銷毀
            pass

    def _on_level(self, kind: str, level: float) -> None:
        bar = getattr(self, f"_bar_{kind}", None)
        if bar is None:
            return
        bar.setValue(int(round(max(0.0, min(1.0, level)) * 100)))
        if level >= 0.3 and not self._heard.get(kind):
            self._heard[kind] = True
            st = getattr(self, f"_st_{kind}")
            st.setObjectName("wizOk")
            st.style().unpolish(st)
            st.style().polish(st)
            self._set_text(st, "✅ 有收到聲音，收音正常")

    def _on_device(self, kind: str, status: str) -> None:
        # 擷取執行緒回報「系統音訊：裝置名稱（即時收音中）」：只顯示裝置名稱
        name = status.split("：", 1)[-1].replace("（即時收音中）", "").strip()
        dev = getattr(self, f"_dev_{kind}", None)
        if dev is not None and name:
            dev.setText(name)

    def _on_capture_error(self, kind: str, message: str) -> None:
        st = getattr(self, f"_st_{kind}", None)
        if st is not None:
            self._set_text(st, f"⚠ 無法開啟音訊裝置：{message[:80]}")

    # ---------- 離線包 ----------
    def _kick_downloads(self) -> None:
        if self._start_download is None:
            return
        for pid in self.selected_packs():
            if pid in self._started_packs:
                continue
            if self._start_download(pid, lambda: self._emit_safe(self._dl_sig)):
                self._started_packs.append(pid)
        self._refresh_download()

    def _refresh_download(self) -> None:
        if not self._started_packs or self._mgr is None:
            self._dl_box.hide()
            return
        packs = {p["pack_id"]: p for p in self._mgr.list_packs()}
        rows = [packs[p] for p in self._started_packs if p in packs]
        if not rows:
            self._dl_box.hide()
            return
        self._dl_box.show()
        done = sum(1 for r in rows if r["installed"] and not r["downloading"])
        failed = [r for r in rows if not r["installed"] and not r["downloading"] and "失敗" in r["status_text"]]
        progress = sum(1.0 if r["installed"] and not r["downloading"] else float(r["progress"]) for r in rows) / len(rows)
        self.bar_dl.setValue(int(round(progress * 100)))
        if failed:
            self._set_text(self.lbl_dl, f"⚠ 離線包下載失敗：{failed[0]['title']}，可稍後在 📦 離線包重試（不影響線上翻譯）")
        elif done == len(rows):
            self._set_text(self.lbl_dl, "✅ 離線翻譯包已下載完成")
        else:
            active = next((r for r in rows if r["downloading"]), rows[0])
            self._set_text(self.lbl_dl, f"📦 背景下載離線包：{active['title']}（{int(progress * 100)}%）— 關閉精靈後會繼續下載")
