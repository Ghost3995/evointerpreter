"""v3.24：成語／英文片語校正（鐵則 U25）＋修正（中文被聽成英文、简体「复」沒轉繁體、英文句沒翻）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_324.py   （不需要模型）
"""
import os as _os_sim
_SIM_INPUT = _os_sim.environ.get("TLT_SIM_INPUT") == "1"  # 使用者在用電腦或螢幕鎖著：不送真的按鍵、不搶前景
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def section_zh():
    print("A. 中文成語校正")
    from app import phrase_fix as pf

    cases = [
        ("有特殊的要求,那我們的制度就蕩然無效", "有特殊的要求,那我們的制度就蕩然無存"),  # 回報的原句（繁體）
        ("我们的制度就荡然无效了", "我们的制度就荡然无存了"),  # 簡體照簡體改
        ("他做事一向雷利風行", "他做事一向雷厲風行"),
        ("我們要為雨綢繆，先準備好備案", "我們要未雨綢繆，先準備好備案"),
        ("這個方案可以說是一舉兩德", "這個方案可以說是一舉兩得"),
    ]
    for src, want in cases:
        got = pf.correct(src, "zh")
        check(f"{src} → {want}", got == want, got)
    keep = [
        "這個設定是無效的，請重新選擇",
        "本性難以改變，所以要慢慢來",
        "音樂時原文行出現詞彙表縮寫",
        "他自以為理由很充分",
        "我們用盡心思才完成這個專案",
        "今天的會議先討論新產品的上市時間",
        "這支影片主要在講醫生怎麼看待這件事情",
        "如果預算不夠的話我們可能要延後一季",
        "蕩然無存",  # 已經是正確的成語
    ]
    for s in keep:
        check(f"正常句子不改：{s}", pf.correct(s, "zh") == s, pf.correct(s, "zh"))
    check("日文、韓文不改", pf.correct("雷利風行です", "ja") == "雷利風行です")
    t0 = time.perf_counter()
    for _ in range(200):
        pf.correct("有特殊的要求，那我們的制度就蕩然無效，大家要雷利風行地處理這件事情", "zh")
    ms = (time.perf_counter() - t0) / 200 * 1000
    check(f"每句不到 1 毫秒（{ms:.2f} ms）", ms < 1.0, ms)


def section_en():
    print("B. 英文片語校正")
    from app import phrase_fix as pf

    cases = [
        ("For all intensive purposes, the build is done.", "For all intents and purposes, the build is done."),
        ("We need to nip it in the butt before launch.", "We need to nip it in the bud before launch."),
        ("This is a case and point.", "This is a case in point."),
        ("Let's get on the same paige about the roadmap.", "Let's get on the same page about the roadmap."),  # 一個詞發音相近
        ("We should touch bass next week.", "We should touch base next week."),
    ]
    for src, want in cases:
        got = pf.correct(src, "en")
        check(f"{src} → {want}", got == want, got)
    keep = ["The bass player will touch the strings.", "We are on the same team.", "Please keep the page open.",
            "It goes without saying that the demo works.", "The buttons are on the left."]
    for s in keep:
        check(f"正常英文不改：{s}", pf.correct(s, "en") == s, pf.correct(s, "en"))


def section_pipeline():
    print("C. 管線：設定開關、使用者修正優先（鐵則 U25）")
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication

    from app import learning as L
    from app import pipeline as pl
    from app.config import AppConfig
    from app.vad_asr import SegmentedEvent

    QApplication.instance() or QApplication([])
    mem = L.LearnedMemory(Path(tempfile.mkdtemp()) / "learned.json")
    L._shared = mem

    def run(cfg, heard):
        pipe = pl.TranslationPipeline(cfg)
        pipe._asr.transcribe = lambda audio, is_final=False, language=None, voiced_s=-1.0: (heard, "zh")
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
        finals = [g.original for g in got if g.is_final]
        return finals[-1] if finals else None

    base = dict(translator_provider="offline_nmt", target_language="zh-TW", source_language="zh")
    heard = "那我們的制度就蕩然無效。"
    check("預設開：字幕顯示正確成語", run(AppConfig(**base), heard) == "那我們的制度就蕩然無存。")
    check("使用者關掉就不改", run(AppConfig(phrase_autocorrect=False, **base), heard) == heard)
    mem.learn([L.Change("asr_fixes", "蕩然無存", "蕩然無效")])  # 使用者自己教過：這裡就是要「無效」
    check("使用者「修正這句」教過的改法優先", run(AppConfig(**base), heard) == heard)
    L._shared = L.LearnedMemory(Path(tempfile.mkdtemp()) / "learned.json")
    src = (ROOT / "app/pipeline.py").read_text(encoding="utf-8")
    check("校正在使用者修正之前套用", src.index("phrase_fix.correct(") < src.index("learning.shared().apply_asr("))


