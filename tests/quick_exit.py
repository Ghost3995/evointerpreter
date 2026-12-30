# -*- coding: utf-8 -*-
"""測試跑完後直接結束行程（v4.0：3.75.1 只有 test_3361 用，檢查員建議抽出來給所有直接結束的測試）。

os._exit 仍會通知每個 DLL 收尾；3.75.1 檢查時開 faulthandler，test_3361 的 D、E 段每次都在這一步出 access violation
（哪個元件還沒查出來），完整測試也有一次檢查全過、行程卻以 0xC0000409 結束。TerminateProcess 不跑 DLL 收尾，
同樣的段落各 30 次都沒再出錯。這裡只換結束的方法：檢查沒過一樣回 1，跑到一半崩潰一樣會被 run_all 看到。
不能用在要驗證「行程收尾」本身的測試（tests/test_local_mt.py 的父行程突然消失、假的崩潰結束碼）。
"""
import ctypes
import sys
from ctypes import wintypes


def end_process(code: int) -> None:
    sys.stdout.flush()
    sys.stderr.flush()
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.argtypes = []
    k32.TerminateProcess.restype = wintypes.BOOL
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess(k32.GetCurrentProcess(), code)
    raise ctypes.WinError(ctypes.get_last_error())  # 走到這裡代表沒有結束成功，不能當成通過
