"""內建 AI 離線翻譯（v3.10）：Hy-MT3-1.8B（Apache-2.0）＋ llama.cpp llama-server 子行程。

為什麼這樣做（HANDOFF §4 R）：
- 2026-12-04 以會議逐字稿 48 句盲評：Hy-MT3 Q4 正確度 4.25／5，勝過 Google（4.02）與 Argos（2.67）。
- 推論引擎用 llama.cpp 官方 Windows 版，按需下載（不進安裝檔、不新增 Python 套件 → QuickUpdate 即可升級）。
  有 NVIDIA 顯卡用 CUDA 12.4 版（每句約 0.2 秒），沒有就用 CPU 版（約 1.5 秒）。
  **不用 Vulkan 版**：實測在 NVIDIA 筆電上生成速度只有 CPU 的七成。
- CUDA 版需要的 cublas 直接用 app 已內建的 cublas64_12／cublasLt64_12（faster-whisper 用的同一套），
  只另外下載 NVIDIA 官方 cudart（PyPI nvidia-cuda-runtime-cu12，3.6 MB）。
- 所有下載檔案都固定版本並核對 SHA256；伺服器只綁 127.0.0.1、帶隨機 API key（避免網頁跨站呼叫本機服務），
  並放進 Windows Job Object：app 當掉或被結束時子行程一定跟著結束，不會殘留佔用顯存。
- 就緒判斷讀子行程輸出行（事件），不輪詢。RTX 50 系列第一次執行會即時編譯 CUDA 核心（單句可達 15 秒），
  因此啟動後先跑幾句暖機才標記可用，期間由呼叫端退回其他引擎。
"""

from __future__ import annotations

import collections
import contextlib
import ctypes
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

import httpx

from . import bidi, cuda_pack, pack_switch
from .config import APP_DIR, IS_FROZEN
from .diagnostics import get_logger

_log = get_logger("tlt.local_mt")

HYMT_PACK_ID = "hymt3"
HYMT7B_PACK_ID = "hymt3_7b"  # v3.47：高品質 7B（只在 NVIDIA 顯示卡、剩餘顯存夠時用）
# v3.47：剩餘顯存 ≥ 5.79 GB（7B 實測需求）＋ 1 GB 餘裕才用 7B；只在按開始時決定，會議中不換
HYMT7B_NEED_FREE_GB = 6.79
HYMT18_VRAM_GB = 1.9  # 1.8B 在顯示卡上實測用量（品質清查）
LLAMA_BUILD = "b12977"


@dataclass(frozen=True)
class Artifact:
    name: str
    url: str
    sha256: str
    size: int
    member: str = ""  # 只從壓縮檔取出這一個檔案（cudart wheel）


MODEL = Artifact(
    "Hy-MT3-1.8B-Q4_K_M.gguf",
    # 固定在 2026-11-24 發布的 revision，模型卡日後更新也不影響已驗證的檔案
    "https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/resolve/02969629feae5b30a9c084179517a5de188f8862/Hy-MT3-1.8B-Q4_K_M.gguf",
    "bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942",
    1348432160,
)
# v3.47：品質清查 +1.5 chrF、盲測 26:5（每句 0.17 → 0.29 秒、顯存 1.9 → 5.8 GB）；固定 2026-11-27 的 revision
MODEL_7B = Artifact(
    "Hy-MT3-7B-Q4_K_M.gguf",
    "https://huggingface.co/tencent/Hy-MT3-7B-GGUF/resolve/4447cb3fa166b0a9b7219fe942a7fa979ac46423/Hy-MT3-7B-Q4_K_M.gguf",
    "e08a5098918c6615e1a84fbe714637237bfdc832e17761bdde4bb65878eb17c9",
    5145531232,
)
_GH = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_BUILD}"
RUNTIMES: Dict[str, List[Artifact]] = {
    "cuda": [
        Artifact(f"llama-{LLAMA_BUILD}-bin-win-cuda-12.4-x64.zip", f"{_GH}/llama-{LLAMA_BUILD}-bin-win-cuda-12.4-x64.zip",
                 "0a95aeee1a1289fb88b982f40885d9a404a5d924d127c8f8b75e6242a24a9591", 375547503),
        Artifact("nvidia_cuda_runtime_cu12-12.9.79-py3-none-win_amd64.whl",
                 "https://files.pythonhosted.org/packages/59/df/e7c3a360be4f7b93cee39271b792669baeb3846c58a4df6dfcf187a7ffab/"
                 "nvidia_cuda_runtime_cu12-12.9.79-py3-none-win_amd64.whl",
                 "8e018af8fa02363876860388bd10ccb89eb9ab8fb0aa749aaf58430a9f7c4891", 3591604,
                 member="nvidia/cuda_runtime/bin/cudart64_12.dll"),
    ],
    "cpu": [
        Artifact(f"llama-{LLAMA_BUILD}-bin-win-cpu-x64.zip", f"{_GH}/llama-{LLAMA_BUILD}-bin-win-cpu-x64.zip",
                 "1c61e1b217253870cd32b1f8b066c8d9873776b30a3f26720f33468361dd78f8", 25598865),
    ],
}

# CPU 版：校正（試翻）測得每句中位數超過這個秒數 → 這台電腦太慢，平常不用它（改用線上或離線語言包）。
# v3.32：2.0 → 1.5。tools/app_cpu_bench.py --slow 把 CPU 調慢、真人會議 35 句，
# 講完到譯文（一半／最慢一成）與超過 3 秒的句數：試翻 1.17 秒 → 1.36／2.23 秒、2 句；1.39 → 1.70／2.69、4 句；
# 1.59 → 1.81／3.00、4 句；1.90 → 2.12／3.62、9 句。同樣的電腦用線上或語言包是 0.7／1.3 秒、0 句。
# 太慢不等於不能用：沒有線上、也沒有離線語言包可翻時，慢也比沒有好（HymtEngine.too_slow、start_async(force=True)）。
CPU_MAX_MEDIAN_S = 1.5
FINAL_TIMEOUT_S = 8.0
INTERIM_TIMEOUT_S = 4.0
READY_TIMEOUT_S = 120.0
AUTO_RESTARTS = 1
# Hy-MT3 模型卡建議參數（1.8B／7B）；固定 seed 讓同一句結果穩定
CACHE_RAM_MIB = 0  # v3.59：llama-server --cache-ram（0 = 不留；tools/llama_cache_bench.py）
SAMPLING = {"temperature": 0.7, "top_p": 0.6, "top_k": 20, "repeat_penalty": 1.05, "seed": 42}

