"""v3.67：量啟動時間與閒置資源（藍圖 3.67「先量再決定」）。

每一輪：把要比的版本（git 版本或目前的工作目錄）放到一個暫存資料夾，用 venv 的 Python 啟動真的字幕程式
（開發模式：設定、紀錄都在那個暫存資料夾，不碰這台電腦裝好的程式與設定），讀它自己的紀錄等到
「window loaded」「ready to translate」，然後不監聽、放著 IDLE_S 秒，每秒量整個程式（含子行程）的
CPU、記憶體、執行緒數與顯示卡記憶體，最後把它關掉。新舊交錯跑，先確認顯示卡沒在忙（tests/env_check.py）。

用法：
  python tools/startup_idle_bench.py --refs v3.66.0 WORK --rounds 5 [--idle 60] [--json out.json]
  WORK = 目前工作目錄的 app/。離線模型用這台電腦裝好的（唯讀用，資料夾連結），音訊小幫手用 repo 的。
只輸出數字，不輸出設定內容或任何會議資料。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tarfile
import io
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PY = ROOT / ".venv" / "Scripts" / "python.exe"
SCRATCH = Path(os.environ.get("TLT_BENCH_DIR", str(ROOT / "tests" / "_artifacts" / "startup_bench")))
INSTALLED_MODELS = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"
READY_TIMEOUT_S = 120.0
IMPORTTIME = False  # --importtime：把 python -X importtime 的輸出存到 importtime_<ref>.txt

# 跟這台電腦裝好的程式一樣的基本設定（不含金鑰、名字、裝置）
BASE_CONFIG = {
    "first_run": False,
    "translator_provider": "auto_best",
    "whisper_model": "large-v3-turbo",
    "whisper_device": "auto",
    "ui_language": "zh",
    "audio_mode": "system_loopback",
    "whats_new_seen": "9.9",
    "auto_start_meeting": False,
    "check_updates": False,
}


def make_tree(spec: str, extra_cfg: dict) -> Path:
    """spec = 版本[:模組.常數=值,…]，例如 WORK:vad_asr.LOCAL_FIRST_MODEL=False（只改暫存那份的常數，量單一項的效果）。"""
    import re

    ref, _, sets = spec.partition(":")
    tag = re.sub(r"[^\w.-]+", "_", spec)  # 不能有 =（cmd 的 mklink 會讀錯）
    tree = SCRATCH / f"tree_{tag}"
    if tree.exists():
        _rmtree(tree)
    tree.mkdir(parents=True)
    if ref == "WORK":
        shutil.copytree(ROOT / "app", tree / "app", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(ROOT / "launcher.py", tree / "launcher.py")
    else:
        data = subprocess.run(["git", "archive", ref, "app", "launcher.py"], cwd=ROOT, capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            tf.extractall(tree, filter="data")
    for item in filter(None, sets.split(",")):
        name, val = item.split("=", 1)
        mod, const = name.rsplit(".", 1)
        f = tree / "app" / f"{mod}.py"
        text, n = re.subn(rf"(?m)^{re.escape(const)} = .*$", f"{const} = {val}", f.read_text(encoding="utf-8"))
        if n != 1:
            raise SystemExit(f"{mod}.py 找不到 {const}")
        f.write_text(text, encoding="utf-8")
    _junction(tree / "audio_helper", ROOT / "audio_helper")
    if INSTALLED_MODELS.is_dir():
        _junction(tree / "offline_models", INSTALLED_MODELS)
    cfg = dict(BASE_CONFIG)
    cfg.update(extra_cfg)
    (tree / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    return tree


def _junction(link: Path, target: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=True)


def _rmtree(p: Path) -> None:
    for j in ("audio_helper", "offline_models"):
        q = p / j
        if q.exists():
            os.rmdir(q)  # 只拿掉連結，不動裡面的東西
    shutil.rmtree(p, ignore_errors=True)


_SEEN: dict = {}


def _tree_procs(root: psutil.Process):
    """同一個 pid 用同一個 Process 物件（cpu_percent 要跟上一次比）。"""
    try:
        found = [root] + root.children(recursive=True)
    except psutil.Error:
        found = [root]
    return [_SEEN.setdefault(p.pid, p) for p in found]


def _gpu_used_mb() -> float:
    """整張顯示卡用掉的記憶體（Windows 上 nvidia-smi 不給每個程式的數字，所以量啟動前後的差）。"""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout
        return float(out.split()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return float("nan")


def _wait_line(log: Path, key: str, start: float, proc: subprocess.Popen) -> float:
    pos = 0
    while time.monotonic() - start < READY_TIMEOUT_S:
        if proc.poll() is not None:
            raise RuntimeError(f"程式提前結束（exit {proc.returncode}）")
        if log.exists():
            with log.open("r", encoding="utf-8", errors="replace") as f:
                f.seek(pos)
                chunk = f.read()
                pos = f.tell()
            for line in chunk.splitlines():
                if f"Startup: {key}" in line:
                    return float(line.split(f"Startup: {key} ")[1].split("s after")[0])
        time.sleep(0.2)
    raise TimeoutError(key)


def one_run(ref: str, idle_s: float, extra_cfg: dict) -> dict:
    tree = make_tree(ref, extra_cfg)
    log = tree / "logs" / "translator.log"
    env = dict(os.environ, TLT_QUIET_NOTIFY="1", PYTHONDONTWRITEBYTECODE="1")
    errf = subprocess.DEVNULL
    if IMPORTTIME:
        env["PYTHONPROFILEIMPORTTIME"] = "1"
        errf = (SCRATCH / f"importtime_{ref.replace('/', '_')}.txt").open("w", encoding="utf-8")
    gpu0 = _gpu_used_mb()
    _SEEN.clear()
    start = time.monotonic()
    proc = subprocess.Popen([str(PY), str(tree / "launcher.py")], cwd=str(tree), env=env,
                            stdout=subprocess.DEVNULL, stderr=errf,
                            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    res = {"ref": ref}
    try:
        res["window_s"] = _wait_line(log, "window loaded", start, proc)
        if '"first frame"' in (tree / "app" / "entry.py").read_text(encoding="utf-8"):  # 3.66 以前沒有這行紀錄
            res["frame_s"] = _wait_line(log, "first frame", start, proc)
        else:
            res["frame_s"] = float("nan")
        res["ready_s"] = _wait_line(log, "ready to translate", start, proc)
        text = log.read_text(encoding="utf-8", errors="replace")
        res["stages"] = [ln.split("Startup: ", 1)[1] for ln in text.splitlines() if "Startup: " in ln]
        res["stages"] += [ln.split("Startup timing: ", 1)[1] for ln in text.splitlines() if "Startup timing: " in ln]
        for key in ("ASR load timing", "Prepare timing"):
            hit = [ln for ln in text.splitlines() if key in ln]
            if hit:
                res[key] = hit[-1].split(": ", 2)[-1][:240]
        root = psutil.Process(proc.pid)
        time.sleep(3.0)  # 剛就緒的收尾（第一次辨識、背景暖機）不算閒置
        procs = _tree_procs(root)
        for p in procs:
            try:
                p.cpu_percent(None)
            except psutil.Error:
                pass
        cpu, rss, priv, thr, names = [], [], [], [], set()
        t_end = time.monotonic() + idle_s
        while time.monotonic() < t_end:
            time.sleep(1.0)
            procs = _tree_procs(root)
            c = r = pv = t = 0.0
            for p in procs:
                try:
                    c += p.cpu_percent(None)
                    mi = p.memory_full_info() if hasattr(p, "memory_full_info") else p.memory_info()
                    r += mi.rss
                    pv += getattr(mi, "private", getattr(mi, "vms", 0))
                    t += p.num_threads()
                    names.add(p.name())
                except psutil.Error:
                    pass
            cpu.append(c / 100.0)
            rss.append(r / 2**20)
            priv.append(pv / 2**20)
            thr.append(t)
        res["idle_cores_avg"] = statistics.mean(cpu[1:]) if len(cpu) > 1 else float("nan")
        res["idle_cores_p90"] = sorted(cpu)[int(0.9 * (len(cpu) - 1))] if cpu else float("nan")
        res["idle_rss_mb"] = statistics.median(rss)
        res["idle_private_mb"] = statistics.median(priv)
        res["threads"] = statistics.median(thr)
        res["gpu_mb"] = _gpu_used_mb() - gpu0
        res["procs"] = sorted(names)
        per = {}
        for p in _tree_procs(root):
            try:
                mi = p.memory_full_info()
                d = per.setdefault(p.name(), [0.0, 0.0, 0.0, 0.0])
                d[0] += mi.rss / 2**20
                d[1] += mi.uss / 2**20
                d[2] += mi.private / 2**20
                d[3] += p.num_threads()
            except psutil.Error:
                pass
        res["per_proc"] = {k: [round(x) for x in v] for k, v in per.items()}  # [rss MB, uss MB（獨占）, private MB（認列）, threads]
        try:
            mods = [m.path.lower() for m in root.memory_maps()]
            res["big_dlls"] = sorted({Path(m).name for m in mods if any(x in m for x in ("torch", "cublas", "cudnn", "ctranslate2", "onnxruntime", "qt6"))})[:40]
        except psutil.Error:
            pass
    finally:
        for p in reversed(_tree_procs(psutil.Process(proc.pid))) if proc.poll() is None else []:
            try:
                p.kill()
            except psutil.Error:
                pass
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pass
        time.sleep(2.0)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refs", nargs="+", default=["WORK"])
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--idle", type=float, default=60.0)
    ap.add_argument("--cfg", default="{}", help="額外設定（JSON）")
    ap.add_argument("--json")
    ap.add_argument("--importtime", action="store_true")
    a = ap.parse_args()
    global IMPORTTIME
    IMPORTTIME = a.importtime
    from tests import env_check

    busy = env_check.gpu_busy(need_free_gb=3.0)
    if busy:
        print(busy)
        return 2
    extra = json.loads(a.cfg)
    rows = []
    for r in range(a.rounds):
        for ref in a.refs:
            res = one_run(ref, a.idle, extra)
            res["round"] = r
            rows.append(res)
            if a.json:  # 每輪都寫，跑到一半出錯也留得住
                Path(a.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
            print(json.dumps({k: (round(v, 3) if isinstance(v, float) else v) for k, v in res.items()}, ensure_ascii=False), flush=True)
    print("== 中位數")
    for ref in a.refs:
        sel = [x for x in rows if x["ref"] == ref and "ready_s" in x]
        if not sel:
            continue
        med = {k: statistics.median(x.get(k, float("nan")) for x in sel) for k in ("window_s", "frame_s", "ready_s", "idle_cores_avg", "idle_cores_p90",
                                                                     "idle_rss_mb", "idle_private_mb", "threads", "gpu_mb")}
        print(ref, json.dumps({k: round(v, 3) for k, v in med.items()}))
    if len(a.refs) == 2:
        old, new = a.refs
        for k in ("window_s", "frame_s", "ready_s", "idle_cores_avg", "idle_private_mb"):
            o = [x[k] for x in rows if x["ref"] == old]
            n = [x[k] for x in rows if x["ref"] == new]
            print(f"{k}: 每輪 (新−舊)/舊 中位數 {env_check.relative_gap(o, n)}")
    if a.json:
        Path(a.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    for t in SCRATCH.glob("tree_*"):
        _rmtree(t)
    return 0


if __name__ == "__main__":
    sys.exit(main())
