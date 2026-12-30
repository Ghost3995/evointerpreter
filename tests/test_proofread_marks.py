"""v3.15 右鍵 👍／👎 輕量選單 ＋ 會後校對（app/proofread.py、summary_dialog.SummaryRunner）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_proofread_marks.py   （不需要模型；假 LLM）
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


def section_menu(app, L):
    print("A. 右鍵選單與標記寫檔")
    from app import pipeline as pl
    from app.config import AppConfig
    from app.pipeline import SubtitleItem
    from app.subtitle_export import load_entries
    from app.ui_overlay import OverlayBridge

    tmp = Path(tempfile.mkdtemp())
    pl.TRANSCRIPTS_DIR = tmp
    pipe = pl.TranslationPipeline(AppConfig(translator_provider="offline_nmt", auto_save_transcript=True))
    pipe._init_transcript_files()
    check("有這場會議的逐字稿 jsonl", pipe._session_jsonl is not None, pipe._session_jsonl)
    it = SubtitleItem(7, "10:00:00", "en", "The new bill is ready.", "新的帳單準備好了。", True, t_start=time.time(), t_end=time.time() + 2)
    pipe._append_transcript_file(it)

    bridge = OverlayBridge(AppConfig())
    bridge.mark_requested.connect(pipe.record_mark)
    menu = bridge.build_card_menu(8, "Still talking about the", "還在講", True)
    acts = {a.objectName(): a for a in menu.actions() if a.objectName()}
    check("選單有 👍 👎 ✏ 📘（v3.19 另加複製原文／譯文／雙語）", set(acts) == {"markUp", "markDown", "fixSentence", "addTerm", "copyOriginal", "copyTranslation", "copyBilingual"}, list(acts))
    check("進行中的卡：✏ 修正這句不能按（講完才能改），👍👎 可以", not acts["fixSentence"].isEnabled() and acts["markDown"].isEnabled())
    acts["markDown"].trigger()
    menu2 = bridge.build_card_menu(7, it.original, it.translation, False)
    acts2 = {a.objectName(): a for a in menu2.actions() if a.objectName()}
    check("講完的卡可以修正", acts2["fixSentence"].isEnabled())
    acts2["markDown"].trigger()
    rows = [json.loads(x) for x in pipe._session_jsonl.read_text(encoding="utf-8").splitlines() if x.strip()]
    marks = [r for r in rows if r.get("event") == "mark"]
    check("逐字稿句子記下 utt（對得上標記）", rows[0].get("utt") == 7, rows[0])
    check("👎 寫進逐字稿（含進行中的卡）", [(m["utt"], m["rating"], m["live"]) for m in marks] == [(8, "down", True), (7, "down", False)], marks)
    check("狀態列提示", "👎" in bridge._status_text, bridge._status_text)
    check("匯出字幕不受標記影響", [e.original for e in load_entries(pipe._session_jsonl)] == ["The new bill is ready."])
    pipe2 = pl.TranslationPipeline(AppConfig(translator_provider="offline_nmt", auto_save_transcript=False))
    pl.MARKS_PATH = tmp / "marks.jsonl"
    pipe2.record_mark(3, "up", "a", "b", False)
    check("沒有自動存逐字稿時寫 marks.jsonl", pl.MARKS_PATH.exists() and '"rating": "up"' in pl.MARKS_PATH.read_text(encoding="utf-8"))
    menu.deleteLater()
    menu2.deleteLater()
    bridge.deleteLater()
    app.processEvents()
    return pipe._session_jsonl


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    def __call__(self, ep, prompt):
        self.prompts.append(prompt)
        if "校對員" in prompt:
            return self.reply(prompt)
        return "## 重點\n- 新版本準備好了"


def section_proof(app, L, transcript):
    print("B. 會後校對")
    from app import meeting_summary as ms
    from app import proofread as pr
    from app.config import AppConfig
    from app.summary_dialog import SummaryRunner
    from PySide6.QtWidgets import QWidget

    with transcript.open("a", encoding="utf-8") as f:
        for i, (o, t) in enumerate([("We ship tomorrow.", "我們明天出貨。"), ("Thanks everyone.", "謝謝大家。")]):
            f.write(json.dumps({"utt": 20 + i, "t_start": time.time() + i, "t_end": time.time() + i + 1, "original": o, "translation": t}, ensure_ascii=False) + "\n")
    items = pr.load_items(transcript)
    check("讀出句子與標記", [it.mark for it in items] == ["down", "", ""] and pr.marked_count(items) == 1, [(it.utt, it.mark) for it in items])
    check("預設只校對 👎 的句子", [it.utt for it in pr.select(items, False)] == [7])
    check("選「其他句子也檢查」→ 全部", [it.utt for it in pr.select(items, True)] == [7, 20, 21])
    p = pr.build_prompt(pr.select(items, True)[1:], items, "繁體中文")
    check("提示帶前文、要求只列明確錯誤、JSON", "前文" in p and "The new bill is ready." in p and "只修正明確的錯誤" in p and "[1]" in p, p[:200])
    reply = '想一下…\n[{"id": 0, "original": "The new build is ready.", "translation": "新版本準備好了。", "reason": "bill 應為 build"},' \
            ' {"id": 2, "original": "Thanks everyone.", "translation": "謝謝大家。"}, {"id": 99, "original": "x"}]'
    fixes = pr.parse_reply(reply, items)
    check("解析回覆：沒改的、不存在的 id 不算", [(f.item.idx, f.original) for f in fixes] == [(0, "The new build is ready.")], fixes)
    check("回一大段解說的不算", pr.parse_reply('[{"id": 1, "translation": "' + "很長" * 60 + '"}]', items) == [])

    mem = L.LearnedMemory(Path(tempfile.mkdtemp()) / "learned.json")
    L._shared = mem
    LOCAL = ms.SummaryEndpoint("http://127.0.0.1:1/v1", "", "qwen2.5-7b", "LM Studio：qwen2.5-7b", False)
    CLOUD = ms.SummaryEndpoint("https://api.openai.com/v1", "sk-test", "gpt-4o-mini", "OpenAI：gpt-4o-mini", True)
    drawer = QWidget()
    opened, notes, reviewed, asked = [], [], [], []
    llm = FakeLLM(lambda prompt: reply)

    def run(**kw):
        r = SummaryRunner(drawer, AppConfig(), resolver=kw.pop("resolver", lambda c: LOCAL), request=kw.pop("request", llm),
                          pick_file=lambda: transcript, notify=lambda t, m, e: notes.append((t, m, e)), open_result=opened.append,
                          show_progress=False, review=reviewed.append, **kw)
        started = r.start()
        end = time.time() + 5
        while r.thread is not None and r.thread.is_alive() and time.time() < end:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()
        return r, started

    r, started = run(options=lambda m, n: (asked.append((m, n)), (True, "marked"))[1])
    check("有 👎 標記 → 先問要摘要／校對哪些（帶標記數）", asked == [(1, 3)], asked)
    check("校對完開結果視窗、摘要照樣產生", started and reviewed and [f.original for f in reviewed[0]] == ["The new build is ready."]
          and r.result == ms.summary_path(transcript), (started, reviewed, r.result, notes))
    check("校對報告存成 _proofread.md", pr.proofread_path(transcript).exists() and "build" in pr.proofread_path(transcript).read_text(encoding="utf-8"))
    sent = [x for x in llm.prompts if "校對員" in x]
    check("只送標記的句子去校對", len(sent) == 1 and "[0]" in sent[0] and "[2]" not in sent[0], sent[:1])

    llm.prompts.clear()
    reviewed.clear()
    r, started = run(options=lambda m, n: (False, "marked"))
    check("只校對、不摘要 → 打開校對報告", started and r.result == pr.proofread_path(transcript) and not [x for x in llm.prompts if "校對員" not in x], r.result)
    r, started = run(options=lambda m, n: None)
    check("選項視窗按取消 → 什麼都不送", started is False)

    sizes = []
    llm.prompts.clear()
    r, started = run(resolver=lambda c: CLOUD, confirm=lambda ep, n: (sizes.append(n), False)[1], options=lambda m, n: (False, "marked"))
    check("雲端照樣先問（只算要送的校對內容），拒絕就不送", started is False and sizes and 0 < sizes[0] < 2000 and not llm.prompts, sizes)

    dlg = pr.ProofreadDialog(pr.parse_reply(reply, items) + [pr.ProofFix(items[2], "Thanks, everyone!", "謝謝各位。", "")], mem)
    check("結果視窗預設只勾使用者標 👎 的", [c.isChecked() for c in dlg.checks] == [True, False])
    dlg._apply()
    check("套用 → 記進糾正記憶（辨識修正＋翻譯記憶）", dlg.learned >= 2 and "new bill" in {k.lower() for k in mem.items("asr_fixes")}
          and mem.tm_lookup("The new build is ready.") == "新版本準備好了。", (dlg.learned, mem.items("asr_fixes"), mem.counts()))
    check("沒勾的不記", mem.tm_lookup("Thanks, everyone!") is None)
    dlg.deleteLater()
    o = pr.ProofOptionsDialog(2, 50)
    check("選項視窗預設：摘要＋校對標記的，不含其他句子", o.choice() == (True, "marked"))
    o.chk_all.setChecked(True)
    check("勾「其他句子也檢查」→ 全部", o.choice() == (True, "all"))
    o.deleteLater()
    drawer.deleteLater()
    app.processEvents()


def main():
    try:
        from app import learning as L
        from app import proofread  # noqa: F401
    except ImportError as exc:
        check("app.proofread 存在", False, exc)
        print("PROOFREAD_FAILED")
        return 1
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    try:
        tr = section_menu(app, L)
        section_proof(app, L, tr)
    except AttributeError as exc:
        check("v3.15 介面存在", False, exc)
    print("ALL_PROOFREAD_PASSED" if OK else "PROOFREAD_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