_ZH_NAMES = {
    "zh-TW": "繁体中文", "zh-CN": "简体中文", "zh": "中文", "en": "英语", "ja": "日语", "ko": "韩语", "de": "德语",
    "fr": "法语", "es": "西班牙语", "vi": "越南语", "th": "泰语", "id": "印尼语", "pt": "葡萄牙语", "it": "意大利语",
    "ru": "俄语", "ar": "阿拉伯语",
}
_EN_NAMES = {
    "zh-TW": "Traditional Chinese", "zh-CN": "Simplified Chinese", "zh": "Chinese", "en": "English", "ja": "Japanese",
    "ko": "Korean", "de": "German", "fr": "French", "es": "Spanish", "vi": "Vietnamese", "th": "Thai",
    "id": "Indonesian", "pt": "Portuguese", "it": "Italian", "ru": "Russian", "ar": "Arabic",
}
SUPPORTED_TARGETS = frozenset(_EN_NAMES)

# 暖機句：長短、中英各種長度，讓 CUDA 即時編譯在使用者開口前做完
_WARMUP = (
    ("Okay, next slide.", "en", "zh-TW"),
    ("Can you send me the latest test report before Friday so we can review it together with the customer?", "en", "zh-TW"),
    ("我們下週再跟客戶確認一次出貨時程。", "zh", "en"),
    ("Basically the firmware update fixes the audio issue, but we still need to verify the camera tracking on the "
     "older models, and the team will share the results in the next meeting after the holiday.", "en", "zh-TW"),
)
_CALIBRATE = (
    ("So the main issue is that the device overheats after about two hours of continuous use.", "en", "zh-TW"),
    ("Let's move on to the next item on the agenda and come back to this later.", "en", "zh-TW"),
    ("這個問題我們這邊還沒辦法重現，可以再提供一次紀錄檔嗎？", "zh", "en"),
)


class PreviewCancelled(Exception):
    """v3.32：預翻譯被取消（這句要定稿了，翻譯引擎讓給定稿）。不是引擎壞掉：不換引擎、不算失敗。"""


_CANCEL = threading.local()


@contextlib.contextmanager
def cancellable(event: threading.Event):
    """這條執行緒在這段期間送出的預翻譯（interim=True）可以用 event 取消。"""
    prev = getattr(_CANCEL, "event", None)
    _CANCEL.event = event
    try:
        yield
    finally:
        _CANCEL.event = prev


def current_cancel() -> Optional[threading.Event]:
    return getattr(_CANCEL, "event", None)


# v3.33：定稿的譯文一邊產生一邊交出去（畫面上先用橘字顯示，翻完才變白字）。
# 慢的 CPU 上一句長句要翻 2–3 秒（調慢一半的 CPU：124 個字元 3.3 秒，時間幾乎都花在產生譯文），以前整句翻完才出字。
# 只在 llama-server 跑在 CPU 上時做：顯示卡上一句 0.1–0.3 秒，沒有差別、只是多刷畫面。
STREAM_ON_CPU_ONLY = True
_STREAM = threading.local()


@contextlib.contextmanager
def streaming(on_text: Callable[[str], None]):
    """這條執行緒在這段期間送出的定稿翻譯（interim=False），譯文產生到哪裡就把「到目前為止的整段」交給 on_text。"""
    prev = getattr(_STREAM, "cb", None)
    _STREAM.cb = on_text
    try:
        yield
    finally:
        _STREAM.cb = prev


def current_stream() -> Optional[Callable[[str], None]]:
    return getattr(_STREAM, "cb", None)


def partial_view(raw: str, dst: str) -> str:
    """還在產生的譯文給畫面看的樣子：最後一個字先不給（它可能是一個詞的前半，繁簡轉換要看下一個字：皇后／后來），
    目標是繁體中文就轉繁體。只是暫時顯示用，整句的檢查（空白、照抄原文、語言不對）等翻完照舊做。"""
    text = raw.lstrip()[:-1].rstrip()
    if text and dst == "zh-TW":
        from .zh_script import to_traditional_tw

        text = to_traditional_tw(text)
    return text


class HymtUnavailable(RuntimeError):
    """AI 離線翻譯目前不能用（未安裝、啟動中、啟動失敗或太慢），呼叫端應改用其他引擎。"""


def build_prompt(text: str, src: str, dst: str) -> str:
    """Hy-MT3 官方提示（無 system prompt）：牽涉中文時用中文提示、否則英文提示，語言用全名。"""
    if (src or "").startswith("zh") or dst.startswith("zh"):
        return f"将以下文本翻译为{_ZH_NAMES.get(dst, dst)}，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}"
    return (f"Translate the following text into {_EN_NAMES.get(dst, dst)}. Note that you should only output the "
            f"translated result without any additional explanation:\n\n{text}")


def max_tokens_for(text: str) -> int:
    """依原文長度限制輸出長度：模型偶發重複不停時不會卡住整條翻譯佇列。"""
    return max(48, min(600, 40 + int(len(text) * 1.6)))


_HAN = re.compile(r"[一-鿿]")
_TERM_CODE_RE = re.compile(r"\bZx[a-z]{1,2}\b")


