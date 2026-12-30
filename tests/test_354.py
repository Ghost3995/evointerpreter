"""v3.54 測試：被問到時給建議回答（「❓ 問你」亮起時按一下，列出 2–3 個簡短英文回答，可複製或念給對方；
沒設定 LLM 時改用常用回話片語（可自己加）；走雲端每場先問（U9））。
答應或給內容的句子：固定一句保守的＋LLM 照會議內容寫兩句，標明是建議。

全部鎖螢幕可跑：
A 邏輯：提示詞（問題、逐字稿、不准編日期數字、對方的語言）、模型回覆解析（編號、開場白、思考過程、重複、太長）、常用片語。
B 對話框（假的 LLM 與翻譯）：保守句馬上出現、LLM 兩句加在後面、複製與念、沒有 LLM 改列片語、雲端先問／不同意不送／再按再問、
  對方不是說英文時片語在背景翻、念只限英文、刪自己加的片語、關掉就停。
C 真視窗：兩種模式「❓ 問你」標籤可以按（真的滑鼠事件，電影模式的拖曳區讓出標籤），按了開建議視窗、問題是那一句；
  熱鍵與系統匣用最近一句問你的話；新的一場會議重來；字幕卡點擊不開巢狀事件迴圈（#70）。
D 快速回話「⭐ 存成常用片語」：存進設定、不重複，之後在建議裡列出來。
E 英文介面：建議視窗沒有中文介面字。
舊版（3.53）沒有：A 就失敗。執行：.\\.venv\\Scripts\\python.exe tests\\test_354.py
"""
from __future__ import annotations

import gc
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtCore import QMetaObject, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QAction  # noqa: E402
from PySide6.QtQuick import QQuickItem  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import hotkeys as hk  # noqa: E402
from app import i18n  # noqa: E402
from app import meeting_helper as mh  # noqa: E402
from app import meeting_summary as ms  # noqa: E402
from app.pipeline import SubtitleItem  # noqa: E402

_tmp = tempfile.TemporaryDirectory()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(_tmp.name), Path(_tmp.name) / "config.json"

OK = True
HAS = hasattr(mh, "parse_suggestions")


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:400]) if not cond else ''}", flush=True)


