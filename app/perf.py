"""電腦等級效能 Profile 與多核心執行緒預算。

- detect_hardware()：偵測記憶體、CPU 核心、NVIDIA 顯卡與顯存（以 nvidia-smi 子行程查詢，
  不在 UI 行程內初始化 CUDA，避免混合顯卡驅動存取違規）。
- recommend_profile()：依硬體建議 entry / standard / advanced / flagship。
- apply_profile()：把 profile 的預設值套進 AppConfig（只改效能相關欄位，其餘保留）。
- thread_plan()：依 CPU 核心數、profile 與使用者上限計算各模組執行緒數；
  set_active_plan()/active_plan() 供無法直接取得設定的模組（離線 NMT、聲紋模型）於載入時讀取。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional

PROFILE_IDS = ("entry", "standard", "advanced", "flagship")
CUSTOM = "custom"

PROFILES: Dict[str, dict] = {
    "entry": {
        "label": "入門（內顯・記憶體 8GB 以下）",
        "desc": "base 模型 CPU 辨識、拉長原文更新週期、關閉聲紋與畫面 OCR，優先保持流暢與低記憶體。",
        "values": {
            "whisper_model": "base",
            "whisper_device": "cpu",
            "whisper_compute_type": "int8_float16",
            "interim_interval_s": 1.6,
            "vad_silence_ms": 800,
            "translate_interim": False,
            "enable_speaker_diarization": False,
            "speaker_change_split": False,
            "enable_ocr_speaker_lookup": False,
            "font_auto_fit_mode": "resize_only",
        },
    },
    "standard": {
        "label": "標準（內顯・記憶體 16GB）",
        "desc": "base 模型 CPU 辨識，保留聲紋分人，關閉畫面 OCR；一般文書筆電的平衡選擇。",
        # v3.14 tools\cpu_latency_bench.py（隱藏 CUDA、限 4 核 8 緒）：small 每次辨識 1.5～2 秒（Whisper 固定補到 30 秒），
        # 每段譯文講完後 5～8 秒才出現；base 中位數 2.3～2.8 秒、最慢 3.9 秒（含聲紋分人），達到 ≤4 秒的目標。
        "values": {
            "whisper_model": "base",
            "whisper_device": "cpu",
            "whisper_compute_type": "int8_float16",
            "interim_interval_s": 1.2,
            "vad_silence_ms": 750,
            "translate_interim": False,
            "enable_speaker_diarization": True,
            "speaker_change_split": True,
            "enable_ocr_speaker_lookup": False,
            "font_auto_fit_mode": "balanced",
        },
    },
    "advanced": {
        "label": "進階（NVIDIA 顯卡・顯存 4GB 以上）",
        "desc": "large-v3-turbo 以 GPU 混合精度辨識，開啟全部講者辨識功能。",
        "values": {
            "whisper_model": "large-v3-turbo",
            "whisper_device": "auto",
            "whisper_compute_type": "int8_float16",
            "interim_interval_s": 0.85,
            "vad_silence_ms": 750,
            "translate_interim": False,
            "enable_speaker_diarization": True,
            "speaker_change_split": True,
            "enable_ocr_speaker_lookup": True,
            "font_auto_fit_mode": "balanced",
        },
    },
    "flagship": {
        "label": "旗艦（NVIDIA 顯卡・顯存 12GB 以上）",
        "desc": "large-v3-turbo 以 GPU 完整半精度辨識、最短原文更新週期並即時翻譯未定稿句子。",
        "values": {
            "whisper_model": "large-v3-turbo",
            "whisper_device": "auto",
            "whisper_compute_type": "float16",
            "interim_interval_s": 0.6,
            "vad_silence_ms": 700,
            "translate_interim": True,
            "enable_speaker_diarization": True,
            "speaker_change_split": True,
            "enable_ocr_speaker_lookup": True,
            "font_auto_fit_mode": "realtime",
        },
    },
}

# 各 profile 給 CPU 辨識的執行緒上限（ctranslate2 在 small/base 模型超過 ~8 執行緒後幾乎不再加速）
_WHISPER_CPU_CAP = {"entry": 4, "standard": 6, "advanced": 8, "flagship": 8, CUSTOM: 8}


@dataclass
class HardwareInfo:
    ram_gb: float = 0.0
    logical_cores: int = 1
    physical_cores: int = 1
    nvidia_gpus: List[str] = field(default_factory=list)
    vram_gb: float = 0.0  # 最大一張 NVIDIA 顯卡的顯存

    @property
    def has_nvidia(self) -> bool:
        return bool(self.nvidia_gpus)

    def summary(self) -> str:
        gpu = f"{self.nvidia_gpus[0]}（{self.vram_gb:.0f} GB）" if self.has_nvidia else "無 NVIDIA 顯卡（內顯）"
        return f"記憶體 {self.ram_gb:.0f} GB・CPU {self.physical_cores} 核 {self.logical_cores} 緒・{gpu}"


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _ram_gb() -> float:
    try:
        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return st.ullTotalPhys / (1024 ** 3)
    except Exception:
        pass
    return 0.0


def _physical_cores(logical: int) -> int:
    try:
        import psutil

        n = psutil.cpu_count(logical=False)
        if n:
            return int(n)
    except Exception:
        pass
    return max(1, logical // 2) if logical >= 4 else max(1, logical)


def _query_nvidia() -> tuple[List[str], float]:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        if out.returncode != 0:
            return [], 0.0
        names, vram = [], 0.0
        for line in out.stdout.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2 and parts[0]:
                names.append(parts[0])
                try:
                    vram = max(vram, float(parts[1]) / 1024.0)
                except ValueError:
                    pass
        return names, vram
    except Exception:
        return [], 0.0


def free_vram_gb() -> Optional[float]:
    """v3.47：NVIDIA 顯示卡目前剩多少顯存（GB，多張取最大）；沒有或讀不到回 None。按開始時呼叫一次（不輪詢）。"""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=6, creationflags=0x08000000 if os.name == "nt" else 0)
        if out.returncode != 0:
            return None
        vals = [float(x.strip()) / 1024.0 for x in out.stdout.splitlines() if x.strip()]
        return max(vals) if vals else None
    except Exception:  # noqa: BLE001
        return None


def detect_hardware() -> HardwareInfo:
    logical = os.cpu_count() or 1
    names, vram = _query_nvidia()
    return HardwareInfo(
        ram_gb=_ram_gb(),
        logical_cores=logical,
        physical_cores=_physical_cores(logical),
        nvidia_gpus=names,
        vram_gb=vram,
    )


def recommend_profile(hw: HardwareInfo) -> str:
    # Windows 回報的總記憶體略少於標稱（16GB 機器約 15.7GB），門檻取 12 / 24 避免誤判
    if hw.has_nvidia and hw.vram_gb >= 11.5 and hw.ram_gb >= 15:
        return "flagship"
    if hw.has_nvidia and hw.vram_gb >= 3.5:
        return "advanced"
    if hw.ram_gb >= 12 and hw.physical_cores >= 4:
        return "standard"
    return "entry"


def apply_profile(cfg, profile_id: str) -> List[str]:
    """將 profile 預設值寫入 cfg，回傳實際有變動的欄位名稱。"""
    if profile_id not in PROFILES:
        return []
    changed = []
    for key, val in PROFILES[profile_id]["values"].items():
        if getattr(cfg, key, None) != val:
            setattr(cfg, key, val)
            changed.append(key)
    cfg.perf_profile = profile_id
    return changed


@dataclass(frozen=True)
class ThreadPlan:
    budget: int
    whisper_cpu: int  # Whisper 在 CPU 推論時
    whisper_gpu_host: int  # Whisper 在 GPU 推論時的主機端執行緒（特徵擷取等）
    nmt: int  # 離線 NMT（ctranslate2 intra_threads）
    speaker: int  # CAM++ 聲紋 ONNX intra_op

    def describe(self) -> str:
        return f"可用 {self.budget} 緒：Whisper CPU {self.whisper_cpu}／離線翻譯 {self.nmt}／聲紋 {self.speaker}"


def thread_plan(cfg=None, logical: Optional[int] = None, physical: Optional[int] = None) -> ThreadPlan:
    logical = logical or os.cpu_count() or 1
    physical = physical or _physical_cores(logical)
    profile = getattr(cfg, "perf_profile", "") or CUSTOM
    user_cap = int(getattr(cfg, "cpu_thread_budget", 0) or 0)
    # 以實體核心為準（SMT 對 int8 矩陣運算幫助有限），保留 1 核給 UI／音訊擷取／會議軟體
    budget = max(1, physical - 1) if physical > 2 else max(1, physical)
    if user_cap > 0:  # 使用者手動上限（可調高到全部邏輯執行緒，或調低讓出 CPU 給其他程式）
        budget = max(1, min(user_cap, logical))
    whisper_cpu = max(1, min(budget, _WHISPER_CPU_CAP.get(profile, 8)))
    if profile == "entry":
        whisper_cpu = max(1, min(whisper_cpu, budget - 1)) if budget > 2 else whisper_cpu
    # 離線翻譯與辨識同時進行時會互搶核心：給辨識之外剩餘的一半，至少 1、至多 4
    nmt = max(1, min(4, (budget - whisper_cpu // 2) // 2))
    speaker = 1 if profile == "entry" or budget <= 2 else 2
    whisper_gpu_host = max(1, min(4, budget // 2))
    return ThreadPlan(budget=budget, whisper_cpu=whisper_cpu, whisper_gpu_host=whisper_gpu_host, nmt=nmt, speaker=speaker)


_active_plan: Optional[ThreadPlan] = None
_plan_lock = threading.Lock()


def set_active_plan(plan: ThreadPlan) -> None:
    global _active_plan
    with _plan_lock:
        _active_plan = plan


def active_plan() -> ThreadPlan:
    with _plan_lock:
        plan = _active_plan
    return plan if plan is not None else thread_plan(None)
