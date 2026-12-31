from __future__ import annotations

import contextlib
import json
import queue
import re
import socket
import threading
import time
from collections import OrderedDict, deque
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

import httpx

from .config import ONLINE_SERVICES, PROVIDER_PRESETS, TARGET_LANGUAGES, AppConfig
from . import bidi, cloud_models, learning
from .diagnostics import get_logger
from .local_mt import STATE_IDLE, STATE_STARTING, HymtUnavailable, PreviewCancelled, arabic_left, cancellable, current_stream, partial_view, streaming
from .offline_nmt import HYMT_LABEL, OfflineNmtManager, OfflinePackMissingError
from .zh_script import has_english_clause, to_simplified, to_traditional_tw

_log = get_logger("tlt.translator")

THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
# v3.14：小型本機模型（llama-3.2-taiwan-3b）會把譯文包在 <translated>…</translated> 裡
TAG_LEAK_RE = re.compile(r"</?(?:source|context|translation|translated|translate|output|text|result|answer|response)\s*>", re.IGNORECASE)
PREFIX_RE = re.compile(r"^(?:翻譯|譯文|繁體中文|簡體中文|Translation|Translated)\s*[:：]\s*", re.IGNORECASE)
CHATTY_PREAMBLE_RE = re.compile(
    r"^(?:好的[，,。]?\s*(?:以下是|我們來|根據).*?[:：\n]|以下是.*?翻譯[:：\n]|(?:翻譯|譯文)(?:後|完成)?的?(?:內容|結果|文字|句子)?(?:如下|是)\s*[:：\n]|Here(?:'s|\s+is)\s+the\s+translation\s*[:：\n])",
    re.DOTALL | re.IGNORECASE,
)
CHATTY_TAIL_RE = re.compile(
    r"(?:\n+(?:希望這|如果(?:有|需要)|如有|歡迎|安安[，,]).*)$",
    re.DOTALL | re.IGNORECASE,
)
# v3.9.0：小型本機模型（例 llama-3.2-taiwan-3b）會在譯文後面自說自話解釋翻譯過程，
# 例「感謝非常多。 這句話的翻譯是根據您提供的…直接翻譯為「繁體中文（台灣）」。 在實際應用中…例如：…」。
# 只收「談論翻譯本身」的說法（都含翻譯／譯／translation 字眼或 LLM 專屬句型），一般句子裡的「例如」「根據」不算。
META_COMMENTARY_RE = re.compile(
    r"這(?:一)?(?:句|段)(?:話|文字|句子|內容)?的?(?:翻譯|譯文|譯法)"
    r"|(?:根據|依據|依照)(?:您|你)(?:所)?提供的.{0,30}?(?:翻譯|譯)"
    r"|直接(?:翻譯|譯)(?:為|成)"
    r"|(?:翻譯|譯)(?:為|成)\s*[「『\"]?\s*(?:繁體|簡體|正體)?中文\s*[（(]"
    r"|在實際(?:應用|使用|情境|場合)中.{0,40}?(?:翻譯|譯)"
    r"|更(?:自然|通順|口語)(?:流暢)?的(?:中文|譯法|翻譯)"
    r"|(?:翻譯|譯文)(?:後|完成)?的?(?:內容|結果|文字|句子)?如下|以下(?:是|為)(?:您的|你的|本句的?|這句話?的)?(?:翻譯|譯文)"
    r"|例如[:：]\s*\n\s*[「『\"]"
    r"|[（(]?\s*(?:註|備註|說明|注意)\s*[:：].{0,40}?(?:翻譯|譯|原文(?![件檔]))"
    r"|here(?:'s|\s+is)\s+(?:the|your|a|my)\s+(?:\w+\s+)?translation"
    r"|the\s+translation\s+(?:is|would\s+be|above)|translated\s+(?:as|into|to)\s+(?:traditional|simplified|chinese|english)"
    r"|\bnote\s*[:：].{0,40}?translat",
    re.IGNORECASE | re.DOTALL,
)
# 原文本身就在講翻譯（例「這句翻譯不對」）時不套用說明文字規則，避免誤刪真正的譯文
_SOURCE_TALKS_TRANSLATION_RE = re.compile(r"translat|interpret|翻譯|翻译|譯|译|訳|번역|통역", re.IGNORECASE)
# 譯文長度上限：max(LLM_MAX_LEN_FLOOR, 原文長度 × LLM_MAX_LEN_RATIO)，超過視為 LLM 輸出異常
LLM_MAX_LEN_FLOOR = 40
LLM_MAX_LEN_RATIO = 6


class NetworkNotAllowed(RuntimeError):
    """v4.0.10（U9）：`LiveTranslator.local_only()` 裡，這台電腦上的翻譯翻不出這句，而使用者沒有同意送到網路。"""


class LlmHttpError(RuntimeError):
    """LLM 伺服器回 HTTP 4xx／5xx（訊息不含語句內容）。"""


class LlmBadReply(LlmHttpError):
    """v3.74（#103）：連得上、但回覆讀不出譯文（不是 JSON、少欄位）。跟回 HTTP 錯誤一樣處理。"""


def _reply_text(resp: httpx.Response) -> str:
    """OpenAI 相容回覆裡的譯文；讀不出來 → LlmBadReply（訊息不含內容）。"""
    try:
        content = resp.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        content = None
    if not isinstance(content, str):
        raise LlmBadReply("翻譯服務回的內容讀不出譯文")
    return content


class LlmOutputRejected(RuntimeError):
    """v3.9.0：LLM 回了東西但不像譯文（夾帶說明、異常冗長）→ 交給既有備援路徑；無備援時用清理後文字。"""

    def __init__(self, message: str, cleaned: str) -> None:
        super().__init__(message)
        self.cleaned = cleaned

TARGET_LANG_MAP: Dict[str, str] = dict(TARGET_LANGUAGES)
# 免費線上翻譯：單次讀取逾時、整條自動備援鏈時限、失敗後暫時略過該服務的秒數
ONLINE_READ_TIMEOUT_S = 5.0
ONLINE_FAST_READ_TIMEOUT_S = 3.0  # v3.36.1 智慧自動而且離線翻得出來：線上不回就早點改用離線（平常 0.2–0.5 秒就回）
ONLINE_CHAIN_DEADLINE_S = 16.0
ONLINE_SKIP_AFTER_FAIL_S = 60
# v3.36.1 智慧自動：線上翻譯這一句失敗（而且離線翻得出來）→ 接下來直接用離線，不再每一句都先等線上逾時；
# 每隔這麼多秒、有句子要翻的時候在背景試一次線上（不拿使用者的句子去等），通了才切回來
ONLINE_DOWN_RETRY_S = 5.0
LOCAL_ONLY_TRIES = 4  # 不准上網時：AI 離線翻譯啟動中或當掉重開，同一句最多試幾次
LOCAL_LLM_NAMES = {"lm_studio": "LM Studio", "ollama": "Ollama"}
# 本機／雲端 LLM：定稿與即時預覽的讀取逾時（原共用 45 秒，LM Studio 卡住時整條翻譯停擺）
LLM_INTERIM_TIMEOUT_S = 6.0
# v3.57：LM Studio／Ollama 翻定稿時也一邊產生一邊顯示（跟 3.33 的 AI 離線翻譯同一套橘字；整句的檢查翻完照舊做）。
# 先量再決定（tools/app_cpu_bench.py cuda:lms:on vs --no-llm-stream，AMI 150 秒，新舊交錯兩輪，門檻「譯文出到八成」中位數快 ≥ 0.3 秒）：
# 模型在 NVIDIA 上（llama-3-taiwan-8b）快 0.25／0.09 秒 → 沒過；模型在 CPU 上（3B）快 0.25／0.37 秒、第一次看到譯文 5.6／5.9 → 3.7／3.5 秒、
# 長句八成 8.1／8.2 → 6.6／6.5 秒 → 過。所以跟 3.33 一樣只在沒有 NVIDIA 的電腦上做（那裡本機 LLM 只能跑在 CPU／內顯）。
# LLM_STREAM_FINALS = False＝3.56 的做法；LLM_STREAM_NO_NVIDIA_ONLY = False＝有 NVIDIA 也做（量測用）。
LLM_STREAM_FINALS = True
LLM_STREAM_NO_NVIDIA_ONLY = True


def llm_stream_on() -> bool:
    """這台電腦的本機 LLM 定稿要不要串流顯示。"""
    if not LLM_STREAM_FINALS:
        return False
    if not LLM_STREAM_NO_NVIDIA_ONLY:
        return True
    try:
        from .offline_nmt import has_nvidia

        return not has_nvidia()
    except Exception:  # noqa: BLE001 看不出來就照 3.56（不串流）
        return False
LLM_SKIP_AFTER_TIMEOUT_S = 60

ONLINE_PROVIDER_KEYS = {"free_builtin", "google_gtx", "google_clients5", "mymemory"}
FREE_PROVIDERS = {"auto_best", "offline_nmt", "lm_studio", "ollama"} | ONLINE_PROVIDER_KEYS


def is_free_translation(cfg: AppConfig) -> bool:
    """v3.14：翻譯引擎是否不按次計費（AI 離線、離線包、本機 LLM、免費線上）。付費雲端 API 預設不做聰明預翻譯。"""
    prov = (cfg.translator_provider or "").strip()
    if prov in FREE_PROVIDERS:
        return True
    base = (cfg.translator_base_url or "").lower()
    return prov == "custom" and any(h in base for h in ("127.0.0.1", "localhost", "[::1]"))


def _guess_source_lang(text: str) -> str:
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh-TW"
    if bidi.looks_arabic(text):
        return "ar"
    return "en"


def _map_lang_for_google(code: str, is_target: bool) -> str:
    c = (code or "").strip()
    if not c or c == "auto":
        return "zh-TW" if is_target else "auto"
    if c == "zh" and not is_target:
        return "zh-CN"
    return c


def _map_lang_for_mymemory(code: str, text_hint: str, is_target: bool) -> str:
    c = (code or "").strip()
    if not c or c == "auto":
        return "zh-TW" if is_target else _guess_source_lang(text_hint)
    if c == "zh":
        return "zh-CN"
    return c


def _strip_meta_commentary(text: str, source: str = "") -> str:
    """v3.9.0：從第一段「談論翻譯本身」的說明句起整段截掉（只截第二句以後；第一句就是說明則原樣回傳，交給安全網）。"""
    if source and _SOURCE_TALKS_TRANSLATION_RE.search(source):
        return text
    m = META_COMMENTARY_RE.search(text)
    if not m:
        return text
    head = text[: m.start()]
    cut = max(head.rfind(c) for c in "。！？!?.\n")
    if cut < 0:
        return text
    kept = head[: cut + 1].strip()
    if source and kept.casefold() == source.strip().casefold():
        return text  # 留下的只是原文回聲（例 "We meet tomorrow. Here's the translation: …"）→ 不當譯文，交給安全網
    return kept or text


_OUT_HAN_RE = re.compile(r"[㐀-鿿]")
_OUT_KANA_RE = re.compile(r"[぀-ヿ]")
_OUT_HANGUL_RE = re.compile(r"[가-힯]")


