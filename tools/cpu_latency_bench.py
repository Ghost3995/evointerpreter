"""沒有顯卡的電腦延遲評測（v3.14）。

在這台電腦上模擬沒有 NVIDIA 顯卡的筆電：隱藏 CUDA（CUDA_VISIBLE_DEVICES=-1）、把整個行程（含子行程）
限制在前 N 個邏輯核心，套用 app 對沒有顯卡電腦建議的 profile（入門 base／標準 small），
用 tests\\test_progressive_commit.py 的真實語音（Windows 語音合成、即時速度餵入）量每段譯文延遲。
目標（HANDOFF §6 3.14）：每段譯文在該段講完後 ≤ 4 秒。

用法（每個情境一個獨立行程，避免 CUDA／執行緒設定互相影響）：
  .venv\\Scripts\\python.exe tools\\cpu_latency_bench.py                 # 全部情境 → tests\\_artifacts\\cpu_bench\\report.md
  .venv\\Scripts\\python.exe tools\\cpu_latency_bench.py --case entry-4  # 單一情境（JSON 印在最後一行）
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "_artifacts" / "cpu_bench"

# 情境名稱 → (profile, 邏輯核心數, 翻譯引擎)；這台是 16 核 32 緒桌機，相鄰兩個邏輯核心共用一個實體核心，
# 所以 4 個邏輯核心＝2 核 4 緒、8＝4 核 8 緒。桌機單核比筆電快約 1.3～1.5 倍，報告要留餘裕。
CASES = {
    "entry-2c4t": ("entry", 4, "offline_nmt"),
    "standard-2c4t": ("standard", 4, "offline_nmt"),
    "standard-4c8t": ("standard", 8, "offline_nmt"),
    "standard-4c8t-hymt": ("standard", 8, "auto_best"),
    "standard-8c16t": ("standard", 16, "offline_nmt"),
    # v3.14 候選：標準設定改用 base 模型、保留聲紋分人
    "standard-base-2c4t-spk": ("standard", 4, "offline_nmt", "base", True),
    "standard-base-4c8t-spk": ("standard", 8, "offline_nmt", "base", True),
    "standard-base-4c8t-hymt-spk": ("standard", 8, "auto_best", "base", True),
    # v3.16：有顯卡的電腦顯示卡記憶體不足、退回 CPU 時（實際發生過：large-v3-turbo 在 CPU 上跑整場）
    "fallback-large-16t": ("flagship", 16, "offline_nmt", "large-v3-turbo", True),
    "fallback-small-16t": ("flagship", 16, "offline_nmt", "small", True),
    "fallback-base-16t": ("flagship", 16, "offline_nmt", "base", True),
}
LIMIT_S = 4.0


def run_case(name: str) -> dict:
    profile, cores, provider, *extra = CASES[name]
    model_override, spk = (extra + [None, False])[:2]
    os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
    import psutil

    psutil.Process().cpu_affinity(list(range(cores)))
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "tests"))
    from app import perf
    import test_progressive_commit as tpc

    vals = dict(perf.PROFILES[profile]["values"])
    if model_override:
        vals["whisper_model"] = model_override

    def hook(cfg):
        perf.apply_profile(cfg, profile)
        cfg.whisper_model = vals["whisper_model"]
        cfg.whisper_device = "cpu"
        cfg.whisper_compute_type = "int8"
        cfg.interim_interval_s = vals["interim_interval_s"]
        cfg.vad_silence_ms = vals["vad_silence_ms"]
        cfg.cpu_thread_budget = cores
        cfg.translator_provider = provider
        cfg.enable_speaker_diarization = spk
        cfg.speaker_change_split = spk

    res = {}
    for lang, (voice, src, dst, sents) in tpc.SENTENCES.items():
        print(f"[{name}] {lang}→{dst}", flush=True)
        r = tpc.run_pipeline_case(f"{name}/{lang}", voice, src, dst, sents, vals["whisper_model"], (profile, vals["interim_interval_s"], vals["vad_silence_ms"]),
                                  cfg_hook=hook, limit_s=LIMIT_S)
        res[lang] = r
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--case")
    ap.add_argument("--only", nargs="*", help="只跑這些情境（報告寫到 report_only.md）")
    args = ap.parse_args()
    if args.case:
        res = run_case(args.case)
        print("RESULT " + json.dumps(res, ensure_ascii=False))
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    lines = ["# 沒有顯卡的電腦延遲（模擬）", "", f"目標：每段譯文在該段講完後 ≤ {LIMIT_S:g} 秒。CUDA 隱藏、行程限制在前 N 個邏輯核心。", "",
             "| 情境 | 語言 | 辨識 | 段數 | 中位數 | 最慢 | ≤4 秒 | 涵蓋 |", "|---|---|---|---|---|---|---|---|"]
    for name in (args.only or CASES):
        log = OUT / f"{name}.log"
        with log.open("w", encoding="utf-8") as fh:
            subprocess.run([sys.executable, __file__, "--case", name], stdout=fh, stderr=subprocess.STDOUT, timeout=1800)
        last = [ln for ln in log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.startswith("RESULT ")]
        if not last:
            lines.append(f"| {name} | – | 失敗（見 {log.name}） | | | | | |")
            continue
        for lang, r in json.loads(last[-1][7:]).items():
            if not r or not r.get("lat"):
                lines.append(f"| {name} | {lang} | SKIP | | | | | |")
                continue
            lat = r["lat"]
            lines.append(f"| {name} | {lang} | {r['backend']} | {len(lat)} | {statistics.median(lat):.2f} | {max(lat):.2f} | "
                         f"{sum(x <= LIMIT_S for x in lat)}/{len(lat)} | {r['cover']:.0%} |")
        print(lines[-1], flush=True)
    report = "\n".join(lines) + "\n"
    (OUT / ("report_only.md" if args.only else "report.md")).write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
