"""Qt Widgets 介面翻譯：對話框／選單顯示時整棵元件樹套用目前語言（記住原文，可隨時切回中文）。"""
from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QRadioButton,
    QAbstractSpinBox,
    QDoubleSpinBox,
    QApplication,
    QComboBox,
    QDialog,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QTableWidget,
    QTabWidget,
    QWidget,
)

from . import i18n

_P = "_i18n_zh_"  # 動態屬性前綴：保存原始中文


_WRAPPED = "_i18n_wrapped_"  # v3.61：自動換行後的文字（比對時換回原本一行的字）
_UNWRAPPED = "_i18n_unwrapped_"
_SHORT = "_i18n_gshort_"  # v3.61：群組標題太寬時只留括號前面那段（整句放在滑鼠提示）
_FULL = "_i18n_gfull_"
WRAP_PROP = "i18n_wrap_px"  # 對話框上的動態屬性：勾選框／選項字比這個寬就換行（像素）


def _swap(obj: QObject, key: str, current: str, setter) -> None:
    """取原文（第一次見到時記下），依目前語言設定顯示文字。"""
    if key == "text" and current and obj.property(_WRAPPED) == current:
        current = obj.property(_UNWRAPPED) or current
    elif key == "gtitle" and current and obj.property(_SHORT) == current:
        current = obj.property(_FULL) or current
    stored = obj.property(_P + key)
    if stored is None:
        if not i18n.has_cjk(current):
            return
        obj.setProperty(_P + key, current)
        stored = current
    elif current not in (stored, i18n.t_en(stored)) and not i18n.is_translation_of(stored, current):
        # 程式執行中改過文字（例如狀態標籤）：以新文字為原文
        if not i18n.has_cjk(current):
            return
        obj.setProperty(_P + key, current)
        stored = current
    want = i18n.t(stored)
    if want != current:
        setter(want)


def _translate_actions(widget: QWidget) -> None:
    for act in widget.actions():
        _swap(act, "text", act.text(), act.setText)
        _swap(act, "tip", act.toolTip(), act.setToolTip)
        sub = act.menu()
        if sub is not None and sub is not widget:
            _translate_widget(sub)


def _translate_widget(w: QWidget) -> None:
    if w.property("i18n_skip"):  # v3.25：上面的字是使用者的資料（字幕裡的寫法、查到的譯名），不是介面文字
        return
    _swap(w, "tip", w.toolTip(), w.setToolTip)
    if w.isWindow():
        _swap(w, "title", w.windowTitle(), w.setWindowTitle)
    if isinstance(w, QMessageBox):
        _swap(w, "text", w.text(), w.setText)
        _swap(w, "info", w.informativeText(), w.setInformativeText)
        for b in w.buttons():
            _swap(b, "text", b.text(), b.setText)
    elif isinstance(w, QLabel):
        _swap(w, "text", w.text(), w.setText)
    elif isinstance(w, QAbstractButton):
        _swap(w, "text", w.text(), w.setText)
    elif isinstance(w, QLineEdit):
        _swap(w, "ph", w.placeholderText(), w.setPlaceholderText)
    elif isinstance(w, QPlainTextEdit):
        _swap(w, "ph", w.placeholderText(), w.setPlaceholderText)
    if isinstance(w, QAbstractSpinBox):
        _swap(w, "special", w.specialValueText(), w.setSpecialValueText)
        if isinstance(w, (QSpinBox, QDoubleSpinBox)):
            _swap(w, "suffix", w.suffix(), w.setSuffix)
    if isinstance(w, QGroupBox):
        _swap(w, "gtitle", w.title(), w.setTitle)
    elif isinstance(w, QTabWidget):
        for i in range(w.count()):
            _swap(w, f"tab{i}", w.tabText(i), lambda s, i=i: w.setTabText(i, s))
    elif isinstance(w, QComboBox):
        for i in range(w.count()):
            _swap(w, f"item{i}", w.itemText(i), lambda s, i=i: w.setItemText(i, s))
    elif isinstance(w, QTableWidget):
        for i in range(w.columnCount()):
            it = w.horizontalHeaderItem(i)
            if it is not None:
                _swap(w, f"hdr{i}", it.text(), it.setText)
        if w.property("i18n_cells"):  # v3.24.1：表格內容是介面文字的表格（離線包清單）才翻；使用者資料（詞彙表、講者）不動
            for r in range(w.rowCount()):
                for c in range(w.columnCount()):
                    it = w.item(r, c)
                    if it is not None:
                        _swap(w, f"cell{r}_{c}", it.text(), it.setText)
    if isinstance(w, QMenu):
        _translate_actions(w)