class _Seg:
    def __init__(self, text):
        self.text, self.no_speech_prob, self.avg_logprob = text, 0.0, -0.3


class _Info:
    def __init__(self, lang, probs=()):
        self.language, self.all_language_probs = lang, list(probs)


class _FakeModel:
    """language=None/en 回 first（第一次的結果），language=zh 回 zh_text；detect_language 回 zh 機率。"""

    def __init__(self, first, zh_text, lang="en", probs=(), detect_zh=0.0):
        self.first, self.zh_text, self.lang, self.probs, self.detect_zh, self.calls = first, zh_text, lang, probs, detect_zh, []

    def transcribe(self, audio, **kw):
        self.calls.append(kw.get("language"))
        if kw.get("language") == "zh":
            return [_Seg(self.zh_text)], _Info("zh")
        return [_Seg(self.first)], _Info(self.lang if kw.get("language") is None else kw["language"], self.probs)

    def detect_language(self, audio):
        self.calls.append("detect")
        return ("zh" if self.detect_zh > 0.5 else "en"), max(self.detect_zh, 1 - self.detect_zh), [("zh", self.detect_zh), ("en", 1 - self.detect_zh)]


def section_flip():
    print("D. 中文被聽成英文（看中文影片冒出 \"CCU is the best for you...\"）")
    from app import config as cfg_mod
    from app import vad_asr

    audio = np.zeros(16000 * 3, np.float32)

    def asr(model, src):
        cfg = cfg_mod.AppConfig()
        cfg.source_language, cfg.asr_provider, cfg.glossary = src, "local_whisper", {}
        a = vad_asr.WhisperASR(cfg, lambda *_: None)
        a._ensure_model = lambda: model
        return a

    mixed = "CCU is the best for you. First of all, I hope you'll be healthy. Actually, it's Mr. 8月31日, 黃國昌陪著邱承遠 去拜會"
    zh = "8月31日黃國昌陪著邱承遠去拜會，隔天邱議員就說他拿到了"
    for src in ("auto", "en"):
        m = _FakeModel(mixed, zh, lang="zh")
        text, lang = asr(m, src).transcribe(audio, True, voiced_s=2.5)
        check(f"[來源 {src}] 中英夾雜 → 用中文再聽一次、採用乾淨的中文", text == zh and lang == "zh" and "zh" in m.calls, (text, lang, m.calls))
    real = "我們先看這個 dashboard, I think the numbers look good for this quarter. 然後再討論"
    m2 = _FakeModel(real, real, lang="zh")
    text, _ = asr(m2, "auto").transcribe(audio, True, voiced_s=2.5)
    check("中文模式也寫出那句英文 → 保留原結果", text == real, text)
    m = _FakeModel("This kind of thing with a doctor talking about this kind of stuff.", "這種事情要聽醫生怎麼說", lang="en",
                   probs=[("en", 0.55), ("zh", 0.41)])
    text, lang = asr(m, "auto").transcribe(audio, True, voiced_s=2.5)
    check("自動偵測猜英文、中文機率也高 → 中文再聽", text == "這種事情要聽醫生怎麼說" and lang == "zh", (text, lang))
    m = _FakeModel("We will ship the firmware next Thursday.", "我們下週四出韌體", lang="en", probs=[("en", 0.97), ("zh", 0.01)])
    text, _ = asr(m, "auto").transcribe(audio, True, voiced_s=2.5)
    check("真的英文（中文機率很低）不重聽", text == "We will ship the firmware next Thursday." and m.calls == [None], (text, m.calls))
    # 來源設英文：最近幾句都是中文，這句卻只有英文 → 問 Whisper 這段聽起來是什麼語言
    m = _FakeModel("Our system is destroyed, then we will be destroyed.", "我們的制度如果被破壞就蕩然無存了", lang="en", detect_zh=0.99)
    a = asr(m, "en")
    a._recent_zh.extend([True, True])
    text, lang = a.transcribe(audio, True, voiced_s=2.5)
    check("[來源 en] 最近是中文、這句被翻成英文 → 救回中文", text == "我們的制度如果被破壞就蕩然無存了" and lang == "zh", (text, lang, m.calls))
    m = _FakeModel("Our system is destroyed.", "我們的系統壞了", lang="en", detect_zh=0.001)
    a = asr(m, "en")
    a._recent_zh.extend([True, True])
    text, _ = a.transcribe(audio, True, voiced_s=2.5)
    check("[來源 en] 最近是中文、這句真的是英文 → 保留英文", text == "Our system is destroyed.", (text, m.calls))
    m = _FakeModel("Our system is destroyed.", "我們的系統壞了", lang="en", detect_zh=0.99)
    a = asr(m, "en")
    text, _ = a.transcribe(audio, True, voiced_s=2.5)
    check("[來源 en] 純英文會議（最近沒有中文）不多做語言偵測", "detect" not in m.calls and text == "Our system is destroyed.", m.calls)
    m = _FakeModel(mixed, zh, lang="ja")
    text, _ = asr(m, "ja").transcribe(audio, True, voiced_s=2.5)
    check("日文來源不套用", text == mixed and m.calls == ["ja"], (text, m.calls))


