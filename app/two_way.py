"""v3.8.0 雙向對話（對方＋我）：語言方向與防回音判斷。

- 系統音訊 = 對方：依設定方向翻譯（來源語 → 目標語）。
- 麥克風 = 我：反向翻譯（我的語言 → 對方語言）。
- 防回音：對方說話期間（含 0.6 秒尾音）麥克風送靜音給斷句器；與對方剛說過內容高度相似的「我」句子丟棄。
"""

from __future__ import annotations

import copy
import difflib
import re
import threading
import time
from collections import deque
from typing import Optional

from . import i18n
from .config import AppConfig

PEER_DEFAULT = "對方"
ME_DEFAULT = "我"


def display_name(name: str, default: str) -> str:
    """雙向對話的講者標籤：使用者自己取的名字原樣用（設定優先）；沒填或還是預設的「對方／我」就跟著介面語言（Them／Me）。
    v3.24.1：英文介面的字幕卡片與狀態提示還是顯示「對方／我」。"""
    name = (name or "").strip()
    return i18n.t(default) if not name or name == default else name

CH_PEER = "peer"
CH_ME = "me"
# 麥克風路的句子編號加上偏移，避免與系統音訊路的編號相撞（UI 依編號更新字幕卡）
ME_UTT_OFFSET = 500_000_000
PEER_COLOR = "#3B9EFF"
ME_COLOR = "#EC6BAE"
# 對方停止說話後，麥克風仍暫停的尾音時間（喇叭殘響、會議軟體緩衝）
PEER_HANGOVER_S = 0.6
# v3.14：對方聲音從喇叭回到麥克風的延遲＋殘響；對方最後一個語音音框之後超過這段時間的麥克風聲音當成「我」
ECHO_TAIL_S = 0.25
# 與對方最近幾秒內說過的內容比對
ECHO_WINDOW_S = 12.0
ECHO_SIMILARITY = 0.6

_NORM_RE = re.compile(r"[\W_]+", re.UNICODE)


def is_two_way(cfg: AppConfig) -> bool:
    return getattr(cfg, "audio_mode", "") == "two_way"


def is_me_utt(utt_id: int) -> bool:
    return int(utt_id) >= ME_UTT_OFFSET


def reverse_language(src: str, dst: str) -> tuple[str, str]:
    """「我」說話的翻譯方向：(我的語言, 對方語言)。來源為自動偵測時以英文為對方語言。"""
    other = src if src and src != "auto" else "en"
    mine = "zh" if dst in ("zh-TW", "zh-CN") else dst
    return mine, other


def me_asr_language(cfg: AppConfig) -> str:
    """麥克風路的 Whisper 語言提示（我的語言）。"""
    return reverse_language(cfg.source_language, cfg.target_language)[0]


def _as_target_code(lang: str, cfg: AppConfig) -> str:
    """Whisper 語言碼 → 翻譯目標碼（中文依使用者慣用的繁／簡）。"""
    if lang in ("zh", "zh-TW", "zh-CN"):
        if lang in ("zh-TW", "zh-CN"):
            return lang
        return cfg.last_zh_target if cfg.last_zh_target in ("zh-TW", "zh-CN") else "zh-TW"
    return lang or "en"


def reverse_translation_config(cfg: AppConfig, peer_lang: str = "") -> AppConfig:
    """反向翻譯（我 → 對方）用的設定副本。
    peer_lang：來源為自動偵測時，最近一次辨識到的對方語言（Whisper 語言碼）；空 = 依設定推斷。"""
    mine, other = reverse_language(cfg.source_language, cfg.target_language)
    if cfg.source_language == "auto" and peer_lang and peer_lang != "auto":
        other = peer_lang
    rev = copy.deepcopy(cfg)
    # 我的語言是中文時以繁／簡標記來源，離線包才會選對（zt_* 繁中包）、線上服務也能正確判斷
    rev.source_language = cfg.target_language if cfg.target_language in ("zh-TW", "zh-CN") else mine
    rev.target_language = _as_target_code(other, cfg)
    if rev.target_language == rev.source_language or (
        rev.source_language in ("zh-TW", "zh-CN") and rev.target_language in ("zh-TW", "zh-CN")
    ):
        rev.target_language = "en" if rev.source_language != "en" else "zh-TW"
    return rev


