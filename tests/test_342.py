"""v3.42 會前一鍵備詞（路線圖 v2）。

需求（L6，測試照這些寫，不照實作寫）：
- 把 Teams 邀請、議程或簡報（.pptx／.docx）丟進來，或貼上文字
- 自動挑出人名、產品名、縮寫
- 勾選後加入詞彙表，辨識跟翻譯就會用它（3.38 實測：給了詞彙表的雲端辨識，19 個台灣人名認對 5–7 → 18 次）
最保守的做法：只列出候選，使用者勾了才加；不改使用者原本的寫法；不連網；讀不了的檔講清楚原因。
「辨識就會用」：語音辨識（faster-whisper hotwords、雲端 prompt）只看詞彙表前 24 個詞 → 勾的詞要排在最前面，
詞彙表本來就有 24 個以上的詞時，舊做法（加在最後面）辨識根本看不到它們（B 會抓到）。

A 讀檔：真的 .docx／.pptx／.xlsx／.ics（折行、出席者）／.eml（內文＋附件邀請）／貼上文字；Teams 邀請固定說明文字、
  網址、email 不算詞。
B 加入詞彙表後，辨識（hotwords、雲端 prompt）與翻譯（protect_terms）真的用到；沒勾的不加；已有的寫法不蓋掉。
C 壞檔與安全：壓縮炸彈、壞 zip、舊格式／.msg／.pdf 的說明、XML 實體不展開、超大檔。
D 真視窗：選檔、拖放、貼上、勾選與改寫法、加入；設定頁與系統匣都有入口；英文介面沒有中文。
E log 只有數量（U15）。
F 真的 PowerPoint 存的 .pptx（tools/make_term_prep_samples.ps1；沒有檔就跳過）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_342.py
"""
import copy
import logging
import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QDropEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from app import config as cfg_mod  # noqa: E402

_tmp = tempfile.TemporaryDirectory()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(_tmp.name), Path(_tmp.name) / "config.json"  # 測試不碰真的設定檔
WORK = Path(_tmp.name) / "docs"
WORK.mkdir()

try:
    from app import term_prep as tp
except ImportError:  # 3.41 以前沒有
    tp = None

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)
    return bool(cond)


def run(name, fn, *a):
    try:
        return fn(*a)
    except Exception as e:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        check(f"{name} 跑得完", False, repr(e))
        return None


# ---------------------------------------------------------------- 測試用文件（真的 Office 檔結構）
def make_docx(path: Path, paragraphs):
    body = "".join(
        "<w:p><w:r><w:t xml:space=\"preserve\">" + p.replace("&", "&amp;").replace("<", "&lt;") + "</w:t></w:r></w:p>"
        for p in paragraphs
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<?xml version=\"1.0\"?><Types/>")
        z.writestr("word/document.xml",
                   "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
                   "<w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\"><w:body>"
                   + body + "</w:body></w:document>")


def make_pptx(path: Path, slides, notes=()):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<?xml version=\"1.0\"?><Types/>")
        z.writestr("ppt/presentation.xml", "<p:presentation/>")
        for i, lines in enumerate(slides, 1):
            paras = "".join(f"<a:p><a:r><a:rPr lang=\"en-US\"/><a:t>{t}</a:t></a:r></a:p>" for t in lines)
            z.writestr(f"ppt/slides/slide{i}.xml",
                       "<p:sld xmlns:a=\"a\" xmlns:p=\"p\"><p:cSld><p:spTree><p:sp><p:txBody>" + paras
                       + "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>")
        for i, t in enumerate(notes, 1):
            z.writestr(f"ppt/notesSlides/notesSlide{i}.xml", f"<p:notes xmlns:a=\"a\"><a:p><a:r><a:t>{t}</a:t></a:r></a:p></p:notes>")


