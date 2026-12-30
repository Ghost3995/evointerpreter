from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import difflib
import re
import struct
import subprocess
import tempfile
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import httpx

from .audio_capture import _snapshot_processes, find_root_pid_for_pid
from .audio_sessions import peaks_from_sessions
from .config import is_own_title
from .diagnostics import get_logger
from .zh_script import to_simplified

_log = get_logger("tlt.uia")

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
ole32 = ctypes.windll.ole32
oleaut32 = ctypes.windll.oleaut32

oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
oleaut32.SysFreeString.restype = None

WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, ctypes.wintypes.LPARAM]
user32.EnumWindows.restype = ctypes.wintypes.BOOL
user32.IsWindow.argtypes = [ctypes.wintypes.HWND]
user32.IsWindow.restype = ctypes.wintypes.BOOL
user32.IsWindowVisible.argtypes = [ctypes.wintypes.HWND]
user32.IsWindowVisible.restype = ctypes.wintypes.BOOL
user32.IsIconic.argtypes = [ctypes.wintypes.HWND]
user32.IsIconic.restype = ctypes.wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [ctypes.wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [ctypes.wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [ctypes.wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD
user32.GetWindowRect.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.RECT)]
user32.GetWindowRect.restype = ctypes.wintypes.BOOL
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = ctypes.wintypes.HWND
user32.GetWindowDC.argtypes = [ctypes.wintypes.HWND]
user32.GetWindowDC.restype = ctypes.wintypes.HDC
user32.ReleaseDC.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.PrintWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.HDC, ctypes.wintypes.UINT]
user32.PrintWindow.restype = ctypes.wintypes.BOOL

gdi32.CreateCompatibleDC.argtypes = [ctypes.wintypes.HDC]
gdi32.CreateCompatibleDC.restype = ctypes.wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [ctypes.wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = ctypes.wintypes.HBITMAP
gdi32.SelectObject.argtypes = [ctypes.wintypes.HDC, ctypes.wintypes.HGDIOBJ]
gdi32.SelectObject.restype = ctypes.wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [ctypes.wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = ctypes.wintypes.BOOL
gdi32.DeleteDC.argtypes = [ctypes.wintypes.HDC]
gdi32.DeleteDC.restype = ctypes.wintypes.BOOL
gdi32.GetDIBits.argtypes = [
    ctypes.wintypes.HDC,
    ctypes.wintypes.HBITMAP,
    ctypes.wintypes.UINT,
    ctypes.wintypes.UINT,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.wintypes.UINT,
]
gdi32.GetDIBits.restype = ctypes.c_int

CHAT_PROCESS_APPS: Dict[str, str] = {
    "ms-teams.exe": "Teams",
    "teams.exe": "Teams",
    "msteams.exe": "Teams",
    "zoom.exe": "Zoom",
    "line.exe": "LINE",
    "discord.exe": "Discord",
    "ciscocollabhost.exe": "Webex",
    "slack.exe": "Slack",
}

MEDIA_PROCESS_APPS: Dict[str, str] = {
    "potplayermini64.exe": "PotPlayer",
    "potplayermini.exe": "PotPlayer",
    "vlc.exe": "VLC",
    "mpc-hc64.exe": "MPC-HC",
    "mpv.exe": "mpv",
    "spotify.exe": "Spotify",
}

BROWSER_PROCESSES = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe"}
BROWSER_MEETING_KEYWORDS = ("microsoft teams", "google meet", "meet -", "zoom", "discord", "webex", "slack")
BROWSER_MEDIA_KEYWORDS = ("youtube", "twitch", "bilibili", "vimeo", "netflix", "podcast", "spotify", "ted", "tedx", "直播")
# v3.73（#91）：開頭對到就算的（「TEDxPugetSound」：TEDx 後面直接接活動地名）
_KW_PREFIX_ONLY = {"tedx"}
_KW_PLURAL = {"podcast"}
CALL_CONFIRM_S = 4.0  # 同 meeting_watch.START_AFTER_S（測試檢查兩個一樣）

# v3.73（#92、#99）：「live」單獨出現太常見（live.com、Live Share、how we live now），world、news、channel、stream 也是一般用字。
# 只認兩種寫法：標題的某一段是「電視台名 … Live（TV）」，或某一段只有「Live」而另一段以電視台名開頭。
_LIVE_STATION = (r"(?:cnn|cnbc|msnbc|nhk|bbc|al jazeera|bloomberg|france 24|euronews|tvbs|ettoday|"
                 r"(?:sky|fox|abc|nbc|cbs|dw|cna) news)(?![a-z0-9])")
_LIVE_TAIL = r"live(?: (?:tv|stream|streaming|news))?"
_LIVE_SEG_RE = re.compile(r"(?:\(\d+\) )?(?:watch )?" + _LIVE_STATION + r"(?:[ -][^\s:：,，]+){0,2} " + _LIVE_TAIL)
_LIVE_ONLY_RE = re.compile(_LIVE_TAIL)
_LIVE_STATION_RE = re.compile(r"(?:\(\d+\) )?" + _LIVE_STATION)
_TITLE_SEG_RE = re.compile(r"\s+[-–—|·•]\s+|\s*\|\s*")


def _kw_pattern(kw: str) -> "re.Pattern[str]":
    """v3.72（#88）：英文關鍵字要整個字對到（以前是子字串：「Started」含 ted、「Delivery」含 live，
    一般網頁被當成影片、片名的一段被當成頻道主）。中文關鍵字照舊子字串。
    v3.73（#92、#99）：只有 podcast 允許複數（「Podcasts」）——別的字加 s 是另一個字（Teds、slacks、twitches）；TEDx 只看開頭。"""
    if re.search(r"[A-Za-z0-9]", kw):
        tail = "" if kw in _KW_PREFIX_ONLY else (r"s?" if kw in _KW_PLURAL else "") + r"(?!['’]?[a-z0-9])"
        return re.compile(r"(?<![a-z0-9])" + re.escape(kw) + tail)
    return re.compile(re.escape(kw))


_MEETING_KW_RE = [(kw, _kw_pattern(kw)) for kw in BROWSER_MEETING_KEYWORDS]
_MEDIA_KW_RE = [(kw, _kw_pattern(kw)) for kw in BROWSER_MEDIA_KEYWORDS]


def is_live_media_title(low_title: str) -> bool:
    """v3.73（#92、#99）：「CNN Live TV」「NHK WORLD-JAPAN Live」「Al Jazeera English | Live」是直播；
    「Live demo - Google Slides」「News: how we live now」「Hello World - Live Server」不是。"""
    segs = [x.strip() for x in _TITLE_SEG_RE.split(low_title) if x.strip()]
    if any(_LIVE_SEG_RE.fullmatch(x) for x in segs):
        return True
    return any(_LIVE_ONLY_RE.fullmatch(x) for x in segs) and any(_LIVE_STATION_RE.match(x) for x in segs)

_SKIP_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Windows.UI.Core.CoreWindow"}

_SKIP_CONTROL_TYPES = {
    50009,  # Menu
    50010,  # MenuBar
    50011,  # MenuItem
    50014,  # ScrollBar
    50022,  # ToolTip
    50027,  # Thumb
    50037,  # TitleBar
    50038,  # Separator
}

_GENERIC_UI_WORDS = {
    "microsoft teams",
    "teams",
    "zoom",
    "line",
    "discord",
    "webex",
    "slack",
    "youtube",
    "google chrome",
    "microsoft edge",
    "activity",
    "chat",
    "calendar",
    "calls",
    "files",
    "apps",
    "meeting",
    "meet now",
    "live captions",
    "captions",
    "participants",
    "mute",
    "unmute",
    "camera",
    "share",
    "leave",
    "more",
    "minimize",
    "maximize",
    "close",
    "system",
    "subscribe",
    "subscribed",
    "活動",
    "聊天",
    "團隊",
    "行事曆",
    "通話",
    "檔案",
    "應用程式",
    "會議",
    "團隊會議",
    "團隊通話",
    "群組通話",
    "通話中",
    "立即開會",
    "即時輔助字幕",
    "輔助字幕",
    "參與者",
    "與會者",
    "靜音",
    "取消靜音",
    "麥克風",
    "攝影機",
    "分享",
    "舉手",
    "離開",
    "更多",
    "最小化",
    "最大化",
    "關閉",
    "系統",
    "訂閱",
    "已訂閱",
    # v3.9.0：實測新版 Teams 名單區的「人員」按鈕與自己的視訊格「我自己的影片, 名字, …」被當成與會者
    "人員",
    "people",
    "我自己的影片",
    "我的影片",
    "my video",
    "your video",
    # v3.13：Discord 等語音頻道介面（出現過「隱藏成員名單、正在說話、成員、已靜音、文字（限制級）」被當人名）
    "成員",
    "members",
    "正在說話",
    "speaking",
    "已靜音",
    "muted",
    "已拒聽",
    "deafened",
    "文字",
    "text",
    "語音",
    "voice",
    "頻道",
    "channel",
    "直播",
    "live",
    "線上",
    "online",
    "離線",
    "offline",
}
# 名單／頻道介面片語：「隱藏成員名單」「vipp (頻道) 成員名單」「Show Member List」
_UI_PHRASE_RE = re.compile(r"(成員名單|成員列表|member\s*list|隱藏|顯示名單|[\(（]\s*(?:頻道|channel)\s*[\)）])", re.IGNORECASE)

_SPEAKING_PATTERNS = (
    # v3.11：中文狀態字後面可能直接黏著頭像縮寫（「NORA正在說話CS」），不能要求 \b
    re.compile(r"^(?P<name>.+?)\s*(?:正在說話|正在發言|發言中|正在講話|說話中)", re.IGNORECASE),
    re.compile(r"^(?:正在說話|發言中|發言者|目前講者|Speaking|Active speaker)\s*[:：]\s*(?P<name>.+)$", re.IGNORECASE),
    re.compile(r"^(?P<name>.+?)\s*(?:is currently speaking|is speaking|currently speaking|speaking now)\b", re.IGNORECASE),
)

_CAPTION_CONTAINER_RE = re.compile(
    r"(live\s*captions?|closed\s*captions?|captions?-renderer|即時輔助字幕|輔助字幕|即時字幕)",
    re.IGNORECASE,
)
# v4.0.9（#132）：叫「輔助字幕」但裝不了字幕的控制項：按鈕、勾選方塊、連結、圖片、選單項目、選項按鈕、分頁、文字、提示、分割按鈕。
# Teams 會議工具列的「輔助字幕」按鈕（closed-captions-button）排在字幕面板前面，以前先找到它就當成字幕區，
# 60 秒內一則字幕都讀不到（2026-12-30 真會議，前 9 句都沒有名字）
_NOT_CAPTION_CONTAINER_TYPES = frozenset({50000, 50002, 50005, 50006, 50011, 50013, 50019, 50020, 50022, 50031})


def is_caption_container(control_type: int, name: str, automation_id: str) -> bool:
    """字幕區：名稱「整個」就是字幕區的名字（Teams 是叫「即時輔助字幕」的群組），或 AutomationId 對到。
    v4.0.9（#135）：以前名稱裡有這幾個字就算，聊天訊息寫「請把即時字幕打開」也會被當成字幕區。"""
    if control_type in _NOT_CAPTION_CONTAINER_TYPES:
        return False
    return bool(_CAPTION_CONTAINER_RE.fullmatch((name or "").strip(" \t\r\n:：,，.。")) or _CAPTION_CONTAINER_RE.search(automation_id or ""))


_ROSTER_CONTAINER_RE = re.compile(
    r"(participants?|roster|attendees?|video\s*gallery|與會者|參與者|名單|通話對象)",
    re.IGNORECASE,
)
_PARTICIPANT_STATUS_RE = re.compile(
    r"(已靜音|取消靜音|麥克風已關閉|麥克風已開啟|攝影機已關閉|主持者|簡報者|來賓|外部|"
    r"muted|unmuted|mic\s*off|mic\s*on|camera\s*off|host|presenter|guest|external|speaking|正在說話|正在發言)",
    re.IGNORECASE,
)
_ROLE_SUFFIX_RE = re.compile(
    r"\s*[\(（]\s*(?:你|自己|主持者|簡報者|來賓|外部|已靜音|you|self|host|organizer|presenter|guest|external|muted)\s*[\)）]\s*$",
    re.IGNORECASE,
)
_SELF_MARKER_RE = re.compile(r"[\(（,]\s*(?:you|你|自己)\s*(?:[\)）]|$|,)", re.IGNORECASE)
# v3.9.0：使用者本人。新版 Teams 自己的視訊格「我自己的影片, Alex Chen, 已取消靜音, 具有內容功能表」；
# 視窗標題含登入帳號「… | Alex.Chen@contoso.com | Microsoft Teams」
_SELF_VIDEO_RE = re.compile(r"^\s*(?:我自己的影片|我的影片|my\s+video|your\s+video)\s*[,，]\s*(?P<name>[^,，]{1,48})", re.IGNORECASE)
_SELF_COMMA_TAG_RE = re.compile(r"\s*[,，]\s*(?:you|你|自己)\s*(?=[,，]|$)", re.IGNORECASE)
_EMAIL_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._%+\-]{0,63})@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.wintypes.DWORD),
        ("Data2", ctypes.wintypes.WORD),
        ("Data3", ctypes.wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", ctypes.wintypes.WORD),
        ("biBitCount", ctypes.wintypes.WORD),
        ("biCompression", ctypes.wintypes.DWORD),
        ("biSizeImage", ctypes.wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", ctypes.wintypes.DWORD),
        ("biClrImportant", ctypes.wintypes.DWORD),
    ]


def _make_guid(s: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(s).bytes_le)


_CLSID_CUI_AUTOMATION = _make_guid("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")
_IID_IUI_AUTOMATION = _make_guid("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")

_CLSID_MM_DEVICE_ENUM = _make_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMM_DEVICE_ENUM = _make_guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAUDIO_SESSION_MGR2 = _make_guid("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
_IID_IAUDIO_SESSION_CTRL2 = _make_guid("{bfb7ff88-7239-4fc9-8fa2-07c950be9c6d}")
_IID_IAUDIO_METER_INFO = _make_guid("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")


def _vt(ptr: ctypes.c_void_p):
    return ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))


def _release(ptr: Optional[ctypes.c_void_p]) -> None:
    if ptr and ptr.value:
        try:
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(_vt(ptr)[2])(ptr)
        except Exception:
            pass
        ptr.value = None


def _addref(ptr: ctypes.c_void_p) -> ctypes.c_void_p:
    """回傳同一 COM 物件的新參照（AddRef），供跨次掃描保留。"""
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(_vt(ptr)[1])(ptr)
    return ctypes.c_void_p(ptr.value)