def wrong_target_language(out: str, source: str, dst_lang: str) -> str:
    """v3.23：譯文不是目標語言 → 回傳原因（不含語句內容）。實測 llama-3.2-taiwan-3b 翻英文／韓文目標常直接回中文、
    日翻中常照抄日文（tools/lang_matrix_bench.py：72 句 28 句錯），過去這些都直接顯示出來。
    英文等目標只容許原文本來就有的中日韓字（人名照抄），而且不超過三成。"""
    dst = (dst_lang or "zh-TW").lower()
    han, kana, hangul = (len(r.findall(out)) for r in (_OUT_HAN_RE, _OUT_KANA_RE, _OUT_HANGUL_RE))
    if dst.startswith(("zh", "ja", "ko")) and not (han + kana + hangul) and len(re.findall(r"[A-Za-z]{2,}", out)) >= 3:
        return "LLM 輸出沒有翻成目標語言（整句英文）"
    if dst.startswith("zh"):
        if kana + hangul >= 2:
            return "LLM 輸出不是中文（夾帶日文假名或韓文）"
    elif dst == "ja":
        if hangul or (han >= 2 and not kana):
            return "LLM 輸出不是日文"
    elif dst == "ko":
        if kana or (han >= 2 and not hangul):
            return "LLM 輸出不是韓文"
    else:
        dense = len(re.sub(r"\s", "", out))
        foreign = [ch for ch in out if (_OUT_HAN_RE.match(ch) or _OUT_KANA_RE.match(ch) or _OUT_HANGUL_RE.match(ch)) and ch not in source]
        if foreign or (dense and (han + kana + hangul) / dense > 0.3):
            return "LLM 輸出夾帶中日韓文字（目標不是中日韓）"
    if dst == "ar":
        if not bidi.arabic_letters(out) and len(re.findall(r"[A-Za-z]{2,}", out)) >= 3:
            return "LLM 輸出沒有翻成目標語言（整句英文）"
    elif arabic_left(out):
        return "LLM 輸出夾帶阿拉伯文（目標不是阿拉伯文）"
    return ""


def _llm_output_implausible(cleaned: str, source: str, dst_lang: str = "", context: Optional[List[str]] = None) -> str:
    """v3.9.0：清理後仍像說明文字或長得不合理 → 回傳原因（不含任何語句內容，可安全寫入 log）；正常回傳空字串。
    v3.23：有給目標語言時也檢查譯文是不是目標語言；譯文夾帶前文（上下文句子原文照抄）也算失敗。"""
    if source.strip() and not cleaned.strip():
        return "LLM 沒有輸出譯文"
    if dst_lang:
        wrong = wrong_target_language(cleaned, source, dst_lang)
        if wrong:
            return wrong
    for prev in context or []:
        if len(prev) >= 8 and prev in cleaned and prev not in source:
            return "LLM 輸出夾帶前文"
    if "<" not in source and re.search(r"</?[A-Za-z][^<>]{0,60}>", cleaned):
        return "LLM 輸出夾帶標籤"
    limit = max(LLM_MAX_LEN_FLOOR, LLM_MAX_LEN_RATIO * len(source.strip()))
    if len(cleaned) > limit:
        return f"LLM 輸出異常冗長（{len(cleaned)} 字，原文 {len(source.strip())} 字）"
    if not _SOURCE_TALKS_TRANSLATION_RE.search(source) and META_COMMENTARY_RE.search(cleaned):
        return "LLM 輸出夾帶翻譯說明文字"
    return ""


def _clean_translation(text: str, source: str = "") -> str:
    cleaned = THINK_BLOCK_RE.sub("", text).strip()
    if "<think>" in cleaned.lower():
        idx = cleaned.lower().find("<think>")
        cleaned = cleaned[:idx].strip()

    cleaned = TAG_LEAK_RE.sub("", cleaned).strip()

    m_trans = re.search(r"(?:^|\n)\s*譯文\s*[:：]\s*(.+?)(?:\n\s*(?:希望|如果|備註|$)|$)", cleaned, re.DOTALL)
    if m_trans:
        cleaned = m_trans.group(1).strip()

    cleaned = CHATTY_PREAMBLE_RE.sub("", cleaned).strip()
    cleaned = CHATTY_TAIL_RE.sub("", cleaned).strip()
    cleaned = PREFIX_RE.sub("", cleaned).strip()
    cleaned = _strip_meta_commentary(cleaned, source)
    if len(cleaned) >= 2 and cleaned[0] == "「" and cleaned[-1] == "」" and cleaned.count("「") == 1:
        cleaned = cleaned[1:-1].strip()

    # 偵測並截斷模型異常重複循環句
    sentences = re.split(r"(?<=[。！？!?\.])\s*", cleaned)
    deduped: List[str] = []
    seen_counts: Dict[str, int] = {}
    for s in sentences:
        st = s.strip()
        if not st:
            continue
        seen_counts[st] = seen_counts.get(st, 0) + 1
        if seen_counts[st] > 2 and len(st) > 6:
            break
        deduped.append(st)
    if deduped:
        cleaned = " ".join(deduped).strip()
    return cleaned


_LOOP_UNIT_RE = re.compile(r"[^\s,，、;；。.!！?？]+")
LOOP_MIN_UNITS = 8  # 譯文至少切成這麼多段才檢查
LOOP_MAX_REPEAT = 5  # 同一段出現超過這麼多次（而且比原文自己的重複還多）＝模型陷入重複迴圈


def numbers_only(text: str) -> bool:
    """v3.19：只有數字與標點（「1, 2, 3, 4.」）→ 不必翻譯，原樣顯示；翻譯模型遇到長串數字會亂掉（「23, 223, 232…」）。"""
    s = text.strip()
    return bool(re.search(r"\d", s)) and re.fullmatch(r"[\d\s,，、.。!！?？:：;；%+\-–—()（）]+", s) is not None


def trim_repetition_loop(out: str, source: str) -> str:
    """v3.19：譯文陷入重複迴圈（同一小段一直重複，原文卻沒有）→ 從多出來的那次開始截掉。

    只看用標點／空白切開的「數字」或「含中日韓字」小段（英文的 the、a 本來就常重複，不算）；
    原文自己重複幾次（「No, no, no, no」→「不、不、不、不」）就放行幾次。
    """
    units = [(m.group(0), m.start()) for m in _LOOP_UNIT_RE.finditer(out)]
    if len(units) < LOOP_MIN_UNITS:
        return out
    src_counts: Dict[str, int] = {}
    for m in _LOOP_UNIT_RE.finditer(source.casefold()):
        src_counts[m.group(0)] = src_counts.get(m.group(0), 0) + 1
    src_rep = max(src_counts.values(), default=0)
    seen: Dict[str, List[int]] = {}
    for u, at in units:
        if not (u.isdigit() or _CJK_RE.search(u)):
            continue
        seen.setdefault(u, []).append(at)
        own = src_counts.get(u.casefold(), 0)
        if len(seen[u]) > max(LOOP_MAX_REPEAT, max(own, src_rep) + 1):
            cut = seen[u][max(own, 1)]  # 原文有幾次就留幾次（至少 1 次），下一次＝迴圈起點
            return out[:cut].rstrip(" ,，、;；")
    return out


def _filter_relevant_glossary(glossary: Dict[str, str], text: str) -> List[Tuple[str, str]]:
    """僅挑選真正出現在本句內容的詞彙條目注入 Prompt，避免小型本機模型受無關工程詞彙干擾而亂翻譯。"""
    relevant: List[Tuple[str, str]] = []
    for k, v in glossary.items():
        ks = k.strip()
        vs = v.strip()
        if not ks or not vs:
            continue
        if re.fullmatch(r"[A-Za-z0-9_.\-]+", ks):
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(ks)}(?![A-Za-z0-9])", text, re.IGNORECASE):
                relevant.append((ks, vs))
        elif ks in text:
            relevant.append((ks, vs))
    return relevant[:10]


_CJK_RE = re.compile(r"[㐀-鿿぀-ヿ가-힯]")
_CJK_TARGETS = ("zh-TW", "zh-CN", "ja", "ko")
_TERM_KANA_RE = re.compile(r"[぀-ヿ]")
_TERM_HANGUL_RE = re.compile(r"[가-힯]")


def term_fits_target(value: str, dst_lang: str) -> bool:
    """v3.23：詞彙表的譯法是不是目標語言的文字。詞彙表是照中文目標寫的（ETA→預計時間（ETA）），
    目標改成英文／日文／韓文時，中文譯法不能塞進譯文（日文目標要有假名、韓文目標要有韓文字才算），改保留原詞。"""
    dst = dst_lang or "zh-TW"
    if dst.startswith("zh") or not _CJK_RE.search(value or ""):
        return True
    if dst == "ja":
        return bool(_TERM_KANA_RE.search(value))
    if dst == "ko":
        return bool(_TERM_HANGUL_RE.search(value))
    return False


def glossary_pairs_for_target(pairs: List[Tuple[str, str]], dst_lang: str) -> List[Tuple[str, str]]:
    """譯法不是目標語言文字的條目改成「原詞 → 原詞」（保留原詞，不夾雜中文）。"""
    return [(k, v if term_fits_target(v, dst_lang) else k) for k, v in pairs]


def protect_terms(text: str, glossary: Dict[str, str], dst_lang: str = "zh-TW") -> Tuple[str, Dict[str, str]]:
    """線上／離線翻譯用：把本句出現的專有名詞換成翻譯引擎不會更動的代號（Zxa、Zxb…），回傳 (新文字, 代號→譯法)。

    代號格式經實測：Google GTX／Clients5、MyMemory 與離線 Argos 包都會原樣保留「Zxa」型代號
    （ZQXA 會被離線包改成 ZQQA、#1 會被吃掉）。
    目標語言不是中日韓時，中文譯法（例如「EVT（工程驗證測試）」）會改為保留原詞，避免英文譯文夾雜中文。
    """
    mapping: Dict[str, str] = {}
    out = text
    for i, (k, v) in enumerate(_filter_relevant_glossary(glossary, text)):
        if i >= 26:
            break
        if not term_fits_target(v, dst_lang):
            v = k
        tok = f"Zx{chr(97 + i)}"
        if re.fullmatch(r"[A-Za-z0-9_.\-]+", k):
            pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(k)}(?![A-Za-z0-9])", re.IGNORECASE)
        else:
            pat = re.compile(re.escape(k))
        out, n = pat.subn(tok, out)
        if n:
            mapping[tok] = v
    return out, mapping


def restore_terms(text: str, mapping: Dict[str, str]) -> Tuple[str, bool]:
    """把代號換回譯法（容忍翻譯引擎在代號中插入空白或改大小寫）；回傳 (文字, 是否全部找回)。"""
    all_found = True
    for tok, val in mapping.items():
        pat = re.compile(r"(?<![A-Za-z])" + r"\s*".join(tok) + r"(?![A-Za-z])", re.IGNORECASE)
        text, n = pat.subn(lambda _m, v=val: v, text)
        if n == 0:
            all_found = False
    return text, all_found


