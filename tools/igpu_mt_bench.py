"""內顯跑 Hy-MT3 翻譯的速度（v3.28，只量測，不改 App）。

App 的 AI 離線翻譯（Hy-MT3-1.8B Q4 + llama.cpp llama-server）沒有 NVIDIA 時用 CPU 版。這支量：同一個模型、同一批句子，
llama.cpp 的 Vulkan 版跑在內顯上，每句要多久，比 CPU 版快還是慢。用 App 自己的 `local_mt.LlamaServer`（同樣的啟動參數、提示、
取樣設定），所以量到的就是 App 會有的速度。句子用 Expresso 的英文參考句（不是會議內容），英文 → 繁體中文。

需要（都只放 tests/_artifacts/igpu_bench）：llama_vulkan/、llama_cpu/（llama.cpp b12977 官方 zip 解開；跟 App 用的版本相同），
模型用已安裝的 Hy-MT3 離線包（只讀）。

用法：.venv\\Scripts\\python.exe -I tools\\igpu_mt_bench.py --configs cpu,vulkan:Radeon,vulkan:NVIDIA
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "tests" / "_artifacts" / "igpu_bench"
MODEL = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models" / "hymt3" / "Hy-MT3-1.8B-Q4_K_M.gguf"
DEV_RE = re.compile(r"^\s*Vulkan\d+:\s*(.+?)\s*\(\d+ MiB", re.M)  # 名稱本身可能有括號：AMD Radeon(TM) Graphics


def vulkan_index(want: str) -> tuple:
    """Vulkan 裝置編號（llama.cpp 跟 whisper.cpp 用同一套列舉）。名稱要剛好對到一張。"""
    from tools.igpu_asr_bench import WhisperCpp

    hits = [d for d in WhisperCpp().devices() if want.lower() in d[1].lower()]
    if len(hits) != 1:
        raise RuntimeError(f"裝置名稱含「{want}」的有 {len(hits)} 個（要剛好 1 個）")
    return hits[0][0], hits[0][1]


def visible_devices(exe: Path) -> list:
    """在目前的環境變數下，llama-server 自己看得到哪些 Vulkan 裝置（確認沒有跑到別張卡）。"""
    r = subprocess.run([str(exe), "--list-devices"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, cwd=str(exe.parent))
    return DEV_RE.findall(r.stdout + "\n" + r.stderr)


def run_config(spec: str, sentences: list, threads: int) -> dict:
    from app import local_mt

    kind, _, want = spec.partition(":")
    env_keep = os.environ.get("GGML_VK_VISIBLE_DEVICES")
    note, saw = "CPU 版", []
    try:
        if kind == "vulkan":
            idx, name = vulkan_index(want)
            os.environ["GGML_VK_VISIBLE_DEVICES"] = str(idx)  # llama-server 只看得到這一張
            exe, ngl, note = OUT / "llama_vulkan" / "llama-server.exe", 99, f"Vulkan「{name}」"
            saw = visible_devices(exe)
            if saw != [name]:
                raise RuntimeError(f"llama-server 看到的裝置不是只有指定的那一張：{saw}")
        elif kind == "cpu":
            exe, ngl = OUT / "llama_cpu" / "llama-server.exe", 0
        else:
            raise ValueError(f"設定寫法不對：{spec}（cpu 或 vulkan:裝置名稱）")
        t0 = time.perf_counter()
        srv = local_mt.LlamaServer([str(exe)], MODEL, ngl=ngl, threads=threads, env_path=[exe.parent])
    finally:
        if env_keep is None:
            os.environ.pop("GGML_VK_VISIBLE_DEVICES", None)
        else:
            os.environ["GGML_VK_VISIBLE_DEVICES"] = env_keep
    start_s = time.perf_counter() - t0
    try:
        srv.chat(local_mt.build_prompt("Hello.", "en", "zh-TW"), max_tokens=48, timeout=60.0)  # 暖機，不算
        times, chars, bad = [], 0, 0
        for text in sentences:
            t0 = time.perf_counter()
            out = srv.chat(local_mt.build_prompt(text, "en", "zh-TW"), max_tokens=local_mt.max_tokens_for(text), timeout=60.0)
            times.append(time.perf_counter() - t0)
            chars += len(out)
            bad += bool(local_mt.output_problem(out, text, "zh-TW"))
    finally:
        srv.stop()
    return {"spec": spec, "note": note, "saw": "；".join(saw), "start_s": round(start_s, 1), "n": len(times),
            "median_s": round(statistics.median(times), 2), "p90_s": round(sorted(times)[int(0.9 * len(times)) - 1], 2), "max_s": round(max(times), 2),
            "chars_per_s": round(chars / sum(times), 1), "bad": bad}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", default="cpu")
    ap.add_argument("--limit", type=int, default=10, help="每位配音員幾句（共 4 位）")
    ap.add_argument("--cores", type=int, default=8, help="限制在前 N 個邏輯核心（子行程也一樣）")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    if not MODEL.is_file():
        print(f"不量：找不到已安裝的 Hy-MT3 模型（{MODEL.name}）")
        return 2
    import psutil

    psutil.Process().cpu_affinity(list(range(min(args.cores, psutil.cpu_count()))))
    from tools import whisper_voice_bench as b

    rows = [json.loads(x) for x in (b.OUT / "meta.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    per: dict = {}
    sentences = []
    for r in rows:
        if r["style"] == "default" and per.get(r["speaker"], 0) < args.limit:
            per[r["speaker"]] = per.get(r["speaker"], 0) + 1
            sentences.append(r["text"])
    threads = max(1, min(args.cores // 2, 8))
    print(f"{len(sentences)} 句英文（中位數 {statistics.median(len(s) for s in sentences):.0f} 個字元）→ 繁體中文；{args.cores} 個邏輯核心、{threads} 個執行緒")
    results = []
    for spec in [s.strip() for s in args.configs.split(",") if s.strip()]:
        try:
            r = run_config(spec, sentences, threads)
        except Exception as exc:  # 啟動失敗、逾時都記下來，繼續量下一個
            r = {"spec": spec, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        results.append(r)
        if "error" in r:
            print(f"  {spec:<16} 失敗：{r['error']}")
        else:
            print(f"  {spec:<16} {r['note']}：每句 中位 {r['median_s']}s／90% {r['p90_s']}s／最長 {r['max_s']}s，每秒 {r['chars_per_s']} 個中文字，"
                  f"啟動 {r['start_s']}s，有問題的譯文 {r['bad']}/{r['n']}" + (f"（伺服器看到的 Vulkan 裝置：{r['saw']}）" if r["saw"] else ""))
    (OUT / ("mt_results" + (f"_{args.tag}" if args.tag else "") + ".json")).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
