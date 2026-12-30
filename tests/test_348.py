"""v3.48 會議生詞本（藍圖：「會中較難英文詞自動收集，附本機辭典（國教院＋CC-CEDICT）解釋與原句，會後複習或匯出，全程本機」）。
全部鎖螢幕可跑；3.47 跑會失敗。

A 哪些字算生詞：一般英文字但不是基本字；名字、縮寫、口語、撇號、詞彙表裡的不算；變化形還原（L6）
B 真實會議（AMI 四場）每場收到的數量合理、都是真的英文字（L2）
C 生詞本：只收英文原句、例句最多 3 句、次數、這場／全部、學會的不再收、刪除、存檔讀檔、壞檔、上限（L4）
D 真視窗兩種模式：定稿才收（暫時結果不收）、雙向對話只收對方、設定關了不收、系統匣與快捷鍵入口、停止就存（L1、L3）
E 生詞本視窗：本機辭典解釋在背景查、沒辭典時提示（按了才開 📦，U27）、我會了、複習、匯出 CSV、不阻塞（#70）
F 隱私：log 只有數字；回報問題不附生詞本；不連網（U15）
G 新功能介紹與精靈：升級的人看到 3.48 的介紹一次；從 3.46 升級兩版一起；精靈介紹過（L6）
H 英文介面：生詞本視窗沒有中文（U13）
I 真的本機辭典（開發機裝了才跑）：kinetic、titanium 查得到中文
"""
from __future__ import annotations

import csv
import gc
import io
import json
import logging
import os
import socket
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtGui import QAction  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QCheckBox  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import hotkeys as hk  # noqa: E402

_tmp = tempfile.TemporaryDirectory()
TMP = Path(_tmp.name)
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = TMP / "ud", TMP / "ud" / "config.json"
(TMP / "ud").mkdir()
OK = True

try:
    from app import vocab_book as vb
except ImportError:  # 3.47 以前沒有
    vb = None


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
        if pred():
            return True
        pump(0.05)
    return bool(pred())


class LogCap(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, rec):
        self.lines.append(rec.getMessage())


def item(uid, original, translation="", lang="en", final=True):
    from app.pipeline import SubtitleItem

    return SubtitleItem(uid, "10:00:00", lang, original, translation, final, t_start=1.7e9 + uid)


class FakeCand:
    def __init__(self, text):
        self.text = text


# ---------------------------------------------------------------------------- A
def section_words():
    print("[A] 哪些字算生詞")
    if vb is None:
        check("有生詞本", False)
        return
    hw = vb.hard_words
    got = hw("We need more intuition about the kinetic energy of the titanium frame.")
    check("較難的一般字收進來", got == ["intuition", "kinetic", "titanium"], got)
    got = hw("The meeting is about the budget for next week and the team.")
    check("基本字不收", got == [], got)
    got = hw("Mr Kowalski from Kestrel said Contoso shipped the ZPH520.")
    check("名字、公司、型號、縮寫不收", got == [], got)
    got = hw("Intuition matters. Our intuition matters.")
    check("句首大寫的一般字照收（一次）", got == ["intuition"], got)
    got = hw("Yeah okay, gonna be fine, shit happens, it's done, don't worry.")
    check("口語、髒話、撇號不收", got == [], got)
    got = hw("Meetings were prioritized; the sensors beeped while clapping.")
    check("變化形還原成原形（prioritized → prioritize、sensors → sensor、clapping → clap）",
          got == ["prioritize", "sensor", "beep", "clap"], got)
    got = hw("The procurement contingency is clear.")
    check("不把 -ment 拿掉（procurement 不是 procure）", got == ["procurement", "contingency"], got)
    got = hw("Our leverage is kinetic.", known=["leverage"])
    check("學會的、詞彙表裡的不收", got == ["kinetic"], got)
    got = hw("Xyzzyplonk and frobnicate the wibble.")
    check("不是英文字的（聽錯、亂碼）不收", got == [], got)
    got = hw("This is a titanium-coated gadget.")
    check("連字號的字拆開看", got == ["titanium", "gadget"], got)
    check("基本字表有載入", len(vb.basic_words()) > 5000, len(vb.basic_words()))


