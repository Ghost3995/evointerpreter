"""v3.44 測試：會議小幫手（被點名或被問問題時那句亮起來提示；「剛剛講了什麼」看最近 5 分鐘中文重點
（只用已設好的 LLM，沒有就不提供；雲端每場先問，U9）；快速回話框（打中文→英文，可複製或念給對方）。
點名用的名字：Teams 偵測到的本人顯示名稱＋設定裡可加英文名／暱稱。）

全部在鎖著的螢幕也能跑（測試先以鎖螢幕能跑的模擬為首要考量）：
A 判斷邏輯（L6，從需求寫）：叫到名字、叫了之後問問題、別人的問句、Teams 名稱的各種寫法、只叫姓不算、一般英文字不算。
B 真的管線（L4）：假的辨識與翻譯、真的 TranslationPipeline，定稿那句帶著提示；設定關掉就沒有（U1）；我自己說的話不看；
  新的一場會議重新算；快速回話用反向翻譯、翻成對方剛剛講的語言。
C 真視窗（L3，forceLayout）：兩種模式的字幕卡都有琥珀色邊框＋標籤，其他卡沒有；英文介面的標籤；
  工具列按鈕兩種模式都有、預設不顯示、勾了才出現、按了開視窗（U36、U30）；系統匣、快捷鍵、設定視窗存得進去。
D 「剛剛講了什麼」：沒字幕／沒有 LLM 會說明；本機 LLM 直接整理；雲端每場先問、不同意不送、再按會再問、新會議再問（U9）；
  整理在背景跑，畫面不卡；只送最近 5 分鐘。
E 快速回話：背景翻譯、可複製（ClipboardRecorder）、英文才能念、沒打字不翻。
舊版（3.43）沒有這些：A 就失敗。
"""
from __future__ import annotations

import copy
import gc
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtCore import QMetaObject  # noqa: E402
from PySide6.QtGui import QAction  # noqa: E402
from PySide6.QtQml import QQmlProperty  # noqa: E402
from PySide6.QtQuick import QQuickItem  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import hotkeys as hk  # noqa: E402
from app import i18n, two_way  # noqa: E402
from app.pipeline import SubtitleItem  # noqa: E402

try:
    from app import meeting_helper as mh
except ImportError:  # 3.43 以前沒有會議小幫手
    mh = None

_tmp = tempfile.TemporaryDirectory()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(_tmp.name), Path(_tmp.name) / "config.json"  # 不碰真的設定檔

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def has_cjk(s: str) -> bool:
    return bool(re.search(r"[㐀-鿿]", s or ""))


def pump(sec):
    app = QApplication.instance()
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_until(pred, sec=3.0):
    end = time.time() + sec
    while time.time() < end:
        QApplication.instance().processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- A 判斷邏輯
