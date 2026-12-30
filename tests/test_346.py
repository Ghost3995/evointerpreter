"""v3.46 測試：影片檔雙語字幕（影片檔一鍵雙語字幕：拖入影片檔，背景整部翻完存成同名 .srt
（PotPlayer 自動載入）；讀聲音用已打包的 PyAV）

全部在鎖著的螢幕也能跑：
A 純邏輯：哪些檔案算影片、輸出檔名（同名 .srt；已經有就不覆蓋）、字幕時間（不重疊、最短最長）、寫檔（BOM、CRLF、雙語）。
B 真的影片檔：用 PyAV 做一部有畫面、有 AAC 聲音（Windows 語音合成的真人句子）的 .mkv 和 .mp4，讀回來的聲音跟原本一樣，
  切出來的句數跟直接切原始聲音一樣。
C 背景排隊：真的切句器＋假辨識、假翻譯：整部做完存成同名 .srt、時間落在講話的地方；模型沒準備好先等；
  即時監聽時暫停、停止後接著做；取消不留檔；已經有 .srt 就另存不覆蓋；紀錄沒有檔名也沒有句子（U15）。
D 真的辨識：真的 Whisper（App 的 pipeline.file_engine：同一套過濾、繁體轉換）把影片裡的英文句子聽出來，譯文寫進 .srt；
  雲端辨識不做（整部影片的聲音不送雲端）。
E 真視窗：字幕視窗收到拖放（送真的 Qt 拖放事件，兩種模式）→ 打開進度視窗、加入排隊；不是影片的檔案不收；
  系統匣有入口；進度視窗是一般視窗（不卡住字幕，#70）、記住位置（U35）。
舊版（3.45）沒有這些：A 就失敗。
"""
from __future__ import annotations

import gc
import warnings
import logging
import os
import sys
import tempfile
import threading
import time
from fractions import Fraction
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QAction, QDragEnterEvent, QDragMoveEvent, QDropEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import hotkeys as hk  # noqa: E402

try:
    from app import video_subs as vs
except ImportError:  # 3.45 以前沒有
    vs = None

_tmp = tempfile.TemporaryDirectory()
TMP = Path(_tmp.name)
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = TMP / "ud", TMP / "ud" / "config.json"
(TMP / "ud").mkdir()
SR = 16000
SENTENCES = ["We will ship the new camera next week.", "Please check the firmware before Friday.",
             "The meeting room booking is confirmed."]

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def pump(sec):
    app = QApplication.instance()
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_until(pred, sec=10.0):
    end = time.time() + sec
    while time.time() < end:
        QApplication.instance().processEvents()
        if pred():
            return True
        time.sleep(0.02)
    return bool(pred())


# ---------------------------------------------------------------- 素材
_speech = None


def speech() -> np.ndarray:
    """Windows 語音合成的三句英文（16 kHz），句子中間有停頓。"""
    global _speech
    if _speech is None:
        import test_e2e_speech as e2e

        parts = []
        for i, s in enumerate(SENTENCES):
            a = e2e.synth(TMP, "Microsoft Zira Desktop", [s], f"s{i}")
            parts.append(a)
        _speech = np.concatenate(parts)  # synth 前後各留了 0.5 秒、2 秒靜音
    return _speech


def make_media(path: Path, audio16: np.ndarray, video: bool = True, rate: int = 44100) -> None:
    """用 PyAV 做一部真的影片檔：小畫面（mpeg4）＋ AAC 立體聲（44.1 kHz，跟一般影片一樣，讀的時候要重新取樣）。"""
    import av

    n = int(len(audio16) * rate / SR)
    a = np.interp(np.linspace(0, len(audio16) - 1, n), np.arange(len(audio16)), audio16).astype(np.float32)
    stereo = np.stack([a, a * 0.8])
    with av.open(str(path), "w") as c:
        vst = None
        if video:
            vst = c.add_stream("mpeg4", rate=5)
            vst.width, vst.height, vst.pix_fmt = 64, 48, "yuv420p"
        ast = c.add_stream("aac", rate=rate)
        ast.layout = "stereo"
        step = 1024
        for i in range(0, stereo.shape[1], step):
            chunk = np.ascontiguousarray(stereo[:, i:i + step])
            fr = av.AudioFrame.from_ndarray(chunk, format="fltp", layout="stereo")
            fr.sample_rate, fr.pts, fr.time_base = rate, i, Fraction(1, rate)
            for p in ast.encode(fr):
                c.mux(p)
        for p in ast.encode(None):
            c.mux(p)
        if vst is not None:
            secs = len(audio16) / SR
            for k in range(int(secs * 5)):
                img = np.full((48, 64, 3), (k * 7) % 255, np.uint8)
                vf = av.VideoFrame.from_ndarray(img, format="rgb24")
                vf.pts = k
                for p in vst.encode(vf):
                    c.mux(p)
            for p in vst.encode(None):
                c.mux(p)


