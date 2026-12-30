"""v3.72：量「挑出聲視窗」每次輪詢花多少時間（改前／改後對照用；鐵則：效能改版先實測）。

只讀：列出音訊工作階段與桌面視窗、對挑中的視窗做一次 UIA 掃描；不開視窗、不改設定、不印視窗標題（U15）。
用法：.venv\\Scripts\\python.exe tools\\uia_poll_bench.py [--n 60] [--json]
輸出：音量查詢（get_active_audio_peaks）與整輪輪詢（_poll_windows）的中位數／p90（毫秒）、工作階段數、
挑中的視窗種類分布。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import uia_speakers as us  # noqa: E402


def _pct(vals, q):
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    scanner = us._UiaScanner()
    if not scanner.open():
        print("UIA not available")
        return 1
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    peaks_ms, poll_ms, kinds, n_peaks = [], [], Counter(), []
    try:
        for _ in range(a.n):
            t0 = time.perf_counter()
            pk = scanner.get_active_audio_peaks()
            peaks_ms.append((time.perf_counter() - t0) * 1000)
            n_peaks.append(len(pk))
            t0 = time.perf_counter()
            snap = mon._poll_windows(scanner)
            poll_ms.append((time.perf_counter() - t0) * 1000)
            kinds[snap.source_kind or "none"] += 1
            time.sleep(0.05)
    finally:
        scanner.close()
    out = {
        "n": a.n,
        "peaks_ms_median": round(statistics.median(peaks_ms), 2), "peaks_ms_p90": round(_pct(peaks_ms, 0.9), 2),
        "poll_ms_median": round(statistics.median(poll_ms), 2), "poll_ms_p90": round(_pct(poll_ms, 0.9), 2),
        "pids_with_sound_median": statistics.median(n_peaks), "picked_kinds": dict(kinds),
    }
    print(json.dumps(out, ensure_ascii=False) if a.json else
          "音量查詢 中位數 {peaks_ms_median} ms / p90 {peaks_ms_p90} ms；整輪輪詢 中位數 {poll_ms_median} ms / p90 {poll_ms_p90} ms；"
          "有聲音的行程數 {pids_with_sound_median}；挑中種類 {picked_kinds}".format(**out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