# ---------------------------------------------------------------------------- B
def section_real_meetings():
    print("[B] 真實會議（AMI 四場）")
    if vb is None:
        check("有生詞本", False)
        return
    rows_path = ROOT / "tests" / "_artifacts" / "asr_halluc" / "rows.jsonl"
    if not rows_path.exists():
        check("AMI 逐字稿在 tests/_artifacts（開發機才有）", True)
        print("      （沒有 AMI 逐字稿，略過）")
        return
    from collections import defaultdict

    from app import term_prep as tp

    by = defaultdict(set)
    for ln in rows_path.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            r = json.loads(ln)
            by[r["meeting"]].update(vb.hard_words(r["text"]))
    for m, words in sorted(by.items()):
        check(f"{m}：收到的數量合理（5–60 個）", 5 <= len(words) <= 60, (len(words), sorted(words)[:20]))
        check(f"{m}：都是真的英文字、不是基本字", all(tp.derivable(w, tp.common_words()) and not tp.derivable(w, vb.basic_words())
                                               for w in words), sorted(words))
    allw = set().union(*by.values())
    for w in ("intuition", "kinetic", "titanium", "transcription"):
        check(f"抓到 {w}", w in allw)
    for w in ("meeting", "remote", "design", "button", "yeah", "okay"):
        check(f"不收 {w}", w not in allw)


# ---------------------------------------------------------------------------- C
def section_book():
    print("[C] 生詞本")
    if vb is None:
        check("有生詞本", False)
        return
    p = TMP / "book" / "vocab_book.json"
    clk = [1000.0]
    b = vb.VocabBook(p, clock=lambda: clk[0])
    check("中文原句不收", b.add_item(item(1, "這個直覺很重要 intuition", lang="zh")) == [])
    got = b.add_item(item(2, "We need more intuition here.", "這裡需要更多直覺。"))
    check("英文原句收進來", got == ["intuition"], got)
    for k in range(3, 8):
        clk[0] += 10
        b.add_item(item(k, f"Intuition number {k} is kinetic.", f"直覺 {k}"))
    e = b.words["intuition"]
    check("次數", e["count"] == 6, e["count"])
    check("例句最多 3 句、留最先聽到的", len(e["examples"]) == 3 and e["examples"][0]["o"] == "We need more intuition here."
          and e["examples"][0]["t"] == "這裡需要更多直覺。", e["examples"])
    check("這場會議的字照順序", b.session == ["intuition", "kinetic"], b.session)
    b.new_session()
    check("新的一場：這場的清單重算、字還在", b.session == [] and len(b.entries("all")) == 2)
    b.add_item(item(9, "The titanium frame."))
    check("這場只有新出現的", [x["key"] for x in b.entries("session")] == ["titanium"])
    b.set_known("kinetic")
    check("我會了 → 不在「全部」，在「學會的」", "kinetic" not in [x["key"] for x in b.entries("all")]
          and [x["key"] for x in b.entries("known")] == ["kinetic"])
    before = b.words["kinetic"]["count"]
    b.add_item(item(10, "Kinetic again."))
    check("學會的字不再收", b.words["kinetic"]["count"] == before)
    b.reviewed("intuition", True)
    b.reviewed("titanium", False)
    check("複習順序：還不熟的先、學會的不出現", b.review_order() == ["titanium", "intuition"], b.review_order())
    b.delete("titanium")
    check("刪除", "titanium" not in b.words)
    b.save()
    check("存檔不留暫存檔", p.exists() and not p.with_suffix(".part").exists())
    b2 = vb.VocabBook(p)
    check("讀回來一樣", b2.words.keys() == b.words.keys() and b2.words["intuition"]["count"] == 6
          and b2.words["kinetic"]["known"], list(b2.words))
    rows = list(csv.reader(io.StringIO(b2.export_csv("all"))))
    check("匯出 CSV：欄位與例句", rows[0] == ["word", "meaning", "example", "example_translation", "count"]
          and rows[1][0] == "intuition" and rows[1][2] == "We need more intuition here.", rows[:2])
    bad = TMP / "book" / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    check("壞掉的檔案 → 空的生詞本（不閃退）", vb.VocabBook(bad).words == {})
    old = vb.MAX_WORDS
    vb.MAX_WORDS = 5
    try:
        b3 = vb.VocabBook(TMP / "book" / "cap.json", clock=lambda: clk[0])
        b3.set_known("x")
        for i, w in enumerate(["intuition", "kinetic", "titanium", "gadget", "sensor", "triad", "quaint"]):
            clk[0] += 1
            b3.add_sentence(f"The {w} works.")
            if i == 1:
                b3.new_session()
        check("超過上限刪最久沒出現的（不刪這場的）", len(b3.words) == 5 and "intuition" not in b3.words
              and "kinetic" not in b3.words, list(b3.words))
    finally:
        vb.MAX_WORDS = old