# ---------------------------------------------------------------- A 純邏輯
def section_logic():
    print("[A] 純邏輯：檔案、檔名、字幕時間、寫檔")
    check("有影片檔雙語字幕（app/video_subs.py）", vs is not None, "3.45 以前沒有")
    if vs is None:
        return
    d = TMP / "a"
    d.mkdir()
    for name in ("movie.mkv", "clip.MP4", "talk.mp3", "notes.txt", "movie.srt"):
        (d / name).write_bytes(b"x")
    check("影片、聲音檔算（大小寫都可以），文字檔、字幕檔不算",
          [vs.is_media(d / n) for n in ("movie.mkv", "clip.MP4", "talk.mp3", "notes.txt", "movie.srt")] == [True, True, True, False, False])
    check("不存在的檔案不算", not vs.is_media(d / "nothing.mp4"))
    check("沒有同名字幕 → 同名 .srt（PotPlayer 自動載入）", vs.output_path(d / "clip.MP4", "zh-TW") == d / "clip.srt")
    check("已經有同名 .srt（可能是使用者自己的）→ 另存「片名.目標語言.srt」", vs.output_path(d / "movie.mkv", "zh-TW") == d / "movie.zh-TW.srt")
    (d / "movie.zh-TW.srt").write_bytes(b"x")
    check("那個也有了 → 加 (2)，永遠不覆蓋", vs.output_path(d / "movie.mkv", "zh-TW") == d / "movie.zh-TW (2).srt")

    E = vs.SubtitleEntry
    es = vs.build_entries([E(5.0, 5.3, "b", "乙"), E(1.0, 1.4, "a", "甲"), E(5.5, 20.0, "c", "丙"), E(30.0, 31.0, " ", "")])
    check("依時間排好、空句不要", [e.original for e in es] == ["a", "b", "c"], [e.original for e in es])
    check("時間是影片時間（不從 0 重算）", es[0].start == 1.0)
    check("太短的拉到最短顯示時間", abs(es[0].end - (1.0 + vs.subtitle_export.MIN_DURATION_S)) < 1e-6, es[0].end)
    check("不跟下一句重疊", es[1].end <= es[2].start - vs.subtitle_export.GAP_S + 1e-6, (es[1].end, es[2].start))
    check(f"太長的最多顯示 {vs.MAX_LINE_S:.0f} 秒", es[2].end == 5.5 + vs.MAX_LINE_S, es[2].end)
    out = d / "w.srt"
    vs.write_srt(es, out)
    raw = out.read_bytes()
    txt = raw.decode("utf-8-sig")
    check("UTF-8 有 BOM、Windows 換行（舊播放器也讀得到）", raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw)
    check("雙語：譯文在上、原文在下（跟逐字稿匯出一樣），時間格式對", "00:00:01,000 --> 00:00:02,200\r\n甲\r\na" in txt, txt[:120])
    check("沒有講者名字", "【" not in txt)
    try:
        vs.write_srt(es, out)
        check("寫檔時已經有同名檔 → 不覆蓋", False)
    except FileExistsError:
        check("寫檔時已經有同名檔 → 不覆蓋", out.read_bytes() == raw and not (d / "w.srt.part").exists())