# v3.9.0：字幕區／與會者名單容器快取（新版 Teams 為 WebView2，UIA 很慢：完整掃描主視窗約 1.8 秒，
# 原本每次 0.075 秒的淺層掃描只拿得到個位數節點，字幕區與名單幾乎從未被讀到）
ZONE_DISCOVERY_STEP_S = 0.4  # 每次輪詢最多花在探索的時間；探索可跨多次輪詢接續，直到整棵樹走完
ZONE_DISCOVERY_MAX_NODES = 6000
ZONE_RETRY_S = 15.0
ZONE_REFRESH_S = 60.0
ZONE_SCAN_BUDGET_S = 0.25
MAX_CACHED_ZONES = 4
# v4.0（#106）：字幕區不再一個節點一個節點走（每個節點 4–6 次跨行程呼叫，忙的時候每次還要等 GIL，0.25 秒常常走不到字幕文字），
# 改成對記住的字幕容器呼叫一次 FindAllBuildCache（一次跨行程呼叫帶回所有子孫的種類／名字／識別碼），再在本機讀快取。
# 只讀最後 CAPTION_READ_MAX_ELEMS 個（最新的字幕在最後面）。不支援或失敗時退回原本的走訪。
CAPTION_READ_MAX_ELEMS = 400
# v4.0（#106）：UI Automation 開不成時（這次啟動的監看整場只看標題、一個名字都配不到），每輪輪詢到期就再試，間隔遞增
UIA_OPEN_RETRY_S = (2.0, 5.0, 15.0, 30.0, 60.0)
# v4.0（#106）：Teams 字幕這麼多秒內有變化 = 會議正在進行（Windows 沒記到 Teams 用麥克風時也一樣優先這個視窗）
CAPTION_LIVE_S = 20.0
# 找過字幕區卻沒有的 Teams 視窗（例如停在聊天頁的主視窗），這麼久內讓同一個程式的其他視窗先試
NO_CAPTION_MARK_S = 300.0


def _read_bstr(getter_fn, obj_ptr: ctypes.c_void_p) -> str:
    b = ctypes.c_void_p()
    try:
        hr = getter_fn(obj_ptr, ctypes.byref(b))
        if hr == 0 and b.value:
            return ctypes.wstring_at(b.value)
    except Exception:
        pass
    finally:
        if b.value:
            oleaut32.SysFreeString(b.value)
    return ""


# v4.0（#106）：讀本機快取的值用不放開 GIL 的呼叫（x64 只有一種呼叫慣例，COM 方法也能這樣叫）
_UIA_CONTROLTYPE, _UIA_NAME, _UIA_AUTOMATIONID, _UIA_ITEMSTATUS = 30003, 30005, 30011, 30026
_PF_INT = ctypes.PYFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
_PF_ELEM = ctypes.PYFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))
_PF_BSTR = ctypes.PYFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
_PF_REL = ctypes.PYFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
_PF_FREE = ctypes.PYFUNCTYPE(None, ctypes.c_void_p)(ctypes.cast(oleaut32.SysFreeString, ctypes.c_void_p).value)


def _cached_bstr(fn_addr, obj_ptr: ctypes.c_void_p) -> str:
    b = ctypes.c_void_p()
    try:
        if _PF_BSTR(fn_addr)(obj_ptr, ctypes.byref(b)) == 0 and b.value:
            return ctypes.wstring_at(b.value)
    except Exception:  # noqa: BLE001
        pass
    finally:
        if b.value:
            _PF_FREE(b.value)
    return ""


def _ad_name_pair(parts: List[str]) -> str:
    """前兩段是 AD 格式「姓, 名」時回傳「姓, 名」，否則回傳空字串。"""
    if len(parts) < 2:
        return ""
    p1 = _ROLE_SUFFIX_RE.sub("", parts[1]).strip()
    pair = f"{parts[0].strip()}, {p1}"
    if (_AD_NAME_RE.fullmatch(pair) and not _PARTICIPANT_STATUS_RE.search(p1)
            and not re.search(r"organi[sz]er|attendee|^you$", p1, re.IGNORECASE)):
        return pair
    return ""


def clean_person_name(raw: str) -> str:
    s = re.sub(r"\s+", " ", (raw or "")).strip(" \t\r\n,，:;：|-·•")
    if not s or len(s) > 64:
        return ""
    parts = [p.strip() for p in re.split(r"[,，]", s) if p.strip()]
    # v3.9.0：AD 格式「Smith, John, Muted」／「Smith, John (Guest)」前兩段是姓名，不能只留「Smith」
    lead = 2 if _ad_name_pair(parts) else 1
    if len(parts) > lead and any(_PARTICIPANT_STATUS_RE.search(p) for p in parts[lead:]):
        s = ", ".join(parts[:lead])
    for _ in range(3):
        stripped = _ROLE_SUFFIX_RE.sub("", s).strip(" \t,，:;：|-·•")
        if stripped == s:
            break
        s = stripped
    for pat in _SPEAKING_PATTERNS:
        m = pat.match(s)
        if m:
            s = m.group("name").strip(" \t,，:;：|-·•")
            s = _ROLE_SUFFIX_RE.sub("", s).strip(" \t,，:;：|-·•")
            break
    if not s or len(s) > 48:
        return ""
    low = s.lower()
    if low in _GENERIC_UI_WORDS or _UI_PHRASE_RE.search(s):
        return ""
    core = re.sub(r"\s*[\(（][^)）]{0,20}[\)）]\s*", " ", s).strip().lower()
    if core in _GENERIC_UI_WORDS:  # 「文字（限制級）」「Voice (Locked)」
        return ""
    if re.fullmatch(r"[\d\W_]+", s):
        return ""
    return s


# v3.9.0：會議主旨常見字樣（Teams 會議視窗標題「主旨 | Microsoft Teams」不能當人名）
_MEETING_SUBJECT_RE = re.compile(
    r"(\b(?:issues?|meetings?|review|sync|weekly|daily|stand-?up|kick-?off|demo|training|workshop|webinar|updates?|plan|"
    r"planning|projects?|status|report|discussion|interview|session|town\s*hall|all\s*hands|q&a|agenda)\b|"
    r"issue|1\s*[:：]\s*1|"
    r"會議|討論|週會|周會|例會|月會|早會|檢討|專案|项目|專題|簡報|報告|說明|培訓|訓練|教育|面試|進度|會報|"
    r"異常|問題|處理|改善|膠|急|測試|上線|規劃|會談|研討|分享會|說明會|審查)",
    re.IGNORECASE,
)
_AD_NAME_RE = re.compile(r"[A-Z][A-Za-z.'\-]*, [A-Z][A-Za-z.'\-]*(?: [A-Z][A-Za-z.'\-]*){0,2}")


# v3.72（#90）：公司／組織名稱（Teams 標題「聊天 | CONTOSO INFORMATION INC. | 帳號 | Microsoft Teams」的那一段）不是人名
_ORG_NAME_RE = re.compile(
    r"(?:\b(?:inc|ltd|llc|corp|corporation|co|company|gmbh|plc|limited|group|holdings?|technolog(?:y|ies)|"
    r"information|international|systems?|solutions?|university|institute|department|dept|team|bank)\b\.?|"
    r"公司|有限|集團|股份|企業|大學|學院|研究所|部門|事業部|銀行|工作室|團隊)",
    re.IGNORECASE,
)


def looks_like_org_name(name: str) -> bool:
    return bool(_ORG_NAME_RE.search(name or ""))


# v3.73（#90）：Teams「聊天」分頁在各介面語言的名字（標題第一段）
TEAMS_CHAT_WORDS = frozenset({
    "聊天", "聊天室", "chat", "chats", "チャット", "채팅", "trò chuyện", "แชท", "obrolan", "conversation", "conversations",
})


_GENERIC_UI_WORDS.update(TEAMS_CHAT_WORDS)  # 標題第一段是聊天分頁名 → title_peer_candidate 跳過它看下一段


def is_teams_chat_title(title: str) -> bool:
    """v3.72：Teams 主視窗停在「聊天」頁（第一段是「聊天」/「Chat」/「チャット」…）。開會中這個視窗的聊天對象不是正在講話的人。"""
    first = re.sub(r"\s+", " ", (title or "").split("|", 1)[0]).strip().lower()
    return first in TEAMS_CHAT_WORDS


def _title_segments_without_tenant(title: str) -> List[str]:
    """v3.73（#100）：Teams 標題結尾是「… | 租用戶 | 登入帳號 email | Microsoft Teams」，email 前一段一定是租用戶（公司），
    不靠名稱像不像公司（FABRIKAM、範例科技、Contoso 都沒有組織字）。回傳租用戶之前的段落；沒有 email 就原樣回傳。
    前面的 email 可能是外部對象的聊天名稱，所以看最後一個。"""
    segs = [p.strip() for p in (title or "").split("|") if p.strip()]
    k = max((i for i, p in enumerate(segs) if _EMAIL_RE.search(p)), default=-1)
    if k < 0:
        return segs
    return segs[:k - 1] if k >= 2 else segs[:k]


def looks_like_person_name(name: str) -> bool:
    """標題片段是否像人名（而不是會議主旨）。只用在格式模糊的「X | Microsoft Teams」標題。"""
    s = (name or "").strip()
    if not s or len(s) > 40:
        return False
    if looks_like_org_name(s):
        return False
    if re.search(r"\d", s) or s[0] in "([{（【「『<":
        return False
    if s.lower() in _GENERIC_UI_WORDS:  # v3.9.0：「人員」「我自己的影片」等介面字樣
        return False
    if _MEETING_SUBJECT_RE.search(s):
        return False
    # v3.9.0：AD 格式「Smith, John」／「Chen, Aaron (陳小明)」是人名（每個字大寫開頭）；含逗號的句子仍拒絕
    if _AD_NAME_RE.fullmatch(re.sub(r"\s*[\(（][^)）]{1,20}[\)）]\s*$", "", s)):
        s = s.replace(",", " ", 1)
    if re.search(r"[!?！？。，,;；:：/\\#@&+=*|]", s):
        return False
    core = re.sub(r"\s*[\(（][^)）]{1,20}[\)）]\s*", " ", s).strip()  # 允許「Aaron Chen (陳小明)」
    cjk = re.findall(r"[㐀-鿿]", core)
    latin_words = re.findall(r"[A-Za-z][A-Za-z.'\-]*", core)
    if cjk and not latin_words:
        return 2 <= len(cjk) <= 5
    if latin_words and len(latin_words) > 4:
        return False
    return bool(latin_words) or bool(cjk)


def extract_peer_from_window_title(title: str, app_name: str) -> str:
    """明確的一對一格式（與 X 的通話／Call with X／Chat | X）才直接採用；
    模糊的「X | Microsoft Teams」交給 title_peer_candidate() 再依與會者名單判斷。"""
    t = re.sub(r"\s+", " ", (title or "")).strip()
    if not t:
        return ""
    for pat in (
        re.compile(r"^與\s*(.+?)\s*(?:的通話|通話中)"),
        re.compile(r"^Call with\s*(.+?)(?:\s*\||$)", re.IGNORECASE),
    ):
        m = pat.match(t)
        if m:
            return clean_person_name(m.group(1))
    if "|" in t and is_teams_chat_title(t):
        # v3.73（#90）：「Chat | X | 租用戶 | 帳號 | Microsoft Teams」：沒點開對話時 X 就是租用戶（公司）名稱，不是人；
        # 各語言的聊天頁都一樣處理（聊天／Chat／チャット／채팅…）
        segs = _title_segments_without_tenant(t)
        seg = segs[1] if len(segs) > 1 else ""
        if not seg or looks_like_org_name(seg) or _EMAIL_RE.search(seg) or seg.lower() in _GENERIC_UI_WORDS:
            return ""
        cand = clean_person_name(seg)
        return cand if cand and looks_like_person_name(cand) else ""
    if app_name == "LINE" and t.lower() not in ("line", "line通話", "line call"):
        cand = clean_person_name(re.sub(r"^LINE\s*[-–|]\s*", "", t, flags=re.IGNORECASE))
        if cand:
            return cand
    return ""


def title_peer_candidate(title: str, app_name: str) -> str:
    """Teams 視窗標題「X | Microsoft Teams」中的 X（一對一通話時是對方名字，會議時是會議主旨）。
    只回傳看起來像人名的；最後是否採用由 parse_uia_observations 依與會者名單決定。"""
    t = re.sub(r"\s+", " ", (title or "")).strip()
    if app_name != "Teams" or "|" not in t:
        return ""
    for seg in _title_segments_without_tenant(t):
        if seg.lower() in _GENERIC_UI_WORDS:
            continue
        cand = clean_person_name(seg)
        return cand if cand and looks_like_person_name(cand) else ""
    return ""


def _name_tokens(name: str) -> List[str]:
    s = clean_person_name(name) or (name or "").strip()
    return sorted(t.lower() for t in re.findall(r"[A-Za-z]+|[㐀-鿿]+", s))


def same_person(a: str, b: str) -> bool:
    """v3.9.0：兩個顯示名稱是否同一人（不分大小寫、忽略標點與「姓, 名」順序）。"""
    if not a or not b:
        return False
    if a.strip().lower() == b.strip().lower():
        return True
    ta = _name_tokens(a)
    return bool(ta) and ta == _name_tokens(b)


def self_name_from_title(title: str) -> str:
    """v3.9.0：Teams 視窗標題中的登入帳號「Alex.Chen@contoso.com」→「Alex Chen」（候選，之後以名單寫法為準）。"""
    # 登入帳號是「… | 帳號 | Microsoft Teams」最後一個 email 片段；前面的 email 可能是外部對象的聊天名稱
    for seg in reversed([p.strip() for p in (title or "").split("|")]):
        m = _EMAIL_RE.search(seg)
        if not m:
            continue
        parts = [re.sub(r"\d+", "", p) for p in re.split(r"[._\-+%]+", m.group(1))]
        parts = [p for p in parts if p]
        if parts:
            return " ".join(p[:1].upper() + p[1:].lower() for p in parts)
    return ""


def resolve_self_name(cand: str, names: List[str]) -> str:
    """帳號推得的名字對到名單／字幕講者時改用名單寫法（例「Chen, Alex」「Alex Chen (李小明)」）。"""
    if not cand:
        return ""
    for n in names:
        if same_person(n, cand):
            return n
    ct = _name_tokens(cand)
    if len(ct) >= 2:
        for n in names:
            nt = _name_tokens(n)
            if all(t in nt for t in ct):
                return n
    return cand


_CJK_RE = re.compile(r"[㐀-鿿]")
CAPTION_MATCH_MIN = 0.6
# v3.9.0：最相似的字幕必須比「其他講者」的最佳字幕高出這麼多才採用，兩人說法相近時寧可不配
CAPTION_MATCH_MARGIN = 0.15
SHORT_STABLE_S = 1.0  # v4.0.9（#134）：很短的句子，字幕要這麼久沒再變才算（字幕是逐字長出來的）


def _norm_for_match(text: str) -> str:
    return to_simplified((text or "").lower())


def caption_similarity(asr_text: str, caption_text: str) -> float:
    """我們的辨識文字與 Teams 即時字幕的相似度（0～1）。
    v3.9.0：中文沒有空白，改逐字比對（SequenceMatcher 相符字數 / 較短一方字數），且先統一成簡體
    （Teams 字幕可能是簡體、我們輸出繁體）；拉丁文字仍用詞重疊。"""
    a = _norm_for_match(asr_text)
    b = _norm_for_match(caption_text)
    a_cjk = "".join(_CJK_RE.findall(a))
    b_cjk = "".join(_CJK_RE.findall(b))
    score = 0.0
    if len(a_cjk) >= 4 and len(b_cjk) >= 4:
        sm = difflib.SequenceMatcher(None, a_cjk, b_cjk, autojunk=False)
        # v3.9.0 修正：只算 ≥2 字的相符片段（單字「我、這、一、要…」在長字幕裡處處都有），
        # 並且相符片段必須集中在一段：取「片段總字數 / max(較短一方字數, 片段在較長一方的跨度)」最大的連續片段組。
        # 舊版把零散單字加總，不相關的兩句常拿到 0.6～0.75 而配錯講者。
        blocks = [blk for blk in sm.get_matching_blocks() if blk.size >= 2]
        shorter = min(len(a_cjk), len(b_cjk))
        a_longer = len(a_cjk) > len(b_cjk)
        for i in range(len(blocks)):
            total = 0
            for j in range(i, len(blocks)):
                total += blocks[j].size
                if a_longer:
                    span = blocks[j].a + blocks[j].size - blocks[i].a
                else:
                    span = blocks[j].b + blocks[j].size - blocks[i].b
                score = max(score, total / max(shorter, span))
    a_lat = re.sub(r"[\W_]+", " ", _CJK_RE.sub(" ", a)).split()
    b_lat = re.sub(r"[\W_]+", " ", _CJK_RE.sub(" ", b)).split()
    if len(a_lat) >= 2 and len(b_lat) >= 2:
        sa, sb = set(a_lat), set(b_lat)
        score = max(score, len(sa & sb) / max(1, min(len(sa), len(sb))))
        ja, jb = " ".join(a_lat), " ".join(b_lat)
        if len(ja) >= 6 and (ja in jb or jb in ja):
            score = 1.0
    return score


