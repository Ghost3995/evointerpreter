"""v3.45 內建效能自我檢查：每場監聽記下「講完到譯文出現」等時間，停止時寫一行數字到 logs\\perf.jsonl，回報包會附上。

只有數字（秒數、次數、引擎名稱），沒有句子、名字、視窗標題（U15）。不開計時器：每句定稿時記一筆，停止時算一次。
「講完」＝最後一個有聲音的音訊框（SegmentedEvent.t_voice_end），和 tools/app_cpu_bench.py 的「從最後有聲音算」同一個量法。
"""
from __future__ import annotations

import ctypes
import json
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

PERF_LOG_NAME = "perf.jsonl"
KEEP_LINES = 50  # 只留最近幾場
MAX_SAMPLES = 2000  # 一場最多記這麼多句（長會議不會一直長）
SLOW_P90_S = 3.0  # 九成的句子要在這麼久內出現譯文；超過算慢
VERY_SLOW_P90_S = 5.0
MIN_FINALS = 5  # 少於這麼多句不下結論
# v3.47 資源及格線：開會時平均不超過 1 顆核心、記憶體不超過 2 GB（程式本身＋它開的子程式，例如 AI 離線翻譯）
RESOURCE_MAX_CORES = 1.0
RESOURCE_MAX_MEM_MB = 2048
RESOURCE_MIN_MINUTES = 3.0  # 太短的一場不下結論（開始時載入模型會衝高）


def tree_usage() -> Tuple[float, float]:
    """(CPU 秒數, 記憶體 MB)：這個程式＋它開的子程式（llama-server 等）。讀不到就 (process_time, 0)。"""
    try:
        import psutil

        me = psutil.Process()
        procs = [me] + me.children(recursive=True)
        cpu = mem = 0.0
        for p in procs:
            try:
                t = p.cpu_times()
                cpu += t.user + t.system
                mem += p.memory_info().rss
            except (psutil.Error, OSError):
                continue
        return cpu, mem / (1024 * 1024)
    except Exception:  # noqa: BLE001
        return time.process_time(), 0.0


_HW: Optional[Dict[str, object]] = None


def hardware_names() -> Dict[str, object]:
    """CPU 與顯示卡（含內顯）型號：比較 Intel／AMD 筆電用。只讀一次。"""
    global _HW
    if _HW is None:
        cpu = ""
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                cpu = str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
        gpus: List[str] = []
        try:
            from .igpu_asr import display_adapters

            gpus = [g for g in display_adapters() if "basic" not in g.lower() and "remote" not in g.lower()][:4]
        except Exception:  # noqa: BLE001
            pass
        _HW = {"cpu_name": " ".join(cpu.split())[:80], "gpus": [g[:80] for g in gpus]}
    return dict(_HW)


