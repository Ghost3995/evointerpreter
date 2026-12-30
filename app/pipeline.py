from __future__ import annotations

import contextlib
import difflib
import hashlib
import os
import copy
import json
import queue
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
from PySide6.QtCore import QObject, Signal, Slot

from .audio_capture import (
    BaseAudioCapture,
    TeamsProcessLoopbackCapture,
    WasapiPyAudioCapture,
)
from . import local_mt, meeting_helper, perf, perf_check, two_way, voice_out
from .display_pacing import GuideDelay, word_marks, word_offsets
from .config import MARKS_PATH, TRANSCRIPTS_DIR, AppConfig, resolve_audio_helper_exe
from .diagnostics import get_logger
from .offline_nmt import OfflineNmtManager
from .speaker_id import SpeakerRegistry, VoiceprintEncoder
from .translator import LiveTranslator, chinese_original_for, chinese_original_tw, is_free_translation, script_language
from . import half_sentence, learning, phrase_fix
from . import translator as translator_mod
from .progressive import ProgressiveCommitter, tokenize
from .recovery import NOTICE_AFTER_S, RECOVERY_LOG, STALL_VAD_RECENT_S, STALL_WORKER_LAG_S, StallDetector
from .uia_speakers import ChatAppSpeakerMonitor, short_match_key
from .whisper_download import ModelDownloadError
from .vad_asr import (
    CLOUD_KIND_TEXT,
    SegmentedEvent,
    HALLUCINATION_EXACT,
    UtteranceSegmenter,
    _is_hallucination,
    _phrase_key,
    prefinal_frames,
    WhisperASR,
    ensure_nvidia_dll_paths,
    trim_process_memory,
)

_log = get_logger("tlt.pipeline")
# v4.0（#106）：定稿後這麼多秒內，Teams 字幕晚到也補配名字；待補清單上限
LATE_CAPTION_S = 5.0
LATE_CAPTION_MAX = 24

# v3.10：會用到內建 AI 離線翻譯的引擎設定（本機 LLM 模式只在備援時用到，不預先啟動）
HYMT_PROVIDERS = ("auto_best", "offline_nmt")
# v3.36.1：監聽中把翻譯模式換成用不到 AI 離線翻譯的（免費線上、LM Studio、Ollama）→ 先留著這麼多秒再關。
# 馬上關的話，換回「離線翻譯／智慧自動」要重新啟動（實測顯示卡 1.7～2.9 秒），那幾句的譯文會晚出來（手動切換要無縫，鐵則 U32）。
# 一次性的計時（換模式這個事件之後），不是輪詢。
HYMT_RELEASE_GRACE_S = 120.0

AUDIO_MODE_LABELS = {
    "system_loopback": "系統音訊",
    "teams_process": "Teams專屬",
    "locked_window": "鎖定視窗",
    "microphone": "麥克風",
    "two_way": "雙向對話",
}

ABORT_NOTICE = "⛔ 已強制中斷翻譯 — 所有音訊擷取與進行中翻譯已立即終止"


@dataclass
class SubtitleItem:
    utterance_id: int
    timestamp: str
    language: str
    original: str
    translation: str
    is_final: bool
    speaker_id: str = ""
    speaker_name: str = ""
    speaker_color: str = "#4EA3FF"
    t_start: float = 0.0  # 語音實際開始（epoch 秒），供 .srt/.ass 時間軸
    t_end: float = 0.0
    pending: str = ""  # v3.14：尚未定稿尾段的預翻譯（橘字）；translation 只放已定稿的段落（白字）
    # v3.22.1：原文顏色導讀的節點 ((原文字元位置, 該走到的時間 epoch 秒), ...)；Whisper 詞時間＋固定延遲，沒有就空
    word_marks: tuple = ()
    # v3.44 會議小幫手：這句叫到我（"name"）、問我（"ask"）、別人的問句（"question"，設定開了才有）；空＝沒事
    alert: str = ""


@dataclass
class _TransJob:
    """翻譯佇列的工作：kind="piece" 為逐段定稿的一段，"final" 為整句收尾（text 為尚未翻譯的尾段）。"""

    utt_id: int
    ts: str
    lang: str
    text: str
    spk_id: str
    spk_name: str
    spk_color: str
    t_start: float
    t_end: float
    original: str = ""
    kind: str = "final"


STT_KEY_MISSING_MSG = "⚠ 雲端語音辨識需要 API Key：請到 ⚙ 設定填入，或改用「本機 Whisper」"

TRIVIAL_NOISE_RE = re.compile(r"^[\W_]*$")


STEADY_MIN_VOICED_S = 0.8  # v4.0（#107）：預覽的字要留下來，這段至少要有這麼多秒的人聲


def _same_words(prev: str, cur: str) -> bool:
    """前後兩次預覽是不是同一句話（後一次可以更長）：前一次的字有八成照順序出現在後一次，而且至少 3 個字。"""
    a, b = (re.sub(r"[\W_]+", "", t).lower() for t in (prev, cur))
    if len(a) < 3 or not b:
        return False
    same = sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())
    return same >= 0.8 * len(a)


def _breath_args(ev) -> dict:
    """v3.26「加強氣音辨識」：這段有靠氣音補判的音框才多帶兩個參數（沒開或沒有時，呼叫跟以前完全一樣）。"""
    b = float(getattr(ev, "breath_s", 0.0) or 0.0)
    return {"breath_s": b, "silero_s": float(getattr(ev, "silero_s", -1.0))} if b > 0 else {}


# v3.14：辨識落後即時超過這個秒數時跳過「即時辨識中」那次（定稿照做）。沒有顯卡的電腦 small 模型每次辨識約 1.5～2 秒
# （Whisper 固定補到 30 秒，短句也一樣慢），比原文更新週期 1.2 秒還久，音訊佇列越積越多、滿了就丟最舊的聲音。
INTERIM_MAX_LAG_S = 0.35
# v3.32：一句定稿時，這句還在翻的預翻譯就停掉（結果已經不會顯示，卻跟定稿搶翻譯引擎；原文跟定稿一樣的不停，定稿直接等它）。
# 量過（真人會議、4 核 8 緒、AI 離線翻譯 CPU 版，交錯各兩次）：定稿跟預翻譯同時跑的 9–10 句 → 1 句，白做的預翻譯 12–14 秒 → 3 秒，
# 講完到譯文最慢一成 1.66／1.85 → 1.57／1.59 秒。「任何定稿或逐段定稿開始翻就停」也量過，沒有比較好（1.58／1.46），
# 而且會把還用得到的橘字停掉，所以不做。False＝3.31 的做法（量測對照用）。
PREVIEW_CANCEL = True
# v3.33：定稿的譯文一邊產生一邊顯示（橘字，翻完整句才變白字）。只有 AI 離線翻譯跑在 CPU 上時引擎才會給半成品
# （local_mt.STREAM_ON_CPU_ONLY）。慢的 CPU 上長句要翻 2–3 秒，以前這段時間畫面上只有原文。False＝3.32 的做法（量測對照用）。
STREAM_FINALS = True
# v3.37：暫時結果（原文）一出來就上畫面，不等它的預翻譯（以前要送預翻譯的那幾次，原文要等預翻譯翻完才一起出現）。
# 量過（AMI 真人會議 150 秒、新舊交錯各兩次）：原文辨識出來到上畫面 九成 0.48–0.5 → 0 秒、最久 0.8–0.9 → 0.02 秒（顯示卡）；
# CPU 調慢一半時 九成 1.09–1.19 → 0 秒、最久 1.4 → 0.02 秒。定稿原文一字不差，不會多出沒人講的字（只是同一份原文早一點顯示）。
# 譯文那一份照舊：預翻譯翻完再補上橘字。False＝3.36 的做法（量測對照用）。
ORIGINAL_FIRST = True
# v3.37：句尾預先辨識。停頓 0.3 秒就先辨識「如果就此講完」的那份音訊（跟定稿那份一模一樣），免費翻譯引擎也先翻；
# 停滿 0.75 秒定稿時直接用（辨識結果、翻譯都是同一份），中間又講話就作廢。只用在本機辨識。
# 預設關：v3.37 量過（AMI 真人會議 150 秒、新舊交錯各兩次，定稿原文新舊一字不差）沒有變快——NVIDIA 顯示卡 講完到譯文 中位 0.68／0.67 vs 0.66 秒、
# 九成 1.18／1.30 vs 1.18 秒；CPU 調慢一半 2.44／2.57 vs 2.51／2.48 秒、九成 3.94／3.88 vs 3.84／4.10 秒。
# 停頓 0.3 秒的地方 70–76% 後來又接著講（37 次只用到 11 次、25 次只用到 6 次），白跑的辨識還多花 CPU。要再開先重量。
# v3.41 改成預設開：量法改成從最後有聲音算（以前從定稿送出算，看不到辨識省下的時間），加上短句的橘字（PREFINAL_PREVIEW）。
# 真素材（AMI ES2004a 300 秒＋背景音樂＋4 段 10 秒只有音樂的空檔，52 句，新舊交錯各兩次）：
#   內顯辨識＋CPU 翻譯：最後有聲音 → 譯文定稿 中位 1.40／1.35 → 1.16／1.12 秒、九成 1.88／1.83 → 1.68／1.61 秒；
#   短句 中位 1.24／1.30 → 0.95／0.96 秒、九成 1.65／1.64 → 1.23／1.15 秒；CPU 0.45 → 0.47–0.49 顆；
#   NVIDIA（AMI EN2002a 150 秒，只開預先辨識）全部中位 0.99／0.99 → 0.97／0.98 秒（持平）。
#   空檔裡上畫面的句子 0／0、有譯文卻沒定稿 0／0、定稿原文跟舊版一字不差（tools/u34_check.py，U34）。
PREFINAL_ASR = True
# v3.41：句尾預先辨識的結果先翻成橘字顯示（短句以前沒有橘字：少於 4 個英文詞／6 個中文字不預翻譯，一定要等定稿）。
# 預先辨識跟定稿用同一份音訊、同一套整句過濾（is_final），所以不是猜的暫時結果；又接著講就被下一次辨識結果換掉，
# 定稿時由白字取代（U16、U32）。只在 PREFINAL_ASR 有開、免費翻譯引擎（跟聰明預翻譯同一個條件）時。
PREFINAL_PREVIEW = True
# v3.41：句子定稿時，同一句還在排隊、還沒開始翻的段落（逐段定稿切出來的）併進定稿一起翻：少翻幾次、整段有上下文。
# 已經在翻的那段不動。False＝3.40 的做法（量測對照用）。
MERGE_QUEUED_PIECES = True
# v3.67：準備時聲音偵測、聲紋、講者名稱跟辨識模型同時載（False＝3.66 一個接一個，量測對照用）。
PARALLEL_PREPARE = True
# v3.51 半句（藍圖 3.51 做法 A）：停頓夠了要定稿時，辨識到的字看起來還沒講完（half_sentence.unfinished）就多等這麼多毫秒；
# 這段時間又開口就接在同一句、整句一起翻。0＝不等（3.50 的做法）。量測見 CLAUDE.md「Half sentences (v3.51…」。
HALF_HOLD_MS = 400
STREAM_MIN_GAP_S = 0.25  # 畫面最多每 0.25 秒更新一次（每多一個字就刷一次太頻繁）
STREAM_MIN_CHARS = 2


def _join_src(parts: list) -> str:
    """v3.41：把幾段原文接回一段（中日文直接接，其他語言中間加空格）。"""
    out = ""
    for p in (x.strip() for x in parts):
        if not p:
            continue
        if out and not (_CJK_END.search(out) and _CJK_START.match(p)):
            out += " "
        out += p
    return out


_CJK_END = re.compile(r"[　-ヿ㐀-鿿＀-￯]$")
_CJK_START = re.compile(r"[　-ヿ㐀-鿿＀-￯]")


def _norm_words(text: str) -> list:
    """v3.41：比對兩段原文是不是同一段（不管大小寫、標點）。"""
    return [tok.norm for tok in tokenize(text or "")]


_CTX_SALT = os.urandom(8)  # v3.27：每次啟動換一個，紀錄裡的來源代號只在這一輪對得起來，不能拿去反查視窗標題


def _ctx_tag(key: str) -> str:
    return hashlib.blake2s((key or "").encode("utf-8", "replace"), key=_CTX_SALT, digest_size=3).hexdigest()


