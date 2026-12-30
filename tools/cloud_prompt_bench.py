"""雲端語音辨識為什麼比本機錯得多（問題清單 #63）。

雲端（Groq whisper-large-v3-turbo）跟本機用的是同一個模型，差在 App 送出去的東西：
  本機：中文來源帶提示句「以下是繁體中文的會議內容。」＋詞彙表 hotwords，定稿 beam 3。
  雲端：3.36.1 以前什麼提示都沒帶（OpenAI 相容 API 有 prompt 欄位，只是沒用）。
這支工具在本機用同一個模型、同樣的句子，模擬雲端那次請求的幾種送法，量錯字率：
  app      ：本機現在的做法（WhisperASR.transcribe，真的那一條）
  cloud    ：雲端 3.36.1（沒有提示句；beam 1 與 beam 5 各量一次，雲端實際用哪個不知道）
  cloud+p  ：雲端修正後（帶跟本機一樣的提示句；有詞彙表時接在後面）
不連雲端、不用使用者的金鑰。素材只在 tests\\_artifacts（AISHELL6-Whisper 一般講話、Expresso 一般講話；只量不散布）。

執行：.\\.venv\\Scripts\\python.exe -I tools\\cloud_prompt_bench.py [--limit 30] [--lang zh|en|both]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import numpy as np  # noqa: E402

from app import vad_asr  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.zh_script import to_simplified  # noqa: E402

OUT = ROOT / "tests" / "_artifacts" / "cloud_prompt"
_PUNCT = re.compile(r"[\W_]+", re.UNICODE)


def units(text: str, lang: str) -> list:
    if lang == "zh":
        return [c for c in to_simplified(text) if "一" <= c <= "鿿" or c.isalnum()]
    import whisper_voice_bench as wvb

    return wvb.words(text)


def edits(a: list, b: list) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, y in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y))
        prev = cur
    return prev[-1]


def cloud_like(model, audio: np.ndarray, lang: str, beam: int, prompt) -> str:
    """一次雲端請求在服務那頭大概是怎麼跑的：整段送進去、指定語言、有 prompt 就當 initial_prompt。"""
    segs, _info = model.transcribe(audio, language=lang, beam_size=beam, initial_prompt=prompt, vad_filter=False,
                                   condition_on_previous_text=False, temperature=0.0)
    return "".join(s.text for s in segs).strip()


def run(lang: str, limit: int) -> dict:
    import whisper_voice_bench as wvb

    clips = wvb.load_clips_zh("normal", limit) if lang == "zh" else wvb.load_clips("default", limit)
    cfg = AppConfig(source_language=lang, whisper_model="large-v3-turbo", whisper_device="auto", asr_provider="local_whisper")
    cfg.glossary = {}
    asr = vad_asr.WhisperASR(cfg, lambda *_: None)
    model = asr._ensure_model()
    if "CUDA" not in asr.backend_label:
        print(f"不是在 NVIDIA 顯示卡上跑（{asr.backend_label}），不量。")
        return {}
    prompt = asr._build_initial_prompt(cfg)
    conds = {
        "app": lambda a: asr.transcribe(a, True, voiced_s=len(a) / 16000)[0],
        "cloud_b1": lambda a: cloud_like(model, a, lang, 1, None),
        "cloud_b5": lambda a: cloud_like(model, a, lang, 5, None),
        "cloud+p_b1": lambda a: cloud_like(model, a, lang, 1, prompt),
        "cloud+p_b5": lambda a: cloud_like(model, a, lang, 5, prompt),
    }
    res = {k: {"err": 0, "n": 0, "empty": 0, "trad": 0, "punct": 0} for k in conds}
    t0 = time.time()
    for _cid, ref, audio in clips:
        r = units(ref, lang)
        for k, fn in conds.items():
            hyp = fn(audio)
            res[k]["err"] += edits(r, units(hyp, lang))
            res[k]["n"] += len(r)
            res[k]["empty"] += 0 if hyp.strip() else 1
            res[k]["trad"] += 1 if (lang == "zh" and hyp and to_simplified(hyp) != hyp) else 0
            res[k]["punct"] += 1 if re.search(r"[，。？！,.?!]", hyp) else 0
    out = {"lang": lang, "clips": len(clips), "prompt": prompt, "seconds": round(time.time() - t0, 1), "backend": asr.backend_label,
           "results": {k: {**v, "rate": round(100.0 * v["err"] / max(1, v["n"]), 2)} for k, v in res.items()}}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--limit", type=int, default=30, help="每位講者用幾句")
    ap.add_argument("--lang", default="both", choices=("zh", "en", "both"))
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    for lang in (("zh", "en") if args.lang == "both" else (args.lang,)):
        rec = run(lang, args.limit)
        if not rec:
            return 2
        (OUT / f"results_{lang}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n{lang}：{rec['clips']} 句，{rec['backend']}，提示句 {rec['prompt']!r}")
        print(f"{'送法':<12}{'錯字率':>8}{'沒結果':>7}{'有標點':>7}{'繁體':>6}")
        for k, v in rec["results"].items():
            print(f"{k:<12}{v['rate']:>7.2f}%{v['empty']:>7}{v['punct']:>7}{v['trad']:>6}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