def section_logic():
    print("[A] 被點名／被問問題的判斷")
    check("有會議小幫手（app/meeting_helper.py）", mh is not None, "3.43 以前沒有")
    if mh is None:
        return
    teams = mh.name_variants("Chen, Mei-Ling", "Vivian, 小陳")
    clock = Clock()
    d = mh.CallOutDetector(clock)
    cases = [
        ("Mei-Ling, can you share the deck?", "s1", "ask", "叫名字＋問問題 →「問你」"),
        ("I think Meiling already sent it.", "s2", "name", "Meiling 連在一起寫也算叫到（只叫到、不是問）"),
        ("Let's ask mei ling about the schedule.", "s2", "name", "Mei Ling 分開寫、小寫也算"),
        ("Vivian 你那邊可以嗎？", "s3", "ask", "設定裡加的英文名＋中文問句"),
        ("小陳，下週可以出貨嗎", "s3", "ask", "設定裡加的暱稱＋「嗎」結尾沒問號也算問句"),
        ("The Ningbo factory is ready.", "s4", "", "Ningbo 不是 Ning（整個字比對）"),
        ("Mr. Chen from the other team will join.", "s4", "", "只叫姓不算（台灣會議裡姓陳的人太多）"),
        ("What do you think about the price?", "s4", "", "沒叫名字的問句：預設不標（別人的問句選項預設關）"),
    ]
    for text, spk, want, why in cases:
        got = d.check(spk, text, teams)
        check(f"{why}：「{text}」→ {want or '不標'}", got == want, got)
    clock.t += 5
    check("同一個人剛叫過我（5 秒內）接著問問題 →「問你」", d.check("s2", "Can you confirm by Friday?", teams) == "ask")
    check("另一個人的問句不會因為別人叫過我就算「問你」", d.check("s9", "Can you confirm by Friday?", teams) == "")
    clock.t += mh.ASK_WINDOW_S + 1
    check(f"叫過我 {int(mh.ASK_WINDOW_S)} 秒以後的問句不再算「問你」", d.check("s2", "Any other questions?", teams) == "")
    check("「別人的問句也標出來」打開 → 沒叫名字的問句標「提問」", d.check("s4", "Any other questions?", teams, True) == "question")
    check("打開了也不會把不是問句的標起來", d.check("s4", "We will ship next week.", teams, True) == "")
    d.reset()
    check("新的一場會議（reset）之前叫過的不算", d.check("s2", "Can you confirm?", teams) == "")
    check("沒有任何名字可以比對 → 什麼都不標", mh.CallOutDetector(clock).check("s1", "Mei-Ling, can you share?", []) == "")

    names = {
        "Chen, Mei-Ling": {("mei", "ling", "chen"), ("mei", "ling")},
        "Mei-Ling Chen (Contoso)": {("mei", "ling", "chen"), ("mei", "ling")},
        "陳美玲 Mei-Ling": {("陳美玲",), ("美玲",), ("mei", "ling")},
        "Mei-Ling Chen (陳美玲)": {("mei", "ling", "chen"), ("mei", "ling"), ("陳美玲",), ("美玲",)},
    }
    for raw, want in names.items():
        got = set(mh.name_variants(raw))
        check(f"Teams 名稱「{raw}」→ 全名與名字（不含單獨的姓、括號裡的公司）", got == want, got)
    check("Teams 名稱是一般英文字（Will Chen）：不單獨用 Will，只認全名", set(mh.name_variants("Will Chen")) == {("will", "chen")},
          mh.name_variants("Will Chen"))
    check("設定裡自己填的名字照填的用（一般字也算，使用者決定）", ("will",) in mh.name_variants("", "Will"))
    check("名字用逗號、頓號、分號分開都可以", len(mh.name_variants("", "Amy、小王；Bob,Tom")) == 4, mh.name_variants("", "Amy、小王；Bob,Tom"))
    check("中文名字：講到三個字的全名或兩個字的名字都算", mh.mentions("美玲你看一下", mh.name_variants("陳美玲"))
          and mh.mentions("請陳美玲報告", mh.name_variants("陳美玲")))
    for q, want in (("可以嗎", True), ("你覺得呢？", True), ("Is it ready?", True), ("That's it.", False), ("他問了嗎？」", True), ("嗎啡很貴", False)):
        check(f"問句判斷「{q}」→ {want}", mh.is_question(q) == want)

    rl = mh.RecentLines(clock)
    for i in range(5):
        rl.add(f"line {i}")
        clock.t += 100
    check("「剛剛講了什麼」只看最近 5 分鐘", rl.lines() == ["line 2", "line 3", "line 4"], rl.lines())
    for i in range(mh.RECAP_MAX_LINES + 30):
        rl.add(f"x{i}")
    check(f"講得很密也最多 {mh.RECAP_MAX_LINES} 句（本機模型的提示長度）", len(rl.lines()) == mh.RECAP_MAX_LINES)
    p = mh.recap_prompt(["10:00 A: hi (嗨)"], True)
    check("重點提示：繁體中文、3–6 條、只寫逐字稿裡有的、「• 」開頭", all(k in p for k in ("繁體中文", "3 到 6", "只寫逐字稿裡有的", "• ")))
    check("英文介面時用介面語言寫重點", "in English" in mh.recap_prompt(["x"], False, "English"))
    out = mh.tidy_recap("<think>hmm</think>以下是重點：\n1. 決定下週出貨\n- 小陳負責報價\n\n• 有人在等 Vivian 回答")
    check("整理模型回覆：去掉思考與開場白，每條「• 」開頭，內容不丟", out == "• 決定下週出貨\n• 小陳負責報價\n• 有人在等 Vivian 回答", out)
    check("快速回話：空白不翻", mh.reply_ready("  \n") is None and mh.reply_ready(" 好 ") == "好")


