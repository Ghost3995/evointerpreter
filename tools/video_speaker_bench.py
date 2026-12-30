"""v3.56 量測：會議錄影轉逐字稿時，講者要用哪一種比對（即時監聽「會議」來源 vs「影片」來源）。

真的 AMI 會議錄音（tests/_artifacts/ami，有標準答案 .rttm）→ App 的切句器（不出暫定字、跟影片字幕同一套）→
App 的聲紋（CAM++）→ SpeakerRegistry.identify_utterance(source_kind=…)。不做語音辨識（講者只看聲音）。
對照 offline:門檻＝整部做完再一起分群（沒採用）。結果：分出幾位、純度（每位分出來的講者裡最多那個真人占幾成，依秒數加權）、涵蓋（每個真人被分到最多的那位占幾成）、
兩者的調和平均。資料只在 tests/_artifacts；不錄任何人。

用法：.venv\\Scripts\\python.exe tools\\video_speaker_bench.py [--seconds 300] [--meetings ES2004a EN2002a]
"""
from __future__ import annotations

import argparse
import json
import sys
import wave
from collections import defaultdict
from pathlib import Path
from typing import List, Optional, Sequence

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
AMI = ROOT / "tests" / "_artifacts" / "ami"
SR = 16000


# ---- 對照：整部做完再一起分群（平均連結、cosine）。2026-12-11 量過（三場、門檻 0.1–0.6）：最好 F 0.83（0.1，分太少人）／0.82（0.2），
# 跟「影片」比對的 0.83 一樣，沒有比較好 → 沒放進 App。改講者做法前用 --kinds offline:0.2 media_host 重量。
CLUSTER_SIM = 0.2  # 量過最好的門檻（仍沒有比「影片」比對好，沒採用）
MAX_ITEMS = 3000  # 句子太多（好幾小時）就只拿前 MAX_ITEMS 句分群，其他的歸到最像的一群


def _norm(v) -> Optional[np.ndarray]:
    if v is None:
        return None
    a = np.asarray(v, np.float32).ravel()
    n = float(np.linalg.norm(a))
    return a / n if n > 1e-6 else None


