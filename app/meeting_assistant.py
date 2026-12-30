"""v3.17 會議助理：會議進行中用已設定的 LLM 持續整理「重點」與「待辦」，一鍵複製到 Teams／Email。

- 只用使用者已設定的 LLM（同會後摘要 `meeting_summary.resolve_endpoint`）；雲端每場會議第一次送出前先問。
- 每句定稿 `feed()`（不輪詢、沒有計時器）：累積 `UPDATE_SENTENCES` 句新句子、距離上次整理 ≥ `MIN_GAP_S` 秒、
  沒有正在整理的，才在背景執行緒送一次「目前筆記＋新句子」，請模型回更新後的 JSON。
- 只送新句子（加上目前的筆記），長會也不會越送越多。停止翻譯時把剩下的句子再整理一次並存成 `_assistant.md`。
- log 不含會議內容。
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Callable, Dict, List, Optional
from urllib.parse import quote

from .diagnostics import get_logger
from . import meeting_summary as ms

_log = get_logger("tlt.assistant")

# v3.47（實際紀錄：失敗 15／成功 5，其中 5 次不是 JSON）：
JSON_FORMAT = True  # 請伺服器照 JSON schema 產生（伺服器不支援就自動不送）
LENIENT_PARSE = True  # 少一個欄位、別名欄位、被截斷的 JSON 都盡量讀
SHRINK_ON_CONTEXT = True  # 「prompt 太長」的錯誤 → 只送後一半句子再試一次
NOTES_SCHEMA = {
    "type": "object",
    "properties": {
        "points": {"type": "array", "items": {"type": "string"}},
        "todos": {"type": "array", "items": {
            "type": "object",
            "properties": {"task": {"type": "string"}, "owner": {"type": "string"}, "due": {"type": "string"}},
            "required": ["task", "owner", "due"], "additionalProperties": False}},
    },
    "required": ["points", "todos"],
    "additionalProperties": False,
}
_POINT_KEYS = ("points", "key_points", "keypoints", "重點", "會議重點", "会议重点")
_TODO_KEYS = ("todos", "todo", "action_items", "actions", "待辦", "待辦事項", "待办", "待办事项")


def failure_kind(exc: BaseException) -> str:
    """失敗種類（只有種類，不含內容）：http_<碼>／timeout／connect／thinking_only／cancelled／例外類別。"""
    import httpx

    if isinstance(exc, ms.LlmApiError):
        return f"http_{exc.status}" if exc.status else "http"
    if isinstance(exc, ms.NoAnswerError):
        return "thinking_only"
    if isinstance(exc, ms.RunawayError):
        return "runaway"
    if isinstance(exc, ms.SummaryCancelled):
        return "cancelled"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, (httpx.ConnectError, httpx.RemoteProtocolError)):
        return "connect"
    return type(exc).__name__


def reply_problem(reply: str) -> str:
    """模型回覆不能用的種類：empty／no_json／bad_json／missing_fields；能用回 ""。"""
    text = ms.strip_thinking(reply or "").strip()
    if not text:
        return "empty"
    if "{" not in text:
        return "no_json"
    obj = _json_object(text)
    if obj is None:
        return "bad_json"
    if _notes_lists(obj) is None:
        return "missing_fields"
    return ""


def _context_error(exc: BaseException) -> bool:
    if not isinstance(exc, ms.LlmApiError) or exc.status not in (400, 413, 422, 500):
        return False
    low = str(exc).lower()
    return any(k in low for k in ("context", "n_ctx", "too long", "too many tokens", "maximum", "exceed"))

# v3.47：一次回答的上限（只問新的重點／待辦，正常幾百字）；超過＝小模型重複迴圈或太慢 → 斷線，這次算失敗，句子留到下次
RUNAWAY_CAP = True
MAX_REPLY_CHARS = 4000
MAX_REPLY_S = 240.0
UPDATE_SENTENCES = 6  # 累積幾句新句子才整理一次
MIN_GAP_S = 45.0  # 兩次整理至少相隔（用句子進來的時間比，不用計時器）
MAX_NEW_LINES = 80  # 一次最多送幾句新句子（模型很慢、句子堆太多時只送最近的，前面的已在筆記裡就算了）
MAX_POINTS = 12  # 超過時留最近的
MAX_TODOS = 15
NEW_PER_UPDATE = 4  # 一次最多新增幾條（模型太囉嗦時不洗版）
SIMILAR = 0.72  # 跟已記下的重點這麼像就算重複
MAX_ITEM_CHARS = 120
MAILTO_MAX = 1800  # mailto 網址太長時郵件程式會截斷或打不開
NO_LLM_TEXT = ("會議助理需要一個大型語言模型，但目前沒有找到可用的：開啟 LM Studio 或 Ollama 並載入模型（資料不離開電腦），"
               "或在「設定 → 翻譯」選 OpenAI／Gemini 等並填 API 金鑰。")


@dataclass
class Todo:
    task: str
    owner: str = ""
    due: str = ""


@dataclass
class Notes:
    points: List[str] = field(default_factory=list)
    todos: List[Todo] = field(default_factory=list)

    def empty(self) -> bool:
        return not self.points and not self.todos

    def to_json(self) -> str:
        return json.dumps({"points": self.points, "todos": [t.__dict__ for t in self.todos]}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 提示與解析
# ---------------------------------------------------------------------------


def sentence_line(item) -> str:
    """SubtitleItem → 一行逐字稿（時間、講者、原文、譯文）。"""
    t = getattr(item, "t_start", 0.0) or 0.0
    clock = datetime.fromtimestamp(t).strftime("%H:%M") if t else ""
    who = (getattr(item, "speaker_name", "") or "").strip()
    orig = (getattr(item, "original", "") or "").strip()
    tr = (getattr(item, "translation", "") or "").strip()
    if not orig:
        return ""
    body = orig if not tr or tr == orig else f"{orig}（{tr}）"
    return (f"[{clock}] " if clock else "") + (f"{who}：" if who else "") + body


def build_prompt(notes: Notes, new_lines: List[str], lang: str) -> str:
    """只請模型找「新的」重點與待辦，合併、去重在本機做（`merge_notes`）。
    實測 llama-3-taiwan-8b 被要求改寫整份筆記時會把舊的丟掉（AMI ES2004a 17 分鐘後只剩 2 條重點、0 條待辦）。"""
    zh = lang.startswith("zh")
    lang_name = ms.LANG_NAMES.get(lang, lang)
    known = notes.to_json()
    if zh:
        return (
            "你是會議助理，正在會議進行中幫忙記重點。下面是「已經記下的筆記」和「剛剛的新逐字稿」。"
            "只根據新逐字稿，列出還沒記下的新內容：\n"
            f"- points：新的會議重點（決定、數字、問題、方向），最多 {NEW_PER_UPDATE} 條，每條一句話；寒暄、閒聊、重複的不要。\n"
            f"- todos：新的待辦事項，最多 {NEW_PER_UPDATE} 條，每條 {{\"task\": \"要做的事\", \"owner\": \"負責人\", \"due\": \"期限\"}}；"
            "只列有人明確說要做的事，沒講負責人或期限就留空字串，不要猜。\n"
            f"- 全部用{lang_name}寫。沒有新內容就回空陣列。\n"
            "只回 JSON，格式：{\"points\": [\"...\"], \"todos\": [{\"task\": \"...\", \"owner\": \"\", \"due\": \"\"}]}\n\n"
            f"已經記下的筆記：\n{known}\n\n剛剛的新逐字稿：\n" + "\n".join(new_lines)
        )
    return (
        "You are a meeting assistant taking notes during a live meeting. Below are the notes already taken and the newest "
        "transcript lines. Using only the new lines, list what is not in the notes yet:\n"
        f"- points: new key points (decisions, numbers, issues, direction), at most {NEW_PER_UPDATE}, one sentence each; no small talk or repeats.\n"
        f"- todos: new action items, at most {NEW_PER_UPDATE}, each {{\"task\": \"...\", \"owner\": \"...\", \"due\": \"...\"}}; only "
        "things someone clearly says will be done; leave owner/due empty if not said, never guess.\n"
        f"- Write everything in {lang_name}. Return empty lists if nothing is new.\n"
        "Reply with JSON only: {\"points\": [\"...\"], \"todos\": [{\"task\": \"...\", \"owner\": \"\", \"due\": \"\"}]}\n\n"
        f"Notes already taken:\n{known}\n\nNew transcript lines:\n" + "\n".join(new_lines)
    )


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.lower())


def _similar(a: str, b: str) -> bool:
    import difflib

    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    if na in nb or nb in na:
        return True
    return difflib.SequenceMatcher(None, na, nb).ratio() >= SIMILAR


def _too_short(text: str) -> bool:
    """半句話不算重點（實測 8B 模型會把一句拆成「無論設計有任何修改」「你都要想出解決方案」兩條）。"""
    n = _norm(text)
    if re.search(r"[㐀-鿿぀-ヿ가-힯]", n):
        return len(n) < 6
    return len(text.split()) < 3


def merge_notes(old: Notes, new: Notes) -> Notes:
    """把新找到的加到舊筆記後面：像已記下的就略過；超過上限時留最近的。"""
    points = list(old.points)
    for p in new.points[:NEW_PER_UPDATE]:
        if not any(_similar(p, q) for q in points):
            points.append(p)
    todos = list(old.todos)
    for t in new.todos[:NEW_PER_UPDATE]:
        same = next((x for x in todos if _similar(t.task, x.task)), None)
        if same is None:
            todos.append(t)
        else:  # 同一件事後來才講到負責人／期限 → 補上
            same.owner = same.owner or t.owner
            same.due = same.due or t.due
    return Notes(points[-MAX_POINTS:], todos[-MAX_TODOS:])


def _clean(text) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip().strip("-•*·").strip()
    return s[:MAX_ITEM_CHARS]


def _repair_truncated(text: str) -> Optional[dict]:
    """v3.47：模型寫到一半就停（token 上限）→ 把括號補齊再讀一次。只在 LENIENT_PARSE 時用。"""
    start = text.find("{")
    if start < 0:
        return None
    body = text[start:].rstrip().rstrip(",")
    for tail in ("", "}", "]}", "\"]}", "\"}]}", "}]}", "\"}}]}"):
        try:
            obj = json.loads(body + tail)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _notes_lists(obj: dict):
    """(points, todos) 兩個 list；格式不對回 None。LENIENT_PARSE：少一個欄位算空的、認幾個常見的別名。"""
    def pick(keys):
        for k in keys if LENIENT_PARSE else keys[:1]:
            if k in obj:
                return obj[k]
        return None

    pts, tds = pick(_POINT_KEYS), pick(_TODO_KEYS)
    if LENIENT_PARSE:
        if pts is None and tds is None:
            return None
        pts = [] if pts is None else pts
        tds = [] if tds is None else tds
    elif pts is None or tds is None:
        pts = obj.get("points", []) if pts is None else pts
        tds = obj.get("todos", []) if tds is None else tds
    if not isinstance(pts, list) or not isinstance(tds, list):
        return None
    return pts, tds


def _json_object(text: str) -> Optional[dict]:
    text = ms.strip_thinking(text or "")
    text = re.sub(r"```(?:json)?", "", text)
    found = _json_object_plain(text)
    if found is None and LENIENT_PARSE:
        found = _repair_truncated(text)
    return found


def _json_object_plain(text: str) -> Optional[dict]:
    start = text.find("{")
    while start >= 0:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start:i + 1])
                    except ValueError:
                        break
                    if isinstance(obj, dict):
                        return obj
                    break
        start = text.find("{", start + 1)
    return None


def parse_notes(reply: str) -> Optional[Notes]:
    """模型回覆 → Notes；不是要的 JSON 就回 None（呼叫端保留舊筆記）。"""
    obj = _json_object(reply)
    lists = _notes_lists(obj) if obj is not None else None
    if lists is None:
        return None
    raw_points, raw_todos = lists
    points: List[str] = []
    for p in raw_points:
        s = _clean(p.get("text", "") if isinstance(p, dict) else p)
        if s and not _too_short(s) and s.lower() not in {x.lower() for x in points}:
            points.append(s)
    todos: List[Todo] = []
    for t in raw_todos:
        if isinstance(t, dict):
            td = Todo(_clean(t.get("task", "")), _clean(t.get("owner", "")), _clean(t.get("due", "")))
        else:
            td = Todo(_clean(t))
        if td.task and td.task.lower() not in {x.task.lower() for x in todos}:
            todos.append(td)
    return Notes(points[:MAX_POINTS], todos[:MAX_TODOS])  # 這是「這次新找到的」，合併見 merge_notes


# ---------------------------------------------------------------------------
# 輸出格式
# ---------------------------------------------------------------------------


def _todo_text(t: Todo, zh: bool) -> str:
    extra = [x for x in ((f"@{t.owner}" if t.owner else ""), ((f"期限 {t.due}" if zh else f"due {t.due}") if t.due else "")) if x]
    return t.task + (f"（{'，'.join(extra)}）" if zh and extra else f" ({', '.join(extra)})" if extra else "")


def headings(zh: bool):
    return ("會議重點", "待辦事項") if zh else ("Key points", "Action items")


def as_plain(notes: Notes, zh: bool = True) -> str:
    h1, h2 = headings(zh)
    out = []
    if notes.points:
        out += [h1] + [f"• {p}" for p in notes.points] + [""]
    if notes.todos:
        out += [h2] + [f"☐ {_todo_text(t, zh)}" for t in notes.todos]
    return "\n".join(out).strip()


def as_html(notes: Notes, zh: bool = True) -> str:
    """貼到 Teams／Outlook 時保留粗體標題與項目符號。"""
    h1, h2 = headings(zh)
    parts = []
    if notes.points:
        parts.append(f"<p><b>{escape(h1)}</b></p><ul>" + "".join(f"<li>{escape(p)}</li>" for p in notes.points) + "</ul>")
    if notes.todos:
        parts.append(f"<p><b>{escape(h2)}</b></p><ul>" + "".join(f"<li>☐ {escape(_todo_text(t, zh))}</li>" for t in notes.todos) + "</ul>")
    return "".join(parts)


def as_markdown(notes: Notes, zh: bool = True, title: str = "") -> str:
    h1, h2 = headings(zh)
    out = [f"# {title}", ""] if title else []
    if notes.points:
        out += [f"## {h1}"] + [f"- {p}" for p in notes.points] + [""]
    if notes.todos:
        out += [f"## {h2}"] + [f"- [ ] {_todo_text(t, zh)}" for t in notes.todos] + [""]
    return "\n".join(out).rstrip() + "\n"


def email_subject(zh: bool = True, when: Optional[datetime] = None) -> str:
    d = (when or datetime.now()).strftime("%Y-%m-%d")
    return f"會議重點與待辦（{d}）" if zh else f"Meeting notes and action items ({d})"


def mailto_url(subject: str, body: str) -> tuple:
    """回傳 (網址, 內文是否完整放進去)。太長時只放主旨，內文要使用者從剪貼簿貼上。"""
    url = f"mailto:?subject={quote(subject)}&body={quote(body)}"
    if len(url) <= MAILTO_MAX:
        return url, True
    return f"mailto:?subject={quote(subject)}", False


def assistant_path(transcript: Path) -> Path:
    return transcript.with_name(transcript.stem + "_assistant.md")


# ---------------------------------------------------------------------------
# 會議中整理
# ---------------------------------------------------------------------------


class LiveAssistant:
    """餵句子、達門檻才在背景整理。所有回呼可能在背景執行緒呼叫，UI 端要自己轉回主執行緒。"""

    def __init__(self, resolve: Callable[[], ms.SummaryEndpoint], lang: Callable[[], str],
                 request: Optional[Callable[[ms.SummaryEndpoint, str], str]] = None,
                 confirm_cloud: Optional[Callable[[ms.SummaryEndpoint], bool]] = None,
                 on_update: Optional[Callable[["LiveAssistant"], None]] = None,
                 clock: Callable[[], float] = time.time,
                 run_blocking: Optional[Callable[[Callable[[], ms.SummaryEndpoint]], ms.SummaryEndpoint]] = None) -> None:
        self._resolve = resolve
        self._run_blocking = run_blocking or (lambda fn: fn())  # v3.18：視窗傳入 ui_async.run_off_ui，找 LLM 不卡畫面
        self._lang = lang
        self._request = request or (lambda ep, prompt: ms._chat(ep, prompt, lambda: self._cancel,
                                                                 NOTES_SCHEMA if JSON_FORMAT else None,
                                                                 *((MAX_REPLY_CHARS, MAX_REPLY_S) if RUNAWAY_CAP else ())))
        self.failures: Dict[str, int] = {}  # v3.47：失敗種類 → 次數（只有種類）
        self.successes = 0
        self._confirm_cloud = confirm_cloud or (lambda ep: False)
        self._on_update = on_update or (lambda a: None)
        self._clock = clock
        self._lock = threading.Lock()
        self.enabled = False
        self.notes = Notes()
        self.pending: List[str] = []
        self._skipped = 0  # 超過 MAX_NEW_LINES 被丟掉、沒送出的句數（只記在 log）
        self.status = ""
        self.endpoint: Optional[ms.SummaryEndpoint] = None
        self.updated_at = 0.0
        self.updates = 0
        self._last_start = -1e9
        self._busy = False
        self._cancel = False
        self._cloud_ok: Optional[bool] = None  # 這場會議是否同意送雲端（None＝還沒問）
        self.thread: Optional[threading.Thread] = None

    # -- 狀態 --------------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._busy

    def enable(self, on: bool) -> str:
        """打開／關掉。打開時找 LLM；找不到回傳原因（空字串＝可以用）。"""
        if not on:
            self.enabled = False
            self._set_status("已暫停")
            return ""
        try:
            self.endpoint = self._run_blocking(self._resolve)
        except Exception as exc:  # 沒有可用的 LLM、查模型清單失敗
            if not isinstance(exc, ms.SummaryUnavailable):
                _log.warning("Assistant endpoint lookup failed: %s", type(exc).__name__)
            self.enabled = False
            self._set_status(NO_LLM_TEXT)
            return NO_LLM_TEXT
        if self._cloud_ok is False:
            # v3.22：使用者再勾一次就是要開 → 重新問（以前記住「不同意」，這場會議之後再也勾不起來）
            self._cloud_ok = None
        if self.endpoint.is_cloud and not self._cloud_allowed():
            self.enabled = False
            self._set_status("沒有同意送到雲端，會議助理沒有開")
            return self.status
        self.enabled = True
        self._set_status(f"會議中整理中（{self.endpoint.label}）")
        return ""

    def reset(self) -> None:
        """新的一場會議：清掉筆記與累積的句子；開著且用雲端時這場要重新問一次。"""
        with self._lock:
            self.notes = Notes()
            self.pending = []
            self._skipped = 0
            self.updated_at = 0.0
            self.updates = 0
            self._last_start = -1e9
            self._cloud_ok = None
            self._cancel = False
        if self.enabled and self.endpoint is not None and self.endpoint.is_cloud and not self._cloud_allowed():
            self.enabled = False
            self._set_status("這場會議沒有同意送到雲端，會議助理沒有開")
        else:
            self._set_status(self.status)

    def _cloud_allowed(self) -> bool:
        if self._cloud_ok is None:
            self._cloud_ok = bool(self._confirm_cloud(self.endpoint))
        return self._cloud_ok

    def _set_status(self, text: str) -> None:
        self.status = text
        try:
            self._on_update(self)
        except Exception:
            _log.exception("Assistant update callback failed")

    # -- 餵句子 ------------------------------------------------------------
    def feed(self, item) -> bool:
        """每句定稿呼叫；達門檻時開始整理並回傳 True。"""
        line = sentence_line(item)
        if not line:
            return False
        with self._lock:
            self.pending.append(line)
            if len(self.pending) > MAX_NEW_LINES:  # v3.18：只會送最近 MAX_NEW_LINES 句，更早的不留（4 小時會議沒開助理時不一直長）
                self._skipped += len(self.pending) - MAX_NEW_LINES
                del self.pending[:-MAX_NEW_LINES]
        if not self.enabled:
            return False
        with self._lock:
            ready = (len(self.pending) >= UPDATE_SENTENCES and not self._busy
                     and self._clock() - self._last_start >= MIN_GAP_S)
        return self._start() if ready else False

    def update_now(self) -> bool:
        """「立即整理」按鈕：有新句子就整理（不看門檻）。"""
        if not self.enabled or self._busy or not self.pending:
            return False
        return self._start()

    def finish(self) -> Optional[threading.Thread]:
        """停止翻譯：剩下的句子再整理一次（背景）；回傳執行緒讓呼叫端可以等。"""
        if self.enabled and self.pending and not self._busy:
            self._start()
        return self.thread

    def _start(self) -> bool:
        with self._lock:
            if self._busy:
                return False
            lines = self.pending[-MAX_NEW_LINES:]
            dropped = len(self.pending) - len(lines) + self._skipped
            self.pending = []
            self._skipped = 0
            self._busy = True
            self._last_start = self._clock()
            notes = self.notes
        ep = self.endpoint
        lang = self._lang() or "zh-TW"
        self._set_status("整理中…")

        def work() -> None:
            t0 = time.time()
            ok = False
            model = (ep.model if ep is not None else "")[:60]
            try:
                try:
                    reply = self._request(ep, build_prompt(notes, lines, lang))
                except Exception as exc:  # noqa: BLE001
                    if not (SHRINK_ON_CONTEXT and _context_error(exc) and len(lines) > 4):
                        raise
                    _log.info("Assistant: prompt too long for %s, retrying with the last %d lines", model, len(lines) // 2)
                    reply = self._request(ep, build_prompt(notes, lines[-(len(lines) // 2):], lang))
                new = parse_notes(reply)
                if new is None:
                    kind = reply_problem(reply) or "unreadable"
                    with self._lock:
                        self.failures[kind] = self.failures.get(kind, 0) + 1
                    _log.warning("Assistant update failed: kind=%s, model=%s (%d chars)", kind, model, len(reply or ""))
                    self.status = "這次整理失敗（模型沒有照格式回答），下次會再試"
                else:
                    with self._lock:
                        self.successes += 1
                    with self._lock:
                        self.notes = merge_notes(self.notes, new)
                        self.updated_at = time.time()
                        self.updates += 1
                    ok = True
                    self.status = f"{datetime.now().strftime('%H:%M')} 更新（{ep.label}）"
                _log.info("Assistant update: %d lines (%d skipped), %.1fs, ok=%s, cloud=%s, points=%d, todos=%d",
                          len(lines), dropped, time.time() - t0, ok, ep.is_cloud, len(self.notes.points), len(self.notes.todos))
            except Exception as exc:
                kind = failure_kind(exc)
                with self._lock:
                    self.failures[kind] = self.failures.get(kind, 0) + 1
                _log.warning("Assistant update failed: kind=%s, model=%s", kind, model)
                self.status = f"這次整理失敗（{type(exc).__name__}），下次會再試"
                with self._lock:  # 句子放回去，下次一起整理
                    self.pending = lines + self.pending
            finally:
                self._busy = False
                self._set_status(self.status)

        self.thread = threading.Thread(target=work, name="MeetingAssistant", daemon=True)
        self.thread.start()
        return True

    def save(self, transcript: Optional[Path]) -> Optional[Path]:
        if transcript is None or self.notes.empty():
            return None
        zh = (self._lang() or "zh-TW").startswith("zh")
        path = assistant_path(transcript)
        title = ("會議重點與待辦（會議助理）" if zh else "Meeting notes (meeting assistant)")
        src = f"\n> {'模型' if zh else 'Model'}：{self.endpoint.label if self.endpoint else ''}\n"
        path.write_text(as_markdown(self.notes, zh, title) + src, encoding="utf-8")
        return path
