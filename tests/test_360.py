"""v3.60 測試：會前簡報預習（英文 .pptx／.docx 整份翻成中英對照的 Word）。

需求：會議前先收到英文簡報，把整份丟進來就拿到中英對照版先讀，同時走一次 3.42 備詞。
全部在鎖螢幕能跑：手做的 .pptx／.docx（加上 PowerPoint 真的存的 roadmap.pptx）、假的翻譯、真的「會前備詞」視窗與字幕視窗（offscreen）。
舊版（3.59）沒有 app/deck_preview.py，整個失敗。執行：.\\.venv\\Scripts\\python.exe tests\\test_360.py
"""
from __future__ import annotations

import gc
import os
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from xml.dom import minidom

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

FAILS: list = []
TMP = Path(tempfile.mkdtemp(prefix="tlt360_"))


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


# ---------------------------------------------------------------- 手做的檔
P = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" ' \
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def sp(ph: str, *paras: str) -> str:
    phx = '<p:ph type="%s"/>' % ph if ph else ""
    nv = f'<p:nvSpPr><p:cNvPr id="2" name="x"/><p:cNvSpPr/><p:nvPr>{phx}</p:nvPr></p:nvSpPr>'
    body = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in paras)
    return f"<p:sp>{nv}<p:spPr/><p:txBody><a:bodyPr/>{body}</p:txBody></p:sp>"


def slide(*shapes: str, table=()) -> str:
    tbl = ""
    if table:
        cells = "".join(f"<a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:t>{c}</a:t></a:r></a:p></a:txBody></a:tc>" for c in table)
        tbl = f'<p:graphicFrame><p:nvGraphicFramePr/><a:graphic><a:graphicData><a:tbl><a:tr>{cells}</a:tr></a:tbl></a:graphicData></a:graphic></p:graphicFrame>'
    return f'<?xml version="1.0"?><p:sld {P}><p:cSld><p:spTree>{"".join(shapes)}{tbl}</p:spTree></p:cSld></p:sld>'


def rels(*pairs) -> str:
    body = "".join(f'<Relationship Id="{i}" Type="x" Target="{t}"/>' for i, t in pairs)
    return f'<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{body}</Relationships>'


def make_pptx(path: Path) -> None:
    """三張投影片；簡報順序 slide3, slide1, slide2（不是照檔名）；備忘稿編號跟投影片不同。"""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/presentation.xml", f'<p:presentation {P}><p:sldIdLst><p:sldId id="256" r:id="rId9"/>'
                                          '<p:sldId id="257" r:id="rId7"/><p:sldId id="258" r:id="rId8"/></p:sldIdLst></p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels", rels(("rId7", "slides/slide1.xml"), ("rId8", "slides/slide2.xml"),
                                                           ("rId9", "slides/slide3.xml"), ("rId1", "slideMasters/slideMaster1.xml")))
        z.writestr("ppt/slides/slide3.xml", slide(sp("ctrTitle", "Q3 Business Review"), sp("subTitle", "Prepared by the EMEA team"),
                                                  sp("sldNum", "1")))
        z.writestr("ppt/slides/slide1.xml", slide(sp("title", "Revenue &amp; margin"),
                                                  sp("body", "Revenue grew 12% year over year.", "Margins were flat.", "2024"),
                                                  sp("ftr", "Confidential"), table=("Region", "Growth", "EMEA")))
        z.writestr("ppt/slides/_rels/slide1.xml.rels", rels(("rId1", "../slideLayouts/slideLayout2.xml"),
                                                            ("rId2", "../notesSlides/notesSlide7.xml")))
        z.writestr("ppt/notesSlides/notesSlide7.xml", slide(sp("sldImg"), sp("body", "Mention the currency effect."), sp("sldNum", "2")))
        z.writestr("ppt/slides/slide2.xml", slide(sp("title", "Next steps"), sp("body", "Revenue grew 12% year over year.", "已經是中文的一行")))


