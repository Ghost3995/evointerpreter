"""v3.68 英文學習（藍圖 3.68「生詞本加間隔複習（今天該複習幾個）、用已裝的本機英文語音念單字和例句、匯出 Anki 帶例句」）。

需求：生詞本收了一堆字卻不知道今天該複習哪些 → 每天排好該複習的字，點一下聽發音和會議裡的原句。
  A 間隔複習：記得 → 隔 1、2、4…天（以日期算）；還不熟 → 今天再來；新字一天最多 NEW_PER_DAY 個；3.48 的檔照樣讀
  B 匯出 Anki：檔頭、正面字＋例句（字加粗）、背面解釋＋例句翻譯、HTML 跳脫、欄位裡沒有 tab／換行
  C 生詞本視窗：「今天該複習 N 個」、今天的複習照排好的順序、做完顯示下次哪天、多練一輪；🔊 念單字／例句；
    沒裝語音包 → 提示＋下載按鈕（按了才下載，U27），不念
  D 念發音只從自己的喇叭：不走「念給對方聽」（有 VB-CABLE 時那條路會念進會議）；預設播放裝置是 CABLE Input → 換別的喇叭
  E 英文介面
全部可在鎖螢幕跑（假時鐘、假語音、假音效卡；不出聲）。
"""

from __future__ import annotations

import csv
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

from app import config as cfg_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="tlt368_"))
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


class Clock:
    def __init__(self, y=2026, m=12, d=14, hh=10):
        self.t = time.mktime((y, m, d, hh, 0, 0, 0, 0, -1))

    def __call__(self):
        return self.t

    def days(self, n, hh=None):
        self.t += n * 86400
        if hh is not None:
            lt = time.localtime(self.t)
            self.t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, 0, 0, 0, 0, -1))


SENTS = [
    "The procurement schedule depends on the warranty terms.",
    "We need a contingency plan for the procurement team.",
    "Our procurement budget covers the titanium casing.",
    "Please verify the calibration before shipment.",
    "The tolerance on the bracket is too tight.",
    "Their intuition about the kinetic design was right.",
    "The transcription quality improved after the update.",
    "Consider the ergonomic layout of the remote.",
    "The prototype passed the durability test.",
    "We discussed the logistics and the inventory forecast.",
    "Add a disclaimer about the liability.",
    "The subsidiary handles the reimbursement process.",
]


def make_book(path, clock):
    from app import vocab_book as vb

    b = vb.VocabBook(path, clock=clock)
    for s in SENTS:
        b.add_sentence(s, "（譯文）" + s[:10])
    return b


