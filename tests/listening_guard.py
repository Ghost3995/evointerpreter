"""使用者裝著的 TLT 正在監聽時，測試不能動音訊裝置、不能播測試音（v3.73，bug 清單 #98）。

2026-12-19 螢幕鎖著跑 run_all：test_audio_recovery 的實機段切換／停用預設播放裝置，使用者正在監聽的 TLT 斷了 0.3 秒與 1.1 秒。
以前只看「螢幕有沒有鎖」，以為鎖著就沒人在用；但鎖著時 TLT 照樣在監聽。

怎麼知道正在監聽（只讀 Windows 的資料，不碰 TLT、不讀它的 log）：
  ・TLT 擷取系統聲音或麥克風時，Windows 的音訊工作階段清單裡有它的 active 工作階段（2026-12-19 對著監聽中的 3.72 量過）；
  ・Teams 專屬音訊由 TeamsAudioCapture.exe 擷取（行程迴路，不在任何裝置的清單上）→ TLT 底下有這個行程也算。
TLT 開著但查不到（COM 失敗）→ 當成正在監聽：寧可少跑一段測試，也不打斷使用者。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TLT_EXES = {"evointerpreter.exe", "teamslivetranslator.exe"}  # 4.0 起改名；3.x 也算
HELPER_EXE = "teamsaudiocapture.exe"
SKIP_TAG = "HARDWARE_SKIPPED："  # run_all 看到這一行就把實機段列成 SKIP 並印原因


def _snapshot():
    sys.path.insert(0, str(ROOT))
    from app.audio_capture import _snapshot_processes

    return _snapshot_processes()


def _active_pids() -> set:
    """播放與錄音裝置上 active 音訊工作階段的 pid。"""
    sys.path.insert(0, str(ROOT))
    from app import audio_sessions as a
    from app import device_watch as dw

    out: set = set()
    co = dw.co_initialize_mta()
    enum = 0
    saved = dw.FLOW_RENDER
    try:
        enum = dw.create_enumerator()
        for flow in (dw.FLOW_RENDER, dw.FLOW_CAPTURE):
            dw.FLOW_RENDER = flow  # _render_devices 只列播放裝置；錄音裝置用同一段列
            try:
                devs = a._render_devices(enum)
            finally:
                dw.FLOW_RENDER = saved
            for dev, _name in devs:
                mgr = 0
                try:
                    mgr = a._session_manager(dev)
                    for ctrl in a._session_controls(mgr):
                        if a.session_state(ctrl) == a.STATE_ACTIVE:
                            out.add(a.session_pid(ctrl))
                        dw._release(ctrl)
                finally:
                    dw._release(mgr)
                    dw._release(dev)
    finally:
        dw._release(enum)
        if co:
            dw.co_uninitialize()
    return out


def tlt_listening(snapshot=_snapshot, active_pids=_active_pids) -> str:
    """正在監聽（或無法確定）→ 原因；可以動音訊裝置 → 空字串。"""
    try:
        procs = [(int(p), int(pp), str(e).lower()) for p, pp, e in snapshot()]
    except Exception as exc:  # noqa: BLE001
        return f"查不到行程清單（{type(exc).__name__}），不確定 TLT 有沒有在監聽"
    tlt = {p for p, _pp, e in procs if e in TLT_EXES}
    if not tlt:
        return ""
    if any(e == HELPER_EXE and pp in tlt for _p, pp, e in procs):
        return "已安裝的 TLT 正在監聽（Teams 專屬音訊）"
    try:
        active = active_pids()
    except Exception as exc:  # noqa: BLE001
        return f"TLT 開著，但查不到它有沒有在監聽（{type(exc).__name__}）"
    return "已安裝的 TLT 正在監聽" if tlt & active else ""


def run_hardware(fn, why=tlt_listening) -> bool:
    """測試的實機段（切換裝置、播測試音）一律從這裡跑。回傳有沒有跑。"""
    reason = why()
    if reason:
        print(f"{SKIP_TAG}{reason}", flush=True)
        return False
    fn()
    return True


def skipped_reason(out: str) -> str:
    for ln in out.splitlines():
        if ln.startswith(SKIP_TAG):
            return ln[len(SKIP_TAG):].strip()
    return ""