def make_docx(path: Path) -> None:
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

    def para(text, style=""):
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f"<w:p>{ppr}<w:r><w:t>{text}</w:t><w:tab/><w:t>end</w:t></w:r></w:p>"

    body = (para("Project Kestrel", "a3") + para("Intro paragraph about the plan.") + para("Scope", "1")
            + para("We will ship in March.") + '<w:tbl><w:tr><w:tc>' + para("Owner: Dana") + "</w:tc></w:tr></w:tbl>"
            + para("Risks", "Heading2") + para("Supply is tight."))
    styles = (f'<w:styles {W}><w:style w:type="paragraph" w:styleId="1"><w:name w:val="heading 1"/></w:style>'
              '<w:style w:type="paragraph" w:styleId="a3"><w:name w:val="Title"/></w:style>'
              '<w:style w:type="paragraph" w:styleId="a5"><w:name w:val="List Paragraph"/></w:style></w:styles>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {W}><w:body>{body}</w:body></w:document>')
        z.writestr("word/styles.xml", styles)


class FakeTr:
    def __init__(self, fail_on=""):
        self.calls = []
        self.fail_on = fail_on
        self.block = None

    def __call__(self, text, lang):
        if self.block is not None:
            self.block.wait(10)
        self.calls.append((text, lang))
        if self.fail_on and self.fail_on in text:
            raise RuntimeError("engine down")
        return "譯：" + text


# ---------------------------------------------------------------- A 讀檔
def section_a():
    print("[A] 讀 .pptx：照簡報順序、標題、內文、表格、備忘稿（從關聯找）、頁碼頁尾不翻")
    try:
        from app import deck_preview as dp
    except ImportError as exc:
        check("有 app/deck_preview.py", False, exc)
        return
    path = TMP / "review.pptx"
    make_pptx(path)
    secs = dp.read_deck(path)
    check("三張，照簡報裡的順序（不是檔名）", [s.heading for s in secs] == ["Q3 Business Review", "Revenue & margin", "Next steps"],
          [s.heading for s in secs])
    check("編號 1、2、3", [s.number for s in secs] == [1, 2, 3])
    s2 = secs[1]
    texts = [u.text for u in s2.units]
    check("第 2 張：標題先、內文照順序、表格儲存格也有、XML 實體還原", texts[:4] == ["Revenue & margin", "Revenue grew 12% year over year.",
                                                                  "Margins were flat.", "2024"] and {"Region", "Growth", "EMEA"} <= set(texts), texts)
    check("頁尾、頁碼不翻", "Confidential" not in texts and not any(u.text in ("1", "2") for s in secs for u in s.units), texts)
    check("標題標成 title", s2.units[0].kind == "title")
    check("備忘稿：照關聯找到 notesSlide7（只有內文框，沒有頁碼、縮圖）", [u.text for u in s2.notes] == ["Mention the currency effect."],
          [u.text for u in s2.notes])
    check("沒有備忘稿的投影片：空的", secs[0].notes == [] and secs[2].notes == [])
    real = ROOT / "tests" / "_artifacts" / "term_prep" / "roadmap.pptx"
    if real.is_file():
        rs = dp.read_deck(real)
        check("PowerPoint 真的存的檔：兩張、標題、內文、備忘稿都讀得到", len(rs) == 2 and rs[1].heading == "Agenda"
              and len(rs[1].units) >= 4 and rs[1].notes, [(s.heading, len(s.units), len(s.notes)) for s in rs])
    print("[A2] 讀 .docx：標題樣式（中文 Word 的樣式代號是數字）開新的一節")
    d = TMP / "plan.docx"
    make_docx(d)
    ds = dp.read_deck(d)
    check("節：開頭（Title）、Scope、Risks", [s.heading for s in ds] == ["Project Kestrel end", "Scope end", "Risks end"],
          [s.heading for s in ds])
    check("內文照順序、表格裡的段落也有、tab 變空白", [u.text for u in ds[1].units] == ["Scope end", "We will ship in March. end", "Owner: Dana end"],
          [u.text for u in ds[1].units])
    for bad, msg in ((TMP / "x.pdf", "只支援"), (TMP / "broken.pptx", "壞掉")):
        bad.write_bytes(b"not a zip")
        try:
            dp.read_deck(bad)
            check(f"讀不了的檔有說明（{bad.suffix}）", False)
        except Exception as exc:  # noqa: BLE001
            check(f"讀不了的檔有說明（{bad.suffix}）", type(exc).__name__ == "PrepError" and msg in str(exc), exc)


