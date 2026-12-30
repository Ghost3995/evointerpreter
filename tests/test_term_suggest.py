"""v3.15 越用越聰明：常聽到的縮寫／Teams 名單上的名字主動建議加入專有名詞（app/term_suggest.py）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_term_suggest.py   （B 段是真的 QML 視窗，需解鎖螢幕）
"""
from __future__ import annotations

import gc
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


def section_logic(ts):
    print("A. 建議邏輯")
    c = ts.candidates("We finished the EVT build, and Kevin will send the BOM to Foxconn tomorrow.")
    check("抓縮寫與句中大寫的名字", {"EVT", "BOM", "Kevin", "Foxconn"} <= c, c)
    c = ts.candidates("OK so I think the TV and the PC are fine on Monday. Yes.")
    check("常見縮寫、星期、句首大寫不算", c == set(), c)
    check("中文句裡的縮寫也抓（EVTs→EVT）", ts.candidates("這批 EVTs 的良率要再確認") == {"EVT"}, ts.candidates("這批 EVTs 的良率要再確認"))

    now = [1000.0]
    s = ts.TermSuggester(clock=lambda: now[0])
    glossary, dismissed = {"BOM": "物料清單"}, []
    r1 = s.feed("The EVT schedule slipped.", "EVT 時程延後了。", glossary, dismissed)
    r2 = s.feed("EVT EVT EVT again.", "又是 EVT。", glossary, dismissed)
    check("同一句重複不算多次、出現不到 3 句不建議", r1 is None and r2 is None)
    r3 = s.feed("After EVT we start DVT, BOM is ready.", "EVT 之後開始 DVT，物料清單好了。", glossary, dismissed)
    check("第 3 句出現就建議，帶著那句當例句", r3 is not None and r3.terms == ["EVT"] and r3.original.startswith("After EVT"), r3)
    check("建議文字", r3 is not None and "EVT" in r3.text())
    for _ in range(3):
        s.feed("BOM BOM", "", glossary, dismissed)
    check("詞彙表已有的（BOM）不建議", s.current is not None and s.current.terms == ["EVT"])
    s.close()
    for i in range(3):
        s.feed(f"Ask Kevin about DVT {i}.", "", glossary, dismissed)
    check("兩次建議至少隔 2 分鐘", s.current is None)
    now[0] += ts.MIN_GAP_S + 1
    s.feed("Kevin said DVT is fine.", "", glossary, dismissed)
    check("時間到了才建議下一個（出現最多次的）", s.current is not None and s.current.terms[0] in ("Kevin", "DVT"), s.current)
    first = s.current.terms[0]
    for i in range(ts.HIDE_AFTER_SENTENCES):
        s.feed(f"nothing {i}", "", glossary, dismissed)
    check("一直沒理它就自己收起來", s.current is None)
    now[0] += ts.MIN_GAP_S + 1
    s.feed(f"{first} again and {first}.", "", glossary, dismissed)
    check("這次會議建議過的不再建議", s.current is None or s.current.terms[0] != first, s.current)
    s.close()

    s2 = ts.TermSuggester(clock=lambda: now[0])
    for _ in range(3):
        s2.feed("The EVT is late.", "", {}, ["evt"])
    check("按過「不用了」的詞（不分大小寫）不再建議", s2.current is None)

    s3 = ts.TermSuggester(clock=lambda: now[0])
    r = s3.roster(["Kevin Lin (Avex)", "陳美玲", "Mary", "Mary", "X", "Joe"], {"Joe": "Joe"}, [])
    check("名單上的名字一次建議（去括號、去重複、太短的與已有的不要）", r is not None and r.kind == "roster" and r.terms == ["Kevin Lin", "陳美玲", "Mary"], r)
    check("名單建議文字列出人數", r is not None and "3" in r.text())
    s3.close()
    now[0] += ts.MIN_GAP_S + 1
    check("同一份名單不會再建議一次", s3.roster(["Kevin Lin (Avex)", "Mary"], {}, []) is None)
    s3.reset()
    check("新的一場會議重新計數", s3.current is None and not s3._seen)


