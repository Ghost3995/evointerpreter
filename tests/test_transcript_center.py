"""v3.19 逐字稿中心（app/transcript_store.py、app/transcript_center.py、OverlayBridge 接線、字幕卡右鍵複製）。"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FAILS: list[str] = []
T0 = 1_796_400_000.0


def check(name: str, ok: bool, detail="") -> None:
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  -> {detail}" if detail != "" and not ok else ""))
    if not ok:
        FAILS.append(name)


def write_jsonl(path: Path, rows: list[dict], events: list[dict] | None = None) -> Path:
    lines = [json.dumps(r, ensure_ascii=False) for r in rows] + [json.dumps(e, ensure_ascii=False) for e in (events or [])]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def row(i: int, orig: str, tr: str, spk: str = "", sid: str = "", lang: str = "en") -> dict:
    return {"t_start": T0 + i * 5, "t_end": T0 + i * 5 + 4, "clock": "", "speaker": spk, "speaker_id": sid,
            "language": lang, "original": orig, "translation": tr}


def make_folder() -> Path:
    d = Path(tempfile.mkdtemp())
    # 新的一場：jsonl＋txt＋md＋摘要＋會議助理；講者 2 改名、3 併入 1
    write_jsonl(d / "teams_transcript_20261205_100000.jsonl", [
        row(0, "We need the EVT report by Friday & <ASAP>.", "我們週五前要 EVT 報告，越快越好。", "王小明", "S1"),
        row(1, "The supplier meeting moved to Monday.", "供應商會議改到週一。", "Speaker 2", "S2"),
        row(2, "OK", "OK", "Speaker 3", "S3"),
        row(3, "", "", "", ""),
    ], [{"event": "speaker", "speaker_id": "S2", "name": "Alice"},
        {"event": "speaker", "speaker_id": "S3", "merged_into": "S1", "name": "王小明"},
        {"event": "mark", "rating": "down", "utterance_id": 1}])
    (d / "teams_transcript_20261205_100000.txt").write_text("old copy\n", encoding="utf-8")
    (d / "teams_transcript_20261205_100000.md").write_text("# md\n", encoding="utf-8")
    (d / "teams_transcript_20261205_100000_summary.md").write_text("# summary\n", encoding="utf-8")
    (d / "teams_transcript_20261205_100000_assistant.md").write_text("# notes\n", encoding="utf-8")
    # 舊版只有 .txt
    (d / "teams_transcript_20261130_090000.txt").write_text(
        "[09:00:05] 【陳大華】(en) Let's review the 會議 schedule.\n-> 我們來檢查會議時程。\n\n"
        "[09:00:12] (en) Thanks everyone.\n-> 謝謝大家。\n", encoding="utf-8")
    # 空的一場（開了沒講話）、只有 md 的、壞掉的 jsonl、別的檔案
    write_jsonl(d / "teams_transcript_20261201_120000.jsonl", [])
    (d / "teams_transcript_20261202_120000.md").write_text("# only md\n", encoding="utf-8")
    (d / "teams_transcript_20261203_120000.jsonl").write_text("{not json\n", encoding="utf-8")
    (d / "notes.txt").write_text("unrelated\n", encoding="utf-8")
    return d


def section_store() -> None:
    print("A. 一場一場整理")
    from app import transcript_store as ts

    d = make_folder()
    ss = ts.list_sessions(d)
    check("只列有句子的場次（空的、只有 md、壞檔、別的檔不列）", [s.stamp for s in ss] == ["20261205_100000", "20261130_090000"],
          [s.stamp for s in ss])
    new, old = ss
    check("同一場的檔案歸在一起", set(new.files) == {"jsonl", "txt", "md", "summary", "assistant"}, sorted(new.files))
    check("優先讀 .jsonl", new.source.suffix == ".jsonl")
    check("空白句不算", new.count == 3, new.count)
    check("講者用改名與合併後的名字", [e.speaker for e in new.entries()] == ["王小明", "Alice", "王小明"],
          [e.speaker for e in new.entries()])
    check("講者依句數排序", new.speakers() == ["王小明", "Alice"], new.speakers())
    line = new.summary_line()
    check("場次說明有時間、句數、講者、附帶的摘要", all(x in line for x in ("2026-12-05 10:00", "3 句", "王小明", "摘要", "重點待辦")), line)
    check("舊版 .txt 也讀得到（講者、時間）", old.count == 2 and old.entries()[0].speaker == "陳大華" and old.clock(old.entries()[0]) == "09:00:05",
          [(e.speaker, old.clock(e)) for e in old.entries()])
    check("include_empty 列出全部有內容檔的場次", len(ts.list_sessions(d, include_empty=True)) == 5)
    check("資料夾不存在回空清單", ts.list_sessions(d / "missing") == [])
    check("由檔名找回場次", ts.find_session(ss, d / "teams_transcript_20261130_090000.txt") is old)

    cache = ts.SessionCache()
    a = cache.sessions(d)
    b = cache.sessions(d)
    check("沒變的場次重用（不重讀）", a[0] is b[0])
    write_jsonl(d / "teams_transcript_20261205_100000.jsonl", [row(0, "changed", "改了")])
    c = cache.sessions(d)
    check("檔案變了會重讀", c[0] is not a[0] and c[0].count == 1)


def section_search() -> None:
    print("B. 跨場搜尋")
    from app import transcript_store as ts

    ss = ts.list_sessions(make_folder())
    hits, cut = ts.search(ss, "evt")
    check("不分大小寫", len(hits) == 1 and not cut and hits[0].index == 0)
    hits, _ = ts.search(ss, "会议")
    check("簡體字找得到繁體", {h.session.stamp for h in hits} == {"20261205_100000", "20261130_090000"},
          [(h.session.stamp, h.entry.original) for h in hits])
    hits, _ = ts.search(ss, "供應商 週一")
    check("空白分開＝每個詞都要有", len(hits) == 1 and hits[0].entry.speaker == "Alice")
    hits, _ = ts.search(ss, "供應商 週二")
    check("少一個詞就不算", hits == [])
    hits, _ = ts.search(ss, "alice")
    check("講者名字也找", len(hits) == 1)
    check("空字串不找", ts.search(ss, "   ") == ([], False))
    hits, cut = ts.search(ss, "o", limit=2)
    check("超過上限截斷並告知", len(hits) == 2 and cut)

    big = Path(tempfile.mkdtemp())
    for k in range(120):
        write_jsonl(big / f"teams_transcript_2026{(k % 12) + 1:02d}{(k % 28) + 1:02d}_{k:06d}.jsonl",
                    [row(i, f"Line {i} about budget item {k}", f"第 {i} 句預算項目 {k}", f"P{i % 5}") for i in range(300)])
    t = time.perf_counter()
    many = ts.list_sessions(big)
    load_s = time.perf_counter() - t
    t = time.perf_counter()
    hits, cut = ts.search(many, "預算 119")
    search_s = time.perf_counter() - t
    check(f"120 場 × 300 句：讀取 {load_s:.2f}s、搜尋 {search_s:.2f}s（都 < 3 秒，背景執行）", load_s < 3 and search_s < 3 and len(hits) >= 300,
          (load_s, search_s, len(hits)))


def section_formats() -> None:
    print("C. 輸出")
    from app import transcript_store as ts

    new = ts.list_sessions(make_folder())[0]
    es = new.entries()
    txt = ts.as_text(es)
    txt = ts.as_text(es, base=new.base)
    import time as _t

    want = _t.strftime("%H:%M:%S", _t.localtime(T0))
    check("含時間：第一句是實際的時:分:秒、有講者", txt.startswith(f"[{want}] 王小明") and txt.count("[") >= 3, txt[:80])
    plain = ts.as_text(es, timestamps=False)
    check("不含時間：沒有 [時間]，講者接在句子前", "[" not in plain.replace("<ASAP>", "") and plain.startswith("王小明：We need"), plain[:80])
    check("同語言（OK/OK）只列一次", "王小明：OK\n" in plain or plain.rstrip().endswith("王小明：OK"), plain[-40:])
    only_tr = ts.as_text(es, mode="translation", timestamps=False, speakers=False)
    check("只要譯文、不含講者", only_tr.splitlines()[0] == "我們週五前要 EVT 報告，越快越好。" and "We need" not in only_tr, only_tr[:60])
    only_or = ts.as_text(es, mode="original", timestamps=False, speakers=False)
    check("只要原文", only_or.splitlines()[0].startswith("We need") and "供應商" not in only_or)
    srt = ts.as_srt(es)
    check("雙語 SRT：序號、時間軸、兩種語言", srt.startswith("1\n") and "-->" in srt and "We need" in srt and "我們週五前" in srt, srt[:120])

    data = ts.as_docx(es, "會議逐字稿 2026-12-05 10:00")
    z = zipfile.ZipFile(__import__("io").BytesIO(data))
    names = set(z.namelist())
    need = {"[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml", "word/_rels/document.xml.rels", "docProps/core.xml"}
    check("Word：必要的檔案都在", need <= names, names)
    ok_xml = True
    for n in need:
        try:
            ET.fromstring(z.read(n))
        except ET.ParseError as exc:
            ok_xml = False
            print("     bad xml", n, exc)
    check("Word：每個 XML 都合法（& < > 有跳脫）", ok_xml)
    doc = z.read("word/document.xml").decode("utf-8")
    check("Word：內容有標題、句子、講者", "會議逐字稿 2026-12-05 10:00" in doc and "&amp; &lt;ASAP&gt;" in doc and "王小明" in doc)
    doc2 = zipfile.ZipFile(__import__("io").BytesIO(ts.as_docx(es, "t", "translation", False, False))).read("word/document.xml").decode()
    check("Word：只要譯文、不含時間講者", "我們週五前" in doc2 and "We need" not in doc2 and "王小明" not in doc2)

    print("D. 字幕卡複製")
    check("原文", ts.card_text("Hello", "你好", "original") == "Hello")
    check("譯文", ts.card_text("Hello", "你好", "translation") == "你好")
    check("雙語", ts.card_text("Hello", "你好", "bilingual") == "Hello\n你好")
    check("同語言只一次", ts.card_text("你好", "你好", "bilingual") == "你好")
    check("還沒翻譯：譯文用原文代替", ts.card_text("Hello", "", "translation") == "Hello")


def section_ui(app) -> None:
    print("E. 逐字稿中心視窗")
    from app import ui_async
    from app.transcript_center import TranscriptCenter

    d = make_folder()
    saved: list[str] = []
    summarized: list[Path] = []
    out = Path(tempfile.mkdtemp())

    def save_path(title, default, filt):
        p = out / Path(default).name
        saved.append(str(p))
        return str(p)

    tc = TranscriptCenter(d, save_path=save_path, summarize=summarized.append, open_folder=lambda p: None)
    calls = []
    real = ui_async.run_off_ui
    ui_async.run_off_ui = lambda fn, **k: (calls.append(k.get("name")), real(fn, **k))[1]
    try:
        tc.present()
        check("讀場次在背景", "transcripts-load" in calls, calls)
        check("列出 2 場", tc.list.count() == 2 and "2 場" in tc.lbl_info.text(), tc.lbl_info.text())
        check("預設選最新一場並預覽", "We need the EVT report" in tc.view.toPlainText())
        tc.chk_time.setChecked(False)
        tc.copy_current()
        clip = app.clipboard().text()
        check("複製這場（不含時間）", clip.startswith("王小明：We need") and "10:00" not in clip, clip[:60])
        check("複製後告訴使用者", "已複製 3 句" in tc.lbl_info.text() and "不含時間" in tc.lbl_info.text(), tc.lbl_info.text())
        tc.cmb_mode.setCurrentIndex(2)  # 只有譯文
        check("切換內容後預覽跟著變", "We need" not in tc.view.toPlainText() and "我們週五前" in tc.view.toPlainText())
        tc.cmb_mode.setCurrentIndex(0)
        p = tc.export_current("docx")
        check("匯出 Word", p is not None and p.suffix == ".docx" and zipfile.is_zipfile(p), saved)
        p = tc.export_current("srt")
        check("匯出 SRT", p is not None and "-->" in p.read_text(encoding="utf-8"))
        tc.btn_summary.click()
        check("會後摘要用這場的逐字稿", summarized and summarized[-1].name == "teams_transcript_20261205_100000.jsonl", summarized)

        calls.clear()
        tc.txt_search.setText("会议")
        tc.run_search()
        check("搜尋在背景", "transcripts-search" in calls, calls)
        check("搜尋結果列出句子與場次數", tc.list.count() == 2 and "2 場會議" in tc.lbl_info.text(), tc.lbl_info.text())
        tc.list.setCurrentRow(1)
        html = tc.view.toHtml()
        check("點結果看整場並標出那一句", "陳大華" in tc.view.toPlainText() and "rgba(255,200,0" in html.replace(" ", "") or "#ffc800" in html.lower(),
              html[:200])
        tc.txt_search.setText("找不到的字")
        tc.run_search()
        check("找不到時說明且按鈕停用", "找不到" in tc.lbl_info.text() and not tc.btn_copy.isEnabled())
        tc.txt_search.setText("")
        check("清掉搜尋字回到場次清單", tc.list.count() == 2 and "2 場" in tc.lbl_info.text())
    finally:
        ui_async.run_off_ui = real
        tc.close()
        tc.deleteLater()

    empty = TranscriptCenter(Path(tempfile.mkdtemp()))
    empty.present()
    check("沒有逐字稿時說明", "還沒有逐字稿" in empty.lbl_info.text() and not empty.btn_copy.isEnabled())
    empty.close()
    empty.deleteLater()

    from app import i18n
    i18n.set_language("en")
    try:
        en = TranscriptCenter(make_folder())
        en.present()
        txt = en.lbl_info.text()
        check("英文介面：場次數那行是英文", "meetings" in txt and not i18n.has_cjk(txt), txt)
        en.txt_search.setText("沒有這個字")
        en.run_search()
        check("英文介面：找不到那行是英文（搜尋字照原樣）", "nothing found" in en.lbl_info.text(), en.lbl_info.text())
        check("英文介面：清單第二行是英文", "lines" in en.list.item(0).text() if en.list.count() else True)
        en.close()
        en.deleteLater()
    finally:
        i18n.set_language("zh")


def section_bridge(app) -> None:
    print("F. 逐字稿視窗按鈕、系統匣、字幕卡右鍵")
    from PySide6.QtWidgets import QPushButton

    from app import ui_overlay as uo
    from app.config import AppConfig

    d = make_folder()
    uo.TRANSCRIPTS_DIR = d
    bridge = uo.OverlayBridge(AppConfig())
    btn = bridge._drawer.findChild(QPushButton, "drawerCenter")
    check("逐字稿視窗有「逐字稿中心」按鈕", btn is not None)
    btn.click()
    check("按下開啟逐字稿中心並列出場次", bridge._center is not None and bridge._center.isVisible() and bridge._center.list.count() == 2)
    if bridge._tray is not None:
        acts = [a.text() for a in bridge._tray.contextMenu().actions()]
        check("系統匣有「逐字稿中心」", any("逐字稿中心" in a for a in acts), acts)
    menu = bridge.build_card_menu(7, "Hello there", "你好", False)
    names = {a.objectName(): a for a in menu.actions() if a.objectName()}
    check("右鍵選單有複製原文／譯文／雙語", {"copyOriginal", "copyTranslation", "copyBilingual"} <= set(names), sorted(names))
    names["copyTranslation"].trigger()
    check("複製譯文", app.clipboard().text() == "你好")
    names["copyBilingual"].trigger()
    check("複製雙語", app.clipboard().text() == "Hello there\n你好")
    names["copyOriginal"].trigger()
    check("複製原文", app.clipboard().text() == "Hello there")
    m_same = bridge.build_card_menu(8, "你好", "你好", False)
    same = {a.objectName(): a for a in m_same.actions() if a.objectName()}
    check("同語言時「複製雙語」停用", not same["copyBilingual"].isEnabled() and same["copyOriginal"].isEnabled())
    m_live = bridge.build_card_menu(9, "Hello", "", True)
    live = {a.objectName(): a for a in m_live.actions() if a.objectName()}
    check("還沒翻譯時只能複製原文", live["copyOriginal"].isEnabled() and not live["copyTranslation"].isEnabled())
    bridge._center.close()
    bridge.cleanup() if hasattr(bridge, "cleanup") else None


def section_privacy() -> None:
    print("G. log 不含逐字稿內容")
    import io

    from app import transcript_store as ts
    from app.transcript_center import TranscriptCenter

    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    lg = logging.getLogger("tlt")
    lg.addHandler(h)
    old = lg.level
    lg.setLevel(logging.INFO)
    try:
        d = make_folder()
        out = Path(tempfile.mkdtemp())
        tc = TranscriptCenter(d, save_path=lambda t, de, f: str(out / Path(de).name))
        tc.present()
        tc.export_current("docx")
        ts.search(ts.list_sessions(d), "EVT")
        tc.close()
        tc.deleteLater()
    finally:
        lg.removeHandler(h)
        lg.setLevel(old)
    text = buf.getvalue()
    check("匯出有記錄", "Transcript exported" in text, text)
    check("log 沒有句子、講者", not any(x in text for x in ("EVT", "王小明", "供應商", "Alice")), text)


def main() -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    section_store()
    section_search()
    section_formats()
    section_ui(app)
    section_bridge(app)
    section_privacy()
    for _ in range(10):
        app.processEvents()
    print("ALL_TRANSCRIPT_CENTER_PASSED" if not FAILS else f"TRANSCRIPT_CENTER_FAILED ({len(FAILS)})")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