# ---------------------------------------------------------------------------- D
class Win:
    def __init__(self, cinema=False, **kw):
        from app.ui_overlay import create_overlay_engine

        self.app = QApplication.instance() or QApplication(sys.argv)
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.whats_new_seen = "3.48"
        cfg.subtitle_mode = cinema
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        for k, v in kw.items():
            setattr(cfg, k, v)
        self.engine, self.bridge = create_overlay_engine(self.app, cfg)
        self.win = self.engine.rootObjects()[0]
        self.bridge.set_ready_state(True)
        self.win.show()
        pump(0.3)

    def close(self):
        b = self.bridge
        b.cleanup()
        self.win.hide()
        self.win = None
        pump(0.2)
        self.engine = None
        b.deleteLater()
        self.app.processEvents()
        self.bridge = None
        gc.collect()


def section_bridge():
    print("[D] 真視窗：收集與入口（兩種模式）")
    if vb is None:
        check("有生詞本", False)
        return
    book_path = Path(cfg_mod.USER_DATA_DIR) / "vocab_book.json"
    for cinema in (False, True):
        mode = "電影" if cinema else "一般"
        if book_path.exists():
            book_path.unlink()
        w = Win(cinema=cinema, glossary={"leverage": "槓桿"})
        try:
            b = w.bridge
            check(f"{mode}：有生詞本", hasattr(b, "_vocab") and hasattr(b, "openVocabBook"))
            if not hasattr(b, "_vocab"):
                return
            b.set_running_state(True)
            b.on_subtitle_update(item(1, "We need more intui", "", final=False))
            check(f"{mode}：暫時結果不收", b._vocab.words == {})
            b.on_subtitle_update(item(1, "We need more intuition and leverage.", "我們需要更多直覺和槓桿。"))
            check(f"{mode}：定稿才收", list(b._vocab.words) == ["intuition"], list(b._vocab.words))
            check(f"{mode}：詞彙表裡的字不收", "leverage" not in b._vocab.words)
            b.on_subtitle_update(item(1, "We need more intuition and leverage.", "我們需要更多直覺和槓桿。"))
            check(f"{mode}：同一句再送一次不重算", b._vocab.words["intuition"]["count"] == 1)
            b.set_running_state(False)
            check(f"{mode}：停止就存檔", book_path.exists() and "intuition" in book_path.read_text(encoding="utf-8"))
            act = b.findChild(QAction, "trayVocab")
            check(f"{mode}：系統匣有「📓 生詞本」", act is not None and "生詞本" in act.text())
            check(f"{mode}：快捷鍵動作（沒有預設按鍵）", hk.DEFAULT_HOTKEYS.get("vocab_book") == "")
            b.openVocabBook()
            pump(0.2)
            dlg = b._vocab_dlg
            check(f"{mode}：打開生詞本視窗（一般視窗，不阻塞）", dlg is not None and dlg.isVisible() and not dlg.isModal())
            check(f"{mode}：清單有那個字", dlg.table.rowCount() == 1 and dlg.table.item(0, 0).text() == "intuition",
                  dlg.table.rowCount())
            dlg.chk_collect.setChecked(False)
            check(f"{mode}：視窗裡關掉收集 → 存進設定", cfg_mod.AppConfig.load().vocab_collect is False)
            b.set_running_state(True)
            b.on_subtitle_update(item(2, "The titanium frame.", "鈦框。"))
            check(f"{mode}：設定關了不收（U1）", "titanium" not in b._vocab.words)
            dlg.close()
        finally:
            w.close()
    from app import two_way

    w = Win(audio_mode="two_way")
    try:
        b = w.bridge
        b.set_running_state(True)
        b.on_subtitle_update(item(two_way.ME_UTT_OFFSET + 1, "My intuition says no.", "我的直覺說不。"))
        b.on_subtitle_update(item(5, "The titanium frame is kinetic.", "鈦框是動態的。"))
        check("雙向對話：只收對方講的", "titanium" in b._vocab.words and "intuition" not in b._vocab.words
              or ("intuition" in b._vocab.words and b._vocab.words["intuition"]["count"] == 1
                  and all("My intuition" not in x["o"] for x in b._vocab.words["intuition"]["examples"])), list(b._vocab.words))
    finally:
        w.close()


