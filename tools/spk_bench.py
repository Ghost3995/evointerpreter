"""語者分群評測（v3.11）：用公開會議錄音（AMI Meeting Corpus, CC BY 4.0）＋人工標註 RTTM，
跑 app 真實的切句（Silero VAD + 換人偵測）與 SpeakerRegistry，量化分群品質並掃門檻。

資料只放本機 tests/_artifacts/ami/（不進 repo）：
  <m>.Mix-Headset.wav  https://groups.inf.ed.ac.uk/ami/AMICorpusMirror/amicorpus/<m>/audio/<m>.Mix-Headset.wav
  <m>.rttm             https://raw.githubusercontent.com/pyannote/AMI-diarization-setup/main/only_words/rttms/<split>/<m>.rttm

用法：
  .venv\\Scripts\\python.exe tools\\spk_bench.py                 # 切句＋聲紋（有快取）→ 掃門檻 → 報告
  .venv\\Scripts\\python.exe tools\\spk_bench.py --meetings ES2004a --quick

結果：tests/_artifacts/spk_bench/report.md、results.json
指標（以句為單位、依句長加權）：
  acc      = 最佳一對一對應（預測語者→真實講者）下，歸對的語音比例（越高越好）
  clusters = 最後剩幾位語者（含 ≥3% 語音的有效語者 / 全部）；真實講者數見 ref
  frag     = 被拆成 2 位以上的真實講者數
  bad_merge / merges = 合併錯（兩邊主要講者不同）/ 自動合併次數
  mixed    = 一句裡第二講者佔 >20% 的比例（切句品質，換人偵測門檻影響）
"""

from __future__ import annotations

import argparse
import itertools
import json
import pickle
import random
import sys
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config as cfg_mod  # noqa: E402
from app import speaker_id as sid_mod  # noqa: E402
from app import vad_asr  # noqa: E402
from app.speaker_id import SpeakerRegistry, VoiceprintEncoder  # noqa: E402

DATA = ROOT / "tests" / "_artifacts" / "ami"
OUT = ROOT / "tests" / "_artifacts" / "spk_bench"
MEETINGS = ["ES2004a", "ES2004c", "IS1009a", "EN2002a"]
SR = 16000


@dataclass
class Utt:
    t0: float
    t1: float
    dur: float
    emb: Optional[np.ndarray]
    ref: str  # 主要講者（"" = 沒人講話）
    purity: float  # 主要講者佔該句語音比例


class _StreamClock:
    """把 vad_asr 的 time.time() 換成音訊串流時間，句子起訖即可對上 RTTM。"""

    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == SR and w.getnchannels() == 1 and w.getsampwidth() == 2, path
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def load_rttm(path: Path) -> List[Tuple[float, float, str]]:
    segs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        p = line.split()
        if len(p) >= 8 and p[0] == "SPEAKER":
            t0, d = float(p[3]), float(p[4])
            segs.append((t0, t0 + d, p[7]))
    return segs


def ref_label(segs, t0: float, t1: float) -> Tuple[str, float]:
    acc: Dict[str, float] = {}
    for s0, s1, spk in segs:
        ov = min(t1, s1) - max(t0, s0)
        if ov > 0:
            acc[spk] = acc.get(spk, 0.0) + ov
    if not acc:
        return "", 0.0
    spk, best = max(acc.items(), key=lambda kv: kv[1])
    return spk, best / sum(acc.values())


FRESH = False