def short_match_key(text: str) -> Tuple[str, int]:
    """v4.0.9（#134）：太短、caption_similarity 算不出來的句子（中文不到 4 字而且拉丁字不到 2 個，例「好。」「沒問題」「OK」）
    → (比對用的字, 幾個單位)；夠長的句子回 ("", 0)，照舊用相似度。"""
    s = _norm_for_match(text)
    cjk = len(_CJK_RE.findall(s))
    lat = len(re.sub(r"[\W_]+", " ", _CJK_RE.sub(" ", s)).split())
    key = re.sub(r"[\W_]+", "", s)
    return (key, cjk + lat) if key and cjk < 4 and lat < 2 else ("", 0)


_CLAUSE_SPLIT_RE = re.compile(r"[，。！？、；：,.!?;:…]+")


def new_caption_clauses(before: List[Tuple[str, str]], after: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """兩次讀到的字幕面板之間新出現的小句 [(講者, 小句)]（用標點切開，去標點、轉小寫簡體）。
    照順序對齊：捲掉的舊字幕不影響，還在面板上的舊字幕不會算成新的，兩個人先後講一樣的話也各算各的。"""

    def flat(pairs: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
        return [(spk, c) for spk, txt in pairs for part in _CLAUSE_SPLIT_RE.split(txt)
                if (c := re.sub(r"[\W_]+", "", _norm_for_match(part)))]

    a, b = flat(before), flat(after)
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    return [x for tag, _i1, _i2, j1, j2 in ops if tag in ("insert", "replace") for x in b[j1:j2]]


def _strip_channel_suffix(name: str) -> str:
    s = re.sub(r"\s*(?:Official|TV|頻道|官方頻道|YouTube)\s*$", "", (name or "").strip(), flags=re.IGNORECASE).strip()
    return s or (name or "").strip()


_RELEASE_TAG_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:2160p|1080p|1080i|720p|576p|480p|4k|8k|uhd|fhd|hdr10\+?|hdr|dv|dovi|sdr|dts(?:-?hd)?(?:-?ma)?|truehd|atmos|"
    r"dd\+?(?:[257]\.[01])?|ddp(?:[257]\.[01])?|e?ac-?3|aac(?:[257]\.[01])?|flac|[257]\.1|x26[45]|h\.?26[45]|hevc|avc|av1|10bit|8bit|"
    r"blu-?ray|bdrip|brrip|bdremux|remux|web-?dl|webrip|hdtv|dvdrip|repack)(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def clean_release_name(name: str) -> str:
    """v3.20.1：影片檔名當講者提示時去掉 2160p、DTS、x265、BluRay 這類發行標籤與年份（「星际巡舰(2012) 2160p DTS」）。"""
    s = (name or "").strip()
    if s.count(".") >= 2 and " " not in s:
        s = s.replace(".", " ")
    s = s.replace("_", " ")
    tagged = bool(_RELEASE_TAG_RE.search(s))
    s = _RELEASE_TAG_RE.sub(" ", s)
    s = re.sub(r"[(\[（【]\s*(?:19|20)\d{2}\s*[)\]）】]", " ", s)
    if tagged:
        s = re.sub(r"(?<!\d)(?:19|20)\d{2}(?!\d)", " ", s)
        s = re.sub(r"-[A-Za-z0-9]{2,12}$", " ", s.strip())  # 發行組「-RARBG」
    s = re.sub(r"[(\[（【]\s*[)\]）】]", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -–_.·|[](){}【】（）")
    return s or (name or "").strip()


_NOTIFY_PREFIX_RE = re.compile(r"^\(\d+\+?\)\s*")


def _foreground_hwnd() -> int:
    return int(user32.GetForegroundWindow() or 0)


def media_context_key(snap: "UiaSpeakerSnapshot") -> str:
    """v3.20.1：「正在出聲的是哪一部影片」：程式＋視窗標題（去掉「(3) 」這種通知數字）。"""
    title = _NOTIFY_PREFIX_RE.sub("", re.sub(r"\s+", " ", snap.window_title or "").strip())
    if not title:
        return ""
    return f"{(snap.process_name or '').lower()}|{title}"


_MEDIA_EXT_RE = re.compile(r"\.(?:mp4|mkv|webm|avi|mov|wmv|flv|ts|m2ts|rmvb|mp3|m4a|wav|flac|ogg|opus)\b", re.IGNORECASE)
_TITLE_SUFFIX_RE = re.compile(
    r"\s*[-–|]\s*(?:Google Chrome|Microsoft\u200b? Edge|Mozilla Firefox|Brave|YouTube|Twitch|Bilibili|哔哩哔哩|bilibili)\s*$", re.IGNORECASE)
# 播放器／平台的名字（比對時去掉空白與符號、不分大小寫）
_PLAYER_NAME_KEYS = {
    "potplayer", "daumpotplayer", "vlc", "vlcmediaplayer", "mpchc", "mpcbe", "mediaplayerclassic", "mpv", "mpvnet", "kmplayer",
    "gomplayer", "smplayer", "mediaplayer", "windowsmediaplayer", "媒體播放器", "媒体播放器", "電影與電視", "moviestv", "filmstv",
    "spotify", "foobar2000", "itunes", "applemusic", "youtube", "youtubemusic", "twitch", "bilibili", "netflix", "disney",
    "googlechrome", "chrome", "microsoftedge", "edge", "firefox", "mozillafirefox", "brave", "瀏覽器影音", "瀏覽器", "桌面視窗",
}


def _name_key(s: str) -> str:
    return re.sub(r"[\W_]+", "", (s or "").lower())


def is_player_or_title(name: str, window_title: str = "", app_name: str = "") -> bool:
    """v3.26（#49）：講者名字不可以是播放器名或片名（以前整場的講者可能叫播放器名或片名）。
    片名 = 視窗標題去掉瀏覽器／平台／播放器名之後的整段、標題的第一段、帶影音副檔名的那一段（含清掉發行標籤後的樣子）。"""
    k = _name_key(name)
    if not k:
        return True
    if k in _PLAYER_NAME_KEYS or k in {_name_key(v) for v in MEDIA_PROCESS_APPS.values()} or (app_name and k == _name_key(app_name)):
        return True
    t = re.sub(r"\s+", " ", window_title or "").strip()
    if not t:
        return False
    prev = None
    while prev != t:  # 「片名 - YouTube - Google Chrome」要去兩層
        prev, t = t, _TITLE_SUFFIX_RE.sub("", t).strip()
    parts = [p.strip() for p in re.split(r"\s+[-–|]\s+", t) if p.strip()]
    while len(parts) > 1 and _name_key(parts[-1]) in _PLAYER_NAME_KEYS:
        parts.pop()  # 「片名 - PotPlayer」
    cands = {" - ".join(parts)}
    if parts:
        cands.add(parts[0])
    cands |= {p for p in parts if _MEDIA_EXT_RE.search(p)}
    keys = set()
    for c in cands:
        base = _MEDIA_EXT_RE.sub("", c).strip()
        keys |= {_name_key(c), _name_key(base), _name_key(clean_release_name(base))}
    keys.discard("")
    return k in keys


def extract_media_host_from_title(title: str, app_name: str = "") -> str:
    """
    從 YouTube／Podcast／影音播放器標題中解析主講者或頻道名稱。
    例：「...【亮哥精選｜郭正亮】@funseeTW @郭正亮頻道 - YouTube - Google Chrome」→「郭正亮」
    v3.26：結果不可以是播放器名或片名（is_player_or_title）；本機播放器的標題是「檔名 - 播放器名」，兩段都不是人。
    """
    got = _media_host_from_title(title, app_name)
    return "" if (got and is_player_or_title(got, title, app_name)) else got


def _media_host_from_title(title: str, app_name: str = "") -> str:
    t = re.sub(r"\s+", " ", (title or "")).strip()
    if not t:
        return ""
    # 移除瀏覽器與平台後綴
    t_clean = re.sub(r"\s*[-–|]\s*(?:Google Chrome|Microsoft Edge|Mozilla Firefox|Brave)\s*$", "", t, flags=re.IGNORECASE)
    no_platform = re.sub(r"\s*[-–|]\s*(?:YouTube|Twitch|Bilibili)\s*$", "", t_clean, flags=re.IGNORECASE).strip()
    # v3.13：只有影音平台頁面或影音檔名才用「標題 - 講者」與檔名規則；一般程式（鎖定視窗「tk」、LunaTranslator、
    # 「文件 - Word」）的視窗標題不是講者（使用者錄影時逐字稿每行都標【tk】）
    is_media = (no_platform != t_clean.strip() or bool(re.search(r"\.(?:mp4|mkv|webm|avi|mov|mp3|m4a|wav|flac)\b", t, re.IGNORECASE))
                or app_name in MEDIA_PROCESS_APPS.values() or app_name in ("YouTube", "Bilibili", "Twitch", "瀏覽器影音"))
    t_clean = no_platform

    # 1) 優先擷取標題方括號內的「主題｜講者姓名」或最後出現的人名/頻道
    for m in re.finditer(r"[【\[]\s*[^】\]｜|]+[｜|]\s*([^】\]｜|]{2,20})\s*[】\]]", t_clean):
        cand = _strip_channel_suffix(m.group(1))
        if cand and cand.lower() not in _GENERIC_UI_WORDS:
            return cand

    # 2) 擷取 @頻道主（偏好含中文或長於純英文縮寫者）
    handles = [m.group(1).strip() for m in re.finditer(r"@([A-Za-z0-9_\u4e00-\u9fff\u3040-\u30ff]+)", t_clean)]
    cjk_handles = [h for h in handles if re.search(r"[\u4e00-\u9fff]", h)]
    if cjk_handles:
        return _strip_channel_suffix(cjk_handles[-1])

    if not is_media:
        return ""
    # 3) v3.26：影音檔名（片名）不是講者（3.20.1 以前直接拿來當講者名，整場看到「星際旅程5：失落國度」）；
    #    本機播放器的標題是「檔名 - 播放器名」，下一條的「標題 - 講者」也不適用
    if _MEDIA_EXT_RE.search(t_clean) or app_name in MEDIA_PROCESS_APPS.values():
        return ""
    # 4) 「標題 - 講者/頻道」常見格式
    if " - " in t_clean:
        tail = t_clean.split(" - ")[-1].strip()
        tail_clean = _strip_channel_suffix(re.sub(r"@\S+", "", tail).strip())
        if 2 <= len(tail_clean) <= 28 and tail_clean.lower() not in _GENERIC_UI_WORDS:
            return tail_clean
    if handles:
        return _strip_channel_suffix(handles[0])

    return ""


def _clean_ocr_host_candidates(ocr_lines: List[str], window_title: str) -> str:
    """從視窗擷圖 WinRT OCR 行文字中提取最像頻道／主持人／講者名牌的字串。"""
    for line in ocr_lines:
        s = re.sub(r"\s+", " ", line).strip(" \t|•·:;：")
        if len(s) < 2 or len(s) > 24:
            continue
        if re.fullmatch(r"[\d:/.,\-\s]+", s):
            continue
        m_kw = re.match(r"^(?:主講人|主持人|來賓|講者|Speaker|Host)\s*[:：]\s*(.+)$", s, re.IGNORECASE)
        if m_kw:
            return _strip_channel_suffix(m_kw.group(1))
        # 若視窗截圖出現「XXX頻道」且沒有多餘雜字，或同時出現在標題中
        if s.endswith(("頻道", "TV", "Channel")) and 3 <= len(s) <= 16:
            return _strip_channel_suffix(s)
        # v3.26：以前「畫面上的字也出現在視窗標題裡」就當成講者，抓到的幾乎都是片名（播放器畫面與網頁都會顯示片名）→ 拿掉
    return ""


def _capture_hwnd_bmp(hwnd: int, out_path: Path) -> bool:
    """透過 Win32 PrintWindow 將目標視窗內容擷取成暫存 BMP（免任何外部套件）。"""
    rect = ctypes.wintypes.RECT()
    if not user32.GetWindowRect(ctypes.wintypes.HWND(hwnd), ctypes.byref(rect)):
        return False
    w = max(0, rect.right - rect.left)
    h = max(0, rect.bottom - rect.top)
    if w < 120 or h < 120:
        return False
    # 上限取視窗大小以免高解析 4K 視窗浪費記憶體
    cw = min(w, 1920)
    ch = min(h, 1080)

    hdc_win = user32.GetWindowDC(ctypes.wintypes.HWND(hwnd))
    if not hdc_win:
        return False
    hdc_mem = None
    hbmp = None
    old_obj = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_win, cw, ch)
        if not hdc_mem or not hbmp:
            return False
        old_obj = gdi32.SelectObject(hdc_mem, hbmp)
        ok = bool(user32.PrintWindow(ctypes.wintypes.HWND(hwnd), hdc_mem, 2))
        if not ok:
            ok = bool(user32.PrintWindow(ctypes.wintypes.HWND(hwnd), hdc_mem, 0))
        if not ok:
            return False

        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = cw
        bmi.biHeight = -ch  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 24
        bmi.biCompression = 0  # BI_RGB
        row_stride = ((cw * 3 + 3) // 4) * 4
        img_bytes = row_stride * ch
        buf = (ctypes.c_ubyte * img_bytes)()
        got = gdi32.GetDIBits(hdc_mem, hbmp, 0, ch, buf, ctypes.byref(bmi), 0)
        if got <= 0:
            return False

        header = struct.pack("<2sIHHI", b"BM", 54 + img_bytes, 0, 0, 54) + bytes(bmi)
        with out_path.open("wb") as f:
            f.write(header)
            f.write(bytes(buf))
        return True
    except Exception:
        return False
    finally:
        if hdc_mem and old_obj:
            gdi32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(ctypes.wintypes.HWND(hwnd), hdc_win)


def run_window_ocr(hwnd: int) -> List[str]:
    """對指定視窗執行一次 Windows 內建 WinRT OCR（完全免裝額外 OCR 套件）。"""
    tmp_dir = Path(tempfile.gettempdir())
    bmp_path = tmp_dir / f"tlt_ocr_{hwnd}_{os.getpid()}.bmp"
    try:
        if not _capture_hwnd_bmp(hwnd, bmp_path):
            return []
        ps = rf"""
$ErrorActionPreference = 'Stop'
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{ $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' }})[0]
function AwaitOp($op, $resType) {{
    $t = $asTask.MakeGenericMethod($resType).Invoke($null, @($op))
    $t.Wait(3500) | Out-Null
    return $t.Result
}}
$f = AwaitOp([Windows.Storage.StorageFile]::GetFileFromPathAsync('{str(bmp_path)}'), [Windows.Storage.StorageFile])
$st = AwaitOp($f.OpenAsync([Windows.Storage.FileAccessMode]::Read), [Windows.Storage.Streams.IRandomAccessStream])
$dec = AwaitOp([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($st), [Windows.Graphics.Imaging.BitmapDecoder])
$sb = AwaitOp($dec.GetSoftwareBitmapAsync(), [Windows.Graphics.Imaging.SoftwareBitmap])
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $eng) {{
    $lang = [Windows.Globalization.Language]::new('zh-Hant-TW')
    $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
}}
if ($eng) {{
    $res = AwaitOp($eng.RecognizeAsync($sb), [Windows.Media.Ocr.OcrResult])
    if ($res) {{ $res.Lines | ForEach-Object {{ $_.Text }} }}
}}
"""
        flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            creationflags=flags,
        )
        return [ln.strip() for ln in out.splitlines() if ln.strip()]
    except Exception:
        return []
    finally:
        bmp_path.unlink(missing_ok=True)


@dataclass
class UiaNodeInfo:
    depth: int
    control_type: int
    name: str
    automation_id: str
    item_status: str
    in_caption_zone: bool = False
    in_roster_zone: bool = False


@dataclass
class UiaSpeakerSnapshot:
    timestamp: float
    app_name: str = ""
    window_title: str = ""
    source_kind: str = "general_app"  # "meeting" | "media_host" | "general_app"
    hwnd: int = 0
    pid: int = 0
    process_name: str = ""
    active_speakers: List[str] = field(default_factory=list)
    caption_pairs: List[Tuple[str, str]] = field(default_factory=list)
    roster: List[str] = field(default_factory=list)
    single_peer: str = ""
    media_host: str = ""
    detected_url: str = ""
    self_name: str = ""  # v3.9.0：使用者本人在會議中的顯示名稱（自己的聲音不會出現在播放音訊中）


def parse_uia_observations(
    window_title: str,
    app_name: str,
    nodes: List[UiaNodeInfo],
    source_kind: str = "meeting",
    hwnd: int = 0,
    pid: int = 0,
    process_name: str = "",
) -> UiaSpeakerSnapshot:
    active: List[str] = []
    seen_active: set[str] = set()
    roster: List[str] = []
    seen_roster: set[str] = set()
    caption_texts: List[str] = []
    detected_url = ""

    single_peer = extract_peer_from_window_title(window_title, app_name) if source_kind == "meeting" else ""
    if single_peer:
        roster.append(single_peer)
        seen_roster.add(single_peer.lower())
    title_cand = title_peer_candidate(window_title, app_name) if (source_kind == "meeting" and not single_peer) else ""
    email_self = self_name_from_title(window_title) if (source_kind == "meeting" and app_name == "Teams") else ""
    marker_self = ""

    media_host = extract_media_host_from_title(window_title, app_name) if source_kind in ("media_host", "general_app") else ""

    for nd in nodes:
        nm = re.sub(r"\s+", " ", nd.name).strip()
        aid = nd.automation_id.strip()
        st = re.sub(r"\s+", " ", nd.item_status).strip()
        combined = f"{nm} {st}".strip()
        if not combined:
            continue

        # 瀏覽器網址列 URL（支援 YouTube oEmbed 直接查頻道主）
        if not detected_url and nd.control_type in (50004, 50020):  # Edit / Text
            if "youtube.com/watch" in nm or "youtu.be/" in nm:
                detected_url = nm if nm.startswith("http") else ("https://" + nm)

        if nd.in_caption_zone and nd.control_type in (50020, 50007, 50026, 50025):
            if nm and not _CAPTION_CONTAINER_RE.fullmatch(nm):
                caption_texts.append(nm)

        if source_kind == "meeting":
            # v3.9.0：自己的視訊格「我自己的影片, 名字, 狀態…」→ 本人名稱（不再把「我自己的影片」當與會者）
            m_self = _SELF_VIDEO_RE.match(nm)
            if m_self:
                # AD 格式「我自己的影片, Chen, Alex, 已取消靜音」前兩段才是名字
                ad_pair = _ad_name_pair([p for p in re.split(r"[,，]", nm[m_self.start("name"):]) if p.strip()])
                me = clean_person_name(ad_pair or m_self.group("name"))
                if me:
                    marker_self = marker_self or me
                    if me.lower() not in seen_roster:
                        seen_roster.add(me.lower())
                        roster.append(me)
                continue
            is_speaking_hint = False
            for pat in _SPEAKING_PATTERNS:
                if pat.search(nm) or (st and pat.search(st)):
                    is_speaking_hint = True
                    break
            if not is_speaking_hint and ("speaking" in aid.lower() or "正在說話" in combined or "is speaking" in combined.lower()):
                is_speaking_hint = True

            if is_speaking_hint:
                raw_for_name = nm or st
                person = clean_person_name(raw_for_name)
                if person and not _SELF_MARKER_RE.search(raw_for_name):
                    low = person.lower()
                    if low not in seen_active:
                        seen_active.add(low)
                        active.append(person)
                    if low not in seen_roster:
                        seen_roster.add(low)
                        roster.append(person)
                continue

            looks_like_participant = (
                nd.in_roster_zone
                or bool(_PARTICIPANT_STATUS_RE.search(combined))
                or nd.control_type == 50007
            )
            if looks_like_participant and nm and len(nm) <= 64 and _SELF_MARKER_RE.search(nm):
                # v3.9.0：名單中標示「(你)」「(You)」的是本人
                if not marker_self and (nd.in_roster_zone or nd.control_type == 50007):
                    marker_self = clean_person_name(_SELF_COMMA_TAG_RE.sub("", nm))
            elif looks_like_participant and nm and len(nm) <= 64:
                person = clean_person_name(nm)
                if person:
                    low = person.lower()
                    if low not in seen_roster:
                        seen_roster.add(low)
                        roster.append(person)
        else:
            # YouTube / 媒體頁面中由 UIA 補充抓 @頻道主
            if not media_host and nm.startswith("@") and 2 <= len(nm) <= 28:
                media_host = _strip_channel_suffix(nm[1:])

    caption_pairs: List[Tuple[str, str]] = []
    i = 0
    while i < len(caption_texts):
        line = caption_texts[i]
        m_colon = re.match(r"^([^:：]{1,40})\s*[:：]\s*(.{2,})$", line)
        if m_colon:
            spk = clean_person_name(m_colon.group(1))
            if spk:
                caption_pairs.append((spk, m_colon.group(2).strip()))
            i += 1
            continue
        if i + 1 < len(caption_texts):
            cand_spk = clean_person_name(line)
            next_txt = caption_texts[i + 1]
            if (
                cand_spk
                and len(cand_spk) <= 36
                and len(cand_spk.split()) <= 5
                and not cand_spk.endswith((".", "?", "!", "。", "？", "！"))
                and len(next_txt) >= 3
            ):
                caption_pairs.append((cand_spk, next_txt))
                if cand_spk.lower() not in seen_roster:
                    seen_roster.add(cand_spk.lower())
                    roster.append(cand_spk)
                i += 2
                continue
        i += 1

    # v3.9.0：本人（自己的視訊格／名單「(你)」優先，其次視窗標題的登入帳號，並改用名單寫法）。
    # 自己的聲音不會出現在系統／Teams 播放音訊中，所以本人不算一對一的「對方」
    self_name = marker_self or resolve_self_name(email_self, roster)

    def _is_self(n: str) -> bool:
        return bool(self_name) and same_person(n, self_name)

    if single_peer and _is_self(single_peer):
        single_peer = ""
    if title_cand and _is_self(title_cand):
        title_cand = ""
    active = [a for a in active if not _is_self(a)]
    if title_cand:
        # v3.9.0：「X | Microsoft Teams」——名單裡有 X 就是一對一通話對象；名單中另有 2 人以上是群組會議，
        # X 多半是會議主旨（例「(急)X100 外殼鬆脫issue」），不採用
        others = [r for r in roster if r.lower() != title_cand.lower() and not _is_self(r)]
        if title_cand.lower() in seen_roster or len(others) <= 1:
            single_peer = title_cand
            if title_cand.lower() not in seen_roster:
                roster.insert(0, title_cand)
                seen_roster.add(title_cand.lower())
    peers = [r for r in roster if not _is_self(r)]
    if source_kind == "meeting" and not single_peer and len(peers) == 1 and app_name:
        single_peer = peers[0]
    if media_host and media_host.lower() not in seen_roster:
        roster.append(media_host)

    return UiaSpeakerSnapshot(
        timestamp=time.time(),
        app_name=app_name,
        window_title=window_title,
        source_kind=source_kind,
        hwnd=hwnd,
        pid=pid,
        process_name=process_name,
        active_speakers=active,
        caption_pairs=caption_pairs,
        roster=roster,
        single_peer=single_peer,
        media_host=media_host,
        detected_url=detected_url,
        self_name=self_name,
    )


def _classify_window(exe_low: str, title: str) -> tuple[str, str]:
    """判斷視窗屬於 meeting / media_host / general_app 並回傳 (app_name, source_kind)。"""
    low_t = (title or "").lower()
    if exe_low in CHAT_PROCESS_APPS:
        return CHAT_PROCESS_APPS[exe_low], "meeting"
    if exe_low in MEDIA_PROCESS_APPS:
        return MEDIA_PROCESS_APPS[exe_low], "media_host"
    if exe_low in BROWSER_PROCESSES:
        for kw, rx in _MEETING_KW_RE:
            if rx.search(low_t):
                lbl = "Teams Web" if "teams" in kw else ("Google Meet" if "meet" in kw else kw.title())
                return lbl, "meeting"
        for kw, rx in _MEDIA_KW_RE:
            if rx.search(low_t):
                lbl = "YouTube" if "youtube" in kw else ("Bilibili" if "bilibili" in kw else ("Twitch" if "twitch" in kw else "瀏覽器影音"))
                return lbl, "media_host"
        if is_live_media_title(low_t):
            return "瀏覽器影音", "media_host"
        return ("Chrome" if "chrome" in exe_low else ("Edge" if "edge" in exe_low else "瀏覽器")), "general_app"
    clean_app = re.sub(r"\.exe$", "", exe_low, flags=re.IGNORECASE) or "桌面視窗"
    return clean_app, "general_app"


def inspect_window_under_point(x: int, y: int, self_pid: int) -> Optional[dict]:
    """供 Process Explorer 風格準心拖曳選取任意螢幕下的視窗使用。"""
    pt = ctypes.wintypes.POINT(int(x), int(y))
    hwnd_raw = user32.WindowFromPoint(pt)
    if not hwnd_raw:
        return None
    hwnd = user32.GetAncestor(hwnd_raw, 2) or hwnd_raw  # GA_ROOT = 2
    if not hwnd:
        return None
    pid = ctypes.wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    p_val = int(pid.value)
    if p_val == self_pid or p_val <= 0:
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, length + 1))
    if length > 0:
        user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value.strip()
    if not title or is_own_title(title):
        return None
    snap = {p: exe for p, _, exe in _snapshot_processes()}
    exe = snap.get(p_val, "")
    root_pid = find_root_pid_for_pid(p_val)
    app_name, source_kind = _classify_window(exe.lower(), title)
    return {
        "hwnd": int(hwnd),
        "pid": p_val,
        "root_pid": root_pid,
        "exe": exe,
        "title": title,
        "app_name": app_name,
        "source_kind": source_kind,
    }


