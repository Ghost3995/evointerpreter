"""v3.15 會後校對（選用，併在「📝 會後摘要…」裡）：用使用者已設定的 LLM 找出聽錯／翻錯的句子，使用者勾選後記進糾正記憶。

- 句子來源：這場會議的逐字稿 jsonl；會議中右鍵 👎 的句子（`{"event":"mark"}`）一定校對，也可選「其他句子也檢查」。
- 只用 `meeting_summary.resolve_endpoint()` 找到的 LLM（跟會後摘要同一套，沒有就不提供）；雲端照樣先問。
- 只列明確的錯誤；結果視窗預設只勾使用者標過 👎 的句子，其餘要自己勾。套用 → `LearnedMemory.propose()` → `learn()`。
- log 不寫會議內容。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import i18n, window_memory
from . import meeting_summary as ms
from .diagnostics import get_logger
from .learning import Change, LearnedMemory

_log = get_logger("tlt.proofread")

BATCH = 12
CONTEXT_LINES = 3
MAX_ALL = 200  # 「其他句子也檢查」最多送幾句（含標記的）


@dataclass
class ProofItem:
    idx: int
    utt: int
    original: str
    translation: str
    mark: str = ""  # "down"／"up"／""


@dataclass
class ProofFix:
    item: ProofItem
    original: str
    translation: str
    reason: str = ""


def load_items(path: Path) -> List[ProofItem]:
    """逐字稿 jsonl → 句子（照順序）＋右鍵標記；舊版沒有 utt 的句子用原文對標記。"""
    path = Path(path)
    if path.suffix.lower() != ".jsonl":
        return [ProofItem(i, -1, e.original, e.translation) for i, e in enumerate(ms.load_entries(path))]
    items: List[ProofItem] = []
    marks_utt: Dict[int, str] = {}
    marks_text: Dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            d = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(d, dict):
            continue
        if d.get("event") == "mark":
            r = str(d.get("rating") or "")
            if d.get("utt") is not None:
                marks_utt[int(d["utt"])] = r
            if d.get("original"):
                marks_text[str(d["original"]).strip()] = r
            continue
        if d.get("event") or not (d.get("original") or d.get("translation")):
            continue
        items.append(ProofItem(len(items), int(d.get("utt", -1)), str(d.get("original") or ""), str(d.get("translation") or "")))
    for it in items:
        it.mark = marks_utt.get(it.utt, "") if it.utt >= 0 and it.utt in marks_utt else marks_text.get(it.original.strip(), "")
    return items


def marked_count(items: List[ProofItem]) -> int:
    return sum(1 for it in items if it.mark == "down")


def select(items: List[ProofItem], include_all: bool) -> List[ProofItem]:
    down = [it for it in items if it.mark == "down"]
    if not include_all:
        return down
    rest = [it for it in items if it.mark != "down" and (it.original.strip() or it.translation.strip())]
    return sorted(down + rest[: max(0, MAX_ALL - len(down))], key=lambda it: it.idx)


def build_prompt(batch: List[ProofItem], all_items: List[ProofItem], lang: str) -> str:
    ctx_idx = sorted({j for it in batch for j in range(max(0, it.idx - CONTEXT_LINES), it.idx)} - {it.idx for it in batch})
    ctx = "\n".join(f"- {all_items[j].original}" for j in ctx_idx if j < len(all_items) and all_items[j].original)
    body = "\n".join(f"[{it.idx}] 原文：{it.original}\n     譯文：{it.translation}" for it in batch)
    return (
        "你是會議逐字稿的校對員。下面的「原文」來自語音辨識（可能聽錯字、專有名詞拼錯），"
        f"「譯文」是機器翻成{lang}的結果（可能翻錯或不通順）。\n"
        "只修正明確的錯誤，沒有錯的句子不要列出；不要改寫語氣或風格，不要補充原文沒有的內容。\n"
        '只輸出 JSON 陣列，例如 [{"id": 12, "original": "改好的原文", "translation": "改好的譯文", "reason": "簡短原因"}]；'
        "沒有要改的就輸出 []。\n\n"
        + (f"前文（參考用，不用校對）：\n{ctx}\n\n" if ctx else "")
        + f"要校對的句子：\n{body}\n"
    )


def parse_reply(text: str, batch: List[ProofItem]) -> List[ProofFix]:
    text = ms.strip_thinking(text or "")
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return []
    by_id = {it.idx: it for it in batch}
    out: List[ProofFix] = []
    for d in data if isinstance(data, list) else []:
        if not isinstance(d, dict):
            continue
        try:
            it = by_id.get(int(d.get("id")))
        except (TypeError, ValueError):
            continue
        if it is None:
            continue
        o = str(d.get("original") or it.original).strip()
        t = str(d.get("translation") or it.translation).strip()
        if o == it.original.strip() and t == it.translation.strip():
            continue
        if len(o) > max(40, 3 * len(it.original)) or len(t) > max(40, 3 * len(it.translation)):
            continue  # 回了一大段解說，不是校對
        out.append(ProofFix(it, o, t, str(d.get("reason") or "").strip()[:80]))
    return out


class Proofreader:
    """在背景執行緒呼叫；`request(endpoint, prompt)` 可注入（測試用）。"""

    def __init__(self, endpoint: ms.SummaryEndpoint, request: Optional[Callable[[ms.SummaryEndpoint, str], str]] = None) -> None:
        self.endpoint = endpoint
        self._request = request or (lambda ep, prompt: ms._chat(ep, prompt, lambda: self.cancelled))
        self.cancelled = False

    def run(self, picked: List[ProofItem], all_items: List[ProofItem], lang: str = "繁體中文",
            progress: Optional[Callable[[int, int], None]] = None) -> List[ProofFix]:
        fixes: List[ProofFix] = []
        batches = [picked[i:i + BATCH] for i in range(0, len(picked), BATCH)]
        for n, b in enumerate(batches):
            if self.cancelled:
                raise ms.SummaryCancelled("cancelled")
            if progress:
                progress(n, len(batches))
            fixes.extend(parse_reply(self._request(self.endpoint, build_prompt(b, all_items, lang)) or "", b))
        if progress:
            progress(len(batches), len(batches))
        return fixes


def prompt_chars(picked: List[ProofItem], all_items: List[ProofItem]) -> int:
    return sum(len(build_prompt(picked[i:i + BATCH], all_items, "")) for i in range(0, len(picked), BATCH))


def proofread_path(transcript: Path) -> Path:
    return transcript.with_name(transcript.stem + "_proofread.md")


def write_report(transcript: Path, fixes: List[ProofFix], endpoint: ms.SummaryEndpoint, checked: int) -> Path:
    dst = proofread_path(transcript)
    when = time.strftime("%Y-%m-%d %H:%M")
    z = i18n.pick
    lines = ["# " + z("會後校對：", "Proofreading: ") + transcript.stem, "",
             "> " + z(f"由 {endpoint.label} 檢查 {checked} 句（{when}）；AI 也可能出錯，套用前請確認。",
                      f"{checked} sentences checked by {endpoint.label} ({when}). AI can be wrong; check before applying."), ""]
    if not fixes:
        lines.append(z("沒有找到明確的錯誤。", "No clear mistakes were found."))
    for f in fixes:
        tag = "👎 " if f.item.mark == "down" else ""
        lines += [f"## {tag}" + z(f"第 {f.item.idx + 1} 句", f"Sentence {f.item.idx + 1}"),
                  z("- 原文：", "- Original: ") + f.item.original, z("- 改成：", "- Corrected: ") + f.original,
                  z("- 譯文：", "- Translation: ") + f.item.translation, z("- 改成：", "- Corrected: ") + f.translation]
        lines += ([z("- 原因：", "- Reason: ") + f.reason] if f.reason else []) + [""]
    dst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dst


def learn_fixes(memory: LearnedMemory, fixes: List[ProofFix]) -> int:
    changes: List[Change] = []
    for f in fixes:
        changes += LearnedMemory.propose(f.item.original, f.original, f.item.translation, f.translation)
    return memory.learn(changes) if changes else 0


class ProofreadDialog(QDialog):
    """校對結果：每列一個建議，預設只勾使用者標過 👎 的句子；「套用並記住」→ 糾正記憶。"""

    def __init__(self, fixes: List[ProofFix], memory: LearnedMemory, stylesheet: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self._fixes = fixes
        self._mem = memory
        self.learned = 0
        self.setWindowTitle("會後校對")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if stylesheet:
            self.setStyleSheet(stylesheet)
        self.resize(860, 480)
        root = QVBoxLayout(self)
        info = QLabel("AI 找到下面這些可能聽錯／翻錯的句子。勾選要記住的（預設只勾你會議中標 👎 的），"
                      "EI 之後會自動套用；只存在這台電腦。")
        info.setWordWrap(True)
        root.addWidget(info)
        self.tbl = QTableWidget(len(fixes), 4)
        self.tbl.setHorizontalHeaderLabels(["記住", "原文 → 改成", "譯文 → 改成", "原因"])
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.setWordWrap(True)
        self.checks: List[QCheckBox] = []
        for r, f in enumerate(fixes):
            chk = QCheckBox("👎" if f.item.mark == "down" else "")
            chk.setChecked(f.item.mark == "down")
            self.checks.append(chk)
            self.tbl.setCellWidget(r, 0, chk)
            self.tbl.setItem(r, 1, QTableWidgetItem(f"{f.item.original}\n→ {f.original}" if f.original != f.item.original else f.item.original))
            self.tbl.setItem(r, 2, QTableWidgetItem(f"{f.item.translation}\n→ {f.translation}" if f.translation != f.item.translation else f.item.translation))
            self.tbl.setItem(r, 3, QTableWidgetItem(f.reason))
        self.tbl.resizeRowsToContents()
        root.addWidget(self.tbl, 1)
        row = QHBoxLayout()
        btn_all = QPushButton("全選")
        btn_all.clicked.connect(lambda: [c.setChecked(True) for c in self.checks])
        self.btn_ok = QPushButton("套用並記住")
        self.btn_ok.setObjectName("okBtn")
        btn_cancel = QPushButton("不用了")
        row.addWidget(btn_all)
        row.addStretch(1)
        row.addWidget(btn_cancel)
        row.addWidget(self.btn_ok)
        root.addLayout(row)
        btn_cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self._apply)

    def chosen(self) -> List[ProofFix]:
        return [f for f, c in zip(self._fixes, self.checks) if c.isChecked()]

    def _apply(self) -> None:
        self.learned = learn_fixes(self._mem, self.chosen())
        _log.info("Proofread: learned %d corrections from %d chosen fixes", self.learned, len(self.chosen()))
        self.accept()


class ProofOptionsDialog(QDialog):
    """有右鍵 👎 標記的逐字稿：先問要摘要、校對哪些。"""

    def __init__(self, marked: int, total: int, stylesheet: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        window_memory.track(self)  # v3.37 U35：使用者移動或拉大小過就記住
        self.setWindowTitle("會後摘要")
        if stylesheet:
            self.setStyleSheet(stylesheet)
        root = QVBoxLayout(self)
        self.chk_summary = QCheckBox("產生會議摘要")
        self.chk_summary.setChecked(True)
        self.chk_marked = QCheckBox(f"校對：檢查我會議中標 👎 的 {marked} 句")
        self.chk_marked.setChecked(True)
        self.chk_all = QCheckBox(f"其他句子也一起檢查（共 {min(total, MAX_ALL)} 句，比較久）")
        for w in (self.chk_summary, self.chk_marked, self.chk_all):
            root.addWidget(w)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        self.btn_ok = QPushButton("開始")
        self.btn_ok.setObjectName("okBtn")
        row.addWidget(cancel)
        row.addWidget(self.btn_ok)
        root.addLayout(row)
        cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self.accept)
        for w in (self.chk_summary, self.chk_marked, self.chk_all):
            w.toggled.connect(self._sync)

    def _sync(self) -> None:
        self.btn_ok.setEnabled(self.chk_summary.isChecked() or self.chk_marked.isChecked() or self.chk_all.isChecked())

    def choice(self) -> tuple:
        scope = "all" if self.chk_all.isChecked() else ("marked" if self.chk_marked.isChecked() else "none")
        return self.chk_summary.isChecked(), scope
