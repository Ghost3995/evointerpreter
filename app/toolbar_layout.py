"""v3.39 工具列排列。

工具列是「一排框框，視窗窄了就換行」：每種模式只記一個順序（框框代號的清單，`tb_order`／`sub_tb_order`）。
🔒 鎖著＝平常使用；按一下解鎖後每個框框都能拖曳到任何位置，滑到框框右上角會出現 ×，按了就拿掉這個框框，
同時取消設定裡對應的勾選（同一個設定）。只有「恢復全域預設」會把順序放回出廠；一鍵設定、切模式、升級都不動它。
一個框框＝一個控制項；只有成對的（來源語言 ⇄ 目標語言、開始／中斷、準心＋已鎖定的視窗）算一個。
這裡只放跟畫面無關的對照表，畫面在 app/qml/SubtitleOverlay.qml（TbArranger）。
"""
from __future__ import annotations

from typing import Tuple

# 一般模式工具列（設定裡「主視窗工具列顯示項目」）的勾選代號：tb_show_<代號>
NORMAL_TB_KEYS: Tuple[str, ...] = (
    "status", "level", "lang_badge", "audio_source", "window_picker", "langs", "trans_engine", "online_service",
    "offline_packs", "autofit", "opacity", "subtitle_mode", "skin_picker", "topmost", "clickthrough", "speakers",
    "history", "lines", "original", "guide", "font_size", "font_family", "pause", "interim", "dictionary",
    "peer_copy", "peer_window", "recap", "quick_reply", "region", "lock",
)

# 框框代號 → 取消哪些勾選。不在表上的框框（🔒 本身、開始／中斷、⛶ 展開、👁、中/EN、⚙、🔊）沒有勾選，不能用 × 拿掉。
_NORMAL_REMOVE = {k: (f"tb_show_{k}",) for k in (
    "audio_source", "window_picker", "langs", "trans_engine", "online_service", "skin_picker", "opacity", "autofit",
    "offline_packs", "speakers", "history", "lines", "original", "guide", "font_size", "font_family", "pause",
    "interim", "peer_copy", "peer_window", "recap", "quick_reply", "region", "dictionary",
)}
_CINEMA_REMOVE = {k: (f"sub_tb_show_{k}",) for k in (
    "lines", "original", "guide", "auto_clear", "opacity", "autofit", "pause", "interim", "font_size", "font_family",
    "speaker_toggle", "topmost", "clickthrough", "skin_picker", "audio_source", "window_picker", "trans_engine",
    "online_service", "offline_packs", "speakers", "history", "peer_copy", "peer_window", "recap", "quick_reply",
    "region", "dictionary",
)}
_CINEMA_REMOVE["status"] = ("sub_tb_show_status", "sub_tb_show_level", "sub_tb_show_lang_badge")  # 狀態、音量、語言徽章同一個框
_CINEMA_REMOVE["langs"] = ("sub_tb_show_langs", "sub_tb_show_swap")  # 來源 ⇄ 目標＝一個框（⇄ 另有勾選也一起拿掉）


def toolbar_item_fields(cinema: bool, key: str) -> Tuple[str, ...]:
    """按 × 要取消的設定欄位；空＝這個框框不能拿掉。"""
    return (_CINEMA_REMOVE if cinema else _NORMAL_REMOVE).get(str(key), ())


def removable_keys(cinema: bool) -> Tuple[str, ...]:
    return tuple(_CINEMA_REMOVE if cinema else _NORMAL_REMOVE)
