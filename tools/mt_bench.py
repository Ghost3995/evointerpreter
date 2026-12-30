"""v3.10 離線翻譯模型實測工具（開發用，不進安裝檔）。

流程（輸出一律在 tests/_artifacts/mt_bench/，已 gitignore，含會議內容，分析完可刪）：
  1. extract  從逐字稿挑句子、遮蔽人名／公司名／代號        → sentences.json
  2. run      每個引擎翻一遍並量延遲（不印譯文，避免評分前先看到） → out_<engine>.json
  3. blind    每句把各引擎譯文洗牌成 A/B/C/D                    → blind_sheet.md + blind_key.json
  4. score    讀評分 grades.json 解盲並統計                      → report.md
另有自動檢查（不需盲評）：繁中輸出夾簡體、Zxa 代號保留、空白／照抄原文、多餘說明。

llama.cpp 以子行程 llama-server 執行；等待就緒靠讀取它的輸出行（事件），不輪詢。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT_DIR = ROOT / "tests" / "_artifacts" / "mt_bench"
LINE_RE = re.compile(r"^\[(\d\d:\d\d:\d\d)\]\s*(?:【([^】]*)】\s*)?\((\w[\w-]*)\)\s*(.+)$")

# ---------------------------------------------------------------------------
# 1. extract
# ---------------------------------------------------------------------------


def _parse_transcript(path: Path) -> List[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = LINE_RE.match(line.strip())
        if m:
            rows.append({"time": m.group(1), "speaker": (m.group(2) or "").strip(), "lang": m.group(3), "text": m.group(4).strip()})
    return rows


def _is_cjk_lang(lang: str) -> bool:
    return lang.startswith("zh") or lang in ("yue",)


def _good_candidate(r: dict) -> bool:
    t = r["text"]
    if _is_cjk_lang(r["lang"]):
        n = len(re.findall(r"[\u4e00-\u9fff]", t))
        return 8 <= n <= 90
    words = t.split()
    return 6 <= len(words) <= 45


def _is_short(r: dict) -> bool:
    t = r["text"]
    if _is_cjk_lang(r["lang"]):
        return 1 <= len(re.findall(r"[\u4e00-\u9fff]", t)) <= 5
    return 1 <= len(t.split()) <= 4


def apply_masks(text: str, masks: Dict[str, str]) -> str:
    # 長的先換，避免「Mia Lin」先被「Mia」吃掉；英文詞加邊界
    for k in sorted(masks, key=len, reverse=True):
        if re.search(r"[A-Za-z0-9]", k):
            text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(k)}(?![A-Za-z0-9])", masks[k], text, flags=re.IGNORECASE)
        else:
            text = text.replace(k, masks[k])
    return text


def cmd_extract(a: argparse.Namespace) -> None:
    tdir = Path(a.transcripts)
    files = sorted(p for p in tdir.glob("teams_transcript_*.txt") if p.name not in set(a.exclude or []))
    rng = random.Random(a.seed)
    pool: Dict[str, List[dict]] = {"en": [], "zh": [], "short": []}
    speakers = set()
    seen = set()
    for f in files:
        for r in _parse_transcript(f):
            if r["speaker"]:
                speakers.add(r["speaker"])
            key = r["text"].lower()
            if key in seen:
                continue
            seen.add(key)
            r["file"] = f.name
            if _good_candidate(r):
                pool["zh" if _is_cjk_lang(r["lang"]) else "en"].append(r)
            elif _is_short(r):
                pool["short"].append(r)

    def take(lst: List[dict], n: int) -> List[dict]:
        # 依檔案分層：先每場輪流取，避免全部來自那場 2 小時的會議
        by_file: Dict[str, List[dict]] = {}
        for r in lst:
            by_file.setdefault(r["file"], []).append(r)
        for v in by_file.values():
            rng.shuffle(v)
        out: List[dict] = []
        keys = sorted(by_file)
        while len(out) < n and any(by_file.values()):
            for k in keys:
                if by_file[k] and len(out) < n:
                    out.append(by_file[k].pop())
        return out

    picked = take(pool["en"], a.n_en) + take(pool["zh"], a.n_zh) + take(pool["short"], a.n_short)
    masks_path = OUT_DIR / "mask_terms.json"
    masks: Dict[str, str] = json.loads(masks_path.read_text(encoding="utf-8")) if masks_path.is_file() else {}
    # 講者標籤裡的人名（全名與各段名字）自動遮蔽成中性英文名；手動清單優先
    fake = ["Alex", "Blake", "Casey", "Drew", "Elliot", "Finley", "Gray", "Harper", "Jamie", "Kendall", "Logan", "Morgan"]
    # 只取像人名的標籤（「Mia Lin」「Grace Wu, Nina Ho +8」），排除「語者 N」、影片／視窗標題
    persons = sorted({n.strip() for sp in speakers for n in re.split(r",|\+\d+", sp)
                      if re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+)+", n.strip())})
    for i, sp in enumerate(persons):
        alias = fake[i % len(fake)] + ("" if i < len(fake) else str(i // len(fake)))
        masks.setdefault(sp, alias)
        for tok in sp.split():
            masks.setdefault(tok, alias)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    sents = []
    for i, r in enumerate(picked, 1):
        lang = "zh" if _is_cjk_lang(r["lang"]) else "en"
        sents.append({
            "id": f"S{i:02d}",
            "src_lang": lang,
            "dst_lang": "en" if lang == "zh" else "zh-TW",
            "kind": "short" if r in pool["short"] else "normal",
            "text": apply_masks(r["text"], masks),
            "raw_file": r["file"],
        })
    (OUT_DIR / "sentences.json").write_text(json.dumps(sents, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT_DIR / "speakers_seen.json").write_text(json.dumps(sorted(speakers), ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"files={len(files)} pool en={len(pool['en'])} zh={len(pool['zh'])} short={len(pool['short'])} picked={len(sents)} masks={len(masks)} speakers={len(speakers)}")


# ---------------------------------------------------------------------------
# 2. run — engines
# ---------------------------------------------------------------------------

ZH_NAMES = {"zh-TW": "繁体中文", "zh-CN": "简体中文", "en": "英语", "ja": "日语"}
EN_NAMES = {"zh-TW": "Traditional Chinese", "zh-CN": "Simplified Chinese", "en": "English", "ja": "Japanese"}


def hymt_prompt(text: str, src: str, dst: str, terms: Optional[Dict[str, str]] = None) -> str:
    """Hy-MT3 官方模型卡格式：涉及中文用中文提示，否則英文提示；無 system prompt。"""
    if src.startswith("zh") or dst.startswith("zh"):
        head = ""
        if terms:
            head = "参考下面的翻译：\n" + "\n".join(f"{k} 翻译成 {v}" for k, v in terms.items()) + "\n"
        return f"{head}将以下文本翻译为{ZH_NAMES.get(dst, dst)}，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}"
    head = ""
    if terms:
        head = "Reference the following translations:\n" + "\n".join(f"{k} translates to {v}" for k, v in terms.items()) + "\n\n"
    return f"{head}Translate the following text into {EN_NAMES.get(dst, dst)}. Note that you should only output the translated result without any additional explanation:\n\n{text}"


def gemma_prompt(text: str, src: str, dst: str, terms: Optional[Dict[str, str]] = None) -> str:
    """TranslateGemma 技術報告的提示格式（以原始 Gemma 對話標記送 /completion，不依賴 GGUF 內的 chat template）。"""
    sl, dl = EN_NAMES.get(src, src), EN_NAMES.get(dst, dst)
    sc = "zh-Hant" if src == "zh" else src
    dc = "zh-Hant" if dst == "zh-TW" else dst
    body = (
        f"You are a professional {sl} ({sc}) to {dl} ({dc}) translator. Your goal is to accurately convey the meaning and "
        f"nuances of the original {sl} text while adhering to {dl} grammar, vocabulary, and cultural sensitivities.\n"
        f"Produce only the {dl} translation, without any additional explanations or commentary. "
        f"Please translate the following {sl} text into {dl}:\n\n\n{text}"
    )
    return f"<start_of_turn>user\n{body}<end_of_turn>\n<start_of_turn>model\n"


class LlamaServer:
    def __init__(self, exe: str, model: str, ngl: int, threads: int = 0, ctx: int = 2048) -> None:
        self.port = _free_port()
        args = [exe, "-m", model, "--host", "127.0.0.1", "--port", str(self.port), "-c", str(ctx), "-ngl", str(ngl),
                "--no-webui", "-np", "1", "--jinja"]
        if threads:
            args += ["-t", str(threads), "-tb", str(threads)]
        self.ready = threading.Event()
        self.failed: Optional[str] = None
        self.log: List[str] = []
        self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                     errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self._pump, daemon=True).start()
        if not self.ready.wait(180):
            self.close()
            raise RuntimeError("llama-server 未在 180 秒內就緒：\n" + "\n".join(self.log[-30:]))
        if self.failed:
            self.close()
            raise RuntimeError(self.failed)

    def _pump(self) -> None:
        assert self.proc.stdout
        for line in self.proc.stdout:
            self.log.append(line.rstrip())
            low = line.lower()
            if "listening on http" in low or "server is listening" in low:
                self.ready.set()
            if "error" in low and ("failed to load" in low or "unknown model architecture" in low):
                self.failed = line.strip()
                self.ready.set()
        self.failed = self.failed or "llama-server 結束：\n" + "\n".join(self.log[-30:])
        self.ready.set()

    def completion(self, prompt: str, params: dict) -> str:
        import httpx

        r = httpx.post(f"http://127.0.0.1:{self.port}/completion", json={"prompt": prompt, "n_predict": 256, "cache_prompt": False, **params}, timeout=120)
        r.raise_for_status()
        return r.json().get("content", "")

    def chat(self, user: str, params: dict) -> str:
        import httpx

        r = httpx.post(f"http://127.0.0.1:{self.port}/v1/chat/completions",
                       json={"messages": [{"role": "user", "content": user}], "max_tokens": 256, **params}, timeout=120)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    def props(self) -> dict:
        import httpx

        return httpx.get(f"http://127.0.0.1:{self.port}/props", timeout=10).json()

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


HYMT_PARAMS = {"temperature": 0.7, "top_p": 0.6, "top_k": 20, "repeat_penalty": 1.05, "seed": 42}
GEMMA_PARAMS = {"temperature": 0.0, "seed": 42}


def make_engine(spec: str, a: argparse.Namespace):
    """spec：argos | google | hymt:<名稱>=<gguf> | gemma:<名稱>=<gguf>。回傳 (名稱, 翻譯函式, 關閉函式, 資訊)。"""
    if spec == "argos":
        from app.offline_nmt import OfflineNmtManager

        base = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"
        mgr = OfflineNmtManager(base_dir=base)
        return "argos", lambda t, s, d: mgr.translate(t, s, d)[0], lambda: None, {"base": str(base)}
    if spec == "google":
        import httpx

        from app.translator import _map_lang_for_google

        cli = httpx.Client(timeout=8)

        def g(t: str, s: str, d: str) -> str:
            for attempt in range(3):  # GTX 偶發 500；app 端有備援鏈，實測只重試
                r = cli.get("https://translate.googleapis.com/translate_a/single",
                            params={"client": "gtx", "sl": _map_lang_for_google(s, False), "tl": _map_lang_for_google(d, True), "dt": "t", "q": t})
                if r.status_code < 500 or attempt == 2:
                    break
                time.sleep(1.0)
            r.raise_for_status()
            return "".join(seg[0] for seg in r.json()[0] if seg and seg[0]).strip()

        return "google", g, cli.close, {}
    kind, rest = spec.split(":", 1)
    name, model = rest.split("=", 1)
    srv = LlamaServer(a.server, model, ngl=a.ngl, threads=a.threads)
    props = srv.props()
    info = {"model": Path(model).name, "ngl": a.ngl, "threads": a.threads, "server": a.server,
            "chat_template_head": str(props.get("chat_template", ""))[:400]}
    if kind == "hymt":
        fn = lambda t, s, d: srv.chat(hymt_prompt(t, s, d), HYMT_PARAMS)  # noqa: E731
    elif kind == "gemma":
        fn = lambda t, s, d: srv.completion(gemma_prompt(t, s, d), {**GEMMA_PARAMS, "stop": ["<end_of_turn>"]})  # noqa: E731
    else:
        raise SystemExit(f"未知引擎類型：{kind}")
    return name, fn, srv.close, info


def cmd_run(a: argparse.Namespace) -> None:
    sents = json.loads((OUT_DIR / "sentences.json").read_text(encoding="utf-8"))
    if a.limit:
        sents = sents[: a.limit]
    for spec in a.engines:
        name, fn, close, info = make_engine(spec, a)
        name = name + (a.suffix or "")
        try:
            for w in ("Okay, next slide.", "我們下週再確認一次時程。"):
                try:
                    fn(w, "zh" if re.search(r"[\u4e00-\u9fff]", w) else "en", "en" if re.search(r"[\u4e00-\u9fff]", w) else "zh-TW")
                except Exception:
                    pass
            rows = []
            for s in sents:
                t0 = time.perf_counter()
                err = ""
                try:
                    out = fn(s["text"], s["src_lang"], s["dst_lang"]) or ""
                except Exception as exc:
                    out, err = "", f"{type(exc).__name__}: {exc}"
                rows.append({"id": s["id"], "out": out.strip(), "sec": round(time.perf_counter() - t0, 3), "err": err})
            secs = [r["sec"] for r in rows if not r["err"]]
            summ = {"engine": name, "n": len(rows), "errors": sum(1 for r in rows if r["err"]),
                    "median_s": round(statistics.median(secs), 3) if secs else None,
                    "p95_s": round(sorted(secs)[int(len(secs) * 0.95) - 1], 3) if secs else None,
                    "max_s": max(secs) if secs else None, "info": info}
            (OUT_DIR / f"out_{name}.json").write_text(json.dumps({"summary": summ, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
            print(json.dumps({k: v for k, v in summ.items() if k != "info"}, ensure_ascii=False))
        finally:
            close()


# ---------------------------------------------------------------------------
# 2b. 自動檢查（不需盲評）
# ---------------------------------------------------------------------------

META_RE = re.compile(r"(翻譯|翻译|譯文|译文|translation|translated|note:|注意|以下是|here is)", re.IGNORECASE)


def auto_checks(sents: List[dict], rows: Dict[str, dict]) -> Dict[str, list]:
    from app.zh_script import to_traditional_tw

    issues: Dict[str, list] = {"simplified": [], "empty": [], "echo": [], "meta": [], "too_long": [], "too_short": []}
    for s in sents:
        r = rows.get(s["id"])
        if not r:
            continue
        out = r["out"]
        if not out:
            issues["empty"].append(s["id"])
            continue
        if out.strip().lower() == s["text"].strip().lower():
            issues["echo"].append(s["id"])
        if s["dst_lang"] == "zh-TW" and to_traditional_tw(out) != out:
            diff = "".join(c for c, t in zip(out, to_traditional_tw(out)) if c != t)
            issues["simplified"].append(f"{s['id']}:{diff[:12]}")
        if META_RE.search(out) and not META_RE.search(s["text"]):
            issues["meta"].append(s["id"])
        src_units = len(re.findall(r"[\u4e00-\u9fff]", s["text"])) or len(s["text"].split())
        out_units = len(re.findall(r"[\u4e00-\u9fff]", out)) or len(out.split())
        ratio = out_units / max(1, src_units)
        # 英→中：字數約為英文詞數 1.2～2.2 倍；中→英：詞數約為中文字數 0.4～0.9 倍
        lo, hi = (0.6, 3.5) if s["dst_lang"].startswith("zh") else (0.2, 1.6)
        if s["kind"] == "normal" and ratio > hi:
            issues["too_long"].append(f"{s['id']}:{ratio:.1f}")
        if s["kind"] == "normal" and ratio < lo:
            issues["too_short"].append(f"{s['id']}:{ratio:.1f}")
    return issues


def cmd_check(a: argparse.Namespace) -> None:
    sents = json.loads((OUT_DIR / "sentences.json").read_text(encoding="utf-8"))
    for p in sorted(OUT_DIR.glob("out_*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        rows = {r["id"]: r for r in d["rows"]}
        iss = auto_checks(sents, rows)
        print(d["summary"]["engine"], {k: (len(v), v[:6]) for k, v in iss.items() if v})


# ---------------------------------------------------------------------------
# 2c. 詞彙代號（Zxa）保留測試：app 目前對所有引擎都先換成代號再翻
# ---------------------------------------------------------------------------

PLACEHOLDER_CASES = [
    ("Please ask Zxa to update the Zxb firmware before Friday.", "en", "zh-TW"),
    ("The Zxa team found that Zxb overheats after two hours.", "en", "zh-TW"),
    ("We will ship Zxa to the customer next month, and Zxb in Q3.", "en", "zh-TW"),
    ("Can Zxa join the call with Zxb tomorrow?", "en", "zh-TW"),
    ("Zxa said the Zxb issue is not reproducible on our side.", "en", "zh-TW"),
    ("請 Zxa 下週把 Zxb 的測試報告寄給客戶。", "zh", "en"),
    ("Zxa 說 Zxb 這個問題在我們這邊重現不了。", "zh", "en"),
    ("我們先用 Zxa 的方案，Zxb 下個月再評估。", "zh", "en"),
]


def cmd_placeholders(a: argparse.Namespace) -> None:
    res = {}
    for spec in a.engines:
        name, fn, close, _ = make_engine(spec, a)
        try:
            ok = 0
            fails = []
            for text, s, d in PLACEHOLDER_CASES:
                out = fn(text, s, d) or ""
                need = re.findall(r"Zx[a-z]", text)
                if all(out.count(p) == text.count(p) for p in need):
                    ok += 1
                else:
                    fails.append(out.strip()[:80])
            res[name] = {"kept": f"{ok}/{len(PLACEHOLDER_CASES)}", "fails": fails}
            print(name, res[name]["kept"])
        finally:
            close()
    (OUT_DIR / "placeholders.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------
# 3. blind / 4. score
# ---------------------------------------------------------------------------


def cmd_blind(a: argparse.Namespace) -> None:
    sents = json.loads((OUT_DIR / "sentences.json").read_text(encoding="utf-8"))
    outs = {}
    for p in sorted(OUT_DIR.glob("out_*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        eng = d["summary"]["engine"]
        if a.engines and eng not in a.engines:
            continue
        outs[eng] = {r["id"]: r["out"] for r in d["rows"]}
    rng = random.Random(a.seed)
    key = {}
    lines = ["# 盲評表（評分前不得查看 blind_key.json）", "",
             "每個譯文給：正確度 1–5（意思是否忠實、有無漏譯／多譯／錯譯）＋流暢度 1–5（像不像自然的字幕）＋錯誤標記。", ""]
    for s in sents:
        engines = list(outs)
        rng.shuffle(engines)
        letters = "ABCDEFGH"[: len(engines)]
        key[s["id"]] = dict(zip(letters, engines))
        lines.append(f"## {s['id']}  ({s['src_lang']}→{s['dst_lang']}, {s['kind']})")
        lines.append(f"原文：{s['text']}")
        for L, e in zip(letters, engines):
            lines.append(f"- {L}：{outs[e].get(s['id'], '') or '（空白）'}")
        lines.append("")
    (OUT_DIR / "blind_sheet.md").write_text("\n".join(lines), encoding="utf-8")
    (OUT_DIR / "blind_key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    print(f"blind sheet: {len(sents)} sentences x {len(outs)} engines")


def cmd_score(a: argparse.Namespace) -> None:
    """grades.json：{"S01": {"A": [正確, 流暢, "標記"], ...}, ...}"""
    key = json.loads((OUT_DIR / "blind_key.json").read_text(encoding="utf-8"))
    grades = json.loads((OUT_DIR / "grades.json").read_text(encoding="utf-8"))
    sents = {s["id"]: s for s in json.loads((OUT_DIR / "sentences.json").read_text(encoding="utf-8"))}
    agg: Dict[str, Dict[str, list]] = {}
    wins: Dict[str, int] = {}
    for sid, g in grades.items():
        best = max(v[0] * 2 + v[1] for v in g.values())
        for letter, v in g.items():
            eng = key[sid][letter]
            bucket = agg.setdefault(eng, {"acc": [], "flu": [], "acc_en": [], "acc_zh": [], "major": []})
            bucket["acc"].append(v[0])
            bucket["flu"].append(v[1])
            bucket["acc_zh" if sents[sid]["src_lang"] == "zh" else "acc_en"].append(v[0])
            if v[0] <= 2:
                bucket["major"].append(sid)
            if v[0] * 2 + v[1] == best:
                wins[eng] = wins.get(eng, 0) + 1
    lat = {}
    for p in OUT_DIR.glob("out_*.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        lat[d["summary"]["engine"]] = d["summary"]
    lines = ["| 引擎 | 正確度 | 流暢度 | 英→中正確 | 中→英正確 | 嚴重錯誤句 | 最佳（含並列） | 延遲中位數 | p95 |", "|---|---|---|---|---|---|---|---|---|"]
    for eng, b in sorted(agg.items(), key=lambda kv: -statistics.mean(kv[1]["acc"])):
        m = lambda x: f"{statistics.mean(x):.2f}" if x else "-"  # noqa: E731
        s = lat.get(eng, {})
        lines.append(f"| {eng} | {m(b['acc'])} | {m(b['flu'])} | {m(b['acc_en'])} | {m(b['acc_zh'])} | {len(b['major'])} | {wins.get(eng, 0)} | {s.get('median_s')} | {s.get('p95_s')} |")
    rep = "\n".join(lines)
    (OUT_DIR / "report.md").write_text(rep, encoding="utf-8")
    print(rep)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("--transcripts", default=str(Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "transcripts"))
    e.add_argument("--exclude", nargs="*")
    e.add_argument("--n-en", type=int, default=28)
    e.add_argument("--n-zh", type=int, default=14)
    e.add_argument("--n-short", type=int, default=6)
    e.add_argument("--seed", type=int, default=310)
    for nm in ("run", "placeholders"):
        r = sub.add_parser(nm)
        r.add_argument("--engines", nargs="+", required=True)
        r.add_argument("--server", default=str(OUT_DIR / "llama" / "vulkan" / "llama-server.exe"))
        r.add_argument("--ngl", type=int, default=99)
        r.add_argument("--threads", type=int, default=0)
        r.add_argument("--limit", type=int, default=0)
        r.add_argument("--suffix", default="")
    sub.add_parser("check")
    b = sub.add_parser("blind")
    b.add_argument("--engines", nargs="*")
    b.add_argument("--seed", type=int, default=7)
    sub.add_parser("score")
    a = ap.parse_args()
    {"extract": cmd_extract, "run": cmd_run, "placeholders": cmd_placeholders, "check": cmd_check, "blind": cmd_blind, "score": cmd_score}[a.cmd](a)


if __name__ == "__main__":
    main()
