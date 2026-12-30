"""v3.52 按住說話（藍圖 3.52）：雙向對話時，按住快捷鍵才收我的聲音，放開就把英文念給對方（對講機）。

按下：全域快捷鍵（RegisterHotKey，MOD_NOREPEAT，一次按住只來一個 WM_HOTKEY）。
放開：RegisterHotKey 沒有放開事件。按下之後才向 Windows 登記鍵盤的原始輸入（RegisterRawInputDevices，
RIDEV_INPUTSINK：視窗不在前景也收得到），等到同一個鍵的放開（WM_INPUT、RI_KEY_BREAK）就取消登記。
只在按住的那幾秒登記，不裝鍵盤掛鉤、不輪詢（U11）；登記完立刻看一次那個鍵是不是已經放開（很短的一按），
最多按住 MAX_HOLD_S 秒就自動放開（螢幕鎖住、UAC 安全桌面時 WM_INPUT 不會來，不能讓麥克風一直開著）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
from typing import Callable, Optional, Tuple

WM_INPUT = 0x00FF
RIM_TYPEKEYBOARD = 1
RIDEV_REMOVE = 0x00000001
RIDEV_INPUTSINK = 0x00000100
RID_INPUT = 0x10000003
RI_KEY_BREAK = 0x01
MAX_HOLD_S = 60.0  # 最多按住這麼久就當作放開
MIN_HOLD_S = 0.25  # 比這短的一按當作誤觸：不收、不念

_user32 = ctypes.WinDLL("user32", use_last_error=True)


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT), ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wt.DWORD), ("dwSize", wt.DWORD), ("hDevice", wt.HANDLE), ("wParam", wt.WPARAM)]


class RAWKEYBOARD(ctypes.Structure):
    _fields_ = [("MakeCode", wt.USHORT), ("Flags", wt.USHORT), ("Reserved", wt.USHORT), ("VKey", wt.USHORT),
                ("Message", wt.UINT), ("ExtraInformation", wt.ULONG)]


class RAWINPUT_KB(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("keyboard", RAWKEYBOARD)]


_user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wt.UINT, wt.UINT]
_user32.RegisterRawInputDevices.restype = wt.BOOL
_user32.GetRawInputData.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_void_p, ctypes.POINTER(wt.UINT), wt.UINT]
_user32.GetRawInputData.restype = wt.UINT
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short


def listen_keyboard(hwnd: int, on: bool) -> bool:
    """按住期間登記／取消鍵盤原始輸入（送到 hwnd，不在前景也收）。"""
    dev = RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK if on else RIDEV_REMOVE, wt.HWND(int(hwnd)) if on else None)
    return bool(_user32.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(RAWINPUTDEVICE)))


def parse_keyboard(buf: bytes) -> Optional[Tuple[int, bool]]:
    """RAWINPUT 的位元組 → (虛擬鍵碼, 是不是放開)；不是鍵盤就 None。"""
    if len(buf) < ctypes.sizeof(RAWINPUT_KB):
        return None
    ri = RAWINPUT_KB.from_buffer_copy(buf[: ctypes.sizeof(RAWINPUT_KB)])
    if ri.header.dwType != RIM_TYPEKEYBOARD:
        return None
    return int(ri.keyboard.VKey), bool(ri.keyboard.Flags & RI_KEY_BREAK)


def read_raw_input(lparam: int) -> Optional[Tuple[int, bool]]:
    """WM_INPUT 的 lParam → (虛擬鍵碼, 是不是放開)。要在處理這個訊息時呼叫（handle 之後就失效）。"""
    size = wt.UINT(0)
    hdr = ctypes.sizeof(RAWINPUTHEADER)
    if _user32.GetRawInputData(wt.HANDLE(lparam), RID_INPUT, None, ctypes.byref(size), hdr) != 0 or size.value == 0:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if _user32.GetRawInputData(wt.HANDLE(lparam), RID_INPUT, buf, ctypes.byref(size), hdr) != size.value:
        return None
    return parse_keyboard(buf.raw)


def key_is_down(vk: int) -> bool:
    """這個鍵現在是不是按著（只在登記完看一次，不輪詢）。"""
    return bool(_user32.GetAsyncKeyState(int(vk)) & 0x8000)


# 模組層級，測試換成假的（鎖螢幕時沒有真的按鍵）
KEY_IS_DOWN: Callable[[int], bool] = key_is_down


class PttState:
    """按住說話的狀態（純邏輯，時鐘可注入）。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.held = False
        self.vk = 0
        self.t_press = 0.0
        self.presses = 0
        self.short_taps = 0
        self.auto_releases = 0

    def press(self, vk: int) -> bool:
        """按下；已經按著就不算（回傳 False）。"""
        if self.held:
            return False
        self.held, self.vk, self.t_press = True, int(vk), self._clock()
        self.presses += 1
        return True

    def release(self, auto: bool = False) -> Optional[float]:
        """放開；回傳按住幾秒（沒按著回傳 None）。"""
        if not self.held:
            return None
        self.held = False
        held_s = max(0.0, self._clock() - self.t_press)
        if auto:
            self.auto_releases += 1
        elif held_s < MIN_HOLD_S:
            self.short_taps += 1
        return held_s

    def matches_release(self, vk: int, is_up: bool) -> bool:
        """這個原始輸入是不是我們按住的那個鍵放開了（左右 Shift／Ctrl／Alt 都算同一個鍵）。"""
        if not (self.held and is_up):
            return False
        return _same_key(int(vk), self.vk)


_GENERIC = {0xA0: 0x10, 0xA1: 0x10, 0xA2: 0x11, 0xA3: 0x11, 0xA4: 0x12, 0xA5: 0x12}


def _same_key(a: int, b: int) -> bool:
    return _GENERIC.get(a, a) == _GENERIC.get(b, b)
