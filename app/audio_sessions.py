"""v3.9.0：Windows 音訊工作階段（WASAPI audio session）列舉與事件 — 純 ctypes，不需 comtypes／pycaw。

為什麼需要：「Teams 專屬音訊」用 PROCESS_LOOPBACK「含子行程樹」擷取，但實測 Windows 只含目標的「直接子行程」，
新版 Teams 的通話聲音由更深一層（或樹外，如 ms-teams_modulehost.exe）的行程播放，鎖 ms-teams.exe 根行程
幾乎收不到聲音（2026-12-04 實測 0 / 5981）。改為找出「真正擁有 Teams 播放工作階段的行程」並鎖定它。

- list_render_sessions()：列出所有啟用中播放裝置上的工作階段（pid、狀態、裝置名稱、峰值）。
- select_target_pid()：從工作階段中挑出屬於目標行程樹（或執行檔名稱前綴相符）者，Active 優先、峰值高者優先。
- SessionWatcher：對每個播放裝置註冊 IAudioSessionNotification（新工作階段）、對目標行程的工作階段註冊
  IAudioSessionEvents（狀態變更／中斷），事件經佇列交給呼叫端；裝置增減時（device_watch）重新註冊。完全事件驅動，不輪詢。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Collection, Deque, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import device_watch as dw

_log = logging.getLogger("tlt.audio")

# AudioSessionState
STATE_INACTIVE = 0
STATE_ACTIVE = 1
STATE_EXPIRED = 2
STATE_NAMES = {STATE_INACTIVE: "inactive", STATE_ACTIVE: "active", STATE_EXPIRED: "expired"}

PEAK_EPS = 0.0005  # 峰值大於此值視為「正在出聲」

IID_IAudioSessionManager2 = dw._guid("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
IID_IAudioSessionControl2 = dw._guid("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
IID_IAudioMeterInformation = dw._guid("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
IID_IAudioSessionNotification = dw._guid("{641DD20B-4D41-49CC-ABA3-174B9477BB08}")
IID_IAudioSessionEvents = dw._guid("{24918ACC-64B3-37C1-8CA9-74A66E9957A8}")

_PP = ctypes.POINTER(ctypes.c_void_p)
_HR = ctypes.HRESULT


@dataclass
class SessionInfo:
    pid: int
    state: int
    device: str
    peak: float = 0.0


# ---------------------------------------------------------------------------
# 列舉（呼叫端執行緒須已 CoInitializeEx；list_render_sessions 會自行處理）
# ---------------------------------------------------------------------------


def _render_devices(enum: int) -> List[Tuple[int, str]]:
    """[(IMMDevice 指標, 友善名稱)]；呼叫端負責 release 每個指標。"""
    coll = ctypes.c_void_p()
    dw._vcall(enum, 3, _HR, [ctypes.c_int, wt.DWORD, _PP], dw.FLOW_RENDER, dw.STATE_ACTIVE, ctypes.byref(coll))
    out: List[Tuple[int, str]] = []
    try:
        n = wt.UINT()
        dw._vcall(int(coll.value), 3, _HR, [ctypes.POINTER(wt.UINT)], ctypes.byref(n))
        for i in range(n.value):
            dev = ctypes.c_void_p()
            try:
                dw._vcall(int(coll.value), 4, _HR, [wt.UINT, _PP], i, ctypes.byref(dev))
            except OSError:
                continue
            try:
                name = dw._device_name(int(dev.value))
            except OSError:
                name = ""
            out.append((int(dev.value), name))
    finally:
        dw._release(coll.value)
    return out


def _session_manager(dev: int) -> int:
    """IMMDevice::Activate(IAudioSessionManager2)。"""
    p = ctypes.c_void_p()
    dw._vcall(dev, 3, _HR, [ctypes.POINTER(dw.GUID), wt.DWORD, ctypes.c_void_p, _PP],
              ctypes.byref(IID_IAudioSessionManager2), dw.CLSCTX_ALL, None, ctypes.byref(p))
    return int(p.value)


def _session_controls(mgr: int) -> List[int]:
    """IAudioSessionManager2::GetSessionEnumerator → [IAudioSessionControl]；呼叫端負責 release。"""
    se = ctypes.c_void_p()
    dw._vcall(mgr, 5, _HR, [_PP], ctypes.byref(se))
    out: List[int] = []
    try:
        n = ctypes.c_int()
        dw._vcall(int(se.value), 3, _HR, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(n))
        for i in range(max(0, n.value)):
            ctrl = ctypes.c_void_p()
            try:
                dw._vcall(int(se.value), 4, _HR, [ctypes.c_int, _PP], i, ctypes.byref(ctrl))
            except OSError:
                continue
            if ctrl.value:
                out.append(int(ctrl.value))
    finally:
        dw._release(se.value)
    return out


def _query(ptr: int, iid: dw.GUID) -> int:
    p = ctypes.c_void_p()
    try:
        dw._vcall(ptr, 0, _HR, [ctypes.POINTER(dw.GUID), _PP], ctypes.byref(iid), ctypes.byref(p))
    except OSError:
        return 0
    return int(p.value or 0)


def session_pid(ctrl: int) -> int:
    """IAudioSessionControl → QI IAudioSessionControl2::GetProcessId；系統音效／跨行程工作階段失敗時回 0。"""
    c2 = _query(ctrl, IID_IAudioSessionControl2)
    if not c2:
        return 0
    try:
        pid = wt.DWORD()
        # 多行程工作階段回傳 AUDCLNT_S_NO_SINGLE_PROCESS（成功碼），pid 仍為第一個行程
        dw._vcall(c2, 14, ctypes.c_long, [ctypes.POINTER(wt.DWORD)], ctypes.byref(pid))
        return int(pid.value)
    except OSError:
        return 0
    finally:
        dw._release(c2)


def session_state(ctrl: int) -> int:
    st = ctypes.c_int(STATE_EXPIRED)
    try:
        dw._vcall(ctrl, 3, _HR, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(st))
    except OSError:
        return STATE_EXPIRED
    return int(st.value)


def session_peak(ctrl: int) -> float:
    meter = _query(ctrl, IID_IAudioMeterInformation)
    if not meter:
        return 0.0
    try:
        v = ctypes.c_float()
        dw._vcall(meter, 3, _HR, [ctypes.POINTER(ctypes.c_float)], ctypes.byref(v))
        return float(v.value)
    except OSError:
        return 0.0
    finally:
        dw._release(meter)


def list_render_sessions(with_peak: bool = True) -> List[SessionInfo]:
    """列出所有啟用中播放裝置上的音訊工作階段。任何 COM 失敗只略過該裝置。"""
    co = dw.co_initialize_mta()
    enum = 0
    out: List[SessionInfo] = []
    try:
        enum = dw.create_enumerator()
        for dev, name in _render_devices(enum):
            mgr = 0
            try:
                mgr = _session_manager(dev)
                for ctrl in _session_controls(mgr):
                    try:
                        pid = session_pid(ctrl)
                        out.append(SessionInfo(pid, session_state(ctrl), name, session_peak(ctrl) if with_peak else 0.0))
                    finally:
                        dw._release(ctrl)
            except OSError as exc:
                _log.debug("Audio session enumeration failed on one device: %s", exc)
            finally:
                dw._release(mgr)
                dw._release(dev)
    finally:
        dw._release(enum)
        if co:
            dw.co_uninitialize()
    return out


# ---------------------------------------------------------------------------
# 選擇目標行程
# ---------------------------------------------------------------------------


def _process_map(snapshot: Optional[Sequence[tuple]]) -> Dict[int, Tuple[int, str]]:
    if snapshot is None:
        from .audio_capture import _snapshot_processes  # 延遲匯入：audio_capture 也匯入本模組

        snapshot = _snapshot_processes()
    return {int(p): (int(pp), str(exe)) for p, pp, exe in snapshot}


def parent_chain(pid: int, snapshot: Optional[Sequence[tuple]] = None, max_depth: int = 64) -> List[Tuple[int, str]]:
    """[(pid, exe), (父 pid, exe), …] 往上追到最上層（或 max_depth）。"""
    info = _process_map(snapshot)
    chain: List[Tuple[int, str]] = []
    seen = set()
    cur = int(pid)
    while cur > 0 and cur in info and cur not in seen and len(chain) < max_depth:
        seen.add(cur)
        pp, exe = info[cur]
        chain.append((cur, exe))
        cur = pp
    return chain


def belongs_to_target(pid: int, root_pids: Iterable[int], name_prefix: str = "",
                      snapshot: Optional[Sequence[tuple]] = None) -> bool:
    """pid 是否為 root_pids 之一或其子孫行程，或執行檔名稱以 name_prefix 開頭（例如 ms-teams_modulehost.exe）。"""
    if pid <= 0:
        return False
    roots = {int(r) for r in root_pids if int(r) > 0}
    prefix = (name_prefix or "").lower()
    for p, exe in parent_chain(pid, snapshot):
        if p in roots:
            return True
        if p == pid and prefix and exe.lower().startswith(prefix):
            return True
    return False


# v3.72（#87）：替別的程式出聲的「代工」行程。新版 Teams 的通話聲音是 ms-teams.exe → msedgewebview2.exe →
# msedgewebview2.exe 這個孫行程在放；ms-teams_modulehost.exe 甚至不在 Teams 的行程樹裡（父行程是 svchost）。
# 以前只往上找「同一個執行檔」的上層，聲音永遠算不到 Teams 視窗頭上，開會時講者名稱整個找不到。
HELPER_EXES = ("msedgewebview2.exe",)
NAME_OWNERS = {"ms-teams_modulehost.exe": "ms-teams.exe"}


def owner_pids(pid: int, info: Dict[int, Tuple[int, str]], owner_exes: Iterable[str] = ()) -> List[int]:
    """這個出聲行程的聲音要算給哪些行程：[自己, 同執行檔最上層, 代工的主人…]（不重複，順序固定）。
    info = {pid: (父 pid, exe)}（一次快照建好，呼叫端整輪共用）。
    代工（HELPER_EXES）只有在往上找到的第一個非代工祖先是 owner_exes 之一（會議程式）時才算給它——
    新版 Outlook、小工具等也用 WebView2，它們的提示音不該讓那個視窗被當成在講話；NAME_OWNERS 依名稱對到主程式。"""
    pid = int(pid)
    out: List[int] = [pid]
    if pid <= 0 or pid not in info:
        return out
    owners = {e.lower() for e in owner_exes}
    exe = info[pid][1].lower()
    cur, seen = pid, {pid}
    while True:  # 同一個執行檔往上（Chrome 分頁 → Chrome 主行程），跟 find_root_pid_for_pid 一樣
        pp = info[cur][0]
        if pp <= 0 or pp in seen or pp not in info or info[pp][1].lower() != exe:
            break
        seen.add(pp)
        cur = pp
    if cur not in out:
        out.append(cur)
    if exe in HELPER_EXES:
        p = cur
        for _ in range(16):
            pp = info[p][0]
            if pp <= 0 or pp in seen or pp not in info:
                break
            seen.add(pp)
            p = pp
            pexe = info[p][1].lower()
            if pexe in HELPER_EXES:
                continue
            if pexe in owners:
                out.append(p)
            break
    owner_name = NAME_OWNERS.get(exe)
    if owner_name and owner_name in owners:
        mains = {p for p, (_pp, e) in info.items() if e.lower() == owner_name}
        for p in sorted(mains):
            if info[p][0] not in mains and p not in out:  # 只算最上層的那個（視窗掛在它身上）
                out.append(p)
    return out


def peaks_from_sessions(sessions: Iterable[Tuple[int, float, int]], snapshot: Sequence[tuple],
                        owner_exes: Iterable[str] = (), min_peak: float = 0.002, silent_score: float = 0.0005) -> Dict[int, float]:
    """v3.72：[(pid, 峰值, 狀態)] → {pid: 分數}。有聲音（≥ min_peak）記峰值，Active 但沒聲音記 silent_score；
    同一份行程快照算所有工作階段（以前每個工作階段各拍一次快照，一次輪詢 50 多次）。"""
    info = {int(p): (int(pp), str(exe)) for p, pp, exe in snapshot}
    owners = list(owner_exes)
    peaks: Dict[int, float] = {}
    for pid, pk, state in sessions:
        pid = int(pid)
        if pid <= 0 or not (pk >= min_peak or state == STATE_ACTIVE):
            continue
        score = float(pk) if pk >= min_peak else silent_score
        for p in owner_pids(pid, info, owners):
            peaks[p] = max(peaks.get(p, 0.0), score)
    return peaks


def select_target_pid(sessions: Iterable[SessionInfo], root_pids: Iterable[int], name_prefix: str = "",
                      snapshot: Optional[Sequence[tuple]] = None, prefer_pid: int = 0) -> int:
    """在屬於目標行程樹的工作階段中挑一個 pid：Active 優先 → 正在出聲 → prefer_pid（剛建立的）→ 峰值高。
    找不到回傳 0（呼叫端改用根行程）。"""
    if snapshot is None:
        from .audio_capture import _snapshot_processes

        snapshot = _snapshot_processes()
    roots = list(root_pids)
    best: Optional[tuple] = None
    best_pid = 0
    for s in sessions:
        if s.pid <= 0 or s.state == STATE_EXPIRED:
            continue
        if not belongs_to_target(s.pid, roots, name_prefix, snapshot):
            continue
        rank = (s.state == STATE_ACTIVE, s.peak > PEAK_EPS, s.pid == prefer_pid, s.peak)
        if best is None or rank > best:
            best, best_pid = rank, s.pid
    return best_pid


# ---------------------------------------------------------------------------
# v4.0.9（#133）：「單獨抓這個程式的聲音」抓不到時，改抓它用的播放裝置，並看工作階段音量決定哪一段是它的聲音
# ---------------------------------------------------------------------------


class SessionMeter:
    """量目標程式（和同一個裝置上別的程式）現在有沒有在出聲。只給一個執行緒用，不開計時器：由音訊框驅動。

    sample(now) → (目標最小, 目標最大, 別人最大)，都只看使用中（Active）的工作階段。
    為什麼要「最小」：Teams 除了播放用的工作階段，還有一個側錄整個裝置的工作階段（消回音用），別的程式一出聲它就跟著動，
    只看最大值會把別人的聲音當成 Teams 在講話。Teams 真的在播時兩個都有音量，所以要全部都有音量才算。"""

    REFRESH_S = 2.0
    SUSPECT_S = 0.3  # 目標有的動有的不動（別人剛開始出聲）→ 提早重新列舉

    def __init__(self, target_pids: Callable[[Collection[int]], Set[int]], own_pid: int = 0) -> None:
        self._target_pids = target_pids
        self._own_pid = int(own_pid)
        self._items: List[Tuple[int, int, bool]] = []  # (ctrl, meter, 是不是目標)
        self._next = 0.0
        self._suspect_next = 0.0
        self._pokes: Deque[float] = deque(maxlen=3)  # 最近幾次因為事件而重新列舉的時間
        self._cost = 0.0  # 上次列舉花了幾秒
        self._poked = False
        self._co = False
        self._co_done = False
        self._co_thread = 0
        self.device = ""  # 目標正在用的播放裝置（友善名稱）；沒有就保留上一個
        self.has_target = False  # 目標現在有使用中的工作階段（沒在通話、程式關了就沒有）

    def poke(self) -> None:
        """SessionWatcher 的事件（目標新建工作階段、開始出聲、裝置增減）：下一框就重新列舉，不等清單到期。
        工作階段很多的電腦列舉一次要零點幾秒、隔好幾秒才再列，只靠到期的話會議開始的頭幾秒會被當成別的程式。任何執行緒都可以叫。"""
        self._poked = True

    def sample(self, now: float, loud: bool = False) -> Tuple[float, float, float]:
        """loud：收到的這一框有聲音。清單上卻沒有任何人在出聲 → 是還沒列到的程式，提早重新列舉。"""
        # 事件來了馬上列舉；事件一直來時，連續三次之後要隔一段（不讓收音執行緒一直在列舉）
        event = self._poked and (len(self._pokes) < 3 or now - self._pokes[0] >= 10.0 * self._cost)
        if now >= self._next or event:
            self._poked = False  # 先清再列舉：列舉途中來的事件留給下一次
            if event:
                self._pokes.append(now)
            self._refresh(now)
        tmin, tmax, other = self._read()
        unsure = tmin <= PEAK_EPS and other <= PEAK_EPS and (tmax > PEAK_EPS or loud)
        if unsure and now >= self._suspect_next:
            self._refresh(now)
            tmin, tmax, other = self._read()
        return tmin, tmax, other

    def _read(self) -> Tuple[float, float, float]:
        lows: List[float] = []
        other = 0.0
        for ctrl, meter, mine in self._items:
            try:
                if session_state(ctrl) != STATE_ACTIVE:
                    continue
                v = ctypes.c_float()
                dw._vcall(meter, 3, _HR, [ctypes.POINTER(ctypes.c_float)], ctypes.byref(v))
            except OSError:
                continue
            if mine:
                lows.append(float(v.value))
            else:
                other = max(other, float(v.value))
        self.has_target = bool(lows)
        return (min(lows), max(lows), other) if lows else (0.0, 0.0, other)

    def _refresh(self, now: float) -> None:
        t0 = time.perf_counter()
        if not self._co_done:
            self._co, self._co_done, self._co_thread = dw.co_initialize_mta(), True, threading.get_ident()
        found: List[Tuple[int, int, bool]] = []
        idle: List[Tuple[int, int, bool]] = []  # 沒有目標的裝置上，別的程式的工作階段
        name = ""
        enum = 0
        try:
            enum = dw.create_enumerator()
            devs = _render_devices(enum)
            devs.sort(key=lambda d: d[1] != self.device)  # 先看上次那個裝置，找到就不用列舉其他裝置
            best = -1.0
            for i, (dev, dev_name) in enumerate(devs):
                if found and dev_name != name and name == self.device:
                    dw._release(dev)
                    continue
                items, peak = self._scan_device(dev)
                dw._release(dev)
                if not any(mine for _c, _m, mine in items):
                    idle.extend(items)
                elif peak > best:
                    self._free(found)
                    found, name, best = items, dev_name, peak
                else:
                    self._free(items)
        except OSError as exc:
            _log.debug("Session meter refresh failed: %s", exc)
        finally:
            dw._release(enum)
        self._free(self._items)
        if found:
            self._free(idle)
        else:
            found = idle  # 目標沒有使用中的工作階段（會議結束、程式關了、還沒進會議）：照樣量別的程式，不能當成「沒有別人」
        self._items = found
        if name:
            self.device = name
        # 有的程式會留下幾百個工作階段，列舉一次就要零點幾秒：花越久，隔越久才再列舉
        cost = time.perf_counter() - t0
        self._next = now + max(self.REFRESH_S, 20.0 * cost)
        self._suspect_next = now + max(self.SUSPECT_S, 10.0 * cost)
        self._cost = cost

    def _scan_device(self, dev: int) -> Tuple[List[Tuple[int, int, bool]], float]:
        """這個裝置上使用中的工作階段，和目標在這裡的最大音量。"""
        mgr = 0
        live: List[Tuple[int, int]] = []
        try:
            mgr = _session_manager(dev)
            for ctrl in _session_controls(mgr):
                try:
                    pid = 0  # 先問狀態：大多數工作階段都沒在用，不必再問是誰的
                    keep = session_state(ctrl) == STATE_ACTIVE
                    if keep:
                        pid = session_pid(ctrl)
                        keep = pid != self._own_pid
                except OSError:
                    keep = False
                if keep:
                    live.append((ctrl, pid))
                else:
                    dw._release(ctrl)
        except OSError as exc:
            _log.debug("Session meter: one device could not be read: %s", exc)
        finally:
            dw._release(mgr)
        targets = self._target_pids({p for _c, p in live if p > 0}) if live else set()
        out: List[Tuple[int, int, bool]] = []
        peak = 0.0
        for ctrl, pid in live:
            meter = _query(ctrl, IID_IAudioMeterInformation)
            if not meter:
                dw._release(ctrl)
                continue
            out.append((ctrl, meter, pid in targets))
            if pid in targets:
                peak = max(peak, session_peak(ctrl))
        return out, peak

    @staticmethod
    def _free(items: Iterable[Tuple[int, int, bool]]) -> None:
        for ctrl, meter, _mine in items:
            dw._release(meter)
            dw._release(ctrl)

    def close(self) -> None:
        self._free(self._items)
        self._items = []
        if self._co and self._co_thread == threading.get_ident():
            dw.co_uninitialize()  # 別的執行緒關的話不做：那個執行緒結束時系統會自己清
        self._co = False


class EndpointGate:
    """整個播放裝置的聲音裡，現在這一段要不要當成目標程式的聲音（純邏輯，時間由外面給）。
    最近沒有別的程式出聲 → 一律放行（一般開會不會被切到字頭）；有別的程式出聲 → 目標也在出聲才放行，停了再留 HOLD_S。
    有聲音、清單上卻沒有任何人在出聲（剛開始播的程式、我們自己念出來的聲音）→ 過了 UNKNOWN_S 就當成別的程式。"""

    HOLD_S = 1.0
    OTHER_RECENT_S = 3.0  # 音樂、影片中間的停頓不算「沒有別人」
    UNKNOWN_S = 0.25  # 音量表和收到的聲音差一點點時間，不要因此切到字頭
    LOUD = 0.003  # 收到的這一框最大值超過這個才算有聲音

    def __init__(self) -> None:
        self._other_until = float("-inf")
        self._open_until = float("-inf")
        self._unknown_since: Optional[float] = None
        self.frames = self.muted = self.muted_partial = self.unknown = 0  # 只有次數，結束時寫一行紀錄

    def update(self, now: float, tmin: float, tmax: float, other: float, loud: bool = False) -> bool:
        if loud and tmax <= PEAK_EPS and other <= PEAK_EPS and now >= self._open_until:
            if self._unknown_since is None:
                self._unknown_since = now
            if now - self._unknown_since >= self.UNKNOWN_S:
                self.unknown += 1
                self._other_until = now + self.OTHER_RECENT_S
        elif loud or tmax > PEAK_EPS or other > PEAK_EPS:
            self._unknown_since = None
        if other > PEAK_EPS:
            self._other_until = now + self.OTHER_RECENT_S
        mixed = now < self._other_until
        if (tmin if mixed else tmax) > PEAK_EPS:
            self._open_until = now + self.HOLD_S
        is_open = not mixed or now < self._open_until
        self.frames += 1
        if not is_open:
            self.muted += 1
            self.muted_partial += tmax > PEAK_EPS  # 目標有的工作階段在動、有的沒有：多半是側錄的那個，也可能誤擋
        return is_open


# ---------------------------------------------------------------------------
# COM 回呼物件（手工 vtable，與 device_watch._NotificationClient 相同作法）
# ---------------------------------------------------------------------------

_QI_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(dw.GUID), _PP)
_REF_T = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
_CREATED_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)
_STR_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p)
_VOL_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_float, wt.BOOL, ctypes.c_void_p)
_CHVOL_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p)
_GROUP_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
_INT_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)

# 已註冊過的回呼物件永遠保留（音訊服務可能在取消註冊後仍有進行中的回呼；物件很小）
_retired: list = []


class _ComObject:
    def __init__(self, iid: dw.GUID, methods: list) -> None:
        def qi(this, riid, ppv):
            try:
                if dw._guid_eq(riid.contents, dw.IID_IUnknown) or dw._guid_eq(riid.contents, iid):
                    ppv[0] = this
                    return dw.S_OK
                ppv[0] = None
            except Exception:
                pass
            return dw.E_NOINTERFACE

        # 生命週期由 Python 端持有（_retired），AddRef／Release 只回傳固定值
        self._cbs = [_QI_T(qi), _REF_T(lambda this: 1), _REF_T(lambda this: 1), *methods]
        self._vtbl = (ctypes.c_void_p * len(self._cbs))(*[ctypes.cast(cb, ctypes.c_void_p) for cb in self._cbs])
        self._obj = ctypes.c_void_p(ctypes.addressof(self._vtbl))
        _retired.append(self)

    @property
    def ptr(self) -> int:
        return ctypes.addressof(self._obj)


def _safe(fn):
    def wrapper(*a):
        try:
            fn(*a)
        except Exception:
            pass
        return dw.S_OK

    return wrapper


def _session_notification(sink: Callable[[tuple], None]) -> _ComObject:
    """IAudioSessionNotification：OnSessionCreated 時 AddRef 新工作階段並丟進佇列（由監看執行緒處理／釋放）。"""

    def created(this, ctrl):
        if ctrl:
            dw._vcall(int(ctrl), 1, ctypes.c_ulong, [])  # AddRef：保留到監看執行緒處理完
            sink(("created", int(ctrl)))

    return _ComObject(IID_IAudioSessionNotification, [_CREATED_T(_safe(created))])


def _session_events(key: int, sink: Callable[[tuple], None]) -> _ComObject:
    """IAudioSessionEvents：只關心 OnStateChanged 與 OnSessionDisconnected。"""
    ok = lambda *a: dw.S_OK  # noqa: E731
    return _ComObject(IID_IAudioSessionEvents, [
        _STR_T(ok),  # OnDisplayNameChanged
        _STR_T(ok),  # OnIconPathChanged
        _VOL_T(ok),  # OnSimpleVolumeChanged
        _CHVOL_T(ok),  # OnChannelVolumeChanged
        _GROUP_T(ok),  # OnGroupingParamChanged
        _INT_T(_safe(lambda this, state: sink(("state", key, int(state))))),
        _INT_T(_safe(lambda this, reason: sink(("disconnected", key, int(reason))))),
    ])


# ---------------------------------------------------------------------------
# SessionWatcher
# ---------------------------------------------------------------------------


class SessionWatcher:
    """在自己的 MTA 執行緒註冊工作階段事件；on_event(kind, pid) 也在該執行緒呼叫。
    kind：ready（註冊完成）、created（目標行程新建工作階段）、active（目標工作階段開始出聲）、inactive（目標工作階段停止出聲）、expired（目標工作階段結束／中斷）、
    devices（播放裝置有增減，已重新註冊）。target_pids(pids) 回傳其中算「目標」的 pid（整批判斷，只取一次行程快照）。"""

    def __init__(self, on_event: Callable[[str, int], None], target_pids: Callable[[Collection[int]], Set[int]],
                 use_device_watch: bool = True) -> None:
        self._on_event = on_event
        self._target_pids = target_pids
        self._use_device_watch = use_device_watch
        self._q: "queue.Queue[Optional[tuple]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._dev_token = 0
        self.available = False
        self._managers: List[int] = []  # 已註冊 OnSessionCreated 的 IAudioSessionManager2
        self._notif: Optional[_ComObject] = None
        self._watched: Dict[int, Tuple[int, int, _ComObject]] = {}  # key -> (ctrl, pid, events)
        self._next_key = 1

    def start(self, wait_ready: float = 0.0) -> bool:
        """啟動監看執行緒（註冊可能要一兩秒，預設不等）；wait_ready > 0 時最多等那麼久並回傳是否可用。"""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="AudioSessionWatch", daemon=True)
            self._thread.start()
        if wait_ready > 0:
            self._ready.wait(wait_ready)
        return self.available

    def wait_ready(self, timeout: float) -> bool:
        return self._ready.wait(timeout)

    def stop(self) -> None:
        self._q.put(None)
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    # ---- 監看執行緒 ----
    def _run(self) -> None:
        co = False
        try:
            co = dw.co_initialize_mta()
            self._notif = _session_notification(self._q.put)
            self._register_all()
            self.available = True
            _log.info("Audio session watcher registered on %d render device(s), watching %d session(s)",
                      len(self._managers), len(self._watched))
            if self._use_device_watch:
                # 播放裝置增減（藍牙耳機接回等）→ 新裝置上的工作階段也要監看
                self._dev_token = dw.get_watcher().subscribe(lambda change: self._q.put(("devices", 0, 0)))
        except Exception as exc:
            _log.warning("Audio session watcher unavailable: %s", exc)
            self.available = False
        finally:
            self._ready.set()
        try:
            if self.available:
                self._emit("ready", 0)  # 註冊完成前已建立的工作階段沒有 OnSessionCreated → 讓呼叫端重新挑選一次
            while self.available:
                item = self._q.get()
                if item is None:
                    break
                try:
                    self._handle(item)
                except Exception as exc:
                    _log.warning("Audio session event failed: %s", exc)
        finally:
            if self._dev_token:
                try:
                    dw.get_watcher().unsubscribe(self._dev_token)
                except Exception:
                    pass
                self._dev_token = 0
            self._unregister_all()
            # 佇列裡還沒處理的新工作階段也要釋放
            while True:
                try:
                    item = self._q.get_nowait()
                except queue.Empty:
                    break
                if item and item[0] == "created":
                    dw._release(item[1])
            if co:
                dw.co_uninitialize()
            self.available = False

    def _emit(self, kind: str, pid: int) -> None:
        try:
            self._on_event(kind, pid)
        except Exception as exc:
            _log.warning("Audio session event handler failed: %s", exc)

    def _handle(self, item: tuple) -> None:
        kind = item[0]
        if kind == "created":
            ctrl = int(item[1])
            pid = session_pid(ctrl)
            if pid > 0 and pid in self._target_pids([pid]):
                self._watch_session(ctrl, pid)  # 取得 ctrl 的參考
                self._emit("created", pid)
            else:
                dw._release(ctrl)
        elif kind == "state":
            ent = self._watched.get(int(item[1]))
            if ent is None:
                return
            if item[2] == STATE_ACTIVE:
                self._emit("active", ent[1])
            elif item[2] == STATE_INACTIVE:
                # 例如通話中短暫的通知音結束：目前鎖定的工作階段變安靜時要能改回仍在通話的工作階段
                self._emit("inactive", ent[1])
            elif item[2] == STATE_EXPIRED:
                self._unwatch(int(item[1]))
                self._emit("expired", ent[1])
        elif kind == "disconnected":
            ent = self._watched.get(int(item[1]))
            if ent is not None:
                self._unwatch(int(item[1]))
                self._emit("expired", ent[1])
        elif kind == "devices":
            self._unregister_all()
            self._register_all()
            self._emit("devices", 0)

    def _watch_session(self, ctrl: int, pid: int) -> None:
        key = self._next_key
        self._next_key += 1
        ev = _session_events(key, self._q.put)
        try:
            dw._vcall(ctrl, 10, _HR, [ctypes.c_void_p], ev.ptr)  # RegisterAudioSessionNotification
        except OSError:
            dw._release(ctrl)
            return
        self._watched[key] = (ctrl, pid, ev)

    def _unwatch(self, key: int) -> None:
        ent = self._watched.pop(key, None)
        if ent is None:
            return
        ctrl, _pid, ev = ent
        try:
            dw._vcall(ctrl, 11, _HR, [ctypes.c_void_p], ev.ptr)  # UnregisterAudioSessionNotification
        except OSError:
            pass
        dw._release(ctrl)

    def _register_all(self) -> None:
        enum = dw.create_enumerator()
        try:
            for dev, _name in _render_devices(enum):
                mgr = 0
                try:
                    mgr = _session_manager(dev)
                    # 文件要求：註冊 OnSessionCreated 前先呼叫一次 GetSessionEnumerator；順便監看既有的目標工作階段
                    ctrls = [(c, session_pid(c)) for c in _session_controls(mgr)]
                    targets = self._target_pids({p for _c, p in ctrls if p > 0})
                    for ctrl, pid in ctrls:
                        if pid in targets and session_state(ctrl) != STATE_EXPIRED:
                            self._watch_session(ctrl, pid)
                        else:
                            dw._release(ctrl)
                    dw._vcall(mgr, 6, _HR, [ctypes.c_void_p], self._notif.ptr)  # RegisterSessionNotification
                    self._managers.append(mgr)
                    mgr = 0
                except OSError as exc:
                    _log.debug("Audio session watcher: register failed on one device: %s", exc)
                finally:
                    dw._release(mgr)
                    dw._release(dev)
        finally:
            dw._release(enum)

    def _unregister_all(self) -> None:
        for key in list(self._watched):
            self._unwatch(key)
        for mgr in self._managers:
            try:
                dw._vcall(mgr, 7, _HR, [ctypes.c_void_p], self._notif.ptr)  # UnregisterSessionNotification
            except OSError:
                pass
            dw._release(mgr)
        self._managers = []
