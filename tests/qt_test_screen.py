"""測試開的真視窗一律放到「測試用螢幕」（有多台螢幕時選一台副螢幕，不打擾主螢幕）。

用法：不用改測試。`tests/run_all.py` 每次執行先呼叫 `install()`，在 .venv 放一個 .pth 開機檔；之後
  - 從 tests\\ 或 tools\\ 執行的 Python（含 run_all、單獨跑一個測試、測試開的子行程），或
  - 環境變數 TLT_TEST_SCREEN 有值（不是 off）的 Python
一 import PySide6 就裝上兩層：
  (1) Qt 的 Show 事件：每個上層視窗（QWindow／QWidget 的視窗、QML 視窗、對話框）真的出現之前搬到測試用螢幕，
      設成顯示時不搶焦點（Qt 的 _q_showWithoutActivating）；
  (2) Windows 的 WM_WINDOWPOSCHANGING（原生事件過濾）：這個行程的上層視窗之後每一次要移動、改大小、顯示，
      目的地不在測試用螢幕就改成測試用螢幕（保持它在原螢幕可用範圍內的相對位置，放不下就靠左上、縮到螢幕大小）。
      2026-12-16 只有 (1) 時字幕視窗還是跳回主螢幕：TLT 視窗出現之後會自己照設定檔的位置再擺一次（切模式、電影模式長高、
      3.71.1 的螢幕重新對齊），測試設定檔的位置在主螢幕。
offscreen 平台什麼都不做（也不需要）。

TLT_TEST_SCREEN：
  auto（預設）— 「不是主螢幕、直放」的螢幕；沒有 → 不搬，印一行說明
  off — 不搬（照 Qt 原本放的位置）
  \\\\.\\DISPLAY3 之類 — 指定 Windows 裝置名；三個字母（例 DEL）— 指定製造商代碼
不改任何 Windows 顯示設定；只是把測試自己的視窗放到那台。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys

ENV = "TLT_TEST_SCREEN"
PTH_NAME = "tlt_test_screen.pth"
BOOT_NAME = "_tlt_test_screen_boot.py"
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD), ("szDevice", wt.WCHAR * 32)]


class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("DeviceName", wt.WCHAR * 32), ("DeviceString", wt.WCHAR * 128),
                ("StateFlags", wt.DWORD), ("DeviceID", wt.WCHAR * 128), ("DeviceKey", wt.WCHAR * 128)]


def monitors() -> list[dict]:
    """Windows 看到的每台螢幕：裝置名、製造商代碼（EDID 的 PnP ID）、整台與可用範圍（實體像素）、主螢幕、直放。"""
    out: list[dict] = []
    if sys.platform != "win32":
        return out
    u = ctypes.WinDLL("user32", use_last_error=True)
    proto = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)
    u.EnumDisplayMonitors.argtypes = [wt.HDC, ctypes.c_void_p, proto, wt.LPARAM]
    u.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.c_void_p]
    u.EnumDisplayDevicesW.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.c_void_p, wt.DWORD]

    def cb(hmon, _hdc, _rc, _lp):
        mi = _MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        if not u.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return True
        dd = _DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(dd)
        maker = ""
        if u.EnumDisplayDevicesW(mi.szDevice, 0, ctypes.byref(dd), 1):  # EDD_GET_DEVICE_INTERFACE_NAME
            parts = dd.DeviceID.split("#")
            if len(parts) > 1 and len(parts[1]) >= 3:
                maker = parts[1][:3].upper()
        m, w = mi.rcMonitor, mi.rcWork
        out.append({
            "device": mi.szDevice, "maker": maker,
            "rect": (m.left, m.top, m.right - m.left, m.bottom - m.top),
            "work": (w.left, w.top, w.right - w.left, w.bottom - w.top),
            "primary": bool(mi.dwFlags & 1), "portrait": (m.bottom - m.top) > (m.right - m.left),
        })
        return True

    u.EnumDisplayMonitors(None, None, proto(cb), 0)
    return out


def find_target(spec: str | None = None, mons: list[dict] | None = None) -> tuple[dict | None, str]:
    """(要用的螢幕或 None, 說明)。純邏輯，mons 可以給假的。"""
    spec = (os.environ.get(ENV, "auto") if spec is None else spec).strip() or "auto"
    if spec.lower() == "off":
        return None, "TLT_TEST_SCREEN=off：不搬"
    mons = monitors() if mons is None else mons
    if spec.lower() != "auto":
        for m in mons:
            if m["device"].lower() == spec.lower() or m["maker"] == spec.upper():
                return m, f"指定 {spec} → {m['device']}"
        return None, f"找不到指定的螢幕 {spec}：不搬"
    for m in mons:
        if m["portrait"] and not m["primary"]:
            return m, f"直放的副螢幕 {m['device']}"
    return None, "沒有直放的副螢幕：不搬（視窗照原本位置）"


def place(win_rect, from_avail, to_avail, scale: float = 1.0, frame_from=(0, 0), frame_to=(0, 0)):
    """把視窗 (x, y, w, h) 從 from_avail 搬到 to_avail（都是 (x, y, w, h)）：相對位置不變，放不下就靠左上、縮到螢幕大小。
    v3.73：scale = 目的螢幕 DPI ÷ 來源螢幕 DPI（實體像素）。兩台縮放不同時大小與相對位置跟著換算，
    視窗的「邏輯大小」才不變（3.71.1–3.72 沒換算：175 % 主螢幕上 1080 寬的視窗搬到 100 % 的外接螢幕變成 1890 寬）。"""
    x, y, w, h = win_rect
    fx, fy, fw, fh = from_avail
    tx, ty, tw, th = to_avail
    if scale != 1.0:  # 換算的是內容區；外框（標題列、邊框）照各自螢幕的 DPI 另外加（frame_* = 外框多出的寬、高）
        w = round((w - frame_from[0]) * scale) + frame_to[0]
        h = round((h - frame_from[1]) * scale) + frame_to[1]
        x, y = fx + round((x - fx) * scale), fy + round((y - fy) * scale)
    w, h = min(w, tw), min(h, th)
    nx = tx + max(0, min(x - fx, tw - w))
    ny = ty + max(0, min(y - fy, th - h))
    return nx, ny, w, h


# ---------------------------------------------------------------- Qt 端
_STATE: dict = {"target": None, "why": "", "filter": None, "moved": 0}


def _qt_target_screen(QGuiApplication):
    t = _STATE["target"]
    if t is None:
        return None
    screens = QGuiApplication.screens()
    for s in screens:
        if s.name().lower() == t["device"].lower():
            return s
    # 名稱對不上（Qt 版本不同）：用實體像素大小對
    for s in screens:
        g, r = s.geometry(), s.devicePixelRatio()
        if (round(g.width() * r), round(g.height() * r)) == tuple(t["rect"][2:]):
            return s
    return None


def _make_filter():
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtGui import QGuiApplication, QWindow

    skip_types = {Qt.WindowType.Popup, Qt.WindowType.ToolTip, Qt.WindowType.Desktop, Qt.WindowType.SubWindow,
                  Qt.WindowType.ForeignWindow}

    class _ShowOnTestScreen(QObject):
        def eventFilter(self, obj, ev):  # noqa: N802
            try:
                if ev.type() == QEvent.Type.Show and isinstance(obj, QWindow) and obj.parent() is None:
                    if (obj.flags() & Qt.WindowType.WindowType_Mask) not in skip_types:
                        _move(obj, QGuiApplication)
            except Exception:  # noqa: BLE001 — 搬不動也不能讓測試壞掉
                pass
            return False

    return _ShowOnTestScreen()


def _move(win, QGuiApplication) -> None:
    win.setProperty("_q_showWithoutActivating", True)
    target = _qt_target_screen(QGuiApplication)
    if target is None:
        return
    cur = win.screen()
    g = win.geometry()
    if cur is not None and cur.name() == target.name() and target.geometry().intersects(g):
        return
    fa = cur.availableGeometry() if cur is not None else QGuiApplication.primaryScreen().availableGeometry()
    ta = target.availableGeometry()
    nx, ny, nw, nh = place((g.x(), g.y(), g.width(), g.height()), (fa.x(), fa.y(), fa.width(), fa.height()),
                           (ta.x(), ta.y(), ta.width(), ta.height()))
    win.setScreen(target)
    if (nw, nh) != (g.width(), g.height()):
        win.resize(nw, nh)
    win.setPosition(nx, ny)
    _STATE["moved"] += 1
    if cur is not None and abs(cur.devicePixelRatio() - target.devicePixelRatio()) > 0.01:
        # v3.73：Windows 視窗是照原本螢幕（175 %）的縮放算出實體大小建立的，搬到 100 % 的測試用螢幕後 Qt 把那個實體大小
        # 當成邏輯大小（500×300 的 QML 視窗變 883×550）。顯示完成後（一次 0 ms single-shot，不是輪詢）照原本的邏輯大小改回來。
        from PySide6.QtCore import QTimer

        def fix(win=win, want=(nw, nh)):
            try:
                if win.isVisible() and (abs(win.width() - want[0]) > 2 or abs(win.height() - want[1]) > 2):
                    win.resize(*want)
                    _STATE["size_fixed"] = _STATE.get("size_fixed", 0) + 1
            except RuntimeError:  # 視窗已經刪掉
                pass

        QTimer.singleShot(0, fix)


class _WINDOWPOS(ctypes.Structure):
    _fields_ = [("hwnd", wt.HWND), ("hwndInsertAfter", wt.HWND), ("x", ctypes.c_int), ("y", ctypes.c_int),
                ("cx", ctypes.c_int), ("cy", ctypes.c_int), ("flags", wt.UINT)]


WM_WINDOWPOSCHANGING = 0x0046
SWP_NOSIZE, SWP_NOMOVE = 0x0001, 0x0002
SWP_SHOWWINDOW = 0x0040
SWP_NOACTIVATE = 0x0010
WM_ACTIVATE = 0x0006
FOCUS_LOG_ENV = "TLT_FOCUS_LOG"


def present() -> bool:
    """有人在用電腦（run_all 沒鎖螢幕時設 TLT_SIM_INPUT=1）。v3.73：這時真視窗照樣可以開在測試用螢幕，
    但不能搶鍵盤焦點、不能動游標。"""
    return os.environ.get("TLT_SIM_INPUT") == "1"


# 有人在用電腦時，直接用 ctypes 呼叫就會搶焦點、動游標、送真的鍵鼠、拿走全域快捷鍵的 user32 函式 → 換成什麼都不做的替身。
# 值＝替身的回傳值（RegisterHotKey 回 1：程式以為註冊好了，但 Windows 上沒有登記，使用者的 Ctrl+Alt+… 不會被測試拿走）。
BLOCKED_USER32 = {
    "SetForegroundWindow": 1, "SetActiveWindow": 0, "SetFocus": 0, "BringWindowToTop": 1, "SwitchToThisWindow": 0,
    "SetCursorPos": 1, "keybd_event": 0, "mouse_event": 0, "SendInput": 0,
    "RegisterHotKey": 1, "UnregisterHotKey": 1,
}


class _Blocked:
    """user32 函式的替身：可以設 argtypes／restype，呼叫時只記一筆。"""

    def __init__(self, name, ret):
        self.__name__ = name
        self._ret = ret
        self.argtypes = None
        self.restype = None
        self.errcheck = None

    def __call__(self, *a, **k):
        _STATE.setdefault("blocked_calls", {})
        _STATE["blocked_calls"][self.__name__] = _STATE["blocked_calls"].get(self.__name__, 0) + 1
        return self._ret


def _no_input_ctypes() -> None:
    """有人在用電腦：ctypes 的 user32（ctypes.windll.user32、ctypes.WinDLL("user32")、WinDLL("user32.dll")）上
    BLOCKED_USER32 列的函式都換成替身。只在 present() 時，而且在這個行程第一次查這些函式之前（開機檔）就裝上。"""
    if not present():
        return
    import ctypes

    if getattr(ctypes.CDLL, "_tlt_no_input", False):
        return
    orig = ctypes.CDLL.__getitem__

    def getitem(self, name, _orig=orig):
        if isinstance(name, str) and name in BLOCKED_USER32:
            base = os.path.basename(str(getattr(self, "_name", "") or "")).lower()
            if base in ("user32", "user32.dll"):
                return _Blocked(name, BLOCKED_USER32[name])
        return _orig(self, name)

    ctypes.CDLL.__getitem__ = getitem
    ctypes.CDLL._tlt_no_input = True


def note_focus_grab(hwnd) -> None:
    """測試的視窗變成使用中視窗（搶了鍵盤焦點）：記到 TLT_FOCUS_LOG，run_all 把那支測試算失敗。"""
    _STATE["focus_grabs"] = _STATE.get("focus_grabs", 0) + 1
    path = os.environ.get(FOCUS_LOG_ENV, "")
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                buf = ctypes.create_unicode_buffer(128)
                ctypes.WinDLL("user32").GetClassNameW(wt.HWND(int(hwnd or 0)), buf, 128)
                f.write(f"{os.getpid()} {os.path.basename(sys.argv[0] if sys.argv else '')} hwnd={int(hwnd or 0):#x} "
                        f"class={buf.value}\n")
        except OSError:
            pass


def _user32():
    u = _STATE.get("u32")
    if u is None:
        u = ctypes.WinDLL("user32")
        u.GetAncestor.restype = wt.HWND
        u.GetAncestor.argtypes = [wt.HWND, wt.UINT]
        u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
        u.IsIconic.argtypes = [wt.HWND]
        u.MonitorFromRect.restype = wt.HMONITOR
        u.MonitorFromRect.argtypes = [ctypes.POINTER(wt.RECT), wt.DWORD]
        u.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.c_void_p]
        u.IsWindowVisible.argtypes = [wt.HWND]
        u.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
        u.GetDpiForWindow.argtypes = [wt.HWND]
        u.GetDpiForWindow.restype = wt.UINT
        u.AdjustWindowRectExForDpi.argtypes = [ctypes.POINTER(wt.RECT), wt.DWORD, wt.BOOL, wt.DWORD, wt.UINT]
        _STATE["u32"] = u
    return u


def _monitor_dpi(hmon) -> int:
    try:
        sh = _STATE.get("shcore")
        if sh is None:
            sh = ctypes.WinDLL("shcore")
            sh.GetDpiForMonitor.argtypes = [wt.HMONITOR, ctypes.c_int, ctypes.POINTER(wt.UINT), ctypes.POINTER(wt.UINT)]
            _STATE["shcore"] = sh
        x, y = wt.UINT(96), wt.UINT(96)
        if sh.GetDpiForMonitor(hmon, 0, ctypes.byref(x), ctypes.byref(y)) == 0:
            return int(x.value) or 96
    except Exception:  # noqa: BLE001
        pass
    return 96


def _frame_extra(hwnd, dpi) -> tuple:
    """這個視窗的外框（標題列＋邊框，含 Windows 10/11 看不見的拉框區）在某個 DPI 下多出的寬、高。沒外框＝(0, 0)。"""
    u = _user32()
    try:
        style = u.GetWindowLongW(hwnd, -16) & 0xFFFFFFFF
        ex = u.GetWindowLongW(hwnd, -20) & 0xFFFFFFFF
        rc = wt.RECT(0, 0, 0, 0)
        if u.AdjustWindowRectExForDpi(ctypes.byref(rc), style, False, ex, int(dpi)):
            return rc.right - rc.left, rc.bottom - rc.top
    except Exception:  # noqa: BLE001
        pass
    return 0, 0


def _target_dpi(target) -> int:
    if "dpi" not in target:
        u = _user32()
        l, t, w, h = target["rect"]
        rc = wt.RECT(l + w // 2, t + h // 2, l + w // 2 + 1, t + h // 2 + 1)
        target["dpi"] = _monitor_dpi(u.MonitorFromRect(ctypes.byref(rc), 2))
    return target["dpi"]


def redirect_windowpos(hwnd, wp, target) -> bool:
    """WM_WINDOWPOSCHANGING：目的地不在測試用螢幕就改到測試用螢幕。target = find_target() 的結果（這個行程看到的實體像素）。
    回傳有沒有改。"""
    if target is None or not hwnd:
        return False
    u = _user32()
    if u.GetAncestor(hwnd, 2) != hwnd:  # GA_ROOT：子視窗不管
        return False
    if u.IsIconic(hwnd) or wp.x <= -30000 or wp.y <= -30000:  # 縮小中
        return False
    if not u.IsWindowVisible(hwnd) and not (wp.flags & SWP_SHOWWINDOW):
        # v3.73：看不見的上層視窗不管——Qt／程式自己的隱藏訊息視窗（系統匣、殼層通知）搬過去會收到 Qt 不認得的
        # DPI 訊息（「No Qt Window found for event 0x2e4」）；要顯示的視窗 Show 之前已經由 Qt 搬好
        return False
    cur = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(cur))
    x, y = (cur.left, cur.top) if wp.flags & SWP_NOMOVE else (wp.x, wp.y)
    w, h = (cur.right - cur.left, cur.bottom - cur.top) if wp.flags & SWP_NOSIZE else (wp.cx, wp.cy)
    if w <= 0 or h <= 0:
        return False
    rc = wt.RECT(x, y, x + w, y + h)
    hmon = u.MonitorFromRect(ctypes.byref(rc), 2)  # MONITOR_DEFAULTTONEAREST
    mi = _MONITORINFOEXW()
    mi.cbSize = ctypes.sizeof(mi)
    if not u.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return False
    tdpi = _target_dpi(target)
    if mi.szDevice.lower() == target["device"].lower():
        return False
    src = (mi.rcWork.left, mi.rcWork.top, mi.rcWork.right - mi.rcWork.left, mi.rcWork.bottom - mi.rcWork.top)
    # v3.73：這裡攔到的幾乎都是 Qt 自己 setGeometry 的 SetWindowPos（大小是 Qt 照來源螢幕縮放算好的實體像素），
    # Qt 在 setGeometry 中收到 WM_DPICHANGED 不會再改大小 → 要在這裡換算成目的螢幕的縮放
    sdpi = max(1, _monitor_dpi(hmon))
    scale = tdpi / sdpi
    # Qt 給的外框是照視窗「現在」的 DPI 算的（已經在測試用螢幕上＝96 的外框），內容區才是照目的螢幕的縮放
    wdpi = int(u.GetDpiForWindow(hwnd) or sdpi)
    fr = (_frame_extra(hwnd, wdpi), _frame_extra(hwnd, tdpi)) if scale != 1.0 else ((0, 0), (0, 0))
    nx, ny, nw, nh = place((x, y, w, h), src, target["work"], scale, *fr)
    wp.x, wp.y = nx, ny
    wp.flags &= ~SWP_NOMOVE
    if (nw, nh) != (w, h):
        wp.cx, wp.cy = nw, nh
        wp.flags &= ~SWP_NOSIZE
    _STATE["redirected"] = _STATE.get("redirected", 0) + 1
    return True


def _make_native_filter():
    from PySide6.QtCore import QAbstractNativeEventFilter

    class _KeepOnTestScreen(QAbstractNativeEventFilter):
        def nativeEventFilter(self, eventType, message):  # noqa: N802
            try:
                if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                    msg = wt.MSG.from_address(int(message))
                    if msg.message == WM_WINDOWPOSCHANGING and msg.lParam:
                        wp = _WINDOWPOS.from_address(int(msg.lParam))
                        redirect_windowpos(msg.hWnd, wp, _STATE["target"])
                        if present() and _user32().GetAncestor(msg.hWnd, 2) == msg.hWnd:
                            wp.flags |= SWP_NOACTIVATE  # 有人在用電腦：移動、顯示都不搶焦點
                    elif msg.message == WM_ACTIVATE and present() and (int(msg.wParam) & 0xFFFF) in (1, 2):
                        if _user32().GetAncestor(msg.hWnd, 2) == msg.hWnd:
                            note_focus_grab(msg.hWnd)
            except Exception:  # noqa: BLE001 — 搬不動也不能讓測試壞掉
                pass
            return False, 0

    return _KeepOnTestScreen()


def attach(app) -> None:
    """裝到已經建立的 QGuiApplication（offscreen 不裝）。"""
    if _STATE["filter"] is not None or app is None:
        return
    try:
        if app.platformName() in ("offscreen", "minimal"):
            return
    except Exception:  # noqa: BLE001
        return
    if _STATE["target"] is None and not _STATE["why"]:
        _STATE["target"], _STATE["why"] = find_target()
    f = _make_filter()
    _STATE["filter"] = f
    app.installEventFilter(f)
    nf = _make_native_filter()
    _STATE["native_filter"] = nf
    app.installNativeEventFilter(nf)


def _no_focus_patches(mod) -> None:
    """有人在用電腦：測試（含程式本身）呼叫的 activateWindow／requestActivate／QCursor.setPos 什麼都不做。"""
    if not present():
        return
    for owner, attr in (("QWidget", "activateWindow"), ("QWindow", "requestActivate"), ("QCursor", "setPos")):
        cls = getattr(mod, owner, None)
        if cls is None or getattr(cls, "_tlt_no_" + attr, False):
            continue
        try:
            if attr == "setPos":
                setattr(cls, attr, staticmethod(lambda *a, **k: None))
            else:
                setattr(cls, attr, lambda self, *a, **k: None)
            setattr(cls, "_tlt_no_" + attr, True)
        except Exception:  # noqa: BLE001
            pass


def _patch_module(mod, cls_name) -> None:
    _no_focus_patches(mod)
    base = getattr(mod, cls_name, None)
    if base is None or getattr(base, "_tlt_test_screen", False):
        return

    class Patched(base):  # type: ignore[misc, valid-type]
        _tlt_test_screen = True

        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            attach(self)

    Patched.__name__ = Patched.__qualname__ = cls_name
    Patched.__module__ = base.__module__
    setattr(mod, cls_name, Patched)


def test_screen():
    """測試要拿來算預期值的螢幕：測試視窗會開在測試用螢幕時就是它，否則主螢幕（v3.73：照主螢幕寫的預期值在測試用螢幕上全錯）。
    要在 QApplication 建好之後呼叫。"""
    from PySide6.QtGui import QGuiApplication

    return _qt_target_screen(QGuiApplication) or QGuiApplication.primaryScreen()


def cursor_to_test_screen():
    """把游標放到測試用螢幕中央，回傳「放回原位」的函式。說明氣泡、沒有父視窗的對話框都照游標在哪一台螢幕決定位置；
    視窗開在測試用螢幕、游標卻留在主螢幕是真人用的時候不會有的組合（v3.73：test_337每次都紅 2 項的原因）。
    只給鎖螢幕才跑的測試用；有人在用電腦時（present()）什麼都不做。"""
    from PySide6.QtGui import QCursor, QGuiApplication

    t = _qt_target_screen(QGuiApplication)
    if present() or t is None:
        return lambda: None
    old = QCursor.pos()
    QCursor.setPos(t.geometry().center())
    return lambda: QCursor.setPos(old)


def _patch_overlay(mod) -> None:
    """v3.73（#95 第二個原因）：TLT 的視窗照設定檔座標建立（測試設定的座標都在主螢幕上），Qt 照主螢幕的縮放（175 %）建好
    Windows 視窗再搬到 100 % 的測試用螢幕：大小差 1.75 倍、搬過去的移動／縮放事件讓程式把那個暫時的大小存回設定
    （verify_v310：HUD 還原成 1080×616 不是 1080×340）。所以在測試行程裡，程式算出來的視窗位置（_clamp_window_to_screens，
    一般／電影模式、還原、螢幕重新對齊都經過它）不在測試用螢幕時，照相對位置換到測試用螢幕（Qt 邏輯座標，大小不變），
    視窗一開始就建在測試用螢幕上，跟以前直接開在主螢幕一樣沒有搬移。"""
    orig = getattr(mod, "_clamp_window_to_screens", None)
    if orig is None or getattr(orig, "_tlt_test_screen", False):
        return

    def clamp(x, y, w, h, *a, _orig=orig, **k):
        rx, ry, rw, rh = _orig(x, y, w, h, *a, **k)
        try:
            from PySide6.QtCore import QRect
            from PySide6.QtGui import QGuiApplication

            tgt = _qt_target_screen(QGuiApplication)
            if tgt is None:
                return rx, ry, rw, rh
            ta = tgt.availableGeometry()
            if ta.contains(QRect(rx, ry, rw, rh)):
                return rx, ry, rw, rh
            src = QGuiApplication.screenAt(QRect(rx, ry, rw, rh).center()) or QGuiApplication.primaryScreen()
            fa = src.availableGeometry()
            nx, ny, nw, nh = place((rx, ry, rw, rh), (fa.x(), fa.y(), fa.width(), fa.height()),
                                   (ta.x(), ta.y(), ta.width(), ta.height()))
            _STATE["clamped"] = _STATE.get("clamped", 0) + 1
            return nx, ny, nw, nh
        except Exception:  # noqa: BLE001
            return rx, ry, rw, rh

    clamp._tlt_test_screen = True
    mod._clamp_window_to_screens = clamp


class _Finder:
    """PySide6.QtGui／QtWidgets 第一次載入時，把 QGuiApplication／QApplication 換成會裝上搬視窗的子類別。不先 import PySide6（不用 Qt 的測試不受影響）。
    app.ui_overlay 載入時把它算視窗位置的函式包一層（_patch_overlay）。"""

    TARGETS = {"PySide6.QtGui": "QGuiApplication", "PySide6.QtWidgets": "QApplication", "app.ui_overlay": _patch_overlay}

    def find_spec(self, name, path=None, target=None):
        if name not in self.TARGETS:
            return None
        for f in sys.meta_path:
            if f is self or not hasattr(f, "find_spec"):
                continue
            spec = f.find_spec(name, path, target)
            if spec is not None and spec.loader is not None:
                loader = spec.loader
                orig = loader.exec_module
                cls_name = self.TARGETS[name]

                def exec_module(module, _orig=orig, _cls=cls_name):
                    _orig(module)
                    if callable(_cls):
                        _cls(module)
                    else:
                        _patch_module(module, _cls)

                try:
                    loader.exec_module = exec_module
                except Exception:  # noqa: BLE001
                    return None
                return spec
        return None

    def find_module(self, *_a):  # 舊介面
        return None



def activate() -> None:
    """裝上 import 攔截（不 import PySide6）。子行程繼承環境變數，所以也會裝。"""
    if any(isinstance(f, _Finder) for f in sys.meta_path):
        return
    os.environ.setdefault(ENV, "auto")
    if os.environ.get(ENV, "").strip().lower() == "off":
        return
    _no_input_ctypes()
    for name, cls in _Finder.TARGETS.items():
        mod = sys.modules.get(name)
        if mod is not None:
            if callable(cls):
                cls(mod)
            else:
                _patch_module(mod, cls)
    sys.meta_path.insert(0, _Finder())


def should_activate(argv0: str, env: dict) -> bool:
    v = env.get(ENV)
    if v is not None:
        return v.strip().lower() != "off"
    try:
        p = os.path.normcase(os.path.abspath(argv0 or ""))
    except Exception:  # noqa: BLE001
        return False
    return any(p.startswith(os.path.normcase(os.path.join(_REPO, d)) + os.sep) for d in ("tests", "tools"))


_BOOT = '''# TLT 測試：從 tests\\\\ tools\\\\ 跑的 Python（或設了 TLT_TEST_SCREEN）把真視窗放到測試用螢幕。由 tests/qt_test_screen.py install() 產生
import os, sys
_repo = {repo!r}
try:
    sys.path.insert(0, os.path.join(_repo, "tests"))
    try:
        import qt_test_screen as _q
    finally:
        sys.path.pop(0)
    if _q.should_activate(sys.argv[0] if sys.argv else "", os.environ):
        _q.activate()
except Exception:
    pass
'''


def install(site_dir: str | None = None) -> str:
    """在這個 Python 的 site-packages 放 .pth＋開機檔（每次覆寫，內容一樣就不動）。回傳 site-packages 路徑。"""
    import site

    if site_dir is None:
        cands = [p for p in site.getsitepackages() if p.lower().endswith("site-packages")]
        site_dir = cands[-1] if cands else site.getsitepackages()[-1]
    boot = os.path.join(site_dir, BOOT_NAME)
    pth = os.path.join(site_dir, PTH_NAME)
    for path, text in ((boot, _BOOT.format(repo=_REPO)), (pth, "import _tlt_test_screen_boot\n")):
        old = None
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                old = fh.read()
        if old != text:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
    return site_dir


if __name__ == "__main__":
    for m in monitors():
        print(m)
    print(find_target())
