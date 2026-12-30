"""v3.23 多語言（日文／韓文來源、英文／日文／韓文目標）＋隱藏時省電。

執行：.\\.venv\\Scripts\\python.exe tests\\test_lang_323.py
A. 詞彙表照目標語言：中文譯法（ETA→預計時間（ETA））不能塞進英文／日文／韓文譯文（三種引擎流程＋LLM 提示）。
B. 韓文合併不黏字：兩段韓文接起來中間要有空白（中文、日文照舊直接接）。
C. LLM 譯文不是目標語言 → 退件走備援（實測 llama-3.2-taiwan-3b：英文／韓文目標回中文、日翻中照抄日文）；夾帶前文也退件。
D. 隱藏時省電（管線）：視窗隱藏 → 不做暫時辨識、定稿照常辨識翻譯；恢復 → 暫時辨識接上；雙向對話與關掉設定時不省。
E. 隱藏時省電（畫面）：隱藏期間的句子一句不少（逐字稿全有）；恢復時直接顯示最新幾句（不補播），
   比畫面上多才提示「隱藏期間 N 句」，按一下打開逐字稿並選取第一句。
F. 日韓文片尾幻覺句（靜音／音樂上的「시청해 주셔서 감사합니다」等）丟掉，真的句子留下。
G. 電影模式字幕自動消失：使用者開了才有；最後一次更新後 N 秒沒有下一句才消失；逐字稿不動；一般模式不消失。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import numpy as np  # noqa: E402

import app.config as cfg_mod  # noqa: E402

_tmp = tempfile.mkdtemp(prefix="tlt_323_")
cfg_mod.USER_DATA_DIR = Path(_tmp)
cfg_mod.CONFIG_PATH = Path(_tmp) / "config.json"

from app.config import AppConfig  # noqa: E402

OK = True
GLOSS = {"ETA": "預計時間（ETA）", "RMA": "RMA（退換貨授權）", "工單": "チケット"}


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


def section_glossary():
    print("A. 詞彙表照目標語言")
    from app import translator as tr

    check("中文目標用中文譯法", tr.term_fits_target("預計時間（ETA）", "zh-TW") and tr.term_fits_target("預計時間（ETA）", "zh-CN"))
    check("英文／日文／韓文目標不用中文譯法",
          not any(tr.term_fits_target("預計時間（ETA）", d) for d in ("en", "ja", "ko", "de")))
    check("日文目標可用有假名的譯法、韓文目標可用韓文譯法、純英文譯法都可用",
          tr.term_fits_target("チケット", "ja") and tr.term_fits_target("티켓", "ko") and tr.term_fits_target("Ticket", "en"))
    for dst in ("en", "ja", "ko"):
        prot, mapping = tr.protect_terms("Please confirm the ETA today.", GLOSS, dst)
        check(f"代號流程（{dst}）：ETA 換回原詞", list(mapping.values()) == ["ETA"], mapping)
        out = tr.annotate_terms("ETA を確認" if dst == "ja" else "ETA check", list(GLOSS.items()), dst)
        check(f"補註解（{dst}）不塞中文", "預計時間" not in out, out)
        got = tr.with_terms_hymt("Please confirm the ETA and the RMA.", GLOSS, dst,
                                 lambda t, d=dst: t.replace("Please confirm the", "確認" if d == "ja" else "OK"))
        check(f"Hy-MT3 流程（{dst}）譯文沒有中文譯法", "預計時間" not in got and "退換貨" not in got, got)
    got = tr.with_terms_hymt("Please confirm the ETA.", GLOSS, "zh-TW", lambda t: t.replace("Please confirm the", "請確認").replace(".", "。"))
    check("中文目標照舊補上「預計時間（ETA）」", "預計時間（ETA）" in got, got)
    cfg = AppConfig(glossary=dict(GLOSS), target_language="en", source_language="ja")
    lt = tr.LiveTranslator(cfg)
    try:
        msgs = lt._build_messages("ETAを確認してください。", "ja", cfg, [], False)
    finally:
        lt.close()
    sysmsg = msgs[0]["content"]
    check("LLM 提示（英文目標）：ETA 對照保留原詞、沒有中文譯法", "ETA => ETA" in sysmsg and "預計時間" not in sysmsg, sysmsg[-120:])


def section_korean_join():
    print("B. 韓文合併不黏字")
    from app.display_pacing import join_text

    check("韓文兩段中間有空白", join_text("회의를 시작하겠습니다", "새 펌웨어는") == "회의를 시작하겠습니다 새 펌웨어는",
          join_text("회의를 시작하겠습니다", "새 펌웨어는"))
    check("中文照舊直接接", join_text("今天開會", "請準備") == "今天開會請準備")
    check("日文照舊直接接", join_text("会議を始めます", "資料を") == "会議を始めます資料を")


def section_llm_language():
    print("C. LLM 譯文不是目標語言 → 退件")
    from app.translator import _llm_output_implausible

    bad = [("皆さん、お早朝です。今日の會議を開始します。", "皆さん、おはようございます。", "zh-TW"),
           ("各位好，今天我們開始了會議。", "皆さん、おはようございます。", "en"),
           ("新的韌體更新預計下週五釋出。", "The new firmware ships next Friday.", "ko"),
           ("新的會議開始。", "The meeting starts.", "ja"),
           ("Good morning everyone, let's start.", "大家早安，開始開會。", "zh-TW"),
           ("", "大家早安。", "en"),
           ("Please確認 ETA and submit the report.", "ETA를 확인하고 보고서를 보내 주세요.", "en"),
           ('<small class="language">日文</small>新しい会議です。', "This is a new meeting.", "ja")]
    for out, src, dst in bad:
        check(f"退件：{dst} ← {out[:12]!r}", _llm_output_implausible(out, src, dst) != "", out)
    good = [("Please contact 王小明 about the report today.", "請今天跟王小明聯絡報告的事。", "en"),
            ("ETA를 확인하고 RMA 보고서를 보내 주세요.", "Please confirm the ETA.", "ko"),
            ("新しい会議を始めます。", "The new meeting starts.", "ja"),
            ("請確認 ETA。", "Please confirm the ETA.", "zh-TW")]
    for out, src, dst in good:
        check(f"正常譯文不退件：{dst} {out[:14]!r}", _llm_output_implausible(out, src, dst) == "", _llm_output_implausible(out, src, dst))
    check("夾帶前文（上下文句子照抄）退件",
          _llm_output_implausible("新しいファームウェアは来週です。確認してください。", "確認してください。", "ja",
                                  ["新しいファームウェアは来週です。"]) != "")


def _fake_pipeline(cfg):
    from app import pipeline as pl
    from app.vad_asr import SegmentedEvent

    pipe = pl.TranslationPipeline(cfg)
    calls = {"interim": 0, "final": 0}

    def fake_transcribe(audio, is_final=False, language=None, voiced_s=-1.0):
        calls["final" if is_final else "interim"] += 1
        return ("Hello there everyone." if is_final else "Hello there", "en")

    pipe._asr.transcribe = fake_transcribe
    pipe._asr.needs_model_load = lambda: False
    pipe._translator.translate = lambda text, detected_lang="auto", is_interim=False: "大家好。"
    emitted = []
    from PySide6.QtCore import Qt

    pipe.subtitle_ready.connect(emitted.append, Qt.ConnectionType.DirectConnection)

    def ev(uid, final):
        return SegmentedEvent(uid, np.zeros(16000, np.float32), final, time.time() - 1, time.time())

    return pipe, pl, calls, emitted, ev


def section_pipeline():
    print("D. 隱藏時省電（管線）")
    from PySide6.QtCore import QCoreApplication

    QCoreApplication.instance() or QCoreApplication([])
    cfg = AppConfig(translator_provider="offline_nmt", capture_chat_speaker_names=False, enable_speaker_diarization=False)
    pipe, pl, calls, emitted, ev = _fake_pipeline(cfg)
    if not hasattr(pipe, "set_display_active"):
        check("管線有 set_display_active", False)
        return
    worker = threading.Thread(target=pipe._final_translator_worker, daemon=True)
    pipe._running = True
    pipe._stop_event.clear()
    worker.start()
    pipe._cur_frame_ts = time.monotonic()
    pipe._handle_event(pl.two_way.CH_PEER, ev(1, False), False, False)
    check("顯示中：暫時辨識照常", calls["interim"] == 1, calls)
    pipe.set_display_active(False)
    for _ in range(5):
        pipe._cur_frame_ts = time.monotonic()
        pipe._handle_event(pl.two_way.CH_PEER, ev(2, False), False, False)
    check("隱藏：5 次暫時辨識都不做", calls["interim"] == 1 and pipe.interim_hidden_skipped == 5, (calls, pipe.interim_hidden_skipped))
    pipe._cur_frame_ts = time.monotonic()
    pipe._handle_event(pl.two_way.CH_PEER, ev(2, True), False, False)
    end = time.monotonic() + 5
    while time.monotonic() < end and not any(it.is_final and it.utterance_id == 2 and it.translation for it in emitted):
        time.sleep(0.02)
    check("隱藏：定稿照常辨識", calls["final"] == 1, calls)
    check("隱藏：定稿照常翻譯送出（逐字稿不漏）",
          any(it.is_final and it.utterance_id == 2 and it.translation == "大家好。" for it in emitted),
          [(it.utterance_id, it.is_final, it.translation) for it in emitted])
    pipe.set_display_active(True)
    pipe._cur_frame_ts = time.monotonic()
    pipe._handle_event(pl.two_way.CH_PEER, ev(3, False), False, False)
    check("恢復顯示：下一次暫時辨識就接上", calls["interim"] == 2, calls)
    pipe.set_display_active(False)
    pipe._cur_frame_ts = time.monotonic()
    pipe._handle_event(pl.two_way.CH_PEER, ev(4, False), True, True)
    check("雙向對話：隱藏也照做暫時辨識（防回音要用）", calls["interim"] == 3, calls)
    pipe._cfg.hidden_power_save = False
    pipe._cur_frame_ts = time.monotonic()
    pipe._handle_event(pl.two_way.CH_PEER, ev(5, False), False, False)
    check("關掉「隱藏時省電」：隱藏也照做（使用者設定優先）", calls["interim"] == 4, calls)
    pipe._stop_event.set()
    worker.join(timeout=3)
    check("設定預設開", AppConfig().hidden_power_save is True)


def section_bridge():
    print("E. 隱藏時省電（畫面）")
    from PySide6.QtGui import QWindow
    from PySide6.QtWidgets import QApplication

    from app.pipeline import SubtitleItem
    from app.ui_overlay import OverlayBridge

    app = QApplication.instance() or QApplication([])
    cfg = AppConfig(max_visible_lines=3, display_pace_dwell=True, display_merge_short=False)
    bridge = OverlayBridge(cfg)
    if not hasattr(bridge, "_on_window_visibility"):
        check("畫面有隱藏／恢復處理", False)
        return
    sent = []
    bridge.display_active_changed.connect(sent.append)

    def final(uid, text):
        return SubtitleItem(uid, "10:00:00", "en", f"Sentence {uid} {text}", f"第 {uid} 句", True)

    for uid in (1, 2):
        bridge.on_subtitle_update(final(uid, "before"))
    bridge._on_window_visibility(QWindow.Visibility.Hidden)
    check("隱藏 → 通知管線省電", sent == [False], sent)
    for uid in range(3, 11):
        bridge.on_subtitle_update(final(uid, "while hidden"))
    app.processEvents()
    bridge._on_window_visibility(QWindow.Visibility.Windowed)
    app.processEvents()
    check("恢復 → 通知管線接上", sent == [False, True], sent)
    text = bridge._drawer._editor.toPlainText()
    check("隱藏期間 8 句全部在逐字稿", all(f"Sentence {u} " in text for u in range(1, 11)), text[-200:])
    rows = [bridge._model.data(bridge._model.index(r, 0), bridge._model.OriginalRole) for r in range(bridge._model.rowCount())]
    check("恢復時直接顯示最新 3 句（不補播、不等停留時間）", rows[:3] == ["Sentence 10 while hidden", "Sentence 9 while hidden",
                                                       "Sentence 8 while hidden"] and len(rows) <= 3, rows)
    check("提示「隱藏期間 8 句」", "8" in bridge.hiddenMissedText and bridge.hiddenMissedText != "", bridge.hiddenMissedText)
    bridge.showHiddenMissed()
    app.processEvents()
    sel = bridge._drawer._editor.textCursor().selectedText()
    check("按提示 → 打開逐字稿並選取隱藏期間第一句", bridge._drawer.isVisible() and "Sentence 3" in sel, sel)
    check("看過後提示消失", bridge.hiddenMissedText == "")
    bridge._drawer.hide()
    bridge._on_window_visibility(QWindow.Visibility.Minimized)
    bridge.on_subtitle_update(final(11, "short hide"))
    bridge._on_window_visibility(QWindow.Visibility.Windowed)
    check("縮小也算隱藏；只錯過 1 句（還在畫面上）不提示", sent[-2:] == [False, True] and bridge.hiddenMissedText == "",
          (sent, bridge.hiddenMissedText))
    bridge.cleanup()


def section_halluc():
    print("F. 日韓文片尾幻覺句")
    from app.vad_asr import _is_hallucination as h

    check("短段「시청해 주셔서 감사합니다」丟掉", h("시청해 주셔서 감사합니다.", 1.5, -0.3))
    check("短段「チャンネル登録よろしくお願いします」丟掉", h("チャンネル登録よろしくお願いします。", 1.8, -0.3))
    check("幾乎沒人聲的「감사합니다」丟掉", h("감사합니다.", 1.0, -0.3, voiced_s=0.05))
    check("真的有人說的「감사합니다」留下", not h("감사합니다.", 1.0, -0.3, voiced_s=0.6))
    check("一般韓文句留下", not h("오늘 회의를 시작하겠습니다.", 1.8, -0.3))
    check("一般日文句留下", not h("今日の会議を始めます。", 1.8, -0.3))


def _wait(app, sec):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)


def section_auto_clear():
    print("G. 電影模式：超過 N 秒沒有下一句，字幕自動消失")
    from PySide6.QtWidgets import QApplication

    from app.pipeline import SubtitleItem
    from app.ui_overlay import OverlayBridge

    app = QApplication.instance() or QApplication([])
    check("預設關（使用者在設定裡開）、預設 6 秒、工具列按鈕預設不顯示",
          AppConfig().subtitle_auto_clear is False and AppConfig().subtitle_auto_clear_s == 6.0
          and AppConfig().sub_tb_show_auto_clear is False)

    def card(uid, final=True):
        return SubtitleItem(uid, "10:00:00", "en", f"Line {uid}", f"第 {uid} 句" if final else "", final)

    bridge = OverlayBridge(AppConfig(subtitle_mode=True, subtitle_auto_clear=True, subtitle_auto_clear_s=2.0,
                                     subtitle_max_visible_lines=1, display_pace_dwell=False))
    if not hasattr(bridge, "toggleAutoClear"):
        check("畫面有自動消失功能", False)
        return
    bridge.on_subtitle_update(card(1))
    _wait(app, 1.2)
    bridge.on_subtitle_update(card(2, final=False))  # 下一句開始講（暫時辨識）＝重新起算
    _wait(app, 1.3)
    check("有新字就重新起算：最後一次更新後未滿 2 秒，字幕還在", bridge._model.visible_count() >= 1, bridge._model.visible_count())
    bridge.on_subtitle_update(card(2))
    _wait(app, 2.4)
    check("2 秒沒有下一句 → 畫面上的字幕消失", bridge._model.visible_count() == 0, bridge._model.visible_count())
    text = bridge._drawer._editor.toPlainText()
    check("逐字稿不受影響", "Line 1" in text and "Line 2" in text, text[-120:])
    bridge.on_subtitle_update(card(3))
    check("下一句一出來照常顯示", bridge._model.visible_count() == 1)
    check("工具列按鈕文字帶秒數", "2" in bridge.autoClearLabel and bridge.autoClearOn, bridge.autoClearLabel)
    bridge.toggleAutoClear()
    _wait(app, 2.4)
    check("工具列關掉 → 不再消失", not bridge.autoClearOn and bridge._model.visible_count() == 1, bridge._model.visible_count())
    bridge.cleanup()

    bridge = OverlayBridge(AppConfig(subtitle_mode=False, subtitle_auto_clear=True, subtitle_auto_clear_s=2.0, display_pace_dwell=False))
    bridge.on_subtitle_update(card(1))
    _wait(app, 2.4)
    check("一般模式（不是電影模式）不消失", bridge._model.visible_count() == 1, bridge._model.visible_count())
    bridge.cleanup()
    bridge = OverlayBridge(AppConfig(subtitle_mode=True, subtitle_auto_clear=False, display_pace_dwell=False))
    bridge.on_subtitle_update(card(1))
    _wait(app, 2.4)
    check("沒開設定不消失", bridge._model.visible_count() == 1, bridge._model.visible_count())
    bridge.cleanup()


def section_real_window():
    print("H. 真的視窗：縮到工作列、系統縮小、系統匣隱藏都會省電")
    import ctypes

    from PySide6.QtWidgets import QApplication

    from app.ui_overlay import create_overlay_engine

    src = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    check("App 啟動時把視窗狀態接到管線", "display_active_changed.connect(pipeline.set_display_active)" in src)
    app = QApplication.instance()
    cfg = AppConfig()
    cfg.close_action = "exit"
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    sent = []
    bridge.display_active_changed.connect(sent.append)

    def pump(sec=0.5):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def step(name, action, want):
        before = len(sent)
        action()
        pump(0.8)
        check(name, sent[before:] == [want], (sent[before:], str(win.visibility())))

    user32 = ctypes.windll.user32
    WM_SYSCOMMAND, SC_MINIMIZE, SW_RESTORE, SW_MINIMIZE = 0x0112, 0xF020, 9, 6
    try:
        win.show()
        pump(0.8)
        hwnd = int(win.winId())
        step("App 的縮小按鈕 → 省電", bridge.minimizeWindow, False)
        step("從工作列還原 → 接上", lambda: user32.ShowWindow(hwnd, SW_RESTORE), True)
        step("系統縮小到工作列（標題列／工作列按鈕的 SC_MINIMIZE）→ 省電",
             lambda: user32.SendMessageW(hwnd, WM_SYSCOMMAND, SC_MINIMIZE, 0), False)
        step("還原 → 接上", lambda: user32.ShowWindow(hwnd, SW_RESTORE), True)
        step("Windows 直接縮小（ShowWindow 最小化）→ 省電", lambda: user32.ShowWindow(hwnd, SW_MINIMIZE), False)
        step("還原 → 接上", lambda: user32.ShowWindow(hwnd, SW_RESTORE), True)
        step("系統匣／快捷鍵隱藏 → 省電", bridge._toggle_visibility, False)
        step("再顯示 → 接上", bridge._toggle_visibility, True)
    finally:
        bridge.cleanup()
        win.hide()
        del engine
        bridge.deleteLater()
        app.processEvents()


def main() -> int:
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])  # 管線測試與畫面測試共用（先建 QCoreApplication 會讓畫面測試當掉）
    section_glossary()
    section_korean_join()
    section_llm_language()
    section_pipeline()
    section_bridge()
    section_halluc()
    section_auto_clear()
    section_real_window()
    print("ALL_LANG_323_PASSED" if OK else "LANG_323_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