def pump(sec):
    app = QApplication.instance()
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait(cond, sec=5.0):
    end = time.time() + sec
    while time.time() < end:
        QApplication.instance().processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def section_a():
    print("[A] 提示詞、解析、常用片語")
    if not HAS:
        check("有 meeting_helper.parse_suggestions / suggest_prompt", False)
        return
    lines = ["[10:01] Bob：We need the timeline by Friday.（我們週五前需要時程。）"]
    p = mh.suggest_prompt("Bob：Can you share the timeline?", lines, "English", True)
    check("提示詞有問題和最近的逐字稿", "Can you share the timeline?" in p and "by Friday" in p)
    check("提示詞：用對方的語言、附我的語言的意思", "in English" in p and "Traditional Chinese" in p)
    check("提示詞：不准編日期、數字、名字、承諾", "never invent" in p and "dates" in p and "promises" in p)
    check("提示詞：要兩句不同的", f"Suggest {mh.SUGGEST_LLM_COUNT} different" in p)
    raw = ("<think>let me think</think>\nHere are two replies:\n1. Sure, I'll share it after the call. || 好，我會後分享。\n"
           "2) \"Could you tell me which version you need?\" || 你需要哪個版本？\n3. A third one || 第三句\n")
    got = mh.parse_suggestions(raw)
    check("解析：去掉思考過程、開場白、編號、引號；只取兩句", got == [("Sure, I'll share it after the call.", "好，我會後分享。"),
                                                        ("Could you tell me which version you need?", "你需要哪個版本？")], got)
    got = mh.parse_suggestions("- Let me check and get back to you. || 我確認一下\n- Yes. | 好", skip=[mh.HOLD_REPLY[1]])
    check("解析：跟保守句一樣的不重複；「 | 」也能分", got == [("Yes.", "好")], got)
    check("解析：太長的不要", mh.parse_suggestions("x" * (mh.SUGGEST_MAX_CHARS + 1) + " || 長") == [])
    check("解析：沒有意思也收", mh.parse_suggestions("Sounds good to me.") == [("Sounds good to me.", "")])
    check("解析：空的回覆 → 空清單", mh.parse_suggestions("") == [] and mh.parse_suggestions(None) == [])
    ph = mh.phrase_list(["我晚點回你", "我晚點回你", "  ", mh.HOLD_REPLY[0]])
    check("常用片語：預設的在前、保守句第一句", ph[0] == (mh.HOLD_REPLY[0], mh.HOLD_REPLY[1], False) and len(ph) == len(mh.DEFAULT_PHRASES) + 1)
    check("常用片語：自己加的在後面、不重複、只有我的語言", ph[-1] == ("我晚點回你", "", True))
    lst, ok = mh.add_phrase(["a"], " 我晚點回你 ")
    check("加片語：去空白、加在後面", ok and lst == ["a", "我晚點回你"])
    check("加片語：重複的不加、預設有的不加、空的不加",
          mh.add_phrase(lst, "我晚點回你") == (lst, False) and mh.add_phrase(lst, mh.HOLD_REPLY[0])[1] is False and mh.add_phrase(lst, "  ")[1] is False)
    big = [f"p{i}" for i in range(mh.USER_PHRASES_MAX)]
    lst, ok = mh.add_phrase(big, "new")
    check(f"加片語：最多 {mh.USER_PHRASES_MAX} 句，滿了丟最舊的", ok and len(lst) == mh.USER_PHRASES_MAX and lst[0] == "p1" and lst[-1] == "new")


class Fakes:
    def __init__(self, ep=None, cloud_answer=False, lang="en", llm_out="", hang=False):
        self.ep, self.cloud_answer, self.lang, self.llm_out, self.hang = ep, cloud_answer, lang, llm_out, hang
        self.cloud = None
        self.asked = 0
        self.prompts = []
        self.copied = []
        self.spoken = []
        self.phrases = ["我晚點回你"]
        self.translated = []
        self.stop_seen = threading.Event()
        self.lines = ["[10:01] Bob：We need the timeline by Friday."]

    def resolve(self):
        if self.ep is None:
            raise ms.SummaryUnavailable("none")
        return self.ep

    def ask_cloud(self, parent, ep, n):
        self.asked += 1
        return self.cloud_answer

    def set_cloud(self, v):
        self.cloud = True if v else None

    def translate(self, text):
        self.translated.append(text)
        return f"[{self.lang}] {text}", self.lang

    def request(self, ep, prompt, stop):
        self.prompts.append(prompt)
        if self.hang:
            end = time.time() + 5
            while time.time() < end:
                if stop():
                    self.stop_seen.set()
                    raise ms.SummaryCancelled()
                time.sleep(0.02)
        return self.llm_out

    def dialog(self):
        from app.helper_dialogs import SuggestReplyDialog
        return SuggestReplyDialog(
            self.resolve, lambda: self.cloud, self.set_cloud, self.ask_cloud, lambda: list(self.lines), self.translate,
            lambda: self.lang, lambda c: {"en": "English", "ja": "Japanese"}.get(c, c), lambda: True,
            self.copied.append, lambda t: (self.spoken.append(t) or True), lambda lang: (lang or "").startswith("en"),
            lambda: list(self.phrases), lambda lst: setattr(self, "phrases", list(lst)), open_typing=lambda: None,
            request=self.request)


def _rows(d):
    return [(r["kind"], r["reply"]) for r in d.rows if r["w"].isVisibleTo(d) or not d.isVisible()]


