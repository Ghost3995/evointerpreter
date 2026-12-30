"""v3.66 影片字幕工作室（藍圖 3.66：「翻完先在雙語表格裡校對，改過的字存回 .srt 並進糾正記憶；可選雙語、只有譯文、譯文在上或在下」）。

需求：整部片翻完才發現某個人名一直翻錯時，先在表格裡改，存檔前就修好，改過的字下次自動照改過的寫。
  A 存檔格式：雙語譯文在上（3.46）／原文在上／只有譯文；同語言的句子只寫一行
  B 整部做完（真的 run_job + PyAV 做的 .mkv）：照設定的格式存、字幕留在記憶體給校對
  C 校對視窗（真的 Qt 視窗，offscreen）：改人名 →「其他 N 句也有」→ 全部一起改；存檔換掉 .srt、逐字稿中心那一場一起改；
    改過的字記進糾正記憶、下次辨識自動照你的；整句翻譯記憶不記；沒存就關會先問（不阻塞）；英文介面沒有中文
  D 存檔不蓋別人的檔：.srt 被別的程式改過 → 另存「名稱 (2).srt」
  E 影片視窗：做好的才能按「✏ 校對字幕」；格式下拉存進設定、推給背景（下次做的影片照用）
全部可在鎖螢幕跑。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

from app import config as cfg_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="tlt366_"))
cfg_mod.USER_DATA_DIR = TMP / "user"
cfg_mod.CONFIG_PATH = TMP / "user" / "config.json"
(TMP / "user").mkdir(parents=True)

SR = 16000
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


def pump(sec: float = 0.05) -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.monotonic() + sec
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def make_media(path: Path, seconds: float) -> None:
    import av

    rate = 44100
    t = np.arange(int(seconds * rate)) / rate
    a = (0.01 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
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


# 一部「人名一直翻錯」的片：Okonkwo 被聽成 O'Connell、譯成「奧康奈爾」
SCRIPT = [
    ("Welcome back, O'Connell is here today.", "歡迎回來，奧康奈爾今天在這裡。"),
    ("We start with the budget.", "我們從預算開始。"),
    ("O'Connell will present the numbers.", "奧康奈爾會報告數字。"),
    ("Thank you, O'Connell.", "謝謝你，奧康奈爾。"),
    ("Same text", "Same text"),
    ("Any questions for O'Connell?", "有問題要問奧康奈爾嗎？"),
]


class FakeSeg:
    def __init__(self):
        self.k = 0

    def push_frame(self, frame, t):
        out = []
        while 2 * self.k + 2.0 <= t and self.k < len(SCRIPT):
            out.append(SimpleNamespace(is_final=True, speculative=False, t_start=2 * self.k + 0.2, t_end=2 * self.k + 1.8,
                                       audio=np.zeros(10, np.float32), voiced_s=1.0, k=self.k))
            self.k += 1
        return out

    def flush_pending(self):
        return None


class FakeEngine:
    def __init__(self, layout="tr_top"):
        self.layout = layout

    def problem(self):
        return ""

    def make_segmenter(self):
        return FakeSeg()

    def transcribe(self, ev):
        from app import learning

        return learning.shared().apply_asr(SCRIPT[ev.k][0]), "en"  # 跟真的一樣：使用者教過的改法先套

    def translate(self, text, lang):
        from app import learning

        mem = learning.shared()
        for o, t in SCRIPT:
            if mem.apply_asr(o) == text:
                return mem.apply_mt(t)  # 跟真的一樣：翻完套使用者教過的譯文改法
        return "（新譯）" + text

    def target_language(self):
        return "zh-TW"

    def srt_layout(self):
        return self.layout

    def transcript_dir(self):
        return TMP / "transcripts"


def section_a():
    print("[A] 存檔格式")
    from app import video_subs as vs
    from app.subtitle_export import SubtitleEntry

    if not hasattr(vs, "srt_text"):
        check("video_subs 有 srt_text／LAYOUTS", False, "3.65 沒有")
        return
    es = [SubtitleEntry(0.0, 1.5, "Hello there", "你好"), SubtitleEntry(2.0, 3.5, "同一句", "")]
    blocks = {k: vs.srt_text(es, k) for k in vs.LAYOUTS}
    check("三種格式：tr_top／orig_top／translation", set(vs.LAYOUTS) == {"tr_top", "orig_top", "translation"}, vs.LAYOUTS)
    check("雙語（譯文在上）＝3.46 的樣子", "你好\nHello there" in blocks["tr_top"], blocks["tr_top"])
    check("雙語（原文在上）", "Hello there\n你好" in blocks["orig_top"], blocks["orig_top"])
    check("只有譯文：沒有原文", "你好" in blocks["translation"] and "Hello there" not in blocks["translation"], blocks["translation"])
    check("同語言（沒有譯文）的句子三種格式都只寫一行原文", all(b.count("同一句") == 1 for b in blocks.values()), blocks)
    check("不認得的格式 → 譯文在上", vs.norm_layout("weird") == "tr_top")
    texts = ["Thank you, O'Connell.", "o'connell!", "O'Connells", "奧康奈爾說", "康奈爾"]
    check("其他句也有：英文整個字、大小寫不分", vs.same_fix_rows(texts, "O'Connell", skip=0) == [1], vs.same_fix_rows(texts, "O'Connell", 0))
    check("其他句也有：中文照字串", vs.same_fix_rows(texts, "奧康奈爾") == [3])
    check("一起改：英文整個字", vs.replace_in("Hi o'connell, O'Connells", "O'Connell", "Okonkwo") == "Hi Okonkwo, O'Connells")


def section_b():
    print("[B] 整部做完：照設定的格式存、字幕留著給校對")
    from app import learning
    from app import video_subs as vs

    learning._shared = learning.LearnedMemory(TMP / "learned.json")
    media = TMP / "talk.mkv"
    make_media(media, 2 * len(SCRIPT) + 1)
    job = vs.VideoJob(media)
    vs.run_job(job, FakeEngine(layout="orig_top"))
    check("做完了", job.state == "done", (job.state, job.error))
    if job.state != "done":
        return None
    srt = job.out_path.read_text(encoding="utf-8-sig")
    check("照設定的格式（原文在上）存", "Welcome back, O'Connell is here today.\n歡迎回來" in srt, srt[:200])
    check("字幕留在記憶體（校對用）", hasattr(job, "entries") and job.entries and len(job.entries) == len(SCRIPT), getattr(job, "entries", None))
    check("記下存檔當下的檔案大小與時間", getattr(job, "srt_sig", None) == vs.file_sig(job.out_path))
    check("逐字稿中心也有這一場", job.transcript_path is not None and job.transcript_path.is_file())
    return job


def section_c(job):
    print("[C] 校對視窗：改人名 → 其他句一起改 → 存檔、記進糾正記憶、下次照你的")
    if job is None:
        check("有做好的影片可以校對", False)
        return
    try:
        from app import subtitle_review as sr
    except ImportError as exc:
        check("app/subtitle_review.py", False, exc)
        return
    from PySide6.QtWidgets import QApplication, QMessageBox

    from app import i18n, learning
    from app import video_subs as vs

    QApplication.instance() or QApplication(sys.argv)
    mem = learning.shared()
    layouts = []
    dlg = sr.SubtitleReviewDialog(job, lambda es, lay: vs.save_reviewed(job, es, lay), layout_changed=layouts.append, memory=mem)
    dlg.show()
    pump()
    check("表格一句一列：時間、講者、原文、譯文", dlg.table.rowCount() == len(SCRIPT) and dlg.table.columnCount() == 4)
    check("沒改：存檔鈕不能按、關掉不用問", not dlg.btn_save.isEnabled() and not dlg.dirty())
    # 改第 1 句的原文：O'Connell → Okonkwo
    dlg.table.item(0, sr.COL_ORIG).setText("Welcome back, Okonkwo is here today.")
    pump()
    check("提示「其他 3 句也有」", dlg.fix_bar.isVisibleTo(dlg) and "3" in dlg.lbl_fix.text() and "O'Connell" in dlg.lbl_fix.text(),
          dlg.lbl_fix.text())
    n = dlg.apply_fix_all()
    check("全部一起改：3 句", n == 3 and all("Okonkwo" in dlg.text(r, sr.COL_ORIG) for r in (2, 3, 5)),
          [dlg.text(r, sr.COL_ORIG) for r in range(6)])
    check("沒有那個字的句子不動", dlg.text(1, sr.COL_ORIG) == "We start with the budget.")
    # 譯文：奧康奈爾 → 奧孔克沃，同樣一起改
    dlg.table.item(0, sr.COL_TR).setText("歡迎回來，奧孔克沃今天在這裡。")
    pump()
    check("譯文也會提示其他句（中文只比改到的字：康奈爾）", dlg.fix_bar.isVisibleTo(dlg) and "康奈爾" in dlg.lbl_fix.text(), dlg.lbl_fix.text())
    dlg.apply_fix_all()
    check("譯文全部一起改", all("奧孔克沃" in dlg.text(r, sr.COL_TR) for r in (0, 2, 3, 5)), [dlg.text(r, sr.COL_TR) for r in range(6)])
    props = dlg.proposals()
    kinds = {(c.kind, c.src, c.dst) for c in props}
    check("要記的字：辨識 O'Connell→Okonkwo、譯文 康奈爾→孔克沃（同一個改法只列一次）",
          ("asr_fixes", "O'Connell", "Okonkwo") in kinds and ("mt_fixes", "康奈爾", "孔克沃") in kinds and len(props) == len(kinds), kinds)
    check("整句翻譯記憶不列（一部片的句子幾乎不會再出現）", not any(c.kind == "tm" for c in props))
    check("清單列出來、預設勾著", dlg.lst_learn.count() == len(props) and dlg.lst_learn.isVisibleTo(dlg))
    check("改了：存檔鈕可以按，狀態說還沒存", dlg.btn_save.isEnabled() and "還沒存檔" in dlg.lbl_state.text(), dlg.lbl_state.text())
    # 換格式
    dlg.cmb_layout.setCurrentIndex(dlg.cmb_layout.findData("translation"))
    check("換格式 → 通知外面（之後做的影片也照用）", layouts == ["translation"], layouts)
    old_srt = job.out_path
    ok = dlg.save()
    srt = job.out_path.read_text(encoding="utf-8-sig")
    check("存檔：換掉原來的 .srt（沒被別人改過）", ok and job.out_path == old_srt, (ok, job.out_path, dlg.lbl_state.text()))
    check("新的 .srt 是改過的字、只有譯文", "奧孔克沃" in srt and "奧康奈爾" not in srt and "Okonkwo" not in srt, srt[:300])
    rows = [json.loads(x) for x in job.transcript_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    lines = [r for r in rows if "event" not in r]
    check("逐字稿中心那一場一起改（原文、譯文）", lines[2]["original"] == "Okonkwo will present the numbers." and "奧孔克沃" in lines[2]["translation"],
          lines[2])
    check("逐字稿的事件列（影片名稱）照留", rows[0].get("event") == "media")
    check("記進糾正記憶", mem.items("asr_fixes").get("O'Connell") == "Okonkwo" and mem.items("mt_fixes").get("康奈爾") == "孔克沃",
          (mem.items("asr_fixes"), mem.items("mt_fixes")))
    check("整句翻譯記憶沒有被塞進這部片的句子", not mem.items("tm"), mem.items("tm"))
    check("存完：不髒、說存到哪裡", not dlg.dirty() and job.out_path.name in dlg.lbl_state.text(), dlg.lbl_state.text())
    check("下次辨識自動照你的寫法", mem.apply_asr("Ask O'Connell later") == "Ask Okonkwo later")
    check("下次翻譯自動照你的寫法", mem.apply_mt("奧康奈爾說好") == "奧孔克沃說好")
    # 不勾就不記
    dlg.table.item(1, sr.COL_ORIG).setText("We start with the budgie.")
    pump()
    for i in range(dlg.lst_learn.count()):
        from PySide6.QtCore import Qt

        dlg.lst_learn.item(i).setCheckState(Qt.CheckState.Unchecked)
    dlg.save()
    check("不勾的改法不記（budget→budgie）", "budget" not in mem.items("asr_fixes"), mem.items("asr_fixes"))
    # 沒存就關 → 問（不阻塞）
    dlg.table.item(1, sr.COL_TR).setText("我們從預算開始吧。")
    pump()
    dlg.close()
    pump()
    box = dlg._ask_box
    check("沒存就關：先問，視窗還開著", isinstance(box, QMessageBox) and box.isVisible() and dlg.isVisible() and not box.isModal() or
          (box is not None and dlg.isVisible()), (box, dlg.isVisible()))
    if box is not None:
        box.done(QMessageBox.StandardButton.Discard)
        pump()
    check("選「不存」：改的那句還原、視窗關了", not dlg.isVisible() and dlg.text(1, sr.COL_TR) == "我們從預算開始。", dlg.text(1, sr.COL_TR))
    # 下一部影片：學到的辨識改法直接套用
    job2 = vs.VideoJob(TMP / "talk.mkv")
    vs.run_job(job2, FakeEngine(layout="translation"))
    srt2 = job2.out_path.read_text(encoding="utf-8-sig") if job2.out_path else ""
    check("再做一次同一部片：人名自動照你的（不用再改）", job2.state == "done" and "奧孔克沃" in srt2 and "奧康奈爾" not in srt2
          and job2.entries[0].original.startswith("Welcome back, Okonkwo"), (job2.state, job2.error, job2.entries[:1] if job2.entries else None))
    check("同一部片第二次存成另一個檔，不蓋掉第一個", job2.out_path != job.out_path and job.out_path.exists(), (job2.out_path, job.out_path))
    # 英文介面
    i18n.set_language("en")
    try:
        from app.i18n_qt import install_qt_translator

        install_qt_translator(QApplication.instance())  # 跟真的程式一樣：視窗顯示時翻譯
        d2 = sr.SubtitleReviewDialog(job, lambda es, lay: job.out_path, memory=mem)
        d2.show()
        pump()
        from PySide6.QtWidgets import QAbstractButton, QComboBox, QLabel, QTableWidget

        bad = []
        for w in d2.findChildren(QLabel) + d2.findChildren(QAbstractButton):
            if w.property("i18n_skip"):
                continue
            if w.isVisibleTo(d2) and i18n.has_cjk(w.text()):
                bad.append(w.text())
        for cmb in d2.findChildren(QComboBox):
            bad += [cmb.itemText(i) for i in range(cmb.count()) if i18n.has_cjk(cmb.itemText(i))]
        heads = [d2.table.horizontalHeaderItem(i).text() for i in range(4)]
        bad += [h for h in heads if i18n.has_cjk(h)]
        bad += [d2.ed_find.placeholderText()] if i18n.has_cjk(d2.ed_find.placeholderText()) else []
        if i18n.has_cjk(d2.windowTitle().split("—")[0]):
            bad.append(d2.windowTitle())
        d2.table.item(0, sr.COL_ORIG).setText(d2.text(0, sr.COL_ORIG) + " today")
        pump()
        bad += [d2.lbl_state.text()] if i18n.has_cjk(d2.lbl_state.text()) else []
        bad += [d2.lst_learn.item(i).text() for i in range(d2.lst_learn.count()) if i18n.has_cjk(d2.lst_learn.item(i).text().split("\"")[0])]
        check("英文介面：校對視窗沒有中文（字幕內容除外）", not bad and isinstance(d2.table, QTableWidget), bad)
        d2._base = d2.current_entries()
        d2.close()
    finally:
        i18n.set_language("zh")
    from app import window_memory

    check("校對視窗會記住位置大小（U35）", "window_memory.track(self)" in Path(sr.__file__).read_text(encoding="utf-8"))
    check("不阻塞：沒有 exec()", ".exec(" not in Path(sr.__file__).read_text(encoding="utf-8") and window_memory is not None)


def section_d(job):
    print("[D] 存檔不蓋別人的檔")
    from app import video_subs as vs

    if job is None or not hasattr(vs, "save_reviewed"):
        check("save_reviewed", False)
        return
    out = job.out_path
    time.sleep(0.05)
    out.write_text("1\r\n00:00:00,000 --> 00:00:01,000\r\n別的程式改過\r\n", encoding="utf-8-sig")
    os.utime(out, (time.time() + 5, time.time() + 5))
    p = vs.save_reviewed(job, job.entries, "tr_top")
    check("被別的程式改過 → 另存一份（名稱 (2).srt），原來的不動",
          p != out and p.name.endswith(" (2).srt") and "別的程式改過" in out.read_text(encoding="utf-8-sig"), (p, out))
    check("之後校對存回新的那份", job.out_path == p and vs.save_reviewed(job, job.entries, "tr_top") == p)
    job.transcript_path.unlink()
    check("逐字稿那一場被刪了：字幕照存、不出錯", vs.save_reviewed(job, job.entries, "tr_top") == p)


def section_e():
    print("[E] 影片視窗：做好的才能校對；格式存進設定、推給背景")
    from PySide6.QtWidgets import QApplication

    from app import video_subs as vs
    from app import video_subs_dialog as vd

    QApplication.instance() or QApplication(sys.argv)
    if not hasattr(vd, "can_review"):
        check("video_subs_dialog.can_review", False, "3.65 沒有")
        return
    done = vs.VideoJob(TMP / "a.mkv", state="done", out_path=TMP / "a.srt")
    done.entries = [object()]
    run = vs.VideoJob(TMP / "b.mkv", state="running")
    old = vs.VideoJob(TMP / "c.mkv", state="done", out_path=TMP / "c.srt")
    opened, laid = [], []
    jobs = [done, run, old]
    dlg = vd.VideoSubsDialog(lambda p: [], lambda j: None, lambda: jobs, lambda: "", review=opened.append,
                             layout=lambda: "orig_top", set_layout=laid.append)
    dlg.show()
    pump()
    states = []
    for r, j in enumerate(jobs):
        dlg.table.selectRow(r)
        pump(0.02)
        states.append(dlg.btn_review.isEnabled())
    check("「✏ 校對字幕」只有做好、字幕還在的影片能按", states == [True, False, False], states)
    dlg.table.selectRow(0)
    dlg.btn_review.click()
    dlg.table.cellDoubleClicked.emit(0, 0)
    check("按鈕、雙擊都打開校對", opened == [done, done], opened)
    check("格式下拉顯示設定的格式", dlg.cmb_layout.currentData() == "orig_top")
    dlg.cmb_layout.setCurrentIndex(dlg.cmb_layout.findData("translation"))
    check("換格式 → 存進設定", laid == ["translation"], laid)
    dlg.sync_layout("tr_top")
    check("校對視窗換了格式 → 這裡跟著、不再回呼", dlg.cmb_layout.currentData() == "tr_top" and laid == ["translation"])
    dlg.close()

    # 真的字幕程式（bridge）
    from app import hotkeys as hk
    from app import ui_overlay as ui

    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    cfg.save()
    b = ui.OverlayBridge(cfg)
    try:
        pushed = []
        b.config_updated.connect(lambda c: pushed.append(c.video_srt_layout))
        b._set_video_layout("translation")
        check("bridge：格式存進 config.json、推給背景", cfg_mod.AppConfig.load().video_srt_layout == "translation" and pushed == ["translation"],
              pushed)
        from app.subtitle_export import SubtitleEntry

        j = vs.VideoJob(TMP / "talk.mkv", state="done", out_path=TMP / "x.srt")
        j.entries = [SubtitleEntry(0, 1, "a", "甲")]
        b.open_subtitle_review(j)
        dlgs = getattr(b, "_review_dlgs", {})
        d = dlgs.get(id(j))
        check("bridge：打開校對視窗（一般視窗、不阻塞）", d is not None and d.isVisible() and not d.isModal())
        b.open_subtitle_review(j)
        check("同一部再按：還是同一個視窗", len(dlgs) == 1)
        d.close()
        pump()
        check("關掉後放掉", not dlgs, dlgs)
        bad = vs.VideoJob(TMP / "y.mkv")
        b.open_subtitle_review(bad)
        check("沒做好的：不開", not dlgs)
    finally:
        b.cleanup()
    cfg_bad = TMP / "user" / "config.json"
    raw = json.loads(cfg_bad.read_text(encoding="utf-8"))
    raw["video_srt_layout"] = "sideways"
    cfg_bad.write_text(json.dumps(raw), encoding="utf-8")
    check("設定檔裡不認得的格式 → 譯文在上", cfg_mod.AppConfig.load().video_srt_layout == "tr_top")
    check("新裝的預設 = 3.46 的樣子（譯文在上）", cfg_mod.AppConfig().video_srt_layout == "tr_top")


def main() -> int:
    section_a()
    job = section_b()
    section_c(job)
    section_d(job)
    section_e()
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_V366_FAILED")
        return 1
    print("ALL_V366_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