class TranslationPipeline(QObject):
    """
    完全非同步的控制管線：
    - UI 主執行緒只投遞命令至背景 _control_worker，絕不在主執行緒阻塞。
    - 啟動後自動在背景執行 4 步驟暖機（GPU/音訊 -> Silero VAD -> Whisper -> 翻譯引擎），完成後才解鎖開始按鈕。
    - 使用深拷貝比對設定鍵值，確保切換音訊來源可不中斷熱切換並立即生效。
    """

    subtitle_ready = Signal(object)  # SubtitleItem
    subtitle_removed = Signal(int)  # utterance_id：已顯示的未完成字幕判定為回音，從畫面移除
    status_changed = Signal(str)
    level_changed = Signal(float)
    error_occurred = Signal(str)
    prepare_failed = Signal(str)  # v4.0.3：準備失敗（語音模型沒下載完等）→ 提示列「再試一次」
    running_changed = Signal(bool)
    backend_changed = Signal(str)
    ready_changed = Signal(bool)
    busy_changed = Signal(bool)
    prepare_progress_changed = Signal(float, str, int)  # (progress 0..1, step_text, step_idx 0..4)
    speakers_changed = Signal(list)
    speaker_renamed = Signal(str, str)
    speakers_merged = Signal(str, str, str, str)  # v3.11：(被併掉的 id, 併入的 id, 名稱, 顏色)
    chat_roster_changed = Signal(str, list, list)
    aborted_notice = Signal(str)
    perf_checked = Signal(object)  # v3.47：一場結束時的效能數字（給資源及格線提示用）
    local_llm_down = Signal(str)  # v3.47：選了 LM Studio／Ollama 但服務沒開（參數＝程式名稱）
    teams_call_changed = Signal(bool)  # v3.72：Teams 開始／停止用麥克風（＝通話中；給靈敏度提示用）
    locked_window_changed = Signal(object)
    recovery_alert = Signal(str)  # v3.9.0 A4：超過 30 秒接不回音訊 → 系統匣通知一次
    asr_gpu_fallback = Signal(str)  # v3.16：顯示卡不能用、語音辨識改用 CPU（參數＝目前辨識後端說明）

    def __init__(self, cfg: AppConfig) -> None:
        super().__init__()
        self._cfg = copy.deepcopy(cfg)
        self._locked_target: Optional[dict] = None
        self._abort_generation: int = 0
        self._hymt_release_gen = 0  # 每次換翻譯模式加一：晚到的「延後關閉」看到數字不同就不關
        self._applied_audio_key = self._audio_key(self._cfg)
        self._applied_asr_key = self._asr_key(self._cfg)
        self._applied_trans_key = self._trans_key(self._cfg)

        self._running = False
        self._ready = False
        self._busy = False
        self._capture: Optional[BaseAudioCapture] = None
        perf.set_active_plan(perf.thread_plan(cfg))
        _log.info("Thread plan: %s (profile=%s)", perf.active_plan().describe(), cfg.perf_profile or "-")
        self._offline_nmt = OfflineNmtManager()
        self._offline_nmt.hymt.on_state = self._on_hymt_state
        self._offline_nmt.on_big_notice = self.status_changed.emit  # v3.47：7B 這場不能用時說一次
        from . import meeting_log as _ml
        from .diagnostics import LOGS_DIR as _logs

        self._meeting_log = _ml.MeetingLog(_logs) if _ml.wanted() else None  # v3.47 真會議效能紀錄（--meeting-log）
        self._speaker_encoder = VoiceprintEncoder()
        self._speaker_registry = SpeakerRegistry(self._speaker_encoder)
        self._uia_monitor = ChatAppSpeakerMonitor(
            enabled=self._cfg.capture_chat_speaker_names,
            ocr_enabled=self._cfg.enable_ocr_speaker_lookup,
        )
        self._uia_monitor.on_call_change = self.teams_call_changed.emit  # 背景執行緒呼叫；Qt 訊號會排回 UI 執行緒
        self._uia_monitor.on_poll = self._late_name_check  # v4.0（#106）：監看每輪輪詢後補配晚到的字幕
        self._spk_src = None  # v3.72：上一句講者名稱的來源（種類, 代號鍵）
        # v4.0（#106）：定稿當下 Teams 字幕還沒出來的句子，LATE_CAPTION_S 秒內用監看的新快照補配一次（不用計時器：監看每輪輪詢後呼叫）
        self._late_names: List[dict] = []
        self._late_lock = threading.Lock()
        self._meeting_matches: Dict[str, int] = {}  # v3.72：會議中每句的名字從哪來（live_captions／active_speaker／chat_peer／none）
        self._name_cards = None  # v3.25 影片名牌（第一次用到才建立）
        self._segmenter = UtteranceSegmenter(self._cfg, encoder=self._speaker_encoder)
        self._segmenter.prefinal = PREFINAL_ASR
        self._segmenter.half_hold_ms = HALF_HOLD_MS
        self._segmenter.hold_check = self._utt_unfinished
        self._asr = WhisperASR(self._cfg, on_status=self.status_changed.emit)
        self._translator = LiveTranslator(self._cfg, offline_mgr=self._offline_nmt)

        # 雙向對話：麥克風（我）獨立斷句、反向翻譯（第一次用到才建立）、防回音
        self._mic_segmenter = UtteranceSegmenter(self._cfg, encoder=self._speaker_encoder)
        self._mic_segmenter.prefinal = PREFINAL_ASR
        self._mic_segmenter.half_hold_ms = HALF_HOLD_MS
        self._mic_segmenter.hold_check = lambda uid: self._utt_unfinished(uid + two_way.ME_UTT_OFFSET)
        self._mic_capture: Optional[BaseAudioCapture] = None
        self._reverse_translator: Optional[LiveTranslator] = None
        self._reverse_lock = threading.Lock()
        self._reverse_peer_lang = ""
        self._peer_lang_seen = ""
        self._echo = two_way.EchoGuard()
        self._callout = meeting_helper.CallOutDetector()  # v3.44：被點名／被問問題
        self._mic_gate = two_way.MicGate()
        self._echo_utts: set[int] = set()
        self._shown_utts: set[int] = set()
        self._levels = {two_way.CH_PEER: 0.0, two_way.CH_ME: 0.0}

        # 佇列項目：(channel, frame, 收到時間 monotonic)；兩路依到達順序交錯，由同一個辨識執行緒輪流處理
        self._audio_queue: queue.Queue[tuple[str, np.ndarray, float]] = queue.Queue(maxsize=600)
        self._final_trans_queue: queue.Queue[_TransJob] = queue.Queue(maxsize=100)
        self._progressive = ProgressiveCommitter(commit_sentence_end=self._smart_preview_on(self._cfg))
        # v3.14 聰明預翻譯：utt_id → 上次送去預翻譯的原文；utt_id → (原文, 預翻譯)
        self._preview_src: dict[int, str] = {}
        self._preview: dict[int, tuple[str, str]] = {}
        # v3.39.2（#67）：橘字失效時白字有幾段譯文（白字變長之前舊橘字照顯示，不讓譯文縮回去）
        self._preview_stale: dict[int, int] = {}
        self._smart_retry = None  # v3.39.2：讓路給白字而跳過的聰明預翻譯（定稿翻譯空下來時再排）
        self._final_busy = False  # 定稿翻譯進行中：聰明預翻譯讓路，白字優先
        self._preview_inflight = None  # v3.32：正在翻的預翻譯 (utt_id, translator)，定稿要用引擎時取消它
        self._shown_pending: dict[int, int] = {}  # v3.33：每句畫面上橘字目前的長度（半成品比它短就先不換，橘字不變短）
        self.stream_updates = 0  # v3.33：定稿半成品送到畫面幾次（量測與測試用）
        # v3.36.1（#56）：定稿那一次辨識失敗時怎麼收尾（量測與測試用）
        self.finals_recovered = 0  # 用最後一次暫時結果定稿
        self.finals_abandoned = 0  # 沒有任何文字可用：已經顯示的字幕卡從畫面收掉
        self.finals_retried = 0  # 翻到一半使用者換了翻譯模式：用新的設定重翻

        self._interim_lock = threading.Lock()
        self._pending_interim: Optional[tuple[int, str, str, str, str, str, str, str, str]] = None
        self._interim_event = threading.Event()
        self._cur_frame_ts = 0.0
        self.interim_skipped = 0
        # v3.37 句尾預先辨識：utt_id → (音訊長度, 辨識原始結果, 語言, 當時的設定物件)
        self._spec: dict = {}
        self.prefinal_runs = 0  # 預先辨識跑了幾次
        self.prefinal_used = 0  # 定稿直接用了幾次（其餘是中間又講話、作廢）
        self.prefinal_trans = 0  # 先送翻譯幾次
        self.prefinal_shown = 0  # v3.41：先翻的結果當橘字顯示了幾次
        self.pieces_merged = 0  # v3.41：定稿時併進來一起翻的排隊段落數
        self._live_args: dict = {}  # v3.41：utt_id → 上一次送出暫時字幕卡用的 (時間, 語言, 語者 id, 名稱, 顏色)
        # v3.37：暫時結果辨識完到原文上畫面隔了多久（量測用，只留最近 500 筆）
        self._orig_t: dict = {}
        self.orig_lags: deque = deque(maxlen=500)
        # v3.41：每句最後有聲音的時間（量測用：講完到譯文從句尾停頓開始算，不是從定稿送出算）；只留最近 500 句
        self.voice_end_ts: dict = {}
        # v3.45 效能自我檢查：每句定稿的時間（只有數字），停止時寫進 logs\perf.jsonl
        self._perf = perf_check.SessionPerf()
        self._perf_asr: dict = {}
        self._perf_mt: dict = {}
        self._perf_skip0 = 0
        self.interim_hidden_skipped = 0
        self._display_active = True
        self._last_interim_text: dict[int, str] = {}
        self._steady_utt: Optional[int] = None  # v4.0（#107）：最新這句的預覽連續兩次聽到同樣的話
        self._preview_times: dict[int, list] = {}  # v4.0.1：這句每次預覽的（音訊到哪個時間, 文字, 是不是連續兩次一樣）
        # v3.52 按住說話：雙向對話且設定打開時，麥克風只在按住快捷鍵時送進切句；放開就把這句定稿
        self._ptt_held = False
        self._ptt_flush = False
        self.ptt_flushes = 0
        self._guide_words: dict[int, tuple] = {}  # v3.22.1 utt_id → (原始文字, [(字元位置, 結束秒)], 音訊開始 epoch)
        self._guide_delay = GuideDelay()

        self._stop_event = threading.Event()
        self._asr_thread: Optional[threading.Thread] = None
        self._trans_final_thread: Optional[threading.Thread] = None
        self._trans_interim_thread: Optional[threading.Thread] = None

        self._session_md: Optional[Path] = None
        self._session_txt: Optional[Path] = None
        self._session_jsonl: Optional[Path] = None
        self._jsonl_lock = threading.Lock()  # 逐字稿 jsonl：翻譯執行緒寫句子、介面執行緒寫 👍／👎
        self._error_seen: dict = {}

        # v3.9.0 自動恢復：停擺偵測（A3）、睡眠喚醒（A2）、重開擷取後要計時的中斷（A4／A5）
        self._stall = StallDetector()  # 對方／單路
        self._stall_me = StallDetector()  # v3.15：雙向對話的麥克風分開算（以前兩路共用，有聲秒數會加倍）
        self._vad_speech_ts = {two_way.CH_PEER: 0.0, two_way.CH_ME: 0.0}  # 語音偵測最近判定「有人在講話」的音框時間
        self._worker_beat = 0.0  # 辨識執行緒最近一次取音框的時間
        self._pending_outage: Optional[tuple[str, str, float]] = None
        self._last_resume = -1e9
        # v3.9.0：雙向模式麥克風與系統音訊各自回報「30 秒接不回」→ 同一次中斷只通知一次（接回或重新開始才重置）
        self._outage_alert_lock = threading.Lock()
        self._outage_alerted = False

        self._cmd_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._shutdown_event = threading.Event()
        self._ctrl_thread = threading.Thread(target=self._control_loop, name="PipelineControl", daemon=True)
        self._ctrl_thread.start()

    @property
    def offline_manager(self) -> OfflineNmtManager:
        return self._offline_nmt

    def _audio_key(self, cfg: AppConfig) -> tuple:
        locked_hwnd = int((self._locked_target or {}).get("hwnd") or 0) if cfg.audio_mode == "locked_window" else 0
        return (
            cfg.audio_mode,
            cfg.target_process_name,
            cfg.loopback_device_index,
            cfg.mic_device_index,
            locked_hwnd,
        )

    @staticmethod
    def _asr_key(cfg: AppConfig) -> tuple:
        return (
            cfg.asr_provider,
            cfg.whisper_model,
            cfg.whisper_device,
            cfg.whisper_compute_type,
            getattr(cfg, "igpu_device", ""),
            cfg.stt_base_url,
            cfg.stt_api_key,
            cfg.stt_model,
            # 執行緒預算改變時重新載入 CPU 模型才會生效
            perf.thread_plan(cfg).whisper_cpu,
        )

    @staticmethod
    def _trans_key(cfg: AppConfig) -> tuple:
        return (
            cfg.translator_provider,
            cfg.online_service,
            cfg.source_language,
            cfg.target_language,
            cfg.translator_base_url,
            cfg.translator_api_key,
            cfg.translator_model,
        )

    def _set_ready(self, ready: bool) -> None:
        if self._ready != ready:
            self._ready = ready
            self.ready_changed.emit(ready)

    def _report_repeated_error(self, log_title: str, user_msg: str, window_s: float = 30.0) -> None:
        """相同錯誤 30 秒內只記錄並提示一次（附重複次數），避免每句都報錯灌爆 log 與畫面。"""
        now = time.monotonic()
        key = user_msg[:160]
        last, count = self._error_seen.get(key, (0.0, 0))
        if now - last < window_s:
            self._error_seen[key] = (last, count + 1)
            return
        suffix = f"（過去 {window_s:.0f} 秒內又發生 {count} 次）" if count else ""
        self._error_seen[key] = (now, 0)
        if count:
            _log.error("%s: %s (repeated %d more times)", log_title, user_msg, count)
        else:
            _log.exception(log_title)
        self.error_occurred.emit(user_msg + suffix)

    def _set_busy(self, busy: bool) -> None:
        if self._busy != busy:
            self._busy = busy
            self.busy_changed.emit(busy)

    def _emit_prepare(self, progress: float, text: str, step_idx: int) -> None:
        self.prepare_progress_changed.emit(progress, text, step_idx)
        self.status_changed.emit(text)

    # --- 非阻塞 UI 呼叫介面（只投遞命令，立即返回）---
    def prepare(self, force: bool = False) -> None:
        self._cmd_queue.put(("PREPARE", bool(force)))

    def start(self) -> None:
        self._cmd_queue.put(("START", None))

    def set_display_active(self, active: bool) -> None:
        """v3.23：字幕視窗看得到（False＝隱藏到系統匣或縮小）。隱藏時暫停暫時辨識省電；恢復後下一次暫時辨識（≤ interim_interval_s）就接上。"""
        active = bool(active)
        if active != self._display_active:
            self._display_active = active
            _log.info("Display %s; interim recognition %s", "shown" if active else "hidden",
                      "resumed" if active else ("paused (power save)" if getattr(self._cfg, "hidden_power_save", True) else "kept"))

    def stop(self) -> None:
        self._cmd_queue.put(("STOP", None))

    def abort_now(self) -> None:
        """強制立即中斷目前所有辨識、翻譯請求與音訊擷取，不阻塞等待逾時。"""
        _log.warning("Force abort requested via hotkey/button.")
        self._abort_generation += 1
        self._stop_event.set()
        self._interim_event.set()
        self._translator.abort_inflight()
        if self._reverse_translator is not None:
            self._reverse_translator.abort_inflight()
        with self._interim_lock:
            self._pending_interim = None
            self._last_interim_text.clear()
            self._preview_times.clear()
            self._preview_src.clear()
            self._preview.clear()
            self._preview_stale.clear()
            self._smart_retry = None
        self._progressive.reset()
        while not self._audio_queue.empty():
            try:
                self._audio_queue.get_nowait()
            except queue.Empty:
                break
        while not self._final_trans_queue.empty():
            try:
                self._final_trans_queue.get_nowait()
            except queue.Empty:
                break
        self._cmd_queue.put(("ABORT", None))

    def set_locked_window(self, target: Optional[dict]) -> None:
        """鎖定或解除鎖定特定視窗以進行發聲者歸因與程序音訊隔離。"""
        normalized = copy.deepcopy(target) if isinstance(target, dict) and target.get("hwnd") else None
        self._cmd_queue.put(("SET_LOCKED_WINDOW", normalized))

    def update_config(self, cfg: AppConfig) -> None:
        self._cmd_queue.put(("UPDATE_CONFIG", copy.deepcopy(cfg)))

    def shutdown(self) -> None:
        _log.info("Pipeline shutdown requested.")
        self._shutdown_event.set()
        self._cmd_queue.put(("SHUTDOWN", None))
        if self._ctrl_thread.is_alive():
            self._ctrl_thread.join(timeout=2.0)
        self._uia_monitor.stop()
        if self._name_cards is not None:
            self._name_cards.stop()
        self._asr.close()
        self._translator.close()
        if self._reverse_translator is not None:
            self._reverse_translator.close()
        self._offline_nmt.hymt_release()

    def rename_speaker(self, speaker_id: str, new_name: str) -> None:
        updated = self._speaker_registry.assign_custom_name(speaker_id, new_name)
        if updated is not None:
            self._emit_speaker_merges()
            sid = self._speaker_registry.resolve_id(speaker_id)
            self.speaker_renamed.emit(sid, updated)
            self._record_speaker_event({"speaker_id": sid, "name": updated})
            self.speakers_changed.emit(self._speaker_registry.list_profiles())

    def merge_speaker(self, src_id: str, dst_id: str) -> None:
        """v3.11：使用者右鍵「與…合併」：src 併入 dst。"""
        if self._speaker_registry.merge_speakers(src_id, dst_id) is not None:
            self._emit_speaker_merges()
            self.speakers_changed.emit(self._speaker_registry.list_profiles())

    def _emit_speaker_merges(self) -> None:
        for src, dst, name, color, reason in self._speaker_registry.take_merge_events():
            self.speakers_merged.emit(src, dst, name, color)
            self._record_speaker_event({"speaker_id": src, "merged_into": dst, "name": name, "reason": reason.split()[0]})

    def _queue_late_name(self, ev: SegmentedEvent, spk_id: str, text: str) -> None:
        """v4.0（#106）：會議中定稿沒配到名字的句子排進待補清單（字幕常比定稿晚 1–4 秒才出現）。"""
        if not spk_id or spk_id == "mic_self" or not re.sub(r"[\W_]+", "", text or ""):
            return
        if getattr(self._uia_monitor, "match_caption_late", None) is None:
            return
        with self._late_lock:
            self._late_names.append({"spk": spk_id, "t0": ev.t_start, "t1": ev.t_end, "text": text, "scores": {},
                                     "short": bool(short_match_key(text)[0]),
                                     "due": time.time() + LATE_CAPTION_S})
            del self._late_names[:-LATE_CAPTION_MAX]

    def _clear_late_names(self) -> None:
        with self._late_lock:
            self._late_names.clear()

    def _late_name_check(self) -> None:
        """監看執行緒每輪輪詢後呼叫：待補的句子用新快照再比一次字幕；配到就照定稿時的規則綁名字（手動命名不動），
        畫面上這位語者的卡片和逐字稿都跟著改（speaker_renamed／speaker 事件，跟平常綁名字同一條路）。每句最多補一次。"""
        with self._late_lock:
            if not self._late_names:
                return
            items = list(self._late_names)
        now = time.time()
        done = []
        for it in items:
            if it["short"]:  # v4.0.9（#134）：太短的句子等字幕停了才比一次（字幕逐字長出來，「可以」可能變成「可以嗎」）
                if now >= it["due"]:
                    done.append(it)
                    name = self._uia_monitor.match_caption_short(it["t0"], it["text"])
                    if name:
                        self._apply_late_name(it["spk"], name, hint=True)
                    self._uia_monitor.note_late_match(bool(name))
                continue
            name = self._uia_monitor.match_caption_late(it["t0"], it["t1"], it["text"], it["scores"])
            if name:
                done.append(it)
                self._apply_late_name(it["spk"], name)
                self._uia_monitor.note_late_match(True)
            elif now >= it["due"]:
                done.append(it)
                self._uia_monitor.note_late_match(False)
        if done:
            with self._late_lock:
                self._late_names = [x for x in self._late_names if not any(x is d for d in done)]

    def _apply_late_name(self, spk_id: str, name: str, hint: bool = False) -> None:
        reg = self._speaker_registry
        updated = reg.hint_caption_name(spk_id, name) if hint else reg.late_caption_name(spk_id, name)
        self._emit_speaker_merges()
        if updated is not None:
            sid = self._speaker_registry.resolve_id(spk_id)
            _log.info("Speaker named from a late caption (%s)", sid)  # 不記名字（隱私）
            self.speaker_renamed.emit(sid, updated)
            self._record_speaker_event({"speaker_id": sid, "name": updated})
        self.speakers_changed.emit(self._speaker_registry.list_profiles())

    def _record_speaker_event(self, ev: dict) -> None:
        """v3.11：把改名／合併寫進逐字稿 jsonl，匯出字幕時套用最後的名字（.md／.txt 保留當下紀錄）。"""
        jsonl = getattr(self, "_session_jsonl", None)
        if jsonl is None or not self._cfg.auto_save_transcript:
            return
        try:
            # v4.0：補配晚到的名字是監看執行緒寫的，翻譯執行緒可能同時在寫句子 → 跟其他寫入用同一把鎖
            with self._jsonl_lock, jsonl.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"event": "speaker", **ev}, ensure_ascii=False) + "\n")
        except Exception as exc:
            _log.warning("Failed writing speaker event: %s", exc)

    def reset_speakers(self) -> None:
        self._media_ctx = None
        self._spk_src = None
        self._clear_late_names()
        self._speaker_registry.reset_session()
        self.speakers_changed.emit([])

    def scan_chat_speakers_now(self) -> None:
        def _job() -> None:
            self._uia_monitor.scan_once_now()
            app_name, active, roster = self._uia_monitor.get_latest_info()
            self.chat_roster_changed.emit(app_name, active, roster)

        threading.Thread(target=_job, name="UiaScanOnce", daemon=True).start()

    def _control_loop(self) -> None:
        while True:
            try:
                cmd, payload = self._cmd_queue.get(timeout=0.5)
            except queue.Empty:
                if self._shutdown_event.is_set():
                    break
                continue

            try:
                self._run_command(cmd, payload)
            except Exception as exc:  # noqa: BLE001 — v4.0.10：一個命令出錯不能讓這條執行緒結束（之後開始／停止都沒反應，只能重開程式）
                _log.exception("Pipeline command %s failed", cmd)
                if cmd == "START" and self._running:  # 開始到一半出錯：收拾乾淨，畫面回到「可以按開始」
                    try:
                        self._do_stop()
                    except Exception:  # noqa: BLE001
                        _log.exception("Cleaning up after a failed start failed")
                self.error_occurred.emit(f"初始化失敗：{exc}" if cmd in ("START", "PREPARE") else str(exc))
            if cmd == "SHUTDOWN":
                break

    def _run_command(self, cmd: str, payload: object) -> None:
        if cmd == "PREPARE":
            self._do_prepare(force_reload=bool(payload))
        elif cmd == "START":
            self._do_start()
        elif cmd == "STOP":
            self._do_stop(aborted=False)
        elif cmd == "ABORT":
            self._do_stop(aborted=True)
        elif cmd == "SET_LOCKED_WINDOW":
            self._do_set_locked_window(payload)  # type: ignore[arg-type]
        elif cmd == "UPDATE_CONFIG":
            self._do_update_config(payload)  # type: ignore[arg-type]
        elif cmd == "RESCUE":
            self._do_rescue(*payload)  # type: ignore[misc]
        elif cmd == "SHUTDOWN":
            self._do_stop(aborted=False)

    def _do_set_locked_window(self, target: Optional[dict]) -> None:
        self._locked_target = copy.deepcopy(target) if isinstance(target, dict) else None
        self._uia_monitor.set_locked_window(self._locked_target)
        self.locked_window_changed.emit(self._locked_target)
        if self._locked_target:
            exe = str(self._locked_target.get("exe") or "").strip()
            title = str(self._locked_target.get("title") or "").strip()
            short = f"[{exe}] {title[:36]}" if exe else title[:42]
            self.status_changed.emit(f"🎯 已鎖定視窗：{short}")
        else:
            self.status_changed.emit("已解除鎖定視窗（自動追蹤最上層與實際發聲程式）")
        if self._cfg.audio_mode == "locked_window":
            self._applied_audio_key = self._audio_key(self._cfg)
            if self._running:
                self._set_busy(True)
                try:
                    self._restart_audio_capture()
                    self.level_changed.emit(0.0)
                finally:
                    self._set_busy(False)

    def _do_prepare(self, force_reload: bool = False) -> bool:
        if self._ready and not force_reload:
            return True

        self._set_ready(False)
        cfg = self._cfg
        steps: list = []  # v3.26：每一步花的秒數（啟動分段計時）
        t_step = time.perf_counter()

        def lap(name: str) -> None:
            nonlocal t_step
            now = time.perf_counter()
            steps.append((name, now - t_step))
            t_step = now

        try:
            self._emit_prepare(0.18, "步驟 1/4：初始化 GPU CUDA 與音訊擷取介面…", 1)
            ensure_nvidia_dll_paths()
            helper_ok = resolve_audio_helper_exe().exists()
            lap("audio")
            _log.info("Prepare step 1/4 done (teams_helper=%s).", helper_ok)
            if self._shutdown_event.is_set():
                return False

            self._emit_prepare(0.42, "步驟 2/4：載入 Silero VAD 與 CAM++ 說話者聲紋模型…", 2)
            side_laps: dict = {}
            side_err: list = []

            def load_side() -> None:
                t = time.perf_counter()
                try:
                    self._segmenter.ensure_vad_loaded()
                    side_laps["vad"] = time.perf_counter() - t
                    t = time.perf_counter()
                    self._speaker_encoder.ensure_loaded()
                    side_laps["speaker"] = time.perf_counter() - t
                    t = time.perf_counter()
                    self._uia_monitor.start()
                    side_laps["uia"] = time.perf_counter() - t
                except Exception as exc:  # noqa: BLE001 — 交回準備執行緒照舊處理
                    side_err.append(exc)

            side = None
            if PARALLEL_PREPARE:
                # v3.67：聲音偵測、聲紋、講者名稱跟辨識模型同時載（彼此不相干；辨識模型最久）
                side = threading.Thread(target=load_side, name="PrepareSide", daemon=True)
                side.start()
            else:
                load_side()
                if side_err:
                    raise side_err[0]
                for k in ("vad", "speaker", "uia"):
                    steps.append((k, side_laps.get(k, 0.0)))
                t_step = time.perf_counter()
                _log.info("Prepare step 2/4 done (VAD + Speaker=%s).", self._speaker_encoder.backend_name)
            if self._shutdown_event.is_set():
                return False

            if cfg.asr_provider == "local_whisper":
                self._emit_prepare(0.68, f"步驟 3/4：預載入 Whisper 語音模型（{cfg.whisper_model}）…", 3)
            else:
                self._emit_prepare(0.68, "步驟 3/4：檢查雲端語音辨識 (STT) 設定…", 3)
            self._asr.warmup(status_cb=lambda msg: self._emit_prepare(0.68 + 0.20 * self._asr.download_fraction, f"步驟 3/4：{msg}", 3))
            lap("asr")
            if side is not None:
                side.join()
                if side_err:
                    raise side_err[0]
                for k in ("vad", "speaker", "uia"):
                    steps.append((k + "∥", side_laps.get(k, 0.0)))  # ∥ = 跟辨識模型同時載，不算進總時間
                lap("side_wait")
                _log.info("Prepare step 2/4 done (VAD + Speaker=%s).", self._speaker_encoder.backend_name)
            _log.info("Prepare step 3/4 done (ASR=%s).", self._asr.backend_label)
            if self._asr.gpu_fallback:
                self.asr_gpu_fallback.emit(self._asr.backend_label)
            if self._shutdown_event.is_set():
                return False

            self._emit_prepare(0.92, "步驟 4/4：確認翻譯引擎連線與暖機…", 4)
            self.check_local_llm(cfg)
            try:
                self._translator.translate("OK", detected_lang="en", is_interim=True)
            except Exception as exc:
                _log.warning("Translator warmup warning (will retry on first line): %s", exc)
            self._emit_backend_info()
            lap("translator")
            _log.info("Prepare step 4/4 done (Translator=%s).", self._translator.current_backend_label())
            self.prepare_timing = dict(steps)
            _log.info("Prepare timing: %s | total %.1fs", ", ".join(f"{k} {v:.1f}s" for k, v in steps),
                      sum(v for k, v in steps if not k.endswith("∥")))

            self._set_ready(True)
            ready_msg = "背景全部就緒，可按「▶ 開始翻譯」"
            if self._asr.gpu_fallback:
                ready_msg = "背景全部就緒（顯示卡暫時不能用，語音辨識先用 CPU），可按「▶ 開始翻譯」"
            self.prepare_progress_changed.emit(1.0, "✅ 所有模型與音訊已就緒！請點擊「▶ 開始翻譯」", 4)
            if not self._running:
                self.status_changed.emit(ready_msg)
            return True
        except Exception as exc:
            _log.exception("Pipeline prepare failed")
            err = str(exc) if isinstance(exc, ModelDownloadError) else f"初始化失敗：{exc}"
            self._set_ready(False)
            self.prepare_progress_changed.emit(0.0, f"⚠ {err}", 0)
            self.error_occurred.emit(err)
            self.prepare_failed.emit(err)
            return False

    def _do_update_config(self, cfg: AppConfig) -> None:
        cfg = copy.deepcopy(cfg)
        old_audio = self._applied_audio_key
        old_asr = self._applied_asr_key
        old_trans = self._applied_trans_key

        new_audio = self._audio_key(cfg)
        new_asr = self._asr_key(cfg)
        new_trans = self._trans_key(cfg)

        _log.info(
            "Applying config: audio=%s (changed=%s), whisper=%s (changed=%s), lang=%s",
            cfg.audio_mode,
            old_audio != new_audio,
            cfg.whisper_model,
            old_asr != new_asr,
            cfg.source_language,
        )

        self._cfg = cfg
        self._progressive.commit_sentence_end = self._smart_preview_on(cfg)
        perf.set_active_plan(perf.thread_plan(cfg))
        self._applied_audio_key = new_audio
        self._applied_asr_key = new_asr
        self._applied_trans_key = new_trans

        self._segmenter.update_config(cfg)
        self._mic_segmenter.update_config(cfg)
        self._asr.update_config(cfg)
        if self._running:
            self._asr.preload_fallback()  # 執行中改成「雲端辨識＋智慧自動」：備援在背景載（不是這個組合時什麼都不做）
        self._translator.update_config(cfg)
        self._hymt_release_gen += 1
        if cfg.translator_provider not in HYMT_PROVIDERS:
            if self._running and HYMT_RELEASE_GRACE_S > 0:
                timer = threading.Timer(HYMT_RELEASE_GRACE_S, self._hymt_release_due, args=(self._hymt_release_gen,))
                timer.daemon = True
                timer.start()
            else:
                self._offline_nmt.hymt_release()  # 改用不需要 AI 離線翻譯的引擎 → 釋放顯存
        elif self._running:
            self._offline_nmt.hymt_prewarm_for(cfg.translator_provider, cfg.source_language, cfg.target_language)
        if self._reverse_translator is not None:
            self._reverse_translator.update_config(two_way.reverse_translation_config(cfg, self._peer_lang_seen))
            self._reverse_peer_lang = self._peer_lang_seen
        self._uia_monitor.set_enabled(cfg.capture_chat_speaker_names)
        self._uia_monitor.set_ocr_enabled(cfg.enable_ocr_speaker_lookup)
        if self._name_cards is not None and not self._name_cards_on():
            self._name_cards.stop()  # 設定關掉：辨識用的子行程馬上收掉

        # 1) ASR 模型或推論裝置變更 -> 鎖定開始鈕並在背景安全重載
        if new_asr != old_asr and self._asr.needs_model_load(cfg):
            self._set_busy(True)
            try:
                was_running = self._running
                if was_running:
                    self._stop_audio_capture()
                self._set_ready(False)
                self._emit_prepare(0.65, f"步驟 3/4：正在切換語音辨識模型（{cfg.whisper_model}）…", 3)
                self._asr.warmup(status_cb=lambda msg: self._emit_prepare(0.68 + 0.20 * self._asr.download_fraction, f"步驟 3/4：{msg}", 3))
                self._set_ready(True)
                self.prepare_progress_changed.emit(1.0, "✅ 語音模型切換完成！", 4)
                if was_running:
                    self._drain_audio_and_reset()
                    self._start_audio_capture()
            except Exception as exc:
                _log.exception("ASR model switch failed")
                self._set_ready(False)
                err = str(exc) if isinstance(exc, ModelDownloadError) else f"模型切換失敗：{exc}"
                self.prepare_progress_changed.emit(0.0, f"⚠ {err}", 0)
                self.error_occurred.emit(err)
                self.prepare_failed.emit(err)
            finally:
                self._set_busy(False)
                self._emit_backend_info()
            return

        # 2) 音訊來源或裝置變更 -> 若執行中則立即熱切換，不需暫停重開
        if new_audio != old_audio:
            mode_label = AUDIO_MODE_LABELS.get(cfg.audio_mode, cfg.audio_mode)
            if self._running:
                self._set_busy(True)
                try:
                    self.status_changed.emit(f"正在即時切換音訊來源：{mode_label}…")
                    self._restart_audio_capture()
                    self.level_changed.emit(0.0)
                finally:
                    self._set_busy(False)
            else:
                hint = "可點擊「▶ 開始翻譯」" if self._ready else "背景準備中…"
                self.status_changed.emit(f"已切換來源：{mode_label}（{hint}）")

        # 3) 翻譯引擎變更 -> 快速更新狀態與後端顯示
        if new_trans != old_trans and self._ready:
            threading.Thread(target=self._warmup_translator, name="TranslatorWarmup", daemon=True).start()
        else:
            self._emit_backend_info()

    def _reload_asr_on_start(self, status: str) -> bool:
        """按開始時重新載入語音模型。失敗（例如要改用的 CPU 模型還沒下載、又連不上網路）→ 跟準備失敗一樣說原因、
        給「再試一次」，回 False（v4.0.10：以前例外一路往外丟，控制執行緒結束，之後開始／停止都沒反應）。"""
        self.status_changed.emit(status)
        try:
            self._asr.warmup(status_cb=self.status_changed.emit)
            return True
        except Exception as exc:  # noqa: BLE001
            _log.exception("ASR reload on start failed")
            err = str(exc) if isinstance(exc, ModelDownloadError) else f"初始化失敗：{exc}"
            self._set_ready(False)  # 模型已經丟掉：下一次「再試一次」或開始會重新準備
            self.prepare_progress_changed.emit(0.0, f"⚠ {err}", 0)
            self.error_occurred.emit(err)
            self.prepare_failed.emit(err)
            return False

    def _do_start(self) -> None:
        if self._running:
            return
        self._set_busy(True)
        try:
            if self._cfg.asr_provider == "openai_compatible_stt" and not (self._cfg.stt_api_key or "").strip():
                # 未填金鑰時拒絕開始（過去會開始後每一句都報錯，log 累積數百筆相同錯誤）
                msg = STT_KEY_MISSING_MSG
                _log.warning("Start refused: cloud STT selected without an API key")
                self.status_changed.emit(msg)
                self.error_occurred.emit(msg)
                return
            if self._cfg.translator_provider in translator_mod.LOCAL_LLM_NAMES:
                self.check_local_llm()
            if not self._ready:
                if not self._do_prepare():
                    return
            elif self._asr.drop_if_packs_switched() and self._cfg.asr_provider == "local_whisper":
                # v4.0.10：停止期間在 📦 清單停用或啟用了顯示卡／內顯加速包 → 照現在的狀態重新載入（雲端辨識的備援在下面載）
                if not self._reload_asr_on_start("加速包有停用或啟用，重新載入語音模型…"):
                    return
                _log.info("ASR reloaded after an acceleration pack was switched: %s", self._asr.backend_label)
                self._emit_backend_info()
            elif self._cfg.asr_provider == "local_whisper" and self._asr.retry_gpu():
                # v3.16：上次顯示卡不能用改跑 CPU（例如顯示卡記憶體被其他程式占滿）→ 每次按開始再試一次顯示卡
                if not self._reload_asr_on_start("再試一次用顯示卡辨識…"):
                    return
                _log.info("ASR GPU retry on start: %s", self._asr.backend_label)
                self._emit_backend_info()
                if self._asr.gpu_fallback:
                    self.asr_gpu_fallback.emit(self._asr.backend_label)

            self._asr.on_route = self._on_asr_route
            self._asr.new_session()
            self._callout.reset()
            self._perf.reset()
            if self._meeting_log is not None:
                from .config import APP_VERSION

                self._meeting_log.start(APP_VERSION, perf_check.hardware_names())
            self._perf_asr.clear()
            self._perf_mt.clear()
            self._perf_skip0 = self.interim_skipped
            if self._asr.preload_fallback():
                # v3.36.1：雲端辨識＋智慧自動 → 本機模型先在背景載好（只用這台已經有的檔案），雲端被拒絕時馬上接得上
                _log.info("Cloud STT with smart auto: loading the local model in the background as a fallback")

            _log.info("Starting translation pipeline (audio=%s, model=%s)...", self._cfg.audio_mode, self._cfg.whisper_model)
            self._stop_event.clear()
            self._translator.reset_abort()
            self._drain_audio_and_reset()
            self._translator.reset_context()
            self._translator.new_session()  # v3.26：這一場停用的本機 LLM 重新算
            if self._reverse_translator is not None:
                self._reverse_translator.reset_abort()
                self._reverse_translator.reset_context()
                self._reverse_translator.new_session()
            self._init_transcript_files()

            while not self._final_trans_queue.empty():
                try:
                    self._final_trans_queue.get_nowait()
                except queue.Empty:
                    break

            self._stall.reset(full=True)
            self._stall_me.reset(full=True)
            self._pending_outage = None
            with self._outage_alert_lock:
                self._outage_alerted = False
            self._running = True
            self._asr_thread = threading.Thread(target=self._asr_worker, name="ASRWorker", daemon=True)
            self._trans_final_thread = threading.Thread(
                target=self._final_translator_worker, name="FinalTranslator", daemon=True
            )
            self._trans_interim_thread = threading.Thread(
                target=self._interim_translator_worker, name="InterimTranslator", daemon=True
            )
            self._asr_thread.start()
            self._trans_final_thread.start()
            self._trans_interim_thread.start()

            self._start_audio_capture()
            self._uia_monitor.set_active(True)
            self._offline_nmt.hymt.renew_if_accel_changed()  # v4.0.10：加速包停用／啟用過 → 照現在的狀態重新啟動
            if self._cfg.translator_provider in HYMT_PROVIDERS and self._offline_nmt.hymt_prewarm_for(
                    self._cfg.translator_provider, self._cfg.source_language, self._cfg.target_language):
                # v3.10：背景啟動 AI 離線翻譯（第一次暖機可能要數十秒），就緒前由原本的引擎翻譯
                self.status_changed.emit("🧠 AI 離線翻譯啟動中，就緒前先用其他翻譯引擎…")
            if self._cfg.translator_provider in HYMT_PROVIDERS and self._offline_nmt.hymt_big.usable():
                # v3.47：這場用 7B 還是 1.8B，只在按開始時看剩餘顯存決定（會議中不換）
                if self._offline_nmt.choose_hymt_for_session(perf.free_vram_gb()) == "7b":
                    self.status_changed.emit("🧠 這場用 AI 離線翻譯 7B 高品質版（準備好之前先用 1.8B）")
            else:
                self._offline_nmt.big_chosen = False
            self._emit_backend_info()
            self.running_changed.emit(True)
        finally:
            self._set_busy(False)

    def _do_stop(self, aborted: bool = False) -> None:
        if not self._running and not aborted:
            return
        _log.info("Stopping translation pipeline (aborted=%s)...", aborted)
        self._set_busy(True)
        try:
            was_running = self._running
            self._running = False
            self._stop_event.set()
            self._interim_event.set()
            if aborted:
                self._translator.abort_inflight()
            self._stop_audio_capture()
            self._uia_monitor.set_active(False)
            if self._name_cards is not None:
                self._name_cards.stop()  # 停止監聽：不留著辨識用的子行程

            join_timeout = 0.25 if aborted else 1.0
            for th in (self._asr_thread, self._trans_final_thread, self._trans_interim_thread):
                if th and th.is_alive():
                    th.join(timeout=join_timeout)

            if aborted:
                self._drain_audio_and_reset()
                while not self._final_trans_queue.empty():
                    try:
                        self._final_trans_queue.get_nowait()
                    except queue.Empty:
                        break

            self.level_changed.emit(0.0)
            self.running_changed.emit(False)
            if aborted:
                notice = ABORT_NOTICE
                self.status_changed.emit(notice)
                self.aborted_notice.emit(notice)
            elif was_running:
                self.status_changed.emit("已暫停（切換來源或按「▶ 開始翻譯」可立即繼續）")
            self._clear_late_names()  # v4.0：停止就不再補配
            if was_running:
                self._write_perf_check()
                self._log_meeting_matches()
            if self._offline_nmt.big_chosen or self._offline_nmt.hymt_big.ready():
                # v3.47：7B 只在會議中占顯存；停止就放掉（下次開始再看剩餘顯存決定）
                self._offline_nmt.big_chosen = False
                self._offline_nmt.hymt_big.stop()
            trim_process_memory()
            _log.info("Pipeline stopped (aborted=%s).", aborted)
        finally:
            self._set_busy(False)

    def _on_hymt_state(self, state: str, detail: str) -> None:
        """AI 離線翻譯狀態改變（在啟動執行緒呼叫；Signal 可跨執行緒 emit）。"""
        if self._shutdown_event.is_set():
            return
        if state == local_mt.STATE_READY and detail == "cpu_slow":
            # v3.32：在這台太慢、平常不用；現在沒有別的翻譯可用才用它
            self.status_changed.emit("✅ 沒有其他翻譯可用，先用 AI 離線翻譯（在這台電腦上比較慢）")
        elif state == local_mt.STATE_READY:
            where = "顯卡" if detail == "cuda" else "CPU"
            self.status_changed.emit(f"✅ AI 離線翻譯已就緒（{where}）")
        elif state == local_mt.STATE_TOO_SLOW:
            self.status_changed.emit(f"⚠ 這台電腦跑 AI 離線翻譯太慢（每句約 {detail} 秒），改用其他翻譯引擎")
        elif state == local_mt.STATE_FAILED and detail == "server exited":
            self.status_changed.emit("⚠ AI 離線翻譯意外結束，改用其他翻譯引擎（下一句會自動重啟一次）")
        elif state == local_mt.STATE_FAILED:
            self.status_changed.emit("⚠ AI 離線翻譯無法啟動，改用其他翻譯引擎（詳情見 log）")
        self._emit_backend_info()

    def _hymt_release_due(self, gen: int) -> None:
        """換成用不到 AI 離線翻譯的模式已經過了 HYMT_RELEASE_GRACE_S 秒、而且沒有再換回來 → 關掉，釋放顯存。"""
        if gen == self._hymt_release_gen and self._cfg.translator_provider not in HYMT_PROVIDERS and not self._shutdown_event.is_set():
            _log.info("AI offline translation not needed for %.0fs; releasing it", HYMT_RELEASE_GRACE_S)
            self._offline_nmt.hymt_release()

    def _on_asr_route(self, info: dict) -> None:
        """v3.36.1：雲端辨識的狀況變了（被拒絕、改用本機、恢復）→ 狀態列說一次，引擎那一行跟著改。
        由辨識執行緒或備援載入執行緒呼叫，只發訊號。"""
        kind, fb, prev = info.get("kind") or "", info.get("fallback") or "", info.get("prev")
        msg = ""
        if kind:
            why = CLOUD_KIND_TEXT.get(kind, "不能用")
            if fb == "ready":
                msg = f"⚠ 雲端語音辨識{why}，已自動改用本機辨識，恢復後會自動切回"
            elif fb == "loading":
                msg = f"⚠ 雲端語音辨識{why}，本機辨識載入中"
            elif fb == "missing":
                msg = f"⚠ 雲端語音辨識{why}；這台還沒有下載過本機語音模型，沒辦法接手（到 ⚙ 設定改用「本機 Whisper」就會下載）"
            elif fb == "off" and self._cfg.translator_provider != "auto_best":
                msg = f"⚠ 雲端語音辨識{why}；翻譯選「智慧自動」時才會自動改用本機辨識"
            else:
                msg = f"⚠ 雲端語音辨識{why}"
        elif info.get("limited") and not (prev and prev[1] and not prev[0]):
            if fb == "ready":
                msg = "ℹ 雲端語音辨識每分鐘次數有限：定稿用雲端，即時預覽改用本機辨識"
            else:
                msg = "ℹ 雲端語音辨識每分鐘次數有限：定稿優先，即時預覽會變少"
        elif prev and prev[0]:
            msg = "✅ 雲端語音辨識恢復了"
        if msg and self._running:
            self.status_changed.emit(msg)
        self._emit_backend_info()

    def _emit_backend_info(self) -> None:
        asr_info = self._asr.backend_label
        trans_info = self._translator.current_backend_label()
        spk_info = self._speaker_encoder.backend_name if self._cfg.enable_speaker_diarization else "關閉"
        self.backend_changed.emit(f"UI: D3D11 GPU | ASR: {asr_info} | 譯: {trans_info} | 聲紋: {spk_info}")

    def _warmup_translator(self) -> None:
        if self._cfg.translator_provider == "offline_nmt":
            if self._offline_nmt.can_translate(self._cfg.source_language, self._cfg.target_language):
                route = self._offline_nmt.describe_route(self._cfg.source_language, self._cfg.target_language)
                self.status_changed.emit(f"📦 已無縫切換至離線翻譯（{route}）")
            else:
                self.status_changed.emit("⚠ " + self._offline_nmt.missing_message(self._cfg.source_language, self._cfg.target_language))
            self._emit_backend_info()
            return
        try:
            self._translator.translate("OK", detected_lang="en", is_interim=True)
        except Exception as exc:
            _log.warning("Translator warmup failed: %s", exc)
        self._emit_backend_info()

    def _init_transcript_files(self) -> None:
        if not self._cfg.auto_save_transcript:
            self._session_md = None
            self._session_txt = None
            self._session_jsonl = None
            return
        TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._session_md = TRANSCRIPTS_DIR / f"teams_transcript_{stamp}.md"
        self._session_txt = TRANSCRIPTS_DIR / f"teams_transcript_{stamp}.txt"
        # 每句含實際語音起訖時間（epoch 秒），供逐字稿匯出 .srt / .ass 使用
        self._session_jsonl = TRANSCRIPTS_DIR / f"teams_transcript_{stamp}.jsonl"
        self._session_jsonl.write_text("", encoding="utf-8")
        self._session_md.write_text(
            f"# 譯活逐字稿 ({datetime.now().strftime('%Y-%m-%d %H:%M:%S')})\n\n",
            encoding="utf-8",
        )
        self._session_txt.write_text("", encoding="utf-8")

    def _append_transcript_file(self, item: SubtitleItem) -> None:
        if not self._cfg.auto_save_transcript:
            return
        spk_tag_md = f" **【{item.speaker_name}】**" if item.speaker_name else ""
        spk_tag_txt = f" 【{item.speaker_name}】" if item.speaker_name else ""
        try:
            if self._session_md is not None:
                with self._session_md.open("a", encoding="utf-8") as f:
                    f.write(
                        f"### [{item.timestamp}]{spk_tag_md} `{item.language}`\n"
                        f"- **原文**：{item.original}\n"
                        f"- **譯文**：{item.translation}\n\n"
                    )
            if self._session_txt is not None:
                with self._session_txt.open("a", encoding="utf-8") as f:
                    f.write(f"[{item.timestamp}]{spk_tag_txt} ({item.language}) {item.original}\n-> {item.translation}\n\n")
            jsonl = getattr(self, "_session_jsonl", None)
            if jsonl is not None:
                rec = {
                    "utt": int(item.utterance_id),  # v3.15：對得上右鍵 👍／👎 標記（會後校對）
                    "t_start": round(float(item.t_start), 3),
                    "t_end": round(float(item.t_end), 3),
                    "clock": item.timestamp,
                    "speaker": item.speaker_name,
                    "speaker_id": item.speaker_id,
                    "language": item.language,
                    "original": item.original,
                    "translation": item.translation,
                }
                with self._jsonl_lock, jsonl.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as exc:
            _log.warning("Failed writing transcript: %s", exc)

    @Slot(int, str, str, str, bool)
    def record_mark(self, utt_id: int, rating: str, original: str, translation: str, live: bool) -> None:
        """v3.15 右鍵 👍／👎：寫進這場會議的逐字稿 jsonl（{"event":"mark"}，會後校對用）；沒有自動存逐字稿時寫 marks.jsonl。"""
        rec = {"event": "mark", "utt": int(utt_id), "rating": rating, "original": original, "translation": translation,
               "live": bool(live), "clock": datetime.now().strftime("%H:%M:%S")}
        jsonl = getattr(self, "_session_jsonl", None) if self._cfg.auto_save_transcript else None
        target = jsonl or MARKS_PATH
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with self._jsonl_lock, target.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as exc:
            _log.warning("Failed writing mark: %s", exc)

    def _start_audio_capture(self) -> None:
        cfg = self._cfg
        if self._pending_outage is None:
            # 換裝置／換模型／換鎖定視窗而重開擷取：舊中斷沒接回就被丟掉 → 之後的新中斷要能再通知
            # （救回 RESCUE 帶著同一次中斷 _pending_outage 時保留，同一次中斷不重複通知）
            with self._outage_alert_lock:
                self._outage_alerted = False
        if cfg.audio_mode == "locked_window":
            target = self._locked_target or {}
            explicit_pid = int(target.get("root_pid") or target.get("pid") or 0)
            exe = str(target.get("exe") or cfg.target_process_name or "")
            label = str(target.get("title") or exe or "鎖定視窗")
            if explicit_pid > 0:
                self._capture = TeamsProcessLoopbackCapture(
                    process_name=exe,
                    explicit_pid=explicit_pid,
                    display_label=label,
                    on_frame=self._enqueue_audio,
                    on_level=self.level_changed.emit,
                    on_status=self.status_changed.emit,
                    on_error=self._on_capture_error,
                )
            else:
                self.status_changed.emit("⚠ 尚未用 🎯 準心鎖定目標視窗，暫以系統音訊替代擷取")
                self._capture = WasapiPyAudioCapture(
                    mode="system_loopback",
                    device_index=cfg.loopback_device_index,
                    on_frame=self._enqueue_audio,
                    on_level=self.level_changed.emit,
                    on_status=self.status_changed.emit,
                    on_error=self._on_capture_error,
                )
        elif cfg.audio_mode == "teams_process":
            self._capture = TeamsProcessLoopbackCapture(
                process_name=cfg.target_process_name,
                on_frame=self._enqueue_audio,
                on_level=self.level_changed.emit,
                on_status=self.status_changed.emit,
                on_error=self._on_capture_error,
            )
        elif cfg.audio_mode == "two_way":
            # 系統音訊＝對方、麥克風＝我；音量表顯示兩路中較大者
            self._capture = WasapiPyAudioCapture(
                mode="system_loopback",
                device_index=cfg.loopback_device_index,
                on_frame=self._enqueue_audio,
                on_level=lambda v: self._on_channel_level(two_way.CH_PEER, v),
                on_status=self.status_changed.emit,
                on_error=self._on_capture_error,
            )
            self._mic_capture = WasapiPyAudioCapture(
                mode="microphone",
                device_index=cfg.mic_device_index,
                on_frame=self._enqueue_mic,
                on_level=lambda v: self._on_channel_level(two_way.CH_ME, v),
                on_status=lambda _msg: None,  # 狀態列只顯示對方那一路，避免兩路訊息互相覆蓋
                on_error=self._on_capture_error,
            )
            self._wire_capture(self._mic_capture, primary=False)
            self._mic_capture.start()
            peer = two_way.display_name(cfg.two_way_peer_name, two_way.PEER_DEFAULT)
            me = two_way.display_name(cfg.two_way_me_name, two_way.ME_DEFAULT)
            self.status_changed.emit(f"🔁 雙向對話：系統音訊＝{peer}、麥克風＝{me}（建議戴耳機，避免回音）")
        elif cfg.audio_mode == "system_loopback":
            self._capture = WasapiPyAudioCapture(
                mode="system_loopback",
                device_index=cfg.loopback_device_index,
                on_frame=self._enqueue_audio,
                on_level=self.level_changed.emit,
                on_status=self.status_changed.emit,
                on_error=self._on_capture_error,
            )
        else:
            self._capture = WasapiPyAudioCapture(
                mode="microphone",
                device_index=cfg.mic_device_index,
                on_frame=self._enqueue_audio,
                on_level=self.level_changed.emit,
                on_status=self.status_changed.emit,
                on_error=self._on_capture_error,
            )
        self._wire_capture(self._capture, primary=True)
        self._capture.start()

    # ---- v3.9.0 自動恢復（A2 睡眠喚醒、A3 停擺救回、A4 恢復提示、A5 紀錄）----
    def _wire_capture(self, cap: BaseAudioCapture, primary: bool) -> None:
        cap.on_recovered = self._on_capture_recovered
        cap.on_outage_long = self._on_outage_long
        if primary and self._pending_outage is not None:
            kind, reason, t0 = self._pending_outage
            self._pending_outage = None
            cap.mark_outage(kind, reason, t0)

    def _on_capture_recovered(self, kind: str, reason: str, secs: float) -> None:
        RECOVERY_LOG.record(kind, reason, secs)
        self._stall.reset()  # 只重算這一段；連續救回仍沒結果時維持拉長的間隔
        self._stall_me.reset()
        with self._outage_alert_lock:
            self._outage_alerted = False  # 接回了：之後的新中斷可以再通知

    def _on_outage_long(self, secs: float) -> None:
        # v3.9.0：兩個擷取（雙向模式）同時中斷只跳一次系統匣通知
        with self._outage_alert_lock:
            if self._outage_alerted:
                return
            self._outage_alerted = True
        self.recovery_alert.emit(f"音訊已中斷超過 {int(NOTICE_AFTER_S)} 秒仍未恢復，請檢查耳機或音訊裝置是否已連線。")

    @Slot(str)
    def on_power_event(self, kind: str) -> None:
        """WM_POWERBROADCAST（由視窗的原生事件過濾器轉來）。喚醒會連發多次，10 秒內只處理一次。"""
        if kind != "resume":
            return
        now = time.monotonic()
        if now - self._last_resume < 10.0:
            return
        self._last_resume = now
        _log.info("System resumed from sleep (running=%s)", self._running)
        if self._running:
            self._cmd_queue.put(("RESCUE", ("sleep_wake", "電腦睡眠喚醒", now)))

    def _do_rescue(self, kind: str, reason: str, t0: float) -> None:
        """在控制執行緒重開擷取；新擷取接上時回報「已恢復（x 秒）」並寫恢復紀錄。"""
        if not self._running or self._stop_event.is_set():
            return
        _log.warning("Audio rescue [%s]: %s", kind, reason)
        if kind == "sleep_wake":
            self.status_changed.emit("💤 電腦已從睡眠喚醒，正在重新連接音訊…")
        else:
            self.status_changed.emit(f"⚠ {reason}，正在重新連接音訊…")
        self._stop_audio_capture()
        self._pending_outage = (kind, reason, t0)
        self._start_audio_capture()

    def _on_capture_error(self, msg: str) -> None:
        _log.error("AudioCapture error: %s", msg)
        self.error_occurred.emit(msg)

    def _on_channel_level(self, ch: str, level: float) -> None:
        self._levels[ch] = float(level)
        self.level_changed.emit(max(self._levels.values()))

    def _stop_audio_capture(self) -> None:
        for attr in ("_capture", "_mic_capture"):
            cap = getattr(self, attr)
            if cap is not None:
                try:
                    cap.stop()
                except Exception as exc:
                    _log.warning("AudioCapture stop error: %s", exc)
                setattr(self, attr, None)
        self._levels = {two_way.CH_PEER: 0.0, two_way.CH_ME: 0.0}

    def _drain_audio_and_reset(self) -> None:
        while not self._audio_queue.empty():
            try:
                self._audio_queue.get_nowait()
            except queue.Empty:
                break
        with self._interim_lock:
            self._pending_interim = None
            self._last_interim_text.clear()
            self._preview_times.clear()
            self._preview_src.clear()
            self._preview.clear()
            self._preview_stale.clear()
            self._smart_retry = None
        self._progressive.reset()
        self._segmenter.reset()
        self._mic_segmenter.reset()
        self._echo.reset()
        self._mic_gate.reset()
        self._echo_utts.clear()
        self._shown_utts.clear()
        self._shown_pending.clear()

    def _normalize_chinese(self, text: str, lang: str) -> tuple[str, str]:
        """v3.20.1 實際語言跟設定的來源不同時（使用者整理的兩個原則）：
        ① 照實際聽到的語言：字形看得出來的中日韓（假名＝日文、韓文字＝韓文、中文為主＝中文）改標實際語言，
           翻譯端就照實際語言翻（中文對中文目標＝不重翻）；
        ② 顯示照設定：中文原文照目標語言的字體（目標繁中 → 繁體、目標簡中 → 簡體），逐字稿／匯出跟著一樣。
        日文／韓文來源的純漢字句不改（日文也可能整句都是漢字）。"""
        cfg = self._cfg
        src = (cfg.source_language or "auto").lower()
        low = (lang or "").lower()
        actual = script_language(text)
        if actual in ("ja", "ko"):
            return text, (actual if low != actual else lang)
        if actual == "zh" and src not in ("ja", "ko") and low not in ("ja", "ko"):
            if not low.startswith("zh"):
                lang = "zh"
            tgt = cfg.target_language
            if src == "auto" and tgt not in ("zh-TW", "zh-CN"):
                # v3.49.1（#73）：來源自動偵測、目標不是中文時，中文原文照使用者慣用的中文字體（last_zh_target）。
                # 以前靠送給 Whisper 的繁體提示句；自動偵測不再送（會把英文寫成中文），改在這裡轉。
                # 其他來源設定照舊（來源英文＋目標英文聽到中文：不轉字，test_zh_original_tw）。
                tgt = "zh-CN" if getattr(cfg, "last_zh_target", "zh-TW") == "zh-CN" else "zh-TW"
            return chinese_original_for(text, tgt, src), lang
        return text, lang

    def _check_media_change(self, ev: SegmentedEvent) -> None:
        """v3.20.1：出聲的影片換了（例：本機播放器 → 瀏覽器的 FB 影片）→ 講者從頭來。
        換看 FB 影片後字幕卡還標著上一部的片名（新影片的聲音被比對到上一部的講者）。
        只看定稿句、而且整句期間都是同一個視窗（別的程式響一聲不算）；會議不受影響。"""
        ctx_fn = getattr(self._uia_monitor, "media_context", None)
        if ctx_fn is None:
            return
        kind, key = ctx_fn(ev.t_start, ev.t_end)
        if not key or kind == "meeting":
            return
        prev = getattr(self, "_media_ctx", None)
        self._media_ctx = (kind, key)
        if prev and prev[1] != key and "media_host" in (prev[0], kind):
            cards = getattr(self, "_name_cards", None)
            if cards is not None:
                cards.reset()  # 上一部影片的名牌不算到新影片的講者頭上
            # v3.27（#53）：回到之前看過的影片 → 那時的講者回來（以前一律從頭來，視窗來回切一次就多一個「語者 1」）
            retired, restored = self._speaker_registry.switch_media(prev[1], key)
            if retired or restored:
                same = prev[1].split("|", 1)[0] == key.split("|", 1)[0]
                # 不記標題也不記程式名（隱私，U15）：只記種類與短代號，看得出是不是在兩個來源之間來回切
                _log.info("Media source changed (%s, %s#%s -> %s#%s); %d previous speakers retired, %d restored",
                          "same program, other window or title" if same else "other program",
                          prev[0], _ctx_tag(prev[1]), kind, _ctx_tag(key), retired, restored)

    def _note_speaker_source(self, ev: SegmentedEvent, source_kind: str, uia_src: str) -> None:
        """v3.72（#87）：12-16 那場會議沒有任何一行說得出「名字從哪個視窗來」——_check_media_change 遇到會議直接跳過。
        現在每次來源換了（包括換到會議）記一行：種類＋代號（加鹽雜湊，U15：不記標題、程式名、人名）＋ Teams 是否在通話中；
        會議中每句的名字來源只記次數，離開會議或停止時記一行。"""
        ctx_fn = getattr(self._uia_monitor, "media_context", None)
        kind, key = ctx_fn(ev.t_start, ev.t_end) if ctx_fn is not None else ("", "")
        call_fn = getattr(self._uia_monitor, "in_call", None)
        in_call = bool(call_fn()) if callable(call_fn) else False
        if key:
            cur = (kind or source_kind, key)
            prev = self._spk_src
            if cur != prev:
                self._clear_late_names()  # v4.0：換來源就不補上一個來源的句子
                if prev and prev[0] == "meeting":
                    self._log_meeting_matches()
                _log.info("Speaker source: %s -> %s#%s (in_call=%s)",
                          f"{prev[0]}#{_ctx_tag(prev[1])}" if prev else "none", cur[0], _ctx_tag(cur[1]), in_call)
                self._spk_src = cur
        if source_kind == "meeting":
            k = uia_src or "none"
            self._meeting_matches[k] = self._meeting_matches.get(k, 0) + 1
        note_fn = getattr(self._uia_monitor, "note_final_match", None)
        if callable(note_fn):
            note_fn()  # v4.0（#106）：這句停在哪一步（同一執行緒剛配的那次；只有次數）

    def _log_meeting_matches(self) -> None:
        m, self._meeting_matches = self._meeting_matches, {}
        if m:
            _log.info("Meeting speaker names: %s", ", ".join(f"{k}={v}" for k, v in sorted(m.items())))
        # v4.0（#106）：每場會議一行健康紀錄（只有數字）：UI Automation 開成沒、讀到幾次字幕、幾組配對、每句停在哪一步
        health_fn = getattr(self._uia_monitor, "take_health_line", None)
        line = health_fn() if callable(health_fn) else ""
        if line:
            _log.info("Speaker name health: %s", line)

    def _name_cards_on(self) -> bool:
        cfg = self._cfg
        return bool(getattr(cfg, "ocr_name_cards", True) and cfg.enable_ocr_speaker_lookup and cfg.capture_chat_speaker_names
                    and cfg.audio_mode not in ("microphone", "two_way"))

    def _name_card_scan(self) -> None:
        """v3.25：每次有辨識結果時（事件，不是計時器）看要不要瞄一眼影片畫面上的名牌。"""
        if not self._name_cards_on():
            return
        win_fn = getattr(self._uia_monitor, "media_window", None)
        hwnd = win_fn() if win_fn is not None else 0
        if not hwnd:
            return
        if self._name_cards is None:
            from .name_cards import NameCardWatcher

            self._name_cards = NameCardWatcher()
        self._name_cards.resume()
        self._name_cards.request_scan(hwnd)

    def _name_card_vote(self, ev: SegmentedEvent, spk_id: str) -> str:
        """這句話期間畫面上剛好只有一張名牌 → 記給這位講者；名字因此改了就回傳新的顯示名稱。"""
        if self._name_cards is None or not spk_id or not self._name_cards_on():
            return ""
        names = self._name_cards.names_between(ev.t_start, ev.t_end)
        seen = self._name_cards.recent_names()
        if seen and hasattr(self._uia_monitor, "add_roster_names"):
            self._uia_monitor.add_roster_names([chinese_original_tw(n, self._cfg.target_language) for n in seen])
        if len(names) != 1:
            return ""
        shown = chinese_original_tw(names[0], self._cfg.target_language)
        return self._speaker_registry.vote_name_card(spk_id, shown) or ""

    def _resolve_speaker(self, ev: SegmentedEvent, asr_text: str, commit: bool = True) -> tuple[str, str, str]:
        """commit=False（即時預覽）只查像誰，不改語者資料（v3.15）；定稿才更新聲紋、名字票、合併。"""
        cfg = self._cfg
        if not cfg.enable_speaker_diarization and not cfg.capture_chat_speaker_names:
            return "", "", "#4EA3FF"

        uia_name = ""
        uia_src = ""
        source_kind = "meeting"
        if cfg.capture_chat_speaker_names and cfg.audio_mode != "microphone":
            uia_name, uia_src, source_kind, _ = self._uia_monitor.match_speaker_for_window(
                ev.t_start, ev.t_end, asr_text=asr_text
            )
        self._segmenter.set_source_kind(source_kind)
        if uia_name and uia_src == "media_host":
            uia_name = chinese_original_tw(uia_name, cfg.target_language)  # 簡體片名／頻道名照目標顯示繁體
        if commit and cfg.capture_chat_speaker_names and cfg.audio_mode != "microphone":
            self._check_media_change(ev)
            self._note_speaker_source(ev, source_kind, uia_src)
        if source_kind != "meeting":
            self._name_card_scan()
        if not commit:
            return self._speaker_registry.peek_speaker(
                audio_16k=ev.audio,
                audio_mode=cfg.audio_mode,
                uia_name=uia_name,
                source_kind=source_kind,
                sensitivity=cfg.speaker_sensitivity,
                enable_diarization=cfg.enable_speaker_diarization,
                emb_hint=ev.speaker_emb_hint,
            )

        spk_id, spk_name, spk_color, newly_bound = self._speaker_registry.identify_utterance(
            audio_16k=ev.audio,
            audio_mode=cfg.audio_mode,
            mic_label=cfg.mic_speaker_name,
            uia_name=uia_name,
            uia_source=uia_src,
            source_kind=source_kind,
            sensitivity=cfg.speaker_sensitivity,
            enable_diarization=cfg.enable_speaker_diarization,
            emb_hint=ev.speaker_emb_hint,
        )
        self._emit_speaker_merges()
        card_name = self._name_card_vote(ev, spk_id) if source_kind != "meeting" else ""
        if card_name:
            spk_name, newly_bound = card_name, True
            _log.info("Speaker name changed by an on-screen name card (%s)", spk_id)  # 不記名字（隱私）
        if newly_bound:
            self.speaker_renamed.emit(spk_id, spk_name)
            self._record_speaker_event({"speaker_id": spk_id, "name": spk_name})
        if source_kind == "meeting" and uia_src not in ("live_captions", "active_speaker"):
            self._queue_late_name(ev, spk_id, asr_text)  # v4.0（#106）：字幕晚到的句子之後補配
        self.speakers_changed.emit(self._speaker_registry.list_profiles())
        app_name, active, roster = self._uia_monitor.get_latest_info()
        if app_name or active or roster:
            self.chat_roster_changed.emit(app_name, active, roster)
        return spk_id, spk_name, spk_color

    def _restart_audio_capture(self) -> None:
        self._stop_audio_capture()
        while not self._audio_queue.empty():
            try:
                self._audio_queue.get_nowait()
            except queue.Empty:
                break
        pending = self._segmenter.flush_pending()
        self._mic_segmenter.reset()
        self._echo.reset()
        self._mic_gate.reset()
        with self._interim_lock:
            self._pending_interim = None
            self._last_interim_text.clear()
            self._preview_times.clear()
            self._preview_src.clear()
            self._preview.clear()
            self._preview_stale.clear()
            self._smart_retry = None
        self._progressive.reset()
        if pending is not None and not self._stop_event.is_set():
            try:
                text, lang = self._asr.transcribe(pending.audio, is_final=True, voiced_s=pending.voiced_s, **_breath_args(pending))
                if text and not TRIVIAL_NOISE_RE.fullmatch(text):
                    ts = datetime.now().strftime("%H:%M:%S")
                    if two_way.is_two_way(self._cfg):
                        spk_id, spk_name, spk_color = self._channel_speaker(two_way.CH_PEER)
                    else:
                        spk_id, spk_name, spk_color = self._resolve_speaker(pending, text)
                    remainder = self._progressive.on_final(pending.utterance_id, text)
                    self._final_trans_queue.put_nowait(
                        _TransJob(pending.utterance_id, ts, lang, remainder, spk_id, spk_name, spk_color, pending.t_start, pending.t_end, text, "final")
                    )
            except Exception:
                pass
        self._start_audio_capture()

    def _enqueue_audio(self, frame_512: np.ndarray) -> None:
        """系統音訊／Teams／鎖定視窗／麥克風單路（雙向對話時為「對方」那一路）。"""
        self._put_frame((two_way.CH_PEER, frame_512, time.monotonic()))

    def _enqueue_mic(self, frame_512: np.ndarray) -> None:
        """雙向對話的麥克風（我）。"""
        self._put_frame((two_way.CH_ME, frame_512, time.monotonic()))

    def _speech_like(self, ch: str, ts: float) -> bool:
        """停擺偵測用：這個音框附近語音偵測判定有人講話；辨識執行緒沒在取音框（卡住）時只能看音量。"""
        if time.monotonic() - self._worker_beat > STALL_WORKER_LAG_S:
            return True
        return ts - self._vad_speech_ts.get(ch, 0.0) <= STALL_VAD_RECENT_S

    def _put_frame(self, item: tuple[str, np.ndarray, float]) -> None:
        if voice_out.self_audio_active():
            # v3.21：沒有 VB-CABLE、念給對方聽從喇叭播放時，念的那段聲音是自己的，不辨識（換成靜音，時間軸照走）
            item = (item[0], np.zeros_like(item[1]), item[2])
        if self._running:
            # A3：有聲音持續進來卻沒有辨識結果 → 交給控制執行緒重接擷取（在收音回呼上判斷，不另開計時器）
            frame = item[1]
            rms = float(np.sqrt(np.mean(frame * frame))) if frame.size else 0.0
            if rms and not self._speech_like(item[0], item[2]):
                rms = 0.0  # v3.15：語音偵測說不是人聲（例如放音樂）就不算「有聲音」，不會誤觸重接
            det = self._stall_me if item[0] == two_way.CH_ME else self._stall
            th = det.on_frame(item[2], rms)
            if th:
                self._cmd_queue.put(("RESCUE", ("stall", f"有聲音但 {int(th)} 秒沒有辨識結果", time.monotonic())))
        try:
            self._audio_queue.put_nowait(item)
        except queue.Full:
            self._perf.note("audio_dropped")
            if self._meeting_log is not None:
                self._meeting_log.note("audio_dropped")
            try:
                self._audio_queue.get_nowait()
                self._audio_queue.put_nowait(item)
            except Exception:
                pass

    # --- 雙向對話輔助 ---
    def _channel_speaker(self, ch: str) -> tuple[str, str, str]:
        cfg = self._cfg
        if ch == two_way.CH_ME:
            me = (cfg.two_way_me_name or "").strip()
            # v3.9.0：沒自訂名字（預設「我」）時，改用 Teams 上自己的顯示名稱（只來自本人標記，絕不用對方名字）
            if (not me or me == two_way.ME_DEFAULT) and cfg.capture_chat_speaker_names:
                me = self._uia_monitor.get_self_name() or me
            return "two_way_me", two_way.display_name(me, two_way.ME_DEFAULT), two_way.ME_COLOR
        return "two_way_peer", two_way.display_name(cfg.two_way_peer_name, two_way.PEER_DEFAULT), two_way.PEER_COLOR

    def _reverse(self) -> LiveTranslator:
        """反向翻譯器（我 → 對方）；來源為自動偵測時跟著最近辨識到的對方語言調整方向。"""
        with self._reverse_lock:
            if self._reverse_translator is None:
                self._reverse_translator = LiveTranslator(
                    two_way.reverse_translation_config(self._cfg, self._peer_lang_seen), offline_mgr=self._offline_nmt
                )
                self._reverse_peer_lang = self._peer_lang_seen
            elif self._cfg.source_language == "auto" and self._reverse_peer_lang != self._peer_lang_seen:
                self._reverse_translator.update_config(two_way.reverse_translation_config(self._cfg, self._peer_lang_seen))
                self._reverse_peer_lang = self._peer_lang_seen
            return self._reverse_translator

    def _translator_for(self, utt_id: int) -> LiveTranslator:
        if two_way.is_me_utt(utt_id):
            return self._reverse()
        return self._translator

    def _target_for(self, utt_id: int) -> str:
        if two_way.is_me_utt(utt_id):
            return self._reverse().cfg_target_language()
        return self._cfg.target_language

    def _drop_echo(self, utt_id: int, text: str) -> None:
        """「我」這句是對方聲音的回音：不翻譯、不存逐字稿；已顯示的未完成字幕卡從畫面移除。"""
        _log.info("Two-way echo guard dropped mic utterance %s (%d chars)", utt_id, len(text))
        self._echo_utts.add(utt_id)
        with self._interim_lock:
            if self._pending_interim and self._pending_interim[0] == utt_id:
                self._pending_interim = None
            self._last_interim_text.pop(utt_id, None)
            self._preview_times.pop(utt_id, None)
            self._preview_src.pop(utt_id, None)
            self._preview.pop(utt_id, None)
            self._preview_stale.pop(utt_id, None)
        with self._progressive.lock:
            self._progressive.finish(utt_id)
            self._shown_pending.pop(utt_id, None)
            if utt_id in self._shown_utts:
                self._shown_utts.discard(utt_id)
                self.subtitle_removed.emit(utt_id)

    def _steady_preview(self, utt_id: int, ev: SegmentedEvent) -> str:
        """v4.0（#107）：預覽連續兩次都聽到同樣的話、也真的有人聲，定稿那一次卻是空的 → 回傳預覽的字當定稿（不能無故消失）。
        只出現過一次、前後不一樣、沒有什麼人聲、或本來就是常見幻覺句的，照舊收掉（#56）。"""
        if ev.split_by_speaker_change:
            last = self._preview_before_cut(utt_id, ev, steady=True)
        else:
            with self._interim_lock:
                last = self._last_interim_text.get(utt_id, "") if self._steady_utt == utt_id else ""
        if not last or ev.voiced_s < STEADY_MIN_VOICED_S or _phrase_key(last) in HALLUCINATION_EXACT or _is_hallucination(last, len(ev.audio) / 16000.0, 0.0, ev.voiced_s):
            return ""
        return last

    def _preview_before_cut(self, utt_id: int, ev: SegmentedEvent, steady: bool) -> str:
        """v4.0.1：這句是換人切開的，最後幾次預覽已經聽到下一位的話 → 只用音訊在切點之前結束的那一次預覽。"""
        with self._interim_lock:
            rows = [r for r in self._preview_times.get(utt_id, ()) if r[0] <= ev.t_end + 0.05]
        return rows[-1][1] if rows and (rows[-1][2] or not steady) else ""

    def _abandon_shown(self, utt_id: int) -> None:
        """v3.36.1：這句不會有定稿了（辨識判定不是話，或辨識失敗又沒有任何暫時結果）→ 已經顯示的未完成字幕卡從畫面收掉。
        之後晚到的預翻譯／段落譯文也不會再把它放回來（跟回音移除同一個名單）。"""
        with self._interim_lock:
            if self._pending_interim and self._pending_interim[0] == utt_id:
                self._pending_interim = None
            self._last_interim_text.pop(utt_id, None)
            self._preview_times.pop(utt_id, None)
            self._preview_src.pop(utt_id, None)
            self._preview.pop(utt_id, None)
            self._preview_stale.pop(utt_id, None)
        with self._progressive.lock:
            self._progressive.finish(utt_id)
            self._shown_pending.pop(utt_id, None)
            if utt_id in self._shown_utts:
                self._echo_utts.add(utt_id)
                self._shown_utts.discard(utt_id)
                self.finals_abandoned += 1
                self.subtitle_removed.emit(utt_id)

    def _asr_worker(self) -> None:
        if self._asr.needs_model_load():
            try:
                self._asr.warmup()
                self._emit_backend_info()
            except Exception as exc:
                _log.exception("ASR warmup failed")
                self.error_occurred.emit(str(exc))

        while not self._stop_event.is_set():
            try:
                ch, frame, frame_ts = self._audio_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            self._cur_frame_ts = frame_ts
            self._worker_beat = time.monotonic()
            frame_epoch = frame_ts + (time.time() - self._worker_beat)  # 錄到這個音框的時間（epoch）

            dual = two_way.is_two_way(self._cfg)
            guard = dual and bool(getattr(self._cfg, "two_way_echo_guard", True))
            if ch == two_way.CH_ME:
                if not dual:
                    continue
                events = self._mic_events(frame, frame_ts, frame_epoch, guard)
            else:
                events = self._segmenter.push_frame(frame, frame_epoch)
                if self._segmenter.last_frame_speech:
                    self._vad_speech_ts[two_way.CH_PEER] = frame_ts
                    if guard:
                        self._echo.mark_peer_speaking(frame_ts)

            for ev in events:
                if self._stop_event.is_set():
                    break
                self._handle_event(ch, ev, dual, guard)

    def push_to_talk_on(self) -> bool:
        """v3.52：按住說話在作用中（設定打開＋雙向對話）。"""
        return bool(getattr(self._cfg, "ptt_enabled", False)) and two_way.is_two_way(self._cfg)

    def ptt_hold(self, held: bool) -> None:
        """v3.52：按下／放開按住說話的鍵（UI 執行緒呼叫；切句在工作執行緒的下一個麥克風音框處理）。"""
        if self._ptt_held and not held:
            self._ptt_flush = True  # 放開：這句馬上定稿，不等 0.75 秒的停頓
        self._ptt_held = bool(held)

    def _mic_events(self, frame, frame_ts: float, frame_epoch: float, guard: bool) -> list:
        """雙向對話的麥克風音框 → 切句事件。按住說話時：沒按就什麼都不送（也不做暫時辨識），按住才送，
        而且不經防回音閘（使用者自己按了就是要講）；放開時把切到一半的這句送出去定稿。"""
        if self.push_to_talk_on():
            events = []
            if self._ptt_flush:
                self._ptt_flush = False
                ev = self._mic_segmenter.flush_pending()
                if ev is not None:
                    self.ptt_flushes += 1
                    ev.t_voice_end = ev.t_end
                    events.append(ev)
            if self._ptt_held:
                events.extend(self._mic_segmenter.push_frame(frame, frame_epoch))
                if self._mic_segmenter.last_frame_speech:
                    self._vad_speech_ts[two_way.CH_ME] = frame_ts
            return events
        if guard:
            # 對方說話中：麥克風改送靜音，同時講話時對方優先；v3.14：尾音期間先暫存，對方講完後馬上回話不會丟掉第一個子句
            events = []
            for f in self._mic_gate.push(frame_ts, frame, self._echo.mic_blocked(frame_ts), self._echo.peer_last_speech()):
                events.extend(self._mic_segmenter.push_frame(f))
        else:
            events = self._mic_segmenter.push_frame(frame, frame_epoch)
        if self._mic_segmenter.last_frame_speech:
            self._vad_speech_ts[two_way.CH_ME] = frame_ts
        return events

    def _utt_unfinished(self, utt_id: int) -> bool:
        """v3.51：這句辨識到的字看起來還沒講完嗎？（句尾預先辨識的結果優先，沒有就看最新的暫時結果）。
        切句跟辨識在同一條執行緒依序做，所以這裡看到的就是到目前為止最新的字。"""
        spec = self._spec.get(utt_id)
        text = spec[1] if spec is not None else self._last_interim_text.get(utt_id, "")
        return half_sentence.unfinished(text)

    def _handle_event(self, ch: str, ev: SegmentedEvent, dual: bool, guard: bool) -> None:
        is_me = dual and ch == two_way.CH_ME
        utt_id = ev.utterance_id + (two_way.ME_UTT_OFFSET if is_me else 0)
        if utt_id in self._echo_utts:
            return
        lang_hint = two_way.me_asr_language(self._cfg) if is_me else None
        if getattr(ev, "speculative", False):
            self._prefinal(ev, utt_id, lang_hint, dual)
            return
        if not ev.is_final and getattr(ev, "tail_silence", 0) < prefinal_frames():
            self._spec.pop(utt_id, None)  # 預先辨識之後又講話了：那份作廢
        if not ev.is_final and self._cur_frame_ts and time.monotonic() - self._cur_frame_ts > INTERIM_MAX_LAG_S:
            self.interim_skipped += 1  # 辨識跟不上即時：這次預覽不做，讓佇列追上
            return
        if not ev.is_final and not self._display_active and not dual and getattr(self._cfg, "hidden_power_save", True):
            # v3.23：視窗藏起來沒人看 → 不做暫時辨識（顯示卡功耗實測 40 → 24 W），定稿照常辨識、翻譯、存逐字稿
            self.interim_hidden_skipped += 1
            return
        self._asr.want_words = bool(getattr(self._cfg, "source_reading_guide", False)) and self._display_active
        if ev.is_final:
            self.voice_end_ts[utt_id] = float(getattr(ev, "t_voice_end", 0.0) or ev.t_end)
            if len(self.voice_end_ts) > 500:
                self.voice_end_ts.pop(next(iter(self.voice_end_ts)))
        failed = False
        spec = self._spec.pop(utt_id, None) if ev.is_final else None
        try:
            if spec is not None and spec[0] == len(ev.audio) and spec[3] is self._cfg:
                # v3.37：停頓 0.3 秒時已經辨識過完全相同的音訊 → 直接用（同一份結果，不是猜的）
                text, lang = spec[1], spec[2]
                self._asr.last_words = None
                self._asr.record_final(text, lang_hint)
                self.prefinal_used += 1
            else:
                t_asr = time.monotonic()
                text, lang = self._asr.transcribe(ev.audio, is_final=ev.is_final, language=lang_hint, voiced_s=ev.voiced_s,
                                                  **_breath_args(ev))
                if ev.is_final:
                    self._perf_asr[utt_id] = time.monotonic() - t_asr
                    if len(self._perf_asr) > 300:
                        self._perf_asr.pop(next(iter(self._perf_asr)))
        except Exception as exc:
            failed = True
            self._report_repeated_error("ASR transcribe error", f"語音辨識失敗：{exc}")
            text, lang = "", "auto"
            # 辨識有回應（是被拒絕或連不上，不是收音壞了）：不要因為「有聲音卻沒有結果」去重接音訊
            (self._stall_me if is_me else self._stall).on_result()
        self._note_guide_words(utt_id, ev, getattr(self._asr, "last_words", None))

        if not text or TRIVIAL_NOISE_RE.fullmatch(text):
            if not ev.is_final:
                return
            # v3.36.1（#56）：定稿這一次沒有結果。畫面上已經出現的字幕卡一定要有結局，不能永遠停在未完成：
            # 有逐段定稿的段落 → 用最後一次暫時結果收尾（原本就有）；辨識失敗（不是判定沒有人講話）而且有暫時結果
            # → 也用它收尾；其餘（辨識判定這段不是話、或完全沒有文字）→ 把已經顯示的卡收掉。
            last = self._progressive.latest_original(utt_id) if self._progressive.has_pieces(utt_id) else ""
            if ev.split_by_speaker_change and (last or failed):  # v4.0.1：不把下一位的話放進上一張卡；已經翻好的段落照留
                before, done = self._preview_before_cut(utt_id, ev, steady=False), _join_src(self._progressive.pieces(utt_id))
                last = before if len(before) >= len(done) else done
            elif not last and failed:
                with self._interim_lock:
                    last = self._last_interim_text.get(utt_id, "")
            if not last:
                last = self._steady_preview(utt_id, ev)  # v4.0（#107）
            if not last:
                if utt_id in self._shown_utts:
                    _log.info("Shown card removed, final had no text (utt %s, %.1fs, voiced %.1fs, %d chars shown, speaker split=%s)",
                              utt_id, len(ev.audio) / 16000.0, ev.voiced_s, len(self._last_interim_text.get(utt_id, "")), ev.split_by_speaker_change)
                self._abandon_shown(utt_id)
                return
            text = last
            lang = lang if lang and lang != "auto" else (lang_hint or self._cfg.source_language or "auto")
            self.finals_recovered += 1
        else:
            (self._stall_me if is_me else self._stall).on_result()
            text = self._fix_asr_text(text, lang)

        text, lang = self._normalize_chinese(text, lang)  # v3.20.1：中文原文轉繁體（目標繁中）
        if is_me and guard and self._echo.is_echo(text):
            self._drop_echo(utt_id, text)
            return
        if dual and not is_me:
            self._echo.note_peer_text(utt_id, text)
            if ev.is_final and lang and lang != "auto":
                self._peer_lang_seen = lang

        ts = datetime.now().strftime("%H:%M:%S")
        if dual:
            spk_id, spk_name, spk_color = self._channel_speaker(ch)
        else:
            spk_id, spk_name, spk_color = self._resolve_speaker(ev, text, commit=ev.is_final)
        if ev.is_final:
            with self._interim_lock:
                if self._pending_interim and self._pending_interim[0] == utt_id:
                    self._pending_interim = None
                self._last_interim_text.pop(utt_id, None)
                self._preview_times.pop(utt_id, None)
            self._orig_t.pop(utt_id, None)
            remainder = self._progressive.on_final(utt_id, text)
            if MERGE_QUEUED_PIECES:
                queued = self._take_queued_pieces(utt_id)
                if queued:
                    remainder = _join_src([*queued, remainder])
                    self.pieces_merged += len(queued)
            if PREVIEW_CANCEL:
                self._cancel_stale_preview(utt_id, remainder)  # 這句的預翻譯結果已經不會顯示了
            self._emit_live(utt_id, ts, lang, text, spk_id, spk_name, spk_color)
            self._drop_preview(utt_id)
            job = _TransJob(utt_id, ts, lang, remainder, spk_id, spk_name, spk_color, ev.t_start, ev.t_end, text, "final")
            try:
                self._final_trans_queue.put(job, timeout=1.0)
            except queue.Full:
                self._perf.note("mt_queue_full")
                # v3.36.1：翻譯塞住了也不能讓這句停在未完成（以前直接丟掉，字幕卡永遠是橘色）
                _log.warning("Final translation queue full; utterance %s finalized without translation (%d chars)", utt_id, len(text))
                self._emit_final(job, "（翻譯失敗：翻譯忙不過來，這句先略過）")
            return

        with self._interim_lock:
            same = self._last_interim_text.get(utt_id) == text
            if _same_words(self._last_interim_text.get(utt_id, ""), text):
                self._steady_utt = utt_id
            elif self._steady_utt == utt_id:
                self._steady_utt = None
            self._last_interim_text[utt_id] = text
            self._preview_times.setdefault(utt_id, []).append((ev.t_end, text, self._steady_utt == utt_id))
        if same:
            # v3.14：辨識結果沒變（講者停頓）只給逐段定稿看第二次：句末標點穩定兩次就定稿變白字
            if self._progressive.commit_sentence_end and getattr(self._cfg, "progressive_commit", False):
                self._queue_pieces(utt_id, ts, lang, text, spk_id, spk_name, spk_color, ev)
            return

        self._orig_t[utt_id] = (time.monotonic(), text)
        # 逐段定稿：穩定的子句先送翻譯（與整句 final 共用同一條依序處理的翻譯佇列）
        if getattr(self._cfg, "progressive_commit", False):
            self._queue_pieces(utt_id, ts, lang, text, spk_id, spk_name, spk_color, ev)

        if self._cfg.translate_interim:
            with self._interim_lock:
                self._pending_interim = (utt_id, ts, lang, self._progressive.tail(utt_id, text), spk_id, spk_name, spk_color, text, "full")
            self._interim_event.set()
            if ORIGINAL_FIRST:
                self._emit_live(utt_id, ts, lang, text, spk_id, spk_name, spk_color)  # v3.37：原文不等預翻譯
            return
        if self._smart_preview_on(self._cfg):
            # v3.14 聰明預翻譯：尾段多了一個完整子句（或沒有標點但很長）才送去預翻譯，其餘時間沿用上一次的橘字
            with self._interim_lock:
                src = self._progressive.preview_source(utt_id, text, self._preview_src.get(utt_id, ""))
                if src:
                    self._preview_src[utt_id] = src
                    self._pending_interim = (utt_id, ts, lang, src, spk_id, spk_name, spk_color, text, "smart")
            if src:
                self._interim_event.set()
                if ORIGINAL_FIRST:
                    self._emit_live(utt_id, ts, lang, text, spk_id, spk_name, spk_color)  # v3.37：原文不等預翻譯
                return
        self._emit_live(utt_id, ts, lang, text, spk_id, spk_name, spk_color)

    def _fix_asr_text(self, text: str, lang: str) -> str:
        if getattr(self._cfg, "phrase_autocorrect", True):
            # v3.24：差一個字的成語／聽錯一個詞的英文片語改回正確寫法（蕩然無效 → 蕩然無存）；
            # 使用者「修正這句」學到的改法在後面套用，永遠優先（鐵則 U25）
            text = phrase_fix.correct(text, "zh" if script_language(text) == "zh" else lang)
        return learning.shared().apply_asr(text)  # v3.15：使用者糾正過的辨識錯字

    def _prefinal(self, ev: SegmentedEvent, utt_id: int, lang_hint, dual: bool) -> None:
        """v3.37 句尾預先辨識：停頓 0.3 秒時先辨識（畫面什麼都不動），免費翻譯引擎也先翻那句還沒翻的部分；
        停滿定稿時 _handle_event 直接用這份結果，翻譯那頭由 _memo_run 沿用（同一段原文不翻第二次）。
        辨識落後即時（忙不過來）時不做，免得拖慢正常的暫時結果。"""
        cfg = self._cfg
        if not PREFINAL_ASR or cfg.asr_provider != "local_whisper":
            return
        if self._cur_frame_ts and time.monotonic() - self._cur_frame_ts > INTERIM_MAX_LAG_S:
            return
        try:
            raw, lang = self._asr.transcribe(ev.audio, is_final=True, language=lang_hint, voiced_s=ev.voiced_s,
                                             record=False, **_breath_args(ev))
        except Exception:
            return
        self.prefinal_runs += 1
        for k in [k for k in self._spec if k < utt_id - 8]:
            self._spec.pop(k, None)
        self._spec[utt_id] = (len(ev.audio), raw, lang, cfg)
        for k in [k for k in self._live_args if k < utt_id - 8]:
            self._live_args.pop(k, None)
        if dual or not raw or TRIVIAL_NOISE_RE.fullmatch(raw) or not self._smart_preview_on(cfg):
            return
        text, lang2 = self._normalize_chinese(self._fix_asr_text(raw, lang), lang)
        rem = self._progressive.peek_remainder(utt_id, text)
        if not rem.strip():
            return
        with self._interim_lock:
            if utt_id not in self._last_interim_text:
                return  # 還沒上過畫面的句子不先翻（多半是很短的雜音）
            prev = self._preview.get(utt_id)
            # v3.41：畫面上還沒有這段的橘字（短句、最後一個子句）→ 翻完當橘字顯示；已經有同一段的橘字就只先翻給定稿用
            show = PREFINAL_PREVIEW and not (prev and _norm_words(prev[0]) == _norm_words(rem))
            self._pending_interim = (utt_id, "", lang2, rem, -1, "", "", text, "spec_show" if show else "spec")
        self._interim_event.set()

    def _take_queued_pieces(self, utt_id: int) -> list:
        """v3.41：從翻譯佇列拿走這句還沒開始翻的段落（照原本順序），回傳它們的原文。正在翻的那段已經不在佇列裡，不受影響。"""
        q = self._final_trans_queue
        with q.mutex:
            mine = [j for j in q.queue if j.utt_id == utt_id and j.kind == "piece"]
            if not mine:
                return []
            for j in mine:
                q.queue.remove(j)
            q.not_full.notify_all()
        return [j.text for j in mine]

    def _queue_pieces(self, utt_id, ts, lang, text, spk_id, spk_name, spk_color, ev) -> None:
        for piece in self._progressive.on_interim(utt_id, text):
            try:
                self._final_trans_queue.put(
                    _TransJob(utt_id, ts, lang, piece, spk_id, spk_name, spk_color, ev.t_start, ev.t_end, text, "piece"),
                    timeout=1.0,
                )
            except queue.Full:
                _log.warning("Final translation queue full; dropped piece of utterance %s", utt_id)

    @staticmethod
    def _smart_preview_on(cfg: AppConfig) -> bool:
        """v3.14：聰明預翻譯開關（預設開）＋只用在不按次計費的翻譯引擎；勾了「未停頓也預覽翻譯」時改走舊的每次預覽。"""
        return bool(getattr(cfg, "smart_preview", True)) and not cfg.translate_interim and is_free_translation(cfg)

    def _drop_preview(self, utt_id: int) -> None:
        with self._interim_lock:
            self._preview_src.pop(utt_id, None)
            self._preview.pop(utt_id, None)
            self._preview_stale.pop(utt_id, None)

    def _note_guide_words(self, utt_id: int, ev: SegmentedEvent, words) -> None:
        """v3.22.1：記下這次暫時結果每個詞講完的時間（epoch），量一次「送到畫面時比最新的詞晚多少」。"""
        if ev.is_final or not words:
            self._guide_words.pop(utt_id, None)
            return
        raw, offsets = word_offsets(words)
        if not raw or not offsets:
            return
        self._guide_words[utt_id] = (raw, offsets, float(ev.t_start))
        self._guide_delay.note(time.time() - (float(ev.t_start) + offsets[-1][1]))

    def _guide_marks(self, utt_id: int, original: str) -> tuple:
        data = self._guide_words.get(utt_id)
        if not data:
            return ()
        raw, offsets, t0 = data
        return word_marks(raw, offsets, t0, original, self._guide_delay.value())

    def _emit_live(self, utt_id, ts, lang, original, spk_id, spk_name, spk_color, extra: Optional[str] = None) -> None:
        """發出尚未完成的字幕卡：原文為最新辨識結果，譯文為已定稿的段落（＋可選的暫時尾段）。
        讀取與 emit 包在同一把鎖內，避免較舊的快照晚一步送到 UI 蓋掉剛接上的譯文。"""
        target = self._target_for(utt_id)
        with self._progressive.lock:
            if utt_id in self._echo_utts:
                return
            # v3.14：已定稿段落（白字）與尾段預翻譯（橘字）分開送，UI 各自上色；「⋯」由 UI 加
            tr = self._progressive.joined(utt_id, target)
            pending = (extra or "").strip()
            if extra is None:
                prev = self._preview.get(utt_id)
                if prev:
                    latest = self._progressive.latest_original(utt_id, original)
                    if self._progressive.preview_valid(utt_id, prev[0], latest):
                        pending = prev[1]
                        self._preview_stale.pop(utt_id, None)
                    elif self._keep_stale_preview(utt_id, prev[0]):
                        pending = prev[1]  # v3.39.2（#67）：那段剛定稿、白字還在翻，或新的預翻譯還在路上：舊橘字先留著
                    else:  # 那段已經變白字，或被改寫又沒有新的預翻譯：橘字收掉
                        self._preview.pop(utt_id, None)
                        self._preview_stale.pop(utt_id, None)
                        if self._preview_src.get(utt_id) == prev[0]:  # 新排的預翻譯（別的原文）不能跟著刪，不然翻完會被丟掉
                            self._preview_src.pop(utt_id, None)
            self._shown_utts.add(utt_id)
            self._shown_pending[utt_id] = len(pending)
            self._live_args[utt_id] = (ts, lang, spk_id, spk_name, spk_color)
            shown = self._progressive.latest_original(utt_id, original)
            self.subtitle_ready.emit(
                SubtitleItem(
                    utterance_id=utt_id,
                    timestamp=ts,
                    language=lang,
                    original=shown,
                    translation=tr,
                    is_final=False,
                    speaker_id=spk_id,
                    speaker_name=spk_name,
                    speaker_color=spk_color,
                    pending=pending,
                    word_marks=self._guide_marks(utt_id, shown),
                )
            )
            rec = self._orig_t.get(utt_id)
            if rec is not None and rec[1] == original:
                self.orig_lags.append(time.monotonic() - rec[0])
                self._orig_t.pop(utt_id, None)

    def _keep_stale_preview(self, utt_id: int, src: str) -> bool:
        """v3.39.2（#67）：失效的橘字還要不要顯示。要等的東西還沒來就留著：
        那段剛逐段定稿、白字還在翻（白字一變長就收掉，橘字不重複白字，U16），或新的預翻譯已經排了（翻完就換上）。
        呼叫端持有 self._progressive.lock。"""
        pieces, done = self._progressive.translated_count(utt_id)
        at = self._preview_stale.setdefault(utt_id, done)
        if done != at:
            return False  # 白字已經變長：舊橘字的開頭就是那段，再留著會重複
        newer = self._preview_src.get(utt_id)
        return pieces > done or bool(newer and newer != src)

    def _stream_sink(self, job, gen):
        """v3.33：定稿翻到一半的譯文怎麼送到畫面：當成這句的橘字（已經定稿的段落照舊是白字，U16）。
        每 STREAM_MIN_GAP_S 最多一次、至少多 STREAM_MIN_CHARS 個字才送；比畫面上現有的橘字（預翻譯）短就先不換。"""
        state = {"t": 0.0, "n": 0}

        def sink(text: str) -> None:
            now = time.monotonic()
            n = len(text)
            if n - state["n"] < STREAM_MIN_CHARS or now - state["t"] < STREAM_MIN_GAP_S:
                return
            if self._stop_event.is_set() or gen != self._abort_generation or job.utt_id in self._echo_utts:
                return
            if n < self._shown_pending.get(job.utt_id, 0):
                return
            state["t"], state["n"] = now, n
            self.stream_updates += 1
            self._emit_live(job.utt_id, job.ts, job.lang, job.original or job.text, job.spk_id, job.spk_name, job.spk_color, extra=text)

        return sink

    def _stream_ctx(self, translator, job, gen):
        """這句定稿要不要一邊翻一邊顯示。不做：開關關掉；逐段定稿的段落（只做整句的定稿）；使用者把預翻譯都關掉了
        （不想看到還沒定稿的譯文，U1）；視窗隱藏省電中（U21，沒有人在看）；翻譯器不支援。"""
        make = getattr(translator, "partial_sink", None)
        cfg = self._cfg
        wants_preview = bool(cfg.translate_interim) or bool(getattr(cfg, "smart_preview", True))
        if not STREAM_FINALS or make is None or job.kind != "final" or not wants_preview or not self._display_active:
            return contextlib.nullcontext()
        return make(self._stream_sink(job, gen))

    def _cancel_stale_preview(self, utt_id: int, text: str) -> None:
        """v3.32：這句定稿了，它還在翻的預翻譯停下來（原文跟定稿要翻的一樣的不停：定稿直接等它的結果）。"""
        cur = self._preview_inflight
        if cur is None or cur[0] != utt_id:
            return
        cancel = getattr(cur[1], "cancel_preview", None)
        if cancel is not None:
            cancel(unless_text=text)

    def _show_translator_notices(self, translator) -> None:
        """v3.26：翻譯器有話要說（本機 LLM 逾時、這一場改用別的引擎）→ 狀態列說明，並更新後端那一行。"""
        take = getattr(translator, "take_notices", None)
        notes = take() if take is not None else []
        if not notes:
            return
        for text in notes:
            self.status_changed.emit(text)
        _log.warning("Translator notice: local LLM timed out; off for this session=%s", bool(getattr(translator, "llm_off_model", "")))
        self._emit_backend_info()

    def _final_translator_worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                job: _TransJob = self._final_trans_queue.get(timeout=0.15)
            except queue.Empty:
                continue
            if job.utt_id in self._echo_utts:
                continue

            gen = self._abort_generation
            backlog = self._final_trans_queue.qsize()
            translator = self._translator_for(job.utt_id)
            t_tr = time.monotonic()
            self._final_busy = True
            key0 = self._applied_trans_key
            try:
                try:
                    with self._stream_ctx(translator, job, gen):
                        zh = translator.translate(job.text, detected_lang=job.lang, is_interim=False) if job.text.strip() else ""
                except Exception:
                    if self._applied_trans_key == key0 or self._stop_event.is_set() or gen != self._abort_generation:
                        raise
                    # v3.36.1：翻到一半使用者換了翻譯模式（舊的引擎可能剛被關掉）→ 用新的設定重翻一次，不顯示「翻譯失敗」
                    self.finals_retried += 1
                    _log.info("Translation mode changed while a sentence was being translated; retrying with the new mode")
                    zh = translator.translate(job.text, detected_lang=job.lang, is_interim=False)
                dt_tr = time.monotonic() - t_tr
                if job.kind == "final":
                    self._perf_mt[job.utt_id] = dt_tr
                    if len(self._perf_mt) > 300:
                        self._perf_mt.pop(next(iter(self._perf_mt)))
                if dt_tr > 5.0 or backlog >= 3:
                    _log.warning("Final translation took %.1fs (backlog %d, backend %s)", dt_tr, backlog, translator.current_backend_label())
            except Exception as exc:
                if self._stop_event.is_set() or gen != self._abort_generation:
                    continue
                _log.exception("Final translation failed")
                self.error_occurred.emit(str(exc))
                zh = f"（翻譯失敗：{str(exc)[:110]}）"
            finally:
                self._final_busy = False
            self._show_translator_notices(translator)

            if self._stop_event.is_set() or gen != self._abort_generation or job.utt_id in self._echo_utts:
                continue

            if job.kind == "piece":
                with self._progressive.lock:
                    self._progressive.add_translation(job.utt_id, zh)
                    self._emit_live(job.utt_id, job.ts, job.lang, job.original, job.spk_id, job.spk_name, job.spk_color)
                self._retry_smart_preview()
                continue

            self._emit_final(job, zh)
            self._retry_smart_preview()

    def _retry_smart_preview(self) -> None:
        """v3.39.2（#67）：定稿翻譯空下來了：剛才讓路而跳過的聰明預翻譯，用這句最新的辨識結果重新排（事件觸發，不輪詢）。"""
        task = self._smart_retry
        if task is None or self._final_trans_queue.qsize() > 0 or self._stop_event.is_set():
            return
        utt_id, ts, lang, _tail, spk_id, spk_name, spk_color, _full, _mode = task
        with self._interim_lock:
            if self._smart_retry is not task:
                return
            self._smart_retry = None
            text = self._last_interim_text.get(utt_id)
            if text is None or self._pending_interim is not None or not self._smart_preview_on(self._cfg):
                return  # 已經定句，或已經有更新的預翻譯排著
            src = self._progressive.preview_source(utt_id, text, "")
            shown = self._preview.get(utt_id)
            if not src or (shown and shown[0] == src and utt_id not in self._preview_stale):
                return
            self._preview_src[utt_id] = src
            self._pending_interim = (utt_id, ts, lang, src, spk_id, spk_name, spk_color, text, "smart")
        self._interim_event.set()

    def _emit_final(self, job, zh: str) -> None:
        """這一句定稿：接上已經定稿的段落、送到畫面、寫進逐字稿。"""
        if self._progressive.has_pieces(job.utt_id):
            zh = self._progressive.joined(job.utt_id, self._target_for(job.utt_id), zh)
        self._progressive.finish(job.utt_id)
        ve = self.voice_end_ts.get(job.utt_id)
        _pf = (time.time() - ve if ve else None, self._perf_asr.pop(job.utt_id, None), self._perf_mt.pop(job.utt_id, None))
        self._perf.final(*_pf)
        if self._meeting_log is not None:
            self._meeting_log.final(*_pf)
        self._shown_utts.discard(job.utt_id)
        self._shown_pending.pop(job.utt_id, None)
        if two_way.is_two_way(self._cfg) and not two_way.is_me_utt(job.utt_id) and zh:
            # 對方說的話的譯文是「我的語言」：麥克風收到回音時 Whisper 可能直接辨識成這段譯文
            self._echo.note_peer_text(-job.utt_id - 1, zh)
        item = SubtitleItem(
            utterance_id=job.utt_id,
            timestamp=job.ts,
            language=job.lang,
            original=job.original or job.text,
            translation=zh,
            is_final=True,
            speaker_id=job.spk_id,
            speaker_name=job.spk_name,
            speaker_color=job.spk_color,
            t_start=float(job.t_start or 0.0),
            t_end=float(job.t_end or 0.0),
            alert=self._callout_kind(job.utt_id, job.spk_id, job.original or job.text),
        )
        if (not two_way.is_two_way(self._cfg) and self._cfg.source_language == "auto" and job.lang
                and job.lang not in ("auto", "zh", "zh-TW", "zh-CN")):
            self._peer_lang_seen = job.lang  # v3.44：快速回話翻成「對方剛剛講的語言」（雙向對話另外記）
        self.subtitle_ready.emit(item)
        self._append_transcript_file(item)

    def my_name_variants(self) -> list:
        """v3.44：叫我的方式＝Teams 偵測到的本人顯示名稱（只來自本人標記）＋設定裡自己填的英文名／暱稱。"""
        cfg = self._cfg
        me = ""
        if cfg.capture_chat_speaker_names:
            try:
                me = self._uia_monitor.get_self_name() or ""
            except Exception:  # noqa: BLE001
                me = ""
        return meeting_helper.name_variants(me, getattr(cfg, "helper_my_names", ""))

    def _callout_kind(self, utt_id: int, spk_id: str, text: str) -> str:
        """v3.44：定稿這句是不是叫到我／問我。我自己說的話（雙向對話的麥克風）不看；設定關了就不看（U1）。"""
        cfg = self._cfg
        if not getattr(cfg, "helper_callout", True) or not text:
            return ""
        if two_way.is_two_way(cfg) and two_way.is_me_utt(utt_id):
            return ""
        try:
            return self._callout.check(spk_id, text, self.my_name_variants(), bool(getattr(cfg, "helper_all_questions", False)))
        except Exception:  # noqa: BLE001
            _log.exception("Call-out check failed")
            return ""

    def check_local_llm(self, cfg=None) -> str:
        """v3.47：暖機和每次開始時看一次；選的本機 LLM 沒開就發 local_llm_down（介面每次執行只提一次）。"""
        name = translator_mod.local_llm_down(cfg or self._cfg)
        if name:
            _log.info("Local LLM not running (%s)", name)
            self.local_llm_down.emit(name)
        return name

    def file_engine(self) -> "_FileEngine":
        """v3.46 影片檔雙語字幕：用這裡已經載入的辨識與翻譯（同一套過濾與改法）。只在沒有即時監聽時用。"""
        return _FileEngine(self)

    def perf_summary(self) -> dict:
        """v3.45：這一場到目前為止的效能數字（只有數字與引擎名稱）。"""
        from .config import APP_VERSION

        try:
            mt_label = self._translator.current_backend_label()
        except Exception:  # noqa: BLE001
            mt_label = ""
        s = self._perf.summary(asr_backend=str(getattr(self._asr, "backend_label", "") or ""), mt_backend=str(mt_label or ""),
                               cores=os.cpu_count() or 0, version=APP_VERSION, hw=perf_check.hardware_names())
        s["counts"]["interim_skipped"] = max(0, self.interim_skipped - self._perf_skip0)
        try:  # v3.47：AI 離線翻譯輸出被判不能用的種類與次數（整個執行期間累計）
            rej = dict(self._translator._offline_mgr.hymt.rejects)
            if rej:
                s["hymt_rejects"] = rej
        except Exception:  # noqa: BLE001
            pass
        return s

    def _write_perf_check(self) -> None:
        try:
            from .diagnostics import LOGS_DIR

            s = self.perf_summary()
            level, _hints = perf_check.verdict(s)
            _log.info("Perf check: %s finals, delay median %s s, p90 %s s, ASR p90 %s s, MT p90 %s s, CPU %s cores -> %s",
                      s["finals"], s["delay_med"], s["delay_p90"], s["asr_p90"], s["mt_p90"], s["cpu_cores"], level)
            if s["finals"]:
                perf_check.append_log(s, LOGS_DIR)
            if self._meeting_log is not None:
                self._meeting_log.stop(s)
            self.perf_checked.emit(s)
        except Exception:  # noqa: BLE001
            _log.exception("Perf check failed")

    def translate_text(self, text: str, lang: str) -> str:
        """v3.50 框選翻譯：畫面上的一段字 → 目標語言（使用者設定的翻譯，跟定稿同一套），不放進會議的前後文。在背景執行緒呼叫。"""
        with _independent(self._translator), self._translator.detached():
            return self._translator.translate(text, detected_lang=lang, is_interim=False)

    def reply_language(self) -> str:
        """v3.54 建議回答：回答要用的語言（對方的語言，跟快速回話同一套：自動偵測時跟著最近聽到的）。"""
        return two_way.reverse_translation_config(self._cfg, self._peer_lang_seen).target_language

    def translate_reply(self, text: str) -> tuple:
        """v3.44 快速回話：我打的字（我的語言）→ 對方的語言。回傳 (譯文, 對方語言代碼)。在背景執行緒呼叫。"""
        tr = self._reverse()
        rev = two_way.reverse_translation_config(self._cfg, self._peer_lang_seen)
        with _independent(tr):
            return tr.translate(text, rev.source_language), rev.target_language

    def _interim_translator_worker(self) -> None:
        while not self._stop_event.is_set():
            self._interim_event.wait(timeout=0.2)
            self._interim_event.clear()
            if self._stop_event.is_set():
                break

            with self._interim_lock:
                task = self._pending_interim
                self._pending_interim = None

            if task is None:
                continue

            gen = self._abort_generation
            # tail：尚未逐段定稿的尾段（沒有定稿時就是整句；聰明預翻譯時是最新的完整子句）；full：完整原文
            utt_id, ts, lang, tail, spk_id, spk_name, spk_color, full, mode = task
            if mode in ("spec", "spec_show"):
                self._prefinal_translate(utt_id, lang, tail, show=mode == "spec_show", full=full)
                continue
            if ORIGINAL_FIRST:
                with self._interim_lock:  # 原文已經先上畫面了：補譯文時用最新的原文，不要蓋回舊的
                    full = self._last_interim_text.get(utt_id, full)
            busy = self._final_trans_queue.qsize() >= (1 if mode == "smart" else 2) or (mode == "smart" and self._final_busy)
            if busy or not tail.strip():
                if mode == "smart":
                    with self._interim_lock:
                        if busy and tail.strip():
                            # v3.39.2（#67）：讓路給白字，定稿翻譯空下來時再排（以前等下一次不一樣的辨識結果，
                            # 長句一直有段落在翻、講者停頓時辨識結果不變，就一直輪不到，橘字到定句都不回來）
                            self._smart_retry = task
                        elif self._preview_src.get(utt_id) == tail:
                            self._preview_src.pop(utt_id, None)  # 這次沒翻：下一次辨識結果再試
                if not self._stop_event.is_set() and gen == self._abort_generation:
                    self._emit_live(utt_id, ts, lang, full, spk_id, spk_name, spk_color)
                continue

            pre_tr = self._translator_for(utt_id)
            self._preview_inflight = (utt_id, pre_tr)
            try:
                zh = pre_tr.translate(tail, detected_lang=lang, is_interim=True)
            except Exception:
                zh = ""
            finally:
                self._preview_inflight = None
            was_cancelled = getattr(pre_tr, "preview_was_cancelled", None)
            cancelled = bool(was_cancelled()) if was_cancelled is not None else False

            if self._stop_event.is_set() or gen != self._abort_generation:
                continue
            with self._interim_lock:
                if utt_id not in self._last_interim_text:  # 這句已經 final，不要用暫時譯文蓋回去
                    continue
                if mode == "smart":
                    if cancelled:
                        if self._preview_src.get(utt_id) == tail:
                            self._preview_src.pop(utt_id, None)  # 被取消（讓給定稿）：下一次辨識結果再試
                    elif zh and self._preview_src.get(utt_id) == tail:
                        self._preview[utt_id] = (tail, zh)
                        self._preview_stale.pop(utt_id, None)
                    zh = ""  # 由 _emit_live 依目前尾段判斷橘字是否仍有效
            if ORIGINAL_FIRST:
                with self._interim_lock:
                    full = self._last_interim_text.get(utt_id, full)
            self._emit_live(utt_id, ts, lang, full, spk_id, spk_name, spk_color, extra=zh or None)

    def _prefinal_translate(self, utt_id: int, lang: str, text: str, show: bool = False, full: str = "") -> None:
        """v3.37：預先辨識那句還沒翻的部分先翻（當成預翻譯：定稿是同一段原文時直接等它的結果，不同就取消它）。
        翻譯引擎忙著翻別句的定稿時不做；那句又講話了就不做。結果不顯示，只留給定稿用。"""
        if utt_id not in self._spec or self._final_busy or self._final_trans_queue.qsize() > 0:
            return
        pre_tr = self._translator_for(utt_id)
        self._preview_inflight = (utt_id, pre_tr)
        self.prefinal_trans += 1
        gen = self._abort_generation
        zh = ""
        try:
            zh = pre_tr.translate(text, detected_lang=lang, is_interim=True) or ""
        except Exception:
            zh = ""
        finally:
            self._preview_inflight = None
        was_cancelled = getattr(pre_tr, "preview_was_cancelled", None)
        if not show or not zh.strip() or (was_cancelled is not None and was_cancelled()):
            return
        if self._stop_event.is_set() or gen != self._abort_generation:
            return
        with self._interim_lock:
            # 定稿了（_last_interim_text 已清掉）或預先辨識之後又講話（_spec 已作廢）就不顯示
            if utt_id not in self._last_interim_text or utt_id not in self._spec:
                return
            args = self._live_args.get(utt_id)
            if args is None or not full or not self._progressive.show_original(utt_id, full):
                return
            # 原文也換成預先辨識那份（跟定稿同一份音訊、同一套整句過濾＝定稿會顯示的原文），譯文才對得上
            self._last_interim_text[utt_id] = full
            self._preview_src[utt_id] = text
            self._preview[utt_id] = (text, zh)
            self._preview_stale.pop(utt_id, None)
        self.prefinal_shown += 1
        ts, lang0, spk_id, spk_name, spk_color = args
        self._emit_live(utt_id, ts, lang0, full, spk_id, spk_name, spk_color)