# ---------------------------------------------------------------- B 真的管線
class FakeTranslator:
    def __init__(self, tag="T"):
        self.tag = tag
        self.calls = []
        self.cfgs = []

    def translate(self, text, detected_lang="auto", is_interim=False):
        self.calls.append((text, detected_lang))
        return f"<{self.tag}:{text}>"

    def update_config(self, cfg):
        self.cfgs.append(cfg)

    def cfg_target_language(self):
        return "zh-TW"

    def current_backend_label(self):
        return "fake"


def run_pipeline(sentences, self_name="Chen, Mei-Ling", **cfg_kw):
    """sentences：[(channel, utt_id, 原文, 語言)]，每句直接定稿。回傳 {utt_id: alert}、管線。"""
    from app import pipeline as pl
    from app.vad_asr import SegmentedEvent

    app = QApplication.instance()
    kw = dict(translator_provider="auto_best", progressive_commit=False, smart_preview=False, translate_interim=False,
              target_language="zh-TW", source_language="en", capture_chat_speaker_names=True)
    kw.update(cfg_kw)
    pipe = pl.TranslationPipeline(cfg_mod.AppConfig(**kw))
    pipe._translator = FakeTranslator()
    # v3.73：雙向對話「我」的句子走反向翻譯器；不換掉就用真的引擎（智慧自動：AI 離線翻譯／線上），顯示卡被占著或沒網路時
    # 一句要好幾秒，後面對方那句等不到 3 秒就算沒標（3.72 檢查報告：時好時壞）。這裡只測提示，不測翻譯。
    pipe._reverse_translator = FakeTranslator("R")
    pipe._reverse_peer_lang = pipe._peer_lang_seen
    pipe._uia_monitor.get_self_name = lambda: self_name
    cur = {"text": "", "lang": "en"}
    pipe._asr.transcribe = lambda audio, is_final=False, language=None, voiced_s=-1.0, **k: (cur["text"], cur["lang"])
    pipe._resolve_speaker = lambda ev, text, commit=True: ("spk_1", "A", "#fff")
    got = {}
    pipe.subtitle_ready.connect(lambda it: got.__setitem__(it.utterance_id, it.alert) if it.is_final else None)
    pipe._stop_event.clear()
    t = threading.Thread(target=pipe._final_translator_worker, daemon=True)
    t.start()
    try:
        for channel, uid, text, lang in sentences:
            cur["text"], cur["lang"] = text, lang
            pipe._handle_event(channel, SegmentedEvent(uid, np.zeros(1600, np.float32), True, 0.0, 1.0), False, False)
            wait_until(lambda u=uid: u in got, 3)
        app.processEvents()
    finally:
        pipe._stop_event.set()
        t.join(timeout=3)
    return got, pipe


