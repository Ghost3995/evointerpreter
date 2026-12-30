"""共用工具：真實管線＋合成語音＋假的雲端服務（真的 HTTP，在本機 127.0.0.1），
量「切換／自動切換的時候，使用者會不會覺得停下來」（鐵則 U32）。

- FakeStt：OpenAI 相容的語音辨識端點（/audio/transcriptions）。可以設每分鐘上限（超過回 429，跟 Groq 免費額度一樣）、
  整個壞掉（401／500／不回應／直接斷線）。真的把收到的聲音拿去辨識（另一個小的本機 Whisper），所以回來的是真的字。
- FakeLlm：OpenAI 相容的翻譯端點（/chat/completions、/models），LM Studio／Ollama 用。
- run_stream：把聲音照實際速度餵進 TranslationPipeline，中途照時間表做動作（改設定、弄壞服務），
  記下每一筆字幕更新與每一個狀態訊號。
- summarize：每一句有沒有定稿、講完到定稿幾秒、有沒有卡在未完成、中途有沒有出現「停止／準備中」。

不是測試本身（沒有 check），由 tests\\test_3361.py 使用。
"""
from __future__ import annotations

import io
import json
import re
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, List, Optional

import numpy as np

SR = 16000


# ------------------------------------------------------------------ 假的雲端服務
class _Quiet(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # 不要把每個請求印出來
        return

    def _send(self, status: int, obj, headers: Optional[dict] = None) -> None:
        body = json.dumps(obj).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, str(v))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass


class FakeStt:
    """假的雲端語音辨識。mode：'ok'、'status:429'、'status:401'、'status:500'、'hang'（收了不回）、'close'（直接斷線）。
    rpm：每分鐘最多幾次，超過回 429 並帶 retry-after；None＝不限。
    bucket=True：額度是一點一點補回來的（一開始有 rpm 次，之後每 60/rpm 秒補一次，實際的雲端服務多半這樣）；
    False：滑動 60 秒視窗（用完要等最早那次滿 60 秒）。"""

    def __init__(self, transcribe: Callable[[np.ndarray], str], rpm: Optional[int] = None, latency_s: float = 0.0,
                 bucket: bool = False) -> None:
        self.transcribe = transcribe
        self.rpm = rpm
        self.bucket = bucket
        self._tokens = float(rpm or 0)
        self._tok_t = time.time()
        self.latency_s = latency_s
        self.mode = "ok"
        self.strict_words = False  # v3.37：True＝不認得「每個詞的時間」這個參數（回 400），像有些 OpenAI 相容的服務
        self.word_asks = 0  # 收到幾次要詞時間的請求
        self.strict_prompt = False  # v3.38：True＝不認得 prompt 欄位（回 400）
        self.prompts: List[Optional[str]] = []  # v3.38：每一次請求帶的 prompt（沒帶＝None）
        self.calls: List[tuple] = []  # (time, status, audio_seconds)
        self._lock = threading.Lock()
        self._asr_lock = threading.Lock()
        rig = self

        class H(_Quiet):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(n) if n else b""
                now = time.time()
                mode = rig.mode
                wants_words = b'name="timestamp_granularities[]"' in body and b"\r\n\r\nword\r\n" in body
                if wants_words:
                    with rig._lock:
                        rig.word_asks += 1
                    if rig.strict_words:
                        self._send(400, {"error": {"message": "unknown parameter timestamp_granularities", "type": "invalid_request_error"}})
                        return
                pm = re.search(rb'name="prompt"\r\n\r\n(.*?)\r\n--', body, re.S)
                prompt = pm.group(1).decode("utf-8") if pm else None
                with rig._lock:
                    rig.prompts.append(prompt)
                if prompt is not None and rig.strict_prompt:
                    self._send(400, {"error": {"message": "unknown parameter prompt", "type": "invalid_request_error"}})
                    return
                audio = rig._audio_of(body)
                dur = round(len(audio) / SR, 2)
                if mode == "hang":
                    rig._note(now, 0, dur)
                    time.sleep(60)
                    return
                if mode == "close":
                    rig._note(now, 0, dur)
                    self.close_connection = True
                    try:
                        self.connection.shutdown(2)
                    except OSError:
                        pass
                    return
                if mode.startswith("status:"):
                    code = int(mode.split(":")[1])
                    rig._note(now, code, dur)
                    self._send(code, {"error": {"message": f"fake error {code}", "type": "fake"}}, {"retry-after": "2"} if code == 429 else None)
                    return
                with rig._lock:
                    if rig.rpm is not None and rig.bucket:
                        rig._tokens = min(float(rig.rpm), rig._tokens + (now - rig._tok_t) * rig.rpm / 60.0)
                        rig._tok_t = now
                        limited = rig._tokens < 1.0
                        retry = max(1, int((1.0 - rig._tokens) * 60.0 / rig.rpm) + 1) if limited else 1
                        if not limited:
                            rig._tokens -= 1.0
                    else:
                        recent = [c for c in rig.calls if c[1] == 200 and now - c[0] < 60.0]
                        limited = rig.rpm is not None and len(recent) >= rig.rpm
                        retry = max(1, int(60 - (now - recent[0][0])) + 1) if limited and recent else 1
                if limited:
                    rig._note(now, 429, dur)
                    self._send(429, {"error": {"message": "Rate limit reached for model in organization on requests per minute (RPM)",
                                               "type": "requests", "code": "rate_limit_exceeded"}}, {"retry-after": retry})
                    return
                rig._note(now, 200, dur)
                if rig.latency_s:
                    time.sleep(rig.latency_s)
                with rig._asr_lock:
                    text = rig.transcribe(audio, words=True) if wants_words and getattr(rig.transcribe, "words", False) else rig.transcribe(audio)
                # 辨識函式可以直接回整份 verbose_json（帶每一段的 no_speech_prob／avg_logprob，跟真的服務一樣）
                self._send(200, text if isinstance(text, dict) else {"text": text, "language": "english"})

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self._srv.daemon_threads = True
        self.base_url = f"http://127.0.0.1:{self._srv.server_address[1]}/v1"
        threading.Thread(target=self._srv.serve_forever, name="FakeStt", daemon=True).start()

    def _note(self, t: float, status: int, dur: float) -> None:
        with self._lock:
            self.calls.append((t, status, dur))

    @staticmethod
    def _audio_of(body: bytes) -> np.ndarray:
        i = body.find(b"RIFF")
        if i < 0:
            return np.zeros(0, np.float32)
        try:
            with wave.open(io.BytesIO(body[i:]), "rb") as w:
                return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        except Exception:  # noqa: BLE001
            return np.zeros(0, np.float32)

    def count(self, status: Optional[int] = None, since: float = 0.0) -> int:
        with self._lock:
            return sum(1 for c in self.calls if c[0] >= since and (status is None or c[1] == status))

    def max_per_minute(self) -> int:
        """任何 60 秒內最多送了幾次請求（不管成功失敗）。"""
        with self._lock:
            ts = sorted(c[0] for c in self.calls)
        best, j = 0, 0
        for i, t in enumerate(ts):
            while t - ts[j] >= 60.0:
                j += 1
            best = max(best, i - j + 1)
        return best

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


class FakeLlm:
    """假的本機 LLM（LM Studio／Ollama 的 OpenAI 相容介面）。mode：'ok'、'status:500'、'hang'、'down'（關掉連接埠）。"""

    def __init__(self, tag: str = "LLM", latency_s: float = 0.05) -> None:
        self.tag = tag
        self.latency_s = latency_s
        self.mode = "ok"
        self.calls: List[tuple] = []
        rig = self

        class H(_Quiet):
            def _drop(self):
                self.close_connection = True
                try:
                    self.connection.shutdown(2)
                except OSError:
                    pass

            def do_GET(self):
                if rig.mode == "down":
                    return self._drop()
                if rig.mode != "ok":
                    self._send(500, {"error": "fake"})
                    return
                self._send(200, {"object": "list", "data": [{"id": "fake-model", "object": "model"}]})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(n) if n else b"{}"
                rig.calls.append((time.time(), rig.mode))
                if rig.mode == "down":
                    return self._drop()
                if rig.mode == "hang":
                    time.sleep(60)
                    return
                if rig.mode.startswith("status:"):
                    self._send(int(rig.mode.split(":")[1]), {"error": {"message": "fake"}})
                    return
                try:
                    msgs = json.loads(body.decode("utf-8")).get("messages", [])
                    src = (msgs[-1].get("content") or "") if msgs else ""
                except Exception:  # noqa: BLE001
                    src = ""
                time.sleep(rig.latency_s)
                self._send(200, {"choices": [{"index": 0, "message": {"role": "assistant", "content": rig.reply(src)}, "finish_reason": "stop"}]})

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self._srv.daemon_threads = True
        self.port = self._srv.server_address[1]
        self.marker = f"【{tag}】"
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        threading.Thread(target=self._srv.serve_forever, name="FakeLlm", daemon=True).start()

    def reply(self, src: str) -> str:
        """看起來像譯文的回答（長度跟原文成比例，不會被「不像譯文」的檢查擋掉），開頭帶這個服務的記號。"""
        return self.marker + filler(src)

    def down(self) -> None:
        """使用者把這個程式關掉：不再接新的連線，已經連著的連線（HTTP keep-alive）也馬上斷。"""
        self.mode = "down"
        self.close()

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