def _norm(text: str) -> str:
    return _NORM_RE.sub("", (text or "").lower())


class MicGate:
    """v3.14：對方說話中（含尾音 PEER_HANGOVER_S）麥克風改送靜音，但對方講完後 1 秒內我就回話時，
    過去整段尾音都被丟掉，我的第一個子句不見（示範影片錄影時發現）。
    現在尾音期間的麥克風音框先暫存：確定是對方聲音（對方最後語音 + ECHO_TAIL_S 之前）的換成靜音，
    其餘等尾音結束、對方沒有再開口時原樣送出；音框數量與順序不變，只在尾音期間多等最多 PEER_HANGOVER_S。"""

    def __init__(self, tail_s: float = ECHO_TAIL_S) -> None:
        self.tail_s = tail_s
        self._held: list = []

    def reset(self) -> None:
        self._held.clear()

    def push(self, frame_ts: float, frame, blocked: bool, peer_last: float) -> list:
        """回傳要送進切句器的音框（依序）。blocked：對方說話中（含尾音）；peer_last：對方最後一個語音音框時間。"""
        import numpy as np

        out = []
        cutoff = peer_last + self.tail_s
        if blocked:
            self._held.append((frame_ts, frame))
            while self._held and self._held[0][0] < cutoff:  # 確定是對方說話期間：靜音
                out.append(np.zeros_like(self._held.pop(0)[1]))
            return out
        for ts, f in self._held:
            out.append(f if ts >= cutoff else np.zeros_like(f))
        self._held.clear()
        out.append(frame)
        return out


class EchoGuard:
    """防回音：記錄對方最近說過的內容與說話時間，判斷麥克風是否應暫停、我的句子是否只是回音。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._peer_active_until = 0.0
        self._peer_last_speech = 0.0
        self._recent: deque[tuple[float, int, str]] = deque(maxlen=32)

    def reset(self) -> None:
        with self._lock:
            self._peer_active_until = 0.0
            self._peer_last_speech = 0.0
            self._recent.clear()

    def mark_peer_speaking(self, frame_ts: float, hangover_s: float = PEER_HANGOVER_S) -> None:
        with self._lock:
            self._peer_active_until = max(self._peer_active_until, frame_ts + hangover_s)
            self._peer_last_speech = max(self._peer_last_speech, frame_ts)

    def peer_last_speech(self) -> float:
        with self._lock:
            return self._peer_last_speech

    def mic_blocked(self, frame_ts: float) -> bool:
        with self._lock:
            return frame_ts < self._peer_active_until

    def note_peer_text(self, utt_id: int, text: str, now: Optional[float] = None) -> None:
        """記錄對方的辨識文字（interim 會被同一句後續結果取代）。"""
        n = _norm(text)
        if len(n) < 2:
            return
        t = time.monotonic() if now is None else now
        with self._lock:
            for i in range(len(self._recent) - 1, -1, -1):
                if self._recent[i][1] == utt_id:
                    del self._recent[i]
                    break
            self._recent.append((t, utt_id, n))

    def is_echo(self, text: str, now: Optional[float] = None) -> bool:
        """我的句子與對方最近 ECHO_WINDOW_S 秒內說過的內容高度相似 → 視為回音。"""
        n = _norm(text)
        if len(n) < 3:
            return False
        t = time.monotonic() if now is None else now
        with self._lock:
            recent = [p for (ts, _u, p) in self._recent if t - ts <= ECHO_WINDOW_S]
        for p in recent:
            if n in p or (len(p) >= 6 and p in n):
                return True
            sm = difflib.SequenceMatcher(None, n, p, autojunk=False)
            if sm.ratio() >= ECHO_SIMILARITY:
                return True
            # 我的句子是對方長句中的一段（回音只收到後半）
            if len(n) >= 6:
                m = sm.find_longest_match(0, len(n), 0, len(p))
                if m.size >= max(6, int(len(n) * 0.7)):
                    return True
        return False
