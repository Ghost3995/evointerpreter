"""v3.16 依使用者電腦實際 log 健檢：顯示卡不能用時的語音辨識、AI 離線翻譯啟動失敗。

執行：.\\.venv\\Scripts\\python.exe tests\\test_health_316.py   （不需要模型、不用顯示卡；假 Whisper／假 llama-server）
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


class FakeWhisper:
    loads: list = []
    cuda_error = "CUDA failed with error out of memory"

    def __init__(self, model, device="auto", compute_type="default", cpu_threads=0, **_kw):
        FakeWhisper.loads.append((model, device))
        if device == "cuda" and FakeWhisper.cuda_error:
            raise RuntimeError(FakeWhisper.cuda_error)
        self.model, self.device = model, device

    def transcribe(self, *_a, **_kw):
        return iter(()), None


def section_whisper():
    print("A. 顯示卡不能用時的語音辨識（顯示卡記憶體被占滿，large-v3-turbo 默默在 CPU 跑整場）")
    import faster_whisper

    from app import vad_asr as va
    from app.config import AppConfig

    va.probe_cuda_whisper_safe = lambda *a, **k: (True, "CUDA OK")
    faster_whisper.WhisperModel = FakeWhisper
    if not hasattr(va, "CPU_FALLBACK_MODEL"):
        check("vad_asr 有顯示卡退回 CPU 的處理", False, "沒有 CPU_FALLBACK_MODEL")
        return
    status = []
    asr = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model="large-v3-turbo", whisper_device="auto",
                                  whisper_compute_type="float16"), status.append)
    asr.warmup()
    check("大模型退回 CPU 時暫用 base（CPU 跑 large 每段 16 秒、漏掉六成的話）", asr._model.model == "base" and asr._model.device == "cpu",
          FakeWhisper.loads)
    check("記下退回原因", "out of memory" in asr.gpu_fallback, asr.gpu_fallback)
    check("後端說明講清楚是暫用", "base" in asr.backend_label and "顯示卡" in asr.backend_label, asr.backend_label)
    check("不改使用者的設定", asr._cfg.whisper_model == "large-v3-turbo")
    FakeWhisper.loads.clear()
    asr.warmup()
    check("同一次執行不會每句都重試顯示卡", FakeWhisper.loads == [], FakeWhisper.loads)
    FakeWhisper.cuda_error = ""
    check("按開始時重試顯示卡", asr.retry_gpu())
    asr.warmup()
    check("顯示卡好了就改回原本的模型", asr._model.model == "large-v3-turbo" and asr._model.device == "cuda" and not asr.gpu_fallback,
          (FakeWhisper.loads, asr.gpu_fallback))
    check("顯示卡正常時不會重試", asr.retry_gpu() is False)

    FakeWhisper.cuda_error = "CUDA failed with error out of memory"
    small = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model="base", whisper_device="auto"), status.append)
    small.warmup()
    check("本來就是 base：照原設定在 CPU 跑", small._model.model == "base" and small.backend_label == "CPU int8", small.backend_label)
    cpu = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model="small", whisper_device="cpu"), status.append)
    cpu.warmup()
    check("使用者自己選 CPU：不算退回、不換模型", cpu._model.model == "small" and not cpu.gpu_fallback and cpu.retry_gpu() is False)


def section_pipeline():
    print("B. 管線與介面提示")
    from PySide6.QtWidgets import QApplication

    from app import pipeline as pl
    from app.config import AppConfig
    from app.ui_overlay import OverlayBridge

    app = QApplication.instance() or QApplication([])
    FakeWhisper.cuda_error = "CUDA failed with error out of memory"
    pipe = pl.TranslationPipeline(AppConfig(asr_provider="local_whisper", whisper_model="large-v3-turbo", whisper_device="auto",
                                            translator_provider="offline_nmt"))
    got = []
    if not hasattr(pipe, "asr_gpu_fallback"):
        check("管線有 asr_gpu_fallback 訊號", False)
        return
    pipe.asr_gpu_fallback.connect(got.append)
    bridge = OverlayBridge(AppConfig())
    trays = []
    bridge.notify_tray = lambda t, m, delay_ms=0: trays.append((t, m))
    pipe.asr_gpu_fallback.connect(bridge.notify_asr_gpu_fallback)
    pipe._asr.warmup()
    if pipe._asr.gpu_fallback:
        pipe.asr_gpu_fallback.emit(pipe._asr.backend_label)
    app.processEvents()
    check("退回 CPU → 發出提示", got and "base" in got[0], got)
    check("狀態列說原因與怎麼改回", "顯示卡" in bridge._status_text and "LM Studio" in bridge._status_text and "停止再開始" in bridge._status_text,
          bridge._status_text)
    bridge.notify_asr_gpu_fallback("x")
    check("系統匣只通知一次", len(trays) == 1, trays)
    # 按開始：上次退回 CPU → 先重試顯示卡（不輪詢）
    FakeWhisper.cuda_error = ""
    FakeWhisper.loads.clear()
    pipe._ready = True
    pipe._audio_capture_started = []
    pipe._start_audio_capture = lambda: None
    pipe._init_transcript_files = lambda: None
    pipe._do_start()
    check("按開始時顯示卡好了 → 改回 large-v3-turbo", ("large-v3-turbo", "cuda") in FakeWhisper.loads and not pipe._asr.gpu_fallback,
          FakeWhisper.loads)
    pipe._running = False
    pipe._stop_event.set()
    bridge.deleteLater()
    app.processEvents()


def section_hymt():
    print("C. AI 離線翻譯啟動失敗（GPU、CPU 兩次都在載入模型時當掉，log 只看得到 initializing）")
    import test_local_mt as tlm

    from app import local_mt

    if not hasattr(local_mt, "failure_tail"):
        check("local_mt 有 failure_tail", False)
        return
    tlm.use_fakes()
    base = Path(tempfile.mkdtemp())
    eng = tlm.fake_install(base, "cuda")
    tlm.fake_env("cuda_crash")
    states = []
    eng.on_state = lambda s, d: states.append((s, d))
    err = ""
    try:
        local_mt.LlamaServer(eng.cmd_override, eng.model_path, ngl=99, threads=2, env_path=[], ready_timeout=20)
    except local_mt.HymtUnavailable as exc:
        err = str(exc)
    check("失敗訊息有結束碼（0xC0000005＝存取違規）", "0xC0000005" in err, err)
    check("失敗訊息保留最後的輸出（不再只看到開頭）", "step 7" in err, err)
    eng.start_async(2)
    check("CPU 重試時把顯示卡藏起來 → 改用 CPU 成功", eng.wait_ready(30) and states and states[-1] == ("ready", "cpu"), (states, eng.state()))
    eng.stop()
    lines = ["0.00.1 I srv initializing", "load_model: loading", "llama_model_load: error loading model: bad magic", "0.00.3 I srv bye"]
    check("有 error 的行優先", "bad magic" in local_mt.failure_tail(lines), local_mt.failure_tail(lines))
    check("太長時保留結尾", local_mt.failure_tail(["a" * 500 + "END"]).endswith("END"))
    tlm.use_real()
    for k in ("FAKE_LLAMA_MODE", "FAKE_LLAMA_DELAY", "FAKE_LLAMA_DIE_AFTER"):
        os.environ.pop(k, None)


def main():
    t0 = time.time()
    section_whisper()
    section_pipeline()
    section_hymt()
    print(f"({time.time() - t0:.1f}s)")
    print("ALL_HEALTH_316_PASSED" if OK else "HEALTH_316_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