_FILL = "今天的會議先看進度再決定下一步由誰負責然後請大家把最新的數字整理好寄出來星期五以前要完成測試"


def filler(src: str) -> str:
    """看起來像譯文的中文（長度跟原文成比例、沒有重複的詞，不會被「不像譯文」或「重複迴圈」的檢查改掉）。"""
    return _FILL[: max(6, min(len(_FILL), len(src.split()) * 2))] + "。"


ONLINE_MARK = "【線上】"
HYMT_MARK = "這個結果"  # tests\\fake_llama_server.py 固定回「这个结果：<原文>」，目標繁中時轉成繁體


class FakeOnline:
    """假的免費線上翻譯：換掉 LiveTranslator 三個線上服務的呼叫。mode：'ok'、'fail'（馬上連不上）、'hang'（等到逾時才失敗）、
    'quota'（HTTP 429）。calls：[(時間, 服務, 結果)]。"""

    NAMES = ("_call_google_gtx", "_call_google_clients5", "_call_mymemory")

    def __init__(self, latency_s: float = 0.08, hang_s: float = 5.0) -> None:
        from app import translator as T

        self.mode = "ok"
        self.latency_s = latency_s
        self.hang_s = hang_s
        self.calls: List[tuple] = []
        self._T = T
        self._old = {n: getattr(T.LiveTranslator, n) for n in self.NAMES}
        rig = self

        def make(name):
            def call(self_tr, text, src_lang, dst_lang):
                mode = rig.mode
                rig.calls.append((time.time(), name, mode))
                if mode == "fail":
                    raise ConnectionError("fake: network unreachable")
                if mode == "quota":
                    raise RuntimeError("Google 錯誤 (429)")
                if mode == "hang":
                    time.sleep(min(rig.hang_s, getattr(self_tr, "_online_read_timeout", lambda: rig.hang_s)()))  # 等到程式自己的逾時
                    raise TimeoutError("fake: timed out")
                time.sleep(rig.latency_s)
                self_tr._last_online_label = "Google"
                return ONLINE_MARK + filler(text)

            return call

        for n in self.NAMES:
            setattr(T.LiveTranslator, n, make(n))

    def count(self, since: float = 0.0) -> int:
        return sum(1 for c in self.calls if c[0] >= since)

    def close(self) -> None:
        for n, fn in self._old.items():
            setattr(self._T.LiveTranslator, n, fn)