def _enumerate_desktop_windows(self_pid: int, include_minimized: bool = False,
                               snapshot: Optional[list] = None) -> List[Tuple[int, int, int, str, str, str]]:
    """依 Z-order 回傳所有正常可見桌面視窗 [(hwnd, pid, root_pid, exe_low, title, cls)]。
    snapshot：v3.72 輪詢時跟音量查詢共用同一份行程快照。"""
    proc_map = {p: (pp, exe.lower()) for p, pp, exe in (snapshot if snapshot is not None else _snapshot_processes())}
    wins: List[Tuple[int, int, int, str, str, str]] = []

    def _root_of(p: int) -> int:
        if p not in proc_map:
            return p
        exe_l = proc_map[p][1]
        cur = p
        seen = {p}
        while cur in proc_map:
            pp = proc_map[cur][0]
            if pp <= 0 or pp in seen or pp not in proc_map or proc_map[pp][1] != exe_l:
                break
            seen.add(pp)
            cur = pp
        return cur

    def _cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        iconic = bool(user32.IsIconic(hwnd))
        if iconic and not include_minimized:
            return True
        # 先排除自己的程式再讀標題：GetWindowText 讀同一程式的視窗會送 WM_GETTEXT 給主執行緒，主執行緒忙時背景執行緒會卡住
        pid_dw = ctypes.wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_dw))
        pid = int(pid_dw.value)
        if pid <= 0 or pid == self_pid:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or is_own_title(title):
            return True
        cbuf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cbuf, 64)
        cls = cbuf.value
        if cls in _SKIP_SHELL_CLASSES:
            return True
        rc = ctypes.wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rc))
        if not iconic and ((rc.right - rc.left) < 260 or (rc.bottom - rc.top) < 180):
            return True
        exe_l = proc_map.get(pid, (0, ""))[1]
        wins.append((int(hwnd), pid, _root_of(pid), exe_l, title, cls))
        return True

    cb = WNDENUMPROC(_cb)
    user32.EnumWindows(cb, 0)
    return wins


def find_saved_window_target(saved_exe: str, saved_title: str, self_pid: int) -> Optional[dict]:
    """依上次鎖定的程式 (exe) 與視窗標題找回對應視窗（供啟動時自動鎖回上次來源）。

    同一程式有多個視窗時（例如多個瀏覽器分頁視窗），標題完全相同者優先，其次取標題相似度最高者，
    相似度相同時依 Z-order（最近使用）取最前面者。最小化的視窗也列入候選（音訊擷取以行程為單位）。
    """
    exe_low = (saved_exe or "").strip().lower()
    if not exe_low:
        return None
    want = (saved_title or "").strip()
    best = None
    best_score = -1.0
    for z, (hwnd, pid, root_pid, w_exe, title, _cls) in enumerate(_enumerate_desktop_windows(self_pid, include_minimized=True)):
        if w_exe != exe_low:
            continue
        if want and title == want:
            score = 2.0
        else:
            score = difflib.SequenceMatcher(None, want.lower(), title.lower()).ratio() if want else 0.0
        score -= z * 1e-6
        if score > best_score:
            best_score, best = score, (hwnd, pid, root_pid, title)
    if best is None:
        return None
    hwnd, pid, root_pid, title = best
    app_name, source_kind = _classify_window(exe_low, title)
    return {
        "hwnd": int(hwnd),
        "pid": int(pid),
        "root_pid": int(root_pid),
        "exe": saved_exe.strip(),
        "title": title,
        "app_name": app_name,
        "source_kind": source_kind,
        "restored": True,
        "title_match": "exact" if best_score >= 1.5 else ("similar" if best_score >= 0.5 else "same_app"),
    }


