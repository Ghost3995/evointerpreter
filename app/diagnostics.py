from __future__ import annotations

import faulthandler
import logging
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QTimer, qInstallMessageHandler

from . import i18n
from .config import APP_VERSION, USER_DATA_DIR

LOGS_DIR = USER_DATA_DIR / "logs"
LOG_FILE = LOGS_DIR / "translator.log"
CRASH_NATIVE_LOG = LOGS_DIR / "crash_native.log"
HANG_LOG = LOGS_DIR / "hang_watchdog.log"
# v3.47：這一場還在跑的記號。正常結束會刪掉；下次啟動還在 → 上次異常結束（閃退、被強制關閉、Qt fatal）
RUN_MARKER = LOGS_DIR / "running.marker"

SMALL_LOG_MAX_BYTES = 512 * 1024  # v3.18：crash_native.log／hang_watchdog.log 超過就只留最後一段
SMALL_LOG_KEEP_BYTES = 256 * 1024

_native_crash_fh = None
_initialized = False


def trim_log(path: Path, max_bytes: int = SMALL_LOG_MAX_BYTES, keep_bytes: int = SMALL_LOG_KEEP_BYTES) -> bool:
    """檔案超過 max_bytes 時只留最後約 keep_bytes（從完整的一行開始），回傳是否有截短。
    這兩個檔只會附加、不會輪替，以前會一直長。"""
    try:
        size = path.stat().st_size
    except OSError:
        return False
    if size <= max_bytes:
        return False
    try:
        with path.open("rb") as f:
            f.seek(max(0, size - keep_bytes))
            tail = f.read()
        nl = tail.find(b"\n")
        if 0 <= nl < len(tail) - 1:
            tail = tail[nl + 1:]
        head = f"=== (older entries trimmed {datetime.now().isoformat(timespec='seconds')}, was {size} bytes) ===\n"
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("wb") as f:
            f.write(head.encode("utf-8") + tail)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- v3.35：crash_native.log 裡哪些才是閃退
# Python 的 faulthandler 在 Windows 上用 vectored exception handler：例外「一發生」就被叫到（還沒輪到任何人去接），
# 只要例外代碼最高位是 1（除了 C++／CLR 兩個代碼）就寫一筆「Windows fatal exception: code 0x…」並印出所有執行緒。
# Windows 的 COM／RPC／WinRT 內部會用例外傳遞失敗的 HRESULT（例如 0x8001010D、0x800706BA、0x800706BE），
# 接著自己接住，程式照常跑。這些不是閃退：真的閃退是 access violation、stack overflow、0xCxxxxxxx，
# 以及「Fatal Python error」。HRESULT 沒人接而讓程式結束時，Windows 會另外丟 0xC…（fail fast），那一筆會留著。
_NATIVE_HEADS = ("Windows fatal exception: ", "Fatal Python error: ", "Fatal Qt error: ")  # v3.47：Qt fatal 也算閃退
_NATIVE_CODE_RE = re.compile(r"^Windows fatal exception: code 0x([0-9a-fA-F]{8})\s*$")
NATIVE_VIEW_LINES = 60


def benign_native_code(line: str) -> str:
    """這一行是「Windows 自己處理掉的內部例外」就回傳代碼（'0x8001010d'），不是就回傳空字串。
    只認 0x8……而且 facility 不是 0 的（失敗的 HRESULT）；0x8000xxxx（中斷點、guard page）與 0xC…… 都當真的。"""
    m = _NATIVE_CODE_RE.match(line)
    if not m:
        return ""
    code = int(m.group(1), 16)
    if (code >> 28) != 0x8 or ((code >> 16) & 0xFFF) == 0:
        return ""
    return "0x%08x" % code


def split_native_log(text: str) -> list:
    """把 crash_native.log 切成 [(種類, [行])]：
    'header'（=== 開頭的一行：Session start、截短說明）、'crash'（真的閃退）、'benign'（內部例外）、
    'orphan'（開頭沒有標題的殘段：檔案被截短時切在一筆中間，分不出是哪一種）。"""
    segs: list = []
    kind: Optional[str] = None
    cur: list = []

    def flush() -> None:
        nonlocal kind, cur
        while cur and not cur[-1].strip():
            cur.pop()
        if kind and cur:
            segs.append((kind, cur))
        kind, cur = None, []

    for ln in text.splitlines():
        if ln.startswith("=== "):
            flush()
            segs.append(("header", [ln]))
        elif ln.startswith(_NATIVE_HEADS):
            flush()
            kind, cur = ("benign" if benign_native_code(ln) else "crash"), [ln]
        elif kind is None:
            if ln.strip():
                kind, cur = "orphan", [ln]
        else:
            cur.append(ln)
    flush()
    return segs