def section_a():
    print("[A] 間隔複習：今天該複習哪些")
    from app import vocab_book as vb

    if not hasattr(vb.VocabBook, "due_today"):
        check("VocabBook.due_today", False, "3.67 沒有")
        return
    clk = Clock()
    path = TMP / "a.json"
    b = make_book(path, clk)
    total = len([k for k, e in b.words.items() if not e["known"]])
    check("收到夠多的字（> 一天的新字上限）", total > vb.NEW_PER_DAY, total)
    due = b.due_today()
    check(f"今天：新字最多 {vb.NEW_PER_DAY} 個", len(due) == vb.NEW_PER_DAY, len(due))
    check("聽到最多次的字排第一（procurement 三次）", due[:1] == ["procurement"], due[:3])
    check("today_counts = (舊字 0, 新字 10)", b.today_counts() == (0, vb.NEW_PER_DAY), b.today_counts())
    # 記得 → 明天才到期
    b.reviewed("procurement", True)
    check("記得 → 今天不再出現", "procurement" not in b.due_today())
    tomorrow0 = vb.day_start(clk()) + 86400
    check("記得 → 下次是明天 0 點（以日期算）", abs(b.words["procurement"]["due"] - tomorrow0) < 1, b.words["procurement"]["due"])
    check("第 1 格", b.words["procurement"]["box"] == 1)
    # 還不熟 → 今天還在
    nxt = b.due_today()[0]
    b.reviewed(nxt, False)
    check("還不熟 → 今天還要再看（排在到期的舊字裡）", nxt in b.due_today() and b.words[nxt]["box"] == 0, b.due_today()[:3])
    left_new = b.today_counts()[1]
    check("兩個新字開始學了 → 今天新字剩 8", left_new == vb.NEW_PER_DAY - 2, b.today_counts())
    # 把今天的新字學完
    for k in [k for k in b.due_today() if b.words[k]["seen"] == 0]:
        b.reviewed(k, True)
    b.reviewed(nxt, True)
    check("今天的都做完 → 今天沒有字", b.due_today() == [], b.due_today())
    check("next_due = 明天", b.next_due() is not None and abs(b.next_due() - tomorrow0) < 1, b.next_due())
    # 晚上 11 點複習 → 隔天早上就到期
    clk.days(1, hh=8)
    due2 = b.due_today()
    check("隔天早上：昨天記得的字到期", "procurement" in due2 and nxt in due2, due2[:5])
    check("隔天又有新字的名額", b.today_counts()[1] == min(vb.NEW_PER_DAY, total - vb.NEW_PER_DAY), b.today_counts())
    b.reviewed("procurement", True)
    check("再記得 → 第 2 格，隔 2 天", b.words["procurement"]["box"] == 2
          and abs(b.words["procurement"]["due"] - (vb.day_start(clk()) + 2 * 86400)) < 1)
    clk.days(0, hh=23)
    b.reviewed(nxt, True)
    check("晚上 23 點記得 → 隔 2 天的 0 點（不是 48 小時後）",
          abs(b.words[nxt]["due"] - (vb.day_start(clk()) + 2 * 86400)) < 1)
    b.set_known("procurement")
    clk.days(5)
    check("標成學會的字不排進複習", "procurement" not in b.due_today())
    # 存檔再讀
    b.save()
    b2 = vb.VocabBook(path, clock=clk)
    check("存檔再讀：盒子、到期日、今天新字數都在",
          b2.words[nxt]["box"] == b.words[nxt]["box"] and b2.words[nxt]["due"] == b.words[nxt]["due"]
          and b2.daily == b.daily, (b2.daily, b.daily))
    early = vb.VocabBook(TMP / "early.json", clock=lambda: 1000.0)  # 3.48 的測試用很早的假時鐘
    early.add_sentence("The procurement plan.")
    try:
        early.reviewed("procurement", True)
        ok_early = early.words["procurement"]["box"] == 1 and early.due_today() == []
    except Exception as e:  # noqa: BLE001
        ok_early = e
    check("時鐘在 1970 年初也不會出錯（Windows mktime 會 OverflowError）", ok_early is True, ok_early)
    check("存檔版本 2", json.loads(path.read_text(encoding="utf-8"))["version"] == 2)
    # 3.48 的檔
    old = TMP / "old.json"
    old.write_text(json.dumps({"version": 1, "words": {
        "kinetic": {"word": "kinetic", "count": 2, "first": 1, "last": 2, "known": False, "gloss": "", "seen": 3, "ok": 1,
                    "examples": [{"o": "Kinetic design.", "t": "", "ts": 1}]},
        "titanium": {"word": "titanium", "count": 1, "first": 1, "last": 2, "known": False, "gloss": "", "seen": 0, "ok": 0,
                     "examples": []}}}), encoding="utf-8")
    b3 = vb.VocabBook(old, clock=Clock())
    check("3.48 的檔：複習過的字今天到期、沒複習過的是新字", b3.due_today() == ["kinetic", "titanium"]
          and b3.today_counts() == (1, 1), (b3.due_today(), b3.today_counts()))


def section_b():
    print("[B] 匯出 Anki（帶例句）")
    from app import vocab_book as vb

    if not hasattr(vb.VocabBook, "export_anki"):
        check("VocabBook.export_anki", False, "3.67 沒有")
        return
    b = vb.VocabBook(TMP / "b.json", clock=Clock())
    b.add_sentence("The procurement schedule slipped.", "採購時程延誤了。")
    b.add_sentence("Procurement\tneeds <script>alert(1)</script> approval.", "採購需要\n核准。")
    b.set_gloss("procurement", "採購；籌措")
    txt = b.export_anki("all")
    head = txt.splitlines()[:4]
    check("Anki 檔頭（分隔、HTML、標籤、欄位）", head == ["#separator:tab", "#html:true", "#tags:" + vb.ANKI_TAG,
                                                "#columns:Front\tBack"], head)
    rows = list(csv.reader(io.StringIO("\n".join(txt.splitlines()[4:])), delimiter="\t"))
    row = next((r for r in rows if r and "procurement" in r[0]), None)
    check("每列兩欄", rows and all(len(r) == 2 for r in rows), rows)
    if row:
        front, back = row
        check("正面：字 + 兩句例句，例句裡的字加粗（大寫開頭也算）", front.startswith("<b>procurement</b>")
              and "The <b>procurement</b> schedule" in front and "<b>Procurement</b>" in front, front)
        check("背面：解釋 + 兩句例句的翻譯", back.startswith("採購；籌措") and "採購時程延誤了。" in back and "核准" in back, back)
        check("HTML 跳脫（會議裡的 <script> 不會變成程式）", "<script>" not in front and "&lt;script&gt;" in front, front)
        check("欄位裡沒有 tab、換行", "\t" not in front + back and "\n" not in front + back)
    check("CSV 照舊（Excel 用）", b.export_csv("all").startswith("word,meaning,example,example_translation,count"))