class _UiaScanner:
    """在同一 MTA COM 執行緒上安全執行 CoreAudio 出聲偵測與 UIAutomationCore 節點掃描。"""

    def __init__(self) -> None:
        self._p_uia = ctypes.c_void_p()
        self._p_walker = ctypes.c_void_p()
        self._elem_from_handle = None
        self._first_child = None
        self._next_sibling = None
        self._p_mm_enum = ctypes.c_void_p()
        self._cache_req = ctypes.c_void_p()  # v4.0：字幕容器一次讀完用的快取要求
        self._view_cond = ctypes.c_void_p()
        self._com_init = False
        self.open_tries = 0
        self.open_error = ""
        self.cached_reads = 0  # 用快速讀法讀字幕容器的次數（健康紀錄）
        self.walk_fallbacks = 0
        # hwnd -> {"title", "t", "elems": [(ptr, in_cap, in_ros)]}；只在掃描執行緒使用
        self._zones: Dict[int, dict] = {}
        # hwnd -> {"title", "queue", "zones", "seen"}：尚未走完的探索（可跨輪詢接續）
        self._discover: Dict[int, dict] = {}

    def _drop_zones(self, hwnd: int) -> None:
        z = self._zones.pop(hwnd, None)
        if z:
            for ptr, _c, _r in z["elems"]:
                _release(ptr)

    def _drop_discovery(self, hwnd: int) -> None:
        d = self._discover.pop(hwnd, None)
        if d:
            while d["queue"]:
                _release(d["queue"].popleft()[0])
            for ptr, _c, _r in d["zones"]:
                _release(ptr)

    def _prune_closed_windows(self) -> None:
        """v3.9.0：已關閉的視窗（IsWindow 失敗）釋放其快取容器與未完成的探索，避免 COM 參照一直累積。"""
        for hwnd in [h for h in set(self._zones) | set(self._discover) if not user32.IsWindow(ctypes.wintypes.HWND(h))]:
            self._drop_zones(hwnd)
            self._drop_discovery(hwnd)

    def ready(self) -> bool:
        """UI Automation 能用來讀視窗內容（3.75.1 以前只看 CoCreateInstance：走訪器沒拿到也回 True，之後每輪都只看標題）。"""
        return bool(self._p_uia.value and self._p_walker.value and self._elem_from_handle is not None)

    def open(self) -> bool:
        """v4.0（#106）：回傳 ready()；沒成功時 open_error 寫哪一步、錯誤碼（只有步驟名和數字，不含任何視窗內容），
        可以再呼叫一次重試（已經拿到的部分先放掉）。COM 每個執行緒只初始化一次（close() 對應一次 CoUninitialize）。"""
        self.open_tries += 1
        self.open_error = ""
        try:
            if not self._com_init:
                hr = ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
                self._com_init = True
                if hr not in (0, 1):
                    # RPC_E_CHANGED_MODE 等：這個執行緒已是別的模式，照樣試（UIA 在 STA 也能用），但記下來
                    self.open_error = f"coinit 0x{hr & 0xFFFFFFFF:08X}"
            if not self._p_mm_enum.value:
                ole32.CoCreateInstance(
                    ctypes.byref(_CLSID_MM_DEVICE_ENUM),
                    None,
                    1 | 4,
                    ctypes.byref(_IID_IMM_DEVICE_ENUM),
                    ctypes.byref(self._p_mm_enum),
                )
            if self.ready():
                return True
            _release(self._p_walker)
            _release(self._p_uia)
            self._release_cache_request()
            self._elem_from_handle = self._first_child = self._next_sibling = None
            ctypes.windll.LoadLibrary("UIAutomationCore.dll")
            hr = ole32.CoCreateInstance(
                ctypes.byref(_CLSID_CUI_AUTOMATION),
                None,
                1 | 4,
                ctypes.byref(_IID_IUI_AUTOMATION),
                ctypes.byref(self._p_uia),
            )
            if hr != 0 or not self._p_uia.value:
                self.open_error = f"create 0x{hr & 0xFFFFFFFF:08X}"
                _release(self._p_uia)
                return False
            uia_vt = _vt(self._p_uia)
            self._elem_from_handle = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)
            )(uia_vt[6])
            get_ctrl_walker = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(uia_vt[14])
            hr = get_ctrl_walker(self._p_uia, ctypes.byref(self._p_walker))
            if hr != 0 or not self._p_walker.value:
                self.open_error = f"walker 0x{hr & 0xFFFFFFFF:08X}"
                _release(self._p_walker)
                _release(self._p_uia)
                self._elem_from_handle = None
                return False
            wvt = _vt(self._p_walker)
            self._first_child = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(wvt[4])
            self._next_sibling = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(wvt[6])
            self._make_cache_request()
            return True
        except Exception as exc:  # noqa: BLE001
            self.open_error = f"exception {type(exc).__name__}"
            return False

    # ---- v4.0（#106）：字幕容器一次讀完（FindAllBuildCache） ----
    def _make_cache_request(self) -> None:
        """建立「種類、名字、識別碼、狀態」的快取要求與控制項檢視條件；任何一步失敗就不用快速讀法（退回走訪）。"""
        try:
            uvt = _vt(self._p_uia)
            req = ctypes.c_void_p()
            if ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(uvt[20])(self._p_uia, ctypes.byref(req)) != 0 or not req.value:
                return
            rvt = _vt(req)
            add_prop = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)(rvt[3])
            for prop in (_UIA_CONTROLTYPE, _UIA_NAME, _UIA_AUTOMATIONID, _UIA_ITEMSTATUS):
                if add_prop(req, prop) != 0:
                    _release(req)
                    return
            # AutomationElementMode_None：只要快取的值，不持有對方的元素（便宜，也不會留參照）
            ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)(rvt[11])(req, 0)
            cond = ctypes.c_void_p()
            if ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(uvt[18])(self._p_uia, ctypes.byref(cond)) != 0 or not cond.value:
                _release(req)
                return
            self._cache_req, self._view_cond = req, cond
        except Exception:  # noqa: BLE001
            self._release_cache_request()

    def _release_cache_request(self) -> None:
        _release(self._cache_req)
        _release(self._view_cond)

    def _read_zone_cached(
        self, zone: ctypes.c_void_p, in_cap: bool, in_ros: bool, source_kind: str, max_elems: int = CAPTION_READ_MAX_ELEMS
    ) -> Tuple[Optional[List[UiaNodeInfo]], bool]:
        """回傳 (節點, 容器是否還有效)；節點 None = 這次不能用快速讀法（呼叫端退回走訪）。
        一次跨行程呼叫取回容器所有子孫（文件順序）；之後只讀本機快取，用不放開 GIL 的呼叫（每個值幾微秒，
        不必每次跟忙碌的執行緒搶 GIL——3.75.1 在忙的程序裡每個節點要等上百毫秒）。"""
        if not self._cache_req.value or not self._view_cond.value:
            return None, True
        arr = ctypes.c_void_p()
        try:
            hr = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(_vt(zone)[8])(zone, 4, self._view_cond, self._cache_req, ctypes.byref(arr))  # TreeScope_Descendants
        except Exception:  # noqa: BLE001
            return None, True
        if hr != 0:
            _release(arr)
            # 容器已經不在（UIA_E_ELEMENTNOTAVAILABLE 等）→ 重新探索；其他錯誤退回走訪
            gone = (hr & 0xFFFFFFFF) in (0x80040201, 0x80131505, 0x800401FD, 0x80070578)
            return (None, not gone)
        nodes: List[UiaNodeInfo] = []
        try:
            if not arr.value:
                return nodes, self._zone_alive(zone)
            avt = _vt(arr)
            n = ctypes.c_int(0)
            _PF_INT(avt[3])(arr, ctypes.byref(n))
            get_el = _PF_ELEM(avt[4])
            for i in range(max(0, n.value - max_elems), n.value):
                el = ctypes.c_void_p()
                if get_el(arr, i, ctypes.byref(el)) != 0 or not el.value:
                    continue
                try:
                    evt = _vt(el)
                    ct = ctypes.c_int(0)
                    if _PF_INT(evt[53])(el, ctypes.byref(ct)) != 0:
                        continue
                    ct_val = int(ct.value)
                    if ct_val in _SKIP_CONTROL_TYPES:
                        continue
                    nm = _cached_bstr(evt[55], el)
                    aid = st = ""
                    if ct_val in (50000, 50004, 50007, 50020, 50025, 50026, 50030, 50032, 50033):
                        aid = _cached_bstr(evt[61], el)
                        if (nm or aid) and source_kind == "meeting":
                            st = _cached_bstr(evt[74], el)
                    if nm or st:
                        nodes.append(UiaNodeInfo(depth=1, control_type=ct_val, name=nm, automation_id=aid, item_status=st,
                                                 in_caption_zone=in_cap, in_roster_zone=in_ros))
                finally:
                    _PF_REL(_vt(el)[2])(el)
        finally:
            if arr.value:
                _PF_REL(_vt(arr)[2])(arr)
            arr.value = None
        # 什麼都沒讀到：可能容器已經被拿掉（有的提供者對已刪除的元素回空陣列而不是錯誤）→ 問一次它還在不在
        return nodes, (self._zone_alive(zone) if not nodes else True)

    @staticmethod
    def _zone_alive(zone: ctypes.c_void_p) -> bool:
        try:
            ct = ctypes.c_int(0)
            hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(_vt(zone)[21])(zone, ctypes.byref(ct))
            return hr == 0
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        for hwnd in list(self._zones):
            self._drop_zones(hwnd)
        for hwnd in list(self._discover):
            self._drop_discovery(hwnd)
        _release(self._p_mm_enum)
        self._release_cache_request()
        _release(self._p_walker)
        _release(self._p_uia)
        if self._com_init:
            self._com_init = False
            try:
                ole32.CoUninitialize()
            except Exception:
                pass

    def get_active_audio_peaks(self, snapshot: Optional[list] = None) -> Dict[int, float]:
        """透過 WASAPI IAudioSessionManager2 取得目前所有正在播放聲音之 PID 峰值音量。
        v3.72（#87）：聲音也算給代工行程的主人（Teams 的 WebView2 孫行程 → ms-teams.exe，audio_sessions.owner_pids）；
        整輪只拍一次行程快照（snapshot 由呼叫端傳入就共用；以前每個工作階段各拍一次）。"""
        peaks: Dict[int, float] = {}
        raw: List[Tuple[int, float, int]] = []
        if not self._p_mm_enum.value:
            return peaks
        p_dev = ctypes.c_void_p()
        p_mgr = ctypes.c_void_p()
        p_enum = ctypes.c_void_p()
        try:
            hr = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
            )(_vt(self._p_mm_enum)[4])(self._p_mm_enum, 0, 1, ctypes.byref(p_dev))
            if hr != 0 or not p_dev.value:
                return peaks
            hr = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(_vt(p_dev)[3])(p_dev, ctypes.byref(_IID_IAUDIO_SESSION_MGR2), 1, None, ctypes.byref(p_mgr))
            if hr != 0 or not p_mgr.value:
                return peaks
            hr = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(_vt(p_mgr)[5])(p_mgr, ctypes.byref(p_enum))
            if hr != 0 or not p_enum.value:
                return peaks
            cnt = ctypes.c_int(0)
            ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(_vt(p_enum)[3])(p_enum, ctypes.byref(cnt))
            get_sess = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(_vt(p_enum)[4])
            for idx in range(min(cnt.value, 96)):
                p_sc = ctypes.c_void_p()
                get_sess(p_enum, idx, ctypes.byref(p_sc))
                if not p_sc.value:
                    continue
                p_sc2 = ctypes.c_void_p()
                p_meter = ctypes.c_void_p()
                try:
                    qi = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(_vt(p_sc)[0])
                    qi(p_sc, ctypes.byref(_IID_IAUDIO_SESSION_CTRL2), ctypes.byref(p_sc2))
                    qi(p_sc, ctypes.byref(_IID_IAUDIO_METER_INFO), ctypes.byref(p_meter))
                    state = ctypes.c_int(0)
                    ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(_vt(p_sc)[3])(p_sc, ctypes.byref(state))
                    pid_dw = ctypes.wintypes.DWORD(0)
                    peak = ctypes.c_float(0.0)
                    if p_sc2.value:
                        ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.wintypes.DWORD))(_vt(p_sc2)[14])(p_sc2, ctypes.byref(pid_dw))
                    if p_meter.value:
                        ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float))(_vt(p_meter)[3])(p_meter, ctypes.byref(peak))
                    p_val = int(pid_dw.value)
                    pk = float(peak.value)
                    if p_val > 0 and (pk >= 0.002 or state.value == 1):
                        raw.append((p_val, pk, int(state.value)))
                finally:
                    _release(p_meter)
                    _release(p_sc2)
                    _release(p_sc)
        except Exception:
            pass
        finally:
            _release(p_enum)
            _release(p_mgr)
            _release(p_dev)
        if raw:
            peaks = peaks_from_sessions(raw, snapshot if snapshot is not None else _snapshot_processes(), CHAT_PROCESS_APPS)
        return peaks

    def scan_window(
        self,
        hwnd: int,
        title: str,
        app_name: str,
        source_kind: str = "meeting",
        pid: int = 0,
        process_name: str = "",
        max_nodes: int = 900,
        max_depth: int = 18,
        time_budget_s: float = 0.075,
        use_zone_cache: bool = False,
    ) -> UiaSpeakerSnapshot:
        """use_zone_cache（會議視窗）：偶爾完整掃描一次記住字幕區／名單容器，平常只掃這些子樹。"""
        if not self.ready():
            return parse_uia_observations(title, app_name, [], source_kind=source_kind, hwnd=hwnd, pid=pid, process_name=process_name)

        def parsed(nodes: List[UiaNodeInfo]) -> UiaSpeakerSnapshot:
            return parse_uia_observations(title, app_name, nodes, source_kind=source_kind, hwnd=hwnd, pid=pid, process_name=process_name)

        if use_zone_cache:
            now = time.monotonic()
            self._prune_closed_windows()
            z = self._zones.get(hwnd)
            if z and z["title"] != title:
                self._drop_zones(hwnd)
                z = None
            d = self._discover.get(hwnd)
            if d and d["title"] != title:
                self._drop_discovery(hwnd)
                d = None
            cached_nodes: Optional[List[UiaNodeInfo]] = None
            spent = 0.0
            if z and z["elems"]:
                t0 = time.perf_counter()
                # v4.0（#106）：字幕容器先讀、一次讀完（不受走訪預算截斷）；名單等其他容器照舊走訪
                cap_nodes: List[UiaNodeInfo] = []
                valid = True
                walk_elems = []
                for ptr, c, r in z["elems"]:
                    got = None
                    if c:
                        got, ok = self._read_zone_cached(ptr, c, r, source_kind)
                        valid = valid and ok
                    if got is None:
                        walk_elems.append((ptr, c, r))
                        if c:
                            self.walk_fallbacks += 1
                    else:
                        self.cached_reads += 1
                        cap_nodes.extend(got)
                nodes: List[UiaNodeInfo] = []
                if valid and walk_elems:
                    starts = deque((_addref(ptr), 0, c, r) for ptr, c, r in walk_elems)
                    nodes, _zones, valid = self._walk(starts, max(max_nodes, 1500), max_depth, ZONE_SCAN_BUDGET_S, source_kind, False)
                nodes = nodes + cap_nodes
                spent = time.perf_counter() - t0
                if valid:
                    cached_nodes = nodes
                else:
                    _log.debug("UIA zone cache for hwnd %s became invalid; rediscovering", hwnd)
                    self._drop_zones(hwnd)
                    z = None
            # v3.9.0：需要（重新）探索的情況——沒有快取；快取缺字幕區或名單（例如先找到名單、之後才開字幕）
            # 每 ZONE_RETRY_S 補找一次；完整快取每 ZONE_REFRESH_S 更新一次。探索期間照常使用舊快取，
            # 新探索完成才替換（舊版到期就丟掉快取，重新探索期間約 2 秒讀不到字幕）。
            if d is None and z is not None:
                complete = any(c for _p, c, _r in z["elems"]) and any(r for _p, _c, r in z["elems"])
                due = now - z["t"] >= (ZONE_REFRESH_S if complete else ZONE_RETRY_S)
            else:
                due = d is None
            if due:
                root = self._root_of(hwnd)
                if root is None:
                    return parsed(cached_nodes or [])
                d = {"title": title, "queue": deque([(root, 0, False, False)]), "zones": [], "seen": 0}
                self._discover[hwnd] = d
            if d is not None:
                budget_nodes = max(1, ZONE_DISCOVERY_MAX_NODES - d["seen"])
                # 與快取掃描共用每次輪詢 ≤ ZONE_DISCOVERY_STEP_S 的預算
                step_s = max(0.05, ZONE_DISCOVERY_STEP_S - spent)
                nodes, zones, _valid = self._walk(
                    d["queue"], budget_nodes, max(max_depth, 40), step_s, source_kind, True, keep_queue=True
                )
                d["seen"] += len(nodes)
                # v3.9.0 修正：超出上限的容器要全部釋放（舊版釋放 zones[MAX_CACHED_ZONES:]，中間幾個既沒快取也沒釋放）
                keep = max(0, MAX_CACHED_ZONES - len(d["zones"]))
                d["zones"].extend(zones[:keep])
                for extra in zones[keep:]:
                    _release(extra[0])
                has_cap = any(c for _p, c, _r in d["zones"])
                has_ros = any(r for _p, _c, r in d["zones"])
                if not d["queue"] or d["seen"] >= ZONE_DISCOVERY_MAX_NODES or (has_cap and has_ros):
                    self._discover.pop(hwnd, None)
                    while d["queue"]:
                        _release(d["queue"].popleft()[0])
                    prev = (any(c for _p, c, _r in z["elems"]), any(r for _p, _c, r in z["elems"])) if z is not None else None
                    if d["zones"] or z is None:
                        self._drop_zones(hwnd)
                        self._zones[hwnd] = {"title": title, "t": now, "elems": d["zones"]}
                    else:
                        z["t"] = now  # 這次什麼都沒找到：保留仍有效的舊快取
                    # v3.16：只在找到的區域有變化時記錄（Teams 字幕沒開時每 15 秒補找一次，以前一小時寫 100 多行一樣的）
                    if d["zones"] and (has_cap, has_ros) != prev:
                        _log.info("UIA zones found in %s window after %d nodes (caption=%s, roster=%s)",
                                  app_name, d["seen"], has_cap, has_ros)
                if cached_nodes is None and nodes:
                    return parsed(nodes)
            if cached_nodes is not None:
                return parsed(cached_nodes)

        root = self._root_of(hwnd)
        if root is None:
            return parsed([])
        nodes, _zones, _valid = self._walk(deque([(root, 0, False, False)]), max_nodes, max_depth, time_budget_s, source_kind, False)
        return parsed(nodes)

    def _root_of(self, hwnd: int) -> Optional[ctypes.c_void_p]:
        p_root = ctypes.c_void_p()
        hr = self._elem_from_handle(self._p_uia, ctypes.wintypes.HWND(hwnd), ctypes.byref(p_root))
        if hr != 0 or not p_root.value:
            return None
        return p_root

    def _walk(
        self,
        queue: "deque[Tuple[ctypes.c_void_p, int, bool, bool]]",
        max_nodes: int,
        max_depth: int,
        time_budget_s: float,
        source_kind: str,
        collect_zones: bool,
        keep_queue: bool = False,
    ) -> Tuple[List[UiaNodeInfo], List[Tuple[ctypes.c_void_p, bool, bool]], bool]:
        """廣度優先走訪 queue（就地取用）。回傳 (節點, 新找到的字幕區／名單容器（已 AddRef）, 起點是否都還有效)。
        keep_queue=True：時間或節點用完時保留剩下的 queue（探索下次接續），否則釋放。"""
        nodes: List[UiaNodeInfo] = []
        zones: List[Tuple[ctypes.c_void_p, bool, bool]] = []
        valid = True
        start_ids = {id(t[0]) for t in queue} if not keep_queue else set()
        t_deadline = time.perf_counter() + time_budget_s
        seen = 0

        try:
            while queue and seen < max_nodes and time.perf_counter() < t_deadline:
                cur, depth, in_cap, in_ros = queue.popleft()
                seen += 1
                try:
                    evt = _vt(cur)
                    get_ct = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(evt[21])
                    ct = ctypes.c_int(0)
                    hr_ct = get_ct(cur, ctypes.byref(ct))
                    if hr_ct != 0:
                        if id(cur) in start_ids:
                            valid = False  # 快取的容器已不存在（UIA_E_ELEMENTNOTAVAILABLE 等）
                        continue
                    ct_val = int(ct.value)
                    if depth > 0 and ct_val in _SKIP_CONTROL_TYPES:
                        continue

                    get_name = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(evt[23])
                    nm = _read_bstr(get_name, cur)

                    aid = ""
                    st = ""
                    if ct_val in (50000, 50004, 50007, 50020, 50025, 50026, 50030, 50032, 50033):
                        get_aid = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(evt[29])
                        aid = _read_bstr(get_aid, cur)
                        if (nm or aid) and source_kind == "meeting":
                            get_st = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(evt[42])
                            st = _read_bstr(get_st, cur)

                    is_cap = is_caption_container(ct_val, nm, aid)
                    is_ros = bool(_ROSTER_CONTAINER_RE.search(nm) or _ROSTER_CONTAINER_RE.search(aid))
                    next_cap = in_cap or is_cap
                    next_ros = in_ros or is_ros
                    if collect_zones and ((is_cap and not in_cap) or (is_ros and not in_ros)):
                        zones.append((_addref(cur), next_cap, next_ros))

                    if nm or st:
                        nodes.append(
                            UiaNodeInfo(
                                depth=depth,
                                control_type=ct_val,
                                name=nm,
                                automation_id=aid,
                                item_status=st,
                                in_caption_zone=next_cap,
                                in_roster_zone=next_ros,
                            )
                        )

                    if depth < max_depth:
                        child = ctypes.c_void_p()
                        self._first_child(self._p_walker, cur, ctypes.byref(child))
                        siblings_cap = 0
                        while child.value and siblings_cap < 75:
                            siblings_cap += 1
                            queue.append((child, depth + 1, next_cap, next_ros))
                            nxt = ctypes.c_void_p()
                            self._next_sibling(self._p_walker, child, ctypes.byref(nxt))
                            child = nxt
                        if child.value:
                            _release(child)
                finally:
                    _release(cur)
        finally:
            if not keep_queue:
                while queue:
                    rem, _, _, _ = queue.popleft()
                    _release(rem)
        return nodes, zones, valid