ICS = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    "SUMMARY:Q3 roadmap sync with Fabrikam\r\n"
    "ORGANIZER;CN=\"Chen, Wei\":mailto:wei.chen@contoso.com\r\n"
    "ATTENDEE;ROLE=REQ-PARTICIPANT;CN=Priya Sharma;RSVP=TRUE:mailto:priya@contoso.com\r\n"
    "ATTENDEE;ROLE=REQ-PARTICIPANT;CN=林美華:mailto:meihua@contoso.com\r\n"
    "ATTENDEE;CN=room-12F@contoso.com:mailto:room-12F@contoso.com\r\n"
    "DESCRIPTION:Agenda: Lumivox launch plan\\, NXT-220 pricing\\nOwner: Okonkwo\r\n"
    "  Adeyemi will present the Kestrel demo.\\n\\n________________________________________\\n"
    "Microsoft Teams Need help?\\nJoin the meeting now\\nMeeting ID: 245 812 090 714\\nPasscode: Xb7qA2\\n"
    "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc\\nDial in by phone\\n+1 323-555-0100\\,\\,812090#\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)

TEAMS_INVITE_ZH = """Q3 產品檢討會
與會者：陳大文、王小明、Tom Baker
議程：ZPH520 韌體、ZPH330UV2 EVT 進度，請王小明經理說明 ZP342+ 出貨。
________________________________________________________________________________
Microsoft Teams 需要協助？
立即加入會議
會議識別碼: 245 812 090 714
密碼: Xb7qA2
撥入電話
深入了解 | 會議選項
"""


def terms(cands):
    return {c.term for c in cands}


def by_term(cands):
    return {c.term: c for c in cands}


