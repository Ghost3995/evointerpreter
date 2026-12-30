"""本機／雲端 LLM 逾時與備援回歸測試（以本機假的慢速 OpenAI 相容服務模擬 LM Studio 卡住）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_llm_fallback.py
- 指定 LM Studio：逾時只退回離線翻譯包，絕不呼叫線上服務（隱私）
- 智慧自動：第一句逾時後改用線上，之後 60 秒內直接走線上，不再每句等逾時
- v3.9.0：本機 LLM 正常時不再每句先試連（create_connection 次數遠少於句數）；base_url 寫 localhost 而服務只開 IPv4
  時不會每句先等 ::1 逾時；服務關掉後下一句仍快速退回離線包
- v3.9.0：LLM 在譯文後自說自話解釋翻譯（真實 LM Studio 輸出）→ 字幕只留譯文；整段都是說明或異常冗長 → 走既有備援
  （指定 LM Studio 退離線包、智慧自動改線上、即時預覽留空、無備援時顯示清理後文字），一般句子裡的「例如／根據」不受影響
（若 127.0.0.1:1234 已被真的 LM Studio 佔用，略過智慧自動段落）
"""
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import quick_exit  # noqa: E402  直接結束行程，不跑 DLL 收尾

from app.config import AppConfig  # noqa: E402
from app.translator import LiveTranslator  # noqa: E402

SLOW_S = 20.0


