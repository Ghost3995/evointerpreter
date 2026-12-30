"""v3.45 開會自動開始：偵測 Teams 正在用麥克風（＝在通話或會議裡）→ 自動開始監聽；麥克風放開（會議結束）→ 自動停止。

怎麼知道 Teams 在用麥克風：Windows 自己記在 HKCU\\...\\CapabilityAccessManager\\ConsentStore\\microphone
（工作列的「麥克風使用中」圖示就是看這裡）。每個程式一個機碼，LastUsedTimeStart > 0 且 LastUsedTimeStop == 0 ＝ 正在用。
新版 Teams 是 MSTeams_8wekyb3d8bbwe；舊版 Teams 在 NonPackaged 底下（路徑以 #Teams.exe 結尾）。
在會議裡靜音時 Teams 仍開著麥克風，所以靜音也算在會議裡。

不輪詢（U11）：RegNotifyChangeKeyValue 等登錄變更，一條背景執行緒停在 WaitForMultipleObjects，有變更才醒來重讀。
誤觸（裝置測試、進會議前的預覽畫面）用時間過濾：麥克風連續用了 START_AFTER_S 才開始，放開 STOP_AFTER_S 才停止
（由 OverlayBridge 用一次性計時器到期時再問 AutoMeeting.decide，不是重複計時器）。
只停自己自動開始的那一場；使用者在會議中自己按停止，這場會議就不再自動開始（使用者的操作優先，U1）。
logs 只記狀態，不記視窗標題或會議內容（U15）。
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Callable, Iterable, Optional, Tuple

from .diagnostics import get_logger

_log = get_logger("tlt.meeting_watch")

MIC_STORE = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
TEAMS_PACKAGES = ("MSTeams_8wekyb3d8bbwe",)  # 新版 Teams（市集套件）
TEAMS_EXES = ("teams.exe", "ms-teams.exe")  # 舊版 Teams（NonPackaged 機碼名稱是路徑，\ 換成 #）
START_AFTER_S = 4.0  # 麥克風連續用這麼久才算進了會議（裝置測試、進會議前的預覽常常只有幾秒）
STOP_AFTER_S = 8.0  # 麥克風放開這麼久才算會議結束（換耳機、重新連線時會短暫放開）


def _is_teams_key(name: str, packaged: bool) -> bool:
    low = (name or "").lower()
    if packaged:
        return any(low == p.lower() for p in TEAMS_PACKAGES)
    return any(low.endswith("#" + exe) for exe in TEAMS_EXES)


def teams_mic_in_use(entries: Iterable[Tuple[str, bool, int, int]]) -> bool:
    """entries：(機碼名稱, 是否為套件, LastUsedTimeStart, LastUsedTimeStop)。任何一個 Teams 機碼正在用 → True。"""
    for name, packaged, start, stop in entries:
        if _is_teams_key(name, packaged) and int(start or 0) > 0 and int(stop or 0) == 0:
            return True
    return False


def read_mic_entries(store: str = "") -> list:
    """讀登錄（只讀 Teams 相關的名稱與兩個時間）。讀不到就是空清單。store 空白＝Windows 的麥克風使用紀錄。"""
    import winreg

    out = []

    def times(key) -> Tuple[int, int]:
        vals = []
        for v in ("LastUsedTimeStart", "LastUsedTimeStop"):
            try:
                vals.append(int(winreg.QueryValueEx(key, v)[0]))
            except OSError:
                vals.append(0)
        return vals[0], vals[1]

    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, store or MIC_STORE)
    except OSError:
        return out
    with root:
        for pkg in TEAMS_PACKAGES:
            try:
                with winreg.OpenKey(root, pkg) as k:
                    out.append((pkg, True) + times(k))
            except OSError:
                pass
        try:
            np_key = winreg.OpenKey(root, "NonPackaged")
        except OSError:
            return out
        with np_key:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(np_key, i)
                except OSError:
                    break
                i += 1
                if _is_teams_key(name, False):
                    try:
                        with winreg.OpenKey(np_key, name) as k:
                            out.append((name, False) + times(k))
                    except OSError:
                        pass
    return out


class AutoMeeting:
    """要不要自動開始／停止（純邏輯，時間由外面給，不開計時器）。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.in_use = False
        self.since = clock()
        self.auto_started = False  # 這場是我們自動開始的（只停自己開始的）
        self.user_stopped = False  # 會議中使用者自己按了停止 → 這場會議不再自動開始

    def mic(self, in_use: bool) -> Optional[float]:
        """麥克風狀態有變 → 記下時間；回傳幾秒後要再問 decide（沒變就 None）。"""
        in_use = bool(in_use)
        if in_use == self.in_use:
            return None
        self.in_use = in_use
        self.since = self._clock()
        return START_AFTER_S if in_use else STOP_AFTER_S

    def decide(self, enabled: bool, running: bool, ready: bool) -> str:
        """回傳 "start"、"stop" 或 ""。"""
        held = self._clock() - self.since
        if not self.in_use:
            if held + 1e-6 >= STOP_AFTER_S:
                self.user_stopped = False  # 會議結束：下一場會議又可以自動開始
                if self.auto_started:
                    self.auto_started = False
                    if running:
                        return "stop"
            return ""
        if not enabled or running or not ready or self.user_stopped:
            return ""
        if held + 1e-6 >= START_AFTER_S:
            self.auto_started = True
            return "start"
        return ""

    def note_user_toggle(self, now_running: bool) -> None:
        """使用者自己按開始／停止（不是我們）。"""
        if not now_running and self.in_use:
            self.user_stopped = True
        self.auto_started = False  # 使用者自己的那一場，會議結束也不幫他停


