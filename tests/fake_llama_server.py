"""測試用假 llama-server（test_local_mt.py 以 HymtEngine.cmd_override 取代真的 llama-server.exe）。

行為由環境變數控制：
  FAKE_LLAMA_MODE   ok（預設）| crash_start | never_ready | oom_gpu | cuda_crash | echo | empty
  FAKE_LLAMA_DELAY  每次回應前等待秒數（預設 0）
  FAKE_LLAMA_START_DELAY  啟動（載入模型）要幾秒才開始服務（預設 0；真的顯示卡版約 2～3 秒）
  FAKE_LLAMA_DIE_AFTER  回應 N 次後行程直接結束（模擬執行中當掉）
  FAKE_LLAMA_ARGV   把收到的命令列參數寫到這個 JSON 檔
回應內容固定為簡體「这个结果：<原文>」，讓測試確認繁體轉換。
"""
from __future__ import annotations

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _arg(name: str, default: str = "") -> str:
    argv = sys.argv[1:]
    return argv[argv.index(name) + 1] if name in argv else default


def main() -> None:
    mode = os.environ.get("FAKE_LLAMA_MODE", "ok")
    delay = float(os.environ.get("FAKE_LLAMA_DELAY", "0") or 0)
    die_after = int(os.environ.get("FAKE_LLAMA_DIE_AFTER", "0") or 0)
    if os.environ.get("FAKE_LLAMA_ARGV"):
        with open(os.environ["FAKE_LLAMA_ARGV"], "w", encoding="utf-8") as f:
            json.dump(sys.argv[1:], f)
    print("load_backend: fake", flush=True)
    if mode == "crash_start":
        print("llama_model_load: error loading model: failed to load model", flush=True)
        sys.exit(1)
    if mode == "oom_gpu" and _arg("-ngl") != "0":
        print("ggml_backend_cuda_buffer_type_alloc_buffer: out of memory", flush=True)
        sys.exit(1)
    if mode == "cuda_crash" and os.environ.get("CUDA_VISIBLE_DEVICES") != "-1":
        # v3.16：驅動出狀況時 CUDA 版在載入模型途中直接當掉（不論 -ngl），沒有錯誤訊息
        for i in range(8):
            print(f"0.00.24{i}.000 I srv  load_model: loading model step {i} " + "x" * 80, flush=True)
        os._exit(-1073741819)  # 0xC0000005
    if mode == "never_ready":
        time.sleep(3600)
    start_delay = float(os.environ.get("FAKE_LLAMA_START_DELAY", "0") or 0)
    if start_delay:
        time.sleep(start_delay)
    host, port, key = _arg("--host"), int(_arg("--port")), _arg("--api-key")
    served = [0]
    chunk_delay = float(os.environ.get("FAKE_LLAMA_CHUNK_DELAY", "0.02") or 0)
    events = os.environ.get("FAKE_LLAMA_EVENTS", "")

    def note(line: str) -> None:
        if events:
            with open(events, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # noqa: D401 - 靜音
            pass

        def do_POST(self):
            if self.headers.get("Authorization") != f"Bearer {key}":
                self.send_response(401)
                self.end_headers()
                return
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            prompt = body["messages"][-1]["content"]
            src = prompt.split("\n\n", 1)[-1]
            if delay:
                time.sleep(delay)
            out = {"echo": src, "empty": ""}.get(mode, f"这个结果：{src}")
            if body.get("stream"):
                # v3.32：逐塊回應（SSE）。每塊之間停 FAKE_LLAMA_CHUNK_DELAY 秒；對方中途斷線就記一筆（FAKE_LLAMA_EVENTS）。
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                sent = 0
                try:
                    for i in range(0, len(out), 2):
                        chunk = json.dumps({"choices": [{"delta": {"content": out[i:i + 2]}}]})
                        self.wfile.write(f"data: {chunk}\n\n".encode())
                        self.wfile.flush()
                        sent += 1
                        time.sleep(chunk_delay)
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    note(f"stream_done {sent}")
                except OSError:
                    note(f"disconnect {sent}")
                served[0] += 1
                return
            data = json.dumps({"choices": [{"message": {"content": out}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()
            served[0] += 1
            if die_after and served[0] >= die_after:
                os._exit(3)

    srv = ThreadingHTTPServer((host, port), H)
    print(f"main: server is listening on http://{host}:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
