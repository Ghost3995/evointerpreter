"""v3.51 半句的翻譯品質（開發用，不進安裝檔；輸出只在 tests/_artifacts/half_sentence/）。

問題：切句在句子中間停頓時切開（換氣、「然後…」），兩半各自翻譯，譯文常常不通。做法 A（多等一下才定稿）
救回來的就是這種句子，所以要量「整句翻」比「兩半各翻再接起來」好多少。

  flores  FLORES-200 devtest（英文 → 繁中參考譯文，CC BY-SA 4.0，資料在 tests/_artifacts/flores200_dl）裡 14 個字以上的句子，
          照兩種切法切成兩半：comma＝切在靠近中間的逗號（子句之間的停頓），mid＝切在中間的字之間（句中換氣）。
          整句與兩半都用 App 的 AI 離線翻譯（Hy-MT3，跟 App 定稿同一條路：LiveTranslator.translate）翻，
          兩半的譯文直接接起來，跟參考譯文算 chrF（字元 1–6 gram，β=2），配對 bootstrap 1000 次給 95% 信賴區間。
          另外把「整句／兩半」洗牌成甲乙寫成 blind.md（盲評用），答案在 blind_key.json。
  pairs   從 app_cpu_bench 的結果（舊做法 vs --half-hold）找出新做法接成一句、舊做法切成兩句的地方，列出原文與譯文
          （真實會議錄音、真的切句，沒有參考譯文，只能盲評）。
  score   讀 grades.json（{"B001": "甲"|"乙"|"="}）解盲。

用法：
  python -I tools/half_sentence_bench.py flores [--n 200]
  python -I tools/half_sentence_bench.py pairs 舊.json 新.json [舊2.json 新2.json ...]
  python -I tools/half_sentence_bench.py score
AI 離線翻譯用 CPU 版 llama.cpp（tests/_artifacts/igpu_bench/llama_cpu）＋使用者安裝版的模型，不改安裝版的任何檔案。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ART = ROOT / "tests" / "_artifacts"
OUT = ART / "half_sentence"
FLORES = ART / "flores200_dl" / "flores200_dataset" / "devtest"
LLAMA_CPU = ART / "igpu_bench" / "llama_cpu" / "llama-server.exe"
MIN_WORDS = 14


# ---------- chrF ----------
def _ngrams(s: str, n: int) -> Counter:
    s = re.sub(r"\s+", "", s)
    return Counter(s[i:i + n] for i in range(len(s) - n + 1))


def chrf_stats(hyp: str, ref: str, order: int = 6) -> list:
    out = []
    for n in range(1, order + 1):
        h, r = _ngrams(hyp, n), _ngrams(ref, n)
        out.append((sum((h & r).values()), sum(h.values()), sum(r.values())))
    return out


def chrf_from(stats: list, beta: float = 2.0) -> float:
    order = len(stats[0])
    tot = [[0, 0, 0] for _ in range(order)]
    for st in stats:
        for i, (m, h, r) in enumerate(st):
            tot[i][0] += m
            tot[i][1] += h
            tot[i][2] += r
    ps = [m / h if h else 0.0 for m, h, _r in tot]
    rs = [m / r if r else 0.0 for m, _h, r in tot]
    p, r = sum(ps) / order, sum(rs) / order
    if p + r == 0:
        return 0.0
    b2 = beta * beta
    return 100.0 * (1 + b2) * p * r / (b2 * p + r)


def paired_bootstrap(sa: list, sb: list, n: int = 1000, seed: int = 7) -> tuple:
    """回傳 (B−A 的差, 95% 信賴區間下限, 上限)。"""
    rnd = random.Random(seed)
    k = len(sa)
    base = chrf_from(sb) - chrf_from(sa)
    diffs = []
    for _ in range(n):
        idx = [rnd.randrange(k) for _ in range(k)]
        diffs.append(chrf_from([sb[i] for i in idx]) - chrf_from([sa[i] for i in idx]))
    diffs.sort()
    return base, diffs[int(0.025 * n)], diffs[int(0.975 * n) - 1]


# ---------- 切法 ----------
def split_comma(text: str):
    words = text.split()
    n = len(words)
    best = None
    for i, w in enumerate(words[:-1]):
        if w.endswith((",", ";", ":")) and 0.3 <= (i + 1) / n <= 0.7:
            d = abs((i + 1) / n - 0.5)
            if best is None or d < best[0]:
                best = (d, i + 1)
    if best is None:
        return None
    k = best[1]
    return " ".join(words[:k]), " ".join(words[k:])


def split_mid(text: str):
    words = text.split()
    n = len(words)
    for off in range(0, n // 2):
        for k in (n // 2 + off, n // 2 - off):
            if 0.3 <= k / n <= 0.7 and not words[k - 1].endswith((",", ";", ":", ".")):
                return " ".join(words[:k]), " ".join(words[k:])
    return None


def join_zh(a: str, b: str) -> str:
    a, b = a.strip(), b.strip()
    if a and b and re.match(r"[A-Za-z0-9]", a[-1]) and re.match(r"[A-Za-z0-9]", b[0]):
        return a + " " + b
    return a + b


# ---------- 翻譯（App 的定稿那條路） ----------
def make_translator():
    from PySide6.QtCore import QCoreApplication

    QCoreApplication.instance() or QCoreApplication([])
    import app.config as cfg_mod
    import app.offline_nmt as onmt
    from app import local_mt
    from app.translator import LiveTranslator

    installed = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator"
    onmt.OFFLINE_MODELS_DIR = installed / "offline_models"
    local_mt.CPU_MAX_MEDIAN_S = 99.0
    cfg = cfg_mod.AppConfig()
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.translator_provider = "auto_best"
    cfg.glossary = {}
    import app.translator as tr

    tr.LMSTUDIO_AUTO_URL = tr.OLLAMA_AUTO_URL = "http://127.0.0.1:9/v1"
    mgr = onmt.OfflineNmtManager()
    eng = mgr.hymt
    if not LLAMA_CPU.is_file() or not eng.model_path.is_file():
        raise SystemExit("缺 llama.cpp CPU 版或 Hy-MT3 模型")
    eng._save_manifest = lambda data: None
    eng.cmd_override = [str(LLAMA_CPU)]
    eng.installed_runtime = lambda: "cpu"
    eng.start_async()
    if not eng.wait_ready(400):
        raise SystemExit(f"AI 離線翻譯沒有就緒：{eng.state()}")
    lt = LiveTranslator(cfg, offline_mgr=mgr)

    def translate(text: str) -> str:
        lt.reset_context()
        return lt.translate(text, "en", is_interim=False)

    return translate, eng


def cmd_flores(args) -> int:
    en = (FLORES / "eng_Latn.devtest").read_text(encoding="utf-8").splitlines()
    zh = (FLORES / "zho_Hant.devtest").read_text(encoding="utf-8").splitlines()
    rows = [(i, e, z) for i, (e, z) in enumerate(zip(en, zh)) if len(e.split()) >= MIN_WORDS]
    rnd = random.Random(11)
    rnd.shuffle(rows)
    plan = {"comma": [], "mid": []}
    for i, e, z in rows:
        c = split_comma(e)
        if c and len(plan["comma"]) < args.n:
            plan["comma"].append((i, e, z, c))
        elif len(plan["mid"]) < args.n:
            m = split_mid(e)
            if m:
                plan["mid"].append((i, e, z, m))
    OUT.mkdir(parents=True, exist_ok=True)
    cache_p = OUT / "flores_cache.json"
    cache = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.is_file() else {}
    translate, eng = make_translator()
    try:
        done = 0
        for kind, items in plan.items():
            for i, e, z, (a, b) in items:
                for t in (e, a, b):
                    if t not in cache:
                        cache[t] = translate(t)
                        done += 1
                        if done % 25 == 0:
                            cache_p.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
                            print(f"  已翻 {done} 句", flush=True)
    finally:
        cache_p.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        try:
            eng.stop()
        except Exception:  # noqa: BLE001
            pass
    report = {}
    blind, key = [], {}
    for kind, items in plan.items():
        sw, sh = [], []
        for i, e, z, (a, b) in items:
            whole = cache[e]
            halves = join_zh(cache[a], cache[b])
            sw.append(chrf_stats(whole, z))
            sh.append(chrf_stats(halves, z))
            if whole.strip() != halves.strip():
                blind.append((kind, i, e, a, b, whole, halves))
        d, lo, hi = paired_bootstrap(sh, sw)
        report[kind] = {"n": len(items), "chrf_whole": round(chrf_from(sw), 2), "chrf_halves": round(chrf_from(sh), 2),
                        "whole_minus_halves": round(d, 2), "ci95": [round(lo, 2), round(hi, 2)]}
        print(f"{kind}: {len(items)} 句  整句 {chrf_from(sw):.2f}  兩半 {chrf_from(sh):.2f}  差 {d:+.2f}（95% {lo:+.2f}…{hi:+.2f}）")
    rnd = random.Random(5)
    rnd.shuffle(blind)
    lines = ["# 半句盲評（FLORES）\n", "每題：英文原句（｜標出切開的地方）、甲乙兩個譯文。哪個比較好？寫在 grades.json：{\"B001\": \"甲\"|\"乙\"|\"=\"}\n"]
    for n, (kind, i, e, a, b, whole, halves) in enumerate(blind[: args.blind], 1):
        bid = f"B{n:03d}"
        first_whole = rnd.random() < 0.5
        key[bid] = {"甲": "whole" if first_whole else "halves", "kind": kind, "flores": i}
        x, y = (whole, halves) if first_whole else (halves, whole)
        lines.append(f"## {bid}\n\n{a} ｜ {b}\n\n- 甲：{x}\n- 乙：{y}\n")
    (OUT / "blind.md").write_text("\n".join(lines), encoding="utf-8")
    (OUT / "blind_key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1), encoding="utf-8")
    report["blind_pairs"] = len(key)
    (OUT / "flores_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def cmd_score(_args) -> int:
    key = json.loads((OUT / "blind_key.json").read_text(encoding="utf-8"))
    grades = json.loads((OUT / "grades.json").read_text(encoding="utf-8"))
    tally = Counter()
    by_kind: dict = {}
    for bid, g in grades.items():
        k = key.get(bid)
        if not k:
            continue
        win = "tie" if g == "=" else (k["甲"] if g == "甲" else {"whole": "halves", "halves": "whole"}[k["甲"]])
        tally[win] += 1
        by_kind.setdefault(k["kind"], Counter())[win] += 1
    print(f"整句勝 {tally['whole']}、兩半勝 {tally['halves']}、平手 {tally['tie']}")
    for kind, c in by_kind.items():
        print(f"  {kind}: 整句 {c['whole']} : 兩半 {c['halves']}（平手 {c['tie']}）")
    return 0


def _utts(rec: dict) -> list:
    out = []
    for k, u in (rec.get("utts") or {}).items():
        if u.get("final") and u.get("ve") is not None and u.get("final_t") is not None:
            tr = ((rec.get("final_texts") or {}).get(k) or [None, ""])[1]
            out.append({"id": int(k), "ve": u["ve"], "t": u["final_t"], "first": u.get("first"), "orig": u.get("orig", ""), "tr": tr})
    return sorted(out, key=lambda x: x["ve"])


def cmd_pairs(args) -> int:
    from app.half_sentence import unfinished

    files = args.files
    if len(files) % 2:
        raise SystemExit("要成對給：舊.json 新.json …")
    allp = []
    for old_p, new_p in zip(files[::2], files[1::2]):
        old, new = _utts(json.loads(Path(old_p).read_text(encoding="utf-8"))), _utts(json.loads(Path(new_p).read_text(encoding="utf-8")))
        for nu in new:
            # 新做法的這一句涵蓋了舊做法的哪些句子：舊句的最後有聲音落在 (新句開始, 新句最後有聲音]
            start = nu["first"] if nu["first"] is not None else nu["ve"] - 8
            parts = [o for o in old if start - 0.6 <= o["ve"] <= nu["ve"] + 0.15]
            if len(parts) >= 2 and unfinished(parts[0]["orig"]):
                allp.append({"halves": [(p["orig"], p["tr"]) for p in parts], "whole": (nu["orig"], nu["tr"]),
                             "wait_first_half_s": round(nu["t"] - parts[0]["t"], 2)})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "ami_pairs.json").write_text(json.dumps(allp, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"接成一句的地方 {len(allp)} 個；前半句多等（中位數）",
          sorted(p["wait_first_half_s"] for p in allp)[len(allp) // 2] if allp else "-")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("flores")
    f.add_argument("--n", type=int, default=200)
    f.add_argument("--blind", type=int, default=60)
    p = sub.add_parser("pairs")
    p.add_argument("files", nargs="+")
    sub.add_parser("score")
    args = ap.parse_args()
    return {"flores": cmd_flores, "pairs": cmd_pairs, "score": cmd_score}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