def cluster(embs: Sequence, sim: float = CLUSTER_SIM) -> List[int]:
    """每句的聲紋（None＝沒有）→ 每句的講者編號（0 起，依第一次出現的順序）；沒有聲紋的句子跟前一句同一位。"""
    vecs = [_norm(e) for e in embs]
    idx = [i for i, v in enumerate(vecs) if v is not None][:MAX_ITEMS]
    labels = [-1] * len(vecs)
    if idx:
        X = np.stack([vecs[i] for i in idx])
        groups = [[k] for k in range(len(idx))]
        S = X @ X.T
        # 群與群的平均相似度（平均連結）：每次合併最像的兩群，直到最像的也低於門檻
        G = S.copy()
        np.fill_diagonal(G, -np.inf)
        alive = list(range(len(groups)))
        while len(alive) > 1:
            sub = G[np.ix_(alive, alive)]
            k = int(np.argmax(sub))
            a, b = alive[k // len(alive)], alive[k % len(alive)]
            if sub.flat[k] < sim:
                break
            na, nb = len(groups[a]), len(groups[b])
            G[a, :] = (G[a, :] * na + G[b, :] * nb) / (na + nb)
            G[:, a] = G[a, :]
            G[a, a] = -np.inf
            groups[a] += groups[b]
            groups[b] = []
            alive.remove(b)
        for g, members in enumerate(m for m in groups if m):
            for k in members:
                labels[idx[k]] = g
        cents = [np.mean([X[k] for k in m], axis=0) for m in groups if m]
        for i in range(len(vecs)):
            if labels[i] < 0 and vecs[i] is not None:  # 超過 MAX_ITEMS 的句子
                labels[i] = int(np.argmax([float(vecs[i] @ c) for c in cents]))
    last = 0
    for i in range(len(labels)):
        if labels[i] < 0:
            labels[i] = last
        last = labels[i]
    order: dict = {}
    return [order.setdefault(lab, len(order)) for lab in labels]


def load(meeting: str, seconds: float):
    with wave.open(str(AMI / f"{meeting}.Mix-Headset.wav")) as w:
        assert w.getframerate() == SR and w.getsampwidth() == 2
        n = int(min(w.getnframes(), seconds * SR))
        a = np.frombuffer(w.readframes(n), np.int16).astype(np.float32) / 32768.0
        if w.getnchannels() > 1:
            a = a.reshape(-1, w.getnchannels()).mean(axis=1)
    ref = []
    for line in (AMI / f"{meeting}.rttm").read_text().splitlines():
        p = line.split()
        t0, d = float(p[3]), float(p[4])
        if t0 < seconds:
            ref.append((t0, t0 + d, p[7]))
    return a, ref


def who(ref, t0, t1):
    """這段時間裡講最多的真人。"""
    acc = defaultdict(float)
    for a, b, s in ref:
        ov = min(b, t1) - max(a, t0)
        if ov > 0:
            acc[s] += ov
    return max(acc, key=acc.get) if acc else ""


def run(meeting: str, seconds: float, kind: str, encoder) -> dict:
    from app import config as cfg_mod
    from app.speaker_id import SpeakerRegistry
    from app.vad_asr import FRAME_SAMPLES, UtteranceSegmenter
    from app.video_subs import interim_free

    cfg = cfg_mod.AppConfig()
    a, ref = load(meeting, seconds)
    seg = UtteranceSegmenter(interim_free(cfg), encoder=encoder)
    seg.set_source_kind("media_host")
    reg = SpeakerRegistry(encoder)
    rows, embs = [], []
    a = np.concatenate([a, np.zeros(SR * 2, np.float32)])
    for i in range(0, len(a) - FRAME_SAMPLES + 1, FRAME_SAMPLES):
        for ev in seg.push_frame(a[i:i + FRAME_SAMPLES], (i + FRAME_SAMPLES) / SR):
            if not ev.is_final or getattr(ev, "speculative", False):
                continue
            embs.append(encoder.embed(ev.audio) if kind.startswith("offline") else None)
            sid, _n, _c, _b = reg.identify_utterance(audio_16k=ev.audio, audio_mode="system_loopback",
                                                     source_kind="media_host" if kind.startswith("offline") else kind,
                                                     sensitivity=cfg.speaker_sensitivity, enable_diarization=True,
                                                     emb_hint=getattr(ev, "speaker_emb_hint", None))
            rows.append((float(ev.t_start), float(ev.t_end), sid))
    if kind.startswith("offline"):  # 整部做完再分：所有句子的聲紋一起分群（kind＝offline:門檻）
        th = float(kind.split(":")[1]) if ":" in kind else CLUSTER_SIM
        labels = cluster(list(embs), th)
        rows = [(t0, t1, f"s{lab}") for (t0, t1, _s), lab in zip(rows, labels)]
    rows = [(t0, t1, reg.resolve_id(s), who(ref, t0, t1)) for t0, t1, s in rows]
    rows = [r for r in rows if r[3]]
    hyp_ref = defaultdict(lambda: defaultdict(float))
    ref_hyp = defaultdict(lambda: defaultdict(float))
    for t0, t1, h, r in rows:
        hyp_ref[h][r] += t1 - t0
        ref_hyp[r][h] += t1 - t0
    tot = sum(t1 - t0 for t0, t1, _h, _r in rows) or 1.0
    purity = sum(max(v.values()) for v in hyp_ref.values()) / tot
    cover = sum(max(v.values()) for v in ref_hyp.values()) / tot
    f = 2 * purity * cover / max(1e-9, purity + cover)
    return {"meeting": meeting, "kind": kind, "lines": len(rows), "found": len(hyp_ref), "real": len(ref_hyp),
            "purity": round(purity, 3), "cover": round(cover, 3), "f": round(f, 3)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=300)
    ap.add_argument("--meetings", nargs="*", default=["ES2004a", "EN2002a", "IS1009a"])
    ap.add_argument("--kinds", nargs="*", default=["meeting", "media_host"])
    args = ap.parse_args()
    from app.speaker_id import VoiceprintEncoder

    enc = VoiceprintEncoder()
    if not enc.ensure_loaded():
        print("聲紋模型載入失敗，不量")
        return 2
    out = []
    for m in args.meetings:
        for k in args.kinds:
            r = run(m, args.seconds, k, enc)
            out.append(r)
            print(json.dumps(r, ensure_ascii=False), flush=True)
    for k in args.kinds:
        rs = [r for r in out if r["kind"] == k]
        print(f"{k}: 平均純度 {np.mean([r['purity'] for r in rs]):.3f} 涵蓋 {np.mean([r['cover'] for r in rs]):.3f} "
              f"F {np.mean([r['f'] for r in rs]):.3f}，分出 {[r['found'] for r in rs]}／實際 {[r['real'] for r in rs]}")
    dst = ROOT / "tests" / "_artifacts" / "video_speaker_bench.json"
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("written", dst)
    return 0


if __name__ == "__main__":
    sys.exit(main())