# ---------------------------------------------------------------- B 翻譯
def section_b():
    print("[B] 翻譯：同一段只翻一次、數字和已經是中文的不翻、很長的切句、一段失敗不影響別段")
    from app import deck_preview as dp

    path = TMP / "review.pptx"
    secs = dp.read_deck(path)
    tr = FakeTr()
    stats = dp.translate_sections(secs, tr, "zh-TW")
    srcs = [t for t, _ in tr.calls]
    check("重複的句子只送一次", srcs.count("Revenue grew 12% year over year.") == 1, srcs)
    check("第二次用同一個翻譯", secs[2].units[1].translation == "譯：Revenue grew 12% year over year.")
    check("只有數字的不翻（照原樣）", "2024" not in srcs and [u for u in secs[1].units if u.text == "2024"][0].skipped)
    check("已經是中文的不翻", "已經是中文的一行" not in srcs)
    check("送出去的語言：英文", all(lang == "en" for _, lang in tr.calls))
    check("備忘稿也翻", secs[1].notes[0].translation == "譯：Mention the currency effect.")
    check("數量統計（給 log，不含內容）", stats["reused"] == 1 and stats["skipped"] == 2 and stats["failed"] == 0, stats)
    long = " ".join(f"Sentence number {i} explains a point in detail." for i in range(40))
    sec = [dp.Section(units=[dp.Unit(long), dp.Unit("Bad line here"), dp.Unit("Good line")])]
    tr2 = FakeTr(fail_on="Bad")
    st2 = dp.translate_sections(sec, tr2, "zh-TW")
    sent = [t for t, _ in tr2.calls]
    check("很長的段落切成幾塊（每塊 ≤ 500 字、整句不切斷）", len(sent) >= 5 and all(len(t) <= dp.MAX_PIECE_CHARS for t in sent[:-2])
          and all(t.endswith(".") for t in sent[:-2]), [len(t) for t in sent])
    check("切開翻的接回同一格", sec[0].units[0].translation.count("譯：") == len(sent) - 2)
    check("一段失敗：寫明失敗，別段照翻", sec[0].units[1].translation.startswith(dp.FAIL_MARK) and sec[0].units[2].translation == "譯：Good line"
          and st2["failed"] == 1, (sec[0].units[1].translation, st2))
    ev = threading.Event()
    ev.set()
    try:
        dp.translate_sections(dp.read_deck(path), FakeTr(), "zh-TW", cancel=ev)
        check("取消就停", False)
    except dp.Cancelled:
        check("取消就停", True)
    for t in ("Kestrel 2027 產品路線圖", "NXT-220 EVT 進度", "主講：陳大文協理 / Okonkwo Adeyemi", "Lumivox 與 Zephyra 感測器整合"):
        check(f"中文夾型號、人名算中文（不送去翻）：{t}", dp.guess_lang(t) == "zh", dp.guess_lang(t))
    check("英文句子夾中文名字算英文", dp.guess_lang("Ask 林美華 about the RMA flow") == "en")
    check("目標英文時：英文不翻、中文翻", dp.same_language(dp.guess_lang("Hello there"), "en") and not dp.same_language(dp.guess_lang("你好"), "en"))