def section_bridge(L):
    print("B. 字幕視窗：建議列、加入、不用了")
    import test_popup_zorder as pz  # 設定檔導到暫存資料夾
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from app.pipeline import SubtitleItem
    from app.ui_overlay import create_overlay_engine

    cfg_mod = pz.cfg_mod
    L._shared = L.LearnedMemory(Path(tempfile.mkdtemp()) / "learned.json")
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication.instance() or QApplication(sys.argv)
    cfg = cfg_mod.AppConfig()
    cfg.subtitle_mode = False
    cfg.glossary = {"BOM": "物料清單"}
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    def find(name):
        def walk(it):
            for c in it.childItems():
                if c.objectName() == name:
                    return c
                r = walk(c)
                if r is not None:
                    return r
            return None

        return walk(win.contentItem())

    def click(item):
        c = item.mapToScene(QPointF(item.width() / 2, item.height() / 2))
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(c.x()), int(c.y())))
        pz.pump(app, 0.3)

    try:
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        pz.pump(app, 1.0)
        bar = find("termSuggestBar")
        check("有建議列元件、平常不顯示", bar is not None and not bar.isVisible())
        for i in range(3):
            bridge.on_subtitle_update(SubtitleItem(100 + i, "", "en", f"The EVT report number {i} is ready.", f"EVT 報告 {i} 好了。", True))
        pz.pump(app, 0.4)
        check("同一個縮寫出現 3 句 → 顯示建議列", bar is not None and bar.isVisible() and "EVT" in bridge.termSuggestText, bridge.termSuggestText)
        opened = []
        bridge._open_quick_term = lambda o, t, preset: opened.append((o, t, preset))
        acc = find("termSuggestAccept")
        if acc is not None and acc.isVisible():
            click(acc)
        check("按「加入」開快速加詞對話框（預填該詞與例句）", opened and opened[0][2] == "EVT" and "EVT report" in opened[0][0], opened)
        check("按了就收起來", not bar.isVisible() and bridge.termSuggestText == "")

        bridge._suggester._last_shown = -1e9
        bridge.set_chat_roster_info("Microsoft Teams", [], ["Kevin Lin (Avex)", "Mary Wang"])
        pz.pump(app, 0.4)
        check("Teams 名單上的名字 → 建議列", bar.isVisible() and "2" in bridge.termSuggestText, bridge.termSuggestText)
        acc = find("termSuggestAccept")
        click(acc)
        saved = cfg_mod.AppConfig.load().glossary
        check("按「加入」名字直接全部加進專有名詞（存檔）", saved.get("Kevin Lin") == "Kevin Lin" and saved.get("Mary Wang") == "Mary Wang", saved)

        bridge._suggester._last_shown = -1e9
        for i in range(3):
            bridge.on_subtitle_update(SubtitleItem(200 + i, "", "en", f"Send it to Foxconn by {i} pm.", "", True))
        pz.pump(app, 0.4)
        check("名字也會建議（Foxconn）", "Foxconn" in bridge.termSuggestText, bridge.termSuggestText)
        dis = find("termSuggestDismiss")
        click(dis)
        check("按「不用了」收起來並記住（以後不再建議）", bridge.termSuggestText == "" and "Foxconn" in L.shared().dismissed_terms(), L.shared().dismissed_terms())

        bridge._cfg.term_suggest = False
        bridge._suggester.reset()
        bridge._suggester._last_shown = -1e9
        for i in range(3):
            bridge.on_subtitle_update(SubtitleItem(300 + i, "", "en", f"The PVT run {i}.", "", True))
        check("設定關掉就不建議", bridge.termSuggestText == "")
    finally:
        bridge.cleanup()
        win.hide()
        win = None
        pz.pump(app, 0.2)
        engine = None
        bridge.deleteLater()
        app.processEvents()
        bridge = None
        gc.collect()


def main():
    try:
        from app import learning as L
        from app import term_suggest as ts
    except ImportError as exc:
        check("app.term_suggest 存在", False, exc)
        print("TERM_SUGGEST_FAILED")
        return 1
    section_logic(ts)
    if "--logic" not in sys.argv:
        section_bridge(L)
    print("ALL_TERM_SUGGEST_PASSED" if OK else "TERM_SUGGEST_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
