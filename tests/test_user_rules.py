"""使用者設定鐵則（v3.23）：使用者定下的顯示與行為規則，改任何功能都不能違反。

執行：.\\.venv\\Scripts\\python.exe tests\\test_user_rules.py
- 規則清單在 CLAUDE.md「User rules」段落（U1、U2…），每條都寫了擋它的測試檔；這支檢查每個測試檔都存在、都登記在 run_all。
- 這裡直接測沒有別的測試涵蓋的規則：
  U1 勾了「同時顯示原文與譯文對照」就一定兩行（同語言、偵測語言跟設定不同、譯文＝原文都一樣；真的 QML 字幕卡）。
  U2 原文顏色導讀只能往前：部分結果改寫前面的字、合併卡前一句定稿重新整理，導讀都不退回。
  U11 不用計時輪詢：app 裡每個重複觸發的 QTimer 都要在白名單並寫明為什麼（新加的輪詢會被擋）。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import app.config as cfg_mod  # noqa: E402

_tmp = tempfile.mkdtemp(prefix="tlt_rules_")
cfg_mod.USER_DATA_DIR = Path(_tmp)
cfg_mod.CONFIG_PATH = Path(_tmp) / "config.json"

from app.pipeline import SubtitleItem  # noqa: E402

ok = True

# 只有這些 QTimer 可以重複觸發（其餘都必須 setSingleShot(True)）；都是有明確開始／結束的短時間工作
ALLOWED_REPEATING = {
    ("ui_overlay.py", "_poll_timer"): "離線包視窗：只在視窗開著、正在下載時更新進度",
    ("ui_overlay.py", "_source_wait_timer"): "啟動時等上次的音訊來源出現，找到或放棄就停",
    ("ui_overlay.py", "_crosshair_poll"): "使用者按「點選視窗」準星時才跑，點完就停",
    ("diagnostics.py", "_timer"): "UI 卡死看門狗的心跳（偵測當機用，不是輪詢狀態）",
}


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:400]}"))
    ok &= bool(cond)


def section_registry():
    print("[0] CLAUDE.md 規則清單 ↔ 測試")
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    m = re.search(r"^## User rules.*?$(.*?)(?=^## |\Z)", text, re.M | re.S)
    check("CLAUDE.md 有 User rules 段落", m is not None)
    if not m:
        return
    rules = re.findall(r"^- \*\*(U\d+)\b[^*]*\*\*(.*)$", m.group(1), re.M)
    check("至少 15 條規則", len(rules) >= 15, len(rules))
    ids = [r[0] for r in rules]
    check("規則編號不重複、連續", ids == [f"U{i}" for i in range(1, len(ids) + 1)], ids)
    run_all = (ROOT / "tests" / "run_all.py").read_text(encoding="utf-8")
    for rid, body in rules:
        tests = re.findall(r"tests[\\/](test_\w+\.py)", body)
        check(f"{rid} 有寫測試", bool(tests), body[:80])
        for t in tests:
            check(f"{rid} → {t} 存在且在 run_all", (ROOT / "tests" / t).is_file() and f'"{t}"' in run_all, t)


def section_guide():
    print("[U2] 原文顏色導讀只能往前")
    from app.display_pacing import advance_fresh, fresh_tail_start
    from app.ui_overlay import SubtitleListModel

    class Clock:
        t = 100.0

        def __call__(self):
            return self.t

    def it(uid, orig, final=False):
        return SubtitleItem(uid, "", "zh", orig, orig, final, speaker_id="spk_1", speaker_name="語者 1", speaker_color="#fff")

    def read_upto(m):
        k = m.data(m.index(0, 0), m.FreshFromRole)
        orig = m.data(m.index(0, 0), m.OriginalRole)
        return k, orig

    # 導讀走到「他提前」，之後整段重新辨識（逗號全形換半形）→ 不能退回「讓一個日本人…」
    a = "導演汪俊做了個大膽決定，讓一個日本人來演慈禧。消息一出，中國網友先炸了，"
    b = a + "他提前半年學中文讀清史"
    c = "導演汪俊做了個大膽決定,讓一個日本人來演慈禧。消息一出,中國網友先炸了,他提前半年學中文讀清史,對著老照片"
    clk = Clock()
    m = SubtitleListModel(2, clock=clk)
    m.set_pacing(False, False)
    m.upsert(it(1, a))
    m.upsert(it(1, b))
    k1, o1 = read_upto(m)
    check("導讀走到新辨識到的「他提前…」", o1[k1:].startswith("他提前"), o1[k1:])
    m.upsert(it(1, c))
    k2, o2 = read_upto(m)
    check("前面標點被改寫後導讀不退回", k2 >= o2.index("他提前"), (k2, o2[k2:]))
    check("尾端仍留一段全亮", k2 <= fresh_tail_start(o2) and k2 < len(o2), (k2, len(o2)))

    # 合併卡：前一句部分結果轉成定稿（重新整理過的字），下一句還在辨識 → 導讀不退回
    clk2 = Clock()
    m2 = SubtitleListModel(2, clock=clk2)
    m2.set_pacing(False, True)
    m2.upsert(it(10, "消息一出"))
    clk2.t += 0.3
    m2.upsert(it(11, "中國網友先炸了"))
    clk2.t += 0.3
    m2.upsert(it(11, "中國網友先炸了，他提前半年"))
    k3, o3 = read_upto(m2)
    check("合併卡：導讀走到第二句新字", m2.rowCount() == 1 and o3[k3:].lstrip("，").startswith("他提前"), (m2.rowCount(), o3, o3[k3:]))
    clk2.t += 0.3
    m2.upsert(it(10, "消息一出，", final=True))  # 第一句定稿：多了標點
    k4, o4 = read_upto(m2)
    check("合併卡：前一句定稿重新整理後導讀不退回", k4 >= o4.index("他提前") - 1, (k4, o4[k4:]))
    clk2.t += 0.3
    m2.upsert(it(11, "中國網友先炸了，他提前半年學中文讀清史"))
    k5, o5 = read_upto(m2)
    check("合併卡：繼續往前", k5 >= o5.index("他提前") - 1, (k5, o5[k5:]))

    # 很多次改寫：導讀對應的字只會往後
    seq = ["Good morning everyone", "Good morning everyone the new build", "Good morning, everyone. The new build is ready",
           "Good morning everyone, the new build is ready for testing", "Good morning, everyone! The new build is ready for testing today"]
    pos, prev = 0, ""
    marks = []
    for cur in seq:
        pos = advance_fresh(pos, prev, cur)
        marks.append(cur[:pos].lower().replace(",", "").replace(".", "").replace("!", "").split())
        prev = cur
    lens = [len(x) for x in marks]
    check("英文多次改寫：已讀的詞數只增不減", lens == sorted(lens), marks)

    m.upsert(it(1, c + "。", final=True))
    check("定稿後整句同色（freshFrom = 0，不再分新舊）", m.data(m.index(0, 0), m.FreshFromRole) == 0)


def section_guide_always_runs():
    print("[U23] 導讀開著，每一句都要跑（可以快、可以慢，不能完全沒跑）")
    from app.display_pacing import GUIDE_CATCHUP_S_PER_UNIT, GUIDE_FINAL_MAX_S, GUIDE_FINAL_MIN_S, guide_units
    from app.ui_overlay import SubtitleListModel

    class Clock:
        t = 1000.0

        def __call__(self):
            return self.t

    def it(uid, orig, final=False, marks=(), spk="spk_1"):
        return SubtitleItem(uid, "", "en", orig, "譯文" + str(uid), final, speaker_id=spk, speaker_name="", speaker_color="#fff",
                            word_marks=tuple(marks))

    def plan(m, row=0):
        return [(float(i), float(t) / 1000.0) for i, t in m.data(m.index(row, 0), m.GuideMarksRole)]

    def pos(knots, t):
        if not knots:
            return 0.0
        if t <= knots[0][1]:
            return knots[0][0]
        for (i0, t0), (i1, t1) in zip(knots, knots[1:]):
            if t < t1:
                return i0 + (i1 - i0) * (t - t0) / max(1e-9, t1 - t0)
        return knots[-1][0]

    def runs(knots, text, t_from, name):
        ok_end = bool(knots) and knots[-1][0] >= len(text)
        dur = (knots[-1][1] - max(t_from, knots[0][1])) if knots else 0
        check(f"{name}：路線走到句尾", ok_end, knots)
        check(f"{name}：看得到在跑（{GUIDE_FINAL_MIN_S}～{GUIDE_FINAL_MAX_S} 秒）", GUIDE_FINAL_MIN_S - 1e-6 <= dur <= GUIDE_FINAL_MAX_S + 1e-6, round(dur, 3))

    clk, gclk = Clock(), Clock()
    m = SubtitleListModel(3, clock=clk)
    m._guide_clock = gclk
    m.set_pacing(False, False)
    # 1) 快速接話：句子一出現就是定稿（沒有任何部分結果）
    s1 = "Yeah, exactly."
    m.upsert(it(1, s1, final=True))
    runs(plan(m), s1, gclk.t, "一出現就是定稿的短句")
    check("從頭開始跑", plan(m) and plan(m)[0][0] == 0, plan(m))
    # 2) 部分結果走到一半就定稿：從現在的位置繼續跑到句尾，不收掉
    s2 = "We need to ship the firmware next Thursday"
    marks = [(2, gclk.t + 0.4), (7, gclk.t + 0.7), (10, gclk.t + 1.0), (15, gclk.t + 1.3), (19, gclk.t + 1.6)]
    m.upsert(it(2, s2[:19], marks=marks))
    gclk.t += 1.0
    here = pos(plan(m), gclk.t)
    m.upsert(it(2, s2, final=True))
    k = plan(m)
    check("定稿時從目前位置接著跑（不退回、不跳到句尾）", k and abs(k[0][0] - here) < 0.6 and k[0][0] < len(s2) - 5, (here, k[:2]))
    runs(k, s2, gclk.t, "走到一半定稿")
    # 3) 詞送到時已經過了該走到的時間：用追趕速度，不瞬間跳
    s3 = "Please check the camera tracking settings before the meeting"
    late = [(6, gclk.t - 2.0), (12, gclk.t - 1.8), (16, gclk.t - 1.5), (23, gclk.t - 1.2), (32, gclk.t - 1.0), (41, gclk.t - 0.5)]
    m.upsert(it(3, s3[:41], marks=late))
    k = plan(m)
    slow_ok = all(t1 - t0 >= guide_units(s3[int(i0):int(i1)]) * GUIDE_CATCHUP_S_PER_UNIT - 1e-6 for (i0, t0), (i1, t1) in zip(k, k[1:]))
    check("晚到的詞照追趕速度走（不是 40 毫秒跳過一串字）", len(k) >= 3 and slow_ok, k)
    # 4) 同一張卡重送（畫面重整）不會讓導讀重頭來
    gclk.t += 0.5
    p_before = pos(plan(m), gclk.t)
    m.upsert(it(3, s3[:41], marks=late))
    check("重送同一筆不退回", pos(plan(m), gclk.t) >= p_before - 1e-6, (p_before, plan(m)[:2]))
    # 5) 走完的定稿卡之後被「修正這句」改字：不重跑
    gclk.t += 5
    m.correct_text(1, "Yes, exactly.", "譯文")
    k = plan(m, [r for r in range(m.rowCount()) if m.data(m.index(r, 0), m.OriginalRole) == "Yes, exactly."][0])
    check("走完的定稿卡改字後不重跑", len(k) == 1 and k[0][0] == len("Yes, exactly."), k)
    # 6) 電影模式一句：上一句還在停留，新句子在後面等、等到時已經定稿 → 放上畫面時照樣從頭跑
    clk2, g2 = Clock(), Clock()
    m2 = SubtitleListModel(1, clock=clk2)
    m2._guide_clock = g2
    m2.set_pacing(True, False)
    m2.upsert(it(10, "That is a very long sentence that needs time to read on screen.", final=True, spk="spk_1"))
    clk2.t += 0.1
    g2.t += 0.1
    s6 = "Right."
    m2.upsert(it(11, s6, spk="spk_2"))
    m2.upsert(it(11, s6, final=True, spk="spk_2"))
    for _ in range(80):
        if m2.data(m2.index(0, 0), m2.OriginalRole) == s6:
            break
        clk2.t += 0.1
        g2.t += 0.1
        m2._pace_tick()
    check("被擋著等的句子後來放上畫面", m2.data(m2.index(0, 0), m2.OriginalRole) == s6, m2.data(m2.index(0, 0), m2.OriginalRole))
    runs(plan(m2), s6, g2.t, "接話後才放上的定稿句")
    # 7) v3.24 一次只有一句在導讀（下一句已經在導讀，上一句還在慢慢跑）
    clk3, g3 = Clock(), Clock()
    m3 = SubtitleListModel(3, clock=clk3)
    m3._guide_clock = g3
    m3.set_pacing(False, False)
    sa = "The quarterly report is almost finished and ready for review."
    m3.upsert(it(20, sa, final=True))
    g3.t += 0.2
    check("上一句定稿導讀還在跑", pos(plan(m3), g3.t) < len(sa), plan(m3))
    sb = "Okay."
    m3.upsert(it(21, sb))
    row_a = [r for r in range(m3.rowCount()) if m3.data(m3.index(r, 0), m3.OriginalRole) == sa][0]
    check("新的一句開始 → 上一句立刻補滿", pos(plan(m3, row_a), g3.t) >= len(sa), plan(m3, row_a))
    m3.upsert(it(20, sa, final=True))  # 上一句再更新（例如譯文晚到）也不再導讀
    check("上一句再更新也不重跑", pos(plan(m3, row_a), g3.t) >= len(sa), plan(m3, row_a))
    check("新的一句照常導讀", plan(m3, 0) and plan(m3, 0)[0][0] == 0, plan(m3, 0))
    # 隱藏恢復（catch_up）：畫面上只有最新那句可以繼續跑
    clk4, g4 = Clock(), Clock()
    m4 = SubtitleListModel(2, clock=clk4)
    m4._guide_clock = g4
    m4.set_pacing(True, False)
    m4.upsert(it(30, sa, final=True))
    clk4.t += 0.05
    g4.t += 0.05
    m4.upsert(it(31, "Next sentence that keeps going on and on.", final=True, spk="spk_2"))
    m4.upsert(it(32, "And a third one.", final=True))
    m4.catch_up()
    running = [r for r in range(m4.rowCount()) if pos(plan(m4, r), g4.t) < len(m4.data(m4.index(r, 0), m4.OriginalRole))]
    check("隱藏恢復後只有最新一句在導讀", running in ([0], []), (running, [plan(m4, r) for r in range(m4.rowCount())]))
    qml = (ROOT / "app/qml/SubtitleOverlay.qml").read_text(encoding="utf-8")
    gl = [ln for ln in qml.splitlines() if "readonly property bool guide:" in ln]
    check("QML：定稿卡沒跑完前照樣顯示導讀顏色", gl and "isLive ||" in gl[0] and "guideShown < original.length" in gl[0], gl)


def section_cinema_left():
    print("[U24] 電影模式字幕置中（擺視窗有參考點）、一般模式靠左；視窗放不下才換行")
    qml = (ROOT / "app/qml/SubtitleOverlay.qml").read_text(encoding="utf-8")
    for name in ("cardOriginal", "cardTranslation"):
        if f'objectName: "{name}"' not in qml:
            check(f"{name} 存在", False, name)
            continue
        block = qml[qml.index(f'objectName: "{name}"'):]
        block = block[: block.index("wrapMode:") + 40]
        al = [ln.strip() for ln in block.splitlines() if "horizontalAlignment" in ln]
        # 阿拉伯文由右到左、一般模式靠右；其他語言還是靠左（真的畫出來的位置在 test_arabic.py F）
        check(f"{name} 電影模式置中、一般模式靠左（只有由右到左的文字靠右）",
              bool(al) and al[0].startswith("horizontalAlignment: rootWin.isCinema ? Text.AlignHCenter : (rtl ? Text.AlignRight : Text.AlignLeft)"), al)
        check(f"{name} 放不下才換行（WordWrap）", "wrapMode: Text.WordWrap" in block, block[-80:])


def section_word_timing():
    print("[U19] 導讀照 Whisper 詞時間對準講到的字")
    from app.display_pacing import GuideDelay, word_marks, word_offsets

    words = [(" Good", 0.00, 0.30), (" morning", 0.32, 0.80), (" everyone,", 0.85, 1.40), (" the", 1.50, 1.62), (" build", 1.66, 2.05)]
    raw, offs = word_offsets(words)
    check("原始文字接起來、去掉開頭空白", raw == "Good morning everyone, the build", raw)
    check("每個詞的結束位置", [k for k, _ in offs] == [4, 12, 22, 26, 32], offs)
    marks = word_marks(raw, offs, 1000.0, raw, 1.0)
    check("節點時間＝講完的時間＋延遲", [round(t - 1000.0, 2) for _, t in marks] == [1.3, 1.8, 2.4, 2.62, 3.05], marks)
    check("節點位置就是每個詞結尾", [raw[:i].split()[-1] for i, _ in marks] == ["Good", "morning", "everyone,", "the", "build"], marks)
    # 辨識後轉繁體＋標點整理：還是對得到同一個字
    zh_words = [("大家", 0.0, 0.4), ("早安", 0.4, 0.9), ("今天", 1.0, 1.3), ("测试", 1.3, 1.8), ("新版本", 1.9, 2.5)]
    raw2, offs2 = word_offsets(zh_words)
    shown = "大家早安，今天測試新版本"
    m2 = word_marks(raw2, offs2, 0.0, shown, 0.5)
    check("簡轉繁、加標點後節點還在詞尾", [shown[:i][-2:] for i, _ in m2] == ["大家", "早安", "今天", "測試", "版本"], [shown[:i] for i, _ in m2])
    check("節點位置、時間都只往後", all(a[0] < b[0] and a[1] <= b[1] for a, b in zip(m2, m2[1:])), m2)
    d = GuideDelay()
    for lag in (0.6, 0.9, 0.7):
        d.note(lag)
    check("延遲＝最近落後的中位數＋餘裕（v3.23；取最大值會整體落後太多）", abs(d.value() - 0.85) < 1e-6, d.value())
    d.note(99)
    check("離譜的落後不算", abs(d.value() - 0.85) < 1e-6, d.value())


def section_show_original():
    print("[U1] 同時顯示原文與譯文 → 一定兩行")
    qml = (ROOT / "app/qml/SubtitleOverlay.qml").read_text(encoding="utf-8")
    block = qml[qml.index('objectName: "cardOriginal"'):][:2400]
    vis = block[block.index("visible:"):].splitlines()[0]
    check("原文行的 visible 不看譯文是否相同", "translation" not in vis, vis)

    from PySide6.QtCore import QMetaObject
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    from app.ui_overlay import create_overlay_engine

    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    cfg.show_original = True
    cfg.source_language = "en"
    cfg.target_language = "zh-TW"
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def list_view(it):
        for ch in it.childItems():
            if "ListView" in ch.metaObject().className():
                return ch
            r = list_view(ch)
            if r is not None:
                return r
        return None

    def originals():
        lv = list_view(win.contentItem())
        if lv is not None:  # 螢幕鎖定時視窗不重繪、ListView 不排版：強制排一次
            QMetaObject.invokeMethod(lv, "forceLayout")
            app.processEvents()
        out, stack = [], [win.contentItem()]
        while stack:  # 字幕卡是 ListView 的 delegate：沿 QQuickItem 樹找
            node = stack.pop()
            if node.objectName() == "cardOriginal":
                out.append((node.property("text"), bool(node.isVisible())))
            stack.extend(node.childItems())
        return out

    try:
        win.show()
        pump(0.6)
        model = bridge.subtitle_model
        # 英翻中，實際聽到中文：不重翻，譯文＝原文
        same = "導演汪俊做了個大膽決定，讓一個日本人來演慈禧。"
        model.upsert(SubtitleItem(1, "", "zh", same, same, True, speaker_id="spk_1", speaker_name="語者 1", speaker_color="#fff"))
        pump(0.4)
        rows = [r for r in originals() if r[0] == same]
        check("同語言（譯文＝原文）原文行照樣顯示", rows and all(v for _, v in rows), originals())
        diff = "Good morning everyone"
        model.upsert(SubtitleItem(2, "", "en", diff, "大家早安", True, speaker_id="spk_2", speaker_name="語者 2", speaker_color="#fff"))
        pump(0.4)
        rows = [r for r in originals() if r[0] == diff]
        check("不同語言原文行顯示", rows and all(v for _, v in rows), originals())
        bridge.toggleShowOriginal()
        pump(0.3)
        check("使用者關掉原文 → 都不顯示", all(not v for _, v in originals()), originals())
        bridge.toggleShowOriginal()
        pump(0.3)
        check("再打開 → 同語言那張也回來", any(t == same and v for t, v in originals()), originals())

        print("[U18] 導讀逐字平滑往前推")
        bridge._cfg.source_reading_guide = True
        bridge.prefsChanged.emit()
        src = (ROOT / "app/qml/SubtitleOverlay.qml").read_text(encoding="utf-8")
        check("QML 用動畫推進分界（guideAnim）", "id: guideAnim" in src and "original.substring(0, guideAt)" in src)

        def card_original(text_prefix):
            originals()
            stack = [win.contentItem()]
            while stack:
                node = stack.pop()
                if node.objectName() == "cardOriginal" and str(node.property("original") or node.property("text") or "").find(text_prefix) >= 0:
                    return node
                stack.extend(node.childItems())
            return None

        def live(txt):
            model.upsert(SubtitleItem(30, "", "zh", txt, "", False, speaker_id="spk_9", speaker_name="語者 9", speaker_color="#fff"))

        live("新版本今天")
        pump(0.3)
        live("新版本今天下午開始")
        pump(0.8)
        live("新版本今天下午開始測試，請大家先下載")
        target = model.data(model.index(0, 0), model.FreshFromRole)
        seen = []
        end = time.time() + 2.0
        while time.time() < end:
            node = card_original("新版本")
            if node is not None and node.property("guideAt") is not None:
                seen.append(int(node.property("guideAt")))
            app.processEvents()
            time.sleep(0.015)
        steps = sorted(set(seen))
        jumps = [b2 - a2 for a2, b2 in zip(seen, seen[1:])]
        check("導讀開著（model 有分界）", bool(bridge._cfg.source_reading_guide) and target > 0, target)
        check("分界最後走到目標", bool(seen) and seen[-1] == target, (seen[-5:], target))
        check("中間經過好幾個字（不是一次跳到）", len(steps) >= 4, steps)
        moves = [j for j in jumps if j > 0]
        check("逐字前進：九成以上每次只走 1 個字、最多 3 個（偶爾一幀較慢）", bool(moves) and max(moves) <= 3
              and sum(1 for j in moves if j == 1) >= 0.9 * len(moves) - 1, moves)
        check("只往前、不往回", all(j >= 0 for j in jumps), jumps)

        print("[U19] 有詞時間：分界在每個詞該到的時間走到那個詞")
        sentence = "大家早安今天測試新版本"
        t_base = time.time() + 0.4
        ends = [2, 4, 6, 8, 11]
        dues = [t_base + 0.35 * (k + 1) for k in range(len(ends))]
        model.upsert(SubtitleItem(40, "", "zh", sentence, "", False, speaker_id="spk_8", speaker_name="語者 8", speaker_color="#fff",
                                  word_marks=tuple(zip(ends, dues))))
        log = []
        end = dues[-1] + 0.5
        while time.time() < end:
            node = card_original("大家早安")
            if node is not None and node.property("guideShown") is not None:
                log.append((time.time(), float(node.property("guideShown"))))
            app.processEvents()
            time.sleep(0.01)
        # 每個取樣點：照節點時間表，分界在這個位置「應該」是什麼時間 → 跟實際時間比（取樣偶爾卡住也不影響）
        errs = []
        for t, x in log:
            for k in range(1, len(ends)):
                if ends[k - 1] <= x < ends[k]:
                    expect = dues[k - 1] + (x - ends[k - 1]) / (ends[k] - ends[k - 1]) * (dues[k] - dues[k - 1])
                    errs.append((t - expect) * 1000)
        reached = [next((t for t, x in log if x >= idx), None) for idx in ends]
        late = [None if r is None else round((r - d) * 1000) for r, d in zip(reached, dues)]
        check("每個詞都走到", all(r is not None for r in reached), late)
        worst = max((abs(e) for e in errs), default=1e9)
        check("分界位置跟詞時間表的誤差 ≤ 60 ms", bool(errs) and worst <= 60, (round(worst), len(errs)))
        print(f"  info  分界 vs 詞時間表：取樣 {len(errs)} 點，最大誤差 {round(worst)} ms，平均 {round(sum(abs(e) for e in errs) / max(1, len(errs)))} ms")
        xs = [x for _, x in log]
        check("只往前", all(b2 >= a2 for a2, b2 in zip(xs, xs[1:])))

        print("[U20] 導讀推進至少 30 fps")
        t_base = time.time() + 0.3
        sentence2 = "新版本的韌體已經可以測試了"
        ends2 = [3, 6, 8, 10, 13]
        dues2 = [t_base + 0.4 * (k + 1) for k in range(len(ends2))]
        model.upsert(SubtitleItem(41, "", "zh", sentence2, "", False, speaker_id="spk_7", speaker_name="語者 7", speaker_color="#fff",
                                  word_marks=tuple(zip(ends2, dues2))))
        node = None
        while node is None and time.time() < t_base:
            node = card_original("韌體")
            app.processEvents()
        frames = []
        while time.time() < dues2[-1]:  # 盡量密集地讀畫面上的文字（每 2 ms），算它一秒變幾次
            app.processEvents()
            frames.append((time.time(), node.property("text")))
            time.sleep(0.002)
        win_t = [t for t, _ in frames if dues2[0] <= t <= dues2[-1]]
        changes = sum(1 for (t1, a1), (t2, a2) in zip(frames, frames[1:]) if dues2[0] <= t2 <= dues2[-1] and a1 != a2)
        span = max(1e-6, dues2[-1] - dues2[0])
        fps = changes / span
        print(f"  info  分界畫面更新 {fps:.0f} 次／秒（取樣 {len(win_t) / span:.0f} 次／秒）")
        check("分界每秒更新 ≥ 30 次（漸變，不是一個字一跳）", fps >= 30, round(fps))
        src = (ROOT / "app/qml/SubtitleOverlay.qml").read_text(encoding="utf-8")
        check("分界字依小數位置漸變（guideMix）", "rootWin.guideMix(guideFrac)" in src)

        print("[U23] 畫面上：一出現就是定稿的句子，導讀照樣跑完才變回單一顏色")
        s_fin = "Yeah exactly, that is the plan"
        model.upsert(SubtitleItem(50, "", "en", s_fin, "對，就是這個計畫", True, speaker_id="spk_6", speaker_name="語者 6", speaker_color="#fff"))
        samples = []
        end = time.time() + 3.6
        while time.time() < end:
            node = card_original("Yeah exactly")
            if node is not None:
                samples.append((float(node.property("guideShown") or 0), bool(node.property("guide")), str(node.property("text"))))
            app.processEvents()
            time.sleep(0.01)
        shown = [x for x, _, _ in samples]
        colored = [x for x, g, t in samples if g and "<font" in t]
        check("定稿卡出現導讀顏色", len(colored) >= 5, len(colored))
        check("分界一路走到句尾", bool(shown) and max(shown) >= len(s_fin), max(shown) if shown else None)
        check("中間經過很多位置（是在跑，不是直接跳完）", len({int(x) for x in colored}) >= 8, sorted({int(x) for x in colored}))
        check("跑完變回單一顏色", bool(samples) and not samples[-1][1] and samples[-1][2] == s_fin, samples[-1:] )
    finally:
        bridge.cleanup()
        win.hide()
        win = None  # noqa: F841
        del engine
        bridge.deleteLater()
        app.processEvents()


def section_no_polling():
    print("[U11] 不用計時輪詢")
    found = []
    for f in sorted((ROOT / "app").glob("*.py")):
        src = f.read_text(encoding="utf-8")
        for name in re.findall(r"self\.(\w+) = QTimer\(", src):
            single = re.search(rf"self\.{name}\.setSingleShot\(True\)", src) is not None
            if not single:
                found.append((f.name, name))
    extra = [x for x in found if x not in ALLOWED_REPEATING]
    check("重複觸發的 QTimer 都在白名單（新增輪詢要先跟使用者確認）", not extra, extra)
    gone = [k for k in ALLOWED_REPEATING if k not in found]
    check("白名單沒有過時項目", not gone, gone)


def main() -> int:
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
    from PySide6.QtWidgets import QApplication

    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    QApplication.instance() or QApplication(sys.argv)
    section_registry()
    section_guide()
    section_guide_always_runs()
    section_cinema_left()
    section_no_polling()
    section_word_timing()
    section_show_original()
    print("ALL_USER_RULES_PASSED" if ok else "USER_RULES_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