def _pct(vals: List[float], q: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    i = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return round(s[i], 2)


class SessionPerf:
    """一場監聽的時間紀錄（管線的工作執行緒會呼叫，所以有鎖）。"""

    def __init__(self, clock: Callable[[], float] = time.time, cpu: Optional[Callable[[], float]] = None,
                 usage: Optional[Callable[[], Tuple[float, float]]] = None) -> None:
        # usage()＝(CPU 秒數, 記憶體 MB)，預設是這個程式＋子程式；舊的 cpu= 只給 CPU 秒數（測試用）
        if usage is None:
            usage = (lambda: (cpu(), 0.0)) if cpu is not None else tree_usage
        self._clock, self._usage = clock, usage
        self._cpu = lambda: self._usage()[0]
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.t0 = self._clock()
            self.cpu0 = self._cpu()
            self.delays: List[float] = []
            self.asr: List[float] = []
            self.mt: List[float] = []
            self.counts: Dict[str, int] = {}
            self.mem_peak = 0.0
            self.active = True

    def final(self, delay_s: Optional[float], asr_s: Optional[float] = None, mt_s: Optional[float] = None) -> None:
        if len(self.delays) % 10 == 0:  # 每 10 句看一次記憶體（每句定稿時順便看，不開計時器）
            self.sample_memory()
        with self._lock:
            if len(self.delays) >= MAX_SAMPLES:
                return
            if delay_s is not None and 0 <= delay_s < 600:
                self.delays.append(float(delay_s))
            if asr_s is not None and asr_s >= 0:
                self.asr.append(float(asr_s))
            if mt_s is not None and mt_s >= 0:
                self.mt.append(float(mt_s))

    def sample_memory(self) -> None:
        try:
            mem = float(self._usage()[1])
        except Exception:  # noqa: BLE001
            return
        with self._lock:
            self.mem_peak = max(self.mem_peak, mem)

    def note(self, kind: str) -> None:
        with self._lock:
            self.counts[kind] = self.counts.get(kind, 0) + 1

    def summary(self, asr_backend: str = "", mt_backend: str = "", cores: int = 0, version: str = "",
                hw: Optional[Dict[str, object]] = None) -> dict:
        try:
            now_cpu, now_mem = self._usage()
        except Exception:  # noqa: BLE001
            now_cpu, now_mem = self.cpu0, 0.0
        with self._lock:
            self.mem_peak = max(self.mem_peak, float(now_mem or 0.0))
            wall = max(0.001, self._clock() - self.t0)
            cpu = max(0.0, now_cpu - self.cpu0)
            d = list(self.delays)
            return {
                "v": version,
                "when": time.strftime("%Y-%m-%d %H:%M"),
                "minutes": round(wall / 60.0, 1),
                "finals": len(d),
                "delay_med": _pct(d, 0.5),
                "delay_p90": _pct(d, 0.9),
                "delay_max": round(max(d), 2) if d else None,
                "over3s": sum(1 for x in d if x > 3.0),
                "asr_med": _pct(self.asr, 0.5),
                "asr_p90": _pct(self.asr, 0.9),
                "mt_med": _pct(self.mt, 0.5),
                "mt_p90": _pct(self.mt, 0.9),
                "cpu_cores": round(cpu / wall, 2),  # 平均用了幾顆核心（這個程式＋子程式）
                "mem_peak_mb": int(round(self.mem_peak)),
                "cores": int(cores or 0),
                "cpu_name": str((hw or {}).get("cpu_name", ""))[:80],
                "gpus": list((hw or {}).get("gpus", []))[:4],
                "asr_backend": asr_backend[:60],
                "mt_backend": mt_backend[:60],
                "counts": dict(self.counts),
            }


def verdict(s: dict) -> Tuple[str, List[str]]:
    """("ok"|"slow"|"very_slow"|"few", 建議)。建議只看數字，不猜。"""
    if not s or int(s.get("finals") or 0) < MIN_FINALS or s.get("delay_p90") is None:
        return "few", []
    p90 = float(s["delay_p90"])
    level = "ok" if p90 <= SLOW_P90_S else ("slow" if p90 <= VERY_SLOW_P90_S else "very_slow")
    hints: List[str] = []
    if level != "ok":
        asr, mt = s.get("asr_p90") or 0.0, s.get("mt_p90") or 0.0
        back = (s.get("asr_backend") or "").lower()
        if asr >= mt and asr > 1.0:
            if "cpu" in back:
                hints.append("語音辨識在 CPU 上跑：沒有 NVIDIA 顯示卡的電腦可以下載「內顯加速包」，或在設定把辨識模型換小一點")
            else:
                hints.append("語音辨識比較慢：可以在設定把辨識模型換小一點，或關掉其他用顯示卡的程式")
        if mt > asr and mt > 1.0:
            hints.append("翻譯比較慢：可以在設定改用「智慧自動」或其他翻譯方式")
        if (s.get("cpu_cores") or 0) >= max(2.0, 0.6 * (s.get("cores") or 0)):
            hints.append("這個程式用了很多 CPU：可以把效能設定改成「省電」")
        if (s.get("counts") or {}).get("interim_skipped", 0) > 20:
            hints.append("電腦跟不上即時辨識，常常跳過預覽：設定裡把「原文更新」間隔調長一點")
    return level, hints


def resource_over(s: dict) -> List[str]:
    """v3.47 資源及格線：超過的項目（"cpu"、"mem"）。太短的一場不判斷。"""
    if not s or float(s.get("minutes") or 0) < RESOURCE_MIN_MINUTES:
        return []
    out = []
    if float(s.get("cpu_cores") or 0) > RESOURCE_MAX_CORES:
        out.append("cpu")
    if float(s.get("mem_peak_mb") or 0) > RESOURCE_MAX_MEM_MB:
        out.append("mem")
    return out


LEAN_MODEL = {"large-v3": "small", "large-v3-turbo": "small", "large-v2": "small", "medium": "small", "small": "base"}


class _PowerStatus(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte), ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]


