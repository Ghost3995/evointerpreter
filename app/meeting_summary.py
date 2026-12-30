"""v3.13 會後摘要：把一場會議的逐字稿交給「使用者已設定的」本機 LLM 或雲端 API 產生摘要。

規則：
- 只用使用者已經設定好的模型：翻譯設定裡指定的本機 LLM／雲端 LLM、智慧自動偵測得到的 LM Studio／Ollama、
  或語音辨識已填的雲端 API 金鑰（Groq／OpenAI）。都沒有 → 不提供（不另外下載通用模型）。
- 走雲端時**每次**產生前都要使用者確認（`MeetingSummarizer.run(confirm_cloud=...)` 回 False 就不送出）。
- 長會議分段：每段先整理成筆記，再合併成一份摘要（本機小模型的 context 常只有 4k～8k）。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Set

import httpx

from . import cloud_models
from .config import AppConfig
from .diagnostics import get_logger
from .subtitle_export import SubtitleEntry, load_entries
from .translator import (
    LMSTUDIO_AUTO_URL,
    OLLAMA_AUTO_URL,
    _is_loopback_url,
    _pick_fast_local_model,
    fetch_available_models,
    reachable_local_url,
)

_log = get_logger("tlt.summary")

LLM_PROVIDERS = ("lm_studio", "ollama", "custom", "openai", "gemini", "mistral", "groq", "deepseek")
# 語音辨識的雲端金鑰也能拿來產生摘要（同一家的聊天模型）
STT_CHAT_MODELS = {h: cloud_models.DEFAULT_MODELS[h] for h in (cloud_models.HOST_GROQ, cloud_models.HOST_OPENAI)}
CHUNK_CHARS = 6000  # 一段逐字稿的字數上限（本機 4k context 模型也放得下）
MAX_CHUNKS = 24  # 超過就先把相鄰的筆記再合併一次，避免最後一步太長
# 串流回覆：逾時只算「兩段輸出之間」等多久。本機第一段要等模型載入＋讀完整段逐字稿，所以放寬。
LOCAL_READ_TIMEOUT_S = 900.0
CLOUD_READ_TIMEOUT_S = 180.0
# 摘要要忠實：3B 小模型在 AMI 實測會編出不存在的日期、產品與市場數據，自動挑模型時優先 ≥7B
SUMMARY_MIN_B = 7.0
SUMMARY_MAX_B = 40.0
# 推理模型（先長篇思考再回答）：qwen3.5-9b 在 AMI 實測只回思考、沒有摘要，自動挑選時排在最後
REASONING_HINTS = ("qwen3", "qwq", "-r1", "deepseek-r", "think", "reasoning", "magistral", "gpt-oss", "phi-4-reasoning")
NO_ANSWER_TEXT = "模型只回了思考過程，沒有寫出摘要（推理模型）。請在 LM Studio／Ollama 改用一般的指令模型。"

HEADINGS_ZH = ("## 會議重點", "## 決議", "## 待辦事項", "## 待釐清問題")
HEADINGS_EN = ("## Highlights", "## Decisions", "## Action items", "## Open questions")
LANG_NAMES = {"zh-TW": "繁體中文（台灣用語）", "zh-CN": "简体中文", "en": "English", "ja": "日本語", "ko": "한국어"}


class SummaryUnavailable(RuntimeError):
    """沒有可用的本機 LLM 或雲端 API。"""


class LlmApiError(RuntimeError):
    """v3.47：API 回了錯誤（HTTP 狀態碼）；status 給會議助理分類失敗用。訊息照舊（雲端原始錯誤訊息不改）。"""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = int(status or 0)


class NoAnswerError(RuntimeError):
    """推理模型只回了思考過程。"""


class RunawayError(RuntimeError):
    """v3.47：模型一直寫停不下來（小模型重複迴圈）或總時間超過上限；斷開連線讓伺服器停止產生。"""


# v3.47：伺服器不接受 response_format（400／422）就不再對同一個（位址, 模型）送（這次執行）
_NO_JSON_FORMAT: set = set()
_PLAIN_ONLY: set = set()  # v4.0.3：(網址, 模型)，不收選用參數的雲端模型


class SummaryCancelled(RuntimeError):
    """使用者取消（例如不同意送到雲端）。"""


@dataclass
class SummaryEndpoint:
    base_url: str
    api_key: str
    model: str
    label: str  # 給使用者看的名稱（例「LM Studio：qwen2.5-7b」）
    is_cloud: bool


def resolve_endpoint(cfg: AppConfig) -> SummaryEndpoint:
    """找出使用者已設定、現在用得到的 LLM。順序：翻譯設定指定的 LLM → 本機 LM Studio／Ollama → 語音辨識的雲端金鑰。"""
    prov = cfg.translator_provider
    if prov in LLM_PROVIDERS and (cfg.translator_base_url or "").strip():
        base = cfg.translator_base_url.strip().rstrip("/")
        cloud = not _is_loopback_url(base)
        if not cloud or (cfg.translator_api_key or "").strip():
            model = (cfg.translator_model or "").strip()
            if not model or model.lower() in ("auto", "free"):
                models, loaded = fetch_available_models(prov, base, cfg.translator_api_key)
                loaded_all = _loaded_models(base) if not cloud else set()
                model = pick_summary_model(models, loaded_all | ({loaded} if loaded else set())) or ""

            if model and (cloud or reachable_local_url(base)):
                return SummaryEndpoint(base, cfg.translator_api_key.strip(), model, f"{_provider_label(prov)}：{model}", cloud)
    for name, url, prov_key in (("LM Studio", LMSTUDIO_AUTO_URL, "lm_studio"), ("Ollama", OLLAMA_AUTO_URL, "ollama")):
        models, loaded = fetch_available_models(prov_key, url, "")
        model = pick_summary_model(models, _loaded_models(url) | ({loaded} if loaded else set())) if models else None
        if model:
            return SummaryEndpoint(url, "", model, f"{name}：{model}", False)
    key = (cfg.stt_api_key or "").strip()
    stt_base = (cfg.stt_base_url or "").strip().rstrip("/")
    if key and stt_base:
        for host, model in STT_CHAT_MODELS.items():
            if host in stt_base:
                return SummaryEndpoint(stt_base, key, model, f"{host}（語音辨識的 API 金鑰）：{model}", True)
    raise SummaryUnavailable("no_llm")


_SIZE_RE = re.compile(r"(?<![a-z0-9])(e?)(\d+(?:\.\d+)?)b(?![a-z0-9])")


def model_size_b(name: str) -> Optional[float]:
    """從模型名稱看參數量（十億）：「qwen3.5-9b」→ 9；Gemma 的「e2b」（有效 2B）也算 2；看不出來回 None。"""
    m = _SIZE_RE.search((name or "").lower())
    return float(m.group(2)) if m else None


def pick_summary_model(models: List[str], loaded: Set[str]) -> Optional[str]:
    """摘要用的模型（使用者沒指定時）。翻譯挑的是又快又小的模型，摘要要的是忠實，兩者不同：
    先在一般模型裡挑，沒有合適的才用推理模型（常只回思考）；組內順序：已載入的 ≥7B（最大）
    → 已載入、看不出大小的 → 未載入的 ≥7B（最小，載入快）→ 翻譯用的快速挑法。"""
    usable = [m for m in models if not any(x in m.lower() for x in ("embed", "whisper", "tts", "rerank"))]
    if not usable:
        return None
    plain = [m for m in usable if not is_reasoning_model(m)]
    for group in (plain, [m for m in usable if m not in plain]):
        if _has_good(group, loaded):
            return _pick_among(group, loaded)
    return _pick_among(usable, loaded)


def _pick_among(usable: List[str], loaded: Set[str]) -> Optional[str]:
    def big(m: str) -> bool:
        size = model_size_b(m)
        return size is not None and SUMMARY_MIN_B <= size <= SUMMARY_MAX_B

    on = [m for m in usable if m in loaded]
    for group, choose in (([m for m in on if big(m)], max), ([m for m in on if model_size_b(m) is None], None),
                          ([m for m in usable if big(m)], min)):
        if group:
            return choose(group, key=lambda m: model_size_b(m) or 0) if choose else group[0]
    return _pick_fast_local_model(usable, next(iter(on), None))


def is_reasoning_model(name: str) -> bool:
    return any(x in (name or "").lower() for x in REASONING_HINTS)


def _has_good(models: List[str], loaded: Set[str]) -> bool:
    """有沒有「適合摘要」的：≥7B，或已載入、看不出大小的。"""
    for m in models:
        size = model_size_b(m)
        if (size is not None and SUMMARY_MIN_B <= size <= SUMMARY_MAX_B) or (size is None and m in loaded):
            return True
    return False


def _loaded_models(base: str) -> Set[str]:
    """LM Studio（/api/v0/models 的 state）或 Ollama（/api/ps）目前載入的所有模型；查不到就空集合。"""
    reach = reachable_local_url(base)
    if reach is None:
        return set()
    root = reach[:-3] if reach.endswith("/v1") else reach
    out: Set[str] = set()
    try:
        with httpx.Client(timeout=2.5) as client:
            r = client.get(f"{root}/api/v0/models")
            if r.status_code == 200:
                out |= {d["id"] for d in r.json().get("data", []) if d.get("id") and d.get("state") == "loaded"}
            if not out:
                r = client.get(f"{root}/api/ps")
                if r.status_code == 200:
                    out |= {d.get("name") or d.get("model") for d in r.json().get("models", []) if d.get("name") or d.get("model")}
    except Exception:
        pass
    return out


def _provider_label(prov: str) -> str:
    return {"lm_studio": "LM Studio", "ollama": "Ollama", "custom": "自訂端點", "openai": "OpenAI", "gemini": "Gemini",
            "mistral": "Mistral", "groq": "Groq", "deepseek": "DeepSeek"}.get(prov, prov)


def _clock(t: float) -> str:
    t = max(0, int(t))
    return f"{t // 3600:d}:{t // 60 % 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60:02d}:{t % 60:02d}"


def transcript_lines(entries: List[SubtitleEntry]) -> List[str]:
    """一句一行：「[mm:ss] 講者：原文」（原文較準；沒有原文才用譯文）。"""
    out = []
    for e in entries:
        text = (e.original or e.translation or "").strip()
        if not text:
            continue
        who = f"{e.speaker}：" if e.speaker else ""
        out.append(f"[{_clock(e.start)}] {who}{text}")
    return out


def chunk_lines(lines: List[str], limit: int = CHUNK_CHARS) -> List[str]:
    """依字數切段，不切斷句子（單句超長才硬切）。"""
    chunks: List[str] = []
    cur: List[str] = []
    size = 0
    for line in lines:
        while len(line) > limit:
            if cur:
                chunks.append("\n".join(cur))
                cur, size = [], 0
            chunks.append(line[:limit])
            line = line[limit:]
        if size + len(line) + 1 > limit and cur:
            chunks.append("\n".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def notes_prompt(chunk: str, part: int, total: int, lang: str) -> str:
    return (
        f"以下是一場線上會議逐字稿的第 {part}/{total} 段（語音辨識結果，可能有錯字或人名錯誤）。\n"
        f"請用{lang}條列這段的重點：討論內容、做出的決定、待辦事項（誰要做什麼、期限）、還沒解決的問題。\n"
        "只根據逐字稿，不要推測或補充逐字稿沒有的內容；沒有的項目就省略。只輸出條列，不要前言。\n\n"
        f"【逐字稿】\n{chunk}"
    )


def summary_prompt(material: str, lang: str, from_notes: bool, zh: bool = True) -> str:
    src = "以下是同一場會議各段整理出的筆記" if from_notes else "以下是一場線上會議的逐字稿（語音辨識結果，可能有錯字或人名錯誤）"
    heads = "\n".join(HEADINGS_ZH if zh else HEADINGS_EN)
    todo = "「- [ ] 負責人：事項（期限）」" if zh else "「- [ ] Owner: task (due date)」"
    unknown, none = ("「未指定」", "「無」") if zh else ("「unassigned」", "「None」")
    return (
        f"{src}。請用{lang}寫會後摘要，使用 Markdown，依序包含這些標題（標題照抄）：\n{heads}\n"
        f"待辦事項寫成{todo}，負責人或期限不明就寫{unknown}。"
        f"只根據提供的內容，不要推測；某個標題沒有內容就寫{none}。不要加前言或結語。\n\n"
        f"【{'筆記' if from_notes else '逐字稿'}】\n{material}"
    )


_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_CLOSING_RE = re.compile(r"^(希望|如果您?(還)?有|如需|若有|請隨時|以上(就)?是|祝|hope |let me know|feel free|if you (have|need)|i hope)", re.I)


def strip_thinking(text: str) -> str:
    """拿掉推理模型的 <think>…</think>（也處理只剩結尾標記的情況）。"""
    text = _THINK_RE.sub("", text or "")
    if "</think>" in text.lower():
        text = text[text.lower().rindex("</think>") + len("</think>"):]
    return text.strip()


def _heading_of(line: str) -> Optional[str]:
    """這行是不是某個指定標題（「### 1. 會議重點」「**決議：**」「Action Items」都算）？是就回傳標準寫法。"""
    raw = line.strip()
    marked = raw.startswith("#") or (raw.startswith("**") and raw.rstrip("：:").endswith("**"))
    key = re.sub(r"^(#+\s*|\*\*)", "", raw).strip("* ").rstrip("：:").strip("* ")
    key = re.sub(r"^([0-9]+[.、)]|[一二三四五六七八九十]+[、.])\s*", "", key).strip().lower()
    for h in HEADINGS_ZH + HEADINGS_EN:
        name = h[3:].strip().lower()
        if key == name or (marked and len(key) <= len(name) + 6 and name in key):
            return h
    return None


