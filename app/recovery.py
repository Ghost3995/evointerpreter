"""v3.9.0 自動恢復：恢復紀錄（A5）與「有聲音卻沒有辨識結果」停擺偵測（A3）。

全部事件驅動：停擺偵測由收音回呼（每個 32 ms 音框）與辨識結果呼叫，不另開計時器。
紀錄檔 `logs\\recovery.jsonl` 每行一次自動恢復（時間、種類、原因、秒數），設定「關於與支持」顯示累計次數。
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

_log = logging.getLogger(__name__)

NOTICE_AFTER_S = 30.0  # 超過這個秒數還接不回 → 系統匣通知一次
STALL_S = 15.0  # 有聲音卻這麼久沒有辨識結果 → 重接擷取（暫定值）
STALL_BACKOFF_S = (15.0, 60.0, 300.0)  # 連續救回仍無結果時拉長間隔（例如一直在放音樂），有結果即重置
STALL_VOICED_RMS = 0.01  # 約 -40 dBFS：音量表約 30% 以上
STALL_MIN_VOICED_RATIO = 0.5  # 這段時間至少一半的音框有聲音
STALL_QUIET_RESET_S = 4.0  # 安靜超過這麼久視為「聲音停了」，重新計算
STALL_VAD_RECENT_S = 2.0  # v3.15：語音偵測在這麼近的時間內判定有人講話，才算停擺偵測的「有聲音」（放音樂不誤觸）
STALL_WORKER_LAG_S = 3.0  # v3.15：辨識執行緒超過這麼久沒取音框（卡住）時，退回只看音量
FRAME_S = 512 / 16000

KIND_LABELS = {
    "device": "音訊裝置中斷",
    "sleep_wake": "睡眠喚醒",
    "stall": "停擺救回",
    "teams_restart": "Teams 重開",
}


class RecoveryLog:
    """每次自動恢復寫一行 JSON（同時寫入 translator.log）。路徑預設在使用者資料夾的 logs 底下。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = path
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        if self._path is not None:
            return self._path
        from . import config  # 延後讀取：測試會把 USER_DATA_DIR 換成暫存資料夾

        return Path(config.USER_DATA_DIR) / "logs" / "recovery.jsonl"

    def record(self, kind: str, reason: str, seconds: float) -> None:
        secs = max(0.0, float(seconds))
        _log.info("Auto recovery [%s] %s: %.1fs", kind, reason, secs)
        entry = {"t": datetime.now().isoformat(timespec="seconds"), "kind": kind, "reason": reason, "seconds": round(secs, 1)}
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            _log.warning("Recovery log write failed: %s", exc)

    def entries(self) -> list[dict]:
        out: list[dict] = []
        try:
            with self._lock:
                lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return out
        for line in lines:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
        return out

    def summary_lines(self) -> list[str]:
        """設定「關於與支持」顯示的文字（介面為中文，英文由 i18n 樣板轉換）。"""
        items = self.entries()
        if not items:
            return ["自動恢復紀錄：尚無（音訊中斷、睡眠喚醒、停擺時會自動恢復並記錄）"]
        last = items[-1]
        when = str(last.get("t", "")).replace("T", " ")[:16]
        kind = KIND_LABELS.get(str(last.get("kind", "")), str(last.get("kind", "")))
        secs = int(round(float(last.get("seconds", 0) or 0)))
        return [f"自動恢復紀錄：累計 {len(items)} 次", f"最近一次：{when}　{kind}（{secs} 秒）"]


RECOVERY_LOG = RecoveryLog()


class StallDetector:
    """A3：有聲音持續進來，卻超過 STALL_S 秒沒有任何辨識結果 → 回傳 True 一次（呼叫端重接擷取）。

    on_frame() 在收音回呼（擷取執行緒）呼叫，on_result() 在辨識執行緒呼叫；只做幾個數字比較。
    """

    def __init__(self, stall_s: float = STALL_S, backoff: tuple = STALL_BACKOFF_S) -> None:
        self._lock = threading.Lock()
        self._stall_s = float(stall_s)
        self._backoff = (float(stall_s),) + tuple(float(b) for b in tuple(backoff)[1:])
        self.fired = 0  # 累計觸發次數（測試／診斷用）
        self.reset(full=True)

    def reset(self, now: Optional[float] = None, full: bool = False) -> None:
        with self._lock:
            self._span_start: Optional[float] = None
            self._voiced_s = 0.0
            self._last_voiced = 0.0
            if full:
                self._level = 0

    def threshold(self) -> float:
        with self._lock:
            return self._current_threshold()

    def _current_threshold(self) -> float:
        return self._backoff[min(self._level, len(self._backoff) - 1)]

    def on_result(self) -> None:
        self.reset(full=True)

    def on_frame(self, now: float, rms: float) -> float:
        """回傳 0.0＝正常；觸發時回傳這次用的門檻秒數（呼叫端顯示「有聲音但 N 秒沒有辨識結果」）。"""
        with self._lock:
            if rms >= STALL_VOICED_RMS:
                if self._span_start is None or now - self._last_voiced > STALL_QUIET_RESET_S:
                    self._span_start = now
                    self._voiced_s = 0.0
                self._voiced_s += FRAME_S
                self._last_voiced = now
            elif self._span_start is not None and now - self._last_voiced > STALL_QUIET_RESET_S:
                self._span_start = None
                self._voiced_s = 0.0
                return 0.0
            if self._span_start is None:
                return 0.0
            span = now - self._span_start
            th = self._current_threshold()
            if span < th or self._voiced_s < STALL_MIN_VOICED_RATIO * span:
                return 0.0
            self.fired += 1
            self._level += 1
            self._span_start = None
            self._voiced_s = 0.0
            return th