# ---------------------------------------------------------------- 登錄變更通知（背景執行緒，不輪詢）
_advapi = ctypes.WinDLL("advapi32", use_last_error=True)
_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_HKEY_CURRENT_USER = ctypes.c_void_p(0x80000001)
_KEY_NOTIFY = 0x0010
_KEY_READ = 0x20019
_REG_NOTIFY_CHANGE_NAME = 0x1
_REG_NOTIFY_CHANGE_LAST_SET = 0x4
_INFINITE = 0xFFFFFFFF
_WAIT_OBJECT_0 = 0

_advapi.RegOpenKeyExW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
_advapi.RegOpenKeyExW.restype = wintypes.LONG
_advapi.RegNotifyChangeKeyValue.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD, wintypes.HANDLE, wintypes.BOOL]
_advapi.RegNotifyChangeKeyValue.restype = wintypes.LONG
_advapi.RegCloseKey.argtypes = [ctypes.c_void_p]
_kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel.CreateEventW.restype = wintypes.HANDLE
_kernel.SetEvent.argtypes = [wintypes.HANDLE]
_kernel.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel.WaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
_kernel.WaitForMultipleObjects.restype = wintypes.DWORD


class MicWatcher:
    """Teams 用不用麥克風一有變化就呼叫 on_change(in_use)（在背景執行緒呼叫；呼叫端自己轉回 UI 執行緒）。
    read：讀目前狀態的函式（測試換成假的）；store：要監看的登錄路徑（測試用自己的暫存機碼）。"""

    def __init__(self, on_change: Callable[[bool], None], read: Optional[Callable[[], list]] = None,
                 store: str = "") -> None:
        self._on_change = on_change
        self._store = store or MIC_STORE
        self._read = read or (lambda: read_mic_entries(self._store))
        self._thread: Optional[threading.Thread] = None
        self._stop_evt = None
        self._last: Optional[bool] = None
        self.available = False
        self.wakeups = 0  # 測試用：醒來幾次（只有登錄變更才會醒）

    def current(self) -> bool:
        try:
            return teams_mic_in_use(self._read())
        except Exception:  # noqa: BLE001
            return False

    def start(self) -> bool:
        if self._thread is not None:
            return self.available
        self._stop_evt = _kernel.CreateEventW(None, True, False, None)
        ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), name="meeting-mic-watch", daemon=True)
        self._thread.start()
        ready.wait(2.0)
        return self.available

    def stop(self) -> None:
        if self._stop_evt:
            _kernel.SetEvent(self._stop_evt)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._thread = None
        if self._stop_evt:
            _kernel.CloseHandle(self._stop_evt)
            self._stop_evt = None

    def _emit(self) -> None:
        now = self.current()
        if now != self._last:
            self._last = now
            try:
                self._on_change(now)
            except Exception:  # noqa: BLE001
                _log.exception("Meeting mic callback failed")

    def _run(self, ready: threading.Event) -> None:
        hkey = ctypes.c_void_p()
        evt = None
        try:
            rc = _advapi.RegOpenKeyExW(_HKEY_CURRENT_USER, self._store, 0, _KEY_NOTIFY | _KEY_READ, ctypes.byref(hkey))
            if rc != 0:
                _log.info("Meeting auto-start: microphone usage store not available (%s)", rc)
                return
            evt = _kernel.CreateEventW(None, False, False, None)
            handles = (wintypes.HANDLE * 2)(evt, self._stop_evt)
            self.available = True
            ready.set()
            self._emit()  # 開程式時已經在會議裡
            while True:
                rc = _advapi.RegNotifyChangeKeyValue(hkey, True, _REG_NOTIFY_CHANGE_NAME | _REG_NOTIFY_CHANGE_LAST_SET, evt, True)
                if rc != 0:
                    _log.info("Meeting auto-start: change notification failed (%s)", rc)
                    break
                r = _kernel.WaitForMultipleObjects(2, handles, False, _INFINITE)
                if r != _WAIT_OBJECT_0:
                    break
                self.wakeups += 1
                self._emit()
        except Exception:  # noqa: BLE001
            _log.exception("Meeting mic watcher stopped")
        finally:
            ready.set()
            if evt:
                _kernel.CloseHandle(evt)
            if hkey:
                _advapi.RegCloseKey(hkey)
