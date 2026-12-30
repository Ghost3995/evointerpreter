"""螢幕鎖著才跑會開真視窗的測試（測試視窗不要打擾正在用電腦的人）。

  .venv\\Scripts\\python.exe tests\\run_when_locked.py [--state 檔案] [--only a.py,b.py] [--compare 舊版資料夾]
  --compare：每一項跑完，同一項也在舊版（git worktree）跑一次，同樣放到測試用螢幕 —— 分辨「這版弄壞的」和「測試環境造成的」

- run_all 在有人用電腦時略過的那些（會開真視窗、移動真的滑鼠、播測試音）一項一項跑；先跑 test_test_screen.py（真視窗讀回在測試用螢幕），沒過就整個停。
- 等鎖螢幕：Windows 的工作階段通知（WTSRegisterSessionNotification，接在一個看不見的 message-only 視窗上；不輪詢）。
- 一解鎖：立刻結束正在跑的那一項（整個子行程樹），那一項下次重跑；已跑完的結果記在狀態檔，下次鎖螢幕接著跑。
- 全部跑完才結束，印總表；狀態檔留著（tests/_artifacts/locked_run.json）。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import env_check  # noqa: E402
import locked_sim  # noqa: E402
import qt_test_screen  # noqa: E402

WM_WTSSESSION_CHANGE, WTS_SESSION_LOCK, WTS_SESSION_UNLOCK = 0x02B1, 0x7, 0x8
WM_APP_DONE = 0x8001
HWND_MESSAGE = wt.HWND(-3)


def load_run_all():
    import importlib.util

    spec = importlib.util.spec_from_file_location("run_all_mod", ROOT / "tests" / "run_all.py")
    mod = importlib.util.module_from_spec(spec)
    argv, sys.argv = sys.argv, ["run_all.py"]
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.argv = argv
    return mod


def wanted(ra, only: list[str]) -> list[tuple]:
    out = []
    for name, _slow, *_q in ra.TESTS:
        if only and name not in only:
            continue
        if name in ra.REAL_CURSOR_TESTS or name in ra.PRESENT_HARDWARE or ra.opens_real_windows(name):
            out.append(name)
    # 先確認視窗會在測試用螢幕
    return ["test_test_screen.py"] + [n for n in out if n != "test_test_screen.py"]


def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


class Runner:
    def __init__(self, ra, names, state_path: Path, compare: Path | None = None):
        self.ra, self.state_path = ra, state_path
        self.jobs = []  # (狀態檔的鍵, repo, 檔名)
        for n in names:
            self.jobs.append((n, ROOT, n))
            if compare is not None and (compare / "tests" / n).exists():
                self.jobs.append(("old:" + n, compare, n))
        self.names = [j[0] for j in self.jobs]
        self.state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        self.proc = None
        self.thread = None
        self.stop = threading.Event()
        self.hwnd = None
        self.u = ctypes.windll.user32

    def save(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".part")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def remaining(self):
        return [j for j in self.jobs if j[0] not in self.state]

    def start(self):
        if self.thread is not None and self.thread.is_alive():
            return
        self.stop.clear()
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()

    def halt(self):
        self.stop.set()
        p = self.proc
        if p is not None and p.poll() is None:
            kill_tree(p.pid)
            print(f"{time.strftime('%H:%M:%S')} 解鎖：停下，剩下的等下次鎖螢幕", flush=True)

    def _work(self):
        display = locked_sim.DisplayOn()  # v3.73：螢幕關掉時 Qt 不畫、不排版
        try:
            self._run_jobs(display)
        finally:
            display.close()

    def _run_jobs(self, display):
        env = dict(os.environ)
        for k in ("TLT_SIM_INPUT", "TLT_NO_REAL_WINDOWS"):
            env.pop(k, None)
        env["TLT_QUIET_NOTIFY"] = "1"
        env[qt_test_screen.ENV] = env.get(qt_test_screen.ENV) or "auto"  # 舊版資料夾不在 tests\\ 底下：靠環境變數裝上
        for key, repo, name in self.remaining():
            if self.stop.is_set():
                return
            need = self.ra.GPU_TIMING_TESTS.get(name)
            why = env_check.gpu_busy(need) if need else ""
            if why:
                self.state[key] = {"result": "ENV", "detail": [why]}
                self.save()
                continue
            display.wake()
            t0 = time.monotonic()
            print(f"{time.strftime('%H:%M:%S')} ▶ {key}", flush=True)
            self.proc = subprocess.Popen([sys.executable, str(repo / "tests" / name)], cwd=repo, env=env,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                         encoding="utf-8", errors="replace")
            try:
                out, _ = self.proc.communicate(timeout=self.ra.TIMEOUTS.get(name, 600))
            except subprocess.TimeoutExpired:
                kill_tree(self.proc.pid)
                out = "timeout"
            rc = self.proc.returncode
            self.proc = None
            if self.stop.is_set():  # 被解鎖打斷：這一項不算，下次重跑
                return
            ok = rc == 0 and re.search(r"ALL_\w+_PASSED", out or "") is not None
            fails = [ln.strip() for ln in (out or "").splitlines() if ln.strip().startswith(("FAIL", "[FAIL]"))]
            if not ok and not fails:
                fails = [f"exit code {rc}"] + (out or "").strip().splitlines()[-4:]
            res = "PASS" if ok else "FAIL"
            if not ok and need and env_check.gpu_busy(need):
                res = "ENV"
            self.state[key] = {"result": res, "dt": round(time.monotonic() - t0, 1), "detail": fails[:8]}
            self.save()
            print(f"{time.strftime('%H:%M:%S')}   {res} {key} ({self.state[key]['dt']} s)", flush=True)
            if key == "test_test_screen.py" and not ok:
                print("測試視窗沒辦法放到測試用螢幕：其他會開視窗的測試都不跑", flush=True)
                self.state["_aborted"] = True
                self.save()
                break
        self.u.PostMessageW(self.hwnd, WM_APP_DONE, 0, 0)

    def loop(self):
        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        u = self.u
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.CreateWindowExW.restype = wt.HWND
        u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wt.HWND, wt.HANDLE, wt.HANDLE, ctypes.c_void_p]
        u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]

        def proc(hwnd, msg, wp, lp):
            if msg == WM_WTSSESSION_CHANGE:
                if wp == WTS_SESSION_LOCK:
                    print(f"{time.strftime('%H:%M:%S')} 鎖螢幕：開始／接著跑（剩 {len(self.remaining())} 項）", flush=True)
                    self.start()
                elif wp == WTS_SESSION_UNLOCK:
                    self.halt()
            elif msg == WM_APP_DONE:
                u.PostQuitMessage(0)
            return u.DefWindowProcW(hwnd, msg, wp, lp)

        self._proc_ref = WNDPROC(proc)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                        ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                        ("lpszClassName", wt.LPCWSTR)]

        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc_ref
        wc.hInstance = ctypes.windll.kernel32.GetModuleHandleW(None)
        wc.lpszClassName = "TltLockedRunner"
        u.RegisterClassW(ctypes.byref(wc))
        self.hwnd = u.CreateWindowExW(0, "TltLockedRunner", "", 0, 0, 0, 0, 0, HWND_MESSAGE, None, wc.hInstance, None)
        wts = ctypes.windll.wtsapi32
        wts.WTSRegisterSessionNotification.argtypes = [wt.HWND, wt.DWORD]
        if not wts.WTSRegisterSessionNotification(self.hwnd, 0):  # NOTIFY_FOR_THIS_SESSION
            print("工作階段通知註冊失敗", flush=True)
            return 2
        if not self.remaining():
            print("都跑過了", flush=True)
        elif locked_sim.screen_locked():
            print(f"{time.strftime('%H:%M:%S')} 現在就鎖著：開始跑（{len(self.remaining())} 項）", flush=True)
            self.start()
        else:
            print(f"{time.strftime('%H:%M:%S')} 等鎖螢幕（{len(self.remaining())} 項）", flush=True)
        msg = wt.MSG()
        if self.remaining():
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        wts.WTSUnRegisterSessionNotification(self.hwnd)
        return 0


def summary(state: dict, names: list[str]) -> int:
    print("\n=== 螢幕鎖著跑的測試 ===")
    bad = 0
    for n in names:
        r = state.get(n)
        if r is None:
            print(f"  —    {n}（沒跑）")
            continue
        print(f"  {r['result']:4} {n}")
        if r["result"] == "FAIL":
            bad += 1
            for d in r.get("detail", [])[:6]:
                print("         " + d)
    print(f"失敗 {bad} 項" if bad else "全部通過（ENV＝顯示卡忙，不算失敗）")
    return 1 if bad or state.get("_aborted") else 0


def main() -> int:
    args = sys.argv[1:]
    state_path = ROOT / "tests" / "_artifacts" / "locked_run.json"
    only: list[str] = []
    compare = None
    if "--compare" in args:
        compare = Path(args[args.index("--compare") + 1])
    if "--state" in args:
        state_path = Path(args[args.index("--state") + 1])
    if "--only" in args:
        only = args[args.index("--only") + 1].split(",")
    qt_test_screen.install()
    ra = load_run_all()
    names = wanted(ra, only)
    r = Runner(ra, names, state_path, compare)
    rc = r.loop()
    return rc or summary(r.state, r.names)


if __name__ == "__main__":
    sys.exit(main())