# ---------------------------------------------------------------- A 讀檔
def section_a():
    print("A 讀檔：簡報、文件、試算表、邀請、email、貼上文字")
    if not check("有會前備詞模組（app/term_prep.py）", tp is not None):
        return
    d = WORK / "議程.docx"
    make_docx(d, ["Project Kestrel kickoff", "Our next step is the Kestrel pilot.", "Presenter: Okonkwo Adeyemi", "請林美華協理報告 Lumivox 的 EVT 進度",
                  "R&D budget for NXT-220 & ZPH520"])
    s = tp.read_file(d)
    c, _ = tp.extract(s)
    bt = by_term(c)
    check(".docx：講者英文名（標籤後）＝人名、預設勾", "Okonkwo Adeyemi" in bt and bt["Okonkwo Adeyemi"].kind == tp.KIND_PERSON
          and bt["Okonkwo Adeyemi"].checked, sorted(bt))
    check(".docx：中文名＋職稱（林美華協理）＝人名", "林美華" in bt and bt["林美華"].kind == tp.KIND_PERSON, sorted(bt))
    check(".docx：產品型號（NXT-220、ZPH520）、產品名（Lumivox）都列出、預設勾",
          {"NXT-220", "ZPH520", "Lumivox"} <= set(bt) and all(bt[t].checked for t in ("NXT-220", "ZPH520", "Lumivox")), sorted(bt))
    check(".docx：字典裡也有的產品名（Kestrel）在句中出現時列出、預設不勾", "Kestrel" in bt and not bt["Kestrel"].checked, sorted(bt))
    check(".docx：型號裡的字母不再單獨算縮寫（NXT）", "NXT" not in bt, sorted(bt))
    check(".docx：XML 的 &amp; 轉回 &（R&D 不會變成 R&amp;D）", "R&D" in s.text and "&amp;" not in s.text, s.text[:200])
    check(".docx：縮寫 EVT 列出", "EVT" in bt, sorted(bt))

    p = WORK / "deck.pptx"
    make_pptx(p, [["Roadmap 2027", "Contoso SmartHub with Zephyra sensor"], ["Q&amp;A", "Thank you"]],
              notes=["Mention Ignatius Wexford from Fabrikam"])
    c, _ = tp.extract(tp.read_file(p))
    bt = by_term(c)
    check(".pptx：投影片的產品名（SmartHub、Zephyra）", {"SmartHub", "Zephyra"} <= set(bt), sorted(bt))
    check(".pptx：備忘稿裡的人名（Ignatius Wexford）也讀到", "Ignatius Wexford" in bt, sorted(bt))
    check(".pptx：一般字（Roadmap、Thank you、Q&A）不算", not ({"Roadmap", "Thank", "Q&A"} & set(bt)), sorted(bt))

    x = WORK / "tracker.xlsx"
    with zipfile.ZipFile(x, "w") as z:
        z.writestr("xl/sharedStrings.xml", "<sst><si><t>Owner</t></si><si><t>Thandiwe Mbeki</t></si><si><r><t>FW-9X</t></r></si></sst>")
    c, _ = tp.extract(tp.read_file(x))
    check(".xlsx：儲存格文字（人名、型號）", {"Thandiwe Mbeki", "FW-9X"} <= terms(c), sorted(terms(c)))

    i = WORK / "invite.ics"
    i.write_bytes(ICS.encode("utf-8"))
    c, _ = tp.extract(tp.read_file(i))
    bt = by_term(c)
    check(".ics：出席者與主辦人的名字（Chen, Wei → Wei Chen）＝人名、預設勾",
          all(n in bt and bt[n].kind == tp.KIND_PERSON and bt[n].checked for n in ("Wei Chen", "Priya Sharma", "林美華")), sorted(bt))
    check(".ics：說明裡的產品名、折行接回去的名字（Okonkwo、Adeyemi、Lumivox、NXT-220、Kestrel）",
          {"Lumivox", "NXT-220", "Kestrel", "Okonkwo Adeyemi"} <= set(bt), sorted(bt))
    noise = {t for t in bt if any(w in t.lower() for w in ("teams", "passcode", "meeting", "dial", "microsoft", "join", "contoso.com", "room-12f"))}
    check(".ics：Teams 說明文字、會議室信箱、網址都不算", not noise, sorted(noise))

    e = WORK / "invite.eml"
    e.write_bytes((
        "From: \"Huang, Mei-Ling\" <meiling@contoso.com>\r\nTo: Rashid Qureshi <rq@contoso.com>, team@contoso.com\r\n"
        "Subject: Prep for Vantor review\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=\"XX\"\r\n\r\n"
        "--XX\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nPlease bring the Halvorsen numbers.\r\n"
        "--XX\r\nContent-Type: text/calendar; method=REQUEST; charset=utf-8\r\n\r\n" + ICS + "\r\n--XX--\r\n"
    ).encode("utf-8"))
    c, _ = tp.extract(tp.read_file(e))
    bt = by_term(c)
    check(".eml：寄件者／收件者名字、主旨與內文、附件邀請的出席者",
          {"Mei-Ling Huang", "Rashid Qureshi", "Vantor", "Halvorsen", "Priya Sharma"} <= set(bt), sorted(bt))
    check(".eml：email 地址不算詞", not any("@" in t or "contoso" in t.lower() for t in bt), sorted(bt))

    c, _ = tp.extract(tp.from_text(TEAMS_INVITE_ZH))
    bt = by_term(c)
    check("貼上中文邀請：與會者名單（陳大文、王小明、Tom Baker）＝人名", {"陳大文", "王小明", "Tom Baker"} <= set(bt), sorted(bt))
    check("貼上中文邀請：型號與縮寫（ZPH520、ZPH330UV2、ZP342+、EVT）", {"ZPH520", "ZPH330UV2", "ZP342+", "EVT"} <= set(bt), sorted(bt))
    bad = {t for t in bt if t in ("Microsoft", "Teams", "Q3", "Xb7qA2") or "會議" in t or t.isdigit()}
    check("貼上中文邀請：Teams 說明、會議識別碼、密碼、季度（Q3）不算", not bad, sorted(bad))
    c, _ = tp.extract(tp.from_text(ICS))
    check("貼上整段 iCalendar 也當邀請讀（出席者）", "Priya Sharma" in terms(c), sorted(terms(c)))

    common = tp.from_text("We will review the sales numbers. Next we met John Smith yesterday. The Board Meeting is on Monday.")
    c, _ = tp.extract(common)
    bt = by_term(c)
    check("一般英文字組成的大寫詞組（John Smith）列出但預設不勾；Monday 不列",
          "John Smith" in bt and not bt["John Smith"].checked and "Monday" not in bt, {t: v.checked for t, v in bt.items()})
    c, skipped = tp.extract(tp.from_text("ZPH520 and EVT and Lumivox"), glossary=["evt", "Lumivox"])
    check("已在詞彙表的詞不列（大小寫不分），另外算數量", terms(c) == {"ZPH520"} and skipped == 2, (terms(c), skipped))
    c, _ = tp.extract(tp.from_text("今天天氣很好，大家準時開會。高雄廠區的產能會再確認。"))
    check("一般中文句子不會挑出假人名（高雄、大家…）", not c, sorted(terms(c)))


