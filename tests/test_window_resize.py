"""v3.9.0 視窗縮放回歸測試：工具列在任何寬度都不能跑到視窗外。

執行：.\\.venv\\Scripts\\python.exe tests\\test_window_resize.py
- 一般模式：所有工具列項目全開（含預設關閉的線上服務），中文／英文介面，
  從最小寬度到 1400 px 逐一縮放，檢查標題列與控制列每個可見控制項都在視窗內、
  字幕區仍保有可讀高度。
- 電影模式：工具列項目全開，從 340 px 起縮放，同樣檢查工具列。
- 截圖：tests/_artifacts/resize_*.png
"""
import gc
import os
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

from PySide6.QtCore import QObject, QPointF  # noqa: E402
from PySide6.QtQuick import QQuickItem, QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)

TOL = 1.0
NORMAL_WIDTHS = [0, 560, 620, 700, 820, 980, 1400]  # 0 = 視窗允許的最小寬度
CINEMA_WIDTHS = [0, 380, 460, 620, 900]


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


def walk(item):
    for c in item.childItems():
        if not c.isVisible() or c.width() <= 0 or c.height() <= 0:
            continue
        yield c
        yield from walk(c)


def squeezed_texts(root_item):
    """可見且有內容的文字被版面擠成寬度 0 時，Qt 不會套用省略號而是整段畫出來（會蓋到旁邊）。"""
    bad = []

    def visit(it):
        for c in it.childItems():
            if not c.isVisible():
                continue
            if c.metaObject().className().startswith("QQuickText") and str(c.property("text") or "").strip():
                if c.width() < 4:
                    bad.append(f"text {str(c.property('text'))[:20]!r} squeezed to width {c.width():.0f}")
            visit(c)

    visit(root_item)
    return bad


def overflow_items(root_item, win_w, win_h):
    """回傳超出視窗的可見葉節點（以文字或型別描述）。"""
    bad = []
    for it in walk(root_item):
        if it.childItems() and any(ch.isVisible() for ch in it.childItems()):
            continue  # 只檢查葉節點（實際看得到的文字、圖示、底框）
        p = it.mapToScene(QPointF(0, 0))
        r = p.x() + it.width()
        b = p.y() + it.height()
        if p.x() < -TOL or r > win_w + TOL or b > win_h + TOL:
            label = it.property("text") or it.objectName() or type(it).__name__
            bad.append(f"{str(label)[:24]!r} x={p.x():.0f}..{r:.0f} y..{b:.0f}")
    return bad


def overlapping_siblings(root_item):
    """控制列／工具列內每一層的可見兄弟項目不可互相重疊（換行後擠在一起也算失敗）。"""
    bad = []

    def rects(parent):
        out = []
        for c in parent.childItems():
            if c.isVisible() and c.width() > 0 and c.height() > 0 and c.opacity() > 0:
                p = c.mapToScene(QPointF(0, 0))
                out.append((c, p.x(), p.y(), p.x() + c.width(), p.y() + c.height()))
        return out

    def visit(parent):
        rs = rects(parent)
        cls = parent.metaObject().className()
        if cls.startswith("QQuickFlow") and rs and parent.height() <= 0:
            bad.append(f"Flow with {len(rs)} items has zero height (layout aborted, anchors inside Flow?)")
        if not (cls.startswith(("QQuickFlow", "QQuickRow")) or parent is root_item):
            for r in rs:
                visit(r[0])
            return
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                a, b = rs[i], rs[j]
                if min(a[3], b[3]) - max(a[1], b[1]) > TOL and min(a[4], b[4]) - max(a[2], b[2]) > TOL:
                    if a[0].z() != b[0].z():
                        continue  # 刻意疊放的層（背景拖曳區、裝飾）
                    la = a[0].property("text") or a[0].objectName() or type(a[0]).__name__
                    lb = b[0].property("text") or b[0].objectName() or type(b[0]).__name__
                    bad.append(f"{str(la)[:16]!r}({a[1]:.0f},{a[2]:.0f}) vs {str(lb)[:16]!r}({b[1]:.0f},{b[2]:.0f})")
        for r in rs:
            visit(r[0])

    visit(root_item)
    return bad