# ---------------------------------------------------------------- B 真的影片檔
def section_decode():
    print("[B] 真的影片檔（PyAV 做的 .mkv／.mp4，AAC 44.1 kHz 立體聲）")
    if vs is None:
        check("讀得了影片", False)
        return
    from app.vad_asr import FRAME_SAMPLES, UtteranceSegmenter

    a = speech()
    for ext in (".mkv", ".mp4"):
        p = TMP / f"talk{ext}"
        make_media(p, a)
        got = np.concatenate(list(vs.iter_audio_16k(p)))
        dur = vs.media_duration(p)
        check(f"{ext}：影片長度讀得到（{dur:.1f} 秒 ≈ {len(a) / SR:.1f}）", abs(dur - len(a) / SR) < 0.6, dur)
        check(f"{ext}：讀回來是 16 kHz 單聲道、長度一樣", abs(len(got) - len(a)) < SR * 0.2, (len(got), len(a)))
        best = 0.0
        m = min(len(got), len(a)) - 4000
        for lag in range(0, 3000, 8):  # AAC 有編碼延遲：找對齊後的相關
            x, y = got[lag:lag + m], a[:m]
            best = max(best, float(np.corrcoef(x, y)[0, 1]))
        check(f"{ext}：聲音內容一樣（相關 {best:.3f}）", best > 0.95, best)

    def count(audio):
        seg = UtteranceSegmenter(vs.interim_free(cfg_mod.AppConfig()))
        n = 0
        for i in range(0, len(audio) - FRAME_SAMPLES + 1, FRAME_SAMPLES):
            n += sum(1 for e in seg.push_frame(audio[i:i + FRAME_SAMPLES], i / SR) if e.is_final)
        return n

    got = np.concatenate(list(vs.iter_audio_16k(TMP / "talk.mkv")))
    n_raw, n_got = count(np.concatenate([a, np.zeros(SR * 2, np.float32)])), count(np.concatenate([got, np.zeros(SR * 2, np.float32)]))
    check(f"切出來的句數跟直接切原始聲音差不多（{n_got} / {n_raw}，{len(SENTENCES)} 句話）", abs(n_raw - n_got) <= 1 and n_got >= len(SENTENCES),
          (n_raw, n_got))
    try:
        list(vs.iter_audio_16k(TMP / "a" / "notes.txt"))
        check("不是影片的檔案 → 讀取失敗（不會當掉）", False)
    except Exception:
        check("不是影片的檔案 → 讀取失敗（不會當掉）", True)


# ---------------------------------------------------------------- C 背景排隊
class FakeEngine:
    def __init__(self, delay=0.0, problem=""):
        self.delay, self._problem, self.calls = delay, problem, []

    def problem(self):
        return self._problem

    def make_segmenter(self):
        from app.vad_asr import UtteranceSegmenter

        return UtteranceSegmenter(vs.interim_free(cfg_mod.AppConfig()))

    def transcribe(self, ev):
        time.sleep(self.delay)
        self.calls.append((ev.t_start, ev.t_end))
        return f"Secret line {len(self.calls)}.", "en"

    def translate(self, text, lang):
        return "譯：" + text

    def target_language(self):
        return "zh-TW"


class Changes:
    def __init__(self):
        self.seen = []
        self.lock = threading.Lock()

    def __call__(self, job):
        with self.lock:
            self.seen.append(job.state)