def tidy_summary(text: str, zh: bool = True) -> str:
    """最後的摘要：標題統一成指定的 ##；只拿掉「明顯是客套」的前言（≤2 行、不是條列、在第一個標題前）
    與結尾客套話（小模型常加「希望對您有幫助」）。寧可留下也不刪到內容。"""
    lines = [(_heading_of(x) or x) for x in strip_thinking(text).splitlines()]
    first = next((i for i, x in enumerate(lines) if x.lstrip().startswith("#")), None)
    if first:
        lead = [x.strip() for x in lines[:first] if x.strip()]
        if len(lead) <= 2 and sum(map(len, lead)) <= 120 and not any(x.startswith(("-", "*", "+")) or x[:1].isdigit() for x in lead):
            lines = lines[first:]
    while lines and (not lines[-1].strip() or lines[-1].strip() in ("---", "***")
                     or (_CLOSING_RE.match(lines[-1].strip()) and not lines[-1].lstrip().startswith(("-", "*", "#")))):
        lines.pop()
    return "\n".join(lines).strip()


class MeetingSummarizer:
    """產生摘要（在背景執行緒呼叫）。`request` 可注入（測試用）。"""

    def __init__(self, endpoint: SummaryEndpoint, request: Optional[Callable[[SummaryEndpoint, str], str]] = None) -> None:
        self.endpoint = endpoint
        self._request = request or (lambda ep, prompt: _chat(ep, prompt, lambda: self.cancelled))
        self.cancelled = False

    def summarize(self, entries: List[SubtitleEntry], target_language: str = "zh-TW",
                  progress: Optional[Callable[[int, int], None]] = None) -> str:
        lang = LANG_NAMES.get(target_language, target_language)
        lines = transcript_lines(entries)
        if not lines:
            raise ValueError("empty_transcript")
        chunks = chunk_lines(lines)
        total = len(chunks) + (1 if len(chunks) > 1 else 0)
        if len(chunks) == 1:
            if progress:
                progress(0, 1)
            zh = target_language.startswith("zh")
            out = self._final(summary_prompt(chunks[0], lang, from_notes=False, zh=zh), zh)
            if progress:
                progress(1, 1)
            return out
        notes = []
        for i, c in enumerate(chunks, 1):
            if progress:
                progress(i - 1, total)
            notes.append(f"（第 {i} 段）\n" + self._ask(notes_prompt(c, i, len(chunks), lang)))
        material = "\n\n".join(notes)
        if len(notes) > MAX_CHUNKS or len(material) > CHUNK_CHARS * 2:
            merged = chunk_lines(notes, CHUNK_CHARS * 2)
            material = "\n\n".join(self._ask(notes_prompt(m, j, len(merged), lang)) for j, m in enumerate(merged, 1))
        if progress:
            progress(total - 1, total)
        zh = target_language.startswith("zh")
        out = self._final(summary_prompt(material, lang, from_notes=True, zh=zh), zh)
        if progress:
            progress(total, total)
        return out

    def _final(self, prompt: str, zh: bool) -> str:
        out = tidy_summary(self._ask(prompt), zh)
        if not out:
            raise RuntimeError("LLM 回傳空白內容")
        return out

    def _ask(self, prompt: str) -> str:
        if self.cancelled:
            raise SummaryCancelled("cancelled")
        out = strip_thinking(self._request(self.endpoint, prompt) or "")
        if self.cancelled:
            raise SummaryCancelled("cancelled")
        if not out:
            raise RuntimeError("LLM 回傳空白內容")
        return out