# ---------------------------------------------------------------------------- E
def section_dialog():
    print("[E] 生詞本視窗")
    if vb is None:
        check("有生詞本", False)
        return
    from app.vocab_dialog import VocabDialog

    book = vb.VocabBook(TMP / "dlg" / "vocab_book.json")
    for k, s in enumerate(["We need more intuition here.", "The kinetic energy.", "A titanium frame."]):
        book.add_item(item(k, s, f"譯文 {k}"))
    cfg = {"collect": True}
    opened = []
    looked = []

    def lookup(word, target):
        looked.append(word)
        return [FakeCand({"intuition": "直覺", "kinetic": "動力學的"}.get(word, "鈦"))]

    dlg = VocabDialog(book, lambda: "zh-TW", lambda: cfg["collect"], lambda v: cfg.update(collect=v),
                      lambda: opened.append(1), lookup=lookup, dict_installed=lambda: True)
    dlg.show()
    dlg.refresh()
    check("背景查本機辭典，查好顯示", wait_until(lambda: dlg.table.rowCount() == 3 and all(
        dlg.table.item(r, 1).text() not in ("", "…") for r in range(3)), 5),
          [dlg.table.item(r, 1).text() for r in range(dlg.table.rowCount())])
    check("解釋存進生詞本（下次不用再查）", book.words["intuition"]["gloss"] == "直覺")
    n = len(looked)
    dlg.refresh()
    pump(0.3)
    check("查過的不再查", len(looked) == n, len(looked) - n)
    check("有辭典 → 不顯示下載提示", not dlg.lbl_dict.isVisible())
    dlg.table.selectRow([dlg.table.item(r, 0).text() for r in range(3)].index("kinetic"))
    dlg._toggle_known()
    check("我會了 → 從清單拿掉", dlg.table.rowCount() == 2 and book.words["kinetic"]["known"])
    dlg.set_view("known")
    check("「學會的」看得到，按鈕變成「還沒學會」", dlg.table.rowCount() == 1 and "還沒學會" in dlg.btn_known.text())
    dlg.set_view("all")
    out = TMP / "dlg" / "out.csv"
    dlg.export_to(out)
    raw = out.read_bytes()
    check("匯出 CSV（UTF-8 BOM，Excel 開得了中文）", raw.startswith(b"\xef\xbb\xbf") and "直覺" in raw.decode("utf-8-sig"), raw[:60])
    dlg.start_review()
    check("複習：顯示字和例句（標出那個字）", dlg.pages.currentIndex() == 1 and dlg.lbl_word.text() in ("intuition", "titanium")
          and "<u>" in dlg.lbl_example.text(), (dlg.lbl_word.text(), dlg.lbl_example.text()))
    first = dlg.lbl_word.text()
    check("先不顯示解釋", dlg.lbl_meaning.text() == "")
    dlg._show_meaning()
    check("按「看解釋」才顯示", dlg.lbl_meaning.text() != "")
    dlg._answer(False)
    second = dlg.lbl_word.text()
    dlg._answer(True)
    check("還不熟的這一輪最後再出現一次", dlg.lbl_word.text() == first and second != first, (first, second, dlg.lbl_word.text()))
    check("記下複習結果", book.words[second]["ok"] == 1 and book.words[first]["seen"] == 1)
    dlg._end_review()
    check("回清單", dlg.pages.currentIndex() == 0 and dlg.btn_export.isEnabled())
    dlg.close()
    nodict = VocabDialog(book, lambda: "zh-TW", lambda: True, lambda v: None, lambda: opened.append(1),
                         lookup=lookup, dict_installed=lambda: False)
    nodict.show()
    nodict.refresh()
    check("沒辭典 → 顯示提示與按鈕", nodict.lbl_dict.isVisible() and nodict.btn_dict.isVisible())
    check("沒按之前不下載也不開清單（U27）", opened == [])
    nodict.btn_dict.click()
    check("按了才開 📦 清單", opened == [1])
    nodict.close()
    en = VocabDialog(book, lambda: "ja", lambda: True, lambda v: None, lambda: None, lookup=lookup, dict_installed=lambda: False)
    en.show()
    en.refresh()
    check("目標不是中文 → 不提示下載中文辭典", not en.lbl_dict.isVisible())
    en.close()