def section_queue():
    print("[C] 背景排隊（真的切句器、假辨識、假翻譯）")
    if vs is None:
        check("有排隊", False)
        return
    d = TMP / "c"
    d.mkdir()
    src = TMP / "talk.mkv"
    vids = []
    for name in ("one.mkv", "two.mkv", "three.mkv"):
        (d / name).write_bytes(src.read_bytes())
        vids.append(d / name)
    (d / "two.srt").write_text("my own subtitles", encoding="utf-8")

    rec = logging.getLogger("tlt.video")
    rec.setLevel(logging.INFO)
    msgs = []

    class H(logging.Handler):
        def emit(self, r):
            msgs.append(r.getMessage())

    h = H()
    rec.addHandler(h)
    eng = FakeEngine(delay=0.15)
    ch = Changes()
    q = vs.VideoQueue(lambda: eng, ch)
    try:
        added = q.add([vids[0], d / "nothing.txt", vids[0]])
        check("只加影片、同一部不重複加", len(added) == 1 and len(q.jobs) == 1)
        time.sleep(0.6)
        check("模型還沒準備好 → 等（不開始）", q.jobs[0].state == "waiting" and not eng.calls, (q.jobs[0].state, len(eng.calls)))
        q.set_gate(ready=True, listening=False)
        job = q.jobs[0]
        ok = wait_until(lambda: job.state in ("done", "failed"), 30)
        check("準備好 → 整部做完", ok and job.state == "done", (job.state, job.error))
        out = d / "one.srt"
        check("存成同名 .srt", job.out_path == out and out.exists())
        txt = out.read_text(encoding="utf-8-sig") if out.exists() else ""
        check(f"每句都有（{job.lines} 句）、雙語", len(SENTENCES) <= job.lines <= len(SENTENCES) + 1 and "Secret line 1." in txt and "譯：Secret line 3." in txt, txt[:200])
        a = speech()
        voiced = np.abs(a) > 0.02
        idx = np.flatnonzero(voiced)
        first, last = idx[0] / SR, idx[-1] / SR
        starts = [c[0] for c in eng.calls]
        check("字幕時間落在講話的地方（影片時間）", all(first - 0.6 <= s <= last + 0.6 for s in starts) and starts == sorted(starts), (first, last, starts))

        # 監聽時暫停、停止後接著做；已有 .srt 不覆蓋
        eng.calls.clear()
        eng.delay = 0.6
        q.add([vids[1]])
        job2 = q.jobs[-1]
        wait_until(lambda: job2.state == "running" and len(eng.calls) >= 1, 20)
        q.set_gate(listening=True)
        n0 = len(eng.calls)
        ok = wait_until(lambda: job2.state == "paused", 5)
        time.sleep(1.5)
        check("開始即時監聽 → 影片字幕暫停（辨識不再被呼叫）", ok and len(eng.calls) <= n0 + 1, (job2.state, n0, len(eng.calls)))
        q.set_gate(listening=False)
        ok = wait_until(lambda: job2.state == "done", 30)
        check("停止監聽 → 從暫停的那句接著做完", ok and job2.lines == q.jobs[0].lines, (job2.state, job2.lines))
        check("原本的 two.srt（使用者的）沒有被動", (d / "two.srt").read_text(encoding="utf-8") == "my own subtitles")
        check("另存 two.zh-TW.srt", job2.out_path == d / "two.zh-TW.srt" and job2.out_path.exists())
        check("狀態有經過 暫停 → 翻譯中", "paused" in ch.seen)

        # 取消
        eng.calls.clear()
        q.add([vids[2]])
        job3 = q.jobs[-1]
        wait_until(lambda: len(eng.calls) >= 1, 20)
        q.cancel(job3)
        ok = wait_until(lambda: job3.state == "cancelled", 10)
        check("取消 → 停下來、不留 .srt（也沒有 .part）", ok and not (d / "three.srt").exists() and not list(d.glob("*.part")), job3.state)

        # 沒有人講話、不能做
        silent = d / "silent.mkv"
        make_media(silent, np.zeros(SR * 4, np.float32))
        q.add([silent])
        js = q.jobs[-1]
        wait_until(lambda: js.state in ("done", "failed"), 20)
        check("整部沒有人講話 → 失敗並說明，不寫空字幕", js.state == "failed" and "沒有聽到" in js.error and not (d / "silent.srt").exists(), (js.state, js.error))
    finally:
        q.close()
        rec.removeHandler(h)
    q2 = vs.VideoQueue(lambda: FakeEngine(problem="影片檔只用本機語音辨識"), lambda j: None)
    q2.set_gate(ready=True, listening=False)
    (d / "four.mkv").write_bytes(src.read_bytes())
    j4 = q2.add([d / "four.mkv"])[0]
    wait_until(lambda: j4.state == "failed", 10)
    check("引擎說不能做（例如雲端辨識）→ 失敗並帶原因", j4.state == "failed" and "本機" in j4.error, (j4.state, j4.error))
    q2.close()
    joined = "\n".join(msgs)
    check("紀錄沒有檔名、沒有句子（U15）", "one.mkv" not in joined and "Secret" not in joined and "two" not in joined and "four" not in joined and "Video subtitles done" in joined,
          [m for m in msgs if "ideo" in m][:3])