def _chat(ep: SummaryEndpoint, prompt: str, should_stop: Optional[Callable[[], bool]] = None,
          json_schema: Optional[dict] = None, max_chars: int = 0, max_s: float = 0.0) -> str:
    """串流呼叫 OpenAI 相容的 /chat/completions：每收到一段就檢查是否取消（不用等整段寫完），
    逾時只算兩段之間的空檔（長摘要不會因總時間逾時；本機第一段可等模型載入）。伺服器不串流也接受一般 JSON。"""
    base = ep.base_url.rstrip("/")
    if not ep.is_cloud:
        reach = reachable_local_url(base)
        if reach is None:
            raise httpx.ConnectError(f"本機 LLM 未開啟：{base}")
        base = reach
    headers = {"Authorization": f"Bearer {ep.api_key}"} if ep.api_key else {}
    payload = {"model": ep.model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.2, "stream": True}
    if ep.is_cloud:
        payload = cloud_models.tune_payload(base, payload, live=False)
    fmt_key = (base, ep.model)
    if fmt_key in _PLAIN_ONLY:
        payload = cloud_models.plain_payload(payload)
    if json_schema is not None and fmt_key not in _NO_JSON_FORMAT:
        # v3.47：要 JSON 的呼叫（會議助理）請伺服器照 JSON schema 產生（LM Studio／Ollama／OpenAI 相容服務都支援）
        payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "reply", "strict": True, "schema": json_schema}}
    read = CLOUD_READ_TIMEOUT_S if ep.is_cloud else LOCAL_READ_TIMEOUT_S
    parts: List[str] = []
    n_chars = 0
    t0 = time.monotonic()
    thought = False
    with httpx.Client(timeout=httpx.Timeout(read, connect=5.0)) as client:
        with client.stream("POST", f"{base}/chat/completions", headers=headers, json=payload) as r:
            if r.status_code >= 400:
                r.read()
                if "response_format" in payload and r.status_code in (400, 422) and _format_rejected(r.text):
                    _NO_JSON_FORMAT.add(fmt_key)
                    return _chat(ep, prompt, should_stop, None, max_chars, max_s)
                if ep.is_cloud and cloud_models.is_model_missing(r.status_code, r.text):
                    raise LlmApiError(cloud_models.summary_model_missing_text(ep.model), r.status_code)
                if ep.is_cloud and fmt_key not in _PLAIN_ONLY and cloud_models.is_param_error(r.status_code, r.text):
                    _PLAIN_ONLY.add(fmt_key)  # v4.0.3：不收選用參數的模型，之後都不帶
                    return _chat(ep, prompt, should_stop, json_schema, max_chars, max_s)
                raise LlmApiError(f"摘要 API 錯誤 ({r.status_code})：{r.text[:180]}", r.status_code)
            if "text/event-stream" not in r.headers.get("content-type", ""):
                r.read()
                return str(r.json()["choices"][0]["message"]["content"] or "")
            for line in r.iter_lines():
                if should_stop is not None and should_stop():
                    raise SummaryCancelled("cancelled")
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    choice = (json.loads(data).get("choices") or [{}])[0]
                except (ValueError, AttributeError):
                    continue
                delta = choice.get("delta") or choice.get("message") or {}
                piece = delta.get("content")
                if piece:
                    parts.append(piece)
                    n_chars += len(piece)
                elif delta.get("reasoning_content") or delta.get("reasoning"):
                    thought = True
                if (max_chars and n_chars > max_chars) or (max_s and time.monotonic() - t0 > max_s):
                    # v3.47：開發機 3B 模型在舊版提示下 10 分鐘以上停不下來，助理整場卡在「整理中」；離開 with 會斷線，伺服器就停
                    raise RunawayError("too long" if max_chars and n_chars > max_chars else "too slow")
    if thought and not "".join(parts).strip():
        raise NoAnswerError(NO_ANSWER_TEXT)
    return "".join(parts)