# v3.12：Hy-MT3（AI 離線翻譯）的詞彙表做法。盲評（tools/mt_prompt_bench.py，16 句術語句 × 3 個 seed）：
# 譯法以原詞開頭的名詞（RMA（退換貨授權）、FAE（…）、PCB）照舊用 Zxa 代號最穩；
# 譯法是中文詞的（ETA→預計時間（ETA）、TBD→待定（TBD）、ASAP→盡快）若也換成代號，模型不知道它是什麼詞，
# 常排錯語序（「請寄送 RMA 報告 盡快」）。改成不遮、讓模型照文法翻，再用程式補註解：18 勝 0 負。
# 改用官方「參考翻譯」提示（不用代號）則 3 勝 9 負（把「FAE」寫成「FEA」、把「failed」翻成「通過了」），不要改回去。
# 譯文最後沒出現詞彙表寫法（模型換了別的說法）→ 該句退回舊做法（全部代號），詞彙表一定照用。
def split_glossary_for_llm(glossary: Dict[str, str]) -> Tuple[Dict[str, str], List[Tuple[str, str]]]:
    """分成 (要用代號保護的名詞, 交給模型照文法翻、事後補註解的詞)。

    「詞」只限英文原詞＋中文譯法、且譯法不是原詞開頭（ASAP→盡快、ETA→預計時間（ETA））；
    中文原詞（人名「王小明」→「Wang Xiaoming」）、譯法照抄原詞的（Teams、RMA（…））都算名詞，照舊用代號。
    """
    nouns: Dict[str, str] = {}
    words: List[Tuple[str, str]] = []
    for k, v in glossary.items():
        ks, vs = k.strip(), v.strip()
        if not ks or not vs:
            continue
        if re.fullmatch(r"[A-Za-z0-9_.\-]+", ks) and _CJK_RE.search(vs) and not vs.lower().startswith(ks.lower()):
            words.append((ks, vs))
        else:
            nouns[ks] = vs
    return nouns, words


_TERM_NOTE_RE = re.compile(r"(.+?)（(.+)）")


def annotate_terms(text: str, pairs: List[Tuple[str, str]], dst_lang: str) -> str:
    """譯文缺詞彙表寫法時補上：「RMA」→「RMA（退換貨授權）」、「預計時間」或「ETA」→「預計時間（ETA）」。

    只處理中日韓目標；譯法沒有括號註解（例「盡快」）就不動；同一個詞只補第一次出現。
    """
    if dst_lang not in _CJK_TARGETS:
        return text
    for k, v in pairs:
        if v in text or v == k or not term_fits_target(v, dst_lang):
            continue
        m = _TERM_NOTE_RE.fullmatch(v)
        if not m:
            continue
        head, inner = m.group(1), m.group(2)
        word = re.compile(rf"(?<![A-Za-z0-9]){re.escape(k)}(?![A-Za-z0-9（(])", re.IGNORECASE)
        if head.lower() == k.lower():
            text = word.sub(lambda _m, val=v: val, text, count=1)
        elif inner.lower() == k.lower():
            if head in text:
                text = text.replace(head, v, 1)
            else:
                text = word.sub(lambda _m, val=v: val, text, count=1)
    return text


_CJK_GAP_RE = re.compile(r"(?<=[㐀-鿿぀-ヿ（）])[ \t]+(?=[㐀-鿿぀-ヿ（])")


def tidy_cjk_spaces(text: str, dst_lang: str) -> str:
    """代號換回後常留下「RMA（退換貨授權） 報告」「仍是 待定」：只清掉中日文字（含全形括號）之間的空白，英文與中文之間的空白保留。"""
    if dst_lang not in ("zh-TW", "zh-CN", "ja"):
        return text
    return _CJK_GAP_RE.sub("", text)


def with_terms_hymt(text: str, glossary: Dict[str, str], dst_lang: str, run) -> str:
    """Hy-MT3 用的詞彙表流程：名詞用代號保護、其餘交給模型照文法翻；弄丟代號就原句重翻、事後補註解。

    非中日韓目標、或這句沒有「詞」→ 與其他引擎相同（全部代號，`with_terms_placeholders`）。
    """
    nouns, words = split_glossary_for_llm(glossary)
    rel_words = [kv for kv in _filter_relevant_glossary(dict(words), text) if term_fits_target(kv[1], dst_lang)]
    if not rel_words:
        return with_terms_placeholders(text, glossary, dst_lang, run)
    prot, mapping = protect_terms(text, nouns, dst_lang)
    if mapping:
        out, ok = restore_terms(run(prot) or "", mapping)
        if not ok:
            _log.info("Glossary placeholder lost by Hy-MT3; retranslating without protection")
            out = annotate_terms(run(text) or "", _filter_relevant_glossary(nouns, text), dst_lang)
    else:
        out = run(text) or ""
    out = annotate_terms(out, rel_words, dst_lang)
    if any(v not in out for _k, v in rel_words):
        _log.info("Hy-MT3 used other wording for a glossary term; retranslating with placeholders")
        return with_terms_placeholders(text, glossary, dst_lang, run)
    return tidy_cjk_spaces(out, dst_lang)


def with_terms_placeholders(text: str, glossary: Dict[str, str], dst_lang: str, run) -> str:
    """所有引擎通用：詞彙表全部換成 Zxa 代號再翻；引擎弄丟代號就原句重翻（不漏內容）。"""
    prot, mapping = protect_terms(text, glossary, dst_lang)
    if not mapping:
        return run(text)
    restored, ok = restore_terms(run(prot) or "", mapping)
    if ok:
        return tidy_cjk_spaces(restored, dst_lang)
    _log.info("Glossary placeholder lost by engine; retranslating without protection")
    # 原句重翻時引擎通常照抄英文縮寫 → 一樣補上詞彙表註解（v3.12；只有中日韓目標）
    return tidy_cjk_spaces(annotate_terms(run(text) or "", _filter_relevant_glossary(glossary, text), dst_lang), dst_lang)


# 智慧自動偵測的本機 LLM 位址（測試可改成關閉的連接埠）
LMSTUDIO_AUTO_URL = "http://127.0.0.1:1234/v1"
OLLAMA_AUTO_URL = "http://127.0.0.1:11434/v1"
LOCAL_PORT_CHECK_S = 0.3
# v3.9.0：本機 LLM 確認可連後，這段時間內不再每句先試連（改由送出請求時的短連線逾時快速發現它關了）
LOCAL_UP_CACHE_S = 10.0
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
# v3.31：剛翻過的同一段直接沿用（見 LiveTranslator._memo）。v3.43：整場都留著（品質清查：同一句、同一個 seed 再翻一次，
# 80 句有 28 句翻得不一樣；使用者的逐字稿裡重複出現的句子 520 句有 199 句前後譯法不同）→ 同一場會議裡同一句原文永遠同一個譯法。
# 開始新的一場、改設定（引擎、語言、詞彙表…）就清掉；上限夠一場很長的會議（一句幾百字元，4000 句不到 2 MB）。
MEMO_TTL_S = 12 * 3600.0
MEMO_MAX = 4000
MEMO_HYMT = "hymt"
# 同一段原文正好有另一條執行緒在翻（預翻譯還沒回來、定稿就到了）：最多等這麼久再自己送。比預翻譯的逾時（4 秒）長一點。
MEMO_WAIT_S = 5.0


def glossary_fingerprint(glossary: Optional[Dict[str, str]]) -> int:
    """詞彙表的指紋：內容有變（就算是原地改同一個 dict）指紋就不同，之前記住的譯文不會被沿用。"""
    try:
        return hash(frozenset((str(k), str(v)) for k, v in (glossary or {}).items()))
    except Exception:
        return -1


def _is_loopback_url(base_url: str) -> bool:
    try:
        return (urlsplit(base_url).hostname or "").lower() in _LOOPBACK_HOSTS
    except ValueError:
        return False


def local_llm_base_url(cfg) -> str:
    """LM Studio／Ollama 實際要連的位址（和 LiveTranslator 解析的規則一樣）。"""
    prov = getattr(cfg, "translator_provider", "")
    base_url = (getattr(cfg, "translator_base_url", "") or "").strip()
    if prov == "ollama" and (not base_url or "127.0.0.1:1234" in base_url or "localhost:1234" in base_url):
        base_url = PROVIDER_PRESETS["ollama"]["base_url"]
    elif prov == "lm_studio" and (not base_url or "127.0.0.1:11434" in base_url or "localhost:11434" in base_url):
        base_url = PROVIDER_PRESETS["lm_studio"]["base_url"]
    return base_url


def local_llm_down(cfg) -> str:
    """v3.47：使用者選了 LM Studio／Ollama 而本機服務沒開 → 程式名稱；開著（或不是本機位址、不是這兩種）→ ""。
    只連一次埠（毫秒級），不送任何文字。"""
    prov = getattr(cfg, "translator_provider", "")
    if prov not in LOCAL_LLM_NAMES:
        return ""
    url = local_llm_base_url(cfg)
    try:
        return "" if reachable_local_url(url) else LOCAL_LLM_NAMES[prov]
    except Exception:  # noqa: BLE001
        return ""


def reachable_local_url(base_url: str, timeout: float = LOCAL_PORT_CHECK_S) -> Optional[str]:
    """本機位址：回傳實際連得上的 URL；連不上回傳 None。非本機位址原樣回傳（不預先檢查）。

    v3.9.0：localhost 先試 127.0.0.1、再試 ::1，並把主機換成實際連上的位址。原本直接連 "localhost" 時
    Windows 先試 ::1，只開 IPv4 的 LM Studio／Ollama 每次都要先等 ::1 逾時（每句白等 0.3 秒，httpx 自己連更久）。
    """
    parts = urlsplit(base_url)
    host = (parts.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return base_url
    port = parts.port or (443 if parts.scheme == "https" else 80)
    ips = ("127.0.0.1", "::1") if host == "localhost" else (host,)
    for ip in ips:
        try:
            # 兩個位址平分逾時，服務關閉時總等待仍是 timeout（本機正常時毫秒內就連上）
            with socket.create_connection((ip, port), timeout=timeout / len(ips)):
                pass
        except OSError:
            continue
        if host != "localhost":
            return base_url
        netloc = re.sub("localhost", "[::1]" if ":" in ip else ip, parts.netloc, count=1, flags=re.IGNORECASE)
        return urlunsplit(parts._replace(netloc=netloc))
    return None


def local_endpoint_down(base_url: str, timeout: float = LOCAL_PORT_CHECK_S) -> bool:
    """本機（127.0.0.1／localhost）服務的連接埠沒開 → True。

    v3.9.0：Windows 連到本機沒開的連接埠要約 2 秒才回報拒絕（會重試 SYN），智慧自動每 15 秒重新偵測
    LM Studio＋Ollama 時，沒裝本機模型的電腦每 15 秒就有一句字幕卡 6 秒；指定 LM Studio 但它關著時每句卡 2 秒。
    本機服務正常時 accept 在毫秒內完成，所以先用短逾時檢查。非本機位址一律回傳 False（不預先檢查）。
    """
    try:
        return reachable_local_url(base_url, timeout) is None
    except ValueError:
        return True


def fetch_available_models(provider: str, base_url: str, api_key: str = "") -> tuple[List[str], Optional[str]]:
    if provider in ONLINE_PROVIDER_KEYS:
        return ["free"], "free"

    base = base_url.rstrip("/")
    if not base:
        return [], None
    try:
        reach = reachable_local_url(base)
    except ValueError:
        reach = None
    if reach is None:
        return [], None
    base = reach  # v3.9.0：localhost 換成實際連上的 127.0.0.1／::1，避免 httpx 先等 ::1

    headers: Dict[str, str] = {}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    loaded_model: Optional[str] = None
    models: List[str] = []

    with httpx.Client(timeout=2.5) as client:
        if provider in ("lm_studio", "auto_best") or "127.0.0.1:1234" in base or "localhost:1234" in base:
            root = base[:-3] if base.endswith("/v1") else base
            try:
                resp0 = client.get(f"{root}/api/v0/models", headers=headers)
                if resp0.status_code == 200:
                    data0 = resp0.json().get("data", [])
                    for item in data0:
                        mid = item.get("id")
                        if not mid:
                            continue
                        if item.get("type") == "embeddings" or "embed" in mid.lower():
                            continue
                        models.append(mid)
                        if item.get("state") == "loaded" and loaded_model is None:
                            loaded_model = mid
                    if models:
                        return models, loaded_model
            except Exception:
                pass

        try:
            resp = client.get(f"{base}/models", headers=headers)
            if resp.status_code == 200:
                for item in resp.json().get("data", []):
                    mid = item.get("id")
                    if not mid or "embed" in mid.lower():
                        continue
                    models.append(mid)
        except Exception:
            pass

    return models, loaded_model


def _pick_fast_local_model(models: List[str], loaded: Optional[str]) -> Optional[str]:
    if loaded:
        return loaded
    preferred_order = [
        "llama-3.2-taiwan-3b",
        "gemma-4-e2b",
        "llama-3-taiwan",
        "taiwan",
        "gemma-4-12b",
        "qwen",
    ]
    for pref in preferred_order:
        for m in models:
            ml = m.lower()
            if pref in ml and "reasoning" not in ml and "abliterated" not in ml:
                return m
    return models[0] if models else None


def _match_requested_model(requested: str, available: List[str]) -> Optional[str]:
    req_low = requested.strip().lower()
    if not req_low:
        return None
    for m in available:
        if m.lower() == req_low:
            return m
    return None


_KANA_HANGUL_RE = re.compile(r"[぀-ヿ가-힯ᄀ-ᇿ]")
_HAN_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿\U00020000-\U0003134f]")
_NON_ZH_UNIT_RE = re.compile(r"[A-Za-zÀ-ɏ]+|[぀-ヿ가-힯]")
CHINESE_MIN_RATIO = 0.3