# ---------------------------------------------------------------- D 真的辨識
class FakeTranslator:
    def translate(self, text, detected_lang="auto", is_interim=False):
        return "<" + text + ">"


def section_real_asr():
    print("[D] 真的 Whisper 經過 App 的辨識路線（pipeline.file_engine）")
    if vs is None:
        check("有 file_engine", False)
        return
    from app import pipeline as pl

    QApplication.instance() or QApplication(sys.argv)
    cfg = cfg_mod.AppConfig(source_language="en", target_language="zh-TW", whisper_model="small", whisper_device="auto",
                            whisper_compute_type="int8_float16", enable_speaker_diarization=False, speaker_change_split=False)
    pipe = pl.TranslationPipeline(cfg)
    eng = pipe.file_engine()
    check("模型還沒載入 → 說還沒準備好", "還沒準備好" in eng.problem(), eng.problem())
    cloud = pl.TranslationPipeline(cfg_mod.AppConfig(asr_provider="openai_compatible_stt")).file_engine()
    check("雲端辨識 → 不做，說明整部影片的聲音不送雲端（不自己改設定，U1）", "雲端" in cloud.problem() and "本機" in cloud.problem())
    t0 = time.monotonic()
    pipe._asr.warmup()
    print(f"    [ASR] {pipe._asr.backend_label} loaded in {time.monotonic() - t0:.1f}s")
    pipe._translator = FakeTranslator()
    eng = pipe.file_engine()
    check("載入後可以做", eng.problem() == "", eng.problem())
    d = TMP / "d"
    d.mkdir()
    p = d / "real.mp4"
    p.write_bytes((TMP / "talk.mp4").read_bytes())
    job = vs.VideoJob(p)
    vs.run_job(job, eng)
    check("整部做完", job.state == "done", (job.state, job.error))
    txt = (d / "real.srt").read_text(encoding="utf-8-sig") if (d / "real.srt").exists() else ""
    low = txt.lower()
    hits = sum(1 for w in ("camera", "firmware", "friday", "meeting", "confirmed") if w in low)
    check(f"聽得出影片裡的句子（關鍵字 {hits}/5）", hits >= 4, txt[:300])
    check("譯文寫在原文下一行（雙語）", "<" in txt and ">" in txt)
    check(f"{len(SENTENCES)} 句話 → {job.lines} 條字幕", len(SENTENCES) <= job.lines <= len(SENTENCES) + 1, job.lines)

    # 中文影片、目標繁中：原文轉繁體，同一種語言不重複寫兩行
    class ZhAsr:
        def __init__(self, real):
            self.real, self._model = real, real._model

        def transcribe(self, audio, **kw):
            return "这个会议记录可以自动生成字幕", "zh"

    pipe._asr = ZhAsr(pipe._asr)
    pipe._translator = type("Same", (), {"translate": lambda self, t, detected_lang="auto", is_interim=False: t})()
    ev = type("Ev", (), {"audio": np.zeros(SR, np.float32), "voiced_s": 1.0, "breath_s": 0.0, "silero_s": -1.0})()
    text, lang = pipe.file_engine().transcribe(ev)
    check("中文原文轉成目標的繁體（跟即時字幕同一條路）", text == "這個會議記錄可以自動生成字幕" and lang == "zh", (text, lang))
    pipe._asr = pipe._asr.real
    del pipe
    gc.collect()


