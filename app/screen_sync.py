"""v3.71.1（#83）：螢幕拔插／縮放改變後，讓主視窗的縮放比例跟它真的所在的螢幕一致。

現象：主視窗的內容突然放大（工具列、字幕全部變大、右邊被切掉），切到電影模式再切回來才正常。
根因：主螢幕 175%、外接螢幕 100%，主視窗放在外接螢幕上。螢幕關閉／喚醒（Modern Standby）時外接螢幕整台斷線又接回，
Windows 先把視窗搬到 175% 的主螢幕再搬回來，Qt 沒把這個視窗的縮放比例（devicePixelRatio）改回 1.0，
於是 532×605 的視窗用 1.75 倍畫在 100% 的螢幕上。切模式會主動 setGeometry，Qt 重新找螢幕，才好。

這裡只放跟 Qt 無關、可以單獨測的部分：
- `native_screen(hwnd)`：Windows 說這個視窗在哪台螢幕（裝置名稱，例 \\\\.\\DISPLAY2）、縮放比例（GetDpiForWindow / 96）
- `device_at(x, y)`／`qt_screen_device(screen)`：Qt 的一台螢幕是 Windows 的哪個裝置。Qt 6 的 QScreen.name() 是螢幕型號
  （例 "Example 27Q"），不是裝置名，不能直接跟 Windows 比（鎖螢幕跑真視窗時才發現：一直判成不一樣）；
  Qt 6 在 Windows 上每台螢幕的左上角就是 Windows 的實體座標，用那一點問 Windows
- `needs_resync(...)`：Qt 以為的螢幕／縮放比例跟 Windows 說的不一樣 → 要重新套用（螢幕都用 Windows 裝置名比）
- `pick_screen_rect(...)`：記住的位置在哪台螢幕；記住的那台還在但位置跑到別台（螢幕重新排列）→ 放回記住的那台
觸發全部是事件（screenAdded／screenRemoved／screenChanged／WM_DISPLAYCHANGE／WM_DPICHANGED），合併後單次處理，不輪詢（U11）。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
from typing import Optional, Sequence, Tuple

SETTLE_MS = 500  # 同一批螢幕事件（拔插、喚醒會連續來好幾個）合併成一次處理
DPR_TOLERANCE = 0.01
MONITOR_DEFAULTTONEAREST = 2


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD),
        ("rcMonitor", ctypes.wintypes.RECT),
        ("rcWork", ctypes.wintypes.RECT),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("szDevice", ctypes.c_wchar * 32),
    ]


_u32 = None


def _user32():
    """自己的一份 user32（argtypes 不跟 ui_overlay 的 GetMonitorInfoW 打架）。"""
    global _u32
    if _u32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.MonitorFromWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.DWORD]
        u.MonitorFromWindow.restype = ctypes.wintypes.HMONITOR
        u.GetMonitorInfoW.argtypes = [ctypes.wintypes.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)]
        u.GetMonitorInfoW.restype = ctypes.wintypes.BOOL
        u.GetDpiForWindow.argtypes = [ctypes.wintypes.HWND]
        u.GetDpiForWindow.restype = ctypes.c_uint
        u.MonitorFromPoint.argtypes = [ctypes.wintypes.POINT, ctypes.wintypes.DWORD]
        u.MonitorFromPoint.restype = ctypes.wintypes.HMONITOR
        _u32 = u
    return _u32


def native_screen(hwnd: int) -> Tuple[str, float]:
    """Windows 說視窗在哪台螢幕、縮放比例多少。拿不到回 ("", 0.0)（例如 offscreen 測試平台的假視窗）。"""
    if not hwnd:
        return "", 0.0
    try:
        u = _user32()
        name = ""
        mon = u.MonitorFromWindow(ctypes.wintypes.HWND(hwnd), MONITOR_DEFAULTTONEAREST)
        if mon:
            mi = _MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(_MONITORINFOEXW)
            if u.GetMonitorInfoW(mon, ctypes.byref(mi)):
                name = mi.szDevice
        dpi = int(u.GetDpiForWindow(ctypes.wintypes.HWND(hwnd)) or 0)
        return name, (dpi / 96.0 if dpi else 0.0)
    except Exception:  # noqa: BLE001
        return "", 0.0


def device_at(x: int, y: int) -> str:
    """這一點（實體像素）在 Windows 的哪台螢幕（裝置名）；不在任何螢幕上回 ""。"""
    try:
        u = _user32()
        mon = u.MonitorFromPoint(ctypes.wintypes.POINT(int(x), int(y)), 0)  # MONITOR_DEFAULTTONULL
        if not mon:
            return ""
        mi = _MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        return mi.szDevice if u.GetMonitorInfoW(mon, ctypes.byref(mi)) else ""
    except Exception:  # noqa: BLE001
        return ""


def qt_screen_device(screen) -> str:
    """Qt 的一台螢幕（QScreen）是 Windows 的哪個裝置；拿不到回 ""。"""
    try:
        g = screen.geometry()
        return device_at(g.x() + 1, g.y() + 1)
    except Exception:  # noqa: BLE001
        return ""


def needs_resync(qt_name: str, qt_dpr: float, native_name: str, native_dpr: float) -> bool:
    """Qt 跟 Windows 對「視窗在哪台、縮放多少」說法不一樣。Windows 那邊拿不到就不判定（不亂動）。"""
    if native_dpr and qt_dpr and abs(float(native_dpr) - float(qt_dpr)) > DPR_TOLERANCE:
        return True
    return bool(native_name and qt_name and native_name != qt_name)


Rect = Tuple[int, int, int, int]  # x, y, w, h（Qt 邏輯座標）


def _contains(r: Rect, x: int, y: int) -> bool:
    return r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]


def pick_screen_rect(
    screens: Sequence[Tuple[str, Rect]], x: int, y: int, w: int, h: int, prefer: str = ""
) -> Optional[Tuple[str, Rect]]:
    """記住的位置要放在哪台螢幕（回傳那台的名稱與可用範圍）；None＝都不在，由呼叫端放主螢幕。
    - 記住的那台還在：中心點在那台 → 那台；中心點跑到別台或哪都不在（螢幕重新排列）→ 仍放回那台
    - 記住的那台不在了（拔掉）或沒記：中心點在哪台就哪台"""
    cx, cy = x + w // 2, y + h // 2
    if prefer:
        for name, r in screens:
            if name == prefer:
                return name, r
    for name, r in screens:
        if _contains(r, cx, cy):
            return name, r
    return None


def clamp_into(r: Rect, x: int, y: int, w: int, h: int) -> Rect:
    """放進一台螢幕的可用範圍（太大就縮到螢幕大小；跟以前 _clamp_window_to_screens 找到螢幕時的算法一樣）。"""
    gx, gy, gw, gh = r
    right, bottom = gx + gw - 1, gy + gh - 1
    nx = max(gx, min(x, right - min(w, gw)))
    ny = max(gy, min(y, bottom - min(h, gh)))
    return nx, ny, min(w, gw), min(h, gh)