# ---------------------------------------------------------------- C Word
def section_c():
    print("[C] 做出來的 Word：每張一節、兩欄表格左原文右譯文、備忘稿另一個表格、欄名每頁重複、XML 正確")
    from app import deck_preview as dp

    secs = dp.read_deck(TMP / "review.pptx")
    dp.translate_sections(secs, FakeTr(), "zh-TW")
    data = dp.build_docx(secs, "review.pptx", True)
    with zipfile.ZipFile(__import__("io").BytesIO(data)) as z:
        doc = z.read("word/document.xml").decode("utf-8")
        names = set(z.namelist())
    try:
        minidom.parseString(doc)
        ok = True
    except Exception as exc:  # noqa: BLE001
        ok = exc
    check("document.xml 是正確的 XML", ok is True, ok)
    check("Word 需要的檔都在", {"[Content_Types].xml", "word/document.xml", "word/styles.xml", "_rels/.rels"} <= names, names)
    check("每張一個標題「第 N 張：標題」", "第 1 張：Q3 Business Review" in doc and "第 2 張：Revenue &amp; margin" in doc and "第 3 張：Next steps" in doc)
    check("表格：3 張投影片 + 1 份備忘稿 = 4 個", doc.count("<w:tbl>") == 4, doc.count("<w:tbl>"))
    check("欄名「原文｜譯文」每頁重複", doc.count("<w:tblHeader/>") == 4 and doc.count(">原文<") == 4 and doc.count(">譯文<") == 4)
    i, j = doc.find(">Margins were flat.<"), doc.find(">譯：Margins were flat.<")
    check("同一列：左原文、右譯文", 0 < i < j and "</w:tr>" not in doc[i:j], (i, j))
    check("備忘稿有標題和翻譯", "備忘稿" in doc and "譯：Mention the currency effect." in doc)
    check("沒翻的（數字、中文）右邊照原樣", doc.count(">2024<") == 2 and doc.count(">已經是中文的一行<") == 2)
    check("寫明是自動翻譯、以原文為準", "以原文為準" in doc)


# ---------------------------------------------------------------- D 存檔
def section_d():
    print("[D] 存檔：原檔旁邊 _雙語.docx、絕不覆蓋、取消不留半個檔、讀不了的檔說原因")
    from app import deck_preview as dp

    folder = TMP / "d"
    folder.mkdir()
    src = folder / "deck.pptx"
    make_pptx(src)
    (folder / "deck_雙語.docx").write_bytes(b"user's own file")
    job = dp.run_job(dp.DeckJob(src), FakeTr(), "zh-TW")
    check("做完", job.state == "done", (job.state, job.error))
    check("已經有同名檔：存成 (2)，原本的不動", job.out_path == folder / "deck_雙語 (2).docx"
          and (folder / "deck_雙語.docx").read_bytes() == b"user's own file", job.out_path)
    check("沒有留下 .part", not list(folder.glob("*.part")))
    check("進度：每段都算到", job.done == job.total and job.total == 13, (job.done, job.total))
    tr = FakeTr()
    job2 = dp.DeckJob(src)
    tr_calls = []

    def slow(text, lang):
        tr_calls.append(text)
        if len(tr_calls) == 3:
            job2.cancel.set()
        return "x"

    dp.run_job(job2, slow, "zh-TW")
    check("做到一半取消：狀態是取消、沒有新的檔", job2.state == "cancelled" and len(list(folder.glob("*.docx"))) == 2, job2.state)
    bad = folder / "bad.pptx"
    bad.write_bytes(b"x")
    job3 = dp.run_job(dp.DeckJob(bad), tr, "zh-TW")
    check("壞掉的檔：失敗並說原因", job3.state == "failed" and "壞掉" in job3.error, job3.error)
    empty = folder / "empty.pptx"
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("ppt/presentation.xml", f"<p:presentation {P}/>")
    job4 = dp.run_job(dp.DeckJob(empty), tr, "zh-TW")
    check("沒有文字的檔：說沒有文字", job4.state == "failed" and "沒有文字" in job4.error, job4.error)


# ---------------------------------------------------------------- E 排隊
class FakeEngine:
    def __init__(self, local=True, target="zh-TW"):
        self.local = local
        self.target = target
        self.tr = FakeTr()

    def translate(self, text, lang):
        return self.tr(text, lang)

    def target_language(self):
        return self.target

    def local_translation(self):
        return self.local


