"""v4.0.3（#111）：同一份設定同時只開一個 EI。

再按一次捷徑 → 把正在執行的那個視窗叫出來，新開的這個結束。以前會開出第二個：兩個一起佔顯示卡、搶快捷鍵、互相蓋掉設定檔。
用 Windows 的具名物件，事件驅動、不輪詢（U11）：
- Mutex：持有的就是正在執行的那一個。它結束（含閃退）時 Windows 會自動放開，所以更新後重新啟動、剛關掉馬上再開都接得上。
- show 事件：第二個說「請把視窗叫出來」；ack 事件：第一個說「收到了」。沒回應（正在關閉、當住）就不會誤以為有人接手。
名稱含資料夾路徑的雜湊：從原始碼跑的開發版和裝好的版本用不同的設定，互不影響。
安裝程式認的 Local\\TeamsLiveTranslatorSingleInstance 不變（entry._register_instance_mutex）。
"""
from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import sys
from typing import Callable, Optional

_log = logging.getLogger("tlt.single_instance")

WAIT_OBJECT_0, WAIT_ABANDONED = 0x0, 0x80
ACK_TIMEOUT_MS = 20_000  # 第一個還在開機載入時事件迴圈還沒跑，給它時間；它一回應或一結束就不等了


def _k32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = k.CreateEventW.restype = ctypes.c_void_p
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    k.SetEvent.argtypes = k.ResetEvent.argtypes = k.CloseHandle.argtypes = k.ReleaseMutex.argtypes = [ctypes.c_void_p]
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k.WaitForSingleObject.restype = ctypes.c_uint32
    k.WaitForMultipleObjects.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32]
    k.WaitForMultipleObjects.restype = ctypes.c_uint32
    return k


class SingleInstance:
    def __init__(self, data_dir) -> None:
        tag = hashlib.sha256(os.path.normcase(os.path.abspath(str(data_dir))).encode("utf-8")).hexdigest()[:16]
        self._k = _k32()
        base = f"Local\\EvoInterpreter-{tag}"
        self._mutex = self._k.CreateMutexW(None, 0, base)
        self._show = self._k.CreateEventW(None, 0, 0, base + "-show")  # 自動重設
        self._ack = self._k.CreateEventW(None, 0, 0, base + "-ack")
        self._owned = False
        self._notifier = None

    def acquire(self, timeout_ms: int = ACK_TIMEOUT_MS) -> bool:
        """True＝由這個行程繼續開啟；False＝已經有一個在執行，而且它收到了「叫出視窗」。"""
        if not (self._mutex and self._show and self._ack):
            return True  # 建不出具名物件：照舊開啟，不要讓人打不開
        if self._k.WaitForSingleObject(self._mutex, 0) in (WAIT_OBJECT_0, WAIT_ABANDONED):
            self._owned = True
            return True
        try:
            ctypes.windll.user32.AllowSetForegroundWindow(ctypes.c_uint32(0xFFFFFFFF))  # 讓那一個可以把視窗帶到最前面
        except Exception:  # noqa: BLE001
            pass
        self._k.ResetEvent(self._ack)
        self._k.SetEvent(self._show)
        handles = (ctypes.c_void_p * 2)(self._mutex, self._ack)
        r = self._k.WaitForMultipleObjects(2, handles, 0, int(timeout_ms))
        if r == WAIT_OBJECT_0 + 1:
            return False
        if r in (WAIT_OBJECT_0, WAIT_ABANDONED):
            self._owned = True  # 它在這段時間結束了（更新後重新啟動、剛關掉又開）
            self._k.ResetEvent(self._show)
            return True
        _log.warning("The running copy did not answer in %.0fs; starting anyway", timeout_ms / 1000.0)
        return True

    def listen(self, on_show: Callable[[], Optional[bool]], parent=None) -> None:
        """第一個行程：聽「叫出視窗」。on_show 回 False＝正在關閉，不回應（讓新的那個等它結束後接手）。"""
        from PySide6.QtCore import QWinEventNotifier
        from shiboken6 import VoidPtr

        if not self._show:
            return
        self._notifier = QWinEventNotifier(VoidPtr(self._show), parent)  # PySide6 只收 VoidPtr：給整數會丟 ValueError

        def _fired() -> None:  # 不能收參數：PySide6 轉不了 HANDLE，訊號會送不到
            if on_show() is not False:
                self._k.SetEvent(self._ack)

        self._notifier.activated.connect(_fired)

    def close(self) -> None:
        if self._notifier is not None:
            self._notifier.setEnabled(False)
            self._notifier = None
        if self._owned:
            self._k.ReleaseMutex(self._mutex)
            self._owned = False
        for h in (self._mutex, self._show, self._ack):
            if h:
                self._k.CloseHandle(h)
        self._mutex = self._show = self._ack = None


def wanted() -> bool:
    return sys.platform == "win32" and os.environ.get("TLT_ALLOW_SECOND") != "1"
