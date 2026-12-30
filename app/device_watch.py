"""Windows 音訊裝置變更事件（IMMNotificationClient，純 ctypes，不需 comtypes）。

用途：藍牙耳機斷線／接回、預設播放或錄音裝置切換時，通知擷取層重新開啟串流。
完全事件驅動：Windows 音訊服務呼叫回呼 → 放進佇列 → 背景執行緒等「安靜 SETTLE_S 秒」
（藍牙重連一次會連發十幾個通知）後合併成一個 DeviceChange 派送給訂閱者。不輪詢。
"""
from __future__ import annotations

import atexit
import ctypes
import ctypes.wintypes as wt
import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

_log = logging.getLogger("tlt.audio")

# EDataFlow / ERole / DEVICE_STATE
FLOW_RENDER = 0
FLOW_CAPTURE = 1
ROLE_CONSOLE = 0
ROLE_MULTIMEDIA = 1
ROLE_COMMUNICATIONS = 2
STATE_ACTIVE = 0x1
STATE_DISABLED = 0x2
STATE_NOTPRESENT = 0x4
STATE_UNPLUGGED = 0x8

SETTLE_S = 0.4  # 最後一個通知後安靜多久才派送
MAX_SETTLE_S = 2.0  # 通知不停湧入時最晚多久一定派送


@dataclass
class DeviceEvent:
    device_id: str
    name: str  # 友善名稱（與 PortAudio WASAPI 裝置名稱相同；查不到時為空字串）
    flow: Optional[int]  # FLOW_RENDER / FLOW_CAPTURE / None（裝置已移除查不到）
    state: int  # DEVICE_STATE_*；查不到時視為 STATE_NOTPRESENT


@dataclass
class DeviceChange:
    """一段安靜期內合併的所有變更。"""

    default_changed: set = field(default_factory=set)  # 預設裝置有變的 flow
    default_name: Dict[int, str] = field(default_factory=dict)  # flow -> 目前預設裝置名稱（沒有則 ""）
    devices: List[DeviceEvent] = field(default_factory=list)  # 狀態改變／新增／移除的裝置
    raw_count: int = 0  # 合併前的原始通知數（測試／診斷用）


# ---------------------------------------------------------------------------
# 最小 COM 工具（ctypes vtable 呼叫）
# ---------------------------------------------------------------------------


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wt.DWORD)]


class PROPVARIANT(ctypes.Structure):
    # x64：vt + 3 個保留 WORD + 16 bytes union
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("r1", ctypes.c_ushort),
        ("r2", ctypes.c_ushort),
        ("r3", ctypes.c_ushort),
        ("val", ctypes.c_void_p),
        ("pad", ctypes.c_void_p),
    ]


_ole32 = ctypes.windll.ole32
_ole32.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, ctypes.c_void_p]
_ole32.CoCreateInstance.restype = ctypes.c_long
_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wt.DWORD]
_ole32.CoInitializeEx.restype = ctypes.c_long
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_ole32.CoTaskMemFree.restype = None
_ole32.PropVariantClear.argtypes = [ctypes.c_void_p]
_ole32.PropVariantClear.restype = ctypes.c_long
_ole32.CLSIDFromString.argtypes = [wt.LPCWSTR, ctypes.c_void_p]
_ole32.CLSIDFromString.restype = ctypes.c_long


def _guid(text: str) -> GUID:
    g = GUID()
    _ole32.CLSIDFromString(text, ctypes.byref(g))
    return g


def _guid_eq(a: GUID, b: GUID) -> bool:
    return bytes(a) == bytes(b)