# ---------------------------------------------------------------- B 加入後辨識與翻譯真的用到
def section_b():
    print("B 勾選後加入詞彙表：辨識與翻譯真的用到")
    if tp is None:
        check("有會前備詞模組", False)
        return
    from app.translator import protect_terms
    from app.vad_asr import WhisperASR

    cfg = cfg_mod.AppConfig()
    for i in range(30):  # 使用者原本就有很多詞（預設 17 個＋自己加的）
        cfg.glossary[f"TERMX{i:02d}"] = f"TERMX{i:02d}"
    cfg.glossary["Lumivox"] = "露米沃"  # 使用者自己的寫法
    picked = [("Wei Chen", "Wei Chen"), ("林美華", "林美華"), ("NXT-220", "NXT-220"), ("Lumivox", "Lumivox")]
    new, added = tp.merge_glossary(cfg.glossary, picked)
    check("新加入 3 個（Lumivox 本來就有）", added == 3, added)
    check("已有的詞保留使用者的寫法（Lumivox → 露米沃）", new.get("Lumivox") == "露米沃", new.get("Lumivox"))
    check("原本的詞一個都沒少", set(cfg.glossary) <= set(new) and len(new) == len(cfg.glossary) + 3, len(new))
    cfg2 = copy.deepcopy(cfg)
    cfg2.glossary = new
    hot = WhisperASR._glossary_hotwords(cfg2) or ""
    check("本機辨識（hotwords，只看前 24 個）有勾的詞", all(t in hot for t, _ in picked), hot[:200])
    asr = WhisperASR.__new__(WhisperASR)
    try:
        prompt = WhisperASR.cloud_prompt(asr, cfg2) or ""
    except Exception as exc:  # noqa: BLE001
        prompt = repr(exc)
    check("雲端辨識的 prompt 也有勾的詞", all(t in prompt for t, _ in picked), prompt[:200])
    # 舊做法（加在詞彙表最後面）辨識看不到：證明排到最前面是必要的
    old = dict(cfg.glossary)
    for t, v in picked:
        old.setdefault(t, v)
    cfg3 = copy.deepcopy(cfg)
    cfg3.glossary = old
    hot_old = WhisperASR._glossary_hotwords(cfg3) or ""
    check("（對照）加在最後面時辨識看不到這些詞——所以要排最前面", not any(t in hot_old for t, _ in picked[:3]), hot_old[:120])
    text, mapping = protect_terms("Wei Chen will demo NXT-220 tomorrow", new, "zh-TW")
    check("翻譯時保護勾的詞（人名、型號不被翻掉）", {"Wei Chen", "NXT-220"} <= set(mapping.values()) and "Wei Chen" not in text,
          (text, mapping))
    new2, added2 = tp.merge_glossary(new, [])
    check("沒勾任何詞＝詞彙表不變", new2 == new and added2 == 0)
    new3, _ = tp.merge_glossary({"A": "a"}, [("  ", "x"), ("NXT-220", "")])
    check("空白的詞不加；寫法留空＝保留原文", new3 == {"NXT-220": "NXT-220", "A": "a"}, new3)


