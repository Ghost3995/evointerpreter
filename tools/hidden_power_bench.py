"""隱藏視窗時能省多少（v3.23 研究）：同一段真實會議錄音，即時餵進完整管線（Whisper＋使用者的翻譯引擎），
比較「一般」與「隱藏省電」（只做定稿：不做暫時辨識、不做預翻譯）兩種模式的資源與延遲。

執行：.\\.venv\\Scripts\\python.exe tools\\hidden_power_bench.py [--seconds 240] [--offset 60] [--wav tests\\_artifacts\\ami\\ES2004a.Mix-Headset.wav]
- 錄音：公開 AMI 會議語料（只在 tests\\_artifacts，不錄任何人的聲音）。
- 量：顯示卡平均功耗／使用率（nvidia-smi 每 0.5 秒）、本程式＋子程序（llama-server）CPU 秒數、辨識次數與耗時、
  定稿譯文延遲（VAD 判定講完 → 譯文送到畫面）。
- 不存設定、不存逐字稿；結果寫 tests\\_artifacts\\hidden_power.json。
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "tests" / "_artifacts" / "hidden_power.json"
FRAME = 512
USER_KEYS = ("whisper_model", "whisper_device", "whisper_compute_type", "translator_provider", "source_language",
             "target_language", "smart_preview", "progressive_commit", "interim_interval_s", "enable_speaker_diarization",
             "source_reading_guide", "translate_interim")
SR = 16000


class GpuSampler:
    def __init__(self) -> None:
        self.rows: list[tuple[float, float, float]] = []
        self._p = subprocess.Popen(
            ["nvidia-smi", "--query-gpu=power.draw,utilization.gpu", "--format=csv,noheader,nounits", "-lms", "500"],
            stdout=subprocess.PIPE, text=True, creationflags=0x08000000,
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self._p.stdout:
            try:
                w, u = (float(x) for x in line.strip().split(","))
                self.rows.append((time.monotonic(), w, u))
            except ValueError:
                pass

    def window(self, t0: float, t1: float) -> dict:
        sel = [(w, u) for t, w, u in self.rows if t0 <= t <= t1]
        if not sel:
            return {}
        return {"power_w": round(statistics.mean(w for w, _ in sel), 1), "util_pct": round(statistics.mean(u for _, u in sel), 1),
                "samples": len(sel)}

    def close(self) -> None:
        self._p.terminate()


def cpu_seconds() -> float:
    import psutil

    me = psutil.Process()
    total = sum(me.cpu_times()[:2])
    for ch in me.children(recursive=True):
        try:
            total += sum(ch.cpu_times()[:2])
        except psutil.Error:
            pass
    return total


def load_audio(path: Path, offset_s: float, seconds: float) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == SR and w.getsampwidth() == 2
        ch = w.getnchannels()
        w.setpos(int(offset_s * SR))
        raw = np.frombuffer(w.readframes(int(seconds * SR)), dtype=np.int16)
    if ch > 1:
        raw = raw.reshape(-1, ch).mean(axis=1).astype(np.int16)
    return raw.astype(np.float32) / 32768.0


def run_mode(pipe, pl, audio: np.ndarray, mode: str, gpu: GpuSampler) -> dict:
    stats = {"asr_interim": 0, "asr_final": 0, "asr_ms_interim": 0.0, "asr_ms_final": 0.0, "emits": 0}
    final_from: dict[int, float] = {}
    final_lat: list[float] = []
    lock = threading.Lock()

    orig_tr = pipe._asr.transcribe

    def counted(a, is_final=False, **kw):
        t = time.perf_counter()
        try:
            return orig_tr(a, is_final=is_final, **kw)
        finally:
            k = "final" if is_final else "interim"
            with lock:
                stats[f"asr_{k}"] += 1
                stats[f"asr_ms_{k}"] += (time.perf_counter() - t) * 1000

    pipe._asr.transcribe = counted
    orig_handle = pl.TranslationPipeline._handle_event

    def handle(ch, ev, dual, guard):
        if ev.is_final:
            final_from[ev.utterance_id] = pipe._cur_frame_ts or time.monotonic()
        elif mode == "hidden":
            pipe.interim_skipped += 1
            return
        orig_handle(pipe, ch, ev, dual, guard)

    pipe._handle_event = handle

    def on_item(item):
        stats["emits"] += 1
        if item.is_final and (item.translation or "").strip() and item.utterance_id in final_from:
            final_lat.append(time.monotonic() - final_from.pop(item.utterance_id))

    from PySide6.QtCore import Qt

    pipe.subtitle_ready.connect(on_item, Qt.ConnectionType.DirectConnection)
    cpu0, t0 = cpu_seconds(), time.monotonic()
    for k in range(0, len(audio) - FRAME + 1, FRAME):
        target = t0 + k / SR
        d = target - time.monotonic()
        if d > 0:
            time.sleep(d)
        pipe._put_frame((pl.two_way.CH_PEER, audio[k : k + FRAME], time.monotonic()))
    silence = np.zeros(FRAME, np.float32)
    end = time.monotonic() + 3.0
    while time.monotonic() < end:  # 收尾靜音讓最後一句定稿
        pipe._put_frame((pl.two_way.CH_PEER, silence, time.monotonic()))
        time.sleep(FRAME / SR)
    deadline = time.monotonic() + 20
    while final_from and time.monotonic() < deadline:
        time.sleep(0.2)
    t1 = time.monotonic()
    cpu1 = cpu_seconds()
    pipe.subtitle_ready.disconnect(on_item)
    pipe._asr.transcribe = orig_tr
    del pipe._handle_event
    dur = t1 - t0
    lat = sorted(final_lat)
    res = {
        "mode": mode, "seconds": round(dur, 1), **gpu.window(t0, t1),
        "cpu_pct_one_core": round((cpu1 - cpu0) / dur * 100, 1),
        "asr_calls_interim": stats["asr_interim"], "asr_calls_final": stats["asr_final"],
        "asr_busy_pct": round((stats["asr_ms_interim"] + stats["asr_ms_final"]) / 1000 / dur * 100, 1),
        "ui_updates": stats["emits"], "finals_translated": len(lat),
        "final_latency_median_s": round(statistics.median(lat), 2) if lat else None,
        "final_latency_p90_s": round(lat[int(0.9 * (len(lat) - 1))], 2) if lat else None,
    }
    print(res, flush=True)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=240)
    ap.add_argument("--offset", type=float, default=60)
    ap.add_argument("--wav", default=str(ROOT / "tests" / "_artifacts" / "ami" / "ES2004a.Mix-Headset.wav"))
    args = ap.parse_args()

    from PySide6.QtCore import QCoreApplication

    QCoreApplication.instance() or QCoreApplication([])
    import os

    import app.config as cfg_mod
    import app.offline_nmt as onmt

    installed = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator"
    onmt.OFFLINE_MODELS_DIR = installed / "offline_models"  # 開發環境預設找 repo 內，改用安裝版已下載的 Hy-MT3／語言包
    from app import pipeline as pl

    cfg = cfg_mod.AppConfig.load()
    try:  # 只取使用者安裝版的非機密設定（模型、引擎、語言、預覽頻率）
        user = json.loads((installed / "config.json").read_text(encoding="utf-8"))
        for k in USER_KEYS:
            if k in user:
                setattr(cfg, k, user[k])
    except (OSError, ValueError):
        pass
    cfg.auto_save_transcript = False
    cfg.capture_chat_speaker_names = False
    pipe = pl.TranslationPipeline(cfg)
    pipe._start_audio_capture = lambda: None
    gpu = GpuSampler()
    time.sleep(1.0)
    b0 = time.monotonic()
    time.sleep(15)
    idle_app_closed = gpu.window(b0, time.monotonic())
    pipe._do_start()
    if pipe._offline_nmt.hymt.usable():
        pipe._offline_nmt.hymt.wait_ready(90)
    time.sleep(3)
    b1 = time.monotonic()
    time.sleep(15)
    idle_running = gpu.window(b1, time.monotonic())
    cpu_b = cpu_seconds()
    print("idle (models not loaded):", idle_app_closed, " running+silent:", idle_running, flush=True)
    audio = load_audio(Path(args.wav), args.offset, args.seconds)
    results = {"wav": Path(args.wav).name, "offset_s": args.offset, "idle_before_start": idle_app_closed,
               "idle_running_no_speech": idle_running, "whisper_model": cfg.whisper_model,
               "translator": cfg.translator_provider, "hymt_ready": pipe._offline_nmt.hymt.ready(), "modes": []}
    del cpu_b
    for mode in ("normal", "hidden"):
        results["modes"].append(run_mode(pipe, pl, audio, mode, gpu))
        time.sleep(5)
    gpu.close()
    pipe.shutdown()
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print("written", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
