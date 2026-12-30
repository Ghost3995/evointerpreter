"""v3.20.1 原文有時是簡體（「提供他们九个行为并问大家…」），設定是 英文 EN → 繁體中文。

執行：.\\.venv\\Scripts\\python.exe tests\\test_zh_original_tw.py
- 原因：以前只有「來源＝中文／自動」才給 Whisper 繁體提示句（只是提示，不保證），辨識完的原文沒有再轉繁體；
  來源設英文時連提示都沒有，Whisper 照樣聽出中文、吐簡體。翻譯端也因為來源是英文，不走「中文不重翻」，
  把中文再送去翻一次（只是剛好翻成繁體）。
- 現在：目標是繁中時，只要辨識出來的原文是中文，不管來源怎麼選都轉繁體再顯示、寫進逐字稿與匯出；
  語言改標 zh → 走「中文不重翻」。日文／韓文來源、有假名／韓文字的句子不轉；目標不是繁中不轉。
- 逐字稿中心打開舊的逐字稿（目標繁中時）原文也顯示成繁體（不改檔案）。
- 使用者整理的原則：① 照實際聽到的語言（字形看得準的中日韓：設英文聽到日文 → 照日文翻）；② 顯示照設定的目標
  （中文原文：目標繁中 → 繁體、目標簡中 → 簡體；講中文、目標簡中也不重翻）。連續兩句不符時給一個不打擾的提示列，
  一鍵把來源改成聽到的語言（一鍵套用，不用自己拉選單；「不用了」這次不再提）；
  不會自己改設定；來源自動偵測、雙向對話不提示。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from collections import OrderedDict, deque
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import subtitle_export as se  # noqa: E402
from app import transcript_store as ts  # noqa: E402
from app import translator as tr_mod  # noqa: E402
from app.config import AppConfig  # noqa: E402

ok = True
SIMP = "提供他们九个行为并问大家，这个问题怎么处理"
TRAD = "提供他們九個行為並問大家，這個問題怎麼處理"


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    ok &= bool(cond)


def section_zh_script():
    print("[簡轉繁：一對多的字]")
    from app.zh_script import to_traditional_tw as t

    check("么／并", t(SIMP) == TRAD, t(SIMP))
    check("什么、以后、这里、头发", t("什么以后这里头发") == "什麼以後這裡頭髮", t("什么以后这里头发"))
    check("沒有簡體專用字的「什么时候」也轉", t("什么时候") == "什麼時候", t("什么时候"))
    check("例外不改：皇后、公里、合并→合併、批准", t("皇后走了十公里，然后合并公司，批准这个") == "皇后走了十公里，然後合併公司，批准這個",
          t("皇后走了十公里，然后合并公司，批准这个"))
    check("干净／关系／复杂", t("干净的关系很复杂") == "乾淨的關係很複雜", t("干净的关系很复杂"))
    check("台灣正字不動（症狀、岩石、台灣）", t("症狀岩石批准台灣") == "症狀岩石批准台灣")
    check("已是繁體不動", t("你好嗎，我們明天見") == "你好嗎，我們明天見")


def section_convert():
    print("[原文轉繁體]")
    f = getattr(tr_mod, "chinese_original_tw", None)
    check("有 chinese_original_tw", f is not None)
    if f is None:
        return
    check("來源英文、聽到中文→ 繁體", f(SIMP, "zh-TW", "en") == TRAD, f(SIMP, "zh-TW", "en"))
    check("來源自動 → 繁體", f(SIMP, "zh-TW", "auto") == TRAD)
    check("來源中文 → 繁體", f(SIMP, "zh-TW", "zh") == TRAD)
    check("已是繁體不變", f(TRAD, "zh-TW", "en") == TRAD)
    check("英文不動", f("We will ship it next week.", "zh-TW", "en") == "We will ship it next week.")
    check("中英夾雜（中文為主）也轉", f("这个 PCB 的问题", "zh-TW", "en") == "這個 PCB 的問題", f("这个 PCB 的问题", "zh-TW", "en"))
    check("日文來源不轉（漢字會被改掉）", f("会议资料", "zh-TW", "ja") == "会议资料")
    check("有假名不轉", f("会議の資料を送ります", "zh-TW", "auto") == "会議の資料を送ります")
    check("目標不是繁中不轉", f(SIMP, "en", "auto") == SIMP)


def section_same_chinese():
    print("[中文不重翻]")
    same = tr_mod.is_same_chinese
    check("來源英文、偵測到中文 → 不重翻", same("en", "zh", "zh-TW", TRAD))
    check("來源中文照舊不重翻", same("zh", "zh", "zh-TW", TRAD))
    check("來源自動、偵測中文照舊", same("auto", "zh", "zh-TW", TRAD))
    check("來源英文、偵測英文 → 照常翻", not same("en", "en", "zh-TW", "We will ship it."))
    check("來源日文不算", not same("ja", "zh", "zh-TW", "会議"))
    check("目標英文不算", not same("en", "zh", "en", TRAD))
    check("偵測中文但其實是英文句 → 照常翻", not same("en", "zh", "zh-TW", "We will ship it next week."))


class _Tr(tr_mod.LiveTranslator):
    def __init__(self, cfg):  # noqa: D107 — 不跑真正的初始化
        self._abort_flag = threading.Event()
        self._lock = threading.RLock()
        self._tls = threading.local()
        self._context = deque(maxlen=4)
        self._cfg = cfg
        self._client = None


def section_translate():
    print("[翻譯：來源英文、講中文]")
    t = _Tr(AppConfig(source_language="en", target_language="zh-TW"))
    try:
        out = t.translate(TRAD, "zh")
    except Exception as e:  # noqa: BLE001 — 舊版會走到真正的引擎（沒有 client）
        out = f"<engine called: {type(e).__name__}>"
    check("直接用繁體原文，不送引擎", out == TRAD, out)


def section_pipeline():
    print("[辨識結果進字幕前]")
    from app.pipeline import TranslationPipeline

    norm = getattr(TranslationPipeline, "_normalize_chinese", None)
    check("有 _normalize_chinese", norm is not None)
    if norm is None:
        return

    def run(src, tgt, text, lang):
        return norm(SimpleNamespace(_cfg=AppConfig(source_language=src, target_language=tgt)), text, lang)

    check("來源英文、Whisper 標 en 的中文 → 繁體、改標 zh", run("en", "zh-TW", SIMP, "en") == (TRAD, "zh"), run("en", "zh-TW", SIMP, "en"))
    check("來源自動、標 zh → 繁體、zh", run("auto", "zh-TW", SIMP, "zh") == (TRAD, "zh"))
    check("英文句不動", run("en", "zh-TW", "Thanks everyone.", "en") == ("Thanks everyone.", "en"))
    check("日文來源不動", run("ja", "zh-TW", "会议资料", "ja") == ("会议资料", "ja"))
    check("目標英文：不轉字，但標成 zh（中文翻英文）", run("en", "en", SIMP, "en") == (SIMP, "zh"), run("en", "en", SIMP, "en"))
    src = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    i = src.index("text, lang = self._normalize_chinese(text, lang)")
    check("在回音判斷、字幕送出之前轉", i < src.index("if is_me and guard and self._echo.is_echo(text):"))


def section_transcripts():
    print("[逐字稿中心：舊逐字稿]")
    d = Path(tempfile.mkdtemp())
    p = d / "transcript_20261205_100000.jsonl"
    rows = [{"t_start": 1.0, "t_end": 3.0, "original": SIMP, "translation": TRAD, "language": "zh"},
            {"t_start": 4.0, "t_end": 6.0, "original": "会議の資料", "translation": "會議資料", "language": "ja"},
            {"t_start": 7.0, "t_end": 9.0, "original": "Hello all", "translation": "大家好", "language": "en"}]
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    setter = getattr(ts, "set_traditional", None)
    check("有 set_traditional", setter is not None)
    if setter is None:
        return
    try:
        setter(True)
        es = ts.Session("20261205_100000", datetime(2026, 12, 5, 10), p).entries()
        check("簡體原文顯示成繁體", es[0].original == TRAD, es[0].original)
        check("日文不動", es[1].original == "会議の資料")
        check("英文不動", es[2].original == "Hello all")
        check("轉完原文＝譯文 → 匯出只印一行", se.same_text(es[0].original, es[0].translation))
        check("不改檔案", SIMP in p.read_text(encoding="utf-8"))
        ts.set_target_script("zh-CN")
        es = ts.Session("20261205_100000", datetime(2026, 12, 5, 10), p).entries()
        check("目標簡中 → 中文原文顯示簡體", es[0].original == SIMP, es[0].original)
        setter(False)
        es = ts.Session("20261205_100000", datetime(2026, 12, 5, 10), p).entries()
        check("目標不是中文 → 照原樣", es[0].original == SIMP)
    finally:
        setter(False)
    src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    body = src[src.index("def openTranscriptCenter"):]
    check("打開逐字稿中心時依目標語言設定", "transcript_store.set_target_script(" in body[:1200])


def section_rules():
    print("[實際語言跟設定的來源不同（使用者的兩個原則）]")
    sl = getattr(tr_mod, "script_language", None)
    co = getattr(tr_mod, "chinese_original_for", None)
    check("有 script_language／chinese_original_for", sl is not None and co is not None)
    if sl is None or co is None:
        return
    check("假名＝日文", sl("会議の資料を送ります") == "ja")
    check("韓文字＝韓文", sl("회의 자료를 보내드릴게요") == "ko")
    check("中文", sl(SIMP) == "zh")
    check("英文看不出來（回空）", sl("We will ship it.") == "")
    check("目標簡中：繁體原文轉簡體", co(TRAD, "zh-CN", "en") == SIMP.replace("么", "么"), co(TRAD, "zh-CN", "en"))
    check("目標繁中：簡體轉繁體", co(SIMP, "zh-TW", "en") == TRAD)
    check("目標英文：不動", co(SIMP, "en", "auto") == SIMP)
    check("目標簡中、日文不動", co("会議の資料", "zh-CN", "auto") == "会議の資料")

    from app.pipeline import TranslationPipeline

    def run(src, tgt, text, lang):
        return TranslationPipeline._normalize_chinese(SimpleNamespace(_cfg=AppConfig(source_language=src, target_language=tgt)), text, lang)

    check("設英文、聽到日文 → 標成日文（照實際語言翻）", run("en", "zh-TW", "会議の資料を送ります", "en") == ("会議の資料を送ります", "ja"),
          run("en", "zh-TW", "会議の資料を送ります", "en"))
    check("設英文、聽到韓文 → 標成韓文", run("en", "zh-TW", "회의 자료를 보내드릴게요", "en")[1] == "ko")
    check("設中文、目標簡中、聽到繁體 → 轉簡體、zh", run("zh", "zh-CN", TRAD, "zh") == (SIMP, "zh"), run("zh", "zh-CN", TRAD, "zh"))
    check("設日文、整句漢字 → 不改（日文也可能全是漢字）", run("ja", "zh-TW", "会议资料", "ja") == ("会议资料", "ja"))


class _RecTr(tr_mod.LiveTranslator):
    """記錄送去翻譯的來源語言（不連網）。"""

    def __init__(self, cfg):  # noqa: D107
        self._abort_flag = threading.Event()
        self._lock = threading.RLock()
        self._tls = threading.local()
        self._context = deque(maxlen=4)
        self._cfg = cfg
        self._client = None
        self._offline_mgr = SimpleNamespace(hymt_usable=lambda d: False, can_translate=lambda *a: False)
        self.srcs = []
        self._memo, self._memo_inflight, self.memo_hits = OrderedDict(), {}, 0  # v3.31：剛翻過的同一段會沿用
        self._online_down_until, self._online_probing = 0.0, False  # v3.74：線上翻成功時會看這兩個

    def _resolve_endpoint(self, cfg):
        return "online", "", "", "google"

    def _online_with_terms(self, cfg, text, src, dst, service):
        self.srcs.append(src)
        return "（譯文）"


def section_translate_actual():
    print("[翻譯照實際語言]")
    t = _RecTr(AppConfig(source_language="en", target_language="zh-TW", translator_provider="free_builtin"))
    t.translate("会議の資料を送ります", "ja")
    check("設英文、聽到日文 → 用日文當來源去翻", t.srcs == ["ja"], t.srcs)
    t.srcs.clear()
    t.translate("We will ship it next week.", "en")
    check("英文照常用英文", t.srcs == ["en"], t.srcs)
    t2 = _RecTr(AppConfig(source_language="zh", target_language="zh-CN", translator_provider="free_builtin"))
    out = t2.translate(TRAD, "zh")
    check("講中文、目標簡中 → 不送翻譯，轉簡體", out == SIMP and not t2.srcs, (out, t2.srcs))


def section_hint():
    print("[不符時的提示（不打擾）]")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app import ui_overlay as uo
    from app.pipeline import SubtitleItem

    QApplication.instance() or QApplication(sys.argv)
    fn = getattr(uo.OverlayBridge, "_check_lang_mismatch", None)
    check("有 _check_lang_mismatch", fn is not None)
    if fn is None:
        return
    calls = []
    b = SimpleNamespace(_cfg=AppConfig(source_language="en", target_language="zh-TW"), _lang_hint="", _lang_hint_run=("", 0),
                        _lang_hint_dismissed=set(), state_changed=SimpleNamespace(emit=lambda: None),
                        setQuickSourceLang=lambda lang: calls.append(lang))

    def feed(lang, uid=[0]):
        uid[0] += 1
        fn(b, SubtitleItem(utterance_id=uid[0], timestamp="", language=lang, original="x", translation="x", is_final=True))
        return b._lang_hint

    check("聽到一句中文不提示", feed("zh") == "")
    check("連續兩句中文 → 提示", feed("zh") == "zh")
    b.langHintText = uo.OverlayBridge.langHintText.fget(b)
    check("提示文字", b.langHintText == "偵測到的語言（中文）跟設定的來源（英文）不同", b.langHintText)
    check("按鈕文字", uo.OverlayBridge.langHintAction.fget(b) == "來源改成中文", uo.OverlayBridge.langHintAction.fget(b))
    uo.OverlayBridge.acceptLangHint(b)
    check("一鍵改來源", calls == ["zh"] and b._lang_hint == "", (calls, b._lang_hint))
    b._cfg.source_language = "en"
    feed("ja")
    feed("ja")
    uo.OverlayBridge.dismissLangHint(b)
    feed("ja")
    feed("ja")
    check("按過「不用了」這次不再提同一種", b._lang_hint == "", b._lang_hint)
    b._cfg.source_language = "auto"
    b._lang_hint_dismissed.clear()
    feed("zh")
    feed("zh")
    check("來源是自動偵測不提示", b._lang_hint == "")
    b._cfg.source_language = "en"
    b._cfg.audio_mode = "two_way"
    feed("zh")
    feed("zh")
    check("雙向對話不提示（我講中文是正常的）", b._lang_hint == "")
    qml = (ROOT / "app" / "qml" / "SubtitleOverlay.qml").read_text(encoding="utf-8")
    check("QML 有提示列與兩個按鈕", all(x in qml for x in ('objectName: "langHintBar"', "bridge.acceptLangHint()", "bridge.dismissLangHint()")))


def main():
    section_zh_script()
    section_convert()
    section_same_chinese()
    section_translate()
    section_pipeline()
    section_transcripts()
    section_rules()
    section_translate_actual()
    section_hint()
    print("ALL_ZH_ORIGINAL_TW_PASSED" if ok else "SOME_ZH_ORIGINAL_TW_FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