class SlowLLM(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._json({"data": [{"id": "fake-model", "state": "loaded"}]})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        time.sleep(SLOW_S)
        try:
            self._json({"choices": [{"message": {"content": "太慢了"}}]})
        except OSError:
            pass


class FakeOffline:
    def __init__(self):
        self.calls = 0

    def can_translate(self, *a, **k):
        return True

    class _NoHymt:
        @staticmethod
        def ready():
            return False

    hymt = _NoHymt()

    def hymt_usable(self, *a, **k):
        return False

    def translate(self, text, src, dst, **_kw):
        self.calls += 1
        return f"OFFLINE:{text}", "離線 NMT (test)"


class FastLLM(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # 與 LM Studio 相同保持連線（keep-alive）
    conns = []

    def log_message(self, *a):
        pass

    def setup(self):
        super().setup()
        FastLLM.conns.append(self.connection)

    def _json(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._json({"data": [{"id": "fake-model", "state": "loaded"}]})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._json({"choices": [{"message": {"content": "本機模型譯文"}}]})


# v3.9.0：實測 LM Studio llama-3.2-taiwan-3b-instruct 對 "Thank you very much." 的真實輸出（原樣）
REAL_LEAK = (
    "感謝非常多。 這句話的翻譯是根據您提供的  和  內容，直接翻譯為「繁體中文（台灣）」。 "
    "在實際應用中，我們會將這句話翻譯成更自然流暢的中文，例如：\n\n「感謝你非常多。 」"
)
# 推測的原始回應（<source>/<context> 標籤被 TAG_LEAK_RE 去掉後才變成上面的雙空格）
REAL_LEAK_TAGGED = REAL_LEAK.replace("提供的  和  內容", "提供的 <source> 和 <context> 內容")


class LeakyLLM(FastLLM):
    """本機 LLM 回傳夾帶自說自話說明的譯文（內容由 LeakyLLM.content 指定）。"""

    content = REAL_LEAK
    posts = 0

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        LeakyLLM.posts += 1
        self._json({"choices": [{"message": {"content": LeakyLLM.content}}]})


class NoModelLLM(FastLLM):
    """LM Studio 開著但沒載模型：/models 列出已下載的模型，翻譯回 400 No models loaded（v3.12 錄影時實測）。"""

    posts = 0

    def do_GET(self):
        self._json({"data": [{"id": "hy-mt1.5-1.8b", "state": "not-loaded"}]})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        NoModelLLM.posts += 1
        data = json.dumps({"error": "No models loaded. Please load a model in the developer page or use the `lms load` command."}).encode()
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def no_model_checks() -> bool:
    """v3.13：本機 LLM 回 HTTP 400（沒載模型）要走備援，不可顯示「翻譯失敗」。"""
    import app.translator as T

    ok = True
    print("[v3.13: LM Studio open but no model loaded (HTTP 400)]")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = serve(port, NoModelLLM)
    old = (T.LMSTUDIO_AUTO_URL, T.OLLAMA_AUTO_URL)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    T.LMSTUDIO_AUTO_URL, T.OLLAMA_AUTO_URL = f"http://127.0.0.1:{port}/v1", f"http://127.0.0.1:{dead}/v1"
    try:
        cfg = AppConfig()
        cfg.translator_provider = "auto_best"
        cfg.source_language, cfg.target_language = "en", "zh-TW"
        tr = LiveTranslator(cfg, offline_mgr=FakeOffline())
        calls = []
        tr._translate_online = lambda text, *a, **k: calls.append(text) or f"ONLINE:{text}"
        try:
            o1 = tr.translate("first sentence", detected_lang="en")
        except Exception as exc:  # noqa: BLE001
            o1 = f"RAISED {exc}"
        ok &= check("smart auto: 400 from LM Studio falls back to online (no 'translation failed')", o1 == "ONLINE:first sentence", o1)
        before = NoModelLLM.posts
        o2 = tr.translate("second sentence", detected_lang="en")
        ok &= check("smart auto: next sentence skips the broken local LLM", o2 == "ONLINE:second sentence" and NoModelLLM.posts == before,
                    (o2, NoModelLLM.posts - before))

        cfg3 = AppConfig()
        cfg3.translator_provider = "lm_studio"
        cfg3.translator_base_url = f"http://127.0.0.1:{port}/v1"
        cfg3.translator_model = "hy-mt1.5-1.8b"
        cfg3.source_language, cfg3.target_language = "en", "zh-TW"
        tr3 = LiveTranslator(cfg3, offline_mgr=FakeOffline())
        online3 = []
        tr3._translate_online = lambda *a, **k: online3.append(a) or "ONLINE"
        try:
            o3 = tr3.translate("Hello team", detected_lang="en")
        except Exception as exc:  # noqa: BLE001
            o3 = f"RAISED {exc}"
        # v3.36.1（鐵則 U33）：使用者自己選了 LM Studio → 不替使用者換別的翻譯來源（以前會自己改用離線包）
        ok &= check("explicit LM Studio: 400 -> reported, never switched to another source (U33)",
                    o3.startswith("RAISED LM Studio") and "智慧自動" in o3 and not online3 and "OFFLINE" not in o3, (o3, online3))

        class ReadyHymt(FakeOffline):
            class _Hymt:
                @staticmethod
                def ready():
                    return True

            hymt = _Hymt()

            def hymt_usable(self, *a, **k):
                return True

        tr4 = LiveTranslator(cfg, offline_mgr=ReadyHymt())
        ok &= check("status label shows AI offline translation as soon as it is ready (not 'LM Studio: …')",
                    tr4.current_backend_label() == T.HYMT_LABEL, tr4.current_backend_label())
    finally:
        T.LMSTUDIO_AUTO_URL, T.OLLAMA_AUTO_URL = old
        close_server(srv)
    return ok


def cleaner_checks() -> bool:
    import app.translator as T

    # 舊版只有單參數 _clean_translation、沒有安全網：照樣跑完，以 FAIL 行呈現差異（不因匯入錯誤中斷）
    def _clean_translation(raw, src):
        try:
            return T._clean_translation(raw, src)
        except TypeError:
            return T._clean_translation(raw)

    _llm_output_implausible = getattr(T, "_llm_output_implausible", lambda out, src: "")

    ok = True
    print("[v3.9.0 #T: LLM meta-commentary is stripped from the translation]")
    src = "Thank you very much."
    for label, raw in (("real LM Studio output", REAL_LEAK), ("same with <source>/<context> tags", REAL_LEAK_TAGGED)):
        out = _clean_translation(raw, src)
        ok &= check(f"{label} -> just the translation", out == "感謝非常多。", out)
        ok &= check(f"{label} -> passes the safety net", _llm_output_implausible(out, src) == "", _llm_output_implausible(out, src))
    leaks = [
        ("我們明天開會。\nHere is the translation of your sentence in Traditional Chinese.", "我們明天開會。"),
        ("會議延到下週。 （註：此句依原文直接翻譯。）", "會議延到下週。"),
        ("價格會調漲。 以下是這句話的翻譯說明：價格指的是報價。", "價格會調漲。"),
        ("請準時出席。 翻譯如下：請準時出席。", "請準時出席。"),
        ("好的，我們再確認。 這段文字的譯法偏口語。", "好的，我們再確認。"),
    ]
    for raw, want in leaks:
        out = _clean_translation(raw, "source text here")
        ok &= check(f"strip tail: {want}", out == want, out)
    keep = [
        ("We have many options, for example apples and bananas.", "我們有很多選擇，例如蘋果和香蕉。"),
        ("Based on the data you provided, we will update the report next week. For example: price and lead time.",
         "根據您提供的資料，我們會在下週更新報告。 例如：價格和交期。"),
        ("Based on the content you provided, we will adjust the plan.", "我們先開會。 根據您提供的內容，我們會調整計畫。"),
        ("In practice, this feature works well.", "我們先測試。 在實際應用中，這個功能很好用。"),
        ("This sentence's translation is wrong.", "這句話的翻譯是錯的。"),
        ("The translation above is wrong, please fix it.", "上面的翻譯是錯的，請修正。 這句話的翻譯也要改。"),
        ("Let's meet. Note: the original file is in the shared folder.", "我們開會。 注意：原文件在共用資料夾。"),
        ("We need a more natural way to say it.", "我們先討論。 我們需要更自然的說法。"),
    ]
    for s, t in keep:
        out = _clean_translation(t, s)
        ok &= check(f"keep intact: {t[:16]}", out == t, out)
        ok &= check(f"not rejected: {t[:16]}", _llm_output_implausible(out, s) == "", _llm_output_implausible(out, s))
    ok &= check("first sentence itself is commentary -> rejected",
                _llm_output_implausible(_clean_translation("這句話的翻譯是：感謝。", src), src) != "")
    # v3.14：沒有顯卡的評測裡，AI 離線翻譯還沒好、改用 LM Studio 的 llama-3.2-taiwan-3b 時實際收到的輸出
    for raw, want, label in (
        ("<translated>\n早上好大家，希望你們週末過得愉快。 </translated>", "早上好大家，希望你們週末過得愉快。", "<translated> wrapper"),
        ("翻譯後的內容如下：\nGood morning everyone, thank you all for coming.", "Good morning everyone, thank you all for coming.", "翻譯後的內容如下 preamble"),
        ("翻譯結果如下：我們明天開會。", "我們明天開會。", "翻譯結果如下 preamble"),
        ("<result>我們明天開會。</result>", "我們明天開會。", "<result> wrapper"),
    ):
        out = _clean_translation(raw, "source text here")
        ok &= check(f"v3.14 {label} -> just the translation", out == want, out)
    for raw in ("<translated>", "翻譯後的內容如下："):
        out = _clean_translation(raw, "And I hope you all had a great weekend.")
        ok &= check(f"v3.14 only a wrapper/preamble ({raw}) -> empty or rejected",
                    not out or _llm_output_implausible(out, "And I hope you all had a great weekend.") != "", out)
    out = _clean_translation("Here's the translation: 我們明天開會。", "We meet tomorrow.")
    ok &= check("leading \"Here's the translation:\" is dropped", out == "我們明天開會。", out)
    out = _clean_translation("We meet tomorrow. Here's the translation: 我們明天開會。", "We meet tomorrow.")
    ok &= check("source echo before commentary is not kept as the subtitle -> rejected",
                out != "We meet tomorrow." and _llm_output_implausible(out, "We meet tomorrow.") != "", out)
    ok &= check("Japanese/Korean source about translation -> not rejected",
                _llm_output_implausible("The translation is wrong.", "この翻訳は間違っています") == ""
                and _llm_output_implausible("The translation is wrong.", "이 번역은 틀렸어요") == "")
    ok &= check("implausibly long output -> rejected", _llm_output_implausible("感謝" * 30, "Thanks.") != "")
    ok &= check("long source, proportionate output -> kept", _llm_output_implausible("好" * 60, "x" * 20) == "")
    reason = _llm_output_implausible("這句話的翻譯是：感謝。", src)
    ok &= check("rejection reason carries no speech text (safe for translator.log)", "感謝" not in reason and "Thank" not in reason, reason)
    return ok


def leaky_server_checks() -> bool:
    ok = True
    print("[v3.9.0 #T: fake local LLM returns commentary -> clean subtitle or fallback]")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = serve(port, LeakyLLM)
    cfg = AppConfig()
    cfg.translator_provider = "lm_studio"
    cfg.translator_base_url = f"http://127.0.0.1:{port}/v1"
    cfg.translator_model = "fake-model"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    off = FakeOffline()
    tr = LiveTranslator(cfg, offline_mgr=off)
    online_calls = []
    tr._translate_online = lambda *a, **k: online_calls.append(a) or "ONLINE"

    LeakyLLM.content = REAL_LEAK_TAGGED
    out = tr.translate("Thank you very much.", detected_lang="en")
    ok &= check("real leaky LM Studio reply -> subtitle shows only the translation", out == "感謝非常多。", out)

    LeakyLLM.content = "這句話的翻譯是根據您提供的內容，直接翻譯為「繁體中文（台灣）」：感謝。"
    out = tr.translate("Thanks.", detected_lang="en")
    # v3.36.1（鐵則 U33）：選了 LM Studio 就用它的回答（清理過的），不自己換成離線包
    ok &= check("reply that is all commentary -> explicit LM Studio keeps its own (cleaned) reply, no other source (U33)",
                not out.startswith("OFFLINE:") and "感謝" in out, out)
    LeakyLLM.content = "好的，" + "我會用最自然的方式說明每一個詞的意思與用法，" * 6
    out = tr.translate("OK.", detected_lang="en")
    ok &= check("implausibly long reply -> still LM Studio's own reply, no other source (U33)", not out.startswith("OFFLINE:") and bool(out), out)
    ok &= check("explicit LM Studio never sends text online", not online_calls, online_calls)
    ok &= check("local service stays cached as up (not re-probed after rejected output)", bool(tr._local_up), tr._local_up)

    print("[v3.9.0 #T: smart auto + leaky LLM -> online service]")
    cfg2 = AppConfig()
    cfg2.translator_provider = "auto_best"
    cfg2.source_language, cfg2.target_language = "en", "zh-TW"
    tr2 = LiveTranslator(cfg2, offline_mgr=FakeOffline())
    base = f"http://127.0.0.1:{port}/v1"
    tr2._resolve_endpoint = lambda c: ("openai_compat", base, "", "fake-model")
    calls = []
    tr2._translate_online = lambda text, *a, **k: calls.append(text) or f"ONLINE:{text}"
    LeakyLLM.content = "這句話的翻譯是根據您提供的內容，直接翻譯為「繁體中文（台灣）」：感謝。"
    out = tr2.translate("Thanks a lot.", detected_lang="en")
    ok &= check("smart auto: rejected LLM reply -> online translation", out == "ONLINE:Thanks a lot.", out)
    ok &= check("smart auto: no 60 s LLM skip for a bad reply (service is fine)", tr2._llm_skip_until == 0 or tr2._llm_skip_until < time.monotonic(), tr2._llm_skip_until)
    out = tr2.translate("Short.", detected_lang="en", is_interim=True)
    ok &= check("interim preview with rejected reply -> empty (no commentary shown)", out == "", out)

    print("[v3.9.0 #T: no fallback available -> cleaned text, not a failure]")
    cfg3 = AppConfig()
    cfg3.translator_provider = "lm_studio"
    cfg3.translator_base_url = base
    cfg3.translator_model = "fake-model"
    cfg3.source_language, cfg3.target_language = "en", "zh-TW"

    class NoOffline(FakeOffline):
        def can_translate(self, *a, **k):
            return False

    tr3 = LiveTranslator(cfg3, offline_mgr=NoOffline())
    out = tr3.translate("Thanks.", detected_lang="en")
    ok &= check("no offline pack -> shows cleaned text instead of raising", isinstance(out, str) and out and "（翻譯失敗" not in out, out)
    srv.shutdown()
    return ok


def close_server(srv):
    """模擬 LM Studio 關閉：停止接受新連線，並切斷已建立的保持連線。"""
    srv.shutdown()
    srv.server_close()
    for c in FastLLM.conns:
        try:
            c.shutdown(socket.SHUT_RDWR)
            c.close()
        except OSError:
            pass
    FastLLM.conns.clear()


def serve(port, handler=SlowLLM):
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


def main() -> int:
    ok = True
    ok &= cleaner_checks()
    ok &= leaky_server_checks()
    ok &= no_model_checks()
    print("[explicit LM Studio: private fallback]")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = serve(port)
    cfg = AppConfig()
    cfg.translator_provider = "lm_studio"
    cfg.translator_base_url = f"http://127.0.0.1:{port}/v1"
    cfg.translator_model = "fake-model"
    cfg.llm_timeout_s = 2.0
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    off = FakeOffline()
    tr = LiveTranslator(cfg, offline_mgr=off)
    online_calls = []
    tr._translate_online = lambda *a, **k: online_calls.append(a) or "ONLINE"
    t0 = time.monotonic()
    try:
        out = tr.translate("Hello team", detected_lang="en")
    except Exception as exc:  # noqa: BLE001
        out = f"RAISED {exc}"
    dt = time.monotonic() - t0
    ok &= check(f"times out after ~llm_timeout_s ({dt:.1f}s, was up to 45s)", dt < 4.0, dt)
    # v3.36.1（鐵則 U33）：選了 LM Studio 逾時 → 說清楚，不自己換成離線包（以前會）
    ok &= check("explicit LM Studio timed out -> reported with what to do, no other source (U33)",
                out.startswith("RAISED LM Studio") and "智慧自動" in out, out)
    ok &= check("never sends text to online services", not online_calls, online_calls)
    srv.shutdown()

    print("[v3.9.0 #1: healthy local LLM is not probed before every sentence]")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = serve(port, FastLLM)
    cfg = AppConfig()
    cfg.translator_provider = "lm_studio"
    cfg.translator_base_url = f"http://localhost:{port}/v1"  # 服務只開 IPv4，Windows 解析 localhost 先給 ::1
    cfg.translator_model = "fake-model"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    off = FakeOffline()
    tr = LiveTranslator(cfg, offline_mgr=off)
    tr.translate("warm up", detected_lang="en")
    n = 6
    orig_cc = socket.create_connection
    cc_calls = []

    def counting_cc(address, *a, **k):
        cc_calls.append(address)
        return orig_cc(address, *a, **k)

    socket.create_connection = counting_cc
    try:
        t0 = time.monotonic()
        outs = [tr.translate(f"sentence {i}", detected_lang="en") for i in range(n)]
        dt = time.monotonic() - t0
    finally:
        socket.create_connection = orig_cc
    ok &= check("healthy local LLM translates every sentence", all(o == "本機模型譯文" for o in outs), outs)
    ok &= check(f"{n} sentences open far fewer than {n} connections/probes ({len(cc_calls)})", len(cc_calls) <= 2, cc_calls)
    ok &= check(f"localhost + IPv4-only server: {n} sentences fast ({dt:.2f}s, no ::1 wait)", dt < 0.3 * n / 2, dt)
    close_server(srv)
    def quick(text):
        t0 = time.monotonic()
        try:
            res = tr.translate(text, detected_lang="en")
        except Exception as exc:  # noqa: BLE001
            res = f"RAISED {exc}"
        return res, time.monotonic() - t0

    # v3.36.1（鐵則 U33）：關掉之後很快知道（不等逾時），說清楚，不自己換成離線包
    out, dt = quick("right after LM Studio closed")
    ok &= check(f"closed right after a recent success -> reported quickly, no other source ({dt:.2f}s <= 0.8)",
                out.startswith("RAISED LM Studio") and dt <= 0.8, (out, dt))
    out, dt = quick("next sentence")
    ok &= check(f"... and the next sentence too ({dt:.2f}s)", out.startswith("RAISED LM Studio") and dt <= 0.8, (out, dt))

    print("[smart auto: skip slow LLM]")
    if not port_free(1234):
        print("  SKIP  127.0.0.1:1234 is in use (real LM Studio running)")
    else:
        srv = serve(1234)
        cfg2 = AppConfig()
        cfg2.translator_provider = "auto_best"
        cfg2.llm_timeout_s = 2.0
        cfg2.source_language, cfg2.target_language = "en", "zh-TW"
        tr2 = LiveTranslator(cfg2, offline_mgr=FakeOffline())
        calls = []
        tr2._translate_online = lambda text, *a, **k: calls.append(text) or f"ONLINE:{text}"
        t0 = time.monotonic()
        o1 = tr2.translate("first sentence", detected_lang="en")
        d1 = time.monotonic() - t0
        t0 = time.monotonic()
        o2 = tr2.translate("second sentence", detected_lang="en")
        d2 = time.monotonic() - t0
        ok &= check(f"first sentence: LLM timeout then online ({d1:.1f}s)", o1 == "ONLINE:first sentence" and d1 < 4.5, (o1, d1))
        ok &= check(f"next sentence goes straight to online ({d2:.2f}s)", o2 == "ONLINE:second sentence" and d2 < 1.0, (o2, d2))
        srv.shutdown()

    print("ALL_LLM_FALLBACK_CHECKS_PASSED" if ok else "LLM_FALLBACK_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    quick_exit.end_process(rc)  # 慢速假服務的處理執行緒仍在 sleep，直接結束行程（先 flush 輸出）
