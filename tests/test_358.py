"""v3.58 測試：會後紀錄包（藍圖 3.58）。

會開完一鍵拿到整理好的 Word（重點、決議、待辦、雙語逐字稿）和可以直接貼的文字；交代給我的事另外列出，
有期限的存成 .ics 加進行事曆（沒期限的只列出來）。
材料是這場已經有的摘要（3.13）、會議助理筆記（3.17）、逐字稿；「我」＝ 3.44 點名的同一套名字。

全部在鎖螢幕能跑：真的逐字稿中心視窗（offscreen）、真的檔案；不開 Word、不開行事曆（換成記錄）。
舊版（3.57）沒有 app.meeting_pack，整個失敗。執行：.\\.venv\\Scripts\\python.exe tests\\test_358.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import meeting_assistant as ma  # noqa: E402
from app import meeting_helper as mh  # noqa: E402
from app import meeting_pack as mp  # noqa: E402

FAILS: list = []
REF = date(2026, 12, 9)  # 星期三
T0 = datetime(2026, 12, 9, 14, 0, 0).timestamp()
STEM = "teams_transcript_20261209_140000"
VARIANTS = mh.name_variants("Chen, Mei-Ling", "小華")


def check(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  -> {str(detail)[:400]}" if not ok and detail != "" else ""), flush=True)
    if not ok:
        FAILS.append(name)


SUMMARY = """# 會後摘要：teams_transcript_20261209_140000

> 由 LM Studio 根據 6 句逐字稿自動產生（2026-12-09 15:00）。語音辨識與 AI 都可能出錯，重要內容請對照逐字稿。