def looks_chinese(text: str) -> bool:
    """v3.9.0：文字實際是中文嗎？漢字 ÷（漢字＋拉丁字母單字＋假名／韓文字）≥ 0.3。
    以「單字」計英文，所以「這個 project 的 deadline 是 Friday」這種中英夾雜仍算中文；
    Whisper 把英文句誤標成 zh（例 "Let's take a selfie"）則不算。"""
    han = len(_HAN_RE.findall(text or ""))
    other = len(_NON_ZH_UNIT_RE.findall(text or ""))
    if not han:
        # 只有數字／標點（例「3, 2, 1」「2025」）：沒有外文字可翻，照舊原樣顯示，不送翻譯引擎
        return not other
    return han / (han + other) >= CHINESE_MIN_RATIO


def is_same_chinese(source_language: str, detected_lang: str, target_language: str, text: Optional[str] = None) -> bool:
    """講者說中文且目標為繁體中文時不需翻譯（字幕卡只顯示原文一行）。
    目標為簡中時仍交給翻譯引擎做繁轉簡（離線包 zh→zh 視為同語種直接回傳，不會繞英文）。
    v3.9.0：有傳 text 時，文字本身也必須是中文（自動偵測下 Whisper 偶爾把英文標成 zh）。"""
    if (target_language or "zh-TW") != "zh-TW":
        return False
    src = (source_language or "auto").lower()
    det = (detected_lang or "").lower()
    if src == "auto":
        src = det

    def _zh(code: str) -> bool:
        return code == "zh" or code.startswith("zh-") or code.startswith("zh_")

    if not _zh(src):
        # v3.20.1：來源設成英文等，但實際講中文（來源 EN、講中文 → 原文簡體、譯文重翻一次）。
        # 日文／韓文來源不套用（只有漢字的日文句子會被當成中文）。
        if src in ("ja", "ko") or not _zh(det) or text is None or not _HAN_RE.search(text):
            return False
    # v3.24：裡面有一整句英文（中英混雜的辨識結果）→ 要翻譯，不能當成中文原樣顯示（英文句沒翻）
    return text is None or (looks_chinese(text) and not has_english_clause(text))


_KANA_RE = re.compile(r"[぀-ヿ]")


def script_language(text: str) -> str:
    """v3.20.1：從文字本身看得出來的語言（只有中日韓靠字形看得準）：有假名＝ja、有韓文字＝ko、中文為主＝zh，其餘回 ""。
    來源設成英文時 Whisper 回報的語言就是 en（被指定），實際聽到中文／日文要靠這個認。"""
    if not text:
        return ""
    if _KANA_HANGUL_RE.search(text):
        kana = len(_KANA_RE.findall(text))
        hangul = len(_KANA_HANGUL_RE.findall(text)) - kana
        return "ja" if kana >= hangul else "ko"
    return "zh" if looks_chinese(text) else ""


def chinese_original_for(text: str, target_language: str, source_language: str = "auto") -> str:
    """v3.20.1：中文原文照目標語言的字體顯示：目標繁中 → 繁體（台灣用字），目標簡中 → 簡體，其他目標不動。"""
    tgt = target_language or "zh-TW"
    if tgt == "zh-CN":
        if (source_language or "auto").lower() in ("ja", "ko") or script_language(text) != "zh":
            return text
        return to_simplified(text)
    return chinese_original_tw(text, tgt, source_language)


def chinese_original_tw(text: str, target_language: str, source_language: str = "auto") -> str:
    """v3.20.1：目標是繁體中文時，中文原文（Whisper 常吐簡體）一律轉繁體再顯示／存檔。
    日文／韓文來源不轉（日文漢字會被改掉）；有假名或韓文字的句子不轉。"""
    if (target_language or "zh-TW") != "zh-TW" or (source_language or "auto").lower() in ("ja", "ko"):
        return text
    if not text or not _HAN_RE.search(text) or _KANA_HANGUL_RE.search(text) or not looks_chinese(text):
        return text
    return to_traditional_tw(text)