def _independent(tr):
    """「強制中斷」只中斷這場監聽的句子，不影響文件、影片、框選翻譯和快速回話（LiveTranslator.independent）。"""
    fn = getattr(tr, "independent", None)
    return fn() if fn is not None else contextlib.nullcontext()


class _FileEngine:
    """v3.46：給 video_subs 用的辨識、翻譯（跟即時定稿同一條路：幻覺過濾、成語校正、使用者教過的改法、中文轉目標字形）。"""

    def __init__(self, pipe: "TranslationPipeline") -> None:
        self._p = pipe
        self._cfg = pipe._cfg

    def problem(self) -> str:
        cfg = self._cfg
        if cfg.asr_provider != "local_whisper":
            return "影片檔只用本機語音辨識（整部影片的聲音不送到雲端）；目前設定是雲端語音辨識，要做影片字幕請先在設定改成本機辨識"
        if getattr(self._p._asr, "_model", None) is None:
            return "語音辨識模型還沒準備好"
        return ""

    def make_segmenter(self):
        from .video_subs import interim_free

        seg = UtteranceSegmenter(interim_free(self._cfg), encoder=self._p._speaker_encoder)
        seg.set_source_kind("media_host")
        self._speakers = SpeakerRegistry(self._p._speaker_encoder)  # v3.56：每部影片自己一份講者（不跟即時監聽混）
        self._seen: list = []
        return seg

    def speaker(self, ev) -> str:
        """v3.56：這句是哪位講者（跟即時監聽的影片來源同一套聲紋比對；設定關了分講者就全部空白，U1）。"""
        cfg = self._cfg
        reg = getattr(self, "_speakers", None)
        if reg is None or not cfg.enable_speaker_diarization:
            return ""
        sid, _name, _color, _bound = reg.identify_utterance(
            audio_16k=ev.audio, audio_mode="system_loopback", source_kind="media_host",
            sensitivity=cfg.speaker_sensitivity, enable_diarization=True, emb_hint=getattr(ev, "speaker_emb_hint", None))
        self._seen.append(sid)
        return sid

    def resolve_speaker(self, sid: str) -> str:
        """被合併掉的講者 id → 併入的那位（逐字稿寫最後的 id）。"""
        reg = getattr(self, "_speakers", None)
        return reg.resolve_id(sid) if reg is not None and sid else sid

    def speaker_names(self) -> dict:
        """整部做完後：每個講者 id（含被合併掉的）→ 「語者 N」，N 依合併後第一次出現的順序。
        錄影檔沒有 Teams 名字可以綁；影片來源的「旁白」標法是給電影用的，會議錄影一律編號。"""
        order: dict = {}
        for sid in getattr(self, "_seen", []):
            order.setdefault(self.resolve_speaker(sid), len(order) + 1)
        return {sid: f"語者 {order[self.resolve_speaker(sid)]}" for sid in getattr(self, "_seen", [])}

    def resume_dir(self):
        """v3.59：影片字幕做到一半的進度（下次接著做）。只有本程式自己的資料，存在這台電腦。"""
        from .config import USER_DATA_DIR

        return USER_DATA_DIR / "video_resume"

    def transcript_dir(self):
        """v3.56：存進逐字稿中心的資料夾；設定「自動存逐字稿」關了就 None（不存）。"""
        from .config import TRANSCRIPTS_DIR

        return TRANSCRIPTS_DIR if self._cfg.auto_save_transcript else None

    def transcribe(self, ev) -> tuple:
        p = self._p
        text, lang = p._asr.transcribe(ev.audio, is_final=True, voiced_s=ev.voiced_s, record=False, **_breath_args(ev))
        if not text or TRIVIAL_NOISE_RE.fullmatch(text):
            return "", lang
        text = p._fix_asr_text(text, lang)
        return p._normalize_chinese(text, lang)

    def translate(self, text: str, lang: str) -> str:
        tr = self._p._translator
        try:
            with _independent(tr):
                return tr.translate(text, detected_lang=lang, is_interim=False) or "（翻譯失敗：沒有譯文）"
        except Exception as exc:
            return f"（翻譯失敗：{str(exc)[:110]}）"

    def target_language(self) -> str:
        return self._cfg.target_language

    def srt_layout(self) -> str:
        """v3.66：影片字幕存檔格式（設定在「影片檔雙語字幕」視窗）。"""
        return str(getattr(self._cfg, "video_srt_layout", "tr_top") or "tr_top")

    def local_translation(self) -> bool:
        """v3.60：智慧自動這次會不會用這台的 AI 離線翻譯（不會 → 可能送到網路，先問使用者，U9）。"""
        try:
            mgr = self._p._translator._offline_mgr
            return bool(mgr.hymt_usable(self._cfg.target_language)) and not mgr.hymt.gave_up()
        except Exception:  # noqa: BLE001 看不出來就當作會送出去（先問）
            return False

    def translate_local(self, text: str, lang: str, stop) -> str:
        """v4.0.10（U9）：只用這台電腦翻。翻不出來 → NetworkNotAllowed，不會自己改送線上。"""
        from .translator import NetworkNotAllowed

        tr = self._p._translator
        try:
            with _independent(tr), tr.local_only(stop):
                return tr.translate(text, detected_lang=lang, is_interim=False) or "（翻譯失敗：沒有譯文）"
        except NetworkNotAllowed:
            raise
        except Exception as exc:
            _log.info("Local-only translation failed: %s", type(exc).__name__)
            # 使用者自己指定的來源（例如 LM Studio 沒開）：照原本的說明，才知道怎麼辦
            raise NetworkNotAllowed("這台電腦上的翻譯翻不出這段，沒有送到網路" if self._p._cfg.translator_provider == "auto_best"
                                    else str(exc)) from exc

    def cloud_target(self) -> str:
        """v4.0.10：照現在的設定和離線包，翻譯會不會送到網路（會 → 給使用者看的名稱）。做到一半停用 AI 離線翻譯、
        或改了翻譯引擎就會變，所以 deck_preview 每一段送出前都問一次（U9）。"""
        from .deck_preview import cloud_name

        return cloud_name(self._p._cfg, self.local_translation())
