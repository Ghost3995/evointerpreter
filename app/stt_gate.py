"""v3.36.1 雲端語音辨識的「這一次要不要送雲端」（只有判斷，沒有網路、沒有計時器）。

為什麼需要（問題清單 #56）：雲端服務有用量上限（Groq 免費額度：每分鐘 20 次請求、每天 2,000 次），
程式的暫時結果大約每 0.5 秒送一次，十幾秒就用完，之後大部分請求被拒絕（429），連定稿那一次也被拒絕。

規則：
- 被拒絕或連不上 → 冷卻一段時間不送（429 照服務說的 retry-after；其他錯誤 15 秒起、連續失敗加倍到 2 分鐘；
  金鑰或設定被拒絕 10 分鐘），冷卻期間由呼叫端改用本機辨識。冷卻完的下一次請求就是試探。
- 被「每分鐘次數」擋過一次，就記住這個服務一分鐘給幾次（被擋之前 60 秒內成功的次數），之後自己不超過。
  額度照「被擋的那一刻是 0，之後每 60/上限 秒補回一次」估算（實際的服務多半這樣補；整分鐘才重算的服務只會更寬鬆）：
  有本機辨識可用時，暫時結果全部交給本機、雲端額度留給定稿；沒有本機可用時，先留 FINAL_RESERVE 次給定稿，
  剩下的扣掉最近一分鐘定稿用掉的次數，平均分給暫時結果（隔幾秒送一次，不會一開始幾秒就用光）。
- 沒有被擋過的服務（付費方案）完全不限制。
- 沒有本機辨識可用時，定稿是唯一的機會：連線類的冷卻期間照樣送（額度／金鑰類的不送，送了也是被拒絕）。

時間由外面給（clock），測試用假時鐘。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Optional

WINDOW_S = 60.0
MIN_BUDGET = 4  # 學到的每分鐘次數下限（剛開始就被擋、看不出上限時）
FINAL_RESERVE = 4  # 沒有本機辨識可用時，留給定稿的次數（額度是一點一點補回來的，連續幾句短句也夠用）
RPM_RETRY_MAX_S = 90.0  # retry-after 不超過這麼久 = 每分鐘次數的限制（更久的是每小時／每天的額度）
COOL_QUOTA_DEFAULT_S = 20.0  # 429 沒有帶 retry-after
COOL_QUOTA_MAX_S = 600.0  # 每天額度用完時服務會說好幾個小時：最多等這麼久就試探一次
COOL_SOFT_S = 15.0  # 連不上／逾時／服務端錯誤：第一次冷卻
COOL_SOFT_MAX_S = 120.0
COOL_HARD_S = 600.0  # 金鑰被拒絕、模型名稱或網址不對：重試也沒用

KIND_QUOTA = "quota"
KIND_AUTH = "auth"
KIND_REQUEST = "request"
KIND_SERVER = "server"
KIND_NETWORK = "network"
HARD_KINDS = (KIND_QUOTA, KIND_AUTH, KIND_REQUEST)  # 冷卻期間送了也沒用的種類


def kind_of_status(status: int) -> str:
    if status == 429:
        return KIND_QUOTA
    if status in (401, 403):
        return KIND_AUTH
    if 400 <= status < 500:
        return KIND_REQUEST
    return KIND_SERVER


def parse_retry_after(value) -> Optional[float]:
    """retry-after 標頭（秒數）。日期格式或看不懂的回 None。"""
    try:
        sec = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return sec if 0.0 <= sec < 7 * 86400 else None


class CloudGate:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with getattr(self, "_lock", threading.Lock()):
            self._sent: deque = deque()  # 送出的時間（成功與失敗都算）
            self._oks: deque = deque()  # 成功的時間
            self._finals: deque = deque()  # 送出的定稿的時間
            self._last_interim = -1e9
            self._tokens = 0.0  # 估計現在還剩幾次（知道上限之後才用）
            self._tok_t = 0.0
            self._cool_until = 0.0
            self._kind = ""  # 目前（或最近一次）失敗的種類；成功之後清掉
            self._streak = 0
            self.budget: Optional[int] = None  # 學到的每分鐘次數；None = 沒有被擋過
            self.fails = 0
            self.blocked = 0  # 沒有送雲端的次數（冷卻或超過自己的上限）

    # ------------------------------------------------------------ 查詢
    def _trim(self, now: float) -> None:
        for dq in (self._sent, self._oks, self._finals):
            while dq and now - dq[0] >= WINDOW_S:
                dq.popleft()

    def cooling(self) -> bool:
        with self._lock:
            return self._clock() < self._cool_until

    def cool_left(self) -> float:
        with self._lock:
            return max(0.0, self._cool_until - self._clock())

    @property
    def kind(self) -> str:
        """冷卻中：為什麼（quota／auth／request／server／network）；沒有在冷卻是空字串。"""
        with self._lock:
            return self._kind if self._clock() < self._cool_until else ""

    def state(self) -> tuple:
        """狀態列用：(冷卻中的原因或 "", 有沒有學到每分鐘上限)。內容變了才需要更新畫面。"""
        with self._lock:
            return (self._kind if self._clock() < self._cool_until else "", self.budget is not None)

    def allow(self, is_final: bool, local_ok: bool) -> bool:
        """這一次要不要送雲端。local_ok：本機辨識現在可不可以接手。"""
        with self._lock:
            now = self._clock()
            self._trim(now)
            if now < self._cool_until:
                if is_final and not local_ok and self._kind not in HARD_KINDS:
                    return True  # 沒有本機可用：定稿只有這個機會
                self.blocked += 1
                return False
            if self.budget is None:
                return True
            self._refill(now)
            if is_final:
                if self._tokens >= 1.0 or not local_ok:
                    return True
            elif not local_ok:
                # 留給暫時結果的次數 = 上限 − 留給定稿的 − 最近一分鐘定稿用掉的；平均分開送
                spare = self.budget - FINAL_RESERVE - len(self._finals)
                if spare >= 1 and self._tokens >= 1.0 + FINAL_RESERVE and now - self._last_interim >= WINDOW_S / spare:
                    return True
            self.blocked += 1
            return False

    def _refill(self, now: float) -> None:
        if self.budget:
            self._tokens = min(float(self.budget), self._tokens + max(0.0, now - self._tok_t) * self.budget / WINDOW_S)
        self._tok_t = now

    # ------------------------------------------------------------ 結果
    def note_sent(self, is_final: bool = True) -> None:
        with self._lock:
            now = self._clock()
            self._trim(now)
            self._sent.append(now)
            if self.budget is not None:
                self._refill(now)
                self._tokens = max(0.0, self._tokens - 1.0)
            if is_final:
                self._finals.append(now)
            else:
                self._last_interim = now

    def on_ok(self) -> None:
        with self._lock:
            now = self._clock()
            self._oks.append(now)
            self._streak = 0
            self._kind = ""
            self._cool_until = 0.0

    def on_fail(self, kind: str, retry_after: Optional[float] = None) -> float:
        """回傳這次冷卻幾秒。"""
        with self._lock:
            now = self._clock()
            self._trim(now)
            self.fails += 1
            self._streak += 1
            if self._sent:
                self._sent.pop()  # 沒有成功的那一次不算用掉額度
            self._kind = kind
            if kind == KIND_QUOTA:
                cool = COOL_QUOTA_DEFAULT_S if retry_after is None else float(retry_after)
                cool = min(COOL_QUOTA_MAX_S, max(1.0, cool))
                if retry_after is None or retry_after <= RPM_RETRY_MAX_S:
                    seen = max(MIN_BUDGET, len(self._oks))
                    self.budget = seen if self.budget is None else max(MIN_BUDGET, min(self.budget, seen))
                    self._tokens, self._tok_t = 0.0, now  # 服務說現在沒有了
            elif kind in (KIND_AUTH, KIND_REQUEST):
                cool = COOL_HARD_S
            else:
                cool = min(COOL_SOFT_MAX_S, COOL_SOFT_S * (2 ** min(self._streak - 1, 4)))
            self._cool_until = now + cool
            return cool
