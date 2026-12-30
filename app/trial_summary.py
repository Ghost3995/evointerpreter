"""v3.70：回報包裡的「使用摘要」。

開發者把收到的回報包放進一個資料夾，`tools/public_readiness.py --colleagues <資料夾>`
就能算公開門檻 (2)「幾台電腦自己裝好、開始翻譯」與 (3)「沒有 NVIDIA 的電腦能不能用」。

只有數字、日期、版本和設定的種類（U15）：不含會議內容、視窗標題、名字、金鑰或檔案路徑。
`install_id` 是第一次產生摘要時隨機做的一串字（存在這台電腦的使用者資料夾），只用來分辨
「兩個回報包是不是同一台電腦」，看不出是誰、哪台電腦。
"""

from __future__ import annotations

import json
import re
import secrets
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional

FORMAT = "tlt-trial-summary"
VERSION = 1
NAME = "trial_summary.json"  # 回報包裡的檔名
ID_FILE = "install_id.txt"
MAX_MEMBER_BYTES = 256 * 1024  # 讀別人傳來的回報包：摘要檔超過這個大小就不讀
MAX_ZIP_BYTES = 64 * 1024 * 1024
_ID_RE = re.compile(r"^[0-9a-f]{16}$")


def install_id(user_dir: Path) -> str:
    """這台電腦的隨機代號（16 個十六進位字）；沒有就做一個。寫不進去也照樣回傳（這次用）。"""
    p = Path(user_dir) / ID_FILE
    try:
        old = p.read_text(encoding="ascii").strip()
        if _ID_RE.match(old):
            return old
    except (FileNotFoundError, UnicodeError):
        pass
    except OSError:
        return secrets.token_hex(8)  # v3.74（#102）：檔案在、暫時讀不到 → 這次用臨時的，不蓋掉原本的代號
    new = secrets.token_hex(8)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(new, encoding="ascii")
    except OSError:
        pass
    return new