# ---------------------------------------------------------------- E 真視窗
def _drop(win, paths):
    warnings.simplefilter("ignore", DeprecationWarning)
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    pos = QPoint(win.width() // 2, win.height() // 2)
    app = QApplication.instance()
    acts = Qt.DropAction.CopyAction
    app.sendEvent(win, QDragEnterEvent(pos, acts, md, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
    app.sendEvent(win, QDragMoveEvent(pos, acts, md, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
    ev = QDropEvent(QPointF(pos), acts, md, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    app.sendEvent(win, ev)
    app.processEvents()


def section_window():
    print("[E] 真視窗：拖放到字幕視窗（兩種模式）、系統匣、進度視窗")
    if vs is None:
        check("視窗有影片字幕", False)
        return
    from app.ui_overlay import create_overlay_engine

    app = QApplication.instance() or QApplication(sys.argv)
    engine = bridge = win = None
    eng = FakeEngine(delay=0.05)
    d = TMP / "e"
    d.mkdir()
    for name in ("n1.mkv", "c1.mkv"):
        (d / name).write_bytes((TMP / "talk.mkv").read_bytes())
    (d / "readme.txt").write_text("x", encoding="utf-8")
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.subtitle_mode = False
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_file_engine(lambda: eng)
        bridge.set_ready_state(True)
        win.show()
        pump(0.4)
        act = bridge.findChild(QAction, "trayVideoSubs")
        check("系統匣有「🎬 影片檔雙語字幕」", act is not None and "影片" in act.text())
        _drop(win, [d / "readme.txt"])
        check("拖進來的不是影片 → 不收、狀態列說明", bridge._video_dlg is None and "不是影片" in bridge._status_text, bridge._status_text)
        for mode, name in (("一般模式", "n1.mkv"), ("電影模式", "c1.mkv")):
            if mode == "電影模式":
                bridge.toggleSubtitleMode()
                pump(0.5)
            _drop(win, [d / name, d / "readme.txt"])
            dlg = bridge._video_dlg
            names = [j.name for j in (bridge._video_queue.jobs if bridge._video_queue else [])]
            check(f"{mode}：拖放影片到字幕視窗 → 打開進度視窗、加入排隊（文字檔不收）", dlg is not None and dlg.isVisible() and name in names
                  and "readme.txt" not in names, names)
        dlg = bridge._video_dlg
        check("進度視窗是一般視窗（不卡住字幕，#70）", dlg is not None and not dlg.isModal())
        check("進度視窗記住位置與大小（U35）", dlg is not None and dlg.property("tltWindowMemoryKey") == "VideoSubsDialog")
        jobs = bridge._video_queue.jobs
        ok = wait_until(lambda: all(j.state == "done" for j in jobs), 40)
        check("背景做完兩部", ok, [(j.name, j.state, j.error) for j in jobs])
        check("做完狀態列說存好了", "影片字幕完成" in bridge._status_text, bridge._status_text)

        def rows():
            return [dlg.table.item(r, 1).text() for r in range(dlg.table.rowCount())]

        # 工作狀態在背景執行緒先變成 done，表格要等訊號送到才更新：電腦忙的時候會差一點點
        wait_until(lambda: all("完成" in t for t in rows()), 5)
        row_texts = rows()
        check("進度視窗顯示完成與句數", all("完成" in t for t in row_texts) and len(row_texts) == 2, row_texts)
        (d / "n2.mkv").write_bytes((TMP / "talk.mkv").read_bytes())
        bridge.set_running_state(True)
        n = dlg.add_paths([str(d / "n2.mkv")])
        pump(0.6)
        j = bridge._video_queue.jobs[-1]
        check("監聽中加進來 → 等待、說明會在停止監聽後做", n == 1 and j.state == "waiting" and "停止監聽" in dlg.lbl_wait.text() and dlg.lbl_wait.isVisible(),
              (j.state, dlg.lbl_wait.text()))
        bridge.set_running_state(False)
        check("停止監聽 → 開始做", wait_until(lambda: j.state == "done", 30), j.state)
        dlg.close()
        check("關掉進度視窗不影響排隊（背景照做）", bridge._video_queue is not None)
        q = bridge._video_queue
        bridge.cleanup()
        check("關程式 → 排隊停掉", bridge._video_queue is None and (q._thread is None or not q._thread.is_alive()))
    finally:
        if bridge is not None:
            bridge.cleanup()
        if win is not None:
            win.hide()
        win = None
        pump(0.2)
        engine = None  # noqa: F841
        if bridge is not None:
            bridge.deleteLater()
            app.processEvents()
        bridge = None
        gc.collect()
    qml = (ROOT / "app" / "qml" / "SubtitleOverlay.qml").read_text(encoding="utf-8")
    check("拖放區在整個視窗（兩種模式共用一個）", "id: videoDropArea" in qml and "bridge.translateVideoFiles(drop.urls)" in qml)


def main():
    QApplication.instance() or QApplication(sys.argv)
    for section in (section_logic, section_decode, section_queue, section_real_asr, section_window):
        try:
            section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    print("ALL_V346_PASSED" if OK else "V346_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