def section_b():
    print("[B] 建議視窗（假的 LLM、翻譯）")
    if not HAS:
        check("有 SuggestReplyDialog", False)
        return
    QApplication.instance() or QApplication(sys.argv)
    local = ms.SummaryEndpoint("http://127.0.0.1:1", "", "m", "LM Studio：m", False)
    cloud = ms.SummaryEndpoint("https://api.example.invalid/v1", "k", "m", "雲端：m", True)
    out = "1. Sure, I'll send the timeline after the call. || 好，我會後寄時程。\n2. Which part of the timeline do you need? || 你需要時程的哪部分？"

    f = Fakes(ep=local, llm_out=out)
    d = f.dialog()
    d.show()
    d.ask("Bob：Can you share the timeline?（你可以分享時程嗎？）")
    check("保守的一句馬上出現（不用等模型）", d.rows and d.rows[0]["kind"] == "hold" and d.rows[0]["reply"] == mh.HOLD_REPLY[1],
          [(r["kind"], r["reply"]) for r in d.rows])
    check("問題寫在上面", "Can you share the timeline?" in d.lbl_question.text())
    wait(lambda: not d.busy)
    kinds = [r["kind"] for r in d.rows]
    check("本機 LLM：再加兩句照會議內容寫的（共三句）", kinds == ["hold", "llm", "llm"], [(r["kind"], r["reply"]) for r in d.rows])
    check("每句附我的語言的意思", d.rows[1]["gloss"] == "好，我會後寄時程。")
    check("送給模型的有問題和最近的逐字稿", f.prompts and "Can you share the timeline?" in f.prompts[0] and "by Friday" in f.prompts[0])
    check("本機不問雲端", f.asked == 0)
    check("狀態寫明是建議、要自己確認", "建議" in d.lbl_status.text() and "確認" in d.lbl_status.text(), d.lbl_status.text())
    d.copy_row(1)
    check("📋 複製那一句（只放剪貼簿，不貼上）", f.copied == ["Sure, I'll send the timeline after the call."])
    d.speak_row(0)
    check("🔊 英文可以念", f.spoken == [mh.HOLD_REPLY[1]] and d.rows[0]["speak"].isEnabled())
    d.again()
    wait(lambda: not d.busy)
    check("🔄 再想幾個：重新問一次模型", len(f.prompts) == 2 and [r["kind"] for r in d.rows] == ["hold", "llm", "llm"])
    d.close()

    f = Fakes(ep=None)
    d = f.dialog()
    d.show()
    d.ask("Bob：Any update?")
    wait(lambda: not d.busy)
    check("沒有 LLM：改列常用回話片語（預設＋自己加的）", d.mode == "phrases" and len(d.rows) == len(mh.DEFAULT_PHRASES) + 1,
          [(r["kind"], r["reply"]) for r in d.rows])
    check("沒有 LLM：狀態說怎麼開", "LM Studio" in d.lbl_status.text())
    wait(lambda: all(r["reply"] for r in d.rows))
    check("對方說英文：預設片語直接用英文，不送翻譯", d.rows[1]["reply"] == mh.DEFAULT_PHRASES[1][1] and "抱歉" not in "".join(f.translated))
    check("自己加的片語在背景翻成對方的語言", d.rows[-1]["kind"] == "user" and d.rows[-1]["reply"] == "[en] 我晚點回你", d.rows[-1]["reply"])
    d.delete_row(len(d.rows) - 1)
    check("🗑 刪掉自己加的片語", f.phrases == [])
    d.delete_row(1)
    check("預設片語不能刪", len([r for r in d.rows if r["reply"]]) == len(mh.DEFAULT_PHRASES))
    d.close()

    f = Fakes(ep=cloud, cloud_answer=False, llm_out=out)
    d = f.dialog()
    d.show()
    d.ask("Bob：Can you share the timeline?")
    wait(lambda: not d.busy)
    check("雲端：先問（U9）", f.asked == 1)
    check("不同意：什麼都不送、改列片語", f.prompts == [] and d.mode == "phrases" and "雲端" in d.lbl_status.text())
    d.again()
    wait(lambda: not d.busy)
    check("不同意不會鎖住：再按會再問", f.asked == 2 and f.prompts == [])
    f.cloud_answer = True
    d.again()
    wait(lambda: not d.busy)
    check("同意 → 送出、有兩句建議", f.asked == 3 and len(f.prompts) == 1 and [r["kind"] for r in d.rows] == ["hold", "llm", "llm"])
    d.again()
    wait(lambda: not d.busy)
    check("同一場會議同意過就不再問", f.asked == 3 and len(f.prompts) == 2)
    d.close()

    f = Fakes(ep=local, lang="ja", llm_out="承知しました。後で共有します。 || 好的，我之後分享。")
    d = f.dialog()
    d.show()
    d.ask("Sato：資料を共有できますか？")
    check("對方說日文：保守句先顯示「翻譯中」", d.rows[0]["reply"] == "" and not d.rows[0]["copy"].isEnabled())
    wait(lambda: not d.busy and d.rows[0]["reply"])
    check("保守句在背景翻成日文", d.rows[0]["reply"] == f"[ja] {mh.HOLD_REPLY[0]}", d.rows[0]["reply"])
    check("提示詞要對方的語言", f.prompts and "in Japanese" in f.prompts[0])
    check("不是英文不能念（語音只念英文）", not d.rows[0]["speak"].isEnabled() and not d.rows[-1]["speak"].isEnabled())
    d.close()

    f = Fakes(ep=local, hang=True)
    d = f.dialog()
    d.show()
    d.ask("Bob：Can you share?")
    pump(0.2)
    check("模型在背景跑：畫面不卡（對話框還在等）", d.busy)
    d.close()
    check("關掉視窗 → 背景請求停下來", f.stop_seen.wait(3))

    f = Fakes(ep=local, llm_out="")
    d = f.dialog()
    d.show()
    d.ask("Bob：Can you share?")
    wait(lambda: not d.busy)
    check("模型沒給建議 → 改列片語，保守句還在", d.mode == "phrases" and d.rows[0]["kind"] == "hold" and len(d.rows) == len(mh.DEFAULT_PHRASES) + 1)
    d.close()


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