def section_c():
    print("[C] 生詞本視窗：今天的複習、念發音、匯出")
    from PySide6.QtWidgets import QApplication

    from app import vocab_book as vb
    from app import vocab_dialog as vd

    QApplication.instance() or QApplication([])
    clk = Clock()
    b = make_book(TMP / "c.json", clk)
    said = []
    ready = {"v": False}
    packs = []
    try:
        dlg = vd.VocabDialog(b, lambda: "zh-TW", lambda: True, lambda v: None, lambda: packs.append(1),
                             dict_installed=lambda: False, speak=lambda t: said.append(t) or True,
                             voice_ready=lambda: ready["v"])
    except TypeError as e:
        check("VocabDialog(speak=, voice_ready=)", False, e)
        return
    dlg.set_view("all")
    dlg.show()
    check("「今天該複習 0 個、新字 10 個」", dlg.lbl_today.text() == f"今天該複習 0 個、新字 {vb.NEW_PER_DAY} 個", dlg.lbl_today.text())
    check("複習按鈕寫今天幾個", dlg.btn_review.text() == f"🔁 今天的複習（{vb.NEW_PER_DAY} 個）", dlg.btn_review.text())
    dlg.start_review()
    check("今天的複習照排好的順序（procurement 第一）", dlg._current == "procurement", dlg._current)
    check("一輪只有今天的 10 個", len(dlg._queue) == vb.NEW_PER_DAY - 1, len(dlg._queue))
    # 念發音：沒裝語音包 → 提示、不念
    dlg.btn_rev_say_word.click()
    check("沒裝語音包：不念", said == [], said)
    check("沒裝語音包：顯示提示和下載按鈕", dlg.lbl_voice.isVisibleTo(dlg) and dlg.btn_voice_pack.isVisibleTo(dlg))
    dlg.btn_voice_pack.click()
    check("按了才打開 📦 離線包清單（不自動下載，U27）", packs == [1], packs)
    ready["v"] = True
    dlg.btn_rev_say_word.click()
    dlg.btn_rev_say_ex.click()
    check("裝了：念單字、念例句（會議裡的原句）", said[:2] == ["procurement", b.words["procurement"]["examples"][0]["o"]], said)
    check("裝了：提示收起來", not dlg.lbl_voice.isVisibleTo(dlg))
    n = 0
    while dlg._current and n < 40:
        dlg._answer(True)
        n += 1
    check("今天的做完 → 回清單", dlg.pages.currentIndex() == 0)
    check("「今天的字都複習完了」＋下次哪天", dlg.lbl_today.text().startswith("今天的字都複習完了")
          and time.strftime("%Y-%m-%d", time.localtime(vb.day_start(clk()) + 86400)) in dlg.lbl_today.text(), dlg.lbl_today.text())
    check("沒有到期的字 → 「多練一輪」還能用", dlg.btn_review.text() == "🔁 多練一輪" and dlg.btn_review.isEnabled())
    dlg.start_review()
    check("多練一輪：全部還沒學會的（3.48 的順序）", dlg.pages.currentIndex() == 1 and len(dlg._queue) + 1 == len(b.review_order()))
    dlg._end_review()
    # 清單頁念選取的字
    said.clear()
    dlg.table.selectRow(0)
    key = dlg.selected_keys()[0]
    dlg.btn_say_word.click()
    dlg.btn_say_ex.click()
    check("清單：念選取的字和它的例句", said == [b.words[key]["word"], b.words[key]["examples"][0]["o"]], said)
    # 匯出
    a, c = TMP / "v.txt", TMP / "v.csv"
    dlg.export_to(a)
    dlg.export_to(c)
    check("匯出 .txt = Anki 檔", a.read_text(encoding="utf-8").startswith("#separator:tab"))
    check("匯出 .csv = CSV（UTF-8 BOM）", c.read_bytes().startswith(b"\xef\xbb\xbfword,"))
    dlg.close()


