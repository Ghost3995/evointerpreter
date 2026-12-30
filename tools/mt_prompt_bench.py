"""v3.12 Hy-MT3 提示改法評測（開發用，不進安裝檔；輸出只在 tests/_artifacts/mt_bench/v312/，含會議內容）。

比較 app 現行做法（Zxa 代號保護詞彙＋單句官方提示＋逐字轉繁）與三種官方 README 範本改法：
  ctx       「背景資訊」範本帶同一份逐字稿的前 3 句（已遮蔽人名）
  terms     原生術語範本（参考下面的翻译：A 翻译成 B），取代 Zxa 代號
  tw_name   目標語言寫「繁体中文（台湾）」
  tw_pref   「個人化」範本：要求台灣用語
  greedy／app2  貪婪解碼／同提示換 seed（雜訊對照）
  tp        原生術語提示＋程式補註解；hy  名詞用代號、中文譯法的詞讓模型照文法翻再補註解
  app312    直接呼叫 app 的 translator.with_terms_hymt（v3.12 實際上線的做法）；_s7/_s99 換 seed 重跑
結果（2026-12-05）：ctx 8:8、terms 3:9、tw_name 1:2、tw_pref 9:13、greedy 4:8（雜訊對照 4:5）都沒有比較好；
  app312 在 16 句術語句 × 3 seed 為 17 勝 0 負（其餘 48 句輸出與 v3.11 逐字相同）。詳見 HANDOFF §4 V。
句子：v3.10 選模型用的 48 句（sentences.json）＋16 句含詞彙表術語的句子（tests/_artifacts/asr_halluc/tts_terms/index.tsv）。

用法：
  python tools/mt_prompt_bench.py run      # 跑全部變體（CUDA llama-server，模型同 app 的 Q4）
  python tools/mt_prompt_bench.py blind    # 每個變體 vs 現行：輸出不同的句子洗牌成「甲／乙」→ pairs.md、pairs_key.json
  python tools/mt_prompt_bench.py run --only-terms --variants app312 app312_s7 app312_s99   # 只跑 16 句術語句
  python tools/mt_prompt_bench.py blind --variants app312 --tag _x    # 只比某些變體，輸出 pairs_x.md
  python tools/mt_prompt_bench.py score    # 讀 grades.json（{"P001": "甲"|"乙"|"=" ...}）解盲 → report.md
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import local_mt  # noqa: E402
from app.translator import _filter_relevant_glossary, protect_terms, restore_terms, with_terms_hymt  # noqa: E402
from app.zh_script import to_traditional_tw  # noqa: E402
from tools.mt_bench import LINE_RE, OUT_DIR as BENCH_DIR, LlamaServer, apply_masks  # noqa: E402

OUT = BENCH_DIR / "v312"
TERMS_TSV = ROOT / "tests" / "_artifacts" / "asr_halluc" / "tts_terms" / "index.tsv"
VARIANTS = ["app", "ctx", "terms", "tw_name", "tw_pref", "greedy", "app2",
            "tp", "app_s7", "tp_s7", "app_s99", "tp_s99", "hy", "hy_s7", "hy_s99", "app312", "app312_s7", "app312_s99",
            "mturn", "mturn_s7"]
# v3.15 mturn：多輪對話前文——前 3 句（已遮蔽）先用 app 提示翻好，當成「使用者／助理」前幾輪，再問這一句（詞彙表同 app312）；
# 跟 app312（同 seed）比。3.12 的 ctx（「背景資訊」單輪拼貼）8:8 且會把前文一起翻出來，這是不同做法。
# app312：直接呼叫 app 的 translator.with_terms_hymt（確認寫進 app 的流程與 hy 一致）
# hy（混合）：譯法以原詞開頭的名詞（RMA（…）、FAE（…）、PCB）照舊用 Zxa 代號；譯法是中文詞的（ETA→預計時間（ETA）、
# TBD→待定（TBD）、ASAP→盡快）不遮、讓模型照文法放，譯完再用程式補註解；最後清掉「）」與中文之間多出的空白
# tp（terms_post）：原生術語提示＋譯完再用程式補上詞彙表註解（不靠模型照抄註解）；_s7/_s99 換 seed 重跑，量雜訊
BASELINE = {"tp_s7": "app_s7", "tp_s99": "app_s99", "hy_s7": "app_s7", "hy_s99": "app_s99",
            "app312_s7": "app_s7", "app312_s99": "app_s99", "mturn": "app312", "mturn_s7": "app312_s7"}
# greedy：提示同 app、改用貪婪解碼（temperature 0）；app2：與 app 完全相同、換 seed，量取樣雜訊的對照組
SAMPLING_OVERRIDE = {"greedy": {"temperature": 0.0, "top_k": 1, "top_p": 1.0}, "app2": {"seed": 7},
                     "app_s7": {"seed": 7}, "tp_s7": {"seed": 7}, "app_s99": {"seed": 99}, "tp_s99": {"seed": 99},
                     "hy_s7": {"seed": 7}, "hy_s99": {"seed": 99},
                     "app312_s7": {"seed": 7}, "app312_s99": {"seed": 99}, "mturn_s7": {"seed": 7}}


def _base(variant: str) -> str:
    """取 seed 後綴前的變體名（app_s7 → app、tp_s99 → tp）。"""
    return re.sub(r"_s\d+$", "", variant)
_CJK = re.compile(r"[一-鿿]")


def _masks() -> Dict[str, str]:
    masks = json.loads((BENCH_DIR / "mask_terms.json").read_text(encoding="utf-8"))
    speakers = json.loads((BENCH_DIR / "speakers_seen.json").read_text(encoding="utf-8"))
    fake = ["Alex", "Blake", "Casey", "Drew", "Elliot", "Finley", "Gray", "Harper", "Jamie", "Kendall", "Logan", "Morgan"]
    persons = sorted({n.strip() for sp in speakers for n in re.split(r",|\+\d+", sp)
                      if re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+)+", n.strip())})
    for i, sp in enumerate(persons):  # 與 mt_bench extract 同一套對應
        alias = fake[i % len(fake)] + ("" if i < len(fake) else str(i // len(fake)))
        masks.setdefault(sp, alias)
        for tok in sp.split():
            masks.setdefault(tok, alias)
    return masks


def _glossary() -> Dict[str, str]:
    cfg = json.loads(Path(os.path.expandvars(r"%LOCALAPPDATA%\TeamsLiveTranslator\config.json")).read_text(encoding="utf-8"))
    return cfg.get("glossary") or {}


def load_sentences(transcripts: Path) -> List[dict]:
    masks = _masks()
    sents = json.loads((BENCH_DIR / "sentences.json").read_text(encoding="utf-8"))
    cache: Dict[str, List[str]] = {}
    for s in sents:
        f = s["raw_file"]
        if f not in cache:
            lines = []
            for line in (transcripts / f).read_text(encoding="utf-8", errors="replace").splitlines():
                m = LINE_RE.match(line.strip())
                if m:
                    lines.append(m.group(4).strip())
            cache[f] = lines
        lines = cache[f]
        idx = next((i for i, t in enumerate(lines) if apply_masks(t, masks) == s["text"]), None)
        s["context"] = [apply_masks(t, masks) for t in lines[max(0, idx - 3): idx]] if idx else []
    for i, line in enumerate(TERMS_TSV.read_text(encoding="utf-8-sig").splitlines()[:16], 1):
        text = line.split("\t")[3]
        sents.append({"id": f"T{i:02d}", "src_lang": "en", "dst_lang": "zh-TW", "kind": "terms", "text": text, "context": []})
    return sents


def lang_name(dst: str, zh_prompt: bool, tw_name: bool) -> str:
    if tw_name and dst == "zh-TW":
        return "繁体中文（台湾）" if zh_prompt else "Traditional Chinese (Taiwan)"
    return (local_mt._ZH_NAMES if zh_prompt else local_mt._EN_NAMES).get(dst, dst)


def prompt_for(variant: str, text: str, src: str, dst: str, context: List[str], glossary: Dict[str, str]) -> str:
    zh = src.startswith("zh") or dst.startswith("zh")
    variant = _base(variant)
    if variant == "tp":
        variant = "terms"
    if variant in ("app", "greedy", "app2", "hy", "app312"):
        return local_mt.build_prompt(text, src, dst)
    if variant == "tw_name":
        name = lang_name(dst, zh, True)
        return (f"将以下文本翻译为{name}，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}" if zh else
                f"Translate the following text into {name}. Note that you should only output the translated result without any additional explanation:\n\n{text}")
    if variant == "tw_pref":
        if dst != "zh-TW":
            return local_mt.build_prompt(text, src, dst)
        return (f"【待翻译文本】\n{text}\n\n【翻译任务】\n1、使用台湾地区的用语习惯与繁体中文用字（例如：影片、软体、网路、资讯、品质、专案、程式）\n"
                f"2、只需要输出翻译后的结果，不要额外解释\n3、将【待翻译文本】翻译为繁体中文。")
    if variant == "ctx":
        if not context:
            return local_mt.build_prompt(text, src, dst)
        bg = "\n".join(context)
        name = lang_name(dst, zh, False)
        return (f"【背景信息】\n{bg}\n\n请结合背景信息将以下文本翻译为{name}，注意只需要输出翻译后的结果，不要额外解释，也不要翻译背景信息。\n\n【待翻译文本】\n{text}" if zh else
                f"[Background Information]\n{bg}\n\nPlease translate the following text into {name}, taking the provided background information into consideration. "
                f"Only output the translation of the source text, without any additional explanation.\n\n[Source Text]\n{text}")
    if variant == "terms":
        pairs = []
        for k, v in _filter_relevant_glossary(glossary, text):
            if not dst.startswith(("zh", "ja", "ko")) and _CJK.search(v):
                v = k
            pairs.append((k, v))
        if not pairs:
            return local_mt.build_prompt(text, src, dst)
        name = lang_name(dst, zh, False)
        if zh:
            head = "参考下面的翻译：\n" + "\n".join(f"{k} 翻译成 {v}" for k, v in pairs) + "\n"
            return f"{head}将以下文本翻译为{name}，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}"
        head = "Reference the following translations:\n" + "\n".join(f"{k} translates to {v}" for k, v in pairs) + "\n\n"
        return f"{head}Translate the following text into {name}. Note that you must ONLY output the translated result without any additional explanation:\n\n{text}"
    raise ValueError(variant)


def annotate_terms(out: str, pairs, dst: str) -> str:
    """譯文缺詞彙表寫法時用程式補上：「RMA」→「RMA（退換貨授權）」、「預計時間」或「ETA」→「預計時間（ETA）」。"""
    for k, v in pairs:
        if not dst.startswith(("zh", "ja", "ko")) or v in out or v == k:
            continue
        m = re.fullmatch(r"(.+?)（(.+)）", v)
        if not m:
            continue
        head, inner = m.group(1), m.group(2)
        word = rf"(?<![A-Za-z0-9]){re.escape(k)}(?![A-Za-z0-9])"
        if head.lower() == k.lower():  # RMA（退換貨授權）：把第一個 RMA 補成完整寫法
            out = re.sub(word, v, out, count=1, flags=re.IGNORECASE)
        elif inner.lower() == k.lower():  # 預計時間（ETA）：中文在前
            if head in out:
                out = out.replace(head, v, 1)
            else:
                out = re.sub(word, v, out, count=1, flags=re.IGNORECASE)
    return out


def tidy_cjk_spaces(out: str, dst: str) -> str:
    """代號換回後常留下「RMA（退換貨授權） 報告」「仍是 待定」這種中文之間的空白：只清中文（含「（）」）之間的空白。"""
    if not dst.startswith(("zh", "ja")):
        return out
    return re.sub(r"(?<=[\u3400-\u9fff（）])[ \t]+(?=[\u3400-\u9fff（])", "", out)


_CTX_CACHE: Dict[tuple, str] = {}


def _chat_messages(srv: LlamaServer, messages: List[dict], params: dict) -> str:
    import httpx

    r = httpx.post(f"http://127.0.0.1:{srv.port}/v1/chat/completions", json={"messages": messages, "max_tokens": 256, **params}, timeout=120)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def translate(srv: LlamaServer, variant: str, s: dict, glossary: Dict[str, str]) -> str:
    text, src, dst = s["text"], s["src_lang"], s["dst_lang"]
    if _base(variant) == "mturn":
        params = {**local_mt.SAMPLING, **SAMPLING_OVERRIDE.get(variant, {})}
        turns: List[dict] = []
        for c in s.get("context") or []:
            key = (c, src, dst, params.get("seed"))
            if key not in _CTX_CACHE:
                _CTX_CACHE[key] = srv.chat(local_mt.build_prompt(c, src, dst), {**params, "max_tokens": local_mt.max_tokens_for(c)}).strip()
            turns += [{"role": "user", "content": local_mt.build_prompt(c, src, dst)}, {"role": "assistant", "content": _CTX_CACHE[key]}]

        def run_mt(t: str) -> str:
            out = _chat_messages(srv, turns + [{"role": "user", "content": local_mt.build_prompt(t, src, dst)}],
                                 {**params, "max_tokens": local_mt.max_tokens_for(t)}).strip()
            return to_traditional_tw(out) if dst == "zh-TW" else out

        return with_terms_hymt(text, glossary, dst, run_mt)

    def run(t: str) -> str:
        out = srv.chat(prompt_for(variant, t, src, dst, s.get("context") or [], glossary),
                       {**local_mt.SAMPLING, **SAMPLING_OVERRIDE.get(variant, {}), "max_tokens": local_mt.max_tokens_for(t)}).strip()
        return to_traditional_tw(out) if dst == "zh-TW" else out

    if _base(variant) == "terms":  # 原生術語：不用代號
        return run(text)
    if _base(variant) == "tp":
        return annotate_terms(run(text), _filter_relevant_glossary(glossary, text), dst)
    if _base(variant) == "app312":
        return with_terms_hymt(text, glossary, dst, run)
    if _base(variant) == "hy":
        nouns = {k: v for k, v in glossary.items() if v.strip().lower().startswith(k.strip().lower())}
        words = [(k, v) for k, v in _filter_relevant_glossary(glossary, text) if k not in nouns]
        prot, mapping = protect_terms(text, nouns, dst)
        out, ok = restore_terms(run(prot), mapping) if mapping else (run(text), True)
        if not ok:
            out = annotate_terms(run(text), _filter_relevant_glossary(nouns, text), dst)
        return tidy_cjk_spaces(annotate_terms(out, words, dst), dst)
    prot, mapping = protect_terms(text, glossary, dst)  # 其餘變體同 app：Zxa 代號，弄丟就整句重翻
    if not mapping:
        return run(text)
    restored, ok = restore_terms(run(prot), mapping)
    return restored if ok else run(text)


def cmd_run(a: argparse.Namespace) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    glossary = _glossary()
    sents = load_sentences(Path(a.transcripts))
    if a.only_terms:
        sents = [x for x in sents if x["id"].startswith("T")]
    if not a.only_terms:
        (OUT / "sentences_ctx.json").write_text(json.dumps(sents, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"sentences={len(sents)} with context={sum(1 for s in sents if s['context'])}", flush=True)
    srv = LlamaServer(a.server, a.model, ngl=99)
    try:
        for v in a.variants:
            rows = []
            t0 = time.time()
            for s in sents:
                t = time.perf_counter()
                try:
                    out, err = translate(srv, v, s, glossary), ""
                except Exception as exc:
                    out, err = "", f"{type(exc).__name__}: {exc}"
                rows.append({"id": s["id"], "out": out, "sec": round(time.perf_counter() - t, 3), "err": err})
            (OUT / f"out_{v}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
            secs = sorted(r["sec"] for r in rows)
            print(f"{v}: {time.time() - t0:.0f}s median {secs[len(secs) // 2]:.2f}s errors {sum(1 for r in rows if r['err'])}", flush=True)
    finally:
        srv.close()


def cmd_blind(a: argparse.Namespace) -> None:
    sents = {s["id"]: s for s in json.loads((OUT / "sentences_ctx.json").read_text(encoding="utf-8"))}
    outs = {v: {r["id"]: r["out"] for r in json.loads((OUT / f"out_{v}.json").read_text(encoding="utf-8"))}
            for v in VARIANTS if (OUT / f"out_{v}.json").exists()}
    if a.only_terms:
        sents = {k: v for k, v in sents.items() if k.startswith("T")}
    rng = random.Random(a.seed)
    pairs, key = [], {}
    for v in a.variants:
        for sid, s in sents.items():
            x, y = outs[BASELINE.get(v, "app")][sid], outs[v][sid]
            if x.strip() == y.strip():
                continue
            pairs.append((sid, v, x, y))
    rng.shuffle(pairs)
    lines = ["# v3.12 盲評：每題選較好的譯文（甲／乙／=）\n"]
    for n, (sid, v, x, y) in enumerate(pairs, 1):
        pid = f"P{n:03d}"
        flip = rng.random() < 0.5
        a_txt, b_txt = (y, x) if flip else (x, y)
        key[pid] = {"sid": sid, "variant": v, "甲": "variant" if flip else "app", "乙": "app" if flip else "variant"}
        s = sents[sid]
        ctx = (" ／ ".join(s["context"]) + "\n") if s.get("context") else ""
        lines.append(f"## {pid}（{s['src_lang']}→{s['dst_lang']}）\n{('前文：' + ctx) if ctx else ''}原文：{s['text']}\n甲：{a_txt}\n乙：{b_txt}\n")
    (OUT / f"pairs{a.tag}.md").write_text("\n".join(lines), encoding="utf-8")
    (OUT / f"pairs{a.tag}_key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"pairs={len(pairs)} -> {OUT / f'pairs{a.tag}.md'}")


def _same_prompt(v: str, s: dict, glossary: Dict[str, str]) -> bool:
    """這個變體對這句送出的提示、取樣參數是否和現行完全相同（相同＝該句的差異純屬取樣雜訊）。"""
    if v == "greedy" or _base(v) in ("tp", "hy", "app312"):
        return False
    if _base(v) == "mturn":  # 跟 app312 同 seed 比：沒有前文時送出的內容完全相同
        return not (s.get("context") or [])
    if v == "terms":
        if protect_terms(s["text"], glossary, s["dst_lang"])[1]:
            return False
        t = s["text"]
    else:
        t = protect_terms(s["text"], glossary, s["dst_lang"])[0]
    ctx = s.get("context") or []
    return prompt_for("app", t, s["src_lang"], s["dst_lang"], ctx, glossary) == prompt_for(v, t, s["src_lang"], s["dst_lang"], ctx, glossary)


def cmd_score(a: argparse.Namespace) -> None:
    key = json.loads((OUT / f"pairs{a.tag}_key.json").read_text(encoding="utf-8"))
    grades = json.loads((OUT / f"grades{a.tag}.json").read_text(encoding="utf-8"))
    sents = {s["id"]: s for s in json.loads((OUT / "sentences_ctx.json").read_text(encoding="utf-8"))}
    glossary = _glossary()
    res: Dict[str, Dict[str, int]] = {}
    for pid, g in grades.items():
        k = key[pid]
        row = k["variant"] + ("（提示相同＝純雜訊）" if _same_prompt(k["variant"], sents[k["sid"]], glossary) else "")
        r = res.setdefault(row, {"variant_better": 0, "app_better": 0, "same": 0})
        if g == "=":
            r["same"] += 1
        else:
            r["variant_better" if k[g] == "variant" else "app_better"] += 1
    lines = [f"# v3.12 盲評結果（{len(sents)} 句；只比較輸出和現行不同的句子）\n",
             "| 改法 | 不同句數 | 改法較好 | 現行較好 | 差不多 |", "|---|---|---|---|---|"]
    for row, r in sorted(res.items()):
        lines.append(f"| {row} | {sum(r.values())} | {r['variant_better']} | {r['app_better']} | {r['same']} |")
    (OUT / f"report{a.tag}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--transcripts", default=str(Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "transcripts"))
    r.add_argument("--server", default=str(BENCH_DIR / "llama" / "cuda" / "llama-server.exe"))
    r.add_argument("--model", default=str(BENCH_DIR / "models" / "Hy-MT3-1.8B-Q4_K_M.gguf"))
    r.add_argument("--variants", nargs="+", default=VARIANTS)
    r.add_argument("--only-terms", action="store_true")
    b = sub.add_parser("blind")
    b.add_argument("--seed", type=int, default=312)
    b.add_argument("--variants", nargs="+", default=["ctx", "terms", "tw_name", "tw_pref"])
    b.add_argument("--tag", default="")
    b.add_argument("--only-terms", action="store_true")
    sc = sub.add_parser("score")
    sc.add_argument("--tag", default="")
    a = ap.parse_args()
    {"run": cmd_run, "blind": cmd_blind, "score": cmd_score}[a.cmd](a)


if __name__ == "__main__":
    main()