def arabic_left(out: str) -> bool:
    """目標不是阿拉伯文，譯文卻還是一大段阿拉伯文（照抄原文）。夾一兩個照抄的人名不算。"""
    n = bidi.arabic_letters(out)
    return n >= 6 and n > 0.3 * len(re.sub(r"\s+", "", out))


def output_problem(out: str, src_text: str, dst: str = "", detail: Optional[list] = None) -> str:
    """回傳非空字串表示這句輸出不可用（改用其他引擎），內容只描述原因、不含語句。
    v3.11：dst 給定時也檢查語言對不對（翻成英文卻留一大段中文、翻成中文卻原封不動回英文）。
    v3.47：detail 給一個 list 時放進是哪一種檢查判的（cjk_left／latin_for_zh／echo…），給 log 用。"""
    def why(kind: str, check: str) -> str:
        if detail is not None:
            detail.append(check)
        return kind

    if not out.strip():
        return "empty"
    # 詞彙表代號（Zxa、Zxb…）不算英文字：全是縮寫的句子（例「VE, FAE, BOM.」）原樣輸出本來就對
    out = _TERM_CODE_RE.sub(" ", out)
    src_text = _TERM_CODE_RE.sub(" ", src_text)
    if not out.strip():
        return ""
    dense = re.sub(r"\s+", "", out)
    han = len(_HAN.findall(out))
    if dst and not dst.startswith(("zh", "ja", "ko")) and han >= 6 and han > 0.25 * len(dense):
        return why("untranslated", "cjk_left")
    if dst.startswith("zh") and han == 0 and not _HAN.search(src_text) and len(re.findall(r"[A-Za-z]{2,}", out)) >= 3:
        return why("untranslated", "latin_for_zh")
    if dst == "ar" and not bidi.arabic_letters(out) and len(re.findall(r"[A-Za-z]{2,}", out)) >= 3:
        return why("untranslated", "latin_for_ar")
    if dst and dst != "ar" and arabic_left(out):
        return why("untranslated", "arabic_left")
    src_units = max(1, len(re.findall(r"[一-鿿]", src_text)) or len(src_text.split()))
    out_units = len(re.findall(r"[一-鿿]", out)) or len(out.split())
    if out_units > 6 * src_units + 20:
        return why("too_long", "too_long")
    if len(src_text) > 12 and out.strip().lower() == src_text.strip().lower():
        return why("untranslated", "echo")
    return ""


def cublas_dirs() -> List[Path]:
    """找 cublas：NVIDIA 加速包（v4.0，app/cuda_pack.py）、3.x 內建的（_internal）、開發版 .venv 的 nvidia-cublas-cu12。"""
    if cuda_pack.switched_off():  # v4.0.10：使用者停用了加速包 → 不用顯示卡，不管 DLL 是哪裡來的
        return []
    cands: List[Path] = [cuda_pack.pack_dir()]
    if IS_FROZEN:
        cands += [APP_DIR / "_internal", APP_DIR]
    else:
        for sp in sys.path:
            if sp and sp.endswith("site-packages"):
                cands.append(Path(sp) / "nvidia" / "cublas" / "bin")
    return [d for d in cands if (d / "cublas64_12.dll").is_file() and (d / "cublasLt64_12.dll").is_file()]


def _runtime_file_wanted(base: str) -> bool:
    """只解出 llama-server 執行需要的檔案（不含其他工具的 exe 與 *-impl.dll）。"""
    low = base.lower()
    if low == "llama-server.exe":
        return True
    if not low.endswith(".dll"):
        return False
    return not low.endswith("-impl.dll") or low == "llama-server-impl.dll"


def pick_runtime(has_nvidia: bool) -> str:
    """v4.0：有 NVIDIA 顯示卡就裝顯示卡版。加速包還沒下載時同一套程式先用 CPU 跑（_on_cpu），下載好就直接換成顯示卡，不用重抓。"""
    return "cuda" if has_nvidia else "cpu"


def sha256_file(path: Path, cancel: Optional[threading.Event] = None) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("已取消下載")
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Windows Job Object：子行程隨 app 結束
# ---------------------------------------------------------------------------


