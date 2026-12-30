"""逐字稿 → .srt / .ass 匯出回歸測試。

執行：.\\.venv\\Scripts\\python.exe tests\\test_subtitle_export.py
另外若本機有打包版逐字稿（%LOCALAPPDATA%\\TeamsLiveTranslator\\transcripts），會以最新一份 .txt 實際試轉（只讀，輸出到暫存目錄）。
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.subtitle_export import export_file, load_entries, to_ass, to_srt  # noqa: E402

SRT_TIME = re.compile(r"^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}$")


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


def main() -> int:
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        base = 1_764_740_000.0
        jl = tmp / "teams_transcript_x.jsonl"
        recs = [
            {"t_start": base + 0.0, "t_end": base + 2.5, "speaker": "Alice", "language": "en", "original": "Hello everyone.", "translation": "大家好。"},
            {"t_start": base + 2.6, "t_end": base + 2.9, "speaker": "", "language": "en", "original": "OK", "translation": "好"},
            {"t_start": base + 3.0, "t_end": base + 9.0, "speaker": "Bob", "language": "en", "original": "Use {braces} and \\N here", "translation": "使用 {大括號}"},
        ]
        jl.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")
        ents = load_entries(jl)
        print("[jsonl]")
        ok &= check("3 entries, starts at 0", len(ents) == 3 and ents[0].start == 0.0, [(e.start, e.end) for e in ents])
        ok &= check("short line padded but no overlap with next", abs(ents[1].start - 2.6) < 1e-6 and ents[1].end <= ents[2].start - 0.05 + 1e-9, (ents[1].start, ents[1].end))
        ok &= check("real end time kept", abs(ents[2].end - 9.0) < 1e-6, ents[2].end)

        srt = to_srt(ents, "bilingual", True)
        blocks = srt.strip().split("\n\n")
        ok &= check("srt: 3 numbered blocks", len(blocks) == 3 and blocks[0].startswith("1\n"), blocks[:1])
        ok &= check("srt: valid time lines", all(SRT_TIME.match(b.split("\n")[1]) for b in blocks))
        ok &= check("srt: bilingual order + speaker", blocks[0].split("\n")[2:] == ["【Alice】大家好。", "Hello everyone."], blocks[0])
        ok &= check("srt: translation-only", to_srt(ents, "translation", False).split("\n\n")[0].split("\n")[2:] == ["大家好。"])

        ass = to_ass(ents, "bilingual", True, "Noto Sans TC")
        ok &= check("ass: header + styles use font", "[Events]" in ass and "Style: Translation,Noto Sans TC," in ass)
        dl = [l for l in ass.splitlines() if l.startswith("Dialogue:")]
        ok &= check("ass: 3 dialogue lines", len(dl) == 3, len(dl))
        ok &= check("ass: time format H:MM:SS.cc", dl[0].split(",")[1:3] == ["0:00:00.00", "0:00:02.50"], dl[0])
        ok &= check("ass: bilingual uses \\N{\\rOriginal}", "\\N{\\rOriginal}Hello everyone." in dl[0], dl[0])
        txt3 = dl[2].split(",", 9)[9]
        ok &= check("ass: user braces/backslashes escaped", "{大括號}" not in txt3 and "｛大括號｝" in txt3 and "＼N here" in txt3, txt3)

        print("[legacy txt]")
        tx = tmp / "teams_transcript_y.txt"
        tx.write_text(
            "[23:59:58] 【Alice】 (en) Before midnight\n-> 午夜前\n\n"
            "[00:00:03] (en) After midnight\n-> 午夜後\n\n"
            "[00:00:30] (ja) こんにちは\n-> 你好\n\n",
            encoding="utf-8",
        )
        te = load_entries(tx)
        ok &= check("txt: 3 entries parsed", len(te) == 3, len(te))
        ok &= check("txt: midnight wrap handled (5s gap)", abs(te[1].start - 5.0) < 1e-6, [e.start for e in te])
        ok &= check("txt: end estimated before next start", te[0].end <= te[1].start - 0.05 + 1e-9 and te[0].end - te[0].start >= 1.2, (te[0].start, te[0].end))
        ok &= check("txt: long gap capped at 6s", abs((te[1].end - te[1].start) - 6.0) < 1e-6, te[1].end - te[1].start)
        ok &= check("txt: speaker + translation", te[0].speaker == "Alice" and te[0].translation == "午夜前")

        print("[files]")
        n = export_file(jl, tmp / "out.srt")
        raw = (tmp / "out.srt").read_bytes()
        ok &= check("export_file .srt writes UTF-8 BOM", n == 3 and raw.startswith(b"\xef\xbb\xbf"), raw[:3])
        n = export_file(tx, tmp / "out.ass", mode="translation")
        ok &= check("export_file .ass from txt", n == 3 and (tmp / "out.ass").read_text(encoding="utf-8-sig").startswith("[Script Info]"))
        try:
            export_file(jl, tmp / "out.vtt")
            ok &= check("unsupported output rejected", False)
        except ValueError:
            ok &= check("unsupported output rejected", True)

        real_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "transcripts"
        reals = sorted(real_dir.glob("teams_transcript_*.txt"), key=lambda p: p.stat().st_mtime, reverse=True) if real_dir.is_dir() else []
        reals = [p for p in reals if p.stat().st_size > 0]
        print("[real transcript]")
        if not reals:
            print("  SKIP  no non-empty packaged transcript found")
        else:
            src = reals[0]
            n_srt = export_file(src, tmp / "real.srt")
            n_ass = export_file(src, tmp / "real.ass")
            body = (tmp / "real.srt").read_text(encoding="utf-8-sig")
            times = [l for l in body.splitlines() if " --> " in l]
            ok &= check(f"{src.name}: {n_srt} lines exported, all timecodes valid", n_srt > 0 and n_srt == n_ass and all(SRT_TIME.match(t) for t in times), n_srt)

    print("ALL_SUBTITLE_EXPORT_CHECKS_PASSED" if ok else "SUBTITLE_EXPORT_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
