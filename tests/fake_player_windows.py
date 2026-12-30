"""測試用的「別的程式」（v3.38.1，tests/test_3381.py）：模擬播放器的主視窗、全螢幕視窗與一個小浮窗。

由測試以子行程啟動，從標準輸入收指令、每個指令回一行 "ok"：
  geom main|full|tip x y w h   設定位置大小（不搶焦點）
  show main|full|tip           顯示（不搶焦點）
  hide main|full|tip
  top full|tip                 把自己放到最上層的最上面（SetWindowPos HWND_TOPMOST，不搶焦點；播放器切全螢幕時做的事）
  quit
啟動後先印一行 "hwnd main=<n> full=<n> tip=<n>"。只用 Win32（不載 Qt），開得快。
座標是實體像素（v3.71.1 起這個行程宣告 Per-Monitor V2）。視窗一律在測試用螢幕（tests/qt_test_screen.py）：建立在那台的左上角，顯示前若不在那台就先搬過去（不搶焦點）。
"""
import ctypes
import ctypes.wintypes as wt
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qt_test_screen  # noqa: E402

u = ctypes.windll.user32
try:
    u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # Per-Monitor V2：座標跟 Qt 測試行程的 GetWindowRect 一樣是實體像素
except Exception:  # noqa: BLE001
    pass
k = ctypes.windll.kernel32
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
u.DefWindowProcW.restype = ctypes.c_ssize_t
u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u.CreateWindowExW.restype = wt.HWND
u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, wt.HWND, wt.HANDLE, wt.HANDLE, ctypes.c_void_p]
u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
u.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]


def _proc(hwnd, msg, wp, lp):
    return u.DefWindowProcW(hwnd, msg, wp, lp)


PROC = WNDPROC(_proc)
WS_OVERLAPPEDWINDOW, WS_POPUP = 0x00CF0000, 0x80000000
WS_EX_TOPMOST, WS_EX_TOOLWINDOW = 0x00000008, 0x00000080
SWP = 0x0001 | 0x0002 | 0x0010  # NOSIZE | NOMOVE | NOACTIVATE
WM_APP = 0x8000
u.MonitorFromWindow.restype = wt.HMONITOR
u.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
u.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.c_void_p]
u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
TARGET = qt_test_screen.find_target()[0]  # 測試用螢幕（None = 沒有／關掉）


def _monitor_of(h) -> str:
    mi = qt_test_screen._MONITORINFOEXW()
    mi.cbSize = ctypes.sizeof(mi)
    u.GetMonitorInfoW(u.MonitorFromWindow(h, 2), ctypes.byref(mi))
    return mi.szDevice


def _keep_on_test_screen(h) -> None:
    """顯示前：不在測試用螢幕就搬過去（大小不變、放不下就縮），不搶焦點。"""
    if TARGET is None or _monitor_of(h).lower() == TARGET['device'].lower():
        return
    r = wt.RECT()
    u.GetWindowRect(h, ctypes.byref(r))
    x, y, w, hh = qt_test_screen.place((0, 0, r.right - r.left, r.bottom - r.top), (0, 0, 1, 1), TARGET['work'])
    u.SetWindowPos(h, None, x, y, w, hh, 0x0004 | 0x0010)  # NOZORDER | NOACTIVATE


def main() -> None:
    wc = WNDCLASSW()
    wc.lpfnWndProc = PROC
    wc.hInstance = k.GetModuleHandleW(None)
    wc.lpszClassName = "TltFakePlayer"
    wc.hbrBackground = 2  # COLOR_BACKGROUND + 1
    u.RegisterClassW(ctypes.byref(wc))
    ox, oy = (TARGET['work'][0], TARGET['work'][1]) if TARGET else (0, 0)
    wins = {
        "main": u.CreateWindowExW(0, "TltFakePlayer", "Fake player", WS_OVERLAPPEDWINDOW, ox, oy, 400, 300, None, None, wc.hInstance, None),
        "full": u.CreateWindowExW(WS_EX_TOPMOST, "TltFakePlayer", "Fake fullscreen", WS_POPUP, ox, oy, 400, 300, None, None, wc.hInstance, None),
        "tip": u.CreateWindowExW(WS_EX_TOPMOST | WS_EX_TOOLWINDOW, "TltFakePlayer", "Fake tip", WS_POPUP, ox, oy, 60, 30, None, None, wc.hInstance, None),
    }
    tid = k.GetCurrentThreadId()
    cmds: list = []
    lock = threading.Lock()

    def reader():
        for line in sys.stdin:
            with lock:
                cmds.append(line.split())
            u.PostThreadMessageW(tid, WM_APP, 0, 0)
        with lock:
            cmds.append(["quit"])
        u.PostThreadMessageW(tid, WM_APP, 0, 0)

    print("hwnd " + " ".join(f"{k_}={int(h)}" for k_, h in wins.items()), flush=True)
    threading.Thread(target=reader, daemon=True).start()
    msg = wt.MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_APP:
            with lock:
                todo, cmds[:] = list(cmds), []
            for c in todo:
                if not c:
                    continue
                if c[0] == "quit":
                    return
                h = wins.get(c[1]) if len(c) > 1 else None
                if c[0] == "geom" and h:
                    x, y, w, hh = (int(v) for v in c[2:6])
                    u.SetWindowPos(h, None, x, y, w, hh, 0x0004 | 0x0010)  # NOZORDER | NOACTIVATE
                elif c[0] == "show" and h:
                    _keep_on_test_screen(h)
                    u.ShowWindow(h, 4)  # SW_SHOWNOACTIVATE
                elif c[0] == "hide" and h:
                    u.ShowWindow(h, 0)
                elif c[0] == "top" and h:
                    u.SetWindowPos(h, wt.HWND(-1), 0, 0, 0, 0, SWP)
                if c[0] == "where" and h:  # 測試讀回在哪台螢幕
                    print("ok " + _monitor_of(h), flush=True)
                    continue
                print("ok", flush=True)
            continue
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    main()