class LiveTranslator:
    """多引擎即時翻譯器：支援離線語言包 NMT、免費線上翻譯、LM Studio/Ollama 本機與雲端 API 無縫切換及即時中斷。"""

    _closing = False  # 程式要關了（close()）；放在類別上：測試的假翻譯器不跑 __init__

    def __init__(self, cfg: AppConfig, offline_mgr: Optional[OfflineNmtManager] = None) -> None:
        self._cfg = cfg
        self._lock = threading.Lock()
        self._abort_flag = threading.Event()
        self._offline_mgr = offline_mgr or OfflineNmtManager()
        self._client = self._new_http_client()
        # 免費線上翻譯專用連線：短逾時，避免單一服務卡住時整條定稿翻譯停擺（原共用 45 秒逾時）
        self._online_client = self._new_online_client()
        self._online_skip_until: dict[str, float] = {}
        self._llm_skip_until = 0.0  # 智慧自動：本機 LLM 逾時後暫時略過，改走線上／離線
        # v3.26：智慧自動自己挑的本機模型，定稿逾時一次 → 這一場（到下次按開始／改翻譯設定）不再用，不是每 60 秒再等一次逾時
        # （實際紀錄：一場裡同一個模型逾時 31 次，每次 12 秒）。使用者自己指定的模型不排除，維持 60 秒後再試。
        self._llm_off_model = ""  # 這一場已停用的本機模型名稱（空 = 沒有）
        self._notices: List[str] = []  # 要顯示在狀態列的說明（pipeline 翻完一句後用 take_notices() 取走）
        # v3.9.0：本機 LLM base_url → (確認可連的有效期限, 實際連上的 URL)，避免每句先試連一次
        self._plain_llm: set = set()  # v4.0.3：(網址, 模型)，不收選用參數的雲端模型
        self._local_up: dict[str, tuple[float, str]] = {}
        self._resolved_endpoint: Optional[tuple[str, str, str, str]] = None
        self._last_probe_ts = 0.0
        self._last_online_label = "Google 翻譯 (GTX)"
        self._last_offline_label = "離線 NMT"
        self._hymt_active = False  # v3.10：上一句是否由 AI 離線翻譯完成（狀態列標籤用）
        self._context: deque[Tuple[str, str]] = deque(maxlen=max(0, cfg.context_window))
        # v3.31：剛翻過的同一段不再翻一次（預翻譯過的子句定稿時原文常常一模一樣；實測 42 次定稿有 17 次）。
        # 只記不看上下文的引擎（AI 離線翻譯、免費線上）的結果；本機 LLM／雲端 API 定稿會帶上下文，不沿用。
        self._memo: "OrderedDict[tuple, Tuple[float, str]]" = OrderedDict()
        self._memo_inflight: Dict[tuple, threading.Event] = {}
        self.memo_hits = 0
        # v3.32：正在翻的那一次預翻譯（原文, 取消用的事件）；取消成功的次數
        self._preview_call: Optional[Tuple[str, threading.Event]] = None
        self._tls = threading.local()
        self._online_down_until = 0.0  # v3.36.1 智慧自動：線上翻譯判定連不上，這個時間之前直接走離線（0 = 正常）
        self._online_probing = False
        self.online_skipped = 0  # 因為「線上暫時連不上」直接走離線的句數（測試／診斷用）
        self.preview_cancels = 0  # 沿用了幾次（量測與測試用）
        self.stream_sentences = 0  # v3.33：有幾句定稿是一邊翻一邊顯示的（量測與測試用）

    def _memo_key(self, cfg: AppConfig, engine: str, text: str, src: str, dst: str) -> tuple:
        return (engine, src, dst, glossary_fingerprint(cfg.glossary), text)

    def _memo_get(self, key: tuple, now: Optional[float] = None) -> str:
        now = time.monotonic() if now is None else now
        with self._lock:
            hit = self._memo.get(key)
            if hit is None:
                return ""
            if now - hit[0] > MEMO_TTL_S:
                self._memo.pop(key, None)
                return ""
            self.memo_hits += 1
            return hit[1]

    def _memo_put(self, key: tuple, zh: str, now: Optional[float] = None) -> None:
        if not zh or self._aborted():
            return
        now = time.monotonic() if now is None else now
        with self._lock:
            self._memo.pop(key, None)
            self._memo[key] = (now, zh)
            while len(self._memo) > MEMO_MAX:
                self._memo.popitem(last=False)

    def _memo_run(self, key: tuple, fn, keep=None) -> Tuple[str, bool]:
        """翻一段不看上下文的原文：剛翻過就沿用；另一條執行緒正在翻同一段就等它（不重複送）；否則呼叫 fn()。
        回傳 (譯文, 是不是沿用的)。keep(譯文) 回 False 的結果不記（例：其實是離線語言包翻的）。fn 的例外照常往外丟。"""
        zh = self._memo_get(key)
        if zh:
            return zh, True
        with self._lock:
            ev = self._memo_inflight.get(key)
            owner = ev is None
            if owner:
                ev = self._memo_inflight[key] = threading.Event()
        if not owner:
            deadline = time.monotonic() + MEMO_WAIT_S
            while not ev.wait(0.05):
                if self._aborted() or time.monotonic() >= deadline:
                    break
            zh = self._memo_get(key)
            if zh or self._aborted():
                return zh, bool(zh)
            return fn(), False  # 那一次失敗了或太久：自己送（跟以前一樣）
        try:
            zh = fn()
            if keep is None or keep(zh):
                self._memo_put(key, zh)
            return zh, False
        finally:
            with self._lock:
                self._memo_inflight.pop(key, None)
            ev.set()

    @staticmethod
    def _new_http_client() -> httpx.Client:
        return httpx.Client(
            timeout=httpx.Timeout(45.0, connect=3.0),
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36"},
        )

    @staticmethod
    def _new_online_client() -> httpx.Client:
        return httpx.Client(
            timeout=httpx.Timeout(ONLINE_READ_TIMEOUT_S, connect=3.0, pool=3.0),
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36"},
        )

    @property
    def offline_manager(self) -> OfflineNmtManager:
        return self._offline_mgr

    def new_session(self) -> None:
        """v3.26：開始新的一場監聽 → 這一場停用的本機 LLM 重新算（再給它一次機會）。"""
        with self._lock:
            if self._llm_off_model:
                self._llm_off_model = ""
                self._llm_skip_until = 0.0
                self._resolved_endpoint = None
            self._notices.clear()
            self._memo.clear()
            self._online_down_until = 0.0

    def take_notices(self) -> List[str]:
        with self._lock:
            out, self._notices = self._notices, []
        return out

    @property
    def llm_off_model(self) -> str:
        return self._llm_off_model

    def update_config(self, cfg: AppConfig) -> None:
        with self._lock:
            old = self._cfg
            if any(getattr(old, k, None) != getattr(cfg, k, None)
                   for k in ("translator_provider", "translator_model", "translator_base_url", "llm_timeout_s")):
                self._llm_off_model = ""  # 使用者改了翻譯設定 = 新的決定，照新的設定再試
                self._llm_skip_until = 0.0
            self._cfg = cfg
            self._resolved_endpoint = None
            self._last_probe_ts = 0.0
            new_ctx: deque[Tuple[str, str]] = deque(maxlen=max(0, cfg.context_window))
            for pair in list(self._context)[-max(0, cfg.context_window) :]:
                new_ctx.append(pair)
            self._context = new_ctx
            self._memo.clear()  # 設定改了（引擎、語言、詞彙表…）= 之前的譯文不一定還適用

    def cfg_target_language(self) -> str:
        return self._cfg.target_language or "zh-TW"

    def reset_context(self) -> None:
        with self._lock:
            self._context.clear()
            self._memo.clear()

    def abort_inflight(self) -> None:
        """強制中斷目前進行中的翻譯請求（立即關閉連線以解除阻塞）。"""
        self._abort_flag.set()
        with self._lock:
            old = self._client
            self._client = self._new_http_client()
            old_online = self._online_client
            self._online_client = self._new_online_client()
        for c in (old, old_online):
            try:
                c.close()
            except Exception:
                pass

    def _aborted(self) -> bool:
        """這條執行緒的翻譯是不是被「強制中斷」了（或程式要關了）。"""
        return self._closing or (self._abort_flag.is_set() and not getattr(self._tls, "independent", False))

    @contextlib.contextmanager
    def independent(self):
        """v4.0.10：這條執行緒翻的不是這場監聽的句子（簡報中英對照、影片字幕、框選翻譯、快速回話）→「強制中斷」不影響它。
        中斷的旗標到下次按開始才清（還沒收完的即時句子要靠它丟掉），以前停止之後做的文件因此整份空白。"""
        prev = getattr(self._tls, "independent", False)
        self._tls.independent = True
        try:
            yield
        finally:
            self._tls.independent = prev

    def reset_abort(self) -> None:
        self._abort_flag.clear()

    def close(self) -> None:
        self._closing = True
        self._abort_flag.set()
        for c in (self._client, self._online_client):
            try:
                c.close()
            except Exception:
                pass

    def current_backend_label(self) -> str:
        label = self._backend_label()
        if self._llm_off_model and self._cfg.translator_provider == "auto_best":
            return f"{label}（本機 LLM 太慢，這場先不用）"
        return label

    def _backend_label(self) -> str:
        try:
            dst = self._cfg.target_language or "zh-TW"
            if self._cfg.translator_provider == "auto_best" and self._offline_mgr.hymt.ready() and (
                self._hymt_active or self._offline_mgr.hymt_usable(dst)
            ):
                return HYMT_LABEL  # v3.13：就緒就顯示（過去要等第一句翻完，啟動時誤寫成 LM Studio）
            mode, base, _, model = self._resolve_endpoint(self._cfg)
            if mode == "offline":
                src = self._cfg.source_language
                dst = self._cfg.target_language or "zh-TW"
                return self._offline_mgr.describe_route(src, dst)
            if mode == "online":
                if model == "auto_online":
                    return f"線上自動({self._last_online_label})"
                return {
                    "google_gtx": "線上 Google (GTX)",
                    "google_clients5": "線上 Google (Clients5)",
                    "mymemory": "線上 MyMemory",
                }.get(model, ONLINE_SERVICES.get(model, model))
            if "127.0.0.1:1234" in base or "localhost:1234" in base:
                return f"LM Studio: {model}"
            if "127.0.0.1:11434" in base or "localhost:11434" in base:
                return f"Ollama: {model}"
            return model
        except Exception:
            return self._cfg.translator_provider

    def _selected_online_service(self, cfg: AppConfig) -> str:
        if cfg.translator_provider in ("google_gtx", "google_clients5", "mymemory"):
            return cfg.translator_provider
        svc = (cfg.online_service or "auto_online").strip()
        return svc if svc in ONLINE_SERVICES else "auto_online"

    def _resolve_endpoint(self, cfg: AppConfig) -> tuple[str, str, str, str]:
        now = time.monotonic()
        if self._resolved_endpoint is not None and (now - self._last_probe_ts < 15.0):
            return self._resolved_endpoint

        prov = cfg.translator_provider
        requested = (cfg.translator_model or "").strip()
        explicit_model = requested if (requested and requested.lower() not in ("auto", "free")) else None

        if prov == "offline_nmt":
            res = ("offline", "", "", "offline")
            self._resolved_endpoint = res
            self._last_probe_ts = now
            return res

        if prov in ONLINE_PROVIDER_KEYS:
            svc = self._selected_online_service(cfg)
            res = ("online", svc, "", svc)
            self._resolved_endpoint = res
            self._last_probe_ts = now
            return res

        if prov == "auto_best":
            llm_ok = now >= self._llm_skip_until and not self._llm_off_model
            lms_url = LMSTUDIO_AUTO_URL
            models, loaded = fetch_available_models("lm_studio", lms_url, "") if llm_ok else ([], None)
            if models:
                if explicit_model:
                    matched = _match_requested_model(explicit_model, models)
                    picked = matched or explicit_model
                else:
                    picked = _pick_fast_local_model(models, loaded)
                if picked:
                    res = ("openai_compat", lms_url, "", picked)
                    self._resolved_endpoint = res
                    self._last_probe_ts = now
                    return res

            ollama_url = OLLAMA_AUTO_URL
            o_models, _ = fetch_available_models("ollama", ollama_url, "") if llm_ok else ([], None)
            if o_models:
                if explicit_model:
                    picked_o = _match_requested_model(explicit_model, o_models) or explicit_model
                else:
                    picked_o = o_models[0]
                res = ("openai_compat", ollama_url, "", picked_o)
                self._resolved_endpoint = res
                self._last_probe_ts = now
                return res

            if cfg.translator_api_key.strip() and cfg.translator_base_url.strip():
                base = cfg.translator_base_url.strip()
                # v4.0.3：上面剛試過 LM Studio／Ollama 都沒有；本機的其他位址沒開也直接跳過（以前每句先試連、預覽全部失敗）
                usable = not _is_loopback_url(base) or (
                    base.rstrip("/") not in (lms_url.rstrip("/"), ollama_url.rstrip("/")) and reachable_local_url(base) is not None)
                model = (explicit_model or cloud_models.default_model_for(base)) if usable else ""
                if usable and not model:
                    model = next(iter(fetch_available_models("custom", base, cfg.translator_api_key)[0]), "")
                if model:
                    res = ("openai_compat", base, cfg.translator_api_key.strip(), model)
                    self._resolved_endpoint = res
                    self._last_probe_ts = now
                    return res

            svc = self._selected_online_service(cfg)
            res = ("online", svc, "", svc)
            self._resolved_endpoint = res
            self._last_probe_ts = now
            return res

        base_url = (cfg.translator_base_url or "").strip()
        if prov == "ollama" and (not base_url or "127.0.0.1:1234" in base_url or "localhost:1234" in base_url):
            base_url = PROVIDER_PRESETS["ollama"]["base_url"]
        elif prov == "lm_studio" and (not base_url or "127.0.0.1:11434" in base_url or "localhost:11434" in base_url):
            base_url = PROVIDER_PRESETS["lm_studio"]["base_url"]

        use_model = explicit_model
        if not use_model:
            models, loaded = fetch_available_models(prov, base_url, cfg.translator_api_key)
            use_model = _pick_fast_local_model(models, loaded)
            if not use_model:
                if prov in LOCAL_LLM_NAMES and not models:
                    try:
                        up = reachable_local_url(base_url) is not None
                    except ValueError:
                        up = True
                    if not up:
                        # v3.36.1（U33）：程式沒開跟「找不到模型」是兩回事，說清楚是哪一個，而且不會自己換來源
                        raise RuntimeError(f"{LOCAL_LLM_NAMES[prov]} 連不上或不能用。這個模式不會自動改用別的翻譯；要自動切換請改選「智慧自動」")
                raise RuntimeError("找不到可用的翻譯模型，請確認模型名稱或切換至「智慧自動」模式。")

        res = ("openai_compat", base_url, cfg.translator_api_key.strip(), use_model)
        self._resolved_endpoint = res
        self._last_probe_ts = now
        return res

    def _build_messages(
        self,
        text: str,
        detected_lang: str,
        cfg: AppConfig,
        context_snapshot: List[Tuple[str, str]],
        is_interim: bool,
    ) -> List[Dict[str, str]]:
        dst_code = cfg.target_language or "zh-TW"
        dst_label = TARGET_LANG_MAP.get(dst_code, dst_code)

        # 僅注入實際出現於本句的術語，並移除無關的 few-shot 範例對話，徹底根除小型模型照抄範例句（如 PCB/FAE）的亂翻譯問題
        relevant_glossary = glossary_pairs_for_target(_filter_relevant_glossary(cfg.glossary, text), dst_code)
        glossary_hint = ""
        if relevant_glossary:
            pairs = "\n".join(f"- {k} => {v}" for k, v in relevant_glossary)
            glossary_hint = f"\n專有名詞對照：\n{pairs}"

        system_prompt = (
            f"你是精準的即時會議字幕翻譯器。請忠實且自然地把使用者提供在 <source> 標籤內的句子翻譯成「{dst_label}」。\n"
            "嚴格規則：\n"
            "1. 只輸出 <source> 對應的最終譯文，禁止輸出任何標籤、前言、解釋、原文重述或額外內容。\n"
            "2. 必須嚴格忠於 <source> 的原意，絕對禁止憑空編造或帶入未出現於 <source> 的詞彙。"
            f"{glossary_hint}"
        )

        user_parts: List[str] = []
        if context_snapshot and not is_interim and cfg.context_window > 0:
            ctx_lines = [src for src, _ in context_snapshot[-2:]]
            user_parts.append("<context>\n" + "\n".join(ctx_lines) + "\n</context>")
        src_hint = cfg.source_language if cfg.source_language != "auto" else (detected_lang or "auto")
        user_parts.append(f"將以下內容翻譯為「{dst_label}」（來源參考：{src_hint}）：\n<source>\n{text}\n</source>")

        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ]

    def _online_read_timeout(self) -> float:
        """這一次線上翻譯最多等幾秒。智慧自動而且離線翻得出來（online_fast）時比較短：一句不會卡到 5 秒。"""
        return ONLINE_FAST_READ_TIMEOUT_S if getattr(self._tls, "online_fast", False) else ONLINE_READ_TIMEOUT_S

    def _online_timeout(self) -> httpx.Timeout:
        return httpx.Timeout(self._online_read_timeout(), connect=3.0, pool=3.0)

    def _call_google_gtx(self, text: str, src_lang: str, dst_lang: str) -> str:
        sl = _map_lang_for_google(src_lang, is_target=False)
        tl = _map_lang_for_google(dst_lang, is_target=True)
        resp = self._online_client.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": sl, "tl": tl, "dt": "t", "q": text},
            timeout=self._online_timeout(),
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Google GTX 錯誤 ({resp.status_code})")
        data = resp.json()
        self._last_online_label = "Google 翻譯 (GTX)"
        return "".join(seg[0] for seg in data[0] if seg and seg[0]).strip()

    def _call_google_clients5(self, text: str, src_lang: str, dst_lang: str) -> str:
        sl = _map_lang_for_google(src_lang, is_target=False)
        tl = _map_lang_for_google(dst_lang, is_target=True)
        resp = self._online_client.get(
            "https://clients5.google.com/translate_a/t",
            params={"client": "dict-chrome-ex", "sl": sl, "tl": tl, "q": text},
            timeout=self._online_timeout(),
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Google Clients5 錯誤 ({resp.status_code})")
        data = resp.json()
        self._last_online_label = "Google (Clients5)"
        if isinstance(data, list) and data:
            first = data[0]
            if isinstance(first, str):
                return first.strip()
            if isinstance(first, list) and first:
                return str(first[0]).strip()
        return str(data).strip()

    def _call_mymemory(self, text: str, src_lang: str, dst_lang: str) -> str:
        sl = _map_lang_for_mymemory(src_lang, text, is_target=False)
        tl = _map_lang_for_mymemory(dst_lang, text, is_target=True)
        resp = self._online_client.get(
            "https://api.mymemory.translated.net/get",
            params={"q": text, "langpair": f"{sl}|{tl}"},
            timeout=self._online_timeout(),
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"MyMemory 錯誤 ({resp.status_code})")
        out = (resp.json().get("responseData") or {}).get("translatedText", "")
        if not out:
            raise RuntimeError("MyMemory 回傳空結果")
        self._last_online_label = "MyMemory"
        return str(out).strip()

    def _local_only(self) -> bool:
        return getattr(self._tls, "local_only", None) is not None

    @contextlib.contextmanager
    def local_only(self, stop):
        """v4.0.10（U9）：這條執行緒在這段期間翻的文字不准送到網路（使用者還沒同意的整份文件）。別的執行緒的即時翻譯不受影響。
        AI 離線翻譯還在啟動、或剛當掉正在重開 → 等它（stop() 為真就不等）；翻不合格、逾時、不能用 → 只試本機 LLM 和離線語言包；
        都不行 → 丟 NetworkNotAllowed，由呼叫端決定要標失敗還是問使用者。"""
        prev, detached = getattr(self._tls, "local_only", None), self._detached()
        self._tls.local_only = stop
        self._tls.detached = True  # 文件的文字也不放進即時翻譯的前後文：之後的句子可能連前後文一起送給雲端 LLM
        try:
            yield
        finally:
            self._tls.local_only, self._tls.detached = prev, detached

    def _wait_hymt_local(self, why: str) -> bool:
        """local_only 時 AI 離線翻譯沒翻成：伺服器還在啟動或剛當掉就等它好。回傳要不要再試一次同一句。
        why＝HymtUnavailable 的原因；看原因、不看「現在好了沒」：伺服器可能剛好在丟例外之後啟動好。"""
        stop = getattr(self._tls, "local_only", None)
        hymt = self._offline_mgr.hymt
        if stop is None or why.startswith(("output", "timeout", "http", "unsupported")):  # 伺服器好好的，是這一句翻不出來
            return False
        while not hymt.ready():
            if stop() or self._aborted():
                return False
            # 剛當掉的：重開（次數用完就不會再開）；IDLE 卻開不起來＝上一次啟動被取消、還沒收完，等它收完再開
            if not self._offline_mgr.hymt_prewarm() and not (hymt.state()[0] in (STATE_STARTING, STATE_IDLE) and hymt.usable()):
                return hymt.ready()
            hymt.wait_ready(0.2)
        return True

    def _translate_online(self, text: str, src_lang: str, dst_lang: str, service: str) -> str:
        if self._local_only():
            raise NetworkNotAllowed("這台電腦上的翻譯翻不出這段，沒有送到網路")
        fns = {
            "google_gtx": self._call_google_gtx,
            "google_clients5": self._call_google_clients5,
            "mymemory": self._call_mymemory,
        }
        if service in fns:
            return self._timed_online_call(service, fns[service], text, src_lang, dst_lang)

        # 自動模式：依序嘗試；剛失敗的服務暫時略過，整條鏈超過時限即放棄（交由呼叫端退回離線翻譯）
        t0 = time.monotonic()
        now = t0
        order = sorted(fns, key=lambda k: self._online_skip_until.get(k, 0.0) > now)
        last_exc: Optional[Exception] = None
        for name in order:
            if time.monotonic() - t0 > ONLINE_CHAIN_DEADLINE_S:
                last_exc = last_exc or TimeoutError("線上翻譯鏈逾時")
                break
            if self._online_skip_until.get(name, 0.0) > time.monotonic() and name != order[-1]:
                continue
            try:
                res = self._timed_online_call(name, fns[name], text, src_lang, dst_lang)
                if res:
                    return res
            except Exception as exc:
                last_exc = exc
                if getattr(self._tls, "online_fast", False) and isinstance(exc, (httpx.TransportError, ConnectionError, TimeoutError, OSError)):
                    # v3.36.1 智慧自動而且離線翻得出來：連不上是網路的問題，另外兩個服務不用再各等一次逾時（以前第一句最多卡 15 秒）
                    until = time.monotonic() + ONLINE_SKIP_AFTER_FAIL_S
                    for other in fns:
                        self._online_skip_until[other] = until
                    break
        raise RuntimeError(f"所有線上翻譯服務均暫時無法連線：{last_exc}")

    def _timed_online_call(self, name: str, fn, text: str, src_lang: str, dst_lang: str) -> str:
        t0 = time.monotonic()
        try:
            res = fn(text, src_lang, dst_lang)
        except Exception as exc:
            if not self._aborted():
                self._online_skip_until[name] = time.monotonic() + ONLINE_SKIP_AFTER_FAIL_S
                _log.warning("Online translator %s failed after %.1fs (skip %ds): %s", name, time.monotonic() - t0, ONLINE_SKIP_AFTER_FAIL_S, exc)
            raise
        dt = time.monotonic() - t0
        if dt > 3.0:
            _log.warning("Online translator %s slow: %.1fs", name, dt)
        self._online_skip_until.pop(name, None)
        return res

    def _online_down_now(self, cfg: AppConfig, service: str, dst_lang: str) -> bool:
        """v3.36.1 智慧自動：線上翻譯現在是不是當成連不上（直接用離線）。時間到了在背景試一次，通了就恢復。"""
        until = self._online_down_until
        if not until:
            return False
        if time.monotonic() >= until and not self._online_probing:
            self._online_probing = True
            threading.Thread(target=self._online_probe, args=(service, dst_lang), name="OnlineProbe", daemon=True).start()
        return bool(self._online_down_until)

    def _online_probe(self, service: str, dst_lang: str) -> None:
        try:
            self._translate_online("OK", "en", dst_lang, service)
        except Exception:  # noqa: BLE001 — 還是不通：再等一輪
            self._online_down_until = time.monotonic() + ONLINE_DOWN_RETRY_S
        else:
            self._online_down_until = 0.0
            _log.info("Online translation is reachable again (smart auto switches back)")
        finally:
            self._online_probing = False

    def _with_terms(self, cfg: AppConfig, text: str, dst_lang: str, run) -> str:
        """套用詞彙表（代號保護）後翻譯；若翻譯引擎弄丟代號，改以原句重翻一次，避免內容遺漏。"""
        return with_terms_placeholders(text, cfg.glossary, dst_lang, run)

    def _online_with_terms(self, cfg: AppConfig, text: str, src: str, dst: str, service: str) -> str:
        return self._with_terms(cfg, text, dst, lambda t: self._translate_online(t, src, dst, service))

    def _offline_with_terms(
        self, cfg: AppConfig, text: str, src: str, dst: str, use_hymt: bool = True, interim: bool = False
    ) -> Tuple[str, str]:
        box: Dict[str, str] = {}

        def run(t: str) -> str:
            zh, lbl = self._offline_mgr.translate(t, src, dst, use_hymt=use_hymt, interim=interim)
            box["lbl"] = lbl
            return zh

        with self._stream_ctx(cfg, text, interim):  # v3.33：AI 離線翻譯翻定稿時一邊翻一邊顯示（離線語言包不會用到）
            if use_hymt and self._offline_mgr.hymt_usable(dst) and self._offline_mgr.hymt.ready():
                # v3.12：這句會由 Hy-MT3 翻 → 用它專屬的詞彙表流程（離線語言包仍全部用代號）
                zh = with_terms_hymt(text, cfg.glossary, dst, run)
            else:
                zh = self._with_terms(cfg, text, dst, run)
        return zh, box.get("lbl", "")

    def translate(self, text: str, detected_lang: str = "auto", is_interim: bool = False) -> str:
        """v3.15：先查使用者改過的翻譯記憶（同一句直接用），翻出來的譯文再套用使用者的用詞修正。"""
        if self._aborted():
            return ""
        if not text.strip():
            return ""
        mem = learning.shared()
        hit = mem.tm_lookup(text)
        if hit:
            if not is_interim and not self._detached():
                with self._lock:
                    self._context.append((text.strip(), hit))
            return hit
        if numbers_only(text):
            return text.strip()  # v3.19：純數字不送翻譯
        out = self._translate_preview(text, detected_lang) if is_interim else self._translate_engine(text, detected_lang, False)
        if out:
            trimmed = trim_repetition_loop(out, text)
            if trimmed != out:
                _log.warning("Translation looped; trimmed %d -> %d chars", len(out), len(trimmed))
                out = trimmed
        return mem.apply_mt(out) if out else out

    def _offline_possible(self, src: str, dst: str, text: str, is_interim: bool = False, use_hymt: bool = True) -> bool:
        """線上／LLM 這句失敗了，離線翻得出來嗎？含最後手段（v3.32）：在這台太慢、平常不用的 AI 離線翻譯，只翻定稿。
        use_hymt=False（v3.74 #103）：AI 離線翻譯這句已經試過、翻不出來，只看有沒有離線語言包。"""
        mgr = self._offline_mgr
        if not use_hymt:
            packs = getattr(mgr, "can_translate_with_packs", None)
            if packs is not None:
                return packs(src, dst, text)
        if mgr.can_translate(src, dst, text):
            return True
        last = getattr(mgr, "hymt_last_resort", None)
        return bool(last is not None and not is_interim and last(dst))

    def _translate_preview(self, text: str, detected_lang: str) -> str:
        """v3.32：預翻譯可以被取消（`cancel_preview`）。取消不是失敗：不換引擎，回空字串，`preview_was_cancelled()` 為真。"""
        call = (text.strip(), threading.Event())
        self._tls.cancelled = False
        with self._lock:
            self._preview_call = call
        try:
            with cancellable(call[1]):
                return self._translate_engine(text, detected_lang, True)
        except PreviewCancelled:
            self._tls.cancelled = True
            self.preview_cancels += 1
            return ""
        finally:
            with self._lock:
                if self._preview_call is call:
                    self._preview_call = None

    def _detached(self) -> bool:
        return bool(getattr(self._tls, "detached", False))

    @contextlib.contextmanager
    def detached(self):
        """v3.50：這個執行緒接下來翻的字不是會議內容（框選翻譯）：照常翻，但不放進會議的前後文。"""
        self._tls.detached = True
        try:
            yield
        finally:
            self._tls.detached = False

    def cancel_preview(self, unless_text: str = "") -> bool:
        """正在翻的預翻譯不要了（定稿要用翻譯引擎）。原文跟 unless_text 一樣的不取消：定稿會直接等它的結果（_memo_run）。
        只有 AI 離線翻譯真的停得下來；其他引擎照常翻完。回傳有沒有送出取消。"""
        with self._lock:
            call = self._preview_call
        if call is None or call[1].is_set() or call[0] == (unless_text or "").strip():
            return False
        call[1].set()
        return True

    def _llm_post(self, client, base: str, headers: Dict[str, str], payload: Dict[str, object], timeout, is_local: bool):
        """送一次 chat/completions。v4.0.3：雲端說參數不收 → 拿掉選用參數再送一次，之後這個模型都這樣送；
        說模型不存在或已停用 → 直接告訴使用者去哪裡重選。"""
        url = f"{base}/chat/completions"
        key = (base, payload.get("model"))
        body = cloud_models.plain_payload(payload) if key in self._plain_llm else payload
        resp = client.post(url, headers=headers, json=body, timeout=timeout)
        if not is_local and body is payload and cloud_models.is_param_error(resp.status_code, resp.text) \
                and not cloud_models.is_model_missing(resp.status_code, resp.text):
            _log.info("Cloud model %s refused optional parameters; sending without them", key[1])
            resp = client.post(url, headers=headers, json=cloud_models.plain_payload(payload), timeout=timeout)
            if resp.status_code < 400:
                self._plain_llm.add(key)
        if resp.status_code >= 400:
            if not is_local and cloud_models.is_model_missing(resp.status_code, resp.text):
                raise LlmHttpError(cloud_models.model_missing_text(str(key[1])))
            raise LlmHttpError(f"翻譯 API 錯誤 ({resp.status_code})：{resp.text[:180]}")
        return resp

    def _llm_stream(self, client, url: str, headers: Dict[str, str], payload: Dict[str, object], timeout,
                    read_s: float, sink, clean_src: str, dst_lang: str) -> str:
        """v3.57：定稿用串流（SSE）跟本機 LLM 要譯文，產生到哪裡就把清理過的半成品交給 sink；回傳整段原始輸出，
        之後跟不用串流時一樣清理、檢查（_clean_translation、_llm_output_implausible），所以定稿文字的處理一字不變。
        逾時照整句算：從送出起超過 read_s 秒就當逾時（httpx 的讀取逾時只看兩段之間）。伺服器不支援串流、直接回整段 JSON 也照收。"""
        body = dict(payload)
        body["stream"] = True
        t0 = time.monotonic()
        acc = ""
        shown = ""
        with client.stream("POST", url, headers=headers, json=body, timeout=timeout) as resp:
            if resp.status_code >= 400:
                resp.read()
                raise LlmHttpError(f"翻譯 API 錯誤 ({resp.status_code})：{resp.text[:180]}")
            if "text/event-stream" not in (resp.headers.get("content-type") or ""):
                resp.read()
                return _reply_text(resp)
            for line in resp.iter_lines():
                if time.monotonic() - t0 > read_s:
                    raise httpx.ReadTimeout(f"LLM stream exceeded {read_s:g}s")
                if self._aborted():
                    break
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    d = json.loads(data)
                    delta = ((d.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                except (ValueError, AttributeError, IndexError, TypeError):
                    continue
                if not delta:
                    continue
                acc += delta
                try:
                    view = partial_view(_clean_translation(acc, clean_src), dst_lang)
                except Exception:  # noqa: BLE001 顯示用的清理出錯就不顯示這次
                    view = ""
                if view and view != shown:
                    shown = view
                    sink(view)
        return acc

    @contextlib.contextmanager
    def partial_sink(self, on_text):
        """v3.33：這條執行緒在這段期間翻的定稿，譯文產生到哪裡就把到目前為止的整段交給 on_text（畫面先用橘字顯示）。
        只有 AI 離線翻譯跑在 CPU 上、或沒有 NVIDIA 的電腦上的本機 LLM（v3.57），而且這句沒有用到詞彙表時才會真的給（見 _stream_ctx）；其他情況 on_text 不會被呼叫，
        譯文照舊整句回傳。回傳值不受影響：on_text 只是多一個通知。"""
        prev = getattr(self._tls, "partial", None)
        self._tls.partial = on_text
        try:
            yield
        finally:
            self._tls.partial = prev

    @contextlib.contextmanager
    def _stream_ctx(self, cfg: AppConfig, text: str, is_interim: bool):
        """這次送給 AI 離線翻譯的定稿要不要一邊翻一邊交出去。
        不做的情況：預翻譯；沒有人要（partial_sink 沒設）；這句用到詞彙表（詞彙表流程會把詞換成代號、弄丟代號時整句重翻，
        半成品裡會有代號或之後被整句換掉）。"""
        sink = None if is_interim else getattr(self._tls, "partial", None)
        if sink is None or _filter_relevant_glossary(dict(cfg.glossary or {}), text):
            yield
            return
        told = {"n": 0}

        def emit(partial: str) -> None:
            try:
                shown = learning.shared().apply_mt(partial) if partial else ""
                if shown:
                    if not told["n"]:
                        self.stream_sentences += 1
                    told["n"] += 1
                    sink(shown)
            except Exception:  # 顯示那一頭出錯不能讓這句翻不出來
                _log.debug("partial sink failed", exc_info=True)

        with streaming(emit):
            yield

    def preview_was_cancelled(self) -> bool:
        """這條執行緒上一次的預翻譯是不是被取消的（不是失敗）。"""
        return bool(getattr(self._tls, "cancelled", False))

    def _translate_engine(self, text: str, detected_lang: str = "auto", is_interim: bool = False) -> str:
        if self._aborted():
            return ""
        clean_src = text.strip()
        if not clean_src:
            return ""

        with self._lock:
            cfg = self._cfg
            client = self._client
            context_snapshot = list(self._context)

        # 自動語種模式下，線上服務改交由線上翻譯引擎自動判定實際文字語種，避免 Whisper 對短句誤標語種導致亂翻譯
        online_src = cfg.source_language if cfg.source_language != "auto" else "auto"
        llm_src = cfg.source_language if cfg.source_language != "auto" else detected_lang
        dst_lang = cfg.target_language or "zh-TW"

        # v3.20.1：來源設 A 卻聽到 B（中日韓看字形就確定）→ 照實際語言翻（例：設英文、聽到日文 → 日翻中）
        det_low = (detected_lang or "").lower()
        if cfg.source_language not in ("auto", det_low) and det_low in ("zh", "ja", "ko") and script_language(clean_src) == det_low:
            online_src = llm_src = det_low
        if dst_lang == "zh-CN" and script_language(clean_src) == "zh" and "zh" in (cfg.source_language, det_low) \
                and cfg.source_language not in ("ja", "ko"):
            return to_simplified(clean_src)  # v3.20.1：講中文、目標簡中 → 不送翻譯，只轉簡體
        if is_same_chinese(cfg.source_language, detected_lang, dst_lang, clean_src):
            # v3.9.0：講中文、目標繁中 → 不送翻譯。
            # 過去 Whisper 只回報 "zh"，離線包當成簡中 → 繞英文「翻回」繁中，意思跑掉（例「來自拍」→「這是一場拍攝」）。
            # 雲端 STT 或 Whisper 沒照繁體提示句時原文可能是簡體 → 逐字轉繁體再顯示（已是繁體則不變）。
            return to_traditional_tw(clean_src)
        if cfg.source_language == "auto" and is_same_chinese("auto", detected_lang, dst_lang) and not looks_chinese(clean_src):
            # v3.9.0：Whisper 把英文（或日、韓文）句誤標成 zh → 照常翻譯，來源語言依文字本身判斷
            llm_src = _guess_source_lang(_HAN_RE.sub("", clean_src))

        # v3.10：智慧自動優先用內建 AI 離線翻譯（盲評勝過 Google）；未就緒或失敗才走原本的 LLM → 線上 → 離線包
        hymt_tried = False
        hymt_starting = False
        for _try in range(LOCAL_ONLY_TRIES if self._local_only() else 1):
            if not (cfg.translator_provider == "auto_best" and self._offline_mgr.hymt_usable(dst_lang)):
                break
            hymt_tried = True
            memo_key = self._memo_key(cfg, MEMO_HYMT, clean_src, llm_src, dst_lang)
            try:
                with self._stream_ctx(cfg, clean_src, is_interim):
                    zh, _reused = self._memo_run(memo_key, lambda: with_terms_hymt(
                        clean_src, cfg.glossary, dst_lang,
                        lambda t: self._offline_mgr.hymt_translate(t, llm_src, dst_lang, interim=is_interim),
                    ))
                self._last_offline_label = HYMT_LABEL
                self._hymt_active = True
                if self._aborted():
                    return ""
                if not is_interim and zh and not self._detached():
                    with self._lock:
                        self._context.append((clean_src, zh))
                return zh
            except HymtUnavailable as exc:
                self._hymt_active = False
                hymt_starting = str(exc) == "starting"
                if str(exc) not in ("starting", "idle"):
                    _log.info("Hy-MT3 unavailable for this sentence (%s); using fallback chain", exc)
                if not self._wait_hymt_local(str(exc)):  # 平常：這句馬上換別的來源；只有不准上網時才等
                    break
                hymt_starting = False

        mode, base_url, api_key, model = self._resolve_endpoint(cfg)
        if self._local_only() and (mode == "online" or (mode != "offline" and not _is_loopback_url(base_url))):
            mode = "offline"  # 不准上網：線上和雲端 LLM 都跳過，只剩離線語言包
        # v3.74（#103）：智慧自動這句還有沒有離線的可以接。AI 離線翻譯剛剛試過的話只算離線語言包（以前把它也算進去，
        # 結果跳過線上、又沒有語言包 → 翻譯失敗）；它只是還在啟動，定稿就等它（最後手段）。
        can_off = wait_hymt = False
        if cfg.translator_provider == "auto_best":
            can_off = self._offline_possible(llm_src, dst_lang, clean_src, is_interim, use_hymt=not hymt_tried)
            wait_hymt = hymt_starting and not can_off and not is_interim
            can_off = can_off or wait_hymt
        off_hymt = not hymt_tried or wait_hymt
        if mode == "offline":
            # v3.31：只沿用 AI 離線翻譯的結果（離線語言包很快，不用記；而且定稿會等 AI 離線翻譯就緒，預翻譯不等）
            box: Dict[str, str] = {}

            def run_offline() -> str:
                out, box["lbl"] = self._offline_with_terms(cfg, clean_src, llm_src, dst_lang, use_hymt=not hymt_tried, interim=is_interim)
                return out

            if not hymt_tried and self._offline_mgr.hymt_usable(dst_lang) and self._offline_mgr.hymt.ready():
                memo_key = self._memo_key(cfg, MEMO_HYMT, clean_src, llm_src, dst_lang)
                zh, reused = self._memo_run(memo_key, run_offline, keep=lambda _z: box.get("lbl") == HYMT_LABEL)
                self._last_offline_label = HYMT_LABEL if reused else box.get("lbl", self._last_offline_label)
            else:
                zh = run_offline()
                self._last_offline_label = box["lbl"]
        elif mode == "online":
            memo_key = self._memo_key(cfg, f"online:{model}", clean_src, online_src, dst_lang)
            skipped = False
            try:
                if can_off and self._online_down_now(cfg, model, dst_lang):
                    self.online_skipped += 1
                    skipped = True
                    raise ConnectionError("online translation is marked down")
                self._tls.online_fast = can_off
                try:
                    zh, _reused = self._memo_run(memo_key, lambda: self._online_with_terms(cfg, clean_src, online_src, dst_lang, model))
                finally:
                    self._tls.online_fast = False
                if zh and not _reused and self._online_down_until and not self._online_probing:
                    self._online_down_until = 0.0  # v3.74：這句剛剛線上翻成功，不用再當成連不上
            except Exception:
                # 智慧自動斷網時若已下載對應離線包則無縫備援
                if can_off:
                    if not self._online_down_until and not self._aborted():
                        # v3.36.1：接下來直接走離線（以前每一句都先等線上逾時，一句最多卡 5 秒）
                        self._online_down_until = time.monotonic() + ONLINE_DOWN_RETRY_S
                        _log.warning("Online translation failed in smart auto; using offline translation for %.0fs", ONLINE_DOWN_RETRY_S)
                    try:
                        zh, lbl = self._offline_with_terms(cfg, clean_src, llm_src, dst_lang, use_hymt=off_hymt)
                        self._last_offline_label = lbl
                    except PreviewCancelled:
                        raise
                    except Exception:
                        if not skipped or self._aborted():
                            raise
                        # v3.74（#103）：離線也翻不出來，而線上這句只是被略過、沒有真的試 → 試一次再說失敗
                        zh = self._online_with_terms(cfg, clean_src, online_src, dst_lang, model)
                else:
                    raise
        else:
            base = base_url.rstrip("/")
            headers: Dict[str, str] = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            messages = self._build_messages(clean_src, llm_src, cfg, context_snapshot, is_interim)
            payload: Dict[str, object] = {
                "model": model,
                "messages": messages,
                "temperature": 0.05,
                "frequency_penalty": 0.25,
                "presence_penalty": 0.1,
                "max_tokens": 180 if is_interim else 320,
                "stop": ["</source>", "</context>", "\n原文：", "\n\n希望", "\n\n如果"],
                "stream": False,
            }
            payload = cloud_models.tune_payload(base, payload)
            is_local = _is_loopback_url(base)
            try:
                post_base = base
                if is_local:
                    # v3.9.0：不再每句先試連。確認可連後 LOCAL_UP_CACHE_S 秒內直接送；送出時連線逾時縮到
                    # LOCAL_PORT_CHECK_S（本機正常時毫秒內連上），所以 LM Studio／Ollama 剛關掉也一樣很快失敗。
                    now_up = time.monotonic()
                    cached = self._local_up.get(base)
                    if cached and now_up < cached[0]:
                        post_base = cached[1]
                    else:
                        reach = reachable_local_url(base)
                        if reach is None:
                            # 本機 LM Studio／Ollama 已關閉：立即當成連線失敗（交給下方備援），不等 Windows 約 2 秒的拒絕連線
                            raise httpx.ConnectError(f"本機翻譯服務未開啟：{base}")
                        post_base = reach
                        self._local_up[base] = (now_up + LOCAL_UP_CACHE_S, reach)
                read_s = LLM_INTERIM_TIMEOUT_S if is_interim else max(3.0, float(getattr(cfg, "llm_timeout_s", 12.0)))
                connect_s = LOCAL_PORT_CHECK_S if is_local else 3.0
                timeout = httpx.Timeout(read_s, connect=connect_s, write=5.0, pool=3.0)
                with self._stream_ctx(cfg, clean_src, is_interim):
                    sink = current_stream() if (is_local and not is_interim and llm_stream_on()) else None
                    try:
                        if sink is not None:
                            raw_content = self._llm_stream(client, f"{post_base}/chat/completions", headers, payload, timeout,
                                                           read_s, sink, clean_src, dst_lang)
                        else:
                            resp = self._llm_post(client, post_base, headers, payload, timeout, is_local)
                            raw_content = _reply_text(resp)
                    except httpx.ConnectTimeout as cexc:
                        if not is_local:
                            raise
                        # 本機連線逾時＝服務已關閉（不是模型太慢），不觸發智慧自動的 60 秒略過本機 LLM
                        raise httpx.ConnectError(f"本機翻譯服務未開啟：{base}") from cexc
                zh = _clean_translation(raw_content, clean_src)
                reason = _llm_output_implausible(zh, clean_src, dst_lang, [src for src, _ in context_snapshot[-2:]])
                if reason:
                    # v3.9.0：清理後仍夾帶說明或過長 → 視為這句 LLM 失敗，走下方既有備援（訊息不含語句內容）
                    raise LlmOutputRejected(reason, zh)
            except Exception as exc:
                is_rejected = isinstance(exc, LlmOutputRejected)
                if is_local and not is_rejected:
                    self._local_up.pop(base, None)  # 下一句重新確認本機服務（輸出被拒＝服務正常，不必重試連）
                if self._aborted():
                    return ""
                _log.warning("Translator primary (%s) failed, fallback=%s: %s", model, cfg.translator_provider == "auto_best", exc)
                is_timeout = isinstance(exc, httpx.TimeoutException)
                # v3.74（#103）：回到一半斷線（ReadError、RemoteProtocolError）也是連線問題，以前只認「連不上」
                is_conn_err = isinstance(exc, httpx.ConnectTimeout) or (isinstance(exc, httpx.TransportError) and not is_timeout) or is_rejected
                if is_local and cfg.translator_provider == "auto_best" and is_conn_err and not is_rejected \
                        and not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                    self._llm_skip_until = time.monotonic() + LLM_SKIP_AFTER_TIMEOUT_S  # 還連得上但會中途斷：先不用它
                # v3.13：本機 LM Studio／Ollama 回 HTTP 錯誤（例：開著但沒載模型「400 No models loaded」）＝服務不能用，
                # 跟連不上一樣走備援；智慧自動並暫時略過本機 LLM（過去直接顯示「翻譯失敗」）
                if isinstance(exc, LlmHttpError) and is_local:
                    is_conn_err = True
                    if cfg.translator_provider == "auto_best":
                        self._llm_skip_until = time.monotonic() + LLM_SKIP_AFTER_TIMEOUT_S
                if is_timeout and cfg.translator_provider == "auto_best":
                    # 本機 LLM 太慢／卡住：60 秒內改走線上或離線，避免每句都等到逾時
                    self._llm_skip_until = time.monotonic() + LLM_SKIP_AFTER_TIMEOUT_S
                    picked = (cfg.translator_model or "").strip().lower() not in ("", "auto", "free")
                    if is_local and not is_interim and not picked and not self._llm_off_model:
                        # v3.26：智慧自動自己挑的模型，定稿等到逾時 → 這一場不再用它（即時預覽的 6 秒逾時不算，照舊 60 秒）
                        self._llm_off_model = model
                        with self._lock:
                            self._notices.append(
                                f"⚠ 本機 LLM（{model}）超過 {read_s:g} 秒沒回應，這一場改用其他翻譯引擎，不再等它；重新開始監聽或改翻譯設定時會再試")
                    elif is_local and not is_interim and picked:
                        with self._lock:
                            self._notices.append(
                                f"⚠ 本機 LLM（{model}）超過 {read_s:g} 秒沒回應，這句改用其他翻譯引擎；這是你指定的模型，{LLM_SKIP_AFTER_TIMEOUT_S} 秒後會再用它")
                if cfg.translator_provider in LOCAL_LLM_NAMES and not is_interim and (is_conn_err or is_timeout) and not is_rejected:
                    # v3.36.1（鐵則 U33）：使用者自己選了 LM Studio／Ollama → 不替使用者換別的翻譯來源
                    # （3.36 以前會自己改用離線翻譯）。這句顯示翻譯失敗並說明怎麼辦；要自動切換是「智慧自動」的事。
                    name = LOCAL_LLM_NAMES[cfg.translator_provider]
                    why = "沒有在時間內回應" if is_timeout else "連不上或不能用"
                    raise RuntimeError(f"{name} {why}。這個模式不會自動改用別的翻譯；要自動切換請改選「智慧自動」") from exc
                elif cfg.translator_provider == "auto_best" and not is_interim:  # v3.74（#103）：不管哪一種失敗，定稿都接備援
                    if not is_rejected:
                        self._resolved_endpoint = None
                    try:
                        zh = self._online_with_terms(cfg, clean_src, online_src, dst_lang, self._selected_online_service(cfg))
                    except Exception:
                        if can_off:
                            zh, lbl = self._offline_with_terms(cfg, clean_src, llm_src, dst_lang, use_hymt=off_hymt)
                            self._last_offline_label = lbl
                        elif is_rejected:
                            zh = exc.cleaned  # 沒有其他備援：退而求其次顯示清理後文字（與舊版行為相同，不顯示失敗）
                        else:
                            raise
                elif is_rejected:
                    # 即時預覽不備援（與連線失敗相同）；定稿無備援可用時顯示清理後文字
                    zh = "" if is_interim else exc.cleaned
                else:
                    raise

        if self._aborted():
            return ""
        if not is_interim and zh and not self._detached():
            with self._lock:
                self._context.append((clean_src, zh))

        return zh