def _format_rejected(body: str) -> bool:
    """400／422 是不是因為 response_format（而不是 prompt 太長等其他原因）。"""
    low = (body or "").lower()
    return any(k in low for k in ("response_format", "json_schema", "json schema", "grammar", "structured"))


def summary_path(transcript: Path) -> Path:
    return transcript.with_name(transcript.stem + "_summary.md")


def write_summary(transcript: Path, body: str, endpoint: SummaryEndpoint, sentences: int, zh: bool = True) -> Path:
    dst = summary_path(transcript)
    when = time.strftime("%Y-%m-%d %H:%M")
    if zh:
        head = (f"# 會後摘要：{transcript.stem}\n\n> 由 {endpoint.label} 根據 {sentences} 句逐字稿自動產生（{when}）。"
                "語音辨識與 AI 都可能出錯，重要內容請對照逐字稿。\n\n")
    else:
        head = (f"# Meeting summary: {transcript.stem}\n\n> Generated by {endpoint.label} from {sentences} transcript "
                f"sentences ({when}). Speech recognition and AI can both make mistakes; check important points "
                "against the transcript.\n\n")
    dst.write_text(head + body.strip() + "\n", encoding="utf-8")
    return dst


def generate(transcript: Path, cfg: AppConfig, confirm_cloud: Callable[[SummaryEndpoint, int], bool],
             endpoint: Optional[SummaryEndpoint] = None, request=None,
             progress: Optional[Callable[[int, int], None]] = None) -> Path:
    """整個流程：讀逐字稿 → 找 LLM → （雲端先確認）→ 摘要 → 存成同名 _summary.md。"""
    entries = load_entries(transcript)
    if not any((e.original or e.translation or "").strip() for e in entries):
        raise ValueError("empty_transcript")
    ep = endpoint or resolve_endpoint(cfg)
    chars = sum(len(x) for x in transcript_lines(entries))
    if ep.is_cloud and not confirm_cloud(ep, chars):
        raise SummaryCancelled("cloud_declined")
    body = MeetingSummarizer(ep, request).summarize(entries, cfg.target_language or "zh-TW", progress)
    out = write_summary(transcript, body, ep, len(entries), zh=(cfg.target_language or "zh-TW").startswith("zh"))
    _log.info("Meeting summary written (%d sentences, %s, cloud=%s)", len(entries), ep.label, ep.is_cloud)
    return out