# ---------------------------------------------------------------------------- F
def section_privacy():
    print("[F] 隱私（U15）")
    if vb is None:
        check("有生詞本", False)
        return
    h = LogCap()
    lg = logging.getLogger("tlt")
    lg.addHandler(h)
    lg.setLevel(logging.DEBUG)
    calls = []
    real = socket.socket.connect

    def spy(self, addr):
        calls.append(addr)
        return real(self, addr)

    socket.socket.connect = spy
    try:
        b = vb.VocabBook(TMP / "priv" / "vocab_book.json")
        b.add_item(item(1, "Zebrafish intuition about the kinetic titanium.", "斑馬魚"))
        b.save()
        vb.gloss_for("intuition", "zh-TW")
    finally:
        socket.socket.connect = real
        lg.removeHandler(h)
    check("log 不含字和句子", not any(w in ln for ln in h.lines for w in ("intuition", "Zebrafish", "kinetic")), h.lines[-3:])
    check("不連網", calls == [], calls)
    from app import feedback

    logs = TMP / "priv" / "logs"
    logs.mkdir()
    (logs.parent / "vocab_book.json").write_text('{"words": {"intuition": {}}}', encoding="utf-8")
    got = feedback.collect_logs(logs)
    check("回報問題不附生詞本", not any("vocab" in k for k in got) and not any("intuition" in v for v in got.values()), list(got))


# ---------------------------------------------------------------------------- G
def section_whats_new():
    print("[G] 新功能介紹與精靈")
    from app import first_run_wizard as fw

    check("精靈介紹生詞本", "生詞本" in getattr(fw, "VOCAB_TIP", ""))
    new = fw.apply_wizard_choices(cfg_mod.AppConfig(), fw.USAGE_MEETING, "en", "zh-TW", True, None)
    check("走完精靈＝看過到 3.48 的介紹", new.whats_new_seen == "3.48", new.whats_new_seen)
    for seen, want_learn in (("3.47", False), ("", True)):
        w = Win()
        try:
            b = w.bridge
            b._cfg.whats_new_seen = seen
            shown = b.maybe_show_whats_new()
            txt = b.noticeText
            check(f"從 {seen or '3.46'} 升級：介紹生詞本", shown and "生詞本" in txt, txt)
            check(f"從 {seen or '3.46'} 升級：{'也' if want_learn else '不再'}介紹修正這句", ("修正這句" in txt) == want_learn, txt)
            b.dismissNotice()
            check("只跳一次", not b.maybe_show_whats_new())
        finally:
            w.close()


# ---------------------------------------------------------------------------- H
def section_english_ui():
    print("[H] 英文介面")
    if vb is None:
        check("有生詞本", False)
        return
    from app import i18n
    from app.vocab_dialog import VocabDialog

    from app import i18n_qt

    i18n_qt.install_qt_translator(QApplication.instance())  # App 啟動時做的：對話框顯示時自動翻
    i18n.set_language("en")
    try:
        book = vb.VocabBook(TMP / "en" / "vocab_book.json")
        book.add_item(item(1, "We need more intuition here.", "這裡需要更多直覺。"))
        dlg = VocabDialog(book, lambda: "zh-TW", lambda: True, lambda v: None, lambda: None,
                          lookup=lambda w, t: [], dict_installed=lambda: False)
        dlg.show()
        dlg.refresh()
        pump(0.2)
        bad = []
        for wdg in dlg.findChildren(QLabel) + dlg.findChildren(QPushButton) + dlg.findChildren(QCheckBox):
            if wdg.property("i18n_skip") or not wdg.isVisible():
                continue
            if i18n.has_cjk(wdg.text()):
                bad.append(wdg.text())
        bad += [dlg.cmb_view.itemText(i) for i in range(dlg.cmb_view.count()) if i18n.has_cjk(dlg.cmb_view.itemText(i))]
        bad += [dlg.table.horizontalHeaderItem(c).text() for c in range(4) if i18n.has_cjk(dlg.table.horizontalHeaderItem(c).text())]
        check("沒有中文介面文字", bad == [], bad)
        dlg.close()
        from app.ui_overlay import OverlayBridge

        check("新功能介紹有英文", not i18n.has_cjk(i18n.t(OverlayBridge.WHATS_NEW_TEXT_348)))
    finally:
        i18n.set_language("zh")


# ---------------------------------------------------------------------------- I
def section_real_dict():
    print("[I] 真的本機辭典")
    from app import term_dicts

    if not term_dicts.installed():
        check("（開發機沒有裝本機辭典，略過）", True)
        return
    for w in ("kinetic", "titanium", "intuition"):
        g = vb.gloss_for(w, "zh-TW") if vb else ""
        check(f"{w} 查得到中文", g and i18n_has_cjk(g), g)


def i18n_has_cjk(s):
    from app import i18n

    return i18n.has_cjk(s)


def main():
    QApplication.instance() or QApplication(sys.argv)
    for section in (section_words, section_real_meetings, section_book, section_bridge, section_dialog, section_privacy,
                    section_whats_new, section_english_ui, section_real_dict):
        try:
            section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    print("ALL_V348_PASSED" if OK else "V348_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
