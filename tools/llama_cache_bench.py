"""v3.59：AI 離線翻譯（llama-server）跑久了記憶體一直長，是不是它的句子快取（--cache-ram，預設上限 8192 MiB）。

  python -I tools/llama_cache_bench.py --arms default,0,256 [--n 600] [--cpu]

每一組：開一個新的 llama-server（跟 App 一樣的參數，再加 --cache-ram N；default = 不加），照會議的樣子送
「前半句（預覽）→ 整句（定稿）」，句子用 FLORES-200 devtest 英文（tests/_artifacts，CC BY-SA 4.0），
每 100 個請求記一次子程式的記憶體（工作集＋私人配置），整句的翻譯時間取中位數與 p90。
--cpu：用 CPU 版 llama.cpp（這台顯示卡被使用者的 LM Studio 模型占著時）。
結果：tests/_artifacts/llama_cache_<arm>.json，最後一行 CACHE_RESULT {json}。
v3.67：一組可以是幾個選項用 + 連起來：數字 = --cache-ram N；lmnone／lmdio = --load-mode none／dio（不用 mmap）；npN = -np N；cN = -c N
（後面的值蓋過 App 的）。另外記就緒秒數、獨占記憶體（USS）與顯示卡記憶體（啟動前後的差）。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ART = ROOT / "tests" / "_artifacts"
FLORES = ART / "flores200_dl" / "flores200_dataset" / "devtest" / "eng_Latn.devtest"
LLAMA_CPU = ART / "igpu_bench" / "llama_cpu" / "llama-server.exe"


def arm_flags(arm: str) -> list:
    out = []
    for tok in arm.split("+"):
        if tok in ("", "default"):
            continue
        if tok.isdigit():
            out += ["--cache-ram", tok]
        elif tok in ("lazy", "eager"):  # CUDA_MODULE_LOADING（環境變數，由 popen 帶進去）
            out += ["ENV:CUDA_MODULE_LOADING=" + tok.upper()]
        elif tok.startswith("lm"):  # lmnone / lmdio / lmmmap：--load-mode
            out += ["-lm", tok[2:]]
        elif tok.startswith("np") and tok[2:].isdigit():
            out += ["-np", tok[2:]]
        elif tok.startswith("c") and tok[1:].isdigit():
            out += ["-c", tok[1:]]
        else:
            raise SystemExit(f"不認得的選項：{tok}")
    return out


def _vram_mb() -> float:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout
        return float(out.split()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return float("nan")


def run_arm(arm: str, n: int, cpu: bool) -> dict:
    import psutil

    from app import local_mt

    extra = arm_flags(arm)
    popen0 = subprocess.Popen

    def popen(args, *a, **k):
        if isinstance(args, list) and any(str(x).endswith("llama-server.exe") for x in args[:1]):
            args = list(args) + [x for x in extra if not x.startswith("ENV:")]
            envs = [x[4:].split("=", 1) for x in extra if x.startswith("ENV:")]
            if envs:
                k["env"] = dict(k.get("env") or os.environ, **{a: b for a, b in envs})
        return popen0(args, *a, **k)

    local_mt.subprocess.Popen = popen
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"
    eng = local_mt.HymtEngine(base)
    eng._save_manifest = lambda data: None  # 不寫回安裝版
    if cpu:
        local_mt.CPU_MAX_MEDIAN_S = 99.0
        eng.cmd_override = [str(LLAMA_CPU)]
        eng.installed_runtime = lambda: "cpu"
    vram0 = _vram_mb()
    t_start = time.monotonic()
    eng.start_async(threads=2)
    if not eng.wait_ready(400):
        raise SystemExit(f"沒有就緒：{eng.state()}")
    ready_s = time.monotonic() - t_start
    proc = psutil.Process(eng._server.proc.pid)
    fi = proc.memory_full_info()
    at_ready = {"ready_s": round(ready_s, 2), "uss_ready_mb": round(fi.uss / 1048576), "rss_ready_mb": round(fi.rss / 1048576),
                "priv_ready_mb": round(fi.private / 1048576), "vram_mb": round(_vram_mb() - vram0)}
    print(f"  {arm}: {at_ready}", flush=True)
    lines = [x.strip() for x in FLORES.read_text(encoding="utf-8").splitlines() if x.strip()][:n]
    mem, lat = [], []
    k = 0

    def sample():
        m = proc.memory_info()
        mem.append({"req": k, "rss_mb": round(m.rss / 1048576, 1), "priv_mb": round(getattr(m, "private", m.rss) / 1048576, 1)})

    sample()
    t_all = time.monotonic()
    for s in lines:
        words = s.split()
        if len(words) >= 8:  # 預覽：前半句
            eng.translate(" ".join(words[: len(words) // 2]), "en", "zh-TW", interim=True)
            k += 1
        t0 = time.monotonic()
        eng.translate(s, "en", "zh-TW")
        lat.append(time.monotonic() - t0)
        k += 1
        if k // 100 != (k - 2) // 100:
            sample()
            print(f"  {arm}: {mem[-1]}", flush=True)
    sample()
    lat.sort()
    fi = proc.memory_full_info()
    res = {"arm": arm, **at_ready, "uss_end_mb": round(fi.uss / 1048576), "requests": k, "sentences": len(lines), "took_s": round(time.monotonic() - t_all, 1),
           "lat_median_s": round(statistics.median(lat), 3), "lat_p90_s": round(lat[int(len(lat) * 0.9)], 3),
           "rss_start_mb": mem[0]["rss_mb"], "rss_end_mb": mem[-1]["rss_mb"], "rss_peak_mb": max(m["rss_mb"] for m in mem),
           "priv_start_mb": mem[0]["priv_mb"], "priv_end_mb": mem[-1]["priv_mb"], "priv_peak_mb": max(m["priv_mb"] for m in mem),
           "runtime": "cpu" if cpu else eng.installed_runtime(), "samples": mem}
    eng.stop()
    local_mt.subprocess.Popen = popen0
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", default="default,0,256")
    ap.add_argument("--n", type=int, default=600)
    ap.add_argument("--cpu", action="store_true")
    a = ap.parse_args()
    for arm in a.arms.split(","):
        res = run_arm(arm.strip(), a.n, a.cpu)
        (ART / f"llama_cache_{res['arm']}.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        print("CACHE_RESULT " + json.dumps({k: v for k, v in res.items() if k != "samples"}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