def segment_meeting(meeting: str, sens: str, enc: VoiceprintEncoder) -> List[Utt]:
    cache = OUT / (f"cache_{meeting}_{sens}_v{cfg_mod.APP_VERSION}.pkl" if FRESH else f"cache_{meeting}_{sens}.pkl")
    if cache.is_file():
        return pickle.loads(cache.read_bytes())
    audio = load_wav(DATA / f"{meeting}.Mix-Headset.wav")
    segs = load_rttm(DATA / f"{meeting}.rttm")
    cfg = cfg_mod.AppConfig()
    cfg.speaker_sensitivity = sens
    clock = _StreamClock()
    real_time = vad_asr.time
    vad_asr.time = clock
    try:
        seg = vad_asr.UtteranceSegmenter(cfg, enc)
        seg.set_source_kind("meeting")
        seg.ensure_vad_loaded()
        n = vad_asr.FRAME_SAMPLES
        out: List[Utt] = []
        t_start = time.time()
        for i in range(0, len(audio) - n + 1, n):
            clock.now = (i + n) / SR
            for ev in seg.push_frame(audio[i : i + n]):
                if not ev.is_final:
                    continue
                emb = ev.speaker_emb_hint if ev.speaker_emb_hint is not None else enc.embed(ev.audio)
                dur = len(ev.audio) / SR
                t1 = ev.t_end
                t0 = max(0.0, t1 - dur)
                ref, pur = ref_label(segs, t0, t1)
                out.append(Utt(t0, t1, dur, emb, ref, pur))
        print(f"  segmented {meeting} [{sens}]: {len(out)} utterances in {time.time() - t_start:.0f}s", flush=True)
    finally:
        vad_asr.time = real_time
    cache.write_bytes(pickle.dumps(out))
    return out


def best_mapping_acc(pred: List[str], refs: List[str], w: List[float]) -> float:
    conf: Dict[Tuple[str, str], float] = {}
    for p, r, x in zip(pred, refs, w):
        if r:
            conf[(p, r)] = conf.get((p, r), 0.0) + x
    total = sum(x for r, x in zip(refs, w) if r)
    ps = sorted({p for p, _ in conf})
    rs = sorted({r for _, r in conf})
    if not total:
        return 0.0
    best = 0.0
    # 真實講者 ≤ 5、預測 ≤ 12：排列窮舉即可
    if len(rs) <= len(ps):
        for perm in itertools.permutations(ps, len(rs)):
            best = max(best, sum(conf.get((p, r), 0.0) for p, r in zip(perm, rs)))
    else:
        for perm in itertools.permutations(rs, len(ps)):
            best = max(best, sum(conf.get((p, r), 0.0) for p, r in zip(ps, perm)))
    return best / total


class _NoEncoder:
    def embed(self, audio, strip_silence=True):
        return None


