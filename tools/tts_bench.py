"""v3.21 念給對方聽：語音包安裝＋音標比對＋合成速度。

用法：.venv\\Scripts\\python tools\\tts_bench.py <packs 目錄> [ref_phonemes.json] [--model fp32 模型路徑] [--wav 輸出資料夾]
- packs 目錄裡已有模型檔就只驗證 SHA256，缺 espeak 就下載 wheel（~9 MB）解壓。
- ref_phonemes.json：kokoro-onnx（phonemizer）產生的參考音標 {句子: [en-us, en-gb]}，逐句比對。
資料只放 tests\\_artifacts。
"""

from __future__ import annotations

import json
import sys
import threading
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from app import voice_out as vo  # noqa: E402


def main() -> int:
    args = sys.argv[1:]
    packs = Path(args[0])
    ref = json.loads(Path(args[1]).read_text(encoding="utf-8")) if len(args) > 1 and not args[1].startswith("--") else {}
    model = args[args.index("--model") + 1] if "--model" in args else ""
    wav_dir = Path(args[args.index("--wav") + 1]) if "--wav" in args else None
    pack = vo.VoicePack(packs)
    if not pack.is_installed():
        t0 = time.perf_counter()
        pack.install(lambda f, s: None, threading.Event())
        print(f"install: {time.perf_counter() - t0:.1f}s, installed={pack.is_installed()}, disk={pack.disk_mb():.0f} MB")
    t0 = time.perf_counter()
    tts = vo.KokoroTts(pack)
    print(f"load: {time.perf_counter() - t0:.2f}s")
    if model:
        import onnxruntime as ort
        tts._sess = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
        print("model override:", Path(model).name)
    same = 0
    for s, (us, gb) in ref.items():
        mine_us = tts.phonemes(s, "af_heart")
        mine_gb = tts.phonemes(s, "bf_emma")
        ok = mine_us == us and mine_gb == gb
        same += ok
        if not ok:
            print("DIFF:", s[:50])
            print("  ref :", us)
            print("  mine:", mine_us)
    if ref:
        print(f"phonemes identical: {same}/{len(ref)}")
    sents = list(ref) or ["Can you send me the latest test report before Friday?"]
    tts.synth("Warm up.", "af_heart")
    tot_audio = tot_cpu = 0.0
    for i, s in enumerate(sents):
        for voice in ("af_heart", "am_michael"):
            t0 = time.perf_counter()
            a = tts.synth(s, voice)
            dt = time.perf_counter() - t0
            tot_audio += a.size / vo.SAMPLE_RATE
            tot_cpu += dt
            print(f"{voice:10s} {a.size / vo.SAMPLE_RATE:5.2f}s audio in {dt:5.2f}s  peak={np.abs(a).max():.2f}  {s[:40]}")
            if wav_dir:
                wav_dir.mkdir(parents=True, exist_ok=True)
                with wave.open(str(wav_dir / f"{i:02d}_{voice}.wav"), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(vo.SAMPLE_RATE)
                    w.writeframes((np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes())
    print(f"RTF overall: {tot_cpu / max(tot_audio, 1e-6):.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
