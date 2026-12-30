"""v3.13 電影模式手動字級＝以字型為主（自己調字級後自適應關掉，字被視窗切掉）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_cinema_manual_font.py   （真的 QML 視窗，需解鎖螢幕）
- 自適應關閉、字級調大，內容放不下 → 視窗長高到放得下（不切字），不超出螢幕可用範圍
- 視窗貼著螢幕底邊時往上長（底邊不動）
- 自適應開啟時不動視窗（照舊縮字）
- 只長不縮：字級調小不會把視窗縮回去
"""
from __future__ import annotations

import gc
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
import qt_test_screen  # noqa: E402

import app.config as cfg_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="tlt_cinfont_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

from app.pipeline import SubtitleItem  # noqa: E402
from app.ui_overlay import create_overlay_engine  # noqa: E402

ok = True
ZH = "這款耳機上更清楚。所以基本上，就是視覺中那個部分，兩種鏡片影像在此會會聚，並給您那種 3D 的感覺。"
EN = "converge and give you that kind of 3D feel. I'm at least aware of it on the edges of the lenses as well."


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"), flush=True)
    ok &= bool(cond)


def pump(app, sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def find(win, oid):
    def walk(it):
        for c in it.childItems():
            if oid == "list" and "ListView" in c.metaObject().className():
                return c
            r = walk(c)
            if r is not None:
                return r
        return None

    return walk(win.contentItem())


def item(uid, zh, en):
    return SubtitleItem(utterance_id=uid, timestamp="02:30:00", language="en", original=en, translation=zh, is_final=True,
                        speaker_id="spk_1", speaker_name="A", speaker_color="#F472B6")


def fits(lv):
    vp = lv.parentItem()
    return lv.property("contentHeight") <= vp.height() + 1, (round(lv.property("contentHeight")), round(vp.height()))


def scenario(app, label, auto_fit, at_bottom):
    scr = qt_test_screen.test_screen().availableGeometry()  # v3.73：測試視窗開在測試用螢幕時照它算（以前照主螢幕）
    cfg = cfg_mod.AppConfig()
    cfg.config_version = cfg_mod.CONFIG_VERSION
    cfg.close_action = "exit"
    cfg.subtitle_mode = True
    cfg.subtitle_toolbar_visible = True
    cfg.subtitle_font_auto_fit = auto_fit
    cfg.subtitle_max_visible_lines = 2
    cfg.subtitle_font_px = 22
    cfg.subtitle_w, cfg.subtitle_h = 1100, 190
    cfg.subtitle_x = scr.x() + 60
    cfg.subtitle_y = (scr.y() + scr.height() - 190) if at_bottom else scr.y() + 80
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    try:
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        pump(app, 1.0)
        lv = find(win, "list")
        bridge.on_subtitle_update(item(1, ZH, EN))
        bridge.on_subtitle_update(item(2, ZH, EN))
        pump(app, 0.6)
        h0, bottom0 = win.height(), win.y() + win.height()
        if auto_fit:
            bridge.on_subtitle_update(item(3, ZH + ZH, EN + " " + EN))  # 自適應開啟：照舊縮字，不動視窗
            pump(app, 1.2)
            check(f"[{label}] auto-fit on: window height unchanged", abs(win.height() - h0) <= 1, (h0, win.height()))
            return
        bridge.setSubtitleFontPx(39)
        pump(app, 1.2)
        good, detail = fits(lv)
        check(f"[{label}] manual font 39: text fits (window grew, nothing cut)", good, detail)
        check(f"[{label}] window grew", win.height() > h0, (h0, win.height()))
        check(f"[{label}] window stays on screen",
              win.y() >= scr.y() and win.y() + win.height() <= scr.y() + scr.height() + 1,
              (win.y(), win.height(), scr.y(), scr.height()))
        if at_bottom:
            check(f"[{label}] grows upward at the screen bottom (bottom edge kept)",
                  abs(win.y() + win.height() - bottom0) <= 2, (bottom0, win.y() + win.height()))
        else:
            check(f"[{label}] grows downward (top edge kept)", abs(win.y() - cfg.subtitle_y) <= 2, (cfg.subtitle_y, win.y()))
        bridge.on_subtitle_update(item(3, ZH + ZH[:20], EN))
        pump(app, 0.8)
        good, detail = fits(lv)
        check(f"[{label}] a longer next sentence also fits", good, detail)
        h1 = win.height()
        bridge.setSubtitleFontPx(20)
        pump(app, 0.8)
        check(f"[{label}] smaller font does not shrink the window", abs(win.height() - h1) <= 1, (h1, win.height()))
        bridge.setSubtitleFontPx(64)
        pump(app, 1.2)
        check(f"[{label}] huge font capped at the screen height",
              win.height() <= scr.height() and win.y() >= scr.y(), (win.y(), win.height(), scr.height()))
    finally:
        bridge.cleanup()
        win.hide()
        win = None
        pump(app, 0.2)
        engine = None
        bridge.deleteLater()
        app.processEvents()
        bridge = None
        gc.collect()


def main():
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication.instance() or QApplication(sys.argv)
    scenario(app, "top of screen", auto_fit=False, at_bottom=False)
    scenario(app, "screen bottom", auto_fit=False, at_bottom=True)
    scenario(app, "auto-fit", auto_fit=True, at_bottom=False)
    print("ALL_CINEMA_MANUAL_FONT_CHECKS_PASSED" if ok else "SOME_CINEMA_MANUAL_FONT_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
