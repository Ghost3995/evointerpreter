"""v4.0.3：雲端翻譯服務的預設模型、停用模型的替代、各家的請求參數，以及「金鑰只給它自己那一家」的規則。

- 清查（2026-12-24）：Groq 的 llama-3.3-70b-versatile（2026-08-16）與 DeepSeek 的 deepseek-chat（2026-07-24）已停用，
  沿用預設的人翻譯會失敗；Gemini 的 gemini-2.5-flash 自 2026-12-01 起自動轉到新模型；OpenAI 的 gpt-4o-mini 2027-01-14 停用。
  來源（2026-12-24 查）：console.groq.com/docs/deprecations、api-docs.deepseek.com、ai.google.dev/gemini-api/docs/deprecations、
  developers.openai.com/api/docs/deprecations。
- 新的預設模型都會「先思考再回答」。即時字幕要快，所以能關的關掉、不能關的調到最低；也不送新模型不收的取樣參數。
- 金鑰以網址的主機為單位分開存：換服務時欄位換成那一家的，沒有就留空，不會把 A 家的金鑰送給 B 家。
"""
from __future__ import annotations

import re
from datetime import date
from typing import Dict, Iterable, Tuple
from urllib.parse import urlsplit

HOST_OPENAI = "api.openai.com"
HOST_GEMINI = "generativelanguage.googleapis.com"
HOST_MISTRAL = "api.mistral.ai"
HOST_GROQ = "api.groq.com"
HOST_DEEPSEEK = "api.deepseek.com"

DEFAULT_MODELS: Dict[str, str] = {
    HOST_OPENAI: "gpt-6-luna",
    HOST_GEMINI: "gemini-3.5-flash-lite",
    HOST_MISTRAL: "mistral-small-latest",
    HOST_GROQ: "openai/gpt-oss-120b",
    HOST_DEEPSEEK: "deepseek-flash",
}

# 只列「App 以前拿來當預設」而且官方已停用／公告停用的名稱 → 停用日（空字串＝官方自動轉到新模型，名稱一直能用）。
# 使用者自己選的其他模型一律不動。
REPLACED_MODELS: Dict[str, Dict[str, str]] = {
    HOST_OPENAI: {"gpt-4o-mini": "2027-01-14"},
    HOST_GEMINI: {"gemini-2.5-flash": ""},
    HOST_GROQ: {"llama-3.3-70b-versatile": "2026-08-16"},
    HOST_DEEPSEEK: {"deepseek-chat": "2026-07-24"},
}

# 看得出是哪一家的金鑰開頭。"sk-" 好幾家都用，不猜。
_KEY_PREFIX_HOST: Tuple[Tuple[str, str], ...] = (
    ("gsk_", HOST_GROQ),
    ("AIza", HOST_GEMINI),
    ("sk-proj-", HOST_OPENAI),
    ("sk-svcacct-", HOST_OPENAI),
)

# 這幾家的金鑰開頭是固定的：開頭不對就一定不是它的。Gemini 不列（Google 的金鑰不只一種開頭）
_FIXED_KEY_PREFIX: Dict[str, str] = {HOST_GROQ: "gsk_", HOST_OPENAI: "sk-"}

# 思考的字也算在輸出上限裡：上限太小會只剩思考、沒有譯文
REASONING_MAX_TOKENS = 2048


