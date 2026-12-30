"""回報問題：診斷摘要、log 遮蔽、GitHub Issue 預填網址與「回報包 .zip」。

隱私原則（所有自動附上的內容都先經 sanitize_text）：
- 不含 API Key／token／組織 ID、Email、Windows 使用者名稱與電腦名稱、含使用者名稱的檔案路徑；
- 不含鎖定視窗標題（可能是私人影片／會議名稱）與講話內容（逐字稿、被丟棄的句子）；
- 使用者自己填寫的描述原樣保留；送出前回報視窗可預覽全部內容。
"""
from __future__ import annotations

import os
import platform
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode

from . import i18n, perf
from .config import APP_VERSION, PROJECT_REPO, USER_DATA_DIR, AppConfig

_ISSUE_URL_MAX = 7500  # GitHub 對過長的 new-issue 網址會回 414，保留餘裕
LOG_TAIL_LINES = {"translator.log": 300, "crash_native.log": 120, "hang_watchdog.log": 120, "perf.jsonl": 20}  # v3.45 效能自我檢查（只有數字）
REPORT_TYPES = (("bug", "錯誤回報"), ("idea", "功能建議"), ("other", "其他"))


# --------------------------------------------------------------------------- 遮蔽
def _sanitize_rules() -> List[Tuple[re.Pattern, str]]:
    folder: List[Tuple[re.Pattern, str]] = [
        # v4.0.3（#114）：帳號資料夾可以有空格（例如「Mei Ling」）。後面還有路徑時遮到下一個分隔符號為止，以前只遮到空格
        (re.compile(r"(?i)([A-Z]:[\\/]+Users[\\/]+)[^\\/\r\n\"'<>|:*?]+(?=[\\/])"), r"\1<user>"),
        (re.compile(r"(?i)(/[a-z]/Users/)[^/\r\n\"'<>|:*?]+(?=/)"), r"\1<user>"),
    ]
    rules: List[Tuple[re.Pattern, str]] = [
        # 金鑰／token／組織 ID
        (re.compile(r"(sk-|gsk_|ghp_|gho_|ghs_|github_pat_|AIza|xox[abp]-)[A-Za-z0-9_\-]{8,}"), "<key>"),
        (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]+"), "Bearer <key>"),
        (re.compile(r"(?i)((?:api[_-]?key|token|secret|password|authorization)[\"']?\s*[:=]\s*[\"']?)[^\"',\s}]+"), r"\1<key>"),
        (re.compile(r"\borg_[A-Za-z0-9]{6,}"), "org_<id>"),
        # Email
        (re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"), "<email>"),
        # 含使用者名稱的路徑
        (re.compile(r"(?i)([A-Z]:[\\/]+Users[\\/]+)(?!<user>)[^\\/\s\"'<>|:]+"), r"\1<user>"),
        (re.compile(r"(?i)(/[a-z]/Users/)(?!<user>)[^/\s\"']+"), r"\1<user>"),
        # 會帶出視窗標題或講話內容的 log 訊息
        (re.compile(r"(Restored last source \([^)]*\): [^|\n]*\|).*"), r"\1 <window title>"),
        (re.compile(r"(dropped utterance \S+:).*"), r"\1 <speech>"),
        (re.compile(r"(已自動鎖回上次來源（[^）]*）：).*"), r"\1<window title>"),
    ]
    names = {(os.environ.get("USERNAME") or "").strip(): "<user>", Path(os.environ.get("USERPROFILE") or "x").name: "<user>",
             (os.environ.get("COMPUTERNAME") or "").strip(): "<pc>"}  # 帳號名稱和資料夾名稱不一定一樣（改過名、Microsoft 帳號）
    known = [(re.compile(r"(?<![A-Za-z0-9])" + re.escape(val) + r"(?![A-Za-z0-9])", re.I), tag)
             for val, tag in sorted(names.items(), key=lambda kv: -len(kv[0]))  # 長的先遮：「Mei Ling」在「Mei」之前
             if len(val) >= 3 or (val and not val.isascii())]
    return folder + known + rules


def sanitize_text(text: str) -> str:
    """遮蔽金鑰、Email、使用者／電腦名稱、使用者路徑、視窗標題與講話內容。"""
    if not text:
        return text
    for pat, rep in _sanitize_rules():
        text = pat.sub(rep, text)
    return text


# --------------------------------------------------------------------------- 診斷與 log
def build_diagnostics(cfg: AppConfig, backend_label: str = "", hw: Optional[perf.HardwareInfo] = None) -> str:
    hw = hw or perf.detect_hardware()
    try:
        wv = sys.getwindowsversion()
        # platform.release() 在 Windows 11 仍回報 "10"；以組建號 22000 判斷
        rel = "11" if wv.major == 10 and wv.build >= 22000 else platform.release()
        win = f"Windows {rel} (build {wv.build})"
    except Exception:
        win = platform.platform()
    plan = perf.thread_plan(cfg)
    frozen = bool(getattr(sys, "frozen", False))
    lines = [
        _z(f"- 版本：EvoInterpreter v{APP_VERSION}（{'安裝版' if frozen else '開發版'}）", f"- Version: EvoInterpreter v{APP_VERSION} ({'installed' if frozen else 'source'})"),
        _z(f"- 系統：{win}", f"- System: {win}"),
        _z(f"- 硬體：{hw.summary()}", f"- Hardware: {i18n.t(hw.summary())}"),
        _z(f"- 效能 Profile：{cfg.perf_profile or '-'}；{plan.describe()}", f"- Performance profile: {cfg.perf_profile or '-'}; {i18n.t(plan.describe())}"),
        _z("- 語音辨識：", "- Speech recognition: ") + f"{cfg.asr_provider} / {cfg.whisper_model} / {cfg.whisper_device} / {cfg.whisper_compute_type}"
        + (_z(f"（實際：{backend_label}）", f" (in use: {backend_label})") if backend_label else ""),
        _z(f"- 翻譯引擎：{cfg.translator_provider}（線上服務 {cfg.online_service}）", f"- Translator: {cfg.translator_provider} (online service {cfg.online_service})"),
        _z(f"- 音訊來源：{cfg.audio_mode}；語言 {cfg.source_language} → {cfg.target_language}", f"- Audio source: {cfg.audio_mode}; languages {cfg.source_language} → {cfg.target_language}"),
        _z(f"- 停頓 {cfg.vad_silence_ms} ms・原文更新 {cfg.interim_interval_s} s・電影模式 {'開' if cfg.subtitle_mode else '關'}",
           f"- Pause {cfg.vad_silence_ms} ms, original text update {cfg.interim_interval_s} s, movie mode {'on' if cfg.subtitle_mode else 'off'}"),
        _z("- 介面語言：", "- Interface language: ") + str(getattr(cfg, "ui_language", "zh")),
    ]
    try:  # v3.45 最近一場的效能自我檢查（只有數字）
        from . import perf_check
        from .diagnostics import LOGS_DIR

        last = perf_check.latest(LOGS_DIR)
        if last:
            lines += ["- " + ln for ln in _z(perf_check.describe(last), i18n.t_en(perf_check.describe(last))).splitlines()]
    except Exception:  # noqa: BLE001
        pass
    return sanitize_text("\n".join(lines))


def _tail(path: Path, n: int) -> str:
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 400_000))
            data = f.read().decode("utf-8", errors="replace")
        return "\n".join(data.splitlines()[-n:])
    except OSError:
        return ""


