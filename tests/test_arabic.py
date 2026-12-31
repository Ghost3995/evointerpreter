"""v4.0.11 阿拉伯文：來源與目標、翻譯檢查、斷句、由右到左的排版、聽不準的提醒。

A 語言清單：設定、精靈、工具列都有；徽章、AI 離線翻譯的語言名、離線包齊全。
B 翻譯檢查：目標阿拉伯文卻回英文、目標中文卻照抄阿拉伯文 → 換別的引擎；沒說是什麼語言時從字看得出來（波斯文、烏爾都文不算）。
C 斷句：沒有標點不多等（Whisper 幾乎不寫）、逗號「،」還沒講完、問號「؟」講完了。
D 沒有人講話時冒出的片尾句（請訂閱頻道、翻譯：某某）丟掉；真的在講話的留著。
E 由右到左的判斷：Python 與 QML 同一套；其他語言的行一個字都不變。
F 畫面（真的 QML）：一般模式靠右、電影模式置中；前面加了 [講者]、用英文品牌名開頭，方向還是由右到左；反白對得上、查字典不帶看不見的記號。
G 分享視窗、字幕檔、Word。
H 小模型聽阿拉伯文時提醒一次；大模型、雲端辨識、其他語言不提。

執行：.\\.venv\\Scripts\\python.exe tests\\test_arabic.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import app.config as cfg_mod  # noqa: E402

_tmp = tempfile.mkdtemp(prefix="tlt_arabic_")
cfg_mod.USER_DATA_DIR = Path(_tmp)
cfg_mod.CONFIG_PATH = Path(_tmp) / "config.json"

from app import bidi, half_sentence, i18n, local_mt, offline_nmt, peer_view, subtitle_export as se  # noqa: E402
from app import transcript_store as ts, translator as tr, vad_asr  # noqa: E402

PASSES = 0
FAILS: list = []
AR = "سنرسل العينات إلى العميل الأسبوع المقبل."
AR_BRAND = "Microsoft Teams يعمل الآن على جميع أجهزة الفريق."
AR_Q = "هل لديكم أي أسئلة حول الخطة؟"
EN = "We will ship the samples to the customer next week."
ZH = "我們下週會把樣品寄給客戶。"
FA = "ما هفته آینده نمونه‌ها را برای مشتری می‌فرستیم و گزارش را می‌نویسیم"
UR = "ہم اگلے ہفتے گاہک کو نمونے بھیجیں گے"


def check(name: str, ok, info=None) -> None:
    global PASSES
    if ok:
        PASSES += 1
        print(f"  ok   {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL {name}: {info}"[:600])


def section_a():
    print("[A] 語言清單")
    check("A1 來源與目標都有阿拉伯文", "ar" in dict(cfg_mod.SOURCE_LANGUAGES) and "ar" in dict(cfg_mod.TARGET_LANGUAGES))
    qml = (ROOT / "app" / "qml" / "SubtitleOverlay.qml").read_text(encoding="utf-8")
    for prop, items in (("mSrcLangs", cfg_mod.SOURCE_LANGUAGES), ("mDstLangs", cfg_mod.TARGET_LANGUAGES)):
        block = qml[qml.index(f"property var {prop}"):]
        vals = re.findall(r'value: "([^"]+)"', block[:block.index("\n    ]")])
        check(f"A2 工具列 {prop} 跟設定的清單一樣（所有模式共用）", set(vals) == set(dict(items)), set(vals) ^ set(dict(items)))
    missing = [c for c in dict(cfg_mod.TARGET_LANGUAGES) if c not in cfg_mod.TARGET_SHORT_LABELS]
    check("A3 每個目標語言都有短標籤", not missing, missing)
    missing = [c for c in dict(cfg_mod.TARGET_LANGUAGES) if c not in local_mt.SUPPORTED_TARGETS or c not in local_mt._ZH_NAMES]
    check("A4 AI 離線翻譯的提示有每個目標語言的名字", not missing, missing)
    check("A5 提示寫的是阿拉伯語，不是代碼", "阿拉伯语" in local_mt.build_prompt(ZH, "zh", "ar") and "Arabic" in local_mt.build_prompt(EN, "en", "ar"))
    check("A6 英文 → 阿拉伯文有離線包", offline_nmt.packs_for_route("en", "ar") == ["en_ar"])
    check("A7 阿拉伯文 → 繁中經英文", offline_nmt.packs_for_route("ar", "zh-TW") == ["ar_en", "en_zt"])
    try:
        i18n.set_language("en")
        check("A8 英文介面的徽章是 AR", i18n.short_label(cfg_mod.TARGET_SHORT_LABELS["ar"]) == "AR", i18n.short_label("阿文"))
    finally:
        i18n.set_language("zh")


def section_b():
    print("[B] 翻譯檢查")
    p = local_mt.output_problem
    check("B1 目標阿拉伯文，正常的譯文可以用", p(AR, EN, "ar") == "" and tr.wrong_target_language(AR, EN, "ar") == "")
    check("B2 目標阿拉伯文卻回英文 → 換別的引擎", p("We will send the samples next week.", ZH, "ar") == "untranslated" and tr.wrong_target_language("We will send the samples next week.", ZH, "ar"))
    check("B3 目標中文卻照抄阿拉伯文 → 換別的引擎", p(AR + " ", AR[:-1], "zh-TW") == "untranslated" and tr.wrong_target_language(AR, AR, "zh-TW"))
    check("B4 目標英文卻照抄阿拉伯文 → 換別的引擎", p(AR, "x " + AR, "en") == "untranslated" and tr.wrong_target_language(AR, AR, "en"))
    check("B5 譯文夾一個照抄的人名不算錯", p("The word شكرا means thank you in Arabic.", "كلمة شكرا", "en") == "" and not tr.wrong_target_language("The word شكرا means thank you in Arabic.", "كلمة شكرا", "en"))
    check("B6 其他目標照舊", p(ZH, EN, "zh-TW") == "" and p(EN, ZH, "en") == "" and not tr.wrong_target_language(ZH, EN, "zh-TW"))
    for name, text, want in (("阿拉伯文", AR, "ar"), ("英文", EN, "en"), ("波斯文不算", FA, "en"), ("烏爾都文不算", UR, "en")):
        check(f"B7 沒說是什麼語言時從字看：{name}", tr._guess_source_lang(text) == want and offline_nmt._to_argos_code("auto", text) == want,
              (tr._guess_source_lang(text), offline_nmt._to_argos_code("auto", text)))


def section_c():
    print("[C] 斷句")
    check("C1 沒有標點 → 不多等", not half_sentence.unfinished(AR[:-1]))
    check("C2 逗號「،」→ 還沒講完", half_sentence.unfinished("سنرسل العينات،"))
    check("C3 問號「؟」→ 講完了", not half_sentence.unfinished(AR_Q))
    check("C4 最後是英文品牌名、沒有標點 → 照英文的規則", half_sentence.unfinished("سنستخدم برنامج Teams"))


def section_d():
    print("[D] 沒有人講話時冒出的句子")
    H = vad_asr._is_hallucination
    sub, credit = "اشتركوا في القناة", "ترجمة سمير كمال"  # 第二句是片尾署名的樣子，名字是編的
    check("D1 「請訂閱頻道」丟掉", H(sub, 5.0, -0.2, 0.4) and H(sub + ".", 1.0, -0.2) and H(f"{sub} {sub}", 5.0, -0.2, 0.0))
    check("D2 「翻譯：某某」沒聽到多少人聲 → 丟掉", H(credit, 5.0, -0.2, 0.3) and H(credit, 1.5, -0.2))
    check("D3 真的講了一秒以上 → 留著", not H(credit, 3.0, -0.2, 1.4))
    check("D4 句子裡提到訂閱、翻譯的留著", not H("اشتركوا في القناة لمتابعة آخر التحديثات", 3.0, -0.2, 0.2) and not H("ترجمة النص الجديد", 2.0, -0.2, 0.2) and not H("ترجمة هذا المستند إلى الإنجليزية", 2.0, -0.2, 0.2))
    check("D5 「謝謝」沒人聲就丟、真的說就留", H("شكرا", 1.0, -0.2, 0.05) and not H("شكرا.", 1.0, -0.2, 0.6))
    check("D6 一般句子留著", not H(AR, 3.0, -0.2, 0.0))


LINES = [(AR, True), (AR_BRAND, True), (AR_Q, True), (FA, True), (UR, True), (EN, False), (ZH, False), ("", False), ("123.", False),
         ("The word شكرا means thank you.", False), ("ご確認ください", False), ("확인해 주세요", False), ("การประชุม", False), ("Привет", False), ("שלום לכולם", True)]


def section_e(win=None):
    print("[E] 由右到左的判斷")
    bad = [t for t, want in LINES if bidi.is_rtl(t) != want]
    check("E1 Python 的判斷", not bad, bad)
    check("E2 不是由右到左的行原樣回傳", all(bidi.wrap_line(t) == t for t, want in LINES if not want))
    check("E3 字幕檔：由右到左的行只多看不見的記號，不會包兩層", bidi.wrap_line(AR) == "\u202b" + AR + "\u202c" and bidi.wrap_line(bidi.wrap_line(AR)) == bidi.wrap_line(AR))
    if win is None:
        return
    js = _qml_eval(win, "isRtl")
    bad = [t for t, want in LINES if js(t) != want]
    check("E4 QML 的判斷一樣", not bad, bad)
    chars = [chr(o) for a, b in bidi._RANGES for o in range(a, b + 1)]
    diff = [f"U+{ord(c):04X}" for c in chars if bool(js(c)) != bidi.is_rtl_char(c)]
    basic = [d for d in diff if 0x0600 <= int(d[2:], 16) <= 0x06FF]
    check("E5 阿拉伯文基本字母（U+0600–U+06FF）兩邊逐字相同", not basic, basic)


def _qml_eval(win, fn):
    from PySide6.QtCore import QMetaObject, Q_ARG, Q_RETURN_ARG, Qt

    def call(arg):
        r = QMetaObject.invokeMethod(win, fn, Qt.ConnectionType.DirectConnection, Q_RETURN_ARG("QVariant"), Q_ARG("QVariant", arg))
        return r.toPyObject() if hasattr(r, "toPyObject") else r

    return call


def _walk(root):
    stack = [root]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(n.childItems())


def _expr(node, code):
    from PySide6.QtQml import QQmlEngine, QQmlExpression

    r = QQmlExpression(QQmlEngine.contextForObject(node), node, code).evaluate()
    return r[0] if isinstance(r, tuple) else r


def section_f(app):
    from app.pipeline import SubtitleItem
    from app.ui_overlay import create_overlay_engine

    print("[F] 畫面")
    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    cfg.source_language, cfg.target_language = "en", "ar"
    cfg.subtitle_mode = cfg.subtitle_auto_clear = False
    cfg.show_original = True
    cfg.display_pace_dwell = cfg.display_merge_short = False
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def node(name, has):
        got = [n for n in _walk(win.contentItem()) if n.objectName() == name and n.isVisible() and has[:8] in str(n.property("text") or "")]  # 剛換掉的卡可能還在淡出：照內容找
        return got[-1] if got else None

    uid = [500]

    def show(orig, trans, final=True, pending=""):
        uid[0] += 1
        bridge.subtitle_model.upsert(SubtitleItem(uid[0], "", "en", orig, trans, final, speaker_id="spk_1", speaker_name="語者 1", speaker_color="#fff", pending=pending))
        end = time.time() + 3
        while time.time() < end and node("cardTranslation", trans) is None:
            pump(0.1)
        pump(0.25)
        return node("cardOriginal", orig), node("cardTranslation", trans)

    def ends(n):
        """這行字實際畫在哪裡（反白層跟畫面是同樣的字、同樣的寬度）：(開頭的字 x, 同一行後面的字 x, 句尾前幾個字 x, 句尾 x)。"""
        ed = next(c for c in n.childItems() if c.objectName() in ("selOriginal", "selTranslation"))
        size = int(ed.property("length"))
        rect = lambda i: (float(_expr(ed, f"positionToRectangle({i}).x")), float(_expr(ed, f"positionToRectangle({i}).y")))  # noqa: E731
        same = [i for i in range(1, size + 1) if rect(i)[1] == rect(1)[1]]
        tail = [i for i in range(1, size + 1) if rect(i)[1] == rect(size)[1]]
        return ed, rect(1)[0], rect(same[-1])[0], rect(tail[0])[0], rect(size)[0]

    try:
        win.show()
        pump(0.6)
        section_e(win)
        for cinema in (False, True):
            if bool(bridge._cfg.subtitle_mode) != cinema:
                bridge.toggleSubtitleMode()
                pump(0.5)
            if bool(bridge._cfg.subtitle_show_speaker_name if cinema else bridge._cfg.show_speaker_name) is False:
                bridge.toggleShowSpeakerName()
            if not bridge._cfg.show_original:
                bridge.toggleShowOriginal()
            bridge.setQuickMaxVisibleLines(1)
            mode = "電影" if cinema else "一般"
            for tag, text, final, pend in (("一般句子", AR, True, ""), ("英文品牌名開頭", AR_BRAND, True, ""), ("還在講（橘字和⋯）", "سنرسل العينات", False, "إلى العميل")):
                o, t = show(EN, text, final, pend)
                if t is None:
                    check(f"F {mode} {tag}：譯文有顯示", False, [str(n.property("text")) for n in _walk(win.contentItem()) if n.objectName() == "cardTranslation"])
                    continue
                want = 0x4 if cinema else 0x2  # AlignHCenter／AlignRight
                check(f"F1 {mode} {tag}：譯文{'置中' if cinema else '靠右'}", int(_expr(t, "horizontalAlignment + 0")) == want, _expr(t, "horizontalAlignment + 0"))
                ed, *x = ends(t)
                check(f"F2 {mode} {tag}：由右到左（第一個字在右、句尾在左）", x[0] > x[1] and x[2] > x[3], x)
                check(f"F3 {mode} {tag}：反白層跟畫面同一種對齊", int(_expr(ed, "horizontalAlignment + 0")) == want)
                if o is not None:
                    _ed, *x = ends(o)
                    check(f"F4 {mode} {tag}：英文原文照舊由左到右", int(_expr(o, "horizontalAlignment + 0")) == (0x4 if cinema else 0x1) and "\u200f" not in str(o.property("text")) and x[0] < x[1] and x[2] < x[3], x)
            o, t = show(AR, ZH)
            check(f"F5 {mode}：阿拉伯文原文也由右到左、中文譯文照舊",
                  o is not None and int(_expr(o, "horizontalAlignment + 0")) == (0x4 if cinema else 0x2) and int(_expr(t, "horizontalAlignment + 0")) == (0x4 if cinema else 0x1)
                  and "\u200f" not in str(t.property("text")), (o is not None, t.property("text")))
        o, t = show(EN, AR)
        ed = next(c for c in t.childItems() if c.objectName() == "selTranslation")
        _expr(ed, "selectAll()")
        pump(0.05)
        look = str(win.property("lookupText") or "")
        check("F6 反白查字典的字不帶看不見的記號", AR.rstrip(".") in look and "\u200f" not in look, look)
        section_h(bridge)
    finally:
        try:
            bridge.cleanup()
        except Exception:  # noqa: BLE001
            pass
        win.hide()
        engine.deleteLater()
        app.processEvents()


def _peer_pictures(text):
    """(視窗畫出來的, 照由右到左畫的, 照由左到右畫的)：同一句、同一個字級，逐點比。"""
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QPainter

    w = peer_view.PeerWindow(1)
    w.resize(760, 200)
    w.set_texts([text])
    shot = w.grab().toImage()
    px, rows = w._layout
    h = rows[0][1]
    refs = []
    for d in (Qt.LayoutDirection.RightToLeft, Qt.LayoutDirection.LeftToRight):
        img = shot.copy()
        p = QPainter(img)
        p.fillRect(w.rect(), peer_view.BG)
        p.setFont(peer_view._font(px, text))
        p.setPen(peer_view.FG_NEW)
        p.setLayoutDirection(d)
        p.drawText(QRect(peer_view.MARGIN, w.height() - peer_view.MARGIN - h, w.width() - 2 * peer_view.MARGIN, h), peer_view.WRAP_FLAGS, text)
        p.end()
        refs.append(img)
    w.close()
    return shot, refs[0], refs[1]


def section_g():
    print("[G] 分享視窗、字幕檔、Word")
    _px, rows = peer_view.fit_lines([EN, AR], 900, 240, 2)
    check("G1 分享視窗：要畫的字沒有被改", [t for t, _h in rows] == [EN, AR], rows)
    for name, text, rtl in (("阿拉伯文", AR_BRAND, True), ("英文", EN, False), ("中文", ZH, False)):
        shot, right, left = _peer_pictures(text)
        check(f"G1b 分享視窗真的畫出來的：{name}由{'右到左' if rtl else '左到右'}", shot == (right if rtl else left) and right != left, (shot == right, shot == left))
    check("G2 分享視窗：複製給對方的字不帶記號", peer_view.text_for_peer("system", types.SimpleNamespace(is_final=True, translation=AR, utterance_id=1)) == AR)
    check("G3 分享視窗：中日韓字型照舊", peer_view.families_for("我們") == ["Segoe UI", *peer_view.FONTS_ZH] and peer_view.families_for("かな") == ["Segoe UI", *peer_view.FONTS_JA])
    e = se.SubtitleEntry(start=0.0, end=2.0, original=EN, translation=AR, speaker="Ali")
    srt = se.to_srt([e])
    check("G4 字幕檔：阿拉伯文整行（含講者名）包起來、英文不動", f"\u202b【Ali】\u200f{AR}\u202c\n{EN}\n" in srt, srt)
    check("G5 .ass 也一樣", "\u202b" in se.to_ass([e]) and f"\\N{{\\rOriginal}}{EN}" in se.to_ass([e]))
    zh = se.SubtitleEntry(start=0.0, end=2.0, original=EN, translation=ZH, speaker="Ali")
    check("G6 中英字幕檔一個位元組都沒變", not re.search("[\u200e\u200f\u202a-\u202e]", se.to_srt([zh]) + se.to_ass([zh])))
    paras = ts.entry_paras([e])
    ar_p = next(p for p in paras if AR in p)
    check("G7 Word：阿拉伯文段落標由右到左（段落與文字都要）", "<w:bidi/>" in ar_p and "<w:rtl/>" in ar_p, ar_p)
    check("G8 Word：元素順序照規格（bidi 在 spacing 前、rtl 在最後），不然 Word 會說檔案壞掉", ar_p.index("<w:bidi/>") < ar_p.index("<w:spacing") and re.search(r"<w:rtl/></w:rPr>", ar_p))
    check("G9 Word：其他段落沒有變", all("bidi" not in p and "rtl" not in p for p in ts.entry_paras([zh])))
    check("G10 Word：粗體、字級也套到阿拉伯文", ts._run(AR, bold=True, size=18) == f'<w:r><w:rPr><w:b/><w:bCs/><w:sz w:val="18"/><w:szCs w:val="18"/><w:rtl/></w:rPr><w:t xml:space="preserve">{AR}</w:t></w:r>', ts._run(AR, bold=True, size=18))
    import xml.dom.minidom

    import io
    import zipfile

    doc = zipfile.ZipFile(io.BytesIO(ts.as_docx([e, zh], "t"))).read("word/document.xml")
    check("G11 Word 檔的 XML 讀得回來", xml.dom.minidom.parseString(doc) is not None)


def section_h(bridge):
    print("[H] 聽不準的提醒")
    c = cfg_mod.AppConfig(whisper_model="base")
    big = cfg_mod.AppConfig(whisper_model="large-v3-turbo")
    W = vad_asr.weak_asr_language
    check("H1 真的在跑的模型看得出來", [vad_asr.running_model(x, big) for x in (
        "CUDA int8_float16 (GPU)", "CPU int8（這台沒有 NVIDIA，暫用 base）", "極省記憶體 CPU INT8 (tiny)", "內顯 Vulkan（Intel(R) Iris(R) Xe Graphics，small）")]
        == ["large-v3-turbo", "base", "tiny", "small"])
    check("H2 小模型聽阿拉伯文、泰文 → 要提醒", W("th", "CPU int8", c) and W("ar", "CPU int8", c) and W("ar", "CPU int8（顯示卡不能用，暫用 base）", big))
    check("H2b 每種會提醒的語言都有說明，也都翻好了", set(vad_asr.WEAK_ASR) == set(bridge.WEAK_LANG_TEXT))
    check("H3 大模型、其他語言、雲端辨識 → 不提", not W("ar", "CUDA int8_float16 (GPU)", big) and not W("en", "CPU int8", c)
          and not W("ar", "CPU int8", cfg_mod.AppConfig(whisper_model="base", asr_provider="custom")))
    bridge._cfg.whisper_model, bridge._cfg.source_language, bridge._is_running = "base", "ar", False
    bridge._notice, bridge._notice_queue = None, []
    bridge._notice_shown.discard("weak_lang")
    bridge.set_backend_info("UI: D3D11 GPU | ASR: CPU int8 | 譯: x")
    check("H4 還沒開始監聽 → 不提", bridge._notice is None, bridge._notice)
    bridge._is_running = True
    bridge.set_backend_info("UI: D3D11 GPU | ASR: CPU int8 | 譯: x")
    check("H5 開始監聽 → 提醒一次，按鈕是「知道了」", bridge._notice and bridge._notice[0] == "weak_lang" and bridge.noticeDismiss == i18n.t("知道了") and bridge.noticeAction == "", bridge._notice)
    before = (bridge._cfg.whisper_model, bridge._cfg.source_language, bridge._cfg.asr_provider)
    bridge.dismissNotice()
    bridge.set_backend_info("UI: D3D11 GPU | ASR: CPU int8 | 譯: x")
    check("H6 按過就不再提，設定沒有被改（U1）", bridge._notice is None and before == (bridge._cfg.whisper_model, bridge._cfg.source_language, bridge._cfg.asr_provider), bridge._notice)
    bridge._notice_shown.discard("weak_lang")
    bridge._cfg.source_language = "en"
    bridge.set_backend_info("UI: D3D11 GPU | ASR: CPU int8 | 譯: x")
    check("H7 來源是英文 → 不提", bridge._notice is None, bridge._notice)
    bridge._is_running = False


def main() -> int:
    from PySide6.QtWidgets import QApplication

    section_a()
    section_b()
    section_c()
    section_d()
    app = QApplication.instance() or QApplication([])
    section_f(app)
    section_g()
    print(f"passed {PASSES}, failed {len(FAILS)}")
    print("ALL_ARABIC_PASSED" if not FAILS else "FAILED")
    return 1 if FAILS else 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    os._exit(rc)