class _KillOnCloseJob:
    def __init__(self) -> None:
        self.handle = None
        if os.name != "nt":
            return
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._k32 = k32

        class _Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32),
                        ("SchedulingClass", ctypes.c_uint32)]

        class _Io(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class _Ext(ctypes.Structure):
            _fields_ = [("Basic", _Basic), ("Io", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        h = k32.CreateJobObjectW(None, None)
        if not h:
            return
        info = _Ext()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):  # JobObjectExtendedLimitInformation
            self.handle = h

    def assign(self, proc: subprocess.Popen) -> bool:
        if not self.handle:
            return False
        return bool(self._k32.AssignProcessToJobObject(self.handle, int(proc._handle)))  # type: ignore[attr-defined]


_JOB: Optional[_KillOnCloseJob] = None
_JOB_LOCK = threading.Lock()


def _job() -> _KillOnCloseJob:
    global _JOB
    with _JOB_LOCK:
        if _JOB is None:
            _JOB = _KillOnCloseJob()
        return _JOB


def exit_code_text(code: Optional[int]) -> str:
    """結束碼；Windows 當掉是很大的數字（0xC0000005＝存取違規），用十六進位比較好認。"""
    if code is None:
        return ""
    return f"，結束碼 0x{code & 0xFFFFFFFF:08X}" if code < 0 or code > 0xFFFF else f"，結束碼 {code}"


def failure_tail(lines: List[str], limit: int = 400) -> str:
    """啟動失敗時要給人看的那幾行：有 error／failed 的行優先，否則最後幾行；太長時保留結尾（真正的原因通常在最後）。"""
    keys = ("error", "failed", "fail:", "exception", "abort", "out of memory")
    picked = [ln for ln in lines if any(k in ln.lower() for k in keys)][-4:] or lines[-6:]
    text = " | ".join(x.strip() for x in picked)
    return text if len(text) <= limit else "…" + text[-(limit - 1):]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# llama-server 子行程
# ---------------------------------------------------------------------------


class LlamaServer:
    def __init__(self, cmd_prefix: List[str], model: Path, *, ngl: int, threads: int, env_path: List[Path],
                 ready_timeout: float = READY_TIMEOUT_S) -> None:
        self.port = _free_port()
        self.ngl = ngl
        self.api_key = secrets.token_urlsafe(24)
        self.log: "collections.deque[str]" = collections.deque(maxlen=60)
        self._ready = threading.Event()
        self.failure = ""
        args = list(cmd_prefix) + [
            "-m", str(Path(model).resolve()), "--host", "127.0.0.1", "--port", str(self.port), "--api-key", self.api_key,
            "-c", "4096", "-np", "2", "-ngl", str(ngl), "-t", str(threads), "-tb", str(threads),
            "--no-webui", "--jinja",
            # v3.59（#75）：不留句子快取。預設上限 8 GB，會議的句子幾乎不重複，4 小時長了 3.2 GB；關掉後翻譯時間一樣
            "--cache-ram", str(CACHE_RAM_MIB),
        ]
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join([str(p) for p in env_path] + [env.get("PATH", "")])
        # RTX 50 系列在 CUDA 12.4 版上要即時編譯核心；放大快取避免被其他程式擠掉後每次重編
        env.setdefault("CUDA_CACHE_MAXSIZE", str(4 << 30))
        if ngl == 0:
            # v3.16：CPU 重試時把顯卡藏起來。CUDA 版即使 -ngl 0 也會初始化顯卡，驅動出狀況時（實際發生過）
            # GPU 和 CPU 兩次都在載入模型時直接當掉，AI 離線翻譯整場不能用。
            env["CUDA_VISIBLE_DEVICES"] = "-1"
        self.proc = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace", env=env, cwd=str(Path(cmd_prefix[-1]).parent),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        _job().assign(self.proc)
        threading.Thread(target=self._pump, name="HymtServerLog", daemon=True).start()
        self._client = httpx.Client(timeout=httpx.Timeout(FINAL_TIMEOUT_S, connect=1.0, write=2.0, pool=2.0),
                                    headers={"Authorization": f"Bearer {self.api_key}"})
        if not self._ready.wait(ready_timeout):
            self.failure = self.failure or "timeout"
        if self.failure or not self.alive():
            try:
                code = self.proc.wait(timeout=2.0) if self.failure else self.proc.poll()  # 輸出結束時行程可能還沒完全退出
            except subprocess.TimeoutExpired:
                code = None
            self.stop()
            raise HymtUnavailable(f"llama-server 啟動失敗（{self.failure or 'exited'}{exit_code_text(code)}）：{failure_tail(list(self.log))}")

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            line = line.rstrip()
            self.log.append(line)
            low = line.lower()
            if "listening on http" in low:
                self._ready.set()
            elif "failed to load model" in low or "unknown model architecture" in low or "out of memory" in low:
                self.failure = self.failure or line.strip()[:200]
        self.failure = self.failure or "exited"
        self._ready.set()

    def alive(self) -> bool:
        return self.proc.poll() is None

    def chat(self, prompt: str, *, max_tokens: int, timeout: float, cancel: Optional[threading.Event] = None,
             on_delta: Optional[Callable[[str], None]] = None) -> str:
        url = f"http://127.0.0.1:{self.port}/v1/chat/completions"
        body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens, **SAMPLING}
        limits = httpx.Timeout(timeout, connect=1.0, write=2.0, pool=timeout)
        if cancel is None and on_delta is None:
            r = self._client.post(url, json={**body, "stream": False}, timeout=limits)
            r.raise_for_status()
            return str(r.json()["choices"][0]["message"]["content"] or "")
        # v3.32 可取消：一塊一塊收，每收到一塊看一次要不要停。停＝關掉連線，llama-server 發現對方斷線就停下那個 slot，
        # 兩個執行緒馬上讓給定稿（量過：定稿跟預翻譯同時跑時，定稿要花快三倍的時間）。
        # v3.33 on_delta：每多產生一塊就把到目前為止的整段交出去（定稿一邊翻一邊顯示）。
        if cancel is not None and cancel.is_set():
            raise PreviewCancelled()
        deadline = time.monotonic() + timeout
        parts: List[str] = []
        with self._client.stream("POST", url, json={**body, "stream": True}, timeout=limits) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if cancel is not None and cancel.is_set():
                    raise PreviewCancelled()
                if time.monotonic() > deadline:
                    raise httpx.ReadTimeout("deadline")
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    delta = json.loads(data)["choices"][0].get("delta") or {}
                except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                    continue
                piece = delta.get("content")
                if piece:
                    parts.append(str(piece))
                    if on_delta is not None:
                        try:
                            on_delta("".join(parts))
                        except Exception:  # 顯示那一頭出錯不能讓這句翻不出來
                            _log.debug("stream callback failed", exc_info=True)
        return "".join(parts)

    def stop(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


# ---------------------------------------------------------------------------
# 安裝與執行管理（每個資料夾一個實例，整個 app 共用一個 llama-server）
# ---------------------------------------------------------------------------

STATE_IDLE = "idle"
STATE_STARTING = "starting"
STATE_READY = "ready"
STATE_FAILED = "failed"
STATE_TOO_SLOW = "too_slow"


class HymtEngine:
    def __init__(self, base_dir: Path) -> None:
        self.dir = base_dir / HYMT_PACK_ID
        self._lock = threading.RLock()
        self.rejects: Dict[str, int] = {}  # v3.47：輸出被判不能用的次數，鍵＝"final／preview:種類:哪一種檢查"
        self._server: Optional[LlamaServer] = None
        self._state = STATE_IDLE
        self._detail = ""
        self._start_thread: Optional[threading.Thread] = None
        self._gen = 0  # stop()／delete() 後遞增，讓舊的啟動執行緒放棄
        # 失敗（啟動失敗或執行中當掉）後自動重啟的剩餘次數；每次 stop()（停止翻譯）重設。
        # 避免壞掉的推論程式被「每一句都觸發一次啟動」變成無限重啟。
        self._auto_restarts_left = AUTO_RESTARTS
        self._too_slow = False  # 這次執行校正過、太慢（manifest 也會記；這個旗標讓沒有 manifest 的情況也記得）
        self._inflight = 0  # 正在翻的句數（停用離線包時等它們翻完才關，release_when_idle）
        self._started_on_cpu: Optional[bool] = None  # 現在這個伺服器啟動時是不是只能用 CPU；沒有啟動＝None（_cpu_now）
        self.cmd_override: Optional[List[str]] = None  # 測試用：以假伺服器取代 llama-server.exe
        self.on_state: Optional[Callable[[str, str], None]] = None

    GPU_ONLY = False
    LABEL = "Hy-MT3"
    PACK_ID = HYMT_PACK_ID

    def switched_off(self) -> bool:
        """v4.0.10：使用者在 📦 清單停用了這一包（或它要靠的那一包）。檔案還在，只是不用。"""
        return pack_switch.is_off(self.PACK_ID, self.dir.parent)

    # ---- 安裝 ----
    @property
    def model_path(self) -> Path:
        return self.dir / MODEL.name

    def runtime_dir(self, rt: str) -> Path:
        return self.dir / rt

    @property
    def manifest_path(self) -> Path:
        return self.dir / "install.json"

    def manifest(self) -> dict:
        try:
            return json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_manifest(self, data: dict) -> None:
        tmp = self.manifest_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.manifest_path)

    def installed_runtime(self) -> str:
        m = self.manifest()
        rt = m.get("runtime", "")
        if rt in RUNTIMES and m.get("model_sha256") == MODEL.sha256 and m.get("llama_build") == LLAMA_BUILD:
            if self.model_path.is_file() and self.model_path.stat().st_size == MODEL.size and (self.dir / rt / "llama-server.exe").is_file():
                return rt
        return ""

    def is_installed(self) -> bool:
        return bool(self.installed_runtime())

    def _on_cpu(self) -> bool:
        """現在只能用 CPU 跑：裝的是 CPU 版，或裝了顯示卡版但 NVIDIA 加速包還沒下載（v4.0）。"""
        rt = self.installed_runtime()
        return rt == "cpu" or (rt == "cuda" and not cublas_dirs())

    def _cpu_now(self) -> bool:
        """v4.0.10：現在翻譯是不是用 CPU。伺服器開著（或正在啟動）就照它啟動時的樣子：會議中停用／啟用加速包不影響它，
        下次按開始才換；不然會議中停用 NVIDIA 加速包，會馬上被以前「CPU 太慢」的紀錄擋掉、改送線上。"""
        with self._lock:
            if self._state in (STATE_STARTING, STATE_READY) and self._started_on_cpu is not None:
                return self._started_on_cpu
        return self._on_cpu()

    def gpu_libs_ready(self) -> None:
        """v4.0：NVIDIA 加速包剛下載好 → 之前用 CPU 試翻「太慢」的結論不算數。正在用的先用完，下次按開始就改用顯示卡。"""
        with self._lock:
            self._too_slow = False
            if self._state == STATE_TOO_SLOW:
                self._state, self._detail = STATE_IDLE, ""

    @staticmethod
    def download_mb(runtime: str) -> float:
        return (MODEL.size + sum(a.size for a in RUNTIMES[runtime])) / (1024 * 1024)

    def disk_mb(self) -> float:
        if not self.dir.is_dir():
            return 0.0
        return sum(p.stat().st_size for p in self.dir.rglob("*") if p.is_file()) / (1024 * 1024)

    def install(self, runtime: str, on_progress: Callable[[float, str], None], cancel: threading.Event,
                client: Optional[httpx.Client] = None) -> None:
        """下載＋驗證＋解壓。可續傳（.part）；任何一個檔案 SHA256 不符就整個失敗、不留下半套。"""
        if runtime not in RUNTIMES:
            raise ValueError(runtime)
        self.dir.mkdir(parents=True, exist_ok=True)
        dl_dir = self.dir / ".download"
        dl_dir.mkdir(exist_ok=True)
        arts = [MODEL] + RUNTIMES[runtime]
        total = sum(a.size for a in arts)
        done_before = 0
        own = client is None
        cli = client or httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0), follow_redirects=True)
        try:
            for a in arts:
                dest = (self.dir if a is MODEL else dl_dir) / a.name
                if not (dest.is_file() and dest.stat().st_size == a.size):
                    self._download(cli, a, dest, lambda got, base=done_before: on_progress(
                        min(0.97, (base + got) / total),
                        f"下載中 {int(min(0.97, (base + got) / total) * 100)}%（{(base + got) / 1048576:.0f} / {total / 1048576:.0f} MB）"), cancel)
                on_progress(min(0.97, (done_before + a.size) / total), f"驗證檔案 {a.name[:28]}…")
                if sha256_file(dest, cancel) != a.sha256:
                    dest.unlink(missing_ok=True)
                    raise RuntimeError(f"檔案驗證失敗（SHA256 不符）：{a.name}")
                done_before += a.size
            on_progress(0.98, "正在解壓縮推論程式…")
            stage = self.dir / f".{runtime}.new"
            shutil.rmtree(stage, ignore_errors=True)
            stage.mkdir()
            for a in RUNTIMES[runtime]:
                with zipfile.ZipFile(dl_dir / a.name) as zf:
                    for info in zf.infolist():
                        nm = info.filename.replace("\\", "/")
                        base = nm.rsplit("/", 1)[-1]
                        if a.member:
                            if nm != a.member:
                                continue
                        elif not _runtime_file_wanted(base):
                            continue
                        if not base or ".." in nm:
                            continue
                        with zf.open(info) as src, (stage / base).open("wb") as out:
                            shutil.copyfileobj(src, out, 1 << 20)
                        if cancel.is_set():
                            raise InterruptedError("已取消下載")
            if not (stage / "llama-server.exe").is_file():
                raise RuntimeError("推論程式壓縮檔缺少 llama-server.exe")
            with self._lock:
                self._stop_locked()
                final = self.dir / runtime
                shutil.rmtree(final, ignore_errors=True)
                stage.replace(final)
                for other in RUNTIMES:
                    if other != runtime:
                        shutil.rmtree(self.dir / other, ignore_errors=True)
                self._save_manifest({"runtime": runtime, "llama_build": LLAMA_BUILD, "model": MODEL.name,
                                     "model_sha256": MODEL.sha256, "installed_at": time.strftime("%Y-%m-%d %H:%M:%S")})
                self._state, self._detail = STATE_IDLE, ""
            shutil.rmtree(dl_dir, ignore_errors=True)
        finally:
            if own:
                cli.close()

    @staticmethod
    def _download(cli: httpx.Client, a: Artifact, dest: Path, on_bytes: Callable[[int], None], cancel: threading.Event) -> None:
        part = dest.with_name(dest.name + ".part")
        have = part.stat().st_size if part.is_file() else 0
        if have > a.size:
            part.unlink()
            have = 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        with cli.stream("GET", a.url, headers=headers) as r:
            if r.status_code == 416:  # 已下載完整
                r.read()
            else:
                r.raise_for_status()
                if have and r.status_code != 206:  # 伺服器不支援續傳 → 重新下載
                    have = 0
                mode = "ab" if have else "wb"
                got = have
                last = 0.0
                with part.open(mode) as f:
                    for chunk in r.iter_bytes(1 << 17):
                        if cancel.is_set():
                            raise InterruptedError("已取消下載")
                        f.write(chunk)
                        got += len(chunk)
                        now = time.monotonic()
                        if now - last > 0.25:
                            last = now
                            on_bytes(got)
        if part.stat().st_size != a.size:
            raise RuntimeError(f"下載不完整：{a.name}")
        os.replace(part, dest)

    def delete(self) -> None:
        with self._lock:
            self._stop_locked()
            shutil.rmtree(self.dir, ignore_errors=True)
            self._state, self._detail = STATE_IDLE, ""
            self._too_slow = False

    # ---- 執行 ----
    def state(self) -> tuple[str, str]:
        with self._lock:
            return self._state, self._detail

    def _set_state(self, st: str, detail: str = "", gen: Optional[int] = None) -> None:
        with self._lock:
            if gen is not None and gen != self._gen:  # 啟動期間已被 stop()／delete()：不要蓋掉新狀態
                return
            self._state, self._detail = st, detail
        cb = self.on_state
        if cb is not None:
            try:
                cb(st, detail)
            except Exception:
                pass

    def usable(self) -> bool:
        """已安裝且（CPU 版）速度校正通過；不代表伺服器已啟動。"""
        rt = self.installed_runtime()
        if not rt or self.switched_off():
            return False
        if self._cpu_now() and self._slow_on_record():
            return False
        with self._lock:
            return self._state != STATE_TOO_SLOW

    def _slow_on_record(self) -> bool:
        med = self.manifest().get("cpu_median_s")
        return self._too_slow or (isinstance(med, (int, float)) and med > CPU_MAX_MEDIAN_S)

    def too_slow(self) -> bool:
        """v3.32：裝了、但 CPU 版試翻太慢。平常不用（usable() 為 False）；沒有別的翻譯可用時才當最後手段，
        用 start_async(force=True) 啟動。"""
        if not self._cpu_now() or self.switched_off():
            return False
        if self._slow_on_record():
            return True
        with self._lock:
            return self._state == STATE_TOO_SLOW

    def gave_up(self) -> bool:
        """v4.0.10：啟動失敗或當掉，自動重開的次數也用完了（按開始或停止才會再試）。"""
        with self._lock:
            return self._state == STATE_FAILED and self._auto_restarts_left <= 0

    def ready(self) -> bool:
        with self._lock:
            return self._state == STATE_READY and self._server is not None and self._server.alive()

    def start_async(self, threads: int = 4, force: bool = False) -> bool:
        """背景啟動（已在啟動或已就緒則不重複）。回傳是否有新的啟動。
        失敗狀態下只會自動重試 AUTO_RESTARTS 次，之後要等使用者重新開始翻譯（stop() 會重設）。
        force（v3.32）：太慢的也啟動（最後手段），不再校正，就緒時的說明是 "cpu_slow"。"""
        force = bool(force) and self.too_slow()
        with self._lock:
            if not self.usable() and not force:
                return False
            if self._state == STATE_READY and self._server is not None and self._server.alive():
                return False
            if self._start_thread is not None and self._start_thread.is_alive():
                return False
            if self._state == STATE_FAILED:
                if self._auto_restarts_left <= 0:
                    return False
                self._auto_restarts_left -= 1
            gen = self._gen
            self._started_on_cpu = self._on_cpu()
            self._state, self._detail = STATE_STARTING, ""
            t = threading.Thread(target=self._start_worker, args=(gen, max(1, threads), force), name="HymtStart", daemon=True)
            self._start_thread = t
        t.start()
        return True

    def wait_ready(self, timeout: float) -> bool:
        t = self._start_thread
        if t is not None:
            t.join(timeout)
        return self.ready()

    def _start_worker(self, gen: int, threads: int, force: bool = False) -> None:
        rt = self.installed_runtime()
        on_cpu = self._on_cpu()
        rt_dir = self.runtime_dir(rt)
        cmd = self.cmd_override or [str(rt_dir / "llama-server.exe")]
        env_path = [rt_dir] + (cublas_dirs() if rt == "cuda" else [])
        t0 = time.monotonic()
        srv: Optional[LlamaServer] = None
        # 顯存不足等 GPU 失敗 → 同一套程式改用 CPU（7B 只用顯示卡：CPU 上每句 8 秒）
        attempts = [99] if self.GPU_ONLY else ([0] if on_cpu else [99, 0])
        last_exc: Optional[Exception] = None
        for ngl in attempts:
            try:
                srv = LlamaServer(cmd, self.model_path, ngl=ngl, threads=threads, env_path=env_path)
                break
            except Exception as exc:
                last_exc = exc
                _log.warning("Hy-MT3 server start failed (ngl=%d): %s", ngl, exc)
        if srv is None:
            self._set_state(STATE_FAILED, str(last_exc)[:200], gen)
            return
        try:
            for text, s, d in _WARMUP:
                srv.chat(build_prompt(text, s, d), max_tokens=max_tokens_for(text), timeout=90.0)
            if srv.ngl == 0 and not force:
                med = self._calibrate(srv)
                m = self.manifest()
                m["cpu_median_s"] = round(med, 3)
                self._save_manifest(m)
                self._too_slow = med > CPU_MAX_MEDIAN_S
                if med > CPU_MAX_MEDIAN_S:
                    srv.stop()
                    _log.info("Hy-MT3 on CPU too slow: median %.2fs > %.1fs", med, CPU_MAX_MEDIAN_S)
                    self._set_state(STATE_TOO_SLOW, f"{med:.1f}", gen)
                    return
        except Exception as exc:
            srv.stop()
            _log.warning("Hy-MT3 warmup failed: %s", exc)
            self._set_state(STATE_FAILED, f"warmup: {exc}"[:200], gen)
            return
        with self._lock:
            if gen != self._gen:  # 啟動期間被要求停止或刪除
                srv.stop()
                return
            self._server = srv
            self._started_on_cpu = on_cpu
        _log.info("%s ready (%s, ngl=%d, %.1fs incl. warmup)", self.LABEL, rt, srv.ngl, time.monotonic() - t0)
        self._set_state(STATE_READY, rt if srv.ngl else ("cpu_slow" if force else "cpu"))

    @staticmethod
    def _calibrate(srv: LlamaServer) -> float:
        secs = []
        for text, s, d in _CALIBRATE:
            t0 = time.perf_counter()
            srv.chat(build_prompt(text, s, d), max_tokens=max_tokens_for(text), timeout=30.0)
            secs.append(time.perf_counter() - t0)
        return statistics.median(secs)

    def translate(self, text: str, src: str, dst: str, *, interim: bool = False) -> str:
        with self._lock:
            self._inflight += 1
        try:
            return self._translate(text, src, dst, interim=interim)
        finally:
            with self._lock:
                self._inflight -= 1

    def _translate(self, text: str, src: str, dst: str, *, interim: bool = False) -> str:
        with self._lock:
            srv = self._server if self._state == STATE_READY else None
        if srv is None or not srv.alive():
            if srv is not None:
                self._on_server_died(srv)
            raise HymtUnavailable(self._state)
        if dst not in SUPPORTED_TARGETS:
            raise HymtUnavailable(f"unsupported target {dst}")
        cancel = current_cancel() if interim else None
        extra: dict = {"cancel": cancel} if cancel is not None else {}
        sink = None if interim else current_stream()
        if sink is not None and (srv.ngl == 0 or not STREAM_ON_CPU_ONLY):
            seen = {"text": ""}

            def on_delta(acc: str, _sink=sink) -> None:
                view = partial_view(acc, dst)
                if view and view != seen["text"]:
                    seen["text"] = view
                    _sink(view)

            extra["on_delta"] = on_delta
        try:
            out = srv.chat(build_prompt(text, src, dst), max_tokens=max_tokens_for(text),
                           timeout=INTERIM_TIMEOUT_S if interim else FINAL_TIMEOUT_S, **extra).strip()
        except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
            if not srv.alive():
                self._on_server_died(srv)
            raise HymtUnavailable(f"server: {type(exc).__name__}") from exc
        except httpx.HTTPStatusError as exc:
            raise HymtUnavailable(f"http {exc.response.status_code}") from exc
        except httpx.TimeoutException as exc:
            raise HymtUnavailable("timeout") from exc
        checks: list = []
        bad = output_problem(out, text, dst, checks)
        if bad:
            kind = f"{'preview' if interim else 'final'}:{bad}:{checks[0] if checks else bad}"
            self.rejects[kind] = self.rejects.get(kind, 0) + 1  # v3.47：定稿／預覽分開記（只有種類與次數）
            _log.info("Hy-MT3 output rejected (%s, %s by %s check, %d so far)", "preview" if interim else "final", bad,
                      checks[0] if checks else bad, self.rejects[kind])
            raise HymtUnavailable(f"output {bad}")
        if dst == "zh-TW":
            from .zh_script import to_traditional_tw

            out = to_traditional_tw(out)
        return out

    def _on_server_died(self, srv: LlamaServer) -> None:
        with self._lock:
            if self._server is not srv:
                return
            self._server = None
        _log.warning("Hy-MT3 server exited unexpectedly (code=%s): %s", srv.proc.poll(), " | ".join(list(srv.log)[-4:])[:300])
        self._set_state(STATE_FAILED, "server exited")

    def _stop_locked(self) -> None:
        self._gen += 1
        self._auto_restarts_left = AUTO_RESTARTS
        self._started_on_cpu = None
        srv, self._server = self._server, None
        if self._state in (STATE_READY, STATE_STARTING, STATE_FAILED):
            self._state, self._detail = STATE_IDLE, ""
        if srv is not None:
            srv.stop()

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def release_when_idle(self, still_off: Optional[Callable[[], bool]] = None, timeout_s: float = 2 * FINAL_TIMEOUT_S) -> threading.Thread:
        """v4.0.10：這一包被停用 → 正在翻的那一句翻完才關掉伺服器、放掉記憶體（鐵則 U32：不能掉句）。
        下一句起 usable() 已經是 False，不會再有新的句子進來。等的時候又被啟用（still_off() 變成 False）就不關。"""
        still_off = still_off or self.switched_off

        def work() -> None:
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                with self._lock:
                    if not still_off():
                        return
                    if self._inflight <= 0:
                        break
                time.sleep(0.05)
            with self._lock:
                if still_off():
                    self._stop_locked()

        t = threading.Thread(target=work, name="HymtRelease", daemon=True)
        t.start()
        return t

    def renew_if_accel_changed(self) -> bool:
        """v4.0.10：NVIDIA 加速包在上次啟動之後被停用／啟用 → 關掉現在的伺服器，讓它照現在的狀態重新啟動。
        只在按「開始翻譯」時呼叫，會議中不換。"""
        with self._lock:
            if self._state not in (STATE_STARTING, STATE_READY) or self._started_on_cpu in (None, self._on_cpu()):
                return False
            self._stop_locked()
        _log.info("%s restarted: GPU pack switched on or off", self.LABEL)
        return True


