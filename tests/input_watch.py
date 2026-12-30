"""v3.73：有人在用電腦時，真視窗測試可以開在測試用螢幕，但不能搶鍵盤焦點、不能動游標。
run_all 在每一支這樣跑的測試前後用這裡的 InputWatch 看：
  ・前景視窗：同一條執行緒掛 EVENT_SYSTEM_FOREGROUND（事件，不輪詢）；換成 run_all 底下任何一個行程的視窗 → 搶了焦點
  ・游標：前後各讀一次 GetCursorPos；原本不在測試用螢幕、跑完到了測試用螢幕上 → 測試動了游標
  ・測試視窗收到 WM_ACTIVATE（qt_test_screen.note_focus_grab 寫進 TLT_FOCUS_LOG）
判斷寫成純函式 judge()，tests/test_373.py 測它。"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import tempfile
import threading

EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000
WM_QUIT = 0x0012

_WINEVENTPROC = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)


def judge(cursor_before, cursor_after, screen_rect, fg_hits, focus_lines, user_input=False) -> list:
    """回傳問題清單（空＝沒有打擾使用者）。screen_rect = (左, 上, 右, 下)，可為 None。
    user_input：測試期間使用者自己動過滑鼠或鍵盤（GetLastInputInfo 變了）。測試行程送鍵鼠、SetCursorPos、QCursor.setPos
    都換成替身了，所以這時游標的移動算使用者的（以前使用者自己把滑鼠移到測試用螢幕，會被算成測試失敗）。"""
    probs = []
    if fg_hits:
        probs.append(f"測試的視窗變成前景（搶了鍵盤焦點）{len(fg_hits)} 次")
    if focus_lines:
        probs.append(f"測試視窗變成使用中視窗（WM_ACTIVATE）{len(focus_lines)} 次")
    if screen_rect and cursor_before and cursor_after and cursor_before != cursor_after and not user_input:
        left, top, right, bottom = screen_rect

        def on(pt):
            return left <= pt[0] < right and top <= pt[1] < bottom

        if on(cursor_after) and not on(cursor_before):
            probs.append(f"游標被移到測試用螢幕 {cursor_before} → {cursor_after}")
    return probs


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def last_input_tick():
    """最後一次使用者（硬體）輸入的時間（GetLastInputInfo；SetCursorPos 不會改它）。"""
    li = _LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(li)
    u = ctypes.WinDLL("user32")
    if u._FuncPtr(("GetLastInputInfo", u))(ctypes.byref(li)):
        return int(li.dwTime)
    return None


def cursor_pos():
    pt = wt.POINT()
    if ctypes.WinDLL("user32")._FuncPtr(("GetCursorPos", ctypes.WinDLL("user32")))(ctypes.byref(pt)):
        return (pt.x, pt.y)
    return None


def _descends_from(pid: int, root: int) -> bool:
    try:
        import psutil

        p = psutil.Process(pid)
        return pid == root or any(a.pid == root for a in p.parents())
    except Exception:  # noqa: BLE001
        return False


class InputWatch:
    """with InputWatch(screen_rect) as w: 跑測試；之後 w.problems。"""

    def __init__(self, screen_rect=None, root_pid: int | None = None):
        self.screen_rect = screen_rect
        self.root = root_pid or os.getpid()
        self.fg_hits: list = []
        self.problems: list = []
        self._tid = 0
        self._ready = threading.Event()
        self._thread = None
        fd, self.focus_log = tempfile.mkstemp(prefix="tlt_focus_", suffix=".log")
        os.close(fd)

    def _loop(self):
        u = ctypes.WinDLL("user32")
        k = ctypes.WinDLL("kernel32")
        u.SetWinEventHook.restype = wt.HANDLE
        u.SetWinEventHook.argtypes = [wt.DWORD, wt.DWORD, wt.HMODULE, _WINEVENTPROC, wt.DWORD, wt.DWORD, wt.DWORD]
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]

        def cb(_h, _ev, hwnd, _obj, _child, _thr, _t):
            pid = wt.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value and pid.value != self.root and _descends_from(pid.value, self.root):
                self.fg_hits.append(pid.value)

        self._cb = _WINEVENTPROC(cb)
        hook = u.SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None, self._cb, 0, 0, WINEVENT_OUTOFCONTEXT)
        self._tid = k.GetCurrentThreadId()
        self._ready.set()
        msg = wt.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))
        if hook:
            u.UnhookWinEvent(hook)

    def __enter__(self):
        os.environ["TLT_FOCUS_LOG"] = self.focus_log
        self.cursor_before = cursor_pos()
        self.input_before = last_input_tick()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        return self

    def __exit__(self, *exc):
        if self._tid:
            ctypes.WinDLL("user32").PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(2.0)
        os.environ.pop("TLT_FOCUS_LOG", None)
        self.cursor_after = cursor_pos()
        self.user_input = last_input_tick() != self.input_before
        try:
            with open(self.focus_log, encoding="utf-8") as f:
                lines = [ln for ln in f.read().splitlines() if ln.strip()]
        except OSError:
            lines = []
        try:
            os.remove(self.focus_log)
        except OSError:
            pass
        self.problems = judge(self.cursor_before, self.cursor_after, self.screen_rect, self.fg_hits, lines,
                              user_input=self.user_input)
        return False
