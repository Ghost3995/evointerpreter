"""v3.24 中文被聽成英文的檢查（看中文影片冒出一大段英文胡話、中英夾雜）。

執行：.\.venv\Scripts\python.exe tools\lang_flip_bench.py  （CPU 跑 large-v3-turbo，不吃顯示卡記憶體）
- 英文真人會議（AMI EN2002a，tests/_artifacts/ami）切 4 秒段：自動偵測下的中文機率（不該觸發中文重聽）。
- 中文（Windows 語音 Hanhan 念句子）：自動偵測／來源設英文時 WhisperASR.transcribe 的結果與是否有中文重聽救回。
結果寫 tests/_artifacts/lang_flip.json。
"""
from __future__ import annotations

import json
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from app import config as cfg_mod  # noqa: E402
from app import vad_asr  # noqa: E402

SR = 16000
ZH = ["今天的會議我們先討論新產品的上市時間", "這個問題我覺得要請工程部門再確認一次", "次年都死掉了今天又復活一下子",
      "八月三十一日他陪著朋友去拜會議員", "我們的制度如果被破壞就蕩然無存了", "大家好歡迎收看今天的節目",
      "這支影片主要在講醫生怎麼看待這件事情", "如果預算不夠的話我們可能要延後一季"]


def main() -> int:
    from faster_whisper import WhisperModel
    import lang_speech_bench as lsb

    model = WhisperModel("large-v3-turbo", device="cpu", compute_type="int8", cpu_threads=8)
    res = {"en_chunks": [], "zh": []}
    with wave.open(str(ROOT / "tests/_artifacts/ami/EN2002a.Mix-Headset.wav"), "rb") as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    rng = np.random.default_rng(3)
    for st in sorted(rng.integers(60 * SR, len(pcm) - 5 * SR, 30)):
        seg = pcm[st:st + 4 * SR]
        if np.abs(seg).mean() < 0.005:
            continue
        lang, p, allp = model.detect_language(seg)
        res["en_chunks"].append((lang, round(p, 3), round(dict(allp).get("zh", 0.0), 4)))
    zh_max = max((z for _l, _p, z in res["en_chunks"]), default=0)
    print(f"AMI English chunks {len(res['en_chunks'])}: max zh prob {zh_max:.4f}, would recheck "
          f"{sum(1 for l, _p, z in res['en_chunks'] if l == 'en' and z >= vad_asr.ZH_RECHECK_PROB)}")
    lsb.SENT["zh"] = ZH
    with tempfile.TemporaryDirectory() as td:
        audio = lsb.synth(Path(td), "zh")
    # 句子之間 1.4 秒停頓：用能量切開
    frame = SR // 50
    e = np.array([np.abs(audio[i:i + frame]).mean() for i in range(0, len(audio) - frame, frame)])
    voiced = e > 0.01
    segs, start, quiet = [], None, 0
    for i, v in enumerate(voiced):
        if v:
            start = i if start is None else start
            quiet = 0
        elif start is not None:
            quiet += 1
            if quiet > 40:
                segs.append(audio[max(0, start * frame - 3200):(i - quiet) * frame + 3200])
                start, quiet = None, 0
    if start is not None:
        segs.append(audio[start * frame:])

    class M:
        def __init__(self, m):
            self.m, self.calls = m, []

        def transcribe(self, a, **kw):
            self.calls.append(kw.get("language"))
            return self.m.transcribe(a, **kw)

        def detect_language(self, a):
            self.calls.append("detect")
            return self.m.detect_language(a)

    for src in ("auto", "en"):
        cfg = cfg_mod.AppConfig()
        cfg.source_language, cfg.asr_provider, cfg.glossary = src, "local_whisper", {}
        asr = vad_asr.WhisperASR(cfg, lambda *_: None)
        wrapped = M(model)
        asr._ensure_model = lambda w=wrapped: w
        for k, seg in enumerate(segs):
            wrapped.calls.clear()
            raw, _a, info = asr._run_whisper(model, seg, cfg, True, None)
            text, lang = asr.transcribe(seg, True, voiced_s=len(seg) / SR)
            res["zh"].append({"src": src, "i": k, "first_pass": raw, "out": text, "lang": lang, "rechecked": "zh" in wrapped.calls[1:], "detected": "detect" in wrapped.calls})
            print(src, k, "|", raw[:60], "=>", text[:60], lang)
    # 雙語會議：來源 EN、剛有幾句中文，接著是真的英文 → 不能被改成中文
    cfg = cfg_mod.AppConfig()
    cfg.source_language, cfg.asr_provider, cfg.glossary = "en", "local_whisper", {}
    asr = vad_asr.WhisperASR(cfg, lambda *_: None)
    asr._ensure_model = lambda: model
    changed = 0
    res["en_after_zh"] = []
    for st in sorted(rng.integers(60 * SR, len(pcm) - 5 * SR, 12)):
        seg = pcm[st:st + 4 * SR]
        if np.abs(seg).mean() < 0.005:
            continue
        asr._recent_zh.extend([True, True, True])
        text, lang = asr.transcribe(seg, True, voiced_s=3.0)
        bad = sum(1 for c in text if "一" <= c <= "鿿") > 0
        changed += bad
        res["en_after_zh"].append((text, lang))
    print(f"real English right after Chinese (source EN): {len(res['en_after_zh'])} chunks, turned Chinese {changed}")
    (ROOT / "tests/_artifacts/lang_flip.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