def native_benign_counts(segs: list) -> dict:
    out: dict = {}
    for kind, lines in segs:
        if kind == "benign":
            code = benign_native_code(lines[0])
            out[code] = out.get(code, 0) + 1
    return out


def native_crash_view(text: str, max_lines: int = NATIVE_VIEW_LINES) -> tuple:
    """給診斷畫面與回報問題用：(只有真的閃退的那幾行, {內部例外代碼: 次數})。
    每一筆閃退前面帶它那一場的「=== Session start」那行；沒有閃退的場次不列。"""
    segs = split_native_log(text)
    out: list = []
    header: Optional[str] = None
    for kind, lines in segs:
        if kind == "header":
            header = lines[0]
        elif kind == "crash":
            if header is not None:
                out.append(header)
                header = None
            out.extend(lines)
            out.append("")
    while out and not out[-1].strip():
        out.pop()
    return out[-max_lines:], native_benign_counts(segs)


def native_skipped_note(counts: dict) -> str:
    """略過了幾筆內部例外的一行說明（沒有就回傳空字串）。"""
    if not counts:
        return ""
    codes = "、".join(f"{c} × {n}" for c, n in sorted(counts.items()))
    return i18n.pick(f"（另有 {sum(counts.values())} 筆 Windows 內部例外的紀錄已略過：程式當時沒有中斷，不是閃退。代碼：{codes}）",
                     f"({sum(counts.values())} internal Windows exceptions left out: the app kept running, they are not crashes. Codes: {codes})")


