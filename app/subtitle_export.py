"""逐字稿轉字幕檔（.srt / .ass）。

來源：
- `teams_transcript_*.jsonl`（v3.2.0 起每場會議自動寫出，含每句實際語音起訖時間，最精準）
- `teams_transcript_*.txt`（舊版逐字稿，只有每句的時鐘時間；結束時間以下一句開始時間推估）

時間軸以該場第一句開始為 00:00:00。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List

from . import bidi

MODES = ("bilingual", "translation", "original")
MIN_DURATION_S = 1.2
MAX_TXT_DURATION_S = 6.0
GAP_S = 0.05

_TXT_HEAD_RE = re.compile(r"^\[(\d{1,2}):(\d{2}):(\d{2})\](?:\s*【([^】]*)】)?\s*\(([^)]*)\)\s?(.*)$")


@dataclass
class SubtitleEntry:
    start: float
    end: float
    original: str
    translation: str
    speaker: str = ""
    language: str = ""


def _finalize_timeline(entries: List[SubtitleEntry], estimated: bool) -> List[SubtitleEntry]:
    entries = [e for e in entries if (e.original or e.translation).strip()]
    entries.sort(key=lambda e: e.start)
    if not entries:
        return entries
    base = entries[0].start
    for e in entries:
        e.start = round(e.start - base, 3)
        e.end = round(e.end - base, 3)
    for i, e in enumerate(entries):
        nxt = entries[i + 1].start if i + 1 < len(entries) else None
        if estimated:
            e.end = e.start + MAX_TXT_DURATION_S if nxt is None else min(nxt - GAP_S, e.start + MAX_TXT_DURATION_S)
        e.end = max(e.end, e.start + MIN_DURATION_S)
        # 不與下一句重疊優先於最短顯示時間；只有兩句幾乎同時開始時才保留 0.1 秒
        if nxt is not None and e.end > nxt - GAP_S:
            e.end = max(e.start + 0.1, nxt - GAP_S)
        e.end = round(e.end, 3)
    return entries


def _load_jsonl(path: Path) -> List[SubtitleEntry]:
    out: List[SubtitleEntry] = []
    ids: List[str] = []
    alias: dict = {}  # v3.11：語者合併（被併掉的 id → 併入的 id）
    names: dict = {}  # v3.11：語者 id → 最後的名字（改名、Teams 綁名、合併）
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("event") == "speaker":
            sid = str(d.get("speaker_id") or "")
            if sid and d.get("merged_into"):
                alias[sid] = str(d["merged_into"])
            if sid and d.get("name"):
                names[str(d.get("merged_into") or sid)] = str(d["name"])
            continue
        if d.get("event"):
            continue  # v3.15 右鍵 👍／👎 標記等事件
        t0 = float(d.get("t_start") or 0.0)
        t1 = float(d.get("t_end") or 0.0)
        if t0 <= 0:
            continue
        out.append(
            SubtitleEntry(
                start=t0,
                end=t1 if t1 > t0 else t0,
                original=str(d.get("original") or ""),
                translation=str(d.get("translation") or ""),
                speaker=str(d.get("speaker") or ""),
                language=str(d.get("language") or ""),
            )
        )
        ids.append(str(d.get("speaker_id") or ""))

    def final_id(sid: str) -> str:
        for _ in range(64):
            if sid not in alias:
                break
            sid = alias[sid]
        return sid

    for e, sid in zip(out, ids):
        if sid:
            nm = names.get(final_id(sid))
            if nm:
                e.speaker = nm
    return _finalize_timeline(out, estimated=False)


def _load_txt(path: Path) -> List[SubtitleEntry]:
    out: List[SubtitleEntry] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    day_offset = 0.0
    prev_clock = -1.0
    i = 0
    while i < len(lines):
        m = _TXT_HEAD_RE.match(lines[i].strip())
        if not m:
            i += 1
            continue
        hh, mm, ss, spk, lang, orig = m.groups()
        clock = int(hh) * 3600 + int(mm) * 60 + int(ss)
        if prev_clock >= 0 and clock + 3600 < prev_clock:  # 跨午夜
            day_offset += 86400.0
        prev_clock = clock
        trans = ""
        if i + 1 < len(lines) and lines[i + 1].startswith("->"):
            trans = lines[i + 1][2:].strip()
            i += 1
        t = clock + day_offset
        out.append(SubtitleEntry(start=t, end=t, original=orig.strip(), translation=trans, speaker=(spk or "").strip(), language=lang.strip()))
        i += 1
    return _finalize_timeline(out, estimated=True)


def load_entries(path: Path) -> List[SubtitleEntry]:
    path = Path(path)
    if path.suffix.lower() == ".jsonl":
        return _load_jsonl(path)
    if path.suffix.lower() == ".txt":
        return _load_txt(path)
    raise ValueError(f"不支援的逐字稿格式：{path.suffix}（請選擇 .jsonl 或 .txt）")


def same_text(a: str, b: str) -> bool:
    """原文與譯文實質相同（同語言不翻譯，v3.9.0）：忽略空白比較。"""
    return "".join((a or "").split()) == "".join((b or "").split())


def _lines_for(e: SubtitleEntry, mode: str, include_speaker: bool) -> List[str]:
    tr = e.translation.strip()
    orig = e.original.strip()
    if mode == "translation":
        lines = [tr or orig]
    elif mode == "original":
        lines = [orig or tr]
    elif same_text(tr, orig):
        lines = [orig] if orig else []
    else:
        lines = [x for x in (tr, orig) if x]
    if include_speaker and e.speaker and lines:
        # 阿拉伯文：名字後面加一個看不見的 RLM，不然英文名字會跟句首的英文品牌名黏在一起、括號也亂掉（用 libass 畫出來看到的）
        lines[0] = f"【{e.speaker}】{bidi.RLM if bidi.is_rtl(lines[0]) else ''}{lines[0]}"
    return [bidi.wrap_line(x) for x in lines]  # v4.0.11 阿拉伯文：標點和講者名要在對的那一邊


def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(entries: List[SubtitleEntry], mode: str = "bilingual", include_speaker: bool = True) -> str:
    if mode not in MODES:
        raise ValueError(mode)
    blocks = []
    for n, e in enumerate(entries, 1):
        text = "\n".join(_lines_for(e, mode, include_speaker))
        blocks.append(f"{n}\n{_srt_time(e.start)} --> {_srt_time(e.end)}\n{text}\n")
    return "\n".join(blocks)


def _ass_time(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(s: str) -> str:
    # ASS 以 { } 標記覆寫標籤、\N 為換行；文字中的這些字元需轉義以免被誤解析
    return s.replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\r", "").replace("\n", " ")


def to_ass(
    entries: List[SubtitleEntry],
    mode: str = "bilingual",
    include_speaker: bool = True,
    font_family: str = "Microsoft JhengHei UI",
) -> str:
    if mode not in MODES:
        raise ValueError(mode)
    font = font_family or "Microsoft JhengHei UI"
    header = (
        "[Script Info]\n"
        "; Generated by EvoInterpreter\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1920\n"
        "PlayResY: 1080\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Translation,{font},64,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,60,60,60,1\n"
        f"Style: Original,{font},44,&H00D0D0D0,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,1,2,60,60,60,1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events = []
    for e in entries:
        lines = [_ass_escape(x) for x in _lines_for(e, mode, include_speaker)]
        if not lines:
            continue
        style = "Original" if mode == "original" else "Translation"
        if mode == "bilingual" and len(lines) == 2:
            text = lines[0] + "\\N{\\rOriginal}" + lines[1]
        else:
            text = "\\N".join(lines)
        name = _ass_escape(e.speaker).replace(",", "，")
        events.append(f"Dialogue: 0,{_ass_time(e.start)},{_ass_time(e.end)},{style},{name},0,0,0,,{text}")
    return header + "\n".join(events) + ("\n" if events else "")


def export_file(src: Path, dst: Path, mode: str = "bilingual", include_speaker: bool = True, font_family: str = "") -> int:
    """將逐字稿匯出為 dst（依副檔名決定 .srt / .ass），回傳字幕句數。"""
    entries = load_entries(Path(src))
    dst = Path(dst)
    if dst.suffix.lower() == ".srt":
        content = to_srt(entries, mode, include_speaker)
        # 加 BOM 讓舊版播放器（PotPlayer 等）正確辨識 UTF-8 中文
        dst.write_text(content, encoding="utf-8-sig")
    elif dst.suffix.lower() == ".ass":
        dst.write_text(to_ass(entries, mode, include_speaker, font_family), encoding="utf-8-sig")
    else:
        raise ValueError(f"不支援的輸出格式：{dst.suffix}")
    return len(entries)