# ---------------------------------------------------------------- C 壞檔與安全
def section_c():
    print("C 壞檔、超大檔、舊格式：講清楚原因，不當掉")
    if tp is None:
        check("有會前備詞模組", False)
        return

    def err(path):
        try:
            tp.read_file(path)
        except tp.PrepError as exc:
            return str(exc)
        return ""

    for ext, want in ((".doc", "另存"), (".ppt", "另存"), (".msg", ".ics"), (".pdf", "貼上"), (".png", "支援")):
        f = WORK / f"x{ext}"
        f.write_bytes(b"\x00\x01")
        msg = err(f)
        check(f"{ext}：說明怎麼辦（{want}）", want in msg, msg)
    bad = WORK / "broken.pptx"
    bad.write_bytes(b"PK\x03\x04 not really a zip")
    check("壞掉的 .pptx：說讀不出來", "讀不出來" in err(bad), err(bad))
    bomb = WORK / "bomb.docx"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "<w:document>" + " " * (tp.MAX_MEMBER_BYTES + 10) + "</w:document>")
    check(f"壓縮炸彈（解開超過 {tp.MAX_MEMBER_BYTES // 1048576} MB）：不解開", "太大" in err(bomb), err(bomb))
    check("壓縮後檔案其實很小（證明是炸彈不是大檔）", bomb.stat().st_size < 1_000_000, bomb.stat().st_size)
    big = WORK / "big.txt"
    with open(big, "wb") as f:
        f.seek(tp.MAX_FILE_BYTES + 1)
        f.write(b"\0")
    check("超過上限的檔：不讀", "太大" in err(big), err(big))
    check("找不到的檔：說找不到", "找不到" in err(WORK / "nope.docx"), err(WORK / "nope.docx"))
    xxe = WORK / "xxe.docx"
    with zipfile.ZipFile(xxe, "w") as z:
        z.writestr("word/document.xml", "<?xml version=\"1.0\"?><!DOCTYPE d [<!ENTITY x SYSTEM \"file:///c:/windows/win.ini\">]>"
                                         "<w:document><w:p><w:r><w:t>Zorbex &x; demo</w:t></w:r></w:p></w:document>")
    s = tp.read_file(xxe)
    check("XML 外部實體不展開（不讀電腦上的其他檔）", "Zorbex" in s.text and "fonts" not in s.text.lower() and "[" not in s.text, s.text)
    enc = WORK / "big5.txt"
    enc.write_bytes("與會者：陳大文、王小明".encode("cp950"))
    c, _ = tp.extract(tp.read_file(enc))
    check("Big5（cp950）編碼的文字檔也讀得懂", {"陳大文", "王小明"} <= terms(c), sorted(terms(c)))
    u16 = WORK / "u16.txt"
    u16.write_bytes("Attendees: Lindqvist Oyelaran".encode("utf-16"))
    c, _ = tp.extract(tp.read_file(u16))
    check("UTF-16 文字檔也讀得懂", "Lindqvist Oyelaran" in terms(c), sorted(terms(c)))