def section_pipeline():
    print("[B] 真的管線：定稿那句帶著提示")
    if mh is None:
        check("管線有會議小幫手", False)
        return
    QApplication.instance() or QApplication(sys.argv)
    got, pipe = run_pipeline([("peer", 1, "Mei-Ling, can you share the deck?", "en"),
                              ("peer", 2, "We will ship next week.", "en"),
                              ("peer", 3, "Is everyone okay with that?", "en")])
    check("Teams 本人名稱叫到我＋問問題 → 那句帶「ask」", got.get(1) == "ask", got)
    check("沒叫到我的句子不帶提示", got.get(2) == "", got)
    check("同一位講者剛叫過我接著問 →「ask」", got.get(3) == "ask", got)
    got, _ = run_pipeline([("peer", 1, "Mei-Ling, can you share the deck?", "en")], helper_callout=False)
    check("設定關掉「被點名提示」→ 完全不標（U1）", got.get(1) == "", got)
    got, _ = run_pipeline([("peer", 1, "Vivian, can you share the deck?", "en")], self_name="", helper_my_names="Vivian")
    check("Teams 沒抓到本人名稱時，設定裡的英文名也能用", got.get(1) == "ask", got)
    got, _ = run_pipeline([("peer", 1, "Mei-Ling, can you share the deck?", "en")], capture_chat_speaker_names=False)
    check("關掉「抓聊天軟體講者名稱」→ 不讀 Teams 本人名稱（沒有名字就不標）", got.get(1) == "", got)
    me = two_way.ME_UTT_OFFSET
    got, _ = run_pipeline([("me", me + 1, "Mei-Ling here, can you hear me?", "en"),
                           ("peer", 2, "Mei-Ling, are you there?", "en")], audio_mode="two_way")
    check("雙向對話：我自己說的話（麥克風）不看；對方叫我照樣標", got.get(me + 1) == "" and got.get(2) == "ask", got)
    src = Path(ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    start = src[src.index("    def _do_start"):]
    start = start[:start.index("\n    def ", 10)]
    check("每次開始監聽（新的一場會議）把點名紀錄清掉", "self._callout.reset()" in start)

    # 快速回話用反向翻譯（我的語言 → 對方的語言）
    _got, pipe = run_pipeline([("peer", 1, "こんにちは", "ja")], source_language="auto")
    check("來源自動偵測：記住對方剛剛講的語言（日文）", pipe._peer_lang_seen == "ja", pipe._peer_lang_seen)
    fake = FakeTranslator("R")
    pipe._reverse_translator, pipe._reverse_peer_lang = fake, "ja"
    out, lang = pipe.translate_reply("我們下週出貨")
    check("快速回話 → 翻成對方的語言（日文），用反向翻譯器、來源是我的語言", out == "<R:我們下週出貨>" and lang == "ja" and fake.calls[-1][1] == "zh-TW",
          (out, lang, fake.calls))
    _got, pipe = run_pipeline([], source_language="en")
    pipe._reverse_translator = FakeTranslator("R")
    check("來源英文 → 快速回話翻成英文", pipe.translate_reply("好的")[1] == "en")


# ---------------------------------------------------------------- C 真視窗
def _cards(win):
    lv = win.findChild(QQuickItem, "subtitleList")
    QMetaObject.invokeMethod(lv, "forceLayout")
    QApplication.instance().processEvents()
    out = {}
    for it in lv.property("contentItem").childItems():
        uid = it.property("utteranceId")
        if uid is not None and it.property("visible"):
            out[int(uid)] = it
    return out


def _alert_chip(card):
    stack = [card]
    while stack:
        it = stack.pop()
        if it.objectName() == "cardAlert":
            return it
        stack.extend(it.childItems())
    return None


def _visible(item):
    while item is not None:
        if not item.property("visible"):
            return False
        item = item.parentItem()
    return True


def section_window():
    print("[C] 真視窗：字幕卡、工具列、系統匣、設定")
    if mh is None:
        check("視窗有會議小幫手", False)
        return
    from app.ui_overlay import SettingsDialog, create_overlay_engine

    app = QApplication.instance() or QApplication(sys.argv)
    engine = bridge = win = None
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.subtitle_mode = False
        cfg.max_visible_lines = 4
        cfg.subtitle_max_visible_lines = 3
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        win.show()
        pump(0.5)
        items = [SubtitleItem(1, "10:00:00", "en", "We will ship next week.", "我們下週出貨。", True, speaker_id="a", speaker_name="A"),
                 SubtitleItem(2, "10:00:01", "en", "Mei-Ling, can you share the deck?", "美玲，你可以分享簡報嗎？", True, speaker_id="b", speaker_name="B",
                              alert="ask"),
                 SubtitleItem(3, "10:00:02", "en", "Mei-Ling is here.", "美玲在這裡。", True, speaker_id="c", speaker_name="C", alert="name")]
        for it in items:
            bridge.on_subtitle_update(it)
        for mode in ("一般模式", "電影模式"):
            if mode == "電影模式":
                bridge.toggleSubtitleMode()
                pump(0.6)
            for it in items:
                bridge.on_subtitle_update(it)
            pump(0.3)
            cards = _cards(win)
            check(f"{mode}：三張卡都在", set(cards) >= {1, 2, 3}, sorted(cards))
            if not {1, 2, 3} <= set(cards):
                continue
            chips = {u: _alert_chip(c) for u, c in cards.items()}
            check(f"{mode}：叫到我、問我的卡有標籤，沒叫到的沒有",
                  chips[2] is not None and _visible(chips[2]) and _visible(chips[3]) and not _visible(chips[1]))
            texts = {u: chips[u].childItems()[0].property("text") for u in (2, 3)}
            check(f"{mode}：標籤寫「❓ 問你」「🔔 叫到你」", texts == {2: "❓ 問你", 3: "🔔 叫到你"}, texts)
            alert_col = win.property("cAlert")
            def pen(card, what):
                return QQmlProperty(card, "border." + what).read()

            check(f"{mode}：提示卡是琥珀色粗邊框，其他卡不是",
                  pen(cards[2], "color") == alert_col and pen(cards[2], "width") == 2 and pen(cards[1], "color") != alert_col,
                  (pen(cards[2], "color"), pen(cards[2], "width"), pen(cards[1], "color")))
            check(f"{mode}：標籤字跟底色對比夠（深字琥珀底）", _ratio(win.property("cAlertText"), alert_col) >= 4.5,
                  _ratio(win.property("cAlertText"), alert_col))
            chip_w = chips[2].property("width")
            check(f"{mode}：標籤完整在卡片裡", 0 < chip_w <= cards[2].property("width"), chip_w)
        bridge.toggleSubtitleMode()
        pump(0.5)

        old_lang = bridge._cfg.ui_language
        bridge.setUiLanguage("en")
        pump(0.4)
        cards = _cards(win)
        if 2 in cards and _alert_chip(cards[2]) is not None:
            t = _alert_chip(cards[2]).childItems()[0].property("text")
            check("英文介面：標籤沒有中文（❓ Asked you）", t == "❓ Asked you", t)
        bridge.setUiLanguage(old_lang)
        pump(0.3)

        # 合併卡：取最重要的提示
        from app.ui_overlay import SubtitleListModel
        parts = [SubtitleItem(10, "", "en", "Okay.", "好。", True, alert=""),
                 SubtitleItem(11, "", "en", "Mei-Ling?", "美玲？", True, alert="ask")]
        check("兩句合成一張卡：留下「問你」", SubtitleListModel._compose(parts).alert == "ask")

        # 工具列按鈕（U36：兩種模式都有；預設不顯示；U30 有圖示）
        def apply(**changes):
            new = copy.deepcopy(bridge._cfg)
            for k, v in changes.items():
                setattr(new, k, v)
            bridge._apply_new_config(new)
            pump(0.3)

        names = {"normal": ("recapBtn", "quickReplyBtn"), "cinema": ("cinemaTbRecap", "cinemaTbQuickReply")}
        btns = {k: [win.findChild(QQuickItem, n) for n in v] for k, v in names.items()}
        check("兩種模式的工具列都有 🗒 和 💬 按鈕", all(b is not None for v in btns.values() for b in v), btns)
        check("預設不顯示（沒動過的人工具列跟以前一樣）", not any(_visible(b) for b in btns["normal"]))
        apply(tb_show_recap=True, tb_show_quick_reply=True)
        check("一般模式勾了 → 兩個按鈕出現", all(_visible(b) for b in btns["normal"]))
        sd = SettingsDialog(bridge._cfg)
        for f_n, f_c, icon in (("tb_show_recap", "sub_tb_show_recap", "🗒"), ("tb_show_quick_reply", "sub_tb_show_quick_reply", "💬")):
            check(f"設定的兩種模式清單都有 {icon} 且圖示相同（U30、U36）",
                  f_n in sd._tb_checks and f_c in sd._sub_tb_checks and sd._tb_checks[f_n].text().startswith(icon)
                  and sd._sub_tb_checks[f_c].text().startswith(icon),
                  (sd._tb_checks.get(f_n) and sd._tb_checks[f_n].text(), sd._sub_tb_checks.get(f_c) and sd._sub_tb_checks[f_c].text()))
        check("設定帶出被點名提示的目前值", sd.chk_helper_callout.isChecked() and sd.txt_helper_names.text() == "" and not sd.chk_helper_questions.isChecked())
        sd.chk_helper_callout.setChecked(False)
        check("關掉點名提示 → 名字和問句兩欄變灰", not sd.txt_helper_names.isEnabled() and not sd.chk_helper_questions.isEnabled())
        sd.chk_helper_callout.setChecked(True)
        sd.txt_helper_names.setText(" Vivian, 小陳 ")
        sd.chk_helper_questions.setChecked(True)
        out = sd.build_updated_config()
        check("按確定 → 三個設定存得進去", (out.helper_callout, out.helper_my_names, out.helper_all_questions) == (True, "Vivian, 小陳", True),
              (out.helper_callout, out.helper_my_names, out.helper_all_questions))
        sd.deleteLater()

        # 按鈕 → 視窗（不阻塞：開著的時候字幕照常更新）
        bridge.set_reply_translator(lambda text: (f"[{text}]", "en"))
        QMetaObject.invokeMethod(btns["normal"][1], "clicked")
        pump(0.3)
        rd = bridge._reply_dlg
        check("按 💬 → 快速回話視窗開啟（一般視窗，不是 exec）", rd is not None and rd.isVisible() and not rd.isModal())
        bridge.on_subtitle_update(SubtitleItem(20, "10:00:05", "en", "Still running.", "照常更新。", True))
        pump(0.2)
        check("視窗開著時字幕照常更新", 20 in _cards(win))
        bridge._recent_lines.clear()
        QMetaObject.invokeMethod(btns["normal"][0], "clicked")
        pump(0.3)
        rc = bridge._recap_dlg
        check("按 🗒 → 「剛剛講了什麼」視窗開啟、沒有字幕時說明要先開始監聽",
              rc is not None and rc.isVisible() and not rc.isModal() and "5" in rc.lbl_status.text(), rc and rc.lbl_status.text())
        rc.close()
        rd.close()
        bridge.toggleSubtitleMode()
        pump(0.5)
        win.setProperty("cinFade", 1.0)  # 滑鼠在視窗上時電影模式工具列才顯示（U5）；鎖著的螢幕沒有滑鼠事件，直接設
        pump(0.2)
        check("電影模式預設也不顯示", not any(_visible(b) for b in btns["cinema"]))
        apply(sub_tb_show_recap=True, sub_tb_show_quick_reply=True)
        win.setProperty("cinFade", 1.0)
        pump(0.2)
        check("電影模式勾了 → 兩個按鈕出現", all(_visible(b) for b in btns["cinema"]))
        QMetaObject.invokeMethod(btns["cinema"][1], "clicked")
        pump(0.2)
        check("電影模式按 💬 一樣開快速回話", bridge._reply_dlg.isVisible())
        bridge._reply_dlg.close()
        bridge.toggleSubtitleMode()
        pump(0.4)

        a_rc, a_rp = bridge.findChild(QAction, "trayRecap"), bridge.findChild(QAction, "trayQuickReply")
        check("系統匣選單有這兩項", a_rc is not None and a_rp is not None)
        check("兩項都能設快捷鍵", {"recap", "quick_reply"} <= set(bridge._tray_hk_actions) and {"recap", "quick_reply"} <= set(hk.ACTION_LABELS))
        hk_src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
        check("快捷鍵動作接到同樣的視窗", '"recap": self.openRecap' in hk_src and '"quick_reply": self.openQuickReply' in hk_src)

        # 每次開始監聽：最近 5 分鐘清空、雲端重新問
        bridge._recent_lines.add("x")
        bridge._recap_cloud_ok = True
        bridge.set_running_state(False)
        bridge.set_running_state(True)
        check("新的一場會議：「剛剛講了什麼」只看這一場、雲端重新問（U9）", bridge._recent_lines.lines() == [] and bridge._recap_cloud_ok is None)
        bridge.on_subtitle_update(SubtitleItem(30, "10:00:09", "en", "Price is final.", "價格定案。", True, speaker_name="A"))
        bridge.on_subtitle_update(SubtitleItem(31, "10:00:10", "en", "Price is", "", False, speaker_name="A"))
        lines = bridge._recent_lines.lines()
        check("每句定稿都記進最近 5 分鐘（還在講的不記）", len(lines) == 1 and "Price is final." in lines[0] and "價格定案" in lines[0], lines)
    finally:
        if bridge is not None:
            for d in (getattr(bridge, "_recap_dlg", None), getattr(bridge, "_reply_dlg", None)):
                if d is not None:
                    d.close()
            bridge.cleanup()
        if win is not None:
            win.hide()
        win = None
        pump(0.2)
        engine = None  # noqa: F841
        if bridge is not None:
            bridge.deleteLater()
            app.processEvents()
        bridge = None
        gc.collect()


def _ratio(a, b):
    def lum(c):
        def f(v):
            v /= 255.0
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        return 0.2126 * f(c.red()) + 0.7152 * f(c.green()) + 0.0722 * f(c.blue())

    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


# ---------------------------------------------------------------- D 剛剛講了什麼
def section_recap():
    print("[D] 「剛剛講了什麼」：只用已設好的 LLM；雲端每場先問（U9）；背景整理")
    if mh is None:
        check("有「剛剛講了什麼」", False)
        return
    from app import helper_dialogs as hd
    from app import meeting_summary as ms

    QApplication.instance() or QApplication(sys.argv)
    local = ms.SummaryEndpoint("http://127.0.0.1:1234/v1", "", "qwen2.5-7b", "LM Studio：qwen2.5-7b", False)
    cloud = ms.SummaryEndpoint("https://api.example.com/v1", "k", "gpt", "OpenAI：gpt", True)
    state = {"ep": local, "cloud_ok": None, "asks": 0, "answer": False, "prompts": [], "lines": ["10:00 A: We ship Friday (我們週五出貨)"]}

    def resolve():
        if state["ep"] is None:
            raise ms.SummaryUnavailable("none")
        return state["ep"]

    def ask(parent, ep, n):
        state["asks"] += 1
        return state["answer"]

    def request(ep, prompt, stop):
        state["prompts"].append(prompt)
        t0 = time.time()
        while time.time() - t0 < 0.4:  # 模型想一下（畫面不能卡）
            if stop():
                raise ms.SummaryCancelled()
            time.sleep(0.02)
        return "以下是重點：\n- 週五出貨"

    def set_ok(v):
        state["cloud_ok"] = bool(v) if v else None

    dlg = hd.RecapDialog(lambda: state["lines"], resolve, lambda: state["cloud_ok"], set_ok, ask, lambda: True, lambda: "繁體中文",
                         request=request)
    dlg.show()
    t0 = time.time()
    dlg.refresh()
    took = time.time() - t0
    check("按下去馬上回來（找模型、整理都在背景）", took < 0.15, f"{took:.3f}s")
    check("整理中按鈕暫時不能再按", dlg.busy and not dlg.btn_refresh.isEnabled())
    wait_until(lambda: not dlg.busy, 4)
    check("本機 LLM：直接整理，不用問（資料不離開電腦）", state["asks"] == 0 and dlg.txt.toPlainText() == "• 週五出貨", dlg.txt.toPlainText())
    check("送給模型的是最近幾分鐘的逐字稿＋繁體中文重點指示", state["prompts"] and "我們週五出貨" in state["prompts"][-1] and "繁體中文" in state["prompts"][-1])
    check("狀態列寫出用了哪個模型、幾句", "LM Studio" in dlg.lbl_status.text() and "1" in dlg.lbl_status.text(), dlg.lbl_status.text())

    state["ep"], state["answer"] = cloud, False
    n_req = len(state["prompts"])
    dlg.refresh()
    wait_until(lambda: not dlg.busy, 4)
    check("雲端：先問；不同意就不送出任何內容", state["asks"] == 1 and len(state["prompts"]) == n_req, (state["asks"], len(state["prompts"])))
    check("不同意時說明、可以再選一次", "重新整理" in dlg.lbl_status.text(), dlg.lbl_status.text())
    state["answer"] = True
    dlg.refresh()
    wait_until(lambda: not dlg.busy, 4)
    check("再按一次會再問（取消不會鎖住功能）；同意了才送", state["asks"] == 2 and len(state["prompts"]) == n_req + 1, (state["asks"], len(state["prompts"])))
    dlg.refresh()
    wait_until(lambda: not dlg.busy, 4)
    check("同一場會議同意過就不再問", state["asks"] == 2 and len(state["prompts"]) == n_req + 2)
    state["cloud_ok"] = None  # 新的一場會議（bridge 在開始監聽時清掉）
    dlg.refresh()
    wait_until(lambda: not dlg.busy, 4)
    check("新的一場會議再問一次", state["asks"] == 3)

    state["ep"] = None
    dlg.refresh()
    wait_until(lambda: not dlg.busy, 4)
    check("沒有設好的 LLM → 說明怎麼設定，不提供（不自己找雲端）", "LM Studio" in dlg.lbl_status.text() and "API" in dlg.lbl_status.text(), dlg.lbl_status.text())
    state["lines"] = []
    dlg.refresh()
    check("還沒有字幕 → 說明，不送任何東西", "開始監聽" in dlg.lbl_status.text() and not dlg.busy)

    state["ep"], state["lines"] = local, ["x"]
    n_req = len(state["prompts"])
    dlg.refresh()
    pump(0.1)
    dlg.close()
    pump(0.6)
    check("整理中關掉視窗 → 請求停掉（不在背景一直跑）", dlg._cancel and len(state["prompts"]) == n_req + 1)
    en = i18n.t_en("整理最近 5 分鐘（12 句）中…（LM Studio：qwen）")
    check("英文介面：執行時組出來的狀態文字沒有中文", not has_cjk(i18n.t_en(hd.cloud_confirm_text(cloud, 7))) and not has_cjk(i18n.t_en(hd.NO_LLM_TEXT))
          and "Summarizing" in en, (en, i18n.t_en(hd.cloud_confirm_text(cloud, 7))[:80]))
    dlg.deleteLater()


# ---------------------------------------------------------------- E 快速回話
def section_reply():
    print("[E] 快速回話：打中文 → 對方的語言，可複製或念給對方")
    if mh is None:
        check("有快速回話", False)
        return
    from app import helper_dialogs as hd
    from tests.locked_sim import ClipboardRecorder

    QApplication.instance() or QApplication(sys.argv)
    calls, spoken = [], []
    lang = {"v": "en"}

    def translate(text):
        calls.append(text)
        time.sleep(0.3)
        return f"(EN) {text}", lang["v"]

    dlg = hd.QuickReplyDialog(translate, lambda t: spoken.append(t) or True, lambda lg: lg.startswith("en"), lambda lg: {"en": "英文", "ja": "日文"}.get(lg, lg))
    dlg.show()
    pump(0.1)
    check("一開始沒有譯文：複製、念都不能按", not dlg.btn_copy.isEnabled() and not dlg.btn_speak.isEnabled())
    dlg.inp.setPlainText("   ")
    dlg.translate_now()
    check("沒打字 → 不翻、提示先打字", calls == [] and dlg.lbl_status.text() == "先打要說的話", dlg.lbl_status.text())
    dlg.inp.setPlainText("我們下週出貨")
    t0 = time.time()
    dlg.translate_now()
    took = time.time() - t0
    check("按翻譯馬上回來（在背景翻）", took < 0.1 and dlg.busy, f"{took:.3f}s")
    wait_until(lambda: not dlg.busy, 3)
    check("譯文出現、寫出翻成哪個語言", dlg.out.toPlainText() == "(EN) 我們下週出貨" and "英文" in dlg.lbl_status.text(), (dlg.out.toPlainText(), dlg.lbl_status.text()))
    with ClipboardRecorder() as rec:
        dlg.copy()
    check("📋 複製 → 只有譯文進剪貼簿（貼上和送出是使用者自己做）", rec.texts == ["(EN) 我們下週出貨"], rec.texts)
    dlg.out.setPlainText("We will ship next week, thanks.")
    with ClipboardRecorder() as rec:
        dlg.copy()
    check("自己改過的譯文照改過的複製", rec.texts == ["We will ship next week, thanks."], rec.texts)
    check("英文譯文可以念", dlg.btn_speak.isEnabled())
    dlg.speak()
    check("🔊 念給對方 → 念的是目前框裡的英文", spoken == ["We will ship next week, thanks."], spoken)
    lang["v"] = "ja"
    dlg.translate_now()
    wait_until(lambda: not dlg.busy, 3)
    check("譯文不是英文（日文）→ 不能念、說明只會念英文", not dlg.btn_speak.isEnabled() and "英文" in dlg.btn_speak.toolTip(), dlg.btn_speak.toolTip())
    src = (ROOT / "app" / "helper_dialogs.py").read_text(encoding="utf-8")
    check("快速回話只翻譯：程式裡沒有送按鍵、送訊息", not re.search(r"SendInput|keybd_event|PostMessage|SendMessage|\.exec\(", src))
    dlg.close()
    dlg.deleteLater()


def main():
    QApplication.instance() or QApplication(sys.argv)
    for section in (section_logic, section_pipeline, section_window, section_recap, section_reply):
        try:
            section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    print("ALL_V344_PASSED" if OK else "V344_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
