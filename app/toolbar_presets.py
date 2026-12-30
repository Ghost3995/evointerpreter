"""v3.20 工具列一鍵設定：58 個「顯示哪些按鈕」開關（主視窗 28＋電影模式 30；v3.39 加 🔒 📋 📺）收成幾組預設。

- 精簡：只留開始翻譯一定要用到的（狀態、音訊來源、語言、電影模式、紀錄）。
- 會議：加上講者、鎖定視窗、翻譯引擎、置頂、穿透等開會常用的。
- 完整：全部顯示。
- 出廠預設：跟新安裝一樣（舊版使用者沒動過就是這組）。
不符合任何一組＝「自訂」（使用者自己勾的照舊保留，存的還是原本那些 `tb_show_*`／`sub_tb_show_*` 欄位）。
首次設定精靈依用途套用：開會／雙向對話＝會議、看影片＝精簡。
"""
from __future__ import annotations

from dataclasses import fields
from typing import Dict, Iterable, List, Tuple

from .config import AppConfig

CUSTOM = "custom"
MINIMAL = "minimal"
MEETING = "meeting"
FULL = "full"
FACTORY = "factory"

# 下拉選單順序與顯示名稱
CHOICES: Tuple[Tuple[str, str], ...] = (
    (MINIMAL, "精簡"),
    (MEETING, "會議"),
    (FULL, "完整"),
    (FACTORY, "出廠預設"),
)
CUSTOM_LABEL = "自訂（目前的勾選）"


def main_keys() -> List[str]:
    return [f.name for f in fields(AppConfig) if f.name.startswith("tb_show_")]


def cinema_keys() -> List[str]:
    return [f.name for f in fields(AppConfig) if f.name.startswith("sub_tb_show_")]


# v3.39：🔒 排列鎖每一組都有（不然沒辦法解鎖排列）；📋 📺 是開會用的，放在「會議」
_MINIMAL_MAIN = {"status", "audio_source", "langs", "subtitle_mode", "history", "lock"}
_MINIMAL_CINEMA = {"lines", "original", "opacity", "font_size", "lock"}
_MEETING_MAIN = {"status", "level", "lang_badge", "audio_source", "window_picker", "langs", "trans_engine",
                 "subtitle_mode", "topmost", "clickthrough", "speakers", "history", "dictionary", "lock",
                 "peer_copy", "peer_window", "recap", "quick_reply", "region"}
_MEETING_CINEMA = {"lines", "original", "swap", "opacity", "font_size", "speaker_toggle", "topmost", "clickthrough",
                   "history", "dictionary", "lock", "peer_copy", "peer_window", "recap", "quick_reply", "region"}


def _pick(keys: Iterable[str], prefix: str, on: set) -> Dict[str, bool]:
    return {k: k[len(prefix):] in on for k in keys}


def preset_values(name: str) -> Dict[str, bool]:
    """這組預設的全部開關。"""
    mk, ck = main_keys(), cinema_keys()
    if name == MINIMAL:
        return {**_pick(mk, "tb_show_", _MINIMAL_MAIN), **_pick(ck, "sub_tb_show_", _MINIMAL_CINEMA)}
    if name == MEETING:
        return {**_pick(mk, "tb_show_", _MEETING_MAIN), **_pick(ck, "sub_tb_show_", _MEETING_CINEMA)}
    if name == FULL:
        return {k: True for k in mk + ck}
    if name == FACTORY:
        base = AppConfig()
        return {k: bool(getattr(base, k)) for k in mk + ck}
    raise KeyError(name)


def match_preset(values: Dict[str, bool]) -> str:
    """目前的勾選是哪一組（都不是 → CUSTOM）。缺的欄位用出廠值補。"""
    factory = preset_values(FACTORY)
    cur = {k: bool(values.get(k, factory[k])) for k in factory}
    for name, _label in CHOICES:
        if preset_values(name) == cur:
            return name
    return CUSTOM


def config_values(cfg: AppConfig) -> Dict[str, bool]:
    return {k: bool(getattr(cfg, k)) for k in main_keys() + cinema_keys()}


def apply_to_config(cfg: AppConfig, name: str) -> None:
    for k, v in preset_values(name).items():
        setattr(cfg, k, v)


def visible_count(values: Dict[str, bool]) -> Tuple[int, int]:
    """（主視窗顯示幾個, 電影模式顯示幾個）— 設定頁說明用。"""
    return (sum(1 for k in main_keys() if values.get(k)), sum(1 for k in cinema_keys() if values.get(k)))
