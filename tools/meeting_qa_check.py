"""v3.62 問這場會議：真的會議錄音＋真的模型量一次（藍圖 3.62）。

  python tools/meeting_qa_check.py --make ES2004a            # 公開會議錄音（AMI）走 App 的影片字幕同一條路 → 逐字稿 .jsonl
  python tools/meeting_qa_check.py --ask <逐字稿.jsonl> <問題.json> [--route auto|search|scan|all]

--make：真的 Whisper＋AI 離線翻譯（跟 tools/long_run_bench.py 同樣的設定），逐字稿存到 tests/_artifacts/meeting_qa/。
--ask：只用 LM Studio 裡「已經載入」的模型（不載入、不卸載任何模型；沒有已載入的就不跑）。
問題檔：[{"q": "...", "expect": ["答案裡要有的字", ...], "lines": [應該引用的句子編號, ...]}, ...]；
expect 每組至少一個對到算答對（同一組用 | 分開幾種寫法）；lines 有一句被引用到算出處對。
結果：tests/_artifacts/meeting_qa/result_<route>.json，最後一行 QA_RESULT {json}。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ["TLT_QUIET_NOTIFY"] = "1"
OUT = ROOT / "tests" / "_artifacts" / "meeting_qa"


def make(name: str) -> Path:
    from PySide6.QtCore import QCoreApplication

    QCoreApplication.instance() or QCoreApplication([])
    import long_run_bench as lrb

    import app.config as cfg_mod
    from app import video_subs as vs

    src = ROOT / "tests" / "_artifacts" / "ami" / f"{name}.Mix-Headset.wav"
    OUT.mkdir(parents=True, exist_ok=True)
    work = Path(os.environ.get("TEMP", str(OUT))) / "tlt_meeting_qa"
    work.mkdir(exist_ok=True)
    media = work / f"{name}.wav"
    if not media.exists():
        os.link(src, media)
    for f in work.glob(f"{name}*.srt"):
        f.unlink()
    cfg, pipe = lrb.make_pipeline(cfg_mod)
    cfg.enable_speaker_diarization = True
    lrb.wait_ready(pipe)
    engine = pipe.file_engine()
    engine.transcript_dir = lambda: OUT
    job = vs.VideoJob(media)
    t0 = time.monotonic()
    vs.run_job(job, engine)
    pipe.shutdown()
    print(f"made {job.transcript_path} lines={job.lines} speakers={job.speakers} took={time.monotonic() - t0:.0f}s state={job.state} {job.error}")
    return job.transcript_path


def endpoint():
    from app import meeting_summary as ms
    from app import translator as tr

    url = tr.LMSTUDIO_AUTO_URL
    loaded = sorted(ms._loaded_models(url))
    if not loaded:
        raise SystemExit("LM Studio 沒有已載入的模型（這個工具不載入模型）")
    model = next((m for m in loaded if (ms.model_size_b(m) or 0) >= ms.SUMMARY_MIN_B and not ms.is_reasoning_model(m)), loaded[0])
    return ms.SummaryEndpoint(url, "", model, f"LM Studio：{model}", False)


def ask(path: Path, qfile: Path, route: str) -> dict:
    from app import meeting_qa as qa
    from app import meeting_summary as ms
    from app.subtitle_export import load_entries

    entries = load_entries(path)
    ep = endpoint()
    questions = json.loads(qfile.read_text(encoding="utf-8"))
    rows = []
    for item in questions:
        bot = qa.MeetingQA(lambda prompt, stop: ms._chat(ep, prompt, stop, max_chars=qa.CALL_MAX_CHARS, max_s=qa.CALL_MAX_S))
        a = bot.ask(entries, item["q"], route=route)
        low = a.text.casefold()
        right = all(any(alt.casefold() in low for alt in grp.split("|")) for grp in item.get("expect", []))
        want = set(item.get("lines", []))
        cited_ok = bool(want & set(a.cites)) if want else None
        rows.append({"q": item["q"], "answer": a.text, "cites": a.cites, "route": a.route, "calls": a.calls,
                     "lines_sent": a.lines_sent, "took_s": a.took_s, "not_found": a.not_found, "uncited": a.uncited,
                     "right": right if item.get("expect") else None, "cited_ok": cited_ok,
                     "should_be_missing": bool(item.get("missing"))})
        print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    graded = [r for r in rows if r["right"] is not None]
    missing = [r for r in rows if r["should_be_missing"]]
    took = sorted(r["took_s"] for r in rows)
    res = {"route": route, "model": ep.model, "lines": len(entries), "questions": len(rows),
           "right": sum(1 for r in graded if r["right"]), "graded": len(graded),
           "cited_ok": sum(1 for r in rows if r["cited_ok"]), "cite_checked": sum(1 for r in rows if r["cited_ok"] is not None),
           "missing_said_missing": sum(1 for r in missing if r["not_found"]), "missing": len(missing),
           "invented_cites": sum(1 for r in missing if r["cites"]),
           "median_s": took[len(took) // 2] if took else 0, "max_s": took[-1] if took else 0,
           "calls_total": sum(r["calls"] for r in rows), "rows": rows}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"result_{route}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--make")
    ap.add_argument("--ask", nargs=2)
    ap.add_argument("--route", default="auto")
    a = ap.parse_args()
    if a.make:
        make(a.make)
    if a.ask:
        res = ask(Path(a.ask[0]), Path(a.ask[1]), a.route)
        print("QA_RESULT " + json.dumps({k: v for k, v in res.items() if k != "rows"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
