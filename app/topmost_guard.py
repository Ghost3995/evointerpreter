"""v3.24 置頂守護。

視窗本身的 WS_EX_TOPMOST 從沒掉過（啟動、縮小還原、系統匣隱藏顯示、電影模式、穿透、最大化、設定確定／取消都實測過）。
真正的情況是：Windows 的「最上層」是一整層，裡面誰最後被帶到前面誰就在上面。別的置頂視窗（Teams 會議小視窗、
畫中畫影片、設成置頂的播放器、工作列）一旦被帶到前面，就壓在字幕上；之後使用者點回一般程式，它還是壓著。

需求：Alt+Tab 切到別的視窗、PotPlayer 從視窗切到全螢幕（播放中的全螢幕會設成置頂）後，
字幕被蓋住，要再 Alt+Tab 才叫得回來。

做法（事件驅動，不輪詢，U11）：
- SetWinEventHook 收「前景視窗換了」：換到別的程式的視窗（置頂的也算：全螢幕播放器）就把字幕放回最上層的最上面
  （SWP_NOACTIVATE，不搶焦點），0.4 秒後再補一次（Teams 小視窗、播放器常在切換後才把自己設成置頂）。
- 同時只對「目前前景的那個程式」收視窗位置／大小變化（EVENT_OBJECT_LOCATIONCHANGE 限定該行程）：前景視窗不換、
  原地切成全螢幕（PotPlayer 按 Enter）時，它跑到字幕上面就放回去。只看頂層視窗，0.15 秒內合併成一次。
- v3.24.1：Windows 偶爾不送「前景視窗換了」（實機 PotPlayer：切到別的視窗再切回來，五次約一次），之後播放器原地切
  全螢幕就沒人發現。多收兩種訊號，收到就看現在的前景是不是還是記得的那個，不是就補做：
  - 「鍵盤焦點換了」（EVENT_OBJECT_FOCUS）。
  - 殼層通知（RegisterShellHookWindow，工作列用的同一套）：「視窗啟用」連前景、焦點事件都沒送的切換也會通知
    （實測：從字幕視窗切到 PotPlayer）；「進入全螢幕」（0x35）直接把字幕放回上面。通知送到一個看不到的小視窗。
- v3.24.1：播放器事後又把自己放到最上面（全螢幕幾秒後、Alt+Tab 切回後；前景沒換、大小沒變，上面的事件都不會來）：
  收「頂層視窗的上下順序變了」（桌面視窗的 EVENT_OBJECT_REORDER），0.15 秒內合併成一次，前景視窗在字幕上面才放回去。
  自己放回去也會引發這個事件，但那時前景已經不在上面，不會來回搶。
- v3.25：放回最上面時，自己程式裡原本在字幕上面的置頂視窗（下拉清單、選單）照原來的順序放回字幕上面。
  清單是沒有擁有者的獨立置頂視窗，0.4 秒後的補做剛好落在清單開著時，字幕會蓋住自己的清單（螢幕沒鎖跑測試發現，#48）。
- 不跟系統畫面搶：工作列、開始功能表、Alt+Tab 切換畫面、通知、右鍵選單、剪取工具／螢幕截圖畫面；自己程式的視窗也不動。
- v3.38.1（#64，3.37：PotPlayer 切全螢幕後字幕浮不上來，切一般模式再切回電影模式就好）：
  - 每個事件順便看自己的置頂標記（WS_EX_TOPMOST）還在不在；不在就照切模式的方式整套補回（Qt 的旗標＋SetWindowPos），
    記次數（flag_restores）。切模式會好＝切模式會重設置頂，所以這是最直接的補法。
  - 不只看前景視窗：別的程式、看得到、蓋住字幕一半以上的視窗在字幕上面也放回去（播放器的全螢幕視窗不一定是前景那個）。
    COVER_REASSERT_WINDOW_S 秒內最多 COVER_REASSERT_MAX 次，對方一直把自己放上來時不來回搶；只蓋到一小角的置頂小視窗不算。
  - Alt+Tab 叫回字幕視窗自己（前景＝字幕）：放到最上面。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import logging
import time
from typing import Callable, Optional

_log = logging.getLogger("tlt.topmost")

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_OBJECT_REORDER = 0x8004
EVENT_OBJECT_FOCUS = 0x8005
EVENT_OBJECT_LOCATIONCHANGE = 0x800B
WINEVENT_OUTOFCONTEXT = 0x0000
OBJID_WINDOW = 0
OBJID_CLIENT = -4
GW_HWNDPREV = 3
LOCATION_DEBOUNCE_MS = 150
COVER_MIN_SHARE = 0.5  # v3.38.1：蓋住字幕面積的一半以上才算「被蓋住」
COVER_REASSERT_MAX = 3  # v3.38.1：別的視窗一直把自己放上來時，這段時間內最多放回幾次
COVER_REASSERT_WINDOW_S = 2.0
DWMWA_CLOAKED = 14
# 系統畫面：使用者正在用它們時不把字幕蓋上去
SYSTEM_CLASSES = frozenset({
    "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland",
    "XamlExplorerHostIslandWindow", "MultitaskingViewFrame", "TaskSwitcherWnd", "TaskSwitcherOverlayWnd",
    "ForegroundStaging", "Windows.UI.Core.CoreWindow", "#32768", "tooltips_class32", "LockScreenControllerProxyWindow",
})
CAPTURE_EXES = frozenset({"snippingtool.exe", "screenclippinghost.exe", "screensketch.exe", "magnify.exe", "osk.exe"})
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
GA_ROOT = 2
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
HWND_TOPMOST = wt.HWND(-1)
RECHECK_MS = 400
OWN_ABOVE_MAX_STEPS = 200
HSHELL_WINDOWACTIVATED = 4
HSHELL_HIGHBIT = 0x8000  # 全螢幕程式被啟用時 WINDOWACTIVATED 會帶這個（RUDEAPPACTIVATED）
HSHELL_FULLSCREENENTER = 0x35  # 沒寫在文件裡；Windows 11 實測：視窗切成全螢幕時送
GWLP_WNDPROC = -4
WS_POPUP = 0x80000000
WS_EX_TOOLWINDOW = 0x00000080

if sys.platform == "win32":
    _u = ctypes.windll.user32
    _WINEVENTPROC = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)
    _u.SetWinEventHook.restype = wt.HANDLE
    _u.SetWinEventHook.argtypes = [wt.DWORD, wt.DWORD, wt.HMODULE, _WINEVENTPROC, wt.DWORD, wt.DWORD, wt.DWORD]
    _u.UnhookWinEvent.argtypes = [wt.HANDLE]
    _u.GetAncestor.restype = wt.HWND
    _u.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    _u.GetForegroundWindow.restype = wt.HWND
    _u.GetDesktopWindow.restype = wt.HWND
    _u.GetWindow.restype = wt.HWND
    _u.GetWindow.argtypes = [wt.HWND, wt.UINT]
    _u.CreateWindowExW.restype = wt.HWND
    _u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, wt.HWND, wt.HANDLE, wt.HANDLE, ctypes.c_void_p]
    _u.DestroyWindow.argtypes = [wt.HWND]
    _u.RegisterWindowMessageW.restype = wt.UINT
    _u.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
    _u.RegisterShellHookWindow.argtypes = [wt.HWND]
    _u.DeregisterShellHookWindow.argtypes = [wt.HWND]
    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    # 自己的函式原型：不動別的模組對同名 API 設的參數型別
    _set_wndproc = ctypes.WINFUNCTYPE(ctypes.c_void_p, wt.HWND, ctypes.c_int, ctypes.c_void_p)(("SetWindowLongPtrW", _u))
    _call_wndproc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)(
        ("CallWindowProcW", _u))
    try:
        _dwm = ctypes.windll.dwmapi
    except OSError:  # pragma: no cover
        _dwm = None
    _k = ctypes.windll.kernel32
    _k.OpenProcess.restype = wt.HANDLE
    _k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _k.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    _k.CloseHandle.argtypes = [wt.HANDLE]
else:  # pragma: no cover
    _u = None
    _WINEVENTPROC = None


def _pid_of(hwnd: int) -> int:
    pid = wt.DWORD(0)
    _u.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
    return int(pid.value)


def is_topmost(hwnd: int) -> bool:
    return bool(_u and hwnd and _u.GetWindowLongPtrW(wt.HWND(hwnd), GWL_EXSTYLE) & WS_EX_TOPMOST)


def _class_of(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(128)
    _u.GetClassNameW(wt.HWND(hwnd), buf, 128)
    return buf.value


def _exe_of(pid: int) -> str:
    h = _k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        n = wt.DWORD(520)
        if _k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return buf.value.rsplit("\\", 1)[-1].lower()
        return ""
    finally:
        _k.CloseHandle(h)


def root_of(hwnd: int) -> int:
    return int(_u.GetAncestor(wt.HWND(hwnd), GA_ROOT) or hwnd) if hwnd else 0


def should_reassert(fg_hwnd: int, own_pid: Optional[int]) -> bool:
    """前景換成 fg_hwnd 時要不要把字幕放回最上面：別的程式的視窗（置頂的全螢幕播放器也算）要；系統畫面、截圖工具、自己的視窗不要。"""
    if _u is None or not fg_hwnd:
        return False
    root = root_of(fg_hwnd)
    pid = _pid_of(root)
    if own_pid is not None and pid == own_pid:
        return False
    if _class_of(root) in SYSTEM_CLASSES:
        return False
    return _exe_of(pid) not in CAPTURE_EXES


def _rect(hwnd: int):
    r = wt.RECT()
    if not _u.GetWindowRect(wt.HWND(hwnd), ctypes.byref(r)):
        return None
    return r.left, r.top, r.right, r.bottom


def _cloaked(hwnd: int) -> bool:
    """被 DWM 藏起來的視窗（別的虛擬桌面、還沒顯示的 UWP）：IsWindowVisible 是真的，但看不到。"""
    if _dwm is None:
        return False
    v = ctypes.c_int(0)
    try:
        _dwm.DwmGetWindowAttribute(wt.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:  # noqa: BLE001
        return False
    return bool(v.value)


def covering_window(h: int, own_pid: Optional[int], steps: int = OWN_ABOVE_MAX_STEPS) -> int:
    """v3.38.1：在字幕 h 上面、蓋住它一半以上、看得到的別的程式視窗（系統畫面、截圖工具、自己的視窗不算）；沒有回 0。"""
    mine = _rect(h)
    if not mine:
        return 0
    area = max(1, (mine[2] - mine[0]) * (mine[3] - mine[1]))
    p = _u.GetWindow(wt.HWND(h), GW_HWNDPREV)
    for _ in range(steps):
        if not p:
            return 0
        q = int(p)
        p = _u.GetWindow(p, GW_HWNDPREV)
        if not _u.IsWindowVisible(wt.HWND(q)) or _u.IsIconic(wt.HWND(q)) or root_of(q) != q or _cloaked(q):
            continue
        if _u.GetWindowLongPtrW(wt.HWND(q), GWL_EXSTYLE) & WS_EX_TRANSPARENT:
            continue  # 滑鼠穿透的疊加層（錄影、FPS 顯示）：不是使用者在看的畫面
        r = _rect(q)
        if not r:
            continue
        w = min(r[2], mine[2]) - max(r[0], mine[0])
        hh = min(r[3], mine[3]) - max(r[1], mine[1])
        if w <= 0 or hh <= 0 or w * hh < COVER_MIN_SHARE * area:
            continue
        if should_reassert(q, own_pid):
            return q
    return 0


def is_above(a: int, b: int) -> bool:
    """視窗 a 在 b 上面（從 b 往上找；字幕在最上層附近，只走幾步）。"""
    h = _u.GetWindow(wt.HWND(b), GW_HWNDPREV) if b else None
    while h:
        if int(h) == int(a):
            return True
        h = _u.GetWindow(h, GW_HWNDPREV)
    return False


class TopmostGuard:
    """want() 為真且視窗看得到時，前景換到別的程式的一般視窗就把 hwnd() 放回最上層頂端。"""

    def __init__(self, hwnd: Callable[[], int], want: Callable[[], bool],
                 schedule: Callable[[int, Callable[[], None]], None], skip_own_process: bool = True) -> None:
        self._hwnd = hwnd
        self._want = want
        self._schedule = schedule  # QTimer.singleShot（單次，不是輪詢）
        self._own_pid = os.getpid() if skip_own_process else None
        self._hook = None
        self._proc = None
        self._loc_hook = None
        self._loc_proc = None
        self._loc_pid = 0
        self._loc_hwnd = 0
        self._loc_pending = False
        self._focus_hook = None
        self._focus_proc = None
        self._fg_root = 0  # 上次處理過的前景視窗（焦點事件、殼層通知用來發現漏掉的前景事件）
        self._order_hook = None
        self._order_proc = None
        self._desktop = 0
        self._shell_hwnd = 0
        self._shell_proc = None
        self._shell_old = None
        self._shell_msg = 0
        self.reasserts = 0
        self.flag_restores = 0  # v3.38.1：自己的置頂標記被拿掉、補回的次數
        self.cover_reasserts = 0
        self._cover_times: list = []
        self._restore: Optional[Callable[[], None]] = None  # 整套補回置頂（OverlayBridge._reapply_win32_styles）
        self.foreground: Callable[[], int] = lambda: int(_u.GetForegroundWindow() or 0)  # 測試可換

    def start(self) -> bool:
        if _u is None or self._hook:
            return bool(self._hook)
        self._proc = _WINEVENTPROC(self._on_event)  # 留住參考，否則回呼會被回收
        self._hook = _u.SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None, self._proc,
                                        0, 0, WINEVENT_OUTOFCONTEXT)
        self._focus_proc = _WINEVENTPROC(self._on_focus)
        self._focus_hook = _u.SetWinEventHook(EVENT_OBJECT_FOCUS, EVENT_OBJECT_FOCUS, None, self._focus_proc,
                                              0, 0, WINEVENT_OUTOFCONTEXT)
        self._desktop = int(_u.GetDesktopWindow() or 0)
        self._order_proc = _WINEVENTPROC(self._on_reorder)
        self._order_hook = _u.SetWinEventHook(EVENT_OBJECT_REORDER, EVENT_OBJECT_REORDER, None, self._order_proc,
                                              0, 0, WINEVENT_OUTOFCONTEXT)
        self._start_shell()
        return bool(self._hook)

    def _start_shell(self) -> None:
        """看不到的小視窗收殼層通知（要在有訊息迴圈的執行緒呼叫：UI 執行緒）。失敗就只靠事件，不影響其他功能。"""
        try:
            hwnd = _u.CreateWindowExW(WS_EX_TOOLWINDOW, "Static", "TLT topmost guard", WS_POPUP, 0, 0, 0, 0, None, None, None, None)
            if not hwnd:
                return
            self._shell_msg = int(_u.RegisterWindowMessageW("SHELLHOOK"))
            self._shell_proc = _WNDPROC(self._shell_wndproc)
            self._shell_old = _set_wndproc(hwnd, GWLP_WNDPROC, ctypes.cast(self._shell_proc, ctypes.c_void_p).value)
            self._shell_hwnd = int(hwnd)
            _u.RegisterShellHookWindow(wt.HWND(self._shell_hwnd))
        except Exception:
            self._shell_hwnd = 0

    def _stop_shell(self) -> None:
        h, self._shell_hwnd = self._shell_hwnd, 0
        if not h or _u is None:
            return
        try:
            _u.DeregisterShellHookWindow(wt.HWND(h))
            if self._shell_old:
                _set_wndproc(h, GWLP_WNDPROC, self._shell_old)  # 先換回原本的處理函式，再關視窗
            _u.DestroyWindow(wt.HWND(h))
        except Exception:
            pass

    def _shell_wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == self._shell_msg and self._shell_hwnd:
                self._on_shell(int(wparam), int(lparam or 0))
        except Exception:
            pass  # 視窗處理函式裡不能丟例外
        return _call_wndproc(self._shell_old, hwnd, msg, wparam, lparam)

    def _on_shell(self, code: int, hwnd: int) -> None:
        """殼層通知：視窗啟用（前景已經不是記得的那個才處理）、進入全螢幕（一律把字幕放回上面）。"""
        if code == HSHELL_FULLSCREENENTER:
            self._foreground_changed(self.foreground() or hwnd)
        elif code & ~HSHELL_HIGHBIT == HSHELL_WINDOWACTIVATED:
            fg = self.foreground() or hwnd
            if fg and root_of(fg) != self._fg_root:
                self._foreground_changed(fg)

    def stop(self) -> None:
        if self._hook and _u is not None:
            _u.UnhookWinEvent(self._hook)
        self._hook = None
        if self._focus_hook and _u is not None:
            _u.UnhookWinEvent(self._focus_hook)
        self._focus_hook = None
        if self._order_hook and _u is not None:
            _u.UnhookWinEvent(self._order_hook)
        self._order_hook = None
        self._stop_shell()
        self._fg_root = 0
        self._watch_location(0)

    def _on_event(self, _hook, _event, hwnd, _id_obj, _id_child, _thread, _ms) -> None:
        try:
            self._foreground_changed(int(hwnd or 0))
        except Exception:
            pass  # 系統回呼裡不能丟例外

    def _on_focus(self, _hook, _event, _hwnd, _id_obj, _id_child, _thread, _ms) -> None:
        """鍵盤焦點換了：前景已經不是記得的那個視窗＝前景事件漏掉了，補做一次。同一個視窗裡換焦點只比對一下就回去。"""
        try:
            fg = self.foreground()
            if fg and root_of(fg) != self._fg_root:
                self._foreground_changed(fg)
        except Exception:
            pass

    def _foreground_changed(self, fg: int) -> None:
        self._fg_root = root_of(fg)
        self._flag_ok()
        ok = should_reassert(fg, self._own_pid)
        self._watch_location(self._fg_root if ok else 0)
        if ok and self._active():
            self.reassert()
            self._schedule(RECHECK_MS, self._recheck)
        elif self._fg_root and self._fg_root == root_of(self._hwnd()) and self._active():
            self.reassert()  # v3.38.1：Alt+Tab 叫回字幕視窗自己：放到最上面（別的置頂視窗上面）

    def _flag_ok(self) -> bool:
        """v3.38.1（#64）：自己的置頂標記還在不在；被拿掉就照切模式的方式整套補回。"""
        if not self._active():
            return True
        h = self._hwnd()
        if is_topmost(h):
            return True
        self.flag_restores += 1
        _log.info("Topmost flag was removed by another program; restored (%d this run)", self.flag_restores)
        if self._restore is not None:
            try:
                self._restore()
            except Exception:  # noqa: BLE001
                pass
        self.reassert()
        return False

    def _watch_location(self, root: int) -> None:
        """只收目前前景那個程式的視窗位置變化（原地切全螢幕）；前景換了就換掉。"""
        pid = _pid_of(root) if root else 0
        if pid == self._loc_pid and self._loc_hook:
            self._loc_hwnd = root
            return
        if self._loc_hook and _u is not None:
            _u.UnhookWinEvent(self._loc_hook)
        self._loc_hook = None
        self._loc_pid, self._loc_hwnd = pid, root
        if pid and _u is not None:
            if self._loc_proc is None:
                self._loc_proc = _WINEVENTPROC(self._on_location)
            self._loc_hook = _u.SetWinEventHook(EVENT_OBJECT_LOCATIONCHANGE, EVENT_OBJECT_LOCATIONCHANGE, None,
                                                self._loc_proc, pid, 0, WINEVENT_OUTOFCONTEXT)

    def _on_location(self, _hook, _event, hwnd, id_obj, _id_child, _thread, _ms) -> None:
        try:
            if id_obj != OBJID_WINDOW or not hwnd or self._loc_pending:
                return
            h = int(hwnd)
            if h != self._loc_hwnd and root_of(h) != h:
                return  # 只看頂層視窗（子視窗、游標、捲軸不算）
            self._loc_pending = True
            self._schedule(LOCATION_DEBOUNCE_MS, self._location_settled)
        except Exception:
            self._loc_pending = False  # 排程失敗不能卡住之後的事件

    def _on_reorder(self, _hook, _event, hwnd, id_obj, _id_child, _thread, _ms) -> None:
        """頂層視窗的上下順序變了（事件掛在桌面視窗上；各程式自己裡面的子視窗重排不算）→ 合併後看前景有沒有跑到字幕上面。"""
        try:
            if id_obj != OBJID_CLIENT or int(hwnd or 0) != self._desktop or self._loc_pending:
                return
            self._loc_pending = True
            self._schedule(LOCATION_DEBOUNCE_MS, self._location_settled)
        except Exception:
            self._loc_pending = False

    def _location_settled(self) -> None:
        self._loc_pending = False
        if not self._active():
            return
        self._flag_ok()
        fg = self.foreground()
        if should_reassert(fg, self._own_pid) and is_above(root_of(fg), self._hwnd()):
            self.reassert()  # 前景（例如剛切全螢幕的播放器）跑到字幕上面了
            self._schedule(RECHECK_MS, self._recheck)
        elif self._cover_allowed() and covering_window(self._hwnd(), self._own_pid):
            self._cover_times.append(time.monotonic())  # v3.38.1：不是前景的視窗（播放器的全螢幕視窗）蓋住字幕
            self.cover_reasserts += 1
            self.reassert()

    def _cover_allowed(self) -> bool:
        now = time.monotonic()
        self._cover_times = [t for t in self._cover_times if now - t < COVER_REASSERT_WINDOW_S]
        return len(self._cover_times) < COVER_REASSERT_MAX

    def _recheck(self) -> None:
        if not self._active():
            return
        self._flag_ok()
        if should_reassert(self.foreground(), self._own_pid):
            self.reassert()

    def _active(self) -> bool:
        if not self._want():
            return False
        h = self._hwnd()
        return bool(h and _u.IsWindowVisible(wt.HWND(h)) and not _u.IsIconic(wt.HWND(h)))

    def _own_above(self, h: int) -> list:
        """自己程式裡現在在字幕上面、看得到的置頂視窗（下拉清單、選單、置頂的對話框），由下往上。"""
        out: list = []
        if not self._own_pid:
            return out
        p = _u.GetWindow(wt.HWND(h), GW_HWNDPREV)
        for _ in range(OWN_ABOVE_MAX_STEPS):  # 字幕在最上層附近，只走幾步
            if not p:
                break
            if _u.IsWindowVisible(wt.HWND(p)) and is_topmost(int(p)) and _pid_of(int(p)) == self._own_pid:
                out.append(int(p))
            p = _u.GetWindow(wt.HWND(p), GW_HWNDPREV)
        return out

    def reassert(self) -> None:
        h = self._hwnd()
        if h:
            flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
            above = self._own_above(h)
            _u.SetWindowPos(wt.HWND(h), HWND_TOPMOST, 0, 0, 0, 0, flags)
            for p in above:  # 自己的清單／選單照原來的順序放回字幕上面（#48）
                _u.SetWindowPos(wt.HWND(p), HWND_TOPMOST, 0, 0, 0, 0, flags)
            self.reasserts += 1
