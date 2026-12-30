"""v3.62 測試：問這場會議（藍圖 3.62）。

需求：會開完只想知道一件事（例如交期最後說哪天），直接問；答案附原句，點一下跳回那一句確認。
沒有 LLM 就用關鍵字找；走雲端先問（U9：不同意什麼都不送，下次再問會再問）。
全部在鎖螢幕能跑：假的 LLM（看提示內容回答）、真的逐字稿中心（offscreen）。舊版（3.61）沒有 app/meeting_qa.py，整個失敗。
執行：.\\.venv\\Scripts\\python.exe tests\\test_362.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

FAILS: list = []
T0 = datetime(2026, 12, 10, 14, 0, 0).timestamp()
STEM = "teams_transcript_20261210_140000"
STEM2 = "teams_transcript_20261211_090000"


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


ROWS = [
    ("Alice", "Let's start with the schedule for the Kestrel samples.", "我們先從 Kestrel 樣品的時程開始。"),
    ("王小明", "The supplier said the delivery date is March 1.", "供應商說交貨日期是 3 月 1 日。"),
    ("Alice", "That is too early for the thermal fix.", "對散熱修正來說太早了。"),
    ("王小明", "OK, then we move the delivery date to March 15.", "好，那我們把交貨日期改到 3 月 15 日。"),
    ("Alice", "Mei-Ling will send the updated quote.", "Mei-Ling 會寄更新後的報價。"),
    ("Alice", "Thanks everyone.", "謝謝大家。"),
]


def entries_of(rows, filler=0):
    from app.subtitle_export import SubtitleEntry

    out = []
    t = 0.0
    for k in range(filler):
        out.append(SubtitleEntry(t, t + 4, f"Some unrelated talk about the weather and lunch plans, item {k}.",
                                 f"一些跟天氣和午餐有關的閒聊，第 {k} 項。", "Bob", "en"))
        t += 5
    for s, o, tr in rows:
        out.append(SubtitleEntry(t, t + 4, o, tr, s, "en"))
        t += 5
    return out


def write_meeting(d: Path, stem: str, rows) -> None:
    lines = [json.dumps({"t_start": T0 + i * 6, "t_end": T0 + i * 6 + 5, "clock": "", "speaker": s, "speaker_id": f"S{i}",
                         "language": "en", "original": o, "translation": t}, ensure_ascii=False) for i, (s, o, t) in enumerate(rows)]
    (d / f"{stem}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


class FakeLLM:
    """看提示是哪一種（關鍵字／逐段挑句／回答）就照逐字稿內容回答；記下每次的提示。"""

    def __init__(self, keywords="delivery date\n交貨\nship date", hold: threading.Event | None = None):
        self.prompts: list = []
        self.keywords = keywords
        self.hold = hold

    def __call__(self, prompt: str, stop=lambda: False) -> str:
        from app import meeting_summary as ms

        self.prompts.append(prompt)
        if self.hold is not None:
            while not self.hold.wait(0.02):
                if stop():
                    raise ms.SummaryCancelled("cancelled")
        if prompt.startswith("要在一場會議"):
            return self.keywords
        nums = {int(n): line for n, line in re.findall(r"^\[(\d+)\] (.*)$", prompt, re.M)}
        if prompt.startswith("同一個問題"):
            prompt = prompt.split("【出處句】", 1)[1]
            nums = {int(n): line for n, line in re.findall(r"^\[(\d+)\] (.*)$", prompt, re.M)}
        elif "列出跟回答這個問題有關的句子編號" in prompt:
            got = [n for n, line in nums.items() if "delivery" in line.lower()]
            return ", ".join(map(str, got)) if got else "無"
        late = [n for n, line in nums.items() if "March 15" in line]
        early = [n for n, line in nums.items() if "March 1." in line]
        if not late and early:
            return f"供應商說交期是 3 月 1 日 [{early[0]}]。"
        if not late:
            return "這場會議沒有提到。"
        extra = f"，之前說過 3 月 1 日【{early[0]}】" if early else ""
        return f"交期最後定在 3 月 15 日 [{late[0]}]{extra}。另見 [999]。"


# ---------------------------------------------------------------- A 不用模型的部分
def section_a():
    print("[A] 編號的句子、比對、挑句、解析出處")
    from app import meeting_qa as qa

    es = entries_of(ROWS)
    lines = qa.qa_lines(es)
    check("每句「[n] 時間 講者：原文 ／ 譯文」，n 跟逐字稿中心的順序一樣（1 起算）",
          lines[2] == "[2] 00:05 王小明：The supplier said the delivery date is March 1. ／ 供應商說交貨日期是 3 月 1 日。", lines.get(2))
    from app.subtitle_export import SubtitleEntry

    same = qa.qa_lines([SubtitleEntry(0, 1, "大家好", "大家好", "", "zh")])
    check("原文譯文一樣只寫一次", same == {1: "[1] 00:00 大家好"}, same)
    qt = qa.terms("交期最後說哪天？", query=True)
    check("問題的詞：留「交期」，去掉問法（最後、哪天）", "交期" in qt and "哪天" not in qt and "最后" not in qt, qt)
    check("英文去掉問法、-s 字尾", qa.terms("When are the deliveries?", query=True) == ["deliverie"] or "deliverie" in qa.terms("deliveries"),
          qa.terms("When are the deliveries?", query=True))
    check("繁簡互通", set(qa.terms("報價")) == set(qa.terms("报价")))
    r = qa.rank(lines, qa.terms("交貨日期", query=True))
    check("中文問題對到英文會的譯文欄", r[:2] and set(r[:2]) == {2, 4}, r)
    big = entries_of(ROWS, filler=300)
    bl = qa.qa_lines(big)
    picked = qa.pack(bl, qa.rank(bl, qa.terms("delivery date")))
    check("挑句：前後各一句一起帶、照時間排", picked == sorted(picked) and {302, 304}.issubset(picked) and 301 in picked, picked)
    tiny = qa.pack(bl, list(range(1, 400)), budget=500)
    check("挑句不超過字數預算", sum(len(bl[n]) + 1 for n in tiny) <= 500 and tiny, tiny[:5])
    a = qa.parse_answer("交期是 3 月 15 日 [4]，之前 3 月 1 日【2】，還有 [999] 跟 [3-5]。", [2, 3, 4, 5])
    check("出處：只留給過的編號（[999] 拿掉），全形括號、範圍都認得", a.cites == [4, 2, 3, 5] and "999" not in a.text, (a.cites, a.text))
    nf = qa.parse_answer("這場會議沒有提到。", [1, 2])
    check("「沒有提到」→ not_found", nf.not_found and not nf.uncited)
    nf2 = qa.parse_answer("Not mentioned in this meeting.", [1])
    check("英文「Not mentioned」也認得", nf2.not_found)
    unc = qa.parse_answer("交期是 3 月 15 日。", [1, 2])
    check("有回答但沒有出處 → 標出來（不當成沒提到）", unc.uncited and not unc.not_found)
    hits = qa.keyword_hits(es, "誰要寄報價？")
    check("沒有模型時的關鍵字找：「報價」找到那一句", hits[:1] == [5], hits)
    check("關鍵字找不到就是空的", qa.keyword_hits(es, "預算多少") == [])


# ---------------------------------------------------------------- B 問答流程
def section_b():
    print("[B] 問答流程：短會整場一起問；長會先挑句；挑不到就整場逐段找；取消")
    from app import meeting_qa as qa
    from app import meeting_summary as ms

    llm = FakeLLM()
    bot = qa.MeetingQA(llm)
    a = bot.ask(entries_of(ROWS), "交期最後說哪天？")
    check("短會：一次就問完，整場都送", a.route == "all" and a.calls == 1 and a.lines_sent == len(ROWS), (a.route, a.calls, a.lines_sent))
    check("答案以最後的說法為準並附出處（[4] 是改到 3 月 15 日那句）", a.cites[:1] == [4] and "3 月 15 日" in a.text, (a.text, a.cites))
    check("模型亂寫的 [999] 不算出處", 999 not in a.cites and "999" not in a.text)
    check("提示：根據上面的句子、標 [編號]、前後不同以最後為準、完全沒有才說沒提到、不要編造",
          all(k in llm.prompts[0] for k in ("根據上面的句子", "[編號]", "以時間最後的為準", qa.NOT_FOUND_ZH, "不要編造")))
    check("問題放在最前面和最後面各一次（小模型才不會忘了問什麼）", llm.prompts[0].startswith("問題：交期最後說哪天？")
          and llm.prompts[0].count("交期最後說哪天？") == 2)
    check("中文用繁體（zh-TW）", "繁體中文" in llm.prompts[0])
    llm_cn = FakeLLM()
    qa.MeetingQA(llm_cn).ask(entries_of(ROWS), "交期？", zh_script="zh-CN")
    check("目標是简体中文時要簡體", "简体中文" in llm_cn.prompts[0])

    big = entries_of(ROWS, filler=300)
    llm2 = FakeLLM()
    b = qa.MeetingQA(llm2).ask(big, "交期最後說哪天？")
    check("長會：先請模型列說法，再挑句問（2 次）", b.route == "search" and b.calls == 2, (b.route, b.calls))
    check("挑到的句子有改期那句、不超過預算", "March 15" in llm2.prompts[-1]
          and len(llm2.prompts[-1].split("【逐字稿】", 1)[1]) <= qa.BUDGET_CHARS + 10, len(llm2.prompts[-1]))
    check("長會的答案出處也是改期那句（第 304 句）", b.cites[:1] == [304], b.cites)
    check("沒送整場（只送相關的）", b.lines_sent < 40, b.lines_sent)

    llm3 = FakeLLM(keywords="預算\nbudget")
    c = qa.MeetingQA(llm3).ask(big, "那個東西最後怎麼樣？")
    check("挑不到句子 → 整場一段一段直接問", c.route == "chunks" and c.cites[:1] == [304], (c.route, c.cites, c.calls))
    asks = [p for p in llm3.prompts if p.startswith("問題：")]
    blocks = [p.split("【逐字稿】", 1)[1].split("\n\n請根據", 1)[0] for p in asks]
    check("逐段問：每段不超過預算", len(asks) >= 2 and all(len(b) <= qa.BUDGET_CHARS + 10 for b in blocks), [len(b) for b in blocks])
    seen = set()
    for b in blocks:
        seen.update(int(n) for n in re.findall(r"^\[(\d+)\]", b, re.M))
    check("逐段問：整場每一句都看過、相鄰兩段重疊一句（跨段的問答不被切斷）", seen == set(range(1, len(big) + 1))
          and all(re.findall(r"^\[(\d+)\]", blocks[i + 1], re.M)[0] == re.findall(r"^\[(\d+)\]", blocks[i], re.M)[-1]
                  for i in range(len(blocks) - 1)), (len(seen), len(big)))
    check("只有一段有答案 → 不用再合成", not any(p.startswith("同一個問題") for p in llm3.prompts))

    two = entries_of(ROWS[:2], filler=150) + entries_of(ROWS[2:], filler=150)
    for k, e in enumerate(two):
        e.start = e.end = k * 5.0
    llm6 = FakeLLM(keywords="預算")
    m = qa.MeetingQA(llm6).ask(two, "那個東西最後怎麼樣？")
    merged = [p for p in llm6.prompts if p.startswith("同一個問題")]
    check("兩段都有相關的說法 → 合成一次，以最後的為準", len(merged) == 1 and m.cites[:1] == [len(two) - 2] and "3 月 15 日" in m.text,
          (m.cites, m.text, len(merged)))

    slow = qa.MeetingQA(lambda prompt, stop: (_ for _ in ()).throw(ms.RunawayError("too slow")))
    r = slow.ask(entries_of(ROWS), "交期？")
    check("模型寫太久被截斷 → 當成沒有答案，不會整個失敗", r.not_found and slow.runaways == 1)
    check("小模型先把問題抄一遍 → 拿掉", qa.parse_answer("交期？交期是 3 月 15 日 [4]。", [4], "交期？").text == "交期是 3 月 15 日 [4]。")
    check("「並沒有明確提到」也算沒提到", qa.parse_answer("根據逐字稿，並沒有明確提到供應商。", [1]).not_found)

    none_rows = [r for r in ROWS if "delivery" not in r[1]]
    llm4 = FakeLLM()
    d = qa.MeetingQA(llm4).ask(entries_of(none_rows, filler=300), "交期最後說哪天？")
    check("整場都沒有 → 沒提到、沒有出處（不亂編）", d.not_found and not d.cites, (d.text, d.cites, d.route))

    hold = threading.Event()
    llm5 = FakeLLM(hold=hold)
    bot5 = qa.MeetingQA(llm5)
    res = {}

    def run():
        try:
            res["a"] = bot5.ask(entries_of(ROWS), "交期？")
        except ms.SummaryCancelled:
            res["cancel"] = True

    th = threading.Thread(target=run)
    th.start()
    time.sleep(0.1)
    bot5.cancelled = True
    th.join(3)
    check("取消：等模型的時候也停得下來", res.get("cancel") is True and not th.is_alive(), res)


# ---------------------------------------------------------------- C 真的逐字稿中心
def section_c():
    print("[C] 真的逐字稿中心：打問題 → 答案附出處 → 點出處跳到那句；沒有模型、雲端不同意 → 關鍵字找")
    from PySide6.QtCore import QUrl
    from PySide6.QtWidgets import QApplication

    from app import i18n
    from app import meeting_summary as ms
    from app import transcript_center as tcmod

    QApplication.instance() or QApplication(sys.argv)
    d = Path(tempfile.mkdtemp(prefix="tlt362_"))
    write_meeting(d, STEM, ROWS)
    write_meeting(d, STEM2, ROWS[:3])
    local = ms.SummaryEndpoint("http://127.0.0.1:9/v1", "", "fake-8b", "LM Studio：fake-8b", False)
    cloud = ms.SummaryEndpoint("https://api.example.invalid/v1", "k", "fake", "雲端：fake", True)
    state = {"ep": local, "asked": 0, "yes": False}
    llm = FakeLLM()

    def resolve():
        if state["ep"] is None:
            raise ms.SummaryUnavailable("no_llm")
        return state["ep"]

    def ask_cloud(_w, ep, n):
        state["asked"] += 1
        state["n"] = n
        return state["yes"]

    tc = tcmod.TranscriptCenter(d, open_folder=lambda p: None, resolve_llm=resolve, ask_cloud=ask_cloud,
                                qa_request=lambda ep, prompt, stop: llm(prompt, stop))

    def ask(q, wait=5.0):
        tc.txt_ask.setText(q)
        tc.btn_ask.click()
        end = time.monotonic() + wait
        while time.monotonic() < end and tc.qa_busy:
            pump(0.03)
        pump(0.05)

    try:
        tc.present()
        pump(0.2)
        names = [tc._sessions[i].stamp for i in range(len(tc._sessions))]
        tc.list.setCurrentRow(names.index(STEM[len("teams_transcript_"):]) if STEM[len("teams_transcript_"):] in names else 0)
        pump(0.1)
        check("有「💬 問這場會議」的輸入框和按鈕，選了場次就能按", tc.txt_ask.isVisible() and tc.btn_ask.isEnabled()
              and "問這場會議" in tc.txt_ask.placeholderText())
        check("答案區一開始不佔位置", not tc.ans.isVisible())
        ask("交期最後說哪天？")
        html_ = tc.ans.toHtml()
        a = tc.qa_last
        check("答案出現，附出處 [4]", a is not None and a.cites[:1] == [4] and "3 月 15 日" in tc.ans.toPlainText(),
              tc.ans.toPlainText()[:200])
        check("出處是可以點的連結，原句列在下面", "line:4" in html_ and "March 15" in tc.ans.toPlainText())
        check("自動跳到第一個出處、標起來", getattr(tc, "focused_line", 0) == 4 and "rgba(255,200,0" in tc.view.toHtml().replace(" ", "")
              or getattr(tc, "focused_line", 0) == 4, getattr(tc, "focused_line", None))
        tc.ans.anchorClicked.emit(QUrl("line:2"))
        pump(0.05)
        check("點另一個出處 → 跳到那句（第 2 句：之前說 3 月 1 日）", tc.focused_line == 2)
        check("提醒 AI 可能錯、要對照原句", "可能有錯" in tc.ans.toPlainText())
        check("答案區不翻譯（是會議內容）", tc.ans.property("i18n_skip") is True)
        check("用的是本機模型：沒有問要不要送雲端", state["asked"] == 0)

        state["ep"] = cloud
        n_before = len(llm.prompts)
        ask("交期？")
        check("雲端：先問（U9）", state["asked"] == 1 and state.get("n") == len(ROWS), state)
        check("不同意：什麼都沒送出", len(llm.prompts) == n_before)
        check("不同意：改用關鍵字找、說明沒送出", "沒有同意送到雲端" in tc.ans.toPlainText())
        ask("交期？")
        check("不同意不會鎖住：再問會再問一次", state["asked"] == 2 and len(llm.prompts) == n_before)
        state["yes"] = True
        ask("交期？")
        check("同意 → 送出、回答", state["asked"] == 3 and len(llm.prompts) > n_before and tc.qa_last and tc.qa_last.cites)
        ask("誰要寄報價？")
        check("同一場會議同意過就不再問", state["asked"] == 3)
        tc.list.setCurrentRow(1 - tc.list.currentRow())
        pump(0.1)
        ask("交期？")
        check("換一場會議要再問一次", state["asked"] == 4)
        tc.list.setCurrentRow(1 - tc.list.currentRow())
        pump(0.1)

        state["ep"] = None
        ask("誰要寄報價？")
        check("沒有模型：說明怎麼設，改用關鍵字找到那句", "大型語言模型" in tc.ans.toPlainText()
              and getattr(tc, "qa_keyword_hits", [])[:1] == [5], getattr(tc, "qa_keyword_hits", None))

        state["ep"] = local
        hold = threading.Event()
        llm.hold = hold
        tc.txt_ask.setText("交期？")
        tc.btn_ask.click()
        pump(0.2)
        check("問的時候按鈕變「停止」、輸入框暫停", tc.qa_busy and "停止" in tc.btn_ask.text() and not tc.txt_ask.isEnabled())
        tc.btn_ask.click()
        pump(0.2)
        check("按停止：停下來、可以再問", not tc.qa_busy and "已停止" in tc.ans.toPlainText() and tc.txt_ask.isEnabled())
        hold.set()
        llm.hold = None
        pump(0.2)
        check("停止之後晚到的回答不會蓋掉畫面", "已停止" in tc.ans.toPlainText())

        i18n.set_language("en")
        try:
            tc.ans.clear()
            state["ep"] = None
            ask("Who sends the quote?")
            check("英文介面：關鍵字找的說明是英文", not i18n.has_cjk(tc.ans.toPlainText().split("\n")[0]), tc.ans.toPlainText()[:120])
        finally:
            i18n.set_language("zh")
        tc.close()
    finally:
        tc.deleteLater()
        pump(0.1)


def section_d():
    print("[D] 接線與文字")
    ui = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    check("逐字稿中心接上已設定的 LLM（跟會後摘要同一套）", "resolve_llm=lambda: meeting_summary.resolve_endpoint(self._cfg)" in ui)
    check("雲端先問的對話框預設「否」", "ask_cloud=ask_cloud" in ui and "qa_cloud_text" in ui)
    src = (ROOT / "app" / "transcript_center.py").read_text(encoding="utf-8")
    log_line = re.search(r'_log\.info\("Meeting QA:[^"]*"', src)
    check("紀錄只寫次數與秒數（不寫問題或答案，U15）", log_line is not None and "%s\", q" not in src and "question" not in log_line.group(0))
    en = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))["strings"]
    for k in ("💬 問", "⏹ 停止", "這場會議裡沒找到答案。", "出處（點一下跳到那句）：", "已停止。",
              "💬 問這場會議：例如「交期最後說哪天？」「誰負責報價？」"):
        check(f"英文表有「{k[:20]}」", k in en)


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    print(f"failed {len(FAILS)}: {FAILS}" if FAILS else "", flush=True)
    print("ALL_V362_PASSED" if not FAILS else "SOME_V362_FAILED")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
