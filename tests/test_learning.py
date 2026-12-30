"""v3.15 越用越聰明：糾正記憶／翻譯記憶（app/learning.py，不需要模型）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_learning.py
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


def section_integration(L):
    import threading
    import time

    import numpy as np
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    mem = L.LearnedMemory(Path(tempfile.mkdtemp()) / "learned.json")
    L._shared = mem  # 整個 app 共用的那份換成暫存檔

    print("D. 翻譯器：翻譯記憶與用詞修正")
    from app.config import AppConfig
    from app.offline_nmt import OfflineNmtManager
    from app.translator import LiveTranslator

    tr = LiveTranslator(AppConfig(translator_provider="offline_nmt"), OfflineNmtManager())
    calls = []
    tr._translate_engine = lambda text, lang="auto", interim=False: (calls.append(text), "新的建筑準備好了。")[1]
    mem.learn([L.Change("tm", "Good morning, everyone!", "各位早安！"), L.Change("mt_fixes", "建筑", "版本")])
    out = tr.translate("good morning everyone", "en")
    check("同一句直接用翻譯記憶、不送翻譯引擎", out == "各位早安！" and calls == [], (out, calls))
    out = tr.translate("The new build is ready.", "en")
    check("引擎譯文套用用詞修正", out == "新的版本準備好了。" and calls == ["The new build is ready."], (out, calls))

    print("E. 管線：辨識結果套用辨識修正")
    from PySide6.QtCore import QCoreApplication

    from app import pipeline as pl
    from app.vad_asr import SegmentedEvent

    mem.learn([L.Change("asr_fixes", "應體", "硬體")])
    pipe = pl.TranslationPipeline(AppConfig(translator_provider="offline_nmt", target_language="zh-TW", source_language="zh"))
    pipe._asr.transcribe = lambda audio, is_final=False, language=None, voiced_s=-1.0: ("應體團隊修好了電源問題。", "zh")
    pipe._resolve_speaker = lambda ev, text, commit=True: ("spk_1", "A", "#fff")
    got = []
    pipe.subtitle_ready.connect(lambda it: got.append(it))
    pipe._stop_event.clear()
    th = threading.Thread(target=pipe._final_translator_worker, daemon=True)
    th.start()
    pipe._handle_event("peer", SegmentedEvent(1, np.zeros(16000, np.float32), True, 0.0, 1.0), False, False)
    end = time.time() + 1.5
    while time.time() < end:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    pipe._stop_event.set()
    th.join(timeout=2)
    finals = [g for g in got if g.is_final]
    check("字幕原文已改成正確的字", finals and finals[-1].original.startswith("硬體團隊"), [g.original for g in got])

    print("F. 修正對話框與字幕卡")
    from app.correction_dialog import CorrectionDialog
    from app.pipeline import SubtitleItem
    from app.ui_overlay import SubtitleListModel

    applied = []
    dlg = CorrectionDialog(mem, "We will ship the new bill tomorrow.", "我們明天出貨新的帳單。", lambda o, t, ch: applied.append((o, t, ch)))
    check("沒改之前不能按套用", not dlg.btn_ok.isEnabled())
    dlg.txt_orig.setPlainText("We will ship the new build tomorrow.")
    dlg.txt_tr.setPlainText("我們明天出貨新版本。")
    props = [(c.kind, c.src, c.dst) for c in dlg.proposals()]
    check("列出要記住的修正（預設全勾；一般小寫字帶上下文）", ("asr_fixes", "new bill", "new build") in props and any(k == "tm" for k, _, _ in props), props)
    check("改了之後可以套用", dlg.btn_ok.isEnabled())
    dlg._checks[0][0].setChecked(False)  # 使用者取消第一項
    dlg._apply()
    check("套用：回呼拿到改好的文字", applied and applied[0][0] == "We will ship the new build tomorrow." and applied[0][1] == "我們明天出貨新版本。", applied)
    check("只記住勾選的項目", "new bill" not in mem.items("asr_fixes") and mem.tm_lookup("We will ship the new build tomorrow.") == "我們明天出貨新版本。",
          (mem.items("asr_fixes"), mem.counts()))
    dlg.deleteLater()

    print("G. 快速加詞「常誤聽為」")
    from app.quick_term import QuickTermDialog

    got_mis = []
    q = QuickTermDialog({}, lambda t, v: None, original="ask the Ava team", on_misheard=lambda vs, t: got_mis.append((vs, t)))
    q.txt_term.setText("Avex")
    q.txt_misheard.setText("Ava, 阿佛, bill, 佛")
    check("不收的條目寫出原因（一般小寫字、中文單字）", "bill" in q.lbl_status.text() and "佛」" in q.lbl_status.text(), q.lbl_status.text())
    q._save()
    check("收下的條目交給辨識修正", got_mis == [(["Ava", "阿佛"], "Avex")], got_mis)
    q.deleteLater()
    q2 = QuickTermDialog({}, lambda t, v: None)
    check("沒接辨識修正時不顯示這一欄", q2.txt_misheard.isHidden())
    q2.deleteLater()

    m = SubtitleListModel(max_items=3)
    m.upsert(SubtitleItem(7, "", "en", "the new bill", "新的帳單", True))
    ok_fix = m.correct_text(7, "the new build", "新版本")
    it = m._items[0]
    check("畫面上的字幕卡換成改好的文字", ok_fix and it.original == "the new build" and it.translation == "新版本", (it.original, it.translation))
    check("找不到的句子不出錯", m.correct_text(999, "x", "y") is False)
    app.processEvents()


def main():
    try:
        from app import learning as L
    except ImportError as exc:
        check("app.learning 存在", False, exc)
        print("LEARNING_FAILED")
        return 1

    print("A. 比對改前改後")
    # 3.14 無顯卡評測實際辨識錯誤：「應體團隊」「確認實成」「再月底錢」
    d = L.diff_changes("應體團隊修好了電源問題", "硬體團隊修好了電源問題")
    check("中文單字錯字擴張成 2 個字（應體→硬體）", d == [("應體", "硬體")], d)
    d = L.diff_changes("請大家仔細確認實成,因為客戶希望再月底錢拿到樣品", "請大家仔細確認時程,因為客戶希望在月底前拿到樣品")
    check("一句多處錯字各自學到", ("實成", "時程") in d and len(d) >= 2, d)
    d = L.diff_changes("The new build is ready for the Ava team.", "The new build is ready for the Avex team.")
    check("英文以整個單字為單位", d == [("Ava", "Avex")], d)
    d = L.diff_changes("We will pay the bill today.", "We will pay the build today.")
    check("一般小寫英文字帶前一個字當上下文（bill→build 學成 the bill→the build）", d == [("the bill", "the build")], d)
    check("沒有上下文可帶的一般字不學", L.diff_changes("bill", "build") == [])
    mem0 = L.LearnedMemory(Path(tempfile.mkdtemp()) / "learned.json")
    mem0.learn([L.Change("asr_fixes", "the bill", "the build")])
    check("帶上下文的修正不會改到別的 bill", mem0.apply_asr("Please pay this bill. The bill is ready.") == "Please pay this bill. The build is ready.",
          mem0.apply_asr("Please pay this bill. The bill is ready."))
    check("只改標點不學", L.diff_changes("Hello, everyone.", "Hello everyone!") == [])
    check("整句改寫不學片段", L.diff_changes("We will check it later today in the afternoon meeting.",
                                             "大家下午的會議再一起確認這件事情的所有細節好嗎謝謝") == [])
    check("沒改不學", L.diff_changes("一樣", "一樣") == [])

    print("B. 提案（給對話框勾選）")
    ch = L.LearnedMemory.propose("The new bill is ready.", "The new build is ready.", "新的帳單準備好了。", "新版本準備好了。")
    kinds = sorted(c.kind for c in ch)
    check("原文改字 → 辨識修正；譯文改了 → 翻譯記憶（用改過的原文當鍵）", "asr_fixes" in kinds and "tm" in kinds, [(c.kind, c.src, c.dst) for c in ch])
    tm = [c for c in ch if c.kind == "tm"][0]
    check("翻譯記憶用改過的原文", tm.src == "The new build is ready." and tm.dst == "新版本準備好了。", tm)
    check("每項都有給使用者看的說明", all(c.describe() for c in ch))
    ch = L.LearnedMemory.propose("Same.", "Same.", "一樣。", "一樣。")
    check("什麼都沒改 → 沒有提案", ch == [], ch)

    print("C. 套用與存檔")
    tmp = Path(tempfile.mkdtemp()) / "learned.json"
    mem = L.LearnedMemory(tmp)
    n = mem.learn([L.Change("asr_fixes", "應體", "硬體"), L.Change("asr_fixes", "Ava", "Avex"),
                   L.Change("tm", "Good morning, everyone!", "各位早安！"), L.Change("mt_fixes", "建筑", "版本")])
    check("學到 4 條", n == 4 and mem.counts() == {"asr_fixes": 2, "tm": 1, "mt_fixes": 1}, mem.counts())
    check("辨識修正（中文）", mem.apply_asr("應體團隊下週檢查") == "硬體團隊下週檢查", mem.apply_asr("應體團隊下週檢查"))
    check("辨識修正（英文整字、不分大小寫）", mem.apply_asr("ask the ava team, not Avatar") == "ask the Avex team, not Avatar",
          mem.apply_asr("ask the ava team, not Avatar"))
    check("翻譯記憶：忽略大小寫與標點", mem.tm_lookup("good morning everyone") == "各位早安！", mem.tm_lookup("good morning everyone"))
    check("翻譯記憶：別的句子不會誤用", mem.tm_lookup("Good morning, team!") is None)
    check("譯文用詞修正", mem.apply_mt("新的建筑已準備好") == "新的版本已準備好")
    mem2 = L.LearnedMemory(tmp)
    check("重開後還在（learned.json）", mem2.counts() == mem.counts(), mem2.counts())
    mem2.learn([L.Change("asr_fixes", "硬體", "應體")])
    check("改回原樣 → 兩條都刪掉", "應體" not in mem2.items("asr_fixes") and "硬體" not in mem2.items("asr_fixes"), mem2.items("asr_fixes"))
    mem2.remove("mt_fixes", "建筑")
    check("可以刪除單條", mem2.items("mt_fixes") == {})
    tmp.write_text("{broken", encoding="utf-8")
    mem3 = L.LearnedMemory(tmp)
    check("檔案壞掉 → 從空的開始、舊檔改名保留", mem3.counts() == {"asr_fixes": 0, "tm": 0, "mt_fixes": 0}
          and tmp.with_name("learned.broken.json").exists())

    section_integration(L)
    print("ALL_LEARNING_PASSED" if OK else "LEARNING_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