def section_script():
    print("E. 簡體字「复」等在 Big5 裡的字也轉繁體；夾整句英文的句子要翻譯")
    from app.translator import is_same_chinese
    from app.zh_script import to_traditional_tw

    check("今天复活一下子 → 復活", to_traditional_tw("次年都死掉,今天复活一下子") == "次年都死掉,今天復活一下子",
          to_traditional_tw("次年都死掉,今天复活一下子"))
    for s in ("台灣的症狀很準", "批准這個岩石樣本", "茶几上的東西"):
        check(f"台灣繁體不被改：{s}", to_traditional_tw(s) == s, to_traditional_tw(s))
    mixed = "CCU is the best for you. First of all, I hope you'll be healthy. Actually, it's Mr. 8月31日, 黃國昌陪著邱承遠去拜會"
    check("夾一整句英文 → 不當成中文（要翻譯）", not is_same_chinese("auto", "zh", "zh-TW", mixed))
    check("中英夾雜的單字（這個 project 的 deadline）仍算中文", is_same_chinese("auto", "zh", "zh-TW", "這個 project 的 deadline 是 Friday"))


def section_empty_hint():
    print("F. 空白提示：電影模式跟工具列一起隱藏／出現；一般模式字幕清空後不跳回「監聽中」（鐵則 U26）")
    import gc
    import os

    os.environ.setdefault("QSG_RENDER_LOOP", "basic")
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QCursor, QGuiApplication
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtWidgets import QApplication

    import app.config as cfg_mod
    from app.pipeline import SubtitleItem
    from app.ui_overlay import create_overlay_engine

    app = QApplication.instance() or QApplication([])
    tmp = Path(tempfile.mkdtemp(prefix="tlt_v324_"))
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = tmp, tmp / "config.json"

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    for cinema in (True, False):
        cfg = cfg_mod.AppConfig(subtitle_mode=cinema, subtitle_auto_clear=True, subtitle_auto_clear_s=2.0, display_pace_dwell=False)
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        name = "cinemaEmptyHint" if cinema else "normalEmptyHint"
        label = "電影模式" if cinema else "一般模式"

        def pointer(inside, win=win, bridge=bridge):
            if not inside and not _SIM_INPUT:  # 真的滑鼠也移開（QML 的 HoverHandler 看真游標）；有人在用電腦不動游標（v3.73）
                g = QGuiApplication.primaryScreen().availableGeometry()
                far = QPoint(g.right() - 2, g.bottom() - 2) if win.x() < g.center().x() else QPoint(g.left() + 2, g.bottom() - 2)
                QCursor.setPos(far)
            bridge._pointer_inside = inside
            bridge.pointerInsideChanged.emit()
            pump(1.0)

        try:
            bridge.set_ready_state(True)
            win.show()
            pump(0.8)
            hint = win.findChild(QQuickItem, name)
            if hint is None:
                check(f"[{label}] 找到空白提示", False)
                continue
            if cinema:
                pointer(True)
                check("[電影模式] 滑鼠在視窗上：顯示「已就緒」提示", hint.isVisible())
                pointer(False)
                check("[電影模式] 滑鼠離開（工具列隱藏）：提示也一起隱藏", not hint.isVisible())
                pointer(True)
                check("[電影模式] 滑鼠移回來：提示跟工具列一起出現（擺視窗的參考）", hint.isVisible())
            else:
                check("[一般模式] 還沒開始：顯示提示", hint.isVisible())
            bridge.set_running_state(True)
            bridge.state_changed.emit()
            pump(0.3)
            check(f"[{label}] 剛開始、還沒有字幕：顯示「監聽中」", hint.isVisible())
            bridge.on_subtitle_update(SubtitleItem(1, "10:00:00", "en", "Hello everyone", "大家好", True))
            pump(0.4)
            check(f"[{label}] 有字幕：提示不顯示", not hint.isVisible())
            if cinema:
                pointer(False)
                pump(1.6)
                check("[電影模式] 2 秒沒有下一句 → 字幕藏起來", bridge._model.visible_count() == 0, bridge._model.visible_count())
                check("[電影模式] 字幕消失、滑鼠不在：保持空白，不跳出「監聽中」", not hint.isVisible())
                pointer(True)
                check("[電影模式] 滑鼠移回來才顯示提示", hint.isVisible())
                bridge.on_subtitle_update(SubtitleItem(2, "10:00:09", "en", "Next one", "", False))
                pump(0.3)
                check("[電影模式] 下一句出來：提示收起、字幕照常顯示", not hint.isVisible() and bridge._model.visible_count() == 1)
            else:
                bridge._model.hide_visible()
                pump(0.3)
                check("[一般模式] 字幕清空後保持空白，不跳回「監聽中」", not hint.isVisible())
                bridge.set_running_state(False)
                bridge.state_changed.emit()
                pump(0.3)
                check("[一般模式] 停止後顯示「已就緒」提示", hint.isVisible())
        finally:
            bridge.cleanup()
            win.hide()
            win = None
            pump(0.2)
            engine = None
            bridge.deleteLater()
            app.processEvents()
            bridge = None
            gc.collect()