class Stack:
    """一整組假的翻譯來源：AI 離線翻譯（假的 llama-server 行程）、LM Studio、Ollama、線上。
    用法：stack = Stack(tmp)；run_stream(cfg, audio, setup=stack.attach, ...)；stack.close()。"""

    def __init__(self, tmp: Path, hymt: bool = True, argos_dir: Optional[Path] = None) -> None:
        import hashlib
        import sys as _sys

        from app import local_mt
        from app import translator as T
        from app.offline_nmt import OfflineNmtManager

        self._T, self._local_mt = T, local_mt
        self.lms = FakeLlm("LMS")
        self.oll = FakeLlm("OLL")
        self.online = FakeOnline()
        self._saved = (T.LMSTUDIO_AUTO_URL, T.OLLAMA_AUTO_URL, dict(T.PROVIDER_PRESETS["lm_studio"]), dict(T.PROVIDER_PRESETS["ollama"]),
                       local_mt.MODEL)
        T.LMSTUDIO_AUTO_URL, T.OLLAMA_AUTO_URL = self.lms.base_url, self.oll.base_url
        T.PROVIDER_PRESETS["lm_studio"]["base_url"] = self.lms.base_url
        T.PROVIDER_PRESETS["ollama"]["base_url"] = self.oll.base_url
        base = Path(argos_dir) if argos_dir else Path(tmp) / "packs"
        self.mgr = OfflineNmtManager(base)
        if hymt:
            model_bytes = b"GGUF" + bytes(4096)
            fake_model = local_mt.Artifact("fake-model.gguf", "https://t.invalid/model.gguf", hashlib.sha256(model_bytes).hexdigest(),
                                           len(model_bytes))
            local_mt.MODEL = fake_model
            hbase = Path(tmp) / "hymt"
            d = hbase / local_mt.HYMT_PACK_ID
            (d / "cuda").mkdir(parents=True, exist_ok=True)
            (d / "cuda" / "llama-server.exe").write_bytes(b"MZ")
            (d / fake_model.name).write_bytes(model_bytes)
            (d / "install.json").write_text(json.dumps({"runtime": "cuda", "llama_build": local_mt.LLAMA_BUILD, "model": fake_model.name,
                                                        "model_sha256": fake_model.sha256}), encoding="utf-8")
            eng = local_mt.HymtEngine(hbase)
            eng.cmd_override = [_sys.executable, str(Path(__file__).resolve().parent / "fake_llama_server.py")]
            self.mgr.hymt = eng
        else:
            self.mgr.hymt = local_mt.HymtEngine(Path(tmp) / "no_hymt")  # 沒有安裝 AI 離線翻譯

    def attach(self, pipe) -> None:
        from app.translator import LiveTranslator

        pipe._offline_nmt = self.mgr
        self.mgr.hymt.on_state = pipe._on_hymt_state
        pipe._translator = LiveTranslator(pipe._cfg, offline_mgr=self.mgr)

    def kill_hymt(self) -> bool:
        """模擬 AI 離線翻譯執行中當掉（直接結束那個行程）。"""
        srv = getattr(self.mgr.hymt, "_server", None)
        proc = getattr(srv, "proc", None) or getattr(srv, "_proc", None)
        if proc is None:
            return False
        proc.kill()
        return True

    def close(self) -> None:
        T = self._T
        try:
            self.mgr.hymt.stop()
        except Exception:  # noqa: BLE001
            pass
        T.LMSTUDIO_AUTO_URL, T.OLLAMA_AUTO_URL = self._saved[0], self._saved[1]
        T.PROVIDER_PRESETS["lm_studio"].clear()
        T.PROVIDER_PRESETS["lm_studio"].update(self._saved[2])
        T.PROVIDER_PRESETS["ollama"].clear()
        T.PROVIDER_PRESETS["ollama"].update(self._saved[3])
        self._local_mt.MODEL = self._saved[4]
        self.online.close()
        self.lms.close()
        self.oll.close()


MODE_MARKS = {"offline_nmt": (HYMT_MARK,), "free_builtin": (ONLINE_MARK,), "lm_studio": ("【LMS】",), "ollama": ("【OLL】",)}


def switch_mode(provider: str):
    """動作：跟工具列的翻譯模式選單同一件事（OverlayBridge.setQuickTranslatorProvider）。"""

    def fn(pipe, run):
        import copy

        from app.translator import PROVIDER_PRESETS

        new = copy.deepcopy(pipe._cfg)
        new.translator_provider = provider
        preset = PROVIDER_PRESETS.get(provider)
        if preset and preset.get("base_url"):
            new.translator_base_url = preset["base_url"]
        run.signals.append((round(time.perf_counter() - run.t0, 3), "MODE", provider))
        pipe.update_config(new)

    return fn


def dead_url() -> str:
    """一個沒有人在聽的本機位址（連線立刻被拒）。"""
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}/v1"


