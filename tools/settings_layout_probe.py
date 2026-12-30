"""v3.61 介面語言第二輪：量設定視窗在各種介面語言下，哪些字被截掉（真的 Qt 視窗，鎖螢幕也能跑）。

用法：python tools/settings_layout_probe.py [lang ...] [--scale 150] [--json 檔案]   （預設 zh en de th；--scale＝「全域統一縮放」%，量大字）
- 每一頁都切過去、等版面排好，再看每個看得到的元件：
  - 不換行的 QLabel：最長一行的字寬 > 元件內容寬 → 截字
  - QCheckBox／QRadioButton／QPushButton／QToolButton：sizeHint 寬 > 實際寬 → 截字
  - 每頁的捲動區出現橫向捲軸 → 有東西比視窗寬（要左右捲才看得到）
- 印 LAYOUT <lang> clipped=N hscroll=M，和每一個問題（頁名、元件種類、字的前 40 字）。
- 設定檔用暫存資料夾，不碰使用者的 config.json。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def pump(app, s: float) -> None:
    end = time.monotonic() + s
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def measure(app, dlg, lang: str) -> tuple[list, list]:
    from PySide6.QtWidgets import (QAbstractButton, QCheckBox, QLabel, QPushButton, QRadioButton, QScrollArea,
                                   QTabWidget, QToolButton, QWidget)

    clipped, hscroll = [], []
    tabs = dlg.findChild(QTabWidget)
    pages = range(tabs.count()) if tabs is not None else [None]
    seen = set()
    for i in pages:
        if tabs is not None:
            tabs.setCurrentIndex(i)
            name = tabs.tabText(i)
        else:
            name = "-"
        pump(app, 0.15)
        page = tabs.widget(i) if tabs is not None else dlg
        for sa in page.findChildren(QScrollArea) + ([page] if isinstance(page, QScrollArea) else []):
            sb = sa.horizontalScrollBar()
            if sa.isVisibleTo(dlg) and sb.isVisible() and sb.maximum() > 0:
                vw = sa.viewport().width()
                wide = []
                for w in sa.widget().findChildren(QWidget):
                    if not w.isVisibleTo(dlg) or w.findChildren(QWidget):
                        continue
                    right = w.mapTo(sa.widget(), w.rect().topRight()).x()
                    if w.minimumSizeHint().width() > vw * 0.6 or right > vw + 400:
                        t = w.text() if hasattr(w, "text") else (w.currentText() if hasattr(w, "currentText") else "")
                        wide.append((w.minimumSizeHint().width(), type(w).__name__, w.minimumSizeHint().width(), str(t).replace("\n", " ")[:50]))
                wide.sort(reverse=True)
                hscroll.append((lang, name, f"橫向捲軸 {sb.maximum()} px", wide[:12]))
        for w in page.findChildren(QLabel) + page.findChildren(QAbstractButton):
            if id(w) in seen or not w.isVisibleTo(dlg) or w.width() <= 4:
                continue
            seen.add(id(w))
            text = w.text() if hasattr(w, "text") else ""
            if not text or text.startswith("<") or (isinstance(w, QLabel) and (w.wordWrap() or w.pixmap() is not None and not w.pixmap().isNull())):
                continue
            fm = w.fontMetrics()
            if isinstance(w, QLabel):
                need = max(fm.horizontalAdvance(line) for line in text.replace("&&", "&").split("\n"))
                have = w.contentsRect().width() - 2 * w.margin() - max(0, w.indent())
            elif isinstance(w, (QCheckBox, QRadioButton, QPushButton, QToolButton)):
                need, have = w.sizeHint().width(), w.width()
            else:
                continue
            if need > have + 2:
                kind = type(w).__name__
                clipped.append((lang, name, kind, need - have, text.replace("\n", " ")[:40]))
    return clipped, hscroll


def run(langs: list[str], scale: int = 100) -> dict:
    os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from app import config as cfg_mod
    from app import i18n

    tmp = Path(tempfile.mkdtemp(prefix="tlt_layout_"))
    cfg_mod.USER_DATA_DIR = tmp
    cfg_mod.CONFIG_PATH = tmp / "config.json"
    from app import ui_overlay as uo
    from app.i18n_qt import install_qt_translator

    install_qt_translator(app)

    out = {}
    for lang in langs:
        i18n.set_language(lang)
        cfg = cfg_mod.AppConfig()
        cfg.ui_language = lang
        cfg.font_mode = "global"
        cfg.font_global_scale = scale
        dlg = uo.SettingsDialog(cfg)
        # v3.73：測試視窗會開在測試用螢幕（tests/qt_test_screen）時直接放在那台上：先建在 175 % 主螢幕再搬到 100 % 的螢幕，
        # 字要等換縮放後重排，0.4 秒內量到的有時是舊字寬（test_361 法／西／葡文時好時壞）
        qs = sys.modules.get("qt_test_screen")
        g = qs.test_screen().availableGeometry() if qs is not None else None
        dlg.move((g.x() if g is not None else 0) + 30, (g.y() if g is not None else 0) + 30)
        dlg.show()
        pump(app, 0.4)
        clipped, hscroll = measure(app, dlg, lang)
        out[lang] = {"clipped": clipped, "hscroll": hscroll, "size": (dlg.width(), dlg.height())}
        dlg.hide()
        dlg.deleteLater()
        pump(app, 0.1)
    i18n.set_language("zh")
    return out


def main() -> int:
    args = sys.argv[1:]
    scale = 100
    if "--scale" in args:
        i = args.index("--scale")
        scale = int(args[i + 1])
        del args[i:i + 2]
    out_json = None
    if "--json" in args:
        i = args.index("--json")
        out_json = args[i + 1]
        del args[i:i + 2]
    langs = args or ["zh", "en", "de", "th"]
    res = run(langs, scale)
    if out_json:
        import json

        Path(out_json).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    for lang, r in res.items():
        print(f"LAYOUT {lang} clipped={len(r['clipped'])} hscroll={len(r['hscroll'])} size={r['size']}")
        for c in r["clipped"]:
            print("   ", *c)
        for h in r["hscroll"]:
            print("   ", *h)
    return 0


if __name__ == "__main__":
    sys.exit(main())
