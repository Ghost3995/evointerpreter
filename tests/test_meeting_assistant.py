"""v3.17 會議助理（app/meeting_assistant.py、app/assistant_panel.py、OverlayBridge 接線）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_meeting_assistant.py   （不需要模型；假 LLM）
"""
from __future__ import annotations

import json
import logging
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


REPLY = ('<think>想一下</think>```json\n{"points": ["新版本下週三上線", "新版本下週三上線", "測試環境要先備好"],'
         ' "todos": [{"task": "準備測試環境", "owner": "王小明", "due": "週五"}, {"task": "通知客戶", "owner": "", "due": ""}]}\n```')


class FakeLLM:
    def __init__(self, reply=REPLY, delay=0.0, fail=False):
        self.reply, self.delay, self.fail = reply, delay, fail
        self.prompts = []

    def __call__(self, ep, prompt):
        self.prompts.append(prompt)
        time.sleep(self.delay)
        if self.fail:
            raise TimeoutError("slow")
        return self.reply


def items(n, start=0):
    from app.pipeline import SubtitleItem

    return [SubtitleItem(start + i, "10:00:00", "en", f"Secret sentence number {start + i}.", f"機密第 {start + i} 句。", True,
                         speaker_name="王小明", t_start=1_700_000_000 + i) for i in range(n)]


