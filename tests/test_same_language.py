"""v3.9.0 C：中文同語言不重翻。

執行：.\\.venv\\Scripts\\python.exe tests\\test_same_language.py
- 講中文（來源 zh 或自動偵測到 zh）、目標繁中：不送任何翻譯引擎（離線／線上／LLM），回傳原文。
  過去 Whisper 只回報 "zh"，離線包當成簡中 → 繞英文「翻回」繁中，意思跑掉（例「來自拍」→「這是一場拍攝」）。
- 目標簡中：仍交給翻譯引擎做繁轉簡；離線包 zh→zh 視為同語種直接回傳，不繞英文。
- 英文講者、雙向對話「我」講中文翻成英文：照常翻譯。
- 逐字稿視窗與 .srt／.ass 匯出不重複。字幕卡 v3.23 起照「同時顯示原文與譯文對照」設定顯示兩行（tests\test_guide_and_original_323.py）。
- v3.9.0：簡體原文（雲端 STT／Whisper 沒照繁體提示）→ 逐字轉繁體顯示、保留「台」；英文句被 Whisper 誤標 zh → 照常翻譯；
  zh_script 遇到表情符號／CJK 擴充 B 等非 BMP 字不再截斷後文。
- 若本機已下載 zt_en＋en_zt 離線包：示範舊路線確實會改寫原句（僅記錄，不影響結果）。
"""
import gc
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

import app.config as cfg_mod  # noqa: E402

tmp = tempfile.mkdtemp()
cfg_mod.USER_DATA_DIR = Path(tmp)
cfg_mod.CONFIG_PATH = Path(tmp) / "config.json"

from app import subtitle_export  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.offline_nmt import OfflineNmtManager  # noqa: E402
from app.pipeline import SubtitleItem  # noqa: E402
from app import zh_script  # noqa: E402
from app.translator import LiveTranslator, is_same_chinese  # noqa: E402

try:
    from app.translator import looks_chinese  # noqa: E402  v3.9.0
except ImportError:  # 舊版沒有此函式：以「一律當中文」代替，讓對應檢查失敗而非整支測試崩潰
    def looks_chinese(text):
        return True

ZH = "我們等一下來自拍一張，大家靠過來一點"


class FakeOffline:
    def __init__(self):
        self.calls = []

    def can_translate(self, *a, **k):
        return True

    class _NoHymt:
        @staticmethod
        def ready():
            return False

    hymt = _NoHymt()

    def hymt_usable(self, *a, **k):
        return False

    def translate(self, text, src, dst, **_kw):
        self.calls.append((src, dst))
        return f"OFFLINE[{src}->{dst}]:{text}", "離線 NMT (test)"


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


def make_tr(provider, src, dst, off=None):
    cfg = AppConfig()
    cfg.translator_provider = provider
    cfg.source_language, cfg.target_language = src, dst
    tr = LiveTranslator(cfg, offline_mgr=off or FakeOffline())
    online = []
    tr._translate_online = lambda *a, **k: online.append(a) or "ONLINE"
    return tr, online


