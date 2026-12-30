"""換人切點評測（v3.14）：AMI 公開會議錄音（CC BY 4.0）＋人工標註 RTTM，量化「換人立即切分」切在哪裡。

現象（3.12）：講者切換時切在句中，新講者的「Thank you, everyone」變成上一句的尾巴＋「everyone.」。
做法：跑 app 真實的切句（Silero VAD + SpeakerChangeDetector），每次觸發換人切分時記下當下的音框與基準聲紋，
離線比較不同切點策略與 RTTM 真實換人時間的誤差。

資料只放本機 tests/_artifacts/ami/（見 tools/spk_bench.py），結果 tests/_artifacts/split_bench/report.md。
用法：.venv\\Scripts\\python.exe tools\\split_bench.py [--meetings ES2004a IS1009a]
指標：err = 切點 − 真實換人時間（秒）。err > 0 ＝ 切太晚，新講者開頭的字被併到上一句。
"""

from __future__ import annotations

import argparse
import pickle
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from app import config as cfg_mod  # noqa: E402
from app import speaker_id as sid_mod  # noqa: E402
from app import vad_asr  # noqa: E402
from app.speaker_id import VoiceprintEncoder  # noqa: E402
from spk_bench import DATA, SR, _StreamClock, load_rttm, load_wav  # noqa: E402

OUT = ROOT / "tests" / "_artifacts" / "split_bench"
FRAME_S = vad_asr.FRAME_SAMPLES / SR
KEEP = 48  # 每次觸發保留最後幾個音框（約 1.5 秒）


def collect(meeting: str, enc: VoiceprintEncoder) -> list:
    cache = OUT / f"snaps_{meeting}.pkl"
    if cache.is_file():
        return pickle.loads(cache.read_bytes())
    audio = load_wav(DATA / f"{meeting}.Mix-Headset.wav")
    cfg = cfg_mod.AppConfig()
    clock = _StreamClock()
    snaps = []
    orig = sid_mod.SpeakerChangeDetector._cut_index

    def hook(self, frames, flags, total):
        idx = orig(self, frames, flags, total)
        snaps.append({
            "now": clock.now,
            "total": total,
            "frames": [f.copy() for f in frames[-KEEP:]],
            "flags": list(flags[-KEEP:]),
            "anchor": None if self._anchor_emb is None else self._anchor_emb.copy(),
            "base_idx": idx,
        })
        return idx

    real_time = vad_asr.time
    vad_asr.time = clock
    sid_mod.SpeakerChangeDetector._cut_index = hook
    try:
        seg = vad_asr.UtteranceSegmenter(cfg, enc)
        seg.set_source_kind("meeting")
        seg.ensure_vad_loaded()
        n = vad_asr.FRAME_SAMPLES
        t0 = time.time()
        for i in range(0, len(audio) - n + 1, n):
            clock.now = (i + n) / SR
            seg.push_frame(audio[i : i + n])
        print(f"  {meeting}: {len(snaps)} speaker-change splits in {time.time() - t0:.0f}s", flush=True)
    finally:
        vad_asr.time = real_time
        sid_mod.SpeakerChangeDetector._cut_index = orig
    OUT.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(pickle.dumps(snaps))
    return snaps


def frame_time(snap, k_abs: int) -> float:
    """speech_frames 的第 k_abs 個音框（絕對索引）結束時間；最後一個音框結束於 snap['now']。"""
    return snap["now"] - (snap["total"] - 1 - k_abs) * FRAME_S


def true_change(segs, t_lo: float, t_hi: float):
    """[t_lo, t_hi] 內新講者開始講話的時間（前 1 秒內有別人在講）；回傳全部候選。"""
    out = []
    for s0, _s1, spk in segs:
        if not (t_lo <= s0 <= t_hi):
            continue
        prev_other = any(o_spk != spk and o1 >= s0 - 1.0 and o0 < s0 for o0, o1, o_spk in segs)
        if prev_other:
            out.append(s0)
    return out


# ---------------------------------------------------------------- 切點策略（回傳絕對音框索引）
def strat_base(snap, enc):
    return snap["base_idx"]


def _energy_valley(snap, lo_off, hi_off):
    total, frames = snap["total"], snap["frames"]
    base = total - len(frames)
    lo, hi = max(base, total - lo_off), total - hi_off
    if lo >= hi:
        return snap["base_idx"]
    en = [float(np.mean(frames[k - base] ** 2)) for k in range(lo, hi + 1)]
    return lo + int(np.argmin(en))


