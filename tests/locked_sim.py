"""螢幕鎖著時，需要「真的輸入」的測試改用模擬。

鎖著的時候 Windows 把鍵盤滑鼠交給登入畫面那個桌面：
  ・keybd_event 送的按鍵到不了使用者的桌面 → RegisterHotKey 不會收到 WM_HOTKEY；
  ・游標可以設定位置（SetCursorPos／GetCursorPos 照常），但不會產生 WM_MOUSEMOVE／WM_MOUSELEAVE；
  ・剪貼簿打不開（OpenClipboard 回「存取被拒」），Qt 的 setText 靜靜失敗。
所以模擬只換掉「Windows 把輸入變成訊息」與「Windows 的剪貼簿」這兩段，App 自己的程式照常跑：
  ・快捷鍵：先確認組合鍵真的向 Windows 註冊了（同一組合別人註冊不到），再把 Windows 會送的那個 WM_HOTKEY
    （同一個 id、同一個視窗、lParam 帶修飾鍵與按鍵）送進 App 的訊息迴圈，走 App 真的原生事件過濾器；
  ・滑鼠：游標真的移到那個位置（App 用 GetCursorPos 判斷時拿到的是真的位置），再送那個視窗會收到的
    WM_MOUSEMOVE（視窗內座標）／WM_MOUSELEAVE；
  ・剪貼簿：記下 App 交給 Qt 剪貼簿的內容（文字、HTML），比對內容；Windows 有沒有存進去不在這裡驗。
沒驗到的（要解鎖才驗得到）：Windows 把真的按鍵變成 WM_HOTKEY、真的移動滑鼠產生的進出訊息、系統剪貼簿真的存了兩種格式。
解鎖時這些測試照舊用真的按鍵、真的滑鼠、真的剪貼簿。TLT_SIM_INPUT=1 可以在解鎖時也強制用模擬（檢查模擬本身）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as W
import os
import subprocess

WM_HOTKEY = 0x0312
WM_MOUSEMOVE = 0x0200
WM_MOUSELEAVE = 0x02A3
_WTS_SESSION_INFO_EX = 25


def screen_locked() -> bool:
    """這個工作階段的畫面是不是鎖著（WTSSessionInfoEx 的 SessionFlags：0＝鎖著、1＝沒鎖）。查不到時看登入畫面在不在。"""
    try:
        wts = ctypes.windll.wtsapi32
        buf = ctypes.c_void_p()
        n = W.DWORD()
        if wts.WTSQuerySessionInformationW(None, W.DWORD(0xFFFFFFFF), _WTS_SESSION_INFO_EX, ctypes.byref(buf), ctypes.byref(n)):
            try:
                if n.value >= 20:
                    flags = ctypes.c_long.from_address(buf.value + 16).value  # WTSINFOEXW.Data.WTSInfoExLevel1.SessionFlags
                    if flags in (0, 1):
                        return flags == 0
            finally:
                wts.WTSFreeMemory(buf)
    except Exception:  # noqa: BLE001 — 查不到就用下面的方法
        pass
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq LogonUI.exe", "/NH"], capture_output=True, text=True, timeout=10).stdout
        return "LogonUI.exe" in out
    except Exception:  # noqa: BLE001
        return False


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.DWORD), ("dwFlags", W.DWORD), ("time", W.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", W.DWORD), ("mi", _MOUSEINPUT)]


def _zero_mouse_move() -> None:
    i = _INPUT(0, _MOUSEINPUT(0, 0, 0, 0x0001, 0, 0))  # MOUSEEVENTF_MOVE，位移 0：游標不動，只讓螢幕亮起來
    ctypes.WinDLL("user32").SendInput(1, ctypes.byref(i), ctypes.sizeof(i))


class DisplayOn:
    """螢幕鎖著跑測試時讓螢幕亮著（v3.73）。

    鎖著幾分鐘後 Windows 會關螢幕（系統記錄 Kernel-Power 506／507），關著的時候 Qt 不畫、Flow／ListView 不排版，
    test_340、test_cinema_manual_font、test_card_layout…就紅；亮著就綠，開在哪一台螢幕都一樣
    （2026-12-18、12-19 用 506／507 的時間對過每一支的結果）。
    電源要求只能「不讓它關」，已經關了要有輸入才會亮 → wake() 送一個位移 0 的滑鼠事件。
    只在鎖著時送；有人在用電腦時什麼輸入都不送。不改任何電源設定，close() 或行程結束就放掉。"""

    def __init__(self, api=None, locked=screen_locked, nudge=_zero_mouse_move) -> None:
        self._api, self._locked, self._nudge, self._h = api, locked, nudge, 0

    def wake(self) -> bool:
        if not self._locked():
            return False
        if not self._h:
            if self._api is None:
                import sys
                from pathlib import Path

                sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
                from app.keep_awake import _Api

                self._api = _Api()
            self._h = self._api.create("Teams Live Translator tests (screen locked)")
            if self._h:
                self._api.set(self._h, 1)  # PowerRequestSystemRequired
                self._api.set(self._h, 0)  # PowerRequestDisplayRequired
        self._nudge()
        return True

    def close(self) -> None:
        if self._h:
            self._api.clear(self._h, 0)
            self._api.clear(self._h, 1)
            self._api.close(self._h)
            self._h = 0


def use_sim() -> bool:
    return os.environ.get("TLT_SIM_INPUT") == "1" or screen_locked()


def _post(hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
    u = ctypes.windll.user32
    u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    u.PostMessageW.restype = W.BOOL
    return bool(u.PostMessageW(W.HWND(hwnd), msg, wparam, lparam))


def post_hotkey(hwnd: int, hk_id: int, mods: int, vk: int) -> bool:
    """Windows 收到已註冊的組合鍵時送給註冊視窗的那個訊息：wParam＝註冊 id，lParam＝(按鍵 << 16) | 修飾鍵。"""
    return _post(hwnd, WM_HOTKEY, hk_id, ((vk & 0xFFFF) << 16) | (mods & 0x000F))


def post_mouse_move(hwnd: int, x: int, y: int) -> bool:
    """x、y：視窗工作區內的實體像素座標。"""
    return _post(hwnd, WM_MOUSEMOVE, 0, ((y & 0xFFFF) << 16) | (x & 0xFFFF))


def post_mouse_leave(hwnd: int) -> bool:
    return _post(hwnd, WM_MOUSELEAVE, 0, 0)


def client_point(hwnd: int, sx: int, sy: int) -> tuple:
    """螢幕實體座標 → 視窗工作區座標。"""
    p = W.POINT(int(sx), int(sy))
    ctypes.windll.user32.ScreenToClient(W.HWND(hwnd), ctypes.byref(p))
    return p.x, p.y


class ClipboardRecorder:
    """記下 App 交給 Qt 剪貼簿的內容（鎖著時 Windows 的剪貼簿打不開）。with 區塊外恢復原本的方法。"""

    def __init__(self) -> None:
        self.texts: list = []
        self.mimes: list = []
        self._orig: dict = {}

    def __enter__(self) -> "ClipboardRecorder":
        from PySide6.QtCore import QMimeData
        from PySide6.QtGui import QClipboard

        rec = self
        self._orig = {"setText": QClipboard.setText, "setMimeData": QClipboard.setMimeData}

        def set_text(_self, text, *a, **k):
            rec.texts.append(str(text))

        def set_mime(_self, mime, *a, **k):
            copy = QMimeData()
            for fmt in mime.formats():
                copy.setData(fmt, mime.data(fmt))
            if mime.hasHtml():
                copy.setHtml(mime.html())
            if mime.hasText():
                copy.setText(mime.text())
            rec.mimes.append(copy)
            if mime.hasText():
                rec.texts.append(mime.text())

        QClipboard.setText = set_text
        QClipboard.setMimeData = set_mime
        return self

    def __exit__(self, *exc) -> None:
        from PySide6.QtGui import QClipboard

        QClipboard.setText = self._orig["setText"]
        QClipboard.setMimeData = self._orig["setMimeData"]

    @property
    def last_text(self) -> str:
        return self.texts[-1] if self.texts else ""
