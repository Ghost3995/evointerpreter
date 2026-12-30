"""v3.61 介面語言第二輪：9 種機器翻譯的長句做回譯檢查（沒有母語者時的替代：翻回英文，跟原本的英文比 chrF）。

用法：python -I tools/i18n_backcheck.py <repo> <outdir> [--fix] [lang ...]
- 長句＝英文 ≥ 80 字、沒有 HTML 標籤、一行（共 371 句）。用本機 Hy-MT3（i18n_mt.start_server，結束就關）把 app/i18n_<lang>.json
  的譯文翻回英文（溫度 0），算 chrF；印每種語言的中位數、低於 LOW（35）的句數，存 backcheck_<lang>.json。
- --fix：低於 LOW 的句子從英文重翻兩次（溫度 0、照常取樣），各自再翻回英文；比原本高 ≥ GAIN（10）分、佔位符一樣、
  文字種類對，才換成最好的那個，寫進 tools/i18n_backfix.tsv（i18n_apply_hand.py 先套 backfix 再套人工校正）。
- 回譯分數只是「意思有沒有跑掉」的粗略訊號（同一個模型自己評自己）：只用來找出明顯翻壞的句子，不拿來挑措辭。
"""
from __future__ import annotations

import csv
import json
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(sys.argv[1])
OUT = Path(sys.argv[2])
FIX = "--fix" in sys.argv
LANGS = [a for a in sys.argv[3:] if not a.startswith("--")] or ["ja", "ko", "vi", "th", "id", "es", "de", "fr", "pt"]
OUT.mkdir(parents=True, exist_ok=True)
sys.argv = [sys.argv[0], str(REPO), str(OUT)]  # i18n_mt 在匯入時讀參數
sys.path.insert(0, str(REPO / "tools"))
import i18n_mt as mt  # noqa: E402
from half_sentence_bench import chrf_from, chrf_stats  # noqa: E402

from app import local_mt  # noqa: E402

LOW = 35.0
GAIN = 10.0
MIN_EN = 80
BACKFIX = REPO / "tools" / "i18n_backfix.tsv"
HAND = REPO / "tools" / "i18n_hand.tsv"


def chrf(h: str, r: str) -> float:
    return chrf_from([chrf_stats(h, r)])


def back(cl, port, text: str) -> str:
    body = {"messages": [{"role": "user", "content": f"将以下文本翻译为英语，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}"}],
            "max_tokens": min(1200, 60 + len(text) * 4), **dict(local_mt.SAMPLING, temperature=0.0, top_k=1)}
    r = cl.post(f"http://127.0.0.1:{port}/v1/chat/completions", json=body)
    r.raise_for_status()
    return mt.clean(str(r.json()["choices"][0]["message"]["content"] or ""))


def load_tsv(path: Path) -> tuple[list, dict]:
    if not path.exists():
        return ["key"] + mt.LANGS, {}
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f, delimiter="\t"))
    head = rows[0]
    return head, {r[0]: dict(zip(head[1:], r[1:])) for r in rows[1:] if r and r[0]}


def main() -> int:
    en = json.loads((REPO / "app" / "i18n_en.json").read_text(encoding="utf-8"))["strings"]
    _, hand = load_tsv(HAND)
    head, fixes = load_tsv(BACKFIX)
    if head[1:] != mt.LANGS:
        head = ["key"] + mt.LANGS
    items = [(k, v) for k, v in en.items() if len(v) >= MIN_EN and "<" not in v and "\n" not in v]
    p, cl, port = mt.start_server()
    summary = {}
    try:
        for lang in LANGS:
            table = json.loads((REPO / "app" / f"i18n_{lang}.json").read_text(encoding="utf-8"))["strings"]
            todo = [(k, v, table[k]) for k, v in items if table.get(k) and not hand.get(k, {}).get(lang)]
            with ThreadPoolExecutor(6) as ex:
                backs = list(ex.map(lambda it: back(cl, port, it[2]), todo))
            scores = [chrf(b, it[1]) for b, it in zip(backs, todo)]
            rows = sorted(({"key": it[0], "en": it[1], "tr": it[2], "back": b, "chrf": round(s, 1)}
                           for it, b, s in zip(todo, backs, scores)), key=lambda r: r["chrf"])
            low = [r for r in rows if r["chrf"] < LOW]
            fixed = 0
            if FIX and low:
                tr = mt.Translator(cl, port, lang, OUT / f"cache_{lang}.json")

                def retry(r, tr=tr, lang=lang):
                    best = (r["chrf"], None)
                    for greedy in (True, False):
                        cand = tr._call(r["en"], greedy)
                        if sorted(mt.PH.findall(cand)) != sorted(mt.PH.findall(r["en"])) or not mt.script_ok(r["en"], cand, lang) \
                                or "\n" in cand:
                            continue
                        s = chrf(back(cl, port, cand), r["en"])
                        if s > best[0]:
                            best = (s, cand)
                    return best

                with ThreadPoolExecutor(6) as ex:
                    res = list(ex.map(retry, low))
                for r, (s, cand) in zip(low, res):
                    if cand and s >= r["chrf"] + GAIN:
                        fixes.setdefault(r["key"], {})[lang] = cand
                        r["fixed"], r["fixed_chrf"] = cand, round(s, 1)
                        fixed += 1
            summary[lang] = {"n": len(rows), "median": round(statistics.median(scores), 1) if scores else 0.0,
                             "low": len(low), "fixed": fixed}
            (OUT / f"backcheck_{lang}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"BACKCHECK {lang} n={len(rows)} median={summary[lang]['median']} low<{LOW:.0f}={len(low)} fixed={fixed}", flush=True)
    finally:
        p.terminate()
    if FIX:
        with BACKFIX.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter="\t", lineterminator="\n")
            w.writerow(head)
            for k in sorted(fixes):
                w.writerow([k] + [fixes[k].get(lg, "") for lg in head[1:]])
    (OUT / "backcheck_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
