"""v3.37 鐵則 U35：程式裡開過的視窗，使用者移動或拉大小過就記住，下次打開在同一個位置、同樣大小。

程式裡打開過的視窗，只要使用者調整過，都記住大小跟位置。

- 每個對話框在自己的 __init__ 呼叫 track(self, "名稱")（測試會檢查 app 裡每一個 QDialog 都有，或在 OWN_MEMORY 裡）。
- 打開（Show）時：有記過就放回記住的位置與大小；記住的位置所在的螢幕已經不在（拔掉、改了排列、換了解析度）
  → 搬到還在的螢幕裡，整個視窗含標題列都看得到，太大就縮到放得下。
- 關掉（Hide）時：位置或大小跟打開時不一樣（使用者動過）才記；沒動過就不寫檔。
- 記在 USER_DATA_DIR\\window_geometry.json（不放 config.json：設定視窗、其他程式碼拿的是設定的副本，存設定時會蓋掉）。
- 只在打開、關掉的那一刻做事，不輪詢（U11）。打開之後 Qt 自己還會把對話框置中一次，所以「打開時的位置」
  在這次事件處理完（單次 0 毫秒）才記，不會把程式自己的置中當成使用者動過。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QObject, QRect, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

from . import safe_file

_log = logging.getLogger(__name__)

# 自己有記位置的視窗（設定欄位 settings_x… 等），不用這裡的機制
OWN_MEMORY = {"SettingsDialog", "DiagnosticsDialog", "TranscriptDrawer"}
TITLE_BAR_PX = 32  # 視窗本體上面還有標題列：搬回螢幕時要留這麼多，標題列才抓得到
EDGE_PX = 8

_store: Optional[Dict[str, List[int]]] = None
_path_override: Optional[Path] = None
_busy = False  # v3.74（#102）：檔案被鎖住、還沒讀到原本記住的位置 → 讀到之前不寫檔


def _path() -> Path:
    if _path_override is not None:
        return _path_override
    from . import config as cfg_mod

    return Path(cfg_mod.USER_DATA_DIR) / "window_geometry.json"


def _read(wait_s: float) -> Dict[str, List[int]]:
    global _busy
    _busy = False
    try:
        data = json.loads(safe_file.read_text(_path(), wait_s))
        return {str(k): [int(v) for v in g][:4] for k, g in data.items() if isinstance(g, list) and len(g) >= 4}
    except safe_file.FileBusy:
        _busy = True
        return {}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _load() -> Dict[str, List[int]]:
    global _store
    if _store is None:
        _store = _read(0.3)
    return _store


def _save() -> None:
    global _store
    if _busy:
        _store = {**_read(0.0), **_load()}
        if _busy:
            _log.warning("window geometry not saved: the file cannot be read now")
            return
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(_load(), ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except OSError as exc:
        _log.warning("window geometry not saved: %s", exc)


def reset_for_tests(path: Optional[Path]) -> None:
    """測試用：換存檔位置並清掉記憶體裡的快取。"""
    global _store, _path_override, _busy
    _store, _path_override, _busy = None, path, False


def saved(key: str) -> Optional[Tuple[int, int, int, int]]:
    g = _load().get(key)
    return tuple(g) if g else None  # type: ignore[return-value]


def fit_to_screens(x: int, y: int, w: int, h: int, min_w: int = 120, min_h: int = 80) -> Tuple[int, int, int, int]:
    """記住的位置放回來之前先檢查：標題列在某個螢幕裡 → 那個螢幕；都不在（螢幕被拔掉）→ 主螢幕置中。
    再把整個視窗（含標題列）收進那個螢幕的可用範圍，太大就縮。"""
    screens = QGuiApplication.screens()
    if not screens:
        return x, y, w, h
    title = QRect(x, y - TITLE_BAR_PX, max(1, w), TITLE_BAR_PX)
    best, best_area = None, 0
    for scr in screens:
        inter = scr.availableGeometry().intersected(title)
        area = inter.width() * inter.height() if not inter.isEmpty() else 0
        if area > best_area:
            best, best_area = scr, area
    lost = best is None or best_area < min(100, w) * 8  # 標題列幾乎看不到＝抓不到，也當成不在
    scr = (QGuiApplication.primaryScreen() or screens[0]) if lost else best
    g = scr.availableGeometry()
    left, top = g.x() + EDGE_PX, g.y() + TITLE_BAR_PX
    right, bottom = g.x() + g.width() - EDGE_PX, g.y() + g.height() - EDGE_PX
    w = max(min_w, min(w, right - left))
    h = max(min_h, min(h, bottom - top))
    if lost:
        x, y = left + (right - left - w) // 2, top + (bottom - top - h) // 2
    x = max(left, min(x, right - w))
    y = max(top, min(y, bottom - h))
    return x, y, w, h


def _geom(w: QWidget) -> Tuple[int, int, int, int]:
    g = w.normalGeometry() if (w.isMaximized() or w.isMinimized()) else w.geometry()
    return g.x(), g.y(), g.width(), g.height()


class _Watcher(QObject):
    def __init__(self, win: QWidget, key: str) -> None:
        super().__init__(win)
        self._key = key
        self._opened: Optional[Tuple[int, int, int, int]] = None

    def eventFilter(self, obj, ev):  # noqa: N802 — Qt 覆寫
        t = ev.type()
        if t == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            restore(obj, self._key)
            self._opened = None
            QTimer.singleShot(0, self, lambda w=obj: self._settled(w))
        elif t == QEvent.Type.Hide and isinstance(obj, QWidget) and obj.isWindow() and self._opened is not None:
            now = _geom(obj)
            if now != self._opened:  # 使用者動過才記
                _load()[self._key] = list(now)
                _save()
            self._opened = None
        return False

    def _settled(self, win: QWidget) -> None:
        if win.isVisible():
            self._opened = _geom(win)


def restore(win: QWidget, key: str) -> bool:
    g = saved(key)
    if not g:
        return False
    fixed = win.minimumSize() == win.maximumSize()
    x, y, w, h = g
    if fixed:
        w, h = win.width(), win.height()
    mw, mh = max(1, win.minimumWidth()), max(1, win.minimumHeight())
    x, y, w, h = fit_to_screens(x, y, w, h, min_w=mw, min_h=mh)
    if fixed:
        win.move(x, y)
    else:
        win.setGeometry(x, y, w, h)
    return True


def track(win: QWidget, key: str = "") -> None:
    """在對話框的 __init__ 裡呼叫。key 空白＝用類別名稱。"""
    key = key or type(win).__name__
    watcher = _Watcher(win, key)
    win.installEventFilter(watcher)
    win.setProperty("tltWindowMemoryKey", key)