_MATCH_REASONS = ("caption", "active_speaker", "chat_peer", "media_host", "off", "no_snapshot", "no_captions",
                  "caption_below_min", "caption_margin", "caption_self", "no_text", "other")


def _new_health() -> dict:
    """v4.0（#106）：講者名字一路上每一步的次數（只有數字，U15）。停止或離開會議時記一行，讀不到名字時看得出卡在哪。"""
    return {"polls": 0, "uia_unready": 0, "meeting_polls": 0, "caption_zone_polls": 0, "caption_polls": 0, "probes": 0,
            "pairs_max": 0, "cached_reads": 0, "walk_fallbacks": 0, "finals": {k: 0 for k in _MATCH_REASONS}}


def _caption_hwnds(scanner: "_UiaScanner") -> set:
    """找到字幕區的視窗。"""
    return {h for h, z in getattr(scanner, "_zones", {}).items() if any(c for _p, c, _r in z["elems"])}


def _probe_due(scanner: "_UiaScanner", hwnd: int, title: str, last_probe: float) -> bool:
    """v4.0.9（#135）：這個視窗要不要再找一次字幕（從沒找過、換了標題、正在找，或離上次過了 ZONE_RETRY_S）。"""
    d = scanner._discover.get(hwnd)
    if d is not None and d["title"] == title:
        return True
    z = scanner._zones.get(hwnd)
    if z is None or z["title"] != title:
        return True
    return time.monotonic() - max(last_probe, 0.0 if hwnd in _caption_hwnds(scanner) else z["t"]) >= ZONE_RETRY_S


