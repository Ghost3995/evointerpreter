"""視窗縮放花多少時間（3.39 放大縮小視窗時會 lag，剛開始拉的那一瞬間最明顯）。

開真的 QML 視窗（一般模式／電影模式），另一條執行緒用 Windows 的 SetWindowPos 改視窗寬度（跟使用者拉邊框一樣，
訊息走 Windows → Qt 的 WM_WINDOWPOSCHANGED → 重新排版 → 畫），每一步之後用 SendMessageTimeout(WM_NULL)
量 UI 執行緒多久才有空回應 = 使用者手上感覺到的卡頓。一次「手勢」= 閒置 --idle 秒後連續拉 --steps 步（每步間隔
--gap 毫秒，滑鼠大約 8 ms 一次）。分開記第一步（使用者說的「第一個瞬間」）和其他步。

--user-toolbar：用這台電腦已安裝版設定裡的工具列勾選（只讀 tb_show_* / sub_tb_show_* / tb_order 等，不改、不印）。
--all-toolbar：兩種模式的工具列全部勾起來。
--root 指到別的版本的程式（git archive v3.38.2 解出來的資料夾）就能新舊對照。螢幕鎖著時 Qt 不畫，結果不準。

v3.39.1（#66）找到的原因：basic render loop + Qt D3D11 的 frame latency waitable object，拉邊框時 UI 執行緒常等滿 1 秒；
app 設 QT_D3D_MAX_FRAME_LATENCY=0 後 0 次。tests/test_3391.py 用這支（不動滑鼠的 SetWindowPos 版）檢查。

用法：
    .venv/Scripts/python.exe tools/resize_cost_bench.py [--root <dir>] [--mode normal|cinema|both] [--all-toolbar|--user-toolbar]
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import statistics
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
ap.add_argument("--mode", default="both", choices=["normal", "cinema", "both"])
ap.add_argument("--steps", type=int, default=40, help="steps per gesture")
ap.add_argument("--gestures", type=int, default=6)
ap.add_argument("--idle", type=float, default=1.5, help="seconds idle before each gesture")
ap.add_argument("--gap", type=float, default=8.0, help="ms between steps")
ap.add_argument("--all-toolbar", action="store_true")
ap.add_argument("--user-toolbar", action="store_true")
ap.add_argument("--user-config", action="store_true", help="the installed app's whole config (copied, never written back, never printed): window size, skin, opacity, auto-fit, topmost")
ap.add_argument("--real", action="store_true", help="drag the real right edge with the real mouse (screen unlocked, nobody touching the mouse): goes through the app's startSystemResize and Windows' own resize loop")
ap.add_argument("--px", type=int, default=0, help="pixels per step (slow drag: 1-3); 0 = spread the width range over --steps")
ap.add_argument("--pos", default="40,40", help="window position X,Y (logical px)")
ap.add_argument("--size", default="", help="window size WxH (logical px), e.g. 2400x1200 for a big window")
ap.add_argument("--cards", type=int, default=4, help="subtitle cards on screen")
args = ap.parse_args()

ROOT = Path(args.root).resolve()
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QSG_RENDER_LOOP", "basic")  # same as app/entry.py (the real app renders on the UI thread)

import app.config as cfg_mod  # noqa: E402

_user_cfg_path = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "config.json"
_tmp = Path(tempfile.mkdtemp(prefix="tlt_resize_"))
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = _tmp, _tmp / "config.json"

from PySide6.QtCore import QEventLoop  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import hotkeys as hk  # noqa: E402
from app.ui_overlay import create_overlay_engine  # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM, ctypes.c_uint, ctypes.c_uint,
                                       ctypes.POINTER(ctypes.c_size_t)]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.mouse_event.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_size_t]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
SWP = 0x0002 | 0x0004 | 0x0010  # NOMOVE | NOZORDER | NOACTIVATE
TOOLBAR_PREFIXES = ("tb_show_", "sub_tb_show_", "tb_order", "sub_tb_order")


def pump(app, s):
    end = time.monotonic() + s
    while time.monotonic() < end:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)


def make_cfg():
    if args.user_config and _user_cfg_path.exists():
        import shutil
        shutil.copyfile(_user_cfg_path, cfg_mod.CONFIG_PATH)
        cfg = cfg_mod.AppConfig.load()
        cfg.wizard_done, cfg.close_action = True, "exit"
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        if args.all_toolbar:
            for f in list(vars(cfg)):
                if f.startswith(("tb_show_", "sub_tb_show_")) and isinstance(getattr(cfg, f), bool):
                    setattr(cfg, f, True)
        return cfg
    cfg = cfg_mod.AppConfig()
    if args.user_toolbar and _user_cfg_path.exists():
        raw = json.loads(_user_cfg_path.read_text(encoding="utf-8"))
        for k, v in raw.items():
            if k.startswith(TOOLBAR_PREFIXES) and hasattr(cfg, k):
                setattr(cfg, k, v)
    if args.all_toolbar:
        for f in list(vars(cfg)):
            if f.startswith(("tb_show_", "sub_tb_show_")) and isinstance(getattr(cfg, f), bool):
                setattr(cfg, f, True)
    cfg.wizard_done = True
    cfg.close_action = "exit"
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    cfg.window_w, cfg.window_h = 1500, 700
    cfg.subtitle_w, cfg.subtitle_h = 1500, 300
    return cfg


def add_cards(bridge, n):
    from app.pipeline import SubtitleItem
    for i in range(n):
        bridge.on_subtitle_update(SubtitleItem(
            utterance_id=i + 1, timestamp="10:00:%02d" % i, language="en",
            original="This is sample sentence number %d for the window resize check." % i,
            translation="這是第 %d 句拿來測試視窗縮放的字幕，長度跟平常差不多。" % i, is_final=True))


def run(app, cinema: bool):
    cfg = make_cfg()
    cfg.subtitle_mode = cinema
    if args.size:
        sw, sh = (int(v) for v in args.size.lower().split("x"))
        cfg.window_w, cfg.window_h, cfg.subtitle_w, cfg.subtitle_h = sw, sh, sw, max(200, sh // 3)
        px_, py_ = (int(v) for v in args.pos.split(","))
        cfg.window_x = cfg.subtitle_x = px_
        cfg.window_y = cfg.subtitle_y = py_
    if args.real:
        cfg.always_on_top = True
    cfg.save = lambda *a, **k: None
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    bridge.set_ready_state(True)
    win.show()
    pump(app, 1.0)
    add_cards(bridge, args.cards)
    pump(app, 1.0)
    hwnd = int(win.winId())
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    w0, h0 = r.right - r.left, r.bottom - r.top
    lo = max(560, int(w0 * 0.55))
    if args.px:
        widths = [w0 - args.px * i for i in range(1, args.steps + 1)]
    else:
        widths = [int(w0 - (w0 - lo) * i / args.steps) for i in range(1, args.steps + 1)]
    frames = []  # (time, width) of every frame shown
    dpr = win.devicePixelRatio()

    def on_frame(w_=win):
        frames.append((time.perf_counter(), round(w_.width() * dpr)))
    win.frameSwapped.connect(on_frame)
    moves = []  # (time, target width, gesture, step)
    first, rest, total, stalls = [], [], [], []
    done = threading.Event()

    def worker():
        res = ctypes.c_size_t()
        for g in range(args.gestures):
            time.sleep(args.idle)
            seq = widths if g % 2 == 0 else widths[::-1][1:] + [w0]
            tg = time.perf_counter()
            if args.real:
                user32.GetWindowRect(hwnd, ctypes.byref(r))
                ex, ey = r.right - round(7 * dpr), (r.top + r.bottom) // 2  # the edge MouseArea (4 px margin + 5 px handle)
                cur_w = r.right - r.left
                seq = [cur_w - args.px * i for i in range(1, args.steps + 1)] if g % 2 == 0 else                       [cur_w + args.px * i for i in range(1, args.steps + 1)]
                user32.SetCursorPos(ex, ey)
                time.sleep(0.15)
                user32.mouse_event(0x0002, 0, 0, 0, 0)  # left down on the edge -> startSystemResize
                time.sleep(0.03)
            for i, w in enumerate(seq):
                t0 = time.perf_counter()
                moves.append((t0, w, g, i))
                if args.real:
                    user32.SetCursorPos(ex + (w - cur_w), ey)
                else:
                    user32.SetWindowPos(hwnd, None, 0, 0, w, h0, SWP)
                user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x0002, 5000, ctypes.byref(res))
                dt = (time.perf_counter() - t0) * 1000
                (first if i == 0 else rest).append(dt)
                if dt > 300:
                    stalls.append((t0, t0 + dt / 1000, g, i, dt))
                time.sleep(max(0.0, args.gap / 1000 - dt / 1000))
            if args.real:
                user32.mouse_event(0x0004, 0, 0, 0, 0)
            total.append((time.perf_counter() - tg) * 1000 / len(seq))
        done.set()

    main_id = threading.get_ident()
    samples = []

    def sampler():
        import traceback
        while not done.is_set():
            f = sys._current_frames().get(main_id)
            if f is not None:
                st = traceback.extract_stack(f)[-3:]
                samples.append((time.perf_counter(), " < ".join(f"{Path(x.filename).name}:{x.lineno} {x.name}" for x in reversed(st))))
            time.sleep(0.02)
    threading.Thread(target=sampler, daemon=True).start()
    cpu0 = time.process_time()
    th = threading.Thread(target=worker, daemon=True)
    th.start()
    while not done.is_set():
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 5)
    cpu = time.process_time() - cpu0
    rs = sorted(rest)
    # 畫面跟上手的時間：每一步之後，第一個「寬度已經到這一步」的畫面出現要多久
    vis_first, vis_rest = [], []
    for t0, w, g, i in moves:
        shrink = (g % 2 == 0)
        hit = next((tf for tf, wf in frames if tf >= t0 and ((wf <= w + 1) if shrink else (wf >= w - 1))), None)
        d = (hit - t0) * 1000 if hit is not None else 2000.0
        (vis_first if i == 0 else vis_rest).append(d)
    vr = sorted(vis_rest)
    from collections import Counter
    STALLS.append(len(stalls))
    print(f"  UI stalls > 300 ms: {len(stalls)} {[(g, i, round(d)) for _, _, g, i, d in stalls[:10]]}")
    for ta, tb, g, i, d in stalls[:3]:
        c = Counter(st for ts, st in samples if ta <= ts <= tb)
        print(f"    stall g{g} step {i} {d:.0f}ms main thread: {c.most_common(2)}")
    for g in range(args.gestures):
        mv = [m for m in moves if m[2] == g]
        t_a, t_b = mv[0][0], mv[-1][0]
        fr = [f for f in frames if t_a <= f[0] <= t_b + 3.0]
        ws = [f[1] for f in fr]
        tail = (fr[-1][0] - t_b) * 1000 if fr else -1
        print(f"  gesture {g}: target {mv[0][1]}..{mv[-1][1]} frames={len(fr)} widths {min(ws) if ws else '-'}..{max(ws) if ws else '-'} "
              f"distinct={len(set(ws))} last frame {tail:.0f}ms after last move")
    mode = "cinema" if cinema else "normal"
    print(f"{mode}: first step median={statistics.median(first):.0f}ms max={max(first):.0f}ms {[round(x) for x in first]} | "
          f"other steps median={statistics.median(rs):.1f}ms p90={rs[int(len(rs) * 0.9)]:.1f}ms max={rs[-1]:.0f}ms | "
          f"ms/step incl. gap={statistics.median(total):.1f} | cpu {cpu:.1f}s | width now {win.width()}")
    print(f"  on screen: first step {[round(x) for x in vis_first]} ms | other steps median={statistics.median(vr):.0f}ms "
          f"p90={vr[int(len(vr) * 0.9)]:.0f}ms max={vr[-1]:.0f}ms | frames={len(frames)}")
    win.frameSwapped.disconnect(on_frame)
    bridge.cleanup()
    win.close()
    del win
    engine.deleteLater()
    pump(app, 0.3)


STALLS: list = []


def main():
    os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
    app = QApplication.instance() or QApplication(sys.argv)
    tb = "user-config" if args.user_config else "user" if args.user_toolbar else ("all" if args.all_toolbar else "default")
    print(f"root={ROOT.name} version={cfg_mod.APP_VERSION} toolbar={tb}")
    for cinema in ([False, True] if args.mode == "both" else [args.mode == "cinema"]):
        run(app, cinema)
    print(f"RESIZE_STALLS={sum(STALLS)}")
    if sum(STALLS) == 0:
        print("ALL_RESIZE_NO_STALL")


if __name__ == "__main__":
    main()