def replay(utts: List[Utt], sens: str, voice_sim: float, match: Optional[float], names: str, seed: int = 7,
           name_min_sim: Optional[float] = None, min_new: Optional[float] = None, small: object = "keep") -> dict:
    saved = (sid_mod.VOICE_MERGE_SIM, dict(sid_mod._SENSITIVITY_PRESETS), sid_mod.NAME_MERGE_MIN_SIM, sid_mod.MIN_NEW_SPEAKER_S,
             sid_mod.SMALL_ABSORB_SIM)
    sid_mod.VOICE_MERGE_SIM = voice_sim
    if min_new is not None:
        sid_mod.MIN_NEW_SPEAKER_S = min_new
    if small != "keep":
        sid_mod.SMALL_ABSORB_SIM = small
    if match is not None:
        s, f, _ = sid_mod._SENSITIVITY_PRESETS[sens]
        sid_mod._SENSITIVITY_PRESETS[sens] = (s, f, match)
    if name_min_sim is not None:
        sid_mod.NAME_MERGE_MIN_SIM = name_min_sim
    try:
        rng = random.Random(seed)
        reg = SpeakerRegistry(_NoEncoder())
        refs_all = sorted({u.ref for u in utts if u.ref})
        raw: List[str] = []
        owner: Dict[str, List[int]] = {}
        merges = []
        for k, u in enumerate(utts):
            nm, src = "", ""
            if names != "none" and u.ref and rng.random() < 0.6:
                # 模擬 Teams 即時字幕給名字：10% 配錯成另一位（字幕比對失誤）
                nm = u.ref if rng.random() >= 0.10 else rng.choice([r for r in refs_all if r != u.ref] or [u.ref])
                src = "live_captions"
            sid, _, _, _ = reg.identify_utterance(np.zeros(int(u.dur * SR), dtype=np.float32), "system_loopback", uia_name=nm,
                                                  uia_source=src, source_kind="meeting", sensitivity=sens,
                                                  enable_diarization=True, emb_hint=u.emb)
            raw.append(sid)
            owner.setdefault(sid, []).append(k)
            for src_id, dst_id, _, _, why in reg.take_merge_events():
                def major(ids):
                    acc: Dict[str, float] = {}
                    for j in ids:
                        if utts[j].ref:
                            acc[utts[j].ref] = acc.get(utts[j].ref, 0.0) + utts[j].dur
                    return max(acc, key=acc.get) if acc else ""
                ms, md = major(owner.get(src_id, [])), major(owner.get(dst_id, []))
                src_s = sum(utts[j].dur for j in owner.get(src_id, []))
                merges.append({"at": round(u.t1, 1), "why": why, "ok": bool(ms and ms == md), "src_ref": ms, "dst_ref": md,
                               "src_utts": len(owner.get(src_id, [])), "src_s": round(src_s, 1)})
                owner.setdefault(dst_id, []).extend(owner.pop(src_id, []))
        final = [reg.resolve_id(s) for s in raw]
        refs = [u.ref for u in utts]
        w = [u.dur for u in utts]
        total = sum(w)
        share: Dict[str, float] = {}
        for p, x in zip(final, w):
            share[p] = share.get(p, 0.0) + x
        eff = [p for p, x in share.items() if x / total >= 0.03]
        # 每位真實講者主要落在哪些有效語者
        frag = 0
        for r in refs_all:
            by: Dict[str, float] = {}
            for p, rr, x in zip(final, refs, w):
                if rr == r:
                    by[p] = by.get(p, 0.0) + x
            tot = sum(by.values()) or 1.0
            if sum(1 for x in by.values() if x / tot >= 0.15) >= 2:
                frag += 1
        return {
            "acc": round(best_mapping_acc(final, refs, w), 4),
            "clusters_eff": len(eff),
            "clusters_all": len(set(final)),
            "ref": len(refs_all),
            "frag": frag,
            "merges": len(merges),
            "bad_merge": sum(1 for m in merges if not m["ok"]),
            "bad_big": sum(1 for m in merges if not m["ok"] and m["src_utts"] >= 3),
            "bad_s_pct": round(100.0 * sum(m["src_s"] for m in merges if not m["ok"]) / max(1e-6, total), 2),
            "merge_log": merges,
        }
    finally:
        sid_mod.VOICE_MERGE_SIM, presets, sid_mod.NAME_MERGE_MIN_SIM, sid_mod.MIN_NEW_SPEAKER_S, sid_mod.SMALL_ABSORB_SIM = saved
        sid_mod._SENSITIVITY_PRESETS.clear()
        sid_mod._SENSITIVITY_PRESETS.update(presets)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--meetings", nargs="*", default=MEETINGS)
    ap.add_argument("--sens", nargs="*", default=["low", "medium", "high"])
    ap.add_argument("--quick", action="store_true", help="只跑目前設定，不掃門檻")
    ap.add_argument("--fresh", action="store_true", help="v3.65：用這一版的切句重切（快取檔名帶版本；舊快取是 3.11 的切句）")
    args = ap.parse_args()
    global FRESH
    FRESH = args.fresh
    OUT.mkdir(parents=True, exist_ok=True)
    missing = [m for m in args.meetings if not (DATA / f"{m}.Mix-Headset.wav").is_file() or not (DATA / f"{m}.rttm").is_file()]
    if missing:
        print("missing data:", missing, "(see the docstring for download URLs)")
        return 2
    enc = VoiceprintEncoder()
    if not enc.ensure_loaded():
        print("CAM++ model not found")
        return 2

    data: Dict[Tuple[str, str], List[Utt]] = {}
    print("[segment + embed]")
    for sens in args.sens:
        for m in args.meetings:
            data[(m, sens)] = segment_meeting(m, sens, enc)

    cur = (sid_mod.VOICE_MERGE_SIM, sid_mod.MIN_NEW_SPEAKER_S, sid_mod.SMALL_ABSORB_SIM)
    if args.quick:
        grid = [(None, cur[0], cur[1], cur[2])]
    else:
        grid = []
        for dm in (0.0, -0.03, -0.06):
            for v in (9.0, 0.58, 0.62, 0.66):
                for mn in (1.25, 1.6, 2.0):
                    for sm in (None, 0.30, 0.35, 0.40):
                        grid.append((dm, v, mn, sm))
    results = []
    seg_stats = {}
    for (m, sens), utts in data.items():
        spoken = [u for u in utts if u.ref]
        seg_stats[f"{m}/{sens}"] = {
            "utts": len(utts),
            "mixed": round(sum(1 for u in spoken if u.purity < 0.8) / max(1, len(spoken)), 3),
            "no_speech": sum(1 for u in utts if not u.ref),
        }
    print("[replay]", len(grid) * len(args.sens) * 2, "configs", flush=True)
    keys = ("acc", "clusters_eff", "clusters_all", "ref", "frag", "merges", "bad_merge", "bad_big", "bad_s_pct")
    for sens in args.sens:
        base_match = sid_mod._SENSITIVITY_PRESETS[sens][2]
        for dm, v, mn, sm in grid:
            match = None if not dm else round(base_match + dm, 3)
            for names in ("none", "captions"):
                per = {m: replay(data[(m, sens)], sens, v, match, names, min_new=mn, small=sm) for m in args.meetings}
                row = {
                    "sens": sens,
                    "match": round(match if match is not None else base_match, 3),
                    "voice_merge": "off" if v > 1.5 else v,
                    "min_new": mn,
                    "small": sm,
                    "names": names,
                    "acc": round(float(np.mean([r["acc"] for r in per.values()])), 4),
                    "acc_min": round(float(min(r["acc"] for r in per.values())), 4),
                    "bad_s_pct": round(float(np.mean([r["bad_s_pct"] for r in per.values()])), 2),
                    "per": {m: {k: r[k] for k in keys} for m, r in per.items()},
                    "bad_merges": [dict(x, meeting=m) for m, r in per.items() for x in r["merge_log"] if not x["ok"]][:20],
                }
                for k in ("clusters_eff", "clusters_all", "ref", "frag", "merges", "bad_merge", "bad_big"):
                    row[k] = sum(r[k] for r in per.values())
                results.append(row)
    (OUT / "results.json").write_text(json.dumps({"segmentation": seg_stats, "results": results}, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    lines = ["# Speaker clustering bench (AMI)", "", "## Segmentation", "", "| meeting/sens | utts | mixed | no speech |", "|---|---|---|---|"]
    for k, s in seg_stats.items():
        lines.append(f"| {k} | {s['utts']} | {s['mixed']:.1%} | {s['no_speech']} |")
    lines += ["", "## Clustering (acc = mean over meetings, acc_min = worst meeting; counts summed over meetings)", "",
              "| sens | match | voice | min_new | small | names | acc | acc_min | clusters eff/all (ref) | frag | merges | bad (≥3 utts) | bad speech % |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(results, key=lambda r: (r["names"], -r["acc"]))[:60] + [r for r in results if (r["voice_merge"], r["min_new"], r["small"])
                                                                           == ((cur[0] if cur[0] < 1.5 else "off"), cur[1], cur[2])]:
        lines.append(f"| {r['sens']} | {r['match']} | {r['voice_merge']} | {r['min_new']} | {r['small']} | {r['names']} | {r['acc']:.3f} | "
                     f"{r['acc_min']:.3f} | {r['clusters_eff']}/{r['clusters_all']} ({r['ref']}) | {r['frag']} | {r['merges']} | "
                     f"{r['bad_merge']} ({r['bad_big']}) | {r['bad_s_pct']} |")
    (OUT / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("report:", OUT / "report.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
