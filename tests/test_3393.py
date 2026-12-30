"""v3.39.3 測試：提示列的按鈕文字看不到（#68：
建議加入專有名詞的那一列也一樣，字的顏色不明顯）。

原因：四條提示列（專有名詞建議、來源語言不同、隱藏期間 N 句、內顯加速包）的按鈕是沒有指定顏色的 QtQuick Button，
字和底的顏色跟著 Windows 的淺色／深色應用程式模式走，不是 TLT 的配色。Windows 設淺色時按鈕字是深色（#26282a），
「不用了」是沒有底色的按鈕，深色字直接壓在深色的提示列上（對比 1.1），看不到；淺色配色 + Windows 深色時反過來。
開發機一直是深色模式，所以從來沒看到。

這裡開真的 QML 視窗，五種配色 × 一般／電影模式 × Windows 淺色／深色，四條提示列都叫出來：
A 提示列上的每一段文字、每一顆按鈕：字的顏色跟它後面的底色對比 ≥ 4.5（WCAG AA；以前 1.1）。
B Windows 淺色／深色切換：提示列按鈕的字和底不變（顏色來自 TLT 的配色，不是系統）。
C 整個主視窗看得到的按鈕都一樣：字的顏色不跟著系統變；QML 裡沒有不指定顏色的 Button。
D 按鈕還是原本的功能：按「不用了」提示列收起來。
顏色是讀 QML 物件的屬性算的（螢幕鎖著不會畫，也能跑）。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import quick_exit  # noqa: E402  直接結束行程，不跑 DLL 收尾
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

FAILS: list = []
PASSES = 0
MIN_RATIO = 4.5
HINT_BARS = ("termSuggestBar", "langHintBar", "hiddenMissedBar", "igpuHintBar")


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"[PASS] {name}")
    else:
        FAILS.append(name)
        print(f"[FAIL] {name} {detail}"[:900])


def _lum(c):
    def f(v):
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * f(c.red()) + 0.7152 * f(c.green()) + 0.0722 * f(c.blue())


def ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def walk(item):
    yield item
    for ch in item.childItems():
        yield from walk(ch)


def inherits(item, cls):
    mo = item.metaObject()
    while mo:
        if mo.className() == cls:
            return True
        mo = mo.superClass()
    return False


def has_ancestor(item, pred):
    cur = item.parentItem()
    while cur is not None:
        if pred(cur):
            return True
        cur = cur.parentItem()
    return False


def backdrop(item):
    """這個東西後面第一個不透明的色塊（自己的 background，或往上找到的 Rectangle）。"""
    from PySide6.QtGui import QColor
    from PySide6.QtQuick import QQuickItem

    cur = item
    while cur is not None:
        cands = []
        bg = cur.property("background")
        if isinstance(bg, QQuickItem):
            cands.append(bg)
        cands.append(cur)
        for c in cands:
            col = c.property("color")
            if isinstance(col, QColor) and col.alpha() >= 230 and inherits(c, "QQuickRectangle") and c.isVisible():
                return col
        cur = cur.parentItem()
    return None


def text_color(item):
    from PySide6.QtGui import QColor
    from PySide6.QtQuick import QQuickItem

    ci = item.property("contentItem") if inherits(item, "QQuickAbstractButton") else item
    col = ci.property("color") if isinstance(ci, QQuickItem) else None
    return col if isinstance(col, QColor) else None


def label_of(item):
    from PySide6.QtQuick import QQuickItem

    ci = item.property("contentItem")
    t = item.property("text") or (ci.property("text") if isinstance(ci, QQuickItem) else "") or ""
    return (item.objectName() or "?") + "「" + str(t)[:8] + "」"


def main():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv[:1])
    from app import config as cfg_mod
    from app import hotkeys as hk
    from app.term_suggest import Suggestion
    from app.ui_overlay import create_overlay_engine

    hints = QGuiApplication.styleHints()
    original_scheme = hints.colorScheme()

    def pump(n=25):
        for _ in range(n):
            app.processEvents()

    low: list = []       # A：對比不夠
    moved: list = []     # B：提示列按鈕跟著系統變色
    moved_all: list = []  # C：其他按鈕跟著系統變色
    seen_buttons = 0
    seen_texts = 0
    dismiss_ok = True
    try:
        for cinema in (False, True):
            cfg = cfg_mod.AppConfig(subtitle_mode=cinema)
            cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
            engine, bridge = create_overlay_engine(app, cfg)
            win = engine.rootObjects()[0]
            win.show()
            mode = "電影" if cinema else "一般"
            try:
                for skin in cfg_mod.SKIN_PRESETS:
                    bridge._cfg.theme_skin = skin
                    bridge.prefsChanged.emit()
                    bridge._lang_hint = "zh"
                    bridge._igpu_hint = "offer"
                    bridge._missed_chip = 3
                    bridge._suggester.current = Suggestion("term", ["ETA"], "the ETA is Friday", "")
                    bridge.state_changed.emit()
                    colors: dict = {}
                    for scheme in (Qt.ColorScheme.Light, Qt.ColorScheme.Dark):
                        hints.setColorScheme(scheme)
                        pump()
                        where = f"{mode}／{skin}／Windows {'淺色' if scheme == Qt.ColorScheme.Light else '深色'}"
                        bars = [b for b in (win.findChild(QQuickItem, n) for n in HINT_BARS) if b is not None and b.isVisible()]
                        if len(bars) < (3 if cinema else 4):
                            low.append((where, "提示列沒出現", [b.objectName() for b in bars]))
                        for bar in bars:
                            for it in walk(bar):
                                if not it.isVisible():
                                    continue
                                is_btn = inherits(it, "QQuickAbstractButton")
                                is_txt = inherits(it, "QQuickText") and not has_ancestor(it, lambda a: inherits(a, "QQuickAbstractButton"))
                                if not (is_btn or is_txt):
                                    continue
                                fg, bg = text_color(it), backdrop(it)
                                if fg is None or bg is None:
                                    low.append((where, label_of(it), "讀不到顏色"))
                                    continue
                                seen_buttons += is_btn
                                seen_texts += is_txt
                                r = ratio(fg, bg)
                                if r < MIN_RATIO:
                                    low.append((where, label_of(it), f"{fg.name()} on {bg.name()} = {r:.2f}"))
                                if is_btn:
                                    colors.setdefault(("hint", label_of(it)), []).append((fg.name(), bg.name()))
                        for it in walk(win.contentItem()):
                            if not it.isVisible() or not inherits(it, "QQuickAbstractButton"):
                                continue
                            if has_ancestor(it, lambda a: a.objectName() in HINT_BARS):
                                continue
                            fg = text_color(it)
                            if fg is not None:
                                colors.setdefault(("all", label_of(it)), []).append((fg.name(), ""))
                    for (kind, name), vals in colors.items():
                        if len(vals) == 2 and vals[0] != vals[1]:
                            (moved if kind == "hint" else moved_all).append((f"{mode}／{skin}", name, vals))
                # D：按鈕照常作用
                hints.setColorScheme(Qt.ColorScheme.Light)
                bridge._lang_hint = "zh"
                bridge.state_changed.emit()
                pump()
                btn = win.findChild(QQuickItem, "langHintDismiss")
                bar = win.findChild(QQuickItem, "langHintBar")
                if btn is None or bar is None or not bar.isVisible():
                    dismiss_ok = False
                else:
                    btn.clicked.emit()
                    pump()
                    dismiss_ok = dismiss_ok and not bar.isVisible() and bridge.langHintText == ""
            finally:
                try:
                    bridge.cleanup()
                except Exception:  # noqa: BLE001
                    pass
                win.hide()
                engine.deleteLater()
                pump()
                del win, engine, bridge
    finally:
        hints.setColorScheme(original_scheme)

    print("A 提示列的文字和按鈕看得清楚")
    check(f"提示列每段文字、每顆按鈕：字和底的對比 ≥ {MIN_RATIO}（五種配色 × 兩種模式 × Windows 淺色／深色）",
          not low and seen_buttons >= 100 and seen_texts >= 50, f"{len(low)} 處：{low[:6]}（按鈕 {seen_buttons}、文字 {seen_texts}）")
    print(f"    （檢查了按鈕 {seen_buttons} 次、文字 {seen_texts} 次）")
    print("B 顏色來自 TLT 的配色，不是 Windows 的淺色／深色")
    check("Windows 淺色／深色切換：提示列按鈕的字和底不變", not moved, f"{len(moved)} 顆：{moved[:4]}")
    print("C 主視窗其他按鈕")
    check("主視窗看得到的按鈕：字的顏色都不跟著 Windows 淺色／深色變", not moved_all, f"{len(moved_all)} 顆：{moved_all[:4]}")
    qml = (ROOT / "app" / "qml" / "SubtitleOverlay.qml").read_text(encoding="utf-8")
    bare = []
    for m in re.finditer(r"^(\s*)Button \{\n", qml, re.M):
        end = qml.find("\n" + m.group(1) + "}", m.end())
        block = qml[m.end():end]
        if "contentItem" not in block:
            bare.append(qml.count("\n", 0, m.start()) + 1)
    check("QML 裡沒有不指定文字顏色的 Button（要用 StitchPillBtn／HintBtn 或自己給 contentItem）", not bare, f"行號 {bare}")
    print("D 功能不變")
    check("按「不用了」：提示列收起來（兩種模式）", dismiss_ok)

    print(f"\n{PASSES} passed, {len(FAILS)} failed")
    sys.stdout.flush()
    if FAILS:
        quick_exit.end_process(1)
    print("ALL_V3393_PASSED", flush=True)
    quick_exit.end_process(0)


if __name__ == "__main__":
    main()