_ENGINES: Dict[str, HymtEngine] = {}
_ENGINES_LOCK = threading.Lock()


class HymtBigEngine(HymtEngine):
    """v3.47：Hy-MT3-7B。模型放在自己的資料夾（hymt3_7b），推論程式用 1.8B 那包已裝好的 CUDA 版；只在顯示卡上跑。
    使用者在 📦 清單按了才下載（U27）；要先裝 1.8B 那包（CUDA 版）。"""

    GPU_ONLY = True
    LABEL = "Hy-MT3-7B"
    PACK_ID = HYMT7B_PACK_ID

    def __init__(self, base_dir: Path, base: HymtEngine) -> None:
        super().__init__(base_dir)
        self.dir = Path(base_dir) / HYMT7B_PACK_ID
        self._base = base

    @property
    def model_path(self) -> Path:
        return self.dir / MODEL_7B.name

    def runtime_dir(self, rt: str) -> Path:
        return self._base.dir / rt

    def installed_runtime(self) -> str:
        if self._base.installed_runtime() != "cuda" or not cublas_dirs():  # v4.0：沒有加速包就沒有顯示卡可用
            return ""
        m = self.manifest()
        if m.get("model_sha256") == MODEL_7B.sha256 and self.model_path.is_file() and self.model_path.stat().st_size == MODEL_7B.size:
            return "cuda"
        return ""

    def model_on_disk(self) -> bool:
        m = self.manifest()
        return m.get("model_sha256") == MODEL_7B.sha256 and self.model_path.is_file()

    @staticmethod
    def download_mb(runtime: str = "cuda") -> float:
        return MODEL_7B.size / (1024 * 1024)

    def usable(self) -> bool:
        return bool(self.installed_runtime()) and not self.switched_off()

    def too_slow(self) -> bool:
        return False

    def install(self, runtime: str, on_progress: Callable[[float, str], None], cancel: threading.Event,
                client: Optional[httpx.Client] = None) -> None:
        if self._base.installed_runtime() != "cuda":
            raise RuntimeError("請先下載「🧠 AI 高品質離線翻譯（Hy-MT3）」（要有 NVIDIA 顯示卡）")
        if not cublas_dirs():
            raise RuntimeError("請先下載「⚡ NVIDIA 顯示卡加速」")
        self.dir.mkdir(parents=True, exist_ok=True)
        a = MODEL_7B
        own = client is None
        cli = client or httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0), follow_redirects=True)
        try:
            dest = self.model_path
            if not (dest.is_file() and dest.stat().st_size == a.size):
                self._download(cli, a, dest, lambda got: on_progress(
                    min(0.97, got / a.size), f"下載中 {int(min(0.97, got / a.size) * 100)}%（{got / 1048576:.0f} / {a.size / 1048576:.0f} MB）"),
                    cancel)
            on_progress(0.98, f"驗證檔案 {a.name[:28]}…")
            if sha256_file(dest, cancel) != a.sha256:
                dest.unlink(missing_ok=True)
                raise RuntimeError(f"檔案驗證失敗（SHA256 不符）：{a.name}")
            with self._lock:
                self._save_manifest({"model": a.name, "model_sha256": a.sha256, "installed_at": time.strftime("%Y-%m-%d %H:%M:%S")})
                self._state, self._detail = STATE_IDLE, ""
        finally:
            if own:
                cli.close()