def _perf_lines(logs_dir: Path) -> List[dict]:
    from . import perf_check

    out: List[dict] = []
    try:
        text = (Path(logs_dir) / perf_check.PERF_LOG_NAME).read_text(encoding="utf-8")
    except OSError:
        return out
    for ln in text.splitlines():
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def _self_test(user_dir: Path) -> Dict[str, str]:
    """安裝時自我檢查的結果（只取需要的欄位）。"""
    out: Dict[str, str] = {}
    try:
        text = (Path(user_dir) / "self_test.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for ln in text.splitlines():
        k, _, v = ln.partition("=")
        if k in ("app_version", "cuda_count", "helper_exists"):
            out[k] = v.strip()[:20]
        elif k == "asr_check":
            out[k] = "cuda" if v.startswith("CUDA") else ("cpu" if v.startswith("CPU") else "other")
    return out


def _engine_kind(backend: str) -> str:
    b = (backend or "").lower()
    for key, kind in (("cuda", "cuda"), ("內顯", "igpu"), ("igpu", "igpu"), ("vulkan", "igpu"), ("雲端", "cloud"),
                      ("cloud", "cloud"), ("cpu", "cpu")):
        if key in b:
            return kind
    return "other" if b else ""


def build(cfg, logs_dir: Path, user_dir: Path, has_nvidia: Optional[bool] = None,
          app_version: str = "", frozen: Optional[bool] = None) -> dict:
    """做一份摘要（dict，可直接 json.dumps）。has_nvidia=None → 偵測這台電腦。"""
    import sys

    from . import perf_check, stability

    if has_nvidia is None:
        try:
            from .perf import detect_hardware

            has_nvidia = detect_hardware().has_nvidia
        except Exception:  # noqa: BLE001
            has_nvidia = None
    if not app_version:
        from .config import APP_VERSION

        app_version = APP_VERSION
    stab = stability.collect(Path(logs_dir))
    perf = _perf_lines(logs_dir)
    levels = [perf_check.verdict(s)[0] for s in perf]
    judged = [s for s, lv in zip(perf, levels) if lv != "few"]
    last = judged[-1] if judged else (perf[-1] if perf else {})
    try:
        win_build = sys.getwindowsversion().build
    except Exception:  # noqa: BLE001
        win_build = 0
    hw = {}
    try:
        hw = perf_check.hardware_names()
    except Exception:  # noqa: BLE001
        pass
    return {
        "format": FORMAT,
        "version": VERSION,
        "install_id": install_id(user_dir),
        "app_version": str(app_version)[:20],
        "installed": bool(getattr(sys, "frozen", False) if frozen is None else frozen),
        "windows_build": int(win_build or 0),
        "has_nvidia": has_nvidia,
        "gpus": [str(g)[:80] for g in (hw.get("gpus") or [])][:4],
        "cpu_name": str(hw.get("cpu_name") or "")[:80],
        "self_test": _self_test(user_dir),
        "wizard_done": bool(getattr(cfg, "wizard_done", False)),
        "ui_language": str(getattr(cfg, "ui_language", "") or "")[:8],
        "translator": str(getattr(cfg, "translator_provider", "") or "")[:24],
        "asr": str(getattr(cfg, "asr_provider", "") or "")[:24],
        "whisper_device": str(getattr(cfg, "whisper_device", "") or "")[:12],
        "stability": {k: stab.get(k) for k in ("days_used", "first_day", "span_days", "longest_streak", "starts",
                                                "abnormal_ends", "real_crashes", "last_crash", "auto_recoveries")},
        "sessions": len(perf),
        "finals": sum(int(s.get("finals") or 0) for s in perf),
        "sessions_ok": levels.count("ok"),
        "sessions_slow": levels.count("slow") + levels.count("very_slow"),
        "last_session": {
            "when": str(last.get("when", ""))[:16],
            "level": perf_check.verdict(last)[0] if last else "",
            "delay_p90": last.get("delay_p90"),
            "cpu_cores": last.get("cpu_cores"),
            "mem_peak_mb": last.get("mem_peak_mb"),
            "asr_engine": _engine_kind(str(last.get("asr_backend", ""))),
        } if last else {},
    }


def to_json(summary: dict) -> str:
    return json.dumps(summary, ensure_ascii=False, indent=1)


# --------------------------------------------------------------------------- 讀收到的回報包
def _valid(d: object) -> Optional[dict]:
    if not isinstance(d, dict) or d.get("format") != FORMAT or not _ID_RE.match(str(d.get("install_id", ""))):
        return None
    return d


def read_one(path: Path) -> Optional[dict]:
    """一個回報包（.zip）或一個摘要檔（.json）→ 摘要；不是、太大或壞掉 → None（不丟例外）。"""
    path = Path(path)
    try:
        if path.suffix.lower() == ".json":
            if path.stat().st_size > MAX_MEMBER_BYTES:
                return None
            return _valid(json.loads(path.read_text(encoding="utf-8")))
        if path.suffix.lower() != ".zip" or path.stat().st_size > MAX_ZIP_BYTES:
            return None
        with zipfile.ZipFile(path) as z:
            info = next((i for i in z.infolist() if i.filename == NAME), None)  # 只讀這一個檔名，不看路徑
            if info is None or info.file_size > MAX_MEMBER_BYTES:
                return None
            with z.open(info) as f:
                data = f.read(MAX_MEMBER_BYTES + 1)
            if len(data) > MAX_MEMBER_BYTES:
                return None
            return _valid(json.loads(data.decode("utf-8")))
    except (OSError, ValueError, zipfile.BadZipFile, UnicodeError, RuntimeError):
        return None


def collect_folder(folder: Path) -> Dict[str, dict]:
    """資料夾裡所有回報包 → {install_id: 最新的一份}（同一台電腦傳好幾次只算一台，取 app 版本與天數最多的）。"""
    out: Dict[str, dict] = {}
    try:
        files: Iterable[Path] = sorted(Path(folder).iterdir())
    except OSError:
        return out
    for p in files:
        if not p.is_file():
            continue
        d = read_one(p)
        if d is None:
            continue
        key = d["install_id"]
        old = out.get(key)
        rank = (int((d.get("stability") or {}).get("starts") or 0), int(d.get("finals") or 0))
        if old is None or rank >= (int((old.get("stability") or {}).get("starts") or 0), int(old.get("finals") or 0)):
            out[key] = d
    return out


def colleague_numbers(pcs: Dict[str, dict], own_ids: Iterable[str] = ()) -> dict:
    """門檻 (2)(3) 的數字。own_ids = 開發者自己的電腦（不算）。"""
    own = set(own_ids)
    others = {k: v for k, v in pcs.items() if k not in own}
    installed = [v for v in others.values() if int((v.get("stability") or {}).get("starts") or 0) > 0]
    translated = [v for v in installed if int(v.get("finals") or 0) > 0]
    no_nv = [v for v in others.values() if v.get("has_nvidia") is False]
    no_nv_ok = [v for v in no_nv if int(v.get("sessions_ok") or 0) > 0]
    return {
        "pcs": len(others),
        "own_pcs_skipped": len(pcs) - len(others),
        "installed": len(installed),
        "translated": len(translated),
        "no_nvidia": len(no_nv),
        "no_nvidia_ok": len(no_nv_ok),
        "no_nvidia_slow": sum(1 for v in no_nv if int(v.get("sessions_slow") or 0) > 0 and int(v.get("sessions_ok") or 0) == 0),
        "crashes": sum(int((v.get("stability") or {}).get("real_crashes") or 0) for v in others.values()),
    }