def host_of(base_url: str) -> str:
    """網址的主機（小寫，含連接埠）；看不懂的網址回空字串。沒寫 https:// 也認得。"""
    url = (base_url or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return ""
    return f"{host}:{port}" if host and port else host


def key_host(key: str) -> str:
    """金鑰開頭看得出是哪一家就回那一家的主機，看不出來回空字串。"""
    k = (key or "").strip()
    for prefix, host in _KEY_PREFIX_HOST:
        if k.startswith(prefix):
            return host
    return ""


def not_key_of(host: str, key: str) -> bool:
    """這把金鑰確定不是 host 這一家的（那一家的開頭固定，而這把不符）。不確定就回 False。"""
    prefix = _FIXED_KEY_PREFIX.get(host, "")
    return bool(prefix and (key or "").strip()) and not key.strip().startswith(prefix)


def current_model(base_url: str, model: str, upgrading: bool = True, today: str = "") -> str:
    """App 以前的預設模型 → 現在的預設；其他原樣。upgrading＝從 4.0.2 以前升上來，換一次。
    之後只換「已經過了停用日」的：還能用的，使用者自己選回去就照他的（鐵則 U1）。"""
    host = host_of(base_url)
    gone = REPLACED_MODELS.get(host, {}).get((model or "").strip().lower())
    if gone is None or not (upgrading or (gone and gone <= (today or date.today().isoformat()))):
        return model
    return DEFAULT_MODELS[host]


def default_model_for(base_url: str) -> str:
    return DEFAULT_MODELS.get(host_of(base_url), "")


def model_after_switch(old_url: str, old_model: str, new_url: str, preset_model: str, seen: Iterable[str] = ()) -> str:
    """換翻譯服務時的模型。只在本機 LM Studio／Ollama／智慧自動之間換：使用者指定的名稱照舊留著。
    換進或換出雲端服務：名稱是另一家的，用新服務的預設（以前會把本機模型的名稱送給雲端、把雲端的送給 LM Studio）；
    在新服務上次偵測到的清單裡就留著。"""
    cur = (old_model or "").strip()
    old, new = host_of(old_url), host_of(new_url)
    if not cur or cur.lower() in ("auto", "free"):
        return preset_model
    if old == new or (old not in DEFAULT_MODELS and new not in DEFAULT_MODELS) or cur in set(seen):
        return cur
    return preset_model


# ---- 金鑰 ----

def swap_key(keys: Dict[str, str], old_url: str, old_key: str, new_url: str) -> Tuple[Dict[str, str], str]:
    """網址從 old_url 換成 new_url：把欄位裡的金鑰收進舊的那一家，回傳（新的金鑰表, 新的那一家的金鑰）。同一台主機就不動。"""
    out = dict(keys or {})
    old, new = host_of(old_url), host_of(new_url)
    key = (old_key or "").strip()
    if old == new:
        return out, key
    if old:
        owner = key_host(key)
        if key and owner and owner != old and old in DEFAULT_MODELS:
            out[owner] = key  # 看得出是別家的：收到它自己那一家，不要蓋掉原本那一家存的
        elif key and not_key_of(old, key):
            pass  # 不是舊網址那一家的、也認不出是誰的：不存，原本那一家存的留著
        elif key:
            out[old] = key
        else:
            out.pop(old, None)  # 使用者把欄位清空了＝不要這把金鑰
    return out, out.get(new, "") if new else ""


def store_key(keys: Dict[str, str], url: str, key: str) -> Dict[str, str]:
    """目前欄位裡的金鑰記到它那一家（清空＝刪掉）。"""
    out = dict(keys or {})
    host = host_of(url)
    if host:
        if (key or "").strip():
            out[host] = key.strip()
        else:
            out.pop(host, None)
    return out


def migrate_key(url: str, key: str) -> Tuple[Dict[str, str], str]:
    """4.0.2 以前只有一把共用金鑰：看得出是別家的就收到那一家、欄位留空；其他記在目前這個網址底下。"""
    key = (key or "").strip()
    if not key:
        return {}, ""
    host, owner = host_of(url), key_host(key)
    if owner and host in DEFAULT_MODELS and owner != host:
        return {owner: key}, ""
    if owner and host in _LOCAL_LLM_HOSTS:
        return {owner: key}, ""  # 以前換到 LM Studio／Ollama／智慧自動時留在欄位裡的
    return ({host: key} if host else {}), key


_LOCAL_LLM_HOSTS = ("127.0.0.1:1234", "localhost:1234", "127.0.0.1:11434", "localhost:11434")


def clean_keys(value: object) -> Dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(h).strip().lower()[:200]: str(k) for h, k in value.items() if str(h).strip() and isinstance(k, str) and k.strip()}


class KeySlot:
    """設定視窗裡「網址＋金鑰」這一組欄位（QLineEdit）：網址換到別家時，金鑰欄位換成那一家存過的，沒有就留空。"""

    def __init__(self, url_edit, key_edit) -> None:
        self._url_edit, self._key_edit = url_edit, key_edit
        self._keys: Dict[str, str] = {}
        self._url = ""

    def load(self, keys: Dict[str, str], url: str, key: str) -> None:
        self._keys, self._url = clean_keys(keys), url or ""
        self._key_edit.setText(key or "")

    def sync(self, typed_ok: bool = True) -> None:
        """網址欄位跟金鑰現在屬於的那一家不同就換。typed_ok：使用者先貼金鑰、再把網址改好 → 剛打的這把就是新網址的，
        留著；但看得出是別家的（gsk_、AIza…）不留。從下拉選單換服務時不套用這個例外。"""
        url = self._url_edit.text().strip()
        old, new = host_of(self._url), host_of(url)
        if old == new:
            self._url = url
            return
        key = self._key_edit.text().strip()
        owner = key_host(key)
        # 開頭就看得出是新網址那一家的（先貼 OpenAI 金鑰，再把 Groq 的網址改成 OpenAI）→ 一定留著；原本那一家存的不動
        # 認不出是哪一家、但確定不是舊網址那一家的（Groq 網址下貼 sk-…）→ 也是給新網址的
        if typed_ok and new and key and self._key_edit.isModified() and not not_key_of(new, key) and (
                owner == new or (owner == "" and (not_key_of(old, key) or (new not in self._keys and old not in DEFAULT_MODELS)))):
            self._url = url
            return
        self._keys, key = swap_key(self._keys, self._url, key, url)
        self._url = url
        self._key_edit.setText(key)

    def stored(self) -> Dict[str, str]:
        return store_key(self._keys, self._url, self._key_edit.text())


