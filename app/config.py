from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import shutil
from datetime import datetime
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from . import cloud_models, safe_file

_log = logging.getLogger("tlt.config")

APP_VERSION = "4.0.11"
# 4.0：中文「譯活」、英文 EvoInterpreter、簡稱 EI；取代含 Microsoft 商標的舊名 Teams Live Translator
WINDOW_TITLE = "譯活 EvoInterpreter"  # 字幕視窗標題（QML 寫同一個字，刻意不翻譯：靠它認出自己的視窗）
OWN_TITLES = (WINDOW_TITLE, "Teams 即時翻譯字幕")  # 舊名留著：還沒移除的 3.x 開著時也要認得
APP_USER_MODEL_ID = "EvoInterpreter.Desktop.App"  # 跟安裝程式開始功能表捷徑的 AppUserModelID 一樣
DATA_DIR_NAME, OLD_DATA_DIR_NAME = "EvoInterpreter", "TeamsLiveTranslator"
# GitHub repo（owner/name），「回報問題」會開啟此 repo 的新 Issue；空字串 = 尚未設定
COPYRIGHT = "Copyright (C) 2026 Ghost3995"
PROJECT_REPO = "Ghost3995/evointerpreter"
# v11 (3.2.0)：記住上次來源、效能 profile、執行緒預算、電影工具列新項目、字型
CONFIG_VERSION = 18  # v18 (4.0.3)：API 金鑰每一家各存一把、停用的雲端預設模型換成現行的；v17 (3.43)：逐段定稿改成預設關、升級時關一次（品質清查：分段翻比整句翻少 1.7 分）；v16 (3.39)：工具列排列順序、📋／📺 拆成各模式兩個勾選（升級時沿用 peer_buttons）；v15 (3.36.1)：分享視窗提早出字改成預設關、升級時關一次；v14 (3.8.0)：雙向對話、自訂全域快捷鍵；v13 (3.7.0)：首次啟動精靈
RUNTIME_ABI = "1"

IS_FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
APP_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent.parent


def is_own_title(title: str) -> bool:
    """這個視窗標題是不是我們自己的字幕視窗（現在的名字或 3.x 的舊名）。"""
    t = (title or "").lower()
    return any(own.lower() in t for own in OWN_TITLES)


def pick_user_data_dir(local_app: Path) -> Path:
    """4.0 改名後資料放哪裡。從 3.x 升級的人繼續用原本的資料夾，不搬也不複製：設定、金鑰、模型（好幾 GB）、逐字稿都在原位，
    搬到一半失敗會弄丟東西，新版裝不起來時 3.x 也還能照常開。全新安裝才用新名字。
    新資料夾已經有設定檔就用新的（之後才裝了 3.x 也不會換掉現在的設定）。installer/close_ei.ps1 用同一套規則。"""
    new, old = Path(local_app) / DATA_DIR_NAME, Path(local_app) / OLD_DATA_DIR_NAME
    if (new / "config.json").exists():
        return new
    if (old / "config.json").exists() or (old / "offline_models").is_dir():
        return old
    return new


if IS_FROZEN:
    USER_DATA_DIR = pick_user_data_dir(Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))))
else:
    USER_DATA_DIR = APP_DIR

CONFIG_PATH = USER_DATA_DIR / "config.json"
TRANSCRIPTS_DIR = USER_DATA_DIR / "transcripts"
MARKS_PATH = USER_DATA_DIR / "marks.jsonl"  # v3.15：沒有自動存逐字稿時，右鍵 👍／👎 寫這裡（含會議內容，只在本機）
OFFLINE_MODELS_DIR = USER_DATA_DIR / "offline_models"
QML_OVERLAY_PATH = BUNDLE_DIR / "app" / "qml" / "SubtitleOverlay.qml"


