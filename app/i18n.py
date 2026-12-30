"""介面語言（v3.40：12 種；之前只有繁體中文／English）。

設計：原始碼維持以繁體中文撰寫，其他語言在顯示時查表：
- English：`i18n_en.json`（中文 → 英文對照）。其他語言：`i18n_<代碼>.json`（同樣以中文原文為鍵，格式相同）。
- 简体中文：不另外放表，`to_cn()` 把繁體字逐字轉簡體，先換掉兩岸用詞不同的詞（視窗→窗口、設定→设置…）。
- `t(text)`：完全相符 → 去頭尾空白後相符 → 樣板（含變數的動態訊息，正規表示式）→ 多行逐行 → HTML 標籤間逐段；
  某個語言的表裡查不到 → 改用英文（比顯示中文好懂）；英文也查不到才原樣回傳（中文），所以缺翻譯不會壞掉。
- Qt 對話框／選單由 `install_qt_translator()` 安裝的全域事件過濾器在「顯示」時整棵元件樹翻譯（並記住原文，可切回中文）。
- QML 透過 bridge 的 `uiLang`／`trText` 查同一份對照表。
- 第一次安裝時介面語言跟 Windows 的顯示語言（`windows_ui_language()`），之後使用者選的永遠優先（U1）。
- `collect_missing()`：開發用，記錄查不到的英文翻譯，供補齊 i18n_en.json。
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# (代碼, 該語言自己的名字, 工具列上的短標籤)。"zh" = 繁體中文（設定檔沿用舊值）。
UI_LANGUAGES: Tuple[Tuple[str, str, str], ...] = (
    ("zh", "繁體中文", "繁"),
    ("en", "English", "EN"),
    ("zh-CN", "简体中文", "简"),
    ("ja", "日本語", "日"),
    ("ko", "한국어", "한"),
    ("vi", "Tiếng Việt", "VI"),
    ("th", "ไทย", "TH"),
    ("id", "Bahasa Indonesia", "ID"),
    ("es", "Español", "ES"),
    ("de", "Deutsch", "DE"),
    ("fr", "Français", "FR"),
    ("pt", "Português", "PT"),
)
LANGS = tuple(c for c, _n, _s in UI_LANGUAGES)
TABLE_LANGS = tuple(c for c in LANGS if c not in ("zh", "zh-CN"))  # 有自己對照表的語言
_DIR = Path(__file__).resolve().parent
_DATA_PATH = _DIR / "i18n_en.json"
_CJK = re.compile(r"[㐀-鿿　-〿＀-￯]")
_TAG_SPLIT = re.compile(r"(<[^>]+>)")

_lang = "zh"
_lock = threading.Lock()
_missing: Optional[Set[str]] = None


def table_path(lang: str) -> Path:
    return _DATA_PATH if lang == "en" else _DIR / f"i18n_{lang}.json"


class _Table:
    """一種語言的對照表（以繁體中文原文為鍵）。"""

    def __init__(self, lang: str) -> None:
        self.lang = lang
        self.exact: Dict[str, str] = {}
        self.templates: List[Tuple[re.Pattern, str]] = []
        self.badge: Dict[str, str] = {}
        try:
            data = json.loads(table_path(lang).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        for k, v in (data.get("strings") or {}).items():
            if isinstance(v, str) and v:
                self.exact[k] = v
        for item in data.get("templates") or []:
            try:
                self.templates.append((re.compile(item[0], re.S), item[1]))
            except (re.error, IndexError, TypeError):
                pass
        self.badge = {k: v for k, v in (data.get("badge") or {}).items() if isinstance(v, str)}

    def lookup(self, s: str) -> Optional[str]:
        hit = self.exact.get(s)
        if hit is not None:
            return hit
        core = s.strip()
        if core != s and core:
            hit = self.exact.get(core)
            if hit is not None:
                lead = s[: len(s) - len(s.lstrip())]
                trail = s[len(s.rstrip()):]
                return lead + hit + trail
        for pat, fmt in self.templates:
            m = pat.fullmatch(core)
            if m:
                groups = [self.translate(g) if g and has_cjk(g) else (g or "") for g in m.groups()]
                try:
                    return fmt.format(*groups)
                except (IndexError, KeyError, ValueError):  # 翻譯檔的大括號寫壞了：退回查不到，不要讓畫面出錯
                    return None
        return None

    def translate(self, s: str) -> str:
        """查不到的部分：英文表原樣回傳（中文），其他語言改查英文表。"""
        if not s or not has_cjk(s):
            return s
        hit = self.lookup(s)
        if hit is not None:
            return hit
        if s.startswith("⚠ "):  # 狀態列會在原因前面加這個符號，對照表裡只有原因
            return "⚠ " + self.translate(s[2:])
        if "<" in s and ">" in s:  # rich text：只翻標籤之間的文字
            parts = _TAG_SPLIT.split(s)
            if len(parts) > 1:
                return "".join(p if p.startswith("<") else self.translate(p) for p in parts)
        if "\n" in s:
            lines = s.split("\n")
            if len(lines) > 1:
                return "\n".join(self.translate(line) for line in lines)
        if self.lang != "en":
            return _table("en").translate(s)
        if _missing is not None:
            _missing.add(s.strip())
        return s


_tables: Dict[str, _Table] = {}


def _table(lang: str) -> _Table:
    tb = _tables.get(lang)
    if tb is None:
        with _lock:
            tb = _tables.get(lang)
            if tb is None:
                tb = _Table(lang)
                _tables[lang] = tb
    return tb


def set_language(lang: str) -> None:
    global _lang
    _lang = lang if lang in LANGS else "zh"


def language() -> str:
    return _lang


def native_name(lang: str) -> str:
    return next((n for c, n, _s in UI_LANGUAGES if c == lang), lang)


def short_name(lang: str) -> str:
    return next((s for c, _n, s in UI_LANGUAGES if c == lang), lang.upper())


def is_cjk_ui(lang: Optional[str] = None) -> bool:
    """列舉時用「、」而不是「, 」的介面語言。"""
    return (lang or _lang) in ("zh", "zh-CN", "ja")


def has_cjk(s: str) -> bool:
    return bool(s) and bool(_CJK.search(s))


def collect_missing(enable: bool = True) -> Set[str]:
    """開發用：開始（或停止）記錄查不到英文翻譯的中文字串，回傳目前收集到的集合。"""
    global _missing
    if enable and _missing is None:
        _missing = set()
    elif not enable:
        out, _missing = (_missing or set()), None
        return out
    return _missing


def en_map() -> Dict[str, str]:
    return dict(_table("en").exact)


def table_map(lang: str) -> Dict[str, str]:
    return dict(_table(lang).exact) if lang in TABLE_LANGS else {}


# --- 简体中文：先換兩岸用詞不同的詞，再逐字轉簡體 -------------------------------------------
# 只放介面上會出現、轉錯會讓大陸使用者看不懂或覺得怪的詞；長詞放前面（「資料夾」要比「資料」先換）。
_CN_TERMS: Tuple[Tuple[str, str], ...] = (
    ("資料夾", "文件夾"), ("記錄檔", "日志文件"), ("檔案總管", "資源管理器"), ("下拉選單", "下拉菜單"),
    ("快速鍵", "快捷鍵"), ("剪貼簿", "剪貼板"), ("工具列", "工具欄"), ("狀態列", "狀態欄"), ("捲軸", "滾動條"),
    ("顯示卡", "顯卡"), ("記憶體", "內存"), ("硬碟", "硬盤"), ("隨身碟", "U盤"), ("螢幕", "屏幕"), ("滑鼠", "鼠標"),
    ("視窗", "窗口"), ("預設值", "默認值"), ("預設", "默認"), ("設定", "設置"), ("網路", "網絡"), ("軟體", "軟件"),
    ("硬體", "硬件"), ("程式碼", "代碼"), ("應用程式", "應用程序"), ("程式", "程序"), ("檔案", "文件"), ("資料", "數據"),
    ("介面", "界面"), ("訊息", "消息"), ("資訊", "信息"), ("影片", "視頻"), ("連結", "鏈接"), ("搜尋", "搜索"),
    ("列印", "打印"), ("最佳化", "優化"), ("解析度", "分辨率"), ("伺服器", "服務器"), ("帳號", "賬號"), ("登入", "登錄"),
    ("登出", "退出登錄"), ("選單", "菜單"), ("捷徑", "快捷方式"), ("麥克風", "麥克風"), ("喇叭", "揚聲器"), ("藍牙", "藍牙"),
    ("內顯", "核顯"), ("字型", "字體"), ("回報", "反饋"), ("透過", "通過"), ("品質", "質量"), ("支援", "支持"),
    ("串流", "流式"), ("核取方塊", "復選框"), ("按鈕", "按鈕"), ("點選", "點擊"), ("游標", "光標"), ("下載點", "下載地址"),
    ("執行緒", "線程"), ("物件", "對象"), ("位元", "位"), ("頻寬", "帶寬"), ("線上", "在線"), ("離線", "離線"),
    ("預覽", "預覽"), ("專案", "項目"), ("使用者", "用戶"), ("相容", "兼容"), ("裝置", "設備"), ("音訊", "音頻"),
    ("視訊", "視頻"), ("數位", "數字"), ("類比", "模擬"), ("寬頻", "寬帶"), ("雲端", "雲端"), ("本機", "本機"),
)
_cn_cache: Dict[str, str] = {}


def to_cn(s: str) -> str:
    """繁體中文介面文字 → 简体中文介面文字。"""
    if not s or not has_cjk(s):
        return s
    hit = _cn_cache.get(s)
    if hit is not None:
        return hit
    out = s
    for tw, cn in _CN_TERMS:
        if tw in out:
            out = out.replace(tw, cn)
    from .zh_script import to_simplified

    out = to_simplified(out)
    if len(_cn_cache) < 20000:
        _cn_cache[s] = out
    return out


def t(s: str) -> str:
    """把介面文字翻成目前語言（繁體中文介面時原樣回傳）。"""
    lang = _lang
    if lang == "zh" or not s:
        return s
    if lang == "zh-CN":
        return to_cn(s)
    if lang == "en":
        return t_en(s)
    return _table(lang).translate(s)


def t_en(s: str) -> str:
    """不論目前語言，回傳英文翻譯（查不到則原樣）。"""
    return _table("en").translate(s)


def is_translation_of(src: str, cur: str) -> bool:
    """cur 是不是 src（中文原文）在某個介面語言的翻譯。v3.61：開著的視窗從德文切到英文時，原本只認得中文和英文，
    德文的字被當成「程式執行中改過的文字」而不再翻（所有語言之間切換都要能重翻）。"""
    if not src or not cur:
        return False
    if cur in (src, to_cn(src), t_en(src)):
        return True
    return any(_table(lang).translate(src) == cur for lang in TABLE_LANGS)


def pick(zh: str, en: str) -> str:
    """執行中才組出來的句子（有數字、搜尋字）：中文介面用中文，其他介面用英文。"""
    if _lang == "zh":
        return zh
    if _lang == "zh-CN":
        return to_cn(zh)
    return en


def short_label(s: str) -> str:
    """語言徽章用的短標籤（非中文介面時改為 ZH-TW、JA 等代碼）。"""
    if _lang == "zh" or not s:
        return s
    if _lang == "zh-CN":
        return to_cn(s)
    tb = _table(_lang)
    return tb.badge.get(s) or _table("en").badge.get(s) or t(s)


# --- 第一次安裝：跟 Windows 的顯示語言 ----------------------------------------------------
_PRIMARY = {0x11: "ja", 0x12: "ko", 0x2A: "vi", 0x1E: "th", 0x21: "id", 0x0A: "es", 0x07: "de", 0x0C: "fr",
            0x16: "pt", 0x09: "en"}


def lang_for_langid(langid: int) -> str:
    """Windows LANGID → 介面語言。中文：台灣、香港、澳門、繁體 → 繁體中文；大陸、新加坡 → 简体中文。沒對應 → English。"""
    primary = langid & 0x3FF
    if primary == 0x04:
        return "zh-CN" if langid in (0x0804, 0x1004, 0x0004) else "zh"
    return _PRIMARY.get(primary, "en")


def languages_for_ui(ui_lang: str) -> Tuple[str, str]:
    """v4.0.3：全新安裝建議的（對方語言, 翻譯成）：翻成使用者看得懂的語言（介面語言）。
    以前不管介面選什麼都是英文翻繁中。介面是英文時不猜對方講什麼，用自動偵測。"""
    dst = {"zh": "zh-TW"}.get(ui_lang, ui_lang if ui_lang in LANGS else "en")
    return ("auto" if dst == "en" else "en"), dst


def windows_ui_language() -> str:
    try:
        import ctypes

        return lang_for_langid(int(ctypes.windll.kernel32.GetUserDefaultUILanguage()))
    except (AttributeError, OSError, ValueError):
        return "en"