CLSID_MMDeviceEnumerator = _guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
IID_IMMDeviceEnumerator = _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
IID_IMMNotificationClient = _guid("{7991EEC9-7E89-4D85-8390-6C703CEC60C0}")
IID_IMMEndpoint = _guid("{1BE09788-6894-4089-8586-9A2A6C265AC5}")
IID_IUnknown = _guid("{00000000-0000-0000-C000-000000000046}")
PKEY_Device_FriendlyName = PROPERTYKEY(_guid("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14)

CLSCTX_ALL = 0x17
COINIT_MULTITHREADED = 0x0
VT_LPWSTR = 31
S_OK = 0
E_NOINTERFACE = -2147467262  # 0x80004002


def _vcall(ptr: int, index: int, restype, argtypes: list, *args):
    """呼叫 COM 物件 vtable 第 index 個方法。restype=ctypes.HRESULT 時失敗會丟 OSError。"""
    vtbl = ctypes.cast(ctypes.c_void_p(ptr), ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
    return fn(ptr, *args)


def _release(ptr: Optional[int]) -> None:
    if ptr:
        try:
            _vcall(ptr, 2, ctypes.c_ulong, [])
        except Exception:
            pass


def co_initialize_mta() -> bool:
    """本執行緒加入 MTA；回傳是否需要對應的 CoUninitialize。"""
    return _ole32.CoInitializeEx(None, COINIT_MULTITHREADED) in (0, 1)  # S_OK / S_FALSE


def co_uninitialize() -> None:
    _ole32.CoUninitialize()


def create_enumerator() -> int:
    """建立 IMMDeviceEnumerator（呼叫端執行緒須已 CoInitializeEx）。"""
    p = ctypes.c_void_p()
    hr = _ole32.CoCreateInstance(
        ctypes.byref(CLSID_MMDeviceEnumerator),
        None,
        CLSCTX_ALL,
        ctypes.byref(IID_IMMDeviceEnumerator),
        ctypes.byref(p),
    )
    if hr != S_OK or not p.value:
        raise OSError(f"CoCreateInstance(MMDeviceEnumerator) failed: 0x{hr & 0xFFFFFFFF:08X}")
    return int(p.value)


def release(ptr: Optional[int]) -> None:
    _release(ptr)


def _device_name(dev: int) -> str:
    store = ctypes.c_void_p()
    _vcall(dev, 4, ctypes.HRESULT, [wt.DWORD, ctypes.POINTER(ctypes.c_void_p)], 0, ctypes.byref(store))  # STGM_READ
    try:
        pv = PROPVARIANT()
        _vcall(
            int(store.value),
            5,
            ctypes.HRESULT,
            [ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT)],
            ctypes.byref(PKEY_Device_FriendlyName),
            ctypes.byref(pv),
        )
        try:
            return ctypes.wstring_at(pv.val) if pv.vt == VT_LPWSTR and pv.val else ""
        finally:
            _ole32.PropVariantClear(ctypes.byref(pv))
    finally:
        _release(store.value)


def _device_id(dev: int) -> str:
    pid = ctypes.c_void_p()
    _vcall(dev, 5, ctypes.HRESULT, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(pid))
    try:
        return ctypes.wstring_at(pid.value) if pid.value else ""
    finally:
        _ole32.CoTaskMemFree(pid.value)


def _device_state(dev: int) -> int:
    st = wt.DWORD()
    _vcall(dev, 6, ctypes.HRESULT, [ctypes.POINTER(wt.DWORD)], ctypes.byref(st))
    return int(st.value)


def _device_flow(dev: int) -> Optional[int]:
    ep = ctypes.c_void_p()
    try:
        _vcall(dev, 0, ctypes.HRESULT, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(IID_IMMEndpoint), ctypes.byref(ep))
        flow = ctypes.c_int()
        _vcall(int(ep.value), 3, ctypes.HRESULT, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(flow))
        return int(flow.value)
    except OSError:
        return None
    finally:
        _release(ep.value)


def describe_device(enum: int, device_id: str) -> DeviceEvent:
    dev = ctypes.c_void_p()
    try:
        _vcall(enum, 5, ctypes.HRESULT, [wt.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)], device_id, ctypes.byref(dev))
    except OSError:
        return DeviceEvent(device_id, "", None, STATE_NOTPRESENT)
    try:
        try:
            name = _device_name(int(dev.value))
        except OSError:
            name = ""
        try:
            state = _device_state(int(dev.value))
        except OSError:
            state = STATE_NOTPRESENT
        return DeviceEvent(device_id, name, _device_flow(int(dev.value)), state)
    finally:
        _release(dev.value)


def default_device(enum: int, flow: int, role: int = ROLE_MULTIMEDIA) -> Tuple[str, str]:
    """回傳 (device_id, 友善名稱)；沒有預設裝置時 ("", "")。"""
    dev = ctypes.c_void_p()
    try:
        _vcall(enum, 4, ctypes.HRESULT, [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)], flow, role, ctypes.byref(dev))
    except OSError:
        return "", ""
    try:
        return _device_id(int(dev.value)), _device_name(int(dev.value))
    finally:
        _release(dev.value)


