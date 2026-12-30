"""v3.39.1 測試：拉視窗邊框會卡 1 秒（#66）。

原因：app 用 basic render loop（UI 執行緒自己畫），Qt 的 D3D11 每一格先等交換鏈的 frame latency waitable object，
最多等 1 秒；拉邊框時交換鏈一直改大小，訊號常常不來，整個視窗卡 1 秒。3.38.2 一樣會（從 3.1 就是 basic loop），
跟 3.39 的工具列排列無關。修法：建立視窗前設 QT_D3D_MAX_FRAME_LATENCY=0。

A 一定跑：create_overlay_engine 在畫第一格之前設好；entry.py 在載入 PySide6 之前設好；使用者自己設的值不蓋掉。
B 真視窗（螢幕解鎖才會畫）：tools/resize_cost_bench.py 開真的 QML 視窗（basic loop、兩種模式、工具列全開），
  另一條執行緒用 SetWindowPos 一次 1 px 慢慢拉（跟使用者拉邊框一樣走 Windows → Qt），UI 執行緒回應超過 300 ms 算卡一次，
  要 0 次（舊版 6 次手勢裡通常 5–9 次）。螢幕鎖著 Qt 不畫，這段列為待解鎖時再跑。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

FAILS: list = []
PASSES = 0


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"[OK] {name}")
    else:
        FAILS.append(name)
        print(f"[FAIL] {name} {detail}"[:600])


def section_a_env():
    code = (
        "import os, sys, tempfile\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "os.environ.pop('QT_D3D_MAX_FRAME_LATENCY', None)\n"
        "os.environ['QSG_RENDER_LOOP'] = 'basic'\n"
        "import app.config as c\n"
        "d = Path(tempfile.mkdtemp()); c.USER_DATA_DIR, c.CONFIG_PATH = d, d / 'config.json'\n"
        "from PySide6.QtWidgets import QApplication\n"
        "from app.ui_overlay import create_overlay_engine\n"
        "app = QApplication(sys.argv)\n"
        "from app import hotkeys as hk\n"
        "cfg = c.AppConfig(); cfg.wizard_done = True; cfg.hotkeys = {a: '' for a in hk.DEFAULT_HOTKEYS}\n"
        "engine, bridge = create_overlay_engine(app, cfg)\n"
        "print('LATENCY=' + str(os.environ.get('QT_D3D_MAX_FRAME_LATENCY')), flush=True)\n"
        f"sys.path.insert(0, {str(ROOT / 'tests')!r}); import quick_exit; bridge.cleanup(); quick_exit.end_process(0)\n"
    )
    env = dict(os.environ, TLT_QUIET_NOTIFY="1")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120, env=env)
    m = re.search(r"LATENCY=(\S+)", r.stdout)
    check("拉邊框卡 1 秒：建視窗時已關掉 D3D11 的 frame latency 等待（QT_D3D_MAX_FRAME_LATENCY=0）",
          m is not None and m.group(1) == "0", (r.stdout[-300:], r.stderr[-300:]))

    src = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    i_env = src.find('os.environ.setdefault("QT_D3D_MAX_FRAME_LATENCY", "0")')
    i_qt = src.find("from PySide6")
    check("拉邊框卡 1 秒：entry.py 在載入 PySide6 之前就設好", 0 <= i_env < i_qt, (i_env, i_qt))

    ui = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    body = ui[ui.find("def create_overlay_engine"):]
    check("使用者自己設的 QT_D3D_MAX_FRAME_LATENCY 不蓋掉（setdefault）",
          "os.environ.setdefault(D3D_FRAME_LATENCY_ENV" in body[:800] and "os.environ[D3D_FRAME_LATENCY_ENV]" not in ui)


def section_b_real_window():
    try:
        from locked_sim import screen_locked
        locked = bool(screen_locked())
    except Exception:
        locked = False
    if locked:
        print("[SKIP] 螢幕鎖著 Qt 不畫：真視窗慢慢拉邊框的卡頓檢查待解鎖時再跑（tools/resize_cost_bench.py）")
        return
    env = dict(os.environ, TLT_QUIET_NOTIFY="1")
    env.pop("QT_D3D_MAX_FRAME_LATENCY", None)
    cmd = [sys.executable, str(ROOT / "tools" / "resize_cost_bench.py"), "--mode", "both", "--all-toolbar",
           "--size", "880x760", "--pos=40,40", "--gestures", "6", "--steps", "60", "--px", "1", "--gap", "16"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, env=env)
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith(("normal", "cinema", "  UI", "RESIZE"))]
    print("\n".join(ln[:200] for ln in lines))
    m = re.search(r"RESIZE_STALLS=(\d+)", r.stdout)
    check("真視窗（工具列全開、兩種模式）一次 1 px 慢慢拉邊框：UI 沒有卡超過 0.3 秒",
          m is not None and int(m.group(1)) == 0 and "ALL_RESIZE_NO_STALL" in r.stdout, (m and m.group(1), r.stderr[-400:]))


def main() -> int:
    section_a_env()
    section_b_real_window()
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        return 1
    print("ALL_V3391_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
