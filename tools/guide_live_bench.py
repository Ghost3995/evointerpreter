"""原文顏色導讀「跟字準不準」端到端量測（v3.23，真人會議錄音）。

執行：.\\.venv\\Scripts\\python.exe tools\\guide_live_bench.py [--wav tests\\_artifacts\\ami\\EN2002a.Mix-Headset.wav]
      [--offset 60] [--seconds 150] [--clock new|old]
- 真人多人會議錄音（AMI，四人搶話）即時餵進完整管線（使用者安裝版的 Whisper 與翻譯引擎），記下每張字幕卡的每次更新
  與 Whisper 詞時間；再用整段離線辨識（完整上下文、beam 5）的詞時間當標準答案。
- 依每次更新重播導讀分界的路線，算「分界走過每個詞的時間 − 講者講完那個詞的時間」：
  old＝3.22.1（延遲取最大值、定稿卡導讀收掉、時間已過的詞 40 毫秒跳過去）；new＝3.23 GuidePlan（不同延遲取法）。
- --clock old：說話開始時間用處理當下的時間（3.22.1）；new：用音框錄到的時間（3.23）。
- --device igpu|cpu [--model base]（v3.30）：指定辨識引擎量同一段（內顯引擎的詞時間是 whisper.cpp DTW）；
  標準答案改用另外載入的「使用者安裝版設定的模型」，兩種引擎對同一份答案。結果檔名後面加 _<device>_<model>。
- --cloud words|nowords（v3.37）：辨識走「雲端」，但服務是本機開的假 OpenAI 相容服務（tests/seamless_rig.FakeStt，
  用原始 Whisper --model 回答，不經過程式自己的過濾，不連任何外部服務）。words＝程式跟服務要每個詞的時間（3.37），
  nowords＝不要（3.36.1 以前）。翻譯換成測試用的假翻譯（導讀只看原文），標準答案固定用 CPU 的 large-v3-turbo。
  結果檔名後面加 _cloud_<words|nowords>_<model>。
- 不錄任何人的聲音；結果寫 tests\\_artifacts\\guide_live_<clock>.json。
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import statistics
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SR = 16000
FRAME = 512
USER_KEYS = ("whisper_model", "whisper_device", "whisper_compute_type", "translator_provider", "smart_preview",
             "progressive_commit", "interim_interval_s", "vad_silence_ms", "vad_threshold")


def load_wav(path: Path, offset: float, seconds: float) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        sr, ch = w.getframerate(), w.getnchannels()
        w.setpos(int(offset * sr))
        pcm = np.frombuffer(w.readframes(int(seconds * sr)), dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    if sr != SR:
        idx = np.arange(0, len(pcm), sr / SR)
        pcm = np.interp(idx, np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


# ---------------------------------------------------------------- 即時跑管線
def run_live(audio: np.ndarray, clock: str, device: str = "", model_name: str = "base", cloud: str = "") -> dict:
    from PySide6.QtCore import QCoreApplication, Qt

    QCoreApplication.instance() or QCoreApplication([])
    import app.config as cfg_mod
    import app.offline_nmt as onmt

    installed = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator"
    onmt.OFFLINE_MODELS_DIR = installed / "offline_models"
    from app import pipeline as pl
    from app import vad_asr

    cfg = cfg_mod.AppConfig()
    # 走假雲端的量測是給 test_337 用的，門檻要固定：用寫死的值，不跟使用者的設定走
    # （2026-12-23 使用者把更新間隔從 0.5 改成 2.0 秒，3.75.1 和 4.0 都變成「落後 1.6 秒」）。
    try:
        user = {"interim_interval_s": 0.5, "vad_silence_ms": 750} if cloud else json.loads((installed / "config.json").read_text(encoding="utf-8"))
        for k in USER_KEYS:
            if k in user:
                setattr(cfg, k, user[k])
    except (OSError, ValueError):
        pass
    ref_cfg = None
    if device:
        ref_cfg = cfg_mod.AppConfig()
        for k in ("whisper_model", "whisper_device", "whisper_compute_type"):
            setattr(ref_cfg, k, getattr(cfg, k))
        ref_cfg.source_language = "en"
        cfg.whisper_device, cfg.whisper_model, cfg.whisper_compute_type = device, model_name, "int8"
        cfg.asr_provider = "local_whisper"
    t3361 = None
    if cloud:
        import tempfile

        sys.path.insert(0, str(ROOT / "tests"))
        import seamless_rig as rig
        import test_3361 as t3361

        onmt.OFFLINE_MODELS_DIR = Path(tempfile.mkdtemp())  # 不啟動 AI 離線翻譯（顯示卡被安裝版佔著）
        fake = rig.FakeStt(rig.raw_recognizer(model_name))
        ref_cfg = cfg_mod.AppConfig()
        ref_cfg.whisper_model, ref_cfg.whisper_device, ref_cfg.whisper_compute_type = "large-v3-turbo", "cpu", "int8"
        ref_cfg.source_language = "en"
        cfg.asr_provider, cfg.stt_base_url, cfg.stt_api_key, cfg.stt_model = "openai_compatible_stt", fake.base_url, "test-key", "fake"
        cfg.translator_provider = "offline_nmt"
    cfg.auto_save_transcript = False
    cfg.capture_chat_speaker_names = False
    cfg.source_reading_guide = True
    cfg.source_language = "en"
    cfg.target_language = "zh-TW"
    if clock == "old":
        orig_push = vad_asr.UtteranceSegmenter.push_frame

        def push_old(self, frame, ts=None):
            return orig_push(self, frame)

        vad_asr.UtteranceSegmenter.push_frame = push_old
    pipe = pl.TranslationPipeline(cfg)
    pipe._start_audio_capture = lambda: None
    if cloud:
        t3361._stub_translate(pipe)
        if cloud == "nowords":
            pipe._asr._cloud_words_off.add((cfg.stt_base_url.rstrip("/"), cfg.stt_model))
    pipe._do_start()
    if pipe._offline_nmt.hymt.usable():
        pipe._offline_nmt.hymt.wait_ready(90)
    time.sleep(2.0)

    items, spans, raw_now = [], {}, {}
    orig_marks = pipe._guide_marks
    orig_handle = pipe._handle_event

    def marks(utt_id, original):
        d = pipe._guide_words.get(utt_id)
        raw_now[utt_id] = (d[0], list(d[1]), d[2]) if d else None
        return orig_marks(utt_id, original)

    def handle(ch, ev, dual, guard):
        if ev.is_final:
            spans[ev.utterance_id] = (float(ev.t_start), float(ev.t_end))
        orig_handle(ch, ev, dual, guard)

    def on_item(it):
        items.append({"wall": time.time(), "uid": it.utterance_id, "text": it.original, "final": bool(it.is_final),
                      "raw": None if it.is_final else raw_now.get(it.utterance_id)})

    pipe._guide_marks = marks
    pipe._handle_event = handle
    pipe.subtitle_ready.connect(on_item, Qt.ConnectionType.DirectConnection)
    full = np.concatenate([audio, np.zeros(SR * 3, np.float32)])
    t0m = time.monotonic()
    t0e = time.time() + (t0m - time.monotonic())
    for k in range(0, len(full) - FRAME + 1, FRAME):
        due = t0m + (k + FRAME) / SR
        d = due - time.monotonic()
        if d > 0:
            time.sleep(d)
        pipe._put_frame((pl.two_way.CH_PEER, full[k : k + FRAME], due))
    time.sleep(12)
    backend = pipe._asr.backend_label
    n_words = sum(1 for it in items if it["raw"] and it["raw"][1])
    if ref_cfg is not None:
        pipe.shutdown()
        model = vad_asr.WhisperASR(ref_cfg, on_status=lambda *_a: None)._ensure_model()
    else:
        model = pipe._asr._ensure_model()
    segs, _info = model.transcribe(audio, language="en", beam_size=5, word_timestamps=True, vad_filter=True,
                                   condition_on_previous_text=False, temperature=0.0)
    ref = [(w.word.strip(), t0e + float(w.start), t0e + float(w.end)) for s in segs for w in (s.words or []) if w.word.strip()]
    if ref_cfg is None:
        pipe.shutdown()
    return {"clock": clock, "model": cfg.whisper_model, "device": cfg.whisper_device, "backend": backend,
            "updates_with_words": n_words, "ref_model": (ref_cfg or cfg).whisper_model, "items": items, "spans": {str(k): v for k, v in spans.items()}, "ref": ref}


# ---------------------------------------------------------------- 重播導讀
def norm(w: str) -> str:
    return re.sub(r"[^a-z0-9]", "", w.lower())


def tokens(text: str):
    return [(norm(m.group()), m.end()) for m in re.finditer(r"\S+", text) if norm(m.group())]


def pos_at(knots, t):
    if not knots:
        return 0.0
    if t <= knots[0][1]:
        return knots[0][0]
    for (i0, t0), (i1, t1) in zip(knots, knots[1:]):
        if t < t1:
            return i0 + (i1 - i0) * (t - t0) / (t1 - t0) if t1 > t0 else i1
    return knots[-1][0]


def first_reach(knots, target, t_from, t_to):
    """路線在 [t_from, t_to) 內第一次到達 target 的時間；沒有就 None。"""
    if pos_at(knots, t_from) >= target:
        return t_from
    for (i0, t0), (i1, t1) in zip(knots, knots[1:]):
        if i1 >= target and t1 > t_from:
            t = t0 + (target - i0) / (i1 - i0) * (t1 - t0) if i1 > i0 else t1
            t = max(t, t_from)
            return t if t < t_to else None
    return None


def old_versions(seq, policy_delay):
    """3.22.1 QML 行為：有詞時間→照節點，每段時間 max(40ms, 到期−現在)；沒有→往 freshFrom 推；定稿→導讀收掉。"""
    from app.display_pacing import advance_fresh, word_marks

    out, shown_knots, prev_text, fresh, last = [], [], "", 0, 0.0
    for ev in seq:
        t, text = ev["wall"], ev["text"]
        if ev["final"]:
            out.append((t, text, None))
            break
        cur = pos_at(shown_knots, t) if shown_knots else 0.0
        fresh = advance_fresh(fresh, prev_text, text) if prev_text else 0
        mk = ()
        if ev["raw"]:
            raw, offs, t0 = ev["raw"]
            mk = word_marks(raw, [tuple(o) for o in offs], t0, text, policy_delay(t))
        knots = [(cur, t)]
        if mk:
            pt = t
            for i, due in mk:
                if i <= knots[-1][0]:
                    continue
                pt = pt + max(0.04, due - pt)
                knots.append((float(min(i, len(text))), pt))
        elif fresh > cur:
            gap = t - last if last else 0.6
            knots.append((float(fresh), t + max(0.25, min(1.5, gap))))
        last = t
        shown_knots = knots
        prev_text = text
        out.append((t, text, knots))
    return out


def new_versions(seq, policy_delay):
    from app.display_pacing import GuidePlan, advance_fresh, word_marks

    plan, out, prev_text, fresh = GuidePlan(), [], "", 0
    for ev in seq:
        t, text = ev["wall"], ev["text"]
        fresh = advance_fresh(fresh, prev_text, text) if prev_text and not ev["final"] else fresh
        mk = ()
        if ev["raw"]:
            raw, offs, t0 = ev["raw"]
            mk = word_marks(raw, [tuple(o) for o in offs], t0, text, policy_delay(t))
        knots = plan.update(text, mk, 0 if ev["final"] else fresh, ev["final"], t)
        out.append((t, text, list(knots)))
        prev_text = text
        if ev["final"]:
            break
    return out


def evaluate(data: dict, policy: str, pct: float = 0.5) -> dict:
    from app.display_pacing import GUIDE_DELAY_MARGIN_S, delay_from_lags

    items = sorted(data["items"], key=lambda x: x["wall"])
    lag_log = []
    for ev in items:
        if ev["raw"]:
            raw, offs, t0 = ev["raw"]
            lag_log.append((ev["wall"], ev["wall"] - (t0 + offs[-1][1])))

    def delay_fn(keep, how):
        def f(t):
            lags = [lg for w, lg in lag_log if w <= t and 0 <= lg <= 10][-keep:]
            if how == "max":
                return max(0.3, min(3.0, max(lags) + GUIDE_DELAY_MARGIN_S)) if lags else 1.0
            return delay_from_lags(lags, how)
        return f

    by_uid = {}
    for ev in items:
        by_uid.setdefault(ev["uid"], []).append(ev)
    ref = data["ref"]
    used = set()
    errs, missed, jumps, total, appear = [], 0, 0, 0, []
    for uid, seq in by_uid.items():
        span = data["spans"].get(str(uid))
        if not span or not seq[-1]["final"]:
            continue
        ws = [k for k, (w, s, e) in enumerate(ref) if k not in used and span[0] - 0.25 <= (s + e) / 2 <= span[1] + 0.35]
        if not ws:
            continue
        used.update(ws)
        if policy == "old":
            vers = old_versions(seq, delay_fn(8, "max"))
        else:
            vers = new_versions(seq, delay_fn(12, "max") if policy == "new-max" else delay_fn(12, pct))
        rtoks = [norm(ref[k][0]) for k in ws]
        passed, seen = {}, {}
        for vi, (t, text, knots) in enumerate(vers):
            if knots is None:
                continue
            t_next = vers[vi + 1][0] if vi + 1 < len(vers) else t + 30
            toks = tokens(text)
            sm = difflib.SequenceMatcher(None, rtoks, [a for a, _ in toks], autojunk=False)
            for a, b, n in sm.get_matching_blocks():
                for j in range(n):
                    r = a + j
                    seen.setdefault(r, t)
                    if r in passed:
                        continue
                    end_c = toks[b + j][1]
                    hit = first_reach(knots, end_c - 1, t, t_next)
                    if hit is not None:
                        passed[r] = hit
        prev_hit = None
        for r in range(len(rtoks)):
            if r not in seen:  # 辨識沒認出這個詞（不是導讀的問题）
                continue
            total += 1
            appear.append(seen[r] - ref[ws[r]][2])
            if r not in passed:
                missed += 1
                continue
            hit = passed[r]
            errs.append(hit - ref[ws[r]][2])
            if prev_hit is not None and abs(hit - prev_hit) < 0.005:
                jumps += 1
            prev_hit = hit
    errs.sort()
    q = lambda p: round(errs[min(len(errs) - 1, int(p * (len(errs) - 1)))] * 1000) if errs else None  # noqa: E731
    med = statistics.median(errs) if errs else 0
    return {"policy": policy if policy != "new" else f"new-p{int(pct * 100)}", "words": total,
            "missed_pct": round(100 * missed / max(1, total), 1),
            "jump_pct": round(100 * jumps / max(1, total - missed), 1),
            "lag_median_ms": round(med * 1000) if errs else None, "lag_p10_ms": q(0.1), "lag_p90_ms": q(0.9),
            "spread_p10_p90_ms": (q(0.9) - q(0.1)) if errs else None,
            "mean_abs_dev_ms": round(statistics.mean(abs(e - med) for e in errs) * 1000) if errs else None,
            "text_appears_median_ms": round(statistics.median(appear) * 1000) if appear else None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", default=str(ROOT / "tests" / "_artifacts" / "ami" / "EN2002a.Mix-Headset.wav"))
    ap.add_argument("--offset", type=float, default=60)
    ap.add_argument("--seconds", type=float, default=150)
    ap.add_argument("--clock", default="new", choices=("new", "old"))
    ap.add_argument("--replay", default="", help="只重播已存的量測檔")
    ap.add_argument("--device", default="", choices=("", "igpu", "cpu"), help="指定辨識引擎（空白＝使用者安裝版的設定）")
    ap.add_argument("--model", default="base")
    ap.add_argument("--cloud", default="", choices=("", "words", "nowords"), help="辨識走本機的假雲端服務（要／不要每個詞的時間）")
    args = ap.parse_args()
    out = ROOT / "tests" / "_artifacts" / f"guide_live_{args.clock}.json"
    if args.device:
        out = out.with_name(f"guide_live_{args.clock}_{args.device}_{args.model}.json")
    if args.cloud:
        out = out.with_name(f"guide_live_{args.clock}_cloud_{args.cloud}_{args.model}.json")
    if args.replay:
        data = json.loads(Path(args.replay).read_text(encoding="utf-8"))
    else:
        data = run_live(load_wav(Path(args.wav), args.offset, args.seconds), args.clock, args.device, args.model, args.cloud)
        if args.device == "igpu" and not str(data.get("backend", "")).startswith("內顯"):
            print(f"內顯現在不能用（{data.get('backend')}），不量。")
            return 2
        print("backend", data.get("backend"), "有詞時間的更新", data.get("updates_with_words"), "標準答案模型", data.get("ref_model"), flush=True)
        data["wav"] = Path(args.wav).name
        data["offset"], data["seconds"] = args.offset, args.seconds
    res = [evaluate(data, "old"), evaluate(data, "new-max")]
    res += [evaluate(data, "new", p) for p in (0.25, 0.5, 0.75)]
    for r in res:
        print(r, flush=True)
    data["results"] = res
    out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print("written", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
