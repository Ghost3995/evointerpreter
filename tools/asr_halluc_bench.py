"""Whisper 幻覺評測（v3.11）：用 AMI 公開會議錄音（資料同 tools/spk_bench.py，只放 tests/_artifacts/ami/）
跑 app 真實的切句，把每一句 final 用使用者設定的 Whisper 模型辨識，對照人工標註 RTTM：
  - 幻覺：這段音訊裡標註的說話時間 < 0.15 秒，Whisper 卻吐出 ≥ 2 個字
  - 真話：標註說話時間 ≥ 0.5 秒
再比較幾種過濾規則「擋掉多少幻覺 / 誤刪多少真話」。只讀使用者 config 的 Whisper 設定，不改設定。

用法：.venv\\Scripts\\python.exe tools\\asr_halluc_bench.py [--meetings ES2004a ...]
結果：tests/_artifacts/asr_halluc/rows.jsonl、report.md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config as cfg_mod  # noqa: E402
from app import vad_asr  # noqa: E402
from app.speaker_id import VoiceprintEncoder  # noqa: E402
from tools.spk_bench import DATA, MEETINGS, SR, _StreamClock, load_rttm, load_wav  # noqa: E402

OUT = ROOT / "tests" / "_artifacts" / "asr_halluc"


def ref_speech(segs, t0: float, t1: float) -> float:
    return sum(max(0.0, min(t1, s1) - max(t0, s0)) for s0, s1, _ in segs)


def vad_voiced_s(vad: vad_asr.StreamingSileroVAD, audio: np.ndarray, thr: float) -> float:
    vad.reset_states()
    n = vad_asr.FRAME_SAMPLES
    hits = 0
    for i in range(0, len(audio) - n + 1, n):
        if vad.prob(audio[i : i + n]) >= thr:
            hits += 1
    return hits * n / SR


def finals(meeting, cfg) -> list:
    audio = load_wav(DATA / f"{meeting}.Mix-Headset.wav") if isinstance(meeting, str) else meeting
    clock = _StreamClock()
    real = vad_asr.time
    vad_asr.time = clock
    out = []
    try:
        seg = vad_asr.UtteranceSegmenter(cfg, VoiceprintEncoder())
        seg.set_source_kind("meeting")
        seg.ensure_vad_loaded()
        n = vad_asr.FRAME_SAMPLES
        for i in range(0, len(audio) - n + 1, n):
            clock.now = (i + n) / SR
            for ev in seg.push_frame(audio[i : i + n]):
                if ev.is_final:
                    out.append((ev.t_end - len(ev.audio) / SR, ev.t_end, ev.audio, bool(ev.split_by_speaker_change), ev.voiced_s))
    finally:
        vad_asr.time = real
    return out


def run_controls(asr, cfg) -> int:
    """每個 TTS 片語前後各墊 1.2 秒 AMI 無人說話的底噪（多種音量），切句後用 app 的 transcribe()（含過濾）辨識。"""
    import wave

    tts = OUT / "tts"
    idx = [line.split("\t") for line in (tts / "index.tsv").read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    bg_all = load_wav(DATA / "ES2004a.Mix-Headset.wav")
    segs = load_rttm(DATA / "ES2004a.rttm")
    # 找一段 ≥ 3 秒完全沒標註說話的底噪
    edges = sorted((s0, s1) for s0, s1, _ in segs)
    gap = next((a1, b0) for (_, a1), (b0, _) in zip(edges, edges[1:]) if b0 - a1 >= 3.0)
    noise = bg_all[int(gap[0] * SR) : int(gap[0] * SR) + int(2.4 * SR)]
    rows = []
    for name, _voice, rate, phrase in idx:
        with wave.open(str(tts / name), "rb") as wf:
            sp = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        for gain in (1.0, 0.3):
            audio = np.concatenate([noise[: int(1.2 * SR)], sp * gain + 0, noise[int(1.2 * SR) :]]).astype(np.float32)
            fs = finals(audio, cfg)
            texts = []
            for _t0, _t1, a, _bc, voiced in fs:
                text, _ = asr.transcribe(a, True, voiced_s=voiced)
                texts.append({"text": text, "dur": round(len(a) / SR, 2), "voiced": round(voiced, 2)})
            rows.append({"file": name, "rate": rate, "gain": gain, "phrase": phrase, "finals": texts})
            kept = " | ".join(t["text"] or "∅" for t in texts)
            print(f"{name} rate={rate} gain={gain} {phrase!r} -> {kept}  {[(t['dur'], t['voiced']) for t in texts]}", flush=True)
    with (OUT / "controls.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return 0


def _tts_clips(folder: str, noise: np.ndarray, cfg) -> list:
    """TTS 句子前後墊會議底噪、走真的切句器；回傳 [(檔名, 原句, [(音訊, voiced_s), ...])]。"""
    import wave

    d = OUT / folder
    out = []
    for name, _voice, _rate, phrase in (line.split("\t") for line in (d / "index.tsv").read_text(encoding="utf-8-sig").splitlines() if line.strip()):
        with wave.open(str(d / name), "rb") as wf:
            sp = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        audio = np.concatenate([noise[: int(1.2 * SR)], sp, noise[int(1.2 * SR) :]]).astype(np.float32)
        out.append((name, phrase, [(f[2], f[4]) for f in finals(audio, cfg)]))
    return out


def _meeting_noise() -> np.ndarray:
    bg_all = load_wav(DATA / "ES2004a.Mix-Headset.wav")
    edges = sorted((s0, s1) for s0, s1, _ in load_rttm(DATA / "ES2004a.rttm"))
    gap = next((a1, b0) for (_, a1), (b0, _) in zip(edges, edges[1:]) if b0 - a1 >= 3.0)
    return bg_all[int(gap[0] * SR) : int(gap[0] * SR) + int(2.4 * SR)]


_THANKS = re.compile(r"\bthank(s| you)\b", re.I)


def run_prompt_variants(model, cfg, meetings: list) -> int:
    """詞彙表怎麼餵給 Whisper：比較「多出來的謝謝」（沒提示時沒有、加了提示才冒出來）與專有名詞辨識率。"""
    terms = [k.strip() for k in cfg.glossary.keys() if k.strip()][:24]
    joined = ", ".join(terms)
    variants = {
        "none": dict(initial_prompt=None),
        "v310_prompt": dict(initial_prompt=f"Meeting vocabulary and acronyms: {joined}."),
        "hotwords": dict(initial_prompt=None, hotwords=joined),
        "terms_prompt": dict(initial_prompt=joined),
    }
    noise = _meeting_noise()
    meet = []
    for m in meetings:
        meet += [(m, f[2]) for f in finals(m, cfg)]
    term_clips = _tts_clips("tts_terms", noise, cfg)
    common = dict(language="en", beam_size=3, best_of=1, temperature=0.0, repetition_penalty=1.15, no_repeat_ngram_size=3,
                  compression_ratio_threshold=2.2, condition_on_previous_text=False, vad_filter=False, no_speech_threshold=0.65)

    def asr_text(audio, kw):
        segs, _ = model.transcribe(audio, **common, **kw)
        return " ".join(s.text.strip() for s in segs if getattr(s, "no_speech_prob", 0.0) <= 0.85 and s.text.strip()).strip()

    res = {}
    for vname, kw in variants.items():
        t = time.time()
        mt = [asr_text(a, kw) for _m, a in meet]
        tt = [" ".join(asr_text(a, kw) for a, _v in clips) for _n, _p, clips in term_clips]
        hit = tot = 0
        misses = []
        for (_n, phrase, _c), out in zip(term_clips, tt):
            for term in terms:
                if re.search(rf"\b{re.escape(term)}\b", phrase):
                    tot += 1
                    if re.search(rf"\b{re.escape(term)}\b", out):
                        hit += 1
                    else:
                        misses.append((term, out))
        res[vname] = {"meeting_texts": mt, "term_texts": tt, "term_hit": hit, "term_total": tot, "term_misses": misses}
        print(f"{vname}: terms {hit}/{tot}  ({time.time() - t:.0f}s)", flush=True)
    base = res["none"]["meeting_texts"]
    report = {}
    for vname, r in res.items():
        injected = [(b, x) for b, x in zip(base, r["meeting_texts"]) if _THANKS.search(x) and not _THANKS.search(b)]
        same = sum(b == x for b, x in zip(base, r["meeting_texts"]))
        report[vname] = {"terms": f"{r['term_hit']}/{r['term_total']}", "thanks_injected": len(injected),
                         "same_as_none": f"{same}/{len(base)}", "injected_examples": injected[:8], "term_misses": r["term_misses"][:10]}
        print(vname, json.dumps({k: v for k, v in report[vname].items() if k != "injected_examples"}, ensure_ascii=False), flush=True)
    (OUT / "prompt_variants.json").write_text(json.dumps({"report": report, "raw": res}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def run_hot_context(model, cfg, meetings: list) -> int:
    """v3.15 評測「依情境挑 ≤8 個 hotwords」：比較現行（詞彙表前 24 個全給）、固定只給前 8 個、
    只給最近 20 句定稿出現過的詞（最多 8 個，會議剛開始一個都沒有）。指標同 --prompt-variants。"""
    terms = [k.strip() for k in cfg.glossary.keys() if k.strip()][:24]
    noise = _meeting_noise()
    meet = []
    for m in meetings:
        meet += [(m, f[2]) for f in finals(m, cfg)]
    term_clips = _tts_clips("tts_terms", noise, cfg)
    common = dict(language="en", beam_size=3, best_of=1, temperature=0.0, repetition_penalty=1.15, no_repeat_ngram_size=3,
                  compression_ratio_threshold=2.2, condition_on_previous_text=False, vad_filter=False, no_speech_threshold=0.65)

    def asr_text(audio, hot):
        segs, _ = model.transcribe(audio, initial_prompt=None, hotwords=(", ".join(hot) or None), **common)
        return " ".join(s.text.strip() for s in segs if getattr(s, "no_speech_prob", 0.0) <= 0.85 and s.text.strip()).strip()

    def recent_terms(history):
        seen = []
        for text in reversed(history[-20:]):
            for t in terms:
                if t not in seen and re.search(rf"\b{re.escape(t)}\b", text, re.I):
                    seen.append(t)
        return seen[:8]

    variants = {"none": lambda h: [], "all24": lambda h: terms, "first8": lambda h: terms[:8], "recent8": recent_terms}
    res = {}
    for vname, pick in variants.items():
        t = time.time()
        mt, hist = [], []
        for _m, a in meet:
            out = asr_text(a, pick(hist))
            mt.append(out)
            hist.append(out)
        tt, hist = [], []
        for _n, _p, clips in term_clips:
            out = " ".join(asr_text(a, pick(hist)) for a, _v in clips)
            tt.append(out)
            hist.append(out)
        hit = tot = 0
        for (_n, phrase, _c), out in zip(term_clips, tt):
            for term in terms:
                if re.search(rf"\b{re.escape(term)}\b", phrase):
                    tot += 1
                    hit += bool(re.search(rf"\b{re.escape(term)}\b", out))
        res[vname] = {"meeting_texts": mt, "term_texts": tt, "terms": f"{hit}/{tot}"}
        print(f"{vname}: terms {hit}/{tot} ({time.time() - t:.0f}s)", flush=True)
    base = res["none"]["meeting_texts"]
    report = {}
    for vname, r in res.items():
        injected = [(b, x) for b, x in zip(base, r["meeting_texts"]) if _THANKS.search(x) and not _THANKS.search(b)]
        report[vname] = {"terms": r["terms"], "thanks_injected": len(injected),
                         "same_as_none": f"{sum(b == x for b, x in zip(base, r['meeting_texts']))}/{len(base)}", "injected_examples": injected[:6]}
        print(vname, json.dumps({k: v for k, v in report[vname].items() if k != "injected_examples"}, ensure_ascii=False), flush=True)
    (OUT / "hot_context.json").write_text(json.dumps({"report": report, "raw": res}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--meetings", nargs="*", default=MEETINGS)
    ap.add_argument("--refeature", action="store_true", help="只重算切句特徵（seg_voiced_s）併入既有 rows.jsonl，不重跑 Whisper")
    ap.add_argument("--keep-glossary", action="store_true", help="保留使用者詞彙表（app 會把它當 Whisper initial_prompt）")
    ap.add_argument("--out", default="rows.jsonl")
    ap.add_argument("--prompt-variants", action="store_true",
                    help="比較詞彙表餵給 Whisper 的方式（需 --keep-glossary）：多冒出的「謝謝」與 tts_terms 專有名詞辨識率")
    ap.add_argument("--hot-context", action="store_true",
                    help="v3.15：依情境挑 ≤8 個 hotwords 的評測（需 --keep-glossary），結果 hot_context.json")
    ap.add_argument("--app-path", action="store_true", help="用 app 現在的 WhisperASR.transcribe()（含過濾）代替原始 Whisper 輸出")
    ap.add_argument("--controls", action="store_true",
                    help="真的說謝謝的對照組：tests/_artifacts/asr_halluc/tts/*.wav 混進 AMI 會議底噪，走 app 完整 transcribe()，不能被過濾掉")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    # 已安裝 app 的設定在 %LOCALAPPDATA%\TeamsLiveTranslator\config.json（開發環境的 CONFIG_PATH 可能是別的檔）
    import os

    user_path = Path(os.path.expandvars(r"%LOCALAPPDATA%\TeamsLiveTranslator\config.json"))
    user = json.loads(user_path.read_text(encoding="utf-8")) if user_path.is_file() else {}
    cfg = cfg_mod.AppConfig()
    for k, v in user.items():  # 只套語音辨識與斷句相關設定
        if (k.startswith(("whisper_", "vad_", "adaptive", "progressive", "segment", "max_utterance", "interim_", "speaker_sens"))
                and hasattr(cfg, k)):
            setattr(cfg, k, v)
    cfg.source_language = "en"
    if not args.keep_glossary:
        cfg.glossary = {}
    if args.refeature:
        old = [json.loads(line) for line in (OUT / "rows.jsonl").open(encoding="utf-8")]
        by_m: dict = {}
        for r in old:
            by_m.setdefault(r["meeting"], []).append(r)
        for m, rs in by_m.items():
            fs = finals(m, cfg)
            assert len(fs) == len(rs), (m, len(fs), len(rs))
            for r, f in zip(rs, fs):
                assert abs(r["t0"] - round(f[0], 2)) < 0.02, (m, r["t0"], f[0])
                r["seg_voiced_s"] = round(f[4], 2)
            print(f"  {m}: refeatured {len(rs)}", flush=True)
        with (OUT / "rows.jsonl").open("w", encoding="utf-8") as f:
            for r in old:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        return 0
    asr = vad_asr.WhisperASR(cfg, lambda *_: None)
    model = asr._ensure_model()
    print("model:", cfg.whisper_model, cfg.whisper_compute_type, flush=True)
    if args.controls:
        return run_controls(asr, cfg)
    if args.prompt_variants:
        return run_prompt_variants(model, cfg, args.meetings)
    if args.hot_context:
        return run_hot_context(model, cfg, args.meetings)
    vad = vad_asr.StreamingSileroVAD()
    rows = []
    for m in args.meetings:
        segs = load_rttm(DATA / f"{m}.rttm")
        t = time.time()
        fs = finals(m, cfg)
        for t0, t1, audio, by_change, seg_voiced in fs:
            dur = len(audio) / SR
            if args.app_path:  # app 現在的完整流程（hotwords＋謝謝二次確認＋幻覺過濾）；空字串 = 被濾掉
                text, _ = asr.transcribe(audio, True, voiced_s=seg_voiced)
                lp, nsp = 0.0, 0.0
            else:  # 原始 Whisper 輸出（v3.10 的詞彙表提示句寫法，用 --keep-glossary 重現）
                prompt = (f"Meeting vocabulary and acronyms: {asr._glossary_hotwords(cfg)}." if cfg.glossary else None)
                segments, _ = model.transcribe(audio, language="en", beam_size=3, best_of=1, temperature=0.0, repetition_penalty=1.15,
                                               no_repeat_ngram_size=3, compression_ratio_threshold=2.2, initial_prompt=prompt,
                                               condition_on_previous_text=False, vad_filter=False, no_speech_threshold=0.65)
                segs_out = list(segments)
                kept = [s for s in segs_out if getattr(s, "no_speech_prob", 0.0) <= 0.85 and s.text.strip()]
                text = " ".join(s.text.strip() for s in kept).strip()
                lp = float(np.mean([s.avg_logprob for s in kept])) if kept else -1.0
                nsp = float(max((s.no_speech_prob for s in segs_out), default=0.0))
            rows.append({
                "meeting": m, "t0": round(t0, 2), "dur": round(dur, 2), "text": text,
                "words": len(re.findall(r"[A-Za-z0-9']+", text)),
                "ref_s": round(ref_speech(segs, t0, t1), 2),
                "vad_s": round(vad_voiced_s(vad, audio, cfg.vad_threshold), 2),
                "seg_voiced_s": round(seg_voiced, 2),
                "rms": round(float(np.sqrt(np.mean(audio * audio))), 4),
                "logprob": round(lp, 3), "no_speech": round(nsp, 3), "by_change": by_change,
                "filtered_now": vad_asr._is_hallucination(text, dur, lp),
            })
        print(f"  {m}: {len(fs)} finals in {time.time() - t:.0f}s", flush=True)
    with (OUT / args.out).open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("rows:", len(rows), "->", OUT / args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