def section_core():
    print("A. 整理時機、提示與解析")
    from app import meeting_assistant as ma
    from app import meeting_summary as ms

    LOCAL = ms.SummaryEndpoint("http://127.0.0.1:1/v1", "", "qwen2.5-7b", "LM Studio：qwen2.5-7b", False)
    now = [1000.0]
    llm = FakeLLM()
    updates = []
    a = ma.LiveAssistant(lambda: LOCAL, lambda: "zh-TW", request=llm, on_update=updates.append, clock=lambda: now[0])
    for it in items(8):
        a.feed(it)
    check("沒打開時不整理（句子先記著）", not llm.prompts and len(a.pending) == 8)
    check("打開：找到本機 LLM", a.enable(True) == "" and a.enabled and "qwen2.5-7b" in a.status, a.status)
    check("打開後累積到門檻才整理", a.feed(items(1, 8)[0]) and a.thread is not None)
    a.thread.join(5)
    check("解析：去掉思考與 code fence、重複的重點合併", a.notes.points == ["新版本下週三上線", "測試環境要先備好"], a.notes.points)
    check("待辦有負責人、期限；沒講就空白", [(t.task, t.owner, t.due) for t in a.notes.todos] == [("準備測試環境", "王小明", "週五"), ("通知客戶", "", "")],
          a.notes.todos)
    p0 = llm.prompts[0]
    check("提示帶目前筆記（空的）＋新逐字稿（講者、原文、譯文）", '"points": []' in p0 and "王小明：Secret sentence number 0.（機密第 0 句。）" in p0, p0[-300:])
    check("提示要求不要猜負責人／期限、只回 JSON", "不要猜" in p0 and "只回 JSON" in p0)
    for it in items(6, 9):
        a.feed(it)
    now[0] += 10
    check("距離上次不到 45 秒：先不整理", len(llm.prompts) == 1 and len(a.pending) == 6)
    now[0] += ma.MIN_GAP_S
    a.feed(items(1, 15)[0])
    a.thread.join(5)
    p1 = llm.prompts[1]
    check("第二次只送新句子＋目前筆記（不重送舊句子）", "number 0." not in p1 and "number 9." in p1 and "新版本下週三上線" in p1, p1[-400:])
    llm.delay = 0.5
    now[0] += 100
    for it in items(6, 16):
        a.feed(it)
    check("整理中不會再開第二個", a.busy and a.feed(items(1, 30)[0]) is False and len(llm.prompts) == 3)
    a.thread.join(5)
    llm.delay = 0
    llm.reply = "抱歉，我不能這樣做。"
    old = a.notes
    check("立即整理：不看門檻", a.update_now())
    a.thread.join(5)
    check("模型沒照格式回 → 保留舊筆記、提示下次再試", a.notes is old and "失敗" in a.status, a.status)
    llm.fail = True
    a.feed(items(1, 40)[0])
    a.update_now()
    a.thread.join(5)
    check("連線失敗 → 句子放回去下次一起整理", len(a.pending) >= 1 and "失敗" in a.status, (a.pending, a.status))
    llm.fail = False
    llm.reply = REPLY
    big = items(ma.MAX_NEW_LINES + 20, 100)
    a.pending = []
    for it in big:
        a.feed(it)
    a.update_now()
    a.thread.join(5)
    check("堆太多句子時只送最近的", "number 100." not in llm.prompts[-1] and f"number {100 + len(big) - 1}." in llm.prompts[-1])
    a.reset()
    check("新的一場會議：筆記清空", a.notes.empty() and not a.pending)

    print("B. 雲端與沒有 LLM")
    CLOUD = ms.SummaryEndpoint("https://api.openai.com/v1", "sk-test", "gpt-4o-mini", "OpenAI：gpt-4o-mini", True)
    asked = []
    c = ma.LiveAssistant(lambda: CLOUD, lambda: "zh-TW", request=llm, confirm_cloud=lambda ep: (asked.append(ep), False)[1])
    check("雲端：先問，拒絕就不開", c.enable(True) and not c.enabled and asked == [CLOUD])
    check("拒絕後再勾一次 → 重新問（以前不再問、永遠勾不起來）", c.enable(True) and asked == [CLOUD, CLOUD], len(asked))
    yes_after_no = [False, True]
    c3 = ma.LiveAssistant(lambda: CLOUD, lambda: "zh-TW", request=llm, confirm_cloud=lambda ep: yes_after_no.pop(0))
    c3.enable(True)
    check("先取消、再勾一次按同意 → 開起來", c3.enable(True) == "" and c3.enabled and not yes_after_no, c3.status)
    c3.enable(False)
    c3.enable(True)
    check("同意過的這場會議暫停再開不用再問", c3.enabled)
    answers = [True, False]
    c2 = ma.LiveAssistant(lambda: CLOUD, lambda: "zh-TW", request=llm, confirm_cloud=lambda ep: answers.pop(0))
    check("雲端：同意就開", c2.enable(True) == "" and c2.enabled)
    c2.reset()
    check("下一場會議重新問，這次拒絕 → 關掉", not c2.enabled and not answers, c2.status)

    def none():
        raise ms.SummaryUnavailable("no_llm")

    d = ma.LiveAssistant(none, lambda: "zh-TW", request=llm)
    msg = d.enable(True)
    check("沒有 LLM：說明怎麼設定", not d.enabled and "LM Studio" in msg, msg)

    print("C. 輸出格式")
    n = ma.parse_notes(REPLY)
    plain = ma.as_plain(n)
    html = ma.as_html(n)
    check("純文字有標題、項目符號、負責人與期限", "會議重點" in plain and "• 新版本下週三上線" in plain and "☐ 準備測試環境（@王小明，期限 週五）" in plain, plain)
    check("HTML 有粗體標題與清單（貼到 Teams／Outlook）", "<b>待辦事項</b>" in html and "<li>" in html)
    check("HTML 會跳脫特殊字元", "&lt;b&gt;" in ma.as_html(ma.Notes(["<b>x</b>"])))
    en = ma.as_plain(ma.Notes(["Ship next week"], [ma.Todo("Prepare env", "Amy", "Fri")]), zh=False)
    check("英文介面用英文標題", "Key points" in en and "Prepare env (@Amy, due Fri)" in en, en)
    url, full = ma.mailto_url(ma.email_subject(), plain)
    check("Email：主旨與內容都放進 mailto", full and url.startswith("mailto:?subject=") and "準備測試環境" in unquote(url))
    url2, full2 = ma.mailto_url("s", "很長" * 2000)
    check("內容太長：只放主旨（改用剪貼簿）", not full2 and "body=" not in url2 and len(url2) <= ma.MAILTO_MAX)
    frag = ma.parse_notes('{"points": ["控制和功能", "你都要想出", "Budget is 25 euros", "OK", "預算 20 歐元"], "todos": []}')
    check("半句話不算重點", frag.points == ["Budget is 25 euros", "預算 20 歐元"], frag.points)
    check("壞掉的回覆不算", ma.parse_notes("not json") is None and ma.parse_notes('{"points": "x"}') is None)
    check("markdown 存檔格式", "- [ ] 準備測試環境" in ma.as_markdown(n, True, "t"))

    print("C2. 合併（實測 8B 模型改寫整份筆記會把舊的丟掉，改成只找新的、本機合併）")
    old = ma.Notes(["新版本下週三上線"], [ma.Todo("準備測試環境")])
    new = ma.Notes(["新版本下週三會上線。", "預算 20 歐元"], [ma.Todo("準備好測試環境", "王小明", "週五"), ma.Todo("通知客戶")])
    m = ma.merge_notes(old, new)
    check("舊的保留、像的不重複、新的加在後面", m.points == ["新版本下週三上線", "預算 20 歐元"], m.points)
    check("同一件待辦後來講到負責人／期限 → 補上", [(t.task, t.owner, t.due) for t in m.todos] == [("準備測試環境", "王小明", "週五"), ("通知客戶", "", "")],
          m.todos)
    many = ma.Notes([f"重點 {i} 號內容完全不同的句子 {'甲乙丙丁戊己庚辛壬癸'[i % 10] * (i + 1)}" for i in range(ma.MAX_POINTS)])
    m2 = ma.merge_notes(many, ma.Notes(["最新的決定：改用藍色外殼"]))
    check("超過上限留最近的", len(m2.points) == ma.MAX_POINTS and m2.points[-1] == "最新的決定：改用藍色外殼", m2.points[-2:])
    m3 = ma.merge_notes(ma.Notes(), ma.Notes([f"完全不同的第{i}件事{'ABCDEFGHIJ'[i] * 5}" for i in range(10)]))
    check("一次最多加幾條（不洗版）", len(m3.points) == ma.NEW_PER_UPDATE, m3.points)
    check("提示只要新的、附上已記下的", "還沒記下的新內容" in ma.build_prompt(old, ["x"], "zh-TW") and "新版本下週三上線" in ma.build_prompt(old, ["x"], "zh-TW"))