def section_after_clear():
    print("G. 字幕自動消失＝只藏字幕，監聽照常；消失後的第一句不漏、不被舊句擋住（鐵則 U22）")
    from app.pipeline import SubtitleItem
    from app.ui_overlay import SubtitleListModel

    class Clock:
        t = 1000.0

        def __call__(self):
            return self.t

    def it(uid, orig, tr="", final=True, spk="spk_1"):
        return SubtitleItem(uid, "", "en", orig, tr, final, speaker_id=spk, speaker_name="", speaker_color="#fff")

    def shown(m):  # 畫面上看得到的卡
        return [m.data(m.index(r, 0), m.OriginalRole) for r in range(m.rowCount())
                if not m.data(m.index(r, 0), m.HiddenRole)]

    if not hasattr(SubtitleListModel, "hide_visible"):
        check("自動消失是「藏起來」而不是把字幕拿掉", False, "沒有 hide_visible")
        return
    for lines in (1, 2):
        clk = Clock()
        m = SubtitleListModel(lines, clock=clk)
        m.set_pacing(True, True)
        m.upsert(it(1, "We will ship the firmware next Thursday.", "", True))  # 定稿原文先到，譯文還沒好
        clk.t += 6.5
        m.hide_visible()  # 6 秒沒有下一句 → 消失
        check(f"[{lines} 句] 消失後畫面看不到字幕", shown(m) == [] and m.visible_count() == 0, shown(m))
        check(f"[{lines} 句] 只是藏起來：卡片還在模型裡（不是刪掉）", m.rowCount() == 1, m.rowCount())
        m.upsert(it(1, "We will ship the firmware next Thursday.", "我們下週四出韌體。", True))  # 譯文晚到
        check(f"[{lines} 句] 舊句的晚到譯文照樣收進去，但不會再跳出來", shown(m) == []
              and m.data(m.index(0, 0), m.TranslationRole) == "我們下週四出韌體。", shown(m))
        clk.t += 0.2
        m.upsert(it(2, "Okay", "", False))  # 停頓後第一句開始講
        check(f"[{lines} 句] 停頓後第一句馬上顯示、自己一張卡（沒併進舊句、沒排隊）", shown(m) == ["Okay"], shown(m))
        clk.t += 0.6
        m.upsert(it(2, "Okay, next topic.", "好，下一個議題。", True))
        check(f"[{lines} 句] 第一句定稿照常顯示", shown(m) == ["Okay, next topic."], shown(m))
        clk.t += 0.3
        m.upsert(it(1, "We will ship the firmware next Thursday.", "我們下週四出貨。", True))  # 舊句被擠掉後才又更新
        check(f"[{lines} 句] 舊句被擠出畫面後再更新也不會插回來擋住", shown(m) == ["Okay, next topic."], shown(m))
    # 同一句還在講（中間停很久沒有新字）：藏起來後講出新的字 → 重新顯示，不會整句消失
    clk = Clock()
    m = SubtitleListModel(2, clock=clk)
    m.set_pacing(True, True)
    m.upsert(it(20, "The reason we", "", False))
    clk.t += 6.5
    m.hide_visible()
    m.upsert(it(20, "The reason we", "", False))  # 一樣的字（沒講新的）
    check("同一句沒有新字：保持隱藏", shown(m) == [], shown(m))
    m.upsert(it(20, "The reason we delayed the launch", "", False))
    check("同一句講出新的字：重新顯示（不漏）", shown(m) == ["The reason we delayed the launch"], shown(m))
    # 消失那一刻剛好有一句排隊等著上畫面（一句模式、上一句還在最短停留）→ 不能丟
    clk = Clock()
    m = SubtitleListModel(1, clock=clk)
    m.set_pacing(True, False)
    m.upsert(it(10, "That is a very long sentence that needs some time to read on the screen.", "這是一句很長、需要時間讀的句子。", True))
    clk.t += 0.1
    m.upsert(it(11, "Right", "", False, spk="spk_2"))  # 還沒有譯文 → 排隊
    check("新句子在排隊（上一句還沒讀完）", m._deferred is not None and shown(m)[0].startswith("That is"), shown(m))
    m.hide_visible()
    check("消失時排隊中的那句放上畫面，不會不見", shown(m) == ["Right"], shown(m))

    # 監聽完全不受影響：自動消失不碰辨識／錄音／省電開關／設定，逐字稿照常
    from PySide6.QtWidgets import QApplication

    import app.config as cfg_mod
    from app.ui_overlay import OverlayBridge

    app = QApplication.instance() or QApplication([])
    tmp = Path(tempfile.mkdtemp(prefix="tlt_v324_clear_"))
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = tmp, tmp / "config.json"
    bridge = OverlayBridge(cfg_mod.AppConfig(subtitle_mode=True, subtitle_auto_clear=True, subtitle_auto_clear_s=2.0))
    fired = []
    for name in ("display_active_changed", "start_requested", "stop_requested", "config_updated"):
        sig = getattr(bridge, name, None)
        if sig is not None:
            sig.connect(lambda *a, n=name: fired.append(n))
    try:
        bridge.on_subtitle_update(SubtitleItem(1, "10:00:00", "en", "First line here", "第一句", True))
        end = time.time() + 2.6
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)
        check("2 秒沒有下一句 → 字幕藏起來", bridge._model.visible_count() == 0, bridge._model.visible_count())
        check("自動消失沒有動到監聽（辨識、省電、開始／停止、設定都沒被觸發）", fired == [], fired)
        bridge.on_subtitle_update(SubtitleItem(2, "10:00:09", "en", "Second line", "", False))
        check("下一句（還在講）馬上出現", bridge._model.visible_count() == 1, bridge._model.visible_count())
        bridge.on_subtitle_update(SubtitleItem(2, "10:00:09", "en", "Second line now final", "第二句", True))
        text = bridge._drawer._editor.toPlainText()
        check("逐字稿兩句都有", "First line here" in text and "Second line now final" in text, text[-160:])
    finally:
        bridge.cleanup()


