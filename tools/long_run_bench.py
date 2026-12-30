"""v3.59 長片與長會實跑（藍圖 3.59：先量再決定）。

  python tools/long_run_bench.py --film 120      # 2 小時的影片檔做雙語字幕（真的辨識＋翻譯，跟 App 的影片字幕同一條路）
  python tools/long_run_bench.py --meeting 240   # 4 小時會議：真的字幕視窗＋真的辨識＋翻譯，照講話速度餵聲音

素材：tests/_artifacts/ami 的四段公開會議錄音（共 106 分鐘）依序接起來，不夠長就從頭再接（重複的段落翻譯記憶會用上，
所以翻譯那一段的負擔比真的長會小一點，記憶體是一樣的量）。影片檔用 PyAV 做成 .mkv（小畫面＋AAC），放在 tests/_artifacts。

每 30 秒記一次：App 自己的記憶體、連子行程（AI 離線翻譯）一起的記憶體、已經處理到哪裡；會議模式另外每 0.5 秒
量主執行緒多久才回應（量測工具自己的，不是 App 的計時器）、Qt 的錯誤與警告。
門檻（藍圖）：記憶體 ≤ 2 GB、前 30 分鐘之後成長 ≤ 10%、0 個 Qt 錯誤；沒過就先修洩漏。
結果：tests/_artifacts/long_<kind>_<分鐘>.json，最後一行印 LONG_RESULT {json}。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import wave
from fractions import Fraction
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ["TLT_QUIET_NOTIFY"] = "1"
ART = ROOT / "tests" / "_artifacts"
AMI = [ART / "ami" / f"{n}.Mix-Headset.wav" for n in ("EN2002a", "ES2004a", "ES2004c", "IS1009a")]
SR = 16000
FRAME = 512
SAMPLE_S = 30.0
LLAMA_CPU = ART / "igpu_bench" / "llama_cpu" / "llama-server.exe"


def audio_blocks(minutes: float, block_s: float = 4.0):
    """AMI 依序接起來（不夠就重來），一次給 block_s 秒（float32，16 kHz）。不會整段讀進記憶體。"""
    left = int(minutes * 60 * SR)
    while left > 0:
        for p in AMI:
            with wave.open(str(p), "rb") as w:
                while left > 0:
                    raw = w.readframes(min(int(block_s * SR), left))
                    if not raw:
                        break
                    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                    left -= len(a)
                    yield a
            if left <= 0:
                return


def make_media(minutes: float) -> Path:
    import av

    out = ART / f"long_{int(minutes)}m.mkv"
    if out.is_file():
        return out
    part = out.with_name(out.name + ".part.mkv")
    rate = 44100
    with av.open(str(part), "w") as c:
        vst = c.add_stream("mpeg4", rate=1)
        vst.width, vst.height, vst.pix_fmt = 64, 48, "yuv420p"
        ast = c.add_stream("aac", rate=rate)
        ast.layout = "stereo"
        pts = 0
        frames = 0
        for blk in audio_blocks(minutes):
            n = int(len(blk) * rate / SR)
            a = np.interp(np.linspace(0, len(blk) - 1, n), np.arange(len(blk)), blk).astype(np.float32)
            st = np.stack([a, a * 0.8])
            for i in range(0, st.shape[1] - 1023, 1024):
                fr = av.AudioFrame.from_ndarray(np.ascontiguousarray(st[:, i:i + 1024]), format="fltp", layout="stereo")
                fr.sample_rate, fr.pts, fr.time_base = rate, pts, Fraction(1, rate)
                pts += 1024
                for p in ast.encode(fr):
                    c.mux(p)
            while frames < pts / rate:  # 一秒一張小畫面
                img = av.VideoFrame.from_ndarray(np.zeros((48, 64, 3), np.uint8), format="rgb24")
                img.pts = frames
                frames += 1
                for p in vst.encode(img):
                    c.mux(p)
        for p in ast.encode(None):
            c.mux(p)
        for p in vst.encode(None):
            c.mux(p)
    part.replace(out)
    return out


def tree_mb(proc) -> dict:
    """App 自己、連子行程的記憶體。rss＝工作集（含對應到記憶體的模型檔，可以被系統收回）；private＝真的配置的。"""
    import psutil

    def one(p):
        m = p.memory_info()
        return m.rss, getattr(m, "private", m.rss)

    r, pv = one(proc)
    kr = kp = 0
    for c in proc.children(recursive=True):
        try:
            a, b = one(c)
            kr, kp = kr + a, kp + b
        except psutil.Error:
            pass
    mb = 1048576
    return {"self_mb": round(r / mb, 1), "tree_mb": round((r + kr) / mb, 1),
            "self_priv_mb": round(pv / mb, 1), "tree_priv_mb": round((pv + kp) / mb, 1)}


def make_pipeline(cfg_mod):
    import app.offline_nmt as onmt
    import app.translator as tr
    from app import pipeline as pl

    onmt.OFFLINE_MODELS_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"
    tr.LMSTUDIO_AUTO_URL = tr.OLLAMA_AUTO_URL = "http://127.0.0.1:9/v1"  # 不用這台開著的 LM Studio（使用者的模型）
    cfg = cfg_mod.AppConfig()
    cfg.whisper_device, cfg.whisper_model, cfg.whisper_compute_type, cfg.asr_provider = "auto", "large-v3-turbo", "float16", "local_whisper"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.translator_provider = "auto_best"
    cfg.auto_save_transcript = False
    cfg.capture_chat_speaker_names = False
    cfg.glossary = {}
    return cfg, pl.TranslationPipeline(cfg)


def wait_ready(pipe, limit_s: float = 400.0) -> None:
    """跟 app_cpu_bench 一樣：不開真的錄音，走 App 的開始流程，等辨識模型和 AI 離線翻譯（安裝版的 Hy-MT3）準備好。"""
    t0 = time.monotonic()
    pipe._start_audio_capture = lambda: None
    eng = pipe._offline_nmt.hymt
    eng._save_manifest = lambda data: None  # 校正結果不寫回安裝版
    if LLAMA_CPU.is_file():  # 這台的顯示卡被使用者的 LM Studio 模型占了大半：AI 離線翻譯用 CPU 版（沒有 NVIDIA 的筆電也是這樣）
        from app import local_mt

        local_mt.CPU_MAX_MEDIAN_S = 99.0
        eng.cmd_override = [str(LLAMA_CPU)]
        eng.installed_runtime = lambda: "cpu"
    pipe._do_start()
    ok = eng.wait_ready(limit_s)
    print(f"  ready after {time.monotonic() - t0:.1f}s: asr={pipe._asr.backend_label}, hymt={ok} {eng.state()}", flush=True)


def summarize(samples: list, minutes: float) -> dict:
    """前 30 分鐘之後（短跑就用前 20%）的成長、最大值；四種記憶體都算。"""
    warm_t = min(30 * 60.0, minutes * 60.0 * 0.2)
    after = [s for s in samples if s["t"] >= warm_t] or samples[-1:]
    base, end = after[0], samples[-1]
    out = {"warm_t_s": round(warm_t)}
    for k in ("self_mb", "tree_mb", "self_priv_mb", "tree_priv_mb"):
        n = k[:-3]
        out[f"{n}_warm_mb"], out[f"{n}_end_mb"] = base[k], end[k]
        out[f"{n}_peak_mb"] = max(s[k] for s in samples)
        out[f"{n}_growth_pct"] = round((end[k] - base[k]) / base[k] * 100, 1)
        out[f"{n}_max_after_warm_pct"] = round((max(s[k] for s in after) - base[k]) / base[k] * 100, 1)
    return out


def run_film(minutes: float) -> dict:
    import psutil
    from PySide6.QtCore import QCoreApplication

    QCoreApplication.instance() or QCoreApplication([])
    import app.config as cfg_mod
    from app import video_subs as vs

    media = make_media(minutes)
    out_dir = Path(os.environ.get("TEMP", str(ART))) / "tlt_long_film"
    out_dir.mkdir(exist_ok=True)
    for f in out_dir.glob("*"):
        f.unlink()
    target = out_dir / media.name
    if not target.exists():
        os.link(media, target)  # 輸出的 .srt／逐字稿放暫存資料夾，不寫到 tests/_artifacts
    cfg, pipe = make_pipeline(cfg_mod)
    proc = psutil.Process()
    wait_ready(pipe)
    engine = pipe.file_engine()
    job = vs.VideoJob(target)
    samples = []
    t0 = time.monotonic()
    done = threading.Event()

    def work():
        try:
            vs.run_job(job, engine)
        finally:
            done.set()

    th = threading.Thread(target=work, name="LongFilm", daemon=True)
    th.start()
    while not done.wait(SAMPLE_S):
        samples.append({"t": round(time.monotonic() - t0, 1), "progress": round(job.progress, 4), **tree_mb(proc)})
        print(f"  {samples[-1]}", flush=True)
    samples.append({"t": round(time.monotonic() - t0, 1), "progress": round(job.progress, 4), **tree_mb(proc)})
    took = time.monotonic() - t0
    res = {"kind": "film", "minutes": minutes, "state": job.state, "error": job.error, "lines": job.lines, "speakers": job.speakers,
           "took_s": round(took, 1), "speed_x": round(minutes * 60 / took, 2), "backend": pipe._asr.backend_label,
           "mt": pipe._translator.current_backend_label(), "diarization": bool(cfg.enable_speaker_diarization),
           "samples": samples, **summarize(samples, took / 60.0)}
    pipe.shutdown()
    return res


def run_meeting(minutes: float) -> dict:
    import psutil
    from PySide6.QtCore import QObject, QTimer, QtMsgType, Signal, qInstallMessageHandler
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
    from PySide6.QtWidgets import QApplication

    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication([])
    qt = {"warn": 0, "critical": 0, "fatal": 0, "warn_samples": []}

    def handler(mt, _ctx, msg):
        if mt == QtMsgType.QtFatalMsg:
            qt["fatal"] += 1
        elif mt == QtMsgType.QtCriticalMsg:
            qt["critical"] += 1
        elif mt == QtMsgType.QtWarningMsg:
            qt["warn"] += 1
            if len(qt["warn_samples"]) < 10:
                qt["warn_samples"].append(str(msg)[:200])

    qInstallMessageHandler(handler)
    import tempfile

    from app import config as cfg_mod
    from app import hotkeys as hk

    tmp = tempfile.mkdtemp()
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"
    from app import pipeline as pl
    from app import ui_overlay as uo

    cfg, pipe = make_pipeline(cfg_mod)
    ucfg = cfg_mod.AppConfig()
    ucfg.wizard_done, ucfg.whats_new_seen = True, "9.99"
    ucfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    engine, bridge = uo.create_overlay_engine(app, ucfg)
    win = engine.rootObjects()[0]
    bridge.set_ready_state(True)
    bridge.set_running_state(True)
    win.show()
    pipe.subtitle_ready.connect(bridge.on_subtitle_update)  # 跨執行緒＝排隊送到主執行緒，跟 App 一樣
    pipe.subtitle_removed.connect(bridge.on_subtitle_removed)
    proc = psutil.Process()
    finals = {"n": 0}
    pipe.subtitle_ready.connect(lambda it: finals.__setitem__("n", finals["n"] + (1 if it.is_final else 0)))

    class Beat(QObject):
        ping = Signal(float)
        done = Signal()

    beat = Beat()
    gaps = {"max": 0.0, "over_0_5": 0, "over_1": 0, "warm": False, "list": [], "toggles": []}

    def on_ping(sent: float):
        d = time.monotonic() - sent
        if gaps["warm"]:
            gaps["max"] = max(gaps["max"], d)
            gaps["over_0_5"] += d > 0.5
            gaps["over_1"] += d > 1.0
            if d > 0.5 and len(gaps["list"]) < 200:  # 卡住的時間點（從量測開始算）與長度，對照換模式的時間
                gaps["list"].append([round(sent - t0, 1), round(d, 2)])

    beat.done.connect(app.quit)  # 餵完了：從餵聲音的執行緒通知主執行緒結束
    beat.ping.connect(on_ping)  # 從量測執行緒送 → 主執行緒收到的延遲＝主執行緒卡多久
    stop = threading.Event()
    samples = []
    t0 = time.monotonic()

    def heartbeat():
        while not stop.wait(0.5):
            beat.ping.emit(time.monotonic())

    def sampler():
        while not stop.wait(SAMPLE_S):
            el = time.monotonic() - t0
            gaps["warm"] = gaps["warm"] or el > 60
            samples.append({"t": round(el, 1), **tree_mb(proc), "finals": finals["n"],
                            "cards": len(bridge._model._items), "qt_warn": qt["warn"]})
            print(f"  {samples[-1]}", flush=True)

    def feeder():
        wait_ready(pipe)
        tm = time.monotonic()
        k = 0
        for blk in audio_blocks(minutes):
            for i in range(0, len(blk) - FRAME + 1, FRAME):
                k += FRAME
                due = tm + k / SR
                d = due - time.monotonic()
                if d > 0:
                    time.sleep(d)
                pipe._put_frame((pl.two_way.CH_PEER, blk[i:i + FRAME], due))
                if stop.is_set():
                    return
        time.sleep(5.0)
        beat.done.emit()

    mode_timer = QTimer()
    mode_timer.setInterval(int(float(os.environ.get("TLT_LONG_TOGGLE_MIN", "10")) * 60 * 1000))  # 每 10 分鐘換一次一般／電影模式（使用者按工具列一樣走 bridge）
    def toggle():
        a = time.monotonic()
        bridge.toggleSubtitleMode()
        gaps["toggles"].append([round(a - t0, 1), round(time.monotonic() - a, 2)])  # 換模式本身花多久（主執行緒）

    mode_timer.timeout.connect(toggle)
    mode_timer.start()
    for fn in (heartbeat, sampler, feeder):
        threading.Thread(target=fn, name=f"Long-{fn.__name__}", daemon=True).start()
    app.exec()
    stop.set()
    samples.append({"t": round(time.monotonic() - t0, 1), **tree_mb(proc), "finals": finals["n"],
                    "cards": len(bridge._model._items), "qt_warn": qt["warn"]})
    res = {"kind": "meeting", "minutes": minutes, "finals": finals["n"], "backend": pipe._asr.backend_label,
           "mt": pipe._translator.current_backend_label(), "max_ui_gap_s": round(gaps["max"], 2),
           "ui_gaps_over_0_5s": gaps["over_0_5"], "ui_gaps_over_1s": gaps["over_1"], "ui_gaps": gaps["list"],
           "mode_toggles": gaps["toggles"], "qt": qt, "samples": samples,
           **summarize(samples, minutes)}
    pipe.shutdown()
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--film", type=float, default=0)
    ap.add_argument("--meeting", type=float, default=0)
    ap.add_argument("--make-only", action="store_true")
    a = ap.parse_args()
    if a.make_only:
        print(make_media(a.film or 120))
        return 0
    res = run_film(a.film) if a.film else run_meeting(a.meeting)
    out = ART / f"long_{res['kind']}_{int(res['minutes'])}.json"
    out.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    brief = {k: v for k, v in res.items() if k != "samples"}
    print("LONG_RESULT " + json.dumps(brief, ensure_ascii=False), flush=True)
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