def section_d():
    print("[D] 念發音只從自己的喇叭（不念進會議）")
    from app import voice_out

    if not hasattr(voice_out, "speaker_only_router"):
        check("voice_out.speaker_only_router", False, "3.67 沒有")
        return
    r = voice_out.speaker_only_router()
    check("只用喇叭模式、不轉送麥克風、不開背景執行緒", r.mode == "speaker" and not r.passthrough and r._thread is None
          and r.avoid_cable)
    opened = []

    class FakeStream:
        def __init__(self, router):
            self.r = router

        def start_stream(self):
            self.r._clip_done.set()

        def stop_stream(self):
            pass

        def close(self):
            pass

    class FakePA:
        paFloat32 = 1

        def open(self, **kw):
            opened.append(kw["output_device_index"])
            return FakeStream(r)

    import numpy as np

    from app import audio_capture

    saved = (voice_out._wasapi_devices, audio_capture._GATE.new_pa, audio_capture._GATE.release_pa)
    outs = [(5, "CABLE Input (VB-Audio Virtual Cable)", 48000, 2), (7, "Speakers (Realtek)", 48000, 2)]
    voice_out._wasapi_devices = lambda p, pa: (outs, [], 5, -1)
    audio_capture._GATE.new_pa = lambda pa: FakePA()
    audio_capture._GATE.release_pa = lambda p: None
    try:
        ok = r.play(np.zeros(240, dtype=np.float32), wait=True)
        check("預設播放裝置是 CABLE Input → 改用真的喇叭", ok and opened == [7], opened)
        opened.clear()
        r = voice_out.VoiceRouter()  # FakeStream 收到的是這個
        r.mode = "speaker"
        r.play(np.zeros(240, dtype=np.float32), wait=True)
        check("對照：「念給對方聽」的喇叭模式照舊用預設裝置（行為沒變）", opened == [5], opened)
    finally:
        voice_out._wasapi_devices, audio_capture._GATE.new_pa, audio_capture._GATE.release_pa = saved
    # 程式本體：生詞本的念發音不碰「念給對方聽」
    from PySide6.QtWidgets import QApplication

    from app import hotkeys as hk
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication([])
    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    cfg.voice_out_voice = "zf_xiaobei" if any(v == "zf_xiaobei" for v, *_ in voice_out.VOICE_CHOICES) else cfg.voice_out_voice
    engine, bridge = ui.create_overlay_engine(app, cfg)
    made = []

    class FakeSpeaker:
        def __init__(self, pack, router, **kw):
            self.router, self.said, self.stopped = router, [], False
            made.append(self)

        def start(self):
            pass

        def say(self, text, replace=True):
            self.said.append(text)
            return True

        def stop(self):
            self.stopped = True

    class Pack:
        def is_installed(self):
            return True

        usable = is_installed  # v4.0.10：要不要念問的是 usable（沒有停用）

    saved_sp = voice_out.VoiceSpeaker
    voice_out.VoiceSpeaker = FakeSpeaker
    bridge._voice_pack = lambda: Pack()
    try:
        ok = bridge._vocab_say("procurement")
        sp = made[0] if made else None
        check("生詞本念發音：用只從喇叭念的那條路", ok and sp is not None and sp.router.avoid_cable and sp.router.mode == "speaker")
        check("沒有打開「念給對方聽」（CABLE 那條路）", bridge._voice_router is None and bridge._voice_speaker is None)
        check("念得稍慢、用英文聲音", sp is not None and sp.speed == ui.VOCAB_SPEAK_SPEED < 1.0
              and voice_out.voice_lang(sp.voice).startswith("en"), (getattr(sp, "speed", None), getattr(sp, "voice", None)))
        check("不需要打開「念給對方聽」設定", not cfg.voice_out_enabled)
        bridge.openVocabBook()
        dlg = bridge._vocab_dlg
        check("生詞本視窗接上念發音", dlg is not None and dlg._speak == bridge._vocab_say)
        if dlg is not None:
            dlg.close()
    finally:
        voice_out.VoiceSpeaker = saved_sp
        bridge.cleanup()
        del engine
    check("關程式時停掉念發音", made and made[0].stopped)


def section_e():
    print("[E] 英文介面")
    from app import i18n

    i18n.set_language("en")
    try:
        for zh, en in (("今天該複習 3 個、新字 2 個", "Due today: 3 to review, 2 new"),
                       ("🔁 今天的複習（5 個）", "🔁 Today's review (5)"),
                       ("下次複習：2026-12-15", "Next review: 2026-12-15"),
                       ("🔊 念單字", "🔊 Say word"), ("💾 匯出 Anki／CSV…", "💾 Export Anki / CSV…")):
            got = i18n.t(zh)
            check(f"英文：{en}", got == en, got)
        for lang in ("ja", "de", "th"):
            i18n.set_language(lang)
            got = i18n.t("今天該複習 3 個、新字 2 個")
            check(f"{lang}：今天幾個有翻（不是中文、數字還在）", not i18n.has_cjk(got.replace("語", "")) or lang == "ja",
                  got) if lang != "ja" else check("ja：有翻、數字還在", got != "今天該複習 3 個、新字 2 個" and "3" in got and "2" in got, got)
    finally:
        i18n.set_language("zh")


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    section_e()
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_V368_FAILED")
        return 1
    print("ALL_V368_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
