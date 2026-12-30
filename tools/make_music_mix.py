"""v3.41：做一段「真人講話＋背景音樂＋只有音樂的空檔」的測試音檔，給 U34 檢查（沒人講話時畫面不能多出字）。

用法：python tools/make_music_mix.py [--wav tests/_artifacts/ami/ES2004a.Mix-Headset.wav] [--offset 60] [--seconds 300]
- 講話：AMI 公開會議錄音（只在 tests/_artifacts，不散布）。每 60 秒講話後插 10 秒只有音樂的空檔（Windows 內建鈴聲），
  講話時音樂壓低 22 dB 墊在後面（像影片的配樂）。
- 輸出：tests/_artifacts/music_mix.wav（16 kHz 單聲道）、music_mix_gaps.json（空檔在輸出檔裡的起訖秒數）。
"""
from __future__ import annotations

import argparse
import json
import os
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "tests" / "_artifacts"
SR = 16000


def read_wav(path: Path, offset: float = 0.0, seconds: float = 0.0) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        w.setpos(int(offset * sr))
        raw = w.readframes(int(seconds * sr) if seconds else w.getnframes())
    if sw != 2:
        raise ValueError(f"{path.name}: 要 16 bit")
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    a = a.reshape(-1, ch).mean(axis=1) if ch > 1 else a
    if sr != SR:
        idx = np.arange(0, len(a), sr / SR)
        a = np.interp(idx, np.arange(len(a)), a).astype(np.float32)
    return a


def music(seconds: float) -> np.ndarray:
    media = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Media"
    parts = [read_wav(f) for f in sorted(list(media.glob("Ring*.wav")) + list(media.glob("Alarm*.wav")))]
    parts = [p / (np.abs(p).max() + 1e-9) * 0.25 for p in parts if len(p) > SR]
    if not parts:
        raise SystemExit("找不到 Windows 鈴聲（C:\\Windows\\Media\\Ring*.wav）")
    out = np.concatenate(parts * (int(seconds * SR / sum(len(p) for p in parts)) + 1))
    return out[: int(seconds * SR)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", default=str(ART / "ami" / "ES2004a.Mix-Headset.wav"))
    ap.add_argument("--offset", type=float, default=60)
    ap.add_argument("--seconds", type=float, default=300)
    ap.add_argument("--every", type=float, default=60, help="每講幾秒插一段空檔")
    ap.add_argument("--gap", type=float, default=10, help="空檔幾秒")
    args = ap.parse_args()
    speech = read_wav(Path(args.wav), args.offset, args.seconds)
    chunks, gaps, pos = [], [], 0.0
    step = int(args.every * SR)
    for i in range(0, len(speech), step):
        sp = speech[i : i + step]
        chunks.append(sp + music(len(sp) / SR) * 10 ** (-22 / 20))
        pos += len(sp) / SR
        if i + step < len(speech):
            chunks.append(music(args.gap))
            gaps.append([round(pos, 2), round(pos + args.gap, 2)])
            pos += args.gap
    mix = np.clip(np.concatenate(chunks), -1, 1)
    out = ART / "music_mix.wav"
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((mix * 32767).astype(np.int16).tobytes())
    (ART / "music_mix_gaps.json").write_text(json.dumps({"source": Path(args.wav).name, "offset": args.offset, "gaps": gaps}), encoding="utf-8")
    print(f"{out.name}: {len(mix) / SR:.0f} 秒，只有音樂的空檔 {gaps}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
