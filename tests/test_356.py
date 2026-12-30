"""v3.56 測試：會議錄影轉逐字稿（藍圖 3.56：「把 Teams 錄影或錄音檔拖進來，整場辨識、分講者，存成逐字稿中心的一場；
有設定 LLM 就附摘要與待辦」；只處理使用者自己拿到的檔案，不自動錄任何人）。

講者怎麼分先量過（tools/video_speaker_bench.py，真的 AMI 會議錄音 4 場、各 300 秒、App 的切句器＋聲紋）：
即時「會議」比對平均 F 0.80（分太多人：3 人分成 9 位）、「影片」比對 0.86、整部一起分群 0.86（沒有比較好）
→ 用「影片」比對（跟即時監聽影片來源同一套），整部分群沒採用；名字一律「語者 N」（依出現順序，不用電影的「旁白」）。

全部在鎖著的螢幕也能跑：
A 純邏輯：場次時間（錄影檔修改時間往前推片長；同一秒已有場次就往後挪，不覆蓋）、寫出的 jsonl 逐字稿中心讀得到
  （時間、講者、語言、原文譯文；第一行 🎬 檔名；匯出字幕略過）、寫到一半不留檔。
B 背景排隊：假辨識＋假講者：.srt 和逐字稿都存；講者名字是整部做完後的名字（合併過的也對）；設定「自動存逐字稿」關了只存 .srt（U1）；
  講者比對出錯不影響字幕；舊的引擎（沒有講者）照舊。
C 真的聲紋：AMI 會議錄音做成 .mp4，App 的 file_engine（真的切句器＋真的 CAM++ 聲紋，辨識用假的）分出的講者跟標準答案大致一致；
  設定關了分講者 → 全部空白。
D 視窗：影片視窗有「🗂 逐字稿中心」「📝 摘要與待辦…」；選到存好的那部才能按，按了用那份逐字稿做摘要（跟逐字稿中心同一套）；
  英文介面沒有中文。逐字稿中心的列表看得到這一場（🎬 檔名、講者）。
舊版（3.55）沒有：A 就失敗。執行：.\\.venv\\Scripts\\python.exe tests\\test_356.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import i18n  # noqa: E402
from app import video_subs as vs  # noqa: E402

_tmp = tempfile.TemporaryDirectory()
TMP = Path(_tmp.name)
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = TMP / "ud", TMP / "ud" / "config.json"
(TMP / "ud").mkdir()
SR = 16000
HAS = hasattr(vs, "write_transcript")
OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:400]) if not cond else ''}", flush=True)


def section_a():
    print("[A] 場次時間、寫出的逐字稿")
    if not HAS:
        check("有 video_subs.write_transcript", False)
        return
    from app import transcript_store as ts
    from app.subtitle_export import SubtitleEntry

    d = TMP / "a"
    d.mkdir()
    media = d / "Weekly sync-20261210_1400-Meeting Recording.mp4"
    media.write_bytes(b"x")
    mt = time.mktime((2026, 12, 10, 15, 0, 0, 0, 0, -1))
    os.utime(media, (mt, mt))
    folder = d / "transcripts"
    stamp = vs.transcript_stamp(media, 3600.0, folder)
    check("場次時間＝修改時間往前推片長（14:00）", stamp == "20261210_140000", stamp)
    folder.mkdir()
    (folder / "teams_transcript_20261210_140000.jsonl").write_text("", encoding="utf-8")
    check("同一秒已有一場 → 往後挪一秒", vs.transcript_stamp(media, 3600.0, folder) == "20261210_140001")
    es = [SubtitleEntry(1.0, 3.0, "We ship next week.", "我們下週出貨。", "語者 1", "en"),
          SubtitleEntry(4.0, 6.5, "Check the firmware.", "檢查韌體。", "語者 2", "en")]
    out = vs.write_transcript(es, ["spk_1", "spk_2"], media, 3600.0, folder)
    check("存成 teams_transcript_<時間>.jsonl", out.name == "teams_transcript_20261210_140001.jsonl", out.name)
    check("原本那一場沒被動到", (folder / "teams_transcript_20261210_140000.jsonl").read_text(encoding="utf-8") == "")
    check("沒有留下 .part", not list(folder.glob("*.part")))
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    check("第一行是 🎬 檔名與片長", rows[0] == {"event": "media", "name": media.name, "duration_s": 3600.0}, rows[0])
    check("句子有時間、講者、語言、原文、譯文", rows[1]["speaker"] == "語者 1" and rows[1]["speaker_id"] == "spk_1"
          and rows[2]["translation"] == "檢查韌體。" and rows[1]["clock"] == "14:00:02", rows[1])
    sess = [s for s in ts.list_sessions(folder) if s.source == out]
    check("逐字稿中心列得出這一場", len(sess) == 1)
    if sess:
        s = sess[0]
        check("兩句、講者兩位", s.count == 2 and s.speakers() == ["語者 1", "語者 2"], (s.count, s.speakers()))
        check("時間對（第二句在 14:00:05）", s.clock(s.entries()[1]) == "14:00:05", s.clock(s.entries()[1]))
        check("列表上有 🎬 檔名", "🎬 " + media.name in s.summary_line(True) and media.name in s.summary_line(False), s.summary_line(True))
        hits, _ = ts.search(sess, "firmware")
        check("搜尋得到", len(hits) == 1)
        srt = ts.as_srt(s.entries(), "bilingual", True)
        check("匯出字幕不會把 🎬 那一行當句子", "event" not in srt and srt.count("-->") == 2)
    live = folder / "teams_transcript_20261211_090000.jsonl"
    live.write_text(json.dumps({"utt": 1, "t_start": 1.8e9, "t_end": 1.8e9 + 2, "original": "hi", "translation": "嗨"}) + "\n", encoding="utf-8")
    s2 = [s for s in ts.list_sessions(folder) if s.source == live][0]
    check("即時監聽的場次沒有 🎬", s2.media_name == "" and "🎬" not in s2.summary_line(True))


class FakeEngine:
    """假辨識；講者：第 1、3 句是 a，第 2 句是 b，b 最後被合併成 a2（測整部做完後的名字）。"""

    def __init__(self, folder=None, speaker_fail=False, with_speakers=True):
        self.folder, self.fail, self.n = folder, speaker_fail, 0
        if not with_speakers:
            self.speaker = None  # 舊引擎：沒有講者
            self.speaker_names = None

    def problem(self):
        return ""

    def make_segmenter(self):
        from app.vad_asr import UtteranceSegmenter

        return UtteranceSegmenter(vs.interim_free(cfg_mod.AppConfig()))

    def transcribe(self, ev):
        self.n += 1
        return f"Line {self.n}.", "en"

    def translate(self, text, lang):
        return "譯：" + text

    def target_language(self):
        return "zh-TW"

    def speaker(self, ev):
        if self.fail:
            raise RuntimeError("encoder broke")
        return "a" if self.n % 2 else "b"

    def speaker_names(self):
        return {"a": "語者 1", "b": "王經理"}

    def transcript_dir(self):
        return self.folder


def _speech_media(path: Path):
    import test_346 as t346

    t346.TMP = TMP
    t346.make_media(path, t346.speech())


def section_b():
    print("[B] 背景排隊：.srt＋逐字稿、講者、設定關了不存")
    if not HAS:
        check("有逐字稿", False)
        return
    from app import transcript_store as ts

    d = TMP / "b"
    d.mkdir()
    src = d / "talk.mp4"
    _speech_media(src)
    folder = d / "tr"
    job = vs.VideoJob(src)
    vs.run_job(job, FakeEngine(folder))
    check("做完", job.state == "done", (job.state, job.error))
    check(".srt 存好（不含講者，跟 3.46 一樣）", job.out_path is not None and job.out_path.exists()
          and "王經理" not in job.out_path.read_text(encoding="utf-8-sig"))
    check("逐字稿存好", job.transcript_path is not None and job.transcript_path.exists())
    if job.transcript_path is not None:
        s = [x for x in ts.list_sessions(folder) if x.source == job.transcript_path][0]
        spk = [e.speaker for e in s.entries()]
        check(f"講者照每句寫（{spk}）", spk[:3] == ["語者 1", "王經理", "語者 1"], spk)
        check("job 記下幾位講者", job.speakers == 2, job.speakers)
        check("句數跟 .srt 一樣", s.count == job.lines, (s.count, job.lines))
    j2 = vs.VideoJob(d / "talk.mp4")
    (d / "talk.srt").unlink()
    vs.run_job(j2, FakeEngine(None))
    check("「自動存逐字稿」關了 → 只存 .srt（U1）", j2.state == "done" and j2.transcript_path is None and j2.out_path.exists())
    (d / "talk.srt").unlink()
    j3 = vs.VideoJob(d / "talk.mp4")
    vs.run_job(j3, FakeEngine(folder, speaker_fail=True))
    check("講者比對出錯 → 字幕和逐字稿照樣存，講者空白", j3.state == "done" and j3.transcript_path is not None
          and all(not json.loads(x).get("speaker") for x in j3.transcript_path.read_text(encoding="utf-8").splitlines()[1:]))
    (d / "talk.srt").unlink()
    j4 = vs.VideoJob(d / "talk.mp4")
    vs.run_job(j4, FakeEngine(folder, with_speakers=False))
    check("沒有講者的引擎照舊做完", j4.state == "done" and j4.transcript_path is not None)
    check("同一部做兩次 → 兩場不同時間，沒有覆蓋", len({p.name for p in folder.glob("*.jsonl")}) == 3,
          sorted(p.name for p in folder.glob("*.jsonl")))


def _ami(meeting: str, seconds: float):
    with wave.open(str(ROOT / "tests" / "_artifacts" / "ami" / f"{meeting}.Mix-Headset.wav")) as w:
        a = np.frombuffer(w.readframes(int(seconds * SR)), np.int16).astype(np.float32) / 32768.0
    ref = []
    for line in (ROOT / "tests" / "_artifacts" / "ami" / f"{meeting}.rttm").read_text().splitlines():
        p = line.split()
        if float(p[3]) < seconds:
            ref.append((float(p[3]), float(p[3]) + float(p[4]), p[7]))
    return a, ref


def section_c():
    print("[C] 真的聲紋：AMI 會議錄音 → App 的 file_engine 分講者")
    if not HAS:
        check("有講者", False)
        return
    wav = ROOT / "tests" / "_artifacts" / "ami" / "IS1009a.Mix-Headset.wav"
    if not wav.is_file():
        print("  SKIP  沒有 AMI 錄音（tests/_artifacts/ami）")
        return
    from collections import defaultdict

    from app import pipeline as pl

    import test_346 as t346

    QApplication.instance() or QApplication(sys.argv)
    a, ref = _ami("IS1009a", 300)  # 前 300 秒 4 位都有講（ES2004 前段幾乎都是同一位）
    d = TMP / "c"
    d.mkdir()
    media = d / "IS1009a recording.mp4"
    t346.make_media(media, a, video=False)
    cfg = cfg_mod.AppConfig(source_language="en", target_language="zh-TW")
    pipe = pl.TranslationPipeline(cfg)
    if not pipe._speaker_encoder.ensure_loaded():
        print("  SKIP  聲紋模型載入不了")
        return
    eng = pipe.file_engine()
    eng.problem = lambda: ""
    eng.transcribe = lambda ev: ("line", "en")
    eng.translate = lambda text, lang: "譯"
    eng.transcript_dir = lambda: d / "tr"
    job = vs.VideoJob(media)
    vs.run_job(job, eng)
    check("做完", job.state == "done", (job.state, job.error))
    rows = [json.loads(x) for x in job.transcript_path.read_text(encoding="utf-8").splitlines()[1:]] if job.transcript_path else []
    base = rows[0]["t_start"] - 0 if rows else 0
    t0 = time.mktime(time.strptime(job.transcript_path.name[17:32], "%Y%m%d_%H%M%S")) if rows else 0
    hyp_ref = defaultdict(lambda: defaultdict(float))
    ref_hyp = defaultdict(lambda: defaultdict(float))
    for r in rows:
        s0, s1 = r["t_start"] - t0, r["t_end"] - t0
        acc = defaultdict(float)
        for x0, x1, who in ref:
            ov = min(x1, s1) - max(x0, s0)
            if ov > 0:
                acc[who] += ov
        if acc:
            who = max(acc, key=acc.get)
            hyp_ref[r["speaker"]][who] += s1 - s0
            ref_hyp[who][r["speaker"]] += s1 - s0
    tot = sum(sum(v.values()) for v in hyp_ref.values()) or 1.0
    purity = sum(max(v.values()) for v in hyp_ref.values()) / tot
    cover = sum(max(v.values()) for v in ref_hyp.values()) / tot
    check(f"分出 {len(hyp_ref)} 位（實際 {len(ref_hyp)} 位）：不會全部同一人、也不會一句一人", len(ref_hyp) >= 3 and 2 <= len(hyp_ref) <= len(ref_hyp) + 3,
          dict(hyp_ref))
    check(f"純度 {purity:.2f}、涵蓋 {cover:.2f}（量過 0.86／0.94，至少 0.8）", purity >= 0.8 and cover >= 0.8, (purity, cover))
    check("每句都有講者名字", rows and all(r["speaker"] for r in rows) and base > 0)
    pipe._cfg.enable_speaker_diarization = False  # pipeline 用自己那份設定
    j2 = vs.VideoJob(media)
    (d / "IS1009a recording.srt").unlink()
    eng2 = pipe.file_engine()
    eng2.problem, eng2.transcribe, eng2.translate = eng.problem, eng.transcribe, eng.translate
    eng2.transcript_dir = lambda: d / "tr"
    vs.run_job(j2, eng2)
    rows2 = [json.loads(x) for x in j2.transcript_path.read_text(encoding="utf-8").splitlines()[1:]] if j2.transcript_path else [1]
    check("設定關了分講者 → 講者全部空白（U1）", j2.state == "done" and all(not r["speaker"] for r in rows2), (j2.state, j2.error, rows2[:2]))
    del pipe


def section_d():
    print("[D] 影片視窗的按鈕、逐字稿中心、英文介面")
    if not HAS:
        check("有按鈕", False)
        return
    from app.video_subs_dialog import VideoSubsDialog, state_label

    app = QApplication.instance() or QApplication(sys.argv)
    d = TMP / "d"
    d.mkdir()
    tr = d / "teams_transcript_20261210_140000.jsonl"
    tr.write_text("", encoding="utf-8")
    done = vs.VideoJob(d / "rec.mp4", state="done", lines=12, transcript_path=tr, speakers=3, out_path=d / "rec.srt")
    plain = vs.VideoJob(d / "film.mkv", state="done", lines=5, out_path=d / "film.srt")
    jobs = [done, plain]
    asked, opened = [], []
    dlg = VideoSubsDialog(lambda p: [], lambda j: None, lambda: list(jobs), lambda: "",
                          summarize=asked.append, open_center=lambda: opened.append(1))
    dlg.show()
    app.processEvents()
    check("有「🗂 逐字稿中心」「📝 摘要與待辦…」", dlg.btn_center.isVisible() and dlg.btn_summary.isVisible())
    check("狀態寫出句數、講者、已存進逐字稿中心", state_label(done) == "完成（12 句、3 位講者，已存進逐字稿中心）", state_label(done))
    dlg.table.selectRow(1)
    app.processEvents()
    check("沒存逐字稿的那部不能做摘要", not dlg.btn_summary.isEnabled())
    dlg.table.selectRow(0)
    app.processEvents()
    check("存好的那部可以做摘要", dlg.btn_summary.isEnabled())
    dlg.btn_summary.click()
    check("按了 → 用那份逐字稿做摘要", asked == [tr], asked)
    dlg.btn_center.click()
    check("按了 → 打開逐字稿中心", opened == [1])
    old = VideoSubsDialog(lambda p: [], lambda j: None, lambda: [], lambda: "")
    check("沒給摘要／中心的呼叫端 → 按鈕不出現", not old.btn_summary.isVisibleTo(old) and not old.btn_center.isVisibleTo(old))
    old.deleteLater()
    i18n.set_language("en")
    try:
        from app.i18n_qt import translate_widget_tree

        translate_widget_tree(dlg)
        texts = [dlg.lbl_intro.text(), dlg.btn_summary.text(), dlg.btn_center.text(), state_label(done)]
        check("英文介面沒有中文", not any(i18n.has_cjk(t) for t in texts), texts)
    finally:
        i18n.set_language("zh")
    dlg.close()
    dlg.deleteLater()
    app.processEvents()


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    print("ALL_V356_PASSED" if OK else "SOME_V356_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