def wrap_lines(text: str, fm, max_px: int) -> str:
    """把一行字照字寬切成幾行：有空白的語言在空白切；中日韓在字與字之間切；泰文沒有空白時不切（切在字中間會讀錯）。"""
    if "\n" in text or fm.horizontalAdvance(text) <= max_px:
        return text
    lines, cur = [], ""
    tokens = re.findall(r"\S+\s*", text)
    for tok in tokens:
        if fm.horizontalAdvance(cur + tok.rstrip()) <= max_px or not cur:
            cur += tok
            if fm.horizontalAdvance(cur.rstrip()) > max_px and i18n.has_cjk(cur):
                # 一段沒有空白的中日韓文字：在字與字之間切
                piece = ""
                for ch in cur:
                    if fm.horizontalAdvance(piece + ch) > max_px and piece:
                        lines.append(piece.rstrip())
                        piece = ""
                    piece += ch
                cur = piece
            continue
        lines.append(cur.rstrip())
        cur = tok
    if cur.strip():
        lines.append(cur.rstrip())
    return "\n".join(lines)


def wrap_wide_options(root: QWidget, max_px: int) -> int:
    """v3.61（介面語言第二輪，量過：德文設定視窗有一個勾選框 1431 px 寬，整頁要左右捲 864 px）：
    勾選框與選項沒辦法自己換行，字比 max_px 寬就在字與字之間換行；記下原本一行的字，翻譯時照原文比對。回傳換了幾個。"""
    n = 0
    for w in root.findChildren(QAbstractButton):
        if isinstance(w, (QCheckBox, QRadioButton)) and wrap_button(w, max_px):
            n += 1
    return n


def unwrapped_text(w: QAbstractButton) -> str:
    cur = w.text()
    return (w.property(_UNWRAPPED) or cur) if w.property(_WRAPPED) == cur else cur


def wrap_button(w: QAbstractButton, max_px: int) -> bool:
    """勾選框／選項的字照 max_px（只算字，不含勾選方塊）換行；每次都從原本一行的字重算（視窗變寬就少換幾行）。回傳是否有換行。"""
    cur = w.text()
    one = unwrapped_text(w)
    if not one:
        return False
    new = wrap_lines(one, w.fontMetrics(), max(80, max_px))
    if new != one:
        w.setProperty(_UNWRAPPED, one)
        w.setProperty(_WRAPPED, new)
    else:
        w.setProperty(_WRAPPED, None)
    if new != cur:
        w.setText(new)
    return new != one


def fit_group_title(g: QGroupBox, max_px: int) -> bool:
    """群組框的標題不會換行，太長會把整個視窗撐寬：太寬時只顯示括號前面那段，完整的字放在滑鼠提示。回傳是否縮短。"""
    cur = g.title()
    full = (g.property(_FULL) or cur) if g.property(_SHORT) == cur else cur
    fm = g.fontMetrics()
    short = full
    if fm.horizontalAdvance(full) > max_px:
        cut = min([i for i in (full.find("（"), full.find(" (")) if i > 0] or [len(full)])
        short = full[:cut].rstrip()
        if fm.horizontalAdvance(short) > max_px:
            short = fm.elidedText(short, Qt.TextElideMode.ElideRight, max(60, max_px))
    if short != full:
        g.setProperty(_SHORT, short)
        g.setProperty(_FULL, full)
        if not g.toolTip():
            g.setToolTip(full)
    else:
        g.setProperty(_SHORT, None)
    if short != cur:
        g.setTitle(short)
    return short != full


def put(w: QWidget, text: str) -> None:
    """設定標籤或按鈕的字並套用目前的介面語言。視窗打開之後才改的字要用這個：
    自動翻譯只在視窗顯示的那一刻做一次，之後直接 setText 的中文會原樣留在外語介面上（#115）。"""
    w.setText(text)
    _translate_widget(w)


def translate_widget_tree(root: QWidget) -> None:
    _translate_widget(root)
    for child in root.findChildren(QWidget):
        _translate_widget(child)
    px = root.property(WRAP_PROP)
    if px:
        wrap_wide_options(root, int(px))


class _ShowTranslator(QObject):
    """全域事件過濾器：任何對話框、訊息框、選單顯示前套用目前介面語言。"""

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt API)
        if event.type() == QEvent.Type.Show and isinstance(obj, (QDialog, QMenu)):
            try:
                translate_widget_tree(obj)
            except Exception:
                pass
        return False


_filter: _ShowTranslator | None = None


def install_qt_translator(app: QApplication) -> None:
    global _filter
    if _filter is None:
        _filter = _ShowTranslator(app)
        app.installEventFilter(_filter)


def retranslate_open_windows() -> None:
    """切換語言後，立即重新翻譯所有已開啟的視窗。"""
    for w in QApplication.topLevelWidgets():
        if w.isVisible():
            translate_widget_tree(w)