def main() -> int:
    ok = True
    print("[rule]")
    ok &= check("auto + Whisper zh + target zh-TW -> same", is_same_chinese("auto", "zh", "zh-TW"))
    ok &= check("source zh + target zh-TW -> same", is_same_chinese("zh", "en", "zh-TW"))
    ok &= check("auto + en -> translate", not is_same_chinese("auto", "en", "zh-TW"))
    ok &= check("target zh-CN -> still goes to engine (trad->simp)", not is_same_chinese("auto", "zh", "zh-CN"))
    ok &= check("target en -> translate", not is_same_chinese("zh", "zh", "en"))
    ok &= check("Japanese speaker -> translate", not is_same_chinese("auto", "ja", "zh-TW"))

    print("[translator, target zh-TW]")
    for provider in ("offline_nmt", "google_web", "auto_best", "lm_studio"):
        off = FakeOffline()
        tr, online = make_tr(provider, "auto", "zh-TW", off)
        out = tr.translate(ZH, detected_lang="zh")
        ok &= check(f"{provider}: returns the original", out == ZH, out)
        ok &= check(f"{provider}: no engine called", not off.calls and not online, (off.calls, online))
        out = tr.translate(ZH[:8], detected_lang="zh", is_interim=True)
        ok &= check(f"{provider}: interim also passes through", out == ZH[:8], out)
    off = FakeOffline()
    tr, _ = make_tr("offline_nmt", "auto", "zh-TW", off)
    out = tr.translate("Let's take a selfie", detected_lang="en")
    ok &= check("English speaker still translated", off.calls == [("en", "zh-TW")] and out.startswith("OFFLINE"), (off.calls, out))

    print("[v3.9.0 #2: Simplified source text, target zh-TW]")
    off = FakeOffline()
    tr, online = make_tr("offline_nmt", "auto", "zh-TW", off)
    out = tr.translate("我们等一下来自拍一张，台灣的同事们靠过来", detected_lang="zh")
    ok &= check("Simplified STT text is shown in Traditional", out == "我們等一下來自拍一張，台灣的同事們靠過來", out)
    ok &= check("... still without calling any engine", not off.calls and not online, (off.calls, online))
    out = tr.translate("台北的软件", detected_lang="zh", is_interim=True)
    ok &= check("interim converted too, Taiwan '台' kept (not 臺)", out == "台北的軟件", out)
    ok &= check("already-Traditional text unchanged", tr.translate(ZH, detected_lang="zh") == ZH)
    tw = "主管批准了，我有感冒症狀，茶几旁的岩石上有隻狐狸，苟且偷生，佣金照付"
    out = tr.translate(tw, detected_lang="zh")
    ok &= check("Taiwan Traditional words not rewritten (批准/症狀/茶几/岩石/狐狸/苟且/佣金)", out == tw, out)
    out = tr.translate("我们有感冒症状，在岩石旁看到狐狸", detected_lang="zh")
    ok &= check("Simplified -> Traditional keeps 症/岩/狸", out == "我們有感冒症狀，在岩石旁看到狐狸", out)
    out = tr.translate("3, 2, 1", detected_lang="zh")
    ok &= check("digits/punctuation only labelled zh -> shown as is, no engine", out == "3, 2, 1" and not off.calls, (out, off.calls))

    print("[v3.9.0 #3: English text mislabelled zh in auto mode]")
    ok &= check("looks_chinese: English sentence -> no", not looks_chinese("Let's take a selfie"))
    ok &= check("looks_chinese: code-switched Chinese -> yes", looks_chinese("這個 project 的 deadline 是 Friday"))
    try:
        same_en = is_same_chinese("auto", "zh", "zh-TW", "Let's take a selfie")
    except TypeError:  # 舊版不收 text 參數
        same_en = True
    ok &= check("is_same_chinese(text=English) -> translate", not same_en)
    off = FakeOffline()
    tr, online = make_tr("offline_nmt", "auto", "zh-TW", off)
    out = tr.translate("Let's take a selfie", detected_lang="zh")
    ok &= check("English labelled zh is translated (source en)", off.calls == [("en", "zh-TW")] and out.startswith("OFFLINE"), (off.calls, out))
    off = FakeOffline()
    tr, online = make_tr("offline_nmt", "auto", "zh-TW", off)
    mixed = "這個 project 的 deadline 是 Friday"
    out = tr.translate(mixed, detected_lang="zh")
    ok &= check("code-switched Chinese still passes through", out == mixed and not off.calls, (out, off.calls))

    print("[v3.9.0 #10: zh_script with non-BMP characters]")
    s_in = "测试😀𠀀后面還有字"
    out = zh_script.to_traditional(s_in)
    ok &= check("to_traditional keeps text after emoji / ext-B", out.endswith("面還有字") and out.startswith("測試😀𠀀"), out)
    out = zh_script.to_simplified("測試😀𠀀還有字")
    ok &= check("to_simplified keeps text after emoji / ext-B", out == "测试😀𠀀还有字", out)

    print("[translator, target zh-CN]")
    off = FakeOffline()
    tr, _ = make_tr("offline_nmt", "auto", "zh-CN", off)
    out = tr.translate(ZH, detected_lang="zh")
    # v3.20.1：使用者的規則「聽到的就是目標語言 → 不翻譯，只轉成選的字體」（以前送引擎繁轉簡）
    ok &= check("zh-CN target: Chinese is not re-translated, only converted to Simplified",
                not off.calls and out == zh_script.to_simplified(ZH), (off.calls, out))
    real = OfflineNmtManager()
    out, lbl = real.translate(ZH, "zh", "zh-CN")
    ok &= check("real offline manager: zh->zh-CN is same-script passthrough (no English detour)", out == ZH and lbl == "原文同語種", (out, lbl))

    print("[two-way: me speaking Chinese -> English]")
    off = FakeOffline()
    tr, _ = make_tr("offline_nmt", "zh", "en", off)
    tr.translate(ZH, detected_lang="zh")
    ok &= check("reverse direction still translated", off.calls == [("zh", "en")], off.calls)

    if real.is_installed("zt_en") and real.is_installed("en_zt"):
        t0 = time.monotonic()
        old_route, lbl = real.translate(ZH, "zh-TW", "en")
        old_route, lbl2 = real.translate(old_route, "en", "zh-TW")
        print(f"  info  old zh->en->zt route rewrote the sentence: {ZH!r} -> {old_route!r} ({time.monotonic() - t0:.1f}s)")

    print("[export / transcript]")
    same = subtitle_export.SubtitleEntry(start=1.0, end=2.0, original=ZH, translation=ZH, speaker="A", language="zh")
    diff = subtitle_export.SubtitleEntry(start=3.0, end=4.0, original="Hello", translation="哈囉", speaker="B", language="en")
    srt = subtitle_export.to_srt([same, diff], mode="bilingual", include_speaker=False)
    ok &= check(".srt bilingual: same-language line written once", srt.count(ZH) == 1, srt)
    ok &= check(".srt bilingual: other lines keep both", "Hello" in srt and "哈囉" in srt, srt)
    ass = subtitle_export.to_ass([same, diff], mode="bilingual", include_speaker=False)
    ok &= check(".ass bilingual: same-language line written once", ass.count(ZH) == 1)

    from PySide6.QtCore import QMetaObject
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
    from PySide6.QtWidgets import QApplication

    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication(sys.argv)
    from app.ui_overlay import TranscriptDrawer, create_overlay_engine

    cfg = AppConfig()
    cfg.close_action = "exit"
    drawer = TranscriptDrawer(cfg)
    item_same = SubtitleItem(utterance_id=1, timestamp="10:00:00", language="zh", original=ZH, translation=ZH, is_final=True)
    item_diff = SubtitleItem(utterance_id=2, timestamp="10:00:05", language="en", original="Hello", translation="哈囉", is_final=True)
    drawer.append_entry(item_same)
    drawer.append_entry(item_diff)
    txt = drawer._editor.toPlainText()
    ok &= check("transcript drawer: same-language entry listed once, no arrow", txt.count(ZH) == 1 and "→ 哈囉" in txt and f"→ {ZH}" not in txt, txt)
    drawer.close()

    print("[subtitle card]")
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def visible_texts():
        out = []

        def walk(it):
            for c in it.childItems():
                if not c.isVisible():
                    continue
                if c.metaObject().className().startswith("QQuickText"):
                    # v3.14：即時卡的譯文是 StyledText（白字＋橘字），比對前去掉標籤
                    raw = re.sub(r"<[^>]+>", "", str(c.property("text") or ""))
                    out.append(raw.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">"))
                walk(c)

        def force_layout(it):  # 螢幕鎖定時視窗不重繪、ListView 不排版：強制排一次
            for c in it.childItems():
                if "ListView" in c.metaObject().className():
                    QMetaObject.invokeMethod(c, "forceLayout")
                force_layout(c)

        force_layout(win.contentItem())
        app.processEvents()
        walk(win.contentItem())
        return out

    try:
        pump(0.8)
        bridge.on_subtitle_update(item_same)
        bridge.on_subtitle_update(item_diff)
        pump(0.6)
        texts = visible_texts()
        # v3.23 鐵則 U1：勾了「同時顯示原文與譯文對照」（預設開）同語言卡也顯示兩行；使用者關掉才只剩一行
        ok &= check("show original on: same-language card shows original + translation", sum(t == ZH for t in texts) == 2, [t for t in texts if ZH[:4] in t])
        ok &= check("other card still shows original + translation", "Hello" in texts and "哈囉" in texts, [t for t in texts if t in ("Hello", "哈囉")])
        live = SubtitleItem(utterance_id=3, timestamp="10:00:09", language="zh", original="大家好", translation="大家好", is_final=False)
        bridge.on_subtitle_update(live)
        pump(0.4)
        texts = visible_texts()
        ok &= check("live same-language card: original line + live translation (with ⋯)", texts.count("大家好") == 1 and "大家好 ⋯" in texts, [t for t in texts if "大家好" in t])
        bridge.toggleShowOriginal()
        pump(0.3)
        texts = visible_texts()
        ok &= check("show original off: same-language card shows it once", sum(t == ZH for t in texts) == 1, [t for t in texts if ZH[:4] in t])
        bridge.toggleShowOriginal()
        pump(0.2)
        win.grabWindow().save(str(ROOT / "tests" / "_artifacts" / "same_language_card.png"))
    finally:
        # 與 verify_v310 相同的釋放順序（CLAUDE.md：Qt/D3D11 Cleanup Order）；少了 cleanup()／放掉視窗參考時
        # 偶爾在行程結束時崩潰（0xC0000409，run_all 連跑時重現）
        bridge.cleanup()
        win.hide()
        win = None
        pump(0.2)
        del engine
        bridge.deleteLater()
        app.processEvents()
        del bridge
        drawer.deleteLater()
        app.processEvents()
        del drawer
        gc.collect()
    app = None  # 等同 verify_v310 的 del app（pump 閉包也用到 app，所以用 None）
    gc.collect()

    print("ALL_SAME_LANGUAGE_CHECKS_PASSED" if ok else "SOME_SAME_LANGUAGE_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