def section_ui():
    print("D. 視窗、逐字稿視窗按鈕、系統匣與存檔")
    from PySide6.QtWidgets import QApplication, QPushButton

    from app import assistant_panel as ap
    from app import meeting_assistant as ma
    from app import meeting_summary as ms
    from app import ui_overlay as uo
    from app.config import AppConfig

    app = QApplication.instance() or QApplication([])
    LOCAL = ms.SummaryEndpoint("http://127.0.0.1:1/v1", "", "qwen2.5-7b", "LM Studio：qwen2.5-7b", False)
    tmp = Path(tempfile.mkdtemp())
    uo.TRANSCRIPTS_DIR = tmp
    bridge = uo.OverlayBridge(AppConfig(auto_save_transcript=True))
    llm = FakeLLM()
    a = bridge._assistant
    a._resolve = lambda: LOCAL
    a._request = llm
    btn = bridge._drawer.findChild(QPushButton, "drawerAssistant")
    check("逐字稿視窗有「會議助理」按鈕", btn is not None)
    btn.click()
    panel = bridge._assistant_panel
    check("按了打開會議助理視窗", panel is not None and panel.isVisible())
    acts = [x.text() for x in bridge._tray.contextMenu().actions()] if bridge._tray is not None else []
    check("系統匣選單有會議助理", any("會議助理" in t for t in acts) or bridge._tray is None, acts)
    check("還沒有內容：複製鈕不能按", not panel.btn_teams.isEnabled())
    panel.chk_on.setChecked(True)
    check("勾選 → 開啟", a.enabled and "qwen2.5-7b" in panel.lbl_status.text(), panel.lbl_status.text())

    seen_logs = []
    h = logging.Handler()
    h.emit = lambda rec: seen_logs.append(rec.getMessage())
    root = logging.getLogger("tlt")
    root.addHandler(h)
    lvl = root.level
    root.setLevel(logging.INFO)
    bridge.set_running_state(True)
    (tmp / "teams_transcript_20261205_100000.jsonl").write_text("{}\n", encoding="utf-8")
    for it in items(ma.UPDATE_SENTENCES):
        bridge.on_subtitle_update(it)
    a.thread.join(5)
    end = time.time() + 3
    while time.time() < end and "新版本下週三上線" not in panel.view.toPlainText():
        app.processEvents()
        time.sleep(0.02)
    check("定稿句子餵進去、背景整理完畫面自動更新", "新版本下週三上線" in panel.view.toPlainText(), panel.view.toPlainText())
    check("有內容：複製鈕可以按", panel.btn_teams.isEnabled())
    import locked_sim

    if locked_sim.use_sim():  # 螢幕鎖著：Windows 的剪貼簿打不開（OpenClipboard 存取被拒），改記 App 交給剪貼簿的內容
        with locked_sim.ClipboardRecorder() as rec:
            panel.copy_rich()
        mime = rec.mimes[-1] if rec.mimes else QApplication.clipboard().mimeData()
        how = "（螢幕鎖著：模擬剪貼簿）"
    else:
        panel.copy_rich()
        mime = QApplication.clipboard().mimeData()
        how = ""
    check("複製到 Teams：剪貼簿有 HTML 和純文字" + how, "<li>" in mime.html() and "• 新版本下週三上線" in mime.text(), (mime.html()[:80], mime.text()[:80]))
    opened = []
    panel.open_url = lambda url: (opened.append(url.toString()), True)[1]
    panel.open_email()
    check("寄 Email：開新郵件（不會自動寄出）", opened and opened[0].startswith("mailto:"), opened)
    for it in items(2, 50):
        bridge.on_subtitle_update(it)
    bridge.set_running_state(False)
    end = time.time() + 5
    saved = tmp / "teams_transcript_20261205_100000_assistant.md"
    while time.time() < end and not saved.exists():
        app.processEvents()
        time.sleep(0.05)
    root.removeHandler(h)
    root.setLevel(lvl)
    check("停止翻譯：剩下的句子再整理一次", "number 50." in llm.prompts[-1], llm.prompts[-1][-200:])
    check("筆記存在逐字稿旁邊（_assistant.md）", saved.exists() and "準備測試環境" in saved.read_text(encoding="utf-8"))
    leaked = [m for m in seen_logs if "Secret" in m or "機密" in m or "新版本" in m or "準備測試環境" in m]
    check("log 不含會議內容", not leaked and any("Assistant update" in m for m in seen_logs), leaked or seen_logs[-5:])
    check("雲端確認文字說明會一直送、每場再問", "每場會議都會再問" in ap.cloud_confirm_text(LOCAL))
    panel.hide()
    bridge.cleanup() if hasattr(bridge, "cleanup") else None
    bridge.deleteLater()
    app.processEvents()


def main():
    try:
        from app import meeting_assistant  # noqa: F401
    except ImportError as exc:
        check("app.meeting_assistant 存在", False, exc)
        print("MEETING_ASSISTANT_FAILED")
        return 1
    section_core()
    section_ui()
    print("ALL_MEETING_ASSISTANT_PASSED" if OK else "MEETING_ASSISTANT_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