def list_endpoints(enum: int, flow: int, state_mask: int = STATE_ACTIVE) -> List[Tuple[str, str]]:
    """列出 [(device_id, 友善名稱)]。"""
    coll = ctypes.c_void_p()
    _vcall(enum, 3, ctypes.HRESULT, [ctypes.c_int, wt.DWORD, ctypes.POINTER(ctypes.c_void_p)], flow, state_mask, ctypes.byref(coll))
    out: List[Tuple[str, str]] = []
    try:
        n = wt.UINT()
        _vcall(int(coll.value), 3, ctypes.HRESULT, [ctypes.POINTER(wt.UINT)], ctypes.byref(n))
        for i in range(n.value):
            dev = ctypes.c_void_p()
            _vcall(int(coll.value), 4, ctypes.HRESULT, [wt.UINT, ctypes.POINTER(ctypes.c_void_p)], i, ctypes.byref(dev))
            try:
                out.append((_device_id(int(dev.value)), _device_name(int(dev.value))))
            finally:
                _release(dev.value)
    finally:
        _release(coll.value)
    return out


# ---------------------------------------------------------------------------
# IMMNotificationClient 實作
# ---------------------------------------------------------------------------

_HR = ctypes.c_long
_QI_T = ctypes.WINFUNCTYPE(_HR, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
_REF_T = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
_STATE_T = ctypes.WINFUNCTYPE(_HR, ctypes.c_void_p, wt.LPCWSTR, wt.DWORD)
_ID_T = ctypes.WINFUNCTYPE(_HR, ctypes.c_void_p, wt.LPCWSTR)
_DEFAULT_T = ctypes.WINFUNCTYPE(_HR, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, wt.LPCWSTR)
# PROPERTYKEY（20 bytes）在 x64 以指標傳遞
_PROP_T = ctypes.WINFUNCTYPE(_HR, ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p)


class _NotificationClient:
    """以 ctypes 手工組出的 COM 物件；回呼只把原始事件丟進佇列，不在 Windows 音訊服務的執行緒上做任何事。"""

    def __init__(self, sink: Callable[[tuple], None]) -> None:
        self._sink = sink
        self._refs = 1

        def qi(this, riid, ppv):
            try:
                if _guid_eq(riid.contents, IID_IUnknown) or _guid_eq(riid.contents, IID_IMMNotificationClient):
                    ppv[0] = this
                    self._refs += 1
                    return S_OK
                ppv[0] = None
            except Exception:
                pass
            return E_NOINTERFACE

        def add_ref(this):
            self._refs += 1
            return self._refs

        def release(this):
            self._refs = max(1, self._refs - 1)  # 生命週期由 Python 端持有，不在這裡釋放
            return self._refs

        def safe(fn):
            def wrapper(*a):
                try:
                    fn(*a)
                except Exception:
                    pass
                return S_OK

            return wrapper

        self._cbs = [
            _QI_T(qi),
            _REF_T(add_ref),
            _REF_T(release),
            _STATE_T(safe(lambda this, dev_id, state: self._sink(("state", dev_id or "", int(state))))),
            _ID_T(safe(lambda this, dev_id: self._sink(("added", dev_id or "", 0)))),
            _ID_T(safe(lambda this, dev_id: self._sink(("removed", dev_id or "", 0)))),
            _DEFAULT_T(safe(lambda this, flow, role, dev_id: self._sink(("default", dev_id or "", int(flow))))),
            _PROP_T(lambda this, dev_id, key: S_OK),  # 屬性變更（音量等）不關心
        ]
        self._vtbl = (ctypes.c_void_p * len(self._cbs))(*[ctypes.cast(cb, ctypes.c_void_p) for cb in self._cbs])
        self._obj = ctypes.c_void_p(ctypes.addressof(self._vtbl))

    @property
    def ptr(self) -> int:
        return ctypes.addressof(self._obj)


# ---------------------------------------------------------------------------
# DeviceWatcher：單一註冊、多訂閱者
# ---------------------------------------------------------------------------

Resolver = Callable[[List[tuple]], DeviceChange]


class DeviceWatcher:
    """整個行程共用一份（get_watcher()）。use_com=False 供測試直接以 feed() 餵原始事件。"""

    def __init__(self, use_com: bool = True, resolver: Optional[Resolver] = None) -> None:
        self._use_com = use_com
        self._resolver = resolver
        self._q: "queue.Queue[object]" = queue.Queue()
        self._subs: Dict[int, Callable[[DeviceChange], None]] = {}
        self._next_token = 1
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self.available = False
        self.dispatch_count = 0

    # ---- 訂閱 ----
    def subscribe(self, fn: Callable[[DeviceChange], None]) -> int:
        with self._lock:
            token = self._next_token
            self._next_token += 1
            self._subs[token] = fn
            need_start = self._thread is None
            if need_start:
                self._thread = threading.Thread(target=self._run, name="AudioDeviceWatch", daemon=True)
                self._thread.start()
        self._ready.wait(3.0)
        return token

    def unsubscribe(self, token: int) -> None:
        with self._lock:
            self._subs.pop(token, None)

    def feed(self, raw: tuple) -> None:
        """原始事件 ("default"|"state"|"added"|"removed", device_id, flow_or_state)。"""
        self._q.put(raw)

    def shutdown(self) -> None:
        self._q.put(None)
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    # ---- 背景執行緒 ----
    def _run(self) -> None:
        enum = 0
        client: Optional[_NotificationClient] = None
        com_inited = False
        registered = False
        try:
            if self._use_com:
                try:
                    com_inited = co_initialize_mta()
                    enum = create_enumerator()
                    client = _NotificationClient(self.feed)
                    _vcall(enum, 6, ctypes.HRESULT, [ctypes.c_void_p], client.ptr)
                    registered = True
                    self.available = True
                    _log.info("Audio device watcher registered (IMMNotificationClient)")
                except Exception as exc:
                    _log.warning("Audio device watcher unavailable: %s", exc)
                    self.available = False
            else:
                self.available = True
            self._ready.set()
            if self.available:
                self._loop(enum)
        finally:
            self._ready.set()
            if registered and client is not None:
                try:
                    _vcall(enum, 7, ctypes.HRESULT, [ctypes.c_void_p], client.ptr)
                except Exception:
                    pass
            _release(enum)
            if com_inited:
                co_uninitialize()
            self.available = False

    def _loop(self, enum: int) -> None:
        while True:
            first = self._q.get()
            if first is None:
                return
            batch = [first]
            t0 = time.monotonic()
            stop = False
            # 事件驅動的安靜期：每來一個新通知就重新等 SETTLE_S，最長 MAX_SETTLE_S
            while True:
                remain = min(SETTLE_S, MAX_SETTLE_S - (time.monotonic() - t0))
                if remain <= 0:
                    break
                try:
                    item = self._q.get(timeout=remain)
                except queue.Empty:
                    break
                if item is None:
                    stop = True
                    break
                batch.append(item)
            try:
                change = self._resolver(batch) if self._resolver else self._resolve(enum, batch)
            except Exception as exc:
                _log.warning("Audio device change resolve failed: %s", exc)
                change = DeviceChange(default_changed={FLOW_RENDER, FLOW_CAPTURE})
            change.raw_count = len(batch)
            self.dispatch_count += 1
            _log.info(
                "Audio device change (%d notifications): default=%s devices=%s",
                len(batch),
                {k: change.default_name.get(k, "") for k in sorted(change.default_changed)},
                [(d.name, d.flow, d.state) for d in change.devices],
            )
            with self._lock:
                subs = list(self._subs.values())
            for fn in subs:
                try:
                    fn(change)
                except Exception as exc:
                    _log.warning("Audio device change subscriber failed: %s", exc)
            if stop:
                return

    @staticmethod
    def _resolve(enum: int, batch: List[tuple]) -> DeviceChange:
        change = DeviceChange()
        seen: Dict[str, None] = {}
        for kind, dev_id, arg in batch:
            if kind == "default":
                change.default_changed.add(int(arg))
            elif dev_id:
                seen[dev_id] = None
        for flow in change.default_changed:
            change.default_name[flow] = default_device(enum, flow)[1] if enum else ""
        for dev_id in seen:
            change.devices.append(describe_device(enum, dev_id) if enum else DeviceEvent(dev_id, "", None, STATE_NOTPRESENT))
        return change


_watcher: Optional[DeviceWatcher] = None
_watcher_lock = threading.Lock()


def get_watcher() -> DeviceWatcher:
    global _watcher
    with _watcher_lock:
        if _watcher is None:
            _watcher = DeviceWatcher()
            atexit.register(_watcher.shutdown)
        return _watcher