def choose_hymt_size(big_usable: bool, free_vram_gb: Optional[float]) -> str:
    """v3.47：按開始時決定這場用哪一個（"7b"／"1.8b"）。剩餘顯存讀不到就當不夠。"""
    if big_usable and free_vram_gb is not None and free_vram_gb >= HYMT7B_NEED_FREE_GB:
        return "7b"
    return "1.8b"


def engine_for(base_dir: Path) -> HymtEngine:
    """同一個離線模型資料夾只有一個引擎（app 內多個 OfflineNmtManager 共用同一個 llama-server）。"""
    key = str(Path(base_dir).resolve()).lower()
    with _ENGINES_LOCK:
        eng = _ENGINES.get(key)
        if eng is None:
            eng = _ENGINES[key] = HymtEngine(Path(base_dir))
        return eng


def shutdown_all() -> None:
    with _ENGINES_LOCK:
        engines = list(_ENGINES.values()) + list(_BIG_ENGINES.values())
    for e in engines:
        e.stop()


_BIG_ENGINES: Dict[str, "HymtBigEngine"] = {}


def big_engine_for(base_dir: Path) -> "HymtBigEngine":
    """v3.47：7B 也是一個資料夾一個引擎。"""
    key = str(Path(base_dir).resolve()).lower()
    base = engine_for(base_dir)  # 先拿（同一把鎖不能重進）
    with _ENGINES_LOCK:
        eng = _BIG_ENGINES.get(key)
        if eng is None:
            eng = _BIG_ENGINES[key] = HymtBigEngine(Path(base_dir), base)
        return eng
