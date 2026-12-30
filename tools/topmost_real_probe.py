"""L5 實機檢查（要解鎖螢幕、會搶鍵盤焦點約 25 秒）：真的 PotPlayer 視窗→全螢幕、Alt+Tab 之後，字幕視窗還在最上面嗎？

以前播放器從視窗切到全螢幕時，要自己 Alt+Tab 把置頂的字幕視窗叫回來。
tests/test_324.py H 用送事件模擬；這支是真的播放器，螢幕鎖定時跑不了，所以不在 run_all，
發版前螢幕解鎖時手動跑：

    .venv/Scripts/python.exe tools/topmost_real_probe.py            # 有置頂守護（現在的程式）
    .venv/Scripts/python.exe tools/topmost_real_probe.py --no-guard # 關掉守護，確認這支檢查真的抓得到問題

每個螢幕組合都測（PotPlayer 在螢幕 P、字幕在螢幕 O；使用者有三個螢幕，兩者可能不在同一個）；--quick 只測主螢幕兩種。
通過條件：每一步之後字幕視窗的 z 順序都在 PotPlayer 上面，而且字幕視窗中心那一點沒有被 PotPlayer 蓋住。
最後一行 TOPMOST_REAL_PROBE_PASSED／_FAILED；找不到 PotPlayer 印 TOPMOST_REAL_PROBE_SKIPPED。
設定用暫存資料夾，不碰使用者的 config.json。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ["TLT_QUIET_NOTIFY"] = "1"
OUT = ROOT / "tests" / "_artifacts" / "topmost"
POT_CANDIDATES = [
    Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "DAUM" / "PotPlayer" / "PotPlayerMini64.exe",
    Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "DAUM" / "PotPlayer" / "PotPlayerMini.exe",
]

import app.config as cfg_mod  # noqa: E402

_tmp = tempfile.mkdtemp(prefix="tlt_topmost_")
cfg_mod.USER_DATA_DIR = Path(_tmp)
cfg_mod.CONFIG_PATH = Path(_tmp) / "config.json"

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.pipeline import SubtitleItem  # noqa: E402
from app.ui_overlay import create_overlay_engine  # noqa: E402

u = ctypes.windll.user32
u.GetTopWindow.restype = wt.HWND
u.GetWindow.restype = wt.HWND
u.GetForegroundWindow.restype = wt.HWND
u.WindowFromPoint.restype = wt.HWND
u.WindowFromPoint.argtypes = [wt.POINT]
u.GetAncestor.restype = wt.HWND
u.GetAncestor.argtypes = [wt.HWND, wt.UINT]
FAILS: list = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  -> {detail}" if not cond and detail else ""), flush=True)
    if not cond:
        FAILS.append(name)


def pump(app, sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def make_video(path: Path):
    if path.exists():
        return
    import av
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    c = av.open(str(path), "w")
    s = c.add_stream("mpeg4", rate=10)
    s.width, s.height, s.pix_fmt = 640, 360, "yuv420p"
    for i in range(900):
        img = np.full((360, 640, 3), (i * 3) % 255, np.uint8)
        for p in s.encode(av.VideoFrame.from_ndarray(img, format="rgb24")):
            c.mux(p)
    for p in s.encode():
        c.mux(p)
    c.close()


def find_pot(pid):
    res = []
    cb = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def f(h, _):
        buf = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, buf, 64)
        p = wt.DWORD(0)
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if buf.value.startswith("PotPlayer") and u.IsWindowVisible(h) and p.value == pid:
            res.append(int(h))
        return True

    u.EnumWindows(cb(f), 0)
    return res


def zpos(h):
    t = u.GetTopWindow(None)
    i = 0
    while t:
        if int(t) == int(h):
            return i
        t = u.GetWindow(t, 2)
        i += 1
    return -1


def rect(h):
    r = wt.RECT()
    u.GetWindowRect(wt.HWND(h), ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def key(vk, up=False):
    u.keybd_event(vk, 0, 2 if up else 0, 0)


def tap(*vks):
    for vk in vks:
        key(vk)
    for vk in reversed(vks):
        key(vk, True)


class _MI(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def monitors():
    """每個螢幕的 (left, top, right, bottom)，主螢幕排第一個。"""
    res = []
    proc_t = ctypes.WINFUNCTYPE(wt.BOOL, wt.HANDLE, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

    def f(h, _dc, _r, _l):
        mi = _MI()
        mi.cbSize = ctypes.sizeof(_MI)
        u.GetMonitorInfoW(wt.HANDLE(h), ctypes.byref(mi))
        m = mi.rcMonitor
        res.append((not bool(mi.dwFlags & 1), m.left, m.top, m.right, m.bottom))
        return True

    u.EnumDisplayMonitors(None, None, proc_t(f), 0)
    return [r[1:] for r in sorted(res)]


def covers(win_rect, mon):
    return win_rect[0] <= mon[0] and win_rect[1] <= mon[1] and win_rect[2] >= mon[2] and win_rect[3] >= mon[3]


def pid_of(h):
    p = wt.DWORD(0)
    u.GetWindowThreadProcessId(wt.HWND(h), ctypes.byref(p))
    return p.value


def main() -> int:
    pot = next((p for p in POT_CANDIDATES if p.exists()), None)
    if pot is None:
        print("找不到 PotPlayer")
        print("TOPMOST_REAL_PROBE_SKIPPED")
        return 0
    guard_on = "--no-guard" not in sys.argv
    vid = OUT / "probe.mp4"
    make_video(vid)
    app = QApplication.instance() or QApplication(sys.argv)
    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    cfg.always_on_top = True
    cfg.subtitle_mode = True
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    win.show()
    bridge.set_ready_state(True)
    bridge.subtitle_model.upsert(SubtitleItem(1, "", "en", "Topmost probe subtitle line.", "置頂實機檢查的字幕。", True,
                                              speaker_id="spk_1", speaker_name="", speaker_color="#fff"))
    pump(app, 1.5)
    guard = getattr(bridge, "_topmost_guard", None)
    if not guard_on and guard is not None:
        guard.stop()
    hw = int(win.winId())
    mons = monitors()
    print(f"螢幕 {len(mons)} 個：{mons}", flush=True)
    # 播放器的全螢幕跟字幕視窗可能在不同螢幕 → 每個螢幕組合都測
    combos = [(p, o) for p in range(len(mons)) for o in range(len(mons))]
    if "--quick" in sys.argv or not guard_on:
        combos = [(0, 0)] + ([(0, 1)] if len(mons) > 1 else [])
    for arg in sys.argv[1:]:
        if arg.startswith("--combos="):  # 例：--combos=1-2,1-2 只測（並重複）指定組合，螢幕從 1 算
            combos = [tuple(int(x) - 1 for x in c.split("-")) for c in arg.split("=", 1)[1].split(",")]
    trace = "--trace" in sys.argv
    t_enter = [time.time()]
    if trace and guard is not None:
        for name in ("reassert", "_location_settled", "_recheck"):
            def wrap(fn=getattr(guard, name), name=name):
                print(f"      +{time.time() - t_enter[0]:.2f}s guard.{name}", flush=True)
                return fn()
            setattr(guard, name, wrap)
        from app import topmost_guard as tg

        guard.stop()
        inner = guard._on_event

        def on_event(hook, event, hwnd, *rest):
            h = int(hwnd or 0)
            root = tg.root_of(h)
            print(f"      +{time.time() - t_enter[0]:.2f}s 前景事件 class={tg._class_of(root)} exe={tg._exe_of(tg._pid_of(root))}"
                  f" 要處理={tg.should_reassert(h, guard._own_pid)}", flush=True)
            inner(hook, event, hwnd, *rest)

        guard._on_event = on_event
        inner_focus = getattr(guard, "_on_focus", None)
        if inner_focus is not None:
            def on_focus(hook, event, hwnd, *rest):
                fg = guard.foreground()
                root = tg.root_of(fg)
                er = tg.root_of(int(hwnd or 0))
                print(f"      +{time.time() - t_enter[0]:.2f}s 焦點事件 來自={tg._exe_of(tg._pid_of(er))}/{tg._class_of(er)}"
                      f" 當下前景={tg._exe_of(tg._pid_of(root))}/{tg._class_of(root)} 守護記得的不同={root != guard._fg_root}", flush=True)
                inner_focus(hook, event, hwnd, *rest)

            guard._on_focus = on_focus
        guard.start()
    spy = [False]
    keep = []
    if "--spy" in sys.argv:  # 診斷用：focus_pot 到按 Enter 後這段，全系統有哪些視窗事件、殼層通知（不含位置變化）
        from PySide6.QtCore import QAbstractNativeEventFilter
        from PySide6.QtWidgets import QWidget

        from app import topmost_guard as tg2

        seen = [None]

        def all_cb(_h, event, hwnd, id_obj, _c, _t, _ms):
            if not spy[0] or event == 0x800B or id_obj not in (0, -4):
                return
            root = tg2.root_of(int(hwnd or 0))
            line = f"      事件 0x{event:04X} obj={id_obj} {tg2._exe_of(tg2._pid_of(root))}/{tg2._class_of(root)[:24]}"
            if line != seen[0]:
                seen[0] = line
                print(line, flush=True)

        all_proc = tg2._WINEVENTPROC(all_cb)
        keep.append(all_proc)
        keep.append(u.SetWinEventHook(1, 0x7FFFFFFF, None, all_proc, 0, 0, 0))
        shell_msg = u.RegisterWindowMessageW("SHELLHOOK")
        sink = QWidget()
        sink.setWindowTitle("probe shell sink")
        sink_h = int(sink.winId())
        u.RegisterShellHookWindow(wt.HWND(sink_h))

        class ShellSpy(QAbstractNativeEventFilter):
            def nativeEventFilter(self, event_type, message):
                if event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                    msg = wt.MSG.from_address(int(message))
                    if msg.message == shell_msg and spy[0]:
                        root = tg2.root_of(int(msg.lParam or 0))
                        print(f"      殼層通知 code=0x{int(msg.wParam):04X} {tg2._exe_of(tg2._pid_of(root))}/{tg2._class_of(root)[:24]}", flush=True)
                return False, 0

        flt = ShellSpy()
        app.installNativeEventFilter(flt)
        keep.extend([sink, flt])
    proc = subprocess.Popen([str(pot), str(vid)])
    try:
        pump(app, 4.0)
        pots = find_pot(proc.pid)
        if not pots:
            print("PotPlayer 沒有開出視窗")
            print("TOPMOST_REAL_PROBE_SKIPPED")
            return 0
        ph = pots[0]

        def step(label, pm, need_fullscreen=None):
            l, t, r, b = rect(hw)
            pt = wt.POINT((l + r) // 2, (t + b) // 2)
            at = int(u.GetAncestor(u.WindowFromPoint(pt), 2) or 0)
            zo, zp = zpos(hw), zpos(ph)
            full = covers(rect(ph), mons[pm])
            fg = int(u.GetForegroundWindow() or 0)
            buf = ctypes.create_unicode_buffer(80)
            u.GetClassNameW(wt.HWND(fg), buf, 80)
            print(f"[{label}] 字幕 z={zo} PotPlayer z={zp} 全螢幕={full} PotPlayer置頂={bool(u.GetWindowLongPtrW(wt.HWND(ph), -20) & 8)}"
                  f" 前景={'PotPlayer' if fg == ph else '其他（' + buf.value + '）'}", flush=True)
            if need_fullscreen is not None:
                check(f"{label}：PotPlayer {'是' if need_fullscreen else '不是'}全螢幕（檢查本身有效）", full == need_fullscreen, rect(ph))
            check(f"{label}：字幕在 PotPlayer 上面", 0 <= zo < zp, (zo, zp))
            check(f"{label}：字幕中心那一點沒有被 PotPlayer 蓋住", at == hw or pid_of(at) != proc.pid, (at, hw))
            if at != hw and pid_of(at) != proc.pid:
                print(f"    （那一點最上面是別的程式的置頂視窗 pid={pid_of(at)}，不是 PotPlayer）", flush=True)

        def focus_pot():
            key(0x12)
            u.SetForegroundWindow(wt.HWND(ph))
            key(0x12, True)

        for pm, om in combos:
            tag = f"PotPlayer 在螢幕{pm + 1}、字幕在螢幕{om + 1}"
            ml, mt, mr, mb = mons[pm]
            u.SetWindowPos(wt.HWND(ph), None, ml + (mr - ml) // 4, mt + (mb - mt) // 4, 800, 500, 0x0014)  # NOZORDER|NOACTIVATE
            ol, ot, o_r, ob = mons[om]
            u.SetWindowPos(wt.HWND(hw), None, ol + (o_r - ol) // 3, ot + (ob - ot) // 2, 0, 0, 0x0015)  # NOSIZE|NOZORDER|NOACTIVATE
            pump(app, 0.8)
            if "--from-tlt" in sys.argv:  # 先讓「已安裝的 TLT 字幕視窗」在前景，再切到 PotPlayer（實機抓到會漏事件的情況）
                others = []

                def each(h, _l, others=others):
                    if u.IsWindowVisible(h) and pid_of(h) != os.getpid() and pid_of(h) != proc.pid:
                        buf = ctypes.create_unicode_buffer(64)
                        u.GetClassNameW(h, buf, 64)
                        pb = ctypes.create_unicode_buffer(300)
                        u.GetWindowTextW(h, pb, 300)
                        if buf.value.startswith("Qt6") and pb.value == win.title():
                            others.append(int(h))
                    return True

                u.EnumWindows(ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)(each), 0)
                if others:
                    key(0x12)
                    u.SetForegroundWindow(wt.HWND(others[0]))
                    key(0x12, True)
                    pump(app, 0.8)
                    print(f"      先切到已安裝的 TLT：前景是它={int(u.GetForegroundWindow() or 0) == others[0]}", flush=True)
            spy[0] = True
            focus_pot()
            if trace:
                t0, lastfg = time.time(), None
                while time.time() - t0 < 0.8:
                    pump(app, 0.005)
                    cur = int(u.GetForegroundWindow() or 0)
                    if cur != lastfg:
                        lastfg = cur
                        print(f"      focus_pot 後 {time.time() - t0:.3f}s 實際前景={tg._exe_of(tg._pid_of(cur))}/{tg._class_of(cur)}", flush=True)
            else:
                pump(app, 0.8)
            step(f"{tag}｜視窗模式", pm, need_fullscreen=False)
            if trace and guard is not None:
                print(f"      按 Enter 前：守護盯的行程={'PotPlayer' if guard._loc_pid == proc.pid else guard._loc_pid}"
                      f" 記得的前景={'PotPlayer' if getattr(guard, '_fg_root', 0) == ph else '其他'}", flush=True)
            t_enter[0] = time.time()
            tap(0x0D)  # Enter：切全螢幕
            if trace:
                last = None
                while time.time() - t_enter[0] < 2.0:
                    pump(app, 0.02)
                    cur = (zpos(hw) < zpos(ph), bool(u.GetWindowLongPtrW(wt.HWND(ph), -20) & 8))
                    if cur != last:
                        print(f"      +{time.time() - t_enter[0]:.2f}s 字幕在上面={cur[0]} PotPlayer置頂={cur[1]}", flush=True)
                        last = cur
            else:
                pump(app, 2.0)
            step(f"{tag}｜切成全螢幕", pm, need_fullscreen=True)
            pump(app, 1.5)
            step(f"{tag}｜全螢幕 1.5 秒後", pm)
            spy[0] = False
            tap(0x12, 0x09)  # Alt+Tab 切走
            pump(app, 1.5)
            step(f"{tag}｜Alt+Tab 切到別的視窗", pm)
            tap(0x12, 0x09)  # Alt+Tab 切回
            pump(app, 1.5)
            step(f"{tag}｜Alt+Tab 切回", pm)
            focus_pot()
            pump(app, 0.6)
            if covers(rect(ph), mons[pm]):
                tap(0x0D)  # 回視窗模式
                pump(app, 1.5)
        print("置頂守護：", "開" if guard_on else "關（--no-guard）", "；放回最上面的次數", getattr(guard, "reasserts", None))
    finally:
        proc.kill()
        try:
            bridge.cleanup()
        except Exception:  # noqa: BLE001
            pass
        win.hide()
        pump(app, 0.3)
    print("TOPMOST_REAL_PROBE_FAILED" if FAILS else "TOPMOST_REAL_PROBE_PASSED")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
