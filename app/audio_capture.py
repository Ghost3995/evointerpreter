from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import math
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

import numpy as np

from . import audio_sessions, device_watch
from .config import resolve_audio_helper_exe

_log = logging.getLogger("tlt.audio")

TARGET_SAMPLE_RATE = 16000
VAD_FRAME_SAMPLES = 512  # 32ms @ 16kHz (Silero VAD 標準視窗)

TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.wintypes.DWORD),
        ("cntUsage", ctypes.wintypes.DWORD),
        ("th32ProcessID", ctypes.wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.wintypes.DWORD),
        ("cntThreads", ctypes.wintypes.DWORD),
        ("th32ParentProcessID", ctypes.wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


_kernel32 = ctypes.windll.kernel32
_kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.DWORD]
_kernel32.CreateToolhelp32Snapshot.restype = ctypes.wintypes.HANDLE
_kernel32.Process32FirstW.argtypes = [ctypes.wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_kernel32.Process32FirstW.restype = ctypes.wintypes.BOOL
_kernel32.Process32NextW.argtypes = [ctypes.wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_kernel32.Process32NextW.restype = ctypes.wintypes.BOOL
_kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
_kernel32.CloseHandle.restype = ctypes.wintypes.BOOL


@dataclass
class AudioDeviceInfo:
    index: int
    name: str
    sample_rate: int
    channels: int
    is_default: bool = False
    is_loopback: bool = False


def _snapshot_processes() -> List[tuple[int, int, str]]:
    """透過 Win32 Toolhelp32 Snapshot 在數毫秒內列舉行程。"""
    snap = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE or not snap:
        return []
    entries: List[tuple[int, int, str]] = []
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if _kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                entries.append((int(pe.th32ProcessID), int(pe.th32ParentProcessID), pe.szExeFile))
                if not _kernel32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        _kernel32.CloseHandle(snap)
    return entries


def find_target_root_pids(process_name: str = "ms-teams.exe") -> List[int]:
    """找出指定執行檔名稱的最上層 root PID。"""
    target_lower = process_name.lower()
    target_stem = target_lower.removesuffix(".exe")
    matched: dict[int, int] = {}
    for pid, ppid, exe in _snapshot_processes():
        name = exe.lower()
        if name == target_lower or name.removesuffix(".exe") == target_stem:
            matched[pid] = ppid

    if not matched:
        return []

    roots = [pid for pid, ppid in matched.items() if ppid not in matched]
    return sorted(roots if roots else list(matched.keys()))


def find_root_pid_for_pid(pid: int) -> int:
    """從子程序 PID 往上追溯同名應用程式樹的最上層 root PID（例如 Chrome 分頁/音訊行程）。"""
    if pid <= 0:
        return 0
    snap = _snapshot_processes()
    info = {p: (pp, exe) for p, pp, exe in snap}
    if pid not in info:
        return pid
    target_exe = info[pid][1].lower()
    cur = pid
    visited = {pid}
    while cur in info:
        pp, _ = info[cur]
        if pp <= 0 or pp in visited or pp not in info:
            break
        if info[pp][1].lower() != target_exe:
            break
        visited.add(pp)
        cur = pp
    return cur


def _is_pid_alive(pid: int) -> bool:
    for p, _, _ in _snapshot_processes():
        if p == pid:
            return True
    return False


def split_stereo16_frames(buf: bytes) -> tuple[bytes, bytes]:
    """把位元組切成完整的 16-bit 立體聲樣本（4 bytes 一組）與剩下不足一組的尾巴。"""
    usable = len(buf) - len(buf) % 4
    return buf[:usable], buf[usable:]


def resample_to_16k_mono(pcm: np.ndarray, src_rate: int, src_channels: int) -> np.ndarray:
    """將任意取樣率與聲道的 float32 PCM 轉成 16kHz 單聲道 float32。"""
    if pcm.size == 0:
        return np.empty(0, dtype=np.float32)

    if src_channels > 1:
        usable_ch = (len(pcm) // src_channels) * src_channels
        if usable_ch == 0:
            return np.empty(0, dtype=np.float32)
        pcm = pcm[:usable_ch].reshape(-1, src_channels).mean(axis=1)

    if src_rate == TARGET_SAMPLE_RATE:
        return pcm.astype(np.float32, copy=False)

    # Exact integer downsampling for 48kHz (3:1) and 96kHz (6:1, e.g. LDAC headphones)
    if src_rate % TARGET_SAMPLE_RATE == 0:
        factor = src_rate // TARGET_SAMPLE_RATE
        usable = (len(pcm) // factor) * factor
        if usable == 0:
            return np.empty(0, dtype=np.float32)
        return pcm[:usable].reshape(-1, factor).mean(axis=1).astype(np.float32)

    out_len = max(1, int(round(len(pcm) * TARGET_SAMPLE_RATE / src_rate)))
    x_old = np.linspace(0.0, 1.0, num=len(pcm), endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
    return np.interp(x_new, x_old, pcm).astype(np.float32)


def _list_wasapi_devices_with_pa(p) -> tuple[List[AudioDeviceInfo], List[AudioDeviceInfo]]:
    import pyaudiowpatch as pyaudio

    loopbacks: List[AudioDeviceInfo] = []
    inputs: List[AudioDeviceInfo] = []
    wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    default_out_idx = wasapi_info.get("defaultOutputDevice", -1)
    default_in_idx = wasapi_info.get("defaultInputDevice", -1)
    default_out_name = ""
    if default_out_idx >= 0:
        default_out_name = p.get_device_info_by_index(default_out_idx).get("name", "")

    default_lb_idx = -1
    if hasattr(p, "get_default_wasapi_loopback"):
        try:
            dl = p.get_default_wasapi_loopback()
            default_lb_idx = int(dl.get("index", -1))
        except Exception:
            default_lb_idx = -1

    for i in range(p.get_device_count()):
        dev = p.get_device_info_by_index(i)
        if dev.get("hostApi") != wasapi_info["index"]:
            continue
        name = dev.get("name", f"Device {i}")
        rate = int(dev.get("defaultSampleRate", 48000))
        if dev.get("isLoopbackDevice", False):
            is_def = (i == default_lb_idx) if default_lb_idx >= 0 else bool(default_out_name and default_out_name in name)
            loopbacks.append(
                AudioDeviceInfo(
                    index=i,
                    name=name,
                    sample_rate=rate,
                    channels=int(dev.get("maxInputChannels", 2)),
                    is_default=is_def,
                    is_loopback=True,
                )
            )
        elif int(dev.get("maxInputChannels", 0)) > 0:
            inputs.append(
                AudioDeviceInfo(
                    index=i,
                    name=name,
                    sample_rate=rate,
                    channels=int(dev.get("maxInputChannels", 1)),
                    is_default=(i == default_in_idx),
                    is_loopback=False,
                )
            )
    return loopbacks, inputs


def list_wasapi_devices() -> tuple[List[AudioDeviceInfo], List[AudioDeviceInfo]]:
    """回傳 (loopback_devices, input_devices)。"""
    import pyaudiowpatch as pyaudio

    p = _GATE.new_pa(pyaudio)  # 經過 gate：重新列舉時會等這個短暫實例釋放
    try:
        with _GATE.pa_lock:
            return _list_wasapi_devices_with_pa(p)
    finally:
        _GATE.release_pa(p)


class BaseAudioCapture:
    def __init__(
        self,
        on_frame: Callable[[np.ndarray], None],
        on_level: Callable[[float], None],
        on_status: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        self._on_frame = on_frame
        self._on_level = on_level
        self._on_status = on_status
        self._on_error = on_error
        self._stop_event = threading.Event()
        self._buffer = np.empty(0, dtype=np.float32)
        self._last_level_ts = 0.0
        # v3.9.0 A4／A5：中斷到接回的計時。on_recovered(kind, reason, 秒數)、on_outage_long(秒數) 由 pipeline 設定
        self.on_recovered: Optional[Callable[[str, str, float], None]] = None
        self.on_outage_long: Optional[Callable[[float], None]] = None
        self._outage_lock = threading.Lock()
        self._outage: Optional[list] = None  # [kind, reason, t0, 已通知, 要不要通知]

    def start(self) -> None:
        raise NotImplementedError

    # ---- v3.9.0 中斷計時（A4 恢復提示、A5 紀錄）----
    def mark_outage(self, kind: str, reason: str, t0: Optional[float] = None, notify: bool = True) -> None:
        """記錄中斷開始（已在中斷中則保留最早的時間與原因）。"""
        with self._outage_lock:
            if self._outage is None:
                self._outage = [kind, reason, time.monotonic() if t0 is None else t0, False, notify]

    @property
    def in_outage(self) -> bool:
        return self._outage is not None

    def outage_notice_in(self) -> Optional[float]:
        """距離「超過 30 秒接不回」通知還有幾秒；不需要通知時回傳 None。"""
        from .recovery import NOTICE_AFTER_S

        with self._outage_lock:
            o = self._outage
            if o is None or o[3] or not o[4]:
                return None
            return max(0.0, o[2] + NOTICE_AFTER_S - time.monotonic())

    def check_outage_notice(self) -> None:
        """中斷超過 30 秒還沒接回 → 呼叫 on_outage_long 一次（系統匣通知）。"""
        rem = self.outage_notice_in()
        if rem is None or rem > 0.0:
            return
        with self._outage_lock:
            o = self._outage
            if o is None or o[3]:
                return
            o[3] = True
            secs = time.monotonic() - o[2]
        _log.warning("Audio outage not recovered after %.0fs: %s", secs, o[1])
        cb = self.on_outage_long
        if cb is not None and not self._stop_event.is_set():
            try:
                cb(secs)
            except Exception as exc:
                _log.warning("on_outage_long callback failed: %s", exc)

    def finish_outage(self) -> Optional[float]:
        """接回時呼叫：回傳中斷秒數（沒有中斷則 None），並通知 on_recovered（寫恢復紀錄）。"""
        with self._outage_lock:
            o, self._outage = self._outage, None
        if o is None:
            return None
        secs = max(0.0, time.monotonic() - o[2])
        cb = self.on_recovered
        if cb is not None:
            try:
                cb(o[0], o[1], secs)
            except Exception as exc:
                _log.warning("on_recovered callback failed: %s", exc)
        return secs

    def _wait_stop_or_notice(self, wait_s: float) -> None:
        """v3.9.0：等 wait_s 秒（或停止），中斷中最多等到「30 秒接不回」的時間點並通知一次（單次期限，不是輪詢）。"""
        notice_in = self.outage_notice_in()
        if notice_in is not None:
            wait_s = min(wait_s, notice_in)
        self._stop_event.wait(wait_s)
        if not self._stop_event.is_set():
            self.check_outage_notice()

    @staticmethod
    def recovered_text(base: str, secs: float) -> str:
        return f"✅ 已恢復（{int(round(secs))} 秒）｜{base}"

    def stop(self) -> None:
        self._stop_event.set()

    def _push_16k(self, chunk: np.ndarray) -> None:
        if chunk.size == 0:
            return
        if self._buffer.size == 0:
            self._buffer = chunk
        else:
            self._buffer = np.concatenate((self._buffer, chunk))

        while self._buffer.size >= VAD_FRAME_SAMPLES:
            frame = self._buffer[:VAD_FRAME_SAMPLES]
            self._buffer = self._buffer[VAD_FRAME_SAMPLES:]
            now = time.monotonic()
            if now - self._last_level_ts >= 0.08:
                rms = float(np.sqrt(np.mean(frame * frame)))
                level = min(1.0, max(0.0, (20.0 * math.log10(max(rms, 1e-6)) + 55.0) / 50.0))
                self._on_level(level)
                self._last_level_ts = now
            self._on_frame(frame)


class TeamsProcessLoopbackCapture(BaseAudioCapture):
    """透過 Windows PROCESS_LOOPBACK 專屬擷取指定程序（如 Teams 或準心鎖定視窗）之音訊（含子行程）。"""

    def __init__(
        self,
        process_name: str,
        on_frame: Callable[[np.ndarray], None],
        on_level: Callable[[float], None],
        on_status: Callable[[str], None],
        on_error: Callable[[str], None],
        explicit_pid: int = 0,
        display_label: str = "",
    ) -> None:
        super().__init__(on_frame, on_level, on_status, on_error)
        self._process_name = process_name
        self._explicit_pid = int(explicit_pid) if explicit_pid > 0 else 0
        self._display_label = display_label.strip() or ("Teams" if "teams" in process_name.lower() else process_name)
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen[bytes]] = None
        # v3.9.0：鎖定「真正擁有播放工作階段」的行程（新版 Teams 的聲音在 WebView2 孫行程，PROCESS_LOOPBACK
        # 「含子行程樹」只含直接子行程，鎖根行程收不到）；工作階段事件（新建／開始出聲／結束）觸發重新挑選
        self._current_target = 0
        self._retarget_pid = 0
        self._logged_target = 0
        self._sessions_watch: Optional[audio_sessions.SessionWatcher] = None
        # v4.0.9（#133）：Windows 不給這個程式的聲音時改收播放裝置（_run_endpoint）
        self._endpoint: Optional["WasapiPyAudioCapture"] = None
        self._endpoint_factory = WasapiPyAudioCapture  # 測試可換
        self._meter: Optional[audio_sessions.SessionMeter] = None  # 正在用的音量表：工作階段事件來了叫它重新列舉
        self._meter_factory = lambda: audio_sessions.SessionMeter(self._target_pids, own_pid=os.getpid())

    def start(self) -> None:
        helper_exe = resolve_audio_helper_exe()
        if not helper_exe.exists():
            self._on_error(f"找不到音訊擷取元件：{helper_exe}")
            return
        self._helper_exe = helper_exe
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="TeamsProcessAudio", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        super().stop()
        endpoint = self._endpoint
        if endpoint is not None:
            endpoint.stop()
        watch, self._sessions_watch = self._sessions_watch, None
        if watch is not None:
            watch.stop()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=0.35)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=0.35)
                except Exception:
                    pass
        if proc is not None:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)

    # ---- v3.9.0 目標行程挑選（音訊工作階段）----
    def _target_roots(self, snap: List[tuple[int, int, str]]) -> tuple[List[int], str]:
        """(目標根行程, 執行檔名稱前綴)。鎖定視窗模式只認該視窗的行程樹；Teams 模式另外接受 ms-teams* 行程
        （例如不在 ms-teams.exe 樹下的 ms-teams_modulehost.exe）—— 只在根行程本身就是 ms-teams* 時才啟用。"""
        names = {p: e.lower() for p, _pp, e in snap}
        if self._explicit_pid > 0 and self._explicit_pid in names:
            return [find_root_pid_for_pid(self._explicit_pid)], ""
        roots = find_target_root_pids(self._process_name)
        stem = self._process_name.lower().removesuffix(".exe")
        if not stem or not any(names.get(r, "").startswith(stem) for r in roots):
            stem = ""
        return roots, stem

    def _target_pids(self, pids) -> set:
        """SessionWatcher 用：pids 中屬於目標行程樹者（整批只取一次行程快照）。"""
        snap = _snapshot_processes()
        roots, prefix = self._target_roots(snap)
        if not roots:
            return set()
        return {p for p in pids if audio_sessions.belongs_to_target(p, roots, prefix, snap)}

    def _pick_target(self, prefer_pid: int = 0) -> int:
        """擁有目標播放工作階段的行程 PID（Active 優先、峰值高者優先）；沒有工作階段時退回根行程。"""
        snap = _snapshot_processes()
        roots, prefix = self._target_roots(snap)
        if not roots:
            return 0
        try:
            sessions = audio_sessions.list_render_sessions()
        except Exception as exc:
            _log.warning("Audio session enumeration failed: %s", exc)
            sessions = []
        pid = audio_sessions.select_target_pid(sessions, roots, prefix, snapshot=snap, prefer_pid=prefer_pid)
        how = "audio session"
        if pid <= 0:
            pid, how = roots[0], "root process"
        if pid != self._logged_target:
            self._logged_target = pid
            exe = next((e for p, _pp, e in snap if p == pid), "?")
            _log.info("Process audio target: PID %d (%s) via %s", pid, exe, how)
        return pid

    def _on_session_event(self, kind: str, pid: int) -> None:
        """SessionWatcher 執行緒：目標行程樹的工作階段新建／開始出聲／停止出聲／結束、裝置增減 → 重新挑選，
        目標不同就結束目前的 helper，讓 _run 立刻改連新目標（事件驅動，不輪詢）。"""
        meter = self._meter
        if meter is not None and kind in ("created", "active", "devices", "ready"):
            meter.poke()
        if self._stop_event.is_set() or self._proc is None or self._current_target <= 0:
            return  # 尚未連上：_run 下一輪本來就會重新挑選
        # 剛建立／剛開始出聲的工作階段在同條件下優先；其他事件（停止出聲、結束、裝置增減）同條件下保留目前目標，避免來回切換
        new = self._pick_target(prefer_pid=pid if kind in ("created", "active") else self._current_target)
        if new <= 0 or new == self._current_target:
            return
        _log.info("Process audio retarget (%s): PID %d -> %d", kind, self._current_target, new)
        self._retarget_pid = new
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    def _start_session_watch(self) -> None:
        try:
            watch = audio_sessions.SessionWatcher(self._on_session_event, self._target_pids)
            watch.start()  # 在自己的執行緒註冊，不擋住擷取
            self._sessions_watch = watch
            if self._stop_event.is_set():
                self._sessions_watch = None
                watch.stop()
        except Exception as exc:
            _log.warning("Audio session watcher failed to start: %s", exc)

    # ---- v4.0.9（#133）抓不到這個程式的聲音 → 改收它用的播放裝置 ----
    # Windows 的「只抓某個程式的聲音」（PROCESS_LOOPBACK）收不到標成「通訊」的播放串流（AudioCategory_Communications）：
    # 啟動、連線都成功，但資料全是無聲。Teams 會議的聲音就是這一種（2026-12-30 真會議；自己播一段通訊類的聲音也一樣）。
    SILENT_NEED_S = 1.0  # 目標明明在出聲、我們卻整段無聲，累計這麼久才換
    TARGET_LOUD = 0.005  # 目標音量要明顯（不拿快聽不到的底噪當證據）
    METER_EVERY_S = 0.1
    _silent_pids: set = set()  # 這次執行中確認過抓不到的行程：再次鎖定時直接用播放裝置，不必再等

    def _run_endpoint(self, pid: int, device: str) -> None:
        """收 device（目標正在用的播放裝置）整個的聲音；別的程式在出聲、目標沒在出聲的那幾段換成無聲。到 stop() 才回來。"""
        # 工作階段監看留著：不再挑行程，但目標一有新的工作階段就叫音量表重新列舉（_on_session_event）
        gate = audio_sessions.EndpointGate()
        meter = self._meter = self._meter_factory()
        silence = np.zeros(VAD_FRAME_SAMPLES, dtype=np.float32)
        st = {"open": True, "device": device, "seen": time.monotonic(), "gone": False, "locked": ""}

        def on_frame(frame: np.ndarray) -> None:
            # 收音執行緒每一框（32 ms）看一次音量，不另開計時器
            now = time.monotonic()
            loud = float(np.abs(frame).max(initial=0.0)) > gate.LOUD
            st["open"] = gate.update(now, *meter.sample(now, loud), loud)
            if meter.has_target:
                st["seen"] = now
                if st["gone"]:
                    st["gone"] = False
                    self._on_status(st["locked"])
            elif not st["gone"] and st["locked"] and now - st["seen"] >= 6.0:
                st["gone"] = True  # 會議結束、程式關了：不要一直寫「已鎖定」
                self._on_status(f"{self._display_label} 目前無聲音（若改用系統全域音效可切「系統音訊」）")
            dev = meter.device
            if dev and dev != st["device"]:
                st["device"] = dev
                _log.info("Endpoint capture follows the target to another playback device")
                endpoint.prefer_device(dev)
            self._on_frame(frame if st["open"] else silence)

        def on_status(msg: str) -> None:
            if msg.endswith("（即時收音中）"):
                name = endpoint.current_device_name
                shown = f"已鎖定「{self._display_label}」：改收播放裝置「{name}」的聲音（Windows 不讓別的程式單獨擷取它）"
                st["locked"], st["gone"], st["seen"] = shown, False, time.monotonic()
                msg = f"{msg.split('｜', 1)[0]}｜{shown}" if "｜" in msg else shown
            self._on_status(msg)

        endpoint = self._endpoint_factory(
            mode="system_loopback",
            device_index=None,
            on_frame=on_frame,
            on_level=lambda v: self._on_level(v if st["open"] else 0.0),
            on_status=on_status,
            on_error=self._on_error,
            preferred_name=device,
        )
        endpoint.on_recovered = self.on_recovered
        endpoint.on_outage_long = self.on_outage_long
        with self._outage_lock:
            o, self._outage = self._outage, None
        if o is not None:  # 換過去之前還沒接回的中斷：由新的擷取接手計時
            endpoint.mark_outage(o[0], o[1], o[2], notify=o[4])
        _log.info("Process audio of PID %d is silent while it is playing (communications stream); "
                  "capturing its playback device instead", pid)
        self._endpoint = endpoint
        endpoint.start()
        self._stop_event.wait()
        endpoint.stop()
        self._meter = None
        meter.close()
        _log.info("Endpoint capture ended: frames=%d muted=%d muted_while_one_target_session_sounds=%d unidentified=%d",
                  gate.frames, gate.muted, gate.muted_partial, gate.unknown)

    def _run(self) -> None:
        chunk_bytes = 3840  # 48kHz stereo 16-bit PCM, 20ms
        current_pid: Optional[int] = None
        self._start_session_watch()

        while not self._stop_event.is_set():
            target_pid, self._retarget_pid = self._retarget_pid, 0
            if target_pid > 0 and not _is_pid_alive(target_pid):
                target_pid = 0
            if target_pid <= 0:
                target_pid = self._pick_target()

            if target_pid <= 0:
                self._on_status(f"等待 {self._display_label} 啟動中…")
                self._on_level(0.0)
                self._wait_stop_or_notice(1.5)  # v3.9.0：睡眠喚醒／停擺後目標一直沒出現也要準時通知
                continue

            if target_pid in self._silent_pids:
                self._run_endpoint(target_pid, "")
                return
            current_pid = target_pid
            self._current_target = target_pid
            self._on_status(f"正在連接「{self._display_label}」專屬音訊 (PID {target_pid})…")

            creation_flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            try:
                proc = subprocess.Popen(
                    [str(self._helper_exe), "--pid", str(target_pid)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=creation_flags,
                    bufsize=0,
                )
                self._proc = proc
            except Exception as exc:
                self._on_error(f"啟動 Teams 音訊擷取失敗：{exc}")
                self._wait_stop_or_notice(2.0)
                continue

            stderr_lines: list[str] = []
            connected: list[bool] = []

            # 以預設參數綁定本輪的 proc／target_pid：重新連線時舊執行緒不會改讀新行程的 stderr
            def _read_stderr(proc=proc, stderr_lines=stderr_lines, target_pid=target_pid, connected=connected) -> None:
                assert proc.stderr is not None
                for raw_line in iter(proc.stderr.readline, b""):
                    if self._stop_event.is_set():
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    stderr_lines.append(line)
                    if line.startswith("READY"):
                        connected.append(True)
                        base = f"已鎖定「{self._display_label}」音訊 (PID {target_pid})"
                        secs = self.finish_outage()
                        self._on_status(base if secs is None else self.recovered_text(base, secs))
                    elif line.startswith("ERROR"):
                        self._on_error(line)

            threading.Thread(target=_read_stderr, daemon=True).start()

            last_pid_check = time.monotonic()
            last_nonzero_ts = time.monotonic()
            warned_silent = False
            assert proc.stdout is not None
            meter = self._meter = self._meter_factory()
            meter_next = silent_loud_s = 0.0
            go_endpoint = False
            carry = b""  # bufsize=0 時 read() 可能只讀到一部分：湊滿整個立體聲樣本（4 bytes）才處理，左右聲道不錯位
            while not self._stop_event.is_set():
                try:
                    data = proc.stdout.read(chunk_bytes)
                except (OSError, ValueError):
                    break
                if not data:
                    break
                data, carry = split_stereo16_frames(carry + data)
                if not data:
                    continue
                int16_arr = np.frombuffer(data, dtype=np.int16)
                if int16_arr.size and int(np.max(np.abs(int16_arr))) > 8:
                    last_nonzero_ts = time.monotonic()
                    silent_loud_s = 0.0
                    if warned_silent:
                        warned_silent = False
                        self._on_status(f"已鎖定「{self._display_label}」音訊 (PID {target_pid})")

                int16_pcm = int16_arr.astype(np.float32) / 32768.0
                mono_16k = resample_to_16k_mono(int16_pcm, src_rate=48000, src_channels=2)
                self._push_16k(mono_16k)

                now = time.monotonic()
                if now - last_nonzero_ts >= 0.5 and now >= meter_next:
                    # v4.0.9（#133）：收到的是無聲，但目標其實在出聲？（別的程式也在出聲時看最小的，見 SessionMeter）
                    meter_next = now + self.METER_EVERY_S
                    tmin, tmax, other = meter.sample(now)
                    if (tmin if other > audio_sessions.PEAK_EPS else tmax) >= self.TARGET_LOUD:
                        silent_loud_s += self.METER_EVERY_S
                        if silent_loud_s >= self.SILENT_NEED_S:
                            go_endpoint = True
                            break
                if not warned_silent and (now - last_nonzero_ts >= 6.0):
                    warned_silent = True
                    self._on_status(f"{self._display_label} 目前無聲音（若改用系統全域音效可切「系統音訊」）")

                if now - last_pid_check >= 3.0:
                    last_pid_check = now
                    if not _is_pid_alive(current_pid):
                        self._on_status("Teams 行程已重啟，重新連接音訊…")
                        # Teams 可能是使用者自己關掉的：只記錄恢復秒數，不跳「請檢查耳機」通知
                        self.mark_outage("teams_restart", "Teams 行程已重啟", notify=False)
                        break

            try:
                if proc.poll() is None:
                    if proc.stdin:
                        proc.stdin.close()
                    proc.terminate()
                    proc.wait(timeout=1.0)
            except Exception:
                pass
            self._proc = None
            self._current_target = 0
            device = meter.device
            self._meter = None
            meter.close()

            if go_endpoint and not self._stop_event.is_set():
                self._silent_pids.add(target_pid)
                self._run_endpoint(target_pid, device)
                return
            if self._retarget_pid > 0:
                continue  # v3.9.0：工作階段事件要求改鎖新目標 → 立刻重連，不報錯、不等待
            if not self._stop_event.is_set():
                if stderr_lines and stderr_lines[-1].startswith("ERROR"):
                    old = "" if connected else per_app_audio_problem()
                    self._on_error(old or f"Teams 音訊中斷：{stderr_lines[-1]}")
                self._wait_stop_or_notice(1.0)


# 「只抓某個程式的聲音」（PROCESS_LOOPBACK）微軟文件寫的最低組建。更舊的 Windows 10 有的能用、有的不行 → 先試，失敗才講
PER_APP_AUDIO_BUILD = 20348


def windows_build() -> int:
    try:
        return int(sys.getwindowsversion().build)
    except AttributeError:
        return 0


def per_app_audio_problem(build: Optional[int] = None) -> str:
    """v4.0.3（#117）：這版 Windows 可能不支援只抓 Teams 的聲音 → 說清楚該改哪裡；支援的版本回空字串。"""
    b = windows_build() if build is None else build
    if 0 < b < PER_APP_AUDIO_BUILD:
        return f"這台 Windows 的版本較舊（組建 {b}），沒辦法只抓一個程式的聲音。請把音訊來源改成「系統音訊」"
    return ""


def _base_name(name: str) -> str:
    """PortAudio loopback 裝置名稱是「友善名稱 [Loopback]」；去掉後與 Windows 裝置事件的名稱相同。"""
    return name.replace(" [Loopback]", "").strip()


class _PortAudioGate:
    """協調整個行程的 PortAudio 實例。

    PortAudio 只在「第一個」Pa_Initialize 時列舉裝置（參考計數），之後新接上的藍牙耳機或預設裝置變更都看不到。
    要重新列舉，行程內所有 PyAudio 實例都必須先 terminate。雙向對話（系統音訊＋麥克風）與精靈收音測試會同時持有多個實例，
    所以重新開啟前先 request_refresh() 讓所有擷取釋放，wait_ready() 等全部釋放後才建立新實例。
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._live = 0
        self._pending = False
        self._captures: set = set()
        self.refresh_count = 0
        # Pa_Initialize／Pa_Terminate／開關串流都不是執行緒安全的：兩路同時重開曾在 Pa_Initialize 存取違規（實機測試抓到）
        self.pa_lock = threading.RLock()

    def register(self, cap: "WasapiPyAudioCapture") -> None:
        with self._cond:
            self._captures.add(cap)

    def unregister(self, cap: "WasapiPyAudioCapture") -> None:
        with self._cond:
            self._captures.discard(cap)
            self._cond.notify_all()

    def new_pa(self, pa_module):
        with self.pa_lock:
            p = pa_module.PyAudio()
        with self._cond:
            self._live += 1
        return p

    def release_pa(self, p) -> None:
        try:
            with self.pa_lock:
                p.terminate()
        finally:
            with self._cond:
                self._live = max(0, self._live - 1)
                if self._live == 0:
                    self._pending = False
                self._cond.notify_all()

    def request_refresh(self) -> None:
        with self._cond:
            self.refresh_count += 1
            self._pending = self._live > 0
            caps = list(self._captures)
            self._cond.notify_all()
        for cap in caps:
            cap._reopen.set()
            cap._wake.set()

    def kick(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def wait_ready(self, stop_event: threading.Event, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._pending and self._live > 0 and not stop_event.is_set():
                remain = deadline - time.monotonic()
                if remain <= 0:
                    _log.warning("PortAudio refresh: %d instance(s) still open after %.1fs; reopening anyway", self._live, timeout)
                    self._pending = False
                    break
                self._cond.wait(remain)


_GATE = _PortAudioGate()


class WasapiPyAudioCapture(BaseAudioCapture):
    """系統喇叭 WASAPI Loopback 或麥克風擷取。

    中斷自動恢復（v3.9.0，全部事件驅動，不輪詢）：
    - Windows 裝置事件（device_watch）：預設裝置切換、目前裝置拔除／停用、指定裝置接回、等待中有裝置接上 → 重新列舉並重開。
    - 串流自己停止（藍牙走出範圍時 WASAPI 失效，PortAudio 不丟例外、只是不再回呼）→ is_active() 為 False → 重開。
    - 找不到裝置時不結束執行緒：顯示「等待音訊裝置」，等下一個裝置事件。
    """

    OPEN_RETRY_MAX_S = 10.0
    NO_WATCHER_RETRY_S = 3.0  # 系統裝置通知不可用時才用的退避重試

    def __init__(
        self,
        mode: str,  # "system_loopback" | "microphone"
        device_index: Optional[int],
        on_frame: Callable[[np.ndarray], None],
        on_level: Callable[[float], None],
        on_status: Callable[[str], None],
        on_error: Callable[[str], None],
        pa_module=None,
        watcher=None,
        preferred_name: str = "",
    ) -> None:
        super().__init__(on_frame, on_level, on_status, on_error)
        self._mode = mode
        self._device_index = device_index
        self._thread: Optional[threading.Thread] = None
        self._pa_module = pa_module  # 測試注入假 PyAudio
        self._watcher = watcher  # 測試注入假裝置事件來源；None = 系統 IMMNotificationClient
        self._watch_token: Optional[int] = None
        self._wake = threading.Event()  # 有事要處理（裝置事件／停止）
        self._reopen = threading.Event()  # 目前串流要關掉重開
        self._state_lock = threading.Lock()
        self._current_name = ""  # 使用中裝置（去掉 [Loopback]）；"" = 沒有
        self._preferred_name = preferred_name  # 使用者指定的裝置名稱（index 重新列舉後會變，所以記名稱）
        self._waiting = False
        self.open_count = 0  # 成功開啟串流次數（測試／診斷用）

    @property
    def flow(self) -> int:
        return device_watch.FLOW_RENDER if self._mode == "system_loopback" else device_watch.FLOW_CAPTURE

    @property
    def current_device_name(self) -> str:
        return self._current_name

    def prefer_device(self, name: str) -> None:
        """v4.0.9：改收這個名稱的裝置（鎖定的程式換了播放裝置）；只設旗標，收音執行緒自己關掉重開。"""
        with self._state_lock:
            if self._preferred_name == name:
                return
            self._preferred_name = name
            same = self._current_name == name
        if not same:
            self._reopen.set()
            self._wake.set()

    @property
    def is_waiting_for_device(self) -> bool:
        return self._waiting

    def start(self) -> None:
        self._stop_event.clear()
        self._wake.clear()
        self._reopen.clear()
        _GATE.register(self)
        watcher = self._watcher if self._watcher is not None else device_watch.get_watcher()
        self._watcher = watcher
        try:
            self._watch_token = watcher.subscribe(self._on_device_change)
        except Exception as exc:
            _log.warning("Audio device watcher subscribe failed: %s", exc)
            self._watch_token = None
        self._thread = threading.Thread(target=self._run, name=f"Wasapi_{self._mode}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        super().stop()
        self._wake.set()
        _GATE.kick()
        if self._watcher is not None and self._watch_token is not None:
            self._watcher.unsubscribe(self._watch_token)
            self._watch_token = None
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        _GATE.unregister(self)

    # ---- 裝置事件（在 device_watch 執行緒上呼叫：只做判斷與設旗標）----
    def _on_device_change(self, change) -> None:
        if self._stop_event.is_set():
            return
        flow = self.flow
        with self._state_lock:
            cur, preferred, waiting = self._current_name, self._preferred_name, self._waiting
        following_default = not preferred or cur != preferred
        reason = ""
        outage = True
        if flow in change.default_changed:
            new_default = change.default_name.get(flow, "")
            if waiting and new_default:
                reason = f"偵測到音訊裝置：{new_default}，正在連接…"
            elif following_default and new_default != cur:
                reason = f"預設音訊裝置已切換為「{new_default}」，正在重新連接…" if new_default else "預設音訊裝置已移除，正在重新連接…"
        for dev in change.devices:
            if reason:
                break
            if dev.flow is not None and dev.flow != flow:
                continue
            active = dev.state == device_watch.STATE_ACTIVE
            if waiting and active:
                reason = f"偵測到音訊裝置：{dev.name}，正在連接…" if dev.name else "偵測到新的音訊裝置，正在連接…"
            elif dev.name and dev.name == cur and not active:
                reason = f"音訊裝置「{cur}」已中斷，正在切換…"
            elif preferred and dev.name == preferred and active and cur != preferred:
                reason = f"指定的音訊裝置「{preferred}」已接回，正在重新連接…"
                outage = bool(waiting)  # 暫用預設裝置時仍有聲音：換回指定裝置不算中斷
        if reason:
            _log.info("Audio capture %s: %s", self._mode, reason)
            if outage:
                self.mark_outage("device", reason)
            self._on_status(reason)
            _GATE.request_refresh()

    def _pick_device(self, pa_inst) -> Optional[AudioDeviceInfo]:
        loopbacks, inputs = _list_wasapi_devices_with_pa(pa_inst)
        candidates = loopbacks if self._mode == "system_loopback" else inputs
        if not candidates:
            return None
        if self._preferred_name:
            found = next((d for d in candidates if _base_name(d.name) == self._preferred_name), None)
            if found is not None:
                return found
        elif self._device_index is not None:
            found = next((d for d in candidates if d.index == self._device_index), None)
            if found is not None:
                self._preferred_name = _base_name(found.name)
                return found
        return next((d for d in candidates if d.is_default), candidates[0])

    def _wait_for_event(self, timeout: Optional[float]) -> None:
        """等裝置事件或停止（timeout=None 表示只等事件）。"""
        self._wake.wait(timeout)

    def _run(self) -> None:
        pa_module = self._pa_module
        if pa_module is None:
            import pyaudiowpatch as pa_module

        label = "系統音訊" if self._mode == "system_loopback" else "麥克風"
        silence_16k = np.zeros(VAD_FRAME_SAMPLES, dtype=np.float32)
        retry_s = 0.0
        while not self._stop_event.is_set():
            _GATE.wait_ready(self._stop_event)
            if self._stop_event.is_set():
                break
            # 先清旗標再列舉：列舉之後才到的事件會留著，不會漏掉
            self._wake.clear()
            self._reopen.clear()
            wait_s: Optional[float] = -1.0  # -1 = 不等，直接下一輪
            p = _GATE.new_pa(pa_module)
            stream = None
            try:
                with _GATE.pa_lock:
                    selected = self._pick_device(p)
                if selected is None:
                    with self._state_lock:
                        self._waiting = True
                        self._current_name = ""
                    self.mark_outage("device", "找不到音訊裝置")
                    self._on_level(0.0)
                    self._on_status(f"{label}：等待音訊裝置連線…（接上後會自動恢復）")
                    _log.info("Audio capture %s: no device, waiting for device event", self._mode)
                    wait_s = None if self._watcher_available() else self.NO_WATCHER_RETRY_S
                    continue

                with _GATE.pa_lock:
                    dev_info = p.get_device_info_by_index(selected.index)
                src_rate = int(dev_info["defaultSampleRate"])
                src_channels = max(1, int(dev_info["maxInputChannels"]))

                audio_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)

                def _callback(in_data, frame_count, time_info, status_flags, audio_q=audio_q):
                    if in_data:
                        arr = np.frombuffer(in_data, dtype=np.float32).copy()
                        try:
                            audio_q.put_nowait(arr)
                        except queue.Full:
                            pass
                    return (None, pa_module.paContinue)

                with _GATE.pa_lock:
                    stream = p.open(
                        format=pa_module.paFloat32,
                        channels=src_channels,
                        rate=src_rate,
                        frames_per_buffer=max(256, int(src_rate * 0.02)),
                        input=True,
                        input_device_index=selected.index,
                        stream_callback=_callback,
                    )
                    if not self._stop_event.is_set():
                        stream.start_stream()
                if self._stop_event.is_set():
                    break

                short_name = _base_name(selected.name)
                with self._state_lock:
                    self._waiting = False
                    self._current_name = short_name
                self.open_count += 1
                retry_s = 0.0
                _log.info("Audio capture %s opened: %s (%d Hz, %d ch)", self._mode, short_name, src_rate, src_channels)
                if not self._stop_event.is_set():
                    base = f"{label}：{short_name}（即時收音中）"
                    secs = self.finish_outage()
                    self._on_status(base if secs is None else self.recovered_text(base, secs))

                while not self._stop_event.is_set():
                    try:
                        raw = audio_q.get(timeout=0.035)
                        mono_16k = resample_to_16k_mono(raw, src_rate=src_rate, src_channels=src_channels)
                        self._push_16k(mono_16k)
                    except queue.Empty:
                        self._push_16k(silence_16k)
                    if self._reopen.is_set():
                        break
                    if not stream.is_active():
                        # 藍牙走出範圍等：WASAPI 失效後 PortAudio 不丟例外，只是停止回呼
                        _log.warning("Audio capture %s: stream on %s stopped by the system", self._mode, short_name)
                        self._on_status(f"{label}：音訊裝置「{short_name}」中斷，正在重新連接…")
                        self.mark_outage("device", f"音訊裝置「{short_name}」中斷")
                        _GATE.request_refresh()
                        break
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._on_error(f"音訊裝置開啟失敗：{exc}")
                    _log.warning("Audio capture %s open failed: %s", self._mode, exc)
                    with self._state_lock:
                        self._current_name = ""
                    self.mark_outage("device", "音訊裝置開啟失敗")
                    if retry_s == 0.0:
                        _GATE.request_refresh()  # 第一次失敗：裝置清單可能過期，讓所有擷取一起重新列舉
                        retry_s = 1.5
                    else:
                        retry_s = min(self.OPEN_RETRY_MAX_S, retry_s * 2)
                    wait_s = retry_s
            finally:
                if stream is not None:
                    with _GATE.pa_lock:
                        try:
                            stream.stop_stream()
                        except Exception:
                            pass
                        try:
                            stream.close()
                        except Exception:
                            pass
                _GATE.release_pa(p)
                if not self._stop_event.is_set() and wait_s != -1.0:
                    # 中斷中：最多等到「30 秒接不回」的時間點，到時通知一次（單次期限，不是輪詢）
                    notice_in = self.outage_notice_in()
                    if notice_in is not None:
                        wait_s = notice_in if wait_s is None else min(wait_s, notice_in)
                    self._wait_for_event(wait_s)
                    self.check_outage_notice()
        with self._state_lock:
            self._current_name = ""
            self._waiting = False

    def _watcher_available(self) -> bool:
        return bool(self._watcher is not None and self._watch_token is not None and getattr(self._watcher, "available", False))
