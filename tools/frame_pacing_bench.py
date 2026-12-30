"""關掉 D3D11 frame latency 等待（v3.39.1，#66）有沒有副作用：畫面每秒幾格、每格間隔穩不穩、CPU／GPU 用量。

開真的 QML 視窗（basic render loop，跟 app 一樣），三段各 --secs 秒：
  idle   ：什麼都不動（應該幾乎不畫）
  busy   ：每一格畫完馬上要下一格（像導讀動畫、淡入淡出一直在動），量 fps、格間隔 p50/p99、超過 2 格的跳格數
  resize ：另一條執行緒一次 1 px 慢慢改寬度，量 UI 卡超過 300 ms 的次數
CPU = 這個行程的 CPU 時間；GPU = Windows 效能計數器「GPU Engine」裡這個行程所有引擎的使用率總和（typeperf，每秒一筆）。
用 --latency default|0 比較（default = 不設環境變數 = Qt 原本的等待）。螢幕要解鎖（鎖著 Qt 不畫）。

    .venv/Scripts/python.exe tools/frame_pacing_bench.py --latency default
    .venv/Scripts/python.exe tools/frame_pacing_bench.py --latency 0
"""
from __future__ import annotations

import argparse
import ctypes
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--latency", default="0")
ap.add_argument("--secs", type=float, default=12.0)
ap.add_argument("--cinema", action="store_true")
ap.add_argument("--pos", default="60,60", help="window position X,Y (logical px): pick the monitor")
args = ap.parse_args()

os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ.pop("QT_D3D_MAX_FRAME_LATENCY", None)
if args.latency != "default":
    os.environ["QT_D3D_MAX_FRAME_LATENCY"] = args.latency
os.environ["TLT_QUIET_NOTIFY"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app.config as cfg_mod  # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="tlt_pace_"))
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = _tmp, _tmp / "config.json"

from PySide6.QtCore import QEventLoop  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import hotkeys as hk  # noqa: E402
from app import ui_overlay  # noqa: E402



def _guard_env():
    """--latency default：create_overlay_engine 會設成 0，視窗第一次畫之前拿掉，Qt 照原本的方式等。"""
    os.environ.pop("QT_D3D_MAX_FRAME_LATENCY", None)


user32 = ctypes.WinDLL("user32")
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM, ctypes.c_uint, ctypes.c_uint,
                                       ctypes.POINTER(ctypes.c_size_t)]


def gpu_sampler(pid, out, stop):
    """typeperf 每秒一筆：這個行程所有 GPU 引擎的使用率總和（%）。"""
    q = rf"\GPU Engine(pid_{pid}_*)\Utilization Percentage"
    p = subprocess.Popen(["typeperf", q, "-si", "1"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        for line in p.stdout:
            if stop.is_set():
                break
            parts = [x.strip('"') for x in line.strip().split('","')]
            if len(parts) > 1 and parts[0][:2].isdigit():
                try:
                    out.append((time.perf_counter(), sum(float(x) for x in parts[1:] if x)))
                except ValueError:
                    pass
    finally:
        p.kill()


def pump(app, s):
    end = time.monotonic() + s
    while time.monotonic() < end:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 5)


def main():
    app = QApplication(sys.argv)
    cfg = cfg_mod.AppConfig()
    cfg.wizard_done, cfg.close_action = True, "exit"
    cfg.subtitle_mode = bool(args.cinema)
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    px, py = (int(v) for v in args.pos.split(","))
    cfg.window_x = cfg.subtitle_x = px
    cfg.window_y = cfg.subtitle_y = py
    cfg.window_w, cfg.window_h, cfg.subtitle_w, cfg.subtitle_h = 880, 700, 880, 260
    if args.latency == "default":
        _guard_env()
    engine, bridge = ui_overlay.create_overlay_engine(app, cfg)
    if args.latency == "default":
        _guard_env()
    win = engine.rootObjects()[0]
    bridge.set_ready_state(True)
    win.show()
    pump(app, 1.5)
    frames = []
    win.frameSwapped.connect(lambda: frames.append(time.perf_counter()))
    gpu, stop = [], threading.Event()
    threading.Thread(target=gpu_sampler, args=(os.getpid(), gpu, stop), daemon=True).start()
    pump(app, 2.5)  # typeperf start-up
    res = {}

    def phase(name, body):
        f0, c0, t0 = len(frames), time.process_time(), time.perf_counter()
        extra = body()
        t1 = time.perf_counter()
        fr = [t for t in frames[f0:] if t0 <= t <= t1]
        iv = sorted((b - a) * 1000 for a, b in zip(fr, fr[1:]))
        g = [v for ts, v in gpu if t0 + 1 <= ts <= t1]
        res[name] = dict(fps=len(fr) / (t1 - t0), p50=iv[len(iv) // 2] if iv else 0, p99=iv[int(len(iv) * 0.99)] if iv else 0,
                         skips=sum(1 for x in iv if x > 25), cpu=(time.process_time() - c0) / (t1 - t0) * 100,
                         gpu=statistics.mean(g) if g else -1, **(extra or {}))

    phase("idle", lambda: pump(app, args.secs))

    def busy():
        on = [True]
        win.frameSwapped.connect(lambda: on[0] and win.update())
        win.update()
        pump(app, args.secs)
        on[0] = False
    phase("busy", busy)

    def resize():
        hwnd, res_ = int(win.winId()), ctypes.c_size_t()
        stalls, done = [], threading.Event()
        w0 = round(win.width() * win.devicePixelRatio())
        h0 = round(win.height() * win.devicePixelRatio())

        def worker():
            end = time.perf_counter() + args.secs
            i = 0
            while time.perf_counter() < end:
                w = w0 - (i % 120 if (i // 120) % 2 == 0 else 120 - i % 120)
                t0 = time.perf_counter()
                user32.SetWindowPos(hwnd, None, 0, 0, w, h0, 0x16)
                user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 2, 5000, ctypes.byref(res_))
                dt = time.perf_counter() - t0
                if dt > 0.3:
                    stalls.append(dt)
                time.sleep(max(0, 0.016 - dt))
                i += 1
            done.set()
        threading.Thread(target=worker, daemon=True).start()
        while not done.is_set():
            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 5)
        return {"stalls": len(stalls)}
    phase("resize", resize)
    stop.set()
    print(f"latency={args.latency} mode={'cinema' if args.cinema else 'normal'} pos={args.pos}")
    for k, v in res.items():
        print(f"  {k:6s} fps={v['fps']:5.1f} frame p50={v['p50']:5.1f}ms p99={v['p99']:5.1f}ms long(>25ms)={v['skips']:3d} "
              f"cpu={v['cpu']:5.1f}% gpu={v['gpu']:5.1f}%" + (f" stalls={v['stalls']}" if "stalls" in v else ""))
    sys.stdout.flush()
    bridge.cleanup()
    os._exit(0)


if __name__ == "__main__":
    main()
