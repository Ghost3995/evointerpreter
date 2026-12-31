from __future__ import annotations

import copy
import ctypes
import ctypes.wintypes
import dataclasses
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import (
    Property,
    QAbstractListModel,
    QAbstractNativeEventFilter,
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QTextCursor,
    QWindow,
)
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QKeySequenceEdit,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStyle,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import (
    assistant_panel,
    cloud_models,
    config as config_mod,
    feedback,
    helper_dialogs,
    i18n,
    learning,
    meeting_assistant,
    meeting_helper,
    meeting_summary,
    keep_awake,
    meeting_watch,
    peer_view,
    perf,
    perf_check,
    push_to_talk,
    screen_sync,
    two_way,
    ui_async,
    updater,
    video_subs,
    vocab_book,
    voice_out,
    window_memory,
)
from . import hotkeys as hk
from .audio_capture import list_wasapi_devices
from .config import (
    APP_DIR,
    APP_USER_MODEL_ID,
    APP_VERSION,
    BUNDLE_DIR,
    CONFIG_VERSION,
    COPYRIGHT,
    MANUFACTURING_GLOSSARY,
    ONLINE_SERVICES,
    PROJECT_REPO,
    PROVIDER_PRESETS,
    QML_OVERLAY_PATH,
    SKIN_PRESETS,
    SOURCE_LANGUAGES,
    TARGET_LANGUAGES,
    TARGET_SHORT_LABELS,
    TRANSCRIPTS_DIR,
    AppConfig,
    config_busy,
    get_skin_palette,
)
from .diagnostics import LOGS_DIR, get_logger, read_diagnostics_report
from .display_pacing import (
    DEFER_READABLE_MAX_S,
    MAX_EXTRA,
    MERGE_MAX_PARTS,
    MERGE_MAX_W,
    MERGE_WINDOW_S,
    GuidePlan,
    PaceTracker,
    advance_fresh,
    join_text,
    read_weight,
    shift_marks,
)
from .i18n_qt import (
    WRAP_PROP,
    fit_group_title,
    install_qt_translator,
    retranslate_open_windows,
    put as i18n_put,
    translate_widget_tree,
    unwrapped_text,
    wrap_button,
)
from .pipeline import SubtitleItem
from .quick_term import QuickTermDialog
from .recovery import RECOVERY_LOG
from .report_dialog import ReportDialog
from .subtitle_export import export_file as export_subtitle_file
from .subtitle_export import same_text
from .term_suggest import TermSuggester
from .toolbar_layout import NORMAL_TB_KEYS, removable_keys, toolbar_item_fields
from .topmost_guard import TopmostGuard
from .translator import fetch_available_models
from .uia_speakers import find_saved_window_target, inspect_window_under_point

_log = get_logger("tlt.ui")

# v3.22：第三方元件與授權聲明（隨 app 資料夾一起安裝／QuickUpdate）
VOCAB_SPEAK_SPEED = 0.9  # v3.68 生詞本念發音：比平常稍慢，聽得清楚
THIRD_PARTY_NOTICES_PATH = Path(__file__).resolve().parent / "THIRD_PARTY_NOTICES.md"
GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_EX_APPWINDOW = 0x00040000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WM_NCCALCSIZE = 0x0083
WM_SETICON = 0x0080
WM_HOTKEY = 0x0312
WM_MOUSEMOVE = 0x0200
WM_NCMOUSEMOVE = 0x00A0
WM_MOUSELEAVE = 0x02A3
WM_NCMOUSELEAVE = 0x02A2
WM_ENTERSIZEMOVE = 0x0231
WM_EXITSIZEMOVE = 0x0232
WM_POWERBROADCAST = 0x0218
WM_ENDSESSION = 0x0016  # v3.71 (#82)：Windows 關機／登出：當作正常結束（不留「沒有正常結束」的記號）
WM_DISPLAYCHANGE = 0x007E  # v3.71.1 (#83)：螢幕解析度／排列改變（拔插、喚醒），送給每個頂層視窗
WM_DPICHANGED = 0x02E0  # v3.71.1 (#83)：視窗所在螢幕的縮放比例改變
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_APMPOWERSTATUSCHANGE = 0x000A  # v3.55：插拔電源（電池提示）
ICON_SMALL = 0
ICON_BIG = 1
ICON_SMALL2 = 2
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
GCLP_HICON = -14
GCLP_HICONSM = -34
VK_LBUTTON = 0x01
# 全域快捷鍵（v3.8.0 起可自訂）：動作、預設按鍵與熱鍵 id 定義於 app/hotkeys.py 的 HOTKEY_ACTIONS
DWMWA_BORDER_COLOR = 34
DWMWA_COLOR_NONE = 0xFFFFFFFE

user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi
user32.GetWindowLongPtrW.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [ctypes.wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.RegisterHotKey.argtypes = [ctypes.wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
user32.RegisterHotKey.restype = ctypes.wintypes.BOOL
user32.UnregisterHotKey.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = ctypes.wintypes.BOOL
user32.SetWindowPos.argtypes = [
    ctypes.wintypes.HWND,
    ctypes.wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_uint,
]
user32.SetWindowPos.restype = ctypes.wintypes.BOOL
user32.IsZoomed.argtypes = [ctypes.wintypes.HWND]
user32.IsZoomed.restype = ctypes.wintypes.BOOL
user32.MonitorFromWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.DWORD]
user32.MonitorFromWindow.restype = ctypes.wintypes.HMONITOR
user32.LoadImageW.argtypes = [
    ctypes.wintypes.HINSTANCE,
    ctypes.wintypes.LPCWSTR,
    ctypes.wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.wintypes.UINT,
]
user32.LoadImageW.restype = ctypes.wintypes.HANDLE
user32.SendMessageW.argtypes = [
    ctypes.wintypes.HWND,
    ctypes.wintypes.UINT,
    ctypes.wintypes.WPARAM,
    ctypes.wintypes.LPARAM,
]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.GetCursorPos.argtypes = [ctypes.POINTER(ctypes.wintypes.POINT)]
user32.GetCursorPos.restype = ctypes.wintypes.BOOL
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
if hasattr(user32, "SetClassLongPtrW"):
    user32.SetClassLongPtrW.argtypes = [ctypes.wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.SetClassLongPtrW.restype = ctypes.c_ssize_t
HWND_TOPMOST = ctypes.wintypes.HWND(-1)
HWND_NOTOPMOST = ctypes.wintypes.HWND(-2)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020


class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [("rgrc", ctypes.wintypes.RECT * 3), ("lppos", ctypes.c_void_p)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD),
        ("rcMonitor", ctypes.wintypes.RECT),
        ("rcWork", ctypes.wintypes.RECT),
        ("dwFlags", ctypes.wintypes.DWORD),
    ]


def native_style_problems(st: int, ex: int, want_transparent: bool, want_topmost: bool) -> List[str]:
    """v3.72（#86）：Windows 上真的樣式跟程式以為的不一樣的地方（空 = 一致）。
    需求：置頂切一次會整個重套樣式，所以那時一定有一個旗標
    跟 Qt 狀態不合（拿掉 WS_THICKFRAME 就拉不動邊框、留著 WS_EX_TRANSPARENT 就點不到）。"""
    out = []
    if bool(ex & WS_EX_TRANSPARENT) != bool(want_transparent):
        out.append("transparent")
    if not ex & WS_EX_LAYERED:
        out.append("layered")
    if not st & WS_THICKFRAME:
        out.append("thickframe")
    if bool(ex & WS_EX_TOPMOST) != bool(want_topmost):
        out.append("topmost")
    return out


def _apply_win32_window_styles(hwnd: int, always_on_top: bool, click_through: bool = False) -> None:
    """
    讓無邊框 QML 視窗具備標準 Windows 應用視窗樣式（非 WS_POPUP、具 WS_EX_APPWINDOW 與可調整大小框線），
    才能正常出現在 Windows 螢幕排列 / Snap Assist / Win+Tab 視窗挑選器中，並可自由切換最上層置頂。
    """
    if not hwnd:
        return
    st = user32.GetWindowLongPtrW(hwnd, GWL_STYLE)
    ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    new_st = (st & ~WS_POPUP) | WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU
    new_ex = (ex & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW | WS_EX_LAYERED
    if click_through:
        new_ex |= WS_EX_TRANSPARENT
    else:
        new_ex &= ~WS_EX_TRANSPARENT
    user32.SetWindowLongPtrW(hwnd, GWL_STYLE, new_st)
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new_ex)
    try:
        no_border = ctypes.c_uint(DWMWA_COLOR_NONE)
        dwmapi.DwmSetWindowAttribute(ctypes.wintypes.HWND(hwnd), DWMWA_BORDER_COLOR, ctypes.byref(no_border), 4)
    except Exception:
        pass
    z_order = HWND_TOPMOST if always_on_top else HWND_NOTOPMOST
    user32.SetWindowPos(
        hwnd,
        z_order,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )


_HICON_CACHE: dict[int, int] = {}


def _resolve_app_icon_path():
    for cand in (
        BUNDLE_DIR / "app" / "app_icon.ico",
        APP_DIR / "app" / "app_icon.ico",
        APP_DIR / "app_icon.ico",
    ):
        if cand.exists():
            return cand
    return None


def create_app_icon() -> QIcon:
    """建立應用程式多尺寸圖示（優先載入 app_icon.ico，缺失時繪製高對比向量圖示）。"""
    ico_path = _resolve_app_icon_path()
    if ico_path is not None:
        ico = QIcon(str(ico_path))
        if not ico.isNull():
            return ico
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#1E6BFF"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(4, 4, 56, 56, 14, 14)
    painter.setPen(QColor("#FFFFFF"))
    painter.setFont(QFont("Microsoft JhengHei UI", 24, QFont.Weight.Bold))
    painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "譯")
    painter.end()
    return QIcon(pix)


def create_tray_icon() -> QIcon:
    return create_app_icon()


def _apply_win32_window_icon(hwnd: int) -> None:
    """為原生 HWND 寫入 WM_SETICON 與視窗類別圖示，確保工作列縮圖預覽與螢幕分割挑選清單顯示圖示。"""
    if not hwnd:
        return
    ico_path = _resolve_app_icon_path()
    if ico_path is None:
        return
    try:
        big = _HICON_CACHE.get(48)
        if not big:
            big = int(user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 48, 48, LR_LOADFROMFILE) or 0)
            if not big:
                big = int(user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE) or 0)
            if big:
                _HICON_CACHE[48] = big
        small = _HICON_CACHE.get(16)
        if not small:
            small = int(user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE) or 0)
            if small:
                _HICON_CACHE[16] = small
        if big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big)
            if hasattr(user32, "SetClassLongPtrW"):
                user32.SetClassLongPtrW(hwnd, GCLP_HICON, big)
        if small or big:
            use_sm = small or big
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, use_sm)
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL2, use_sm)
            if hasattr(user32, "SetClassLongPtrW"):
                user32.SetClassLongPtrW(hwnd, GCLP_HICONSM, use_sm)
    except Exception as exc:
        _log.debug("Failed to apply Win32 icon to hwnd=%s: %s", hwnd, exc)


DEFAULT_SUBTITLE_FONT = "Microsoft JhengHei UI"
_PREFERRED_SUBTITLE_FONTS = (
    "Microsoft JhengHei UI", "Microsoft JhengHei", "Noto Sans TC", "Noto Sans CJK TC", "Source Han Sans TC",
    "思源黑體", "PMingLiU", "MingLiU", "DFKai-SB", "標楷體", "Noto Serif TC", "Microsoft YaHei UI", "Yu Gothic UI",
)
_font_family_cache: Optional[tuple] = None


def _subtitle_font_families() -> tuple:
    """可顯示繁體中文的字型清單（常用者優先，排除直書 @ 字型），結果快取。"""
    global _font_family_cache
    if _font_family_cache is None:
        try:
            cjk = [f for f in QFontDatabase.families(QFontDatabase.WritingSystem.TraditionalChinese) if not f.startswith("@")]
        except Exception:
            cjk = []
        preferred = [f for f in _PREFERRED_SUBTITLE_FONTS if f in cjk]
        rest = sorted(f for f in cjk if f not in preferred)
        merged = preferred + rest
        if DEFAULT_SUBTITLE_FONT not in merged:
            merged.insert(0, DEFAULT_SUBTITLE_FONT)
        _font_family_cache = tuple(merged[:60])
    return _font_family_cache


def _lang_items(table) -> list:
    """SOURCE_LANGUAGES／TARGET_LANGUAGES 可能是 dict 或 tuple 清單，統一成 [(code, label), ...]。"""
    if isinstance(table, dict):
        return list(table.items())
    return [tuple(x) for x in table]


def _on_session_end() -> None:
    """v3.71 (#82)：Windows 要關機／登出了（WM_ENDSESSION, wParam TRUE），之後行程會直接被結束、aboutToQuit 不一定跑：
    先把「這一場還在跑」的記號拿掉，下次啟動不會說上次沒有正常結束。每個頂層視窗都會收到，重複呼叫沒關係。"""
    try:
        from . import diagnostics

        if diagnostics.RUN_MARKER.exists():
            diagnostics.end_run()
            _log.info("Windows is ending the session; run marker cleared")
    except Exception:  # noqa: BLE001
        pass


class GlobalHotkeyFilter(QAbstractNativeEventFilter):
    def __init__(
        self,
        actions: Optional[Dict[int, object]] = None,
        target_hwnd: int = 0,
        on_pointer=None,
        on_sizemove=None,
        on_power=None,
        on_raw_key=None,
        on_display=None,
    ) -> None:
        """actions：{熱鍵 id: callback}。一律延後到事件迴圈執行，避免在原生訊息處理中開 modal 對話框或重新註冊熱鍵。
        on_power("suspend"／"resume")：WM_POWERBROADCAST（v3.9.0 睡眠喚醒後重接音訊；每個頂層視窗都會收到，呼叫端自行去重）。
        on_display("display"／"dpi")：v3.71.1 (#83) WM_DISPLAYCHANGE（每個頂層視窗都會收到）／主視窗的 WM_DPICHANGED；
        呼叫端自己合併成一次處理。"""
        super().__init__()
        self._actions: Dict[int, object] = dict(actions or {})
        self._pointer_callback = on_pointer
        self._sizemove_callback = on_sizemove
        self._power_callback = on_power
        self._display_callback = on_display
        self._raw_key_callback = on_raw_key  # v3.52 按住說話：放開的那一下（只有按住期間才登記原始輸入）
        self._target_hwnd = int(target_hwnd)

    def set_target_hwnd(self, hwnd: int) -> None:
        self._target_hwnd = int(hwnd)

    def set_actions(self, actions: Dict[int, object]) -> None:
        self._actions = dict(actions)

    def nativeEventFilter(self, eventType, message):
        if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = ctypes.wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                cb = self._actions.get(int(msg.wParam))
                if cb is not None:
                    QTimer.singleShot(0, cb)
                    return True, 0
            if msg.message == push_to_talk.WM_INPUT and self._raw_key_callback is not None:
                try:
                    got = push_to_talk.read_raw_input(int(msg.lParam or 0))  # handle 只在處理這個訊息時有效
                except Exception:  # noqa: BLE001
                    got = None
                if got is not None:
                    rcb = self._raw_key_callback
                    QTimer.singleShot(0, lambda: rcb(got[0], got[1]))
            if msg.message == WM_ENDSESSION and msg.wParam:
                _on_session_end()
            if msg.message == WM_POWERBROADCAST and self._power_callback is not None:
                wp = int(msg.wParam)
                kind = "suspend" if wp == PBT_APMSUSPEND else ("resume" if wp in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC)
                                                               else ("power_status" if wp == PBT_APMPOWERSTATUSCHANGE else ""))
                if kind:
                    pcb = self._power_callback
                    QTimer.singleShot(0, lambda: pcb(kind))
            if self._display_callback is not None and (
                msg.message == WM_DISPLAYCHANGE
                or (msg.message == WM_DPICHANGED and self._target_hwnd and msg.hWnd and int(msg.hWnd) == self._target_hwnd)
            ):
                dcb = self._display_callback
                dkind = "display" if msg.message == WM_DISPLAYCHANGE else "dpi"
                QTimer.singleShot(0, lambda: dcb(dkind))  # 只旁聽，不攔截（Qt 自己也要處理這兩個訊息）
            # 滑鼠移入／移出（事件驅動，不輪詢）：Qt 本身已對視窗啟用 TrackMouseEvent，這裡只旁聽不攔截
            if self._pointer_callback is not None and self._target_hwnd and msg.hWnd and int(msg.hWnd) == self._target_hwnd:
                m = msg.message
                if m == WM_MOUSEMOVE or m == WM_NCMOUSEMOVE:
                    self._pointer_callback(True)
                elif m == WM_MOUSELEAVE or m == WM_NCMOUSELEAVE:
                    self._pointer_callback(False)
            if self._sizemove_callback is not None and self._target_hwnd and msg.hWnd and int(msg.hWnd) == self._target_hwnd:
                if msg.message == WM_ENTERSIZEMOVE:
                    self._sizemove_callback(True)
                elif msg.message == WM_EXITSIZEMOVE:
                    self._sizemove_callback(False)
            if self._target_hwnd and msg.hWnd and int(msg.hWnd) == self._target_hwnd and msg.message == WM_NCCALCSIZE:
                if msg.wParam and user32.IsZoomed(self._target_hwnd):
                    params = _NCCALCSIZE_PARAMS.from_address(int(msg.lParam))
                    mon = user32.MonitorFromWindow(self._target_hwnd, 2)
                    mi = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
                    if user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                        params.rgrc[0] = mi.rcWork
                return True, 0
        return False, 0


HIDDEN_KEEP = 400  # v3.24 記住幾句「自動消失藏起來時的原文」
REVEAL_MIN_CHARS = 2  # 藏起來的那句原文多出這麼多字（字母、數字、漢字）才算講了新的話 → 重新顯示


def _content_len(text: str) -> int:
    return sum(1 for c in (text or "") if c.isalnum())


# v3.71.1 (#84)：標題列「JA → 繁中」的語言標籤只跟著夠長的句子走。來源「自動偵測」時 Whisper 會把很短的一句
# （4 個假名、一個 "Wow."）判成別的語言，標籤就整段掛著錯的語言（講中文卻顯示 JA）。
LANG_BADGE_MIN_UNITS = 5  # 中日韓字一個算一個，其他語言一個字（word）算一個


def lang_units(text: str) -> int:
    n, in_word = 0, False
    for ch in text or "":
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF or 0x3400 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF:
            n += 1
            in_word = False
        elif ch.isalnum():
            if not in_word:
                n += 1
            in_word = True
        else:
            in_word = False
    return n


def lang_badge_should_follow(item, source_language: str) -> bool:
    """這句的語言要不要顯示在標題列。指定了來源語言 → Whisper 就是用那個語言，照舊每句都跟。"""
    if not getattr(item, "language", ""):
        return False
    if (source_language or "auto") != "auto":
        return True
    return lang_units(getattr(item, "original", "")) >= LANG_BADGE_MIN_UNITS


def translation_ok(item) -> bool:
    """定稿的譯文有出來（不是空的、不是「（翻譯失敗…」）。"""
    t = (getattr(item, "translation", "") or "").strip()
    return bool(t) and not t.startswith("（翻譯失敗")


class SubtitleListModel(QAbstractListModel):
    """
    統一管理即時預覽與已定稿字幕（index 0 為最新句子，搭配 QML ListView BottomToTop 固定於底部並向上推進），
    定稿時原地 dataChanged 更新，徹底消除卡片銷毀重建造成的畫面閃動。

    v3.14 顯示節奏（`app/display_pacing.py`，由 OverlayBridge 依設定開啟；預設關閉讓單元測試維持舊行為）：
    - pace_dwell：白字至少留 `need_s()` 秒；新句子還沒有可讀譯文時先不顯示（`_deferred`），
      已有可讀內容就暫時多一行（overflow，QML 淡化），停留時間到再收掉；絕不多於一行。
    - merge_short：同一講者 1 秒內接著講的短句併入同一張卡（`_groups`：卡片 id → 各段原始字幕）。
    計時只用一個 single-shot QTimer 在下一個到期點觸發，不輪詢。
    """

    UtteranceIdRole = Qt.ItemDataRole.UserRole + 1
    OriginalRole = Qt.ItemDataRole.UserRole + 2
    TranslationRole = Qt.ItemDataRole.UserRole + 3
    IsLiveRole = Qt.ItemDataRole.UserRole + 4
    SpeakerIdRole = Qt.ItemDataRole.UserRole + 5
    SpeakerNameRole = Qt.ItemDataRole.UserRole + 6
    SpeakerColorRole = Qt.ItemDataRole.UserRole + 7
    PendingRole = Qt.ItemDataRole.UserRole + 8  # v3.14：尾段預翻譯（橘字）
    OverflowRole = Qt.ItemDataRole.UserRole + 9  # v3.14：講太密時暫時多出的一行（淡化）
    FreshFromRole = Qt.ItemDataRole.UserRole + 10  # v3.14：原文顏色導讀，剛辨識到那段的起點
    GuideMarksRole = Qt.ItemDataRole.UserRole + 11  # v3.22.1：導讀節點 [[原文字元位置, 該走到的時間 epoch 毫秒], ...]
    HiddenRole = Qt.ItemDataRole.UserRole + 12  # v3.24：字幕自動消失＝只把這張卡藏起來（U22）
    AlertRole = Qt.ItemDataRole.UserRole + 13  # v3.44：叫到我／問我／別人的問句（會議小幫手）

    def __init__(self, max_items: int = 3, clock=None) -> None:
        super().__init__()
        self._items: List[SubtitleItem] = []
        self._history: List[SubtitleItem] = []
        self._max_items = max(1, max_items)
        self._clock = clock or time.monotonic
        self.pace_dwell = False
        self.merge_short = False
        self._pacer = PaceTracker()
        self._groups: Dict[int, List[SubtitleItem]] = {}
        self._member_head: Dict[int, int] = {}
        self._final_at: Dict[int, float] = {}
        self._last_touch: Dict[int, float] = {}
        self._finals_seen: set = set()
        self._deferred: Optional[SubtitleItem] = None
        self._deferred_at: Dict[int, float] = {}  # v3.23：等待中的新句子何時開始有可讀譯文
        self._fresh: Dict[int, int] = {}
        # v3.24 字幕自動消失只「藏」卡（隱藏字幕就好，不能讓監聽失效）：
        # _hidden = 藏起來的卡片列 id；_hidden_text = 每一段（含合併卡各段）藏起來時的原文，之後只有講出新的字才叫回畫面
        self._hidden: Dict[int, bool] = {}
        self._hidden_text: Dict[int, str] = {}
        self._guide: Dict[int, GuidePlan] = {}  # v3.23 每張卡的導讀路線（U23：導讀開著每一句都要跑完）
        self._guide_clock = time.time  # QML 用 Date.now()（epoch 毫秒）走路線，這裡也用 epoch
        self._pace_timer = QTimer(self)
        self._pace_timer.setSingleShot(True)
        self._pace_timer.timeout.connect(self._pace_tick)

    def roleNames(self):
        return {
            self.UtteranceIdRole: b"utteranceId",
            self.OriginalRole: b"original",
            self.TranslationRole: b"translation",
            self.IsLiveRole: b"isLive",
            self.SpeakerIdRole: b"speakerId",
            self.SpeakerNameRole: b"speakerName",
            self.SpeakerColorRole: b"speakerColor",
            self.PendingRole: b"pending",
            self.OverflowRole: b"overflow",
            self.FreshFromRole: b"freshFrom",
            self.GuideMarksRole: b"guideMarks",
            self.HiddenRole: b"hiddenByClear",
            self.AlertRole: b"alert",
        }

    def _all_roles(self) -> list:
        return [
            self.UtteranceIdRole,
            self.OriginalRole,
            self.TranslationRole,
            self.IsLiveRole,
            self.SpeakerIdRole,
            self.SpeakerNameRole,
            self.SpeakerColorRole,
            self.PendingRole,
            self.FreshFromRole,
            self.GuideMarksRole,
            self.HiddenRole,
            self.AlertRole,
        ]

    def rowCount(self, parent=QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._items)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._items)):
            return None
        it = self._items[index.row()]
        if role == self.UtteranceIdRole:
            return it.utterance_id
        if role == self.OriginalRole:
            return it.original
        if role == self.TranslationRole:
            return it.translation
        if role == self.IsLiveRole:
            return not it.is_final
        if role == self.SpeakerIdRole:
            return it.speaker_id
        if role == self.SpeakerNameRole:
            return it.speaker_name
        if role == self.SpeakerColorRole:
            return it.speaker_color
        if role == self.PendingRole:
            return "" if it.is_final else it.pending
        if role == self.OverflowRole:
            return index.row() >= self._max_items
        if role == self.FreshFromRole:
            return 0 if it.is_final else int(self._fresh.get(it.utterance_id, 0))
        if role == self.GuideMarksRole:
            plan = self._guide.get(it.utterance_id)
            return [[float(i), float(t) * 1000.0] for i, t in plan.knots] if plan else []
        if role == self.HiddenRole:
            return it.utterance_id in self._hidden
        if role == self.AlertRole:
            return getattr(it, "alert", "") or ""
        return None

    # ------------------------------------------------------------ 共用小工具
    def set_pacing(self, pace_dwell: bool, merge_short: bool) -> None:
        self.pace_dwell = bool(pace_dwell)
        self.merge_short = bool(merge_short)
        if not self.pace_dwell:
            self._flush_deferred(force=True)
            self._trim_to(self._max_items)
        self._rearm()

    @staticmethod
    def _compose(parts: List[SubtitleItem]) -> SubtitleItem:
        if len(parts) == 1:
            return parts[0]
        orig, tr = "", ""
        marks: tuple = ()
        for p in parts:
            orig = join_text(orig, p.original)
            tr = join_text(tr, p.translation)
            if not p.is_final:  # 合併卡：還在辨識的那句的導讀節點，位置往後挪到它在整張卡裡的位置
                marks = marks + shift_marks(p.word_marks, len(orig) - len(p.original))
        last = parts[-1]
        return dataclasses.replace(
            parts[0],
            original=orig,
            translation=tr,
            word_marks=marks,
            is_final=all(p.is_final for p in parts),
            pending="" if last.is_final else last.pending,
            t_end=last.t_end or parts[0].t_end,
            alert=max((p.alert for p in parts), key=lambda a: ALERT_RANK.get(a, 0)),  # v3.44：合併卡留最重要的提示
        )

    @staticmethod
    def _readable(it: SubtitleItem) -> bool:
        return bool(it.is_final or (it.translation or "").strip() or (it.pending or "").strip())

    def _row_of(self, utt_id: int) -> int:
        for row, ex in enumerate(self._items):
            if ex.utterance_id == utt_id:
                return row
        return -1

    def correct_text(self, utt_id: int, original: str, translation: str) -> bool:
        """v3.15：使用者在「修正這句」改好的文字直接換到畫面上的字幕卡（合併卡改整張）。"""
        row = self._row_of(self._member_head.get(utt_id, utt_id))
        if row < 0:
            return False
        it = self._items[row]
        fixed = dataclasses.replace(it, original=original or it.original, translation=translation or it.translation, pending="")
        self._items[row] = fixed
        head = fixed.utterance_id
        if head in self._groups:
            self._groups[head] = [fixed]
        self._plan_guide(head, fixed)
        idx = self.index(row, 0)
        self.dataChanged.emit(idx, idx, self._all_roles())
        return True

    def _forget_row(self, it: SubtitleItem) -> None:
        head = it.utterance_id
        for p in self._groups.pop(head, []):
            self._member_head.pop(p.utterance_id, None)
        self._final_at.pop(head, None)
        self._last_touch.pop(head, None)
        self._fresh.pop(head, None)
        self._guide.pop(head, None)

    def _settle_older_guides(self, keep: int) -> None:
        """v3.24 一次只有一句在導讀：新的一句開始，畫面上其他還在跑的導讀立刻補滿（隱藏恢復時下一句已經在導讀，上一句的導讀還在慢慢跑）。"""
        now = self._guide_clock()
        for row, it in enumerate(self._items):
            plan = self._guide.get(it.utterance_id)
            if it.utterance_id == keep or plan is None or plan.settled:
                continue
            plan.settle(now)
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, [self.GuideMarksRole])

    def _plan_guide(self, head: int, disp: SubtitleItem) -> None:
        plan = self._guide.get(head)
        if plan is None:
            plan = self._guide[head] = GuidePlan()
        plan.update(disp.original, () if disp.is_final else (disp.word_marks or ()), int(self._fresh.get(head, 0)),
                    disp.is_final, self._guide_clock())

    def _remove_row(self, row: int) -> None:
        self.beginRemoveRows(QModelIndex(), row, row)
        it = self._items.pop(row)
        self.endRemoveRows()
        self._hidden.pop(it.utterance_id, None)
        self._forget_row(it)

    def _emit_overflow(self) -> None:
        if self._items:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._items) - 1, 0), [self.OverflowRole])

    def _set_row(self, row: int, disp: SubtitleItem, now: float) -> None:
        old = self._items[row]
        head = disp.utterance_id
        if old.utterance_id == head and old.original != disp.original:
            self._fresh[head] = advance_fresh(self._fresh.get(head, 0), old.original, disp.original)
        if old.utterance_id != head:
            self._guide.pop(old.utterance_id, None)
        self._plan_guide(head, disp)
        self._items[row] = disp
        self._last_touch[head] = now
        if disp.is_final:
            self._final_at.setdefault(head, now)
        else:
            self._final_at.pop(head, None)
        idx = self.index(row, 0)
        self.dataChanged.emit(idx, idx, self._all_roles())

    def _remaining(self, it: SubtitleItem, now: float) -> float:
        """這張白字卡還要留多久才可以被擠掉（秒）；未定稿或停用時為 0。"""
        if not self.pace_dwell or not it.is_final or it.utterance_id in self._hidden:
            return 0.0  # v3.24：藏起來的卡沒人在看，不擋新句子
        t0 = self._final_at.get(it.utterance_id)
        if t0 is None:
            return 0.0
        return self._pacer.need_s(now, it.translation or it.original) - (now - t0)

    def _trim_to(self, limit: int) -> None:
        changed = False
        while len(self._items) > limit:
            self._remove_row(len(self._items) - 1)
            changed = True
        if changed:
            self._emit_overflow()

    # ------------------------------------------------------------ 計時（single-shot，不輪詢）
    def _rearm(self) -> None:
        now = self._clock()
        waits = []
        if self.pace_dwell and self._items and (len(self._items) > self._max_items or self._deferred is not None):
            waits.append(self._remaining(self._items[-1], now))
            d = self._deferred
            if d is not None and self._readable(d):
                waits.append(DEFER_READABLE_MAX_S - (now - self._deferred_at.get(d.utterance_id, now)))
        if not waits:
            self._pace_timer.stop()
            return
        self._pace_timer.start(max(30, int(max(0.0, min(waits)) * 1000) + 20))

    def _pace_tick(self) -> None:
        now = self._clock()
        changed = False
        while len(self._items) > self._max_items and self._remaining(self._items[-1], now) <= 0:
            self._remove_row(len(self._items) - 1)
            changed = True
        if changed:
            self._emit_overflow()
        self._flush_deferred()
        self._rearm()

    def _flush_deferred(self, force: bool = False) -> None:
        d = self._deferred
        if d is None:
            return
        now = self._clock()
        if self._readable(d):
            self._deferred_at.setdefault(d.utterance_id, now)
        waited = now - self._deferred_at.get(d.utterance_id, now)
        if (force or len(self._items) < self._max_items or self._remaining(self._items[-1], now) <= 0
                or (self._readable(d) and waited >= DEFER_READABLE_MAX_S)):
            # v3.23：舊白字讀完、或新句子有譯文後等滿 DEFER_READABLE_MAX_S → 換上（不再多一行，句數是使用者的設定）
            self._deferred = None
            self._deferred_at.pop(d.utterance_id, None)
            self._place(d, now)

    # ------------------------------------------------------------ 公開操作
    def hide_visible(self) -> None:
        """v3.22／v3.24 字幕自動消失：只把畫面上的卡藏起來。
        卡片、排隊、合併、導讀、逐字稿全部照常運作——跟沒開自動消失時一模一樣，差別只在畫面看不到。
        3.23 是把卡拿掉，之後那張卡再收到更新（譯文晚到、定稿）就被當成新卡叫回來，新的一句被併進去或排在後面等，
        看起來像第一句沒聽到。現在：藏起來的卡收到更新照樣更新但保持隱藏；只有同一句講出新的字（原文多 REVEAL_MIN_CHARS 字以上）
        才重新顯示；藏起來的卡不擋新句子（不用等最短停留）也不會被併入新句子。"""
        for row, it in enumerate(self._items):
            self._hidden[it.utterance_id] = True
            self._hidden_text[it.utterance_id] = it.original or ""
            for p in self._groups.get(it.utterance_id, []):
                self._hidden_text[p.utterance_id] = p.original or ""
            plan = self._guide.get(it.utterance_id)
            if plan is not None:
                plan.settle(self._guide_clock())
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, [self.HiddenRole, self.GuideMarksRole])
        while len(self._hidden_text) > HIDDEN_KEEP:
            self._hidden_text.pop(next(iter(self._hidden_text)))
        self._flush_deferred(force=True)  # 排隊中還沒顯示過的那句（新的一句）馬上出來
        self._rearm()

    def visible_count(self) -> int:
        return sum(1 for it in self._items if it.utterance_id not in self._hidden)

    def visible_unfinished(self) -> bool:
        """v3.37（#60）：畫面上還有沒講完、或譯文還沒到的那句（未定稿或有預翻譯的橘字）。"""
        for it in self._items:
            if it.utterance_id in self._hidden:
                continue
            for p in self._groups.get(it.utterance_id) or [it]:
                if not p.is_final or (p.pending or "").strip():
                    return True
        return False

    def _reveal_if_new_words(self, uid: int, original: str) -> Optional[bool]:
        """藏起來的那句又收到更新：講出新的字 → 重新顯示（True）；只是譯文／定稿／講者名稱 → 保持隱藏（False）；沒藏 → None。"""
        old = self._hidden_text.get(uid)
        if old is None:
            return None
        if _content_len(original) - _content_len(old) < REVEAL_MIN_CHARS:
            return False
        self._hidden_text.pop(uid, None)
        row_id = self._member_head.get(uid, uid)
        if self._hidden.pop(row_id, None):
            for q in self._groups.get(row_id, []):
                self._hidden_text.pop(q.utterance_id, None)
            self._hidden_text.pop(row_id, None)
        return True

    def catch_up(self) -> None:
        """v3.23：視窗從隱藏恢復：隱藏期間沒人看，白字卡的最短停留不用再等，直接只留最新的幾句（不補播舊句）。"""
        self._flush_deferred(force=True)
        self._trim_to(self._max_items)
        if self._items:  # 只有最新那句可以繼續導讀
            self._settle_older_guides(self._items[0].utterance_id)
        self._rearm()

    def set_max_items(self, max_items: int) -> None:
        self._max_items = max(1, max_items)
        self._trim_to(self._max_items)
        # 若保留的歷史快取有足夠舊句，放寬顯示句數時立即補回（切換回一般模式或調大句數即時可見）
        shown = {it.utterance_id for it in self._items} | set(self._member_head)
        if self._deferred is not None:
            shown.add(self._deferred.utterance_id)
        for h in self._history:
            if len(self._items) >= self._max_items:
                break
            if h.utterance_id in shown or h.utterance_id in self._hidden_text:
                continue
            row = len(self._items)
            self.beginInsertRows(QModelIndex(), row, row)
            self._items.append(h)
            self.endInsertRows()
            shown.add(h.utterance_id)
        self._emit_overflow()
        self._rearm()

    def _map_items(self, fn) -> None:
        """套用 fn（回傳新 SubtitleItem 或 None）到歷史、合併卡的各段、暫存句與畫面卡片。"""
        for i, ex in enumerate(self._history):
            new = fn(ex)
            if new is not None:
                self._history[i] = new
        if self._deferred is not None:
            new = fn(self._deferred)
            if new is not None:
                self._deferred = new
        for head, parts in self._groups.items():
            for i, p in enumerate(parts):
                new = fn(p)
                if new is not None:
                    parts[i] = new
        for row, ex in enumerate(self._items):
            parts = self._groups.get(ex.utterance_id)
            new = self._compose(parts) if parts else fn(ex)
            if new is not None and new != ex:
                self._items[row] = new
                idx = self.index(row, 0)
                self.dataChanged.emit(idx, idx, [self.SpeakerIdRole, self.SpeakerNameRole, self.SpeakerColorRole])

    def update_speaker_name(self, speaker_id: str, new_name: str) -> None:
        if not speaker_id:
            return
        self._map_items(lambda ex: dataclasses.replace(ex, speaker_name=new_name)
                        if ex.speaker_id == speaker_id and ex.speaker_name != new_name else None)

    def reassign_speaker(self, src_id: str, dst_id: str, name: str, color: str) -> None:
        """v3.11：語者合併後，把 src 的字幕卡（含歷史快取）改成 dst 的 id／名稱／顏色；dst 自己的卡也更新名稱。"""
        if not src_id or not dst_id:
            return

        def fix(ex: SubtitleItem) -> Optional[SubtitleItem]:
            if ex.speaker_id not in (src_id, dst_id):
                return None
            if ex.speaker_id == dst_id and ex.speaker_name == name and ex.speaker_color == color:
                return None
            return dataclasses.replace(ex, speaker_id=dst_id, speaker_name=name, speaker_color=color)

        self._map_items(fix)

    def remove_utterance(self, utterance_id: int) -> None:
        """移除尚未定稿的字幕卡（雙向對話判定為回音時）；已定稿的不動。"""
        self._history = [h for h in self._history if h.utterance_id != utterance_id or h.is_final]
        if self._deferred is not None and self._deferred.utterance_id == utterance_id:
            self._deferred = None
        head = self._member_head.get(utterance_id, utterance_id if utterance_id in self._groups else None)
        if head is not None:  # 合併卡裡的一段（含第一段）：只拿掉那段
            parts = self._groups[head]
            part = next((p for p in parts if p.utterance_id == utterance_id), None)
            if part is not None and not part.is_final:
                parts = [p for p in parts if p is not part]
                for p in self._groups.pop(head):
                    self._member_head.pop(p.utterance_id, None)
                new_head = parts[0].utterance_id
                if len(parts) > 1:
                    self._groups[new_head] = parts
                    for p in parts[1:]:
                        self._member_head[p.utterance_id] = new_head
                row = self._row_of(head)
                if row >= 0:
                    if new_head != head:
                        self._final_at.pop(head, None)
                        self._last_touch.pop(head, None)
                    self._set_row(row, self._compose(parts), self._clock())
        else:
            row = self._row_of(utterance_id)
            if row >= 0 and not self._items[row].is_final:
                self._remove_row(row)
                self._emit_overflow()
        self.set_max_items(self._max_items)  # 從歷史快取補回較舊的句子

    def upsert(self, item: SubtitleItem) -> None:
        now = self._clock()
        replaced_hist = False
        for h_idx, hex_it in enumerate(self._history):
            if hex_it.utterance_id == item.utterance_id:
                if hex_it.is_final and not item.is_final:
                    return
                merged_hist = SubtitleItem(
                    utterance_id=item.utterance_id,
                    timestamp=item.timestamp,
                    language=item.language,
                    original=item.original or hex_it.original,
                    translation=item.translation if item.translation else hex_it.translation,
                    is_final=item.is_final or hex_it.is_final,
                    speaker_id=item.speaker_id or hex_it.speaker_id,
                    speaker_name=item.speaker_name or hex_it.speaker_name,
                    speaker_color=item.speaker_color or hex_it.speaker_color,
                    t_start=item.t_start or hex_it.t_start,
                    t_end=item.t_end or hex_it.t_end,
                    pending="" if item.is_final else item.pending,
                    word_marks=() if item.is_final else item.word_marks,
                    alert=item.alert or hex_it.alert,  # v3.44：同一句再送一次（改名、修正）提示不能掉
                )
                self._history[h_idx] = merged_hist
                item = merged_hist
                replaced_hist = True
                break
        if not replaced_hist:
            self._history.insert(0, item)
            if len(self._history) > 12:
                self._history = self._history[:12]

        uid = item.utterance_id
        revealed = self._reveal_if_new_words(uid, item.original)
        if revealed is False and self._row_of(self._member_head.get(uid, uid)) < 0:
            return  # v3.24：藏起來後已被擠出畫面的卡，晚到的譯文／定稿只記在歷史，不再插回畫面（3.23 會擋住下一句）
        if item.is_final and uid not in self._finals_seen:
            self._finals_seen.add(uid)
            if len(self._finals_seen) > 400:
                self._finals_seen = set(sorted(self._finals_seen)[-200:])
            self._pacer.note(now, item.translation or item.original)

        head = self._member_head.get(uid)
        if head is not None:  # 合併卡的一段更新
            parts = self._groups[head]
            for i, p in enumerate(parts):
                if p.utterance_id == uid:
                    if p.is_final and not item.is_final:
                        return
                    parts[i] = item
            row = self._row_of(head)
            if row >= 0:
                self._set_row(row, self._compose(parts), now)
            self._rearm()
            return

        if self._deferred is not None and self._deferred.utterance_id == uid:
            self._deferred = item
            self._flush_deferred()
            self._rearm()
            return

        row = self._row_of(uid)
        if row >= 0:
            ex = self._items[row]
            parts = self._groups.get(uid)
            base = parts[0] if parts else ex
            if base.is_final and not item.is_final:
                return
            if parts:
                parts[0] = item
                disp = self._compose(parts)
            else:
                disp = item
            self._set_row(row, disp, now)
            self._rearm()
            return

        if self.merge_short and self._try_merge(item, now):
            self._rearm()
            return
        self._insert(item, now)
        self._rearm()

    @staticmethod
    def _same_lang(it: SubtitleItem) -> bool:
        return bool(it.original.strip()) and it.original.strip() == (it.translation or "").strip()

    def _try_merge(self, item: SubtitleItem, now: float) -> bool:
        if not self._items or self._deferred is not None:
            return False
        top = self._items[0]
        head = top.utterance_id
        if head in self._hidden:  # v3.24：新的一句不併進藏起來的卡
            return False
        if (head >= two_way.ME_UTT_OFFSET) != (item.utterance_id >= two_way.ME_UTT_OFFSET):
            return False
        if (top.speaker_id or "") != (item.speaker_id or ""):
            return False
        # 不同語言、或其中一句是同語言（原文＝譯文，卡片只顯示一行）時不合併，否則「Hello」＋「大家好」會變成「Hello 大家好」
        if (top.language or "") != (item.language or "") or self._same_lang(top) != self._same_lang(item):
            return False
        parts = self._groups.get(head) or [top]
        if len(parts) >= MERGE_MAX_PARTS:
            return False
        if now - self._last_touch.get(head, -1e9) > MERGE_WINDOW_S:
            return False
        if read_weight(top.translation or top.original) > MERGE_MAX_W:
            return False
        parts = parts + [item]
        self._groups[head] = parts
        for p in parts:
            self._member_head[p.utterance_id] = head
        self._member_head.pop(head, None)  # 卡片本身的 id 不算成員
        self._set_row(0, self._compose(parts), now)
        return True

    def _insert(self, item: SubtitleItem, now: float) -> None:
        if self.pace_dwell and len(self._items) >= self._max_items:
            # 先收掉已經看夠的多出行
            while len(self._items) > self._max_items and self._remaining(self._items[-1], now) <= 0:
                self._remove_row(len(self._items) - 1)
            if len(self._items) >= self._max_items and self._remaining(self._items[-1], now) > 0:
                # 舊白字還沒讀完：新句子先等（v3.23 起有可讀譯文也一樣，最多等 DEFER_READABLE_MAX_S），
                # 畫面行數永遠不超過使用者設定的句數；已經有一句在等時，那句馬上換上（絕不落後超過一句）
                old = self._deferred
                self._deferred = item
                if old is not None and old.utterance_id != item.utterance_id:
                    self._deferred_at.pop(old.utterance_id, None)
                    self._place(old, now)
                if self._readable(item):
                    self._deferred_at.setdefault(item.utterance_id, now)
                self._rearm()
                return
        self._place(item, now)

    def _place(self, item: SubtitleItem, now: float, extra: bool = False) -> None:
        limit = self._max_items + (MAX_EXTRA if extra else 0)
        while len(self._items) >= limit:
            self._remove_row(len(self._items) - 1)
        # 新語句固定插入底部（index 0），舊句子自然往上推
        self.beginInsertRows(QModelIndex(), 0, 0)
        self._guide.pop(item.utterance_id, None)
        self._plan_guide(item.utterance_id, item)  # 一出現就是定稿（接話時被擋著等）也從頭跑一次
        self._items.insert(0, item)
        self.endInsertRows()
        self._settle_older_guides(item.utterance_id)
        self._last_touch[item.utterance_id] = now
        if item.is_final:
            self._final_at.setdefault(item.utterance_id, now)
        self._emit_overflow()


class RecentIds:
    """v3.18：只記得最近 `cap` 個 id 的集合（先進先出）。4 小時以上的會議不讓「已定稿／已記錄」一直長；
    很久以前的句子不會再收到未定稿更新。"""

    def __init__(self, cap: int = 2000) -> None:
        self._cap = max(1, int(cap))
        self._d: Dict[int, None] = {}

    def add(self, key: int) -> None:
        if key in self._d:
            return
        self._d[key] = None
        if len(self._d) > self._cap:
            for old in list(self._d)[: len(self._d) - self._cap]:
                del self._d[old]

    def __contains__(self, key: object) -> bool:
        return key in self._d

    def __len__(self) -> int:
        return len(self._d)

    def clear(self) -> None:
        self._d.clear()


def build_dialog_stylesheet(skin_id: str, ui_font_px: int = 13) -> str:
    """依據 Stitch 多皮膚色彩系統統一產生所有設定與輔助視窗 QSS。"""
    p = get_skin_palette(skin_id)
    f = max(10, int(ui_font_px))
    f_sm = max(10, f - 1)
    min_h = max(22, f + 10)
    return f"""
        QDialog, QScrollArea, QWidget {{
            background-color: {p['bg_base']};
            color: {p['text_primary']};
            font-family: 'Microsoft JhengHei UI';
            font-size: {f}px;
        }}
        QToolTip {{
            background-color: {p['bg_header']};
            color: {p['text_primary']};
            border: 1px solid {p['accent']};
            border-radius: 6px;
            padding: 7px 10px;
            font-family: 'Microsoft JhengHei UI';
            font-size: {f_sm}px;
        }}
        QTabWidget::pane {{
            border: 1px solid {p['border']};
            border-radius: 8px;
            background: {p['bg_header']};
        }}
        QTabBar::tab {{
            background: {p['bg_pill']};
            color: {p['text_secondary']};
            border: 1px solid {p['border_subtle']};
            padding: 8px 16px;
            border-top-left-radius: 7px;
            border-top-right-radius: 7px;
            margin-right: 3px;
            font-size: {f}px;
        }}
        QTabBar::tab:selected {{
            background: {p['accent_deep']};
            color: {p['accent_text']};
            border-color: {p['accent']};
            font-weight: bold;
        }}
        QGroupBox {{
            border: 1px solid {p['border']};
            border-radius: 8px;
            margin-top: 10px;
            padding-top: 14px;
            font-weight: bold;
            color: {p['accent']};
            font-size: {f}px;
        }}
        QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 5px; }}
        QLabel {{ color: {p['text_primary']}; font-size: {f}px; }}
        QCheckBox {{ spacing: 8px; color: {p['text_primary']}; font-size: {f}px; }}
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
            background-color: {p['bg_pill']};
            color: {p['text_primary']};
            border: 1px solid {p['border']};
            border-radius: 6px;
            padding: 5px 8px;
            min-height: {min_h}px;
            font-size: {f}px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {p['bg_header']};
            color: {p['text_primary']};
            border: 1px solid {p['border']};
            selection-background-color: {p['accent_deep']};
            selection-color: {p['accent_text']};
        }}
        QPlainTextEdit, QTableWidget {{
            background-color: {p['bg_card']};
            color: {p['text_primary']};
            gridline-color: {p['border_subtle']};
            border: 1px solid {p['border']};
            border-radius: 8px;
            padding: 6px;
            font-size: {f}px;
        }}
        QHeaderView::section {{
            background-color: {p['bg_pill']};
            color: {p['text_secondary']};
            padding: 6px;
            border: none;
            border-bottom: 1px solid {p['border']};
            font-weight: bold;
            font-size: {f}px;
        }}
        QProgressBar {{
            background-color: {p['bg_base']};
            color: {p['text_primary']};
            border: 1px solid {p['border']};
            border-radius: 5px;
            text-align: center;
            min-height: 18px;
            font-size: {f_sm}px;
        }}
        QProgressBar::chunk {{ background-color: {p['accent_deep']}; border-radius: 4px; }}
        QPushButton {{
            background-color: {p['bg_pill']};
            color: {p['text_primary']};
            border: 1px solid {p['border']};
            border-radius: 7px;
            padding: 6px 14px;
            font-size: {f}px;
        }}
        QPushButton:hover {{
            background-color: {p['bg_pill_hover']};
            border-color: {p['accent']};
        }}
        QPushButton#trayBtn, QPushButton#okBtn, QPushButton#dlBtn {{
            background-color: {p['accent_deep']};
            color: {p['accent_text']};
            border-color: {p['accent']};
            font-weight: bold;
        }}
        QPushButton#trayBtn:hover, QPushButton#okBtn:hover, QPushButton#dlBtn:hover {{
            background-color: {p['accent']};
            color: {p['accent_text']};
        }}
        QPushButton#exitBtn, QPushButton#delBtn {{
            background-color: {p['danger_bg']};
            color: {p['danger_text']};
            border-color: {p['danger']};
            font-weight: bold;
        }}
        QLabel#lblVersion {{
            color: {p['text_secondary']};
            font-size: {f_sm}px;
            font-weight: bold;
            padding-left: 2px;
        }}
        QLabel#lblHoverHelp {{
            background-color: {p['bg_pill']};
            color: {p['secondary']};
            border: 1px solid {p['border']};
            border-radius: 7px;
            padding: 6px 10px;
            font-size: {f_sm}px;
        }}
    """


class CloseConfirmDialog(QDialog):
    """點擊右上角 ✕ 時讓使用者選擇「縮到右下角工具列」或「直接結束程式」。"""

    ACTION_CANCEL = 0
    ACTION_TRAY = 1
    ACTION_EXIT = 2

    def __init__(
        self, ui_font_px: int = 13, skin_id: str = "obsidian_studio", parent: Optional[QWidget] = None
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self.chosen_action = self.ACTION_CANCEL
        self.setWindowTitle("關閉視窗選項")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setStyleSheet(build_dialog_stylesheet(skin_id, ui_font_px))

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        lbl = QLabel("請問要如何關閉「譯活」？")
        lbl.setWordWrap(True)
        root.addWidget(lbl)

        self.chk_remember = QCheckBox("記住我的選擇，下次點擊 ✕ 時不再詢問（之後可在設定中更改）")
        root.addWidget(self.chk_remember)

        btn_row = QHBoxLayout()
        btn_tray = QPushButton("縮到右下角工具列（系統匣）")
        btn_tray.setObjectName("trayBtn")
        btn_exit = QPushButton("直接結束程式")
        btn_exit.setObjectName("exitBtn")
        btn_cancel = QPushButton("取消")
        btn_row.addWidget(btn_tray)
        btn_row.addWidget(btn_exit)
        btn_row.addWidget(btn_cancel)
        root.addLayout(btn_row)

        btn_tray.clicked.connect(lambda: self._finish(self.ACTION_TRAY))
        btn_exit.clicked.connect(lambda: self._finish(self.ACTION_EXIT))
        btn_cancel.clicked.connect(lambda: self._finish(self.ACTION_CANCEL))
        self.adjustSize()

    def _finish(self, action: int) -> None:
        self.chosen_action = action
        self.accept() if action != self.ACTION_CANCEL else self.reject()


class DiagnosticsDialog(QDialog):
    """自動 Log 解析與異常診斷檢視視窗（自動記憶位置與大小）。"""

    def __init__(self, cfg: AppConfig, ui_font_px: int = 13, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self.setWindowTitle("譯活 — 診斷與 Log 解析")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self._geom_ready = False
        _apply_saved_dialog_geometry(self, cfg.diag_x, cfg.diag_y, cfg.diag_w, cfg.diag_h, 780, 540)
        self.setStyleSheet(
            build_dialog_stylesheet(cfg.theme_skin, ui_font_px)
            + f"\nQPlainTextEdit {{ font-family: 'Consolas', 'Microsoft JhengHei UI'; font-size: {max(10, ui_font_px - 1)}px; }}"
        )

        layout = QVBoxLayout(self)
        self._editor = QPlainTextEdit()
        self._editor.setReadOnly(True)
        layout.addWidget(self._editor)

        btn_row = QHBoxLayout()
        btn_refresh = QPushButton("重新解析")
        btn_copy = QPushButton("複製診斷報告")
        btn_open_dir = QPushButton("開啟 Log 資料夾")
        btn_close = QPushButton("關閉")
        btn_row.addWidget(btn_refresh)
        btn_row.addWidget(btn_copy)
        btn_row.addWidget(btn_open_dir)
        btn_row.addStretch()
        btn_row.addWidget(btn_close)
        layout.addLayout(btn_row)

        btn_refresh.clicked.connect(self.refresh)
        btn_copy.clicked.connect(lambda: QApplication.clipboard().setText(self._editor.toPlainText()))
        btn_open_dir.clicked.connect(self._open_logs_dir)
        btn_close.clicked.connect(self.close)
        self.refresh()
        self._geom_ready = True

    def refresh(self) -> None:
        self._editor.setPlainText(ui_async.run_off_ui(read_diagnostics_report, name="diagnostics"))  # v3.18：讀 log 不卡畫面

    def _open_logs_dir(self) -> None:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["explorer", str(LOGS_DIR)])

    def _save_geom(self) -> None:
        if not self._geom_ready:
            return
        g = self.geometry()
        if (g.x(), g.y(), g.width(), g.height()) != (self._cfg.diag_x, self._cfg.diag_y, self._cfg.diag_w, self._cfg.diag_h):
            self._cfg.diag_x, self._cfg.diag_y, self._cfg.diag_w, self._cfg.diag_h = g.x(), g.y(), g.width(), g.height()
            self._cfg.save()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._save_geom()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._save_geom()

    def closeEvent(self, event) -> None:
        self._save_geom()
        super().closeEvent(event)


class TranscriptDrawer(QDialog):
    """雙語逐字稿歷史紀錄與匯出視窗（支援即時字體縮放與視窗大小位置記憶）。"""

    def __init__(self, cfg: AppConfig, ui_font_px: int = 13, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self.setWindowTitle("譯活 — 雙語逐字稿紀錄")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self._geom_ready = False
        _apply_saved_dialog_geometry(self, cfg.drawer_x, cfg.drawer_y, cfg.drawer_w, cfg.drawer_h, 740, 500)

        layout = QVBoxLayout(self)
        self._editor = QPlainTextEdit()
        self._editor.setReadOnly(True)
        # 選取文字後右鍵 →「加入專有名詞」
        self.on_add_term = None
        self._editor.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._editor.customContextMenuRequested.connect(self._show_editor_menu)
        layout.addWidget(self._editor)

        btn_row = QHBoxLayout()
        self._btn_copy = QPushButton("複製全部")
        self._btn_open_dir = QPushButton("開啟儲存資料夾")
        self._btn_clear = QPushButton("清空畫面紀錄")
        self._btn_close = QPushButton("關閉")
        self._btn_assistant = QPushButton("🤖 會議助理")
        self._btn_assistant.setObjectName("drawerAssistant")
        self._btn_assistant.setToolTip("會議進行中整理重點與待辦，一鍵複製到 Teams／Email")
        self.on_assistant = None
        self._btn_center = QPushButton("🗂 逐字稿中心")
        self._btn_center.setObjectName("drawerCenter")
        self._btn_center.setToolTip("過去的會議一場一場列出來：跨場搜尋、複製（可不含時間）、匯出 Word／雙語字幕")
        self.on_center = None
        self._btn_summary = QPushButton("📝 會後摘要…")
        self._btn_summary.setToolTip("用已設定的本機 LLM 或雲端 API 整理會議重點、決議與待辦；送到雲端前每次都會先問")
        self.summary_runner = None
        btn_row.addWidget(self._btn_copy)
        btn_row.addWidget(self._btn_open_dir)
        btn_row.addWidget(self._btn_assistant)
        btn_row.addWidget(self._btn_center)
        btn_row.addWidget(self._btn_summary)
        btn_row.addStretch()
        btn_row.addWidget(self._btn_clear)
        btn_row.addWidget(self._btn_close)

        # 匯出字幕檔：選擇逐字稿（.jsonl 精準時間軸／舊版 .txt 推估）→ 存成 .srt 或 .ass
        export_row = QHBoxLayout()
        self._cmb_export_mode = QComboBox()
        self._cmb_export_mode.addItem("雙語（譯文在上、原文在下）", "bilingual")
        self._cmb_export_mode.addItem("只有譯文", "translation")
        self._cmb_export_mode.addItem("只有原文", "original")
        self._chk_export_speaker = QCheckBox("加上講者名稱")
        self._chk_export_speaker.setChecked(True)
        self._btn_export_srt = QPushButton("匯出 .srt…")
        self._btn_export_ass = QPushButton("匯出 .ass…")
        self._btn_export_srt.setToolTip("將逐字稿轉為 SRT 字幕（通用：PotPlayer、VLC、YouTube、剪輯軟體）")
        self._btn_export_ass.setToolTip("將逐字稿轉為 ASS 字幕（保留雙語大小字樣式與字幕字型）")
        # v3.13：按匯出直接開「存檔」對話框（預設最新一份逐字稿）。過去先跳「選擇逐字稿」的開啟對話框，
        # 檔案類型只有 .jsonl／.txt，使用者以為存不成 .srt／.ass。
        self._export_src: Optional[Path] = None  # None＝自動用最新一份
        self._lbl_export_src = QLabel("")
        self._lbl_export_src.setStyleSheet("color: gray;")
        self._btn_export_pick = QPushButton("選擇逐字稿…")
        self._btn_export_pick.setToolTip("改用其他場會議的逐字稿匯出字幕")
        export_row.addWidget(QLabel("字幕匯出："))
        export_row.addWidget(self._cmb_export_mode)
        export_row.addWidget(self._chk_export_speaker)
        export_row.addStretch()
        export_row.addWidget(self._btn_export_srt)
        export_row.addWidget(self._btn_export_ass)
        src_row = QHBoxLayout()
        src_row.addWidget(self._lbl_export_src, 1)
        src_row.addWidget(self._btn_export_pick)
        layout.addLayout(export_row)
        layout.addLayout(src_row)
        layout.addLayout(btn_row)
        self._btn_export_pick.clicked.connect(self._pick_export_source)
        self._update_export_source_label()

        self._btn_export_srt.clicked.connect(lambda: self._export_subtitles(".srt"))
        self._btn_export_ass.clicked.connect(lambda: self._export_subtitles(".ass"))
        self._btn_copy.clicked.connect(self._copy_all)
        self._btn_summary.clicked.connect(self._make_summary)
        self._btn_assistant.clicked.connect(lambda: self.on_assistant() if self.on_assistant else None)
        self._btn_center.clicked.connect(lambda: self.on_center() if self.on_center else None)
        self._btn_open_dir.clicked.connect(self._open_folder)
        self._btn_clear.clicked.connect(self._editor.clear)
        self._btn_close.clicked.connect(self.hide)
        self.apply_ui_font(ui_font_px)
        self._geom_ready = True

    def _save_geom(self) -> None:
        if not self._geom_ready:
            return
        g = self.geometry()
        if (g.x(), g.y(), g.width(), g.height()) != (self._cfg.drawer_x, self._cfg.drawer_y, self._cfg.drawer_w, self._cfg.drawer_h):
            self._cfg.drawer_x, self._cfg.drawer_y, self._cfg.drawer_w, self._cfg.drawer_h = g.x(), g.y(), g.width(), g.height()
            self._cfg.save()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._save_geom()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._save_geom()

    def hideEvent(self, event) -> None:
        self._save_geom()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._save_geom()
        super().closeEvent(event)

    def apply_ui_font(self, ui_font_px: int, skin_id: Optional[str] = None) -> None:
        if skin_id:
            self._cfg.theme_skin = skin_id
        self.setStyleSheet(build_dialog_stylesheet(self._cfg.theme_skin, ui_font_px))

    def append_entry(self, item: SubtitleItem) -> None:
        spk_part = f"【{i18n.t(item.speaker_name)}】 " if item.speaker_name else ""  # 「語者 2」跟介面語言（#115）
        if same_text(item.original, item.translation):
            # v3.9.0：同語言不翻譯，譯文＝原文時只列一次
            block = f"[{item.timestamp}] {spk_part}({item.language})\n{item.original}\n"
        else:
            block = f"[{item.timestamp}] {spk_part}({item.language})\n{item.original}\n→ {item.translation}\n"
        self._editor.appendPlainText(block)

    def append_note(self, text: str) -> None:
        self._editor.appendPlainText(text + "\n")

    def next_block(self) -> int:
        """v3.23：下一筆 append_entry 會從第幾個段落開始（隱藏期間第一句的位置）。"""
        return self._editor.blockCount() if self._editor.toPlainText() else 0

    def scroll_to_block(self, number: int) -> None:
        """捲到第 number 段並選取那一筆的時間行與原文行（標出隱藏期間的第一句）。"""
        block = self._editor.document().findBlockByNumber(max(0, number))
        if not block.isValid():
            return
        cur = QTextCursor(block)
        cur.movePosition(QTextCursor.MoveOperation.NextBlock, QTextCursor.MoveMode.KeepAnchor)
        cur.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        self._editor.setTextCursor(cur)
        self._editor.centerCursor()

    def _copy_all(self) -> None:
        QApplication.clipboard().setText(self._editor.toPlainText())

    def _show_editor_menu(self, pos) -> None:
        menu = self._editor.createStandardContextMenu()
        sel = self._editor.textCursor().selectedText().strip()
        act = menu.addAction("➕ 加入專有名詞")
        act.setEnabled(bool(sel) and len(sel) <= 60 and self.on_add_term is not None)
        act.triggered.connect(lambda: self.on_add_term(sel) if self.on_add_term else None)
        menu.exec(self._editor.mapToGlobal(pos))
        menu.deleteLater()

    def _open_folder(self) -> None:
        TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["explorer", str(TRANSCRIPTS_DIR)])

    def _make_summary(self) -> None:
        """v3.13：會後摘要（app/summary_dialog.py）。"""
        from .summary_dialog import SummaryRunner

        if self.summary_runner is not None and self.summary_runner.thread is not None and self.summary_runner.thread.is_alive():
            return  # 上一份還在產生
        self.summary_runner = SummaryRunner(self, self._cfg)
        self.summary_runner.start()

    @staticmethod
    def _latest_transcript() -> Optional[Path]:
        TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        candidates = sorted(
            list(TRANSCRIPTS_DIR.glob("teams_transcript_*.jsonl")) + list(TRANSCRIPTS_DIR.glob("teams_transcript_*.txt")),
            key=lambda p: (p.stat().st_mtime, p.suffix == ".jsonl"),
            reverse=True,
        )
        return candidates[0] if candidates else None

    def _export_source(self) -> Optional[Path]:
        if self._export_src is not None and self._export_src.exists():
            return self._export_src
        return self._latest_transcript()

    def _update_export_source_label(self) -> None:
        src = self._export_source()
        if src is None:
            text = "逐字稿：還沒有（開始翻譯後會自動產生）"
        elif self._export_src is not None and src == self._export_src:
            text = f"逐字稿：{src.name}"
        else:
            text = f"逐字稿：最新一份（{src.name}）"
        # v3.24.1：視窗顯示之後才更新的文字不會被自動翻譯 → 這裡直接依介面語言顯示
        self._lbl_export_src.setText(i18n.t(text))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_export_source_label()

    def _pick_export_source(self) -> None:
        cur = self._export_source()
        src, _ = QFileDialog.getOpenFileName(
            self,
            i18n.t("選擇要匯出的逐字稿"),
            str(cur or TRANSCRIPTS_DIR),
            f"{i18n.t('逐字稿')} (*.jsonl *.txt)",
        )
        if src:
            self._export_src = Path(src)
        self._update_export_source_label()

    def _export_subtitles(self, ext: str) -> None:
        src_path = self._export_source()
        if src_path is None:
            QMessageBox.information(self, "匯出字幕", "還沒有逐字稿可以匯出（開始翻譯後會自動產生）。")
            return
        self._update_export_source_label()
        dst, _ = QFileDialog.getSaveFileName(
            self,
            i18n.t(f"儲存 {ext} 字幕"),
            str(src_path.with_suffix(ext)),
            "SubRip (*.srt)" if ext == ".srt" else "Advanced SubStation (*.ass)",
        )
        if not dst:
            return
        dst_path = Path(dst)
        if dst_path.suffix.lower() != ext:
            dst_path = dst_path.with_suffix(ext)
        try:
            count = export_subtitle_file(
                src_path,
                dst_path,
                mode=self._cmb_export_mode.currentData(),
                include_speaker=self._chk_export_speaker.isChecked(),
                font_family=self._cfg.subtitle_font_family,
            )
        except Exception as exc:
            _log.warning("Subtitle export failed: %s", exc)
            QMessageBox.warning(self, "匯出失敗", f"無法匯出字幕：\n{exc}")
            return
        note = "" if src_path.suffix.lower() == ".jsonl" else "\n\n（舊版 .txt 逐字稿沒有精確起訖時間，每句長度依下一句開始時間推估）"
        _log.info("Exported %d subtitles: %s -> %s", count, src_path.name, dst_path)
        if count == 0:
            QMessageBox.information(self, "匯出完成", f"已建立 {dst_path.name}，但逐字稿中沒有可用的句子。")
            return
        QMessageBox.information(self, "匯出完成", f"已匯出 {count} 句字幕：\n{dst_path}{note}")
        subprocess.Popen(["explorer", "/select,", str(dst_path)])


class _FloatingTipBubble(QFrame):
    """保證浮現於 WindowStaysOnTopHint 設定視窗正上方的自訂說明氣泡。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setObjectName("floatingTipBubble")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(11, 8, 11, 8)
        self._lbl = QLabel("")
        self._lbl.setWordWrap(True)
        self._lbl.setMaximumWidth(420)
        lay.addWidget(self._lbl)
        self._skin_id = "obsidian_studio"
        self.set_font_px(12, self._skin_id)

    def set_font_px(self, px: int, skin_id: Optional[str] = None) -> None:
        if skin_id:
            self._skin_id = skin_id
        p = get_skin_palette(self._skin_id)
        f = max(11, px)
        self.setStyleSheet(
            f"""
            QFrame#floatingTipBubble {{
                background-color: {p['bg_header']};
                border: 1.5px solid {p['accent']};
                border-radius: 8px;
            }}
            QLabel {{
                background: transparent;
                color: {p['text_primary']};
                font-family: 'Microsoft JhengHei UI';
                font-size: {f}px;
                line-height: 1.35;
            }}
            """
        )

    def show_tip(self, text: str, global_pos: QPoint, anchor_widget: Optional[QWidget] = None,
                 avoid: Optional[QRect] = None) -> None:
        """avoid：v3.37（#62）拉開著的下拉清單（全域座標）。位置：清單往下開 → 氣泡在下拉框的上方
        （下緣貼著下拉框上緣）；往上開 → 在下拉框的下方。都放不下才放清單旁邊。永遠不蓋住選項。"""
        self._lbl.setText(text)
        self._lbl.adjustSize()
        self.adjustSize()

        pos = QPoint(global_pos.x() + 14, global_pos.y() + 18)
        scr = QGuiApplication.screenAt(global_pos) or QGuiApplication.primaryScreen()
        if avoid is not None and scr is not None:
            g = scr.availableGeometry()
            box = QRect(anchor_widget.mapToGlobal(QPoint(0, 0)), anchor_widget.size()) if anchor_widget is not None else avoid
            span_l, span_r = min(box.left(), avoid.left()), max(box.right(), avoid.right())
            x = max(span_l, min(global_pos.x() - self.width() // 2, span_r - self.width()))
            x = max(g.left() + 8, min(x, g.right() - 8 - self.width()))
            y = max(g.top() + 8, min(global_pos.y() - self.height() // 2, g.bottom() - 8 - self.height()))
            down = avoid.top() >= box.center().y()  # 清單在下拉框下面（往下開）
            top_y = min(box.top(), avoid.top()) - 6 - self.height()  # 下拉框（和清單）上方
            bot_y = max(box.bottom(), avoid.bottom()) + 6  # 下拉框（和清單）下方
            if down and top_y >= g.top() + 4:
                pos = QPoint(x, top_y)
            elif not down and bot_y + self.height() <= g.bottom() - 4:
                pos = QPoint(x, bot_y)
            elif avoid.right() + 10 + self.width() <= g.right() - 4:
                pos = QPoint(avoid.right() + 10, y)
            elif avoid.left() - 10 - self.width() >= g.left() + 4:
                pos = QPoint(avoid.left() - 10 - self.width(), y)
            elif avoid.top() - 10 - self.height() >= g.top() + 4:
                pos = QPoint(max(g.left() + 8, min(avoid.left(), g.right() - 8 - self.width())), avoid.top() - 10 - self.height())
            else:
                pos = QPoint(max(g.left() + 8, min(avoid.left(), g.right() - 8 - self.width())), avoid.bottom() + 10)
        elif scr is not None:
            g = scr.availableGeometry()
            if pos.x() + self.width() > g.right() - 8:
                pos.setX(max(g.left() + 8, global_pos.x() - self.width() - 12))
            if pos.y() + self.height() > g.bottom() - 8:
                above_y = (
                    anchor_widget.mapToGlobal(QPoint(0, 0)).y() - self.height() - 8
                    if anchor_widget is not None
                    else global_pos.y() - self.height() - 12
                )
                pos.setY(max(g.top() + 8, above_y))

        self.move(pos)
        self.show()
        # v3.37（#62）：不用 Qt 的 raise（Windows 上會讓氣泡變成作用中視窗，拉開著的下拉選單因此收起來）；
        # 只用不搶焦點的 SetWindowPos 放到最上層
        try:
            user32.SetWindowPos(
                int(self.winId()),
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        except Exception:
            pass


class _SettingsTipFilter(QObject):
    """攔截設定對話框內任何控制項的滑鼠移入與 Tooltip 事件，即時更新底部說明列並彈出置頂氣泡。"""

    def __init__(self, dlg: QDialog, on_hover_text) -> None:
        super().__init__(dlg)
        self._dlg = dlg
        self._on_hover_text = on_hover_text
        # v3.43（#69）：氣泡不能掛在設定視窗底下（Windows 的「擁有者」關係）。把被擁有的視窗放到最上層時，Windows 會連同
        # 擁有者（設定視窗）一起往上搬，搬到拉開著的下拉清單（沒有擁有者的置頂視窗）上面，清單就被設定視窗蓋住，
        # 使用者看到的就是「氣泡一跳，選單就收回」；Qt 自己還以為清單開著，所以只看 isVisible() 的測試抓不到。
        self._popup = _FloatingTipBubble(None)
        dlg.destroyed.connect(self._popup.deleteLater)
        self._pending_tip = ""
        self._pending_widget: Optional[QWidget] = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._reveal_pending)

    def set_font_px(self, px: int, skin_id: Optional[str] = None) -> None:
        self._popup.set_font_px(px, skin_id=skin_id)

    def _find_tip(self, obj: QObject) -> tuple[Optional[QWidget], str]:
        w = obj if isinstance(obj, QWidget) else None
        while w is not None and w is not self._dlg:
            tip = (w.toolTip() or "").strip()
            if tip:
                return w, tip
            w = w.parentWidget()
        return None, ""

    def _open_list(self, w: Optional[QWidget]) -> Optional[QRect]:
        """v3.37（#62）：w 的下拉清單拉開著 → 清單在螢幕上的範圍（氣泡放旁邊）；沒有就是 None。
        清單開著時氣泡照跳（使用者正要選，這時最需要說明），但不能讓清單關閉。"""
        pop = QApplication.activePopupWidget()
        if pop is None or w is None or not (pop.parentWidget() is w or w.isAncestorOf(pop)):
            return None
        pop.installEventFilter(self)  # 清單收起來（Hide）時一起收掉氣泡
        return pop.frameGeometry()

    def _reveal_pending(self) -> None:
        if not self._dlg.isVisible() or not self._pending_tip:
            return
        w = self._pending_widget
        lst = self._open_list(w)
        if w is not None and lst is None:
            local_pt = w.mapFromGlobal(QCursor.pos())
            if not w.rect().adjusted(-4, -4, 4, 4).contains(local_pt):
                return
        self._popup.show_tip(self._pending_tip, QCursor.pos(), anchor_widget=w, avoid=lst)

    def hide_popup(self) -> None:
        self._timer.stop()
        self._pending_tip = ""
        self._pending_widget = None
        self._popup.hide()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        et = event.type()
        if et in (QEvent.Type.Enter, QEvent.Type.HoverEnter, QEvent.Type.HoverMove):
            w, tip = self._find_tip(obj)
            if tip:
                self._on_hover_text(tip)
                if tip != self._pending_tip or not self._popup.isVisible():
                    self._pending_tip = tip
                    self._pending_widget = w
                    self._timer.start()
            elif et == QEvent.Type.Enter:
                self.hide_popup()
        elif et == QEvent.Type.ToolTip:
            w, tip = self._find_tip(obj)
            if tip:
                self._on_hover_text(tip)
                self._timer.stop()
                self._pending_tip = tip
                self._pending_widget = w
                self._popup.show_tip(tip, QCursor.pos(), anchor_widget=w, avoid=self._open_list(w))
                return True
        elif et in (QEvent.Type.Leave, QEvent.Type.HoverLeave):
            w = self._pending_widget
            if self._open_list(w) is not None:
                pass  # 滑鼠移到拉開的清單上：氣泡留著（清單收起來時 Hide 事件會收掉它）
            elif w is None or not w.rect().adjusted(-2, -2, 2, 2).contains(w.mapFromGlobal(QCursor.pos())):
                self.hide_popup()
        elif et in (QEvent.Type.MouseButtonPress, QEvent.Type.Wheel, QEvent.Type.Hide, QEvent.Type.Close):
            self.hide_popup()
        return False


# v3.28（#54）：這次執行中「偵測模型」讀到的清單（「提供者|網址」→ 模型名稱）；存檔時寫進設定，重開 App 也還在。
_MODELS_SEEN_THIS_RUN: Dict[str, List[str]] = {}


def models_seen_key(provider, base_url) -> str:
    return f"{provider or ''}|{(base_url or '').strip().rstrip('/')}"


def models_seen_for(cfg: AppConfig) -> List[str]:
    """這份設定的提供者與網址上次偵測到的模型清單：這次執行中偵測過的優先，不然用存檔裡的；換了提供者或網址就是空的。"""
    key = models_seen_key(cfg.translator_provider, cfg.translator_base_url)
    if key in _MODELS_SEEN_THIS_RUN:
        return list(_MODELS_SEEN_THIS_RUN[key])
    return [str(m) for m in cfg.translator_models_seen] if cfg.translator_models_seen_for == key else []


def _grid_columns(w: QWidget) -> int:
    """w 在哪個 QGridLayout 裡就回傳它的欄數（一欄一欄平分寬度），不在格狀排版裡回傳 1。"""
    par = w.parentWidget()
    if par is None:
        return 1
    lays = [par.layout()] + par.findChildren(QLayout)
    for lay in lays:
        if isinstance(lay, QGridLayout) and lay.indexOf(w) >= 0:
            return max(1, lay.columnCount())
    return 1


def _right_need(w: QWidget) -> int:
    """同一排、w 右邊的東西最少要多寬（一排橫的：後面的元件；格狀：後面幾欄各自最寬的那個），換行時要留給它們。"""
    par = w.parentWidget()
    if par is None:
        return 0
    for lay in [par.layout()] + par.findChildren(QLayout):
        if lay is None:
            continue
        idx = lay.indexOf(w)
        if idx < 0:
            continue
        if isinstance(lay, QGridLayout):
            _r, col, _rs, cs = lay.getItemPosition(idx)
            need = 0
            for c in range(col + cs, lay.columnCount()):
                widths = [lay.itemAtPosition(r, c).minimumSize().width() for r in range(lay.rowCount())
                          if lay.itemAtPosition(r, c) is not None]
                if widths:
                    need += max(widths) + max(0, lay.horizontalSpacing())
            return need
        if isinstance(lay, QHBoxLayout):
            return 8 + sum(lay.itemAt(i).sizeHint().width() + max(0, lay.spacing()) for i in range(idx + 1, lay.count()))
        return 0
    return 0


def _is_form_label(w: QWidget) -> bool:
    """這個字是不是表單左欄的標題（左欄寬度＝最寬的那個標題）。"""
    par = w.parentWidget()
    if par is None:
        return False
    for lay in [par.layout()] + par.findChildren(QLayout):
        if isinstance(lay, QFormLayout):
            _row, role = lay.getWidgetPosition(w)
            if _row >= 0:
                return role == QFormLayout.ItemRole.LabelRole
    return False


def _hbox_of(w: QWidget):
    par = w.parentWidget()
    if par is None:
        return None
    for lay in [par.layout()] + par.findChildren(QLayout):
        if isinstance(lay, QHBoxLayout) and lay.indexOf(w) >= 0:
            return lay
    return None


class SettingsDialog(QDialog):
    """完整設定視窗：音訊源 / ASR / 翻譯 API / 術語表 / 全域與個別字體縮放 / 關閉行為 / 診斷。"""

    applied = Signal(object)
    _models_loaded = Signal(list, str)
    _trans_tested = Signal(str)
    _stability_ready = Signal(list)  # v3.69 這台電腦的穩定紀錄（背景算好才顯示）

    def __init__(self, cfg: AppConfig, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self.setWindowTitle("譯活設定")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self._geom_ready = False

        _, _, _, _, ui_px = cfg.effective_fonts()
        scale = max(1.0, ui_px / 13.0)
        def_w = max(int(720 * scale), cfg.settings_w)
        def_h = max(int(620 * scale), cfg.settings_h)
        # v3.61：勾選框與選項的字比這個寬就換行（德文、英文的長句以前把整頁撐到要左右捲）；跟著預設寬度與字級走
        self.setProperty(WRAP_PROP, max(360, int(720 * scale) - 150))
        _apply_saved_dialog_geometry(self, cfg.settings_x, cfg.settings_y, cfg.settings_w, cfg.settings_h, def_w, def_h)

        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs)
        self._fit_tabs = tabs
        self._fit_def_w = def_w
        self._fit_pending = False
        tabs.currentChanged.connect(lambda _i: self._schedule_fit())

        # --- Tab 1: Audio & ASR ---
        tab_asr, form_asr = self._make_scrollable_form_tab()

        # 電腦等級 Profile：一鍵套用辨識模型／裝置／更新週期／講者功能等效能相關預設，其餘可再自行微調
        self.cmb_perf_profile = QComboBox()
        self.cmb_perf_profile.addItem("自訂（保留目前各項設定）", perf.CUSTOM)
        for pid in perf.PROFILE_IDS:
            self.cmb_perf_profile.addItem(perf.PROFILES[pid]["label"], pid)
        self.btn_detect_hw = QPushButton("🔍 偵測硬體並建議")
        self.lbl_hw_info = QLabel("")
        self.lbl_hw_info.setWordWrap(True)
        profile_row = QHBoxLayout()
        profile_row.addWidget(self.cmb_perf_profile, 1)
        profile_row.addWidget(self.btn_detect_hw)
        profile_box = QWidget()
        profile_box_lay = QVBoxLayout(profile_box)
        profile_box_lay.setContentsMargins(0, 0, 0, 0)
        profile_box_lay.addLayout(profile_row)
        profile_box_lay.addWidget(self.lbl_hw_info)
        self._add_tip_row(
            form_asr,
            "電腦等級 Profile：",
            profile_box,
            "依電腦等級一次套用建議設定（辨識模型、GPU/CPU、原文更新週期、停頓、聲紋與 OCR、字體自適應模式），\n"
            "選擇後下方各欄位會立即更新，可再自行微調；按「確定」才生效。\n"
            "• 入門：內顯、記憶體 8GB 以下\n• 標準：內顯、記憶體 16GB\n• 進階：NVIDIA 顯卡 4GB 以上\n• 旗艦：NVIDIA 顯卡 12GB 以上",
        )
        self.spn_thread_budget = QSpinBox()
        self.spn_thread_budget.setRange(0, max(1, os.cpu_count() or 1))
        self.spn_thread_budget.setSpecialValueText("自動（依核心數）")
        self.spn_thread_budget.setSuffix(" 緒")
        self.lbl_thread_plan = QLabel("")
        self.lbl_thread_plan.setWordWrap(True)
        thread_box = QWidget()
        thread_box_lay = QVBoxLayout(thread_box)
        thread_box_lay.setContentsMargins(0, 0, 0, 0)
        thread_box_lay.addWidget(self.spn_thread_budget)
        thread_box_lay.addWidget(self.lbl_thread_plan)
        self._add_tip_row(
            form_asr,
            "CPU 執行緒上限：",
            thread_box,
            "語音辨識（CPU 模式）、離線翻譯與聲紋模型可使用的總執行緒數。\n"
            "自動：依實體核心數分配並保留 1 核給會議軟體與介面；調低可讓出 CPU 給其他程式，調高可加快 CPU 辨識。\n"
            "變更後會在下次載入模型時生效（辨識模型會自動重新載入）。",
        )
        self.cmb_perf_profile.activated.connect(self._on_perf_profile_chosen)
        self.btn_detect_hw.clicked.connect(self._on_detect_hardware)
        self.spn_thread_budget.valueChanged.connect(self._refresh_thread_plan_label)

        self.cmb_audio_mode = QComboBox()
        self.cmb_audio_mode.addItem("系統預設輸出 Loopback（自動追蹤耳機/喇叭，最穩定推薦）", "system_loopback")
        self.cmb_audio_mode.addItem("Teams 專屬音訊 (ms-teams.exe 隔離側錄)", "teams_process")
        self.cmb_audio_mode.addItem("🎯 鎖定指定視窗聲音（配合主視窗 🎯 準心拖曳選擇）", "locked_window")
        self.cmb_audio_mode.addItem("麥克風輸入 (自己說話中翻英/測試用)", "microphone")
        self.cmb_audio_mode.addItem("🔁 雙向對話（系統音訊＝對方、麥克風＝我，各自反向翻譯）", "two_way")
        self.txt_two_way_peer = QLineEdit()
        self.txt_two_way_me = QLineEdit()
        self.chk_two_way_echo = QCheckBox("防回音：對方說話時暫停麥克風，並丟棄與對方剛說過內容相似的句子")
        # v3.21 念給對方聽
        self.voice_hooks: dict = {}
        self.chk_voice_out = QCheckBox("念給對方聽：把我說的話用英文語音念進 Teams（本機語音，不上網）")
        self.cmb_voice = QComboBox()
        for vid, vlabel, _lang in voice_out.VOICE_CHOICES:
            self.cmb_voice.addItem(vlabel, vid)
        self.spn_voice_speed = QDoubleSpinBox()
        self.spn_voice_speed.setRange(0.7, 1.5)
        self.spn_voice_speed.setSingleStep(0.1)
        self.spn_voice_speed.setDecimals(1)
        self.spn_voice_speed.setPrefix("語速 ")
        self.spn_voice_speed.setSuffix(" 倍")
        self.btn_voice_test = QPushButton("試聽")
        self.btn_voice_test.setObjectName("btnVoiceTest")
        self.chk_voice_auto = QCheckBox("我說完一句就自動念（關閉時按 🔊 或快捷鍵才念）")
        self.chk_voice_passthrough = QCheckBox("用 VB-CABLE 時把我的麥克風也轉送過去（對方照常聽得到我本人說話）")
        self.chk_ptt = QCheckBox("按住說話：雙向對話時按住快捷鍵才收我的聲音，放開就念英文給對方（開著時不轉送麥克風）")
        self.chk_ptt.setObjectName("chkPtt")
        # v3.44 會議小幫手：被點名／被問問題時那句亮起來
        self.chk_helper_callout = QCheckBox("被叫到名字或被問問題時，那一句亮起來（🔔 叫到你／❓ 問你）")
        self.txt_helper_names = QLineEdit()
        self.txt_helper_names.setObjectName("txtHelperNames")
        self.txt_helper_names.setPlaceholderText("例：Mei-Ling, Vivian, 小陳（Teams 上你的顯示名稱會自動加入）")
        self.chk_helper_questions = QCheckBox("別人的問句也標出來（❓ 提問）")
        # v3.45 開會自動開始
        self.chk_auto_start_meeting = QCheckBox("加入 Teams 會議時自動開始翻譯，會議結束自動停止")
        self.chk_keep_awake = QCheckBox("翻譯中不讓電腦睡眠、螢幕不關閉")  # v3.71
        self.chk_keep_awake.setObjectName("chkKeepAwake")
        self.chk_helper_callout.toggled.connect(lambda on: (self.txt_helper_names.setEnabled(on), self.chk_helper_questions.setEnabled(on)))
        # v3.34 給對方看
        self.chk_peer_copy_auto = QCheckBox("每定稿一句就自動複製譯文（關閉時按 📋 或快捷鍵才複製）")
        self.spn_peer_lines = QSpinBox()
        self.spn_peer_lines.setRange(peer_view.LINES_MIN, peer_view.LINES_MAX)
        self.spn_peer_lines.setPrefix("最多顯示 ")
        self.spn_peer_lines.setSuffix(" 句")
        self.chk_peer_live = QCheckBox("講到一半就先顯示已經定稿的段落（關閉時整句講完才顯示）")
        self.lbl_voice_status = QLabel("")
        self.lbl_voice_status.setObjectName("lblVoiceStatus")
        self.lbl_voice_status.setWordWrap(True)
        self.btn_voice_pack = QPushButton("下載／管理語音包")
        self.btn_voice_cable = QPushButton("取得 VB-CABLE（免費虛擬麥克風）")
        self.btn_voice_test.clicked.connect(self._on_voice_test)
        self.btn_voice_pack.clicked.connect(lambda: (self.voice_hooks.get("open_packs") or (lambda: None))())
        self.btn_voice_cable.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(voice_out.VB_CABLE_URL)))

        self.txt_proc_name = QLineEdit()
        self.chk_remember_source = QCheckBox("啟動時自動鎖回上次 🎯 鎖定的程式與視窗（影片）")
        self.cmb_loopback_dev = QComboBox()
        self.cmb_mic_dev = QComboBox()
        self._populate_devices(cfg)

        self.cmb_asr_provider = QComboBox()
        self.cmb_asr_provider.addItem("本機 Whisper GPU/CPU（免費・極高隱私）", "local_whisper")
        self.cmb_asr_provider.addItem("雲端 OpenAI 相容 STT（如 Groq Whisper API）", "openai_compatible_stt")

        self.cmb_whisper_model = QComboBox()
        for m in ["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"]:
            self.cmb_whisper_model.addItem(m, m)

        self.cmb_whisper_device = QComboBox()
        self.cmb_whisper_device.addItem("自動（NVIDIA 用 CUDA；沒有就用內顯加速包，再不行用 CPU）", "auto")
        self.cmb_whisper_device.addItem("強制 GPU (CUDA)", "cuda")
        # v3.29：內顯／AMD／Intel 顯示卡跑語音辨識（whisper.cpp Vulkan），CPU 空出來；加速包在 📦 離線包，按了才下載
        self.cmb_whisper_device.addItem("內顯或 AMD／Intel 顯示卡（省 CPU，需要 ⚡ 加速包）", "igpu")
        self.cmb_whisper_device.addItem("強制 CPU (int8)", "cpu")

        self.cmb_whisper_compute = QComboBox()
        self.cmb_whisper_compute.addItem("極省記憶體 CPU INT8（免佔 CUDA 虛擬保留約省 1.4GB+・自動採用 base）", "ultra_low_mem")
        self.cmb_whisper_compute.addItem("混合精度 int8_float16（省約 40% 記憶體，辨識率極高・推薦）", "int8_float16")
        self.cmb_whisper_compute.addItem("完整半精度 float16（占用較多記憶體，最高精度）", "float16")

        self.cmb_source_lang = QComboBox()
        for code, label in SOURCE_LANGUAGES:
            self.cmb_source_lang.addItem(label, code)

        self.cmb_target_lang = QComboBox()
        for code, label in TARGET_LANGUAGES:
            self.cmb_target_lang.addItem(label, code)

        self.txt_stt_url = QLineEdit()
        self.txt_stt_key = QLineEdit()
        self.txt_stt_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_stt_model = QLineEdit()
        self.chk_stt_fallback = QCheckBox("翻譯選「智慧自動」時，雲端辨識不能用就自動改用本機辨識")

        self.spn_vad_silence = QSpinBox()
        self.spn_vad_silence.setRange(300, 2200)
        self.spn_vad_silence.setSingleStep(50)
        self.spn_vad_silence.setSuffix(" ms")

        self.spn_interim = QDoubleSpinBox()
        self.spn_interim.setRange(0.5, 4.0)
        self.spn_interim.setSingleStep(0.15)
        self.spn_interim.setSuffix(" 秒")

        self._add_tip_row(
            form_asr,
            "音訊擷取來源：",
            self.cmb_audio_mode,
            "決定要擷取電腦哪個來源的聲音：\n• 系統音訊：擷取目前喇叭/耳機播放的聲音（最穩定，涵蓋 Teams/瀏覽器）。\n• Teams專屬：只收 Microsoft Teams 的聲音；會議中有人講話時，同一個喇叭上其他程式的聲音也會一起收進來。\n• 麥克風：擷取自己麥克風的講話內容。\n• 雙向對話：系統音訊（對方）依設定方向翻譯，麥克風（我）自動反向翻譯給對方；建議戴耳機。",
        )
        self._add_tip_row(
            form_asr,
            "目標程序名稱：",
            self.txt_proc_name,
            "僅在「Teams專屬」模式生效，指定要側錄的執行檔名稱（預設 ms-teams.exe）。",
        )
        self._add_tip_row(
            form_asr,
            "記住上次來源：",
            self.chk_remember_source,
            "以 🎯 準心鎖定某個程式視窗後，會記住該程式（exe）與視窗標題（例如影片或頻道名稱）。\n"
            "下次啟動若仍是「鎖定指定視窗」模式，會自動找回同一程式中標題最相近的視窗並重新鎖定；\n"
            "若該程式尚未開啟，會在狀態列提示並持續等待它出現。",
        )
        self._add_tip_row(
            form_asr,
            "系統 Loopback 裝置：",
            self.cmb_loopback_dev,
            "指定系統音訊擷取的播放裝置。建議選擇「自動追蹤」，插拔耳機時會自動跟隨。",
        )
        self._add_tip_row(
            form_asr,
            "麥克風裝置：",
            self.cmb_mic_dev,
            "指定「麥克風」模式下使用的收音裝置；預設為跟隨系統預設麥克風。",
        )
        two_way_names = QWidget()
        two_way_names_lay = QHBoxLayout(two_way_names)
        two_way_names_lay.setContentsMargins(0, 0, 0, 0)
        two_way_names_lay.addWidget(QLabel("對方："))
        two_way_names_lay.addWidget(self.txt_two_way_peer, 1)
        two_way_names_lay.addWidget(QLabel("我："))
        two_way_names_lay.addWidget(self.txt_two_way_me, 1)
        self.chk_breath_assist = QCheckBox("有人用氣音（悄悄話）講話時也盡量辨識")
        self._add_tip_row(
            form_asr,
            "加強氣音辨識：",
            self.chk_breath_assist,
            "氣音沒有聲帶振動，平常的人聲偵測幾乎聽不到，整句會沒有字幕。\n"
            "打開後，聲音明顯比環境底噪大就先送去辨識，辨識把握度不夠的不顯示。\n"
            "只影響送去辨識的那份聲音，你聽到的聲音完全不變。\n"
            "代價：沒人講話時也會多跑辨識（比較耗電）；音樂、音效多的影片可能多出幾句錯字。\n"
            "環境聲音比氣音還大時幫不上忙；中文氣音目前只能救回一部分。\n"
            "預設關閉；只用在本機 Whisper（雲端辨識不適用）。",
        )
        self.chk_phrase_autocorrect = QCheckBox("成語、英文片語差一個字時自動改回正確寫法")
        self._add_tip_row(
            form_asr,
            "成語／片語校正：",
            self.chk_phrase_autocorrect,
            "辨識結果裡差一個字的四字成語（蕩然無效 → 蕩然無存、雷利風行 → 雷厲風行），\n"
            "或聽錯一個詞的英文片語（nip it in the butt → nip it in the bud）自動改回正確寫法。\n"
            "全部在本機查表，不會變慢；你用「修正這句」教過的改法永遠優先。",
        )
        self._add_tip_row(
            form_asr,
            "雙向對話標籤：",
            two_way_names,
            "「雙向對話」模式下字幕卡與逐字稿顯示的講者標籤（對方＝系統音訊、我＝麥克風），並以不同顏色區分。",
        )
        self._add_tip_row(
            form_asr,
            "雙向對話防回音：",
            self.chk_two_way_echo,
            "用喇叭外放時，對方的聲音會被麥克風收進去而被誤當成「我」說的話。\n"
            "開啟後：對方說話期間（含 0.6 秒尾音）暫停處理麥克風，同時講話時以對方優先；\n"
            "並丟棄與對方最近 12 秒內說過內容高度相似的句子。戴耳機最可靠。",
        )
        voice_row = QWidget()
        voice_row_lay = QHBoxLayout(voice_row)
        voice_row_lay.setContentsMargins(0, 0, 0, 0)
        voice_row_lay.addWidget(self.cmb_voice, 1)
        voice_row_lay.addWidget(self.spn_voice_speed)
        voice_row_lay.addWidget(self.btn_voice_test)
        voice_btns = QWidget()
        voice_btns_lay = QHBoxLayout(voice_btns)
        voice_btns_lay.setContentsMargins(0, 0, 0, 0)
        voice_btns_lay.addWidget(self.btn_voice_pack)
        voice_btns_lay.addWidget(self.btn_voice_cable)
        voice_btns_lay.addStretch(1)
        voice_tip = ("雙向對話時，把「我」說的話翻成的英文用本機 Kokoro 語音念出來，送進 Teams：\n"
                     "• 裝了免費的 VB-CABLE：語音念到「CABLE Input」，Teams 的麥克風選「CABLE Output」；\n"
                     "  同時把你的真麥克風轉送過去，對方照常聽得到你本人（念的時候只送語音）。要開著本 App 才有轉送。\n"
                     "• 沒裝 VB-CABLE：從喇叭播放，Teams 分享畫面時勾選「包含電腦音效」對方才聽得到。\n"
                     "按工具列 🔊、設定快捷鍵或右鍵字幕卡「🔊 念給對方聽」念出最新一句；也可以設成說完自動念。\n"
                     "第一次使用要下載語音包（約 124 MB，只下載一次）。")
        self._add_tip_row(form_asr, "念給對方聽：", self.chk_voice_out, voice_tip)
        self._add_tip_row(form_asr, "語音與語速：", voice_row, voice_tip)
        self._add_tip_row(form_asr, "自動念：", self.chk_voice_auto, voice_tip)
        self._add_tip_row(form_asr, "麥克風轉送：", self.chk_voice_passthrough, voice_tip)
        ptt_tip = ("雙向對話時用：按住「快捷鍵」分頁設定的「按住說話」鍵講中文，放開就把這句翻成英文念給對方，像對講機。\n"
                   "沒按的時候麥克風什麼都不送（旁邊的人講話不會被翻譯或送出去）；開著時對方只聽到英文語音，聽不到你的原聲。\n"
                   "要先設定快捷鍵，並打開上面的「念給對方聽」。")
        self._add_tip_row(form_asr, "按住說話：", self.chk_ptt, ptt_tip)
        self._add_tip_row(form_asr, "語音包與虛擬麥克風：", voice_btns, voice_tip)
        self._add_tip_row(form_asr, "", self.lbl_voice_status, voice_tip)
        peer_tip = ("讓對方看得到我說的話的譯文（雙向對話時是「我」說的話；其他收音方式是每一句）：\n"
                    "• 📋 複製：把最新一句的譯文放進剪貼簿，到 Teams 聊天貼上再送出。本 App 不會自己貼上或送出。\n"
                    "• 📺 字幕分享視窗：只有譯文的深色視窗（視窗名稱是 Live Subtitles）。在 Teams 按分享、選這個視窗，\n"
                    "  對方就看得到字幕；視窗拉大字就變大，只顯示已經定稿的字。\n"
                    "兩個功能在系統匣選單一直都有，也可以到「快捷鍵」設定組合鍵；工具列按鈕在「外觀與工具列」兩種模式各自勾選。")
        self._add_tip_row(form_asr, "自動複製譯文：", self.chk_peer_copy_auto, peer_tip)
        helper_tip = ("會議小幫手：別人叫你的名字，或叫了你之後接著問問題，那一句字幕的邊框變成琥珀色，上面標「🔔 叫到你」或「❓ 問你」。\n"
                      "• 比對的名字：Teams 上你自己的顯示名稱（自動），加上這裡填的英文名、暱稱（用逗號或「、」分開）。\n"
                      "• 只看講完的句子；你自己說的話（雙向對話的麥克風）不看。沒有名字可以比對時什麼都不會發生。\n"
                      "• 「別人的問句也標出來」預設關：會議裡問句很多，全部亮起來就不像提示了。")
        self._add_tip_row(
            form_asr, "開會自動開始：", self.chk_auto_start_meeting,
            "Teams 開始使用麥克風（在會議或通話裡，靜音也算）連續 4 秒 → 自動開始監聽；麥克風放開 8 秒 → 自動停止，逐字稿照常存好。\n"
            "• 只停自動開始的那一場：你自己按開始的，會議結束時不會幫你停。\n"
            "• 會議中你自己按停止，這場會議就不會再自動開始。\n"
            "• 偵測看的是 Windows 記錄的「哪個程式在用麥克風」，不讀會議內容、不看視窗標題。",
        )
        self._add_tip_row(
            form_asr, "不讓電腦睡眠：", self.chk_keep_awake,
            "開始監聽後，電腦不會自動睡眠、螢幕不會自動關掉（例如看影片或長時間開會沒動滑鼠時）。\n"
            "• 只在監聽中有效：按停止、強制中斷或關掉 EI，就恢復 Windows 原本的電源設定。\n"
            "• 不會改 Windows 的電源設定；自己按睡眠、闔上筆電或按電源鍵照樣會睡。\n"
            "• 預設關。用電池時會比較耗電。",
        )
        self._add_tip_row(form_asr, "被點名提示：", self.chk_helper_callout, helper_tip)
        self._add_tip_row(form_asr, "我的英文名／暱稱：", self.txt_helper_names, helper_tip)
        self._add_tip_row(form_asr, "問句：", self.chk_helper_questions, helper_tip)
        self._add_tip_row(form_asr, "字幕分享視窗：", self.spn_peer_lines, peer_tip)
        self._add_tip_row(
            form_asr, "分享視窗提早出字：", self.chk_peer_live,
            "句子還沒講完，前面已經定稿的段落（你字幕上的白字）先顯示在字幕分享視窗，對方不用等整句講完。\n"
            "顯示出來的字不會再改，只會往後接；還沒定稿的橘字不會顯示。\n"
            "需要開著「逐段定稿」才有段落可以提早顯示。複製譯文不受影響：複製的一直是整句講完的譯文。",
        )
        self._add_tip_row(
            form_asr,
            "語音辨識引擎：",
            self.cmb_asr_provider,
            "選擇語音轉文字 (ASR) 執行方式：\n• 本機 Whisper：免聯網費用且保障隱私。\n• 雲端 STT API：改由雲端端點進行辨識，幾乎不佔本機記憶體。",
        )
        self._add_tip_row(
            form_asr,
            "本機 Whisper 模型：",
            self.cmb_whisper_model,
            "決定語音辨識模型大小：\n• tiny/base/small：載入快、省記憶體（推薦 small）。\n• medium/large-v3-turbo：多語精度最高但佔較多記憶體與顯存。",
        )
        self._add_tip_row(
            form_asr,
            "本機運算裝置：",
            self.cmb_whisper_device,
            "選擇 Whisper 執行硬體：有 NVIDIA 顯示卡強烈建議選「自動」或「強制 GPU」以獲得最高即時性。",
        )
        self._add_tip_row(
            form_asr,
            "記憶體與精度模式：",
            self.cmb_whisper_compute,
            "控制 GPU 權重量化精度：\n• int8_float16：可減少約 1GB~1.7GB 記憶體佔用並加快推論速度（推薦）。\n• float16：保留原始半精度權重，占用記憶體較大。",
        )
        self._add_tip_row(
            form_asr,
            "來源說話語言：",
            self.cmb_source_lang,
            "設定發言者使用的語言。「自動偵測」可應付多語混合會議；指定單一語言可進一步降低辨識誤判與延遲。",
        )
        self._add_tip_row(
            form_asr,
            "翻譯目的語言：",
            self.cmb_target_lang,
            "設定字幕與紀錄最終要翻譯成的目標語言（可隨時自由切換，亦可在主視窗工具列快速選擇）。",
        )
        self._add_tip_row(
            form_asr,
            "雲端 STT Base URL：",
            self.txt_stt_url,
            "僅於選用「雲端 STT」時生效，填入與 OpenAI Audio Transcriptions 相容的端點網址。",
        )
        self._add_tip_row(
            form_asr,
            "雲端 STT API Key：",
            self.txt_stt_key,
            "僅於選用「雲端 STT」時需要的驗證金鑰，儲存在本機設定檔中。",
        )
        self._add_tip_row(
            form_asr,
            "雲端 STT 模型：",
            self.txt_stt_model,
            "僅於選用「雲端 STT」時使用的模型名稱（如 whisper-large-v3-turbo）。",
        )
        self._add_tip_row(
            form_asr,
            "雲端辨識備援：",
            self.chk_stt_fallback,
            "雲端語音辨識額度用完、被拒絕或連不上時，自動改用這台電腦的本機辨識，雲端恢復後自動切回。\n"
            "只在翻譯模式選「智慧自動」時才會自動切換；自己選定其他翻譯模式時，一律照你選的雲端辨識做。\n"
            "只會用這台已經下載過的語音模型，不會自動下載。關閉後雲端不能用時不會改用本機辨識。",
        )
        self._add_tip_row(
            form_asr,
            "停頓斷句靈敏度：",
            self.spn_vad_silence,
            "偵測到說話停頓幾毫秒後就將該句送出翻譯：\n• 數值越低反應越快但容易切碎長句。\n• 數值越高句子越完整但出字稍慢（建議 700~900 ms）。",
        )
        self.chk_adaptive_split = QCheckBox("長句自動提早斷句（講話不停時，在換氣或短句間隙就先翻譯）")
        self.spn_adaptive_split = QDoubleSpinBox()
        self.spn_adaptive_split.setRange(2.0, 10.0)
        self.spn_adaptive_split.setSingleStep(0.5)
        self.spn_adaptive_split.setSuffix(" 秒")
        self.chk_adaptive_split.toggled.connect(self.spn_adaptive_split.setEnabled)
        split_box = QWidget()
        split_lay = QHBoxLayout(split_box)
        split_lay.setContentsMargins(0, 0, 0, 0)
        split_lay.addWidget(self.chk_adaptive_split, 1)
        split_lay.addWidget(QLabel("目標句長："))
        split_lay.addWidget(self.spn_adaptive_split)
        self._add_tip_row(
            form_asr,
            "自適應斷句：",
            split_box,
            "避免講者一口氣講很久時，要等整段結束才出翻譯、讀者來不及看：\n"
            "• 句子超過「目標句長」後，只要出現較短的停頓（換氣、短句間隙）就先送出翻譯。\n"
            "• 句子到達長度上限時，會切在最近最安靜的位置，不會切在字中間，剩下的內容接到下一句。\n"
            "• 目標句長越短，字幕出得越快但句子越零碎（建議 4～6 秒）。",
        )
        self.chk_progressive_commit = QCheckBox("講到一半就先翻譯已講完的子句（逗號、句號處），同一句的譯文一段段接上")
        self._add_tip_row(
            form_asr,
            "逐段定稿：",
            self.chk_progressive_commit,
            "長句不必等整句講完才出翻譯：\n"
            "• 某一段在連續兩次辨識都相同、並以逗號或句號結尾時，就先定稿並翻譯。\n"
            "• 定稿的譯文不會再變動；原文仍會持續更新到整句結束。\n"
            "• 預設關：分段翻譯看不到後半句，實測譯文品質比整句翻譯差；關著時講話中仍有橘字預覽，白字等整句講完一次翻好。",
        )
        self._add_tip_row(
            form_asr,
            "即時原文更新週期：",
            self.spn_interim,
            "講話尚未結束前，每隔幾秒更新一次正在辨識的灰色預覽字幕。",
        )

        self.chk_speaker_diarization = QCheckBox("分辨不同說話人聲並各自標記姓名／顏色")
        self.chk_speaker_split = QCheckBox("換人講話視同停頓並立即翻譯（不必等靜音）")
        self.cmb_speaker_sens = QComboBox()
        self.cmb_speaker_sens.addItem("保守（低：單人說長句不易誤切）", "low")
        self.cmb_speaker_sens.addItem("均衡（中：準確區分且迅速反應・推薦）", "medium")
        self.cmb_speaker_sens.addItem("靈敏（高：快速捕捉短插話與換手）", "high")
        self.chk_capture_chat_names = QCheckBox("自動從 Teams／Zoom／LINE／Google Meet 抓取人名")
        self.chk_ocr_lookup = QCheckBox("無法從標題取得講者時，啟用視窗畫面 OCR＋線上輔助搜尋")
        self.chk_name_cards = QCheckBox("看影片時，從畫面上的名牌自動填講者名字")
        self.chk_ocr_lookup.toggled.connect(self.chk_name_cards.setEnabled)
        self.txt_mic_speaker = QLineEdit()

        self._add_tip_row(
            form_asr,
            "說話者聲紋區分：",
            self.chk_speaker_diarization,
            "使用本機 3D-Speaker CAM++ 神經網路聲紋模型即時分辨不同人的聲音，為每位發言者建立專屬標籤與色彩。",
        )
        self._add_tip_row(
            form_asr,
            "換人即停頓翻譯：",
            self.chk_speaker_split,
            "當偵測到其他人接話（即使中間完全沒停頓靜音）時，視同停頓立即定稿並翻譯上一位說話者的內容。",
        )
        self._add_tip_row(
            form_asr,
            "人聲切換靈敏度：",
            self.cmb_speaker_sens,
            "調整判斷「換另一人說話」的聲紋差異門檻；若同一人常被切半請選「保守」，若多人快速輪流插話請選「靈敏」。",
        )
        self._add_tip_row(
            form_asr,
            "抓取聊天程式人名：",
            self.chk_capture_chat_names,
            "透過 Windows UI Automation 即時讀取 Microsoft Teams／Zoom／LINE／Google Meet 正在發言標籤、輔助字幕人名與與會者名單，並自動對應到聲音。",
        )
        self._add_tip_row(
            form_asr,
            "畫面 OCR 與線上識別：",
            self.chk_ocr_lookup,
            "觀看 YouTube／Twitch／網頁影片且視窗標題未標明講者時，自動擷取目標視窗畫面執行本機 Windows OCR 並結合影片平台資料辨識主持／頻道主姓名。",
        )
        self._add_tip_row(
            form_asr,
            "影片名牌：",
            self.chk_name_cards,
            "新聞、訪談影片畫面上出現「職稱＋姓名」的名牌（例如「國民黨主席 鄭麗文」）時，用本機 Windows OCR 讀出來。"
            "同一位講者有兩句以上說話時畫面上都只有這張名牌，才會把名字填上；你自己取的名字不會被改。"
            "只在本機辨識、畫面不存檔、不連網；會議視窗不會辨識。需要同時開啟上面的「畫面 OCR」與「抓取聊天程式人名」。",
        )
        self._add_tip_row(
            form_asr,
            "麥克風本人名稱：",
            self.txt_mic_speaker,
            "當音訊來源切到「麥克風」時顯示於字幕與逐字稿的名稱（預設：我 (麥克風)）。",
        )
        tabs.addTab(tab_asr, "音訊、辨識與語者")

        # --- Tab 2: Translation ---
        tab_trans, form_trans = self._make_scrollable_form_tab()

        self.cmb_provider = QComboBox()
        for key, info in PROVIDER_PRESETS.items():
            self.cmb_provider.addItem(info["label"], key)

        self.cmb_online_service = QComboBox()
        for svc_key, svc_label in ONLINE_SERVICES.items():
            self.cmb_online_service.addItem(svc_label, svc_key)

        self.txt_trans_url = QLineEdit()
        self.txt_trans_key = QLineEdit()
        self.txt_trans_key.setEchoMode(QLineEdit.EchoMode.Password)

        model_row = QHBoxLayout()
        model_row_widget = QWidget()
        model_row_widget.setLayout(model_row)
        model_row.setContentsMargins(0, 0, 0, 0)
        self.cmb_trans_model = QComboBox()
        self.cmb_trans_model.setEditable(True)
        self.btn_refresh_models = QPushButton("偵測模型")
        model_row.addWidget(self.cmb_trans_model, 1)
        model_row.addWidget(self.btn_refresh_models)

        self.chk_translate_interim = QCheckBox("講話未停頓時也預覽翻譯（建議僅雲端快速 API 時勾選）")
        self.chk_smart_preview = QCheckBox("講到完整子句就先預覽翻譯（橘字），翻好後變白字")
        self.chk_hidden_power_save = QCheckBox("視窗隱藏或縮小時省電（只做講完一句的辨識與翻譯）")
        self.spn_context = QSpinBox()
        self.spn_context.setRange(0, 10)

        self.btn_test_trans = QPushButton("測試翻譯連線")
        self.lbl_test_result = QLabel("")
        self.lbl_test_result.setWordWrap(True)

        self._add_tip_row(
            form_trans,
            "翻譯服務預設組：",
            self.cmb_provider,
            "選擇翻譯引擎來源：\n• 智慧自動：已下載 AI 離線翻譯就優先使用；否則偵測 LM Studio / Ollama 本機模型，若未啟動則自動改用下方選定的免設定線上翻譯。\n• LM Studio / Ollama：強制使用本機 LLM 翻譯（斷網可用）。\n• 免費線上翻譯 / 指定線上服務：不需開 LM Studio 或 API Key 直接線上翻譯。\n• OpenAI / Gemini 等：使用外部付費 API。",
        )
        self._add_tip_row(
            form_trans,
            "免設定線上翻譯服務：",
            self.cmb_online_service,
            "當未開啟 LM Studio、或選擇「免費線上翻譯」時，指定要採用的免 Key 線上翻譯服務（可選智慧備援、Google GTX、Google Clients5 或 MyMemory）。",
        )
        self._add_tip_row(
            form_trans,
            "API Base URL：",
            self.txt_trans_url,
            "LLM 或 OpenAI 相容端點網址（例如 LM Studio 預設 http://127.0.0.1:1234/v1）。",
        )
        self._add_tip_row(
            form_trans,
            "API Key（本機/免設定免填）：",
            self.txt_trans_key,
            "雲端 LLM 端點所需金鑰；本機 LM Studio / Ollama 或免費線上服務可留空。",
        )
        self._add_tip_row(
            form_trans,
            "翻譯模型（auto=自動）：",
            model_row_widget,
            "選定後會嚴格鎖定該模型名稱；即使在 LM Studio 中按 Eject 卸載模型，翻譯時仍會自動重新載入您指定的同一模型，不會偷偷換成其他模型。",
            extra_widgets=(self.cmb_trans_model, self.btn_refresh_models),
        )
        self._add_tip_row(
            form_trans,
            "前文脈絡句數：",
            self.spn_context,
            "提供前幾句對話給 LLM 參考，讓代名詞與上下文語氣翻譯更準確（線上免費服務不使用此項）。",
        )
        self.btn_learned = QPushButton("管理學到的修正…")
        self.btn_learned.clicked.connect(self._open_learned)
        self._add_tip_row(
            form_trans,
            "學到的修正（v3.15）：",
            self.btn_learned,
            "右鍵字幕卡選「修正這句」改過的錯字與譯法會記下來，之後自動套用；在這裡查看、刪除或全部清除。只存在這台電腦，不會上傳。",
        )
        self.chk_term_suggest = QCheckBox("常聽到的縮寫與會議名單上的名字，建議加入專有名詞")
        self._set_tip(self.chk_term_suggest, "會議中同一個縮寫或英文名字出現 3 句以上、或 Teams 名單上的名字還不在專有名詞時，字幕區上方會出現一次建議，按「加入」就好；按「不用了」以後不再建議這個詞。")
        form_trans.addRow("", self.chk_term_suggest)
        self.spn_llm_timeout = QDoubleSpinBox()
        self.spn_llm_timeout.setRange(3.0, 60.0)
        self.spn_llm_timeout.setSingleStep(1.0)
        self.spn_llm_timeout.setSuffix(" 秒")
        self._add_tip_row(
            form_trans,
            "LLM 回應逾時：",
            self.spn_llm_timeout,
            "本機（LM Studio／Ollama）或雲端大語言模型翻譯一句最多等多久：\n"
            "• 智慧自動：逾時後 60 秒內改用免費線上翻譯，再不行用離線翻譯包，翻譯不會停住。\n"
            "• 指定 LM Studio／Ollama：逾時只退回離線翻譯包（不會把內容送到線上服務）。\n"
            "• 模型很大或電腦較慢時可調高（建議 8～20 秒）。",
        )
        self._set_tip(
            self.chk_translate_interim,
            "講話還在進行中即同步呼叫翻譯；本機小型模型若負載較高不建議勾選，以免延遲正式定稿句。",
        )
        form_trans.addRow("", self.chk_translate_interim)
        self._set_tip(
            self.chk_smart_preview,
            "只有新的一段子句（逗號、句號處）或很長沒停的句子才送去預翻譯，不會每次辨識都翻。\n"
            "• 只用在不按次計費的引擎：AI 離線翻譯、離線包、LM Studio／Ollama、免費線上翻譯。\n"
            "• 付費雲端 API 不會預翻譯（避免多花錢）；勾了上面「未停頓也預覽翻譯」時改用那個模式。",
        )
        form_trans.addRow("", self.chk_smart_preview)
        self._set_tip(
            self.chk_hidden_power_save,
            "字幕視窗藏到系統匣或縮小時，暫停「邊講邊出字」的暫時辨識與預翻譯，每句講完照常辨識、翻譯、存逐字稿。\n"
            "• 實測顯示卡功耗約從 40 W 降到 24 W（跟沒開 App 差不多），定稿延遲不變。\n"
            "• 恢復顯示後 0.5 秒內接上；隱藏期間的句子會提示「隱藏期間 N 句」，按一下在逐字稿裡看。\n"
            "• 雙向對話模式不省（防回音需要暫時辨識）。",
        )
        form_trans.addRow("", self.chk_hidden_power_save)
        self._set_tip(self.btn_test_trans, "立即以目前視窗選定的翻譯引擎與來源／目的語言發送一句測試句，確認連線與品質。")
        form_trans.addRow("", self.btn_test_trans)
        self._add_tip_row(form_trans, "測試結果：", self.lbl_test_result, "顯示偵測模型清單或連線測試回傳的譯文結果。")
        tabs.addTab(tab_trans, "翻譯模型")

        self.cmb_provider.currentIndexChanged.connect(self._on_provider_changed)
        # v4.0.3：金鑰跟著網址走，不會把 A 家的送給 B 家
        self._trans_slot = cloud_models.KeySlot(self.txt_trans_url, self.txt_trans_key)
        self._stt_slot = cloud_models.KeySlot(self.txt_stt_url, self.txt_stt_key)
        self.txt_trans_url.editingFinished.connect(self._trans_slot.sync)
        self.txt_stt_url.editingFinished.connect(self._stt_slot.sync)
        self.btn_refresh_models.clicked.connect(self._refresh_models)
        self.btn_test_trans.clicked.connect(self._test_translation)

        # --- Tab 3: Glossary ---
        tab_gloss = QWidget()
        v_gloss = QVBoxLayout(tab_gloss)
        lbl_gloss_desc = QLabel("設定特定技術詞彙、產品代號或人名翻譯規則（同時用於優化 Whisper 辨識與翻譯）：")
        self._set_tip(lbl_gloss_desc, "將會議常見英文縮寫或專有名詞加入此表，可大幅提升 Whisper 辨識準確度並讓翻譯結果統一。")
        v_gloss.addWidget(lbl_gloss_desc)
        self.tbl_glossary = QTableWidget(0, 2)
        self.tbl_glossary.setHorizontalHeaderLabels(["原文詞彙", "建議譯法 / 保留規則"])
        self.tbl_glossary.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._set_tip(self.tbl_glossary, "左欄輸入原文關鍵字（如 EVT、PCB），右欄輸入希望保留或翻譯成的詞彙；雙擊表格即可編輯。")
        v_gloss.addWidget(self.tbl_glossary)

        gloss_btns = QHBoxLayout()
        btn_add_row = QPushButton("＋ 新增詞條")
        btn_del_row = QPushButton("－ 刪除選取列")
        btn_reset_gloss = QPushButton("加入製造業詞彙")
        btn_prep_gloss = QPushButton("📋 會前備詞…")
        btn_prep_gloss.setObjectName("btnTermPrep")
        self._set_tip(btn_add_row, "在詞彙表最下方新增一筆空白詞彙規則。")
        self._set_tip(btn_del_row, "刪除目前表格中所選取的那一列詞彙。")
        self._set_tip(btn_reset_gloss, "加入 16 個電子製造業常用縮寫（BOM、EVT、DVT、PVT、MP…）。你已經有的詞不會被改。MP 會固定翻成「量產」，看一般影片時可能不適合。")
        self._set_tip(btn_prep_gloss, "從會議邀請、議程或簡報（.pptx／.docx／.ics…）找出人名、產品名與縮寫，勾選後加到這張表的最前面。")
        gloss_btns.addWidget(btn_add_row)
        gloss_btns.addWidget(btn_del_row)
        gloss_btns.addStretch()
        gloss_btns.addWidget(btn_reset_gloss)
        v_gloss.addLayout(gloss_btns)
        # v3.64：第二排＝從別的地方加詞（會前備詞、同事給的）與分享（一排放不下 12 種語言的字）
        gloss_btns = QHBoxLayout()
        gloss_btns.addWidget(btn_prep_gloss)
        btn_share_gloss = QPushButton("📤 分享給同事…")
        btn_share_gloss.setObjectName("btnTeamShare")
        btn_import_gloss = QPushButton("📥 匯入同事的詞彙…")
        btn_import_gloss.setObjectName("btnTeamImport")
        self._set_tip(btn_share_gloss, "勾選要分享的詞存成檔案（.tltterms 或 .csv），傳給同部門的同事匯入。")
        self._set_tip(btn_import_gloss, "匯入同事給的詞彙檔：一個一個勾；你已經有的詞保留你的寫法，新的詞加在最後面。")
        # v3.73：法／西／葡文三顆放一排，在 100 % 縮放的螢幕上剛好擠不下（字被截、視窗撐到 846 寬，量到時好時壞）→ 會前備詞自己一排
        gloss_btns.addStretch()
        v_gloss.addLayout(gloss_btns)
        gloss_btns = QHBoxLayout()
        gloss_btns.addWidget(btn_share_gloss)
        gloss_btns.addWidget(btn_import_gloss)
        gloss_btns.addStretch()
        v_gloss.addLayout(gloss_btns)
        tabs.addTab(tab_gloss, "專業詞彙表")

        btn_add_row.clicked.connect(lambda: self.tbl_glossary.insertRow(self.tbl_glossary.rowCount()))
        btn_del_row.clicked.connect(self._delete_glossary_row)
        btn_reset_gloss.clicked.connect(self._add_manufacturing_terms)
        btn_prep_gloss.clicked.connect(self._open_term_prep)
        btn_share_gloss.clicked.connect(lambda: self._open_team_terms("export"))
        btn_import_gloss.clicked.connect(lambda: self._open_team_terms("import"))

        # --- Tab 4: UI, Fonts & Window Behaviour ---
        tab_ui, form_ui = self._make_scrollable_form_tab()

        self.cmb_close_action = QComboBox()
        self.cmb_close_action.addItem("每次點擊 ✕ 時詢問（可選縮到右下角工具列或結束）", "ask")
        self.cmb_close_action.addItem("縮小到右下角工具列（系統匣背景待命）", "minimize_tray")
        self.cmb_close_action.addItem("直接結束並關閉程式", "exit")

        self.cmb_theme_skin = QComboBox()
        for sid, sp in SKIN_PRESETS.items():
            self.cmb_theme_skin.addItem(str(sp["label"]), sid)
        self.cmb_theme_skin.currentIndexChanged.connect(
            lambda: self._apply_dialog_stylesheet(self.spn_font_ui.value() or 13)
        )

        self.chk_subtitle_mode = QCheckBox("🎬 電影模式（極簡透明條狀字幕框，可縮放至 340×64 並拖曳到任何螢幕畫面）")

        self.cmb_font_mode = QComboBox()
        self.cmb_font_mode.addItem("全域統一縮放（一鍵等比放大縮小主視窗與設定選單）", "global")
        self.cmb_font_mode.addItem("個別微調（獨立設定工具列、原文、譯文、狀態列與選單字體）", "custom")

        self.chk_font_auto_fit = QCheckBox("字幕字體依視窗大小與保留句數自動縮放塞滿視窗（推薦）")

        self.cmb_auto_fit_mode = QComboBox()
        self.cmb_auto_fit_mode.addItem("穩定防抖動（僅溢出或持續留白 3.5 秒後微調・推薦）", "balanced")
        self.cmb_auto_fit_mode.addItem("僅調整視窗大小時縮放（字幕完全不跳動・僅防溢出）", "resize_only")
        self.cmb_auto_fit_mode.addItem("即時緊貼視窗（每次句數變化立即填滿留白）", "realtime")

        global_row = QHBoxLayout()
        global_row_widget = QWidget()
        global_row_widget.setLayout(global_row)
        global_row.setContentsMargins(0, 0, 0, 0)
        self.sld_global_font = QSlider(Qt.Orientation.Horizontal)
        self.sld_global_font.setRange(80, 200)
        self.spn_global_font = QSpinBox()
        self.spn_global_font.setRange(80, 200)
        self.spn_global_font.setSingleStep(5)
        self.spn_global_font.setSuffix(" %")
        global_row.addWidget(self.sld_global_font, 1)
        global_row.addWidget(self.spn_global_font)

        self.grp_custom_fonts = QGroupBox("各區塊個別字體大小（px）")
        custom_form = QFormLayout(self.grp_custom_fonts)
        custom_form.setSpacing(8)

        self.spn_font_toolbar = QSpinBox()
        self.spn_font_toolbar.setRange(10, 26)
        self.spn_font_toolbar.setSuffix(" px")

        self.spn_font_orig = QSpinBox()
        self.spn_font_orig.setRange(10, 36)
        self.spn_font_orig.setSuffix(" px")

        self.spn_font_zh = QSpinBox()
        self.spn_font_zh.setRange(12, 52)
        self.spn_font_zh.setSuffix(" px")

        self.spn_font_status = QSpinBox()
        self.spn_font_status.setRange(9, 22)
        self.spn_font_status.setSuffix(" px")

        self.spn_font_ui = QSpinBox()
        self.spn_font_ui.setRange(10, 26)
        self.spn_font_ui.setSuffix(" px")

        self._add_tip_row(custom_form, "主視窗工具列／按鈕：", self.spn_font_toolbar, "調整主視窗上方控制按鈕與下拉選單的文字大小。")
        self._add_tip_row(custom_form, "主視窗原文（外語）：", self.spn_font_orig, "調整未開啟「自適字體」時原文欄的預設字體大小。")
        self._add_tip_row(custom_form, "主視窗目標語言譯文：", self.spn_font_zh, "調整未開啟「自適字體」時譯文主字幕的預設字體大小。")
        self._add_tip_row(custom_form, "主視窗底部狀態列：", self.spn_font_status, "調整主視窗最底端 GPU／模型與快捷鍵提示列字體大小。")
        self._add_tip_row(custom_form, "設定選單與逐字稿視窗：", self.spn_font_ui, "調整本設定視窗、歷史逐字稿視窗與診斷視窗的介面字體大小。")

        opacity_row = QHBoxLayout()
        opacity_row_widget = QWidget()
        opacity_row_widget.setLayout(opacity_row)
        opacity_row.setContentsMargins(0, 0, 0, 0)
        self.sld_opacity = QSlider(Qt.Orientation.Horizontal)
        self.sld_opacity.setRange(0, 100)
        self.sld_opacity.setSingleStep(1)
        self.sld_opacity.setPageStep(5)
        self.lbl_opacity_val = QLabel("88 %")
        self.lbl_opacity_val.setMinimumWidth(46)
        self.sld_opacity.valueChanged.connect(lambda v: self.lbl_opacity_val.setText(f"{v} %"))
        opacity_row.addWidget(self.sld_opacity, 1)
        opacity_row.addWidget(self.lbl_opacity_val)

        self.spn_max_lines = QSpinBox()
        self.spn_max_lines.setRange(1, 8)

        self.chk_always_on_top = QCheckBox("視窗鎖定於最上層（蓋在所有視窗上方；關閉可參與 Windows 螢幕排列）")
        self.chk_show_speaker_name = QCheckBox("在每句字幕上方顯示說話者人名與顏色標記（點擊可快速改名）")
        self.chk_show_orig = QCheckBox("同時顯示原文與譯文對照")
        self.chk_pace_dwell = QCheckBox("每句至少顯示到讀完才換下一句（依語速自動調整，講太快時暫時多一行）")
        self.chk_merge_short = QCheckBox("同一人很快接著講的短句合併成一句顯示")
        self.chk_reading_guide = QCheckBox("原文顏色導讀：剛辨識到的字全亮、較舊的字半透明")
        self.chk_autosave = QCheckBox("自動儲存會議雙語逐字稿 (.md / .txt)")

        self._toolbar_specs: tuple[tuple[str, str, str], ...] = (
            ("tb_show_status", "🚦 狀態燈與處理進度文字", "在主視窗上方顯示待命、背景初始化或監聽狀態文字。"),
            ("tb_show_level", "📶 即時音量計量條", "在主視窗上方顯示音訊輸入音量動態條。"),
            ("tb_show_lang_badge", "🔖 偵測語言配對徽章", "在主視窗上方顯示目前的語言配對標籤（如 AUTO → 繁中）。"),
            ("tb_show_audio_source", "🔊 音訊來源切換選單", "在主視窗上方顯示「系統音訊 / Teams專屬 / 鎖定視窗 / 麥克風」選單。"),
            ("tb_show_window_picker", "🎯 準心鎖定視窗按鈕", "在主視窗上方顯示類似 Process Explorer 的拖曳準心鈕，拖放到任一螢幕視窗即可鎖定聲音與講者來源。"),
            ("tb_show_langs", "🌐 來源與目標語言選單", "在主視窗上方顯示來源與目標翻譯語言下拉選單。"),
            ("tb_show_trans_engine", "🧠 翻譯引擎無縫切換選單", "在主視窗上方顯示「智慧自動 / 離線翻譯 / 免費線上 / LM Studio / Ollama」快速切換選單，翻譯中可即時無縫切換。"),
            ("tb_show_online_service", "🆓 免費線上翻譯服務選單", "勾選後在主視窗上方顯示「線上自動 / Google GTX / Google Web / MyMemory」快速切換選單。"),
            ("tb_show_offline_packs", "📦 離線語言包管理按鈕", "在主視窗上方顯示離線語言包快捷鈕，隨時檢視容量、下載進度或管理語言包。"),
            ("tb_show_autofit", "🔠 自適字體按鈕", "在主視窗上方顯示「🔠 自適字體」開關按鈕。"),
            ("tb_show_opacity", "💧 背景透視度調整條 (1%)", "在主視窗上方顯示 0%～100% 背景透明度滑桿（支援滾輪微調）。"),
            ("tb_show_subtitle_mode", "🎬 電影模式按鈕", "在主視窗上方顯示「🎬 電影模式」快速切換按鈕，隨時縮小成純電影字幕條。"),
            ("tb_show_skin_picker", "🎨 介面皮膚快速切換鈕", "在主視窗上方顯示「🎨 皮膚」快速切換鈕，免開設定即可即時切換多種質感配色。"),
            ("tb_show_topmost", "📌 鎖定最上層／關閉按鈕", "在主視窗上方顯示「📌 最上層：鎖定 / 關閉」快速切換按鈕。"),
            ("tb_show_clickthrough", "🔓 滑鼠穿透切換按鈕", "在主視窗上方顯示「🔓 穿透 / 🔒 解鎖」按鈕。"),
            ("tb_show_speakers", "👥 說話者與人名按鈕", "在主視窗上方顯示「👥 語者」按鈕，檢視或綁定 Teams／聊天程式人名。"),
            ("tb_show_history", "📜 逐字稿歷史紀錄按鈕", "在主視窗上方顯示「📜 紀錄」按鈕。"),
            # v3.26：字幕顯示的快速調整也能放到一般模式（預設不顯示）
            ("tb_show_lines", "📝 顯示句數切換 (1~8 句)", "在主視窗上方顯示「句數」調整：一般模式同時顯示幾句字幕（跟上面的「顯示句數」是同一個設定）。"),
            ("tb_show_original", "📖 原文開關", "在主視窗上方顯示「原文」按鈕，一鍵切換是否顯示外語原文（跟「同時顯示原文與譯文對照」是同一個設定）。"),
            ("tb_show_guide", "🔦 原文導讀開關", "在主視窗上方顯示「導讀」按鈕，一鍵開關原文顏色導讀（原文跟著講者講到哪亮到哪；跟「原文顏色導讀」是同一個設定）。"),
            ("tb_show_font_size", "🔢 字級輸入", "在主視窗上方顯示字級輸入框：直接指定一般模式的字幕字級（手動指定時自動關閉自適應）。"),
            ("tb_show_font_family", "🅰 字型選擇", "在主視窗上方顯示字幕字型下拉選單（一般與電影模式共用）。"),
            ("tb_show_pause", "⏱ 停頓靈敏度", "在主視窗上方顯示「停頓」秒數調整：停頓多久即斷句翻譯。"),
            ("tb_show_interim", "🔁 原文更新週期", "在主視窗上方顯示「原文」秒數調整：說話途中多久刷新一次即時原文。"),
            ("tb_show_dictionary", "📚 線上查字典 (預設)", "在主視窗工具列最右邊顯示「📚」按鈕：先在字幕裡用滑鼠反白要查的字或片語，按一下就用瀏覽器開線上字典。"),
            # v3.39：📋 📺 各自一個勾選（以前在「音訊、辨識與語者」共用一個）；🔒 排列鎖
            ("tb_show_peer_copy", "📋 複製給對方", "在主視窗工具列顯示「📋」按鈕：把最新一句的譯文放進剪貼簿，到 Teams 聊天貼上再送出（本 App 不會自己貼上或送出）。"),
            ("tb_show_peer_window", "📺 字幕分享視窗", "在主視窗工具列顯示「📺」按鈕：開關只有譯文的字幕分享視窗（Live Subtitles），在 Teams 分享這個視窗對方就看得到。"),
            # v3.44 會議小幫手（兩種模式都有，鐵則 U36）
            ("tb_show_recap", "🗒 剛剛講了什麼", "在主視窗工具列顯示「🗒」按鈕：用你已經設定好的大型語言模型，把最近 5 分鐘的內容整理成幾條重點（送到雲端前每場會議會先問你）。"),
            ("tb_show_quick_reply", "💬 快速回話", "在主視窗工具列顯示「💬」按鈕：打中文，翻成對方的語言，可以複製到聊天，或念給對方聽。"),
            ("tb_show_region", "🔍 框選翻譯", "在主視窗工具列顯示「🔍」按鈕：框住螢幕任一塊（對方分享的簡報、聊天、網頁），用這台電腦的文字辨識讀出來再翻譯；框到的人名、術語可以勾選加入專有名詞。只在按的時候抓一次畫面，不存圖。"),  # v3.50（兩種模式都有，U36）
            ("tb_show_lock", "🔒 工具列排列鎖 (預設)", "在主視窗工具列顯示「🔒」按鈕：按一下解鎖後，工具列每個框框都能拖曳換位置，滑到框框右上角按 × 可以移除；再按一下鎖定並記住。"),
        )
        self.grp_toolbar = QGroupBox("主視窗工具列顯示項目（勾選即列於上方工具列；開始／設定／視窗按鈕固定顯示）")
        tb_grid = QGridLayout(self.grp_toolbar)
        tb_grid.setSpacing(8)
        self._tb_checks: Dict[str, QCheckBox] = {}
        for idx, (attr, label, tip) in enumerate(self._toolbar_specs):
            chk = QCheckBox(label)
            self._set_tip(chk, tip)
            self._tb_checks[attr] = chk
            tb_grid.addWidget(chk, idx // 2, idx % 2)

        # 電影模式專屬預設與獨立工具列項目設定
        self.grp_cinema = QGroupBox("🎬 電影模式專屬設定與工具列顯示項目（獨立記憶・僅「恢復全域預設」時還原預設）")
        cinema_lay = QVBoxLayout(self.grp_cinema)
        cinema_lay.setSpacing(8)
        cinema_form = QFormLayout()
        cinema_form.setSpacing(6)

        sub_op_row = QHBoxLayout()
        sub_op_wrap = QWidget()
        sub_op_wrap.setLayout(sub_op_row)
        sub_op_row.setContentsMargins(0, 0, 0, 0)
        self.sld_sub_opacity = QSlider(Qt.Orientation.Horizontal)
        self.sld_sub_opacity.setRange(0, 100)
        self.sld_sub_opacity.setSingleStep(1)
        self.sld_sub_opacity.setPageStep(5)
        self.lbl_sub_opacity_val = QLabel("5 %")
        self.lbl_sub_opacity_val.setMinimumWidth(46)
        self.sld_sub_opacity.valueChanged.connect(lambda v: self.lbl_sub_opacity_val.setText(f"{v} %"))
        sub_op_row.addWidget(self.sld_sub_opacity, 1)
        sub_op_row.addWidget(self.lbl_sub_opacity_val)

        self.spn_sub_max_lines = QSpinBox()
        self.spn_sub_max_lines.setRange(1, 3)
        self.spn_sub_max_lines.setSuffix(" 句")

        self.chk_sub_autofit = QCheckBox("電影模式預設開啟自適應字體")
        self.chk_sub_show_speaker = QCheckBox("電影模式顯示講者／使用者名稱（預設關閉）")
        self.chk_sub_toolbar_visible = QCheckBox("電影模式顯示控制工具列（預設開啟，確保快速調整）")
        self.chk_sub_auto_clear = QCheckBox("沒有下一句時字幕自動消失")
        self.spn_sub_auto_clear = QDoubleSpinBox()
        self.spn_sub_auto_clear.setRange(2.0, 60.0)
        self.spn_sub_auto_clear.setSingleStep(0.5)
        self.spn_sub_auto_clear.setDecimals(1)
        self.spn_sub_auto_clear.setSuffix(" 秒")

        self._add_tip_row(
            cinema_form,
            "電影模式背景透明度：",
            sub_op_wrap,
            "設定電影模式記憶的底板不透明度（出廠預設為 5%）；每次調整後自動記住。",
            extra_widgets=(self.sld_sub_opacity, self.lbl_sub_opacity_val),
        )
        self._add_tip_row(
            cinema_form,
            "電影模式顯示句數：",
            self.spn_sub_max_lines,
            "限制並記憶電影模式同時顯示 1～3 句字幕（出廠預設為 2 句）。",
        )
        self._set_tip(self.chk_sub_autofit, "進入電影模式時是否自動啟用自適應字體填滿字幕框（預設開啟）。")
        cinema_form.addRow("", self.chk_sub_autofit)
        self._set_tip(self.chk_sub_show_speaker, "是否在電影模式中顯示說話者人名（出廠預設關閉，可於電影工具列隨時切換）。")
        cinema_form.addRow("", self.chk_sub_show_speaker)
        self._set_tip(self.chk_sub_toolbar_visible, "控制電影模式上方控制條是否常駐顯示（預設開啟）。")
        cinema_form.addRow("", self.chk_sub_toolbar_visible)
        self._set_tip(self.chk_sub_auto_clear, "電影模式超過下面設定的秒數沒有下一句，畫面上的字幕自動消失（看片時對白結束不會一直留著字）；下一句一出來就照常顯示，逐字稿不受影響。")
        cinema_form.addRow("", self.chk_sub_auto_clear)
        self._add_tip_row(cinema_form, "字幕自動消失秒數：", self.spn_sub_auto_clear, "最後一句出現（或更新）後過多久沒有下一句就消失，預設 6 秒。")
        cinema_lay.addLayout(cinema_form)

        self._cinema_toolbar_specs: tuple[tuple[str, str, str], ...] = (
            ("sub_tb_show_lines", "📝 顯示句數切換 (1~3 句・預設)", "於電影字幕工具列顯示「1句 / 2句 / 3句」快速切換控制。"),
            ("sub_tb_show_auto_clear", "⏲ 字幕自動消失開關", "於電影字幕工具列顯示「⏲ 自動消失」按鈕，一鍵開關「沒有下一句時字幕自動消失」（秒數在上方設定）。"),
            ("sub_tb_show_original", "📖 原文開關 (預設)", "於電影字幕工具列顯示「原文」按鈕，一鍵切換是否顯示外語原文（關閉後只顯示譯文，倍速看片更好讀）。"),
            ("sub_tb_show_guide", "🔦 原文導讀開關", "於電影字幕工具列顯示「導讀」按鈕，一鍵開關原文顏色導讀（原文跟著講者講到哪亮到哪；跟「原文顏色導讀」是同一個設定）。"),
            ("sub_tb_show_dictionary", "📚 線上查字典 (預設)", "於電影字幕工具列最右邊顯示「📚」按鈕：先在字幕裡用滑鼠反白要查的字或片語，按一下就用瀏覽器開線上字典。"),
            ("sub_tb_show_swap", "🔀 語言互換按鈕 (預設)", "於電影字幕工具列顯示 ⇄ 按鈕，一鍵互換來源與目標語言（英→中 ⇄ 中→英）。"),
            ("sub_tb_show_opacity", "💧 透視調整條 (1%・預設)", "於電影字幕工具列顯示 0%～100% 透視 Bar（出廠預設 5%）。"),
            ("sub_tb_show_font_size", "🔢 字級輸入 (預設)", "於電影字幕工具列顯示字級輸入框（手動指定時自動關閉自適應）。"),
            ("sub_tb_show_pause", "⏱ 停頓靈敏度", "於電影字幕工具列顯示「停頓」秒數調整：停頓多久即斷句翻譯。"),
            ("sub_tb_show_interim", "🔁 原文更新週期", "於電影字幕工具列顯示「原文」秒數調整：說話途中多久刷新一次即時原文。"),
            ("sub_tb_show_font_family", "🅰 字型選擇", "於電影字幕工具列顯示字幕字型下拉選單。"),
            ("sub_tb_show_autofit", "🔠 自適字體按鈕", "於電影字幕工具列顯示自適應字體開關鈕。"),
            ("sub_tb_show_speaker_toggle", "👤 講者／使用者名稱開關", "於電影字幕工具列顯示「語者名」開關，可隨時顯示或隱藏說話者名稱。"),
            ("sub_tb_show_topmost", "📌 置頂鎖定按鈕", "於電影字幕工具列顯示「📌 置頂」切換按鈕。"),
            ("sub_tb_show_clickthrough", "🔓 滑鼠穿透按鈕", "於電影字幕工具列顯示「🔓 穿透」切換按鈕（也可用全域快捷鍵）。"),
            ("sub_tb_show_skin_picker", "🎨 皮膚快速切換", "於電影字幕工具列顯示介面皮膚切換按鈕。"),
            ("sub_tb_show_status", "🚦 狀態燈與進度文字", "於電影字幕工具列顯示待命／翻譯狀態文字。"),
            ("sub_tb_show_level", "📶 即時音量計量條", "於電影字幕工具列顯示音量動態條。"),
            ("sub_tb_show_lang_badge", "🔖 語言配對徽章", "於電影字幕工具列顯示語言配對標籤。"),
            ("sub_tb_show_audio_source", "🔊 音訊來源選單", "於電影字幕工具列顯示音源切換選單。"),
            ("sub_tb_show_window_picker", "🎯 準心鎖定視窗按鈕", "於電影字幕工具列顯示準心視窗鎖定鈕。"),
            ("sub_tb_show_langs", "🌐 來源與目標語言選單", "於電影字幕工具列顯示來源／目標語言下拉選單。"),
            ("sub_tb_show_trans_engine", "🧠 翻譯引擎無縫切換選單", "於電影字幕工具列顯示翻譯引擎切換選單。"),
            ("sub_tb_show_online_service", "🆓 免費線上翻譯服務選單", "於電影字幕工具列顯示免費線上服務選單。"),
            ("sub_tb_show_offline_packs", "📦 離線語言包管理鈕", "於電影字幕工具列顯示離線包管理按鈕。"),
            ("sub_tb_show_speakers", "👥 語者聲紋管理按鈕", "於電影字幕工具列顯示語者管理視窗按鈕。"),
            ("sub_tb_show_history", "📜 逐字稿紀錄按鈕", "於電影字幕工具列顯示歷史逐字稿按鈕。"),
            ("sub_tb_show_peer_copy", "📋 複製給對方", "於電影字幕工具列顯示「📋」按鈕：把最新一句的譯文放進剪貼簿，到 Teams 聊天貼上再送出（本 App 不會自己貼上或送出）。"),
            ("sub_tb_show_peer_window", "📺 字幕分享視窗", "於電影字幕工具列顯示「📺」按鈕：開關只有譯文的字幕分享視窗（Live Subtitles），在 Teams 分享這個視窗對方就看得到。"),
            ("sub_tb_show_recap", "🗒 剛剛講了什麼", "於電影字幕工具列顯示「🗒」按鈕：用你已經設定好的大型語言模型，把最近 5 分鐘的內容整理成幾條重點（送到雲端前每場會議會先問你）。"),
            ("sub_tb_show_quick_reply", "💬 快速回話", "於電影字幕工具列顯示「💬」按鈕：打中文，翻成對方的語言，可以複製到聊天，或念給對方聽。"),
            ("sub_tb_show_region", "🔍 框選翻譯", "於電影字幕工具列顯示「🔍」按鈕：框住螢幕任一塊（對方分享的簡報、聊天、網頁），用這台電腦的文字辨識讀出來再翻譯；框到的人名、術語可以勾選加入專有名詞。只在按的時候抓一次畫面，不存圖。"),
            ("sub_tb_show_lock", "🔒 工具列排列鎖 (預設)", "於電影字幕工具列顯示「🔒」按鈕：按一下解鎖後，工具列每個框框都能拖曳換位置，滑到框框右上角按 × 可以移除；再按一下鎖定並記住。"),
        )
        sub_tb_grid = QGridLayout()
        sub_tb_grid.setSpacing(6)
        self._sub_tb_checks: Dict[str, QCheckBox] = {}
        for idx, (attr, label, tip) in enumerate(self._cinema_toolbar_specs):
            chk = QCheckBox(label)
            self._set_tip(chk, tip)
            self._sub_tb_checks[attr] = chk
            sub_tb_grid.addWidget(chk, idx // 2, idx % 2)
        cinema_lay.addLayout(sub_tb_grid)

        # v3.20 工具列一鍵設定（精簡／會議／完整／出廠預設；勾選不符合任何一組＝自訂）
        from . import toolbar_presets as tbp

        self.cmb_tb_preset = QComboBox()
        self.cmb_tb_preset.setObjectName("tbPreset")
        for key, label in tbp.CHOICES:
            self.cmb_tb_preset.addItem(label, key)
        self.cmb_tb_preset.addItem(tbp.CUSTOM_LABEL, tbp.CUSTOM)
        self.lbl_tb_preset = QLabel("")
        self.lbl_tb_preset.setObjectName("tbPresetInfo")
        self.cmb_tb_preset.activated.connect(lambda _i: self._apply_tb_preset(self.cmb_tb_preset.currentData()))
        for chk in list(self._tb_checks.values()) + list(self._sub_tb_checks.values()):
            chk.toggled.connect(lambda _on: self._sync_tb_preset())
        tb_preset_row = QHBoxLayout()
        tb_preset_row.setContentsMargins(0, 0, 0, 0)
        tb_preset_row.addWidget(self.cmb_tb_preset)
        tb_preset_row.addWidget(self.lbl_tb_preset, 1)
        self._tb_preset_wrap = QWidget()
        self._tb_preset_wrap.setLayout(tb_preset_row)

        self._add_tip_row(
            form_ui,
            "🎨 介面皮膚主題：",
            self.cmb_theme_skin,
            "提供由 Google Stitch 設計系統打造的 5 套高品質演播廳與劇院配色皮膚；切換選單即可即時預覽並套用到主視窗與所有選單。",
        )
        self._add_tip_row(
            form_ui,
            "🎬 電影模式：",
            self.chk_subtitle_mode,
            "開啟後切換為無邊框電影字幕條（預設底板 5% 透明、顯示 2 句、開啟自適字體、關閉講者名稱並常駐顯示電影工具列），可拖曳至任一螢幕或影片上。",
        )
        self._add_tip_row(
            form_ui,
            "視窗鎖定於最上層：",
            self.chk_always_on_top,
            "勾選時主字幕視窗永遠浮在所有視窗上方（部分系統螢幕排列／Snap 挑選清單會隱藏置頂視窗）；取消勾選即可當成一般視窗參與螢幕分割與前後切換，也可隨時從主視窗工具列一鍵切換。",
        )
        self._add_tip_row(
            form_ui,
            "按下關閉 (✕) 按鈕時：",
            self.cmb_close_action,
            "設定點擊主視窗右上角 ✕ 按鈕時的行為：可選擇每次詢問、縮到右下角系統匣繼續待命，或直接關閉程式。",
        )
        self._add_tip_row(
            form_ui,
            "字幕自適應放大：",
            self.chk_font_auto_fit,
            "開啟後會自動依據視窗寬高與保留句數調整字幕字級填滿視窗，不必手動反覆調整字體大小。",
        )
        self._add_tip_row(
            form_ui,
            "字體自適應更新頻率：",
            self.cmb_auto_fit_mode,
            "解決長短句交替時字體忽大忽小的閃動問題：\n• 穩定防抖動（推薦）：只在確實溢出或長時間留白時平滑微調，講話停頓預覽期間保持固定大小。\n• 僅調整視窗大小時縮放：只有在拖拉視窗大小或溢出保護時才變動字級。\n• 即時緊貼視窗：每句定稿即緊密塞滿畫面。",
        )
        self._add_tip_row(
            form_ui,
            "字體調整模式：",
            self.cmb_font_mode,
            "選擇「全域統一縮放」可用單一百分比倍率等比縮放全部 UI；選擇「個別微調」可針對各區塊微調像素。",
        )
        self._add_tip_row(
            form_ui,
            "全域字體縮放倍率：",
            global_row_widget,
            "當字體調整模式為「全域統一縮放」時，以 80%~200% 等比放大或縮小按鈕、字幕與設定介面文字。",
            extra_widgets=(self.sld_global_font, self.spn_global_font),
        )
        self._set_tip(self.grp_custom_fonts, "在「個別微調」模式下單獨控制每個區域的文字像素大小。")
        form_ui.addRow(self.grp_custom_fonts)
        self._add_tip_row(
            form_ui,
            "背景不透明度：",
            opacity_row_widget,
            "調整主懸浮字幕視窗深色底板的透明度（0% 完全透明背景但文字清晰 ～ 100% 全不透明深色底板，每格 1%）。",
            extra_widgets=(self.sld_opacity, self.lbl_opacity_val),
        )
        self._add_tip_row(
            form_ui,
            "畫面保留句數：",
            self.spn_max_lines,
            "主字幕區同時保留顯示的最新句數（1～8 句）。調整後配合「自適字體」會自動匹配合適字級。",
        )
        self._add_tip_row(
            form_ui,
            "⚡ 工具列一鍵設定：",
            self._tb_preset_wrap,
            "一次決定主視窗與電影模式工具列要顯示哪些按鈕：精簡＝只留開始翻譯一定會用到的；會議＝加上講者、鎖定視窗、翻譯引擎、置頂、穿透；"
            "完整＝全部顯示；出廠預設＝跟新安裝一樣。選了之後下面的勾選仍可再微調（會顯示「自訂」）。",
            extra_widgets=(self.cmb_tb_preset, self.lbl_tb_preset),
        )
        self._set_tip(self.grp_toolbar, "自由決定主視窗上方工具列要顯示或隱藏哪些按鈕與選項，保持畫面清爽或放入更多快捷控制項。")
        form_ui.addRow(self.grp_toolbar)
        self._set_tip(self.grp_cinema, "專為「🎬 電影模式」設定獨立的透明度、句數、講者顯示及電影工具列可見按鈕；任何調整會自動記憶。")
        form_ui.addRow(self.grp_cinema)
        self._set_tip(self.chk_show_speaker_name, "在字幕卡片上方顯示說話者人名徽章（如 Alice Chen 或 語者 1）；點擊徽章可直接改名或套用 Teams 名單。")
        form_ui.addRow("", self.chk_show_speaker_name)
        self._set_tip(self.chk_show_orig, "勾選時每張字幕卡上方會顯示外語原文、下方顯示譯文；取消勾選只顯示目標譯文讓版面更精簡。")
        form_ui.addRow("", self.chk_show_orig)
        self._set_tip(
            self.chk_pace_dwell,
            "翻譯剛出來就被下一句擠掉時打開：每句至少留 1.2 秒以上（句子越長留越久），\n"
            "看影片開倍速（例如 1.75 倍）時自動縮短；講太密時舊句子暫時淡淡地多留一行，絕不落後超過一句。",
        )
        form_ui.addRow("", self.chk_pace_dwell)
        self._set_tip(self.chk_merge_short, "同一位講者 1 秒內接著講的短句（例如「好。」「我們開始吧。」）合併成一張字幕卡，減少畫面跳動。")
        form_ui.addRow("", self.chk_merge_short)
        self._set_tip(self.chk_reading_guide, "原文跟著講者講到哪亮到哪：最新辨識到的幾個字全亮，之前的字半透明，方便對照聽到的位置。預設關閉。")
        form_ui.addRow("", self.chk_reading_guide)
        self._set_tip(self.chk_autosave, "每次按下「▶ 開始翻譯」時自動將該場次完整雙語字幕存成 .md 與 .txt 檔案。")
        form_ui.addRow("", self.chk_autosave)

        self.btn_diag = QPushButton("🩺 檢視自動 Log 與崩潰／卡頓診斷解析")
        self.btn_diag.clicked.connect(self._open_diagnostics)
        self._add_tip_row(form_ui, "系統診斷：", self.btn_diag, "開啟自動紀錄 Log、原生崩潰傾印與 Windows 事件解析報告，協助排查問題。")
        tabs.addTab(tab_ui, "外觀、工具列與視窗")

        # --- Tab: 關於與支持 ---
        tab_about = QWidget()
        about_lay = QVBoxLayout(tab_about)
        lbl_ver = QLabel(f"<b>譯活 EvoInterpreter</b>　v{APP_VERSION}")
        ver_row = QHBoxLayout()
        ver_row.addWidget(lbl_ver, 1)
        self.rerun_wizard = False
        self.update_requested = None  # v3.75：按「立即檢查更新」找到能一鍵更新的版本
        self.btn_wizard = QPushButton("🧭 重新執行首次設定精靈")
        self._set_tip(
            self.btn_wizard,
            "重新選擇用途、語言與離線包並測試收音。會關閉設定視窗（尚未按「套用」的變更不會儲存）。",
        )
        self.btn_wizard.clicked.connect(self._on_rerun_wizard)
        ver_row.addWidget(self.btn_wizard)
        about_lay.addLayout(ver_row)
        grp_support = QGroupBox("☕ 支持開發・回報問題")
        grp_lay = QVBoxLayout(grp_support)
        lbl_support = QLabel(
            "本工具免費使用、不鎖功能。大部分改進都來自使用者的回報與建議；"
            "遇到問題或有想要的功能，歡迎直接回報。"
        )
        lbl_support.setWordWrap(True)
        grp_lay.addWidget(lbl_support)
        support_btns = QHBoxLayout()
        self.btn_support = QPushButton("☕ 支持開發（贊助）")
        self.btn_feedback = QPushButton("🐞 回報問題 / 建議")
        self.btn_copy_diag = QPushButton("📋 複製診斷資訊")
        self._set_tip(self.btn_support, "看看怎麼贊助：街口、支付寶掃碼，或 PayPal、Ko-fi。不贊助功能也完全一樣。")
        self._set_tip(
            self.btn_feedback,
            "開啟 GitHub 回報頁面並預先填好版本、硬體與主要設定（不含 API Key、檔案路徑或視窗標題）。",
        )
        self._set_tip(self.btn_copy_diag, "把診斷摘要複製到剪貼簿，方便貼到 Email 或訊息中回報。")
        for b in (self.btn_support, self.btn_feedback, self.btn_copy_diag):
            b.setMinimumHeight(36)
            support_btns.addWidget(b)
        grp_lay.addLayout(support_btns)
        # v4.0：寫明唯一的官方下載處（改名後才公開，別人重新打包的安裝檔分不出來）與授權
        self.lbl_official = QLabel(f"只在這裡下載：github.com/{PROJECT_REPO}/releases　｜　授權：GPL-3.0（開源）")
        self.lbl_official.setObjectName("lblOfficial")
        self.lbl_official.setWordWrap(True)
        self.lbl_official.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        grp_lay.addWidget(self.lbl_official)
        self.lbl_copyright = QLabel(COPYRIGHT)
        self.lbl_copyright.setObjectName("lblCopyright")
        grp_lay.addWidget(self.lbl_copyright)
        about_lay.addWidget(grp_support)
        grp_upd = QGroupBox("🔄 版本更新")
        upd_lay = QHBoxLayout(grp_upd)
        self.chk_check_updates = QCheckBox("每天自動檢查是否有新版本")
        self.btn_check_update = QPushButton("立即檢查更新")
        self._set_tip(self.btn_check_update, "查詢 GitHub 上的最新版本（只讀取公開的版本資訊，不傳送任何個人資料）。")
        upd_lay.addWidget(self.chk_check_updates, 1)
        upd_lay.addWidget(self.btn_check_update)
        # v3.22：第三方元件與授權（app\THIRD_PARTY_NOTICES.md，隨 QuickUpdate 更新）
        self.btn_licenses = QPushButton("第三方授權")
        self._set_tip(self.btn_licenses, "開啟本程式使用的開源軟體、模型與其授權清單。")
        self.btn_licenses.clicked.connect(self._open_third_party_notices)
        upd_lay.addWidget(self.btn_licenses)
        about_lay.addWidget(grp_upd)
        # v3.9.0 A5：自動恢復紀錄（讓日常使用本身成為穩定性驗證）
        grp_rec = QGroupBox("🛟 自動恢復")
        rec_lay = QVBoxLayout(grp_rec)
        self.lbl_recovery = QLabel("\n".join(RECOVERY_LOG.summary_lines()))
        self.lbl_recovery.setObjectName("lblRecovery")
        self.lbl_recovery.setWordWrap(True)
        self._set_tip(
            self.lbl_recovery,
            "音訊裝置中斷、電腦睡眠喚醒、有聲音卻沒有辨識結果、Teams 重開時會自動接回並記錄原因與秒數（logs\\recovery.jsonl）。",
        )
        rec_lay.addWidget(self.lbl_recovery)
        about_lay.addWidget(grp_rec)
        # v3.69：這台電腦的穩定紀錄（只數次數與日期，不讀會議內容；讀 log 在背景，不卡畫面）
        grp_stab = QGroupBox("📈 這台電腦的穩定紀錄")
        stab_lay = QVBoxLayout(grp_stab)
        self.lbl_stability = QLabel("計算中…")
        self.lbl_stability.setObjectName("lblStability")
        self.lbl_stability.setWordWrap(True)
        self._set_tip(self.lbl_stability,
                      "從這台電腦的紀錄檔數出來：哪幾天有用、啟動幾次、沒有正常結束幾次、閃退幾次、自動恢復幾次（logs 資料夾，不含會議內容）。")
        stab_lay.addWidget(self.lbl_stability)
        about_lay.addWidget(grp_stab)
        self._stability_ready.connect(self._show_stability)
        self._load_stability()
        self.btn_check_update.clicked.connect(self._check_update_now)
        about_lay.addStretch()
        # v3.61：快捷鍵頁放進捲動區（印尼文、西班牙文的說明換行後，這頁比螢幕還高，整個設定視窗被撐到 1228 px）
        hk_scroll = QScrollArea()
        hk_scroll.setWidgetResizable(True)
        hk_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        hk_scroll.setWidget(self._build_hotkeys_tab())
        tabs.addTab(hk_scroll, "快捷鍵")
        tabs.addTab(tab_about, "關於與支持")
        self.btn_support.clicked.connect(self._open_donate)
        self.btn_feedback.clicked.connect(self._open_feedback)
        self.btn_copy_diag.clicked.connect(self._copy_diagnostics)

        self._models_loaded.connect(self._on_models_loaded)
        self._trans_tested.connect(self._on_trans_tested)

        self.sld_global_font.valueChanged.connect(self.spn_global_font.setValue)
        self.spn_global_font.valueChanged.connect(self.sld_global_font.setValue)
        self.spn_global_font.valueChanged.connect(self._sync_font_preview_fields)
        self.cmb_font_mode.currentIndexChanged.connect(self._sync_font_mode_state)

        self.apply_config_to_widgets(cfg)

        # 即時選項說明列（滑鼠移過任何控制項或標籤立即顯示）
        self.lbl_hover_help = QLabel("💡 將滑鼠移到任一設定選項或按鈕上方，即可跳出浮動說明氣泡並於此顯示詳細定義。")
        self.lbl_hover_help.setObjectName("lblHoverHelp")
        self.lbl_hover_help.setWordWrap(True)
        root.addWidget(self.lbl_hover_help)

        # Dialog buttons (左下版本版號 + 全局預設按鈕 | 右下 套用 + 確定 + 取消)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Apply
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        apply_btn = buttons.button(QDialogButtonBox.StandardButton.Apply)
        apply_btn.setText("套用")
        apply_btn.clicked.connect(self._on_apply)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("確定")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel_btn.setText("取消")
        self._set_tip(apply_btn, "立即套用目前所有修改到主視窗並儲存，同時保持設定視窗開啟。")
        self._set_tip(ok_btn, "儲存目前所有修改並關閉設定視窗。")
        self._set_tip(cancel_btn, "放棄尚未按套用／確定的選項變更並關閉（視窗大小位置仍會記住）。")

        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(2, 4, 0, 0)
        bottom_row.setSpacing(10)
        self.lbl_version = QLabel(f"版本 v{APP_VERSION}")
        self.lbl_version.setObjectName("lblVersion")
        self.btn_reset_defaults = QPushButton("↺ 恢復全域預設")
        self.btn_reset_defaults.clicked.connect(self._reset_all_defaults)
        self._set_tip(self.btn_reset_defaults, "將所有分頁設定（含音訊、模型、語言、線上服務、字體外觀與詞彙表）一次還原為出廠預設值。")
        bottom_row.addWidget(self.lbl_version, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        bottom_row.addWidget(self.btn_reset_defaults, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        bottom_row.addStretch(1)
        bottom_row.addWidget(buttons)
        root.addLayout(bottom_row)

        self._tip_filter = _SettingsTipFilter(self, self._set_hover_help)
        self._apply_dialog_stylesheet(ui_px)
        self._install_tip_filters()
        self._geom_ready = True

    # --- 快捷鍵分頁（v3.8.0）---
    def _build_hotkeys_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        intro = QLabel(
            "點一下欄位，直接按下想要的組合鍵即可（需搭配 Ctrl、Alt 或 Win；F13～F24 可單獨使用）。\n"
            "設定視窗開著時全域快捷鍵暫停作用，按「套用」或「確定」後生效。"
        )
        intro.setWordWrap(True)
        lay.addWidget(intro)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        self._hk_edits: Dict[str, QKeySequenceEdit] = {}
        for row, (action, label, default, _hk_id) in enumerate(hk.HOTKEY_ACTIONS):
            lbl = QLabel(label)
            edit = QKeySequenceEdit()
            edit.setMaximumSequenceLength(1)
            edit.setObjectName(f"hk_{action}")
            btn_clear = QPushButton("清除")
            btn_default = QPushButton("預設")
            tip = f"恢復預設：{default}" if default else "恢復預設：不使用"
            self._set_tip(btn_default, tip)
            self._set_tip(btn_clear, "停用這個快捷鍵（不向 Windows 註冊）。")
            self._set_tip(edit, f"「{label}」的全域快捷鍵。點一下後按下新的組合鍵。")
            btn_clear.clicked.connect(lambda _c=False, e=edit: e.clear())
            btn_default.clicked.connect(lambda _c=False, e=edit, d=default: e.setKeySequence(QKeySequence(hk.to_qt(d))))
            edit.keySequenceChanged.connect(self._refresh_hotkey_status)
            grid.addWidget(lbl, row, 0)
            grid.addWidget(edit, row, 1)
            grid.addWidget(btn_clear, row, 2)
            grid.addWidget(btn_default, row, 3)
            self._hk_edits[action] = edit
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        self.lbl_hk_status = QLabel("")
        self.lbl_hk_status.setWordWrap(True)
        lay.addWidget(self.lbl_hk_status)
        btn_row = QHBoxLayout()
        self.btn_hk_reset = QPushButton("↺ 全部恢復預設快捷鍵")
        self.btn_hk_reset.clicked.connect(lambda: self._set_hotkey_widgets(hk.DEFAULT_HOTKEYS))
        btn_row.addWidget(self.btn_hk_reset)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)
        note = QLabel("其他：右鍵點字幕卡片，可從該句點選詞彙加入專有名詞。")
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addStretch(1)
        return tab

    def _set_hotkey_widgets(self, mapping: Dict[str, str]) -> None:
        merged = hk.merged(mapping)
        for action, edit in self._hk_edits.items():
            edit.blockSignals(True)
            edit.setKeySequence(QKeySequence(hk.to_qt(merged.get(action, ""))))
            edit.blockSignals(False)
        self._refresh_hotkey_status()

    def _hotkey_widget_values(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for action, edit in self._hk_edits.items():
            out[action] = hk.from_qt_portable(edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText))
        return out

    def _load_stability(self) -> None:
        from . import diagnostics, stability

        sig = self._stability_ready

        def work() -> None:
            try:
                lines = stability.summary_lines(stability.collect(diagnostics.LOGS_DIR))
            except Exception:  # noqa: BLE001
                lines = ["這台電腦還沒有使用紀錄"]
            try:
                sig.emit(lines)
            except RuntimeError:  # 設定視窗已關
                pass

        threading.Thread(target=work, name="StabilityRecord", daemon=True).start()

    def _show_stability(self, lines: list) -> None:
        self.lbl_stability.setText("\n".join(i18n.t(x) for x in lines))

    def _open_third_party_notices(self) -> None:
        path = THIRD_PARTY_NOTICES_PATH
        if path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QMessageBox.information(self, "第三方授權", f"找不到 {path.name}，請重新安裝。")

    def _refresh_hotkey_status(self, *_args) -> None:
        values = self._hotkey_widget_values()
        problems: List[str] = []
        for action, seq in values.items():
            err = hk.validate(seq)
            if err:
                problems.append(f"⚠ {hk.ACTION_LABELS[action]}：{seq or '?'} {err}（不會生效）")
            elif seq and not hk.is_available(seq):
                alt = hk.suggest_free(seq, taken=[v for a, v in values.items() if a != action])  # v3.53：建議一組沒被占用的
                if alt:
                    problems.append(f"⚠ {seq} 已被其他程式占用（{hk.ACTION_LABELS[action]}不會生效，可以改成 {alt}）")
                else:
                    problems.append(f"⚠ {seq} 已被其他程式占用（{hk.ACTION_LABELS[action]}不會生效，請換一組）")
        for seq, a, b in hk.conflicts(values):
            problems.append(f"⚠ {seq} 同時指定給「{hk.ACTION_LABELS[a]}」與「{hk.ACTION_LABELS[b]}」，只有前者會生效")
        # v3.26：顯示之後才重算的文字要自己照介面語言（顯示前的自動翻譯只做一次）
        self.lbl_hk_status.setText("\n".join(i18n.t(p) for p in problems) if problems else i18n.t("✅ 所有快捷鍵都可以使用"))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # v3.26（#50）：顯示時再檢查一次（這時本程式自己的快捷鍵已經暫停），不沿用建視窗當下的結果
        self._refresh_hotkey_status()
        self._fit_all_pages()
        self._schedule_fit()  # 版面真的排好之後，目前這頁再對一次（一列裡的欄位寬度要排好才準）

    def _schedule_fit(self) -> None:
        if not getattr(self, "_fit_pending", True):
            self._fit_pending = True
            QTimer.singleShot(0, self._fit_texts)

    def _fit_all_pages(self) -> int:
        """每一頁都要量：分頁視窗的最小寬度是所有頁裡最寬的那頁（德文詞彙表頁的說明把整個視窗撐寬）。
        在 showEvent 裡同步做（還沒畫到螢幕上，不會閃）；縮回原本寬度後再量一次，最多三輪。"""
        tabs = self._fit_tabs
        cur = tabs.currentIndex()
        total = 0
        tabs.blockSignals(True)
        try:
            for _round in range(3):
                if self.width() > self._fit_def_w:
                    self.resize(self._fit_def_w, self.height())
                n = 0
                for i in range(tabs.count()):
                    tabs.setCurrentIndex(i)
                    QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                    self.layout().activate()
                    n += self._fit_texts(resize=False)
                total += n
                if n == 0 or self.minimumSizeHint().width() <= self._fit_def_w:
                    break
            tabs.setCurrentIndex(cur)
        finally:
            tabs.blockSignals(False)
        if self.width() > self._fit_def_w:
            self.resize(max(self._fit_def_w, self.minimumSizeHint().width()), self.height())
        return total

    def _fit_texts(self, resize: bool = True) -> int:
        """v3.61 介面語言第二輪（量過：德文「音訊」頁要左右捲 864 px、詞彙表頁一個說明把視窗撐到 1119 px 寬）：
        目前這一頁，比可用寬度寬的勾選框／選項換行、說明文字改成自動換行；排好後視窗縮回原本的寬度。
        版面排好後（0 ms 單發）、換頁、視窗大小改變時各做一次，不輪詢（U11）。回傳換了幾個。"""
        self._fit_pending = False
        page = self._fit_tabs.currentWidget()
        if page is None or not self.isVisible():
            return 0
        sa = page if isinstance(page, QScrollArea) else None
        inner = sa.widget() if sa is not None else page
        if inner is None:
            return 0
        avail = sa.viewport().width() if sa is not None else page.contentsRect().width()
        if sa is not None and not sa.verticalScrollBar().isVisible():
            # 換行後版面變長，直向捲軸會出現、吃掉這麼寬：先留給它
            avail -= sa.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        # 照「視窗原本的寬度」算可用寬度，不照被撐寬之後的寬度（不然撐得越寬、換行越少，永遠縮不回來）
        avail -= max(0, self.width() - self._fit_def_w)
        n = 0
        for w in inner.findChildren(QWidget):
            if not w.isVisibleTo(self) or w.property("i18n_skip"):
                continue
            x = w.mapTo(inner, QPoint(0, 0)).x()
            if isinstance(w, QLabel):
                text = w.text()
                if w.wordWrap() or not text or text.lstrip().startswith("<") or w.textFormat() == Qt.TextFormat.RichText:
                    continue
                need = max(w.fontMetrics().horizontalAdvance(t) for t in text.split("\n"))
                # v3.64：表單左欄的標題太寬（泰文 150%：左欄 325 px，右邊的按鈕列就超出頁寬）也換行，左欄最多佔 35%
                form_wide = need > avail * 0.35 and _is_form_label(w)
                if need > avail - x - 24 - _right_need(w) or form_wide:
                    w.setWordWrap(True)
                    if form_wide:
                        w.setMaximumWidth(int(avail * 0.35))  # 換行的字的寬度提示還是很寬：左欄要限寬才會讓出來
                    n += 1
            elif isinstance(w, QGroupBox) and w.title():
                before = w.title()
                fit_group_title(w, avail - x - 40)
                if w.title() != before:
                    n += 1
            elif isinstance(w, QPushButton) and "\n" not in unwrapped_text(w):
                # 一排按鈕（詞彙表頁的四個）加起來比頁寬：每個按鈕的字各自換行，平分寬度；單獨一個太長的按鈕照可用寬度換行
                row = _hbox_of(w)
                if row is None or sum(1 for i in range(row.count()) if isinstance(row.itemAt(i).widget(), QPushButton)) < 2:
                    before = w.text()
                    deco = max(0, w.sizeHint().width() - max(w.fontMetrics().horizontalAdvance(t) for t in before.split("\n")))
                    wrap_button(w, avail - x - 24 - _right_need(w) - deco)
                    if w.text() != before:
                        n += 1
                    continue
                k = sum(1 for i in range(row.count()) if row.itemAt(i).widget() is not None and row.itemAt(i).widget().isVisibleTo(self))
                before = w.text()
                one = unwrapped_text(w)
                deco = max(0, w.sizeHint().width() - max(w.fontMetrics().horizontalAdvance(t) for t in before.split("\n")))
                left = min(row.itemAt(i).widget().mapTo(inner, QPoint(0, 0)).x() for i in range(row.count())
                           if row.itemAt(i).widget() is not None)
                width = avail - left - 24
                too_wide = row.sizeHint().width() > width
                if too_wide or "\n" in before:
                    room = (width - row.spacing() * (k - 1)) // max(1, k) - deco
                    wrap_button(w, room if too_wide else w.fontMetrics().horizontalAdvance(one) + 1)
                if w.text() != before:
                    n += 1
            elif isinstance(w, (QCheckBox, QRadioButton)):
                room = avail - x - 24 - _right_need(w)
                cols = _grid_columns(w)
                if cols > 1:
                    room = min(room, (avail - 24) // cols - 16)
                before = w.text()
                deco = max(0, w.sizeHint().width() - max(w.fontMetrics().horizontalAdvance(t) for t in before.split("\n")))
                wrap_button(w, room - deco)
                if w.text() != before:
                    n += 1
        if sa is not None:
            # v3.64：換完行這一頁還是要左右捲（泰文 150%：字不能斷的按鈕列）→ 視窗加寬那麼多（每一頁取最大，換頁不會忽寬忽窄）
            inner.adjustSize()
            extra = inner.minimumSizeHint().width() - sa.viewport().width() - (self.width() - self._fit_def_w)
            self._fit_extra = max(getattr(self, "_fit_extra", 0), extra)
        want = self._fit_def_w + max(0, getattr(self, "_fit_extra", 0))
        scr = self.screen().availableGeometry().width() if self.screen() is not None else want
        want = min(want, max(self._fit_def_w, scr - 40))
        if resize and self.width() != max(want, self.minimumSizeHint().width()) and (self.width() > self._fit_def_w or want > self._fit_def_w):
            self.resize(max(want, self.minimumSizeHint().width()), self.height())
        return n

    def build_hotkeys_config(self) -> Dict[str, str]:
        """只保存與預設不同的項目（未來調整預設時，沒改過的使用者會跟著新預設）。無效的組合鍵保留原設定。"""
        old = hk.merged(self._cfg.hotkeys)
        out: Dict[str, str] = {}
        for action, seq in self._hotkey_widget_values().items():
            if hk.validate(seq):
                seq = old.get(action, "")
            if seq != hk.DEFAULT_HOTKEYS.get(action, ""):
                out[action] = seq
        return out

    def _set_hover_help(self, tip: str) -> None:
        compact = " ".join(line.strip() for line in tip.splitlines() if line.strip())
        self.lbl_hover_help.setText(f"💡 {compact}")

    def _install_tip_filters(self) -> None:
        self.installEventFilter(self._tip_filter)
        for child in self.findChildren(QWidget):
            child.setMouseTracking(True)
            child.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
            child.installEventFilter(self._tip_filter)

    @staticmethod
    def _set_tip(widget: QWidget, tip_text: str) -> None:
        if tip_text:
            widget.setToolTip(tip_text)
            widget.setToolTipDuration(15000)

    def _open_learned(self) -> None:
        from .correction_dialog import LearnedDialog

        dlg = LearnedDialog(learning.shared(), stylesheet=self.styleSheet(), parent=self)
        dlg.exec()
        dlg.deleteLater()

    def _add_tip_row(
        self,
        form: QFormLayout,
        label_text: str,
        field: QWidget,
        tip_text: str,
        extra_widgets: tuple[QWidget, ...] = (),
    ) -> None:
        lbl = QLabel(label_text)
        self._set_tip(lbl, tip_text)
        self._set_tip(field, tip_text)
        for ew in extra_widgets:
            self._set_tip(ew, tip_text)
        form.addRow(lbl, field)

    def set_voice_hooks(self, hooks: dict) -> None:
        """v3.21：bridge 提供狀態／語音包／試聽；狀態（偵測 VB-CABLE）在背景跑，不卡畫面。"""
        self.voice_hooks = dict(hooks or {})
        self.refresh_voice_status()

    def refresh_voice_status(self) -> None:
        fn = self.voice_hooks.get("status")
        if fn is None:
            return
        try:
            self.lbl_voice_status.setText(fn())
        except Exception:  # noqa: BLE001 — 偵測失敗只是不顯示
            _log.exception("Voice status failed")

    def _on_voice_test(self) -> None:
        fn = self.voice_hooks.get("test")
        if fn is not None:
            self.lbl_voice_status.setText(fn(self.cmb_voice.currentData() or voice_out.DEFAULT_VOICE,
                                             float(self.spn_voice_speed.value())))
            QTimer.singleShot(4000, self.refresh_voice_status)

    def apply_config_to_widgets(self, target_cfg: AppConfig) -> None:
        """將指定的 AppConfig 內容同步填入設定視窗所有控制項（支援初始化與恢復全域預設）。"""
        self._select_combo_data(self.cmb_audio_mode, target_cfg.audio_mode)
        self.txt_two_way_peer.setText(target_cfg.two_way_peer_name)
        self.txt_two_way_me.setText(target_cfg.two_way_me_name)
        self.chk_two_way_echo.setChecked(bool(target_cfg.two_way_echo_guard))
        self.chk_voice_out.setChecked(bool(target_cfg.voice_out_enabled))
        self._select_combo_data(self.cmb_voice, target_cfg.voice_out_voice or voice_out.DEFAULT_VOICE)
        self.spn_voice_speed.setValue(float(target_cfg.voice_out_speed or 1.0))
        self.chk_voice_auto.setChecked(bool(target_cfg.voice_out_auto))
        self.chk_voice_passthrough.setChecked(bool(target_cfg.voice_out_passthrough))
        self.chk_ptt.setChecked(bool(getattr(target_cfg, "ptt_enabled", False)))
        self.chk_peer_copy_auto.setChecked(bool(target_cfg.peer_copy_auto))
        self.chk_auto_start_meeting.setChecked(bool(getattr(target_cfg, "auto_start_meeting", False)))
        self.chk_keep_awake.setChecked(bool(getattr(target_cfg, "keep_awake_listening", False)))
        self.chk_helper_callout.setChecked(bool(getattr(target_cfg, "helper_callout", True)))
        self.txt_helper_names.setText(str(getattr(target_cfg, "helper_my_names", "") or ""))
        self.chk_helper_questions.setChecked(bool(getattr(target_cfg, "helper_all_questions", False)))
        self.txt_helper_names.setEnabled(self.chk_helper_callout.isChecked())
        self.chk_helper_questions.setEnabled(self.chk_helper_callout.isChecked())
        self.spn_peer_lines.setValue(peer_view.clamp_lines(target_cfg.peer_win_lines))
        self.chk_peer_live.setChecked(bool(target_cfg.peer_win_live))
        self._set_hotkey_widgets(target_cfg.hotkeys)
        self.txt_proc_name.setText(target_cfg.target_process_name)
        self.chk_remember_source.setChecked(bool(target_cfg.remember_last_source))
        self.chk_check_updates.setChecked(bool(target_cfg.check_updates))
        self._select_combo_data(self.cmb_perf_profile, target_cfg.perf_profile or perf.CUSTOM)
        self.spn_thread_budget.setValue(int(target_cfg.cpu_thread_budget or 0))
        self._refresh_thread_plan_label()
        self._select_combo_data(self.cmb_loopback_dev, target_cfg.loopback_device_index)
        self._select_combo_data(self.cmb_mic_dev, target_cfg.mic_device_index)
        self._select_combo_data(self.cmb_asr_provider, target_cfg.asr_provider)
        self._select_combo_data(self.cmb_whisper_model, target_cfg.whisper_model)
        self._select_combo_data(self.cmb_whisper_device, target_cfg.whisper_device)
        self._select_combo_data(self.cmb_whisper_compute, target_cfg.whisper_compute_type)
        self._select_combo_data(self.cmb_source_lang, target_cfg.source_language)
        self._select_combo_data(self.cmb_target_lang, target_cfg.target_language)
        self.txt_stt_url.setText(target_cfg.stt_base_url)
        self._stt_slot.load(target_cfg.stt_api_keys, target_cfg.stt_base_url, target_cfg.stt_api_key)
        self.txt_stt_model.setText(target_cfg.stt_model)
        self.chk_stt_fallback.setChecked(bool(target_cfg.stt_local_fallback))
        self.spn_vad_silence.setValue(target_cfg.vad_silence_ms)
        self.chk_adaptive_split.setChecked(bool(target_cfg.adaptive_split))
        self.spn_adaptive_split.setValue(float(target_cfg.adaptive_split_s))
        self.spn_adaptive_split.setEnabled(bool(target_cfg.adaptive_split))
        self.chk_progressive_commit.setChecked(bool(getattr(target_cfg, "progressive_commit", False)))
        self.spn_interim.setValue(target_cfg.interim_interval_s)
        self.chk_speaker_diarization.setChecked(target_cfg.enable_speaker_diarization)
        self.chk_speaker_split.setChecked(target_cfg.speaker_change_split)
        self._select_combo_data(self.cmb_speaker_sens, target_cfg.speaker_sensitivity)
        self.chk_capture_chat_names.setChecked(target_cfg.capture_chat_speaker_names)
        self.chk_ocr_lookup.setChecked(target_cfg.enable_ocr_speaker_lookup)
        self.chk_name_cards.setChecked(getattr(target_cfg, "ocr_name_cards", True))
        self.chk_name_cards.setEnabled(self.chk_ocr_lookup.isChecked())
        self.txt_mic_speaker.setText(target_cfg.mic_speaker_name)

        self.cmb_provider.blockSignals(True)
        self._select_combo_data(self.cmb_provider, target_cfg.translator_provider)
        self.cmb_provider.blockSignals(False)
        self._select_combo_data(self.cmb_online_service, target_cfg.online_service)
        self.txt_trans_url.setText(target_cfg.translator_base_url)
        self._trans_slot.load(target_cfg.translator_api_keys, target_cfg.translator_base_url, target_cfg.translator_api_key)
        self._fill_model_items(models_seen_for(target_cfg), target_cfg.translator_model)
        self.chk_translate_interim.setChecked(target_cfg.translate_interim)
        self.chk_smart_preview.setChecked(target_cfg.smart_preview)
        self.chk_phrase_autocorrect.setChecked(bool(getattr(target_cfg, "phrase_autocorrect", True)))
        self.chk_breath_assist.setChecked(bool(getattr(target_cfg, "breath_assist", False)))
        self.chk_hidden_power_save.setChecked(bool(getattr(target_cfg, "hidden_power_save", True)))
        self.spn_context.setValue(target_cfg.context_window)
        self.spn_llm_timeout.setValue(float(target_cfg.llm_timeout_s))

        self._load_glossary_table(target_cfg.glossary)

        self.cmb_theme_skin.blockSignals(True)
        self._select_combo_data(self.cmb_theme_skin, target_cfg.theme_skin)
        self.cmb_theme_skin.blockSignals(False)
        self.chk_subtitle_mode.setChecked(bool(target_cfg.subtitle_mode))
        self.chk_always_on_top.setChecked(target_cfg.always_on_top)
        self._select_combo_data(self.cmb_close_action, target_cfg.close_action)
        self.chk_font_auto_fit.setChecked(target_cfg.font_auto_fit)
        self._select_combo_data(self.cmb_auto_fit_mode, target_cfg.font_auto_fit_mode)
        self._select_combo_data(self.cmb_font_mode, target_cfg.font_mode)
        self.sld_global_font.setValue(target_cfg.font_global_scale)
        self.spn_global_font.setValue(target_cfg.font_global_scale)
        self.spn_font_toolbar.setValue(target_cfg.font_size_toolbar)
        self.spn_font_orig.setValue(target_cfg.font_size_orig)
        self.spn_font_zh.setValue(target_cfg.font_size_zh)
        self.spn_font_status.setValue(target_cfg.font_size_status)
        self.spn_font_ui.setValue(target_cfg.font_size_ui)
        self.sld_opacity.setValue(int(round(target_cfg.overlay_opacity * 100)))
        self.lbl_opacity_val.setText(f"{int(round(target_cfg.overlay_opacity * 100))} %")
        self.spn_max_lines.setValue(target_cfg.max_visible_lines)
        self.chk_show_speaker_name.setChecked(target_cfg.show_speaker_name)
        self.chk_show_orig.setChecked(target_cfg.show_original)
        self.chk_pace_dwell.setChecked(target_cfg.display_pace_dwell)
        self.chk_term_suggest.setChecked(target_cfg.term_suggest)
        self.chk_merge_short.setChecked(target_cfg.display_merge_short)
        self.chk_reading_guide.setChecked(target_cfg.source_reading_guide)
        self.chk_autosave.setChecked(target_cfg.auto_save_transcript)
        for attr, chk in self._tb_checks.items():
            chk.blockSignals(True)  # v3.20：載入時不要每勾一個就重算一鍵設定（最後算一次）
            chk.setChecked(bool(getattr(target_cfg, attr, True)))
            chk.blockSignals(False)
        sub_pct = int(round(max(0.0, min(1.0, float(target_cfg.subtitle_overlay_opacity))) * 100))
        self.sld_sub_opacity.setValue(sub_pct)
        self.lbl_sub_opacity_val.setText(f"{sub_pct} %")
        self.spn_sub_max_lines.setValue(max(1, min(3, int(target_cfg.subtitle_max_visible_lines))))
        self.chk_sub_autofit.setChecked(bool(target_cfg.subtitle_font_auto_fit))
        self.chk_sub_show_speaker.setChecked(bool(target_cfg.subtitle_show_speaker_name))
        self.chk_sub_toolbar_visible.setChecked(bool(target_cfg.subtitle_toolbar_visible))
        self.chk_sub_auto_clear.setChecked(bool(getattr(target_cfg, "subtitle_auto_clear", False)))
        self.spn_sub_auto_clear.setValue(float(getattr(target_cfg, "subtitle_auto_clear_s", 6.0)))
        for attr, chk in self._sub_tb_checks.items():
            chk.blockSignals(True)
            chk.setChecked(bool(getattr(target_cfg, attr, False)))
            chk.blockSignals(False)
        self._sync_tb_preset()
        self._sync_font_mode_state()

    def _tb_values(self) -> Dict[str, bool]:
        return {attr: chk.isChecked() for attr, chk in list(self._tb_checks.items()) + list(self._sub_tb_checks.items())}

    def _apply_tb_preset(self, key) -> None:
        """v3.20：套用一組工具列預設到下面的勾選（按確定才存）。"""
        from . import toolbar_presets as tbp

        if not key or key == tbp.CUSTOM:
            return
        values = tbp.preset_values(key)
        for attr, chk in list(self._tb_checks.items()) + list(self._sub_tb_checks.items()):
            chk.blockSignals(True)
            chk.setChecked(bool(values.get(attr, chk.isChecked())))
            chk.blockSignals(False)
        self._sync_tb_preset()

    def _sync_tb_preset(self) -> None:
        """勾選變了 → 下拉選單顯示符合的那組（都不符合＝自訂）＋顯示幾個按鈕。"""
        from . import toolbar_presets as tbp

        if not hasattr(self, "cmb_tb_preset"):
            return
        values = self._tb_values()
        idx = self.cmb_tb_preset.findData(tbp.match_preset(values))
        self.cmb_tb_preset.blockSignals(True)
        self.cmb_tb_preset.setCurrentIndex(max(0, idx))
        self.cmb_tb_preset.blockSignals(False)
        n_main, n_cinema = tbp.visible_count(values)
        self.lbl_tb_preset.setText(i18n.t(f"主視窗 {n_main} 個、電影模式 {n_cinema} 個按鈕"))

    def _reset_all_defaults(self) -> None:
        ans = QMessageBox.question(
            self,
            "恢復全域預設",
            "確定要將所有設定（音訊來源、語音模型、雙語設定、線上翻譯服務、字體外觀與詞彙表）還原為出廠預設值嗎？\n\n（會保留視窗目前位置與大小，按下「套用」或「確定」後生效）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        defaults_cfg = AppConfig.factory_defaults(preserve_from=self._cfg)
        self._reset_tb_order = True  # v3.39：工具列框框的順序只有這裡會放回出廠（按確定／套用才生效）
        self.apply_config_to_widgets(defaults_cfg)
        _, _, _, _, ui_px = defaults_cfg.effective_fonts()
        self._apply_dialog_stylesheet(ui_px)
        i18n_put(self.lbl_test_result, "已載入出廠全域預設設定；請按「套用」或「確定」保存生效。")

    def _save_settings_geom(self) -> None:
        if not getattr(self, "_geom_ready", False):
            return
        g = self.geometry()
        if (g.x(), g.y(), g.width(), g.height()) != (self._cfg.settings_x, self._cfg.settings_y, self._cfg.settings_w, self._cfg.settings_h):
            self._cfg.settings_x, self._cfg.settings_y, self._cfg.settings_w, self._cfg.settings_h = g.x(), g.y(), g.width(), g.height()
            self._cfg.save()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._save_settings_geom()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._save_settings_geom()
        if event.oldSize().width() != event.size().width():
            self._schedule_fit()

    def closeEvent(self, event) -> None:
        if hasattr(self, "_tip_filter"):
            self._tip_filter.hide_popup()
        self._save_settings_geom()
        super().closeEvent(event)

    def _on_rerun_wizard(self) -> None:
        self.rerun_wizard = True
        self.reject()

    def _check_update_now(self) -> None:
        # v3.18：連不上 GitHub 時要等到逾時（實測 7 秒），以前整個畫面卡住；改在背景查
        self.btn_check_update.setEnabled(False)
        self.btn_check_update.setText(i18n.t("檢查中…"))
        try:
            info = ui_async.run_off_ui(updater.check_for_update, name="UpdateCheck")
            err = ""
        except Exception as exc:  # noqa: BLE001
            info, err = None, str(exc)
        finally:
            self.btn_check_update.setText(i18n.t("立即檢查更新"))
            self.btn_check_update.setEnabled(True)
        if info is not None and info.manifest is not None:
            self.update_requested = info  # v3.75：設定視窗關掉後（確定或取消都行）再開一鍵更新，改到一半的設定不會不見
            QMessageBox.information(self, i18n.t("檢查更新"), i18n.t("有新版本 v{new}。關閉設定視窗後，就會開啟更新視窗。").format(new=info.version))
        elif info is not None:
            ans = QMessageBox.question(
                self,
                "檢查更新",
                f"有新版本 v{info.version}（目前 v{APP_VERSION}）。\n要開啟下載頁面嗎？（下載安裝檔執行，設定和逐字稿都會保留）",
            )
            if ans == QMessageBox.StandardButton.Yes:
                QDesktopServices.openUrl(QUrl(info.url))
        elif err:
            QMessageBox.information(self, "檢查更新", f"無法檢查更新：{err}")
        else:
            QMessageBox.information(self, "檢查更新", f"目前已是最新版本（v{APP_VERSION}）。")

    def _stt_settings_ok(self) -> bool:
        """選了雲端 STT 卻沒填金鑰：詢問改回本機 Whisper，或留在設定頁補金鑰。"""
        if self.cmb_asr_provider.currentData() != "openai_compatible_stt" or self.txt_stt_key.text().strip():
            return True
        ans = QMessageBox.question(
            self,
            "雲端語音辨識需要 API Key",
            "已選擇「雲端 OpenAI 相容 STT」，但尚未填入 API Key，開始翻譯時會無法辨識。\n\n"
            "要改回「本機 Whisper」並儲存嗎？\n（選「否」留在設定頁填入金鑰）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._select_combo_data(self.cmb_asr_provider, "local_whisper")
            return True
        self.txt_stt_key.setFocus()
        return False

    def done(self, result: int) -> None:
        if result == QDialog.DialogCode.Accepted and not self._stt_settings_ok():
            return
        if hasattr(self, "_tip_filter"):
            self._tip_filter.hide_popup()
        self._save_settings_geom()
        super().done(result)

    @staticmethod
    def _make_scrollable_form_tab() -> tuple[QScrollArea, QFormLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget()
        form = QFormLayout(inner)
        form.setSpacing(10)
        form.setContentsMargins(12, 12, 12, 12)
        # v3.61：標籤＋欄位放不下一行時，欄位換到標籤下一行（德文標籤欄 251 px，欄位只剩一半，整頁要左右捲）
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        scroll.setWidget(inner)
        return scroll, form

    def _apply_dialog_stylesheet(self, ui_px: int, skin_id: Optional[str] = None) -> None:
        f = max(10, ui_px)
        skin = skin_id or (
            self.cmb_theme_skin.currentData()
            if hasattr(self, "cmb_theme_skin") and self.cmb_theme_skin.currentData()
            else self._cfg.theme_skin
        )
        if hasattr(self, "_tip_filter"):
            self._tip_filter.set_font_px(max(11, f - 1), skin_id=skin)
        self.setStyleSheet(build_dialog_stylesheet(skin, f))

    def _sync_font_mode_state(self) -> None:
        is_global = self.cmb_font_mode.currentData() == "global"
        self.sld_global_font.setEnabled(is_global)
        self.spn_global_font.setEnabled(is_global)
        self.grp_custom_fonts.setEnabled(not is_global)
        if is_global:
            self._sync_font_preview_fields()

    def _sync_font_preview_fields(self) -> None:
        if self.cmb_font_mode.currentData() != "global":
            return
        s = self.spn_global_font.value() / 100.0
        for spn, base in (
            (self.spn_font_toolbar, 12),
            (self.spn_font_orig, 14),
            (self.spn_font_zh, 20),
            (self.spn_font_status, 11),
            (self.spn_font_ui, 13),
        ):
            spn.blockSignals(True)
            spn.setValue(max(spn.minimum(), min(spn.maximum(), round(base * s))))
            spn.blockSignals(False)

    def _on_apply(self) -> None:
        if not self._stt_settings_ok():
            return
        updated = self.build_updated_config()
        self._cfg = updated
        _, _, _, _, ui_px = updated.effective_fonts()
        self._apply_dialog_stylesheet(ui_px)
        self.applied.emit(updated)

    @staticmethod
    def _select_combo_data(combo: QComboBox, value: object) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _populate_devices(self, cfg: AppConfig) -> None:
        self.cmb_loopback_dev.addItem("自動追蹤系統預設輸出裝置", None)
        self.cmb_mic_dev.addItem("自動追蹤系統預設麥克風", None)
        try:
            loopbacks, inputs = list_wasapi_devices()
            for dev in loopbacks:
                tag = " (預設)" if dev.is_default else ""
                self.cmb_loopback_dev.addItem(f"{dev.name}{tag}", dev.index)
            for dev in inputs:
                tag = " (預設)" if dev.is_default else ""
                self.cmb_mic_dev.addItem(f"{dev.name}{tag}", dev.index)
        except Exception:
            pass
        self._select_combo_data(self.cmb_loopback_dev, cfg.loopback_device_index)
        self._select_combo_data(self.cmb_mic_dev, cfg.mic_device_index)

    def _load_glossary_table(self, glossary: Dict[str, str]) -> None:
        self.tbl_glossary.setRowCount(0)
        for k, v in glossary.items():
            row = self.tbl_glossary.rowCount()
            self.tbl_glossary.insertRow(row)
            self.tbl_glossary.setItem(row, 0, QTableWidgetItem(k))
            self.tbl_glossary.setItem(row, 1, QTableWidgetItem(v))

    def _table_glossary(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for row in range(self.tbl_glossary.rowCount()):
            k_item = self.tbl_glossary.item(row, 0)
            v_item = self.tbl_glossary.item(row, 1)
            k = k_item.text().strip() if k_item else ""
            v = v_item.text().strip() if v_item else ""
            if k and v:
                out[k] = v
        return out

    def _open_term_prep(self) -> None:
        """v3.42 設定裡的會前備詞：勾選的詞加到表格最前面（按「確定」才存）。"""
        from . import term_prep, ui_async
        from .term_prep_dialog import TermPrepDialog

        def add(items: list) -> int:
            merged, added = term_prep.merge_glossary(self._table_glossary(), items)
            self._load_glossary_table(merged)
            return added

        dlg = TermPrepDialog(self._table_glossary(), add, stylesheet=self.styleSheet(), parent=self,
                             run_off_ui=ui_async.run_off_ui)
        self._term_prep_dialog = dlg  # 測試用
        dlg.exec()
        dlg.deleteLater()
        self._term_prep_dialog = None

    def _open_team_terms(self, mode: str) -> None:
        """v3.64 團隊詞彙包：分享（勾選表格裡的詞存檔）／匯入（勾的新詞加到表格最後面，按「確定」才存）。"""
        from . import team_pack
        from .team_pack_dialog import TeamTermsDialog

        def add(items: list) -> int:
            merged, added = team_pack.add_terms(self._table_glossary(), items)
            self._load_glossary_table(merged)
            return added

        dlg = TeamTermsDialog(self._table_glossary(), mode, add if mode == "import" else None,
                              stylesheet=self.styleSheet(), parent=self, pick_path=self._team_pick_path)
        self._team_terms_dialog = dlg  # 測試用
        dlg.exec()
        dlg.deleteLater()
        self._team_terms_dialog = None

    _team_pick_path = None  # 測試換成假的選檔

    def _add_manufacturing_terms(self) -> None:
        """v4.0.3：詞彙表預設是空的；要的人自己加這一包，自己已經有的詞保留原來的譯法。"""
        from . import team_pack

        merged, _added = team_pack.add_terms(self._table_glossary(), MANUFACTURING_GLOSSARY.items())
        self._load_glossary_table(merged)

    def _delete_glossary_row(self) -> None:
        row = self.tbl_glossary.currentRow()
        if row >= 0:
            self.tbl_glossary.removeRow(row)

    def _models_key(self) -> str:
        return models_seen_key(self.cmb_provider.currentData(), self.txt_trans_url.text())

    def _seen_models(self) -> List[str]:
        """視窗裡目前的提供者與網址，上次偵測到的模型（這次執行中偵測過的優先，不然用存檔裡的）。"""
        key = self._models_key()
        if key in _MODELS_SEEN_THIS_RUN:
            return list(_MODELS_SEEN_THIS_RUN[key])
        return [str(m) for m in self._cfg.translator_models_seen] if self._cfg.translator_models_seen_for == key else []

    def _fill_model_items(self, models: list, current: str) -> None:
        """v3.28（#54）：下拉清單永遠有東西可以拉——auto、偵測到的模型、目前選的那一個（不在清單裡也列進去）。
        以前開視窗時只填文字、清單是空的，選好模型再回來按箭頭什麼都不會出現，要先按「偵測模型」。"""
        current = (current or "").strip()
        items = ["auto"]
        for m in list(models) + ([current] if current else []):
            m = str(m).strip()
            if m and m not in items:
                items.append(m)
        self.cmb_trans_model.blockSignals(True)
        self.cmb_trans_model.clear()
        self.cmb_trans_model.addItems(items)
        # 可以打字的下拉選單，setCurrentText 只會改文字框；要選到那一列，拉開清單時反白的才是目前的模型
        self.cmb_trans_model.setCurrentIndex(items.index(current) if current in items else 0)
        self.cmb_trans_model.blockSignals(False)

    def _on_provider_changed(self) -> None:
        key = self.cmb_provider.currentData()
        preset = PROVIDER_PRESETS.get(key)
        if preset:
            old_url = self.txt_trans_url.text()
            self.txt_trans_url.setText(preset["base_url"])
            self._trans_slot.sync(typed_ok=False)
            cur = self.cmb_trans_model.currentText().strip()
            # 切換於 auto_best / lm_studio 之間或已選定本地模型時，保留使用者明確選定的模型名稱不被清為 auto
            if key in ("free_builtin", "google_gtx", "google_clients5", "mymemory"):
                self.cmb_trans_model.setCurrentText(preset["default_model"])
            else:
                self.cmb_trans_model.setCurrentText(cloud_models.model_after_switch(
                    old_url, cur, preset["base_url"], preset["default_model"], self._seen_models()))
            # 換了提供者：清單換成那個提供者上次偵測到的（沒有就只剩 auto 與目前的名稱），不留別家的模型
            self._fill_model_items(self._seen_models(), self.cmb_trans_model.currentText())

    def _refresh_models(self) -> None:
        provider = self.cmb_provider.currentData()
        self._trans_slot.sync()
        url = self.txt_trans_url.text().strip()
        key = self.txt_trans_key.text().strip()
        self._models_req_key = self._models_key()
        self.btn_refresh_models.setEnabled(False)
        i18n_put(self.lbl_test_result, "正在背景偵測可用模型…")

        def _worker() -> None:
            models, loaded = fetch_available_models(provider, url, key)
            self._models_loaded.emit(models, loaded or "")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_models_loaded(self, models: list, loaded: str) -> None:
        self.btn_refresh_models.setEnabled(True)
        current = self.cmb_trans_model.currentText().strip()
        if models:
            # 記在「按下偵測當時」的提供者與網址底下（等結果的時候使用者可能已經換了提供者）；沒按「確定」就關掉，這次執行中再打開也還在
            _MODELS_SEEN_THIS_RUN[getattr(self, "_models_req_key", "") or self._models_key()] = [str(m) for m in models]
        self._fill_model_items(self._seen_models(), current)
        if loaded:
            i18n_put(self.lbl_test_result, f"偵測到已載入模型：{loaded}（共 {len(models)} 個模型）")
        elif models:
            i18n_put(self.lbl_test_result, f"讀取成功，共找到 {len(models)} 個可用模型（即使未載入，翻譯時也會按選定名稱自動載入）。")
        else:
            i18n_put(self.lbl_test_result, "未能讀到本機模型；使用「智慧自動」或免費線上翻譯仍可直接運作。")

    def _test_translation(self) -> None:
        from .translator import LiveTranslator

        temp_cfg = self.build_updated_config()
        dst_short = TARGET_SHORT_LABELS.get(temp_cfg.target_language, temp_cfg.target_language)
        self.btn_test_trans.setEnabled(False)
        i18n_put(self.lbl_test_result, f"正在背景測試翻譯連線（→ {dst_short}）…")

        def _worker() -> None:
            translator = LiveTranslator(temp_cfg)
            sample_text = (
                "Please confirm the PCB layout with the FAE team before Friday."
                if temp_cfg.target_language != "en"
                else "請在週五前與現場應用工程師團隊確認 PCB 佈局。"
            )
            sample_src = "en" if temp_cfg.target_language != "en" else "zh-TW"
            try:
                res = translator.translate(sample_text, detected_lang=sample_src, is_interim=False)
                self._trans_tested.emit(f"成功（{translator.current_backend_label()} → {dst_short}）：{res}")
            except Exception as exc:
                self._trans_tested.emit(f"失敗：{exc}")
            finally:
                translator.close()

        threading.Thread(target=_worker, daemon=True).start()

    def _on_trans_tested(self, msg: str) -> None:
        self.btn_test_trans.setEnabled(True)
        i18n_put(self.lbl_test_result, msg)

    def _open_diagnostics(self) -> None:
        _, _, _, _, ui_px = self.build_updated_config().effective_fonts()
        dlg = DiagnosticsDialog(self._cfg, ui_font_px=ui_px, parent=self)
        dlg.exec()

    def _diagnostics_text(self) -> str:
        cfg = self.build_updated_config()  # 讀畫面上的設定要在主執行緒
        return ui_async.run_off_ui(lambda: feedback.build_diagnostics(cfg), name="diagnostics")

    def _copy_diagnostics(self) -> None:
        QApplication.clipboard().setText(self._diagnostics_text())
        i18n_put(self.btn_copy_diag, "✅ 已複製診斷資訊")
        QTimer.singleShot(2500, lambda: i18n_put(self.btn_copy_diag, "📋 複製診斷資訊"))

    def _open_donate(self) -> None:
        from .donate_dialog import DonateDialog

        dlg = DonateDialog(stylesheet=self.styleSheet(), parent=self)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.open()

    def _open_feedback(self) -> None:
        dlg = ReportDialog(self.build_updated_config(), stylesheet=self.styleSheet(), parent=self)
        dlg.exec()
        dlg.deleteLater()

    def _on_perf_profile_chosen(self, _index: int = 0) -> None:
        pid = self.cmb_perf_profile.currentData()
        if pid not in perf.PROFILES:
            self._refresh_thread_plan_label()
            return
        tmp = self.build_updated_config()
        changed = perf.apply_profile(tmp, pid)
        self.apply_config_to_widgets(tmp)
        i18n_put(
            self.lbl_hw_info,
            f"已套用「{perf.PROFILES[pid]['label']}」：{perf.PROFILES[pid]['desc']}"
            + (f"（調整了 {len(changed)} 項，按「確定」後生效）" if changed else "（目前設定已相同）")
        )

    def _on_detect_hardware(self) -> None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            hw = perf.detect_hardware()
        finally:
            QApplication.restoreOverrideCursor()
        pid = perf.recommend_profile(hw)
        self._select_combo_data(self.cmb_perf_profile, pid)
        self._on_perf_profile_chosen()
        i18n_put(self.lbl_hw_info, f"偵測結果：{hw.summary()}\n{self.lbl_hw_info.text()}")

    def _refresh_thread_plan_label(self, *_args) -> None:
        probe = copy.deepcopy(self._cfg)
        probe.perf_profile = self.cmb_perf_profile.currentData() or perf.CUSTOM
        probe.cpu_thread_budget = self.spn_thread_budget.value()
        self.lbl_thread_plan.setText(perf.thread_plan(probe).describe())

    def build_updated_config(self) -> AppConfig:
        glossary = self._table_glossary()
        self._trans_slot.sync()
        self._stt_slot.sync()

        g = self.geometry()
        # 以目前設定為基底覆寫：對話框未管理的欄位（例如上次鎖定來源、效能 profile）不會被重置
        return dataclasses.replace(
            copy.deepcopy(self._cfg),
            config_version=CONFIG_VERSION,
            audio_mode=self.cmb_audio_mode.currentData(),
            two_way_peer_name=self.txt_two_way_peer.text().strip() or "對方",
            two_way_me_name=self.txt_two_way_me.text().strip() or "我",
            two_way_echo_guard=self.chk_two_way_echo.isChecked(),
            voice_out_enabled=self.chk_voice_out.isChecked(),
            voice_out_voice=self.cmb_voice.currentData() or voice_out.DEFAULT_VOICE,
            voice_out_speed=round(float(self.spn_voice_speed.value()), 1),
            voice_out_auto=self.chk_voice_auto.isChecked(),
            voice_out_passthrough=self.chk_voice_passthrough.isChecked(),
            ptt_enabled=self.chk_ptt.isChecked(),
            peer_copy_auto=self.chk_peer_copy_auto.isChecked(),
            auto_start_meeting=self.chk_auto_start_meeting.isChecked(),
            keep_awake_listening=self.chk_keep_awake.isChecked(),
            helper_callout=self.chk_helper_callout.isChecked(),
            helper_my_names=self.txt_helper_names.text().strip()[:300],
            helper_all_questions=self.chk_helper_questions.isChecked(),
            peer_win_lines=int(self.spn_peer_lines.value()),
            peer_win_live=self.chk_peer_live.isChecked(),
            hotkeys=self.build_hotkeys_config(),
            target_process_name=self.txt_proc_name.text().strip() or "ms-teams.exe",
            remember_last_source=self.chk_remember_source.isChecked(),
            check_updates=self.chk_check_updates.isChecked(),
            perf_profile=self.cmb_perf_profile.currentData() or perf.CUSTOM,
            cpu_thread_budget=self.spn_thread_budget.value(),
            loopback_device_index=self.cmb_loopback_dev.currentData(),
            mic_device_index=self.cmb_mic_dev.currentData(),
            asr_provider=self.cmb_asr_provider.currentData(),
            whisper_model=self.cmb_whisper_model.currentData(),
            whisper_device=self.cmb_whisper_device.currentData(),
            whisper_compute_type=self.cmb_whisper_compute.currentData() or "int8_float16",
            source_language=self.cmb_source_lang.currentData(),
            target_language=self.cmb_target_lang.currentData() or "zh-TW",
            stt_base_url=self.txt_stt_url.text().strip(),
            stt_api_key=self.txt_stt_key.text().strip(),
            stt_api_keys=self._stt_slot.stored(),
            stt_model=self.txt_stt_model.text().strip(),
            stt_local_fallback=self.chk_stt_fallback.isChecked(),
            vad_threshold=self._cfg.vad_threshold,
            vad_silence_ms=self.spn_vad_silence.value(),
            adaptive_split=self.chk_adaptive_split.isChecked(),
            adaptive_split_s=self.spn_adaptive_split.value(),
            progressive_commit=self.chk_progressive_commit.isChecked(),
            interim_interval_s=self.spn_interim.value(),
            max_utterance_s=self._cfg.max_utterance_s,
            enable_speaker_diarization=self.chk_speaker_diarization.isChecked(),
            speaker_change_split=self.chk_speaker_split.isChecked(),
            speaker_sensitivity=self.cmb_speaker_sens.currentData() or "medium",
            capture_chat_speaker_names=self.chk_capture_chat_names.isChecked(),
            enable_ocr_speaker_lookup=self.chk_ocr_lookup.isChecked(),
            ocr_name_cards=self.chk_name_cards.isChecked(),
            show_speaker_name=self.chk_show_speaker_name.isChecked(),
            mic_speaker_name=self.txt_mic_speaker.text().strip() or "我 (麥克風)",
            translator_provider=self.cmb_provider.currentData(),
            online_service=self.cmb_online_service.currentData() or "auto_online",
            translator_base_url=self.txt_trans_url.text().strip(),
            translator_api_key=self.txt_trans_key.text().strip(),
            translator_api_keys=self._trans_slot.stored(),
            translator_model=self.cmb_trans_model.currentText().strip() or "auto",
            translator_models_seen=self._seen_models(),
            translator_models_seen_for=self._models_key(),
            translate_interim=self.chk_translate_interim.isChecked(),
            smart_preview=self.chk_smart_preview.isChecked(),
            phrase_autocorrect=self.chk_phrase_autocorrect.isChecked(),
            breath_assist=self.chk_breath_assist.isChecked(),
            hidden_power_save=self.chk_hidden_power_save.isChecked(),
            context_window=self.spn_context.value(),
            llm_timeout_s=self.spn_llm_timeout.value(),
            glossary=glossary,
            theme_skin=self.cmb_theme_skin.currentData() or "obsidian_studio",
            subtitle_mode=self.chk_subtitle_mode.isChecked(),
            always_on_top=self.chk_always_on_top.isChecked(),
            close_action=self.cmb_close_action.currentData(),
            font_auto_fit=self.chk_font_auto_fit.isChecked(),
            font_auto_fit_mode=self.cmb_auto_fit_mode.currentData() or "balanced",
            font_mode=self.cmb_font_mode.currentData(),
            font_global_scale=self.spn_global_font.value(),
            font_size_toolbar=self.spn_font_toolbar.value(),
            font_size_orig=self.spn_font_orig.value(),
            font_size_zh=self.spn_font_zh.value(),
            font_size_status=self.spn_font_status.value(),
            font_size_ui=self.spn_font_ui.value(),
            overlay_opacity=self.sld_opacity.value() / 100.0,
            show_original=self.chk_show_orig.isChecked(),
            display_pace_dwell=self.chk_pace_dwell.isChecked(),
            term_suggest=self.chk_term_suggest.isChecked(),
            display_merge_short=self.chk_merge_short.isChecked(),
            source_reading_guide=self.chk_reading_guide.isChecked(),
            max_visible_lines=self.spn_max_lines.value(),
            auto_save_transcript=self.chk_autosave.isChecked(),
            **{attr: chk.isChecked() for attr, chk in self._tb_checks.items()},
            subtitle_overlay_opacity=self.sld_sub_opacity.value() / 100.0,
            subtitle_font_auto_fit=self.chk_sub_autofit.isChecked(),
            subtitle_max_visible_lines=self.spn_sub_max_lines.value(),
            subtitle_show_speaker_name=self.chk_sub_show_speaker.isChecked(),
            subtitle_toolbar_visible=self.chk_sub_toolbar_visible.isChecked(),
            subtitle_auto_clear=self.chk_sub_auto_clear.isChecked(),
            subtitle_auto_clear_s=float(self.spn_sub_auto_clear.value()),
            **{attr: chk.isChecked() for attr, chk in self._sub_tb_checks.items()},
            **({"tb_order": [], "sub_tb_order": []} if getattr(self, "_reset_tb_order", False) else {}),
            window_x=self._cfg.window_x,
            window_y=self._cfg.window_y,
            window_w=self._cfg.window_w,
            window_h=self._cfg.window_h,
            window_maximized=self._cfg.window_maximized,
            subtitle_x=self._cfg.subtitle_x,
            subtitle_y=self._cfg.subtitle_y,
            subtitle_w=self._cfg.subtitle_w,
            subtitle_h=self._cfg.subtitle_h,
            settings_x=g.x(),
            settings_y=g.y(),
            settings_w=g.width(),
            settings_h=g.height(),
            drawer_x=self._cfg.drawer_x,
            drawer_y=self._cfg.drawer_y,
            drawer_w=self._cfg.drawer_w,
            drawer_h=self._cfg.drawer_h,
            diag_x=self._cfg.diag_x,
            diag_y=self._cfg.diag_y,
            diag_w=self._cfg.diag_w,
            diag_h=self._cfg.diag_h,
        )


def _clamp_window_to_screens(
    x: int, y: int, w: int, h: int, min_w: int = 500, min_h: int = 200, prefer_screen: str = ""
) -> tuple[int, int, int, int]:
    """放進螢幕裡。v3.71.1 (#83)：prefer_screen＝存位置時視窗所在螢幕的名稱；那台還在就放回那台
    （螢幕重新排列後舊座標可能落到別台或哪都不在），不在了才照中心點找、都找不到放主螢幕。"""
    w = max(min_w, w)
    h = max(min_h, h)
    screens = QGuiApplication.screens()
    if not screens:
        return x, y, w, h
    rects = []
    for scr in screens:
        g = scr.availableGeometry()
        rects.append((scr.name(), (g.x(), g.y(), g.width(), g.height())))
    hit = screen_sync.pick_screen_rect(rects, x, y, w, h, prefer=prefer_screen)
    if hit is not None:
        return screen_sync.clamp_into(hit[1], x, y, w, h)
    g = screens[0].availableGeometry()
    nx = max(g.x() + 20, min(x, g.right() - min(w, g.width() - 40) - 20))
    ny = max(g.y() + 20, min(y, g.bottom() - min(h, g.height() - 40) - 20))
    return nx, ny, min(w, g.width() - 40), min(h, g.height() - 40)


DICT_MAX_CHARS = 120  # 反白太長（整段）就只查前面這麼多字


def dictionary_url(text: str, target_lang: str = "zh-TW") -> str:
    """v3.37：反白的字或片語 → 線上字典網址。英文查劍橋英漢（繁體）字典（片語、片語動詞也查得到）；
    中文查萌典；其他語言用 Google 翻譯翻成目標語言。空白回 ""。"""
    import urllib.parse

    q = " ".join(str(text or "").split()).strip(" ⋯.,;:!?。，、；：！？「」『』（）()[]\"'")[:DICT_MAX_CHARS]
    if not q:
        return ""
    enc = urllib.parse.quote(q, safe="")
    latin = sum(ch.isascii() and ch.isalpha() for ch in q)
    han = sum("\u4e00" <= ch <= "\u9fff" for ch in q)
    kana = sum("\u3040" <= ch <= "\u30ff" for ch in q)
    if latin and latin >= han and not kana:
        return "https://dictionary.cambridge.org/search/direct/?datasetsearch=english-chinese-traditional&q=" + enc
    if han and not kana:
        return "https://www.moedict.tw/" + enc
    tl = (target_lang or "zh-TW").split("-")[0] if not str(target_lang).lower().startswith("zh") else "zh-TW"
    return f"https://translate.google.com/?sl=auto&tl={tl}&text={enc}&op=translate"


def _open_url(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


def _apply_saved_dialog_geometry(
    dlg: QDialog, x: int, y: int, w: int, h: int, default_w: int, default_h: int
) -> None:
    use_w = w if w > 300 else default_w
    use_h = h if h > 240 else default_h
    if x == -1 and y == -1:
        screens = QGuiApplication.screens()
        if screens:
            g = screens[0].availableGeometry()
            cx = g.x() + max(20, (g.width() - use_w) // 2)
            cy = g.y() + max(20, (g.height() - use_h) // 2)
            dlg.setGeometry(cx, cy, min(use_w, g.width() - 40), min(use_h, g.height() - 40))
            return
        dlg.resize(use_w, use_h)
        return
    nx, ny, nw, nh = _clamp_window_to_screens(x, y, use_w, use_h, min_w=380, min_h=280)
    dlg.setGeometry(nx, ny, nw, nh)


def build_speaker_merge_menu(profiles: List[dict], src_id: str, on_pick, parent: Optional[QWidget] = None) -> Optional[QMenu]:
    """v3.11：列出其他語者（顏色點＋名稱＋句數）供選擇併入對象；沒有可併的對象回傳 None。"""
    others = [p for p in profiles if p.get("speaker_id") not in (src_id, "mic_self", "")]
    if not others:
        return None
    menu = QMenu(parent)
    for p in others:
        pix = QPixmap(12, 12)
        pix.fill(QColor(p.get("color") or "#888888"))
        act = menu.addAction(QIcon(pix), f"{p.get('display_name', '')}（{int(p.get('sample_count', 0))} 句）")
        act.triggered.connect(lambda _chk=False, d=p["speaker_id"]: on_pick(d))
    return menu


class SpeakerRenameDialog(QDialog):
    """點擊字幕卡片上的語者徽章時，快速套用 Teams 抓取人名或輸入自訂姓名。"""

    def __init__(
        self,
        current_name: str,
        roster: List[str],
        ui_font_px: int = 13,
        skin_id: str = "obsidian_studio",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self.setWindowTitle("指定說話者姓名")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setStyleSheet(
            build_dialog_stylesheet(skin_id, ui_font_px)
            + "\nQComboBox { min-width: 240px; }"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        lay.addWidget(QLabel(f"目前語者標籤：「{current_name}」\n請直接輸入姓名，或從下方聊天軟體名單點選："))

        self.cmb_name = QComboBox()
        self.cmb_name.setEditable(True)
        for nm in roster:
            if nm and nm != current_name:
                self.cmb_name.addItem(nm)
        # 先加名單再設文字：可編輯下拉選單加入第一個項目時會選中它，蓋掉原本的名字（語者管理視窗也是這個順序）
        self.cmb_name.setCurrentText(current_name)
        lay.addWidget(self.cmb_name)

        row = QHBoxLayout()
        btn_clear = QPushButton("清除自訂")
        btn_ok = QPushButton("套用名稱")
        btn_ok.setObjectName("okBtn")
        btn_cancel = QPushButton("取消")
        row.addWidget(btn_clear)
        row.addStretch()
        row.addWidget(btn_ok)
        row.addWidget(btn_cancel)
        lay.addLayout(row)

        btn_clear.clicked.connect(lambda: (self.cmb_name.setCurrentText(""), self.accept()))
        btn_ok.clicked.connect(self.accept)
        btn_cancel.clicked.connect(self.reject)
        self.adjustSize()

    def chosen_name(self) -> str:
        return self.cmb_name.currentText().strip()


class _NameCombo(QComboBox):
    """指定姓名的下拉框：收起時通知對話框（打開期間延後的更新要補做）。"""

    popup_closed = Signal()

    def hidePopup(self) -> None:  # noqa: N802  (Qt override)
        super().hidePopup()
        self.popup_closed.emit()


class SpeakerManagerDialog(QDialog):
    """檢視已辨識的說話者聲紋、聊天程式擷取名單，並一鍵綁定或改名。

    v3.13：翻譯進行中每句都會更新句數；過去每次都整張表重建，下拉選單一打開就被換掉而關閉。
    現在語者沒變就只改文字與名單選項（保留正在輸入的名字）；選單打開時延後重建，收起後再補做。"""

    def __init__(
        self,
        on_rename,
        on_scan,
        on_reset,
        on_merge=None,
        ui_font_px: int = 13,
        skin_id: str = "obsidian_studio",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self._on_rename = on_rename
        self._on_scan = on_scan
        self._on_reset = on_reset
        self._on_merge = on_merge
        self._profiles: List[dict] = []
        self._rows: Dict[str, tuple] = {}  # speaker_id → (列, 第 0 欄, 第 1 欄, 下拉框)
        self._roster_items: List[str] = []
        self._pending: Optional[tuple] = None
        self.setWindowTitle("說話者聲紋與 Teams 人名管理")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.resize(760, 440)
        self._build()
        self.apply_theme(skin_id, ui_font_px)

    def apply_theme(self, skin_id: str, ui_font_px: int = 13) -> None:
        # v3.11：只換樣式。過去每次開啟都重建版面（第二個版面裝不上去），之後的更新都寫進看不到的表格
        self.setStyleSheet(build_dialog_stylesheet(skin_id, max(11, ui_font_px)))

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        top_row = QHBoxLayout()
        self.lbl_chat = QLabel("正在等待聊天軟體／會議視窗偵測…")
        self.lbl_chat.setWordWrap(True)
        btn_scan = QPushButton("🔄 立即掃描視窗名單")
        btn_scan.clicked.connect(self._on_scan)
        top_row.addWidget(self.lbl_chat, 1)
        top_row.addWidget(btn_scan)
        root.addLayout(top_row)

        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["語者標識", "目前顯示名稱", "指定姓名（輸入或選 Teams 名單）", "操作"])
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.verticalHeader().setVisible(False)
        root.addWidget(self.tbl, 1)

        bot = QHBoxLayout()
        btn_reset = QPushButton("🧹 清除本場聲紋記憶")
        btn_close = QPushButton("關閉")
        btn_reset.clicked.connect(self._on_reset)
        btn_close.clicked.connect(self.hide)
        bot.addWidget(btn_reset)
        bot.addStretch()
        bot.addWidget(btn_close)
        root.addLayout(bot)

    def refresh_data(
        self,
        profiles: List[dict],
        app_name: str,
        active_speakers: List[str],
        roster: List[str],
    ) -> None:
        # 「語者 1」「旁白」是程式取的名字，跟著介面語言；使用者或會議給的名字查不到對照，原樣留著
        profiles = [dict(p, auto_name=i18n.t(p["auto_name"]), display_name=i18n.t(p["display_name"])) for p in profiles]
        if app_name or roster or active_speakers:
            act_txt = "、".join(active_speakers) if active_speakers else "無"
            ros_txt = "、".join(roster[:10]) if roster else "尚未抓到對象姓名（可開啟對方視訊／名單或手動輸入）"
            i18n_put(
                self.lbl_chat,
                f"偵測程式：{app_name or '通訊軟體'} ｜ 目前發言：{act_txt}\n擷取與會者名單：{ros_txt}"
            )
        else:
            i18n_put(self.lbl_chat, "尚未偵測到 Teams／Zoom／LINE／Meet 會議視窗名單，仍會自動以聲紋區分「語者 1、語者 2…」，並可於下方手動命名。")

        names = [nm for nm in roster if nm]
        same_speakers = bool(self._rows) and [p["speaker_id"] for p in profiles] == [p["speaker_id"] for p in self._profiles]
        if same_speakers:
            old = {p["speaker_id"]: p for p in self._profiles}
            self._profiles = list(profiles)
            for p in profiles:
                _row, lbl_id, lbl_cur, cmb = self._rows[p["speaker_id"]]
                lbl_id.setText(i18n.t(f"● {p['auto_name']} ({p['sample_count']}句)"))
                lbl_id.setForeground(QColor(p["color"]))
                lbl_cur.setText(p["display_name"])
                if cmb.view().isVisible():
                    continue  # 使用者正在選：不動它
                was = old[p["speaker_id"]]["display_name"]
                text = cmb.currentText()
                if names != self._roster_items:
                    cmb.blockSignals(True)
                    cmb.clear()
                    cmb.addItems(names)
                    cmb.blockSignals(False)
                cmb.setCurrentText(p["display_name"] if text == was else text)  # 沒在改 → 跟著新名稱
            if not any(r[3].view().isVisible() for r in self._rows.values()):
                self._roster_items = names
            return
        if any(r[3].view().isVisible() for r in self._rows.values()):
            self._pending = (profiles, app_name, active_speakers, roster)  # 收起選單後再重建
            return
        typed = {sid: r[3].currentText() for sid, r in self._rows.items()
                 if r[3].currentText() != next((p["display_name"] for p in self._profiles if p["speaker_id"] == sid), "")}
        self._profiles = list(profiles)
        self._roster_items = names
        self._rows = {}
        self.tbl.setRowCount(0)
        for p in profiles:
            row = self.tbl.rowCount()
            self.tbl.insertRow(row)
            sid = p["speaker_id"]
            lbl_id = QTableWidgetItem(i18n.t(f"● {p['auto_name']} ({p['sample_count']}句)"))
            lbl_id.setForeground(QColor(p["color"]))
            lbl_cur = QTableWidgetItem(p["display_name"])

            cmb = _NameCombo()
            cmb.setEditable(True)
            cmb.addItems(names)
            # 先放名單再設文字：可編輯下拉框加入第一個選項時會把它當成目前文字（過去預設變成名單第一個）
            cmb.setCurrentText(typed.get(sid, p["display_name"]))
            cmb.popup_closed.connect(self._apply_pending)
            self._rows[sid] = (row, lbl_id, lbl_cur, cmb)

            btn = QPushButton("套用")
            btn.clicked.connect(lambda _chk=False, s=sid, box=cmb: self._on_rename(s, box.currentText().strip()))
            ops = QWidget()
            ops_lay = QHBoxLayout(ops)
            ops_lay.setContentsMargins(0, 0, 0, 0)
            ops_lay.setSpacing(6)
            ops_lay.addWidget(btn)
            others = [o for o in profiles if o["speaker_id"] != sid and o["speaker_id"] != "mic_self"]
            if self._on_merge is not None and sid != "mic_self" and others:
                btn_merge = QPushButton("🔗 合併到…")
                btn_merge.setToolTip("同一個人被拆成兩個語者時，把這位併到另一位（之後的句子也會算同一人）")
                btn_merge.clicked.connect(lambda _chk=False, s=sid, b=btn_merge: self._show_merge_menu(s, b))
                ops_lay.addWidget(btn_merge)

            self.tbl.setItem(row, 0, lbl_id)
            self.tbl.setItem(row, 1, lbl_cur)
            self.tbl.setCellWidget(row, 2, cmb)
            self.tbl.setCellWidget(row, 3, ops)
            self.tbl.setRowHeight(row, 38)

    def _apply_pending(self) -> None:
        if self._pending is not None and not any(r[3].view().isVisible() for r in self._rows.values()):
            args, self._pending = self._pending, None
            self.refresh_data(*args)

    def _show_merge_menu(self, src_id: str, anchor: QWidget) -> None:
        menu = build_speaker_merge_menu(self._profiles, src_id, lambda dst: self._on_merge(src_id, dst), self)
        if menu is not None:
            menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))


class _CrosshairHud(QFrame):
    """Process Explorer 風格拖曳準心時跟隨游標的目標視窗即時辨識提示卡（可跨多螢幕，不攔截滑鼠）。"""

    def __init__(self, skin_id: str = "obsidian_studio") -> None:
        super().__init__(
            None,
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.apply_theme(skin_id)

    def apply_theme(self, skin_id: str) -> None:
        p = get_skin_palette(skin_id)
        self.setStyleSheet(
            f"""
            QFrame {{
                background-color: {p['bg_header']};
                color: {p['text_primary']};
                border: 2px solid {p['accent']};
                border-radius: 8px;
            }}
            QLabel {{
                color: {p['text_primary']};
                background: transparent;
                border: none;
                font-family: 'Microsoft JhengHei UI';
                font-size: 12px;
                padding: 8px 10px;
            }}
            """
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self._lbl = QLabel("")
        lay.addWidget(self._lbl)

    def update_target(self, candidate: Optional[dict], global_pos: QPoint) -> None:
        if candidate:
            exe = str(candidate.get("exe") or "未知程式")
            pid = int(candidate.get("pid") or 0)
            title = str(candidate.get("title") or "").strip()
            if len(title) > 48:
                title = title[:46] + "…"
            kind_txt = "媒體／頻道主持識別" if candidate.get("source_kind") == "media_host" else "會議／聊天人名識別"
            i18n_put(
                self._lbl,
                f"🎯 目標視窗：{exe} (PID {pid})\n"
                f"標題：{title}\n"
                f"模式：{kind_txt}\n"
                f"放開滑鼠左鍵立即鎖定此視窗與隔離聲音"
            )
        else:
            i18n_put(
                self._lbl,
                "🎯 拖曳準心至任一螢幕視窗後放開左鍵\n"
                "即可鎖定聲音來源與自動解析頻道主／講者\n"
                "（在本程式上放開或按 Esc 取消）"
            )
        self.adjustSize()
        x = global_pos.x() + 18
        y = global_pos.y() + 22
        scr = QGuiApplication.screenAt(global_pos) or QGuiApplication.primaryScreen()
        if scr is not None:
            g = scr.availableGeometry()
            if x + self.width() > g.right():
                x = global_pos.x() - self.width() - 12
            if y + self.height() > g.bottom():
                y = global_pos.y() - self.height() - 12
        self.move(x, y)
        if not self.isVisible():
            self.show()
            self.raise_()


class OfflinePacksDialog(QDialog):
    """管理離線神經機器翻譯 (NMT) 語言包的下載、容量顯示、進度追蹤與移除。"""

    _packs_updated = Signal()

    def __init__(
        self,
        offline_mgr,
        on_changed=None,
        on_switched=None,
        ask_before_off=None,
        ui_font_px: int = 13,
        skin_id: str = "obsidian_studio",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self._mgr = offline_mgr
        self._on_changed = on_changed
        self._on_switched = on_switched  # v4.0.10：停用／啟用了一包 → on_switched(代號, 是否啟用)
        self._ask_before_off = ask_before_off  # 停用這一包要先問的話（空字串＝不用問）
        self._switch_btns: Dict[str, QPushButton] = {}
        self._skin_id = skin_id
        self._ui_font_px = max(11, ui_font_px)
        self._row_widgets: Dict[str, tuple[QLabel, QLabel, QProgressBar, QPushButton]] = {}
        self.setWindowTitle("離線翻譯語言包管理（NMT 本機離線引擎）")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setWindowIcon(create_app_icon())
        self.resize(1000, 540)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        self.lbl_summary = QLabel("")
        self.lbl_summary.setWordWrap(True)
        root.addWidget(self.lbl_summary)

        self._lbl_tip = QLabel(
            "說明：離線翻譯包使用 CTranslate2 + SentencePiece 本機極速直譯，免網路、免開 LM Studio。\n"
            "• 建議優先下載「英文 → 繁體中文 (67.5 MB)」；日／韓／德／法等語言可搭配「英→繁中」自動轉譯成繁體中文。\n"
            "• 暫時不想用某一包：按「停用」，檔案會留著，要用時按「啟用」就好，不必重新下載。"
        )
        self._lbl_tip.setWordWrap(True)
        root.addWidget(self._lbl_tip)
        self.apply_theme(self._skin_id, self._ui_font_px)

        self.tbl = QTableWidget(0, 6)
        self.tbl.setProperty("i18n_cells", True)  # 表格內容是介面文字，英文介面要翻（i18n_qt）
        self.tbl.setHorizontalHeaderLabels(["語言包名稱", "用途說明", "容量大小", "狀態 / 下載進度", "操作", "停用 / 啟用"])
        hdr = self.tbl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)  # 名稱和狀態的寬度見 _fit_columns
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self._fit_key: Optional[tuple] = None
        self.tbl.setColumnWidth(3, 195)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        root.addWidget(self.tbl, 1)

        bottom = QHBoxLayout()
        bottom.addStretch()
        btn_close = QPushButton("關閉")
        btn_close.clicked.connect(self.hide)
        bottom.addWidget(btn_close)
        root.addLayout(bottom)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(250)
        self._poll_timer.timeout.connect(self.refresh_rows)
        self._packs_updated.connect(self.refresh_rows, Qt.ConnectionType.QueuedConnection)

        self._build_rows()
        self.refresh_rows()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _apply_win32_window_icon(int(self.winId()))
        self.refresh_rows()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        QTimer.singleShot(0, self, self._fit_columns)  # 等版面排好才量得到表格的寬度

    def _fit_columns(self) -> None:
        """「操作」「停用／啟用」不能被擠到畫面外：先留給按鈕、容量和狀態，剩下的給名稱和說明（放不下就換行，整句在提示裡）。
        名稱以前照最長的一句排，越、西、德、法、葡文一打開就要往右捲才看得到按鈕。使用者自己拉過的寬度，內容或視窗沒變就不動。"""
        if not self._row_widgets:
            return
        tbl, view = self.tbl, self.tbl.viewport().width()
        btns = sum(max(tbl.sizeHintForColumn(c), tbl.horizontalHeader().sectionSizeHint(c)) for c in (2, 4, 5))
        status = max(195, max(w[1].sizeHint().width() for w in self._row_widgets.values()) + 10)
        name = max(tbl.sizeHintForColumn(0), tbl.horizontalHeader().sectionSizeHint(0))
        old = self._fit_key
        if old is not None and old[:3] == (view, btns, name) and status <= old[3]:  # 下載中的文字一直變長變短，欄寬不跟著跳
            return
        self._fit_key = (view, btns, name, status)
        left = view - btns - status
        if name > left - 120:  # 放不下整句：名稱拿六成，說明拿四成
            name = min(name, max(140, int(left * 0.6)))
        tbl.setColumnWidth(3, status)
        tbl.setColumnWidth(0, name)

    def _build_rows(self) -> None:
        if self._mgr is None:
            return
        packs = self._mgr.list_packs()
        self.tbl.setRowCount(len(packs))
        self._row_widgets.clear()
        self._switch_btns.clear()
        for row, p in enumerate(packs):
            pid = p["pack_id"]
            self.tbl.setItem(row, 0, QTableWidgetItem(p["title"]))
            self.tbl.setItem(row, 1, QTableWidgetItem(p["note"] or "支援單向或搭配英繁包自動轉譯"))

            lbl_size = QLabel(f"約 {p['size_mb']:.1f} MB")
            lbl_size.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl.setCellWidget(row, 2, lbl_size)

            status_wrap = QWidget()
            status_lay = QVBoxLayout(status_wrap)
            status_lay.setContentsMargins(4, 2, 4, 2)
            status_lay.setSpacing(2)
            lbl_st = QLabel("")
            lbl_st.setAlignment(Qt.AlignmentFlag.AlignCenter)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.hide()
            status_lay.addWidget(lbl_st)
            status_lay.addWidget(bar)
            self.tbl.setCellWidget(row, 3, status_wrap)

            btn = QPushButton("下載")
            btn.clicked.connect(lambda _chk=False, k=pid: self._on_action_clicked(k))
            btn_switch = QPushButton("停用")
            btn_switch.clicked.connect(lambda _chk=False, k=pid: self._on_switch_clicked(k))
            btn_switch.hide()
            sw_wrap = QWidget()  # 沒安裝的列不顯示按鈕：表格會自己把格子裡的元件叫出來，所以包一層
            sw_lay = QHBoxLayout(sw_wrap)
            sw_lay.setContentsMargins(0, 0, 0, 0)
            sw_lay.addWidget(btn_switch)
            self.tbl.setCellWidget(row, 4, btn)
            self.tbl.setCellWidget(row, 5, sw_wrap)
            self._switch_btns[pid] = btn_switch
            self.tbl.setRowHeight(row, 44)
            self._row_widgets[pid] = (lbl_size, lbl_st, bar, btn)

    def _on_switch_clicked(self, pack_id: str) -> None:
        """v4.0.10：停用／啟用。檔案不動、隨時按得回來，所以不用再問一次；
        只有停用加速包之後要多下載一個語音模型時先問（U27），按「是」才停用。"""
        if self._mgr is None:
            return
        cur = next((p for p in self._mgr.list_packs() if p["pack_id"] == pack_id), None)
        if cur is None or not cur["installed"] or cur["downloading"] or cur.get("retired"):
            return
        enable = bool(cur.get("disabled"))
        ask = "" if enable or self._ask_before_off is None else self._ask_before_off(pack_id)
        if not ask:
            self._switch_pack(pack_id, enable)
            return
        box = QMessageBox(QMessageBox.Icon.Question, i18n.t("需要先下載語音模型"), i18n.t(ask),
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.finished.connect(lambda r, k=pack_id: self._switch_pack(k, False) if r == int(QMessageBox.StandardButton.Yes) else None)
        box.open()  # 不用 exec（#70）

    def _switch_pack(self, pack_id: str, enable: bool) -> None:
        changed = self._mgr.set_pack_enabled(pack_id, enable)
        self.refresh_rows()
        if changed and self._on_switched:
            self._on_switched(pack_id, enable)

    def _on_action_clicked(self, pack_id: str) -> None:
        if self._mgr is None:
            return
        packs = {p["pack_id"]: p for p in self._mgr.list_packs()}
        cur = packs.get(pack_id)
        if cur is None:
            return
        if cur["downloading"]:
            self._mgr.cancel_download(pack_id)
            self.refresh_rows()
            return
        if cur["installed"]:
            ans = QMessageBox.question(
                self,
                "刪除離線語言包",
                (f"確定要移除「{cur['title']}」（釋放 {cur['installed_mb']:.1f} MB）嗎？" if cur["installed_mb"] is not None
                 else f"確定要移除「{cur['title']}」嗎？"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._mgr.delete_pack(pack_id)
                if cur.get("retired"):  # v3.38.2：停止支援的包刪掉就不再列出，整張表重建
                    self._build_rows()
                self.refresh_rows()
                if self._on_changed:
                    self._on_changed()
            return

        def _worker() -> None:
            try:
                self._mgr.download_pack(pack_id, on_update=lambda: self._packs_updated.emit())
            except Exception as exc:
                _log.warning("Offline pack download worker error: %s", exc)
            finally:
                self._packs_updated.emit()

        if not self._poll_timer.isActive():
            self._poll_timer.start()
        threading.Thread(target=_worker, name=f"DL-{pack_id}", daemon=True).start()

    def _warm_sizes(self) -> None:
        """v3.47：容量在背景算好再更新表格（安裝／刪除後才重算）。"""
        if getattr(self, "_sizes_warming", False) or self._mgr is None:
            return
        self._sizes_warming = True
        mgr = self._mgr

        def work() -> None:
            try:
                mgr.warm_disk_cache()
            except Exception as exc:  # noqa: BLE001
                _log.warning("Offline pack size scan failed: %s", type(exc).__name__)
            finally:
                self._sizes_warming = False
                try:
                    self._packs_updated.emit()
                except RuntimeError:  # 視窗已經關了
                    pass

        threading.Thread(target=work, name="pack-sizes", daemon=True).start()

    def apply_theme(self, skin_id: str, ui_font_px: int = 13) -> None:
        self._skin_id = skin_id
        self._ui_font_px = max(11, ui_font_px)
        p = get_skin_palette(skin_id)
        self.setStyleSheet(build_dialog_stylesheet(skin_id, self._ui_font_px))
        self._lbl_tip.setStyleSheet(
            f"color: {p['text_secondary']}; font-size: {max(10, self._ui_font_px - 1)}px;"
        )

    def refresh_rows(self) -> None:
        if self._mgr is None:
            return
        p_theme = get_skin_palette(self._skin_id)
        packs = self._mgr.list_packs()
        installed_cnt = sum(1 for p in packs if p["installed"] and not p.get("retired"))
        total_mb = self._mgr.total_installed_mb_cached()  # v3.47：只讀快取，容量在背景算（不在畫面執行緒掃磁碟）
        if not self._mgr.disk_cache_complete():
            self._warm_sizes()
        any_dl = False
        self.lbl_summary.setText(
            f"已安裝 <b>{installed_cnt}</b> 個離線包 ｜ 總計佔用磁碟：<b>{total_mb:.1f} MB</b>" if total_mb is not None
            else f"已安裝 <b>{installed_cnt}</b> 個離線包 ｜ 總計佔用磁碟：計算中…"
        )
        for p in packs:
            pid = p["pack_id"]
            widgets = self._row_widgets.get(pid)
            if widgets is None:
                continue
            lbl_size, lbl_st, bar, btn = widgets
            sw = self._switch_btns[pid]
            sw.setVisible(bool(p["installed"]) and not p["downloading"] and not p.get("retired"))
            sw.setText("啟用" if p.get("disabled") else "停用")
            sw.setToolTip("" if p.get("disabled") else "檔案留在電腦上，只是不使用；隨時可以再啟用，不必重新下載")
            if p["downloading"]:
                any_dl = True
                lbl_size.setText(f"{p['size_mb']:.1f} MB")
                lbl_st.setText(p["status_text"])
                lbl_st.setStyleSheet(f"color: {p_theme['secondary']};")
                bar.setValue(int(round(p["progress"] * 100)))
                bar.show()
                btn.setText("取消")
                btn.setObjectName("delBtn")
            elif p.get("retired"):
                lbl_size.setText(f"已佔 {p['installed_mb']:.1f} MB" if p["installed_mb"] is not None else "已佔 計算中…")
                lbl_st.setText(p["status_text"])
                lbl_st.setStyleSheet(f"color: {p_theme['text_secondary']};")
                bar.hide()
                btn.setText("刪除")
                btn.setObjectName("delBtn")
            elif p["installed"]:
                mb = p["installed_mb"]
                lbl_size.setText(f"已佔 {mb:.1f} MB" if mb is not None else "已佔 計算中…")
                if p.get("disabled") or p.get("blocked_by"):
                    lbl_st.setText("⏸ 停用中（檔案還在）" if p.get("disabled") else "⏸ 暫停（需要的包停用中）")
                    lbl_st.setStyleSheet(f"color: {p_theme['text_secondary']};")
                else:
                    lbl_st.setText(f"✅ 已安裝 ({mb:.1f} MB)" if mb is not None else "✅ 已安裝")
                    lbl_st.setStyleSheet(f"color: {p_theme['accent']}; font-weight: bold;")
                lbl_st.setToolTip(f"要先啟用「{p['blocked_by']}」才能用這一包" if p.get("blocked_by") else "")
                bar.hide()
                btn.setText("刪除")
                btn.setObjectName("delBtn")
            else:
                lbl_size.setText(f"約 {p['size_mb']:.1f} MB")
                lbl_st.setText(p["status_text"])
                lbl_st.setStyleSheet(
                    f"color: {p_theme['danger']};"
                    if "失敗" in p["status_text"]
                    else f"color: {p_theme['text_secondary']};"
                )
                bar.hide()
                btn.setText("下載")
                btn.setObjectName("dlBtn")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        if not any_dl and self._poll_timer.isActive():
            self._poll_timer.stop()
        translate_widget_tree(self)  # v3.24.1：每次更新都重填中文，英文介面要再翻一次（包名、說明、狀態、按鈕）
        for r in range(self.tbl.rowCount()):
            for c in (0, 1):
                item = self.tbl.item(r, c)
                if item is not None and item.toolTip() != item.text():
                    item.setToolTip(item.text())
        self._fit_columns()
        if self._on_changed:
            self._on_changed()


class _TermDictHost:
    """v3.26 加詞視窗用的本機辭典介面（app/term_dicts.py）。辭典不放進安裝檔：使用者在提示按了「下載辭典」才抓。"""

    def __init__(self, bridge: "OverlayBridge") -> None:
        self._bridge = bridge

    def installed(self) -> bool:
        from . import term_dicts

        return bool(term_dicts.usable())  # v4.0.10：停用中的辭典不查，按鈕要說「線上查」

    def lookup(self, term: str, target_lang: str) -> list:
        from . import term_dicts

        return term_dicts.lookup(term, target_lang)

    def hint_wanted(self) -> bool:
        """要不要問「下載本機辭典嗎」：沒裝、不是正在下載、使用者沒按過「不用了」。"""
        from . import term_dicts

        b = self._bridge
        if b._cfg.term_dict_hint_off or term_dicts.installed():  # 停用中的也算下載過，不再問
            return False
        mgr = b._ensure_offline_mgr()
        return not any(mgr.is_downloading(pid) for pid in term_dicts.PACK_IDS)

    def start_download(self) -> None:
        from . import term_dicts

        for pid in term_dicts.PACK_IDS:
            self._bridge.start_pack_download(pid)

    def set_hint_off(self) -> None:
        self._bridge._cfg.term_dict_hint_off = True
        self._bridge._cfg.save()


def _ver_tuple(v: str) -> tuple:
    """"3.47" → (3, 47)；看不懂的當 (0,)。"""
    try:
        return tuple(int(x) for x in str(v).split(".")[:3])
    except ValueError:
        return (0,)


class OverlayBridge(QObject):
    """連接 GPU QML 懸浮視窗與背景語音/翻譯管線的橋接層。"""

    start_requested = Signal()
    stop_requested = Signal()
    abort_requested = Signal()
    locked_window_changed = Signal(object)
    display_active_changed = Signal(bool)  # v3.23：字幕視窗看得到與否 → pipeline.set_display_active（隱藏時省電）
    ptt_changed = Signal(bool)  # v3.52 按住說話：按下／放開 → pipeline.ptt_hold
    prepare_requested = Signal()  # v4.0.3：提示列「再試一次」→ pipeline.prepare
    power_event = Signal(str)  # v3.9.0：WM_POWERBROADCAST（"suspend"／"resume"）→ pipeline.on_power_event
    config_updated = Signal(object)
    speaker_rename_requested = Signal(str, str)
    speaker_merge_requested = Signal(str, str)  # v3.11：(被併掉的 id, 併入的 id)
    speaker_reset_requested = Signal()
    speaker_scan_requested = Signal()
    _voice_state_sig = Signal(str, str)  # v3.21 念給對方聽：背景執行緒 → 畫面（狀態, 細節）
    _meeting_mic_sig = Signal(bool)
    _deck_job_sig = Signal(object)  # v3.60：簡報中英對照的工作狀態（背景執行緒 → 主執行緒）
    _video_job_sig = Signal(object)  # v3.46：影片檔字幕的工作狀態（背景執行緒 → 主執行緒）  # v3.45 開會自動開始：背景執行緒（登錄變更）→ 畫面
    mark_requested = Signal(int, str, str, str, bool)  # v3.15：(utt_id, "up"/"down", 原文, 譯文, 進行中) → pipeline.record_mark
    state_changed = Signal()
    audio_level_changed = Signal()
    interim_changed = Signal()
    prefsChanged = Signal()
    cardsChanged = Signal()  # v3.24 畫面上看得到的字幕卡數變了（自動消失只是藏起來）
    speakersChanged = Signal()
    uiLangChanged = Signal()
    hotkeysChanged = Signal()
    _pack_dl_progress = Signal()
    _pack_dl_finished = Signal(str, bool)

    def __init__(self, cfg: AppConfig) -> None:
        super().__init__()
        self._cfg = cfg
        self._pack_dl_progress.connect(self._on_pack_dl_progress, Qt.ConnectionType.QueuedConnection)
        self._pack_dl_finished.connect(self._on_pack_dl_finished, Qt.ConnectionType.QueuedConnection)
        cx, cy, cw, ch = self._resolve_mode_geometry(bool(cfg.subtitle_mode))
        self._initial_x = cx
        self._initial_y = cy
        self._initial_w = cw
        self._initial_h = ch

        self._is_running = False
        self._is_ready = False
        self._is_busy = False
        self._is_click_through = False
        self._prepare_progress = 0.0
        self._prepare_step_text = "正在啟動背景準備流程…"
        self._prepare_stage = 0
        self._status_text = "背景初始化中…"
        self._error_status = ""  # v3.71.1：show_error 顯示中的那句（下一句翻好就拿掉）
        self._status_before_error = ""
        self._audio_level = 0.0
        self._detected_lang = (cfg.source_language or "auto").upper()
        self._lang_hint = ""  # v3.20.1：來源設定跟實際聽到的不同時的提示（語言代碼）
        self._lang_hint_run: tuple[str, int] = ("", 0)
        self._lang_hint_dismissed: set[str] = set()
        self._display_active = True  # v3.23 隱藏時省電
        self._hidden_missed = 0
        self._hidden_first_block = -1
        self._missed_chip = 0
        self._backend_info = "UI: Direct3D 11 GPU"
        # v3.29 內顯辨識加速包的提示：""＝沒有、"cuda"＝有 NVIDIA 顯示卡但加速包還沒下載（v4.0）、"offer"＝現在用 CPU 跑而這台看起來有內顯、"need"＝設定選了內顯卻沒有加速包
        self._igpu_hint = ""
        self._igpu_need_dismissed = False  # "need" 這次開著按過「不用了」
        self._notice: Optional[tuple] = None  # v3.47 通知列：(種類, 文字)；"resource" 負擔偏重、"llm_down" 本機 LLM 沒開
        self._notice_shown: set = set()  # 這次執行已經提過的種類
        self._notice_queue: list = []  # 同時有好幾個：一個一個來
        self._igpu_enable_after_dl = False  # 使用者在提示按了「下載並啟用」：下載完把推理裝置改成內顯
        self._igpu_offer_ok: Optional[bool] = None  # 這台值不值得問（只查一次顯示卡名稱）
        self._cuda_offer_ok: Optional[bool] = None  # v4.0：有 NVIDIA 顯示卡但沒有加速包（只查一次）

        self._offline_mgr = None
        self._offline_packs_dlg: Optional[OfflinePacksDialog] = None
        self._abort_alert_visible = False
        self._abort_alert_text = ""
        self._abort_alert_timer = QTimer(self)
        self._abort_alert_timer.setSingleShot(True)
        self._abort_alert_timer.setInterval(4200)
        self._abort_alert_timer.timeout.connect(self._clear_abort_alert)

        self._locked_target: Optional[dict] = None
        self._picking_window = False
        self._crosshair_candidate: Optional[dict] = None
        self._crosshair_hud: Optional[_CrosshairHud] = None
        self._live_cfg_timer = QTimer(self)
        self._live_cfg_timer.setSingleShot(True)
        self._live_cfg_timer.setInterval(400)
        self._live_cfg_timer.timeout.connect(self._commit_live_cfg)
        # 電影模式淡出／恢復：由 Windows 滑鼠移入／移出訊息驅動（不輪詢；QML HoverHandler 在透明分層視窗上不可靠）
        self._pointer_inside = True
        self._source_wait_timer = QTimer(self)
        self._source_wait_timer.setInterval(3000)
        self._source_wait_timer.timeout.connect(self._try_restore_last_source)
        self._crosshair_poll = QTimer(self)
        self._crosshair_poll.setInterval(50)
        self._crosshair_poll.timeout.connect(self._poll_crosshair_pick)

        self._speakers_info: List[dict] = []
        self._chat_app_name = ""
        self._chat_active_speakers: List[str] = []
        self._chat_roster: List[str] = []
        self._speaker_mgr_dlg: Optional[SpeakerManagerDialog] = None

        self._finalized_ids = RecentIds()
        self._recent_originals: list = []  # v3.25：最近的定稿原文（只在記憶體，上限 RECENT_ORIGINALS_MAX），給加詞視窗找「常誤聽為」候選
        self._suggester = TermSuggester()  # v3.15：專有名詞建議
        # v3.17 會議助理：會議中整理重點與待辦（預設關，從逐字稿視窗或系統匣打開）
        self._assistant = meeting_assistant.LiveAssistant(
            resolve=lambda: meeting_summary.resolve_endpoint(self._cfg),
            lang=lambda: self._cfg.target_language or "zh-TW",
            confirm_cloud=lambda ep: assistant_panel.ask_cloud(self._assistant_panel, ep),
            on_update=self._assistant_updated,
            run_blocking=ui_async.run_off_ui,
        )
        self._assistant_panel = None
        # v3.44 會議小幫手：最近 5 分鐘的定稿（只在記憶體）、「剛剛講了什麼」這場會議是否同意送雲端、兩個小視窗
        self._recent_lines = meeting_helper.RecentLines()
        self._recap_cloud_ok = None
        self._recap_dlg = None
        from . import config as _app_cfg  # 測試會換 USER_DATA_DIR：建立時才讀

        self._vocab = vocab_book.VocabBook(Path(_app_cfg.USER_DATA_DIR) / vocab_book.BOOK_NAME)  # v3.48 生詞本（只在這台電腦）
        self._vocab_dlg = None
        self._vocab_voice = None  # v3.68 生詞本念發音（只從自己的喇叭）
        self._reply_dlg = None
        self._reply_translate = None  # entry 接上 pipeline.translate_reply
        self._reply_language = None  # v3.54 entry 接上 pipeline.reply_language
        self._suggest_dlg = None
        self._suggest_cloud_ok = None
        self._last_question = None  # v3.54：最近一句「叫到你／問你／提問」的定稿（熱鍵、系統匣用）
        self._region_translate = None  # v3.50 entry 接上 pipeline.translate_text
        self._region_capture = None
        self._region_dlg = None
        self._region_ocr = None
        self._center = None  # v3.19 逐字稿中心
        self._center_summary = None
        self._recorded_ids = RecentIds()
        self._pack_badge_last = i18n.t("📦 離線包")
        self._pack_warming = False
        self._pack_usage_ready.connect(self._on_pack_usage_ready)

        self._model = SubtitleListModel(self._active_max_lines())
        for _sig in (self._model.rowsInserted, self._model.rowsRemoved, self._model.dataChanged, self._model.modelReset):
            _sig.connect(lambda *_a: self.cardsChanged.emit())
        self._model.set_pacing(self._cfg.display_pace_dwell, self._cfg.display_merge_short)
        _, _, _, _, ui_px = cfg.effective_fonts()
        self._drawer = TranscriptDrawer(cfg, ui_font_px=ui_px)
        self._drawer.on_add_term = lambda text: self._open_quick_term("", "", text)
        self._drawer.on_assistant = self.openAssistant
        self._drawer.on_center = self.openTranscriptCenter
        self._window: Optional[QQuickWindow] = None
        self._app: Optional[QApplication] = None
        self._disposed = False
        self._tray: Optional[QSystemTrayIcon] = None
        self._act_start: Optional[QAction] = None
        self._act_abort: Optional[QAction] = None
        self._act_topmost: Optional[QAction] = None
        self._act_subtitle_mode: Optional[QAction] = None
        self._act_sub_toolbar: Optional[QAction] = None
        self._skin_actions: Dict[str, QAction] = {}
        self._hotkey_filter: Optional[GlobalHotkeyFilter] = None
        self._registered_hotkeys: List[tuple] = []  # [(hwnd, 熱鍵 id)]
        self._hotkey_failures: List[str] = []
        self._tray_hk_actions: Dict[str, tuple] = {}  # 動作 -> (QAction, 不含按鍵的文字)
        # v3.21 念給對方聽
        self._voice_router = None
        self._voice_speaker = None
        self._voice_busy = False
        self._voice_latest: tuple = (-1, "")  # (utt id, 最新一句可以念的英文)
        self._voice_spoken_ids = RecentIds(500)
        self._voice_speaker_hint_shown = False
        # v3.52 按住說話
        self._ptt = push_to_talk.PttState()
        self._ptt_timer = QTimer(self)
        self._ptt_timer.setSingleShot(True)
        self._ptt_timer.timeout.connect(lambda: self._ptt_release(auto=True))
        self._ptt_hwnd = 0
        self._ptt_listening = False
        self._ptt_voice_hint = False
        self._ptt_prev_status = ""
        self._voice_state_sig.connect(self._on_voice_state, Qt.ConnectionType.QueuedConnection)
        # v3.45 開會自動開始（預設關）：Teams 在用麥克風＝在會議裡
        self._auto_meeting = meeting_watch.AutoMeeting()
        self._mic_watch = None
        self._auto_toggling = False
        self._meeting_mic_sig.connect(self._on_meeting_mic, Qt.ConnectionType.QueuedConnection)
        self._sync_meeting_watch()
        self._keep_awake = keep_awake.KeepAwake()  # v3.71：翻譯中不讓電腦睡眠、螢幕不關閉（預設關）
        # v3.46 影片檔雙語字幕：第一次拖進影片才建立排隊（pipeline.file_engine 由 entry 設定）
        self._file_engine = None
        self._video_queue = None
        self._video_dlg = None
        self._update_dlg = None  # v3.75 一鍵更新視窗
        self._update_after_settings = None
        self._video_job_sig.connect(self._on_video_job, Qt.ConnectionType.QueuedConnection)
        self._video_announced: set = set()  # v3.60（#76）：做完／失敗每個工作只通知一次
        # v3.60 會前簡報預習：第一次按「做中英對照」才建立排隊
        self._deck_queue = None
        self._deck_last_out = None
        self._deck_job_sig.connect(self._on_deck_job, Qt.ConnectionType.QueuedConnection)
        # v3.34 給對方看：最近幾句給對方看的譯文、字幕分享視窗（按了才建立）
        self._peer = peer_view.PeerFeed()
        self._peer_win = None
        self._peer_open = False
        self._peer_auto_hint_shown = False

        self._pending_geom: Optional[tuple[int, int, int, int]] = None
        self._geom_timer = QTimer(self)
        self._geom_timer.setSingleShot(True)
        self._geom_timer.setInterval(250)
        self._geom_timer.timeout.connect(self._flush_geometry)
        # v3.71.1 (#83)：螢幕拔插／喚醒／縮放改變 → 等同一批事件停了（單次計時，不輪詢）再讓主視窗的縮放比例跟螢幕對齊
        self._screen_timer = QTimer(self)
        self._screen_timer.setSingleShot(True)
        self._screen_timer.setInterval(screen_sync.SETTLE_MS)
        self._screen_timer.timeout.connect(self._resync_screen)
        self._screen_reasons: list = []
        self._screen_dirty = False  # 事件來的時候視窗藏著／縮小：等它再出現時處理
        self._native_screen = screen_sync.native_screen  # 測試換成假的（offscreen 平台沒有真的 HWND）
        self._screen_device = screen_sync.qt_screen_device  # Qt 螢幕 → Windows 裝置名（測試換成假的）
        self.screen_resyncs = 0  # 真的重新套用過幾次（測試與 log 用）
        self._in_resync = False

        self._auto_clear_timer = QTimer(self)  # v3.23 電影模式字幕自動消失：每次字幕更新重新起算（單次觸發，不輪詢）
        self._auto_clear_timer.setSingleShot(True)
        self._auto_clear_timer.timeout.connect(self._auto_clear_now)
        self._opacity_save_timer = QTimer(self)
        self._opacity_save_timer.setSingleShot(True)
        self._opacity_save_timer.setInterval(220)
        self._opacity_save_timer.timeout.connect(self._flush_opacity)

    def set_offline_manager(self, mgr) -> None:
        self._offline_mgr = mgr
        self.state_changed.emit()

    def set_name_variants(self, fn) -> None:
        """v3.58 會後紀錄包：pipeline.my_name_variants（跟 3.44 點名同一套名字）。"""
        self._name_variants_fn = fn

    def set_region_translator(self, fn) -> None:
        """v3.50 框選翻譯用的翻譯（pipeline.translate_text：(文字, 語言) → 譯文，不進會議的前後文）。"""
        self._region_translate = fn

    def set_reply_language(self, fn) -> None:
        """v3.54：建議回答用的語言（pipeline.reply_language）。"""
        self._reply_language = fn

    def set_reply_translator(self, fn) -> None:
        """v3.44：快速回話用的翻譯（pipeline.translate_reply：我的語言 → 對方的語言，回傳 (譯文, 語言)）。"""
        self._reply_translate = fn

    # ---- v3.46 影片檔雙語字幕 ----
    def set_file_engine(self, factory) -> None:
        """v3.46：影片檔字幕用的辨識與翻譯（pipeline.file_engine）。"""
        self._file_engine = factory

    def _ensure_video_queue(self):
        if self._video_queue is None and self._file_engine is not None:
            self._video_queue = video_subs.VideoQueue(self._file_engine, self._video_job_sig.emit)
            self._video_queue.set_gate(ready=self._is_ready, listening=self._is_running)
        return self._video_queue

    def add_video_files(self, paths) -> list:
        q = self._ensure_video_queue()
        if q is None:
            return []
        return q.add(paths)

    @Slot("QVariant")
    def translateVideoFiles(self, urls) -> None:
        """字幕視窗上拖放：只收影片／聲音檔，打開「影片檔雙語字幕」並加入排隊。"""
        if self._disposed:
            return
        paths = []
        for u in list(urls or []):
            u = u.toLocalFile() if hasattr(u, "toLocalFile") else str(u)
            if u.startswith("file:"):
                u = QUrl(u).toLocalFile()
            if video_subs.is_media(u):
                paths.append(u)
        if not paths:
            self._video_status("拖進來的不是影片或聲音檔（支援 mp4、mkv、avi、mov、mp3…）")
            return
        self.openVideoSubs()
        if self._video_dlg is not None:
            n = self._video_dlg.add_paths(paths)
            if n:
                self._video_status(f"🎬 已加入 {n} 部影片，翻好會存成同名 .srt")

    @Slot()
    def openVideoSubs(self) -> None:
        if self._disposed:
            return
        q = self._ensure_video_queue()
        if q is None:
            return
        if self._video_dlg is None:
            from .video_subs_dialog import VideoSubsDialog

            self._video_dlg = VideoSubsDialog(lambda paths: q.add(paths), q.cancel, lambda: list(q.jobs), q.wait_reason,
                                              stylesheet=self._dialog_style(), summarize=self._summarize_video,
                                              open_center=self.openTranscriptCenter, review=self.open_subtitle_review,
                                              layout=lambda: self._cfg.video_srt_layout, set_layout=self._set_video_layout)
        self._video_dlg.refresh()
        self._video_dlg.show()
        self._video_dlg.raise_()

    def _set_video_layout(self, key: str) -> None:
        """v3.66：影片字幕存檔格式（之後做的影片照這個存）。"""
        key = video_subs.norm_layout(key)
        if key == self._cfg.video_srt_layout:
            return
        self._cfg.video_srt_layout = key
        self._commit_live_cfg()
        if self._video_dlg is not None:
            self._video_dlg.sync_layout(key)

    def open_subtitle_review(self, job) -> None:
        """v3.66 影片字幕工作室：做好的影片在雙語表格裡校對（一部一個視窗，不阻塞）。"""
        if self._disposed or job is None or not job.entries:
            return
        from . import learning
        from .subtitle_review import SubtitleReviewDialog

        dlgs = self.__dict__.setdefault("_review_dlgs", {})
        dlg = dlgs.get(id(job))
        if dlg is None:
            dlg = SubtitleReviewDialog(job, lambda entries, layout, _j=job: video_subs.save_reviewed(_j, entries, layout),
                                       layout_changed=self._set_video_layout, memory=learning.shared(),
                                       stylesheet=self._dialog_style())
            dlg.finished.connect(lambda *_a, _k=id(job): dlgs.pop(_k, None))
            dlgs[id(job)] = dlg
        dlg.show()
        dlg.raise_()

    def _video_resume_dir(self):
        try:
            eng = self._file_engine() if self._file_engine is not None else None
            return eng.resume_dir() if eng is not None and hasattr(eng, "resume_dir") else None
        except Exception:  # noqa: BLE001
            return None

    def offer_video_resume(self) -> bool:
        """v3.59：上次關程式時影片字幕還沒做完 → 啟動時提一次「接著做」（按了才做，U1；「不用了」把進度刪掉）。"""
        items = video_subs.pending_checkpoints(self._video_resume_dir())
        if not items:
            return False
        self._video_resume_items = items
        d = items[0]
        name = Path(str(d["path"])).name
        dur = float(d.get("duration_s") or 0)
        pct = int(float(d["pos_s"]) / dur * 100) if dur > 0 else 0
        if len(items) == 1:
            text = i18n.pick(f"🎬 上次關掉程式時，「{name}」的影片字幕做到 {pct}%，要接著做嗎？",
                             f"🎬 Video subtitles for \"{name}\" stopped at {pct}% when the app was closed. Continue?")
        else:
            text = i18n.pick(f"🎬 上次關掉程式時，「{name}」等 {len(items)} 部影片的字幕還沒做完，要接著做嗎？",
                             f"🎬 Video subtitles for \"{name}\" and {len(items) - 1} more were not finished when the app was closed. Continue?")
        _log.info("Video subtitles to resume: %d", len(items))
        return self.show_notice("video_resume", text)

    def _resume_videos(self) -> None:
        items = list(getattr(self, "_video_resume_items", None) or [])
        self._video_resume_items = []
        q = self._ensure_video_queue()
        if q is None or not items:
            return
        self.openVideoSubs()
        added = q.add([], resumes=items)
        if self._video_dlg is not None:
            self._video_dlg.refresh()
        self._video_status(i18n.pick(f"🎬 接著做 {len(added)} 部影片的字幕", f"🎬 Continuing subtitles for {len(added)} video(s)"))

    def _video_status(self, text: str) -> None:
        self._status_text = text
        self.state_changed.emit()

    def _on_video_job(self, job) -> None:
        if self._disposed:
            return
        if self._video_dlg is not None:
            self._video_dlg._on_changed(job)
        if job.state in ("done", "failed"):
            # #76：排在後面的進度通知處理到時工作已經做完，同一個物件會被看成「做完了」好幾次
            key = (id(job), job.state)
            if key in self._video_announced:
                return
            self._video_announced.add(key)
        if job.state == "done" and job.out_path is not None:
            if job.transcript_path is not None:
                self._video_status(f"🎬 影片字幕完成：{job.out_path.name}（逐字稿中心也有這一場）")
            else:
                self._video_status(f"🎬 影片字幕完成：{job.out_path.name}")
            self.notify_tray(i18n.t("影片字幕完成"), job.out_path.name)
        elif job.state == "failed":
            self._video_status(f"🎬 影片字幕沒做成：{job.error}")

    # ---- v3.60 會前簡報預習 ----
    def _ensure_deck_queue(self):
        if self._deck_queue is None and self._file_engine is not None:
            from . import deck_preview

            self._deck_queue = deck_preview.DeckQueue(self._file_engine, self._deck_job_sig.emit)
            self._deck_queue.set_gate(ready=self._is_ready, listening=self._is_running)
        return self._deck_queue

    def start_deck_preview(self, paths, confirm=None) -> str:
        """會前備詞視窗的「📖 做中英對照 Word」：整份翻好存成原檔旁邊的 _雙語.docx。會送到網路就先問（U9）；
        回傳給視窗顯示的一句話。"""
        from . import deck_preview

        paths = [p for p in (paths or []) if deck_preview.is_deck(p)]
        if not paths:
            return i18n.pick("中英對照只支援 .pptx、.docx", "Bilingual copies work with .pptx and .docx only")
        try:
            eng = self._file_engine() if self._file_engine is not None else None
        except Exception:  # noqa: BLE001
            eng = None
        if eng is None:
            return i18n.pick("翻譯還沒準備好，等一下再按一次", "Translation is not ready yet; try again in a moment")
        local = bool(eng.local_translation()) if hasattr(eng, "local_translation") else False
        cloud = deck_preview.cloud_name(self._cfg, local)
        if cloud and (confirm is None or not confirm(i18n.t(cloud), [Path(p).name for p in paths])):
            return i18n.pick("沒有送出：中英對照沒有做", "Nothing was sent; no bilingual copy was made")
        q = self._ensure_deck_queue()
        jobs = q.add(paths, cloud_ok=cloud) if q is not None else []
        if not jobs:
            return i18n.pick("這些檔已經在做了", "These files are already being translated")
        wait = "" if q.gate_open() else i18n.pick("（監聽中先暫停，停止後接著翻）" if self._is_running else "（翻譯準備好就開始）",
                                                  " (paused while listening; continues after Stop)" if self._is_running else " (starts when translation is ready)")
        _log.info("Deck preview queued: %d file(s), cloud=%s", len(jobs), bool(cloud))
        return i18n.pick(f"📖 開始做 {len(jobs)} 份中英對照{wait}，可以先關掉這個視窗；做好會在字幕視窗上通知",
                         f"📖 Making {len(jobs)} bilingual cop{'y' if len(jobs) == 1 else 'ies'}{wait}; you can close this window, "
                         "the subtitle window will tell you when it is ready")

    def _on_deck_job(self, job) -> None:
        if self._disposed:
            return
        name = job.path.name
        asking = self._deck_queue is not None and any(j.state == "ask" for j in self._deck_queue.jobs)
        if not asking:
            self._drop_notice("deck_cloud")  # 回答了、取消了，或又能在這台電腦上翻
        if job.state == "ask":
            if not asking:
                return  # 這個通知排隊的時候已經回答了
            self._drop_notice("deck_cloud")
            where = i18n.t(job.ask)
            off = self._offline_mgr is not None and self._offline_mgr.is_off("hymt3")
            self.show_notice("deck_cloud", i18n.pick(
                f"📖「{name}」的中英對照先停下來：接下來要送到{where}才能翻。要送出嗎？" + ("也可以到「📦 離線包」把 AI 離線翻譯按「啟用」，會自己接著翻" if off else ""),
                f"📖 The bilingual copy of \"{name}\" is on hold: the rest would be sent to {where}. Send it?"
                + (" Or turn AI offline translation back on in 📦 Offline packs and it continues by itself" if off else "")))
        elif job.state == "running" and job.total:
            pct = int(job.done * 100 / job.total)
            self._video_status(i18n.pick(f"📖 正在做中英對照：{name} {pct}%", f"📖 Making bilingual copy: {name} {pct}%"))
        elif job.state == "paused":
            self._video_status(i18n.pick(f"📖 中英對照暫停（{name}）：監聽中，停止後接著翻",
                                         f"📖 Bilingual copy paused ({name}): listening; continues after Stop"))
        elif job.state == "done" and job.out_path is not None:
            self._deck_last_out = job.out_path
            self._notice_shown.discard("deck_done")  # 每做好一份都說
            bad = int(job.stats.get("failed", 0))  # v4.0.10：有幾段沒翻出來要說（檔案裡那幾段寫著「翻譯失敗」）
            self.show_notice("deck_done", i18n.pick(f"📖「{name}」的中英對照做好了：{job.out_path.name}" + (f"（{bad} 段沒翻出來，檔案裡有標）" if bad else ""),
                                                    f"📖 Bilingual copy of \"{name}\" is ready: {job.out_path.name}"
                                                    + (f" ({bad} paragraph(s) could not be translated; marked in the file)" if bad else "")))
            self.notify_tray(i18n.t("中英對照做好了"), job.out_path.name)
        elif job.state == "failed":
            self._video_status(i18n.pick(f"📖 中英對照沒做成（{name}）：{i18n.t(job.error)}",
                                         f"📖 Bilingual copy failed ({name}): {i18n.t(job.error)}"))

    def _open_file(self, path) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # ---- v3.44 會議小幫手 ----
    def _dialog_style(self) -> str:
        return build_dialog_stylesheet(self._cfg.theme_skin, self._cfg.effective_fonts()[4])

    def _vocab_feed(self, item) -> None:
        """v3.48：英文原句的生詞收進生詞本（雙向對話只收對方的；設定關了就不收，U1）。"""
        if not getattr(self._cfg, "vocab_collect", True):
            return
        if self._cfg.audio_mode == "two_way" and two_way.is_me_utt(item.utterance_id):
            return
        try:
            self._vocab.add_item(item, (self._cfg.glossary or {}).keys())
        except Exception:  # noqa: BLE001 生詞本壞掉不影響字幕
            _log.exception("Vocabulary book update failed")

    def _vocab_finish(self) -> None:
        self._vocab.save()
        n = len(self._vocab.session)
        if n:
            _log.info("Vocabulary book: %d words this session", n)
            if self._vocab_dlg is not None and self._vocab_dlg.isVisible():
                self._vocab_dlg.refresh()

    @Slot()
    def openVocabBook(self) -> None:
        """📓 生詞本：這場收集的較難英文字、本機辭典解釋、例句、複習、匯出（一般視窗，不阻塞，#70）。"""
        if self._disposed:
            return
        if self._vocab_dlg is None:
            from .vocab_dialog import VocabDialog

            def set_collect(v: bool) -> None:
                self._cfg.vocab_collect = bool(v)
                try:
                    self._cfg.save()
                except Exception:  # noqa: BLE001
                    pass

            self._vocab_dlg = VocabDialog(self._vocab, lambda: self._cfg.target_language or "zh-TW",
                                          lambda: getattr(self._cfg, "vocab_collect", True), set_collect,
                                          self.openOfflinePacks, self._dialog_style(),
                                          speak=self._vocab_say, voice_ready=lambda: self._voice_pack().usable())
        dlg = self._vocab_dlg
        if not self._vocab.session and dlg.view() == "session" and self._vocab.entries("all"):
            dlg.set_view("all")  # 這場還沒有字：先給看全部
        dlg.show()
        dlg.raise_()
        dlg.refresh()

    def _vocab_say(self, text: str) -> bool:
        """v3.68 生詞本念單字／例句：本機英文語音，只從自己的喇叭（不經「念給對方聽」，不會傳進會議）。"""
        if self._disposed or not self._voice_pack().usable():
            return False
        if self._vocab_voice is None:
            v = self._cfg.voice_out_voice or voice_out.DEFAULT_VOICE
            sp = voice_out.VoiceSpeaker(self._voice_pack(), voice_out.speaker_only_router())
            sp.voice = v if voice_out.voice_lang(v).startswith("en") else voice_out.DEFAULT_VOICE
            sp.speed = VOCAB_SPEAK_SPEED
            sp.start()
            self._vocab_voice = sp
        return self._vocab_voice.say(text, replace=True)

    @Slot()
    def saveTrialBundle(self) -> Optional[Path]:
        """v3.70（藍圖 3.63）一鍵存回報包到桌面：診斷、遮蔽後的 log、只有數字的使用摘要（U15）。
        不用填標題；讀 log 在背景（不卡畫面）；存好打開檔案總管選好那個檔，再用不阻塞的訊息說怎麼回報（#70）。"""
        if self._disposed:
            return None
        cfg, label = self._cfg, self._backend_info
        try:
            path = ui_async.run_off_ui(lambda: feedback.save_trial_bundle(cfg, backend_label=label), name="trial_bundle")
        except OSError as exc:
            _log.warning("Trial bundle failed: %s", type(exc).__name__)
            box = QMessageBox(QMessageBox.Icon.Warning, i18n.t("回報包"), i18n.t("存不了回報包：") + str(exc))
            box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            box.open()
            return None
        _log.info("Trial bundle saved")
        if not os.environ.get("TLT_NO_EXPLORER"):
            try:
                subprocess.Popen(["explorer", "/select,", str(path)])
            except OSError:
                pass
        box = QMessageBox(QMessageBox.Icon.Information, i18n.t("回報包"),
                          i18n.t("已存到桌面：") + f"\n{path}\n\n"
                          + i18n.t(feedback.HOW_TO_SEND))
        box.setObjectName("trialBundleBox")
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._trial_box = box
        box.open()
        return path

    @Slot()
    def openMoveDialog(self) -> None:
        """v3.64 🚚 搬到新電腦：匯出／匯入搬家包（一般視窗，不阻塞，#70）。"""
        if self._disposed:
            return
        if getattr(self, "_move_dlg", None) is None:
            from . import learning, team_pack
            from .team_pack_dialog import MoveDialog

            def places() -> "team_pack.Places":
                return team_pack.Places.here(learned=learning.shared().path, vocab=self._vocab.path)

            self._move_dlg = MoveDialog(places, self._move_import_blocked, self._after_move_import, self._dialog_style())
        self._move_dlg.show()
        self._move_dlg.raise_()

    def _move_import_blocked(self) -> str:
        if self._is_running:
            return "監聽中不能匯入：先按「停止」再匯入。"
        if getattr(self, "_settings_open", False):
            return "設定視窗開著時不能匯入：先關掉設定再匯入。"
        self._vocab.save()  # 可以匯入：這場收集到的字先寫進檔案，匯入時才合併得到
        learning.shared().recover()
        return ""

    def _after_move_import(self, result: dict) -> None:
        """搬家匯入後：重讀設定、糾正記憶、生詞本，馬上生效（不用重開）。"""
        from . import learning

        old_lang = self._cfg.ui_language
        if result.get("settings"):
            new_cfg = AppConfig.load()
            if not config_busy():  # v3.74（#102）：剛好被鎖住 → 不要套用預設值；重開後就是匯入的設定
                self._apply_new_config(new_cfg)
                if new_cfg.ui_language != old_lang:
                    self.setUiLanguage(new_cfg.ui_language)
        learning.shared().reload()
        self._vocab.reload()

    @Slot()
    def openRecap(self) -> None:
        """🗒 剛剛講了什麼：最近 5 分鐘 → 已設定的 LLM → 幾條重點（一般視窗，開著時字幕照常更新）。"""
        if self._disposed:
            return
        if self._recap_dlg is None:
            def ask(parent, ep, n):
                box = QMessageBox(QMessageBox.Icon.Question, i18n.t("傳送到雲端？"),
                                  i18n.t(helper_dialogs.cloud_confirm_text(ep, n)),
                                  QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, parent)
                box.setDefaultButton(QMessageBox.StandardButton.No)
                ok = box.exec() == QMessageBox.StandardButton.Yes
                box.deleteLater()
                return ok

            def set_ok(v: bool) -> None:
                self._recap_cloud_ok = bool(v) if v else None  # 不同意＝這次不送；再按一次會再問（取消不會鎖住功能，U9）

            self._recap_dlg = helper_dialogs.RecapDialog(
                self._recent_lines.lines, lambda: meeting_summary.resolve_endpoint(self._cfg),
                lambda: self._recap_cloud_ok, set_ok, ask,
                lambda: (self._cfg.target_language or "zh-TW").startswith("zh"),
                lambda: lang_name(self._cfg.target_language), self._dialog_style())
        self._recap_dlg.show()
        self._recap_dlg.raise_()
        self._recap_dlg.refresh()

    # ---- v3.50 框選翻譯 ----
    def _region_work(self, w: int, h: int, gray: bytes):
        """背景執行緒：OCR → 段落 → 翻譯。"""
        from . import region_translate
        from .screen_ocr import OcrWorker

        if self._region_ocr is None:
            self._region_ocr = OcrWorker()
        fn = self._region_translate

        def translate(text: str, lang: str) -> str:
            if fn is None:
                raise RuntimeError("translator not ready")
            return fn(text, lang)

        c = self._cfg
        return region_translate.run(self._region_ocr, w, h, gray, translate, c.source_language, c.target_language,
                                    abort=lambda: self._disposed)

    def _region_dialog(self):
        if self._region_dlg is None:
            from .region_dialogs import RegionResultDialog

            self._region_dlg = RegionResultDialog(
                self._region_work, self._clipboard_set, self._add_region_terms, lambda: self._cfg.glossary,
                self.startRegionTranslate, self._dialog_style())
        return self._region_dlg

    def _add_region_terms(self, items: list) -> int:
        from . import term_prep

        self._cfg.glossary, added = term_prep.merge_glossary(self._cfg.glossary, items)
        self._cfg.save()
        self.config_updated.emit(copy.deepcopy(self._cfg))
        _log.info("Glossary terms added via region translate: %d new, %d ticked (total %d)", added, len(items), len(self._cfg.glossary))
        return added

    @Slot()
    def startRegionTranslate(self) -> None:
        """🔍 框選翻譯：先把每個螢幕凍結成一張圖，使用者拖一個框，放開就辨識那一塊的文字並翻譯（只在按的時候抓一次，不存圖）。"""
        if self._disposed or (self._region_capture is not None and self._region_capture.active):
            return
        from .region_dialogs import RegionCapture

        dlg = self._region_dlg
        was_visible = dlg is not None and dlg.isVisible()
        if was_visible:
            dlg.hide()  # 不要框到自己的結果視窗
        cap = RegionCapture(hint=i18n.t("拖曳框選要翻譯的地方　Esc 或右鍵取消"))
        self._region_capture = cap
        cap.finished.connect(lambda img, rect, v=was_visible: self._on_region_selected(img, rect, v))
        if not cap.start():
            self._region_capture = None
            if was_visible:
                dlg.show()
            self._status_text = i18n.t("⚠️ 抓不到螢幕畫面，框選翻譯這次不能用")
            self.state_changed.emit()

    def _on_region_selected(self, img, rect, was_visible: bool) -> None:
        self._region_capture = None
        if self._disposed:
            return
        if img is None:
            if was_visible and self._region_dlg is not None:
                self._region_dlg.show()  # 取消：原本開著的結果照舊
            return
        dlg = self._region_dialog()
        dlg.show()
        dlg.place_near(rect)
        dlg.raise_()
        dlg.activateWindow()
        dlg.run(img)

    # ---- v3.54 被問到時給建議回答 ----
    def _question_text(self, item) -> str:
        who = (getattr(item, "speaker_name", "") or "").strip()
        orig = (getattr(item, "original", "") or "").strip()
        tr = (getattr(item, "translation", "") or "").strip()
        body = orig if not tr or tr == orig else f"{orig}（{tr}）"
        return (f"{who}：" if who else "") + body

    def _find_item(self, utt_id: int):
        for it in self._model._items:
            if it.utterance_id == utt_id:
                return it
        q = self._last_question
        return q if q is not None and q.utterance_id == utt_id else None

    def _ask_suggest_cloud(self, parent, ep, n) -> bool:
        """雲端前先問（U9）。只在對話框收到「找到雲端 LLM」的訊號時才叫，不會在字幕卡的點擊裡開訊息框（#70）。"""
        box = QMessageBox(QMessageBox.Icon.Question, i18n.t("傳送到雲端？"),
                          i18n.t(helper_dialogs.suggest_cloud_text(ep, n)),
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, parent)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        ok = box.exec() == QMessageBox.StandardButton.Yes
        box.deleteLater()
        return ok

    def _suggest_dialog(self):
        if self._suggest_dlg is None:
            def set_ok(v: bool) -> None:
                self._suggest_cloud_ok = True if v else None  # 不同意＝這次不送；下次按會再問（U9）

            def translate(text: str):
                fn = self._reply_translate
                if fn is None:
                    raise RuntimeError("translator not ready")
                return fn(text)

            def reply_lang() -> str:
                try:
                    return (self._reply_language() if self._reply_language else "") or "en"
                except Exception:  # noqa: BLE001
                    return "en"

            def set_phrases(lst) -> None:
                self._cfg.helper_reply_phrases = list(lst)
                self._cfg.save()

            self._suggest_dlg = helper_dialogs.SuggestReplyDialog(
                lambda: meeting_summary.resolve_endpoint(self._cfg), lambda: self._suggest_cloud_ok, set_ok,
                self._ask_suggest_cloud,
                self._recent_lines.lines, translate, reply_lang, lambda lang: lang_name(lang) or lang,
                lambda: (self._cfg.target_language or "zh-TW").startswith("zh"), self._clipboard_set,
                lambda text: self._speak(text, -1, True), lambda lang: (lang or "").lower().startswith("en"),
                lambda: list(getattr(self._cfg, "helper_reply_phrases", None) or []), set_phrases,
                open_typing=self.openQuickReply, stylesheet=self._dialog_style())
        return self._suggest_dlg

    def _save_reply_phrase(self, text: str) -> bool:
        lst, added = meeting_helper.add_phrase(list(getattr(self._cfg, "helper_reply_phrases", None) or []), text)
        if added:
            self._cfg.helper_reply_phrases = lst
            self._cfg.save()
        return added

    @Slot(int)
    def suggestReplies(self, utt_id: int) -> None:
        """v3.54：按卡片上的「❓ 問你」→ 建議回答。從字幕卡片的點擊呼叫：只開一般視窗、慢的事在背景做，不能卡住（#70）。"""
        if self._disposed:
            return
        item = self._find_item(int(utt_id))
        dlg = self._suggest_dialog()
        dlg.show()
        dlg.raise_()
        if item is None:
            dlg.show_phrases()
            return
        dlg.ask(self._question_text(item))

    @Slot()
    def openSuggestReply(self) -> None:
        """v3.54 熱鍵、系統匣：最近一句問你的話 → 建議回答；還沒有人問就列常用片語。"""
        if self._disposed:
            return
        q = self._last_question
        dlg = self._suggest_dialog()
        dlg.show()
        dlg.raise_()
        if q is None:
            dlg.lbl_question.setText("")
            dlg.show_phrases()
            return
        dlg.ask(self._question_text(q))

    @Slot()
    def openQuickReply(self) -> None:
        """💬 快速回話：打我的語言 → 對方的語言，複製或念給對方聽（只翻譯，貼上和送出是使用者自己做）。"""
        if self._disposed:
            return
        if self._reply_dlg is None:
            def translate(text: str):
                fn = self._reply_translate
                if fn is None:
                    raise RuntimeError("translator not ready")
                return fn(text)

            self._reply_dlg = helper_dialogs.QuickReplyDialog(
                translate, lambda text: self._speak(text, -1, True),
                lambda lang: (lang or "").lower().startswith("en"), lambda lang: lang_name(lang) or lang,
                self._dialog_style(), save_phrase=self._save_reply_phrase)
        self._reply_dlg.show()
        self._reply_dlg.raise_()
        self._reply_dlg.activateWindow()
        self._reply_dlg.inp.setFocus()

    @property
    def subtitle_model(self) -> SubtitleListModel:
        return self._model

    def attach_window(self, win: QQuickWindow, app: QApplication) -> None:
        self._window = win
        self._app = app
        win.visibilityChanged.connect(self._on_window_visibility)  # v3.23 隱藏時省電（視窗事件，不輪詢）
        ico = create_app_icon()
        app.setWindowIcon(ico)
        win.setIcon(ico)
        self._setup_tray()
        hwnd = int(win.winId())
        self._hotkey_filter = GlobalHotkeyFilter(
            target_hwnd=hwnd,
            on_pointer=self._on_native_pointer,
            on_sizemove=self._on_sizemove,
            on_power=self.power_event.emit,
            on_raw_key=self._on_raw_key,
            on_display=self._on_display_event,
        )
        app.installNativeEventFilter(self._hotkey_filter)
        # v3.71.1 (#83)：螢幕事件（Qt 的與 Windows 的都聽，誰先到都一樣，合併成一次）
        app.screenAdded.connect(self._on_screen_added)
        app.screenRemoved.connect(self._on_screen_removed)
        app.primaryScreenChanged.connect(self._on_primary_screen_changed)
        win.screenChanged.connect(self._on_window_screen_changed)
        self.power_event.connect(self._on_power_kind)  # v3.55：插拔電源 → 電池提示
        # v3.24：別的置頂視窗（Teams 小視窗、畫中畫…）被帶到前面後，切回一般程式時把字幕放回最上面（前景事件，不輪詢）
        self._topmost_guard = TopmostGuard(
            hwnd=lambda: int(self._window.winId()) if self._window is not None and not self._disposed else 0,
            want=lambda: bool(self._cfg.always_on_top) and not self._disposed,
            schedule=QTimer.singleShot,
        )
        self._topmost_guard._restore = self._reapply_win32_styles  # v3.38.1（#64）：置頂標記被拿掉時跟切模式一樣整套補回
        self._topmost_guard.start()
        failed = self._register_hotkeys()
        if failed:
            QTimer.singleShot(2500, lambda: self._hotkey_conflict_notice(failed))
        self._reapply_win32_styles()
        QTimer.singleShot(60, self._reapply_win32_styles)
        QTimer.singleShot(0, self._try_restore_last_source)
        QTimer.singleShot(0, self._sync_pointer_state)
        self._update_checked.connect(self._on_update_checked)
        QTimer.singleShot(15000, self._auto_update_check)
        QTimer.singleShot(1200, self._sync_voice_out)  # v3.21：開了念給對方聽就把聲音輸出／麥克風轉送準備好

    def _reapply_win32_styles(self) -> None:
        if self._disposed or self._window is None:
            return
        try:
            hwnd = int(self._window.winId())
        except RuntimeError:
            self._window = None
            return
        if self._hotkey_filter is not None:
            self._hotkey_filter.set_target_hwnd(hwnd)
        # v3.13：最上層也要告訴 Qt（WindowStaysOnTopHint）。只用 SetWindowPos(HWND_TOPMOST) 時，Qt 在之後的
        # 幾何變更（切電影模式、設定按確定）會依它自己的旗標把視窗放回一般層級，甚至直接擋掉（置頂會掉）。
        want_top = bool(self._cfg.always_on_top)
        if bool(self._window.flags() & Qt.WindowType.WindowStaysOnTopHint) != want_top:
            self._window.setFlag(Qt.WindowType.WindowStaysOnTopHint, want_top)
            hwnd = int(self._window.winId())
        _apply_win32_window_styles(hwnd, self._cfg.always_on_top, self._is_click_through)
        _apply_win32_window_icon(hwnd)

    # --- 全域快捷鍵（v3.8.0 可自訂）---
    def _hotkey_callbacks(self) -> Dict[str, object]:
        return {
            "toggle_visible": self._toggle_visibility,
            "clickthrough": self.toggleClickThrough,
            "abort": self.abortNow,
            "quick_term": self.openQuickTerm,
            "toggle_running": self.toggleRunning,
            "swap_lang": self.swapLanguages,
            "subtitle_mode": self.toggleSubtitleMode,
            "two_way": self.toggleTwoWay,
            "speak_last": self.speakLatest,
            "copy_last": self.copyLatestForPeer,
            "peer_window": self.togglePeerWindow,
            "recap": self.openRecap,
            "vocab_book": self.openVocabBook,
            "quick_reply": self.openQuickReply,
            "suggest_reply": self.openSuggestReply,
            "region_translate": self.startRegionTranslate,
            "push_to_talk": self._ptt_press,
        }

    def _unregister_hotkeys(self) -> None:
        for hwnd, hk_id in self._registered_hotkeys:
            try:
                user32.UnregisterHotKey(hwnd, hk_id)
            except Exception:
                pass
        self._registered_hotkeys = []
        if self._hotkey_filter is not None:
            self._hotkey_filter.set_actions({})

    def _register_hotkeys(self) -> List[str]:
        """依設定向 Windows 註冊全域快捷鍵；回傳註冊失敗（已被其他程式占用）的組合鍵。"""
        self._unregister_hotkeys()
        if self._disposed or self._window is None or self._hotkey_filter is None:
            return []
        try:
            hwnd = int(self._window.winId())
        except RuntimeError:
            return []
        cbs = self._hotkey_callbacks()
        actions: Dict[int, object] = {}
        failed: List[str] = []
        for action, hk_id, mods, vk, label in hk.registrations(hk.merged(self._cfg.hotkeys)):
            if user32.RegisterHotKey(hwnd, hk_id, mods, vk):
                self._registered_hotkeys.append((hwnd, hk_id))
                actions[hk_id] = cbs[action]
            else:
                _log.warning("Global hotkey %s (%s) registration failed (already used by another app?)", label, action)
                failed.append(label)
        self._hotkey_filter.set_actions(actions)
        self._hotkey_failures = failed
        self._sync_tray_hotkey_texts()
        self.hotkeysChanged.emit()
        return failed

    def _notify_hotkey_failures(self, failed: List[str]) -> None:
        if failed and not self._disposed:
            keys = ("、" if i18n.is_cjk_ui() else ", ").join(failed)
            self.notify_tray(i18n.t("快捷鍵無法使用"), i18n.t(f"{keys} 已被其他程式占用，可到 ⚙ 設定 →「快捷鍵」更換"))

    def hotkey_label(self, action: str) -> str:
        """目前生效的組合鍵文字（未指定或註冊失敗回傳空字串）。"""
        seq = hk.merged(self._cfg.hotkeys).get(action, "")
        return "" if (not seq or seq in self._hotkey_failures) else seq

    @Property("QVariantMap", notify=hotkeysChanged)
    def hotkeyLabels(self) -> dict:
        return {a: self.hotkey_label(a) for a in hk.DEFAULT_HOTKEYS}

    def _sync_tray_hotkey_texts(self) -> None:
        for action, (act, base) in self._tray_hk_actions.items():
            key = self.hotkey_label(action)
            text = f"{base} ({key})" if key else base
            try:
                act.setText(text)  # 原文中文；選單顯示時由全域翻譯器套用介面語言
            except RuntimeError:
                pass

    # --- v3.21 念給對方聽（我說的話的英文 → 本機 Kokoro 語音 → VB-CABLE 虛擬麥克風 → Teams）---
    def _voice_pack(self):
        return self._ensure_offline_mgr().voice

    def _sync_voice_out(self) -> None:
        """設定開啟且語音包已裝 → 開聲音輸出（有 VB-CABLE 時同時轉送麥克風）；關閉或沒裝 → 全部停掉。"""
        if self._disposed:
            return
        if not (self._cfg.voice_out_enabled and self._voice_pack().usable()):
            self._stop_voice_out()
            self.state_changed.emit()
            return
        if self._voice_router is None:
            self._voice_router = voice_out.VoiceRouter(
                passthrough=bool(self._cfg.voice_out_passthrough),
                on_status=lambda s: self._voice_state_sig.emit("status", s))
            self._voice_router.mic_allowed = lambda: not self._ptt_active()  # v3.52：按住說話時對方只聽英文語音
            self._voice_router.start()
        elif self._voice_router.passthrough != bool(self._cfg.voice_out_passthrough):
            self._voice_router.passthrough = bool(self._cfg.voice_out_passthrough)
            self._voice_router.reopen()
        if self._voice_speaker is None:
            self._voice_speaker = voice_out.VoiceSpeaker(
                self._voice_pack(), self._voice_router, on_state=lambda st, d: self._voice_state_sig.emit(st, d))
            self._voice_speaker.start()
        self._voice_speaker.voice = self._cfg.voice_out_voice or voice_out.DEFAULT_VOICE
        self._voice_speaker.speed = min(1.5, max(0.7, float(self._cfg.voice_out_speed or 1.0)))
        self.state_changed.emit()

    def _stop_voice_out(self) -> None:
        sp, rt = self._voice_speaker, self._voice_router
        self._voice_speaker = None
        self._voice_router = None
        self._voice_busy = False
        if sp is not None:
            sp.stop()
        if rt is not None:
            rt.stop()

    def _voice_on_final(self, item: SubtitleItem) -> None:
        """定稿句：記下最新一句可以念的英文（雙向對話只算「我」說的）；開了自動念就排進去念。"""
        if not self._cfg.voice_out_enabled:
            if self._ptt_active() and two_way.is_me_utt(item.utterance_id) and not self._ptt_voice_hint:
                self._ptt_voice_hint = True  # 按住說話要念出來：念給對方聽還沒開，說一次
                self._status_text = "🎙 按住說話：要念給對方聽，請到 ⚙ 設定 →「音訊、辨識與語者」打開「念給對方聽」"
                self.state_changed.emit()
            return
        text = (item.translation or "").strip()
        if not voice_out.is_english_line(text):
            return
        if self._cfg.audio_mode == "two_way" and not two_way.is_me_utt(item.utterance_id):
            return
        self._voice_latest = (item.utterance_id, text)
        if (self._cfg.voice_out_auto or self._ptt_active()) and item.utterance_id not in self._voice_spoken_ids:
            self._speak(text, item.utterance_id, replace=False)  # v3.52：按住說話＝放開就念（不看「自動念」）

    def _speak(self, text: str, utt_id: int = -1, replace: bool = True) -> bool:
        if not self._cfg.voice_out_enabled:
            self._status_text = "🔊 念給對方聽還沒開：到 ⚙ 設定 →「音訊、辨識與語者」開啟"
            self.state_changed.emit()
            return False
        if not self._voice_pack().usable():
            self._status_text = ("🔊 「念給對方聽（英文語音）」語音包停用中，請按「啟用」" if self._voice_pack().is_installed()
                                 else "🔊 請先下載「念給對方聽（英文語音）」語音包")
            self.state_changed.emit()
            self.openOfflinePacks()
            return False
        if self._voice_speaker is None:
            self._sync_voice_out()
        if self._voice_speaker is None or not self._voice_speaker.say(text, replace=replace):
            return False
        if utt_id >= 0:
            self._voice_spoken_ids.add(utt_id)
        return True

    @Slot()
    def speakLatest(self) -> None:
        """🔊 按鈕／快捷鍵：念出我最新一句的英文；正在念的話按一下就停。"""
        if self._voice_busy and self._voice_router is not None:
            self._voice_router.cancel()
            return
        utt_id, text = self._voice_latest
        if not text:
            self._status_text = "🔊 還沒有可以念的英文句子（雙向對話時念「我」說的話的英文）"
            self.state_changed.emit()
            return
        self._speak(text, utt_id)

    def speakSentence(self, text: str) -> None:
        """字幕卡右鍵「🔊 念給對方聽」。"""
        self._speak(text)

    @Slot(str, str)
    def _on_voice_state(self, state: str, detail: str) -> None:
        if self._disposed:
            return
        self._voice_busy = state in ("loading", "synth", "playing")
        if state == "loading":
            self._status_text = "🔊 正在載入語音（第一次約 1 秒）…"
        elif state == "playing":
            rt = self._voice_router
            if rt is not None and rt.mode == "speaker" and not self._voice_speaker_hint_shown:
                self._voice_speaker_hint_shown = True
                self._status_text = "🔊 沒有偵測到 VB-CABLE：從喇叭播放（Teams 分享畫面時勾選「包含電腦音效」對方才聽得到）"
            else:
                self._status_text = "🔊 念給對方聽：" + detail[:60]
        elif state == "error":
            self._status_text = ("🔊 念給對方聽：找不到播放裝置" if detail == "no_device"
                                 else f"🔊 念給對方聽失敗（{detail}），詳見記錄檔")
        elif state == "status":
            self._status_text = detail
        self.state_changed.emit()

    @Property(bool, notify=state_changed)
    def voiceOutAvailable(self) -> bool:
        return bool(self._cfg.voice_out_enabled)

    @Property(bool, notify=state_changed)
    def voiceOutBusy(self) -> bool:
        return bool(self._voice_busy)

    def _voice_hooks(self) -> dict:
        """設定視窗「念給對方聽」那幾列用的：狀態文字（在背景偵測 VB-CABLE）、開語音包清單、試聽。"""

        def status() -> str:
            pack_ok = self._voice_pack().is_installed()
            cable = ui_async.run_off_ui(voice_out.cable_installed)
            parts = ["語音包：停用中" if pack_ok and self._voice_pack().switched_off() else "語音包：已安裝" if pack_ok else f"語音包：未下載（約 {voice_out.VoicePack.download_mb():.0f} MB）",
                     "VB-CABLE：已安裝（Teams 麥克風選「CABLE Output」）" if cable
                     else "VB-CABLE：沒有偵測到（改從喇叭播放；Teams 分享畫面時勾選「包含電腦音效」）"]
            return i18n.t("；").join(i18n.t(x) for x in parts)

        def test(voice: str, speed: float) -> str:
            if not self._voice_pack().usable():
                self.openOfflinePacks()
                return i18n.t("語音包停用中，請先啟用" if self._voice_pack().is_installed() else "請先下載語音包")
            if self._voice_speaker is None:
                was = self._cfg.voice_out_enabled
                self._cfg.voice_out_enabled = True
                self._sync_voice_out()
                self._cfg.voice_out_enabled = was
            if self._voice_speaker is None:
                return i18n.t("語音輸出打不開")
            self._voice_speaker.voice = voice or voice_out.DEFAULT_VOICE
            self._voice_speaker.speed = speed
            self._voice_speaker.say("Hello, this is how my voice sounds in the meeting.")
            return i18n.t("試聽中…")

        return {"status": status, "open_packs": self.openOfflinePacks, "test": test}

    # --- v3.34 給對方看：一鍵複製最新一句的譯文（貼到 Teams 聊天）、只有譯文的字幕分享視窗（Teams 分享這個視窗）---
    def _clipboard_set(self, text: str) -> None:
        QApplication.clipboard().setText(text)

    def _peer_on_final(self, item: SubtitleItem) -> None:
        """定稿句：給對方看的那幾句更新（雙向對話只算「我」說的）；視窗開著就重畫，開了自動複製就複製。"""
        if not self._peer.on_final(self._cfg.audio_mode, item):
            return
        self._peer_refresh()
        uid, text = self._peer.latest
        if self._cfg.peer_copy_auto and uid == item.utterance_id:  # 只有最新一句才進剪貼簿（舊句更新不蓋掉新的）
            self._clipboard_set(text)
            if not self._peer_auto_hint_shown:
                self._peer_auto_hint_shown = True
                self._status_text = "📋 已自動複製這句的譯文：到聊天視窗貼上就能傳給對方"
                self.state_changed.emit()

    def _peer_on_live(self, item: SubtitleItem) -> None:
        """v3.36 句子還在講：已經定稿的段落（白字）先給字幕分享視窗；橘字不給。複製不受影響（只複製整句定稿的）。"""
        if self._peer.on_live(self._cfg.audio_mode, item) and self._cfg.peer_win_live:
            self._peer_refresh()

    def _peer_refresh(self) -> None:
        win = self._peer_win
        if win is not None:
            win.set_texts(self._peer.tail(peer_view.LINES_MAX, live=bool(self._cfg.peer_win_live)))

    def _peer_apply_cfg(self) -> None:
        if self._peer_win is not None:
            self._peer_win.set_lines(self._cfg.peer_win_lines)
            self._peer_refresh()  # v3.36：「講到一半先顯示」開關改了，馬上照新的設定重畫

    def _peer_remember_geometry(self, win) -> None:
        """字幕分享視窗的位置與大小記進設定（有變才存檔）。"""
        geo = tuple(int(v) for v in win.geometry_tuple())
        c = self._cfg
        if geo != (c.peer_win_x, c.peer_win_y, c.peer_win_w, c.peer_win_h):
            c.peer_win_x, c.peer_win_y, c.peer_win_w, c.peer_win_h = geo
            c.save()

    @Slot()
    def copyLatestForPeer(self) -> None:
        """📋 按鈕／快捷鍵／系統匣：複製最新一句給對方看的譯文。只放進剪貼簿；貼上與送出永遠是使用者自己按。"""
        if self._disposed:
            return
        _uid, text = self._peer.latest
        if text:
            self._clipboard_set(text)
            self._status_text = "📋 已複製最新一句的譯文：到聊天視窗貼上就能傳給對方"
        else:
            self._status_text = "📋 還沒有可以複製的譯文（雙向對話時複製的是「我」說的話的譯文）"
        self.state_changed.emit()

    @Slot()
    def togglePeerWindow(self) -> None:
        """📺 按鈕／快捷鍵／系統匣：開關字幕分享視窗。不搶焦點（用快捷鍵開的時候不打斷正在打字的視窗）。"""
        if self._disposed:
            return
        win = self._peer_win
        if win is not None and self._peer_open:
            win.close()  # closeEvent → _on_peer_window_closed
            return
        if win is None:
            c = self._cfg
            geo = (c.peer_win_x, c.peer_win_y, c.peer_win_w, c.peer_win_h) if c.peer_win_w > 0 and c.peer_win_h > 0 else None
            win = peer_view.PeerWindow(c.peer_win_lines, geo)
            win.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            win.closed.connect(self._on_peer_window_closed)
            self._peer_win = win
        win.set_lines(self._cfg.peer_win_lines)
        self._peer_refresh()
        self._peer_open = True
        win.show()
        win.raise_()
        self._status_text = "📺 字幕分享視窗已開啟：在 Teams 分享「Live Subtitles」這個視窗，對方就看得到譯文"
        self.state_changed.emit()

    def _on_peer_window_closed(self) -> None:
        if self._disposed:
            return
        self._peer_open = False
        if self._peer_win is not None:
            self._peer_remember_geometry(self._peer_win)
        self._status_text = "📺 字幕分享視窗已關閉"
        self.state_changed.emit()

    def _close_peer_window(self) -> None:
        """結束程式：記下位置、關掉視窗。"""
        win, self._peer_win = self._peer_win, None
        self._peer_open = False
        if win is None:
            return
        try:
            self._peer_remember_geometry(win)
            win.closed.disconnect(self._on_peer_window_closed)
            win.close()
            win.deleteLater()
        except Exception:
            pass

    @Property(bool, notify=prefsChanged)
    def peerToolsVisible(self) -> bool:  # v3.39：拆成各模式兩個勾選（QML 改用 ntb／ctb 的 peer_copy、peer_window）
        c = self._cfg
        return bool(c.sub_tb_show_peer_copy or c.sub_tb_show_peer_window) if c.subtitle_mode else bool(c.tb_show_peer_copy or c.tb_show_peer_window)

    @Property(bool, notify=state_changed)
    def peerWindowOpen(self) -> bool:
        return bool(self._peer_open)

    @Slot()
    def toggleTwoWay(self) -> None:
        """切換雙向對話（對方＋我）；關閉時回到切換前的音訊來源。"""
        # v3.21：切換前的模式存在設定裡（以前只在記憶體，重開 App 後關掉雙向會回到系統音訊而不是原本的模式）
        if self._cfg.audio_mode == "two_way":
            prev = self._cfg.pre_two_way_mode
            target = prev if prev not in ("", "two_way") else "system_loopback"
        else:
            self._cfg.pre_two_way_mode = self._cfg.audio_mode
            target = "two_way"
        self.setQuickAudioMode(target)
        self._status_text = "🔁 已切換為雙向對話（對方＋我）" if target == "two_way" else "已關閉雙向對話"
        self.state_changed.emit()

    def _on_audio_mode_switched(self, old_mode: str, new_mode: str) -> None:
        """切入雙向對話時開啟講者標籤（「對方／我」），一般與電影模式都顯示；離開雙向時還原切入前的設定。
        v3.11：以前離開雙向不還原，字幕模式（預設不顯示名字）從此一直顯示講者名。"""
        if new_mode == "two_way" and old_mode != "two_way":
            if not self._cfg.pre_two_way_names:
                self._cfg.pre_two_way_names = [bool(self._cfg.show_speaker_name), bool(self._cfg.subtitle_show_speaker_name)]
            self._cfg.show_speaker_name = True
            self._cfg.subtitle_show_speaker_name = True
        elif old_mode == "two_way" and new_mode != "two_way":
            self._cfg.restore_names_after_two_way()

    # ---- v3.52 按住說話 ----
    def _ptt_active(self) -> bool:
        return bool(getattr(self._cfg, "ptt_enabled", False)) and two_way.is_two_way(self._cfg)

    def _ptt_press(self) -> None:
        """快捷鍵按下（WM_HOTKEY）。沒開或不是雙向對話 → 說明怎麼用；否則開始收我的聲音，等放開。"""
        if self._disposed or self._ptt.held:
            return
        if not getattr(self._cfg, "ptt_enabled", False):
            self._status_text = "🎙 按住說話還沒開：到 ⚙ 設定 →「音訊、辨識與語者」打開"
            self.state_changed.emit()
            return
        if not two_way.is_two_way(self._cfg):
            self._status_text = "🎙 按住說話只在雙向對話（對方＋我）時有用：先切到雙向對話"
            self.state_changed.emit()
            return
        p = hk.parse(hk.merged(self._cfg.hotkeys).get("push_to_talk", ""))
        if p is None:
            return
        vk = p[1]
        self._ptt.press(vk)
        try:
            self._ptt_hwnd = int(self._window.winId()) if self._window is not None else 0
        except RuntimeError:
            self._ptt_hwnd = 0
        self._ptt_listening = bool(self._ptt_hwnd) and push_to_talk.listen_keyboard(self._ptt_hwnd, True)
        self._ptt_timer.start(int(push_to_talk.MAX_HOLD_S * 1000))
        self.ptt_changed.emit(True)
        self._ptt_prev_status = self._status_text
        self._status_text = "🎙 按住說話中…放開就念給對方"
        self.state_changed.emit()
        _log.info("Push-to-talk pressed (raw input %s)", "on" if self._ptt_listening else "unavailable")
        if not self._ptt_listening or not push_to_talk.KEY_IS_DOWN(vk):
            self._ptt_release(auto=not self._ptt_listening)  # 已經放開（很短的一按）或收不到放開：不讓麥克風一直開著

    def _on_raw_key(self, vk: int, is_up: bool) -> None:
        if self._ptt.matches_release(vk, is_up):
            self._ptt_release()

    def _ptt_release(self, auto: bool = False) -> None:
        held_s = self._ptt.release(auto=auto)
        if held_s is None:
            return
        self._ptt_timer.stop()
        if self._ptt_listening and self._ptt_hwnd:
            try:
                push_to_talk.listen_keyboard(self._ptt_hwnd, False)
            except Exception:  # noqa: BLE001
                pass
        self._ptt_listening = False
        self.ptt_changed.emit(False)
        if not self._disposed:
            self._status_text = self._ptt_prev_status if not auto else "🎙 按住說話：超過 60 秒或收不到放開，已自動放開"
            self.state_changed.emit()
        _log.info("Push-to-talk released after %.1f s%s", held_s, " (auto)" if auto else "")

    def cleanup(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        self._ptt_release(auto=True)
        if getattr(self, "_topmost_guard", None) is not None:
            self._topmost_guard.stop()
        self.cancelCrosshairPick()
        for tmr in (self._geom_timer, self._opacity_save_timer, self._abort_alert_timer, self._crosshair_poll):
            try:
                tmr.stop()
            except Exception:
                pass
        self._flush_geometry()
        try:
            self._vocab.save()  # v3.48
            learning.shared().recover()  # v3.74（#102）
        except Exception:  # noqa: BLE001
            pass
        if self._vocab_voice is not None:
            sp, self._vocab_voice = self._vocab_voice, None
            try:
                sp.stop()
            except Exception:  # noqa: BLE001
                pass
        self._flush_opacity()
        if self._region_ocr is not None:
            try:
                self._region_ocr.close()  # v3.50
            except Exception:  # noqa: BLE001
                pass
        for dlg in (self._speaker_mgr_dlg, self._offline_packs_dlg, self._drawer, self._crosshair_hud, self._region_dlg):
            if dlg is not None:
                try:
                    dlg.close()
                except Exception:
                    pass
        if self._hotkey_filter is not None and self._app is not None:
            try:
                self._app.removeNativeEventFilter(self._hotkey_filter)
            except Exception:
                pass
            self._hotkey_filter = None
        if self._window is not None:
            try:
                self._unregister_hotkeys()
                self._window.hide()
            except Exception:
                pass
            self._window = None
        self._close_peer_window()
        self._stop_voice_out()
        if self._mic_watch is not None:
            self._mic_watch.stop()
            self._mic_watch = None
        if getattr(self, "_keep_awake", None) is not None:
            self._keep_awake.close()  # v3.71：結束程式一定放掉電源要求
        if self._update_dlg is not None:
            self._update_dlg.shutdown()  # 下載到一半的留著，下次接著下載
            self._update_dlg = None
        if self._video_queue is not None:
            self._video_queue.close()  # 做到一半的影片取消（下次重新做；不留半個 .srt）
            self._video_queue = None
        if self._deck_queue is not None:
            self._deck_queue.close()  # 做到一半的中英對照取消（不留半個檔）
            self._deck_queue = None
        if self._tray is not None:
            self._tray.hide()

    def _resolve_mode_geometry(self, is_subtitle_mode: bool) -> tuple[int, int, int, int]:
        if is_subtitle_mode:
            w = max(340, int(self._cfg.subtitle_w))
            h = max(64, int(self._cfg.subtitle_h))
            if self._cfg.subtitle_x != -1 or self._cfg.subtitle_y != -1:
                return _clamp_window_to_screens(
                    self._cfg.subtitle_x, self._cfg.subtitle_y, w, h, min_w=340, min_h=64,
                    prefer_screen=self._cfg.subtitle_screen,
                )
            ref_pt = QPoint(self._cfg.window_x + self._cfg.window_w // 2, self._cfg.window_y + self._cfg.window_h // 2)
            if getattr(self, "_window", None) is not None and self._window.width() > 0:
                ref_pt = QPoint(
                    self._window.x() + self._window.width() // 2,
                    self._window.y() + self._window.height() // 2,
                )
            scr = QGuiApplication.screenAt(ref_pt) or QGuiApplication.primaryScreen()
            if scr is not None:
                g = scr.availableGeometry()
                use_w = min(w, max(340, g.width() - 60))
                use_h = min(h, max(64, g.height() - 60))
                nx = g.x() + max(16, (g.width() - use_w) // 2)
                ny = g.y() + max(16, int((g.height() - use_h) * 0.86))
                return _clamp_window_to_screens(nx, ny, use_w, use_h, min_w=340, min_h=64)
            return 240, 820, w, h
        return _clamp_window_to_screens(
            self._cfg.window_x, self._cfg.window_y, self._cfg.window_w, self._cfg.window_h, min_w=520, min_h=220,
            prefer_screen=self._cfg.window_screen,
        )

    def _apply_window_mode_geometry(self) -> None:
        if self._window is None:
            return
        mode = bool(self._cfg.subtitle_mode)
        # v3.71.1：先記下要不要最大化 —— showNormal() 會讓 QML 的 onVisibilityChanged 立刻把 window_maximized 改成 False，
        # 螢幕重新對齊時（視窗本來就最大化）會變成還原大小
        want_max = (not mode) and bool(self._cfg.window_maximized)
        if self._window.visibility() == QQuickWindow.Visibility.Maximized:
            self._window.showNormal()
        self._window.setMinimumWidth(340 if mode else 520)
        self._window.setMinimumHeight(64 if mode else 220)
        nx, ny, nw, nh = self._resolve_mode_geometry(mode)
        self._window.setGeometry(nx, ny, nw, nh)
        if want_max:
            self._window.showMaximized()
        QTimer.singleShot(25, self._reapply_win32_styles)

    # ---- v3.71.1 (#83) 螢幕拔插／喚醒／縮放改變 ----
    def _on_screen_added(self, _screen) -> None:
        self._on_display_event("screen_added")

    def _on_screen_removed(self, _screen) -> None:
        self._on_display_event("screen_removed")

    def _on_primary_screen_changed(self, _screen) -> None:
        self._on_display_event("primary_changed")

    def _on_window_screen_changed(self, _screen) -> None:
        self._on_display_event("window_screen")

    def _on_display_event(self, kind: str) -> None:
        """螢幕事件：記下種類，等 SETTLE_MS 內沒有下一個再處理（拔插、喚醒會連續來好幾個）。不輪詢（U11）。"""
        if self._disposed or self._in_resync:  # 自己重新套用時 Qt 同步發出的 screenChanged 不算新事件
            return
        if kind not in self._screen_reasons and len(self._screen_reasons) < 8:
            self._screen_reasons.append(kind)
        self._screen_timer.start()

    def _screen_state(self) -> tuple[str, float, str, float]:
        """(Qt 以為的螢幕, Qt 的縮放比例, Windows 說的螢幕, Windows 的縮放比例)。"""
        win = self._window
        _, qt_dpr = self._window_screen_info()
        try:  # Qt 的螢幕名稱是型號，換成 Windows 裝置名再比
            qt_name = self._screen_device(win.screen()) if win.screen() is not None else ""
        except RuntimeError:
            qt_name = ""
        try:
            native_name, native_dpr = self._native_screen(int(win.winId()))
        except Exception:  # noqa: BLE001
            native_name, native_dpr = "", 0.0
        return qt_name, qt_dpr, native_name, float(native_dpr or 0.0)

    def _resync_screen(self) -> None:
        """螢幕排列改變後：讓 Qt 知道視窗真的在哪台螢幕，再走切模式同一條路重新套用位置大小與視窗樣式。
        以前只有切模式會這樣做，所以螢幕關閉／喚醒後整個放大（Qt 留著 1.75 倍畫在 100% 的螢幕上），切一次模式才好。"""
        if self._disposed or self._window is None:
            return
        reasons = ",".join(self._screen_reasons) or "?"
        self._screen_reasons = []
        win = self._window
        try:
            if not win.isVisible() or win.visibility() == QWindow.Visibility.Minimized:
                self._screen_dirty = True  # 藏著時移動視窗沒有意義，等它再出現（_on_window_visibility）
                _log.info("Screen change (%s) while the window is hidden; applied when it is shown", reasons)
                return
            qt_name, qt_dpr, native_name, native_dpr = self._screen_state()
        except RuntimeError:
            return
        self._screen_dirty = False
        self._in_resync = True
        try:
            bad = self._resync_apply(win, qt_name, native_name, qt_dpr, native_dpr)
        finally:
            self._in_resync = False
        self.screen_resyncs += 1
        a_name, a_dpr, n_name, n_dpr = self._screen_state()
        still = screen_sync.needs_resync(a_name, a_dpr, n_name, n_dpr)
        # 只記螢幕裝置名與縮放比例（U15：沒有標題、沒有內容）
        _log.log(
            30 if still else 20,
            "Screen change (%s): window on %s dpr %.2f, Windows says %s dpr %.2f%s -> now %s dpr %.2f%s",
            reasons, qt_name or "?", qt_dpr, native_name or "?", native_dpr, " (mismatch)" if bad else "",
            a_name or "?", a_dpr, " (STILL DIFFERENT)" if still else "",
        )

    def _resync_apply(self, win, qt_name: str, native_name: str, qt_dpr: float, native_dpr: float) -> bool:
        bad = screen_sync.needs_resync(qt_name, qt_dpr, native_name, native_dpr)
        if bad and native_name:
            target = next((s for s in QGuiApplication.screens() if self._screen_device(s) == native_name), None)
            cur = win.screen()
            if target is not None and (cur is None or self._screen_device(cur) != native_name):
                win.setScreen(target)
        self._flush_geometry()  # 先把最後的位置記好（是使用者最後看到的位置），再照它重新套用
        self._apply_window_mode_geometry()
        self._reapply_win32_styles()
        self._verify_native_style("screen change")  # v3.72：螢幕重排後讀回樣式（#86 可能跟同一次重排有關）
        return bad

    def _refresh_dialogs_theme(self) -> None:
        _, _, _, _, ui_px = self._cfg.effective_fonts()
        skin = self._cfg.theme_skin
        self._drawer.apply_ui_font(ui_px, skin_id=skin)
        if self._speaker_mgr_dlg is not None:
            self._speaker_mgr_dlg.apply_theme(skin, ui_px)
        if self._offline_packs_dlg is not None:
            self._offline_packs_dlg.apply_theme(skin, ui_px)
            self._offline_packs_dlg.refresh_rows()
        if self._crosshair_hud is not None:
            self._crosshair_hud.apply_theme(skin)

    def _active_max_lines(self) -> int:
        if self._cfg.subtitle_mode:
            return max(1, min(3, int(self._cfg.subtitle_max_visible_lines)))
        return max(1, int(self._cfg.max_visible_lines))

    def _sync_tray_actions(self) -> None:
        if self._act_topmost is not None:
            self._act_topmost.setChecked(bool(self._cfg.always_on_top))
        if self._act_subtitle_mode is not None:
            self._act_subtitle_mode.setChecked(bool(self._cfg.subtitle_mode))
        if self._act_sub_toolbar is not None:
            self._act_sub_toolbar.setChecked(bool(self._cfg.subtitle_toolbar_visible))
        for sid, act in self._skin_actions.items():
            act.setChecked(sid == self._cfg.theme_skin)
        if self._act_start is None:
            return
        can_toggle = (not self._is_busy) and (self._is_running or self._is_ready)
        self._act_start.setEnabled(can_toggle)
        if self._is_running:
            self._act_start.setText("⏸ 暫停翻譯")
        elif self._is_ready:
            self._act_start.setText("▶ 開始翻譯")
        else:
            self._act_start.setText(f"⏳ 模型準備中 ({int(round(self._prepare_progress * 100))}%)")

    def _setup_tray(self) -> None:
        self._tray = QSystemTrayIcon(create_tray_icon(), self)
        menu = QMenu()
        act_show = QAction("顯示 / 隱藏字幕視窗", self)
        self._act_subtitle_mode = QAction("🎬 電影模式（獨立字幕條）", self)
        self._act_subtitle_mode.setCheckable(True)
        self._act_sub_toolbar = QAction("🧰 顯示電影字幕工具列", self)
        self._act_sub_toolbar.setCheckable(True)
        self._act_topmost = QAction("📌 鎖定最上層顯示", self)
        self._act_topmost.setCheckable(True)
        act_unlock = QAction("切換滑鼠穿透", self)
        self._act_abort = QAction("⛔ 強制中斷翻譯", self)
        act_two_way = QAction("🔁 雙向對話（對方＋我）", self)
        self._act_start = QAction("⏳ 模型準備中…", self)
        act_packs = QAction("📦 管理離線語言包", self)
        act_diag = QAction("診斷與 Log 解析", self)
        act_report = QAction("🐞 回報問題 / 建議", self)
        act_term = QAction("📘 加入專有名詞", self)
        act_assistant = QAction("🤖 會議助理（重點與待辦）", self)
        act_peer_copy = QAction("📋 複製最新一句的譯文（給對方）", self)
        act_peer_copy.setObjectName("trayPeerCopy")
        act_peer_win = QAction("📺 字幕分享視窗（給對方看）", self)
        act_peer_win.setObjectName("trayPeerWindow")
        act_recap = QAction("🗒 剛剛講了什麼（最近 5 分鐘重點）", self)
        act_recap.setObjectName("trayRecap")
        act_reply = QAction("💬 快速回話（打中文翻成對方的語言）", self)
        act_reply.setObjectName("trayQuickReply")
        act_suggest = QAction("💡 建議回答（被問到時列出幾句可以回的話）", self)
        act_suggest.setObjectName("traySuggestReply")
        act_vocab = QAction("📓 生詞本（會議中較難的英文字）", self)
        act_region = QAction("🔍 框選翻譯（框住螢幕任一塊）", self)
        act_vocab.setObjectName("trayVocab")
        act_region.setObjectName("trayRegion")
        act_video = QAction("🎬 影片檔雙語字幕（整部翻好存成 .srt）", self)
        act_video.setObjectName("trayVideoSubs")
        act_center = QAction("🗂 逐字稿中心", self)
        act_prep = QAction("📋 會前備詞（從議程、簡報、邀請找專有名詞）", self)
        act_prep.setObjectName("trayTermPrep")
        act_move = QAction("🚚 搬到新電腦（設定、詞彙、糾正記憶、生詞本）", self)
        act_move.setObjectName("trayMove")
        act_trial = QAction("📤 存回報包（給開發者找問題用）", self)
        act_trial.setObjectName("trayTrialBundle")
        act_update = QAction("🔄 檢查更新", self)
        act_wizard = QAction("🧭 首次設定精靈", self)
        act_quit = QAction("結束程式", self)

        act_show.triggered.connect(self._toggle_visibility)
        self._act_subtitle_mode.triggered.connect(self.toggleSubtitleMode)
        self._act_sub_toolbar.triggered.connect(self.toggleSubtitleToolbarVisible)
        self._act_topmost.triggered.connect(self.toggleAlwaysOnTop)
        act_unlock.triggered.connect(self.toggleClickThrough)
        self._act_abort.triggered.connect(self.abortNow)
        self._act_start.triggered.connect(self.toggleRunning)
        act_packs.triggered.connect(self.openOfflinePacks)
        act_diag.triggered.connect(self.openDiagnostics)
        act_report.triggered.connect(self.openReport)
        act_term.triggered.connect(self.openQuickTerm)
        act_assistant.triggered.connect(self.openAssistant)
        act_center.triggered.connect(self.openTranscriptCenter)
        act_prep.triggered.connect(self.openTermPrep)
        act_move.triggered.connect(self.openMoveDialog)
        act_trial.triggered.connect(self.saveTrialBundle)
        act_two_way.triggered.connect(self.toggleTwoWay)
        act_peer_copy.triggered.connect(self.copyLatestForPeer)
        act_peer_win.triggered.connect(self.togglePeerWindow)
        act_recap.triggered.connect(self.openRecap)
        act_reply.triggered.connect(self.openQuickReply)
        act_suggest.triggered.connect(self.openSuggestReply)
        act_video.triggered.connect(self.openVideoSubs)
        act_vocab.triggered.connect(self.openVocabBook)
        act_region.triggered.connect(self.startRegionTranslate)
        self._tray_hk_actions = {
            "toggle_visible": (act_show, "顯示 / 隱藏字幕視窗"),
            "clickthrough": (act_unlock, "切換滑鼠穿透"),
            "abort": (self._act_abort, "⛔ 強制中斷翻譯"),
            "quick_term": (act_term, "📘 加入專有名詞"),
            "two_way": (act_two_way, "🔁 雙向對話（對方＋我）"),
            "copy_last": (act_peer_copy, "📋 複製最新一句的譯文（給對方）"),
            "peer_window": (act_peer_win, "📺 字幕分享視窗（給對方看）"),
            "recap": (act_recap, "🗒 剛剛講了什麼（最近 5 分鐘重點）"),
            "quick_reply": (act_reply, "💬 快速回話（打中文翻成對方的語言）"),
            "suggest_reply": (act_suggest, "💡 建議回答（被問到時列出幾句可以回的話）"),
            "vocab_book": (act_vocab, "📓 生詞本（會議中較難的英文字）"),
            "region_translate": (act_region, "🔍 框選翻譯（框住螢幕任一塊）"),
        }
        act_update.triggered.connect(self.checkForUpdatesManual)
        act_wizard.triggered.connect(lambda: self.openFirstRunWizard(False))
        act_quit.triggered.connect(QApplication.quit)

        menu.addAction(act_show)
        menu.addAction(self._act_subtitle_mode)
        menu.addAction(self._act_sub_toolbar)
        menu.addAction(self._act_topmost)
        skin_menu = menu.addMenu("🎨 切換介面皮膚")
        self._skin_actions = {}
        for sid, sp in SKIN_PRESETS.items():
            sact = QAction(str(sp["label"]), self)
            sact.setCheckable(True)
            sact.triggered.connect(lambda _chk=False, target_id=sid: self.setQuickThemeSkin(target_id))
            skin_menu.addAction(sact)
            self._skin_actions[sid] = sact
        menu.addAction(act_unlock)
        menu.addAction(act_two_way)
        menu.addAction(act_peer_copy)
        menu.addAction(act_peer_win)
        menu.addAction(act_recap)
        menu.addAction(act_reply)
        menu.addAction(act_suggest)
        menu.addAction(act_vocab)
        menu.addAction(act_region)
        menu.addAction(act_video)
        menu.addAction(self._act_abort)
        menu.addAction(self._act_start)
        menu.addAction(act_packs)
        menu.addAction(act_diag)
        menu.addAction(act_term)
        menu.addAction(act_prep)
        menu.addAction(act_move)
        menu.addAction(act_assistant)
        menu.addAction(act_center)
        menu.addAction(act_report)
        menu.addAction(act_trial)
        menu.addAction(act_update)
        menu.addAction(act_wizard)
        menu.addSeparator()
        menu.addAction(act_quit)

        self._tray.setContextMenu(menu)
        self._tray.setToolTip(i18n.t(f"譯活 EvoInterpreter v{APP_VERSION}"))
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.messageClicked.connect(self._on_tray_message_clicked)
        self._sync_tray_actions()
        self._sync_tray_hotkey_texts()
        self._tray.show()

    def _toggle_visibility(self) -> None:
        if self._window is None:
            return
        # v3.24：縮小到工作列時 isVisible() 也是真，以前按系統匣／快捷鍵會把它整個藏起來，要再按一次才出現
        if self._window.isVisible() and self._window.visibility() != QWindow.Visibility.Minimized:
            self._hidden_was_maximized = bool(self._window.visibility() == QWindow.Visibility.Maximized)
            self._flush_geometry()
            self._window.hide()
        else:
            if getattr(self, "_hidden_was_maximized", False):
                self._window.showMaximized()
            else:
                self._window.showNormal()
            self._window.raise_()
            self._window.requestActivate()
            self._reapply_win32_styles()

    def show_from_second_start(self) -> bool:
        """v4.0.3（#111）：使用者又按了一次捷徑 → 把視窗叫出來（已經看得到就帶到最前面，絕不藏起來）。"""
        if self._disposed or self._window is None:
            return False
        if self._window.isVisible() and self._window.visibility() != QWindow.Visibility.Minimized:
            self._window.raise_()
            self._window.requestActivate()
        else:
            self._toggle_visibility()
        return True

    def notify_tray(self, title: str, message: str, delay_ms: int = 0) -> None:
        """以系統匣氣泡通知（不會被狀態列的暖機進度覆蓋）。"""

        if os.environ.get("TLT_QUIET_NOTIFY") == "1":
            return  # v3.20：安裝後自我檢查、自動測試不跳右下角通知（以前每跑一次就跳「快捷鍵無法使用」）

        def _show() -> None:
            if self._tray is not None and not self._disposed:
                self._tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 8000)

        QTimer.singleShot(max(0, int(delay_ms)), _show)

    @Slot(str)
    def notify_asr_gpu_fallback(self, backend: str) -> None:
        """v3.16：顯示卡不能用、語音辨識改用 CPU。狀態列每次都說；系統匣只通知一次（同一次執行）。"""
        if self._disposed:
            return
        msg = ("⚠ 顯示卡暫時不能用（可能是顯示卡記憶體被其他程式占滿，例如 LM Studio），語音辨識先用 CPU，會比較慢。"
               "關掉占用顯示卡的程式後，停止再開始翻譯就會改回顯示卡。")
        self._status_text = msg
        self.state_changed.emit()
        if not getattr(self, "_gpu_fallback_notified", False):
            self._gpu_fallback_notified = True
            self.notify_tray(i18n.t("語音辨識改用 CPU"), i18n.t(msg))

    @Slot(str)
    def notify_audio_outage(self, message: str) -> None:
        """v3.9.0 A4：音訊超過 30 秒接不回時由 pipeline 觸發（只通知一次；接回只在狀態列顯示，不跳通知）。"""
        self.notify_tray(i18n.t("音訊中斷"), i18n.t(message))

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.DoubleClick, QSystemTrayIcon.ActivationReason.Trigger):
            self._toggle_visibility()

    # --- Properties exposed to QML ---
    @Property(str, constant=True)
    def appVersion(self) -> str:
        return APP_VERSION

    @Property(int, constant=True)
    def initialX(self) -> int:
        return self._initial_x

    @Property(int, constant=True)
    def initialY(self) -> int:
        return self._initial_y

    @Property(int, constant=True)
    def initialW(self) -> int:
        return self._initial_w

    @Property(int, constant=True)
    def initialH(self) -> int:
        return self._initial_h

    @Property(bool, constant=True)
    def initialMaximized(self) -> bool:
        return False if self._cfg.subtitle_mode else bool(self._cfg.window_maximized)

    @Property(str, notify=prefsChanged)
    def themeSkin(self) -> str:
        return self._cfg.theme_skin

    @Property("QVariantMap", notify=prefsChanged)
    def skinPalette(self) -> dict:
        return get_skin_palette(self._cfg.theme_skin)

    @Property("QVariantList", notify=uiLangChanged)
    def availableSkins(self) -> list:
        return [
            {
                "id": k,
                "label": i18n.t(v["label"]),
                "short_label": i18n.t(v["short_label"]),
                "accent": v["accent"],
                "bg_base": v["bg_base"],
                "bg_header": v["bg_header"],
                "text_primary": v["text_primary"],
                "is_light": v["is_light"],
            }
            for k, v in SKIN_PRESETS.items()
        ]

    @Property(bool, notify=prefsChanged)
    def subtitleMode(self) -> bool:
        return bool(self._cfg.subtitle_mode)

    @Property(bool, notify=state_changed)
    def isRunning(self) -> bool:
        return self._is_running

    @Property(bool, notify=state_changed)
    def isReady(self) -> bool:
        return self._is_ready

    @Property(bool, notify=state_changed)
    def isBusy(self) -> bool:
        return self._is_busy

    @Property(float, notify=state_changed)
    def prepareProgress(self) -> float:
        return self._prepare_progress

    @Property(str, notify=state_changed)
    def prepareStepText(self) -> str:
        return i18n.t(self._prepare_step_text)

    @Property(int, notify=state_changed)
    def prepareStage(self) -> int:
        return self._prepare_stage

    @Property(bool, notify=state_changed)
    def isClickThrough(self) -> bool:
        return self._is_click_through

    @Property(str, notify=state_changed)
    def statusText(self) -> str:
        return i18n.t(self._status_text)

    @Property(float, notify=audio_level_changed)
    def audioLevel(self) -> float:
        return self._audio_level

    @Property(str, notify=state_changed)
    def detectedLangLabel(self) -> str:
        dst_short = TARGET_SHORT_LABELS.get(self._cfg.target_language, self._cfg.target_language)
        if self._cfg.audio_mode == "two_way":
            # v3.21：雙向對話兩個方向都顯示（對方 → 我的語言；我 → 對方的語言，開了念給對方聽加 🔊）
            rev = two_way.reverse_translation_config(self._cfg)
            me_src = i18n.short_label(TARGET_SHORT_LABELS.get(rev.source_language, rev.source_language.upper()))
            me_dst = i18n.short_label(TARGET_SHORT_LABELS.get(rev.target_language, rev.target_language.upper()))
            speak = "🔊" if self._cfg.voice_out_enabled else ""
            return (f"{i18n.t('對方')} {self._detected_lang} → {i18n.short_label(dst_short)} ｜ "
                    f"{i18n.t('我')} {me_src} → {me_dst}{speak}")
        return f"{self._detected_lang} → {i18n.short_label(dst_short)}"

    @Property(str, notify=state_changed)
    def backendInfo(self) -> str:
        return i18n.t(self._backend_info)

    @Property(str, notify=prefsChanged)
    def audioMode(self) -> str:
        return self._cfg.audio_mode

    @Property(str, notify=prefsChanged)
    def sourceLanguage(self) -> str:
        return self._cfg.source_language

    @Property(str, notify=prefsChanged)
    def targetLanguage(self) -> str:
        return self._cfg.target_language

    @Property(str, notify=prefsChanged)
    def onlineService(self) -> str:
        return self._cfg.online_service

    @Property(float, notify=prefsChanged)
    def overlayOpacity(self) -> float:
        val = self._cfg.subtitle_overlay_opacity if self._cfg.subtitle_mode else self._cfg.overlay_opacity
        return max(0.0, min(1.0, float(val)))

    @Property(int, notify=prefsChanged)
    def overlayOpacityPct(self) -> int:
        return int(round(self.overlayOpacity * 100))

    @Property(int, notify=prefsChanged)
    def effFontToolbar(self) -> int:
        return self._cfg.effective_fonts()[0]

    @Property(int, notify=prefsChanged)
    def effFontOrig(self) -> int:
        if self._cfg.subtitle_mode and int(self._cfg.subtitle_font_px) > 0:
            return max(9, round(int(self._cfg.subtitle_font_px) * 0.62))
        if not self._cfg.subtitle_mode and self._normal_font_px() > 0:
            return max(9, round(self._normal_font_px() * 0.62))
        return self._cfg.effective_fonts()[1]

    @Property(int, notify=prefsChanged)
    def effFontZh(self) -> int:
        if self._cfg.subtitle_mode and int(self._cfg.subtitle_font_px) > 0:
            return max(12, min(64, int(self._cfg.subtitle_font_px)))
        if not self._cfg.subtitle_mode and self._normal_font_px() > 0:
            return self._normal_font_px()
        return self._cfg.effective_fonts()[2]

    def _normal_font_px(self) -> int:
        """v3.26：一般模式工具列「字級」手動指定的中文字級（0 = 沒指定，照設定的字體大小）。"""
        px = int(getattr(self._cfg, "normal_font_px", 0) or 0)
        return max(12, min(64, px)) if px > 0 else 0

    @Property(int, notify=prefsChanged)
    def normalFontPx(self) -> int:
        return self._normal_font_px() or self._cfg.effective_fonts()[2]

    @Property("QVariantMap", notify=prefsChanged)
    def normalToolbarPrefs(self) -> dict:
        """v3.26：一般模式工具列的字幕顯示快速調整（跟電影模式那幾個是同樣的功能，各自勾選）。"""
        c = self._cfg
        return {k: bool(getattr(c, f"tb_show_{k}", False)) for k in NORMAL_TB_KEYS}

    @Property(int, notify=prefsChanged)
    def subtitleFontPx(self) -> int:
        px = int(self._cfg.subtitle_font_px)
        return max(12, min(64, px)) if px > 0 else self._cfg.effective_fonts()[2]

    @Property(str, notify=prefsChanged)
    def subtitleFontFamily(self) -> str:
        return self._cfg.subtitle_font_family or DEFAULT_SUBTITLE_FONT

    @Property("QVariantList", notify=prefsChanged)
    def fontFamilyItems(self) -> list:
        fams = list(_subtitle_font_families())
        cur = self._cfg.subtitle_font_family or DEFAULT_SUBTITLE_FONT
        if cur not in fams:
            fams.insert(0, cur)
        return [{"text": f, "value": f} for f in fams]

    @Property(int, notify=prefsChanged)
    def vadSilenceMs(self) -> int:
        return int(self._cfg.vad_silence_ms)

    @Property(float, notify=prefsChanged)
    def interimIntervalS(self) -> float:
        return float(self._cfg.interim_interval_s)

    @Property(int, notify=prefsChanged)
    def effFontStatus(self) -> int:
        return self._cfg.effective_fonts()[3]

    @Property(bool, notify=prefsChanged)
    def showOriginal(self) -> bool:
        return self._cfg.show_original

    @Property(bool, notify=prefsChanged)
    def sourceReadingGuide(self) -> bool:
        return bool(getattr(self._cfg, "source_reading_guide", False))

    @Property(bool, notify=prefsChanged)
    def fontAutoFit(self) -> bool:
        if self._cfg.subtitle_mode:
            return bool(self._cfg.subtitle_font_auto_fit)
        return bool(self._cfg.font_auto_fit)

    @Property(str, notify=prefsChanged)
    def fontAutoFitMode(self) -> str:
        return self._cfg.font_auto_fit_mode

    @Property(int, notify=prefsChanged)
    def maxVisibleLines(self) -> int:
        return self._active_max_lines()

    @Property(bool, notify=prefsChanged)
    def subtitleToolbarVisible(self) -> bool:
        return bool(self._cfg.subtitle_toolbar_visible)

    @Property("QVariantMap", notify=prefsChanged)
    def cinemaToolbarPrefs(self) -> dict:
        c = self._cfg
        return {
            "visible": bool(c.subtitle_toolbar_visible),
            "lines": bool(c.sub_tb_show_lines),
            "original": bool(c.sub_tb_show_original),
            "opacity": bool(c.sub_tb_show_opacity),
            "autofit": bool(c.sub_tb_show_autofit),
            "speaker_toggle": bool(c.sub_tb_show_speaker_toggle),
            "topmost": bool(c.sub_tb_show_topmost),
            "clickthrough": bool(c.sub_tb_show_clickthrough),
            "skin_picker": bool(c.sub_tb_show_skin_picker),
            "status": bool(c.sub_tb_show_status),
            "level": bool(c.sub_tb_show_level),
            "lang_badge": bool(c.sub_tb_show_lang_badge),
            "audio_source": bool(c.sub_tb_show_audio_source),
            "window_picker": bool(c.sub_tb_show_window_picker),
            "langs": bool(c.sub_tb_show_langs),
            "trans_engine": bool(c.sub_tb_show_trans_engine),
            "online_service": bool(c.sub_tb_show_online_service),
            "offline_packs": bool(c.sub_tb_show_offline_packs),
            "speakers": bool(c.sub_tb_show_speakers),
            "history": bool(c.sub_tb_show_history),
            "pause": bool(c.sub_tb_show_pause),
            "interim": bool(c.sub_tb_show_interim),
            "font_size": bool(c.sub_tb_show_font_size),
            "font_family": bool(c.sub_tb_show_font_family),
            "swap": bool(c.sub_tb_show_swap),
            "auto_clear": bool(getattr(c, "sub_tb_show_auto_clear", False)),
            "guide": bool(getattr(c, "sub_tb_show_guide", False)),
            "dictionary": bool(getattr(c, "sub_tb_show_dictionary", True)),
            "lock": bool(getattr(c, "sub_tb_show_lock", True)),
            "peer_copy": bool(getattr(c, "sub_tb_show_peer_copy", False)),
            "peer_window": bool(getattr(c, "sub_tb_show_peer_window", False)),
            "recap": bool(getattr(c, "sub_tb_show_recap", False)),
            "quick_reply": bool(getattr(c, "sub_tb_show_quick_reply", False)),
            "region": bool(getattr(c, "sub_tb_show_region", False)),
        }

    # ---- v3.39 工具列排列----
    @Property("QVariantList", constant=True)
    def normalTbRemovable(self) -> list:
        return list(removable_keys(False))

    @Property("QVariantList", constant=True)
    def cinemaTbRemovable(self) -> list:
        return list(removable_keys(True))

    @Property("QVariantList", notify=prefsChanged)
    def normalToolbarOrder(self) -> list:
        return list(self._cfg.tb_order or [])

    @Property("QVariantList", notify=prefsChanged)
    def cinemaToolbarOrder(self) -> list:
        return list(self._cfg.sub_tb_order or [])

    @Slot(bool, "QVariantList")
    def setToolbarOrder(self, cinema: bool, keys) -> None:
        """解鎖後拖曳放開：記住這個模式工具列全部框框的順序（框框代號）。"""
        seq = list(dict.fromkeys(str(k)[:40] for k in (keys or []) if isinstance(k, str) and k.strip()))[:80]
        attr = "sub_tb_order" if cinema else "tb_order"
        if seq == list(getattr(self._cfg, attr) or []):
            return
        setattr(self._cfg, attr, seq)
        self._cfg.save()
        _log.info("Toolbar order changed (%s, %d boxes)", "cinema" if cinema else "normal", len(seq))
        self.prefsChanged.emit()

    # QQuickItem::stackBefore/stackAfter 不是 QML 可呼叫的函式；工具列排列（同一個 Flow 裡的兄弟項目）經這裡換順序
    @Slot(QObject, QObject)
    def stackItemAfter(self, item, sibling) -> None:
        if isinstance(item, QQuickItem) and isinstance(sibling, QQuickItem) and item is not sibling                 and item.parentItem() is not None and item.parentItem() is sibling.parentItem():
            item.stackAfter(sibling)

    @Slot(QObject, QObject)
    def stackItemBefore(self, item, sibling) -> None:
        if isinstance(item, QQuickItem) and isinstance(sibling, QQuickItem) and item is not sibling                 and item.parentItem() is not None and item.parentItem() is sibling.parentItem():
            item.stackBefore(sibling)

    @Slot(bool, str)
    def hideToolbarItem(self, cinema: bool, key: str) -> None:
        """解鎖後按框框右上角的 ×：拿掉這個框框＝取消設定裡對應的勾選（同一個設定，設定視窗看得到）。"""
        fields_ = toolbar_item_fields(bool(cinema), str(key))
        if not fields_:
            return
        for f in fields_:
            setattr(self._cfg, f, False)
        self._cfg.save()
        _log.info("Toolbar item removed (%s, %s)", "cinema" if cinema else "normal", key)
        self.prefsChanged.emit()

    @Property(bool, notify=prefsChanged)
    def alwaysOnTop(self) -> bool:
        return bool(self._cfg.always_on_top)

    @Property(bool, notify=prefsChanged)
    def tbShowStatus(self) -> bool:
        return bool(self._cfg.tb_show_status)

    @Property(bool, notify=prefsChanged)
    def tbShowLevel(self) -> bool:
        return bool(self._cfg.tb_show_level)

    @Property(bool, notify=prefsChanged)
    def tbShowLangBadge(self) -> bool:
        return bool(self._cfg.tb_show_lang_badge)

    @Property(bool, notify=prefsChanged)
    def tbShowAudioSource(self) -> bool:
        return bool(self._cfg.tb_show_audio_source)

    @Property(bool, notify=prefsChanged)
    def tbShowLangs(self) -> bool:
        return bool(self._cfg.tb_show_langs)

    @Property(bool, notify=prefsChanged)
    def tbShowOnlineService(self) -> bool:
        return bool(self._cfg.tb_show_online_service)

    @Property(bool, notify=prefsChanged)
    def tbShowAutofit(self) -> bool:
        return bool(self._cfg.tb_show_autofit)

    @Property(bool, notify=prefsChanged)
    def tbShowOpacity(self) -> bool:
        return bool(self._cfg.tb_show_opacity)

    @Property(bool, notify=prefsChanged)
    def tbShowTopmost(self) -> bool:
        return bool(self._cfg.tb_show_topmost)

    @Property(bool, notify=prefsChanged)
    def tbShowClickthrough(self) -> bool:
        return bool(self._cfg.tb_show_clickthrough)

    @Property(bool, notify=prefsChanged)
    def tbShowSpeakers(self) -> bool:
        return bool(self._cfg.tb_show_speakers)

    @Property(bool, notify=prefsChanged)
    def tbShowHistory(self) -> bool:
        return bool(self._cfg.tb_show_history)

    @Property(bool, notify=prefsChanged)
    def tbShowDictionary(self) -> bool:
        return bool(getattr(self._cfg, "tb_show_dictionary", True))

    @Slot(str)
    def lookupDictionary(self, text: str) -> None:
        """v3.37 工具列「📚」：用瀏覽器開線上字典查字幕裡反白的字或片語（使用者自己按才送出去，U15）。"""
        if self._disposed:
            return
        url = dictionary_url(text, getattr(self._cfg, "target_language", "zh-TW"))
        if not url:
            self._status_text = "📚 先在字幕裡用滑鼠反白要查的字或片語（在字上按住拖曳，或雙擊一個詞），再按 📚"
        else:
            _open_url(url)
            self._status_text = "📚 已用瀏覽器查：" + " ".join(str(text).split())[:40]
        self.state_changed.emit()

    @Property(bool, notify=prefsChanged)
    def tbShowWindowPicker(self) -> bool:
        return bool(self._cfg.tb_show_window_picker)

    @Property(bool, notify=prefsChanged)
    def tbShowTransEngine(self) -> bool:
        return bool(self._cfg.tb_show_trans_engine)

    @Property(bool, notify=prefsChanged)
    def tbShowOfflinePacks(self) -> bool:
        return bool(self._cfg.tb_show_offline_packs)

    @Property(bool, notify=prefsChanged)
    def tbShowSubtitleMode(self) -> bool:
        return bool(self._cfg.tb_show_subtitle_mode)

    @Property(bool, notify=prefsChanged)
    def tbShowSkinPicker(self) -> bool:
        return bool(self._cfg.tb_show_skin_picker)

    @Property(str, notify=prefsChanged)
    def translatorProvider(self) -> str:
        return self._cfg.translator_provider

    @Property(str, notify=state_changed)
    def termSuggestText(self) -> str:
        s = self._suggester.current
        if s is None:
            return ""
        txt = i18n.t(s.text())
        return txt if i18n.is_cjk_ui() else txt.replace("、", ", ")

    @Slot()
    def acceptTermSuggestion(self) -> None:
        """「加入」：單一詞開快速加詞對話框（可填譯法）；名單上的名字直接全部加入（名字照原樣）。"""
        s = self._suggester.close()
        self.state_changed.emit()
        if s is None or self._disposed:
            return
        if s.kind == "roster":
            for nm in s.terms:
                self._cfg.glossary.setdefault(nm, nm)
            self._cfg.save()
            self.config_updated.emit(copy.deepcopy(self._cfg))
            _log.info("Glossary: added %d roster names via suggestion (total %d)", len(s.terms), len(self._cfg.glossary))
            self._status_text = f"📘 已加入 {len(s.terms)} 個名字到專有名詞"
            self.state_changed.emit()
        else:
            self._open_quick_term(s.original, s.translation, s.terms[0])

    @Slot()
    def dismissTermSuggestion(self) -> None:
        """「不用了」：這些詞以後不再建議。"""
        s = self._suggester.close()
        if s is not None:
            learning.shared().dismiss_terms(s.terms)
        self.state_changed.emit()

    def _assistant_updated(self, _a) -> None:
        panel = self._assistant_panel
        if panel is not None and not self._disposed:
            panel.notify_changed()

    @Slot()
    def openTranscriptCenter(self) -> None:
        """v3.19 逐字稿中心（過去的會議、跨場搜尋、複製／匯出）。"""
        from . import transcript_store
        from .transcript_center import TranscriptCenter

        transcript_store.set_target_script(self._cfg.target_language or "zh-TW")
        if self._center is None:
            _, _, _, _, ui_px = self._cfg.effective_fonts()
            from .transcript_center import qa_cloud_text

            def ask_cloud(parent, ep, n):  # v3.62 問這場會議：雲端每場先問（U9）
                box = QMessageBox(QMessageBox.Icon.Question, i18n.t("傳送到雲端？"), i18n.t(qa_cloud_text(ep, n)),
                                  QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, parent)
                box.setDefaultButton(QMessageBox.StandardButton.No)
                ok = box.exec() == QMessageBox.StandardButton.Yes
                box.deleteLater()
                return ok

            self._center = TranscriptCenter(TRANSCRIPTS_DIR, stylesheet=build_dialog_stylesheet(self._cfg.theme_skin, ui_px),
                                            summarize=self._summarize_transcript, my_names=self._my_name_variants,
                                            resolve_llm=lambda: meeting_summary.resolve_endpoint(self._cfg), ask_cloud=ask_cloud,
                                            zh_script=lambda: "zh-CN" if self._cfg.target_language == "zh-CN" else "zh-TW")
        self._center.present()

    def _my_name_variants(self) -> list:
        """v3.58 會後紀錄包挑「交代給我的事」：跟 3.44 點名同一套名字（Teams 本人名稱＋設定裡自己填的）。"""
        fn = getattr(self, "_name_variants_fn", None)
        if fn is not None:
            return fn()
        from . import meeting_helper

        return meeting_helper.name_variants("", getattr(self._cfg, "helper_my_names", ""))

    def _summarize_video(self, path: Path) -> None:
        """v3.56：影片視窗的「摘要與待辦」：跟逐字稿中心同一套（沒有模型時它自己說明怎麼設定；雲端先問，U9）。"""
        from .summary_dialog import SummaryRunner

        r = self._center_summary
        if r is not None and r.thread is not None and r.thread.is_alive():
            return
        self._center_summary = SummaryRunner(self._video_dlg, self._cfg, pick_file=lambda: path)
        self._center_summary.start()

    def _summarize_transcript(self, path: Path) -> None:
        from .summary_dialog import SummaryRunner

        r = self._center_summary
        if r is not None and r.thread is not None and r.thread.is_alive():
            return  # 上一份還在產生
        self._center_summary = SummaryRunner(self._center, self._cfg, pick_file=lambda: path)
        self._center_summary.start()

    @Slot()
    def openAssistant(self) -> None:
        """v3.17 會議助理視窗。"""
        if self._assistant_panel is None:
            self._assistant_panel = assistant_panel.AssistantPanel(
                self._assistant, lambda: (self._cfg.target_language or "zh-TW").startswith("zh"))
        self._assistant_panel.show()
        self._assistant_panel.raise_()
        self._assistant_panel.activateWindow()

    def _finish_assistant(self) -> None:
        """停止翻譯：剩下的句子整理完後把筆記存在逐字稿旁邊（背景等，不卡畫面）。"""
        a = self._assistant
        if not a.enabled:
            return
        t = a.finish()
        auto = bool(self._cfg.auto_save_transcript)

        def _save() -> None:
            if t is not None:
                t.join(timeout=600)
            src = TranscriptDrawer._latest_transcript() if auto else None
            if src is None:
                src = TRANSCRIPTS_DIR / f"teams_transcript_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
            try:
                path = a.save(src)
                if path is not None:
                    _log.info("Assistant notes saved (%d points, %d todos)", len(a.notes.points), len(a.notes.todos))
            except OSError as exc:
                _log.warning("Assistant notes not saved: %s", exc)

        threading.Thread(target=_save, name="AssistantSave", daemon=True).start()

    def _suggest_from(self, item: SubtitleItem) -> None:
        if not self._cfg.term_suggest:
            return
        before = self._suggester.current
        self._suggester.feed(item.original, item.translation, self._cfg.glossary.keys(), learning.shared().dismissed_terms())
        if self._suggester.current is not before:
            self.state_changed.emit()

    @Property(bool, notify=state_changed)
    def abortAlertVisible(self) -> bool:
        return self._abort_alert_visible

    @Property(str, notify=state_changed)
    def abortAlertText(self) -> str:
        return i18n.t(self._abort_alert_text)

    @Property(bool, notify=state_changed)
    def isPickingWindow(self) -> bool:
        return self._picking_window

    pointerInsideChanged = Signal()
    _update_checked = Signal(object, str, bool)  # (UpdateInfo 或 None, 錯誤訊息, 是否手動)

    def _auto_update_check(self) -> None:
        cfg = self._cfg
        if self._disposed or not cfg.check_updates or not updater.PROJECT_REPO:
            return
        if time.time() - float(cfg.last_update_check or 0) < updater.CHECK_INTERVAL_S:
            return
        cfg.last_update_check = time.time()
        cfg.save()
        self.checkForUpdates(False)

    @Slot()
    def checkForUpdatesManual(self) -> None:
        self.checkForUpdates(True)

    def checkForUpdates(self, manual: bool = True) -> None:
        def _job() -> None:
            try:
                info = updater.check_for_update()
                self._update_checked.emit(info, "", manual)
            except Exception as exc:  # noqa: BLE001
                self._update_checked.emit(None, str(exc), manual)

        threading.Thread(target=_job, name="UpdateCheck", daemon=True).start()

    def _on_update_checked(self, info, error: str, manual: bool) -> None:
        if self._disposed:
            return
        if info is not None:
            self._update_info = info
            _log.info("Update available: v%s", info.version)
            self._status_text = f"🔔 有新版本 v{info.version}（目前 v{APP_VERSION}），可從系統匣通知或設定「關於與支持」下載"
            self.state_changed.emit()
            if manual and info.manifest is not None:
                self.open_update_dialog(info)
                return
            if self._tray is not None:
                self._tray.showMessage(
                    i18n.t(f"有新版本 v{info.version}"),
                    i18n.t("點此更新") if info.manifest is not None else i18n.t("點此開啟下載頁面（下載安裝檔執行即可更新）"),
                    QSystemTrayIcon.MessageIcon.Information,
                    10000,
                )
            return
        if error:
            _log.info("Update check skipped: %s", error)
        if manual:
            QMessageBox.information(
                None,
                i18n.t("檢查更新"),
                i18n.t(f"無法檢查更新：{error}") if error else i18n.t(f"目前已是最新版本（v{APP_VERSION}）"),
            )

    def _on_tray_message_clicked(self) -> None:
        info = getattr(self, "_update_info", None)
        if info is not None and info.manifest is not None:
            self.open_update_dialog(info)
        elif info is not None:
            QDesktopServices.openUrl(QUrl(info.url))

    def _update_blocked(self) -> bool:
        """現在安裝會打斷使用者：監聽中、影片／簡報製作中，或還開著別的視窗（設定、修正…改到一半的會不見）。"""
        if self._is_running or self._is_busy or getattr(self, "_settings_open", False) or any(q is not None and q.busy() for q in (self._video_queue, self._deck_queue)):
            return True
        return any(isinstance(w, QDialog) and w.isVisible() and w is not self._update_dlg for w in QApplication.topLevelWidgets())

    def _update_installing(self) -> bool:
        return self._update_dlg is not None and self._update_dlg.installing

    def _refuse_while_installing(self) -> bool:
        """v3.75.1：安裝程式已經啟動、幾秒內會關掉我們 → 這時開始監聽或開設定會被打斷，先不給開。"""
        if not self._update_installing():
            return False
        self._status_text = "正在安裝，程式會先關閉，裝好後自動重新開啟…"
        self.state_changed.emit()
        return True

    def _on_update_install_failed(self) -> None:
        self._status_text = "安裝沒有完成，目前的版本可以繼續使用。"
        self.state_changed.emit()
        if self._auto_meeting.in_use:
            QTimer.singleShot(0, self._auto_meeting_check)  # 安裝時擋掉的會議自動開始，補上

    def open_update_dialog(self, info) -> None:
        """v3.75 一鍵更新（一般視窗，不阻塞，#70）。同一版已經開著就叫出來，不重新開始。"""
        if self._disposed:
            return
        if getattr(self, "_settings_open", False):
            self._update_after_settings = info  # 設定視窗是模態的，開了也按不到 → 關掉設定後再開
            return
        dlg = self._update_dlg
        if dlg is None or (dlg.manifest_version() != info.version and not dlg.busy()):
            from .update_dialog import UpdateDialog

            if dlg is not None:
                dlg.close()
                dlg.deleteLater()
            dlg = self._update_dlg = UpdateDialog(info.manifest, self._update_blocked, self._dialog_style())
            dlg.installFailed.connect(self._on_update_install_failed)
        dlg.show()
        dlg.raise_()

    @Property(str, notify=uiLangChanged)
    def uiLang(self) -> str:
        return i18n.language()

    @Property(str, notify=uiLangChanged)
    def uiLangShort(self) -> str:
        return i18n.short_name(i18n.language())

    @Property(str, notify=uiLangChanged)
    def uiLangName(self) -> str:
        return i18n.native_name(i18n.language())

    @Slot(str, result=str)
    def trText(self, text: str) -> str:
        return i18n.t(text)

    @Slot()
    def showUiLanguageMenu(self) -> None:
        """v3.40：工具列的介面語言按鈕 → 12 種語言的清單（各用自己的文字，不翻譯；勾選目前的）。"""
        menu = QMenu()
        menu.setProperty("i18n_skip", True)  # 語言名稱不翻譯（English 介面也要看到「日本語」）
        menu.setStyleSheet(build_dialog_stylesheet(self._cfg.theme_skin, self._cfg.effective_fonts()[4]))
        cur = i18n.language()
        for code, name, _short in i18n.UI_LANGUAGES:
            act = menu.addAction(name)
            act.setCheckable(True)
            act.setChecked(code == cur)
            act.setData(code)
            act.triggered.connect(lambda _c=False, c=code: self.setUiLanguage(c))
        self._ui_lang_menu = menu  # 測試用：保留最後一個選單
        if os.environ.get("TLT_NO_MENU_EXEC") == "1":
            return
        menu.exec(QCursor.pos())

    @Slot()
    def toggleUiLanguage(self) -> None:
        self.setUiLanguage("en" if i18n.language() != "en" else "zh")

    @Slot(str)
    def setUiLanguage(self, lang: str) -> None:
        lang = lang if lang in i18n.LANGS else "zh"
        if lang == i18n.language() and lang == self._cfg.ui_language:
            return
        i18n.set_language(lang)
        self._cfg.ui_language = lang
        self._cfg.save()
        _log.info("UI language -> %s", lang)
        if self._tray is not None:
            self._tray.setToolTip(i18n.t(f"譯活 EvoInterpreter v{APP_VERSION}"))
            menu = self._tray.contextMenu()
            if menu is not None:
                translate_widget_tree(menu)
        retranslate_open_windows()
        self.uiLangChanged.emit()
        self.prefsChanged.emit()
        self.state_changed.emit()
        self.speakersChanged.emit()

    @Property(bool, notify=pointerInsideChanged)
    def pointerInside(self) -> bool:
        return self._pointer_inside

    def _sync_pointer_state(self) -> None:
        """切換模式時同步淡出狀態：進入電影模式以當下游標位置為準（單次查詢），離開電影模式恢復顯示。"""
        if self._disposed:
            return
        inside = True
        if self._cfg.subtitle_mode:
            inside = self._cursor_in_window()
        if inside != self._pointer_inside:
            self._pointer_inside = inside
            self.pointerInsideChanged.emit()

    def _cursor_in_window(self) -> bool:
        if self._window is None or not self._window.isVisible():
            return True
        try:
            pt = ctypes.wintypes.POINT()
            rc = ctypes.wintypes.RECT()
            if user32.GetCursorPos(ctypes.byref(pt)) and ctypes.windll.user32.GetWindowRect(int(self._window.winId()), ctypes.byref(rc)):
                return rc.left <= pt.x < rc.right and rc.top <= pt.y < rc.bottom
        except Exception:
            pass
        return True

    def set_watchdog(self, watchdog) -> None:
        self._watchdog = watchdog

    def _on_sizemove(self, active: bool) -> None:
        wd = getattr(self, "_watchdog", None)
        if wd is not None:
            wd.set_paused(active)

    def _on_native_pointer(self, inside: bool) -> None:
        if self._disposed or inside == self._pointer_inside:
            return
        if not inside and self._cursor_in_window():
            return  # 移到視窗內的子區域（如非客戶區）也會收到 LEAVE；游標仍在框內則不淡出
        self._pointer_inside = inside
        self.pointerInsideChanged.emit()

    @Property(bool, notify=state_changed)
    def hasLockedWindow(self) -> bool:
        return bool(self._locked_target and self._locked_target.get("hwnd"))

    @Property(str, notify=state_changed)
    def lockedWindowLabel(self) -> str:
        if not self._locked_target:
            return ""
        exe = str(self._locked_target.get("exe") or "").strip()
        title = str(self._locked_target.get("title") or "").strip()
        if len(title) > 16:
            title = title[:15] + "…"
        return f"🎯 {exe}｜{title}" if exe else f"🎯 {title}"

    @Property(str, notify=state_changed)
    def offlinePackBadgeText(self) -> str:
        if self._offline_mgr is None:
            return i18n.t("📦 離線包")
        usage = self._offline_mgr.usage_cached()
        if usage is None:
            # v3.18：沒有快取時（剛啟動、下載或刪除後）要掃過整個資料夾算容量，改在背景算，先顯示上一次的文字
            self._warm_pack_usage()
            return self._pack_badge_last
        cnt, mb = usage
        self._pack_badge_last = i18n.t(f"📦 離線包 ({cnt}·{mb:.0f}MB)") if cnt > 0 else i18n.t("📦 離線包")
        return self._pack_badge_last

    _pack_usage_ready = Signal()

    def _warm_pack_usage(self) -> None:
        if self._pack_warming or self._offline_mgr is None:
            return
        self._pack_warming = True
        mgr = self._offline_mgr

        def work() -> None:
            try:
                mgr.installed_pack_count()
                mgr.total_installed_mb()
            except Exception as exc:  # noqa: BLE001
                _log.warning("Offline pack usage scan failed: %s", type(exc).__name__)
            finally:
                self._pack_warming = False
                self._pack_usage_ready.emit()

        threading.Thread(target=work, name="pack-usage", daemon=True).start()

    def _on_pack_usage_ready(self) -> None:
        if not self._disposed and self._offline_mgr is not None and self._offline_mgr.usage_cached() is not None:
            self.state_changed.emit()

    @Property(bool, notify=prefsChanged)
    def showSpeakerName(self) -> bool:
        if self._cfg.subtitle_mode:
            return bool(self._cfg.subtitle_show_speaker_name)
        return bool(self._cfg.show_speaker_name)

    @Property(str, notify=speakersChanged)
    def speakerCountText(self) -> str:
        n = len(self._speakers_info)
        return i18n.t(f"👥 語者 ({n})" if n > 0 else "👥 語者")

    @Property(str, notify=speakersChanged)
    def speakerSummaryTip(self) -> str:
        app_part = f"已偵測 {self._chat_app_name}" if self._chat_app_name else "管理說話者與人名"
        if self._chat_roster:
            return i18n.t(f"{app_part}（名單 {len(self._chat_roster)} 人）；點擊指派或修改語者名稱")
        return i18n.t(f"{app_part}；點擊查看目前區分的說話者與人名對應")

    # --- QML Invokable Slots ---
    @Slot(int, int, int, int)
    def scheduleSaveGeometry(self, x: int, y: int, w: int, h: int) -> None:
        if self._window is not None and self._window.visibility() == QQuickWindow.Visibility.Maximized:
            return
        self._pending_geom = (x, y, w, h)
        self._geom_timer.start()

    def _window_screen_info(self) -> tuple[str, float]:
        """v3.71.1 (#83)：主視窗現在在哪台螢幕（Qt 的螢幕名稱，Qt 6 是型號，例 "Example 27Q"）、縮放比例；跟位置一起存。
        還原時用同一個 Qt 名稱找（_clamp_window_to_screens prefer_screen）。跟 Windows 比對時另外換成裝置名（_screen_device）。"""
        try:
            scr = self._window.screen() if self._window is not None else None
            return (scr.name() if scr is not None else ""), round(float(self._window.devicePixelRatio()), 3)
        except RuntimeError:
            return "", 0.0

    def _save_bounds_for_mode(self, is_subtitle: bool, x: int, y: int, w: int, h: int) -> bool:
        scr_name, dpr = self._window_screen_info()
        if is_subtitle:
            if (x, y, w, h, scr_name) != (self._cfg.subtitle_x, self._cfg.subtitle_y, self._cfg.subtitle_w,
                                          self._cfg.subtitle_h, self._cfg.subtitle_screen):
                self._cfg.subtitle_x = x
                self._cfg.subtitle_y = y
                self._cfg.subtitle_w = max(340, w)
                self._cfg.subtitle_h = max(64, h)
                self._cfg.subtitle_screen, self._cfg.subtitle_dpr = scr_name, dpr
                return True
            return False
        if (x, y, w, h, scr_name) != (self._cfg.window_x, self._cfg.window_y, self._cfg.window_w, self._cfg.window_h,
                                      self._cfg.window_screen):
            self._cfg.window_x = x
            self._cfg.window_y = y
            self._cfg.window_w = max(520, w)
            self._cfg.window_h = max(220, h)
            self._cfg.window_screen, self._cfg.window_dpr = scr_name, dpr
            return True
        return False

    def _flush_geometry(self) -> None:
        if self._pending_geom is None:
            return
        x, y, w, h = self._pending_geom
        self._pending_geom = None
        if self._save_bounds_for_mode(bool(self._cfg.subtitle_mode), x, y, w, h):
            self._cfg.save()

    @Slot(str)
    def setQuickThemeSkin(self, skin_id: str) -> None:
        if skin_id in SKIN_PRESETS and skin_id != self._cfg.theme_skin:
            _log.info("UI quick theme skin -> %s", skin_id)
            self._cfg.theme_skin = skin_id
            self._cfg.save()
            self._sync_tray_actions()
            self._refresh_dialogs_theme()
            self.prefsChanged.emit()

    @Slot()
    def cycleThemeSkin(self) -> None:
        keys = list(SKIN_PRESETS.keys())
        if not keys:
            return
        try:
            idx = keys.index(self._cfg.theme_skin)
            nxt = keys[(idx + 1) % len(keys)]
        except ValueError:
            nxt = keys[0]
        self.setQuickThemeSkin(nxt)

    @Slot()
    def toggleSubtitleMode(self) -> None:
        was_sub = bool(self._cfg.subtitle_mode)
        self._flush_opacity()
        self._geom_timer.stop()
        if self._pending_geom is not None:
            px, py, pw, ph = self._pending_geom
            self._pending_geom = None
            self._save_bounds_for_mode(was_sub, px, py, pw, ph)
        elif self._window is not None and self._window.visibility() != QQuickWindow.Visibility.Maximized:
            self._save_bounds_for_mode(
                was_sub,
                self._window.x(),
                self._window.y(),
                self._window.width(),
                self._window.height(),
            )
        self._cfg.subtitle_mode = not was_sub
        _log.info("UI subtitle_mode -> %s", self._cfg.subtitle_mode)
        self._model.set_max_items(self._active_max_lines())
        self._arm_auto_clear()  # v3.23：離開電影模式就停；進入時從現在起算
        self._cfg.save()
        self._sync_tray_actions()
        self.prefsChanged.emit()
        self._apply_window_mode_geometry()
        self.state_changed.emit()
        self._sync_pointer_state()

    @Slot()
    def toggleRunning(self) -> None:
        if self._is_busy:
            return
        if not self._is_running and self._refuse_while_installing():
            return
        if not self._is_running and not self._is_ready:
            self._status_text = self._prepare_step_text or "背景模型仍在準備中，請稍候…"
            self.state_changed.emit()
            return
        self._is_busy = True
        if not self._auto_toggling:
            self._auto_meeting.note_user_toggle(not self._is_running)  # v3.45：使用者自己按的，自動開始不跟他搶（U1）
        self._sync_tray_actions()
        self.state_changed.emit()
        if self._is_running:
            self.stop_requested.emit()
        else:
            self.start_requested.emit()

    @Slot()
    def toggleClickThrough(self) -> None:
        if self._window is None:
            return
        self._is_click_through = not self._is_click_through
        self._reapply_win32_styles()
        self.state_changed.emit()
        # v3.71.1：曾經有「穿透不論開關都鎖死，要切一次置頂才能調整大小」的回報，以前完全沒有紀錄，
        # 查不出那時 Windows 上的樣式是什麼。記下設定與 Windows 真的樣式（只有旗標）。
        _log.info("UI click-through -> %s (%s)", self._is_click_through, self._native_style_note())
        self._verify_native_style("click-through")

    def _native_styles(self) -> tuple:
        hwnd = int(self._window.winId()) if self._window is not None else 0
        if not hwnd or not user32.IsWindow(ctypes.wintypes.HWND(hwnd)):  # offscreen（測試）沒有真的 Windows 視窗
            return 0, 0, 0
        return hwnd, int(user32.GetWindowLongPtrW(hwnd, GWL_STYLE)), int(user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))

    def _verify_native_style(self, reason: str, force: bool = False) -> List[str]:
        """v3.72（#86 防禦）：讀回 Windows 真的視窗樣式；跟程式狀態（穿透、置頂）不一致、或少了可拉邊框／分層旗標
        → 重套一次樣式並記一行前後的旗標（只有旗標，U15）。force：拉邊框開始不了時，就算看起來一致也重套一次
        （每 FORCE_REAPPLY_GAP_S 最多一次，不會因為使用者一直拉就一直重套）。回傳發現的問題。"""
        if self._disposed or self._window is None:
            return []
        try:
            _hwnd, st, ex = self._native_styles()
        except RuntimeError:
            return []
        if not _hwnd:
            return []
        problems = native_style_problems(st, ex, self._is_click_through, bool(self._cfg.always_on_top))
        now = time.monotonic()
        forced = force and not problems and now - getattr(self, "_last_forced_reapply", -1e9) >= self.FORCE_REAPPLY_GAP_S
        if not problems and not forced:
            return []
        before = self._native_style_note()
        if forced:
            self._last_forced_reapply = now
        self._reapply_win32_styles()
        self.style_repairs = getattr(self, "style_repairs", 0) + 1
        try:
            _h, st2, ex2 = self._native_styles()
            left = native_style_problems(st2, ex2, self._is_click_through, bool(self._cfg.always_on_top))
        except RuntimeError:
            left = ["?"]
        n = getattr(self, "_style_repair_logged", 0)
        if n < 20:
            self._style_repair_logged = n + 1
            _log.warning("Window style %s after %s (click-through %s, topmost %s): re-applied; before %s -> after %s%s",
                         ("differed: " + ",".join(problems)) if problems else "re-applied once", reason,
                         self._is_click_through, bool(self._cfg.always_on_top), before, self._native_style_note(),
                         (" (STILL DIFFERENT: " + ",".join(left) + ")") if left else "")
        return problems

    FORCE_REAPPLY_GAP_S = 2.0

    def _native_style_note(self) -> str:
        try:
            hwnd = int(self._window.winId()) if self._window is not None else 0
            st = user32.GetWindowLongPtrW(hwnd, GWL_STYLE) if hwnd else 0
            ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE) if hwnd else 0
        except Exception:  # noqa: BLE001
            return "style ?"
        return "transparent=%d layered=%d topmost=%d thickframe=%d qt_top=%d" % (
            bool(ex & WS_EX_TRANSPARENT), bool(ex & WS_EX_LAYERED), bool(ex & 0x8), bool(st & WS_THICKFRAME),
            bool(self._window is not None and self._window.flags() & Qt.WindowType.WindowStaysOnTopHint),
        )

    @Slot(int)
    def noteSystemResizeFailed(self, edges: int) -> None:
        """v3.71.1：拉邊框調整大小時 Qt 說開始不了（startSystemResize 回 false）→ 記一行，下次就知道是哪一種卡住。"""
        n = getattr(self, "_resize_fail_logged", 0)
        if n < 5:
            self._resize_fail_logged = n + 1
            _log.warning("Window resize could not start (edges %d, click-through %s, %s)", int(edges),
                         self._is_click_through, self._native_style_note())
        self._verify_native_style("resize failed", force=True)  # v3.72：重套樣式，下一次拉就拉得動（不用再切置頂）

    @Slot()
    def toggleAlwaysOnTop(self) -> None:
        self._cfg.always_on_top = not bool(self._cfg.always_on_top)
        _log.info("UI always_on_top -> %s", self._cfg.always_on_top)
        self._reapply_win32_styles()
        self._verify_native_style("always-on-top")
        self._cfg.save()
        self._sync_tray_actions()
        self.prefsChanged.emit()
        self.state_changed.emit()

    @Slot(str)
    def setQuickAudioMode(self, mode: str) -> None:
        if mode and mode != self._cfg.audio_mode:
            _log.info("UI quick audio mode -> %s", mode)
            self._on_audio_mode_switched(self._cfg.audio_mode, mode)
            self._cfg.audio_mode = mode
            self._cfg.save()
            self.config_updated.emit(copy.deepcopy(self._cfg))
            self.prefsChanged.emit()
            self.state_changed.emit()

    @Slot(str)
    def setQuickSourceLang(self, lang: str) -> None:
        if lang and lang != self._cfg.source_language:
            _log.info("UI quick source lang -> %s", lang)
            self._cfg.source_language = lang
            self._detected_lang = lang.upper()
            self._cfg.save()
            self.config_updated.emit(copy.deepcopy(self._cfg))
            self._weak_lang_check(lang)
            self.prefsChanged.emit()
            self.state_changed.emit()

    @Slot(str)
    def setQuickTargetLang(self, lang: str) -> None:
        if lang and lang != self._cfg.target_language:
            _log.info("UI quick target lang -> %s", lang)
            self._cfg.target_language = lang
            self._cfg.save()
            self.config_updated.emit(copy.deepcopy(self._cfg))
            self.prefsChanged.emit()
            self.state_changed.emit()

    @Slot()
    def swapLanguages(self) -> None:
        """互換來源與目標語言（例如 自動／英文 → 繁中 變成 中文 → 英文）。"""
        src_codes = {code for code, *_ in _lang_items(SOURCE_LANGUAGES)}
        dst_codes = {code for code, *_ in _lang_items(TARGET_LANGUAGES)}
        src, dst = self._cfg.source_language, self._cfg.target_language
        zh_targets = ("zh-TW", "zh-CN")
        if dst in zh_targets:
            self._cfg.last_zh_target = dst
        zh_variant = self._cfg.last_zh_target if self._cfg.last_zh_target in zh_targets else "zh-TW"
        new_src = "zh" if dst in zh_targets else dst
        if src == "auto":
            det = (self._detected_lang or "").strip().lower()
            src = det if det in src_codes and det not in ("auto", new_src) else ("en" if new_src == "zh" else "zh")
        new_dst = zh_variant if src == "zh" else src
        if new_src not in src_codes or new_dst not in dst_codes or new_src == ("zh" if new_dst in zh_targets else new_dst):
            self._status_text = "這組語言無法互換"
            self.state_changed.emit()
            return
        _log.info("UI swap languages: %s -> %s  =>  %s -> %s", self._cfg.source_language, dst, new_src, new_dst)
        self._cfg.source_language = new_src
        self._cfg.target_language = new_dst
        self._detected_lang = new_src.upper()
        self._cfg.save()
        self.config_updated.emit(copy.deepcopy(self._cfg))
        self.prefsChanged.emit()
        self.state_changed.emit()

    @Slot(str)
    def setQuickOnlineService(self, service: str) -> None:
        if service and service != self._cfg.online_service:
            _log.info("UI quick online service -> %s", service)
            self._cfg.online_service = service
            self._cfg.save()
            self.config_updated.emit(copy.deepcopy(self._cfg))
            self.prefsChanged.emit()
            self.state_changed.emit()

    @Slot(str)
    def setQuickTranslatorProvider(self, provider: str) -> None:
        """翻譯過程中無縫切換翻譯引擎（自動 / 離線翻譯 / 免費線上 / LM Studio / Ollama），不中斷音訊與辨識。"""
        if provider and provider != self._cfg.translator_provider:
            _log.info("UI quick translator provider -> %s", provider)
            self._cfg.translator_provider = provider
            preset = PROVIDER_PRESETS.get(provider)
            if preset and preset.get("base_url"):
                c, new_url = self._cfg, preset["base_url"]
                c.translator_model = cloud_models.model_after_switch(
                    c.translator_base_url, c.translator_model, new_url, preset["default_model"])
                c.translator_api_keys, c.translator_api_key = cloud_models.swap_key(
                    c.translator_api_keys, c.translator_base_url, c.translator_api_key, new_url)
                c.translator_base_url = new_url
            self._cfg.save()
            self.config_updated.emit(copy.deepcopy(self._cfg))
            self.prefsChanged.emit()
            if provider == "offline_nmt" and self._offline_mgr is not None:
                if not self._offline_mgr.can_translate(self._cfg.source_language, self._cfg.target_language):
                    self._status_text = "⚠ " + self._offline_mgr.missing_message(self._cfg.source_language, self._cfg.target_language)
            self.state_changed.emit()

    def _clear_abort_alert(self) -> None:
        self._abort_alert_visible = False
        self._abort_alert_text = ""
        self.state_changed.emit()

    @Slot()
    def abortNow(self) -> None:
        """強制立即中斷翻譯（由全域快捷鍵或主視窗中斷鈕觸發）。"""
        self._is_busy = False
        self._abort_alert_visible = True
        self._abort_alert_text = "⛔ 正在強制中斷翻譯…"
        self._abort_alert_timer.start()
        self.abort_requested.emit()
        self._sync_tray_actions()
        self.state_changed.emit()

    @Slot(str)
    def on_aborted_notice(self, message: str) -> None:
        self._is_running = False
        self._is_busy = False
        self._sync_keep_awake()
        self._audio_level = 0.0
        self._abort_alert_visible = True
        self._abort_alert_text = message or "⛔ 已強制中斷翻譯"
        self._abort_alert_timer.start()
        self._sync_tray_actions()
        self.audio_level_changed.emit()
        self.state_changed.emit()

    @Slot()
    def openOfflinePacks(self) -> None:
        self._ensure_offline_mgr()
        if self._offline_packs_dlg is None:
            _, _, _, _, ui_px = self._cfg.effective_fonts()
            self._offline_packs_dlg = OfflinePacksDialog(
                self._offline_mgr,
                on_changed=lambda: self.state_changed.emit(),
                on_switched=self._on_pack_switched,
                ask_before_off=self._ask_before_pack_off,
                ui_font_px=ui_px,
                skin_id=self._cfg.theme_skin,
            )
        else:
            _, _, _, _, ui_px = self._cfg.effective_fonts()
            self._offline_packs_dlg.apply_theme(self._cfg.theme_skin, ui_px)
        self._offline_packs_dlg.refresh_rows()
        self._offline_packs_dlg.show()
        self._offline_packs_dlg.raise_()

    def _ask_before_pack_off(self, pack_id: str) -> str:
        """v4.0.10（U27）：停用加速包後語音辨識改用 CPU，而 CPU 要用的模型這台還沒有 → 停用前先問，不在按開始時默默下載。"""
        from .offline_nmt import has_nvidia
        from .vad_asr import cpu_model_to_download
        from .whisper_download import MODEL_MB, size_text

        name = cpu_model_to_download(self._cfg, pack_id, has_nvidia())
        if not name:
            return ""
        return f"停用後語音辨識改用 CPU，要多下載語音模型 {name}（約 {size_text(MODEL_MB.get(name, 0))}），下次按「▶ 開始翻譯」時下載。要停用嗎？"

    def _on_pack_switched(self, pack_id: str, enabled: bool) -> None:
        """v4.0.10：使用者在 📦 清單停用／啟用了一包。狀態列說清楚現在會怎樣、什麼時候生效。"""
        from .offline_nmt import pack_spec

        spec = pack_spec(pack_id)
        kind, title = (spec.kind, spec.title) if spec else ("", pack_id)
        text = f"「{title}」已啟用" if enabled else f"「{title}」已停用，檔案還在，隨時可以再啟用"
        if kind == "voice":
            if not enabled and self._vocab_voice is not None:
                self._vocab_voice.stop()  # 生詞本念單字用的那一份也放掉
                self._vocab_voice = None
            self._sync_voice_out()
        elif self._is_running and (kind in ("cuda", "asr") or (kind == "hymt7b" and enabled)):
            # 語音辨識和 7B 會議中不換（換引擎會停頓幾秒，U32）
            text = f"「{title}」已啟用，下次按「▶ 開始翻譯」時生效" if enabled else f"「{title}」已停用，下次按「▶ 開始翻譯」時生效"
        elif not enabled and self._cfg.translator_provider == "offline_nmt" and kind in ("hymt", "argos"):
            src, dst = self._cfg.source_language, self._cfg.target_language
            if not self._offline_mgr.can_translate(src, dst) and not self._offline_mgr.hymt_last_resort(dst):
                text = "⚠ " + self._offline_mgr.missing_message(src, dst)  # 指定離線翻譯、又把唯一能用的停用了
        elif not enabled and self._cfg.translator_provider == "auto_best" and kind == "hymt":
            text = f"「{title}」已停用，檔案還在。智慧自動接下來改用本機 LLM 或線上翻譯（線上會把文字送到網路）"
        self._status_text = text
        self._igpu_hint_check()
        self.state_changed.emit()

    @Slot()
    def startCrosshairPick(self) -> None:
        """進入 Process Explorer 風格跨螢幕視窗選取模式。"""
        if self._picking_window:
            return
        self._picking_window = True
        self._crosshair_candidate = None
        if self._crosshair_hud is None:
            self._crosshair_hud = _CrosshairHud(skin_id=self._cfg.theme_skin)
        else:
            self._crosshair_hud.apply_theme(self._cfg.theme_skin)
        QApplication.setOverrideCursor(Qt.CursorShape.CrossCursor)
        self._crosshair_poll.start()
        self.updateCrosshairPick()
        self.state_changed.emit()

    @Slot()
    def updateCrosshairPick(self) -> None:
        if not self._picking_window:
            return
        pt = ctypes.wintypes.POINT()
        if user32.GetCursorPos(ctypes.byref(pt)):
            cand = inspect_window_under_point(pt.x, pt.y, os.getpid())
        else:
            cand = None
        self._crosshair_candidate = cand
        if self._crosshair_hud is not None:
            self._crosshair_hud.update_target(cand, QCursor.pos())

    def _poll_crosshair_pick(self) -> None:
        if not self._picking_window:
            self._crosshair_poll.stop()
            return
        self.updateCrosshairPick()
        # 若左鍵已放開但未收到 QML released 事件，自動完成鎖定
        if not (user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000):
            self.finishCrosshairPick()

    @Slot()
    def finishCrosshairPick(self) -> None:
        if not self._picking_window:
            return
        self._crosshair_poll.stop()
        self._picking_window = False
        cand = self._crosshair_candidate
        self._crosshair_candidate = None
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        if self._crosshair_hud is not None:
            self._crosshair_hud.hide()
        if cand and cand.get("hwnd"):
            self._source_wait_timer.stop()
            self._locked_target = cand
            self.locked_window_changed.emit(copy.deepcopy(cand))
            self._remember_locked_source(cand)
            if self._cfg.audio_mode != "locked_window":
                self._cfg.audio_mode = "locked_window"
                self._cfg.save()
                self.config_updated.emit(copy.deepcopy(self._cfg))
                self.prefsChanged.emit()
        else:
            self._status_text = "未選取外部視窗，維持目前來源設定"
        self.state_changed.emit()

    def _remember_locked_source(self, cand: dict) -> None:
        exe = str(cand.get("exe") or "").strip()
        title = str(cand.get("title") or "").strip()
        if exe and (exe != self._cfg.last_locked_exe or title != self._cfg.last_locked_title):
            self._cfg.last_locked_exe = exe
            self._cfg.last_locked_title = title
            self._cfg.save()

    def _try_restore_last_source(self) -> None:
        """啟動時（或等待中每 3 秒）依記憶的 exe＋視窗標題自動鎖回上次來源。"""
        cfg = self._cfg
        if (
            self._disposed
            or self._picking_window
            or self._locked_target is not None
            or cfg.audio_mode != "locked_window"
            or not cfg.remember_last_source
            or not cfg.last_locked_exe
        ):
            self._source_wait_timer.stop()
            return
        try:
            cand = find_saved_window_target(cfg.last_locked_exe, cfg.last_locked_title, os.getpid())
        except Exception as exc:
            _log.warning("Restore last source failed: %s", exc)
            cand = None
        if cand is None:
            if not self._source_wait_timer.isActive():
                _log.info("Waiting for last source window: %s", cfg.last_locked_exe)
                self._source_wait_timer.start()
            self._status_text = f"⏳ 等待上次的來源「{cfg.last_locked_exe}」開啟…（可用 🎯 重新選取）"
            self.state_changed.emit()
            return
        self._source_wait_timer.stop()
        self._locked_target = cand
        self.locked_window_changed.emit(copy.deepcopy(cand))
        match = {"exact": "同一視窗", "similar": "標題相近的視窗", "same_app": "同程式的視窗"}.get(cand.get("title_match"), "")
        _log.info("Restored last source (%s): %s | %s", cand.get("title_match"), cand.get("exe"), cand.get("title"))
        self._status_text = f"🎯 已自動鎖回上次來源（{match}）：{cand.get('title')}"
        self.state_changed.emit()

    @Slot()
    def cancelCrosshairPick(self) -> None:
        if not self._picking_window:
            return
        self._crosshair_poll.stop()
        self._picking_window = False
        self._crosshair_candidate = None
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        if self._crosshair_hud is not None:
            self._crosshair_hud.hide()
        self.state_changed.emit()

    @Slot()
    def unlockTargetWindow(self) -> None:
        if self._locked_target is None and self._cfg.audio_mode != "locked_window":
            return
        self._locked_target = None
        self._source_wait_timer.stop()
        self.locked_window_changed.emit(None)
        if self._cfg.last_locked_exe or self._cfg.last_locked_title:
            self._cfg.last_locked_exe = ""
            self._cfg.last_locked_title = ""
            self._cfg.save()
        if self._cfg.audio_mode == "locked_window":
            self._cfg.audio_mode = "system_loopback"
            self._cfg.save()
            self.config_updated.emit(copy.deepcopy(self._cfg))
            self.prefsChanged.emit()
        self.state_changed.emit()

    def _flush_opacity(self) -> None:
        if self._opacity_save_timer.isActive():
            self._opacity_save_timer.stop()
            self._cfg.save()

    @Slot(int)
    def setQuickOpacityPct(self, pct: int) -> None:
        clamped = max(0, min(100, int(pct)))
        val = round(clamped / 100.0, 2)
        if self._cfg.subtitle_mode:
            if abs(val - self._cfg.subtitle_overlay_opacity) >= 0.005:
                self._cfg.subtitle_overlay_opacity = val
                self.prefsChanged.emit()
                self._opacity_save_timer.start()
            return
        if abs(val - self._cfg.overlay_opacity) >= 0.005:
            self._cfg.overlay_opacity = val
            self.prefsChanged.emit()
            self._opacity_save_timer.start()

    @Slot()
    def toggleFontAutoFit(self) -> None:
        if self._cfg.subtitle_mode:
            self._cfg.subtitle_font_auto_fit = not bool(self._cfg.subtitle_font_auto_fit)
        else:
            self._cfg.font_auto_fit = not bool(self._cfg.font_auto_fit)
        self._cfg.save()
        self.prefsChanged.emit()

    @Slot(int)
    def setQuickMaxVisibleLines(self, lines: int) -> None:
        n = int(lines)
        if self._cfg.subtitle_mode:
            n = max(1, min(3, n))
            if n != int(self._cfg.subtitle_max_visible_lines):
                self._cfg.subtitle_max_visible_lines = n
                self._model.set_max_items(self._active_max_lines())
                self._cfg.save()
                self.prefsChanged.emit()
        else:
            n = max(1, min(8, n))
            if n != int(self._cfg.max_visible_lines):
                self._cfg.max_visible_lines = n
                self._model.set_max_items(self._active_max_lines())
                self._cfg.save()
                self.prefsChanged.emit()

    def _commit_live_cfg(self) -> None:
        """工具列即時調整（停頓／原文週期）去抖動後存檔並推送至背景管線（不重啟音訊）。"""
        self._cfg.save()
        self.config_updated.emit(copy.deepcopy(self._cfg))

    @Slot(int)
    def setVadSilenceMs(self, ms: int) -> None:
        v = int(round(max(250, min(3000, int(ms))) / 50.0) * 50)
        if v != int(self._cfg.vad_silence_ms):
            self._cfg.vad_silence_ms = v
            self.prefsChanged.emit()
            self._live_cfg_timer.start()

    @Slot(float)
    def setInterimInterval(self, seconds: float) -> None:
        v = round(max(0.5, min(4.0, float(seconds))), 2)
        if abs(v - float(self._cfg.interim_interval_s)) > 1e-6:
            self._cfg.interim_interval_s = v
            self.prefsChanged.emit()
            self._live_cfg_timer.start()

    @Slot(int)
    def ensureCinemaHeight(self, need_h: int) -> None:
        """v3.13：電影模式手動字級（自適應關閉）＝以字型為主，字放不下時視窗往下長高（貼螢幕底邊就往上長，不超出螢幕）。
        只長不縮：使用者自己拉小的視窗，下一句放得下就不動。"""
        w = self._window
        if w is None or not self._cfg.subtitle_mode or self._cfg.subtitle_font_auto_fit:
            return
        g = w.geometry()
        scr = w.screen() or QGuiApplication.screenAt(g.center()) or QGuiApplication.primaryScreen()
        if scr is None:
            return
        avail = scr.availableGeometry()
        new_h = min(int(need_h), avail.height())
        if new_h <= g.height():
            return
        y = g.y()
        bottom = avail.y() + avail.height()
        if y + new_h > bottom:
            y = max(avail.y(), bottom - new_h)
        _log.info("cinema window grows to fit manual font: %d -> %d px", g.height(), new_h)
        w.setGeometry(g.x(), y, g.width(), new_h)

    @Slot(int)
    def setSubtitleFontPx(self, px: int) -> None:
        v = max(12, min(64, int(px)))
        changed = v != int(self._cfg.subtitle_font_px)
        if self._cfg.subtitle_font_auto_fit:
            self._cfg.subtitle_font_auto_fit = False  # 手動字級需關閉自適應才會生效
            changed = True
        if changed:
            self._cfg.subtitle_font_px = v
            self._cfg.save()
            self.prefsChanged.emit()

    @Slot(int)
    def setNormalFontPx(self, px: int) -> None:
        """v3.26：一般模式工具列的字級輸入（跟電影模式的規則一樣：手動指定就關掉這個模式的自適應；不動電影模式的字級）。"""
        v = max(12, min(64, int(px)))
        changed = v != int(getattr(self._cfg, "normal_font_px", 0) or 0)
        if self._cfg.font_auto_fit:
            self._cfg.font_auto_fit = False
            changed = True
        if changed:
            self._cfg.normal_font_px = v
            self._cfg.save()
            self.prefsChanged.emit()

    @Slot(str)
    def setSubtitleFontFamily(self, family: str) -> None:
        fam = (family or "").strip()
        val = "" if fam == DEFAULT_SUBTITLE_FONT else fam
        if val != self._cfg.subtitle_font_family:
            self._cfg.subtitle_font_family = val
            self._cfg.save()
            self.prefsChanged.emit()

    @Slot()
    def toggleShowOriginal(self) -> None:
        """v3.13：工具列／右上角「原文」快速開關（與設定的「同時顯示原文與譯文對照」同一個設定）。"""
        self._cfg.show_original = not bool(self._cfg.show_original)
        _log.info("UI show_original -> %s", self._cfg.show_original)
        self._cfg.save()
        self.prefsChanged.emit()
        self.state_changed.emit()

    @Slot()
    def toggleReadingGuide(self) -> None:
        """v3.26：兩種模式工具列的「導讀」按鈕（跟設定的「原文顏色導讀」是同一個設定）。
        背景管線要跟著知道（開著才向 Whisper 要詞時間，鐵則 U19），所以推送設定；不重啟音訊、不動其他設定。"""
        self._cfg.source_reading_guide = not bool(getattr(self._cfg, "source_reading_guide", False))
        _log.info("UI source_reading_guide -> %s", self._cfg.source_reading_guide)
        self.prefsChanged.emit()
        self.state_changed.emit()
        self._commit_live_cfg()

    # --- v3.23 電影模式：超過 N 秒沒有下一句，字幕自動消失 ---
    def _auto_clear_on(self) -> bool:
        return bool(self._cfg.subtitle_mode) and bool(getattr(self._cfg, "subtitle_auto_clear", False))

    def _arm_auto_clear(self) -> None:
        if self._auto_clear_on():
            secs = max(2.0, min(60.0, float(getattr(self._cfg, "subtitle_auto_clear_s", 6.0) or 6.0)))
            self._auto_clear_timer.start(int(secs * 1000))
        else:
            self._auto_clear_timer.stop()

    def _auto_clear_now(self) -> None:
        if self._disposed or not self._auto_clear_on():
            return
        if self._model.visible_unfinished():
            # v3.37（#60）：還在等定稿或譯文的那句不藏。以前從「最後一次更新」起算，譯文晚到超過秒數（例如本機 LLM
            # 久沒用要重新載入、線上翻譯慢）時卡片先被藏起來，譯文到了也不會再出現，看起來像第一句被跳過。
            # 不重新計時：定稿或譯文送到時 on_subtitle_update 會從那時起算。
            return
        self._model.hide_visible()  # v3.24：只藏字幕（U22），辨識、翻譯、逐字稿、排隊全部照常
        if self._model.visible_count() > 0:  # 排隊中還沒顯示的那句放上來了 → 它也照樣計時
            self._arm_auto_clear()
        self.state_changed.emit()

    @Property(int, notify=cardsChanged)
    def visibleCardCount(self) -> int:
        """v3.24：畫面上看得到的字幕卡數（自動消失藏起來的不算；空白提示看這個）。"""
        return self._model.visible_count()

    @Property(bool, notify=prefsChanged)
    def autoClearOn(self) -> bool:
        return bool(getattr(self._cfg, "subtitle_auto_clear", False))

    @Property(str, notify=prefsChanged)
    def autoClearLabel(self) -> str:
        secs = float(getattr(self._cfg, "subtitle_auto_clear_s", 6.0) or 6.0)
        n = f"{secs:g}"
        return i18n.t(f"⏲ {n} 秒消失：開") if self.autoClearOn else i18n.t(f"⏲ {n} 秒消失：關")

    @Slot()
    def toggleAutoClear(self) -> None:
        self._cfg.subtitle_auto_clear = not bool(getattr(self._cfg, "subtitle_auto_clear", False))
        _log.info("UI subtitle_auto_clear -> %s", self._cfg.subtitle_auto_clear)
        self._cfg.save()
        self._arm_auto_clear()
        self.prefsChanged.emit()
        self.state_changed.emit()

    @Slot()
    def toggleShowSpeakerName(self) -> None:
        if self._cfg.subtitle_mode:
            self._cfg.subtitle_show_speaker_name = not bool(self._cfg.subtitle_show_speaker_name)
        else:
            self._cfg.show_speaker_name = not bool(self._cfg.show_speaker_name)
        self._cfg.save()
        self.prefsChanged.emit()

    @Slot()
    def toggleSubtitleToolbarVisible(self) -> None:
        self._cfg.subtitle_toolbar_visible = not bool(self._cfg.subtitle_toolbar_visible)
        self._cfg.save()
        self._sync_tray_actions()
        self.prefsChanged.emit()

    @Slot(bool)
    def setWindowMaximized(self, is_max: bool) -> None:
        if bool(is_max) != bool(self._cfg.window_maximized):
            self._cfg.window_maximized = bool(is_max)
            self._cfg.save()

    @Slot(str, str)
    def quickAddTerm(self, original: str, translation: str) -> None:
        """右鍵字幕卡片：以該句原文拆詞供點選。"""
        self._open_quick_term(original, translation, "")

    def build_card_menu(self, utt_id: int, original: str, translation: str, live: bool) -> QMenu:
        """v3.15 右鍵字幕卡的輕量選單（開會時不用打字：點一下 👍／👎 記下來，會後校對優先看 👎 的句子）。"""
        _, _, _, _, ui_px = self._cfg.effective_fonts()
        menu = QMenu()
        menu.setStyleSheet(build_dialog_stylesheet(self._cfg.theme_skin, ui_px))
        up = menu.addAction(i18n.t("👍 翻得好"))
        down = menu.addAction(i18n.t("👎 翻得不好（會後校對優先看）"))
        menu.addSeparator()
        fix = menu.addAction(i18n.t("✏ 修正這句…（講完才能改）" if live else "✏ 修正這句…"))
        fix.setEnabled(not live)
        term = menu.addAction(i18n.t("📘 加入專有名詞…"))
        menu.addSeparator()  # v3.19：複製這句
        copies = []
        for name, label, mode in (("copyOriginal", "📋 複製原文", "original"), ("copyTranslation", "📋 複製譯文", "translation"),
                                  ("copyBilingual", "📋 複製雙語", "bilingual")):
            act = menu.addAction(i18n.t(label))
            act.setObjectName(name)
            act.triggered.connect(lambda _c=False, m=mode: self.copySentence(original, translation, m))
            copies.append(act)
        if not (translation or "").strip() or same_text(original, translation):
            copies[1].setEnabled(bool((translation or "").strip()))
            copies[2].setEnabled(False)
        up.setObjectName("markUp")
        down.setObjectName("markDown")
        fix.setObjectName("fixSentence")
        term.setObjectName("addTerm")
        up.triggered.connect(lambda: self.rateSentence(utt_id, "up", original, translation, live))
        down.triggered.connect(lambda: self.rateSentence(utt_id, "down", original, translation, live))
        fix.triggered.connect(lambda: self.correctSentence(utt_id, original, translation))
        term.triggered.connect(lambda: self._open_quick_term(original, translation, ""))
        if self._cfg.voice_out_enabled:  # v3.21 念給對方聽：譯文（或原文）是英文才能念
            speak_text = translation if voice_out.is_english_line(translation) else (
                original if voice_out.is_english_line(original) else "")
            menu.addSeparator()
            speak = menu.addAction(i18n.t("🔊 念給對方聽（英文語音）"))
            speak.setObjectName("speakSentence")
            speak.setEnabled(bool(speak_text) and not live)
            speak.triggered.connect(lambda: self.speakSentence(speak_text))
        return menu

    def copySentence(self, original: str, translation: str, mode: str) -> None:
        """v3.19 字幕卡右鍵「複製原文／譯文／雙語」。"""
        from .transcript_store import card_text

        text = card_text(original, translation, mode)
        if text:
            QApplication.clipboard().setText(text)
            self._status_text = i18n.t("📋 已複製")
            self.state_changed.emit()

    @Slot(int, str, str, bool)
    def cardMenu(self, utt_id: int, original: str, translation: str, live: bool) -> None:
        if self._disposed:
            return
        menu = self.build_card_menu(int(utt_id), original, translation, bool(live))
        menu.aboutToHide.connect(menu.deleteLater)
        self._card_menu = menu  # 留住參照，避免選單還開著就被回收
        menu.popup(QCursor.pos())

    @Slot(int, str, str, str, bool)
    def rateSentence(self, utt_id: int, rating: str, original: str, translation: str, live: bool) -> None:
        if rating not in ("up", "down"):
            return
        self.mark_requested.emit(int(utt_id), rating, original, translation, bool(live))
        self._status_text = "👍 已記下" if rating == "up" else "👎 已標記，會後校對會優先看這句"
        self.state_changed.emit()

    @Slot(int, str, str)
    def correctSentence(self, utt_id: int, original: str, translation: str) -> None:
        """v3.15 右鍵字幕卡片：修正這句（原文／譯文），勾選要記住的修正，之後自動套用。"""
        if self._disposed or getattr(self, "_correct_open", False):
            return
        self._correct_open = True
        try:
            from .correction_dialog import CorrectionDialog

            _, _, _, _, ui_px = self._cfg.effective_fonts()

            def apply(new_orig: str, new_tr: str, learned: list) -> None:
                self._model.correct_text(int(utt_id), new_orig, new_tr)
                if learned:
                    self._status_text = f"🧠 已記住 {len(learned)} 項修正，之後會自動套用"
                    self.state_changed.emit()

            dlg = CorrectionDialog(
                learning.shared(), original, translation, apply,
                on_add_term=lambda o, t: self._open_quick_term(o, t, ""),
                stylesheet=build_dialog_stylesheet(self._cfg.theme_skin, ui_px),
            )
            dlg.exec()
            dlg.deleteLater()
        finally:
            self._correct_open = False

    @Slot()
    def openQuickTerm(self) -> None:
        """Ctrl+Alt+G／系統匣：剪貼簿若是短詞就預填，並帶入最新一句字幕供點選。"""
        clip = (QApplication.clipboard().text() or "").strip()
        preset = clip if 0 < len(clip) <= 40 and "\n" not in clip else ""
        original, translation = self._latest_final_pair()
        self._open_quick_term(original, translation, preset)

    def _latest_final_pair(self) -> tuple:
        # 新句子插在最前面（index 0）：由前往後找才是最新一句（v3.13 以前倒著找，抓到畫面上最舊的一句）
        for item in list(getattr(self._model, "_items", [])):
            if item.is_final and item.original:
                return item.original, item.translation
        return "", ""

    def _open_quick_term(self, original: str, translation: str, preset: str) -> None:
        if self._disposed or getattr(self, "_quick_term_open", False):
            return
        self._quick_term_open = True
        try:
            _, _, _, _, ui_px = self._cfg.effective_fonts()
            dlg = QuickTermDialog(
                self._cfg.glossary,
                self._add_glossary_term,
                original=original,
                translation=translation,
                preset_term=preset,
                stylesheet=build_dialog_stylesheet(self._cfg.theme_skin, ui_px),
                on_misheard=self._learn_misheard,
                target_lang=self._cfg.target_language,
                recent_texts=list(self._recent_originals),
                dict_host=_TermDictHost(self),
            )
            dlg.exec()
            dlg.deleteLater()
        finally:
            self._quick_term_open = False

    def _learn_misheard(self, variants: list, term: str) -> None:
        """v3.15 快速加詞「常誤聽為」→ 辨識修正（之後辨識出這些寫法自動改成專有名詞）。"""
        n = learning.shared().learn([learning.Change("asr_fixes", v, term) for v in variants])
        if n:
            self._status_text = f"🧠 已記住 {n} 個常誤聽的寫法 → {term}"
            self.state_changed.emit()

    def _add_glossary_term(self, term: str, value: str) -> None:
        self._cfg.glossary[term] = value
        self._cfg.save()
        self.config_updated.emit(copy.deepcopy(self._cfg))
        _log.info("Glossary term added via quick add (total %d)", len(self._cfg.glossary))
        shown = term if value == term else f"{term} → {value}"
        self._status_text = f"📘 已加入專有名詞：{shown}"
        self.state_changed.emit()

    @Slot()
    def openTermPrep(self) -> None:
        """v3.42 會前一鍵備詞：從議程、簡報、會議邀請找人名／產品名／縮寫，勾選後加入專有名詞。"""
        if self._disposed or getattr(self, "_term_prep_open", False):
            return
        from . import ui_async
        from .term_prep_dialog import TermPrepDialog

        self._term_prep_open = True
        try:
            _, _, _, _, ui_px = self._cfg.effective_fonts()
            dlg = TermPrepDialog(
                self._cfg.glossary,
                self._add_prepared_terms,
                stylesheet=build_dialog_stylesheet(self._cfg.theme_skin, ui_px),
                run_off_ui=ui_async.run_off_ui,
                on_deck=self.start_deck_preview,
            )
            self._term_prep_dialog = dlg  # 測試用
            dlg.exec()
            dlg.deleteLater()
        finally:
            self._term_prep_open = False
            self._term_prep_dialog = None

    def _add_prepared_terms(self, items: list) -> int:
        """會前備詞勾選的詞：排到詞彙表最前面（語音辨識只參考前 24 個），已有的詞保留使用者的寫法。"""
        from . import term_prep

        self._cfg.glossary, added = term_prep.merge_glossary(self._cfg.glossary, items)
        self._cfg.save()
        self.config_updated.emit(copy.deepcopy(self._cfg))
        _log.info("Glossary terms added via meeting prep: %d new, %d ticked (total %d)", added, len(items), len(self._cfg.glossary))
        self._status_text = f"📘 已加入 {added} 個專有名詞（會前備詞）"
        self.state_changed.emit()
        return added

    @Slot()
    def openReport(self) -> None:
        _, _, _, _, ui_px = self._cfg.effective_fonts()
        grab = (lambda: self._window.grabWindow()) if self._window is not None else None
        dlg = ReportDialog(
            self._cfg,
            stylesheet=build_dialog_stylesheet(self._cfg.theme_skin, ui_px),
            backend_label=self._backend_info,
            grab_overlay=grab,
        )
        dlg.exec()
        dlg.deleteLater()

    @Slot()
    def openDiagnostics(self) -> None:
        _, _, _, _, ui_px = self._cfg.effective_fonts()
        dlg = DiagnosticsDialog(self._cfg, ui_font_px=ui_px)
        dlg.exec()
        dlg.deleteLater()

    # --- v3.23 隱藏時省電：視窗看不到時暫停暫時辨識，恢復時接上並提示隱藏期間的句子 ---
    def _on_window_visibility(self, vis) -> None:
        active = vis not in (QWindow.Visibility.Hidden, QWindow.Visibility.Minimized)
        if self._disposed or active == self._display_active:
            return
        self._display_active = active
        self.display_active_changed.emit(active)
        if not active:
            self._hidden_missed = 0
            self._hidden_first_block = -1
            self._missed_chip = 0
        else:
            self._model.catch_up()
            # 隱藏期間的句子比畫面上留的多才提示（全都還在畫面上就不打擾）
            self._missed_chip = self._hidden_missed if self._hidden_missed > self._active_max_lines() else 0
            if self._screen_dirty:  # v3.71.1 (#83)：藏著的時候螢幕變了 → 出現時對齊
                self._on_display_event("shown")
        self.state_changed.emit()

    @Property(str, notify=state_changed)
    def hiddenMissedText(self) -> str:
        n = getattr(self, "_missed_chip", 0)
        return i18n.t(f"隱藏期間 {n} 句・查看") if n else ""

    @Slot()
    def showHiddenMissed(self) -> None:
        first = getattr(self, "_hidden_first_block", -1)
        self._missed_chip = 0
        self.state_changed.emit()
        self._drawer.show()
        self._drawer.raise_()
        if first >= 0:
            self._drawer.scroll_to_block(first)

    @Slot()
    def dismissHiddenMissed(self) -> None:
        self._missed_chip = 0
        self.state_changed.emit()

    @Slot()
    def toggleDrawer(self) -> None:
        if self._drawer.isVisible():
            self._drawer.hide()
        else:
            self._drawer.show()
            self._drawer.raise_()

    def _apply_new_config(self, new_cfg: AppConfig) -> None:
        old_sub_mode = bool(self._cfg.subtitle_mode)
        old_audio_mode = self._cfg.audio_mode
        old_hotkeys = hk.merged(self._cfg.hotkeys)
        self._opacity_save_timer.stop()
        font_keys = ("font_mode", "font_global_scale", "font_size_zh", "font_size_orig")
        fonts_changed = any(getattr(self._cfg, k) != getattr(new_cfg, k) for k in font_keys)
        self._cfg = copy.deepcopy(new_cfg)
        if fonts_changed:
            self._cfg.normal_font_px = 0  # v3.26：設定頁改了字體大小 → 照設定的（工具列手動字級不再蓋過它）
        self._on_audio_mode_switched(old_audio_mode, self._cfg.audio_mode)
        self._cfg.save()
        self._igpu_need_dismissed = False
        if self._cfg.whisper_device == "igpu":
            from . import igpu_asr

            if igpu_asr.crash_count() > 0:  # 之前因為連續當機停用：使用者在設定重新選了內顯＝再試一次
                igpu_asr.retry()
        if hk.merged(self._cfg.hotkeys) != old_hotkeys and not getattr(self, "_settings_open", False):
            failed = self._register_hotkeys()
            if failed:
                self._notify_hotkey_failures(failed)
        self._model.set_max_items(self._active_max_lines())
        self._arm_auto_clear()
        self._model.set_pacing(self._cfg.display_pace_dwell, self._cfg.display_merge_short)
        self._peer_apply_cfg()
        self._detected_lang = (self._cfg.source_language or "auto").upper()
        self._refresh_dialogs_theme()
        self._reapply_win32_styles()
        self._sync_tray_actions()
        self.config_updated.emit(copy.deepcopy(self._cfg))
        self.prefsChanged.emit()
        if old_sub_mode != bool(self._cfg.subtitle_mode):
            self._apply_window_mode_geometry()
        self._sync_voice_out()
        self._sync_meeting_watch()
        self._sync_keep_awake()
        self._igpu_hint_check()
        self.state_changed.emit()

    # ---- v3.71 翻譯中不讓電腦睡眠 ----
    def _sync_keep_awake(self) -> None:
        """設定開著而且正在監聽才擋睡眠／關螢幕；其他情況（停止、強制中斷、取消勾選、結束程式）都放掉。狀態改變時才呼叫，不輪詢。"""
        ka = getattr(self, "_keep_awake", None)
        if ka is None:
            return
        want = bool(getattr(self._cfg, "keep_awake_listening", False)) and bool(self._is_running) and not self._disposed
        ka.hold(want)

    # ---- v3.45 開會自動開始 ----
    def _sync_meeting_watch(self) -> None:
        """設定開著就看 Teams 用不用麥克風（登錄變更通知，不輪詢）；關了就停掉。"""
        want = bool(getattr(self._cfg, "auto_start_meeting", False)) and not self._disposed
        if want and self._mic_watch is None:
            self._auto_meeting = meeting_watch.AutoMeeting()
            self._mic_watch = meeting_watch.MicWatcher(self._meeting_mic_sig.emit)
            ok = self._mic_watch.start()
            _log.info("Meeting auto-start watcher %s", "on" if ok else "unavailable")
        elif not want and self._mic_watch is not None:
            self._mic_watch.stop()
            self._mic_watch = None
            _log.info("Meeting auto-start watcher off")

    def _on_meeting_mic(self, in_use: bool) -> None:
        if self._disposed:
            return
        delay = self._auto_meeting.mic(in_use)
        _log.info("Teams microphone %s", "in use" if in_use else "released")
        if delay is not None:
            QTimer.singleShot(int(delay * 1000) + 60, self._auto_meeting_check)

    def _auto_meeting_check(self) -> None:
        if self._disposed:
            return
        act = self._auto_meeting.decide(bool(getattr(self._cfg, "auto_start_meeting", False)) and self._mic_watch is not None,
                                        self._is_running, self._is_ready and not self._is_busy and not self._update_installing())
        if not act:
            return
        _log.info("Meeting auto-%s", act)
        self._auto_toggling = True
        try:
            self.toggleRunning()
        finally:
            self._auto_toggling = False
        self._status_text = ("🎙 偵測到 Teams 會議，自動開始監聽（設定可以關掉）" if act == "start"
                             else "🎙 Teams 會議結束，自動停止，逐字稿已存好")
        self.state_changed.emit()
        if act == "stop":
            self.notify_tray(i18n.t("會議結束"), i18n.t("Teams 會議結束，自動停止，逐字稿已存好"))

    # ---- v3.29 內顯語音辨識加速包（鐵則 U27：提示寫清楚大小，使用者按了才下載；「不用了」記住不再問） ----
    def _want_cuda_hint(self, mgr) -> bool:
        """v4.0：開始監聽了、用 CPU 跑，而這台有 NVIDIA 顯示卡、只差加速包。設定指定「強制 GPU」時「不用了」只管這一次。"""
        from . import cuda_pack

        cfg = self._cfg
        if cfg.whisper_device not in ("auto", "cuda") or not self._is_running or "ASR: CPU" not in self._backend_info:
            return False
        if self._igpu_need_dismissed or (cfg.cuda_hint_off and cfg.whisper_device != "cuda"):
            return False
        if mgr.is_installed(cuda_pack.PACK_ID) or mgr.is_downloading(cuda_pack.PACK_ID):
            return False
        if self._cuda_offer_ok is None:
            self._cuda_offer_ok = cuda_pack.should_offer()
        return self._cuda_offer_ok

    def _igpu_hint_check(self) -> None:
        from . import igpu_asr

        self._weak_lang_check(self._cfg.source_language)

        cfg = self._cfg
        want = ""
        if cfg.asr_provider == "local_whisper" and cfg.whisper_compute_type != "ultra_low_mem":
            mgr = self._ensure_offline_mgr()
            if self._want_cuda_hint(mgr):
                want = "cuda"
            elif not mgr.is_installed(igpu_asr.PACK_ID) and not mgr.is_downloading(igpu_asr.PACK_ID):
                if cfg.whisper_device == "igpu":
                    want = "" if self._igpu_need_dismissed else "need"
                elif not cfg.igpu_hint_off and self._is_running and "ASR: CPU" in self._backend_info:
                    if self._igpu_offer_ok is None:
                        self._igpu_offer_ok = igpu_asr.should_offer()
                    want = "offer" if self._igpu_offer_ok else ""
        if want != self._igpu_hint:
            self._igpu_hint = want
            if want:
                _log.info("ASR acceleration pack hint shown (%s)", want)
            self.state_changed.emit()

    WEAK_LANG_TEXT = {
        "ar": "目前的語音模型聽阿拉伯文常常聽錯，譯文也會跟著錯。要聽得準，請在有 NVIDIA 顯示卡的電腦上用 large-v3-turbo，或到設定改用雲端辨識",
        "th": "目前的語音模型聽泰文常常聽錯，譯文也會跟著錯。要聽得準，請在有 NVIDIA 顯示卡的電腦上用 large-v3-turbo，或到設定改用雲端辨識",
    }

    def _weak_lang_check(self, lang: str) -> bool:
        """v4.0.11：開始監聽了，來源（或自動偵測聽到的）是阿拉伯文或泰文、語音模型又小 → 提醒一次聽不準。只講，不改設定（U1）。"""
        from .vad_asr import weak_asr_language

        langs = [lang, self._cfg.target_language] if two_way.is_two_way(self._cfg) else [lang]  # 雙向對話：我說的是目標語言
        for low in (str(x or "").lower() for x in langs):
            text = self.WEAK_LANG_TEXT.get(low)
            if text and self._is_running and not self._disposed and weak_asr_language(low, self._backend_info, self._cfg):
                return self.show_notice("weak_lang", text)
        return False

    # ---- v3.47 通知列（資源及格線、本機 LLM 沒開）----
    NOTICE_ACTIONS = {"prepare_failed": "再試一次", "resource": "改成省資源設定", "llm_down": "改用智慧自動", "crashed": "回報問題", "hotkey": "換成沒被占用的組合",
                      "battery": "改成省電設定", "video_resume": "接著做", "deck_done": "打開", "deck_cloud": "送到網路翻譯", "sensitivity": "改成「中」"}
    SENSITIVITY_HINT = ("語者靈敏度設成「高」：開會時同一個人常被分成好幾位語者，名字也比較對不上。"
                        "改成「中」比較不會分錯（設定的「音訊、辨識與語者」可以改回）")

    @Slot(bool)
    def on_teams_call(self, in_call: bool) -> None:
        """v3.72：Teams 開始／停止用麥克風（pipeline.teams_call_changed）。"""
        self._in_teams_call = bool(in_call)
        if in_call:
            self._sensitivity_hint_check()

    def _sensitivity_hint_check(self) -> bool:
        """v3.72：語者靈敏度是使用者自己選的「高」——絕不自動改（U1）。Teams 通話中、正在翻譯時提一次，
        按「改成『中』」才改；「不用了」記住不再提。"""
        cfg = self._cfg
        if (self._disposed or not self._is_running or not getattr(self, "_in_teams_call", False)
                or getattr(cfg, "speaker_sensitivity", "medium") != "high" or getattr(cfg, "sensitivity_hint_off", False)
                or not (cfg.enable_speaker_diarization or cfg.capture_chat_speaker_names)
                or cfg.audio_mode == "microphone"):
            return False
        shown = self.show_notice("sensitivity", self.SENSITIVITY_HINT)
        if shown:
            _log.info("Speaker sensitivity hint shown (Teams call, sensitivity high)")
        return shown
    NOTICE_DISMISS = {"crashed": "知道了", "update_failed": "知道了", "settings_broken": "知道了", "model_replaced": "知道了", "prepare_failed": "知道了", "whats_new": "知道了", "deck_done": "知道了",
                      "weak_lang": "知道了"}

    def _on_power_kind(self, kind: str) -> None:
        """v3.55：插拔電源（WM_POWERBROADCAST PBT_APMPOWERSTATUSCHANGE，事件驅動，不輪詢）。每個頂層視窗都會收到，重複呼叫沒關係。"""
        if kind == "power_status":
            self._battery_check()

    def _battery_check(self) -> bool:
        """監聽中改用電池 → 通知列提一次「改成省電設定」（按了才改，U1）；插回電源時還沒按就收起來。
        已經是省電設定、按過「不用了」、桌機（沒有電池）都不提。實測（4 核 8 緒、沒有 NVIDIA）：CPU 辨識 2.44 → 1.82 顆、
        內顯辨識 1.17 → 0.75 顆，講完到譯文中位數不變，代價是講話中沒有橘色預覽。"""
        if self._disposed:
            return False
        state = perf_check.ON_BATTERY()
        if state is False and self._notice is not None and self._notice[0] == "battery":
            self._next_notice()  # 插回電源：不用再提
            return False
        if state is not True or not self._is_running or getattr(self._cfg, "battery_hint_off", False):
            return False
        changed = perf_check.lean_settings(copy.deepcopy(self._cfg))
        if not changed:
            return False
        shown = self.show_notice("battery", i18n.pick(perf_check.battery_hint_text(changed), perf_check.battery_hint_text(changed, zh=False)))
        if shown:
            _log.info("Battery hint shown (%d changes)", len(changed))
        return shown

    def _hotkey_conflict_notice(self, failed: List[str]) -> bool:
        """v3.53：啟動時快捷鍵被別的程式占用 → 通知列說一次（以前每次啟動都跳系統匣通知，這台累積 116 次），
        附「換成沒被占用的組合」（按了才改，U12）與「不用了」（記住這幾組，不再提）。"""
        dismissed = set(getattr(self._cfg, "hotkey_conflicts_dismissed", None) or [])
        new = [k for k in failed if k not in dismissed]
        if not new:
            return False
        merged = hk.merged(self._cfg.hotkeys)
        names = [i18n.t(hk.ACTION_LABELS.get(a, a)) for a, seq in merged.items() if seq in new]
        sep = "、" if i18n.is_cjk_ui() else ", "
        text = i18n.pick(f"{sep.join(new)}（{sep.join(names)}）被別的程式占用了，按了沒有作用；Windows 不會說是哪個程式",
                         f"{sep.join(new)} ({sep.join(names)}) is taken by another app, so it does nothing; Windows does not say which app")
        return self.show_notice("hotkey", text)

    def _fix_hotkey_conflicts(self, new_cfg) -> List[str]:
        """被占用的動作各換一組同一個鍵、沒被占用的組合（不撞到本程式其他動作）。回傳改成的組合。"""
        merged = hk.merged(new_cfg.hotkeys)
        user = dict(new_cfg.hotkeys or {})
        done = []
        for action, seq in merged.items():
            if not seq or seq not in self._hotkey_failures:
                continue
            alt = hk.suggest_free(seq, taken=[v for a, v in merged.items() if a != action])
            if alt:
                user[action] = alt
                merged[action] = alt
                done.append(alt)
        new_cfg.hotkeys = user
        return done

    def show_notice(self, kind: str, text: str) -> bool:
        """每種一次執行只提一次；使用者按「不用了」就收起來。已經有一個在顯示 → 排在後面。"""
        if self._disposed or kind in self._notice_shown:
            return False
        self._notice_shown.add(kind)
        if self._notice is not None:
            self._notice_queue.append((kind, text))
            return True
        self._notice = (kind, text)
        if kind not in ("whats_new",):
            self._status_text = text
        self.state_changed.emit()
        return True

    def _drop_notice(self, kind: str) -> None:
        """v4.0.10：這種提示已經沒有意義了 → 收掉（顯示中、排隊中都收），下次還可以再提。"""
        self._notice_shown.discard(kind)
        self._notice_queue = [n for n in self._notice_queue if n[0] != kind]
        if self._notice is not None and self._notice[0] == kind:
            self._next_notice()

    def _next_notice(self) -> None:
        self._notice = self._notice_queue.pop(0) if self._notice_queue else None
        self.state_changed.emit()

    def notify_last_run_abnormal(self, info: dict) -> None:
        """v3.47：上次沒有正常結束（閃退、Qt fatal、被強制關閉）→ 啟動時提示一次，可以直接回報。"""
        ver = str((info or {}).get("version") or "")
        name = f"EI{(' ' + ver) if ver else ''}"
        if (info or {}).get("crashed"):  # v3.71 (#82)：只有 crash_native.log 真的有那一場的閃退紀錄才說「閃退」
            text = f"上次 {name} 閃退了。按「回報問題」會附上紀錄（不含會議內容），幫我們找原因"
        else:
            text = (f"上次 {name} 沒有正常結束（沒有閃退紀錄：可能是被強制關閉、斷電或當住）。"
                    "按「回報問題」會附上紀錄（不含會議內容），幫我們找原因")
        self.show_notice("crashed", text)

    WHATS_NEW_TEXT_348 = ("新功能：📓 生詞本：開會時聽到較難的英文字會自動收集（附原句），"
                          "從系統匣「📓 生詞本」打開複習或匯出（只存在這台電腦）")
    WHATS_NEW_VERSION = "3.48"
    WHATS_NEW_TEXT = ("新功能：字幕翻錯或聽錯時，在字幕上按右鍵選「修正這句」，EI 會記住你的修正，"
                      "之後同樣的字會自動改好（只存在這台電腦）")

    def maybe_show_whats_new(self) -> bool:
        """v3.47：已安裝的人升級後第一次開啟介紹一次（只一次）；新安裝的人在設定精靈看過，不再跳。"""
        cfg = self._cfg
        if not getattr(cfg, "wizard_done", False) or getattr(cfg, "whats_new_seen", "") == self.WHATS_NEW_VERSION:
            return False
        seen_before = cfg.whats_new_seen
        cfg.whats_new_seen = self.WHATS_NEW_VERSION  # 跳過就算看過（只跳一次）
        try:
            cfg.save()
        except Exception:  # noqa: BLE001
            pass
        seen = _ver_tuple(seen_before or "0")
        news = [t for v, t in (("3.47", self.WHATS_NEW_TEXT), ("3.48", self.WHATS_NEW_TEXT_348)) if _ver_tuple(v) > seen]
        return self.show_notice("whats_new", "\n".join(news or [self.WHATS_NEW_TEXT_348]))

    @Slot(object)
    def on_perf_checked(self, s) -> None:
        over = perf_check.resource_over(s or {})
        if not over or getattr(self._cfg, "resource_hint_off", False):
            return
        gb = round(float(s.get("mem_peak_mb") or 0) / 1024.0, 1)
        self.show_notice("resource", f"這台電腦負擔偏重（開會時平均 {s.get('cpu_cores', 0)} 顆核心、記憶體最多 {gb} GB）："
                                     "可以改成省資源設定（語音辨識換小一點的模型、關掉翻譯預覽）")

    @Slot(str)
    def on_prepare_failed(self, message: str) -> None:
        """v4.0.3（#112）：準備失敗時「開始」是灰的，以前只能關掉重開。提示列放原因和「再試一次」，每次失敗都提。"""
        self._notice_shown.discard("prepare_failed")
        if self._notice is not None and self._notice[0] == "prepare_failed":
            self._notice = None
        self.show_notice("prepare_failed", message)

    def notify_update_failed(self, version: str) -> None:
        """v4.0.5（#125）：更新沒有成功、安裝程式已經把這一版放回來 → 重新開啟時說一次。"""
        if version:
            self.show_notice("update_failed", f"更新到 {version} 沒有成功，目前還是 {config_mod.APP_VERSION}。你的設定和紀錄都沒有變動")

    def notify_settings_broken(self) -> None:
        """v4.0.6（#129）：設定檔壞掉、換成了預設值 → 說一次，也說明翻譯先不上網。"""
        self.show_notice("settings_broken", "設定檔壞掉了，已換成預設值。翻譯先只用這台電腦上的，文字不會送到網路上；要用線上翻譯，請到 ⚙ 設定改")

    def notify_model_replaced(self) -> None:
        """v4.0.3（#108）：雲端廠商停用了設定裡的模型，載入設定時已換成新的 → 說一次。"""
        pair = config_mod.model_replaced
        if pair:
            config_mod.model_replaced = None
            self.show_notice("model_replaced", f"雲端翻譯的模型 {pair[0]} 已經停用（或即將停用），改用 {pair[1]}；可以到 ⚙ 設定改選別的模型")

    @Slot(str)
    def on_local_llm_down(self, name: str) -> None:
        """v3.47：選了 LM Studio／Ollama 但沒開 → 馬上講，附「改用智慧自動」（按了才切，U33）與「不用了」（這次執行不再提）。"""
        if getattr(self._cfg, "translator_provider", "") not in ("lm_studio", "ollama"):
            return
        self.show_notice("llm_down", f"{name} 沒有開：翻譯會失敗。請打開 {name} 並載入模型，或改用智慧自動")

    @Property(str, notify=state_changed)
    def noticeText(self) -> str:
        return i18n.t(self._notice[1]) if self._notice else ""

    @Property(str, notify=state_changed)
    def noticeAction(self) -> str:
        if not self._notice:
            return ""
        return i18n.t(self.NOTICE_ACTIONS.get(self._notice[0], ""))

    @Property(str, notify=state_changed)
    def noticeDismiss(self) -> str:
        return i18n.t(self.NOTICE_DISMISS.get(self._notice[0], "不用了") if self._notice else "不用了")

    @Slot()
    def acceptNotice(self) -> None:
        if not self._notice:
            return
        kind = self._notice[0]
        if kind == "prepare_failed":
            self._next_notice()
            self.prepare_requested.emit()
            return
        if kind == "crashed":
            self._next_notice()
            self.openReport()
            return
        if kind == "video_resume":
            self._notice = None
            self._next_notice()
            self._resume_videos()
            return
        if kind == "deck_cloud":
            self._drop_notice(kind)
            if self._deck_queue is not None:
                self._deck_queue.answer_cloud(True)
            return
        if kind == "deck_done":
            self._notice = None
            self._next_notice()
            if self._deck_last_out is not None:
                self._open_file(self._deck_last_out)
            return
        new = copy.deepcopy(self._cfg)
        if kind in ("resource", "battery"):
            changed = perf_check.lean_settings(new)
            word = "省電" if kind == "battery" else "省資源"
            sep = "、" if i18n.is_cjk_ui() else ", "
            items = sep.join(i18n.t(c) for c in changed)
            ew = "power-saving" if kind == "battery" else "lighter"
            self._status_text = (i18n.pick(f"已改成{word}設定：{items}（設定裡可以改回）", f"Switched to {ew} settings: {items} (you can change them back in Settings)")
                                 if changed else i18n.pick(f"已經是{word}設定了", f"Already using {ew} settings"))
        elif kind == "llm_down":
            new.translator_provider = "auto_best"
            self._status_text = "已改用智慧自動翻譯（設定裡可以改回）"
        elif kind == "sensitivity":
            new.speaker_sensitivity = "medium"
            self._status_text = "語者靈敏度已改成「中」（設定裡可以改回）"
        elif kind == "hotkey":
            done = self._fix_hotkey_conflicts(new)
            sep = "、" if i18n.is_cjk_ui() else ", "
            self._status_text = (i18n.pick(f"快捷鍵改成 {sep.join(done)}（設定的「快捷鍵」分頁可以再改）",
                                           f"Hotkeys changed to {sep.join(done)} (change them on the Hotkeys tab in Settings)")
                                 if done else i18n.pick("找不到沒被占用的組合，請到設定的「快捷鍵」分頁自己換一組",
                                                        "No free combination found; pick another on the Hotkeys tab in Settings"))
        else:
            self._next_notice()
            return
        self._notice = None
        self._apply_new_config(new)
        try:
            self._cfg.save()
        except Exception:  # noqa: BLE001
            _log.exception("Saving config after notice failed")
        self._next_notice()

    @Slot()
    def dismissNotice(self) -> None:
        if not self._notice:
            return
        if self._notice[0] == "deck_cloud":  # 不送：正在等的和後面排隊的都取消，什麼都沒送出
            self._drop_notice("deck_cloud")
            if self._deck_queue is not None:
                self._deck_queue.answer_cloud(False)
            self._video_status(i18n.pick("📖 中英對照已取消，接下來的文字沒有送出", "📖 Bilingual copy cancelled; the rest of the text was not sent"))
            return
        if self._notice[0] == "resource":
            self._cfg.resource_hint_off = True  # 記住：不再提
            try:
                self._cfg.save()
            except Exception:  # noqa: BLE001
                pass
        elif self._notice[0] == "sensitivity":
            self._cfg.sensitivity_hint_off = True  # 記住：不再提（靈敏度維持使用者選的）
            try:
                self._cfg.save()
            except Exception:  # noqa: BLE001
                pass
        elif self._notice[0] == "battery":
            self._cfg.battery_hint_off = True  # 記住：不再提
            try:
                self._cfg.save()
            except Exception:  # noqa: BLE001
                pass
        elif self._notice[0] == "video_resume":  # 不接著做：進度刪掉（下次不再問；影片還在，要做再拖進來）
            folder = self._video_resume_dir()
            for d in getattr(self, "_video_resume_items", None) or []:
                video_subs.drop_checkpoint(folder, Path(str(d["path"])))
            self._video_resume_items = []
        elif self._notice[0] == "hotkey":
            gone = list(getattr(self._cfg, "hotkey_conflicts_dismissed", None) or [])
            self._cfg.hotkey_conflicts_dismissed = gone + [k for k in self._hotkey_failures if k not in gone]
            try:
                self._cfg.save()
            except Exception:  # noqa: BLE001
                pass
        self._next_notice()  # llm_down：這次執行不再提（_notice_shown）

    @Property(str, notify=state_changed)
    def igpuHintText(self) -> str:
        from . import cuda_pack, igpu_asr

        if self._igpu_hint == "cuda":
            size = cuda_pack.CudaPack.download_mb()
            return i18n.t(f"這台有 NVIDIA 顯示卡，但語音辨識現在用 CPU 跑。下載加速包（約 {size:.0f} MB）就能改用顯示卡，比較快也比較準")
        mb = igpu_asr.IgpuPack.download_mb(igpu_asr.PACK_ID)
        if self._igpu_hint == "offer":
            return i18n.t(f"語音辨識現在用 CPU 跑。下載加速包（約 {mb:.0f} MB）可以改用內顯，CPU 空出來做別的事；不能用時會自動改回 CPU")
        if self._igpu_hint == "need":
            return i18n.t(f"推理裝置選了「內顯」，但加速包還沒下載（約 {mb:.0f} MB），現在先用 CPU")
        return ""

    @Property(str, notify=state_changed)
    def igpuHintAction(self) -> str:
        return i18n.t("下載並啟用") if self._igpu_hint in ("offer", "cuda") else (i18n.t("下載") if self._igpu_hint == "need" else "")

    @Slot()
    def acceptIgpuHint(self) -> None:
        from . import igpu_asr

        if not self._igpu_hint:
            return
        if self._igpu_hint == "cuda":  # 推理裝置本來就是自動／GPU，不用改設定
            from . import cuda_pack

            self._igpu_hint = ""
            if self.start_pack_download(cuda_pack.PACK_ID):
                self._status_text = "正在下載 NVIDIA 顯示卡加速包…（📦 離線包可以看進度）"
            self.state_changed.emit()
            return
        self._igpu_enable_after_dl = True
        self._igpu_hint = ""
        if self.start_pack_download(igpu_asr.PACK_ID):
            self._status_text = "正在下載內顯加速包…（📦 離線包可以看進度）"
        else:  # 已經裝好了（例如剛從 📦 清單裝完）：直接啟用
            self._on_pack_dl_finished(igpu_asr.PACK_ID, True)
        self.state_changed.emit()

    @Slot()
    def dismissIgpuHint(self) -> None:
        if self._igpu_hint == "offer":
            self._cfg.igpu_hint_off = True  # 記住：不再問
            self._cfg.save()
        elif self._igpu_hint == "cuda":
            self._cfg.cuda_hint_off = True
            self._cfg.save()
            self._igpu_need_dismissed = True
        elif self._igpu_hint == "need":
            self._igpu_need_dismissed = True
        self._igpu_hint = ""
        self.state_changed.emit()

    def _on_cuda_pack_finished(self, ok: bool, title: str) -> None:
        if not ok:
            self.notify_tray(i18n.t("顯示卡加速包下載失敗"), i18n.t(f"「{title}」下載失敗，可在 📦 離線包重試（照舊用 CPU）"))
            return
        self.notify_tray(i18n.t("顯示卡加速已就緒"), i18n.t("下次按「▶ 開始翻譯」就會改用顯示卡（正在翻譯的話，先停止再開始）"))

    def _on_igpu_pack_finished(self, pack_id: str, ok: bool, title: str) -> None:
        from . import igpu_asr

        if not ok:
            self._igpu_enable_after_dl = False
            self.notify_tray(i18n.t("內顯加速包下載失敗"), i18n.t(f"「{title}」下載失敗，可在 📦 離線包重試（語音辨識照舊用 CPU）"))
            return
        if pack_id == igpu_asr.PACK_ID and self._igpu_enable_after_dl:
            self._igpu_enable_after_dl = False
            if self._cfg.whisper_device != "igpu":
                self._cfg.whisper_device = "igpu"  # 使用者按的是「下載並啟用」
                self._cfg.save()
                self.config_updated.emit(copy.deepcopy(self._cfg))
                self.prefsChanged.emit()
            self.notify_tray(i18n.t("內顯辨識加速已就緒"), i18n.t("語音辨識改用內顯跑；不能用時會自動改回 CPU"))
        elif pack_id == igpu_asr.PACK_ID and self._cfg.whisper_device not in ("igpu", "auto"):
            self.notify_tray(i18n.t("內顯辨識加速已就緒"), i18n.t(f"「{title}」下載完成；到設定把「推理裝置」選「內顯」就會使用"))
        elif pack_id == igpu_asr.SMALL_PACK_ID and not igpu_asr.wants_small(self._cfg.whisper_model):
            self.notify_tray(i18n.t("內顯辨識加速已就緒"), i18n.t(f"「{title}」下載完成；到設定把語音模型選 small 就會使用"))
        else:
            self.notify_tray(i18n.t("內顯辨識加速已就緒"), i18n.t(f"「{title}」下載完成，下一句開始使用"))

    @Slot()
    def openSettings(self) -> None:
        if self._refuse_while_installing():
            return
        # 設定期間暫停全域快捷鍵，「快捷鍵」分頁才錄得到目前已使用的組合鍵。
        # v3.26（#50）：一定要在建設定視窗「之前」暫停——視窗建好時就會檢查每組能不能註冊，
        # 3.25 以前先建視窗才暫停，本程式自己正在用的組合鍵全被說成「已被其他程式占用」。
        before = hk.merged(self._cfg.hotkeys)
        self._settings_open = True
        self._unregister_hotkeys()
        dlg = None
        try:
            dlg = SettingsDialog(self._cfg)
            dlg.set_voice_hooks(self._voice_hooks())
            dlg.applied.connect(self._apply_new_config)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self._apply_new_config(dlg.build_updated_config())
        finally:
            self._settings_open = False
            failed = self._register_hotkeys()
            if failed and hk.merged(self._cfg.hotkeys) != before:
                self._notify_hotkey_failures(failed)
        rerun = bool(getattr(dlg, "rerun_wizard", False))
        update = getattr(dlg, "update_requested", None) or self._update_after_settings
        self._update_after_settings = None
        dlg.deleteLater()
        if update is not None:
            QTimer.singleShot(0, lambda: self.open_update_dialog(update))
        if rerun:
            QTimer.singleShot(0, lambda: self.openFirstRunWizard(False))

    def _ensure_offline_mgr(self):
        if self._offline_mgr is None:
            from .offline_nmt import OfflineNmtManager

            self._offline_mgr = OfflineNmtManager()
        return self._offline_mgr

    def start_pack_download(self, pack_id: str, on_update=None) -> bool:
        """在背景下載離線語言包；完成或失敗時以系統匣通知（精靈關閉後仍會繼續）。"""
        mgr = self._ensure_offline_mgr()
        if mgr.is_installed(pack_id):
            return False

        def _cb() -> None:
            if on_update is not None:
                try:
                    on_update()
                except Exception:
                    pass
            if not self._disposed:
                try:
                    self._pack_dl_progress.emit()
                except RuntimeError:
                    pass

        def _worker() -> None:
            ok = False
            try:
                ok = mgr.download_pack(pack_id, on_update=_cb)
            except Exception as exc:
                _log.warning("Offline pack download %s error: %s", pack_id, exc)
            finally:
                if not self._disposed:
                    try:
                        self._pack_dl_finished.emit(pack_id, bool(ok))
                    except RuntimeError:
                        pass

        _log.info("Background offline pack download: %s", pack_id)
        threading.Thread(target=_worker, name=f"DL-{pack_id}", daemon=True).start()
        return True

    def _on_pack_dl_progress(self) -> None:
        dlg = self._offline_packs_dlg
        if dlg is not None and dlg.isVisible():
            dlg.refresh_rows()

    def _on_pack_dl_finished(self, pack_id: str, ok: bool) -> None:
        from .offline_nmt import pack_spec

        mgr = self._ensure_offline_mgr()
        spec = pack_spec(pack_id)
        title = spec.title if spec else pack_id
        is_dict = spec is not None and spec.kind == "dict"  # v3.26 辭典包不是翻譯包，通知的說法不同
        if spec is not None and spec.kind in ("asr", "cuda"):  # v3.29 內顯辨識加速包、v4.0 NVIDIA 加速包
            done = bool(ok or mgr.is_installed(pack_id))
            if done:
                _log.info("Offline pack ready: %s", pack_id)
            else:
                _log.warning("Offline pack download failed: %s", pack_id)
            if spec.kind == "cuda":
                self._on_cuda_pack_finished(done, title)
            else:
                self._on_igpu_pack_finished(pack_id, done, title)
            self._on_pack_dl_progress()
            self._igpu_hint_check()
            self.state_changed.emit()
            return
        if ok or mgr.is_installed(pack_id):
            _log.info("Offline pack ready: %s", pack_id)
            if is_dict:
                self.notify_tray(i18n.t("本機辭典已就緒"), i18n.t(f"「{title}」下載完成，加專有名詞時可以不連網查譯名"))
            else:
                self.notify_tray(i18n.t("離線翻譯包已就緒"), i18n.t(f"「{title}」下載完成，斷網時也能翻譯"))
        else:
            row = next((p for p in mgr.list_packs() if p["pack_id"] == pack_id), None)
            if row is not None and "失敗" in row["status_text"]:
                _log.warning("Offline pack download failed: %s (%s)", pack_id, row["status_text"])
                if is_dict:
                    self.notify_tray(i18n.t("本機辭典下載失敗"), i18n.t(f"「{title}」下載失敗，可在 📦 離線包重試（仍可線上查譯名）"))
                else:
                    self.notify_tray(i18n.t("離線翻譯包下載失敗"), i18n.t(f"「{title}」下載失敗，可在 📦 離線包重試（不影響線上翻譯）"))
        self._on_pack_dl_progress()
        self.state_changed.emit()

    @Slot()
    def openFirstRunWizard(self, first_run: bool = False) -> None:
        """首次啟動精靈（新安裝自動顯示；設定與系統匣可重新執行）。"""
        from .first_run_wizard import FirstRunWizard

        if self._disposed or getattr(self, "_wizard_open", False):
            return
        self._wizard_open = True
        try:
            _, _, _, _, ui_px = self._cfg.effective_fonts()
            dlg = FirstRunWizard(
                self._cfg,
                offline_mgr=self._ensure_offline_mgr(),
                start_download=self.start_pack_download,
                on_ui_language=self.setUiLanguage,
                stylesheet=build_dialog_stylesheet(self._cfg.theme_skin, ui_px),
                skin_id=self._cfg.theme_skin,
                first_run=first_run,
            )
            dlg.exec()
            new_cfg = dlg.result_config()
            dlg.deleteLater()
            if new_cfg is not None:
                # 精靈開啟期間可能切換過介面語言：以目前設定為準
                new_cfg.ui_language = self._cfg.ui_language
                self._apply_new_config(new_cfg)
                if new_cfg.usage_mode:
                    self._status_text = "✅ 設定完成，按 ▶ 開始翻譯"
                    self.state_changed.emit()
        finally:
            self._wizard_open = False

    @Slot()
    def minimizeWindow(self) -> None:
        if self._window is not None:
            self._window.showMinimized()

    @Slot()
    def toggleMaximize(self) -> None:
        if self._window is None:
            return
        if self._window.visibility() == QQuickWindow.Visibility.Maximized:
            self._window.showNormal()
        else:
            self._window.showMaximized()
        QTimer.singleShot(30, self._reapply_win32_styles)

    @Slot()
    def requestClose(self) -> None:
        if self._window is None:
            return
        self._flush_geometry()
        action = self._cfg.close_action
        if action == "minimize_tray":
            self._window.hide()
            return
        if action == "exit":
            QApplication.quit()
            return

        _, _, _, _, ui_px = self._cfg.effective_fonts()
        dlg = CloseConfirmDialog(ui_font_px=ui_px, skin_id=self._cfg.theme_skin)
        dlg.exec()
        if dlg.chosen_action == CloseConfirmDialog.ACTION_TRAY:
            if dlg.chk_remember.isChecked():
                self._cfg.close_action = "minimize_tray"
                self._cfg.save()
            self._window.hide()
        elif dlg.chosen_action == CloseConfirmDialog.ACTION_EXIT:
            if dlg.chk_remember.isChecked():
                self._cfg.close_action = "exit"
                self._cfg.save()
            QApplication.quit()

    @Slot()
    def hideWindow(self) -> None:
        if self._window is not None:
            self._flush_geometry()
            self._window.hide()

    # --- Slots connected from TranslationPipeline ---
    @Slot(bool)
    def set_running_state(self, running: bool) -> None:
        if running and not self._is_running:
            self._suggester.reset()  # 新的一場會議：專有名詞建議重新計數
            if self._peer.clear():  # v3.34：上一場的句子不留在分享給這一場的視窗上，也不會被複製出去
                self._peer_refresh()
            self._assistant.reset()
            self._recent_lines.clear()  # v3.44：新的一場會議：「剛剛講了什麼」只看這一場
            self._recap_cloud_ok = None  # 雲端每場會議重新問（U9）
            self._suggest_cloud_ok = None
            self._last_question = None
            self._vocab.new_session()  # v3.48：「這場會議」的生詞重新算
            self._vocab.recover()  # v3.74（#102）：開啟時被鎖住的檔案，現在讀得到就併回來
            learning.shared().recover()
        elif not running and self._is_running:
            self._finish_assistant()
            self._vocab_finish()
        started = bool(running) and not self._is_running
        self._is_running = running
        self._is_busy = False
        self._sync_keep_awake()
        if started:
            self._igpu_hint_check()  # v3.29：開始監聽時才看要不要問內顯加速包（不在啟動時問）
            self._sensitivity_hint_check()  # v3.72：已經在 Teams 通話中才按開始也提一次
            self._battery_check()  # v3.55：已經在用電池時開始監聽也提一次
        if not running:
            self._audio_level = 0.0
            self.audio_level_changed.emit()
        if self._video_queue is not None:
            self._video_queue.set_gate(listening=bool(running))  # v3.46：即時監聽時影片字幕暫停
        if self._deck_queue is not None:
            self._deck_queue.set_gate(listening=bool(running))  # v3.60：簡報中英對照也暫停（共用翻譯）
            if self._video_dlg is not None:
                self._video_dlg.refresh()
        self._sync_tray_actions()
        self.state_changed.emit()

    @Slot(bool)
    def set_ready_state(self, ready: bool) -> None:
        self._is_ready = bool(ready)
        if self._video_queue is not None:
            self._video_queue.set_gate(ready=self._is_ready)
        if self._deck_queue is not None:
            self._deck_queue.set_gate(ready=self._is_ready)
        self._sync_tray_actions()
        self.state_changed.emit()
        if self._is_ready and self._auto_meeting.in_use:
            QTimer.singleShot(0, self._auto_meeting_check)  # v3.45：會議開始時模型還在準備，準備好就開始

    @Slot(bool)
    def set_busy_state(self, busy: bool) -> None:
        self._is_busy = bool(busy)
        self._sync_tray_actions()
        self.state_changed.emit()

    @Slot(float, str, int)
    def set_prepare_progress(self, progress: float, step_text: str, stage: int) -> None:
        self._prepare_progress = max(0.0, min(1.0, float(progress)))
        self._prepare_step_text = step_text
        self._prepare_stage = int(stage)
        self._sync_tray_actions()
        self.state_changed.emit()

    @Slot(str)
    def set_status(self, text: str) -> None:
        self._status_text = text
        self._error_status = ""  # 有新的狀態就不是那個錯誤了
        self.state_changed.emit()

    @Slot(float)
    def set_audio_level(self, level: float) -> None:
        self._audio_level = level
        self.audio_level_changed.emit()

    @Slot(str)
    def set_backend_info(self, info: str) -> None:
        self._backend_info = info
        self._igpu_hint_check()
        self.state_changed.emit()

    @Slot(str)
    def show_error(self, message: str) -> None:
        if not self._error_status:  # v3.71.1：記下錯誤前的狀態，錯誤過去了放回來
            self._status_before_error = self._status_text
        # 截短要在翻譯之後：先截的話，後半句不見，對照表就認不出這句
        text = message[:55] if i18n.language() == "zh" else i18n.t(message)[:110]
        self._status_text = f"⚠ {text}"
        self._error_status = self._status_text
        self.state_changed.emit()

    def _refresh_speaker_mgr(self) -> None:
        if self._speaker_mgr_dlg is not None and self._speaker_mgr_dlg.isVisible():
            self._speaker_mgr_dlg.refresh_data(
                self._speakers_info,
                self._chat_app_name,
                self._chat_active_speakers,
                self._chat_roster,
            )

    @Slot()
    def openSpeakerManager(self) -> None:
        _, _, _, _, ui_px = self._cfg.effective_fonts()
        if self._speaker_mgr_dlg is None:
            self._speaker_mgr_dlg = SpeakerManagerDialog(
                on_rename=lambda sid, nm: self.speaker_rename_requested.emit(sid, nm),
                on_scan=lambda: self.speaker_scan_requested.emit(),
                on_reset=lambda: self.speaker_reset_requested.emit(),
                on_merge=lambda src, dst: self.speaker_merge_requested.emit(src, dst),
                ui_font_px=ui_px,
                skin_id=self._cfg.theme_skin,
            )
        else:
            self._speaker_mgr_dlg.apply_theme(self._cfg.theme_skin, ui_px)
        self._speaker_mgr_dlg.show()
        self._speaker_mgr_dlg.raise_()
        self._refresh_speaker_mgr()
        self.speaker_scan_requested.emit()

    @Slot(str, str)
    def assignSpeakerQuick(self, speaker_id: str, current_name: str) -> None:
        if not speaker_id:
            self.openSpeakerManager()
            return
        self.speaker_scan_requested.emit()
        _, _, _, _, ui_px = self._cfg.effective_fonts()
        old = getattr(self, "_speaker_dlg", None)
        if old is not None:
            try:
                old.reject()
            except RuntimeError:
                pass
        dlg = SpeakerRenameDialog(current_name, self._chat_roster, ui_font_px=ui_px, skin_id=self._cfg.theme_skin)

        def done(result: int) -> None:
            if result == QDialog.DialogCode.Accepted and not self._disposed:
                self.speaker_rename_requested.emit(speaker_id, dlg.chosen_name())
            if getattr(self, "_speaker_dlg", None) is dlg:
                self._speaker_dlg = None
            dlg.deleteLater()

        dlg.finished.connect(done)
        # v3.43（#70）：不能用 exec()。這裡是字幕卡上語者名牌的 onClicked 叫的；exec() 開巢狀事件迴圈，視窗開著時新字幕把這張卡
        # 擠出畫面，卡片（delegate）在它的 onClicked 還沒結束時就被刪掉，Qt 直接中止程式（0xC0000409）。
        # open() 馬上返回，onClicked 先結束；結果用 finished 接。
        self._speaker_dlg = dlg
        dlg.open()

    @Slot(list)
    def set_speakers_info(self, profiles: list) -> None:
        self._speakers_info = list(profiles or [])
        self._refresh_speaker_mgr()
        self.speakersChanged.emit()

    @Slot(str, str)
    def speakerMenu(self, speaker_id: str, current_name: str) -> None:
        """v3.11：右鍵語者徽章：改名／與其他語者合併。"""
        if not speaker_id:
            return
        menu = QMenu()
        menu.setStyleSheet(build_dialog_stylesheet(self._cfg.theme_skin, self._cfg.effective_fonts()[4]))
        act_rename = menu.addAction("✏️ 改名…")
        act_rename.triggered.connect(lambda: self.assignSpeakerQuick(speaker_id, current_name))
        sub_menu = build_speaker_merge_menu(
            self._speakers_info, speaker_id, lambda dst: self.speaker_merge_requested.emit(speaker_id, dst), menu
        )
        if sub_menu is not None and speaker_id != "mic_self":
            sub_menu.setTitle(f"🔗 「{current_name}」與…合併")
            menu.addMenu(sub_menu)
        self._speaker_menu = menu  # 留住參照（選單開著時不能被回收），測試也用
        menu.aboutToHide.connect(menu.deleteLater)
        # v3.43（#70）：跟 cardMenu 一樣用 popup()，不用 exec()（理由見 assignSpeakerQuick）
        menu.popup(QCursor.pos())

    @Slot(str, str, str, str)
    def on_speakers_merged(self, src_id: str, dst_id: str, name: str, color: str) -> None:
        old = next((p.get("display_name", "") for p in self._speakers_info if p.get("speaker_id") == src_id), "")
        if old and old != name:
            # 紀錄面板是當下的文字紀錄，不回頭改；加一行說明舊名字之後算誰
            self._drawer.append_note(i18n.t(f"（「{old}」已併入「{name}」）"))
        self._model.reassign_speaker(src_id, dst_id, name, color)
        self._speakers_info = [p for p in self._speakers_info if p.get("speaker_id") != src_id]
        self._refresh_speaker_mgr()
        self.speakersChanged.emit()

    @Slot(str, str)
    def on_speaker_renamed(self, speaker_id: str, new_name: str) -> None:
        self._model.update_speaker_name(speaker_id, new_name)
        self._refresh_speaker_mgr()
        self.speakersChanged.emit()

    @Slot(str, list, list)
    def set_chat_roster_info(self, app_name: str, active: list, roster: list) -> None:
        self._chat_app_name = app_name or ""
        self._chat_active_speakers = list(active or [])
        self._chat_roster = list(roster or [])
        if self._cfg.term_suggest and self._chat_roster and self._suggester.roster(
            self._chat_roster, self._cfg.glossary.keys(), learning.shared().dismissed_terms()
        ):
            self.state_changed.emit()
        self._refresh_speaker_mgr()
        self.speakersChanged.emit()

    @Slot(int)
    def on_subtitle_removed(self, utterance_id: int) -> None:
        """雙向對話：判定為回音的未完成字幕卡從畫面移除。"""
        self._model.remove_utterance(int(utterance_id))
        if self._peer.remove(int(utterance_id)):  # v3.34：判定是回音的句子也從給對方看的那幾句拿掉
            self._peer_refresh()

    @Slot(object)
    def _check_lang_mismatch(self, item: SubtitleItem) -> None:
        """v3.20.1：設定的來源跟實際聽到的不同（只認字形看得準的中日韓）→ 連續 LANG_HINT_AFTER 句才提示，
        不打擾：同一種語言按過「不用了」這次開著就不再提；雙向對話（我講中文是正常的）不提。"""
        src = (self._cfg.source_language or "auto").lower()
        lang = (item.language or "").lower()
        if src == "auto" or two_way.is_two_way(self._cfg) or lang not in ("zh", "ja", "ko") or lang == src:
            self._lang_hint_run = ("", 0)
            return
        prev, n = getattr(self, "_lang_hint_run", ("", 0))
        n = n + 1 if prev == lang else 1
        self._lang_hint_run = (lang, n)
        if n >= LANG_HINT_AFTER and lang not in self._lang_hint_dismissed and self._lang_hint != lang:
            self._lang_hint = lang
            _log.info("Source language mismatch hint: set=%s heard=%s", src, lang)
            self.state_changed.emit()

    @Property(str, notify=state_changed)
    def langHintText(self) -> str:
        lang = getattr(self, "_lang_hint", "")
        if not lang:
            return ""
        return i18n.t(f"偵測到的語言（{lang_name(lang)}）跟設定的來源（{lang_name(self._cfg.source_language)}）不同")

    @Property(str, notify=state_changed)
    def langHintAction(self) -> str:
        lang = getattr(self, "_lang_hint", "")
        return i18n.t(f"來源改成{lang_name(lang)}") if lang else ""

    @Slot()
    def acceptLangHint(self) -> None:
        lang = getattr(self, "_lang_hint", "")
        self._lang_hint = ""
        self._lang_hint_run = ("", 0)
        if lang:
            self.setQuickSourceLang(lang)
        self.state_changed.emit()

    @Slot()
    def dismissLangHint(self) -> None:
        lang = getattr(self, "_lang_hint", "")
        if lang:
            self._lang_hint_dismissed.add(lang)
        self._lang_hint = ""
        self.state_changed.emit()

    def on_subtitle_update(self, item: SubtitleItem) -> None:
        if lang_badge_should_follow(item, self._cfg.source_language):
            self._detected_lang = (item.language or "auto").upper()
            if item.is_final and self._cfg.source_language == "auto":
                self._weak_lang_check(item.language)
        if item.is_final and self._error_status and self._status_text == self._error_status and translation_ok(item):
            # v3.71.1 (#85)：一句翻譯失敗的警告，下一句翻好了就拿掉（以前會一直掛到下次有別的狀態，隔天還在）
            self._status_text = self._status_before_error
            self._error_status = ""
        self._arm_auto_clear()  # v3.23：有新字就重新起算「沒有下一句」的秒數
        if item.is_final:
            if item.utterance_id not in self._finalized_ids:
                self._check_lang_mismatch(item)
            self._finalized_ids.add(item.utterance_id)
            self._model.upsert(item)
            self._voice_on_final(item)
            self._peer_on_final(item)
            if item.utterance_id not in self._recorded_ids:
                self._recorded_ids.add(item.utterance_id)
                if not self._display_active:
                    if self._hidden_missed == 0:
                        self._hidden_first_block = self._drawer.next_block()
                    self._hidden_missed += 1
                self._drawer.append_entry(item)
                if item.original:
                    self._recent_originals.append(item.original)
                    del self._recent_originals[:-RECENT_ORIGINALS_MAX]
                self._suggest_from(item)
                self._assistant.feed(item)
                self._recent_lines.add(meeting_assistant.sentence_line(item))
                if getattr(item, "alert", ""):
                    self._last_question = item  # v3.54：熱鍵／系統匣的「建議回答」用最近這句
                self._vocab_feed(item)
            self.state_changed.emit()
        else:
            if item.utterance_id in self._finalized_ids:
                return
            self._model.upsert(item)
            self._peer_on_live(item)
            self.state_changed.emit()


ALERT_RANK = {"": 0, "question": 1, "name": 2, "ask": 3}  # v3.44：合併卡的提示取最重要的
LANG_HINT_AFTER = 2  # v3.20.1：連續幾句跟設定的來源不同才提示
RECENT_ORIGINALS_MAX = 300  # v3.25：加詞視窗比對「常誤聽為」候選用的最近句數（長會議也不會一直長）


def lang_name(code: str) -> str:
    """「en」→「英文」（介面用的短名稱，取自來源語言清單）。"""
    for c, label in SOURCE_LANGUAGES:
        if c == (code or "").lower():
            return label.split(" (")[0].split("（")[0]
    return code or ""


def set_app_user_model_id() -> None:
    """v3.20：Windows 通知的來源名稱跟著這個 ID 走（捷徑上登記的是「譯活 EvoInterpreter」）。
    沒設的時候通知顯示執行檔名稱——開發版／測試會顯示「Python」。"""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:  # noqa: BLE001 — 非 Windows 或舊版系統
        pass


D3D_FRAME_LATENCY_ENV = "QT_D3D_MAX_FRAME_LATENCY"


def create_overlay_engine(app: QApplication, cfg: AppConfig, before_qml=None) -> tuple[QQmlApplicationEngine, OverlayBridge]:
    """before_qml(bridge)：v3.67，在載入 QML（約 0.8 秒）之前呼叫，讓背景準備模型跟畫面同時進行。"""
    # v3.39.1（#66）：Qt D3D11 的 frame latency waitable object 在拉邊框時常常不發訊號，basic render loop 的 UI 執行緒
    # 每次等滿 1 秒＝拉視窗卡 1 秒。在第一次畫（建立交換鏈）之前關掉；使用者自己設了這個環境變數就照他的。
    os.environ.setdefault(D3D_FRAME_LATENCY_ENV, "0")
    set_app_user_model_id()
    app.setWindowIcon(create_app_icon())
    i18n.set_language(cfg.ui_language)
    install_qt_translator(app)
    _t0 = time.perf_counter()
    bridge = OverlayBridge(cfg)
    if before_qml is not None:
        before_qml(bridge)
    _t1 = time.perf_counter()
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("bridge", bridge)
    engine.rootContext().setContextProperty("subtitleModel", bridge.subtitle_model)
    engine.load(QUrl.fromLocalFile(str(QML_OVERLAY_PATH)))
    _log.info("Startup timing: bridge %.2fs, QML %.2fs", _t1 - _t0, time.perf_counter() - _t1)  # v3.67

    roots = engine.rootObjects()
    if not roots:
        raise RuntimeError(f"無法載入 GPU QML 介面：{QML_OVERLAY_PATH}")

    win = roots[0]
    if isinstance(win, QQuickWindow):
        bridge.attach_window(win, app)
    return engine, bridge
