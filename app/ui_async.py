"""v3.18：把會卡住畫面的查詢（連網、查模型清單、讀 log）放到背景執行緒跑。

`run_off_ui(fn)` 在背景執行 `fn()`，畫面主執行緒同時跑一個區域事件迴圈（字幕與視窗照常更新、
卡頓監看不會誤報），做完才回傳結果或丟出同一個例外——呼叫端寫法跟直接呼叫一樣。
等待期間顯示忙碌游標，滑鼠鍵盤輸入先排隊（ExcludeUserInputEvents），所以不會在等的時候又點一次。
不是主執行緒或沒有 QApplication 時就直接呼叫 `fn()`。
"""
from __future__ import annotations

import threading
from typing import Callable, TypeVar

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, Qt, QThread, Signal
from PySide6.QtGui import QGuiApplication

T = TypeVar("T")

_depth = 0


class _Done(QObject):
    done = Signal()


def busy() -> bool:
    """是否正有一個 run_off_ui 在等（給呼叫端擋重複點擊）。"""
    return _depth > 0


def on_ui_thread() -> bool:
    app = QCoreApplication.instance()
    return app is not None and QThread.currentThread() is app.thread()


def run_off_ui(fn: Callable[[], T], *, name: str = "ui-offload", wait_cursor: bool = True) -> T:
    global _depth
    if not on_ui_thread():
        return fn()
    box: dict = {}
    relay = _Done()
    loop = QEventLoop()
    relay.done.connect(loop.quit, Qt.ConnectionType.QueuedConnection)

    def work() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — 原樣帶回主執行緒
            box["error"] = exc
        finally:
            relay.done.emit()

    cursor = wait_cursor and isinstance(QCoreApplication.instance(), QGuiApplication)
    if cursor:
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    _depth += 1
    t = threading.Thread(target=work, name=name, daemon=True)
    try:
        t.start()
        loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)  # done 是排隊送來的：先做完也會在這裡收到
        t.join()
    finally:
        _depth -= 1
        if cursor:
            QGuiApplication.restoreOverrideCursor()
    if "error" in box:
        raise box["error"]
    return box["value"]
