"""v3.17 會議助理實機檢查（開發用）：用公開 AMI 會議（ES2004a，CC BY 4.0）的辨識結果依時間順序一句句餵給
LiveAssistant（時鐘用會議時間），只用本機 LM Studio／Ollama，記錄每次整理的秒數與最後的重點／待辦。
結果放在 tests/_artifacts/assistant_real/（不進 repo）。跑完要 `lms unload` 卸掉測試載入的模型。

  python tools/assistant_real_check.py [--meeting ES2004a] [--model 模型名] [--lang zh-TW]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import meeting_assistant as ma  # noqa: E402
from app import meeting_summary as ms  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.pipeline import SubtitleItem  # noqa: E402

ROWS = ROOT / "tests" / "_artifacts" / "asr_halluc" / "rows.jsonl"
OUT = ROOT / "tests" / "_artifacts" / "assistant_real"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--meeting", default="ES2004a")
    ap.add_argument("--model", default="")
    ap.add_argument("--lang", default="zh-TW")
    ap.add_argument("--old", action="store_true", help="v3.47 之前的做法（不請伺服器照 JSON 格式、嚴格讀、不縮短）")
    a = ap.parse_args()
    if a.old:
        ma.JSON_FORMAT = ma.LENIENT_PARSE = ma.SHRINK_ON_CONTEXT = ma.RUNAWAY_CAP = False
    OUT.mkdir(parents=True, exist_ok=True)
    rows = [json.loads(x) for x in ROWS.read_text(encoding="utf-8").splitlines() if x.strip()]
    rows = [r for r in rows if r["meeting"] == a.meeting and r["text"].strip()]
    cfg = AppConfig()
    cfg.target_language = a.lang
    ep = ms.resolve_endpoint(cfg)
    if ep.is_cloud:
        sys.exit("找到的是雲端 LLM：這個檢查只用本機模型")
    if a.model:
        ep.model, ep.label = a.model, f"本機：{a.model}"
    now = [0.0]
    times = []

    def request(e, prompt):
        t0 = time.time()
        out = ms._chat(e, prompt, None, ma.NOTES_SCHEMA if ma.JSON_FORMAT else None,
                      *((ma.MAX_REPLY_CHARS, ma.MAX_REPLY_S) if ma.RUNAWAY_CAP else ()))
        times.append(round(time.time() - t0, 1))
        return out

    asst = ma.LiveAssistant(lambda: ep, lambda: a.lang, request=request, clock=lambda: now[0])
    asst.enable(True)
    base = 1_700_000_000.0
    print(f"{a.meeting}: {len(rows)} sentences, model {ep.label}", flush=True)
    for i, r in enumerate(rows):
        now[0] = r["t0"]
        if asst.feed(SubtitleItem(i, "", "en", r["text"], "", True, t_start=base + r["t0"])):
            asst.thread.join()  # 實際會議中不會等；這裡等完才繼續，量每次的秒數
            print(f"  update {asst.updates} at {r['t0'] / 60:.1f} min: {times[-1]}s, points={len(asst.notes.points)} todos={len(asst.notes.todos)} | {asst.status}", flush=True)
    t = asst.finish()
    if t is not None:
        t.join()
    slug = "".join(c if c.isalnum() or c in "-." else "_" for c in ep.model)
    out = OUT / f"{a.meeting}_{slug}_{a.lang}{'_old' if a.old else ''}.md"
    out.write_text(ma.as_markdown(asst.notes, a.lang.startswith("zh"), f"{a.meeting} — {ep.label}")
                   + f"\n> updates={asst.updates}, seconds per update={times}\n", encoding="utf-8")
    tag = "old" if a.old else "new"
    print(f"RESULT {tag} {a.meeting} ok={asst.successes} failures={json.dumps(asst.failures, ensure_ascii=False)} "
          f"points={len(asst.notes.points)} todos={len(asst.notes.todos)}", flush=True)
    print(f"done: {asst.updates} updates, median {sorted(times)[len(times) // 2] if times else 0}s, max {max(times or [0])}s -> {out}")


if __name__ == "__main__":
    main()