def _native_crash_tail(path: Path, n: int) -> str:
    """crash_native.log 給回報用的內容：只有真的閃退（最後 n 行）＋一行「略過幾筆內部例外」。
    Windows 自己處理掉的內部例外不是閃退（diagnostics.benign_native_code），附上去只會誤導。"""
    from . import diagnostics

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    view, skipped = diagnostics.native_crash_view(text, max_lines=n)
    note = diagnostics.native_skipped_note(skipped)
    return "\n".join(view + ([note] if note else []))


def collect_logs(logs_dir: Optional[Path] = None) -> Dict[str, str]:
    """最近的 log（已遮蔽）：{檔名: 內容}；不存在的檔案略過。"""
    d = logs_dir or (USER_DATA_DIR / "logs")
    out: Dict[str, str] = {}
    for name, n in LOG_TAIL_LINES.items():
        if name == "crash_native.log":
            txt = _native_crash_tail(d / name, n)  # v3.35：只附真的閃退
        else:
            txt = _tail(d / name, n)
        if txt.strip():
            out[name] = sanitize_text(txt)
    try:  # v3.47：最近一次「真會議效能紀錄」（只有數字）
        mlogs = sorted(d.glob("meeting_log_*.jsonl"), key=lambda p: p.stat().st_mtime)
    except OSError:
        mlogs = []
    if mlogs:
        txt = _tail(mlogs[-1], 400)
        if txt.strip():
            out[mlogs[-1].name] = sanitize_text(txt)
    st = (logs_dir.parent if logs_dir else USER_DATA_DIR) / "self_test.log"
    txt = _tail(st, 40)
    if txt.strip():
        out["self_test.log"] = sanitize_text(txt)
    return out


