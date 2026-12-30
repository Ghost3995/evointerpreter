"""v3.67 啟動與閒置資源（藍圖 3.67「用現在的版本重量冷啟動、閒置 CPU 與記憶體，挑最大的一兩項改」；先量再決定）。

量到的（tools/startup_idle_bench.py，新舊交錯各 5 次）：開好放著 CPU 0.06 核、記憶體幾乎都是模型本身，沒有可省的；
就緒 7.0 秒裡辨識模型佔 4 秒，其中每次都先連 Hugging Face 問有沒有新版（0.45–0.8 秒）。改了三件：
  A 模型已經完整在這台電腦上 → 不連網路（沒有或不完整才照舊下載；雲端模式的備援永遠不下載，U27）
  B 準備時聲音偵測、聲紋、講者名稱跟辨識模型同時載；任何一個失敗，準備照舊失敗、不顯示就緒
  C 翻譯流程在載入字幕畫面之前建立、開始準備（模型跟畫面同時載）；畫面第一格出現的時間記進紀錄
全部可在鎖螢幕跑（假的模型與假的載入）。
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

from app import config as cfg_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="tlt367_"))
cfg_mod.USER_DATA_DIR = TMP / "user"
cfg_mod.CONFIG_PATH = TMP / "user" / "config.json"
(TMP / "user").mkdir(parents=True)

FAILS: list = []
PASSES = 0


def check(name, ok, detail=""):
    global PASSES
    if ok:
        PASSES += 1
        print("  PASS  " + name)
    else:
        FAILS.append(name)
        print("  FAIL  " + name + f"  -> {str(detail)[:300]}")
    return bool(ok)


class FakeWhisper:
    calls: list = []

    def __init__(self, name, **kw):
        FakeWhisper.calls.append((name, kw))

    def transcribe(self, audio, **kw):
        return iter(()), None


def section_a():
    print("[A] 模型已經在電腦上：不連 Hugging Face")
    import faster_whisper
    import faster_whisper.utils as fwu

    from app import vad_asr

    if not hasattr(vad_asr, "local_only_for"):
        check("vad_asr.local_only_for", False, "3.66 沒有")
        return
    full = TMP / "full"
    full.mkdir()
    (full / "model.bin").write_bytes(b"x")
    (full / "config.json").write_text("{}", encoding="utf-8")
    half = TMP / "half"
    half.mkdir()
    (half / "config.json").write_text("{}", encoding="utf-8")
    where = {"large-v3-turbo": str(full), "small": str(half)}
    online_calls = []

    def fake_download(name, local_files_only=False, **kw):
        if not local_files_only:
            online_calls.append(name)
            return where.get(name, str(full))
        if name not in where:
            raise FileNotFoundError("not cached")
        return where[name]

    saved = (fwu.download_model, faster_whisper.WhisperModel, vad_asr.probe_cuda_whisper_safe)
    fwu.download_model = fake_download
    faster_whisper.WhisperModel = FakeWhisper
    vad_asr.probe_cuda_whisper_safe = lambda *a, **k: (True, "CUDA OK")
    try:
        check("完整的模型 → 在電腦上", vad_asr.whisper_model_on_disk("large-v3-turbo"))
        check("少了 model.bin → 不算（照舊下載補齊）", not vad_asr.whisper_model_on_disk("small"))
        check("沒有 → 不算", not vad_asr.whisper_model_on_disk("medium"))
        check("判斷本身不連網路", not online_calls, online_calls)

        def load(model, provider="local_whisper", device="cuda"):
            FakeWhisper.calls.clear()
            cfg = cfg_mod.AppConfig()
            cfg.whisper_model, cfg.asr_provider, cfg.whisper_device = model, provider, device
            cfg.whisper_compute_type = "float16"
            a = vad_asr.WhisperASR(cfg, lambda *_: None)
            a._ensure_model()
            return FakeWhisper.calls[-1] if FakeWhisper.calls else None

        got = load("large-v3-turbo")
        check("本機辨識、模型在電腦上 → 只用本機檔案（不問網站）", got and got[1].get("local_files_only") is True, got)
        got = load("medium")
        check("本機辨識、模型不在 → 照舊可以下載（使用者選了本機辨識）", got and got[1].get("local_files_only") is False, got)
        got = load("small")
        check("模型不完整 → 照舊連網路補齊", got and got[1].get("local_files_only") is False, got)
        got = load("medium", provider="cloud_api")
        check("雲端模式的備援：不在電腦上也絕不下載（U27）", got and got[1].get("local_files_only") is True, got)
        got = load("large-v3-turbo", device="cpu")
        check("CPU 也一樣只用本機檔案", got and got[1].get("local_files_only") is True, got)
        vad_asr.LOCAL_FIRST_MODEL = False
        got = load("large-v3-turbo")
        check("LOCAL_FIRST_MODEL = False → 3.66 的做法（每次都問網站）", got and got[1].get("local_files_only") is False, got)
        vad_asr.LOCAL_FIRST_MODEL = True
        # 顯示卡試跑的子程式也一樣
        from app import entry

        saved_argv, saved_dll = sys.argv, entry.ensure_nvidia_dll_paths
        sys.argv = ["x", "--cuda-whisper-probe", "large-v3-turbo", "float16"]
        entry.ensure_nvidia_dll_paths = lambda: None
        FakeWhisper.calls.clear()
        try:
            entry._run_cuda_whisper_probe()
        finally:
            sys.argv, entry.ensure_nvidia_dll_paths = saved_argv, saved_dll
        check("顯示卡試跑的子程式：模型在電腦上也不問網站", FakeWhisper.calls and FakeWhisper.calls[-1][1].get("local_files_only") is True,
              FakeWhisper.calls)
    finally:
        fwu.download_model, faster_whisper.WhisperModel, vad_asr.probe_cuda_whisper_safe = saved
        vad_asr.LOCAL_FIRST_MODEL = True


def _pipe():
    from PySide6.QtWidgets import QApplication

    from app import pipeline as pl

    QApplication.instance() or QApplication([])
    cfg = cfg_mod.AppConfig(translator_provider="google_gtx", asr_provider="local_whisper")
    return pl, pl.TranslationPipeline(cfg)


def section_b():
    print("[B] 準備：聲音偵測、聲紋、講者名稱跟辨識模型同時載")
    pl, pipe = _pipe()
    if not hasattr(pl, "PARALLEL_PREPARE"):
        check("pipeline.PARALLEL_PREPARE", False, "3.66 沒有")
        return
    spans = {}

    def slow(name, sec, err=None):
        def f(*a, **k):
            spans[name] = [time.perf_counter(), None]
            time.sleep(sec)
            spans[name][1] = time.perf_counter()
            if err:
                raise err
            return ""
        return f

    def setup(p, vad_err=None):
        spans.clear()
        p._segmenter.ensure_vad_loaded = slow("vad", 0.3, vad_err)
        p._speaker_encoder.ensure_loaded = slow("speaker", 0.2)
        p._uia_monitor.start = slow("uia", 0.05)
        p._asr.warmup = slow("asr", 0.8)
        p.check_local_llm = lambda cfg: None
        p._translator.translate = lambda *a, **k: "OK"
        p._ready = False

    readies = []
    pipe.ready_changed.connect(lambda r: readies.append(r))
    setup(pipe)
    t0 = time.perf_counter()
    ok = pipe._do_prepare()
    took = time.perf_counter() - t0
    check("準備成功", ok and pipe._ready, (ok, pipe._ready))
    check("四樣都載了", set(spans) == {"vad", "speaker", "uia", "asr"}, spans)
    if set(spans) == {"vad", "speaker", "uia", "asr"}:
        check("聲音偵測在辨識模型載完之前就開始（同時載）", spans["vad"][0] < spans["asr"][1] - 0.5, spans)
        check("總時間 ≈ 最久的那個（0.8 秒），不是全部加起來（1.35 秒）", took < 1.15, round(took, 2))
        check("就緒時三樣小模型都已經載完", all(spans[k][1] is not None for k in ("vad", "speaker", "uia")))
    t = getattr(pipe, "prepare_timing", {})
    check("分段計時：同時載的標 ∥", "asr" in t and "vad∥" in t and "speaker∥" in t, t)
    # 聲音偵測載入失敗 → 準備失敗、不顯示就緒
    errs = []
    pipe.error_occurred.connect(lambda e: errs.append(e))
    setup(pipe, vad_err=RuntimeError("vad broken"))
    ok = pipe._do_prepare()
    check("同時載的那邊失敗 → 準備失敗、不是就緒", not ok and not pipe._ready and errs and "vad broken" in errs[-1], (ok, errs))
    # 對照：關掉 = 3.66 一個接一個
    pl.PARALLEL_PREPARE = False
    try:
        setup(pipe)
        t0 = time.perf_counter()
        pipe._do_prepare()
        took = time.perf_counter() - t0
        check("PARALLEL_PREPARE = False → 一個接一個（3.66）", took > 1.25 and spans["asr"][0] >= spans["uia"][1], round(took, 2))
    finally:
        pl.PARALLEL_PREPARE = True
    pipe.shutdown()


def section_c():
    print("[C] 載入字幕畫面之前就開始準備；畫面第一格的時間記進紀錄")
    from PySide6.QtQuick import QQuickWindow
    from PySide6.QtWidgets import QApplication

    from app import entry
    from app import hotkeys as hk
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication([])
    if not hasattr(entry, "EARLY_PREPARE"):
        check("entry.EARLY_PREPARE", False, "3.66 沒有")
        return
    seen = {}
    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}

    def before(bridge):
        seen["bridge"] = bridge
        seen["window_then"] = getattr(bridge, "_window", None)

    engine, bridge = ui.create_overlay_engine(app, cfg, before_qml=before)
    try:
        check("先建好字幕程式本體、再載畫面時呼叫（畫面還沒出來）", seen.get("bridge") is bridge and seen.get("window_then") is None,
              seen)
        check("畫面照常載好", bool(engine.rootObjects()))
        src = Path(entry.__file__).read_text(encoding="utf-8")
        check("程式真的這樣用：翻譯流程在 before_qml 建立、開始準備", "before_qml=_make_pipeline if EARLY_PREPARE else None" in src
              and "pipeline.prepare()" in src.split("def _make_pipeline", 1)[1].split("EARLY_PREPARE", 1)[0])
        # 第一格
        lines = []

        class H(logging.Handler):
            def emit(self, rec):
                lines.append(rec.getMessage())

        lg = logging.getLogger("tlt367")
        lg.addHandler(H())
        lg.setLevel(logging.INFO)
        entry._log_first_frame(engine, lg)
        win = [o for o in engine.rootObjects() if isinstance(o, QQuickWindow)][0]
        win.frameSwapped.emit()
        win.frameSwapped.emit()
        hits = [x for x in lines if "first frame" in x]
        check("畫面第一格：記一次（之後每格不記）", len(hits) == 1 and "after process start" in hits[0], lines)
    finally:
        bridge.cleanup()
        del engine


def section_d():
    print("[D] 量測工具")
    tool = ROOT / "tools" / "startup_idle_bench.py"
    check("tools/startup_idle_bench.py 存在", tool.is_file())
    src = tool.read_text(encoding="utf-8") if tool.is_file() else ""
    check("量測不碰這台裝好的程式（開發模式、暫存資料夾）", "launcher.py" in src and "SCRATCH" in src and "env_check" in src)
    check("連結只拿掉連結、不刪裡面的東西", "os.rmdir(q)" in src)


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_V367_FAILED")
        return 1
    print("ALL_V367_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
