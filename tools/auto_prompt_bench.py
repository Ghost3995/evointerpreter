"""v3.49.1：來源「自動偵測」時，繁體提示句會不會讓英文被寫成中文（AMI 1500 句 29.7%）。

同一個模型、同一組參數（跟 WhisperASR._run_whisper 一樣），只差 initial_prompt 有沒有帶「以下是繁體中文的會議內容。」：
- 英文：AMI 會議錄音（tests/_artifacts/asr_halluc/rows.jsonl 的切段，≥ 3 個字）→ 輸出裡有 2 個以上漢字＝被寫成中文。
- 中文：AISHELL6-Whisper 的一般講話（tests/_artifacts/whisper_zh，非商用、不打包）→ 字錯率（兩邊都轉簡體、只比漢字與英數）、
  沒漢字的句數（被寫成別的語言）、空白句數。

資料只在 tests/_artifacts。用法：python tools/auto_prompt_bench.py [--n 300] [--device cuda|cpu] [--out file.json]
CUDA 先用 vad_asr.probe_cuda_whisper_safe() 確認；顯示卡不能用就停（不偷偷改量 CPU，除非 --device cpu）。"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import vad_asr  # noqa: E402
from app.zh_script import to_simplified  # noqa: E402

ART = ROOT / "tests" / "_artifacts"
HAN = re.compile(r"[一-鿿]")
KEEP = re.compile(r"[一-鿿A-Za-z0-9]")


def read_wav(path: Path, t0: float = 0.0, dur: float | None = None) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        assert sw == 2, (path.name, sw)
        w.setpos(int(t0 * sr))
        n = w.getnframes() - int(t0 * sr) if dur is None else int(dur * sr)
        a = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
    a = a.reshape(-1, ch).mean(axis=1) if ch > 1 else a
    if sr != 16000:
        f = sr // 16000
        assert f * 16000 == sr, (path.name, sr)
        k = np.arange(-48, 49)
        taps = np.sinc(k / f) * np.hamming(len(k)) / f  # 低通（截止 8 kHz）再每 f 個取 1 個
        a = np.convolve(a, taps / taps.sum(), mode="same")[::f].astype(np.float32)
    return a


def english_set(n: int) -> list[tuple[str, np.ndarray]]:
    out = []
    for line in (ART / "asr_halluc" / "rows.jsonl").open(encoding="utf-8"):
        r = json.loads(line)
        if r.get("words", 0) < 3 or not (ART / "ami" / f"{r['meeting']}.Mix-Headset.wav").exists():
            continue
        out.append((f"{r['meeting']}@{r['t0']}", read_wav(ART / "ami" / f"{r['meeting']}.Mix-Headset.wav",
                                                           max(0.0, r["t0"] - 0.2), r["dur"] + 0.4)))
        if len(out) >= n:
            break
    return out


def chinese_set(n: int) -> list[tuple[str, str, np.ndarray]]:
    refs = {}
    for line in (ART / "whisper_zh" / "meta" / "text_sentence").open(encoding="utf-8"):
        k, _, t = line.strip().partition(" ")
        refs[k] = t
    out = []
    for p in sorted((ART / "whisper_zh" / "audio").glob("*__normal__*.wav")):
        key = p.stem.split("__")[-1]
        if key in refs:
            out.append((key, refs[key], read_wav(p)))
        if len(out) >= n:
            break
    return out


def cer(ref: str, hyp: str) -> tuple[int, int]:
    r = KEEP.findall(to_simplified(ref))
    h = KEEP.findall(to_simplified(hyp))
    d = list(range(len(h) + 1))
    for i, rc in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, hc in enumerate(h, 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (rc != hc))
            prev, d[j] = d[j], cur
    return d[len(h)], len(r)


def run(model, audio: np.ndarray, prompt: str | None) -> tuple[str, str]:
    segs, info = model.transcribe(audio, language=None, beam_size=3, best_of=1, temperature=0.0,
                                  repetition_penalty=1.15, no_repeat_ngram_size=3, compression_ratio_threshold=2.2,
                                  initial_prompt=prompt, condition_on_previous_text=False, vad_filter=False,
                                  no_speech_threshold=0.65)
    return "".join(s.text for s in segs).strip(), info.language


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--device", default="cuda", choices=("cuda", "cpu"))
    ap.add_argument("--out", default=str(ART / "auto_prompt_bench.json"))
    a = ap.parse_args()
    from faster_whisper import WhisperModel
    if a.device == "cuda":
        ok, why = vad_asr.probe_cuda_whisper_safe()
        if not ok:
            print("CUDA 不能用，不量：", why)
            return 2
        model = WhisperModel(a.model, device="cuda", compute_type="int8_float16")
    else:
        model = WhisperModel(a.model, device="cpu", compute_type="int8", cpu_threads=8)
    en, zh = english_set(a.n), chinese_set(a.n)
    conds = {"old_prompt": vad_asr.TRADITIONAL_ZH_PROMPT, "new_no_prompt": None}
    res: dict = {"n_en": len(en), "n_zh": len(zh), "model": a.model, "device": a.device}
    for name, prompt in conds.items():
        t = time.time()
        flips, en_langs = 0, {}
        for _, au in en:
            text, lang = run(model, au, prompt)
            en_langs[lang] = en_langs.get(lang, 0) + 1
            flips += len(HAN.findall(text)) >= 2
        errs = tot = no_han = empty = 0
        for _, ref, au in zh:
            text, _ = run(model, au, prompt)
            e, n = cer(ref, text)
            errs, tot = errs + e, tot + n
            no_han += bool(text) and not HAN.search(text)
            empty += not text
        res[name] = {"en_written_as_chinese": flips, "en_detected": en_langs,
                     "zh_cer": round(errs / max(1, tot), 4), "zh_not_chinese": no_han, "zh_empty": empty,
                     "seconds": round(time.time() - t, 1)}
        print(name, json.dumps(res[name], ensure_ascii=False), flush=True)
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
