"""v3.25「加入專有名詞」線上查譯名（Wikidata＋維基百科）。

使用者在加詞視窗按「🔎 線上查譯名」才會查（按了＝同意送出）；送出去的只有那一個詞，沒有字幕、逐字稿或其他設定。
結果只是候選清單（附來源），使用者點了才填進「譯法」，不會自動填、不會自動存。

資料來源與授權：Wikidata 標籤（CC0）、維基百科條目標題（事實性名稱；zh.wikipedia 的 varianttitles 給台灣用語，
例如 软件 → 軟體）。每次查詢最多 3 個請求（Wikidata 搜尋、Wikidata 標籤、維基百科標題轉換），沒有重試、沒有輪詢。

流量限制（Wikimedia 2026）：沒附聯絡資訊的程式同一個網路位址每分鐘 10 次；共用位址（行動網路、公司出口）常常一開始
就被 429。被拒絕時回報 LookupFailed，視窗顯示「請稍後再試或直接輸入」，加詞照常可用。

log 只記數量與狀態，不記詞本身（U15）。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Dict, List, Optional

import httpx

from . import zh_script
from .config import APP_VERSION

_log = logging.getLogger(__name__)

# 聯絡資訊（專案網址或信箱）要等使用者決定要不要附；附了額度是每分鐘 200 次
USER_AGENT = f"EvoInterpreter/{APP_VERSION} (glossary term lookup)"
TIMEOUT = httpx.Timeout(6.0, connect=3.0)
MAX_TERM_LEN = 60  # 超過就不是「一個詞」：不送（避免把整句字幕送出去）
MAX_RESULTS = 8
SEARCH_LIMIT = 6

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
SRC_WIKIDATA = "Wikidata"
SRC_WIKIPEDIA = "維基百科"

_HAN = re.compile(r"[㐀-鿿]")
_KANA = re.compile(r"[぀-ヿ]")
_HANGUL = re.compile(r"[가-힯]")
_PAREN_TAIL = re.compile(r"\s*[（(]([^（）()]*)[）)]\s*$")

MSG_RATE_LIMITED = "線上資料來源暫時拒絕查詢（這個網路查詢太頻繁），請稍後再試，或直接輸入譯法。"
MSG_OFFLINE = "連不上線上資料來源，請確認網路，或直接輸入譯法。"
MSG_BAD = "線上資料來源回傳的內容看不懂，請直接輸入譯法。"
MSG_NOT_A_TERM = "只能查一個詞（60 個字以內）。"


class LookupFailed(Exception):
    """查不成（不是「查無結果」）。message 是給使用者看的；kind：rate_limited／offline／bad_response／not_a_term。"""

    def __init__(self, kind: str, message: str, retry_after_s: int = 0) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retry_after_s = retry_after_s


@dataclass(frozen=True)
class Candidate:
    text: str  # 填進「譯法」的字
    note: str  # 幫使用者分辨是哪一個（英文名稱、說明）
    source: str  # Wikidata／維基百科
    url: str  # 來源頁面（給使用者自己點開看，程式不會去抓）


def term_script(term: str) -> str:
    """這個詞用什麼語言去搜尋：假名 → ja、韓文 → ko、漢字 → zh，其餘 en。"""
    if _KANA.search(term):
        return "ja"
    if _HANGUL.search(term):
        return "ko"
    if _HAN.search(term):
        return "zh"
    return "en"


def sendable(term: str) -> str:
    """整理成可以送出去的一個詞；不是一個詞（空的、太長、有換行）就丟 LookupFailed。"""
    t = re.sub(r"[ \t]+", " ", (term or "").strip())
    if not t or len(t) > MAX_TERM_LEN or "\n" in t or "\r" in t:
        raise LookupFailed("not_a_term", MSG_NOT_A_TERM)
    return t


def _label_chain(target_lang: str) -> List[str]:
    """目標語言要看哪些語言代碼的標籤（前面的優先）。"""
    low = (target_lang or "").lower()
    if low in ("zh-tw", "zh-hant", "zh-hk"):
        return ["zh-tw", "zh-hant", "zh-hk", "zh-mo", "zh", "zh-cn", "zh-hans"]
    if low.startswith("zh"):
        return ["zh-cn", "zh-hans", "zh", "zh-sg", "zh-hant", "zh-tw"]
    return [low.split("-")[0] or "en"]


def _to_target_script(text: str, target_lang: str) -> str:
    low = (target_lang or "").lower()
    if low in ("zh-tw", "zh-hant", "zh-hk"):
        return zh_script.to_traditional_tw(text)
    if low.startswith("zh"):
        return zh_script.to_simplified(text)
    return text


def _fits(text: str, term: str, target_lang: str) -> bool:
    """這個候選值得列出來嗎：不是空的、不是原詞本身；中文目標要有漢字（Wikidata 常把英文原樣填進 zh 標籤）。"""
    t = (text or "").strip()
    if not t or t.casefold() == term.casefold():
        return False
    low = (target_lang or "").lower()
    if low.startswith("zh"):
        return bool(_HAN.search(t))
    if low.startswith("ja"):
        return bool(_KANA.search(t) or _HAN.search(t))
    if low.startswith("ko"):
        return bool(_HANGUL.search(t))
    return True


def split_paren(text: str) -> tuple:
    """「聯邦總理 (德國)」→（聯邦總理, 德國）；沒有括號 →（原字, ""）。"""
    m = _PAREN_TAIL.search(text or "")
    if not m or not text[: m.start()].strip():
        return (text or "").strip(), ""
    return text[: m.start()].strip(), m.group(1).strip()


def _get(client: httpx.Client, url: str, params: Dict[str, str]) -> dict:
    try:
        r = client.get(url, params=params)
    except httpx.HTTPError as exc:
        raise LookupFailed("offline", MSG_OFFLINE) from exc
    if r.status_code == 429:
        try:
            wait = max(0, int(float(r.headers.get("retry-after") or 0)))
        except ValueError:
            wait = 0
        raise LookupFailed("rate_limited", MSG_RATE_LIMITED, wait)
    if r.status_code >= 500:
        raise LookupFailed("offline", MSG_OFFLINE)
    if r.status_code != 200:
        raise LookupFailed("bad_response", MSG_BAD)
    try:
        data = r.json()
    except ValueError as exc:
        raise LookupFailed("bad_response", MSG_BAD) from exc
    if not isinstance(data, dict):
        raise LookupFailed("bad_response", MSG_BAD)
    return data


def _wiki_lang(target_lang: str) -> str:
    return (target_lang or "en").lower().split("-")[0] or "en"


def _variant_code(target_lang: str) -> str:
    low = (target_lang or "").lower()
    if low in ("zh-tw", "zh-hant"):
        return "zh-tw"
    if low == "zh-hk":
        return "zh-hk"
    return "zh-cn"


def _zh_variant_titles(client: httpx.Client, titles: List[str], target_lang: str) -> Dict[str, str]:
    """zh.wikipedia 條目標題 → 目標地區的寫法（台灣用語）。查不到就回空的（呼叫端自己轉字）。"""
    if not titles:
        return {}
    data = _get(client, "https://zh.wikipedia.org/w/api.php", {
        "action": "query", "titles": "|".join(titles[:SEARCH_LIMIT]), "prop": "info", "inprop": "varianttitles",
        "format": "json", "formatversion": "2"})
    code = _variant_code(target_lang)
    out: Dict[str, str] = {}
    for page in (data.get("query") or {}).get("pages") or []:
        title = page.get("title")
        variant = (page.get("varianttitles") or {}).get(code)
        if title and variant:
            out[title] = variant
    return out


def _wikipedia_fallback(client: httpx.Client, term: str, src: str, target_lang: str) -> List[Candidate]:
    """Wikidata 搜不到時：用來源語言的維基百科條目找目標語言的條目名稱（跟著重新導向；消歧義頁不算）。"""
    dst = _wiki_lang(target_lang)
    if src == dst:
        return []
    data = _get(client, f"https://{src}.wikipedia.org/w/api.php", {
        "action": "query", "titles": term, "redirects": "1", "prop": "langlinks|pageprops", "lllang": dst,
        "ppprop": "disambiguation", "format": "json", "formatversion": "2"})
    out: List[Candidate] = []
    pages = [p for p in (data.get("query") or {}).get("pages") or []
             if not p.get("missing") and "disambiguation" not in (p.get("pageprops") or {})]
    variants: Dict[str, str] = {}
    if dst == "zh":  # 條目名稱換成目標地區的寫法（黄仁勋 → 黃仁勳，逐字轉會變成「勛」）
        try:
            variants = _zh_variant_titles(client, [x.get("title") for p in pages for x in p.get("langlinks") or [] if x.get("title")], target_lang)
        except LookupFailed as exc:
            _log.info("Term lookup: variant titles unavailable (%s)", exc.kind)
    for page in pages:
        for link in page.get("langlinks") or []:
            title = link.get("title") or ""
            name, extra = split_paren(variants.get(title) or _to_target_script(title, target_lang))
            if _fits(name, term, target_lang):
                note = " — ".join(x for x in (page.get("title") or "", extra) if x)
                out.append(Candidate(name, note, SRC_WIKIPEDIA, f"https://{dst}.wikipedia.org/wiki/{title.replace(' ', '_')}"))
    return out


def lookup(term: str, target_lang: str, client: Optional[httpx.Client] = None) -> List[Candidate]:
    """查這個詞在目標語言的常見譯名。回傳候選清單（可能是空的＝查無結果）；查不成丟 LookupFailed。

    只會把 term 本身（以及服務回傳的條目編號、條目標題）送出去。會連網路：在介面上要透過 ui_async.run_off_ui 呼叫。
    """
    term = sendable(term)
    own = client is None
    if own:
        client = httpx.Client(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
    try:
        return _lookup(client, term, target_lang or "zh-TW")
    finally:
        if own:
            client.close()


def _lookup(client: httpx.Client, term: str, target_lang: str) -> List[Candidate]:
    src = term_script(term)
    chain = _label_chain(target_lang)
    dst = _wiki_lang(target_lang)
    found = _get(client, WIKIDATA_API, {
        "action": "wbsearchentities", "search": term, "language": src, "uselang": src, "type": "item",
        "limit": str(SEARCH_LIMIT), "format": "json"})
    ids = [h.get("id") for h in found.get("search") or [] if isinstance(h, dict) and h.get("id")]
    out: List[Candidate] = []
    if ids:
        langs = list(dict.fromkeys(chain + ["en"]))
        data = _get(client, WIKIDATA_API, {
            "action": "wbgetentities", "ids": "|".join(ids), "props": "labels|descriptions|sitelinks",
            "languages": "|".join(langs), "sitefilter": f"{dst}wiki", "format": "json"})
        entities = data.get("entities") or {}
        titles = [((entities.get(i) or {}).get("sitelinks") or {}).get(f"{dst}wiki", {}).get("title") for i in ids]
        variants: Dict[str, str] = {}
        if dst == "zh":
            try:  # 標題轉換查不到不影響已經有的結果
                variants = _zh_variant_titles(client, [t for t in titles if t], target_lang)
            except LookupFailed as exc:
                _log.info("Term lookup: variant titles unavailable (%s)", exc.kind)
        for ent_id, title in zip(ids, titles):
            out.extend(_entity_candidates(entities.get(ent_id) or {}, ent_id, title, variants, term, target_lang, chain, dst))
    else:
        out = _wikipedia_fallback(client, term, src, target_lang)
    seen = set()
    unique = []
    for cand in out:
        if cand.text not in seen:
            seen.add(cand.text)
            unique.append(cand)
    _log.info("Term lookup: %d entities, %d candidates (target %s)", len(ids), len(unique), target_lang)
    return unique[:MAX_RESULTS]


def _entity_candidates(ent: dict, ent_id: str, title: Optional[str], variants: Dict[str, str], term: str,
                       target_lang: str, chain: List[str], dst: str) -> List[Candidate]:
    labels = {k: (v or {}).get("value", "") for k, v in (ent.get("labels") or {}).items()}
    descs = {k: (v or {}).get("value", "") for k, v in (ent.get("descriptions") or {}).items()}
    en_label = labels.get("en", "")
    desc = next((descs[c] for c in chain + ["en"] if descs.get(c)), "")
    desc = _to_target_script(desc, target_lang) if _HAN.search(desc) else desc

    def note(extra: str = "") -> str:
        head = en_label if en_label and en_label.casefold() != term.casefold() else ""
        return " — ".join(x for x in (head, extra, desc) if x)

    out: List[Candidate] = []
    native = _native_codes(target_lang)
    converted = ""  # 標籤只有別的地區的寫法、靠逐字轉換來的（软件 → 軟件）：有維基百科的地區寫法（軟體）就不列
    for code in chain:  # Wikidata 標籤：照目標語言的優先順序取第一個合用的
        name, extra = split_paren(_to_target_script(labels.get(code, ""), target_lang))
        if _fits(name, term, target_lang):
            out.append(Candidate(name, note(extra), SRC_WIKIDATA, f"https://www.wikidata.org/wiki/{ent_id}"))
            if native and code not in native:
                converted = name
            break
    if title:  # 維基百科條目名稱（中文用地區寫法）
        regional = variants.get(title)
        name, extra = split_paren(regional or _to_target_script(title, target_lang))
        if _fits(name, term, target_lang) and all(c.text != name for c in out):
            cand = Candidate(name, note(extra), SRC_WIKIPEDIA, f"https://{dst}.wikipedia.org/wiki/{title.replace(' ', '_')}")
            if regional and converted and converted == split_paren(_to_target_script(title, target_lang))[0]:
                out = [cand]  # 同一個詞的兩種寫法：只留目標地區的
            else:
                out.append(cand)
    return out


def _native_codes(target_lang: str) -> tuple:
    """哪些標籤代碼本來就是目標地區的寫法（其餘的中文標籤是逐字轉換來的）。非中文目標回空的。"""
    low = (target_lang or "").lower()
    if low in ("zh-tw", "zh-hant", "zh-hk"):
        return ("zh-tw", "zh-hant", "zh-hk", "zh-mo")
    if low.startswith("zh"):
        return ("zh-cn", "zh-hans", "zh-sg")
    return ()