def clean_native_log(path: Path) -> dict:
    """把內部例外的傾印從檔案裡拿掉，其他（場次標題、真的閃退、分不出來的殘段）原樣留著。
    啟動時、開檔附加之前呼叫。回傳 {代碼: 拿掉幾筆}；沒有東西要拿掉就不動檔案。任何錯誤都當作沒事。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    segs = split_native_log(text)
    counts = native_benign_counts(segs)
    if not counts:
        return {}
    out: list = []
    for kind, lines in segs:
        if kind == "benign":
            continue
        if kind == "header":
            if out:
                out.append("")
            out.extend(lines)
        else:
            out.extend(lines)
            out.append("")
    while out and not out[-1].strip():
        out.pop()
    try:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    except OSError:
        try:  # 檔案正被另一個執行中的程式開著（換不掉）：不動它，暫存檔收掉
            tmp.unlink()
        except OSError:
            pass
        return {}
    return counts


def get_logger(name: str = "tlt") -> logging.Logger:
    return logging.getLogger(name)


def setup_diagnostics() -> logging.Logger:
    """初始化自動 Log 收集：檔案滾動紀錄、未捕捉例外、Qt 訊息、Native FaultHandler。"""
    global _native_crash_fh, _initialized
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("tlt")
    if _initialized:
        return logger

    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] [%(threadName)s] %(name)s: %(message)s")

    handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=3 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    handler.setFormatter(fmt)
    logger.addHandler(handler)
    # v4.0.6（#128）：有些模組用 getLogger(__name__)（"app.xxx"），以前沒有接到檔案，紀錄全部不見
    app_logger = logging.getLogger("app")
    app_logger.setLevel(logging.INFO)
    app_logger.addHandler(handler)

    # Native crash (C/C++/CUDA/Qt segfault) dump
    trim_log(CRASH_NATIVE_LOG)
    cleaned = clean_native_log(CRASH_NATIVE_LOG)  # v3.35：上次留下的「內部例外」不是閃退，拿掉
    if cleaned:
        logger.info("crash_native.log: removed %d benign first-chance exception dump(s): %s",
                    sum(cleaned.values()), ", ".join(f"{c} x{n}" for c, n in sorted(cleaned.items())))
    trim_log(HANG_LOG)
    try:
        _native_crash_fh = CRASH_NATIVE_LOG.open("a", encoding="utf-8", buffering=1)
        _native_crash_fh.write(f"\n=== Session start {datetime.now().isoformat()} pid={os.getpid()} ===\n")
        faulthandler.enable(file=_native_crash_fh, all_threads=True)
    except Exception:
        pass

    # Uncaught Python main-thread & worker-thread exceptions
    def _sys_excepthook(exc_type, exc_val, exc_tb):
        text = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
        logger.critical("Uncaught exception:\n%s", text)

    def _thread_excepthook(args: threading.ExceptHookArgs):
        text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        tname = args.thread.name if args.thread else "unknown"
        logger.critical("Uncaught thread exception (%s):\n%s", tname, text)

    sys.excepthook = _sys_excepthook
    threading.excepthook = _thread_excepthook

    # Qt / QML internal warnings & errors
    def _qt_msg_handler(msg_type, context, message: str):
        lvl = logging.INFO
        s_type = str(msg_type)
        if "Fatal" in s_type or getattr(msg_type, "value", msg_type) == 3:  # v3.47：QtFatalMsg＝3（str 是 "3"）
            note_qt_fatal(message)  # Qt 接下來會直接結束程式（0xC0000409），先記成閃退
        if "Critical" in s_type or "Fatal" in s_type:
            lvl = logging.ERROR
        elif "Warning" in s_type:
            lvl = logging.WARNING
        if lvl >= logging.WARNING or "qml" in message.lower() or "d3d" in message.lower():
            logger.log(lvl, "[Qt] %s", message)

    qInstallMessageHandler(_qt_msg_handler)

    _initialized = True
    logger.info("=== EvoInterpreter v%s started (pid=%s, frozen=%s) ===", APP_VERSION, os.getpid(), getattr(sys, "frozen", False))
    return logger


def note_qt_fatal(message: str) -> None:
    """Qt fatal：寫進 crash_native.log（當作真的閃退，診斷畫面與回報會列出）。訊息是 Qt 自己的文字，不含會議內容。"""
    line = "Fatal Qt error: " + " ".join(str(message).split())[:300] + "\n"
    try:
        fh = _native_crash_fh
        if fh is not None:
            fh.write(line)
            fh.flush()
        else:
            with CRASH_NATIVE_LOG.open("a", encoding="utf-8") as f:
                f.write(line)
    except Exception:  # noqa: BLE001
        pass
    try:
        get_logger("tlt").critical("Qt fatal error (the app will close)")
    except Exception:  # noqa: BLE001
        pass


def _pid_alive(pid: int) -> bool:
    try:
        import psutil

        return psutil.pid_exists(int(pid)) and int(pid) != os.getpid()
    except Exception:  # noqa: BLE001
        return False


INSTALLER_NOTE = LOGS_DIR / "closed_by_installer.txt"  # v3.71 (#82)：安裝程式關 TLT 前留的紙條（installer/close_tlt.ps1，只有 pid）


UPDATE_FAILED_NOTE = LOGS_DIR / "update_failed.txt"  # v4.0.5 (#125)：安裝程式把上一版放回去時留的紙條，只有沒裝成的版本號


def take_failed_update(note: Optional[Path] = None) -> str:
    """v4.0.5 (#125)：上次更新沒有成功、安裝程式把這一版放回來了 → 回傳沒裝成的版本號（只回一次）；沒有就回空字串。"""
    p = Path(note or UPDATE_FAILED_NOTE)
    try:
        if not p.is_file():
            return ""
        ver = p.read_text(encoding="ascii", errors="replace")[:40].strip()
        p.unlink()
    except OSError:
        return ""
    if not re.fullmatch(r"\d+(\.\d+){1,3}", ver) or ver == APP_VERSION:  # 後來自己裝成功了就不用說
        return ""
    get_logger("tlt").warning("Update to v%s did not work; back on v%s", ver, APP_VERSION)
    return ver


def _note_pids(note: Path) -> set:
    try:
        raw = note.read_text(encoding="ascii", errors="replace")[:200]
    except OSError:
        return set()
    return {int(x) for x in re.findall(r"\d+", raw)}


def crashed_in_session(pid: int, crash_log: Optional[Path] = None) -> bool:
    """v3.71：pid 那一場在 crash_native.log 裡有沒有真的閃退（Windows 自己處理掉的內部例外不算）。"""
    if not pid:
        return False
    try:
        text = Path(crash_log or (LOGS_DIR / "crash_native.log")).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    inside = False
    for kind, lines in split_native_log(text):
        if kind == "header":
            if lines[0].startswith("=== Session start"):
                inside = f" pid={int(pid)} " in lines[0] + " "
        elif kind == "crash" and inside:
            return True
    return False


def begin_run(marker: Optional[Path] = None, note: Optional[Path] = None, crash_log: Optional[Path] = None) -> dict:
    """v3.47：啟動時呼叫。上一場沒有正常結束（記號還在、那個行程也不在了）→ 回傳
    {"version":…, "started":…, "crashed": bool}；否則 {}。然後寫這一場的記號。只有版本、時間、pid，沒有別的。
    v3.71 (#82)：安裝程式關掉的（紙條上有那個 pid）不算沒有正常結束：回傳 {}、log 另一行、不提示；
    "crashed" = crash_native.log 裡那一場真的有閃退紀錄（提示才說「閃退」）。"""
    import json

    m = Path(marker or RUN_MARKER)
    note_p = Path(note or INSTALLER_NOTE)
    closed_by_installer = _note_pids(note_p) if note_p.is_file() else set()
    try:
        note_p.unlink(missing_ok=True)  # 紙條只用一次
    except OSError:
        pass
    prev: dict = {}
    pid = 0
    try:
        if m.is_file():
            data = json.loads(m.read_text(encoding="utf-8") or "{}")
            pid = int(data.get("pid") or 0)
            if not _pid_alive(pid):
                prev = {"version": str(data.get("version", ""))[:20], "started": str(data.get("started", ""))[:32]}
    except Exception:  # noqa: BLE001 — 壞掉的記號也算上次沒正常結束
        prev = {"version": "", "started": ""}
    try:
        m.parent.mkdir(parents=True, exist_ok=True)
        m.write_text(json.dumps({"pid": os.getpid(), "version": APP_VERSION,
                                 "started": datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")
    except OSError:
        pass
    if prev and pid and pid in closed_by_installer:
        try:
            get_logger("tlt").info("Previous run was closed by the installer (v%s, started %s)", prev["version"], prev["started"])
        except Exception:  # noqa: BLE001
            pass
        return {}
    if prev:
        prev["crashed"] = crashed_in_session(pid, crash_log)
        try:
            get_logger("tlt").warning("Previous run did not end normally (v%s, started %s%s)", prev["version"], prev["started"],
                                      ", crash recorded" if prev["crashed"] else "")
        except Exception:  # noqa: BLE001
            pass
    return prev


def end_run(marker: Optional[Path] = None) -> None:
    """正常結束時呼叫：刪掉記號。v3.71：Windows 關機／登出（WM_ENDSESSION）也呼叫。"""
    try:
        Path(marker or RUN_MARKER).unlink(missing_ok=True)
    except OSError:
        pass


class UIHangWatchdog:
    """監測 Qt 主執行緒心跳；若 UI 卡住超過 3.5 秒自動傾印所有執行緒堆疊至 hang_watchdog.log。"""

    def __init__(self, threshold_s: float = 3.5) -> None:
        self._threshold_s = threshold_s
        self._last_beat = time.monotonic()
        self._stop_event = threading.Event()
        self._dumped_for_stall = False
        self._timer: Optional[QTimer] = None
        self._thread: Optional[threading.Thread] = None
        self._logger = get_logger("tlt.watchdog")
        # 拖曳／縮放視窗時 Windows 進入自己的移動迴圈，主執行緒暫停處理 Qt 事件屬正常，不應記成卡頓
        self._paused = False

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self._last_beat = time.monotonic()

    def start(self) -> None:
        self._last_beat = time.monotonic()
        self._stop_event.clear()
        self._timer = QTimer()
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._beat)
        self._timer.start()
        self._thread = threading.Thread(target=self._watch, name="UIWatchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _beat(self) -> None:
        self._last_beat = time.monotonic()
        if self._dumped_for_stall:
            self._logger.info("UI main thread recovered from stall.")
            self._dumped_for_stall = False

    def _watch(self) -> None:
        last_tick = time.monotonic()
        while not self._stop_event.wait(1.0):
            now = time.monotonic()
            if now - last_tick > 3.0:
                # 監看執行緒自己也停了好幾秒：電腦睡眠／休眠後恢復，不是 UI 卡頓
                self._last_beat = now
            last_tick = now
            if self._paused:
                self._last_beat = now
                continue
            elapsed = now - self._last_beat
            if elapsed >= self._threshold_s and not self._dumped_for_stall:
                self._dumped_for_stall = True
                stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self._logger.error("UI main thread stalled for %.1fs! Dumping all thread stacks...", elapsed)
                try:
                    trim_log(HANG_LOG)
                    with HANG_LOG.open("a", encoding="utf-8") as f:
                        f.write(f"\n=== UI HANG DETECTED at {stamp} (stalled {elapsed:.1f}s) ===\n")
                        faulthandler.dump_traceback(file=f, all_threads=True)
                        f.flush()
                except Exception:
                    pass


def read_diagnostics_report(max_lines: int = 120) -> str:
    """讀取並自動解析最近的執行紀錄、卡頓堆疊、原生崩潰與 Windows AppHang 事件。"""
    parts: list[str] = [i18n.pick("診斷 Log 目錄：", "Log folder: ") + f"{LOGS_DIR}\n"]

    # 1. Parse translator.log errors/warnings + recent tail
    if LOG_FILE.exists():
        lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        errs = [ln for ln in lines if "[ERROR]" in ln or "[CRITICAL]" in ln or "[WARNING]" in ln]
        parts.append(i18n.pick(f"【重點異常摘要（共 {len(errs)} 筆警告/錯誤）】", f"[Problems: {len(errs)} warnings / errors]"))
        if errs:
            parts.extend(errs[-15:])
        else:
            parts.append(i18n.pick("（目前無 ERROR / CRITICAL 記錄）", "(no ERROR / CRITICAL entries)"))
        parts.append("\n" + i18n.pick("【最近執行紀錄（translator.log 末段）】", "[Recent log lines (end of translator.log)]"))
        parts.extend(lines[-45:])
    else:
        parts.append(i18n.pick("（尚無 translator.log）", "(no translator.log yet)"))

    # 2. Check hang_watchdog.log
    if HANG_LOG.exists() and HANG_LOG.stat().st_size > 0:
        h_lines = HANG_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
        parts.append("\n" + i18n.pick("【UI 卡頓自動偵測堆疊（hang_watchdog.log）】", "[Interface freezes (hang_watchdog.log)]"))
        parts.extend(h_lines[-max_lines:])

    # 3. Check crash_native.log
    if CRASH_NATIVE_LOG.exists():
        # v3.35：只列真的閃退；Windows 自己處理掉的內部例外（這一場執行中新寫進去的）只說有幾筆
        try:
            c_text = CRASH_NATIVE_LOG.read_text(encoding="utf-8", errors="replace")
        except OSError:
            c_text = ""
        c_view, c_skipped = native_crash_view(c_text)
        if c_view:
            parts.append("\n" + i18n.pick("【原生層閃退紀錄（crash_native.log）】", "[Native crashes (crash_native.log)]"))
            parts.extend(ln for ln in c_view if ln.strip())
        if c_skipped:
            parts.append("\n" + native_skipped_note(c_skipped))

    # 4. Query Windows Application Event Log for EvoInterpreter AppHang/Crash
    try:
        creation_flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        out = subprocess.check_output(
            [
                "wevtutil",
                "qe",
                "Application",
                "/q:*[System[(EventID=1000 or EventID=1001 or EventID=1002)]]",
                "/c:15",
                "/rd:true",
                "/f:text",
            ],
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
            timeout=3,
        ).decode("utf-8", errors="replace")
        matched = [blk.strip() for blk in out.split("Event[") if "EvoInterpreter" in blk or "TeamsLiveTranslator" in blk]  # 4.0 改名：升級前的紀錄也算
        if matched:
            parts.append("\n" + i18n.pick("【Windows 系統事件檢視器紀錄（最近 3 筆）】", "[Windows event log (last 3)]"))
            for blk in matched[:3]:
                parts.append("Event[" + blk[:600])
    except Exception:
        pass

    return "\n".join(parts)
