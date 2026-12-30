"""v3.60 真機檢查：用真的 AI 離線翻譯（Hy-MT3-1.8B）把一份 .pptx／.docx 做成中英對照 Word，量時間、印前幾列對照。

用法：python -I tools/deck_preview_check.py <repo> <檔案|flores> [--gpu]
- flores --compare：同 40 段各翻兩次（整段一次 vs 逐句再接起來），跟 FLORES 繁中參考譯文算 chrF（成對 bootstrap）。
- flores：用 FLORES-200 devtest 前 120 句（真的英文句子）做一份 .docx（每段 3 句、每 4 段一個標題）來量。
- 檔案先複製到 tests/_artifacts/deck_preview/，結果也存在那裡（不動原檔的資料夾）。
- 預設用 CPU 版 llama-server（tests/_artifacts/igpu_bench/llama_cpu；顯示卡常被別的程式佔滿），--gpu 用已安裝的版本。
- 不寫回已安裝 TLT 的設定；結束就關掉 llama-server。
"""
from __future__ import annotations

import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

REPO = Path(sys.argv[1])
SRC = Path(sys.argv[2])
GPU = "--gpu" in sys.argv
sys.path.insert(0, str(REPO))

from app import deck_preview, local_mt  # noqa: E402

OUT = REPO / "tests" / "_artifacts" / "deck_preview"
LLAMA_CPU = REPO / "tests" / "_artifacts" / "igpu_bench" / "llama_cpu" / "llama-server.exe"


def flores_docx(path: Path) -> None:
    from xml.sax.saxutils import escape

    lines = [x.strip() for x in (REPO / "tests" / "_artifacts" / "flores200_dl" / "flores200_dataset" / "devtest"
                                 / "eng_Latn.devtest").read_text(encoding="utf-8").splitlines() if x.strip()][:120]
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = []
    for i in range(0, len(lines), 3):
        if i % 12 == 0:
            body.append(f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Part {i // 12 + 1}</w:t></w:r></w:p>')
        body.append(f'<w:p><w:r><w:t xml:space="preserve">{escape(" ".join(lines[i:i + 3]))}</w:t></w:r></w:p>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {w}><w:body>{"".join(body)}</w:body></w:document>')


def compare(eng) -> int:
    """整段翻 vs 逐句翻（U34：品質第一，先量再決定切多細）。"""
    sys.path.insert(0, str(REPO / "tools"))
    from half_sentence_bench import chrf_from, chrf_stats, paired_bootstrap

    dev = REPO / "tests" / "_artifacts" / "flores200_dl" / "flores200_dataset" / "devtest"
    en = [x.strip() for x in (dev / "eng_Latn.devtest").read_text(encoding="utf-8").splitlines() if x.strip()][:120]
    zh = [x.strip() for x in (dev / "zho_Hant.devtest").read_text(encoding="utf-8").splitlines() if x.strip()][:120]
    sa, sb, ta, tb = [], [], 0.0, 0.0
    for i in range(0, 120, 3):
        ref = "".join(zh[i:i + 3])
        t0 = time.monotonic()
        para = eng.translate(" ".join(en[i:i + 3]), "en", "zh-TW")
        t1 = time.monotonic()
        sent = "".join(eng.translate(x, "en", "zh-TW") for x in en[i:i + 3])
        t2 = time.monotonic()
        ta, tb = ta + t1 - t0, tb + t2 - t1
        sa.append(chrf_stats(sent, ref))
        sb.append(chrf_stats(para, ref))
    d, lo, hi = paired_bootstrap(sa, sb)
    print(f"COMPARE_RESULT sentence_chrf={chrf_from(sa):.2f} paragraph_chrf={chrf_from(sb):.2f} "
          f"para_minus_sent={d:+.2f} ci=[{lo:+.2f},{hi:+.2f}] para_s={ta:.0f} sent_total_s={tb:.0f}")
    return 0


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if str(SRC) == "flores":
        src = OUT / "flores120.docx"
        flores_docx(src)
    else:
        src = OUT / SRC.name
        shutil.copy2(SRC, src)
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"
    eng = local_mt.HymtEngine(base)
    eng._save_manifest = lambda data: None
    if not GPU and LLAMA_CPU.is_file():
        local_mt.CPU_MAX_MEDIAN_S = 99.0
        eng.cmd_override = [str(LLAMA_CPU)]
        eng.installed_runtime = lambda: "cpu"
    eng.start_async(threads=2)
    if not eng.wait_ready(400):
        print("NOT_READY", eng.state())
        return 2
    if "--compare" in sys.argv:
        try:
            return compare(eng)
        finally:
            eng.stop()
    try:
        t0 = time.monotonic()
        job = deck_preview.run_job(deck_preview.DeckJob(src), lambda text, lang: eng.translate(text, lang, "zh-TW"), "zh-TW")
        dt = time.monotonic() - t0
    finally:
        eng.stop()
    print(f"DECK_RESULT state={job.state} units={job.total} seconds={dt:.1f} stats={job.stats} out={job.out_path}")
    if job.out_path is not None:
        with zipfile.ZipFile(job.out_path) as z:
            doc = z.read("word/document.xml").decode("utf-8")
        import re

        cells = re.findall(r'<w:t xml:space="preserve">([^<]*)</w:t>', doc)
        print("\n".join(cells[:60]))
    return 0 if job.state == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