def pump_app(app, sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def hover(bridge):
    """v3.20.1：電影模式滑鼠不在視窗內時工具列會讓出位置（隱藏）；這裡要量工具列排版，假裝滑鼠在視窗內。"""
    bridge._pointer_inside = True
    bridge.pointerInsideChanged.emit()


def cinema_start_checks(app, toolbar_visible_at_start):
    """v3.9.0：直接以電影模式啟動（預設 860x152）時，工具列尚未排版（寬度 0）不可把最小高度撐成 ~324；
    啟動時隱藏工具列、執行中再打開也一樣。回傳是否全部通過。"""
    from app.ui_overlay import create_overlay_engine

    ok = True
    tag = "toolbar on at start" if toolbar_visible_at_start else "toolbar toggled on at runtime"
    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    cfg.subtitle_mode = True
    cfg.subtitle_toolbar_visible = bool(toolbar_visible_at_start)
    want_w, want_h = cfg.subtitle_w, cfg.subtitle_h
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    try:
        pump_app(app, 0.8)
        hover(bridge)
        pump_app(app, 0.8)
        cinema = win.findChild(QQuickItem, "cinemaToolbarCard") or win.contentItem().findChild(QObject, "cinemaToolbarCard")
        if not toolbar_visible_at_start:
            ok &= check(f"cinema start ({tag}): toolbar hidden at start", cinema is not None and not cinema.isVisible())
            h0 = win.height()
            bridge.toggleSubtitleToolbarVisible()
            pump_app(app, 0.8)
            hover(bridge)
            pump_app(app, 0.8)
            ok &= check(f"cinema start ({tag}): toggle does not jump the height", win.height() <= h0 + 40, f"{h0} -> {win.height()}")
        ww, wh = win.width(), win.height()
        print(f"[cinema start, {tag}] window={ww}x{wh} minimumHeight={win.minimumHeight()}")
        ok &= check(f"cinema start ({tag}): toolbar visible", cinema is not None and cinema.isVisible())
        ok &= check(f"cinema start ({tag}): window keeps {want_w}x{want_h} (no ~324 jump)",
                    ww == want_w and abs(wh - want_h) <= 4, f"{ww}x{wh}")
        ok &= check(f"cinema start ({tag}): minimum height is the real toolbar height",
                    win.minimumHeight() <= max(64, cinema.height() + 4 + 26) + 1, f"minH={win.minimumHeight()} toolbar_h={cinema.height():.0f}")
        bad = overflow_items(cinema, ww, wh)
        ok &= check(f"cinema start ({tag}): toolbar inside window", not bad, "; ".join(bad[:6]))
        bridge._flush_geometry()
        ok &= check(f"cinema start ({tag}): persisted subtitle_h not bumped", abs(int(bridge._cfg.subtitle_h) - want_h) <= 4,
                    bridge._cfg.subtitle_h)
        # 窄寬度換行後工具列仍須留在視窗內（最小高度應跟著實際換行高度）
        win.setWidth(340)
        pump_app(app, 0.5)
        ww, wh = win.width(), win.height()
        bad = overflow_items(cinema, ww, wh)
        ok &= check(f"cinema start ({tag}) w={ww}: wrapped toolbar inside window (h={wh})", not bad, "; ".join(bad[:6]))
        sim = win.property("cinemaToolbarH")
        ok &= check(f"cinema start ({tag}) w={ww}: simulated wrap height matches laid-out toolbar",
                    sim is not None and abs(float(sim) - cinema.implicitHeight()) <= 1, f"sim={sim} real={cinema.implicitHeight():.0f}")
        win.grabWindow().save(str(ROOT / "tests" / "_artifacts" / f"resize_cinema_start_{'on' if toolbar_visible_at_start else 'toggled'}.png"))
    finally:
        # 與 verify_v310 相同的釋放順序
        bridge.cleanup()
        win.hide()
        win = None
        pump_app(app, 0.3)
        del engine
        bridge.deleteLater()
        app.processEvents()
        del bridge
        gc.collect()
    return ok


def main() -> int:
    ok = True
    app = QApplication(sys.argv)
    from app.ui_overlay import create_overlay_engine

    (ROOT / "tests" / "_artifacts").mkdir(parents=True, exist_ok=True)
    ok &= cinema_start_checks(app, True)
    ok &= cinema_start_checks(app, False)

    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    for name in list(vars(cfg)):
        if name.startswith(("tb_show_", "sub_tb_show_")) and isinstance(getattr(cfg, name), bool):
            setattr(cfg, name, True)
    cfg.subtitle_mode = False
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def find(name):
        return win.findChild(QQuickItem, name) or win.contentItem().findChild(QObject, name)

    out = ROOT / "tests" / "_artifacts"
    out.mkdir(parents=True, exist_ok=True)
    try:
        pump(1.0)
        header, deck, cinema = find("headerCard"), find("controlDeck"), find("cinemaToolbarCard")
        found = check("toolbar containers found", all(x is not None for x in (header, deck, cinema)))
        ok &= found
        if not found:
            return 1

        for lang in ("zh", "en"):
            bridge.setUiLanguage(lang)
            win.setHeight(520)
            pump(0.5)
            min_w = win.minimumWidth()
            print(f"[normal mode, {lang}] minimumWidth={min_w}")
            ok &= check(f"{lang}: minimum width stays usable (<= 640)", min_w <= 640, min_w)
            for w in NORMAL_WIDTHS:
                win.setWidth(w or min_w)
                pump(0.45)
                ww, wh = win.width(), win.height()
                bad = overflow_items(header, ww, wh) + overflow_items(deck, ww, wh)
                ok &= check(f"{lang} w={ww}: header + controls inside window", not bad, "; ".join(bad[:6]))
                bad = overlapping_siblings(header) + overlapping_siblings(deck) + squeezed_texts(header) + squeezed_texts(deck)
                ok &= check(f"{lang} w={ww}: header + controls do not overlap", not bad, "; ".join(bad[:6]))
                sub_bottom = deck.mapToScene(QPointF(0, deck.height())).y()
                ok &= check(f"{lang} w={ww}: subtitle area keeps >= 60 px", wh - sub_bottom >= 60, f"win_h={wh} deck_bottom={sub_bottom:.0f}")
                if w in (0, 700):
                    win.grabWindow().save(str(out / f"resize_{lang}_{ww}.png"))

            # 最小高度也要容得下換行後的工具列
            win.setWidth(min_w)
            win.setHeight(1)
            pump(0.5)
            ww, wh = win.width(), win.height()
            bad = overflow_items(header, ww, wh) + overflow_items(deck, ww, wh)
            ok &= check(f"{lang}: minimum size {ww}x{wh} keeps controls inside", not bad, "; ".join(bad[:6]))

        bridge.setUiLanguage("zh")
        bridge.toggleSubtitleMode()
        hover(bridge)
        pump(0.8)
        ok &= check("entered cinema mode", bool(bridge.subtitleMode))
        for lang in ("zh", "en"):
            bridge.setUiLanguage(lang)
            win.setHeight(200)
            pump(0.4)
            min_w = win.minimumWidth()
            print(f"[cinema mode, {lang}] minimumWidth={min_w}")
            for w in CINEMA_WIDTHS:
                win.setWidth(w or min_w)
                win.setHeight(220)
                pump(0.45)
                ww, wh = win.width(), win.height()
                if not cinema.isVisible():
                    ok &= check(f"cinema {lang} w={ww}: toolbar visible", False)
                    continue
                bad = overflow_items(cinema, ww, wh)
                ok &= check(f"cinema {lang} w={ww}: toolbar inside window", not bad, "; ".join(bad[:6]))
                bad = overlapping_siblings(cinema) + squeezed_texts(cinema)
                ok &= check(f"cinema {lang} w={ww}: toolbar items do not overlap", not bad, "; ".join(bad[:6]))
                if w in (0, 460):
                    win.grabWindow().save(str(out / f"resize_cinema_{lang}_{ww}.png"))
            # v3.9.0：最小高度改用模擬換行計算，最窄＋最矮時多排工具列仍須完整留在視窗內
            win.setWidth(min_w)
            win.setHeight(1)
            pump(0.5)
            ww, wh = win.width(), win.height()
            bad = overflow_items(cinema, ww, wh)
            ok &= check(f"cinema {lang}: minimum size {ww}x{wh} keeps wrapped toolbar inside", not bad, "; ".join(bad[:6]))
        bridge.setUiLanguage("zh")
    finally:
        # 與 verify_v310 相同的釋放順序（test_same_language 曾在行程結束時偶發 0xC0000409）
        bridge.cleanup()
        win.hide()
        win = None
        pump(0.3)
        del engine
        bridge.deleteLater()
        app.processEvents()
        del bridge
        gc.collect()

    print("ALL_WINDOW_RESIZE_CHECKS_PASSED" if ok else "SOME_WINDOW_RESIZE_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