# ---------------------------------------------------------------- D 真視窗
class _Logs(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        try:
            self.lines.append(record.getMessage())
        except Exception:  # noqa: BLE001
            pass


def section_d(app):
    print("D 真視窗：選檔、拖放、貼上、勾選、加入；設定頁與系統匣入口；英文介面")
    if tp is None:
        check("有會前備詞模組", False)
        return
    from app import i18n
    from app.i18n_qt import translate_widget_tree
    from app.term_prep_dialog import COL_TERM, COL_VALUE, TermPrepDialog

    logs = _Logs()
    logging.getLogger().addHandler(logs)
    logging.getLogger().setLevel(logging.DEBUG)
    got = []
    dlg = TermPrepDialog({"EVT": "EVT"}, lambda items: (got.extend(items), len(items))[1])
    dlg.show()
    app.processEvents()
    check("一打開：沒有候選、「加入詞彙表」按不了", dlg.tbl.rowCount() == 0 and not dlg.btn_add.isEnabled())
    d = WORK / "agenda2.docx"
    make_docx(d, ["Attendees: Wei Chen; Priya Sharma", "Kestrel EVT schedule for NXT-220 with Zorbex", "We met John Smith yesterday."])
    bad = WORK / "old.doc"
    bad.write_bytes(b"\0")
    errs = dlg.load_paths([str(d), str(bad)])
    rows = {dlg.tbl.item(r, COL_TERM).text(): r for r in range(dlg.tbl.rowCount())}
    check("讀進檔案：表格列出候選詞", {"Wei Chen", "Priya Sharma", "Zorbex", "NXT-220"} <= set(rows), sorted(rows))
    check("已在詞彙表的 EVT 不列", "EVT" not in rows, sorted(rows))
    check("讀不了的檔在視窗上說原因，其他檔照讀", len(errs) == 1 and "old.doc" in dlg.lbl_sources.text(), dlg.lbl_sources.text())
    st = {t: dlg.tbl.item(r, COL_TERM).checkState() == Qt.CheckState.Checked for t, r in rows.items()}
    check("人名、型號預設勾；John Smith 預設不勾", st.get("Wei Chen") and st.get("NXT-220") and st.get("John Smith") is False, st)
    # 使用者改：不要 Priya，NXT-220 寫成「NXT-220 主機」
    dlg.tbl.item(rows["Priya Sharma"], COL_TERM).setCheckState(Qt.CheckState.Unchecked)
    dlg.tbl.item(rows["NXT-220"], COL_VALUE).setText("NXT-220 主機")
    # 再拖進一份檔：剛剛的修改要留著
    p = WORK / "deck2.pptx"
    make_pptx(p, [["Zephyra roadmap"]])
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(str(p))])
    ev = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, md, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    dlg.dropEvent(ev)
    rows = {dlg.tbl.item(r, COL_TERM).text(): r for r in range(dlg.tbl.rowCount())}
    check("拖放檔案進視窗：新檔的詞加進表格", "Zephyra" in rows, sorted(rows))
    check("再讀一份檔，剛剛取消的勾、改的寫法都還在",
          dlg.tbl.item(rows["Priya Sharma"], COL_TERM).checkState() == Qt.CheckState.Unchecked
          and dlg.tbl.item(rows["NXT-220"], COL_VALUE).text() == "NXT-220 主機")
    dlg.txt_paste.setPlainText("與會者：陳大文、王小明")
    dlg.btn_paste.click()
    rows = {dlg.tbl.item(r, COL_TERM).text(): r for r in range(dlg.tbl.rowCount())}
    check("貼上文字按「從貼上的文字找詞」", {"陳大文", "王小明"} <= set(rows), sorted(rows))
    check("狀態列說勾了幾個、勾的詞排最前面（辨識看前 24 個）", "24" in dlg.lbl_status.text(), dlg.lbl_status.text())
    want = {dlg.tbl.item(r, COL_TERM).text() for r in range(dlg.tbl.rowCount())
            if dlg.tbl.item(r, COL_TERM).checkState() == Qt.CheckState.Checked}
    dlg.btn_add.click()
    app.processEvents()
    check("按「加入詞彙表」：只交出勾的詞", {t for t, _ in got} == want and "Priya Sharma" not in {t for t, _ in got}, (sorted(want), got))
    check("改過的寫法照用", dict(got).get("NXT-220") == "NXT-220 主機", dict(got).get("NXT-220"))
    check("加入後視窗關掉", not dlg.isVisible())
    leaked = [ln for ln in logs.lines if any(w in ln for w in ("Wei Chen", "陳大文", "NXT-220", "Kestrel", "agenda2", "Zephyra"))]
    check("E log 只有數量：沒有詞、檔名或內文（U15）", not leaked and any("Term prep" in ln for ln in logs.lines), leaked[:3])
    logging.getLogger().removeHandler(logs)
    dlg.deleteLater()

    # 設定頁的入口：勾的詞加到表格最前面，按確定才存
    from app import ui_overlay as ui

    cfg = cfg_mod.AppConfig()
    sd = ui.SettingsDialog(cfg)
    btn = sd.findChild(QPushButton, "btnTermPrep")
    check("設定 → 專有名詞表有「📋 會前備詞…」", btn is not None)
    if btn is not None:
        before = sd._table_glossary()
        orig_exec = TermPrepDialog.exec

        def fake_exec(self):
            self.load_text("Attendees: Wei Chen, Priya Sharma")
            self.add_checked()
            return 1

        TermPrepDialog.exec = fake_exec
        try:
            btn.click()
        finally:
            TermPrepDialog.exec = orig_exec
        after = sd._table_glossary()
        first = [sd.tbl_glossary.item(r, 0).text() for r in range(2)]
        check("設定頁：加到表格最前面，原本的詞都在", first == ["Wei Chen", "Priya Sharma"] and set(before) <= set(after), first)
        check("設定頁：還沒按確定，設定檔沒變", "Wei Chen" not in cfg.glossary)
        check("設定頁：按確定後的設定有這些詞", "Wei Chen" in sd.build_updated_config().glossary)
    sd.deleteLater()

    # 系統匣入口＋加入後真的存檔、辨識用得到
    from app import hotkeys as hk

    bcfg = cfg_mod.AppConfig()
    bcfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    b = ui.OverlayBridge(bcfg)
    try:
        if getattr(b, "_tray", None) is None:
            b._setup_tray()  # 平常在主視窗建立時才建系統匣；這裡不開主視窗
        tray_menu = b._tray.contextMenu()
        acts = [a for a in (tray_menu.actions() if tray_menu else []) if a.objectName() == "trayTermPrep"]
        check("系統匣選單有「📋 會前備詞」", len(acts) == 1)
        n = b._add_prepared_terms([("Okonkwo Adeyemi", "Okonkwo Adeyemi")])
        disk = cfg_mod.AppConfig.load()
        check("從系統匣加入：存進設定檔，而且排在最前面", n == 1 and list(disk.glossary)[0] == "Okonkwo Adeyemi", list(disk.glossary)[:3])
        check("狀態列說加了幾個", "1" in b._status_text and "專有名詞" in b._status_text, b._status_text)
    finally:
        if getattr(b, "_tray", None) is not None:
            b._tray.hide()
        b.cleanup()
        b.deleteLater()
        app.processEvents()

    # 英文介面：視窗上沒有中文（使用者資料除外）
    i18n.set_language("en")
    try:
        dlg = TermPrepDialog({}, lambda items: 0)
        dlg.show()
        translate_widget_tree(dlg)
        dlg.load_text("Attendees: Wei Chen")
        f = WORK / "old2.ppt"
        f.write_bytes(b"\0")
        dlg.load_paths([str(f)])
        texts = [dlg.windowTitle(), dlg.lbl_status.text(), dlg.lbl_sources.text()]
        texts += [w.text() for w in dlg.findChildren(QPushButton)]
        texts += [w.text() for w in dlg.findChildren(type(dlg.lbl_status))]
        texts += [dlg.tbl.horizontalHeaderItem(i).text() for i in range(dlg.tbl.columnCount())]
        texts += [dlg.tbl.item(r, 1).text() for r in range(dlg.tbl.rowCount())]
        texts += [dlg.txt_paste.placeholderText(), dlg.tbl.toolTip(), dlg.btn_files.toolTip()]
        cjk = [t for t in texts if any("\u3400" <= ch <= "\u9fff" for ch in t)]
        check("英文介面：會前備詞視窗沒有中文", not cjk, cjk[:4])
        dlg.deleteLater()
    finally:
        i18n.set_language("zh")


