"""v3.8.0 自訂全域快捷鍵：動作清單、按鍵字串 ↔ Win32 RegisterHotKey 參數、檢查。

按鍵字串格式與 Qt QKeySequence PortableText 相同（例如 "Ctrl+Alt+T"、"Ctrl+Shift+F9"），
Windows 鍵寫作 "Win"（Qt 為 "Meta"）。空字串 = 未指定（不註冊）。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
from typing import Dict, List, Optional, Tuple

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

# (動作 id, 顯示名稱, 預設按鍵, 熱鍵 id)；順序即設定頁顯示順序
HOTKEY_ACTIONS: Tuple[Tuple[str, str, str, int], ...] = (
    ("toggle_visible", "隱藏／顯示字幕視窗", "Ctrl+Alt+Z", 1003),
    ("clickthrough", "切換滑鼠穿透", "Ctrl+Alt+T", 1001),
    ("abort", "強制中斷目前辨識與翻譯", "Ctrl+Alt+X", 1002),
    ("quick_term", "快速加入專有名詞", "Ctrl+Alt+G", 1004),
    ("toggle_running", "開始／暫停翻譯", "", 1005),
    ("swap_lang", "互換來源與目標語言", "", 1006),
    ("subtitle_mode", "切換電影模式", "", 1007),
    ("two_way", "切換雙向對話（對方＋我）", "", 1008),
    ("speak_last", "念出我最新一句（英文語音給對方聽）", "", 1009),
    ("copy_last", "複製最新一句的譯文（貼到聊天給對方）", "", 1010),
    ("peer_window", "開／關字幕分享視窗（給對方看）", "", 1011),
    ("recap", "剛剛講了什麼（最近 5 分鐘重點）", "", 1012),
    ("quick_reply", "快速回話（打中文翻成對方的語言）", "", 1013),
    ("suggest_reply", "建議回答（被問到時列出幾句可以回的話）", "", 1017),
    ("vocab_book", "打開生詞本", "", 1014),
    ("region_translate", "框選翻譯（框住螢幕任一塊翻成中文）", "", 1015),
    ("push_to_talk", "按住說話（雙向對話：按住才收我的聲音，放開念英文給對方）", "", 1016),
)

DEFAULT_HOTKEYS: Dict[str, str] = {a: k for a, _l, k, _i in HOTKEY_ACTIONS}
ACTION_LABELS: Dict[str, str] = {a: lbl for a, lbl, _k, _i in HOTKEY_ACTIONS}
ACTION_IDS: Dict[str, int] = {a: i for a, _l, _k, i in HOTKEY_ACTIONS}
ID_ACTIONS: Dict[int, str] = {i: a for a, _l, _k, i in HOTKEY_ACTIONS}

_MOD_NAMES = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "meta": MOD_WIN,
}
_MOD_ORDER = ((MOD_CONTROL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift"), (MOD_WIN, "Win"))

_NAMED_KEYS: Dict[str, int] = {
    "space": 0x20,
    "pgup": 0x21,
    "pageup": 0x21,
    "pgdown": 0x22,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "ins": 0x2D,
    "insert": 0x2D,
    "del": 0x2E,
    "delete": 0x2E,
    "pause": 0x13,
    "backspace": 0x08,
    "tab": 0x09,
    "return": 0x0D,
    "enter": 0x0D,
    ";": 0xBA,
    "=": 0xBB,
    ",": 0xBC,
    "-": 0xBD,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
}
_KEY_DISPLAY = {
    0x20: "Space", 0x21: "PgUp", 0x22: "PgDown", 0x23: "End", 0x24: "Home", 0x25: "Left", 0x26: "Up",
    0x27: "Right", 0x28: "Down", 0x2D: "Ins", 0x2E: "Del", 0x13: "Pause", 0x08: "Backspace", 0x09: "Tab",
    0x0D: "Return", 0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`",
    0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
}


def _key_vk(name: str) -> Optional[int]:
    n = name.strip()
    if len(n) == 1 and ("A" <= n.upper() <= "Z" or "0" <= n <= "9"):
        return ord(n.upper())
    low = n.lower()
    if low.startswith("f") and low[1:].isdigit():
        num = int(low[1:])
        if 1 <= num <= 24:
            return 0x70 + num - 1
        return None
    return _NAMED_KEYS.get(low)


def parse(seq: str) -> Optional[Tuple[int, int]]:
    """"Ctrl+Alt+T" → (modifiers, vk)；無法解析回傳 None。空字串也回傳 None。"""
    s = (seq or "").strip()
    if not s:
        return None
    # "Ctrl++" 之類以 + 為按鍵的寫法不支援；以 + 分割後最後一段是按鍵
    parts = [p for p in s.split("+")]
    if any(p.strip() == "" for p in parts):
        return None
    mods = 0
    for p in parts[:-1]:
        m = _MOD_NAMES.get(p.strip().lower())
        if m is None:
            return None
        mods |= m
    vk = _key_vk(parts[-1])
    if vk is None:
        return None
    return mods, vk


def format_combo(mods: int, vk: int) -> str:
    names = [name for bit, name in _MOD_ORDER if mods & bit]
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        key = chr(vk)
    elif 0x70 <= vk <= 0x87:
        key = f"F{vk - 0x70 + 1}"
    else:
        key = _KEY_DISPLAY.get(vk, f"0x{vk:02X}")
    return "+".join(names + [key])


def normalize(seq: str) -> str:
    """統一寫法（"alt+ctrl+t" → "Ctrl+Alt+T"、"Meta+K" → "Win+K"）；無效或空回傳 ""。"""
    p = parse(seq)
    return format_combo(*p) if p else ""


def from_qt_portable(text: str) -> str:
    """QKeySequence.toString(PortableText) 的第一個組合鍵 → 本模組格式（無效回傳 ""）。"""
    first = (text or "").split(",")[0].strip()
    return normalize(first)


def validate(seq: str) -> str:
    """回傳錯誤說明（中文）；空字串 = 可用。未指定（空）視為可用。"""
    s = (seq or "").strip()
    if not s:
        return ""
    p = parse(s)
    if p is None:
        return "無法辨識的按鍵"
    mods, vk = p
    is_fn = 0x70 <= vk <= 0x87
    if not (mods & (MOD_CONTROL | MOD_ALT | MOD_WIN)) and not (is_fn and vk >= 0x7C):
        # 只有 F13～F24 可單獨使用；其餘需搭配 Ctrl／Alt／Win，避免攔截一般打字
        return "需搭配 Ctrl、Alt 或 Win 鍵"
    return ""


def merged(user_map: Optional[Dict[str, str]]) -> Dict[str, str]:
    """使用者設定與預設合併（缺的動作用預設；寫法統一；無效值退回預設）。"""
    out = dict(DEFAULT_HOTKEYS)
    for action, seq in (user_map or {}).items():
        if action not in out or not isinstance(seq, str):
            continue
        if not seq.strip():
            out[action] = ""
            continue
        norm = normalize(seq)
        if norm and not validate(norm):
            out[action] = norm
    return out


def conflicts(mapping: Dict[str, str]) -> List[Tuple[str, str, str]]:
    """同一組合鍵被指定給多個動作：回傳 [(組合鍵, 動作A, 動作B), ...]。"""
    seen: Dict[str, str] = {}
    out: List[Tuple[str, str, str]] = []
    for action, _l, _k, _i in HOTKEY_ACTIONS:
        seq = normalize(mapping.get(action, ""))
        if not seq:
            continue
        if seq in seen:
            out.append((seq, seen[seq], action))
        else:
            seen[seq] = action
    return out


def registrations(mapping: Dict[str, str]) -> List[Tuple[str, int, int, int, str]]:
    """要向 Windows 註冊的熱鍵：[(動作, 熱鍵 id, modifiers, vk, 顯示字串), ...]（略過空白、無效與重複）。"""
    out = []
    used = set()
    for action, _l, _k, hk_id in HOTKEY_ACTIONS:
        seq = normalize(mapping.get(action, ""))
        if not seq or validate(seq):
            continue
        mods, vk = parse(seq)  # type: ignore[misc]
        if (mods, vk) in used:
            continue
        used.add((mods, vk))
        out.append((action, hk_id, mods | MOD_NOREPEAT, vk, seq))
    return out


_PROBE_ID = 0xBF00


def suggest_free(seq: str, taken=(), available=None) -> str:
    """v3.53：這組被別的程式占用時，建議一組同一個鍵、沒被占用的組合（先多加 Shift，再換修飾鍵）。
    taken：本程式其他動作已經用的組合（不能撞到）。找不到回傳空字串。只建議，不會自己改（U12）。"""
    p = parse(seq)
    if p is None:
        return ""
    mods, vk = p
    used = {normalize(t) for t in taken if t}
    check = available or is_available
    tries = [mods | MOD_SHIFT, MOD_CONTROL | MOD_SHIFT, MOD_ALT | MOD_SHIFT, MOD_CONTROL | MOD_ALT | MOD_SHIFT,
             MOD_CONTROL | MOD_WIN, MOD_ALT | MOD_WIN]
    seen = set()
    for m in tries:
        if m == mods or m in seen:
            continue
        seen.add(m)
        cand = format_combo(m, vk)
        if cand in used or validate(cand):
            continue
        if check(cand):
            return cand
    return ""


def is_available(seq: str) -> bool:
    """組合鍵目前能否註冊（是否已被其他程式占用）。以暫時註冊到本執行緒再立即取消的方式檢查。
    注意：本程式自己已註冊的組合鍵也會回報 False，檢查前請先取消本程式的註冊。"""
    p = parse(seq)
    if p is None:
        return False
    try:
        user32 = ctypes.windll.user32
        ok = bool(user32.RegisterHotKey(None, _PROBE_ID, ctypes.c_uint(p[0] | MOD_NOREPEAT), ctypes.c_uint(p[1])))
        if ok:
            user32.UnregisterHotKey(None, _PROBE_ID)
        return ok
    except Exception:
        return True


def to_qt(seq: str) -> str:
    """本模組格式 → QKeySequence 可解析的 PortableText（Win → Meta）。"""
    norm = normalize(seq)
    return norm.replace("Win+", "Meta+") if norm else ""