def _find(item, name):
    stack = [item]
    while stack:
        it = stack.pop()
        if it.objectName() == name:
            return it
        stack.extend(it.childItems())
    return None


def section_c():
    print("[C] 真視窗：按「❓ 問你」、熱鍵、系統匣")
    if not HAS:
        check("有建議回答", False)
        return
    from app.ui_overlay import create_overlay_engine

    app = QApplication.instance() or QApplication(sys.argv)
    real_resolve = ms.resolve_endpoint

    def no_llm(cfg):  # 不碰這台電腦上真的 LM Studio
        raise ms.SummaryUnavailable("test")

    ms.resolve_endpoint = no_llm
    engine = bridge = win = None
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        win.show()
        pump(0.5)
        check("沒有人問之前：熱鍵開的是常用片語", True)
        bridge.openSuggestReply()
        dlg = bridge._suggest_dlg
        wait(lambda: dlg is not None and not dlg.busy)
        check("沒有人問：列常用片語、沒有問題", dlg is not None and dlg.mode == "phrases" and dlg.lbl_question.text() == "")
        dlg.close()
        items = [SubtitleItem(11, "10:00:00", "en", "We will ship next week.", "我們下週出貨。", True, speaker_id="a", speaker_name="A"),
                 SubtitleItem(12, "10:00:01", "en", "Mei-Ling, can you share the deck?", "美玲，你可以分享簡報嗎？", True,
                              speaker_id="b", speaker_name="Bob", alert="ask")]
        for it in items:
            bridge.on_subtitle_update(it)
        check("記住最近一句問你的話", bridge._last_question is not None and bridge._last_question.utterance_id == 12)
        for mode in ("一般模式", "電影模式"):
            if mode == "電影模式":
                bridge.toggleSubtitleMode()
                pump(0.6)
                for it in items:
                    bridge.on_subtitle_update(it)
            pump(0.3)
            cards = _cards(win)
            card = cards.get(12)
            area = _find(card, "cardAlertArea") if card is not None else None
            check(f"{mode}：「❓ 問你」標籤可以按", area is not None and area.property("enabled"))
            if area is None:
                continue
            bulb = _find(card, "cardAlertBulb")
            check(f"{mode}：標籤上有 💡（知道可以按）", bulb is not None and bulb.property("text") == "💡")
            dlg.hide()
            dlg.lbl_question.setText("")
            c = area.mapToScene(QPointF(area.property("width") / 2, area.property("height") / 2))
            if mode == "電影模式":
                drag = win.findChild(QQuickItem, "cinemaBodyDragArea")
                p = drag.mapFromScene(c)
                check("電影模式：拖曳區讓出標籤（不然按了會變成拖視窗）",
                      bool(win.property("isCinema")) and QMetaObject.invokeMethod is not None
                      and not _drag_contains(win, drag, p.x(), p.y()))
            pt = QPoint(int(c.x()), int(c.y()))
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt)
            pump(0.3)
            dlg = bridge._suggest_dlg
            check(f"{mode}：按了開「💡 建議回答」、問題是那一句", dlg is not None and dlg.isVisible()
                  and "can you share the deck?" in dlg.lbl_question.text() and "Bob" in dlg.lbl_question.text(),
                  dlg.lbl_question.text() if dlg else None)
            wait(lambda d=dlg: not d.busy)
            check(f"{mode}：沒有 LLM → 保守句＋常用片語", dlg.rows and dlg.rows[0]["kind"] == "hold" and dlg.mode == "phrases")
        bridge.toggleSubtitleMode()
        pump(0.4)
        dlg.close()
        bridge.openSuggestReply()
        check("熱鍵／系統匣：用最近一句問你的話", "can you share the deck?" in bridge._suggest_dlg.lbl_question.text())
        bridge._suggest_dlg.close()
        names = {a[0] for a in hk.HOTKEY_ACTIONS}
        check("有快捷鍵「建議回答」、預設不綁鍵（U12）", "suggest_reply" in names and hk.DEFAULT_HOTKEYS.get("suggest_reply", "") == "")
        src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
        check("快捷鍵接到建議回答", '"suggest_reply": self.openSuggestReply' in src)
        acts = {a.objectName() for a in bridge._tray.contextMenu().actions()} if bridge._tray else set()
        check("系統匣有「💡 建議回答」", "traySuggestReply" in acts or not bridge._tray, sorted(acts)[:5])
        bridge._suggest_cloud_ok = True
        bridge.set_running_state(False)
        bridge.set_running_state(True)
        pump(0.2)
        check("新的一場會議：雲端同意重新問、最近問題清掉（U9）", bridge._suggest_cloud_ok is None and bridge._last_question is None,
              (bridge._suggest_cloud_ok, bridge._last_question))
        me = SubtitleItem(two_wayoff(), "10:00:05", "zh", "我等一下回你", "I'll get back to you", True, speaker_id="me", alert="")
        bridge.on_subtitle_update(me)
        check("沒有提示的句子不算問題", bridge._last_question is None)
    finally:
        ms.resolve_endpoint = real_resolve
        if bridge is not None:
            if bridge._suggest_dlg is not None:
                bridge._suggest_dlg.close()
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

    # #70：字幕卡裡按的 suggestReplies 本身與它直接叫的函式都不開巢狀事件迴圈（雲端確認框只在背景找到 LLM 之後）
    py = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    bodies = {m.group(1): m.group(0) for m in re.finditer(r"\n    def (\w+)\(.*?(?=\n    (?:@|def )|\Z)", py, re.S)}
    body = bodies.get("suggestReplies", "")
    reach = [body] + [bodies[n] for n in re.findall(r"self\.(\w+)\(", body) if n in bodies]
    nested = re.compile(r"\.exec\(|\.exec_\(|QMessageBox\.\w+\(|run_off_ui\(")
    check("字幕卡點擊不開巢狀事件迴圈（#70）", body and not any(nested.search(b) for b in reach))