class ChatAppSpeakerMonitor:
    """
    綜合 CoreAudio 真實出聲偵測、Process Explorer 式視窗鎖定、Windows UIA、YouTube oEmbed
    與 WinRT 視窗畫面 OCR，穩定提供當前真正發聲的視窗來源與發言人／頻道主名稱。
    """

    def __init__(self, enabled: bool = True, ocr_enabled: bool = True, mic_watcher_factory=None) -> None:
        self._enabled = enabled
        self._ocr_enabled = ocr_enabled
        self._active_mode = False
        self._self_pid = os.getpid()
        self._locked_target: Optional[dict] = None
        self._picked_by_root: Dict[int, int] = {}  # v3.27：每個程式上次選到的視窗
        self._lock = threading.Lock()
        self._history: deque[UiaSpeakerSnapshot] = deque(maxlen=40)
        self._latest = UiaSpeakerSnapshot(timestamp=0.0)
        self._known_roster: List[str] = []
        self._roster_app = ""  # _known_roster 是哪個程式的名單
        self._self_name = ""  # v3.9.0：使用者本人的會議顯示名稱（最近一次看到的）
        self._enrich_cache: Dict[str, str] = {}
        self._enrich_inflight: set[str] = set()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        # v3.72（#87）：Teams 正在用麥克風（= 在通話／會議中，Windows 自己的紀錄，meeting_watch.MicWatcher，事件驅動）
        self._in_call = False
        # v3.73（#92）：麥克風要連續用 CALL_CONFIRM_S 才算通話（跟 3.45 自動開始一樣；Teams 裝置測試、會前預覽只有幾秒）
        self.call_confirm_s = CALL_CONFIRM_S
        self._mic_raw = False
        self._mic_gen = 0
        self._call_timer = None
        self._timer_factory = threading.Timer  # 單次計時（不是輪詢）；測試可換
        self._mic_factory = mic_watcher_factory
        self._mic_watcher = None
        self.mic_changes = 0
        self.on_call_change = None  # 通話狀態變了要通知誰（pipeline 接成 Qt 訊號）
        # v4.0（#106）：UI Automation 開不成就重試（遞增間隔，在既有的輪詢迴圈裡到期才試，不另開計時器）
        self._scanner: Optional[_UiaScanner] = None
        self._scanner_factory = _UiaScanner  # 測試可換
        self._open_next_t = 0.0
        self._open_fail_n = 0
        self._uia_ok = False
        # v4.0（#106）：字幕有在變的 Teams 視窗（hwnd → 上次變化的 monotonic 時間、上次的字幕簽名）
        self._caption_live: Dict[int, float] = {}
        self._caption_sig: Dict[int, tuple] = {}
        self._caption_lines: Dict[int, str] = {}  # 真的讀到過字幕句子的 Teams 視窗 → 當時的標題
        self._probe_at: Dict[int, float] = {}  # 沒挑到的 Teams 視窗上次順便找字幕的時間
        self._last_wins: list = []  # 這一輪列舉到的視窗（鎖定視窗時是空的）
        self._no_caption: Dict[int, Tuple[float, str]] = {}  # 找過字幕區、沒有的 Teams 視窗 → (時間, 標題)
        self._health = _new_health()
        self._match_tls = threading.local()
        self.on_poll = None  # v4.0（#106）：每輪輪詢記完快照後呼叫（pipeline 用來補配晚到的字幕；只在有待補的句子時做事）

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)
        if enabled and self._thread is not None and self._thread.is_alive():
            self._start_mic_watch()
        elif not enabled:
            self._stop_mic_watch()
        self._wake_event.set()

    def set_in_call(self, in_call: bool) -> None:
        """MicWatcher 的回呼（背景執行緒）。v3.73（#92）：用了麥克風要連續 call_confirm_s 秒才算通話
        （一次性計時，中途放開就取消）；放開馬上算結束。"""
        in_call = bool(in_call)
        with self._lock:
            if in_call == self._mic_raw and (in_call == self._in_call or self._call_timer is not None):
                return
            self._mic_raw = in_call
            self._mic_gen += 1
            gen = self._mic_gen
            old, self._call_timer = self._call_timer, None
        if old is not None:
            old.cancel()
        if in_call and self.call_confirm_s > 0:
            t = self._timer_factory(self.call_confirm_s, self._apply_in_call, args=(True, gen))
            t.daemon = True
            with self._lock:
                if gen != self._mic_gen:
                    return
                self._call_timer = t
            t.start()
            return
        self._apply_in_call(in_call, gen)

    def _apply_in_call(self, in_call: bool, gen: int) -> None:
        """旗標真的改變（只記 True/False 的紀錄），下一輪挑視窗就用。"""
        with self._lock:
            if gen != self._mic_gen:
                return  # 等待中麥克風又放開／又用了：這次不算
            self._call_timer = None
            changed = in_call != self._in_call
            self._in_call = in_call
        if changed:
            self.mic_changes += 1
            _log.info("Teams microphone in use -> %s (speaker names prefer the Teams meeting window)", in_call)
            self._wake_event.set()
            cb = self.on_call_change
            if cb is not None:
                try:
                    cb(in_call)
                except Exception:  # noqa: BLE001
                    _log.exception("Teams call callback failed")

    def in_call(self) -> bool:
        with self._lock:
            return self._in_call

    def _start_mic_watch(self) -> None:
        if self._mic_watcher is not None:
            return
        try:
            if self._mic_factory is not None:
                w = self._mic_factory(self.set_in_call)
            else:
                from .meeting_watch import MicWatcher

                w = MicWatcher(self.set_in_call)
            self._mic_watcher = w
            w.start()
            self.set_in_call(w.current())
        except Exception:  # noqa: BLE001
            _log.exception("Teams microphone watch could not start")

    def _stop_mic_watch(self) -> None:
        with self._lock:
            self._mic_gen += 1
            self._mic_raw = False
            t, self._call_timer = self._call_timer, None
        if t is not None:
            t.cancel()
        w, self._mic_watcher = self._mic_watcher, None
        if w is not None:
            try:
                w.stop()
            except Exception:  # noqa: BLE001
                pass

    def set_ocr_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._ocr_enabled = bool(enabled)

    def set_active(self, active: bool) -> None:
        with self._lock:
            self._active_mode = bool(active)
        self._wake_event.set()

    def set_locked_window(self, target: Optional[dict]) -> None:
        with self._lock:
            self._locked_target = dict(target) if target else None
            self._history.clear()
        self._wake_event.set()

    def get_locked_window(self) -> Optional[dict]:
        with self._lock:
            return dict(self._locked_target) if self._locked_target else None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="UiaSpeakerMonitor", daemon=True)
        self._thread.start()
        if self._enabled:
            self._start_mic_watch()

    def stop(self) -> None:
        self._stop_mic_watch()
        self._stop_event.set()
        self._wake_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def scan_once_now(self) -> UiaSpeakerSnapshot:
        scanner = _UiaScanner()
        if not scanner.open():
            return self._latest
        try:
            snap = self._poll_windows(scanner)
            self._record_snapshot(snap)
            return snap
        finally:
            scanner.close()

    def _select_target_window(self, audio_peaks: Dict[int, float], snapshot: Optional[list] = None,
                              zone_hwnds: Optional[set] = None,
                              caption_hwnds: Optional[set] = None) -> Optional[Tuple[int, int, str, str, str]]:
        """選擇目標分析視窗：(hwnd, pid, exe_low, title, source_kind)。
        zone_hwnds：已經找到字幕區／名單的會議視窗（v3.72）；caption_hwnds：其中有字幕區的（v4.0.9）。"""
        with self._lock:
            locked = dict(self._locked_target) if self._locked_target else None
            in_call = self._in_call

        if locked and locked.get("hwnd") and user32.IsWindow(ctypes.wintypes.HWND(int(locked["hwnd"]))):
            hwnd = int(locked["hwnd"])
            length = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(max(1, length + 1))
            if length > 0:
                user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip() or str(locked.get("title", ""))
            exe = str(locked.get("exe", "")).lower()
            app_name, skind = _classify_window(exe, title)
            return hwnd, int(locked.get("root_pid") or locked.get("pid") or 0), exe, title, skind

        wins = _enumerate_desktop_windows(self._self_pid, snapshot=snapshot)
        if not wins:
            return None
        self._last_wins = wins  # 同一輪 _probe_other_teams 用，不再列舉一次
        zone_hwnds = zone_hwnds or set()
        caption_hwnds = caption_hwnds or set()
        now_m = time.monotonic()
        with self._lock:
            live = {h for h, t in self._caption_live.items() if now_m - t <= CAPTION_LIVE_S}
            no_cap = {h for h, (t, ttl) in self._no_caption.items() if now_m - t <= NO_CAPTION_MARK_S}
        teams_roots: Dict[int, int] = {}
        for hwnd, pid, root_pid, exe_l, _title, _cls in wins:
            if CHAT_PROCESS_APPS.get(exe_l) == "Teams" and hwnd not in no_cap:
                teams_roots[root_pid or pid] = teams_roots.get(root_pid or pid, 0) + 1

        # 優先級：1) 實際 CoreAudio 正在發出聲音之視窗  2) 會議軟體視窗  3) Z-order 最上層視窗
        best_score = -1.0
        best_win = None
        fg = _foreground_hwnd()
        for z_idx, (hwnd, pid, root_pid, exe_l, title, _cls) in enumerate(wins):
            app_name, skind = _classify_window(exe_l, title)
            peak = max(audio_peaks.get(pid, 0.0), audio_peaks.get(root_pid, 0.0))
            score = 0.0
            if peak >= 0.002:
                score += 100.0 + min(20.0, peak * 10.0)
            elif peak > 0.0:
                score += 40.0
            if skind == "meeting":
                score += 25.0
                is_teams = CHAT_PROCESS_APPS.get(exe_l) == "Teams"
                # v3.72（#87）：Teams 在用麥克風（開會中）→ Teams 的會議視窗優先（不然別的視窗一出聲、Teams 一安靜就被搶走）；
                # 停在「聊天」頁的主視窗只加一點；找到字幕區／名單的那個再加一點
                call_bonus = 0.0
                if in_call and is_teams:
                    call_bonus = 30.0 if is_teams_chat_title(title) else 50.0
                    if hwnd in zone_hwnds:
                        call_bonus += 10.0
                # v4.0（#106）：Windows 沒記到 Teams 用麥克風（使用者沒開麥克風、只聽）時，字幕最近有在變的 Teams 視窗
                # 一樣算開會中、一樣優先。只看「有在變」：殘留、沒在更新的字幕面板（會議已經沒人講話、使用者在看影片）不算；
                # 縮小的視窗也不算（列舉時已排除看不到的視窗）
                if is_teams and hwnd in live and not user32.IsIconic(ctypes.wintypes.HWND(hwnd)):
                    call_bonus = max(call_bonus, 70.0)  # 要贏過最前面、留著停更字幕的另一個會議視窗（58＋最前面 8）
                # v4.0.9（#135）：Teams 正在出聲、這個視窗有字幕區 → 會議就在這裡（字幕還沒有第一句也算），
                # 贏過使用者放在最前面的聊天／行事曆主視窗；真的讀到過句子的再多一點。沒出聲時不加：殘留的字幕面板不搶。
                # 停在聊天頁的視窗不加：那裡的「字幕區」是認錯的
                if is_teams and hwnd in caption_hwnds and peak >= 0.002 and not is_teams_chat_title(title):
                    call_bonus = max(call_bonus, 58.0 if self._caption_lines.get(hwnd) == title else 45.0)
                score += call_bonus
                # v4.0（#106）：同一個 Teams 還有別的視窗沒找過時，找過字幕區卻沒有的那個（例如停在聊天頁的主視窗）先讓一下，
                # 讓開著字幕的會議視窗有機會被找到（不然使用者把主視窗放前面，會議視窗永遠輪不到）
                if is_teams and hwnd in no_cap and teams_roots.get(root_pid or pid, 0) > 0:
                    score -= 12.0
            elif skind == "media_host":
                score += 18.0
            if hwnd == fg:
                score += 8.0
            score -= z_idx * 0.5
            if score > best_score:
                best_score = score
                best_win = (hwnd, root_pid or pid, exe_l, title, skind)
        return self._keep_previous_window(best_win, wins) if best_win else None

    def _keep_previous_window(self, best: Tuple[int, int, str, str, str], wins: list) -> Tuple[int, int, str, str, str]:
        """v3.27（#53）：聲音量得到的是整個程式，同一個程式有好幾個視窗時（播放器的主視窗與面板、瀏覽器開了好幾個視窗）
        分不出是哪個視窗在出聲。以前看誰在最上層，使用者點一下別的視窗就換一個 → 被當成換了影片，講者全部重來。
        現在：這個程式上次選的視窗還在、種類沒有比較差（影片頁 ≥ 一般頁），就繼續用它。
        會議視窗不適用（名單與字幕要看最上層的那個會議視窗）。"""
        hwnd, root, _exe, _title, skind = best
        prev = self._picked_by_root.get(root, 0)
        if skind != "meeting" and prev and prev != hwnd:
            for h, pid, root_pid, exe_l, title, _cls in wins:
                if h == prev and (root_pid or pid) == root:
                    kind = _classify_window(exe_l, title)[1]
                    if kind == skind or (kind == "media_host" and skind == "general_app"):
                        best = (h, root, exe_l, title, kind)
                    break
        if len(self._picked_by_root) > 64:
            self._picked_by_root.clear()
        self._picked_by_root[root] = best[0]
        return best

    def _locked_hwnd_locked(self) -> int:
        return int(self._locked_target.get("hwnd") or 0) if self._locked_target else 0

    def _schedule_host_enrichment(self, snap: UiaSpeakerSnapshot) -> None:
        with self._lock:
            ocr_ok = self._ocr_enabled
            locked = self._locked_hwnd_locked() == snap.hwnd
        # v3.72（#89）：只替影片（影音平台、播放器）或使用者鎖定的視窗找頻道主；一般程式（Outlook、記事本…）不在背景截圖 OCR，
        # 以前 OCR 看到的信件資料夾「收件匣 (160」被當成講者名字
        if not ocr_ok or not snap.hwnd or not (snap.source_kind == "media_host" or locked):
            return
        cache_key = f"{snap.hwnd}:{snap.window_title}"
        with self._lock:
            cached = self._enrich_cache.get(cache_key)
            if cached is not None:
                if cached and not snap.media_host:
                    snap.media_host = cached
                return
            if cache_key in self._enrich_inflight:
                return
            self._enrich_inflight.add(cache_key)

        def _enrich_worker() -> None:
            resolved = ""
            try:
                # 1) 若瀏覽器頁籤有 YouTube URL，先用官方公開 oEmbed 取得頻道主作者名稱（最快、最準）
                if snap.detected_url and ("youtube.com/watch" in snap.detected_url or "youtu.be/" in snap.detected_url):
                    try:
                        r = httpx.get(
                            "https://www.youtube.com/oembed",
                            params={"url": snap.detected_url, "format": "json"},
                            timeout=2.5,
                        )
                        if r.status_code == 200:
                            auth = (r.json().get("author_name") or "").strip()
                            if auth:
                                resolved = _strip_channel_suffix(auth)
                    except Exception:
                        pass

                # 2) 若仍未確認，執行視窗畫面擷取＋WinRT OCR（抓取畫面頻道看板／下標題名牌）
                if not resolved and not snap.media_host:
                    ocr_lines = run_window_ocr(snap.hwnd)
                    resolved = _clean_ocr_host_candidates(ocr_lines, snap.window_title)

                # 3) 若 OCR 與標題線索足夠，輔助以線上 YouTube／網頁搜尋核對頻道名稱
                if not resolved and not snap.media_host and len(snap.window_title) >= 4:
                    q_base = re.sub(r"\s*[-–|]\s*(?:YouTube|Google Chrome|Microsoft Edge).*$", "", snap.window_title, flags=re.IGNORECASE).strip()
                    if 3 <= len(q_base) <= 60:
                        m_br = re.search(r"[【\[]([^】\]｜|]{2,14})[｜|]([^】\]]{2,16})[】\]]", q_base)
                        if m_br:
                            resolved = _strip_channel_suffix(m_br.group(2))
            finally:
                with self._lock:
                    self._enrich_cache[cache_key] = resolved
                    self._enrich_inflight.discard(cache_key)
                    if resolved:
                        if self._latest.hwnd == snap.hwnd and self._latest.window_title == snap.window_title:
                            self._latest.media_host = resolved
                        for s in self._history:
                            if s.hwnd == snap.hwnd and s.window_title == snap.window_title and not s.media_host:
                                s.media_host = resolved
                        if resolved.lower() not in {x.lower() for x in self._known_roster}:
                            self._known_roster.append(resolved)

        threading.Thread(target=_enrich_worker, name="MediaHostEnricher", daemon=True).start()

    def _poll_windows(self, scanner: _UiaScanner) -> UiaSpeakerSnapshot:
        # v3.9.0：會議結束後可能不再掃描任何會議視窗，所以每次輪詢都修剪已關閉視窗的快取（IsWindow 很便宜）
        scanner._prune_closed_windows()
        proc_snap = _snapshot_processes()  # v3.72：整輪只拍一次行程快照（音量歸屬與視窗列舉共用）
        peaks = scanner.get_active_audio_peaks(proc_snap)
        zone_hwnds = {h for h, z in scanner._zones.items() if z.get("elems")}
        self._last_wins = []
        picked = self._select_target_window(peaks, snapshot=proc_snap, zone_hwnds=zone_hwnds, caption_hwnds=_caption_hwnds(scanner))
        if picked and self._probe_other_teams(scanner, picked[0]):
            picked = self._select_target_window(peaks, snapshot=proc_snap, zone_hwnds=zone_hwnds, caption_hwnds=_caption_hwnds(scanner))
        if not picked:
            return UiaSpeakerSnapshot(timestamp=time.time())

        hwnd, pid, exe_l, title, skind = picked
        app_name, _ = _classify_window(exe_l, title)
        # 對會議或瀏覽器掃描 UIA；一般桌面程式直接用標題與 OCR
        if skind == "meeting" or exe_l in BROWSER_PROCESSES:
            snap = scanner.scan_window(
                hwnd,
                title,
                app_name,
                source_kind=skind,
                pid=pid,
                process_name=exe_l,
                max_nodes=850 if skind == "meeting" else 350,
                use_zone_cache=(skind == "meeting"),
            )
            if skind == "meeting":
                self._note_meeting_scan(scanner, hwnd, title, app_name, snap)
        else:
            snap = parse_uia_observations(
                title,
                app_name,
                [],
                source_kind=skind,
                hwnd=hwnd,
                pid=pid,
                process_name=exe_l,
            )
        self._schedule_host_enrichment(snap)
        with self._lock:
            cached = self._enrich_cache.get(f"{snap.hwnd}:{snap.window_title}")
            if cached and not snap.media_host:
                snap.media_host = cached
        return snap

    def _probe_other_teams(self, scanner: _UiaScanner, picked_hwnd: int) -> bool:
        """v4.0.9（#135）：挑到的 Teams 視窗沒有在更新的字幕時（沒有字幕區，或有但一直沒有新句子，可能認錯了），順便到同一個 Teams 的其他視窗找。
        以前只找挑到的那一個：使用者把主視窗放前面、字幕晚一點才打開時，會議視窗找過一次「沒有」就再也輪不到，
        要鎖定會議視窗才有名字。每輪最多找一個、每個視窗每 ZONE_RETRY_S 一次，在既有的輪詢裡做（U11）。
        回傳 True＝那個視窗有字幕區，要重新挑一次。"""
        now_m = time.monotonic()
        wins = [w for w in self._last_wins if CHAT_PROCESS_APPS.get(w[3]) == "Teams"]
        me = next((w for w in wins if w[0] == picked_hwnd), None)
        if me is None or now_m - self._caption_live.get(picked_hwnd, float("-inf")) <= CAPTION_LIVE_S:
            return False  # 沒挑到 Teams、使用者鎖定了視窗（_last_wins 是空的）、或字幕正在更新
        others = [w for w in wins if w[0] != picked_hwnd and (w[2] or w[1]) == (me[2] or me[1])]
        due = [w for w in others if _probe_due(scanner, w[0], w[4], self._probe_at.get(w[0], 0.0))]
        if not due:
            return False
        hwnd, pid, _root, exe_l, title, _cls = min(due, key=lambda w: w[0] not in scanner._discover)  # 找到一半的先做完

        def scan() -> UiaSpeakerSnapshot:
            return scanner.scan_window(hwnd, title, "Teams", source_kind="meeting", pid=pid, process_name=exe_l,
                                       max_nodes=850, use_zone_cache=True)

        had = hwnd in _caption_hwnds(scanner)
        snap = scan()
        found = hwnd in _caption_hwnds(scanner)
        if found and not had:
            snap = scan()  # 剛找到：馬上讀一次，看有沒有句子
        if hwnd not in getattr(scanner, "_discover", {}):
            if len(self._probe_at) > 32:
                self._probe_at.clear()
            self._probe_at[hwnd] = now_m
        with self._lock:
            self._health["probes"] += 1
            if found:
                self._note_captions_locked(hwnd, title, snap, now_m)
                self._no_caption.pop(hwnd, None)
        return found

    def _note_captions_locked(self, hwnd: int, title: str, snap: UiaSpeakerSnapshot, now_m: float) -> None:
        """記下這個 Teams 視窗的字幕有沒有句子、有沒有在變。"""
        if not snap.caption_pairs:
            return
        self._caption_lines[hwnd] = title
        sig = tuple(snap.caption_pairs[-3:])
        if sig != self._caption_sig.get(hwnd):
            if hwnd in self._caption_sig:  # 第一次看到不算「在變」：可能只是殘留的舊字幕
                self._caption_live[hwnd] = now_m
            self._caption_sig[hwnd] = sig

    def _note_meeting_scan(self, scanner: _UiaScanner, hwnd: int, title: str, app_name: str, snap: UiaSpeakerSnapshot) -> None:
        """v4.0（#106）：記下這個會議視窗的字幕有沒有在變、找過字幕區沒有，以及健康次數（只有數字）。"""
        z = getattr(scanner, "_zones", {}).get(hwnd)
        has_cap_zone = bool(z and any(c for _p, c, _r in z["elems"]))
        discovering = hwnd in getattr(scanner, "_discover", {})
        now_m = time.monotonic()
        with self._lock:
            h = self._health
            h["meeting_polls"] += 1
            h["caption_zone_polls"] += int(has_cap_zone)
            if snap.caption_pairs:
                h["caption_polls"] += 1
                h["pairs_max"] = max(h["pairs_max"], len(snap.caption_pairs))
            if app_name == "Teams":
                self._note_captions_locked(hwnd, title, snap, now_m)
                if has_cap_zone:
                    self._no_caption.pop(hwnd, None)
                elif z is not None and not discovering:
                    old = self._no_caption.get(hwnd)
                    if old is None or old[1] != title:
                        self._no_caption[hwnd] = (now_m, title)
                for d in (self._caption_live, self._caption_sig, self._caption_lines, self._no_caption):
                    if len(d) > 32:
                        d.clear()

    def _ensure_scanner(self, scanner: _UiaScanner) -> bool:
        """v4.0（#106）：UI Automation 沒開成就在到期時再試（2、5、15、30、60 秒…），失敗記 WARNING＋步驟與錯誤碼，
        成功記一行。3.75.1 的 _run_loop 不看 open() 的結果，失敗也不記錄，整場只看視窗標題。"""
        if scanner.ready():
            return True
        now_m = time.monotonic()
        if now_m < self._open_next_t:
            return False
        ok = scanner.open()
        if ok:
            if self._open_fail_n or not self._uia_ok:
                _log.info("UI Automation ready for speaker names (attempt %d%s)", scanner.open_tries,
                          f", note {scanner.open_error}" if scanner.open_error else "")
            self._open_fail_n = 0
            self._uia_ok = True
            return True
        self._open_fail_n += 1
        wait = UIA_OPEN_RETRY_S[min(self._open_fail_n - 1, len(UIA_OPEN_RETRY_S) - 1)]
        self._open_next_t = now_m + wait
        self._uia_ok = False
        _log.warning("UI Automation could not start for speaker names (attempt %d, %s); retrying in %.0f s",
                     scanner.open_tries, scanner.open_error or "unknown", wait)
        return False

    def uia_status(self) -> dict:
        """UI Automation 狀態（只有數字與步驟名）：診斷與測試用。"""
        sc = self._scanner
        return {"ready": bool(sc and sc.ready()), "tries": sc.open_tries if sc else 0,
                "error": sc.open_error if sc else "", "failures": self._open_fail_n}

    def note_final_match(self) -> None:
        """v4.0（#106）：pipeline 在定稿（不是預覽）配完名字後呼叫，把這句停在哪一步記進健康次數（同一執行緒剛配的那次）。"""
        reason = getattr(self._match_tls, "reason", "") or "other"
        with self._lock:
            f = self._health["finals"]
            f[reason if reason in f else "other"] += 1

    def take_health_line(self) -> str:
        """一行健康紀錄（只有數字），並歸零。沒有任何定稿就回空字串。"""
        sc = self._scanner
        with self._lock:
            h, self._health = self._health, _new_health()
            if sc is not None:
                h["cached_reads"], h["walk_fallbacks"] = sc.cached_reads, sc.walk_fallbacks
                sc.cached_reads = sc.walk_fallbacks = 0
        f = h["finals"]
        if not sum(f.values()):
            return ""
        st = self.uia_status()
        finals = ", ".join(f"{k}={v}" for k, v in f.items() if v)
        return (f"uia_ready={st['ready']} open_tries={st['tries']} polls={h['polls']} uia_unready={h['uia_unready']} "
                f"meeting_polls={h['meeting_polls']} caption_zone_polls={h['caption_zone_polls']} "
                f"caption_polls={h['caption_polls']} probes={h['probes']} pairs_max={h['pairs_max']} cached_reads={h['cached_reads']} "
                f"walk_fallbacks={h['walk_fallbacks']} | finals: {finals}")

    def _record_snapshot(self, snap: UiaSpeakerSnapshot) -> None:
        with self._lock:
            self._latest = snap
            if snap.app_name or snap.active_speakers or snap.roster or snap.media_host:
                self._history.append(snap)
            if snap.app_name and self._roster_app and snap.app_name != self._roster_app:
                self._known_roster = []  # v3.13：換到別的程式（Discord → YouTube）就不沿用舊名單
            if snap.app_name:
                self._roster_app = snap.app_name
            merged = {n.lower(): n for n in self._known_roster}
            for r in snap.roster:
                merged[r.lower()] = r
            if snap.media_host:
                merged[snap.media_host.lower()] = snap.media_host
            self._known_roster = list(merged.values())[:32]
            if snap.self_name and snap.self_name != self._self_name:
                if not self._self_name:
                    _log.info("Meeting self identity found (%s)", snap.app_name or "?")  # 不記名字（隱私）
                self._self_name = snap.self_name

    def _self_name_locked(self) -> str:
        """本人名稱（以名單寫法為準）；與目前的一對一對象同名時不採用，絕不把對方當成自己。"""
        me = resolve_self_name(self._self_name, self._known_roster) if self._self_name else ""
        if me and self._latest.single_peer and same_person(me, self._latest.single_peer):
            return ""
        return me

    def get_self_name(self) -> str:
        with self._lock:
            return self._self_name_locked()

    def _run_loop(self) -> None:
        scanner = self._scanner_factory()
        self._scanner = scanner
        self._open_next_t = 0.0
        self._open_fail_n = 0
        try:
            while not self._stop_event.is_set():
                with self._lock:
                    en = self._enabled
                    act = self._active_mode
                if en:
                    ready = self._ensure_scanner(scanner)
                    with self._lock:
                        self._health["polls"] += 1
                        self._health["uia_unready"] += int(not ready)
                    try:
                        snap = self._poll_windows(scanner)
                        self._record_snapshot(snap)
                    except Exception as exc:
                        _log.debug("UIA poll error: %s", exc)
                    cb = self.on_poll
                    if cb is not None:
                        try:
                            cb()
                        except Exception:  # noqa: BLE001
                            _log.exception("Late caption check failed")
                timeout_s = 0.42 if (en and act) else 1.8
                self._wake_event.wait(timeout=timeout_s)
                self._wake_event.clear()
        finally:
            scanner.close()

    def get_latest_info(self) -> tuple[str, List[str], List[str]]:
        with self._lock:
            app_lbl = self._latest.app_name or ""
            if self._latest.media_host:
                app_lbl = f"{app_lbl}：{self._latest.media_host}" if app_lbl else self._latest.media_host
            return app_lbl, list(self._latest.active_speakers), list(self._known_roster)

    def media_window(self) -> int:
        """v3.25：現在出聲的是影片（影音平台、播放器、或使用者鎖定的非會議視窗）時回它的視窗代碼，否則 0。
        會議視窗永遠回 0（名牌辨識不看會議畫面）。"""
        with self._lock:
            s = self._latest
            if not self._enabled or not s.hwnd or s.source_kind == "meeting" or (time.time() - s.timestamp) > 5.0:
                return 0
            locked = bool(self._locked_target and int(self._locked_target.get("hwnd") or 0) == s.hwnd)
            return int(s.hwnd) if (s.source_kind == "media_host" or locked) else 0

    def add_roster_names(self, names: List[str]) -> None:
        """v3.25：畫面名牌上看到的人名加進名單（講者名字的下拉選項）。"""
        with self._lock:
            have = {n.lower() for n in self._known_roster}
            for n in names:
                if n and n.lower() not in have:
                    self._known_roster.append(n)
                    have.add(n.lower())
            self._known_roster = self._known_roster[:32]

    def media_context(self, t_start: float, t_end: float) -> tuple[str, str]:
        """v3.20.1：這句話期間出聲的視窗（source_kind, key）；期間換過視窗（例如別的程式響一聲）回 ("", "")。"""
        with self._lock:
            if not self._enabled:
                return "", ""
            snaps = [s for s in self._history if (t_start - 0.65) <= s.timestamp <= (t_end + 0.75)]
            if not snaps and self._latest.timestamp > 0 and (time.time() - self._latest.timestamp) < 5.0:
                snaps = [self._latest]
        keys = {(s.source_kind, media_context_key(s)) for s in snaps}
        if len(keys) != 1:
            return "", ""
        kind, key = keys.pop()
        return (kind, key) if key else ("", "")

    def match_caption_short(self, t_start: float, asr_text: str) -> str:
        """v4.0.9（#134）：「好。」「沒問題」這種很短的句子：這句開始之後新出現的小句裡，只有一位講者講了一模一樣的才配。
        「知道嗎」不算「知道」；字幕還在長（最近 SHORT_STABLE_S 內有變）、兩個人都講了、不知道原本面板上有什麼 → 不猜。
        本人的字幕只當對手。說完幾秒、字幕停了才呼叫一次；配到的名字只拿來顯示（speaker_id.hint_caption_name）。"""
        key, _units = short_match_key(asr_text)
        if not key:
            return ""
        with self._lock:
            if not self._enabled:
                return ""
            snaps = [s for s in self._history if s.source_kind == "meeting"]
            me = self._self_name_locked()
        if not snaps:
            return ""
        last = snaps[-1]
        snaps = [s for s in snaps if s.hwnd == last.hwnd]
        before = next((s for s in reversed(snaps) if s.timestamp < t_start - 0.3), None)
        calm = next((s for s in reversed(snaps) if s.timestamp <= last.timestamp - SHORT_STABLE_S), None)
        if before is None or calm is None or calm.timestamp <= before.timestamp or not before.caption_pairs:
            return ""
        now_who, calm_who = ({spk for spk, c in new_caption_clauses(before.caption_pairs, s.caption_pairs) if c == key}
                             for s in (last, calm))
        if len(now_who) != 1 or now_who != calm_who:
            return ""
        name = now_who.pop()
        return "" if me and same_person(name, me) else name

    def match_caption_late(self, t_start: float, t_end: float, asr_text: str, scores: Optional[dict] = None) -> str:
        """v4.0（#106）：定稿當下沒配到的句子，之後幾秒內再用新快照只比字幕（不看正在說話、標題）。
        門檻與領先差距跟定稿時一樣（CAPTION_MATCH_MIN／CAPTION_MATCH_MARGIN），本人的字幕只當對手。
        看從這句開始到現在的快照（字幕面板會留著前面的字幕，所以晚到的那則一定在最新的快照裡）。
        同一則字幕會出現在很多張快照裡，只比一次；scores 是這句自己的「(講者, 字幕) → 分數」，下一輪只比新出現的字幕
        （待補最多 24 句、快照 40 張，全部重比會讓監看執行緒每輪佔住好幾百毫秒）。"""
        if scores is None:
            scores = {}
        if len(re.sub(r"[\W_]+", "", asr_text or "")) < 4:
            return ""
        with self._lock:
            if not self._enabled:
                return ""
            snaps = [s for s in self._history if s.timestamp >= t_start - 0.65 and s.source_kind == "meeting"]
            me = self._self_name_locked()
        best_by_spk: Dict[str, float] = {}
        best_spk, best_score = "", 0.0
        pairs: Dict[Tuple[str, str], None] = {}
        for s in snaps:
            for pair in s.caption_pairs:
                pairs.pop(pair, None)  # 重新排到最後：同分時以最後出現的為準（跟逐張比的結果一樣）
                pairs[pair] = None
        for pair in pairs:
            spk, cap_txt = pair
            sc = scores.get(pair)
            if sc is None:
                sc = scores[pair] = caption_similarity(asr_text, cap_txt)
            if sc > best_by_spk.get(spk, 0.0):
                best_by_spk[spk] = sc
            if sc >= best_score and sc > 0 and not (me and same_person(spk, me)):
                best_spk, best_score = spk, sc
        runner_up = max((v for k, v in best_by_spk.items() if k != best_spk), default=0.0)
        if best_spk and best_score >= CAPTION_MATCH_MIN and best_score - runner_up >= CAPTION_MATCH_MARGIN:
            return best_spk
        return ""

    def note_late_match(self, matched: bool) -> None:
        """補配的結果記進健康次數（只有次數）。"""
        with self._lock:
            f = self._health["finals"]
            key = "caption_late" if matched else "late_none"
            f[key] = f.get(key, 0) + 1

    def match_speaker_for_window(
        self,
        t_start: float,
        t_end: float,
        asr_text: str = "",
    ) -> tuple[str, str, str, List[str]]:
        """
        回傳：(captured_name, match_source, source_kind, roster_candidates)
        """
        tls = self._match_tls
        tls.reason = "off"
        with self._lock:
            if not self._enabled:
                return "", "", "general_app", list(self._known_roster)
            snaps = [s for s in self._history if (t_start - 0.65) <= s.timestamp <= (t_end + 0.75)]
            if not snaps and self._latest.timestamp > 0 and (time.time() - self._latest.timestamp) < 5.0:
                snaps = [self._latest]
            roster = list(self._known_roster)
            me = self._self_name_locked()
            in_call = self._in_call
            locked_hwnd = self._locked_hwnd_locked()

        if not snaps:
            tls.reason = "no_snapshot"
            return "", "", "general_app", roster

        def _is_self(n: str) -> bool:
            # v3.9.0：本人的聲音不在系統／Teams 播放音訊中，本人的字幕／發言指示不能配給這段音訊
            return bool(me) and same_person(n, me)

        latest_snap = snaps[-1]
        skind = latest_snap.source_kind
        # v4.0（#106）：沒配到時停在哪一步（健康紀錄用，只有種類）
        if not any(s.caption_pairs for s in snaps):
            tls.reason = "no_captions"
        elif len(re.sub(r"[\W_]+", "", asr_text or "")) < 4:
            tls.reason = "no_text"
        else:
            tls.reason = "caption_below_min"  # 有字幕、字夠多：沒有一則夠像（下面配到或分不出來時會改掉）

        if len(re.sub(r"[\W_]+", "", asr_text or "")) >= 4:
            # v3.9.0：逐字（中文）／逐詞（拉丁）相似度，取最相似的一則字幕；同分取最新。
            # 另需比其他講者的最佳字幕高出 CAPTION_MATCH_MARGIN（兩人字幕都像時不猜）
            best_by_spk: Dict[str, float] = {}
            best_spk, best_score = "", 0.0
            for s in snaps:
                for spk, cap_txt in s.caption_pairs:
                    sc = caption_similarity(asr_text, cap_txt)
                    if sc > best_by_spk.get(spk, 0.0):
                        best_by_spk[spk] = sc
                    # 本人的字幕只當「對手」（跟本人的話一樣像時不猜），不會成為配對結果
                    if sc >= best_score and sc > 0 and not _is_self(spk):
                        best_spk, best_score = spk, sc
            runner_up = max((v for k, v in best_by_spk.items() if k != best_spk), default=0.0)
            if best_spk and best_score >= CAPTION_MATCH_MIN and best_score - runner_up >= CAPTION_MATCH_MARGIN:
                tls.reason = "caption"
                return best_spk, "live_captions", skind, roster
            if best_spk and best_score >= CAPTION_MATCH_MIN:
                tls.reason = "caption_margin"  # 夠像，但跟另一位講者的字幕差不到 CAPTION_MATCH_MARGIN（不猜）
            elif not best_spk and best_by_spk and max(best_by_spk.values()) >= CAPTION_MATCH_MIN:
                tls.reason = "caption_self"  # 最像的是本人的字幕

        if skind == "meeting":
            counts: Dict[str, int] = {}
            for s in snaps:
                if len(s.active_speakers) == 1 and not _is_self(s.active_speakers[0]):
                    nm = s.active_speakers[0]
                    counts[nm] = counts.get(nm, 0) + 1
            if len(counts) == 1:
                tls.reason = "active_speaker"
                return next(iter(counts.keys())), "active_speaker", skind, roster
            if counts:
                ordered = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
                if len(ordered) == 1 or ordered[0][1] >= ordered[1][1] * 2:
                    tls.reason = "active_speaker"
                    return ordered[0][0], "active_speaker", skind, roster
            for s in reversed(snaps):
                # v3.72（#90）：開會中停在聊天頁的 Teams 視窗，標題上的聊天對象不是正在講話的人
                if in_call and s.app_name == "Teams" and is_teams_chat_title(s.window_title):
                    continue
                if s.single_peer and not _is_self(s.single_peer):
                    tls.reason = "chat_peer"
                    return s.single_peer, "chat_peer", skind, roster
            return "", "", skind, roster

        # media_host / general_app：回傳識別出的頻道主／主講人名稱（v3.26：播放器名、片名不算，不管是哪條路認出來的）
        # v3.72（#89）：一般程式（沒被使用者鎖定）不給名字——標題／畫面文字不是講者
        for s in reversed(snaps):
            if s.source_kind != "media_host" and not (locked_hwnd and s.hwnd == locked_hwnd):
                continue
            if s.media_host and not is_player_or_title(s.media_host, s.window_title, s.app_name):
                tls.reason = "media_host"
                return s.media_host, "media_host", skind, roster
        return "", "", skind, roster
