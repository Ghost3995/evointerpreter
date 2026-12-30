"""產生 app/data/words_en_basic.txt（v3.48 生詞本：「基本字」＝不收的字）。

  python -I tools/make_basic_words.py <scowl-2020.12.07 解開的資料夾>

SCOWL size 10 + 20（english + american + british words），只留全小寫、純字母、3–14 個字母；
term_prep.derivable() 從表裡其他字推得出來的變化形（-s、-ed、-ing、un-、re- …）不另外存（和 words_en_common.txt 同一套規則）。
大小用 tools/../tests/_artifacts/asr_halluc/rows.jsonl（AMI 四場會議）挑過：size 20 每場 20–50 個生詞，size 35 會漏掉 intuition、majestic 這類字。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import term_prep as tp  # noqa: E402

src = Path(sys.argv[1]) / "final"
words = set()
for lv in (10, 20):
    for kind in ("english-words", "american-words", "british-words"):
        f = src / f"{kind}.{lv}"
        if not f.exists():
            continue
        for ln in f.read_text(encoding="latin-1").splitlines():
            w = ln.strip()
            if w.isascii() and w.isalpha() and w.islower() and 3 <= len(w) <= 14:
                words.add(w)
keep = {w for w in words if not tp.derivable(w, words - {w})}
keep = sorted(keep | {w for w in words if not tp.derivable(w, keep)})  # 互相推得出來而兩個都被拿掉的，補回
out = ROOT / "app" / "data" / "words_en_basic.txt"
head = ("# Basic English words (lowercase, 3-14 letters) from SCOWL sizes 10 and 20, english-words + american-words + "
        "british-words; words that term_prep.derivable() gets from a listed word are left out. Used by the vocabulary book "
        "(v3.48): words NOT derivable from this list but derivable from words_en_common.txt are collected. "
        "Copyright 2000-2018 Kevin Atkinson and others; permissive license, see app/THIRD_PARTY_NOTICES.md.\n")
out.write_text(head + "\n".join(keep) + "\n", encoding="ascii", newline="\n")
print(len(words), "->", len(keep), out)