# ---------------------------------------------------------------- F 真的 PowerPoint 存的檔（L2）
def section_f():
    print("F 真的 PowerPoint 存的 .pptx（tools/make_term_prep_samples.ps1 產生；沒有就跳過）")
    f = ROOT / "tests" / "_artifacts" / "term_prep" / "roadmap.pptx"
    if tp is None:
        check("有會前備詞模組", False)
        return
    if not f.exists():
        print("  SKIP  沒有 tests/_artifacts/term_prep/roadmap.pptx（要用 Office 產生）")
        return
    c, _ = tp.extract(tp.read_file(f))
    bt = by_term(c)
    want = {"陳大文", "林美華", "Okonkwo Adeyemi", "Ignatius Wexford", "NXT-220", "ZPH330UV2", "SmartHub", "Lumivox", "Zephyra",
            "EVT", "DVT", "RMA"}
    check("真 PowerPoint 檔：投影片與備忘稿的人名、型號、產品名、縮寫都列出並預設勾",
          want <= set(bt) and all(bt[t].checked for t in want), sorted(want - set(bt)))
    check("真 PowerPoint 檔：一般字（Agenda、Remind）不算", not ({"Agenda", "Remind"} & set(bt)), sorted(bt))


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    run("A", section_a)
    run("B", section_b)
    run("C", section_c)
    run("D", section_d, app)
    run("F", section_f)
    print("ALL_342_PASSED" if OK else "SOME_342_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