# ------------------------------------------------------------------ 聲音
def helper_recognizer(model: str = "base"):
    """假的雲端服務用來辨識的小模型（CPU），跟受測的管線分開。"""
    from app.config import AppConfig
    from app.vad_asr import WhisperASR

    cfg = AppConfig()
    cfg.asr_provider, cfg.whisper_model, cfg.whisper_device, cfg.whisper_compute_type = "local_whisper", model, "cpu", "int8"
    cfg.source_language = "en"
    rec = WhisperASR(cfg, on_status=lambda _m: None)
    rec.warmup()

    def run(audio: np.ndarray) -> str:
        if len(audio) < SR // 4:
            return ""
        return rec.transcribe(audio, is_final=True)[0]

    return run


def raw_recognizer(model: str = "base", language: str = "en"):
    """假的雲端服務用的「原始」Whisper：不經過這個程式自己的任何過濾（真的雲端服務就是這樣：音樂、音效照樣寫成字），
    回 OpenAI 相容的 verbose_json（每一段帶 avg_logprob、no_speech_prob、compression_ratio）。只用這台已經有的模型。"""
    from faster_whisper import WhisperModel

    m = WhisperModel(model, device="cpu", compute_type="int8", local_files_only=True)

    def run(audio: np.ndarray, words: bool = False) -> dict:
        if len(audio) < SR // 4:
            return {"text": "", "segments": [], "language": "english"}
        segs, _info = m.transcribe(audio, language=language, beam_size=1, vad_filter=False, condition_on_previous_text=False,
                                   word_timestamps=words)
        segs = list(segs)
        out = [{"id": i, "start": round(float(g.start), 2), "end": round(float(g.end), 2), "text": g.text,
                "avg_logprob": float(g.avg_logprob), "no_speech_prob": float(g.no_speech_prob),
                "compression_ratio": float(g.compression_ratio)} for i, g in enumerate(segs)]
        res = {"text": "".join(g["text"] for g in out).strip(), "segments": out, "language": "english"}
        if words:  # Groq 的樣子：詞不帶前面的空白
            res["words"] = [{"word": w.word.strip(), "start": round(float(w.start), 2), "end": round(float(w.end), 2)}
                            for g in segs for w in (g.words or [])]
        return res

    run.words = True  # 這個辨識函式會回每個詞的時間
    return run


def video_like(root: Path, music_s: float = 14.0, speech_s: float = 26.0):
    """像影片的素材：音樂（沒有人講話）→ 真人講話 → 音樂。回傳 (音訊, [(開始, 結束)] 沒有人講話的音樂段)；素材不在這台就回 None。
    音樂：Windows 內建的鈴聲與鬧鐘音樂（C:\Windows\Media）。真人講話：AMI 公開會議錄音（只在 tests\_artifacts\ami，不進 repo）。"""
    import wave as _wave

    wav = root / "tests" / "_artifacts" / "ami" / "ES2004a.Mix-Headset.wav"
    rttm = root / "tests" / "_artifacts" / "ami" / "ES2004a.rttm"
    media = Path(r"C:\Windows\Media")
    tones = sorted(list(media.glob("Ring*.wav")) + list(media.glob("Alarm*.wav"))) if media.is_dir() else []
    if not wav.exists() or not rttm.exists() or len(tones) < 2:
        return None
    from faster_whisper.audio import decode_audio

    def music(seconds: float, start: int) -> np.ndarray:
        parts, total, k = [], 0.0, start
        while total < seconds:
            a = decode_audio(str(tones[k % len(tones)]), sampling_rate=SR).astype(np.float32)
            a = a * (0.06 / max(float(np.sqrt(np.mean(a * a))), 1e-6))
            parts.append(np.clip(a, -1.0, 1.0))
            total += len(a) / SR
            k += 1
        return np.concatenate(parts)[: int(seconds * SR)]

    spans = []
    for line in rttm.read_text(encoding="utf-8", errors="replace").splitlines():
        f = line.split()
        if len(f) > 4 and f[0] == "SPEAKER":
            spans.append((float(f[3]), float(f[3]) + float(f[4])))
    best, best_cov = 60.0, -1.0
    for t0 in range(60, 600, 5):  # 講話最密的那一段
        cov = sum(max(0.0, min(e, t0 + speech_s) - max(b, t0)) for b, e in spans)
        if cov > best_cov:
            best, best_cov = float(t0), cov
    with _wave.open(str(wav), "rb") as wf:
        sr = wf.getframerate()
        wf.setpos(int(best * sr))
        raw = np.frombuffer(wf.readframes(int(speech_s * sr)), dtype=np.int16).astype(np.float32) / 32768.0
        if wf.getnchannels() > 1:
            raw = raw.reshape(-1, wf.getnchannels()).mean(axis=1)
    if sr != SR:
        raw = np.interp(np.arange(0, len(raw), sr / SR), np.arange(len(raw)), raw).astype(np.float32)
    quiet = np.zeros(int(0.8 * SR), dtype=np.float32)
    m1, m2 = music(music_s, 0), music(music_s, 3)
    audio = np.concatenate([m1, quiet, raw, quiet, m2]).astype(np.float32)
    a_end = len(m1) / SR
    b_start = (len(m1) + len(quiet) + len(raw) + len(quiet)) / SR
    return audio, [(0.0, a_end), (b_start, len(audio) / SR)]