def section_topmost():
    print("H. 置頂：Alt+Tab、切到置頂／全螢幕播放器、播放器原地切全螢幕後字幕仍在最上面；縮小後按系統匣會還原")
    import ctypes
    import gc
    import os

    os.environ.setdefault("QSG_RENDER_LOOP", "basic")
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtGui import QWindow
    from PySide6.QtWidgets import QApplication, QWidget

    import app.config as cfg_mod
    from app import topmost_guard as tg
    from app.ui_overlay import create_overlay_engine

    u = ctypes.windll.user32
    app = QApplication.instance() or QApplication([])
    tmp = Path(tempfile.mkdtemp(prefix="tlt_v324_top_"))
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = tmp, tmp / "config.json"

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def above(a, b):
        """a 在 b 上面（Z 順序從最上面往下數）"""
        h = u.GetTopWindow(0)
        while h:
            if h == a:
                return True
            if h == b:
                return False
            h = u.GetWindow(h, 2)
        return False

    cfg = cfg_mod.AppConfig(always_on_top=True, subtitle_mode=False)
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    normal = QWidget()
    other = QWidget()
    other.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    guard = getattr(bridge, "_topmost_guard", None)
    try:
        bridge.set_ready_state(True)
        pump(1.0)
        for w, dx in ((normal, -40), (other, -20)):
            w.setGeometry(win.x() + dx, win.y() + dx, 420, 260)
            w.show()
        pump(0.4)
        hw = int(win.winId())
        if guard is not None:
            # 測試用的「別的程式」視窗在同一個行程裡：換一個不跳過自己行程的守護，機制相同
            check("程式啟動時有掛上前景事件", bool(guard._hook))
            guard.stop()
            guard = tg.TopmostGuard(guard._hwnd, guard._want, QTimer.singleShot, skip_own_process=False)
            guard.start()

        def activate(w):
            if not _SIM_INPUT:  # v3.71.1：使用者在用電腦（TLT_SIM_INPUT=1）不搶前景，走下面送事件的路線
                w.raise_()
                w.activateWindow()
                u.keybd_event(0x12, 0, 0, 0)
                u.SetForegroundWindow(int(w.winId()))
                u.keybd_event(0x12, 0, 2, 0)
            pump(0.7)
            got = u.GetForegroundWindow() == int(w.winId())
            if not got and guard is not None:  # 前景鎖（測試程式不在前景）：直接送同一個事件
                guard._on_event(None, tg.EVENT_SYSTEM_FOREGROUND, int(w.winId()), 0, 0, 0, 0)
                pump(0.6)
            return got

        # 螢幕解鎖時 other.show() 已經讓它拿到前景；守護是之後才換上的，再「切到」同一個視窗不會有前景事件
        # （2026-12-06 解鎖後跑才發現：鎖定時走的是下面的送事件路線，所以一直過）。先切到一般視窗，再切過來才是真的切換。
        activate(normal)
        activate(other)
        check("Alt+Tab／點到置頂的播放器（PotPlayer 播放中全螢幕會設置頂）：字幕仍在它上面", above(hw, int(other.winId())))
        activate(normal)
        check("點回一般程式後，字幕在別的置頂視窗上面（Teams 小視窗、畫中畫）", above(hw, int(other.winId())))
        check("字幕也在一般程式上面", above(hw, int(normal.winId())))
        check("視窗仍是 WS_EX_TOPMOST", tg.is_topmost(hw))
        # 前景不換、播放器原地切成全螢幕並把自己設成置頂（PotPlayer 按 Enter）→ 視窗位置變化事件
        if guard is not None:
            activate(other)
            u.SetWindowPos(int(other.winId()), -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # 播放器自己把自己放到最上面
            check("（模擬）播放器把自己放到字幕上面", above(int(other.winId()), hw))  # 馬上看：事件要等訊息迴圈才送到
            guard.foreground = lambda: int(other.winId())
            guard._loc_hwnd = int(other.winId())
            other.setGeometry(other.x(), other.y(), 640, 400)  # 切全螢幕＝視窗大小變了
            guard._on_location(None, tg.EVENT_OBJECT_LOCATIONCHANGE, int(other.winId()), tg.OBJID_WINDOW, 0, 0, 0)
            pump(0.5)
            check("播放器原地切全螢幕後，字幕自動回到它上面（不用再 Alt+Tab）", above(hw, int(other.winId())))
            check("前景程式的視窗位置事件有掛上（只限那個程式）", bool(guard._loc_hook) or guard._loc_pid == 0, guard._loc_pid)
            guard.foreground = lambda: int(u.GetForegroundWindow() or 0)
            # 前景事件漏掉（v3.24.1，實機 PotPlayer 五次約一次）：Windows 沒送「前景換了」，守護沒在盯播放器，
            # 播放器原地切全螢幕就蓋住字幕。這裡把前景事件整個丟掉，只靠真的焦點事件與真的視窗大小變化。
            def lost_events(drop, fallback, code):
                """丟掉 drop 列的事件後真的切到 other；螢幕鎖定（沒有真的切換）時改送 fallback 這個通知。"""
                activate(normal)
                guard.stop()
                for name in drop:
                    setattr(guard, name, lambda *a: None)
                guard.start()
                if not _SIM_INPUT:
                    other.raise_()
                    other.activateWindow()
                    u.keybd_event(0x12, 0, 0, 0)
                    u.SetForegroundWindow(int(other.winId()))
                    u.keybd_event(0x12, 0, 2, 0)
                pump(0.7)
                if u.GetForegroundWindow() != int(other.winId()):
                    guard.foreground = lambda: int(other.winId())
                    if hasattr(guard, fallback):
                        getattr(guard, fallback)(*code)
                    pump(0.6)
                u.SetWindowPos(int(other.winId()), -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # 播放器把自己放到最上面
                return above(int(other.winId()), hw)  # 馬上看

            def restore_events(drop):
                guard.foreground = lambda: int(u.GetForegroundWindow() or 0)
                guard.stop()
                for name in drop:
                    delattr(guard, name)
                guard.start()

            oh = int(other.winId())
            check("（模擬）前景事件漏掉時，播放器把自己放到字幕上面", lost_events(("_on_event",), "_on_focus", (None, 0x8005, oh, 0, 0, 0, 0)))
            other.setGeometry(other.x(), other.y(), 700, 430)  # 真的改大小 → 真的視窗位置事件
            pump(0.9)
            check("前景事件漏掉時，播放器原地切全螢幕後字幕仍自動回到上面", above(hw, oh))
            restore_events(("_on_event",))
            # 實機：從已安裝的字幕視窗切到 PotPlayer，前景事件、焦點事件都沒送，只有殼層的「視窗啟用」通知
            check("（模擬）前景、焦點事件都漏掉時，播放器把自己放到字幕上面", lost_events(("_on_event", "_on_focus"), "_on_shell", (4, oh)))
            other.setGeometry(other.x(), other.y(), 760, 470)
            pump(0.9)
            check("前景、焦點事件都漏掉時（殼層通知接手），播放器原地切全螢幕後字幕仍自動回到上面", above(hw, oh))
            # 殼層的「進入全螢幕」通知：就算沒在盯那個程式的視窗變化，也把字幕放回上面
            guard._watch_location(0)
            if getattr(guard, "_order_hook", None):  # 這一項只看殼層通知：先把「順序變了」的事件拿掉
                u.UnhookWinEvent(guard._order_hook)
                guard._order_hook = None
            u.SetWindowPos(oh, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            check("（模擬）沒在盯視窗變化時，播放器又跑到字幕上面", above(oh, hw))
            guard.foreground = lambda: oh
            if hasattr(guard, "_on_shell"):
                guard._on_shell(0x35, oh)
            pump(0.6)
            check("殼層通知「進入全螢幕」時把字幕放回上面", above(hw, oh))
            restore_events(("_on_event", "_on_focus"))
            # 實機（3 輪 327 項剩 1 項）：播放器事後又把自己放到最上面，前景沒換、視窗大小也沒變、沒有任何啟用通知
            activate(other)
            pump(0.6)  # 切換後的補查都做完
            guard.foreground = lambda: oh
            u.SetWindowPos(oh, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            check("（模擬）播放器事後又把自己放到最上面", above(oh, hw))
            pump(0.7)
            check("播放器事後又把自己放到最上面（前景、大小都沒變）：字幕自動回到上面", above(hw, oh))
            guard.foreground = lambda: int(u.GetForegroundWindow() or 0)
        check("自己程式的視窗不觸發（設定、逐字稿等對話框）", not tg.should_reassert(int(normal.winId()), os.getpid()))
        check("別的程式的視窗會觸發（置頂的也算）", tg.should_reassert(int(normal.winId()), None)
              and tg.should_reassert(int(other.winId()), None))
        tray = u.FindWindowW("Shell_TrayWnd", None)
        check("工作列、Alt+Tab 切換畫面等系統畫面不觸發", (not tray or not tg.should_reassert(tray, None))
              and "XamlExplorerHostIslandWindow" in tg.SYSTEM_CLASSES and "snippingtool.exe" in tg.CAPTURE_EXES)
        # 關掉置頂：守護不動作
        bridge.toggleAlwaysOnTop()
        pump(0.3)
        n0 = guard.reasserts if guard is not None else 0
        activate(other)
        activate(normal)
        check("關掉置頂後不會被拉回上面", (guard.reasserts if guard is not None else 0) == n0 and above(int(normal.winId()), hw))
        bridge.toggleAlwaysOnTop()
        pump(0.3)
        # 縮小後按系統匣／快捷鍵 → 還原，不是藏起來
        bridge.minimizeWindow()
        pump(0.5)
        bridge._toggle_visibility()
        pump(0.6)
        check("縮小後按系統匣：視窗還原（以前整個藏起來，要再按一次）",
              win.isVisible() and win.visibility() not in (QWindow.Visibility.Minimized, QWindow.Visibility.Hidden), win.visibility())
        check("還原後仍是最上層", tg.is_topmost(int(win.winId())))
        bridge._toggle_visibility()
        pump(0.4)
        check("再按一次：藏到系統匣", not win.isVisible())
    finally:
        if guard is not None:
            guard.stop()
        bridge.cleanup()
        win.hide()
        normal.close()
        other.close()
        win = None
        pump(0.2)
        engine = None
        bridge.deleteLater()
        app.processEvents()
        bridge = None
        gc.collect()


def section_topmost_own_popup():
    print("I. 置頂補做不蓋住自己的下拉清單（#48，螢幕沒鎖跑全套測試發現）")
    import ctypes

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication, QWidget

    from app import topmost_guard as tg

    app = QApplication.instance() or QApplication([])
    u = ctypes.windll.user32

    def pump(s):
        end = time.time() + s
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def top(w):
        u.SetWindowPos(ctypes.wintypes.HWND(int(w.winId())), ctypes.wintypes.HWND(-1), 0, 0, 0, 0, 0x13)

    import ctypes.wintypes  # noqa: F401

    main_w, popup, menu, plain = QWidget(), QWidget(), QWidget(), QWidget()
    main_w.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    for w in (popup, menu):  # 跟 QML 的下拉清單一樣：沒有擁有者的獨立置頂視窗
        w.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
    try:
        main_w.setGeometry(200, 200, 500, 200)
        popup.setGeometry(240, 260, 200, 160)
        menu.setGeometry(300, 300, 160, 120)
        plain.setGeometry(260, 240, 300, 200)
        for w in (plain, main_w, popup, menu):
            w.show()
        pump(0.3)
        hm, hp, hn, hl = (int(w.winId()) for w in (main_w, popup, menu, plain))
        top(main_w), top(popup), top(menu)
        pump(0.1)
        check("前提：清單在主視窗上面、子選單在清單上面", tg.is_above(hp, hm) and tg.is_above(hn, hp))
        guard = tg.TopmostGuard(lambda: hm, lambda: True, QTimer.singleShot)
        guard.reassert()
        pump(0.1)
        check("補做置頂後清單還在主視窗上面（3.24.1 會被主視窗蓋住）", tg.is_above(hp, hm), (tg.is_above(hp, hm), tg.is_above(hm, hp)))
        check("清單和子選單的上下順序不變", tg.is_above(hn, hp))
        check("主視窗仍是置頂、有補做一次", tg.is_topmost(hm) and guard.reasserts == 1)
        check("沒置頂的自己視窗不會被改成置頂", not tg.is_topmost(hl))
        check("沒置頂的自己視窗不會被拉到主視窗上面", not tg.is_above(hl, hm))
        other = tg.TopmostGuard(lambda: hm, lambda: True, QTimer.singleShot, skip_own_process=False)
        top(popup)
        other.reassert()
        pump(0.1)
        check("別的程式的置頂視窗照舊被放到字幕下面（測試用同行程視窗代替）", tg.is_above(hm, hp))
    finally:
        for w in (menu, popup, main_w, plain):
            w.close()
        pump(0.1)


def main():
    section_zh()
    section_en()
    section_flip()
    section_script()
    section_pipeline()
    section_after_clear()
    section_empty_hint()
    section_topmost()
    section_topmost_own_popup()
    print("ALL_V324_PASSED" if OK else "V324_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