## 會議重點
1. EVT 測試結果大致通過，散熱還要再看
2. 客戶希望一月初拿到樣品
## 決議
- 樣品改用新版外殼
## 待辦事項
- [ ] Mei-Ling：把 EVT 報告寄給客戶（下週一）
- [ ] 王小明：更新韌體到 1.2 版（12/15）
- [ ] 小華：確認供應商報價，順便問交期與最低訂購量，這一項的說明故意寫得很長很長，用來測試行事曆檔案一行超過七十五個位元組時要折行（未指定）
- [ ] 未指定：整理會議紀錄（未指定）
## 待釐清問題
無
"""


def make_folder(with_summary=True, with_assistant=True) -> Path:
    d = Path(tempfile.mkdtemp())
    rows = [
        ("王小明", "The EVT result is mostly fine, thermal still needs work.", "EVT 結果大致沒問題，散熱還要改。"),
        ("Alice", "Mei-Ling, can you send the report to the customer?", "Mei-Ling，你可以把報告寄給客戶嗎？"),
        ("Mei-Ling Chen", "Sure, I will send it next Monday.", "好，我下週一寄。"),
        ("王小明", "I'll update the firmware by December 15.", "我會在 12 月 15 日前更新韌體。"),
        ("Alice", "小華 也要確認報價。", "小華也要確認報價。"),
        ("Alice", "Thanks everyone.", "謝謝大家。"),
    ]
    lines = [json.dumps({"t_start": T0 + i * 6, "t_end": T0 + i * 6 + 5, "clock": "", "speaker": s, "speaker_id": f"S{i}",
                         "language": "en", "original": o, "translation": t}, ensure_ascii=False) for i, (s, o, t) in enumerate(rows)]
    (d / f"{STEM}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if with_summary:
        (d / f"{STEM}_summary.md").write_text(SUMMARY, encoding="utf-8")
    if with_assistant:
        notes = ma.Notes(points=["散熱還要再看", "下次會議改到週五早上"],
                         todos=[ma.Todo("把 EVT 報告寄給客戶", owner="Mei-Ling"), ma.Todo("預約下次的會議室", owner="小華", due="週五"),
                                ma.Todo("Send the new enclosure drawing", owner="Alice", due="next Tuesday")])
        (d / f"{STEM}_assistant.md").write_text(ma.as_markdown(notes, True, "會議助理"), encoding="utf-8")
    return d


def section_a():
    print("[A] 期限文字 → 哪一天（以會議那天 2026-12-09 星期三為準；看不懂就不猜）")
    cases = {
        "週五": date(2026, 12, 11), "星期三": REF, "這週五": date(2026, 12, 11), "下週一": date(2026, 12, 14),
        "下週五": date(2026, 12, 18), "下下週二": date(2026, 12, 22), "明天": date(2026, 12, 10), "後天": date(2026, 12, 11),
        "今天下班前": REF, "12/15": date(2026, 12, 15), "12月20日": date(2026, 12, 20), "1/5": date(2027, 1, 5),
        "2027-01-05": date(2027, 1, 5), "2026/12/31": date(2026, 12, 31), "月底": date(2026, 12, 31), "下週": date(2026, 12, 18),
        "Friday": date(2026, 12, 11), "by Friday": date(2026, 12, 11), "next Monday": date(2026, 12, 14),
        "this Friday": date(2026, 12, 11), "Dec 18": date(2026, 12, 18), "18th December": date(2026, 12, 18),
        "tomorrow": date(2026, 12, 10), "EOD": REF, "end of month": date(2026, 12, 31),
    }
    bad = {k: (mp.parse_due(k, REF), v) for k, v in cases.items() if mp.parse_due(k, REF) != v}
    check(f"{len(cases)} 種寫法都算對", not bad, bad)
    unknown = ["未指定", "無", "盡快", "ASAP", "Q1", "TBD", "unassigned", "v3.5 之後", "50/50", "", "下個版本"]
    bad = {k: mp.parse_due(k, REF) for k in unknown if mp.parse_due(k, REF) is not None}
    check("看不懂或沒講的不猜日期", not bad, bad)


def section_b():
    print("[B] 讀摘要和會議助理的待辦；合併；挑出交代給我的事")
    t = mp.parse_summary_todo("Mei-Ling：把 EVT 報告寄給客戶（下週一）")
    check("摘要格式：負責人、事項、期限", (t.owner, t.task, t.due) == ("Mei-Ling", "把 EVT 報告寄給客戶", "下週一"), t)
    t = mp.parse_summary_todo("Mei-Ling: send the deck (by Friday)")
    check("英文摘要格式", (t.owner, t.task, t.due) == ("Mei-Ling", "send the deck", "Friday"), t)
    t = mp.parse_summary_todo("未指定：整理會議紀錄（未指定）")
    check("「未指定」當成沒有", (t.owner, t.due) == ("", ""), t)
    t = mp.parse_assistant_todo("預約下次的會議室（@小華，期限 週五）")
    check("會議助理格式", (t.owner, t.task, t.due) == ("小華", "預約下次的會議室", "週五"), t)
    t = mp.parse_assistant_todo("Send the drawing (@Alice, due next Tuesday)")
    check("會議助理英文格式", (t.owner, t.task, t.due) == ("Alice", "Send the drawing", "next Tuesday"), t)

    d = make_folder()
    from app import subtitle_export as se

    entries = se.load_entries(d / f"{STEM}.jsonl")
    pack = mp.build(d / f"{STEM}.jsonl", "會議紀錄 2026-12-09 14:00", REF, entries, VARIANTS)
    tasks = [x.task for x in pack.todos]
    check("摘要 4 項＋助理新的 2 項（重複的「寄報告」合併）", len(pack.todos) == 6 and tasks.count("把 EVT 報告寄給客戶") == 1, tasks)
    check("重點：摘要的＋助理新的（「散熱還要再看」不重複）",
          pack.highlights[:2] == ["EVT 測試結果大致通過，散熱還要再看", "客戶希望一月初拿到樣品"] and len(pack.highlights) == 3, pack.highlights)
    check("決議", pack.decisions == ["樣品改用新版外殼"], pack.decisions)
    check("「無」不算待釐清問題", pack.questions == [], pack.questions)
    mine = {x.task[:8]: x.due_date for x in pack.my_todos}
    check("交代給我的事：Mei-Ling（英文名）和小華（自己填的）", len(pack.my_todos) == 3 and
          all(x.owner in ("Mei-Ling", "小華") for x in pack.my_todos), [(x.owner, x.task) for x in pack.my_todos])
    check("我的期限換成日期；沒期限的沒有日期", sorted(v for v in mine.values() if v) == [date(2026, 12, 11), date(2026, 12, 14)]
          and sum(v is None for v in mine.values()) == 1, mine)
    check("別人的待辦不算我的（王小明、Alice）", not any(x.mine for x in pack.todos if x.owner in ("王小明", "Alice")))
    check("進行事曆的只有我的、有期限的（2 件）", len(pack.calendar_todos) == 2, [x.task for x in pack.calendar_todos])
    check("提到我的句子（叫到 Mei-Ling、小華）", len(pack.mentions) == 2 and "Mei-Ling, can you" in pack.mentions[0], pack.mentions)
    nobody = mp.build(d / f"{STEM}.jsonl", "t", REF, entries, [])
    check("不知道我的名字：沒有我的待辦、不進行事曆", not nobody.my_todos and not nobody.calendar_todos and not nobody.knows_me)
    surname = mp.build(d / f"{STEM}.jsonl", "t", REF, entries, mh.name_variants("Chen, Mei-Ling", ""))
    check("只有姓（Chen）不會把別人的事算成我的", all(x.owner == "Mei-Ling" for x in surname.my_todos), [x.owner for x in surname.my_todos])


def _unfold(ics: str) -> list:
    return ics.replace("\r\n ", "").split("\r\n")


def section_c():
    print("[C] 行事曆 .ics：格式正確（每行 ≤ 75 位元組、CRLF、跳脫）、日期對")
    d = make_folder()
    from app import subtitle_export as se

    pack = mp.build(d / f"{STEM}.jsonl", "會議紀錄, 2026-12-09; 14:00", REF, se.load_entries(d / f"{STEM}.jsonl"), VARIANTS)
    long = mp.PackTodo("確認供應商報價，順便問交期與最低訂購量；說明很長很長很長很長很長很長很長很長很長", "小華", "12/18", date(2026, 12, 18), True)
    pack.todos.append(long)
    ics = mp.as_ics(pack, True, now=datetime(2026, 12, 9, 7, 0, tzinfo=timezone.utc))
    raw_lines = ics.split("\r\n")
    check("每行用 CRLF、結尾有換行", ics.endswith("\r\n") and "\n" not in ics.replace("\r\n", ""))
    check("每一行最多 75 位元組（中文不被切壞）", all(len(x.encode("utf-8")) <= 75 for x in raw_lines),
          max(len(x.encode("utf-8")) for x in raw_lines))
    lines = _unfold(ics)
    check("開頭結尾", lines[0] == "BEGIN:VCALENDAR" and lines[-2] == "END:VCALENDAR" and "VERSION:2.0" in lines)
    starts = [x for x in lines if x.startswith("DTSTART")]
    ends = [x for x in lines if x.startswith("DTEND")]
    check("3 件、整天、日期對", starts == ["DTSTART;VALUE=DATE:20261214", "DTSTART;VALUE=DATE:20261211", "DTSTART;VALUE=DATE:20261218"],
          starts)
    check("結束是隔天（整天的寫法）", ends == ["DTEND;VALUE=DATE:20261215", "DTEND;VALUE=DATE:20261212", "DTEND;VALUE=DATE:20261219"], ends)
    summ = [x for x in lines if x.startswith("SUMMARY:")]
    check("標題跳脫逗號、分號，折行接回來一字不差", summ[-1] == "SUMMARY:待辦：" + long.task.replace("；", "；").replace(",", "\\,").replace(";", "\\;"),
          summ[-1])
    desc = next(x for x in lines if x.startswith("DESCRIPTION:"))
    check("說明有會議名稱（逗號、分號跳脫）", "會議紀錄\\, 2026-12-09\\; 14:00" in desc and "\\n" in desc, desc)
    check("每件都有不同的 UID", len({x for x in lines if x.startswith("UID:")}) == 3)


def section_d():
    print("[D] Word 和純文字")
    d = make_folder()
    src = d / f"{STEM}.jsonl"
    from app import subtitle_export as se
    from app import transcript_store as ts

    entries = se.load_entries(src)
    base = ts._first_time(src)
    files = mp.write_pack(src, "會議紀錄 2026-12-09 14:00", REF, entries, base, VARIANTS, True)
    check("檔案放在逐字稿旁邊", files.docx == d / f"{STEM}_pack.docx" and files.ics == d / f"{STEM}_my_todos.ics"
          and files.docx.is_file() and files.ics.is_file(), (files.docx, files.ics))
    check("沒有留下 .part", not list(d.glob("*.part")))
    with zipfile.ZipFile(files.docx) as z:
        doc = z.read("word/document.xml").decode("utf-8")
        styles = z.read("word/styles.xml").decode("utf-8")
        names = set(z.namelist())
    ET.fromstring(doc)
    ET.fromstring(styles)
    check("Word 檔結構完整（XML 正確、有內容類型）", {"[Content_Types].xml", "word/document.xml", "word/styles.xml"} <= names)
    text = "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", doc))
    order = [text.find(x) for x in ("會議重點", "決議", "交代給我的事", "待辦事項", "提到我的地方", "雙語逐字稿")]
    check("段落依序：重點、決議、我的事、全部待辦、提到我、逐字稿", all(x >= 0 for x in order) and order == sorted(order), order)
    check("逐字稿雙語都在（原文、譯文、講者、時間）", "Thanks everyone." in text and "謝謝大家。" in text and "王小明" in text
          and "14:00:00" in text, text[-300:])
    check("標題用 Word 的「標題 1」樣式（可以產生目錄）", doc.count('w:pStyle w:val="Heading1"') == 6 and 'w:styleId="Heading1"' in styles)
    check("我的待辦附上換算的日期", "下週一 = 2026-12-14" in text, text[:600])
    t = files.text
    check("純文字：標題、重點、決議、待辦（☐）", t.startswith("會議紀錄 2026-12-09 14:00") and "• 樣品改用新版外殼" in t
          and t.count("☐") == 6, t)
    check("純文字不含逐字稿（太長，在 Word 裡）", "Thanks everyone." not in t)
    files2 = mp.write_pack(src, "會議紀錄 2026-12-09 14:00", REF, entries, base, [], True)
    check("再做一次、這次沒有我的事 → 舊的 .ics 拿掉", files2.ics is None and not (d / f"{STEM}_my_todos.ics").exists())
    e = mp.write_pack(src, "Meeting notes 2026-12-09 14:00", REF, entries, base, VARIANTS, False)
    with zipfile.ZipFile(e.docx) as z:
        etext = "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", z.read("word/document.xml").decode("utf-8")))
    check("英文介面：標題是英文", all(x in etext for x in ("Highlights", "Assigned to me", "Bilingual transcript")) and "交代給我的事" not in etext)
    check("英文狀態列沒有中文", not re.search(r"[一-鿿]", mp.status_text(e, False)), mp.status_text(e, False))
    only = make_folder(with_summary=False, with_assistant=False)
    f3 = mp.write_pack(only / f"{STEM}.jsonl", "t", REF, se.load_entries(only / f"{STEM}.jsonl"), 0.0, VARIANTS, True)
    st = mp.status_text(f3, True)
    check("還沒有摘要：說明怎麼補，照樣做出逐字稿", "還沒有會後摘要" in st and f3.docx.is_file() and f3.ics is None, st)
    st = mp.status_text(mp.write_pack(src, "t", REF, entries, base, [], True), True)
    check("不知道名字：說明去哪裡填", "我的英文名／暱稱" in st, st)


def section_e():
    print("[E] 逐字稿中心：「📦 會後紀錄包」一鍵做好，結果視窗可以複製、開 Word、加進行事曆")
    from PySide6.QtWidgets import QApplication

    from app import transcript_center as tcmod
    from app import ui_async

    app = QApplication.instance() or QApplication(sys.argv)
    d = make_folder()
    calls = []
    real = ui_async.run_off_ui
    ui_async.run_off_ui = lambda fn, **k: (calls.append(k.get("name")), real(fn, **k))[1]
    try:
        tc = tcmod.TranscriptCenter(d, my_names=lambda: VARIANTS, open_folder=lambda p: None)
        tc.present()
        app.processEvents()
        check("有「📦 會後紀錄包」按鈕，選了場次就能按", tc.btn_pack.isVisible() and tc.btn_pack.isEnabled() and "會後紀錄包" in tc.btn_pack.text())
        tc.btn_pack.click()
        app.processEvents()
        dlg = tc._pack_dlg
        check("在背景做（畫面不卡）", "meeting-pack" in calls, calls)
        check("結果視窗打開、不是 modal（#70）", dlg is not None and dlg.isVisible() and not dlg.isModal())
        check("Word 和 .ics 都做好了", (d / f"{STEM}_pack.docx").is_file() and (d / f"{STEM}_my_todos.ics").is_file())
        check("文字框是可以直接貼的文字", dlg.txt.toPlainText() == dlg.files.text and "☐" in dlg.txt.toPlainText())
        check("「加進行事曆」寫件數", dlg.btn_ics.isEnabled() and "2" in dlg.btn_ics.text(), dlg.btn_ics.text())
        got, opened = [], []
        dlg._clipboard, dlg._open_file = got.append, opened.append
        dlg.btn_copy.click()
        check("📋 只放進剪貼簿（不貼、不寄）", got == [dlg.files.text] and "已複製" in dlg.lbl_done.text())
        dlg.btn_word.click()
        dlg.btn_ics.click()
        check("📄、📅 用預設程式打開這兩個檔（使用者按的）",
              opened == [d / f"{STEM}_pack.docx", d / f"{STEM}_my_todos.ics"], opened)
        check("說明要在行事曆程式按儲存才會加", "儲存" in dlg.lbl_done.text())
        tc._my_names = lambda: []
        tc.btn_pack.click()
        app.processEvents()
        check("再按一次用同一個視窗更新（沒有名字 → 不能加進行事曆）", tc._pack_dlg is dlg and not dlg.btn_ics.isEnabled()
              and "我的英文名" in dlg.lbl_status.text())
        check("提示列說檔案在哪", "_pack.docx" in tc.lbl_info.text(), tc.lbl_info.text())
        from app import i18n

        i18n.set_language("en")
        try:
            dlg.set_files(dlg.files)
            check("英文介面：狀態列、按鈕沒有中文", not re.search(r"[一-鿿]", dlg.lbl_status.text() + dlg.btn_ics.text()),
                  dlg.lbl_status.text() + dlg.btn_ics.text())
        finally:
            i18n.set_language("zh")
        dlg.close()
        tc.close()
    finally:
        ui_async.run_off_ui = real


def section_f():
    print("[F] 接線：名字跟 3.44 點名同一套")
    from app.ui_overlay import OverlayBridge

    fake = SimpleNamespace(_name_variants_fn=lambda: [("meiling",)], _cfg=SimpleNamespace(helper_my_names="Vivian"))
    check("有 pipeline 時用它的名字（Teams 本人名稱＋自己填的）", OverlayBridge._my_name_variants(fake) == [("meiling",)])
    fake2 = SimpleNamespace(_cfg=SimpleNamespace(helper_my_names="Vivian, 小陳"))
    check("還沒有 pipeline 時用設定裡自己填的", OverlayBridge._my_name_variants(fake2) == [("vivian",), ("小陳",)],
          OverlayBridge._my_name_variants(fake2))
    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    ov = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    check("entry 把 pipeline.my_name_variants 交給介面", "bridge.set_name_variants(pipeline.my_name_variants)" in entry)
    check("逐字稿中心拿到名字", "my_names=self._my_name_variants" in ov)
    src = (ROOT / "app" / "pack_dialog.py").read_text(encoding="utf-8")
    check("結果視窗不用 exec（不開巢狀事件迴圈，#70）、有 window_memory.track（U35）",
          ".exec(" not in src and "window_memory.track(self)" in src)
    en = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))
    need = ["📦 會後紀錄包", "會後紀錄包", "📋 複製文字", "📄 開啟 Word", "📅 加進行事曆", "可以直接貼到 Email 或 Teams 聊天的文字（逐字稿在 Word 檔裡）："]
    miss = [x for x in need if x not in en.get("strings", {})]
    check("英文介面有翻譯（U13）", not miss, miss)


def main() -> int:
    for sec in (section_a, section_b, section_c, section_d, section_e, section_f):
        try:
            sec()
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(f"{sec.__name__} 執行到底", False, exc)
    print("ALL_V358_PASSED" if not FAILS else f"SOME_V358_FAILED ({len(FAILS)})")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
