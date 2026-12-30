"""v3.13 會後摘要實機檢查（開發用）：用公開 AMI 會議（ES2004a，CC BY 4.0）的辨識結果組成逐字稿，
交給本機 LM Studio／Ollama 產生摘要，量時間並把結果放在 tests/_artifacts/summary_real/（不進 repo）。
不會送到雲端：找不到本機 LLM 就停止。

  python tools/summary_real_check.py [--meeting ES2004a] [--model 模型名]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import meeting_summary as ms  # noqa: E402
from app.config import AppConfig  # noqa: E402

ROWS = ROOT / "tests" / "_artifacts" / "asr_halluc" / "rows.jsonl"  # tools/asr_halluc_bench.py 的 AMI 辨識結果
OUT = ROOT / "tests" / "_artifacts" / "summary_real"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--meeting", default="ES2004a")
    ap.add_argument("--model", default="")
    ap.add_argument("--lang", default="zh-TW")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    rows = [json.loads(x) for x in ROWS.read_text(encoding="utf-8").splitlines() if x.strip()]
    rows = [r for r in rows if r["meeting"] == a.meeting and r["text"].strip()]
    base = 1_700_000_000.0
    slug = "".join(c if c.isalnum() or c in "-." else "_" for c in (a.model or "auto"))
    tr = OUT / f"teams_transcript_{a.meeting}_{slug}_{a.lang}.jsonl"  # 每個模型各自一份，不會拿到舊結果
    ms.summary_path(tr).unlink(missing_ok=True)
    tr.write_text("\n".join(json.dumps({"t_start": base + r["t0"], "t_end": base + r["t0"] + r["dur"], "original": r["text"],
                                        "translation": "", "speaker": "", "language": "en"}) for r in rows), encoding="utf-8")
    cfg = AppConfig()
    cfg.target_language = a.lang
    ep = ms.resolve_endpoint(cfg)
    if ep.is_cloud:
        sys.exit("找到的是雲端 LLM：這個檢查只用本機模型")
    if a.model:
        ep.model, ep.label = a.model, f"本機：{a.model}"
    raw_tidy = ms.tidy_summary

    def keep_raw(text: str, zh: bool = True) -> str:  # 原始回覆另存，方便檢查清理規則
        tr.with_name(tr.stem + "_raw.md").write_text(text, encoding="utf-8")
        return raw_tidy(text, zh)

    ms.tidy_summary = keep_raw
    entries = ms.load_entries(tr)
    chunks = ms.chunk_lines(ms.transcript_lines(entries))
    print(f"{a.meeting}: {len(entries)} sentences, {len(chunks)} parts, model {ep.label}", flush=True)
    t0 = time.time()
    out = ms.generate(tr, cfg, lambda e, n: False, endpoint=ep,
                      progress=lambda d, t: print(f"  {d}/{t}  {time.time() - t0:.0f}s", flush=True))
    print(f"done in {time.time() - t0:.0f}s -> {out}")


if __name__ == "__main__":
    main()
