"""v3.71：翻譯中不讓電腦睡眠、螢幕不關閉（需求；設定 `keep_awake_listening`，預設關，U1）。

用 Windows 的電源要求（PowerCreateRequest / PowerSetRequest），不是 SetThreadExecutionState：
後者綁在呼叫的執行緒上，執行緒結束就失效；電源要求綁在一個 handle 上，`powercfg /requests`
也看得到原因字串，使用者查得到是誰不讓電腦睡。

只在監聽期間開著：開始監聽 → hold(True)；停止、強制中斷、取消勾選、結束程式 → hold(False)。
沒有計時器、不輪詢（U11）：只在狀態改變時呼叫一次。
注意：不碰「念給對方聽」的喇叭模式——那邊刻意只在念的時候才開播放串流，就是為了不擋睡眠（HANDOFF §4 AE）。
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes
from typing import Callable, Optional

_log = logging.getLogger("tlt")

REASON = "EvoInterpreter：翻譯中（設定 → 翻譯中不讓電腦睡眠、螢幕不關閉）"
POWER_REQUEST_CONTEXT_VERSION = 0
POWER_REQUEST_CONTEXT_SIMPLE_STRING = 0x1
PowerRequestDisplayRequired = 0
PowerRequestSystemRequired = 1
ES_SYSTEM_REQUIRED = 0x1
ES_DISPLAY_REQUIRED = 0x2


class _ReasonContext(ctypes.Structure):
    _fields_ = [("Version", wintypes.ULONG), ("Flags", wintypes.DWORD), ("SimpleReasonString", wintypes.LPWSTR)]


class _Api:
    """真的 Windows API（測試可以換成假的）。"""

    def __init__(self) -> None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.PowerCreateRequest.restype = wintypes.HANDLE
        k.PowerCreateRequest.argtypes = [ctypes.POINTER(_ReasonContext)]
        k.PowerSetRequest.restype = wintypes.BOOL
        k.PowerSetRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
        k.PowerClearRequest.restype = wintypes.BOOL
        k.PowerClearRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        self._k = k
        self._reason: Optional[_ReasonContext] = None

    def create(self, reason: str) -> int:
        self._reason = _ReasonContext(POWER_REQUEST_CONTEXT_VERSION, POWER_REQUEST_CONTEXT_SIMPLE_STRING, reason)
        h = self._k.PowerCreateRequest(ctypes.byref(self._reason))
        return int(h or 0) if h not in (None, wintypes.HANDLE(-1).value) else 0

    def set(self, h: int, kind: int) -> bool:
        return bool(self._k.PowerSetRequest(h, kind))

    def clear(self, h: int, kind: int) -> bool:
        return bool(self._k.PowerClearRequest(h, kind))

    def close(self, h: int) -> None:
        self._k.CloseHandle(h)


def system_execution_state() -> Optional[int]:
    """整台電腦目前的 ES_* 旗標（CallNtPowerInformation SystemExecutionState）；讀不到 → None。測試與診斷用。"""
    if sys.platform != "win32":
        return None
    try:
        v = wintypes.ULONG()
        r = ctypes.WinDLL("powrprof").CallNtPowerInformation(16, None, 0, ctypes.byref(v), ctypes.sizeof(v))
        return int(v.value) if r == 0 else None
    except (OSError, AttributeError):
        return None


class KeepAwake:
    """一個電源要求：hold(True) 擋睡眠＋關螢幕，hold(False) 放掉。重複呼叫同一個狀態什麼都不做。"""

    def __init__(self, api_factory: Optional[Callable[[], object]] = None) -> None:
        self._factory = api_factory or _Api
        self._api = None
        self._h = 0
        self.active = False
        self.failed = False  # 這台電腦拿不到電源要求（只記一次 log，不影響翻譯）

    def hold(self, on: bool) -> bool:
        """回傳目前是不是真的擋著。失敗不丟例外（翻譯照常）。"""
        on = bool(on)
        if on == self.active:
            return self.active
        try:
            if on:
                if self._api is None:
                    self._api = self._factory()
                if not self._h:
                    self._h = self._api.create(REASON)
                if not self._h:
                    raise OSError("PowerCreateRequest failed")
                ok = self._api.set(self._h, PowerRequestSystemRequired)
                ok = self._api.set(self._h, PowerRequestDisplayRequired) and ok
                if not ok:
                    self._api.clear(self._h, PowerRequestSystemRequired)
                    self._api.clear(self._h, PowerRequestDisplayRequired)
                    raise OSError("PowerSetRequest failed")
                self.active = True
                _log.info("Keep awake: on (listening)")
            else:
                if self._api is not None and self._h:
                    self._api.clear(self._h, PowerRequestSystemRequired)
                    self._api.clear(self._h, PowerRequestDisplayRequired)
                self.active = False
                _log.info("Keep awake: off")
        except (OSError, AttributeError, ValueError) as exc:
            if not self.failed:
                _log.warning("Keep awake unavailable: %s", type(exc).__name__)
            self.failed = True
            self.active = False
        return self.active

    def close(self) -> None:
        self.hold(False)
        if self._api is not None and self._h:
            try:
                self._api.close(self._h)
            except OSError:
                pass
        self._h = 0
