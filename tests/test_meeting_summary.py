"""v3.13 會後摘要（app/meeting_summary.py、app/summary_dialog.py）。

- 只用使用者已設定的 LLM：翻譯設定指定的本機／雲端 LLM → 本機 LM Studio／Ollama → 語音辨識的雲端金鑰；都沒有就不提供。
- 雲端每次都要先確認；拒絕就一個字都不送出。本機不問。
- 長會議分段整理再合併；可取消；log 不含會議內容。
- 真的 HTTP（本機假 OpenAI 相容伺服器）：本機不帶金鑰、雲端帶 Bearer、錯誤碼變成錯誤訊息。
- 挑模型：使用者沒指定時優先已載入的 ≥7B（3B 小模型在 AMI 實測會編造內容）；回覆拿掉 <think> 與客套話、標題統一。
- 串流：取消不必等整段寫完；逾時只算兩段之間的空檔。
- 介面：逐字稿視窗有按鈕；注入對話框跑完整流程（成功、拒絕雲端、沒有 LLM、失敗、取消）。
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import app.config as cfg_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="tlt_summary_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

from app import meeting_summary as ms  # noqa: E402
from app.config import AppConfig  # noqa: E402

FAILED: list = []
SECRET = "專案代號藍鯨要在週五前交付"


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail!r}"))
    if not cond:
        FAILED.append(name)


def write_transcript(path: Path, n: int, long_text: bool = False) -> Path:
    rows = []
    t = 1_700_000_000.0
    for i in range(n):
        text = (f"第 {i} 句：" + ("這是一段很長的會議發言內容，" * 40 if long_text else "我們討論交付時程。"))
        if i == 1:
            text = SECRET
        rows.append({"t_start": t + i * 5, "t_end": t + i * 5 + 4, "original": text, "translation": f"Sentence {i}",
                     "speaker": "Alex" if i % 2 else "Blake", "language": "zh"})
    rows.insert(1, {"t_start": t + 2, "t_end": t + 3, "original": "", "translation": "", "speaker": "Alex"})
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return path


class FakeLLM:
    def __init__(self, reply="## 會議重點\n- 交付時程\n## 決議\n無\n## 待辦事項\n- [ ] Alex：交付（週五）\n## 待釐清問題\n無",
                 block: threading.Event | None = None, fail: bool = False):
        self.prompts: list = []
        self.reply, self.block, self.fail = reply, block, fail

    def __call__(self, ep, prompt):
        self.prompts.append(prompt)
        if self.block is not None:
            self.block.wait(5)
        if self.fail:
            raise RuntimeError("摘要 API 錯誤 (500)：boom")
        return self.reply


LOCAL = ms.SummaryEndpoint("http://127.0.0.1:1/v1", "", "qwen", "LM Studio：qwen", False)
CLOUD = ms.SummaryEndpoint("https://api.openai.com/v1", "sk-test", "gpt-4o-mini", "OpenAI：gpt-4o-mini", True)


def section_units():
    print("[transcript lines / chunks / summarizer]")
    tr = write_transcript(_TMP / "teams_transcript_a.jsonl", 3)
    entries = ms.load_entries(tr)
    lines = ms.transcript_lines(entries)
    check("one line per spoken sentence (empty sentence skipped)", len(lines) == 3, lines)
    check("line has time + speaker + original text", lines[0].startswith("[00:00] Blake：第 0 句") and "Alex：" + SECRET in lines[1], lines)

    long_lines = [f"句{i} " + "字" * 90 for i in range(300)] + ["超" * 13000]
    chunks = ms.chunk_lines(long_lines, 6000)
    check("chunks never exceed the limit", all(len(c) <= 6000 for c in chunks), [len(c) for c in chunks])
    check("chunks keep every sentence in order", "\n".join(chunks).replace("\n", "") == "".join(long_lines))
    check("normal sentences are not cut in the middle", all(line in "\n".join(chunks) for line in long_lines[:300]))

    llm = FakeLLM()
    out = ms.MeetingSummarizer(LOCAL, llm).summarize(entries, "zh-TW")
    check("short meeting: one request", len(llm.prompts) == 1, len(llm.prompts))
    check("prompt has the headings, Traditional Chinese, and the transcript", all(h in llm.prompts[0] for h in ("## 會議重點", "## 決議", "## 待辦事項", "## 待釐清問題", "繁體中文", SECRET)))
    check("prompt forbids guessing", "不要推測" in llm.prompts[0])
    check("returns the model text", out.startswith("## 會議重點"), out)

    tr2 = write_transcript(_TMP / "teams_transcript_long.jsonl", 40, long_text=True)
    entries2 = ms.load_entries(tr2)
    n_chunks = len(ms.chunk_lines(ms.transcript_lines(entries2)))
    llm = FakeLLM()
    steps = []
    ms.MeetingSummarizer(LOCAL, llm).summarize(entries2, "en", lambda d, t: steps.append((d, t)))
    check("long meeting split into several parts", n_chunks >= 3, n_chunks)
    check("long meeting: one notes request per part + one final", len(llm.prompts) == n_chunks + 1, (len(llm.prompts), n_chunks))
    check("final request works from the notes", "筆記" in llm.prompts[-1] and "（第 1 段）" in llm.prompts[-1])
    check("English target honoured (English headings)", "English" in llm.prompts[-1] and "## Action items" in llm.prompts[-1]
          and "## 待辦事項" not in llm.prompts[-1].split("【筆記】")[0])
    check("progress ends at total/total and never goes back", steps and steps[-1][0] == steps[-1][1]
          and all(a[0] <= b[0] for a, b in zip(steps, steps[1:])), steps)

    s = ms.MeetingSummarizer(LOCAL, FakeLLM())
    s.cancelled = True
    try:
        s.summarize(entries2, "zh-TW")
        ok = False
    except ms.SummaryCancelled:
        ok = True
    check("cancelled summarizer stops before sending", ok and not s._request.prompts)

    try:
        ms.MeetingSummarizer(LOCAL, FakeLLM(reply="  ")).summarize(entries, "zh-TW")
        ok = False
    except RuntimeError:
        ok = True
    check("empty model reply is an error (no empty summary file)", ok)

    try:
        ms.MeetingSummarizer(LOCAL, FakeLLM(reply="<think>只想不寫</think>")).summarize(entries, "zh-TW")
        ok = False
    except RuntimeError:
        ok = True
    check("reply that is only thinking is an error too", ok)


def section_quality():
    print("[model choice for summaries / cleaning the reply]")
    sizes = {"qwen/qwen3.5-9b": 9, "google/gemma-4-12b-qat": 12, "llama-3.2-taiwan-3b-instruct": 3, "gemma-4-e2b": 2,
             "qwen3-30b-a3b": 30, "phi-3.5-mini": None, "llama3": None}
    got = {n: ms.model_size_b(n) for n in sizes}
    check("model size read from the name", got == sizes, got)
    lm = ["llama-3.2-taiwan-3b-instruct", "google/gemma-4-12b-qat", "qwen/qwen3.5-9b", "text-embedding-nomic"]
    check("only the 3B translation model loaded → a ≥7B normal model instead (qwen3.5 is a reasoning model)",
          ms.pick_summary_model(lm, {"llama-3.2-taiwan-3b-instruct"}) == "google/gemma-4-12b-qat")
    check("unloaded ≥7B: the smallest one (loads fastest)",
          ms.pick_summary_model(["llama-3.1-8b-instruct", "google/gemma-4-12b-qat", "llama-3.2-3b"], set()) == "llama-3.1-8b-instruct")
    check("several big models loaded → the largest loaded one",
          ms.pick_summary_model(lm, set(lm)) == "google/gemma-4-12b-qat")
    check("a loaded big model beats an unloaded one",
          ms.pick_summary_model(lm, {"google/gemma-4-12b-qat"}) == "google/gemma-4-12b-qat")
    check("loaded model of unknown size preferred over loading a new one",
          ms.pick_summary_model(["my-model", "qwen/qwen3.5-9b"], {"my-model"}) == "my-model")
    check("only small models → still works (falls back)", ms.pick_summary_model(["llama-3.2-taiwan-3b-instruct"], set())
          == "llama-3.2-taiwan-3b-instruct")
    rq = ["qwen/qwen3.5-9b", "google/gemma-4-12b-qat", "llama-3.2-taiwan-3b-instruct"]
    check("reasoning model (qwen3.5: only thinks, no summary) avoided when a normal ≥7B exists",
          ms.pick_summary_model(rq, {"llama-3.2-taiwan-3b-instruct"}) == "google/gemma-4-12b-qat")
    check("loaded reasoning model loses to an unloaded normal ≥7B",
          ms.pick_summary_model(rq, {"qwen/qwen3.5-9b"}) == "google/gemma-4-12b-qat")
    check("only a reasoning ≥7B besides the small one → still prefer the ≥7B (it may answer)",
          ms.pick_summary_model(["qwen/qwen3.5-9b", "llama-3.2-taiwan-3b-instruct"], set()) == "qwen/qwen3.5-9b")
    check("reasoning names recognised", all(map(ms.is_reasoning_model, ("qwen/qwen3.5-9b", "deepseek-r1-distill-qwen-7b", "qwq-32b")))
          and not any(map(ms.is_reasoning_model, ("google/gemma-4-12b-qat", "llama-3.1-8b-instruct", "qwen2.5-7b-instruct"))))
    check("embedding models never picked", ms.pick_summary_model(["text-embedding-nomic"], set()) is None)
    check("over-40B models not auto-picked (too slow to load)",
          ms.pick_summary_model(["llama-3.3-70b", "llama-3.2-taiwan-3b-instruct"], set()) == "llama-3.2-taiwan-3b-instruct")

    check("<think> removed", ms.strip_thinking("<think>a\nb</think>\n## 會議重點") == "## 會議重點")
    check("dangling </think> removed", ms.strip_thinking("推理…</think>## 決議") == "## 決議")
    raw = ("好的，以下是會後摘要：\n### 會議重點\n1. 遙控器設計\n**決議**\n無\n### 待辦事項：\n- [ ] 未指定：草圖\n"
           "## 待釐清問題\n- 希望使用者喜歡哪種按鈕？\n\n---\n希望這些重點對您有幫助，如果有其他問題請隨時告訴我。")
    out = ms.tidy_summary(raw)
    check("headings normalised to the requested ##", all(h in out.splitlines() for h in ms.HEADINGS_ZH), out)
    check("preface before the first heading removed", out.startswith("## 會議重點"), out)
    check("closing pleasantry removed", "對您有幫助" not in out and not out.endswith("---"), out)
    check("bullet that starts with 希望 kept (it is content)", "- 希望使用者喜歡哪種按鈕？" in out, out)
    small = "### 1. 會議重點（摘要）\n- 遙控器\n### 決議事項\n- 售價 25 歐元\n## 待辦事項\n- [ ] 草圖\n### 尚未解決的問題\n- 天線"
    out = ms.tidy_summary(small)
    check("small-model headings never cause content loss", all(x in out for x in ("- 遙控器", "- 售價 25 歐元", "- [ ] 草圖", "- 天線")), out)
    check("heading variants normalised (numbered, with suffix)", out.startswith("## 會議重點\n") and "\n## 決議\n" in out, out)
    body = "會議討論了遙控器。\n- 售價 25 歐元\n## 待辦事項\n- [ ] 草圖"
    check("text before the first heading kept when it is content", ms.tidy_summary(body).startswith("會議討論了遙控器。"),
          ms.tidy_summary(body))
    check("a heading word inside a sentence is not a heading", ms.tidy_summary("## 決議\n- 會議重點是成本").endswith("- 會議重點是成本"))
    en = ms.tidy_summary("Here you go:\n**Highlights**\n- a\n### Action items\n- [ ] x\nHope this helps!", zh=False)
    check("English headings normalised, chit-chat removed", en == "## Highlights\n- a\n## Action items\n- [ ] x", en)
    llm = FakeLLM(reply="<think>先想想</think>\n### 會議重點\n- a\n\n希望對您有幫助！")
    out = ms.MeetingSummarizer(LOCAL, llm).summarize(ms.load_entries(write_transcript(_TMP / "teams_transcript_q.jsonl", 3)))
    check("summarizer output is cleaned", out == "## 會議重點\n- a", out)


def section_resolve():
    print("[which LLM is used]")
    real = (ms.fetch_available_models, ms.reachable_local_url)
    probes = []

    def fake_fetch(prov, url, key=""):
        probes.append(url)
        return (["llama3"], "llama3") if url in UP else ([], None)

    UP: set = set()
    real_loaded = ms._loaded_models
    ms._loaded_models = lambda base: set()
    ms.fetch_available_models = fake_fetch
    ms.reachable_local_url = lambda base, timeout=0.3: base if any(base.startswith(u) for u in UP) else None
    try:
        cfg = AppConfig()
        cfg.translator_provider, cfg.translator_base_url, cfg.translator_api_key, cfg.translator_model = (
            "openai", "https://api.openai.com/v1", "sk-x", "gpt-4o-mini")
        ep = ms.resolve_endpoint(cfg)
        check("cloud LLM chosen in translation settings → used, marked cloud", ep.is_cloud and ep.model == "gpt-4o-mini"
              and ep.api_key == "sk-x", ep)

        cfg.translator_api_key = ""
        cfg.stt_api_key, cfg.stt_base_url = "", "https://api.groq.com/openai/v1"
        try:
            ms.resolve_endpoint(cfg)
            ok = False
        except ms.SummaryUnavailable:
            ok = True
        check("cloud provider without a key and nothing else → unavailable (no download offered)", ok)

        from app import cloud_models

        cfg.stt_api_key = "gsk-x"
        ep = ms.resolve_endpoint(cfg)
        check("speech-recognition Groq key → Groq chat model, cloud", ep.is_cloud and "groq" in ep.base_url
              and ep.model == cloud_models.DEFAULT_MODELS[cloud_models.HOST_GROQ] and ep.api_key == "gsk-x", ep)

        UP.add(ms.LMSTUDIO_AUTO_URL)
        cfg.translator_provider = "auto_best"
        ep = ms.resolve_endpoint(cfg)
        check("LM Studio running → local preferred over the cloud key", not ep.is_cloud and ep.base_url == ms.LMSTUDIO_AUTO_URL, ep)
        UP.clear()
        UP.add(ms.OLLAMA_AUTO_URL)
        ep = ms.resolve_endpoint(cfg)
        check("Ollama running → local", not ep.is_cloud and ep.base_url == ms.OLLAMA_AUTO_URL, ep)

        UP.clear()
        UP.add("http://127.0.0.1:8000/v1")
        cfg.translator_provider, cfg.translator_base_url, cfg.translator_model = "custom", "http://127.0.0.1:8000/v1", "auto"
        ep = ms.resolve_endpoint(cfg)
        check("custom local endpoint: model picked from its list, not cloud", not ep.is_cloud and ep.model == "llama3", ep)

        lm = ["llama-3.2-taiwan-3b-instruct", "google/gemma-4-12b-qat", "qwen/qwen3.5-9b"]
        ms.fetch_available_models = lambda prov, url, key="": (lm, "llama-3.2-taiwan-3b-instruct")
        UP.clear()
        UP.add(ms.LMSTUDIO_AUTO_URL)
        cfg.translator_provider, cfg.translator_base_url, cfg.translator_model = "auto_best", "", ""
        ep = ms.resolve_endpoint(cfg)
        check("LM Studio with the 3B translation model loaded → summary uses a ≥7B model", ep.model == "google/gemma-4-12b-qat", ep)
        ms._loaded_models = lambda base: {"llama-3.2-taiwan-3b-instruct", "google/gemma-4-12b-qat"}
        ep = ms.resolve_endpoint(cfg)
        check("every loaded model is considered (not only the first)", ep.model == "google/gemma-4-12b-qat", ep)
        cfg.translator_provider, cfg.translator_base_url, cfg.translator_model = (
            "lm_studio", ms.LMSTUDIO_AUTO_URL, "llama-3.2-taiwan-3b-instruct")
        ep = ms.resolve_endpoint(cfg)
        check("model the user chose in settings is respected", ep.model == "llama-3.2-taiwan-3b-instruct", ep)
    finally:
        ms.fetch_available_models, ms.reachable_local_url = real
        ms._loaded_models = real_loaded


def section_generate_and_privacy():
    print("[generate: cloud confirmation, file, logs]")
    tr = write_transcript(_TMP / "teams_transcript_b.jsonl", 4)
    records = []
    h = logging.Handler()
    h.emit = lambda r: records.append(r.getMessage())
    lg = logging.getLogger("tlt.summary")
    old_level = lg.level
    lg.setLevel(logging.INFO)
    lg.addHandler(h)
    cfg = AppConfig()

    llm = FakeLLM()
    asked = []
    try:
        ms.generate(tr, cfg, lambda ep, n: asked.append(n) or False, endpoint=CLOUD, request=llm)
        ok = False
    except ms.SummaryCancelled:
        ok = True
    check("cloud declined → cancelled, nothing sent", ok and not llm.prompts and asked, (asked, llm.prompts))
    check("cloud declined → no summary file", not ms.summary_path(tr).exists())
    check("confirmation is told how much text would be sent", asked and asked[0] > 20, asked)

    out = ms.generate(tr, cfg, lambda ep, n: True, endpoint=CLOUD, request=llm)
    check("cloud accepted → summary file next to the transcript", out == ms.summary_path(tr) and out.exists(), out)
    body = out.read_text(encoding="utf-8")
    check("file says which model made it and to double-check", "OpenAI：gpt-4o-mini" in body and "請對照逐字稿" in body and "## 待辦事項" in body, body[:200])

    asked.clear()
    ms.generate(tr, cfg, lambda ep, n: asked.append(n) or False, endpoint=LOCAL, request=FakeLLM())
    check("local LLM → never asks (data stays on this PC)", not asked)

    ms.generate(tr, cfg, lambda ep, n: True, endpoint=CLOUD, request=FakeLLM())
    check("logs never contain meeting text", records and not any(SECRET in r or "交付時程" in r for r in records), records)
    lg.removeHandler(h)
    lg.setLevel(old_level)

    empty = _TMP / "teams_transcript_empty.jsonl"
    empty.write_text("", encoding="utf-8")
    try:
        ms.generate(empty, cfg, lambda ep, n: True, endpoint=LOCAL, request=FakeLLM())
        ok = False
    except ValueError:
        ok = True
    check("empty transcript → error before any request", ok)


class _Handler(BaseHTTPRequestHandler):
    seen: list = []
    status = 200
    stream_mode = False  # True: 回 SSE 串流（每段之間停 stream_gap 秒）
    think_only = False  # True: 只回 reasoning_content（推理模型沒寫出答案）
    stream_gap = 0.0
    sent = 0

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        _Handler.seen.append((self.path, self.headers.get("Authorization"), body))
        if _Handler.status != 200:
            self.send_response(_Handler.status)
            self.end_headers()
            self.wfile.write(b'{"error":"boom"}')
            return
        if _Handler.stream_mode and body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            pieces = [{"reasoning_content": "想一下"}, {"content": "## 會議"}, {"content": "重點\n- 串流"}] + \
                     [{"content": "。"}] * 30
            if _Handler.think_only:
                pieces = [{"reasoning_content": "想很久"}] * 3 + [{"content": ""}]
            _Handler.sent = 0
            try:
                for d in pieces:
                    self.wfile.write(("data: " + json.dumps({"choices": [{"delta": d}]}, ensure_ascii=False) + "\n\n").encode())
                    self.wfile.flush()
                    _Handler.sent += 1
                    time.sleep(_Handler.stream_gap)
                self.wfile.write(b"data: [DONE]\n\n")
            except OSError:
                pass
            return
        data = json.dumps({"choices": [{"message": {"content": "## 會議重點\n- 測試"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def section_http():
    print("[real HTTP against a local OpenAI-compatible server]")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    try:
        out = ms._chat(ms.SummaryEndpoint(base, "", "m1", "local", False), "hello")
        path, auth, body = _Handler.seen[-1]
        check("posts to /v1/chat/completions with the model", path == "/v1/chat/completions" and body.get("model") == "m1", (path, body))
        check("no API key sent to a local LLM", auth is None, auth)
        check("reply content returned", out.startswith("## 會議重點"), out)
        ms._chat(ms.SummaryEndpoint(base, "sk-1", "m1", "x", True), "hello")
        check("API key sent as Bearer when configured", _Handler.seen[-1][1] == "Bearer sk-1", _Handler.seen[-1][1])
        _Handler.status = 500
        try:
            ms._chat(ms.SummaryEndpoint(base, "", "m1", "local", False), "hello")
            err = ""
        except RuntimeError as exc:
            err = str(exc)
        check("HTTP error → readable error", "500" in err, err)
        _Handler.status = 200

        _Handler.stream_mode = True
        out = ms._chat(ms.SummaryEndpoint(base, "", "m1", "local", False), "hello")
        check("asks for a streamed reply", _Handler.seen[-1][2].get("stream") is True, _Handler.seen[-1][2])
        check("streamed pieces joined, reasoning text left out", out == "## 會議重點\n- 串流" + "。" * 30, out)
        _Handler.think_only = True
        try:
            ms._chat(ms.SummaryEndpoint(base, "", "m1", "local", False), "hello")
            err = ""
        except RuntimeError as exc:
            err = str(exc)
        check("model that only thinks → clear message (not 'empty reply')", err == ms.NO_ANSWER_TEXT, err)
        _Handler.think_only = False
        _Handler.stream_gap = 0.1
        flag = {"stop": False}
        threading.Timer(0.35, lambda: flag.__setitem__("stop", True)).start()
        t0 = time.time()
        try:
            ms._chat(ms.SummaryEndpoint(base, "", "m1", "local", False), "hello", lambda: flag["stop"])
            ok = False
        except ms.SummaryCancelled:
            ok = True
        check("cancel takes effect while the model is still writing", ok and time.time() - t0 < 1.5, (ok, time.time() - t0))
        flag["stop"] = False
        s = ms.MeetingSummarizer(ms.SummaryEndpoint(base, "", "m1", "local", False))
        threading.Timer(0.35, lambda: setattr(s, "cancelled", True)).start()
        t0 = time.time()
        try:
            s.summarize(ms.load_entries(write_transcript(_TMP / "teams_transcript_http.jsonl", 3)), "zh-TW")
            ok = False
        except ms.SummaryCancelled:
            ok = True
        check("summarizer cancel reaches a running request (no waiting for the whole reply)", ok and time.time() - t0 < 1.5,
              (ok, time.time() - t0))
        _Handler.stream_mode, _Handler.stream_gap = False, 0.0
    finally:
        srv.shutdown()
    try:
        ms._chat(ms.SummaryEndpoint("http://127.0.0.1:9/v1", "", "m", "x", False), "hello")
        ok = False
    except Exception as exc:
        ok = "未開啟" in str(exc)
    check("local LLM closed → fails fast with a clear message", ok)


def section_ui():
    print("[UI: transcript window button + runner]")
    from PySide6.QtWidgets import QApplication, QPushButton

    from app.summary_dialog import NO_LLM_TEXT, SummaryRunner, cloud_confirm_text
    from app.ui_overlay import TranscriptDrawer

    app = QApplication.instance() or QApplication(sys.argv)
    cfg = AppConfig()
    drawer = TranscriptDrawer(cfg)
    btns = [b.text() for b in drawer.findChildren(QPushButton)]
    check("transcript window has the meeting-summary button", "📝 會後摘要…" in btns, btns)

    def wait(runner, timeout=10):
        end = time.time() + timeout
        while runner.thread is not None and runner.thread.is_alive() and time.time() < end:
            app.processEvents()
            time.sleep(0.02)
        for _ in range(20):
            app.processEvents()

    tr = write_transcript(_TMP / "teams_transcript_ui.jsonl", 5)
    opened, notes = [], []
    kw = dict(pick_file=lambda: tr, notify=lambda t, m, e: notes.append((t, m, e)), open_result=opened.append)

    llm = FakeLLM()
    r = SummaryRunner(drawer, cfg, resolver=lambda c: LOCAL, request=llm, confirm=lambda ep, n: False, **kw)
    started = r.start()
    wait(r)
    check("local: runs without asking, opens the summary file", started and r.result == ms.summary_path(tr) and opened == [r.result], (started, r.result, opened, notes))

    llm = FakeLLM()
    r = SummaryRunner(drawer, cfg, resolver=lambda c: CLOUD, request=llm, confirm=lambda ep, n: False, **kw)
    check("cloud declined → not started, nothing sent", r.start() is False and not llm.prompts)
    check("cloud confirmation names the service, size, and that it is asked every time",
          "OpenAI：gpt-4o-mini" in cloud_confirm_text(CLOUD, 1234) and "1,234" in cloud_confirm_text(CLOUD, 1234)
          and "每次" in cloud_confirm_text(CLOUD, 1234))

    def none(c):
        raise ms.SummaryUnavailable("no_llm")

    notes.clear()
    r = SummaryRunner(drawer, cfg, resolver=none, request=FakeLLM(), **kw)
    check("no LLM → explains how to set one up", r.start() is False and notes and notes[-1][1] == NO_LLM_TEXT, notes)

    notes.clear()
    r = SummaryRunner(drawer, cfg, resolver=lambda c: LOCAL, request=FakeLLM(fail=True), **kw)
    r.start()
    wait(r)
    check("model error → error message shown, no file opened", r.result is None and notes and notes[-1][2] is True
          and "500" in notes[-1][1], notes)

    long_tr = write_transcript(_TMP / "teams_transcript_ui_long.jsonl", 40, long_text=True)
    gate = threading.Event()
    llm = FakeLLM(block=gate)
    notes.clear()
    opened.clear()
    r = SummaryRunner(drawer, cfg, resolver=lambda c: LOCAL, request=llm, pick_file=lambda: long_tr,
                      notify=lambda t, m, e: notes.append((t, m, e)), open_result=opened.append)
    r.start()
    time.sleep(0.2)
    r.cancel()
    gate.set()
    wait(r)
    check("cancel mid-way → stops after the current part, no file, no error", len(llm.prompts) == 1 and r.result is None
          and not notes and not opened, (len(llm.prompts), notes, opened))

    notes.clear()
    r = SummaryRunner(drawer, cfg, resolver=lambda c: LOCAL, request=FakeLLM(), pick_file=lambda: None,
                      notify=lambda t, m, e: notes.append((t, m, e)))
    check("file dialog cancelled → nothing happens", r.start() is False and not notes)
    drawer.close()
    drawer.deleteLater()
    app.processEvents()


def main():
    section_units()
    section_quality()
    section_resolve()
    section_generate_and_privacy()
    section_http()
    section_ui()
    print("ALL_MEETING_SUMMARY_CHECKS_PASSED" if not FAILED else f"SOME_MEETING_SUMMARY_CHECKS_FAILED ({len(FAILED)})")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
