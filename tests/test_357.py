"""v3.57 測試：LM Studio／Ollama 翻定稿時也一邊產生一邊顯示（藍圖 3.57；3.33 起只有 AI 離線翻譯會這樣）。

規則（跟 3.33 一樣）：只在沒有 NVIDIA 的電腦（量過：模型在 NVIDIA 上快不到 0.3 秒門檻，在 CPU 上過）、只給定稿、只給本機 LLM（127.0.0.1）、這句沒用到詞彙表、有人要（partial_sink）；半成品只是顯示用：
清理過（前言、標籤）、最後一個字先不給、目標繁中轉繁體；整句的清理與檢查翻完照舊做，所以定稿文字跟不串流一字不差（U34）。
逾時照整句算（不是兩段之間）；伺服器不支援串流、回錯誤、輸出被拒，都跟以前一樣處理（U33：使用者選的 LM Studio 不換別的翻譯）。

全部用假的 LM Studio（本機 HTTP，SSE 一段一段送），不連這台真的 LM Studio。鎖螢幕可跑。
舊版（3.56）沒有：A 就失敗。執行：.\\.venv\\Scripts\\python.exe tests\\test_357.py
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import offline_nmt  # noqa: E402
from app import translator as trmod  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.translator import LiveTranslator  # noqa: E402

OK = True
REPLY = "我們下週會把新的攝影機出貨，請在星期五之前檢查韌體。"
SRC = "We will ship the new camera next week, please check the firmware before Friday."


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:400]) if not cond else ''}", flush=True)


class Fake(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    mode = "sse"  # sse / json / err400 / slow / preface
    reply = REPLY
    gap = 0.03
    bodies: list = []

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._json({"data": [{"id": "fake-model", "state": "loaded"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        Fake.bodies.append(body)
        reply = Fake.reply
        if Fake.mode == "err400":
            return self._json({"error": "No models loaded"}, 400)
        if not body.get("stream") or Fake.mode == "json":
            return self._json({"choices": [{"message": {"content": reply}}]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def send(s: str):
            b = s.encode()
            self.wfile.write(f"{len(b):x}\r\n".encode() + b + b"\r\n")
            self.wfile.flush()

        try:
            pieces = [reply[i:i + 3] for i in range(0, len(reply), 3)]
            for p in pieces:
                send("data: " + json.dumps({"choices": [{"delta": {"content": p}}]}, ensure_ascii=False) + "\n\n")
                time.sleep(Fake.gap)
            send("data: [DONE]\n\n")
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass


def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    srv.handle_error = lambda *a: None  # 用戶端提早斷線（逾時測試）不印堆疊
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def make(url, provider="lm_studio", **kw):
    cfg = AppConfig()
    cfg.translator_provider = provider
    cfg.translator_base_url = url
    cfg.translator_model = "fake-model"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.glossary = {}
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg, LiveTranslator(cfg)


def run(tr, text=SRC, sink=True, **kw):
    got: list = []
    Fake.bodies.clear()
    if sink:
        with tr.partial_sink(got.append):
            out = tr.translate(text, detected_lang="en", **kw)
    else:
        out = tr.translate(text, detected_lang="en", **kw)
    return out, got


def section_a(url):
    print("[A] 定稿一邊產生一邊交出半成品；定稿文字一字不差")
    Fake.mode, Fake.reply = "sse", REPLY
    _cfg, tr = make(url)
    plain, _ = run(tr, sink=False)
    check("不串流時照舊（stream=false）", plain == REPLY and Fake.bodies and Fake.bodies[-1].get("stream") is False, (plain, Fake.bodies[-1:]))
    out, got = run(tr)
    check("有人要半成品 → 用串流要譯文", Fake.bodies and Fake.bodies[-1].get("stream") is True, Fake.bodies[-1:])
    check(f"收到 {len(got)} 次半成品，越來越長", len(got) >= 5 and all(len(a) < len(b) for a, b in zip(got, got[1:])), got)
    check("半成品都是定稿的開頭、最後一個字先不給", got and all(REPLY.startswith(g) for g in got) and got[-1] != REPLY, got[-3:])
    check("定稿文字跟不串流一字不差（U34）", out == plain, (out, plain))
    run(make(url)[1])
    streamed = {k: v for k, v in Fake.bodies[-1].items() if k != "stream"}
    run(make(url)[1], sink=False)  # 新的翻譯器：前文一樣
    check("請求的其他欄位沒變（只差 stream）", streamed == {k: v for k, v in Fake.bodies[-1].items() if k != "stream"})
    Fake.reply = "Translation: 我們下週出貨。"
    out2, got2 = run(tr, "We ship next week.")
    check("前言在半成品裡也不出現", all("Translation" not in g for g in got2) and "Translation" not in out2, (got2, out2))
    Fake.reply = REPLY
    _c, tr2 = make(url, target_language="zh-TW")
    Fake.reply = "我们下周会把新的摄影机出货，请检查固件。"
    out3, got3 = run(tr2)
    check("目標繁中：半成品也是繁體", got3 and all("们" not in g and "货" not in g for g in got3), got3[-2:])
    Fake.reply = REPLY


def section_b(url):
    print("[B] 不串流的情況")
    Fake.mode = "sse"
    _cfg, tr = make(url)
    _o, got = run(tr, is_interim=True)
    check("預翻譯不串流", not got and Fake.bodies and Fake.bodies[-1].get("stream") is False)
    _cfg, trg = make(url, glossary={"firmware": "韌體"})
    _o, got = run(trg)
    check("這句用到詞彙表 → 不串流", not got and Fake.bodies[-1].get("stream") is False)
    offline_nmt._HAS_NVIDIA = True
    try:
        _o, got = run(tr)
        check("有 NVIDIA 的電腦 → 不串流（量過沒過門檻）", not got and Fake.bodies[-1].get("stream") is False)
    finally:
        offline_nmt._HAS_NVIDIA = False
    trmod.LLM_STREAM_FINALS = False
    try:
        _o, got = run(tr)
        check("LLM_STREAM_FINALS 關（3.56 的做法）→ 不串流", not got and Fake.bodies[-1].get("stream") is False)
    finally:
        trmod.LLM_STREAM_FINALS = True
    real = trmod._is_loopback_url
    trmod._is_loopback_url = lambda u: False
    try:
        _cfg, trc = make(url, translator_api_key="k")
        _o, got = run(trc)
        check("雲端 API（不是本機）→ 不串流", not got and Fake.bodies and Fake.bodies[-1].get("stream") is False)
    finally:
        trmod._is_loopback_url = real


def section_c(url):
    print("[C] 出錯時跟以前一樣")
    _cfg, tr = make(url, llm_timeout_s=3.0)
    Fake.mode, Fake.gap = "sse", 0.25  # 一段一段都在時間內，但整句超過 3 秒
    Fake.reply = REPLY * 2
    t0 = time.monotonic()
    try:
        run(tr)
        check("整句超過逾時 → 當逾時", False)
    except RuntimeError as exc:
        took = time.monotonic() - t0
        check(f"整句超過逾時 → 當逾時（{took:.1f} 秒），LM Studio 模式說明不換別的翻譯（U33）", "沒有在時間內回應" in str(exc) and took < 4.5, exc)
    Fake.gap, Fake.reply = 0.03, REPLY
    Fake.mode = "json"
    out, got = run(tr)
    check("伺服器不支援串流、回整段 JSON → 照收", out == REPLY, out)
    Fake.mode = "err400"
    try:
        run(tr)
        check("HTTP 400（沒載模型）→ 跟以前一樣說連不上或不能用", False)
    except RuntimeError as exc:
        check("HTTP 400（沒載模型）→ 跟以前一樣說連不上或不能用", "連不上或不能用" in str(exc), exc)
    Fake.mode = "sse"
    Fake.reply = "<source>We will ship</source>"
    _cfg, tra = make(url, translator_provider="auto_best")
    tra._resolve_endpoint = lambda c: ("lm_studio", url, "", "fake-model")
    try:
        out, got = run(tra)
        check("輸出被拒 → 整句檢查照舊（不把被拒的半成品當定稿）", out != "<source>We will ship</source>" and "source" not in out, out)
    except Exception as exc:  # noqa: BLE001
        check("輸出被拒 → 整句檢查照舊", "source" not in str(exc), exc)
    Fake.reply = REPLY


def main() -> int:
    offline_nmt._HAS_NVIDIA = False  # 這台有 NVIDIA；串流的情況當成沒有 NVIDIA 的筆電
    srv = server()
    url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    try:
        section_a(url)
        section_b(url)
        section_c(url)
    finally:
        srv.shutdown()
    print("ALL_V357_PASSED" if OK else "SOME_V357_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