def synth(sentences: List[str], voice: str = "Microsoft Zira Desktop"):
    """合成語音：回傳 (音訊, [每句講完的秒數])。用 test_progressive_commit 的合成方式（每個子句分開合成再接起來）。"""
    import tempfile

    import test_progressive_commit as tpc

    with tempfile.TemporaryDirectory() as tmp:
        audio, _clauses, ends = tpc.build_audio(Path(tmp), voice, sentences)
    sent_end = {}
    for s_i, _c_i, t in ends:
        sent_end[s_i] = t
    return audio, [sent_end[i] for i in sorted(sent_end)]


# ------------------------------------------------------------------ 管線
class Run:
    def __init__(self) -> None:
        self.t0 = 0.0
        self.emits: List[tuple] = []  # (秒, SubtitleItem)
        self.removed: List[tuple] = []  # (秒, utt)
        self.signals: List[tuple] = []  # (秒, 名稱, 內容)
        self.backends: List[tuple] = []
        self.audio_s = 0.0
        self.sentence_ends: List[float] = []
        self.pipe = None


def run_stream(cfg, audio: np.ndarray, actions: Optional[list] = None, tail_s: float = 10.0, setup: Optional[Callable] = None,
               sentence_ends: Optional[List[float]] = None) -> Run:
    """actions：[(秒, fn(pipe, run))]，照聲音的時間軸執行（在餵聲音的執行緒上）。
    setup(pipe)：建立管線之後、開始之前要動的手腳。"""
    import os

    from PySide6.QtCore import QCoreApplication, Qt

    from app.pipeline import TranslationPipeline
    from app.vad_asr import FRAME_SAMPLES

    QCoreApplication.instance() or QCoreApplication([])
    r = Run()
    r.audio_s = len(audio) / SR
    r.sentence_ends = list(sentence_ends or [])
    pipe = TranslationPipeline(cfg)
    r.pipe = pipe
    pipe._start_audio_capture = lambda: None
    pipe._stop_audio_capture = lambda: None
    pipe._restart_audio_capture = lambda: None
    pipe._init_transcript_files = lambda: None
    pipe._append_transcript_file = lambda item: None
    if setup is not None:
        setup(pipe)
    lock = threading.Lock()

    def now() -> float:
        return round(time.perf_counter() - r.t0, 3) if r.t0 else -1.0

    def on_item(item):
        with lock:
            r.emits.append((now(), item))

    direct = Qt.ConnectionType.DirectConnection  # 測試沒有事件迴圈：在發出的執行緒直接記
    pipe.subtitle_ready.connect(on_item, direct)
    pipe.subtitle_removed.connect(lambda u: r.removed.append((now(), int(u))), direct)
    r.t_wall0 = 0.0
    for name in ("status_changed", "error_occurred", "running_changed", "ready_changed", "busy_changed", "backend_changed", "aborted_notice"):
        getattr(pipe, name).connect(lambda *a, _n=name: r.signals.append((now(), _n, a[0] if a else None)), direct)
    pipe.prepare_progress_changed.connect(lambda p, text, step: r.signals.append((now(), "prepare", text)), direct)
    pipe._do_start()
    if not pipe._running:
        pipe.shutdown()
        raise RuntimeError("pipeline failed to start: " + "; ".join(str(s[2]) for s in r.signals[-3:]))
    todo = sorted(actions or [], key=lambda a: a[0])
    frame_s = FRAME_SAMPLES / SR
    r.t0 = time.perf_counter()
    r.t_wall0 = time.time()
    for k, i in enumerate(range(0, len(audio) - FRAME_SAMPLES + 1, FRAME_SAMPLES)):
        due = r.t0 + (k + 1) * frame_s
        delay = due - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        while todo and todo[0][0] <= (k + 1) * frame_s:
            _t, fn = todo.pop(0)
            fn(pipe, r)
        if pipe._running:
            pipe._enqueue_audio(audio[i: i + FRAME_SAMPLES].copy())
    end = time.perf_counter() + tail_s
    while time.perf_counter() < end:
        time.sleep(0.05)
    r.signals.append((now(), "END", None))
    pipe._do_stop()
    pipe.shutdown()
    return r