# ---- 請求參數 ----

def _openai_reasoning(model: str) -> bool:
    m = (model or "").lower()
    return m.startswith(("gpt-5", "gpt-6", "gpt-7", "o1", "o3", "o4"))


def tune_payload(base_url: str, payload: Dict[str, object], live: bool = True) -> Dict[str, object]:
    """照那一家目前的規則調整 chat/completions 的內容。live＝即時字幕（要快）；會後摘要也走這裡，但不加輸出上限。
    不是這幾家的（本機 LLM、自訂端點）原樣回傳。"""
    host = host_of(base_url)
    model = str(payload.get("model") or "")
    low = model.lower()
    out = dict(payload)
    if host == HOST_OPENAI and _openai_reasoning(model):
        # 推理模型不收取樣參數；gpt-6-luna 可以把思考關掉（none），其他型號不一定收，用它自己的預設
        for k in ("temperature", "frequency_penalty", "presence_penalty", "stop", "max_tokens"):
            out.pop(k, None)
        if low.startswith("gpt-6-luna"):
            out["reasoning_effort"] = "none" if live else "low"
        if live:
            out["max_completion_tokens"] = REASONING_MAX_TOKENS
    elif host == HOST_GROQ:
        for k in ("frequency_penalty", "presence_penalty"):  # Groq 的模型都不支援
            out.pop(k, None)
        if "gpt-oss" in low:
            out["reasoning_effort"] = "low"
            out["include_reasoning"] = False
            if live:
                out.pop("max_tokens", None)
                out["max_completion_tokens"] = REASONING_MAX_TOKENS
        elif low.startswith("qwen/qwen3") and live:
            out["reasoning_effort"] = "none"
    elif host == HOST_DEEPSEEK:
        if live and low != "deepseek-reasoner":
            out["thinking"] = {"type": "disabled"}
    elif host == HOST_GEMINI and "gemini-2" not in low:
        for k in ("temperature", "frequency_penalty", "presence_penalty"):  # Gemini 3 起不再收取樣參數
            out.pop(k, None)
        if live:
            out["max_tokens"] = REASONING_MAX_TOKENS
    return out


# 伺服器回 400 說參數不對時，拿掉這些再送一次（新模型常改參數規則，不要讓整場翻不出來）
OPTIONAL_PARAMS: Tuple[str, ...] = (
    "temperature", "frequency_penalty", "presence_penalty", "stop", "reasoning_effort", "include_reasoning", "thinking",
    "max_tokens", "max_completion_tokens",
)


def plain_payload(payload: Dict[str, object]) -> Dict[str, object]:
    return {k: v for k, v in payload.items() if k not in OPTIONAL_PARAMS}


def is_param_error(status: int, body: str) -> bool:
    low = (body or "").lower()
    return status in (400, 422) and any(p in low for p in OPTIONAL_PARAMS + ("unsupported parameter", "unknown parameter", "unsupported value"))


# 「模型 x 已停用」才算；「'temperature' is deprecated for this model」說的是參數，要拿掉參數重送
_MODEL_GONE = re.compile(r"\bmodels?\b[\s:`'\"\\]*[\w./:-]*[\s`'\"\\]*(?:is|was|has been|have been)\s+(?:now\s+)?(?:deprecated|retired|no longer (?:available|supported))")


def is_model_missing(status: int, body: str) -> bool:
    """這個錯誤是不是「模型不存在／已停用」。只看狀態碼和幾個固定說法，不猜。"""
    low = (body or "").lower()
    if status not in (400, 404, 410) or "model" not in low:
        return False
    if any(s in low for s in ("model_not_found", "model_decommissioned", "decommissioned", "does not exist", "not exist", "not found",
                              "invalid model", "unknown model")):
        return True
    return _MODEL_GONE.search(low) is not None


def summary_model_missing_text(model: str) -> str:
    return f"雲端模型「{model}」已停用或不存在。請到「設定 → 翻譯」改選別的模型或翻譯服務"


def model_missing_text(model: str) -> str:
    return f"翻譯模型「{model}」已停用或不存在。請到「設定 → 翻譯」按「偵測模型」重新選一個"