# v3.22：API 金鑰在 config.json 裡用 Windows DPAPI 加密（只有這個 Windows 帳號在這台電腦解得開）。
# 舊版的明文金鑰在載入時自動改存成加密。解不開（換電腦、換帳號）就當作沒設定，不會讓整個設定壞掉。
SECRET_FIELDS = ("stt_api_key", "translator_api_key")
# v4.0.3：每一家各存一把（{主機: 金鑰}），值一樣用 DPAPI 加密。上面兩個欄位是「現在用的那一把」
SECRET_MAP_FIELDS = ("translator_api_keys", "stt_api_keys")
DPAPI_PREFIX = "dpapi:"
_DPAPI_ENTROPY = b"TeamsLiveTranslator.config.v1"  # 改名也不能改：改了以前存的金鑰全部解不開


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> "tuple[_DataBlob, object]":
    buf = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    src, _keep = _blob(data)
    ent, _keep2 = _blob(_DPAPI_ENTROPY)
    out = _DataBlob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1：絕不跳出對話框
    if protect:
        ok = fn(ctypes.byref(src), "TeamsLiveTranslator", ctypes.byref(ent), None, None, 0x1, ctypes.byref(out))
    else:
        ok = fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out))
    if not ok:
        raise OSError(ctypes.GetLastError(), "DPAPI failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def protect_secret(text: str) -> str:
    """明文 → "dpapi:<base64>"；空字串維持空字串。加密失敗（非 Windows）就原樣存，不讓存檔失敗。"""
    if not text or text.startswith(DPAPI_PREFIX):
        return text
    try:
        return DPAPI_PREFIX + base64.b64encode(_dpapi(text.encode("utf-8"), True)).decode("ascii")
    except Exception:  # noqa: BLE001
        return text


def unprotect_secret(stored: str) -> "tuple[str, bool]":
    """回傳 (明文, 是否原本就是明文)。解不開回 ("", False)。"""
    if not isinstance(stored, str) or not stored:
        return "", False
    if not stored.startswith(DPAPI_PREFIX):
        return stored, True
    try:
        return _dpapi(base64.b64decode(stored[len(DPAPI_PREFIX):]), False).decode("utf-8"), False
    except Exception:  # noqa: BLE001 — 別台電腦／別的帳號加密的
        return "", False


def resolve_audio_helper_exe() -> Path:
    candidates = [
        BUNDLE_DIR / "audio_helper" / "TeamsAudioCapture.exe",
        APP_DIR / "audio_helper" / "TeamsAudioCapture.exe",
        APP_DIR / "audio_helper" / "publish_standalone" / "TeamsAudioCapture.exe",
        APP_DIR / "audio_helper" / "bin" / "Release" / "net8.0-windows" / "win-x64" / "TeamsAudioCapture.exe",
        APP_DIR / "audio_helper" / "bin" / "Release" / "net8.0-windows" / "TeamsAudioCapture.exe",
    ]
    for p in candidates:
        if p.exists():
            return p
    return candidates[0]


# v4.0.3：全新安裝的詞彙表是空的。以前每個人都帶這 16 個製造業詞，一般內容會翻錯（The MP resigned → 「MP（量產）辭職」）。
# 需要的人在「專業詞彙表」按「加入製造業詞彙」；已經在用的人自己的詞彙表不動。
MANUFACTURING_GLOSSARY: Dict[str, str] = {
    "Teams": "Teams",
    "FAE": "FAE（現場應用工程師）",
    "BOM": "BOM（物料清單）",
    "EVT": "EVT（工程驗證測試）",
    "DVT": "DVT（設計驗證測試）",
    "PVT": "PVT（量產驗證測試）",
    "MP": "MP（量產）",
    "EOL": "EOL（停產）",
    "RMA": "RMA（退換貨授權）",
    "PCB": "PCB",
    "SKU": "SKU",
    "QA": "QA",
    "QC": "QC",
    "ETA": "預計時間（ETA）",
    "TBD": "待定（TBD）",
    "ASAP": "盡快",
}

SOURCE_LANGUAGES: list[tuple[str, str]] = [
    ("auto", "自動偵測各國語言 (Auto)"),
    ("en", "英文 (English)"),
    ("ja", "日文 (日本語)"),
    ("ko", "韓文 (한국어)"),
    ("zh", "中文 (中文/國語)"),
    ("de", "德文 (Deutsch)"),
    ("fr", "法文 (Français)"),
    ("es", "西班牙文 (Español)"),
    ("vi", "越南文 (Tiếng Việt)"),
    ("th", "泰文 (ไทย)"),
    ("id", "印尼文 (Indonesia)"),
    ("pt", "葡萄牙文 (Português)"),
    ("it", "義大利文 (Italiano)"),
    ("ru", "俄文 (Русский)"),
    ("ar", "阿拉伯文 (العربية)"),
]

TARGET_LANGUAGES: list[tuple[str, str]] = [
    ("zh-TW", "繁體中文（台灣）"),
    ("zh-CN", "簡體中文"),
    ("en", "英文 (English)"),
    ("ja", "日文 (日本語)"),
    ("ko", "韓文 (한국어)"),
    ("de", "德文 (Deutsch)"),
    ("fr", "法文 (Français)"),
    ("es", "西班牙文 (Español)"),
    ("vi", "越南文 (Tiếng Việt)"),
    ("th", "泰文 (ไทย)"),
    ("id", "印尼文 (Indonesia)"),
    ("pt", "葡萄牙文 (Português)"),
    ("it", "義大利文 (Italiano)"),
    ("ru", "俄文 (Русский)"),
    ("ar", "阿拉伯文 (العربية)"),
]

TARGET_SHORT_LABELS: Dict[str, str] = {
    "zh-TW": "繁中",
    "zh-CN": "簡中",
    "en": "EN",
    "ja": "日文",
    "ko": "韓文",
    "de": "德文",
    "fr": "法文",
    "es": "西文",
    "vi": "越文",
    "th": "泰文",
    "id": "印尼文",
    "pt": "葡文",
    "it": "義文",
    "ru": "俄文",
    "ar": "阿文",
}

ONLINE_SERVICES: Dict[str, str] = {
    "auto_online": "智慧自動線上（Google GTX → Google Clients5 → MyMemory）",
    "google_gtx": "Google 翻譯 (免 Key・GTX 高速節點)",
    "google_clients5": "Google 翻譯備援節點 (Clients5 免 Key)",
    "mymemory": "MyMemory 線上翻譯 (免費公開 API)",
}

PROVIDER_PRESETS: Dict[str, Dict[str, str]] = {
    "auto_best": {
        "label": "智慧自動（AI 離線翻譯優先 → LM Studio / Ollama → 線上或離線翻譯）",
        "base_url": "http://127.0.0.1:1234/v1",
        "default_model": "auto",
    },
    "offline_nmt": {
        "label": "離線翻譯（已下載的 AI 離線翻譯或語言包・完全免連網）",
        "base_url": "",
        "default_model": "offline",
    },
    "lm_studio": {
        "label": "LM Studio 本機模型（免費離線）",
        "base_url": "http://127.0.0.1:1234/v1",
        "default_model": "auto",
    },
    "ollama": {
        "label": "Ollama 本機模型（免費離線）",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "qwen2.5:7b",
    },
    "free_builtin": {
        "label": "免費線上翻譯（不開本機模型，依下方線上服務選擇）",
        "base_url": "",
        "default_model": "free",
    },
    "google_gtx": {
        "label": "指定線上：Google 翻譯 (GTX 免 Key)",
        "base_url": "",
        "default_model": "free",
    },
    "google_clients5": {
        "label": "指定線上：Google 翻譯 (Clients5 免 Key)",
        "base_url": "",
        "default_model": "free",
    },
    "mymemory": {
        "label": "指定線上：MyMemory 免費公開翻譯",
        "base_url": "",
        "default_model": "free",
    },
    "openai": {
        "label": "OpenAI API",
        "base_url": "https://api.openai.com/v1",
        "default_model": cloud_models.DEFAULT_MODELS[cloud_models.HOST_OPENAI],
    },
    "gemini": {
        "label": "Google Gemini (OpenAI相容)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "default_model": cloud_models.DEFAULT_MODELS[cloud_models.HOST_GEMINI],
    },
    "mistral": {
        "label": "Mistral AI API",
        "base_url": "https://api.mistral.ai/v1",
        "default_model": cloud_models.DEFAULT_MODELS[cloud_models.HOST_MISTRAL],
    },
    "groq": {
        "label": "Groq API",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": cloud_models.DEFAULT_MODELS[cloud_models.HOST_GROQ],
    },
    "deepseek": {
        "label": "DeepSeek API",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": cloud_models.DEFAULT_MODELS[cloud_models.HOST_DEEPSEEK],
    },
    "custom": {
        "label": "自訂 OpenAI 相容端點",
        "base_url": "http://127.0.0.1:8000/v1",
        "default_model": "",
    },
}


SKIN_PRESETS: Dict[str, Dict[str, object]] = {
    "obsidian_studio": {
        "id": "obsidian_studio",
        "label": "曜石演播廳 (Obsidian Studio)",
        "short_label": "曜石",
        "is_light": False,
        "bg_base": "#0A0E17",
        "bg_header": "#181B25",
        "bg_card": "#1C1F29",
        "bg_card_live": "#262A34",
        "bg_pill": "#1C1F29",
        "bg_pill_hover": "#262A34",
        "border": "#31353F",
        "border_subtle": "#3C4A42",
        "text_primary": "#DFE2EF",
        "text_secondary": "#BBCABF",
        "accent": "#4EDEA3",
        "accent_deep": "#10B981",
        "accent_text": "#052216",
        "secondary": "#7BD0FF",
        "danger": "#FF7979",
        "danger_bg": "#93000A",
        "danger_text": "#FFDAD6",
        "shadow_rgb": "#000000",
    },
    "nordic_frost": {
        "id": "nordic_frost",
        "label": "北歐霜白 (Nordic Frost)",
        "short_label": "霜白",
        "is_light": True,
        "bg_base": "#F1F5F9",
        "bg_header": "#FFFFFF",
        "bg_card": "#FFFFFF",
        "bg_card_live": "#F8FAFC",
        "bg_pill": "#F8FAFC",
        "bg_pill_hover": "#E2E8F0",
        "border": "#CBD5E1",
        "border_subtle": "#E2E8F0",
        "text_primary": "#0F172A",
        "text_secondary": "#475569",
        "accent": "#4F46E5",
        "accent_deep": "#059669",
        "accent_text": "#FFFFFF",
        "secondary": "#0369A1",  # v3.61：#0284C7 在白卡上 4.1:1，低於 WCAG AA；同色系深一階 5.9:1
        "danger": "#E11D48",
        "danger_bg": "#FFE4E6",
        "danger_text": "#9F1239",
        "shadow_rgb": "#0F172A",
    },
    "cinema_noir": {
        "id": "cinema_noir",
        "label": "極簡影院黑 (Cinema Noir)",
        "short_label": "影院",
        "is_light": False,
        "bg_base": "#0E0E10",
        "bg_header": "#121214",
        "bg_card": "#121214",
        "bg_card_live": "#161619",
        "bg_pill": "#161619",
        "bg_pill_hover": "#202024",
        "border": "#2C2C32",
        "border_subtle": "#202024",
        "text_primary": "#FFFFFF",
        "text_secondary": "#A1A1AA",
        "accent": "#E4E4E7",
        "accent_deep": "#D4D4D8",
        "accent_text": "#111113",
        "secondary": "#A1A1AA",
        "danger": "#EF4444",
        "danger_bg": "#7F1D1D",
        "danger_text": "#FEE2E2",
        "shadow_rgb": "#000000",
    },
    "amber_master": {
        "id": "amber_master",
        "label": "琥珀錄音室 (Amber Studio)",
        "short_label": "琥珀",
        "is_light": False,
        "bg_base": "#12100E",
        "bg_header": "#171411",
        "bg_card": "#191613",
        "bg_card_live": "#241F1A",
        "bg_pill": "#1C1815",
        "bg_pill_hover": "#2E2722",
        "border": "#2F2824",
        "border_subtle": "#3B322A",
        "text_primary": "#FDF8F4",
        "text_secondary": "#A89A8F",
        "accent": "#F59E0B",
        "accent_deep": "#D97706",
        "accent_text": "#1E1204",
        "secondary": "#FBBF24",
        "danger": "#F87171",
        "danger_bg": "#451212",
        "danger_text": "#FECACA",
        "shadow_rgb": "#000000",
    },
    "botanical_sage": {
        "id": "botanical_sage",
        "label": "靜謐松青 (Botanical Sage)",
        "short_label": "松青",
        "is_light": False,
        "bg_base": "#080D0B",
        "bg_header": "#111A17",
        "bg_card": "#14201B",
        "bg_card_live": "#1E2E28",
        "bg_pill": "#15221D",
        "bg_pill_hover": "#263A32",
        "border": "#22352C",
        "border_subtle": "#253930",
        "text_primary": "#ECFDF5",
        "text_secondary": "#86A695",
        "accent": "#34D399",
        "accent_deep": "#059669",
        "accent_text": "#032217",
        "secondary": "#6EE7B7",
        "danger": "#FCA5A5",
        "danger_bg": "#7F1D1D",
        "danger_text": "#FEE2E2",
        "shadow_rgb": "#000000",
    },
    # v3.61 好讀配色（藍圖 3.61）：純黑／純白底，字與底對比 ≥ 7:1（WCAG AAA），邊框實線；
    # 預翻譯尾段（U16 橘字）在黑底用黃、白底用深橘棕，跟白／黑定稿字一眼分得出來
    "high_contrast_dark": {
        "id": "high_contrast_dark",
        "label": "高對比黑 (High Contrast Dark)",
        "short_label": "高對比黑",
        "is_light": False,
        "bg_base": "#000000",
        "bg_header": "#000000",
        "bg_card": "#000000",
        "bg_card_live": "#121212",
        "bg_pill": "#000000",
        "bg_pill_hover": "#262626",
        "border": "#FFFFFF",
        "border_subtle": "#A6A6A6",
        "text_primary": "#FFFFFF",
        "text_secondary": "#E6E6E6",
        "accent": "#FFE600",
        "accent_deep": "#FFD000",
        "accent_text": "#000000",
        "secondary": "#7FE5FF",
        "danger": "#FF8A8A",
        "danger_bg": "#8B0000",
        "danger_text": "#FFFFFF",
        "shadow_rgb": "#000000",
    },
    "high_contrast_light": {
        "id": "high_contrast_light",
        "label": "高對比白 (High Contrast Light)",
        "short_label": "高對比白",
        "is_light": True,
        "bg_base": "#FFFFFF",
        "bg_header": "#FFFFFF",
        "bg_card": "#FFFFFF",
        "bg_card_live": "#F0F0F0",
        "bg_pill": "#FFFFFF",
        "bg_pill_hover": "#E0E0E0",
        "border": "#000000",
        "border_subtle": "#5C5C5C",
        "text_primary": "#000000",
        "text_secondary": "#1F1F1F",
        "accent": "#943500",
        "accent_deep": "#7A2C00",
        "accent_text": "#FFFFFF",
        "secondary": "#003F8F",
        "danger": "#A3001C",
        "danger_bg": "#FFE3E8",
        "danger_text": "#6E0013",
        "shadow_rgb": "#000000",
    },
}


def get_skin_palette(skin_id: str | None) -> Dict[str, object]:
    """回傳指定皮膚 ID 對應的設計色彩表；若未知則退回 obsidian_studio。"""
    key = (skin_id or "").strip()
    if key in SKIN_PRESETS:
        return dict(SKIN_PRESETS[key])
    return dict(SKIN_PRESETS["obsidian_studio"])


def _coerce_field(value, default):
    """依預設值型別轉換設定欄位；無法轉換時退回該欄位預設值（只影響這一欄，不會重置整份設定）。"""
    if default is None:  # 例如裝置索引：int 或 None
        if value is None or (isinstance(value, int) and not isinstance(value, bool)):
            return value
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            return None
    t = type(default)
    if t is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        low = str(value).strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off", ""):
            return False
        return default
    if isinstance(value, bool):
        return default
    try:
        if t is int:
            return int(float(value))
        if t is float:
            f = float(value)
            return f if f == f else default  # NaN
        if t is str:
            return value if isinstance(value, str) else default
        if t is dict:
            return value if isinstance(value, dict) else default
        if t is list:
            return value if isinstance(value, list) else default
    except (TypeError, ValueError, OverflowError):
        return default
    return value if isinstance(value, t) else default


def _backup_broken_config() -> None:
    """把無法解析的 config.json 另存為 config.broken-時間.json（保留最近 5 份）。"""
    try:
        if CONFIG_PATH.exists() and CONFIG_PATH.stat().st_size > 0:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            shutil.copy2(CONFIG_PATH, CONFIG_PATH.with_name(f"config.broken-{stamp}.json"))
            olds = sorted(CONFIG_PATH.parent.glob("config.broken-*.json"))
            for old in olds[:-5]:
                old.unlink()
    except OSError:
        pass


# v3.74（#102）：開啟時讀不到（被別的程式鎖住）的設定檔。這次用的是預設值，所以在成功讀到之前不寫這個檔，免得蓋掉使用者的設定
_busy_path: Optional[Path] = None


# v4.0.3：這次載入設定時，把停用的雲端模型換成了哪一個（舊, 新）；開啟後告訴使用者一次
model_replaced: "Optional[tuple[str, str]]" = None

# v4.0.6（#129）：這次載入時設定檔壞掉，已換成預設值；開啟後告訴使用者一次
settings_broken = False


def config_busy() -> bool:
    """設定檔在，但這次讀不到：現在用的是預設值，存檔會略過。"""
    return _busy_path is not None and _busy_path == CONFIG_PATH


@dataclass
class AppConfig:
    config_version: int = CONFIG_VERSION

    # 音訊擷取設定
    audio_mode: str = "system_loopback"  # "system_loopback" | "teams_process" | "locked_window" | "microphone" | "two_way"
    target_process_name: str = "ms-teams.exe"
    # 記住上次以 🎯 準心鎖定的來源（程式 exe + 視窗標題／影片名），下次啟動自動鎖回
    remember_last_source: bool = True
    last_locked_exe: str = ""
    last_locked_title: str = ""
    loopback_device_index: int | None = None
    mic_device_index: int | None = None
    # 雙向對話（v3.8.0，audio_mode="two_way"）：系統音訊＝對方、麥克風＝我（反向翻譯）
    two_way_peer_name: str = "對方"
    two_way_me_name: str = "我"
    two_way_echo_guard: bool = True  # 防回音：對方說話時暫停麥克風、丟棄與對方剛說過內容高度相似的句子
    # v3.21 念給對方聽：把我說的話的英文用本機 Kokoro 語音念進 Teams（VB-CABLE 虛擬麥克風；沒裝就從喇叭播）
    voice_out_enabled: bool = False
    voice_out_voice: str = "af_heart"
    voice_out_speed: float = 1.0
    voice_out_auto: bool = False  # 我說完一句就自動念（關閉時按 🔊 或快捷鍵才念）
    voice_out_passthrough: bool = True  # 用 VB-CABLE 時把真麥克風轉送進去（Teams 麥克風選 CABLE Output 仍聽得到我本人）
    # v3.52 按住說話（雙向對話）：按住快捷鍵才收我的聲音，放開就把英文念給對方；開著時不轉送真麥克風（對方只聽到英文語音）
    ptt_enabled: bool = False
    pre_two_way_mode: str = ""  # v3.21：切入雙向對話前的收音模式（關掉雙向時回到這個；重開 App 也記得）
    # v3.34 給對方看：一鍵複製最新一句的譯文（貼到 Teams 聊天）、只有譯文的字幕分享視窗（Teams 分享這個視窗）
    peer_buttons: bool = False  # 工具列顯示 📋／📺 兩個按鈕（系統匣選單與快捷鍵一直都有）
    peer_copy_auto: bool = False  # 每定稿一句就自動複製譯文（關閉時按 📋 或快捷鍵才複製）
    # v3.44 會議小幫手：被點名／被問問題時那句亮起來（只看定稿；沒有名字可比對時什麼都不會發生）
    helper_callout: bool = True
    helper_my_names: str = ""  # 自己填的英文名／暱稱（逗號或「、」分隔），加上 Teams 偵測到的本人顯示名稱一起比對
    video_srt_layout: str = "tr_top"  # v3.66 影片字幕存檔格式：tr_top 雙語譯文在上（3.46）／orig_top 原文在上／translation 只有譯文
    vocab_collect: bool = True  # v3.48 生詞本：開會時收集較難的英文字（附原句，只存在這台電腦 vocab_book.json）
    helper_all_questions: bool = False  # 別人的問句也標出來（會議裡問句很多，預設只標問你的）
    helper_reply_phrases: list = field(default_factory=list)  # v3.54：自己加的常用回話片語（我的語言；用的時候再翻成對方的語言）
    # v3.45 開會自動開始（預設關，U1）：Teams 在用麥克風＝在會議裡 → 自動開始；會議結束 → 自動停止（只停自動開始的那一場）
    auto_start_meeting: bool = False
    keep_awake_listening: bool = False  # v3.71 翻譯中不讓電腦睡眠、螢幕不關閉（預設關，U1；只在監聽期間）
    peer_win_lines: int = 2  # 字幕分享視窗最多顯示幾句（1–4）
    # v3.36：句子還在講，已經定稿的段落先顯示在字幕分享視窗（關閉＝整句講完才顯示）。
    # v3.36.1 預設關（翻譯品質第一、速度第二，鐵則 U34）：提早顯示的段落還沒有經過整句定稿時的檢查
    peer_win_live: bool = False
    peer_win_x: int = 0
    peer_win_y: int = 0
    peer_win_w: int = 0  # 0 = 還沒開過，用預設大小
    peer_win_h: int = 0

    # 語音辨識 (ASR) 設定
    asr_provider: str = "local_whisper"  # "local_whisper" | "openai_compatible_stt"
    # 電腦等級 profile："" = 首次啟動尚未偵測（啟動時自動偵測並套用）；"custom" = 自訂／由舊版升級；
    # 其餘為 app.perf.PROFILE_IDS（entry / standard / advanced / flagship）
    perf_profile: str = ""
    cpu_thread_budget: int = 0  # 0 = 依 CPU 核心數自動分配；>0 = 使用者指定的總執行緒上限
    whisper_model: str = "small"
    whisper_device: str = "auto"
    whisper_compute_type: str = "int8_float16"  # "int8_float16" (省 ~40% 記憶體) | "float16"
    source_language: str = "auto"
    target_language: str = "zh-TW"
    last_zh_target: str = "zh-TW"  # 互換語言時記住使用者慣用的中文（繁／簡）
    stt_base_url: str = "https://api.groq.com/openai/v1"
    stt_api_key: str = ""  # 現在用的那一把（stt_base_url 那一家的）
    stt_api_keys: Dict[str, str] = field(default_factory=dict)  # v4.0.3：{主機: 金鑰}，換網址時欄位跟著換
    stt_model: str = "whisper-large-v3-turbo"
    # v3.36.1：翻譯選「智慧自動」時，雲端辨識被拒絕／額度用完／連不上 → 自動改用本機辨識（只用這台已經有的模型，不下載）
    stt_local_fallback: bool = True

    # VAD 與即時串流分句
    vad_threshold: float = 0.45
    vad_silence_ms: int = 750
    interim_interval_s: float = 0.85
    max_utterance_s: float = 12.0
    adaptive_split: bool = True  # 自適應斷句：長句超過目標長度後，遇到較短的停頓就提早送翻譯
    adaptive_split_s: float = 4.0  # 自適應斷句的目標句長（秒；v3.6.0 起 5→4）
    # 逐段定稿：講到一半，穩定的子句（逗號／句號處）先翻譯，定稿後不再變動。v3.43 起預設關（會讓品質降低；
    # 勾選框保留）：品質清查實測分段翻比整句翻少 1.7 分（chrF，95% 信賴區間 −2.7～−0.7；盲評整句勝 17：9）
    progressive_commit: bool = False

    # 翻譯設定
    translator_provider: str = "auto_best"
    online_service: str = "auto_online"  # "auto_online" | "google_gtx" | "google_clients5" | "mymemory"
    translator_base_url: str = "http://127.0.0.1:1234/v1"
    translator_api_key: str = ""  # 現在用的那一把（translator_base_url 那一家的）
    translator_api_keys: Dict[str, str] = field(default_factory=dict)  # v4.0.3：{主機: 金鑰}，不會把 A 家的送給 B 家
    translator_model: str = "auto"
    # v3.28（#54）：上次「偵測模型」讀到的清單，重開設定視窗、重開 App 後下拉選單還拉得出來（只有模型名稱，不含金鑰）；
    # _for = 讀到這份清單時的「提供者|網址」，換了提供者或網址就不拿來用。
    translator_models_seen: list = field(default_factory=list)
    translator_models_seen_for: str = ""
    translate_interim: bool = False
    # v3.23：視窗隱藏／縮小時只做定稿辨識與翻譯（不做邊講邊出字的暫時辨識、預翻譯），恢復顯示立刻接上
    hidden_power_save: bool = True
    smart_preview: bool = True  # v3.14：講到完整子句就先預翻譯（橘字）；只用在不按次計費的引擎（AI 離線／本機 LLM／免費線上）
    # v3.26：加強氣音辨識（悄悄話）。人聲偵測聽不到氣音，音量明顯高過底噪就先切出來給 Whisper，把握度不夠的不要。
    # 預設關：沒人講話時也會多跑辨識（比較耗電），很小聲的一般講話、音樂音效可能多出錯字（量測見 HANDOFF §4 AM）
    breath_assist: bool = False
    phrase_autocorrect: bool = True  # v3.24：成語／英文片語自動校正（蕩然無效 → 蕩然無存、nip it in the butt → bud）；使用者修正優先
    display_pace_dwell: bool = True  # v3.14：白字至少留到讀完才換下一句（看語速調整），講太密時暫時多一行
    display_merge_short: bool = True  # v3.14：同一講者 1 秒內接著講的短句合併成一張卡
    source_reading_guide: bool = False  # v3.14：原文顏色導讀（最新的字全亮、較舊的半透明），預設關
    context_window: int = 4
    term_suggest: bool = True  # v3.15：常聽到的縮寫／Teams 名單上的名字主動建議加入專有名詞
    llm_timeout_s: float = 12.0  # 本機／雲端 LLM 定稿翻譯讀取逾時（秒）；逾時改走備援
    glossary: Dict[str, str] = field(default_factory=dict)

    # 外觀、皮膚主題、字體與視窗控制
    theme_skin: str = "obsidian_studio"
    subtitle_mode: bool = False
    always_on_top: bool = False  # 預設不鎖定最上層，使視窗可正常參與 Windows 螢幕排列；可於工具列或設定隨時切換
    close_action: str = "ask"  # "ask" | "minimize_tray" | "exit"
    font_auto_fit: bool = True  # 依視窗大小與保留句數自動調整字幕字體以塞滿視窗
    font_auto_fit_mode: str = "balanced"  # "resize_only" | "balanced" | "realtime"
    font_mode: str = "global"  # "global" | "custom"
    font_global_scale: int = 100  # 80% ~ 200%
    font_size_toolbar: int = 12
    font_size_orig: int = 14
    font_size_zh: int = 20
    font_size_status: int = 11
    font_size_ui: int = 13

    # 說話者辨識、換人斷句與聊天程式人名抓取
    enable_speaker_diarization: bool = True
    speaker_change_split: bool = True
    speaker_sensitivity: str = "medium"  # "low" | "medium" | "high"
    capture_chat_speaker_names: bool = True
    enable_ocr_speaker_lookup: bool = True
    # v3.25：看影片時從畫面上的名牌（「國民黨主席 鄭麗文」）自動填講者名字；本機辨識、畫面不存檔；
    # 要「畫面 OCR」與「抓取人名」都開著才會動作；會議視窗不看
    # v3.29 內顯語音辨識：igpu_device＝指定用哪張顯示卡（名稱的一部分；空的＝第一個不是 NVIDIA 的）；
    # igpu_hint_off＝「要不要下載內顯加速包」的提示，使用者按過「不用了」就不再問（鐵則 U27）
    igpu_device: str = ""
    igpu_hint_off: bool = False
    # v4.0：「要不要下載 NVIDIA 顯示卡加速包」的提示，按過「不用了」就不再問（鐵則 U27）
    cuda_hint_off: bool = False
    hotkey_conflicts_dismissed: list = field(default_factory=list)  # v3.53：「被別的程式占用」按過「不用了」的組合鍵（不再提）
    battery_hint_off: bool = False  # v3.55：「改用電池了，改成省電設定」按過「不用了」就不再提
    resource_hint_off: bool = False  # v3.47：「這台電腦負擔偏重」按過「不用了」就不再提
    sensitivity_hint_off: bool = False  # v3.72：開會中「語者靈敏度是高，可以改成中」按過「不用了」就不再提
    term_dict_hint_off: bool = False  # v3.26：加詞視窗「要不要下載本機辭典」的提示，使用者按過「不用了」就不再問
    ocr_name_cards: bool = True
    show_speaker_name: bool = True
    mic_speaker_name: str = "我 (麥克風)"

    # 主視窗上方工具列自訂顯示項目
    tb_show_status: bool = True
    tb_show_level: bool = True
    tb_show_lang_badge: bool = True
    tb_show_audio_source: bool = True
    tb_show_window_picker: bool = True
    tb_show_langs: bool = True
    tb_show_trans_engine: bool = True
    tb_show_online_service: bool = False
    tb_show_offline_packs: bool = True
    tb_show_autofit: bool = True
    tb_show_opacity: bool = True
    tb_show_subtitle_mode: bool = True
    tb_show_skin_picker: bool = True
    tb_show_topmost: bool = True
    tb_show_clickthrough: bool = True
    tb_show_speakers: bool = True
    tb_show_history: bool = True
    # v3.26：字幕顯示的快速調整也能放到一般模式工具列。
    # 預設都不顯示：沒動過的人工具列跟以前一樣。
    tb_show_lines: bool = False
    tb_show_original: bool = False
    tb_show_font_size: bool = False
    tb_show_font_family: bool = False
    tb_show_pause: bool = False
    tb_show_interim: bool = False
    tb_show_guide: bool = False  # v3.26：「導讀」按鈕（原文顏色導讀開關；需求：兩種模式的工具列都可以加）
    tb_show_dictionary: bool = True  # v3.37：工具列最右邊的「📚 線上查字典」（查字幕裡反白的字或片語）
    # v3.39：工具列 🔒 排列鎖（解鎖後每個框框都能拖曳換位置、滑到右上角 × 移除），兩種模式各一個勾選
    tb_show_lock: bool = True
    # v3.39：📋 複製給對方、📺 字幕分享視窗各自一個勾選（3.34–3.38 共用 peer_buttons；升級時兩個都沿用它）
    tb_show_peer_copy: bool = False
    tb_show_peer_window: bool = False
    tb_show_recap: bool = False  # v3.44：「🗒 剛剛講了什麼」（最近 5 分鐘重點）
    tb_show_quick_reply: bool = False  # v3.44：「💬 快速回話」（打中文 → 對方的語言，複製或念給對方）
    tb_show_region: bool = False  # v3.50：「🔍 框選翻譯」（框住螢幕任一塊 → 本機 OCR → 翻譯）
    # v3.39：工具列框框的順序（框框代號；空＝出廠順序）。只有「恢復全域預設」會清掉；一鍵設定、切模式、升級都不動它
    tb_order: List[str] = field(default_factory=list)

    overlay_opacity: float = 0.88
    show_original: bool = True
    max_visible_lines: int = 3
    auto_save_transcript: bool = True
    window_x: int = 140
    window_y: int = 620
    window_w: int = 1080
    window_h: int = 320
    window_maximized: bool = False
    subtitle_x: int = -1
    subtitle_y: int = -1
    subtitle_w: int = 860
    subtitle_h: int = 152
    # v3.71.1 (#83)：存位置時視窗在哪台螢幕（Windows 裝置名，例 DISPLAY2）與縮放比例；那台還在就放回那台
    window_screen: str = ""
    window_dpr: float = 0.0
    subtitle_screen: str = ""
    subtitle_dpr: float = 0.0
    # 電影模式獨立偏好設定（依使用者調整自動記憶，僅在「恢復全域預設」時還原為預設值）
    subtitle_overlay_opacity: float = 0.05
    subtitle_font_auto_fit: bool = True
    subtitle_max_visible_lines: int = 2
    subtitle_show_speaker_name: bool = False
    # v3.11：切入雙向對話前的 [show_speaker_name, subtitle_show_speaker_name]；離開雙向時還原（空 = 沒有要還原的）
    pre_two_way_names: list = field(default_factory=list)
    subtitle_toolbar_visible: bool = True
    # 電影模式工具列顯示項目（v3.6.0 起新安裝精簡為一行：▶、⇄、句數、透明度、字級、⚙、中／EN；其餘可在設定勾選）
    sub_tb_show_lines: bool = True
    sub_tb_show_original: bool = True  # v3.13：「原文」開關（倍速看片只看譯文；既有使用者也預設顯示）
    sub_tb_show_opacity: bool = True
    sub_tb_show_autofit: bool = False
    sub_tb_show_speaker_toggle: bool = False
    sub_tb_show_topmost: bool = False
    sub_tb_show_clickthrough: bool = False
    sub_tb_show_skin_picker: bool = False
    sub_tb_show_status: bool = False
    sub_tb_show_level: bool = False
    sub_tb_show_lang_badge: bool = False
    sub_tb_show_audio_source: bool = False
    sub_tb_show_window_picker: bool = False
    sub_tb_show_langs: bool = False
    sub_tb_show_trans_engine: bool = False
    sub_tb_show_online_service: bool = False
    sub_tb_show_offline_packs: bool = False
    sub_tb_show_speakers: bool = False
    sub_tb_show_history: bool = False
    # v11 新增電影工具列項目（預設顯示）
    sub_tb_show_pause: bool = False
    sub_tb_show_interim: bool = False
    sub_tb_show_font_size: bool = True
    sub_tb_show_font_family: bool = False
    # v3.23：電影模式超過幾秒沒有下一句，畫面上的字幕自動消失（使用者開了才有；逐字稿不受影響）
    subtitle_auto_clear: bool = False
    subtitle_auto_clear_s: float = 6.0
    sub_tb_show_auto_clear: bool = False
    sub_tb_show_guide: bool = False  # v3.26：電影模式工具列的「導讀」按鈕
    sub_tb_show_dictionary: bool = True  # v3.37：電影模式工具列最右邊的「📚 線上查字典」
    sub_tb_show_lock: bool = True  # v3.39：電影模式工具列的 🔒 排列鎖
    sub_tb_show_peer_copy: bool = False  # v3.39：電影模式工具列的 📋
    sub_tb_show_peer_window: bool = False  # v3.39：電影模式工具列的 📺
    sub_tb_show_recap: bool = False  # v3.44：電影模式工具列的 🗒 剛剛講了什麼
    sub_tb_show_quick_reply: bool = False  # v3.44：電影模式工具列的 💬 快速回話
    sub_tb_show_region: bool = False  # v3.50：電影模式工具列的 🔍 框選翻譯
    sub_tb_order: List[str] = field(default_factory=list)  # v3.39：電影模式工具列框框的順序
    sub_tb_show_swap: bool = True  # v3.6.0：⇄ 語言互換鈕獨立出來（語言選單顯示時也會一起出現）
    # 首次啟動精靈（v3.7.0）：新安裝第一次開啟時顯示；由舊版升級者視為已完成（設定頁可重新執行）
    wizard_done: bool = False
    whats_new_seen: str = ""  # v3.47：看過哪一版的「新功能介紹」（升級後第一次開啟跳一次）
    usage_mode: str = ""  # "" 未選 | "meeting" 開會 | "video" 看影片 | "two_way" 雙向對話
    # 自訂全域快捷鍵（v3.8.0）：{動作: "Ctrl+Alt+T"}；空字串 = 不使用。缺的動作用 app.hotkeys.DEFAULT_HOTKEYS
    hotkeys: Dict[str, str] = field(default_factory=dict)
    ui_language: str = "zh"  # 介面語言：i18n.LANGS 其中之一（"zh" 繁體中文）；v3.40 起全新安裝跟 Windows 顯示語言（entry.main）
    check_updates: bool = True  # 每天自動檢查 GitHub 是否有新版本
    last_update_check: float = 0.0  # 上次自動檢查時間（epoch 秒）
    subtitle_font_px: int = 0  # 電影模式中文字級（0 = 依全域字級；手動指定時關閉自適應）
    normal_font_px: int = 0  # v3.26 一般模式中文字級（0 = 依設定的字體大小；工具列「字級」手動指定時關閉一般模式的自適應）
    subtitle_font_family: str = ""  # 字幕字型（空 = Microsoft JhengHei UI；一般與電影模式共用）
    settings_x: int = -1
    settings_y: int = -1
    settings_w: int = 760
    settings_h: int = 660
    drawer_x: int = -1
    drawer_y: int = -1
    drawer_w: int = 740
    drawer_h: int = 500
    diag_x: int = -1
    diag_y: int = -1
    diag_w: int = 780
    diag_h: int = 540

    def restore_names_after_two_way(self) -> None:
        """離開雙向對話：還原切入前的講者名稱設定；使用者在雙向期間自己關掉的就維持關閉。"""
        saved = list(self.pre_two_way_names or [])
        if len(saved) == 2:
            self.show_speaker_name = bool(self.show_speaker_name) and bool(saved[0])
            self.subtitle_show_speaker_name = bool(self.subtitle_show_speaker_name) and bool(saved[1])
        self.pre_two_way_names = []

    @classmethod
    def factory_defaults(cls, preserve_from: "AppConfig | None" = None) -> "AppConfig":
        """建立出廠預設設定；可保留使用者現有的視窗大小與螢幕位置。"""
        fresh = cls()
        if preserve_from is not None:
            for attr in (
                "window_x", "window_y", "window_w", "window_h", "window_maximized",
                "subtitle_x", "subtitle_y", "subtitle_w", "subtitle_h",
                "window_screen", "window_dpr", "subtitle_screen", "subtitle_dpr",
                "settings_x", "settings_y", "settings_w", "settings_h",
                "drawer_x", "drawer_y", "drawer_w", "drawer_h",
                "diag_x", "diag_y", "diag_w", "diag_h",
                "last_locked_exe", "last_locked_title",
            ):
                setattr(fresh, attr, getattr(preserve_from, attr))
        return fresh

    def effective_fonts(self) -> tuple[int, int, int, int, int]:
        """回傳 (toolbar, orig, zh, status, ui_dialog) 實際套用字級(px)。"""
        if self.font_mode == "global":
            s = max(80, min(200, int(self.font_global_scale))) / 100.0
            return (
                max(10, round(12 * s)),
                max(10, round(14 * s)),
                max(12, round(20 * s)),
                max(9, round(11 * s)),
                max(10, round(13 * s)),
            )
        return (
            max(10, min(26, int(self.font_size_toolbar))),
            max(10, min(36, int(self.font_size_orig))),
            max(12, min(52, int(self.font_size_zh))),
            max(9, min(22, int(self.font_size_status))),
            max(10, min(26, int(self.font_size_ui))),
        )

    @classmethod
    def _defaults_for_broken_file(cls) -> "AppConfig":
        """檔案損毀（例如寫到一半斷電）：先備份原檔再用預設值，避免下次存檔把使用者設定永久蓋掉。
        v4.0.6（#129）：不知道使用者是不是只用離線 → 翻譯留在這台電腦（智慧自動可能會用線上翻譯），要用線上的由使用者自己選。"""
        global settings_broken
        _backup_broken_config()
        settings_broken = True
        _log.warning("Settings file is damaged: defaults are used and translation stays on this PC (a copy is kept as config.broken-*.json)")
        return cls(translator_provider="offline_nmt")

    @classmethod
    def load(cls) -> "AppConfig":
        global _busy_path, settings_broken, model_replaced
        USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
        _busy_path = None
        settings_broken = False
        try:
            text = safe_file.read_text(CONFIG_PATH, safe_file.CONFIG_WAIT_S)
        except FileNotFoundError:
            cfg = cls()
            cfg.save()
            return cfg
        except safe_file.FileBusy as exc:
            # v3.74（#102）：讀不到不等於壞掉。這次用預設值、不跳首次精靈，而且不寫回（見 save）
            _busy_path = CONFIG_PATH
            _log.warning("Settings file cannot be read now (%s); defaults for this run, the file is left untouched", exc)
            # v3.75（#104）：不知道使用者是不是只用離線 → 這次文字不離開這台電腦（智慧自動可能會用線上翻譯）
            return cls(wizard_done=True, translator_provider="offline_nmt")
        except UnicodeDecodeError:
            return cls._defaults_for_broken_file()
        try:
            raw = json.loads(text)
            if not isinstance(raw, dict):
                raise ValueError("config root is not an object")
        except Exception:
            return cls._defaults_for_broken_file()
        try:
            defaults = asdict(cls())
            try:
                old_ver = int(float(raw.get("config_version", 1)))
            except (TypeError, ValueError):
                old_ver = 1
            plaintext_secret = False
            for k in SECRET_FIELDS:
                if k in raw:
                    raw[k], was_plain = unprotect_secret(raw[k])
                    plaintext_secret = plaintext_secret or (was_plain and bool(raw[k]))
            for k in SECRET_MAP_FIELDS:
                opened: Dict[str, str] = {}
                for host, stored in cloud_models.clean_keys(raw.get(k)).items():
                    opened[host], was_plain = unprotect_secret(stored)
                    plaintext_secret = plaintext_secret or (was_plain and bool(opened[host]))
                raw[k] = cloud_models.clean_keys(opened)
            for k, v in raw.items():
                if k in defaults:
                    defaults[k] = _coerce_field(v, defaults[k])
            if not isinstance(defaults.get("glossary"), dict):
                defaults["glossary"] = {}
            if old_ver < 18 and "glossary" not in raw:
                defaults["glossary"] = dict(MANUFACTURING_GLOSSARY)  # 很舊的設定檔沒有這一欄，用的就是當時的內建詞
            defaults["glossary"] = {str(k): str(v) for k, v in defaults["glossary"].items() if str(k).strip()}
            # v2.6.0 (v5) 自動啟用 CUDA 省記憶體混合精度 (int8_float16)，降低 ~1GB~1.7GB Commit 記憶體
            if old_ver < 5 and defaults.get("whisper_compute_type") == "float16":
                defaults["whisper_compute_type"] = "int8_float16"
            if defaults.get("video_srt_layout") not in ("tr_top", "orig_top", "translation"):
                defaults["video_srt_layout"] = "tr_top"
            if defaults.get("theme_skin") not in SKIN_PRESETS:
                defaults["theme_skin"] = "obsidian_studio"
            defaults["subtitle_w"] = max(340, int(defaults.get("subtitle_w", 860)))
            defaults["subtitle_h"] = max(64, int(defaults.get("subtitle_h", 152)))
            defaults["subtitle_overlay_opacity"] = max(
                0.0, min(1.0, float(defaults.get("subtitle_overlay_opacity", 0.05)))
            )
            defaults["subtitle_max_visible_lines"] = max(
                1, min(3, int(defaults.get("subtitle_max_visible_lines", 2)))
            )
            # v11：既有使用者已有自己調過的設定，升級時標為 custom，不自動套用硬體 profile
            if old_ver < 11 and not raw.get("perf_profile"):
                defaults["perf_profile"] = "custom"
            # v12（v3.6.0）：目標句長 5→4 秒（使用者沒改過才調整）；既有使用者的電影工具列維持原樣，
            # 新增的獨立 ⇄ 鈕預設不顯示（原本就跟著語言選單出現）
            if old_ver < 12:
                if abs(float(defaults.get("adaptive_split_s", 4.0)) - 5.0) < 1e-6:
                    defaults["adaptive_split_s"] = 4.0
                if "sub_tb_show_swap" not in raw:
                    defaults["sub_tb_show_swap"] = False
                for k in ("sub_tb_show_pause", "sub_tb_show_interim", "sub_tb_show_font_family"):
                    if k not in raw and old_ver >= 1 and raw:  # v11 之前沒有這些鍵：維持當時預設（顯示）
                        defaults[k] = True
            # v15（v3.36.1）：3.36 這一項預設是開的，分不出是不是使用者自己開的 → 升級時關一次，要用的人再自己打開
            if old_ver < 15:
                defaults["peer_win_live"] = False
            # v16（v3.39）：📋／📺 拆成各模式兩個勾選，升級時都沿用原本那一個勾選
            # v17（v3.43）：逐段定稿改成預設關；以前預設開，分不出是不是使用者自己開的 → 升級時關一次，要用的人再自己打開
            if old_ver < 17:
                defaults["progressive_commit"] = False
            if old_ver < 16:
                old_peer = bool(defaults.get("peer_buttons", False))
                for k in ("tb_show_peer_copy", "tb_show_peer_window", "sub_tb_show_peer_copy", "sub_tb_show_peer_window"):
                    if k not in raw:
                        defaults[k] = old_peer
            for k in ("tb_order", "sub_tb_order"):
                seq = defaults.get(k)
                defaults[k] = list(dict.fromkeys(str(x)[:40] for x in seq if isinstance(x, str) and x.strip()))[:80] if isinstance(seq, list) else []
            # v18（v4.0.3）：以前所有服務共用一把金鑰 → 收到它自己那一家底下；看得出是別家的就不留在欄位裡
            for url_k, key_k, map_k in (("translator_base_url", "translator_api_key", "translator_api_keys"),
                                        ("stt_base_url", "stt_api_key", "stt_api_keys")):
                if old_ver < 18:
                    moved, defaults[key_k] = cloud_models.migrate_key(defaults[url_k], defaults[key_k])
                    defaults[map_k] = {**moved, **defaults[map_k]}
                elif defaults[key_k].strip():
                    defaults[map_k] = cloud_models.store_key(defaults[map_k], defaults[url_k], defaults[key_k])
            # 官方停用的預設模型 → 現行預設（只換 App 以前自己填的那幾個名稱）
            old_model = defaults["translator_model"]
            defaults["translator_model"] = cloud_models.current_model(
                defaults["translator_base_url"], old_model, upgrading=old_ver < 18)
            replaced = defaults["translator_model"] != old_model
            if replaced:
                model_replaced = (old_model, defaults["translator_model"])
                _log.info("Cloud model %s was retired; using %s", *model_replaced)
            # v13（v3.7.0）：既有使用者早已設定好，不再跳出首次啟動精靈
            if old_ver < 13 and "wizard_done" not in raw:
                defaults["wizard_done"] = True
            if not isinstance(defaults.get("hotkeys"), dict):
                defaults["hotkeys"] = {}
            defaults["hotkeys"] = {str(k): str(v) for k, v in defaults["hotkeys"].items() if isinstance(v, (str, int))}
            seen = defaults.get("translator_models_seen")
            defaults["translator_models_seen"] = [str(m)[:200] for m in seen if isinstance(m, str) and m.strip()][:200] if isinstance(seen, list) else []
            defaults["translator_models_seen_for"] = str(defaults.get("translator_models_seen_for") or "")[:400]
            if defaults.get("audio_mode") not in ("system_loopback", "teams_process", "locked_window", "microphone", "two_way"):
                defaults["audio_mode"] = "system_loopback"
            defaults["config_version"] = CONFIG_VERSION
            cfg = cls(**defaults)
            if old_ver < CONFIG_VERSION or plaintext_secret or replaced:
                try:
                    cfg.save()  # v3.22：舊版的明文 API 金鑰在這裡改存成加密
                except OSError as exc:  # v3.74（#102）：讀得到、暫時寫不進去 → 設定照用，下次存檔再寫（以前整份換成預設值）
                    _log.warning("Upgraded settings not saved yet: %s", type(exc).__name__)
            return cfg
        except Exception:
            return cls._defaults_for_broken_file()

    def save(self) -> None:
        """原子寫入：先寫暫存檔再取代，避免寫到一半當機或斷電留下殘缺的 config.json。"""
        if config_busy():
            _log.warning("Settings not saved: the settings file could not be read at startup")
            return
        USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
        d = asdict(self)
        for k in SECRET_FIELDS:
            d[k] = protect_secret(d.get(k) or "")
        for k in SECRET_MAP_FIELDS:
            d[k] = {host: protect_secret(v) for host, v in cloud_models.clean_keys(d.get(k)).items()}
        data = json.dumps(d, ensure_ascii=False, indent=2)
        tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
        tmp.write_text(data, encoding="utf-8")
        try:
            os.replace(tmp, CONFIG_PATH)
        except OSError:
            # 極少數情況（防毒或其他程式暫時鎖住檔案）退回直接寫入
            CONFIG_PATH.write_text(data, encoding="utf-8")
            try:
                tmp.unlink()
            except OSError:
                pass