def two_wayoff():
    from app import two_way
    return two_way.ME_UTT_OFFSET + 5


def _drag_contains(win, drag, x, y):
    """電影模式拖曳區的 containmentMask：字上（含提示標籤）不接。"""
    return not win.glyphUnder(drag, x, y) if hasattr(win, "glyphUnder") else _qml_glyph(win, drag, x, y)


def _qml_glyph(win, drag, x, y):
    from PySide6.QtCore import Q_ARG, Q_RETURN_ARG
    ret = QMetaObject.invokeMethod(win, "glyphUnder", Qt.ConnectionType.DirectConnection, Q_RETURN_ARG("QVariant"),
                                   Q_ARG("QVariant", drag), Q_ARG("QVariant", x), Q_ARG("QVariant", y))
    return not bool(ret)


def section_d():
    print("[D] 快速回話：⭐ 存成常用片語")
    if not HAS:
        check("有存成常用片語", False)
        return
    from app.helper_dialogs import QuickReplyDialog

    QApplication.instance() or QApplication(sys.argv)
    saved = []

    def save(text):
        lst, ok = mh.add_phrase(saved, text)
        saved[:] = lst
        return ok

    d = QuickReplyDialog(lambda t: (t, "en"), None, lambda lang: True, str, save_phrase=save)
    btn = d.findChild(QPushButton, "replySavePhrase")
    check("快速回話有「⭐ 存成常用片語」", btn is not None and not btn.isHidden())
    d.inp.setPlainText("我需要跟主管確認")
    d.save_phrase()
    check("存進常用片語", saved == ["我需要跟主管確認"] and "存成" in d.lbl_status.text())
    d.save_phrase()
    check("同一句不重複存", saved == ["我需要跟主管確認"] and "已經有" in d.lbl_status.text())
    d.inp.setPlainText("  ")
    d.save_phrase()
    check("沒打字不存", saved == ["我需要跟主管確認"])
    d2 = QuickReplyDialog(lambda t: (t, "en"), None, lambda lang: True, str)
    check("沒有接存檔時不顯示按鈕", d2.findChild(QPushButton, "replySavePhrase").isHidden())
    check("設定檔有 helper_reply_phrases，預設空的", cfg_mod.AppConfig().helper_reply_phrases == [])
    c = cfg_mod.AppConfig()
    c.helper_reply_phrases = ["我需要跟主管確認"]
    c.save()
    check("存得進設定檔", cfg_mod.AppConfig.load().helper_reply_phrases == ["我需要跟主管確認"])
    d.deleteLater()
    d2.deleteLater()


def section_e():
    print("[E] 英文介面")
    if not HAS:
        check("有建議回答", False)
        return
    from app.i18n_qt import translate_widget_tree

    i18n.set_language("en")
    try:
        f = Fakes(ep=None)
        d = f.dialog()
        translate_widget_tree(d)
        d.show()
        d.ask("Bob：Any update?")
        wait(lambda: not d.busy)
        cjk = re.compile(r"[㐀-鿿]")
        bad = []
        for w in d.findChildren(QLabel) + d.findChildren(QPushButton):
            if w.property("i18n_skip"):
                continue
            t = w.text() + (w.toolTip() or "")
            if cjk.search(t):
                bad.append(t[:60])
        check("英文介面：按鈕、狀態、提示都沒有中文", not bad and cjk.search(d.windowTitle()) is None, (d.windowTitle(), bad[:5]))
        check("英文介面：片語用英文", d.rows[1]["reply"] == mh.DEFAULT_PHRASES[1][1])
        d.close()
    finally:
        i18n.set_language("zh")


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    section_e()
    print("ALL_V354_PASSED" if OK else "SOME_V354_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
