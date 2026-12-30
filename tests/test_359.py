"""v3.59 測試：長片與長會（藍圖 3.59，先量再決定）。

量測（tools/long_run_bench.py：2 小時影片、4 小時會議，真辨識＋真翻譯）：App 本身記憶體穩，AI 離線翻譯的子程式
4 小時 +74%（#75，llama-server 的句子快取）→ 先修洩漏（--cache-ram 0），再加藍圖說的兩件有感改善：
影片字幕顯示大約還要多久、關掉程式下次接著做（啟動時問，按了才做）。

全部在鎖螢幕能跑：假的 llama-server、PyAV 做的真影片檔、假的辨識引擎（真的切句流程 run_job）、真的字幕視窗（offscreen）。
舊版（3.58）沒有 --cache-ram、沒有剩餘時間、沒有接著做，整個失敗。執行：.\\.venv\\Scripts\\python.exe tests\\test_359.py
"""
from __future__ import annotations

import gc
import json
import os
import sys
import tempfile
import threading
import time
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

FAILS: list = []
SR = 16000
TMP = Path(tempfile.mkdtemp(prefix="tlt359_"))


def check(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  -> {str(detail)[:400]}" if not ok and detail != "" else ""), flush=True)
    if not ok:
        FAILS.append(name)


def pump(sec: float) -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.monotonic() + sec
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


# ---------------------------------------------------------------------------
def section_a():
    print("[A] #75 AI 離線翻譯不留句子快取（4 小時會議 +3.2 GB 的原因）")
    from app import local_mt

    check("AI 離線翻譯不留句子快取（--cache-ram 0）", getattr(local_mt, "CACHE_RAM_MIB", None) == 0)
    argv_file = TMP / "argv.json"
    os.environ["FAKE_LLAMA_MODE"] = "ok"
    os.environ["FAKE_LLAMA_ARGV"] = str(argv_file)
    srv = None
    try:
        srv = local_mt.LlamaServer([sys.executable, str(ROOT / "tests" / "fake_llama_server.py")], TMP / "x.gguf",
                                   ngl=0, threads=1, env_path=[], ready_timeout=15)
        args = json.loads(argv_file.read_text(encoding="utf-8"))
        i = args.index("--cache-ram") if "--cache-ram" in args else -1
        check("真的啟動參數有 --cache-ram 0", i >= 0 and args[i + 1] == "0", args)
        check("其他參數照舊（-c 4096、-np 2）", "-c" in args and args[args.index("-c") + 1] == "4096"
              and args[args.index("-np") + 1] == "2", args)
    except Exception as exc:  # noqa: BLE001
        check("假的 llama-server 啟動", False, exc)
    finally:
        os.environ.pop("FAKE_LLAMA_ARGV", None)
        if srv is not None:
            srv.stop()
    reg = (ROOT / "tests" / "test_bug_registry.py").read_text(encoding="utf-8")
    check("bug 登記表有 #75", "(75, " in reg)
    check("量測工具在（長片長會、快取）", (ROOT / "tools" / "long_run_bench.py").is_file()
          and (ROOT / "tools" / "llama_cache_bench.py").is_file())


# ---------------------------------------------------------------------------
def make_media(path: Path, seconds: float, marker_at: float = -1.0) -> None:
    """PyAV 做一部 .mkv（小畫面＋AAC）。marker_at：從這個時間開始一段大聲的 1 kHz（量跳過去準不準）。"""
    import av

    rate = 44100
    n = int(seconds * rate)
    t = np.arange(n) / rate
    a = (0.01 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    if marker_at >= 0:
        m = int(marker_at * rate)
        a[m:m + rate // 2] = (0.8 * np.sin(2 * np.pi * 1000 * t[: len(a[m:m + rate // 2])])).astype(np.float32)
    st = np.stack([a, a])
    with av.open(str(path), "w") as c:
        vst = c.add_stream("mpeg4", rate=1)
        vst.width, vst.height, vst.pix_fmt = 64, 48, "yuv420p"
        ast = c.add_stream("aac", rate=rate)
        ast.layout = "stereo"
        for i in range(0, st.shape[1] - 1023, 1024):
            fr = av.AudioFrame.from_ndarray(np.ascontiguousarray(st[:, i:i + 1024]), format="fltp", layout="stereo")
            fr.sample_rate, fr.pts, fr.time_base = rate, i, Fraction(1, rate)
            for p in ast.encode(fr):
                c.mux(p)
        for k in range(int(seconds)):
            img = av.VideoFrame.from_ndarray(np.zeros((48, 64, 3), np.uint8), format="rgb24")
            img.pts = k
            for p in vst.encode(img):
                c.mux(p)
        for p in ast.encode(None):
            c.mux(p)
        for p in vst.encode(None):
            c.mux(p)


class FakeSeg:
    """每 2 秒一句（影片時間的 [2k+0.2, 2k+1.8]），只有從這句開頭前就聽到聲音才講得出這句（跟真的切句器一樣：接著做時不會重出上一句）。"""

    def __init__(self):
        self.first_t = None
        self.k = None

    def push_frame(self, frame, t):
        if self.first_t is None:
            self.first_t = t - len(frame) / SR
            self.k = int(np.ceil((self.first_t - 0.2) / 2.0 - 1e-9))
        out = []
        while 2 * self.k + 2.0 <= t:
            out.append(SimpleNamespace(is_final=True, speculative=False, t_start=2 * self.k + 0.2, t_end=2 * self.k + 1.8,
                                       audio=np.zeros(10, np.float32), voiced_s=1.0))
            self.k += 1
        return out

    def flush_pending(self):
        return None


class FakeEngine:
    def __init__(self, folder: Path, target="zh-TW"):
        self.folder = Path(folder)
        self.target = target
        self.segs = []
        self._seen = []

    def problem(self):
        return ""

    def make_segmenter(self):
        self.segs.append(FakeSeg())
        self._seen = []
        return self.segs[-1]

    def transcribe(self, ev):
        return f"line {ev.t_start:.1f}", "en"

    def translate(self, text, lang):
        return "譯 " + text

    def target_language(self):
        return self.target

    def speaker(self, ev):  # 每 20 秒換一位：s0 s1 s0…
        sid = f"s{int(ev.t_start // 20) % 2}"
        self._seen.append(sid)
        return sid

    def resolve_speaker(self, sid):
        return sid

    def speaker_names(self):
        order = {}
        for s in self._seen:
            order.setdefault(s, len(order) + 1)
        return {s: f"語者 {order[s]}" for s in self._seen}

    def resume_dir(self):
        return self.folder / "video_resume"

    def transcript_dir(self):
        return self.folder / "transcripts"


def _srt_lines(path: Path) -> list:
    from app import subtitle_export

    return [e for e in subtitle_export.parse_srt(path.read_text(encoding="utf-8-sig"))] if hasattr(subtitle_export, "parse_srt") else []


def section_b():
    print("[B] 剩餘時間：照這次開始後的速度，暫停不算，太早不估")
    from app import video_subs as vs
    from app import video_subs_dialog as vd

    j = vs.VideoJob(Path("x.mkv"))
    check("VideoJob 會估剩餘時間", hasattr(j, "eta_s"))
    if not hasattr(j, "eta_s"):
        return
    j.state, j.started, j.progress = "running", 1000.0, 0.25
    check("做了 25% 用了 100 秒 → 約 300 秒", abs((j.eta_s(1100.0) or 0) - 300.0) < 0.5, j.eta_s(1100.0))
    j.paused_s = 50.0
    check("中間暫停 50 秒不算 → 約 150 秒", abs((j.eta_s(1100.0) or 0) - 150.0) < 0.5, j.eta_s(1100.0))
    j.paused_s = 0.0
    j.start_progress = 0.20
    check("接著做：從 20% 開始，100 秒做了 5% → 約 1500 秒", abs((j.eta_s(1100.0) or 0) - 1500.0) < 0.5, j.eta_s(1100.0))
    j.start_progress, j.progress = 0.0, 0.01
    check("太早（做不到 2%）不估", j.eta_s(1100.0) is None)
    j.progress = 0.5
    check("剛開始 5 秒不估", j.eta_s(1005.0) is None)
    j.state = "paused"
    check("暫停中不估", j.eta_s(1100.0) is None)
    j.state = "running"
    lab = vd.state_label(j, 1100.0)
    check("清單上顯示「約剩 N 分鐘」", "約剩 2 分鐘" in lab and "50%" in lab, lab)
    check("不到一分鐘", vd.eta_text(30) == "不到 1 分鐘", vd.eta_text(30))
    check("超過一小時寫小時", vd.eta_text(3 * 3600 + 5 * 60) == "約剩 3 小時 5 分", vd.eta_text(3 * 3600 + 5 * 60))
    # 真的排隊流程：暫停（即時監聽）的時間記下來
    eng = FakeEngine(TMP / "eta")
    q = vs.VideoQueue(lambda: eng, lambda job: None)
    job = vs.VideoJob(Path("y.mkv"))
    job.state, job.started = "running", time.monotonic()
    q.set_gate(ready=True, listening=True)
    t = threading.Thread(target=q._gate, args=(job,), daemon=True)
    t.start()
    time.sleep(0.6)
    q.set_gate(listening=False)
    t.join(3)
    check("排隊流程：暫停的秒數記在 paused_s", 0.4 < job.paused_s < 3.0 and job.state == "running", (job.paused_s, job.state))


def section_c():
    print("[C] 關掉程式下次接著做：真的影片檔、run_job、進度檔")
    from app import video_subs as vs

    if not hasattr(vs, "pending_checkpoints"):
        check("有接著做", False)
        return
    folder = TMP / "c"
    folder.mkdir()
    media = folder / "meeting.mkv"
    make_media(media, 60.0, marker_at=30.0)
    # 1) 從頭到尾一次做完（對照）
    eng0 = FakeEngine(folder / "ref")
    ref = vs.VideoJob(media)
    vs.run_job(ref, eng0)
    ref_srt = ref.out_path.read_text(encoding="utf-8-sig") if ref.out_path else ""
    check("對照：一次做完", ref.state == "done" and ref.lines >= 28, (ref.state, ref.lines, ref.error))
    ref.out_path.unlink()
    for p in (folder / "ref" / "transcripts").glob("*"):
        p.unlink()
    # 2) 做到一半關程式（keep_checkpoint + cancel，跟 VideoQueue.close 一樣）
    eng = FakeEngine(folder)
    job = vs.VideoJob(media)

    def gate(j):
        if j.lines >= 12:
            j.keep_checkpoint = True
            j.cancel.set()

    vs.run_job(job, eng, gate=gate)
    pend = vs.pending_checkpoints(eng.resume_dir())
    check("關程式：狀態是取消，沒有留半個 .srt", job.state == "cancelled" and not list(folder.glob("*.srt")), job.state)
    check("關程式：進度存下來（一份）", len(pend) == 1, pend)
    if not pend:
        return
    ck = pend[0]
    check("進度：存到最後一句的結尾", abs(ck["pos_s"] - (2 * 11 + 1.8)) < 0.01 and len(ck["lines"]) == 12, (ck["pos_s"], len(ck["lines"])))
    check("進度檔沒有寫到影片旁邊（只在程式自己的資料夾）", not [p for p in folder.glob("*.json")])
    # 3) 下次接著做
    eng2 = FakeEngine(folder)
    job2 = vs.VideoJob(media, resume=ck)
    vs.run_job(job2, eng2)
    check("接著做：做完", job2.state == "done", (job2.state, job2.error))
    first_t = eng2.segs[-1].first_t if eng2.segs else None
    check("接著做：從上次停的地方開始讀（不是從頭）", first_t is not None and abs(first_t - ck["pos_s"]) < 0.05, first_t)
    srt = job2.out_path.read_text(encoding="utf-8-sig") if job2.out_path else ""
    check("接著做：整部字幕跟一次做完的一模一樣（沒有重複、沒有漏）", srt == ref_srt and srt.count("-->") == ref.lines,
          (srt.count("-->"), ref.lines))
    check("做完：進度檔刪掉", not vs.pending_checkpoints(eng2.resume_dir()))
    rows = [json.loads(x) for x in job2.transcript_path.read_text(encoding="utf-8").splitlines()][1:] if job2.transcript_path else []
    spk = [r["speaker"] for r in rows]
    check("逐字稿也是整部", len(rows) == ref.lines, len(rows))
    check("講者：上次的是語者 1、2，這次的從 3 開始（同一個人可能分成兩位，說明裡寫了）",
          spk[:10] == ["語者 1"] * 10 and spk[10:12] == ["語者 2"] * 2 and set(spk[12:]) <= {"語者 2", "語者 3", "語者 4"}
          and "語者 3" in spk[12:], spk)
    # 4) 使用者自己取消 → 不留進度
    eng3 = FakeEngine(folder)
    job3 = vs.VideoJob(media)
    vs.run_job(job3, eng3, gate=lambda j: j.cancel.set() if j.lines >= 3 else None)
    check("使用者自己按取消：不留進度", job3.state == "cancelled" and not vs.pending_checkpoints(eng3.resume_dir()))
    # 5) 每 CHECKPOINT_EVERY 句存一次（程式當掉也只差幾句）
    job4 = vs.VideoJob(media)
    seen = []

    def gate4(j):
        if j.lines == vs.CHECKPOINT_EVERY + 1 and not seen:
            seen.append(vs.pending_checkpoints(eng3.resume_dir()))
            j.cancel.set()  # 當掉：沒有 keep_checkpoint，但定期存的那份…

    real_drop = vs.drop_checkpoint
    vs.drop_checkpoint = lambda folder, media: None  # 模擬當掉：取消時不會走到刪除
    try:
        vs.run_job(job4, eng3, gate=gate4)
    finally:
        vs.drop_checkpoint = real_drop
    got = seen[0] if seen else []
    check(f"每 {vs.CHECKPOINT_EVERY} 句自動存一次（當掉也接得上）", len(got) == 1 and len(got[0]["lines"]) == vs.CHECKPOINT_EVERY,
          [len(g["lines"]) for g in got])
    # 6) 影片改過 → 不接（重新做），進度檔刪掉
    vs.save_checkpoint(eng3.resume_dir(), vs.VideoJob(media, duration_s=60.0), [], [], 10.0, "zh-TW", 0)
    os.utime(media, (time.time(), time.time() + 100))
    check("影片改過（修改時間不同）→ 不接，舊進度刪掉", not vs.pending_checkpoints(eng3.resume_dir())
          and not list(eng3.resume_dir().glob("*.json")))
    # 7) 目標語言換了 → 從頭做
    j5 = vs.VideoJob(media, duration_s=60.0)
    vs.save_checkpoint(eng3.resume_dir(), j5, [], [], 40.0, "ja", 0)
    ck5 = vs.pending_checkpoints(eng3.resume_dir())[0]
    eng5 = FakeEngine(folder)
    j5b = vs.VideoJob(media, resume=ck5)
    vs.run_job(j5b, eng5)
    check("目標語言換了：從頭做（不混兩種語言）", j5b.state == "done" and eng5.segs[-1].first_t < 0.1 and j5b.lines == ref.lines,
          (j5b.state, eng5.segs[-1].first_t if eng5.segs else None, j5b.lines))
    # 8) 讀聲音從指定時間開始：30.0 秒的標記出現在 29.5 秒開始讀的第 0.5 秒
    a = np.concatenate(list(vs.iter_audio_16k(media, start_s=29.5)))
    hit = int(np.argmax(np.abs(a) > 0.3))
    check("從 29.5 秒開始讀：30 秒的聲音在第 0.5 秒（±30 ms）", abs(hit / SR - 0.5) < 0.03, hit / SR)
    check("從頭讀照舊", abs(len(np.concatenate(list(vs.iter_audio_16k(media)))) / SR - 60.0) < 0.2)


def section_d():
    print("[D] 排隊中的影片關程式也記下來")
    from app import video_subs as vs

    folder = TMP / "d"
    folder.mkdir()
    media = folder / "a.mkv"
    make_media(media, 20.0)
    eng = FakeEngine(folder)
    q = vs.VideoQueue(lambda: eng, lambda job: None)
    q.set_gate(ready=False)  # 模型還沒好：排著等
    q.add([media])
    time.sleep(0.3)
    q.close()
    pend = vs.pending_checkpoints(eng.resume_dir())
    check("還沒開始做的也記下來（從 0 開始）", len(pend) == 1 and pend[0]["pos_s"] == 0.0, pend)
    q2 = vs.VideoQueue(lambda: eng, lambda job: None)
    jobs = q2.add([], resumes=pend)
    check("用進度加回排隊：帶著上次的進度", len(jobs) == 1 and jobs[0].resume is not None)
    q2.close()


def section_e():
    print("[E] 真的字幕視窗：啟動時問一次，按了才接著做，不用了就刪")
    import app.config as cfg_mod
    from app import hotkeys as hk
    from app import i18n
    from app import video_subs as vs

    try:
        from PySide6.QtWidgets import QApplication

        from app.ui_overlay import create_overlay_engine
    except Exception as exc:  # noqa: BLE001
        check("Qt 可以用", False, exc)
        return
    app = QApplication.instance() or QApplication(sys.argv)
    folder = TMP / "e"
    folder.mkdir()
    media = folder / "project review.mkv"
    make_media(media, 20.0)
    eng = FakeEngine(folder)
    engine = bridge = win = None
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.whats_new_seen = "9.99"
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        bridge.set_file_engine(lambda: eng)
        win.show()
        pump(0.3)
        bridge._notice = None
        bridge._notice_queue.clear()
        check("沒有進度：不問", bridge.offer_video_resume() is False and bridge.noticeText == "")
        vs.save_checkpoint(eng.resume_dir(), vs.VideoJob(media, duration_s=20.0),
                           [vs.SubtitleEntry(0.2, 1.8, "line 0.2", "譯 line 0.2", "", "en")], ["g0:s0"], 1.8, "zh-TW", 0)
        check("有進度：問一次", bridge.offer_video_resume() is True)
        check("提示寫檔名和做到幾 %", "project review.mkv" in bridge.noticeText and "9%" in bridge.noticeText, bridge.noticeText)
        check("按鈕是「接著做」", bridge.noticeAction == "接著做", bridge.noticeAction)
        check("還沒按：沒有開始做", bridge._video_queue is None or not bridge._video_queue.jobs)
        bridge.acceptNotice()
        q = bridge._video_queue
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not (q and q.jobs and q.jobs[0].state == "done"):
            pump(0.1)
        job = q.jobs[0] if q and q.jobs else None
        check("按了「接著做」：從進度接著做完", job is not None and job.state == "done" and job.resume is not None,
              (job.state, job.error) if job else None)
        check("接著做：從 1.8 秒開始讀", eng.segs and abs(eng.segs[-1].first_t - 1.8) < 0.05,
              eng.segs[-1].first_t if eng.segs else None)
        check("通知列收起來", bridge.noticeText == "")
        # 不用了 → 刪掉
        vs.save_checkpoint(eng.resume_dir(), vs.VideoJob(media, duration_s=20.0), [], [], 5.0, "zh-TW", 0)
        bridge._notice_shown.discard("video_resume")
        bridge.offer_video_resume()
        bridge.dismissNotice()
        check("按「不用了」：進度刪掉，不再問", not list(eng.resume_dir().glob("*.json")) and bridge.noticeText == "")
        # 英文介面
        vs.save_checkpoint(eng.resume_dir(), vs.VideoJob(media, duration_s=20.0), [], [], 5.0, "zh-TW", 0)
        bridge._notice_shown.discard("video_resume")
        bridge.setUiLanguage("en")
        bridge.offer_video_resume()
        check("英文介面：提示和按鈕沒有中文", not i18n.has_cjk(bridge.noticeText) and not i18n.has_cjk(bridge.noticeAction),
              (bridge.noticeText, bridge.noticeAction))
        bridge.dismissNotice()
        bridge.setUiLanguage("zh")
    finally:
        i18n.set_language("zh")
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


def section_f():
    print("[F] 接線與文字")
    ent = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    check("啟動時問要不要接著做", "bridge.offer_video_resume()" in ent)
    pl = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    check("App 的影片引擎有進度資料夾（在使用者資料夾）", "def resume_dir" in pl and 'USER_DATA_DIR / "video_resume"' in pl)
    en = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))["strings"]
    for k in ("不到 1 分鐘", "約剩 {m} 分鐘", "約剩 {h} 小時 {m} 分", "排隊中（從 {p}% 接著做）", "接著做"):
        check(f"英文表有「{k}」", k in en)


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    section_e()
    section_f()
    print(f"failed {len(FAILS)}: {FAILS}" if FAILS else "", flush=True)
    print("ALL_V359_PASSED" if not FAILS else "SOME_V359_FAILED")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