def log_highlights(logs: Dict[str, str], max_lines: int = 40) -> str:
    """從 translator.log 取最近的 WARNING／ERROR 與 Traceback 結尾，供 Issue 內文使用（精簡版）。"""
    lines = (logs.get("translator.log") or "").splitlines()
    keep = [ln for ln in lines if " [WARNING] " in ln or " [ERROR] " in ln or ln.startswith(("Traceback", "  File", "RuntimeError", "TypeError", "OSError", "httpx."))]
    return "\n".join(keep[-max_lines:])


# --------------------------------------------------------------------------- 內容組裝
def type_label(kind: str) -> str:
    return i18n.t(dict(REPORT_TYPES).get(kind, "其他"))


def _z(zh: str, en: str) -> str:
    """報告內文：中文介面用中文，其他介面用英文。送出前要讓人看得懂自己送了什麼（#115）。"""
    return i18n.pick(zh, en)


def build_report_markdown(
    kind: str,
    title: str,
    description: str,
    contact: str,
    diagnostics: str,
    logs: Optional[Dict[str, str]] = None,
    attachments: Iterable[str] = (),
    full_logs: bool = True,
) -> str:
    parts = [
        f"# [{type_label(kind)}] {title.strip() or _z('（未填標題）', '(no title)')}",
        "",
        _z("## 描述", "## Description"),
        description.strip() or _z("（未填寫）", "(empty)"),
        "",
    ]
    if contact.strip():
        parts += [_z("## 聯絡方式", "## Contact"), contact.strip(), ""]
    if diagnostics:
        parts += [_z("## 診斷資訊（自動產生，已遮蔽個人資料）", "## Diagnostics (generated automatically, personal data masked)"), diagnostics, ""]
    names = [n for n in attachments]
    if names:
        parts += [_z("## 附件", "## Attachments"), *[f"- {n}" for n in names], ""]
    if logs:
        if full_logs:
            for name, txt in logs.items():
                parts += [f"## {name}" + _z("（最近內容，已遮蔽）", " (recent lines, masked)"), "```", txt, "```", ""]
        else:
            hl = log_highlights(logs)
            if hl:
                parts += [_z("## 最近的警告與錯誤（已遮蔽）", "## Recent warnings and errors (masked)"), "```", hl, "```", ""]
    return "\n".join(parts).rstrip() + "\n"


def issue_url(title: str, body: str, repo: str = PROJECT_REPO) -> str:
    """GitHub 新增 Issue 網址（預先填好標題與內容）；過長時精準裁切內文並註明。repo 未設定時回傳空字串。"""
    if not repo:
        return ""
    base = f"https://github.com/{repo}/issues/new?"

    def make(b: str) -> str:
        return base + urlencode({"title": title, "body": b})

    url = make(body)
    if len(url) <= _ISSUE_URL_MAX:
        return url
    note = "\n\n" + _z("…（內容過長已截斷；完整 log 請見回報包 .zip）", "… (cut because it is too long; the full logs are in the report .zip)")
    lo, hi = 0, len(body)
    while lo < hi:  # 找出能放進網址上限的最長前綴
        mid = (lo + hi + 1) // 2
        if len(make(body[:mid] + note)) <= _ISSUE_URL_MAX:
            lo = mid
        else:
            hi = mid - 1
    return make(body[:lo] + note)


def issue_template(diagnostics: str) -> str:
    if i18n.language() not in ("zh", "zh-CN"):
        return (
            "## Problem or suggestion\n"
            "(What happened, and what did you expect? You can paste screenshots here)\n\n"
            "## Steps to reproduce\n1. \n2. \n\n"
            "## Diagnostics (generated automatically, without keys, paths or window titles)\n"
            f"{diagnostics}\n"
        )
    return (
        "## 問題描述／建議\n"
        "（請描述發生了什麼、預期應該怎樣；有畫面的話可直接貼上截圖）\n\n"
        "## 重現步驟\n1. \n2. \n\n"
        "## 診斷資訊（自動產生，不含金鑰、路徑或視窗標題）\n"
        f"{diagnostics}\n"
    )


