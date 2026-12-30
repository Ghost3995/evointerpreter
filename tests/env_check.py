"""v3.47 測試環境檢查（計時測試先偵測顯示卡忙不忙，忙就標「環境不符」，不算失敗）。

顯示卡被別的程式占著（例如開發機上一直載著的 LM Studio 模型、遊戲、影片轉檔）時，用到 CUDA 的計時測試會
因為顯存不夠或排隊而變慢、甚至起不來 — 那是環境，不是程式的錯。這裡只讀 nvidia-smi 的數字（不輪詢：測試前看三次）。

  gpu_busy(need_free_gb) -> 原因字串（"" = 可以測）
  relative_gap(old, new)  -> 新舊交錯量到的中位數相對差距（新比舊慢多少，0.1 = 慢 10 %）
"""
from __future__ import annotations

import os
import statistics
import subprocess
import time
from typing import List, Optional, Sequence

BUSY_UTIL_PCT = 50  # 三次裡有兩次以上使用率超過這個 → 忙
SAMPLES = 3
SAMPLE_GAP_S = 0.4


def _query(fields: str) -> List[List[str]]:
    try:
        p = subprocess.run(["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=8, creationflags=0x08000000 if os.name == "nt" else 0)
    except Exception:  # noqa: BLE001
        return []
    if p.returncode != 0:
        return []
    return [[x.strip() for x in ln.split(",")] for ln in p.stdout.splitlines() if ln.strip()]


def gpu_samples(n: int = SAMPLES, gap_s: float = SAMPLE_GAP_S, query=_query) -> List[tuple]:
    """[(使用率 %, 剩餘 GB), …]；沒有 NVIDIA 顯示卡回 []。"""
    out = []
    for i in range(n):
        rows = query("utilization.gpu,memory.free")
        if not rows:
            return []
        try:
            out.append((max(float(r[0]) for r in rows), max(float(r[1]) for r in rows) / 1024.0))
        except (ValueError, IndexError):
            return []
        if i + 1 < n:
            time.sleep(gap_s)
    return out


def judge(samples: Sequence[tuple], need_free_gb: float = 0.0) -> str:
    """忙的原因（給人看）；不忙回 ""。沒有 NVIDIA 顯示卡（samples 空）不算忙。"""
    if not samples:
        return ""
    busy = sum(1 for u, _f in samples if u >= BUSY_UTIL_PCT)
    free = min(f for _u, f in samples)
    if busy >= 2:
        return f"環境不符：顯示卡正忙（使用率 {max(u for u, _f in samples):.0f}%）"
    if need_free_gb and free < need_free_gb:
        return f"環境不符：顯示卡只剩 {free:.1f} GB（這支測試要 {need_free_gb:.1f} GB），被別的程式占著"
    return ""


def gpu_busy(need_free_gb: float = 0.0, query=_query) -> str:
    return judge(gpu_samples(query=query), need_free_gb)


def relative_gap(old: Sequence[float], new: Sequence[float]) -> Optional[float]:
    """新舊交錯量（old[i]、new[i] 同一輪）：每輪的 (新−舊)/舊 取中位數。比絕對秒數不怕整台電腦變慢。"""
    pairs = [(o, n) for o, n in zip(old, new) if o and o > 0 and n is not None]
    if not pairs:
        return None
    return statistics.median((n - o) / o for o, n in pairs)