def section_e():
    print("[E] 背景排隊：即時監聽時暫停、停止後接著翻；同一份不重複排")
    from app import deck_preview as dp

    folder = TMP / "e"
    folder.mkdir()
    src = folder / "q.pptx"
    make_pptx(src)
    eng = FakeEngine()
    seen = []
    q = dp.DeckQueue(lambda: eng, lambda j: seen.append(j.state))
    q.set_gate(ready=True, listening=True)
    jobs = q.add([src, src, folder / "x.txt"])
    check("同一份只排一次、不是簡報的不收", len(jobs) == 1)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 3 and jobs[0].state != "paused":
        time.sleep(0.02)
    check("監聽中：暫停、還沒翻", jobs[0].state == "paused" and not eng.tr.calls, (jobs[0].state, len(eng.tr.calls)))
    q.set_gate(listening=False)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 5 and jobs[0].state != "done":
        time.sleep(0.02)
    check("停止監聽後接著翻完", jobs[0].state == "done" and jobs[0].out_path is not None and jobs[0].out_path.is_file(), jobs[0].state)
    eng.tr.block = threading.Event()
    j2 = q.add([folder / "q2.pptx"] if (make_pptx(folder / "q2.pptx") or True) else [])
    time.sleep(0.3)
    q.close()
    eng.tr.block.set()
    check("關程式：做到一半的取消、不留檔", j2[0].state in ("cancelled", "running") and not (folder / "q2_雙語.docx").exists(), j2[0].state)


# ---------------------------------------------------------------- F 雲端
def section_f():
    print("[F] 會送到網路的翻譯先問（U9）")
    from app import deck_preview as dp
    from app.config import AppConfig

    def name(prov, local_ai=True, url=""):
        c = AppConfig()
        c.translator_provider = prov
        if url:
            c.translator_base_url = url
        return dp.cloud_name(c, local_ai)

    check("離線翻譯：不問", name("offline_nmt") == "")
    check("智慧自動、這台有 AI 離線翻譯：不問", name("auto_best", True) == "")
    check("智慧自動、這台沒有 AI 離線翻譯：問（可能用線上）", name("auto_best", False) != "")
    check("免費線上：問", name("google_gtx") != "" and name("free_builtin") != "")
    check("本機 LM Studio：不問", name("lm_studio", url="http://127.0.0.1:1234/v1") == "")
    check("另一台電腦的 LM Studio：問", name("lm_studio", url="http://192.168.1.5:1234/v1") != "")
    check("雲端 API：問", name("custom", url="https://api.example.com/v1") != "" and name("openai") != "")
    check("自己架在本機的相容 API：不問", name("custom", url="http://localhost:8080/v1") == "")