def default_bundle_path() -> Path:
    desktop = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    base = desktop if desktop.is_dir() else Path.home()
    word = "回報" if i18n.language() == "zh" else "report"  # v3.24.1：英文介面的檔名不含中文
    return base / f"EvoInterpreter-{word}-{datetime.now():%Y%m%d_%H%M%S}.zip"


def _image_entry(i: int, name: str) -> str:
    safe = re.sub(r"[^\w.\-]+", "_", Path(name).name) or f"image{i}.png"
    return f"screenshots/{i:02d}_{safe}"


def write_bundle(
    dst: Path,
    report_md: str,
    logs: Optional[Dict[str, str]] = None,
    images: Iterable[Tuple[str, bytes]] = (),
    extra: Optional[Dict[str, str]] = None,
) -> Path:
    """寫出回報包：report.md、logs/*.txt（已遮蔽）、screenshots/*.png；extra = 放在最上層的檔案
    （v3.70 `trial_summary.json`：只有數字的使用摘要，見 app/trial_summary.py）。"""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("report.md", report_md)
        for name, txt in (logs or {}).items():
            z.writestr(f"logs/{Path(name).stem}.txt", txt)
        for i, (name, data) in enumerate(images, 1):
            z.writestr(_image_entry(i, name), data)
        for name, txt in (extra or {}).items():
            z.writestr(Path(name).name, txt)
    return dst


def trial_extra(cfg: AppConfig, logs_dir: Optional[Path] = None) -> Dict[str, str]:
    """v3.70：回報包附的使用摘要（只有數字；做不出來就不附，回報照樣存）。"""
    from . import trial_summary

    d = logs_dir or (USER_DATA_DIR / "logs")
    try:
        summary = trial_summary.build(cfg, d, Path(d).parent)
    except Exception:  # noqa: BLE001
        return {}
    return {trial_summary.NAME: trial_summary.to_json(summary)}


# 回報包存好之後要做什麼。GitHub 的回報是公開的，一定要講
HOW_TO_SEND = ("要回報問題：到 GitHub 的 Issues 頁面新增一則，把這個 .zip 拖進去（公開的，任何人都看得到）。"
               "裡面有版本、處理器和顯示卡型號、使用次數、速度和遮蔽過的紀錄，沒有會議內容。")


def preview_text(report_md: str, logs: Dict[str, str], image_names: Iterable[str], extra: Dict[str, str]) -> str:
    """預覽＝回報包裡的每一個檔：report.md、紀錄（report.md 裡已經有全文）、截圖檔名、使用摘要全文。"""
    files = ["report.md", *[f"logs/{Path(n).stem}.txt" for n in logs], *[_image_entry(i, n) for i, n in enumerate(image_names, 1)], *extra]
    parts = [i18n.t("回報包裡的檔案：") + "\n" + "\n".join(f"- {n}" for n in files), report_md.rstrip()]
    for name, txt in extra.items():
        parts.append(f"## {name}\n" + i18n.t("（只有數字和型號；install_id 是隨機代號，只用來分辨是不是同一台電腦）") + f"\n```\n{txt.rstrip()}\n```")
    return "\n\n".join(parts) + "\n"


def trial_bundle_path() -> Path:
    word = "回報" if i18n.language() == "zh" else "report"
    return default_bundle_path().with_name(f"EvoInterpreter-{word}-{datetime.now():%Y%m%d_%H%M%S}.zip")


def save_trial_bundle(cfg: AppConfig, dst: Optional[Path] = None, backend_label: str = "",
                      logs_dir: Optional[Path] = None) -> Path:
    """v3.70 一鍵回報包：不用填標題，附診斷、遮蔽後的 log 與使用摘要。"""
    from .config import APP_VERSION as _v

    diag = build_diagnostics(cfg, backend_label)
    logs = collect_logs(logs_dir)
    md = build_report_markdown(kind="other", title=_z(f"回報 v{_v}", f"Report v{_v}"), description="", contact="",
                               diagnostics=diag, logs=logs, attachments=[], full_logs=True)
    return write_bundle(dst or trial_bundle_path(), md, logs, extra=trial_extra(cfg, logs_dir))


def image_bytes_from_file(path: str) -> Tuple[str, bytes]:
    p = Path(path)
    return p.name, p.read_bytes()


def png_bytes(qimage) -> bytes:
    """QImage → PNG bytes（避免在此模組匯入 Qt）。"""
    from PySide6.QtCore import QBuffer, QIODevice

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    qimage.save(buf, "PNG")
    return bytes(buf.data())