def apply_cfg(**changes):
    """動作：照使用者在設定／工具列改設定的方式套用（跟 UPDATE_CONFIG 走同一個函式，在控制執行緒以外直接呼叫）。"""

    def fn(pipe, run):
        import copy

        new = copy.deepcopy(pipe._cfg)
        for k, v in changes.items():
            setattr(new, k, v)
        run.signals.append((round(time.perf_counter() - run.t0, 3), "ACTION", changes))
        pipe.update_config(new)  # 跟畫面一樣：丟進控制佇列

    return fn


def summarize(r: Run, grace_s: float = 0.0) -> dict:
    """每一句（utterance）：有沒有顯示過、有沒有定稿、講完（t_end）到定稿幾秒。"""
    utts: dict = {}
    for t, it in r.emits:
        u = utts.setdefault(it.utterance_id, {"first": t, "final_at": None, "tr": "", "orig": "", "live_n": 0})
        if it.is_final:
            if u["final_at"] is None:
                u["final_at"] = t
            u["tr"], u["orig"] = (it.translation or "").strip(), (it.original or "").strip()
            u["t_end_epoch"] = float(it.t_end or 0)
        else:
            u["live_n"] += 1
            u["last_live"] = t
            u["orig"] = u["orig"] or (it.original or "").strip()
    removed = {u for _t, u in r.removed}
    stuck = sorted(u for u, d in utts.items() if d["final_at"] is None and u not in removed)
    finals = [d for d in utts.values() if d["final_at"] is not None]
    final_times = sorted(d["final_at"] for d in finals)
    gaps = [b - a for a, b in zip(final_times, final_times[1:])]
    return {
        "utts": len(utts), "finals": len(finals), "stuck": stuck, "removed": len(removed),
        "empty_tr": sum(1 for d in finals if not d["tr"]),
        "failed_tr": sum(1 for d in finals if d["tr"].startswith("（翻譯失敗")),
        "final_times": final_times,
        "max_gap_between_finals": round(max(gaps), 2) if gaps else 0.0,
        "trs": [d["tr"] for d in sorted(finals, key=lambda d: d["final_at"])],
        "origs": [d["orig"] for d in sorted(finals, key=lambda d: d["final_at"])],
        "stopped": [s for s in r.signals if (s[1] == "running_changed" and s[2] is False and s[0] >= 0)
                    or (s[1] == "ready_changed" and s[2] is False and s[0] >= 0)],
        "errors": [s for s in r.signals if s[1] == "error_occurred"],
    }


def final_delays(r: Run) -> List[float]:
    """每一句「講完 → 定稿譯文出現」的秒數（用字幕自己帶的講完時間）。"""
    return [round((r.t_wall0 + t) - float(it.t_end), 2) for t, it in r.emits if it.is_final and it.t_end]


def finals_of(r: Run) -> List[tuple]:
    """[(定稿出現的秒數, 講完的秒數, 譯文, 原文)]，照出現的順序。"""
    return [(t, round(float(it.t_end) - r.t_wall0, 2) if it.t_end else -1.0, (it.translation or "").strip(), (it.original or "").strip())
            for t, it in r.emits if it.is_final]