# ---------------------------------------------------------------- G 真視窗
def section_g():
    print("[G] 真的「會前備詞」視窗＋字幕視窗：讀了簡報才能按、問了才送、做好通知、按「打開」開檔")
    import app.config as cfg_mod
    from app import hotkeys as hk
    from app import i18n

    try:
        from PySide6.QtWidgets import QApplication

        from app.term_prep_dialog import TermPrepDialog
        from app.ui_overlay import create_overlay_engine
    except Exception as exc:  # noqa: BLE001
        check("Qt 可以用", False, exc)
        return
    app = QApplication.instance() or QApplication(sys.argv)
    folder = TMP / "g"
    folder.mkdir()
    src = folder / "Weekly Review.pptx"
    make_pptx(src)
    other = folder / "agenda.txt"
    other.write_text("Agenda: Kestrel launch", encoding="utf-8")
    eng = FakeEngine(local=False)
    engine = bridge = win = dlg = None
    opened = []
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.whats_new_seen = "9.99"
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        cfg.translator_provider = "google_gtx"
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        bridge.set_file_engine(lambda: eng)
        bridge._open_file = lambda p: opened.append(Path(p))
        win.show()
        pump(0.3)
        bridge._notice = None
        bridge._notice_queue.clear()
        plain = TermPrepDialog({}, lambda items: 0, run_off_ui=None)
        check("設定裡開的會前備詞：沒有中英對照按鈕", not plain.btn_deck.isVisibleTo(plain))
        plain.deleteLater()
        dlg = TermPrepDialog({}, lambda items: 0, run_off_ui=None, on_deck=bridge.start_deck_preview)
        dlg.show()
        pump(0.1)
        check("系統匣開的：有「📖 做中英對照 Word」", dlg.btn_deck.isVisible())
        dlg.load_paths([str(other)])
        check("只讀了文字檔：不能按", not dlg.btn_deck.isEnabled())
        dlg.load_paths([str(src)])
        check("讀了 .pptx：可以按，專有名詞也照樣找（3.42）", dlg.btn_deck.isEnabled() and dlg.tbl.rowCount() > 0, dlg.tbl.rowCount())
        asked = []
        dlg._confirm_cloud = lambda engine_name, names: asked.append((engine_name, names)) or False
        msg = dlg._make_deck()
        check("免費線上翻譯：先問，問的時候寫檔名", asked and asked[0][1] == ["Weekly Review.pptx"], asked)
        check("按「不要」：什麼都沒送", not eng.tr.calls and "沒有送出" in msg and (bridge._deck_queue is None or not bridge._deck_queue.jobs), msg)
        dlg._confirm_cloud = lambda engine_name, names: True
        msg = dlg._make_deck()
        check("按「要」：開始做，說可以先關視窗", "開始做 1 份" in msg and "可以先關掉" in msg, msg)
        dlg.close()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and bridge.noticeText == "":
            pump(0.05)
        out = folder / "Weekly Review_雙語.docx"
        check("做好：原檔旁邊有 _雙語.docx", out.is_file())
        check("字幕視窗通知：寫檔名、按鈕「打開」", "Weekly Review_雙語.docx" in bridge.noticeText and bridge.noticeAction == "打開"
              and bridge.noticeDismiss == "知道了", (bridge.noticeText, bridge.noticeAction))
        bridge.acceptNotice()
        check("按「打開」：用預設程式開那個檔", opened == [out], opened)
        check("通知收起來", bridge.noticeText == "", (bridge._notice, bridge._notice_queue))
        # 監聽中按：排著，停止後才翻
        eng2 = FakeEngine(local=True)
        bridge.set_file_engine(lambda: eng2)
        if bridge._deck_queue is not None:
            bridge._deck_queue.close()
            bridge._deck_queue = None
        bridge._cfg.translator_provider = "auto_best"
        bridge._is_running = True
        src2 = folder / "second.pptx"
        make_pptx(src2)
        msg = bridge.start_deck_preview([str(src2)], confirm=lambda *a: (_ for _ in ()).throw(AssertionError("asked")))
        check("這台有 AI 離線翻譯：不問就做", "開始做" in msg, msg)
        check("監聽中按：說停止後接著翻", "停止後接著翻" in msg, msg)
        pump(0.5)
        check("監聽中：還沒翻", not eng2.tr.calls)
        bridge.set_running_state(False)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (folder / "second_雙語.docx").exists():
            pump(0.05)
        check("停止監聽後做完", (folder / "second_雙語.docx").is_file())
        pump(0.2)
        bridge.dismissNotice()
        # 英文介面
        bridge.setUiLanguage("en")
        src3 = folder / "third.pptx"
        make_pptx(src3)
        msg = bridge.start_deck_preview([str(src3)])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and bridge.noticeText == "":
            pump(0.05)
        out3 = folder / "third_bilingual.docx"
        check("英文介面：檔名 _bilingual.docx", out3.is_file())
        check("英文介面：訊息、通知、按鈕沒有中文", not i18n.has_cjk(msg) and not i18n.has_cjk(bridge.noticeText)
              and not i18n.has_cjk(bridge.noticeAction), (msg, bridge.noticeText, bridge.noticeAction))
        if out3.is_file():
            with zipfile.ZipFile(out3) as z:
                doc = z.read("word/document.xml").decode("utf-8")
            check("英文介面的 Word：Slide N、Original／Translation", "Slide 2: Revenue" in doc and ">Original<" in doc and ">Translation<" in doc)
        bridge.dismissNotice()
        bridge.setUiLanguage("zh")
    finally:
        i18n.set_language("zh")
        if dlg is not None:
            dlg.deleteLater()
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