def on_battery() -> Optional[bool]:
    """v3.55：現在是不是用電池（GetSystemPowerStatus）。True＝拔掉電源在用電池；False＝插著電；None＝不知道／沒有電池（桌機）。"""
    try:
        st = _PowerStatus()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
            return None
    except Exception:  # noqa: BLE001
        return None
    if st.BatteryFlag == 128 or st.ACLineStatus == 255:  # 128＝沒有電池；255＝不知道
        return None
    return st.ACLineStatus == 0


ON_BATTERY = on_battery  # 測試換掉這個


def battery_hint_text(changed: List[str], zh: bool = True) -> str:
    """通知列的文字。changed 是 lean_settings 回傳的中文項目；英文介面逐項翻（i18n 樣板）。"""
    if zh:
        return ("改用電池了：可以改成省電設定（" + "、".join(changed) + "），實測 CPU 少用 25–36%，"
                "譯文一樣在講完約 1.3 秒出現，但講話中不先顯示橘色預覽")
    from . import i18n
    return ("Running on battery: you can switch to power-saving settings (" + ", ".join(i18n.t(c) for c in changed)
            + "). Measured: 25–36% less CPU; translations still appear about 1.3 s after speech, "
            "but no orange preview while someone is speaking")


def lean_settings(cfg) -> List[str]:
    """「改成省資源設定」（使用者按了才做，U1）：語音辨識換小一點的模型、關掉翻譯預覽。回傳改了什麼（給人看）。"""
    changed = []
    m = str(getattr(cfg, "whisper_model", "") or "")
    if m in LEAN_MODEL:
        cfg.whisper_model = LEAN_MODEL[m]
        changed.append(f"語音辨識模型 {m} → {cfg.whisper_model}")
    if getattr(cfg, "smart_preview", False) or getattr(cfg, "translate_interim", False):
        cfg.smart_preview = False
        cfg.translate_interim = False
        changed.append("關掉翻譯預覽")
    return changed


LEVEL_TEXT = {"ok": "✅ 正常", "slow": "⚠ 偏慢", "very_slow": "⛔ 很慢", "few": "句子太少，還不能判斷"}


def describe(s: dict) -> str:
    """給人看的一段（中文；介面語言由 i18n 樣板翻）。"""
    if not s:
        return "還沒有紀錄（開始監聽、講幾句話之後再看）"
    level, hints = verdict(s)
    def f(v):
        return "-" if v is None else f"{v:.2f}"
    lines = [f"效能自我檢查（{s.get('when', '')}，{s.get('minutes', 0)} 分鐘，{s.get('finals', 0)} 句）：{LEVEL_TEXT[level]}",
             f"講完到譯文出現：中位數 {f(s.get('delay_med'))} 秒、九成在 {f(s.get('delay_p90'))} 秒內、超過 3 秒 {s.get('over3s', 0)} 句",
             f"語音辨識 {f(s.get('asr_med'))}／{f(s.get('asr_p90'))} 秒、翻譯 {f(s.get('mt_med'))}／{f(s.get('mt_p90'))} 秒、CPU 平均 {s.get('cpu_cores', 0)} 核",
             f"記憶體最多 {s.get('mem_peak_mb', 0)} MB"]
    if s.get("cpu_name") or s.get("gpus"):
        lines.append("電腦：" + " ／ ".join([str(s.get("cpu_name") or "")] + [str(g) for g in s.get("gpus") or []]).strip(" ／"))
    lines += [f"• {h}" for h in hints]
    return "\n".join(lines)


def append_log(s: dict, logs_dir: Path) -> None:
    p = Path(logs_dir) / PERF_LOG_NAME
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        old = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
        lines = [ln for ln in old if ln.strip()][-(KEEP_LINES - 1):] + [json.dumps(s, ensure_ascii=False)]
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def latest(logs_dir: Path) -> dict:
    p = Path(logs_dir) / PERF_LOG_NAME
    try:
        for ln in reversed(p.read_text(encoding="utf-8").splitlines()):
            if ln.strip():
                return json.loads(ln)
    except (OSError, ValueError):
        pass
    return {}
