"""把 i18n_en.json 的英文介面文字用本機 Hy-MT3 翻成其他語言（附術語表），存成 mt_<lang>.json。

用法：python -I tools/i18n_mt.py <repo> <outdir> [lang ...]；結果 mt_<lang>.json 換成 app/i18n_<lang>.json 的 strings/templates 後，再跑 tools/i18n_apply_hand.py
- 自己起一個 llama-server（GPU），跟已安裝 TLT 的那個分開，結束就關掉。
- 每段英文只翻一次（同一句多處用到共用結果），可中斷重跑（已翻的存在 cache_<lang>.json）。
- 多行逐行翻、HTML 標籤之間逐段翻、開頭的表情／符號原樣保留；{0} 等佔位、行數、文字種類不對 → 再翻一次（溫度 0），
  還是不對就記在 fails，不放進結果（程式會退回英文）。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

REPO = Path(sys.argv[1])
OUT = Path(sys.argv[2])
sys.path.insert(0, str(REPO))
from app import local_mt  # noqa: E402

LANGS = sys.argv[3:] or ["ja", "ko", "vi", "th", "id", "es", "de", "fr", "pt"]
GLOSS = json.loads((Path(__file__).resolve().parent / "i18n_glossary.json").read_text(encoding="utf-8"))
GL_LANGS = GLOSS.pop("_langs")
NAMES_ZH = {"ja": "日语", "ko": "韩语", "vi": "越南语", "th": "泰语", "id": "印尼语", "es": "西班牙语", "de": "德语",
            "fr": "法语", "pt": "葡萄牙语"}

PREFIX = re.compile(r"^[^\w\"'“‘(\[{<]*", re.U)
TAG = re.compile(r"(<[^>]+>)")
PH = re.compile(r"\{\d+\}")
CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯฀-๿]")
KANA = re.compile(r"[぀-ヿ]")
HANGUL = re.compile(r"[가-힯]")
THAI = re.compile(r"[฀-๿]")
HAN = re.compile(r"[㐀-鿿]")


def start_server():
    base = Path(os.environ["LOCALAPPDATA"]) / "TeamsLiveTranslator/offline_models/hymt3"
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    key = secrets.token_urlsafe(16)
    env = dict(os.environ)
    rt = os.environ.get("I18N_MT_RUNTIME", "cuda")  # cpu：顯示卡記憶體被別的程式佔滿時（CUDA 版會 0xC0000005）
    env["PATH"] = str(base / rt) + os.pathsep + env["PATH"]
    p = subprocess.Popen([str(base / rt / "llama-server.exe"), "-m", str(base / "Hy-MT3-1.8B-Q4_K_M.gguf"),
                          "--host", "127.0.0.1", "--port", str(port), "--api-key", key, "-c", "12288", "-np", "6",
                          "-ngl", "0" if rt == "cpu" else "99", "--no-webui", "--jinja"],
                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cl = httpx.Client(headers={"Authorization": f"Bearer {key}"}, timeout=120,
                      limits=httpx.Limits(max_connections=8))
    for _ in range(240):
        try:
            if cl.get(f"http://127.0.0.1:{port}/health").status_code == 200:
                return p, cl, port
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    p.terminate()
    raise SystemExit("server did not start")


def gloss_for(text: str, lang: str) -> list:
    i = GL_LANGS.index(lang)
    low = text.lower()
    out = []
    for en, tr in GLOSS.items():
        if en.lower() in low:
            out.append((en, tr[i]))
    return out


def prompt(text: str, lang: str) -> str:
    terms = gloss_for(text, lang)
    head = ""
    if terms:
        head = "参考下面的翻译：\n" + "\n".join(f"{a} 翻译成 {b}" for a, b in terms) + "\n\n"
    return (f"{head}将以下文本翻译为{NAMES_ZH[lang]}，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}")


def script_ok(src: str, out: str, lang: str) -> bool:
    if not out.strip():
        return False
    src_cjk = bool(CJK.search(src))
    if lang == "th":
        return bool(THAI.search(out)) or not re.search(r"[A-Za-z]{3}", src)
    if lang == "ko":
        return (bool(HANGUL.search(out)) or not re.search(r"[A-Za-z]{3}", src)) and not KANA.search(out) and not THAI.search(out)
    if lang == "ja":
        if HANGUL.search(out) or THAI.search(out):
            return False
        letters = len(re.findall(r"[A-Za-z]", src))
        return bool(KANA.search(out)) or bool(HAN.search(out)) or letters < 3
    return src_cjk or not CJK.search(out)


def clean(out: str) -> str:
    out = out.strip()
    for a, b in (('"', '"'), ("“", "”"), ("「", "」")):
        if len(out) > 2 and out.startswith(a) and out.endswith(b):
            out = out[1:-1].strip()
    return out


class Translator:
    def __init__(self, cl, port, lang, cache_path):
        self.cl, self.port, self.lang, self.path = cl, port, lang, cache_path
        self.cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
        self.lock = threading.Lock()
        self.calls = 0

    def _call(self, text: str, greedy: bool) -> str:
        samp = dict(local_mt.SAMPLING)
        if greedy:
            samp.update(temperature=0.0, top_k=1)
        body = {"messages": [{"role": "user", "content": prompt(text, self.lang)}],
                "max_tokens": min(1200, 60 + len(text) * 3), **samp}
        r = self.cl.post(f"http://127.0.0.1:{self.port}/v1/chat/completions", json=body)
        r.raise_for_status()
        self.calls += 1
        return clean(str(r.json()["choices"][0]["message"]["content"] or ""))

    def piece(self, text: str) -> str | None:
        """一行、不含標籤的一段。"""
        if not re.search(r"[A-Za-z]{2}", text):
            return text
        m = PREFIX.match(text)
        pre = m.group(0) if m else ""
        body = text[len(pre):]
        trail = body[len(body.rstrip()):]
        body = body.rstrip()
        if not re.search(r"[A-Za-z]{2}", body):
            return text
        with self.lock:
            hit = self.cache.get(body)
        if hit is None:
            hit = ""
            for greedy in (False, True):
                out = self._call(body, greedy)
                if sorted(PH.findall(out)) == sorted(PH.findall(body)) and script_ok(body, out, self.lang) \
                        and "\n" not in out and 0.15 <= len(out) / max(1, len(body)) <= 4.5:
                    hit = out
                    break
            with self.lock:
                self.cache[body] = hit
        if not hit:
            return None
        return pre + hit + trail

    def text(self, s: str) -> str | None:
        lines = s.split("\n")
        out_lines = []
        for line in lines:
            if "<" in line and ">" in line:
                parts = TAG.split(line)
                done = []
                for p in parts:
                    if not p or p.startswith("<"):
                        done.append(p)
                        continue
                    lead = p[: len(p) - len(p.lstrip())]
                    r = self.piece(p.lstrip())
                    if r is None:
                        return None
                    done.append(lead + r)
                out_lines.append("".join(done))
            else:
                lead = line[: len(line) - len(line.lstrip())]
                r = self.piece(line.lstrip()) if line.strip() else line
                if r is None:
                    return None
                out_lines.append(lead + r if line.strip() else r)
        return "\n".join(out_lines)

    def save(self):
        with self.lock:
            self.path.write_text(json.dumps(self.cache, ensure_ascii=False, indent=0), encoding="utf-8")


def main():
    data = json.loads((REPO / "app/i18n_en.json").read_text(encoding="utf-8"))
    p, cl, port = start_server()
    try:
        for lang in LANGS:
            t0 = time.time()
            tr = Translator(cl, port, lang, OUT / f"cache_{lang}.json")
            strings, fails = {}, []
            items = list(data["strings"].items())
            with ThreadPoolExecutor(6) as ex:
                res = list(ex.map(lambda kv, tr=tr: tr.text(kv[1]), items))
            for (zh, en), r in zip(items, res):
                if r is None:
                    fails.append(zh)
                else:
                    strings[zh] = r
            tr.save()
            tmpls = []
            with ThreadPoolExecutor(6) as ex:
                tres = list(ex.map(lambda it, tr=tr: tr.text(it[1]), data["templates"]))
            for it, r in zip(data["templates"], tres):
                if r is None or sorted(PH.findall(r)) != sorted(PH.findall(it[1])):
                    fails.append("TEMPLATE " + it[0])
                else:
                    tmpls.append([it[0], r])
            tr.save()
            out = {"strings": strings, "templates": tmpls, "badge": data.get("badge", {}), "fails": fails}
            (OUT / f"mt_{lang}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"{lang}: {len(strings)} strings, {len(tmpls)} templates, {len(fails)} fails, "
                  f"{tr.calls} calls, {time.time() - t0:.0f}s", flush=True)
    finally:
        p.terminate()


if __name__ == "__main__":
    main()