# ---------------------------------------------------------------- I #76
def section_i():
    print("[I] #76 做完只通知一次（主執行緒忙、進度通知排著的時候也是）：影片字幕、簡報中英對照")
    import importlib.util

    import app.config as cfg_mod
    from app import deck_preview as dp
    from app import hotkeys as hk

    try:
        from PySide6.QtWidgets import QApplication

        from app.ui_overlay import create_overlay_engine
    except Exception as exc:  # noqa: BLE001
        check("Qt 可以用", False, exc)
        return
    spec = importlib.util.spec_from_file_location("t359", ROOT / "tests" / "test_359.py")
    t359 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(t359)
    app = QApplication.instance() or QApplication(sys.argv)
    folder = TMP / "i"
    folder.mkdir()
    media = folder / "talk.mkv"
    t359.make_media(media, 30.0)
    deck = folder / "deck.pptx"
    make_pptx(deck)
    engine = bridge = None
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.whats_new_seen = "9.99"
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        cfg.auto_save_transcript = False
        engine, bridge = create_overlay_engine(app, cfg)
        bridge.set_ready_state(True)
        veng = t359.FakeEngine(folder)
        bridge.set_file_engine(lambda: veng)
        tray = []
        bridge.notify_tray = lambda *a: tray.append(a[0])
        q = bridge._ensure_video_queue()
        jobs = q.add([media])
        t0 = time.monotonic()
        while jobs[0].state != "done" and time.monotonic() - t0 < 30:
            time.sleep(0.05)  # 主執行緒故意不處理事件：進度通知排著
        pump(0.5)
        check("影片字幕做完：系統匣只通知一次（主執行緒忙的時候也是）", jobs[0].state == "done" and tray.count("影片字幕完成") == 1,
              (jobs[0].state, tray))
        deng = FakeEngine(local=True)
        bridge.set_file_engine(lambda: deng)
        bridge._notice = None
        bridge._notice_queue.clear()
        dq = bridge._ensure_deck_queue()
        djobs = dq.add([deck])
        t0 = time.monotonic()
        while djobs[0].state != "done" and time.monotonic() - t0 < 30:
            time.sleep(0.05)
        pump(0.5)
        check("簡報中英對照做完：通知列只出現一次", djobs[0].state == "done" and bridge._notice is not None
              and bridge._notice[0] == "deck_done" and not bridge._notice_queue and tray.count("中英對照做好了") == 1,
              (djobs[0].state, bridge._notice, len(bridge._notice_queue), tray))
        bridge.dismissNotice()
    finally:
        if bridge is not None:
            bridge.cleanup()
            pump(0.2)
            bridge.deleteLater()
            app.processEvents()
        engine = bridge = None  # noqa: F841
        gc.collect()


def section_h():
    print("[H] 接線與文字")
    import json

    ui = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    check("系統匣的會前備詞接上中英對照", "on_deck=self.start_deck_preview" in ui)
    check("關程式時取消做到一半的", "self._deck_queue.close()" in ui)
    en = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))["strings"]
    for k in ("📖 做中英對照 Word", "打開", "送到網路翻譯？", "中英對照做好了", "免費線上翻譯", "雲端 API",
              "這個檔裡沒有文字可以翻。", "中英對照只支援 .pptx、.docx。"):
        check(f"英文表有「{k[:20]}」", k in en)


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    section_e()
    section_f()
    section_g()
    section_i()
    section_h()
    print(f"failed {len(FAILS)}: {FAILS}" if FAILS else "", flush=True)
    print("ALL_V360_PASSED" if not FAILS else "SOME_V360_FAILED")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