def strat_valley_30_12(snap, enc):
    return _energy_valley(snap, 30, 12)


def strat_valley_34_10(snap, enc):
    return _energy_valley(snap, 34, 10)


def strat_embed(snap, enc, win=16, step=2, lo_off=34, hi_off=8):
    """候選切點 b：前 win 個音框像原講者、後面 win 個音框不像 → 分數最高的 b，再在附近找能量低谷。"""
    anchor = snap["anchor"]
    if anchor is None:
        return snap["base_idx"]
    total, frames = snap["total"], snap["frames"]
    base = total - len(frames)
    best, best_b = -9.0, snap["base_idx"]
    for b in range(max(base + win, total - lo_off), total - hi_off + 1, step):
        before = enc.embed(np.concatenate(frames[b - win - base : b - base]))
        after = enc.embed(np.concatenate(frames[b - base : min(total, b + win) - base]))
        if before is None or after is None:
            continue
        sc = float(np.dot(anchor, before)) - float(np.dot(anchor, after))
        if sc > best:
            best, best_b = sc, b
    lo, hi = max(base, best_b - 3), min(total - 4, best_b + 3)
    en = [float(np.mean(frames[k - base] ** 2)) for k in range(lo, hi + 1)]
    return lo + int(np.argmin(en)) if en else best_b


def strat_flag_valley(snap, enc, lo_off=30, hi_off=12):
    """範圍內有 VAD 判為非語音的音框就切在最靠近中間的那段靜音，否則用能量低谷。"""
    total, frames, flags = snap["total"], snap["frames"], snap["flags"]
    base = total - len(frames)
    lo, hi = max(base, total - lo_off), total - hi_off
    quiet = [k for k in range(lo, hi + 1) if not flags[k - base]]
    if quiet:
        mid = (lo + hi) / 2
        return min(quiet, key=lambda k: abs(k - mid))
    return _energy_valley(snap, lo_off, hi_off)


STRATS = {
    "base": strat_base,
    "valley_30_12": strat_valley_30_12,
    "valley_34_10": strat_valley_34_10,
    "embed16": strat_embed,
    "embed12": lambda s, e: strat_embed(s, e, win=12),
    "valley_28_14": lambda s, e: _energy_valley(s, 28, 14),
    "valley_32_14": lambda s, e: _energy_valley(s, 32, 14),
    "valley_26_10": lambda s, e: _energy_valley(s, 26, 10),
    "flag_valley_30_12": strat_flag_valley,
    "embed12_30_12": lambda s, e: strat_embed(s, e, win=12, lo_off=30, hi_off=12),
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--meetings", nargs="*", default=["ES2004a", "IS1009a", "ES2004c", "EN2002a"])
    args = ap.parse_args()
    enc = VoiceprintEncoder()
    rows = {k: [] for k in STRATS}
    skipped = 0
    for m in args.meetings:
        segs = load_rttm(DATA / f"{m}.rttm")
        for snap in collect(m, enc):
            t_base = frame_time(snap, snap["base_idx"])
            cands = true_change(segs, snap["now"] - 2.5, snap["now"])
            if not cands:
                skipped += 1
                continue
            truth = min(cands, key=lambda c: abs(c - t_base))
            for k, fn in STRATS.items():
                rows[k].append(frame_time(snap, fn(snap, enc)) - truth)
    lines = ["# 換人切點評測（AMI）", "", f"會議：{', '.join(args.meetings)}；有對應真實換人的切分 {len(rows['base'])} 次、找不到真實換人（誤觸發）{skipped} 次", "",
             "| 策略 | 中位數誤差 | 平均 |誤差| | ≤0.25 秒 | 太晚 >0.3 秒（新講者開頭被切走） | 太早 <−0.3 秒 |", "|---|---|---|---|---|---|"]
    for k, errs in rows.items():
        if not errs:
            continue
        a = [abs(e) for e in errs]
        lines.append(f"| {k} | {statistics.median(errs):+.2f} | {statistics.mean(a):.2f} | {sum(x <= 0.25 for x in a) / len(a):.0%} | "
                     f"{sum(e > 0.3 for e in errs) / len(errs):.0%} | {sum(e < -0.3 for e in errs) / len(errs):.0%} |")
    report = "\n".join(lines) + "\n"
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "report.md").write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
