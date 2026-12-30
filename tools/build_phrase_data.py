"""v3.24 產生成語校正用的內建資料（app/data/idioms_zh.txt、app/data/zh_pinyin.txt）。

執行：.\\.venv\\Scripts\\python.exe -I tools\\build_phrase_data.py <chinese-xinhua 的 data 資料夾>
- 來源：pwxcoo/chinese-xinhua（MIT License，© 2018 PWXCOO）的 idiom.json、word.json、ci.json；
  下載後放在任何資料夾（不要放進 repo），把路徑傳進來。只輸出精簡結果，原始檔不進 repo、不打包。
- idioms_zh.txt：每行「成語<TAB>無聲調拼音（空白分隔）<TAB>旗標」。只收四字成語（簡體）。
  旗標 B＝「前兩字幾乎只出現在這個成語」（例：荡然→荡然无存），允許最後一字發音不像時也校正。
- zh_pinyin.txt：每行「字<TAB>讀音1,讀音2…」（無聲調；成語裡的讀音也收進來，補上多音字）。
- zh_words2.txt：兩字詞清單（聽到的字跟旁邊的字本來就成詞時不改）。
"""
from __future__ import annotations

import json
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "app" / "data"


def plain(py: str) -> str:
    s = unicodedata.normalize("NFD", py.replace("ɡ", "g").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.replace("ü", "v").replace("u:", "v").strip()


def main() -> int:
    src = Path(sys.argv[1])
    idioms = json.loads((src / "idiom.json").read_text(encoding="utf-8"))
    words = json.loads((src / "word.json").read_text(encoding="utf-8"))
    ci = json.loads((src / "ci.json").read_text(encoding="utf-8"))
    readings: dict[str, set] = defaultdict(set)
    for e in words:
        for p in str(e.get("pinyin", "")).replace("，", ",").split(","):
            p = plain(p)
            if p.isalpha():
                readings[e["word"]].add(p)
    four = {}
    for e in idioms:
        w = e["word"].strip()
        syl = [plain(x) for x in str(e.get("pinyin", "")).split()]
        if len(w) != 4 or not all("一" <= c <= "鿿" for c in w):
            continue
        if len(syl) == 4 and all(s.isalpha() for s in syl):
            four[w] = syl
            for c, s in zip(w, syl):
                readings[c].add(s)
    vocab = set(four) | {e["ci"].strip() for e in ci}
    start2: dict[str, int] = defaultdict(int)
    for v in vocab:
        if len(v) >= 3:
            start2[v[:2]] += 1
    OUT.mkdir(parents=True, exist_ok=True)
    lines = []
    bound = 0
    for w in sorted(four):
        b = start2[w[:2]] == 1  # 只有這個成語（與那兩字本身）以這兩字開頭
        bound += b
        lines.append(f"{w}\t{' '.join(four[w])}\t{'B' if b else ''}")
    (OUT / "idioms_zh.txt").write_text(
        "# 四字成語（簡體）＋無聲調拼音＋旗標 B。來源 pwxcoo/chinese-xinhua（MIT License, (c) 2018 PWXCOO），tools/build_phrase_data.py 產生\n"
        + "\n".join(lines) + "\n", encoding="utf-8")
    (OUT / "zh_pinyin.txt").write_text(
        "# 字＋無聲調讀音。來源 pwxcoo/chinese-xinhua（MIT License, (c) 2018 PWXCOO），tools/build_phrase_data.py 產生\n"
        + "\n".join(f"{c}\t{','.join(sorted(r))}" for c, r in sorted(readings.items())) + "\n", encoding="utf-8")
    two = sorted({v for v in vocab if len(v) == 2 and all("一" <= c <= "鿿" for c in v)})
    (OUT / "zh_words2.txt").write_text(
        "# 兩字詞（簡體），判斷「聽到的字跟旁邊的字本來就是一個詞」用。來源 pwxcoo/chinese-xinhua（MIT License, (c) 2018 PWXCOO）\n"
        + "\n".join(two) + "\n", encoding="utf-8")
    print(f"idioms {len(lines)} (bound {bound}), chars {len(readings)}, 2-char words {len(two)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
