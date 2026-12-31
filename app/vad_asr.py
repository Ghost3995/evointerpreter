from __future__ import annotations

import ctypes
import dataclasses
import gc
import io
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
import wave
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import httpx
import numpy as np

from . import perf, stt_gate, whisper_download
from .config import BUNDLE_DIR, AppConfig
from .speaker_id import SpeakerChangeDetector, VoiceprintEncoder
from .zh_script import has_english_clause, mixed_language_flip

_log = logging.getLogger("tlt.asr")


def _han_count(text: str) -> int:
    return sum(1 for c in text or "" if "\u4e00" <= c <= "\u9fff")


# v3.24：自動偵測判成英文、但中文機率至少這麼高 → 用中文再聽一次（乾淨中文才採用）
ZH_RECHECK_PROB = 0.25

SAMPLE_RATE = 16000
# v3.16：顯示卡不能用、退回 CPU 時，這些模型照原設定跑；其他（small 以上）暫用 base（實測見 _ensure_model）
CPU_OK_MODELS = ("tiny", "tiny.en", "base", "base.en")
CPU_FALLBACK_MODEL = "base"
FRAME_SAMPLES = 512
CONTEXT_SAMPLES = 64

# Whisper 對靜音／底噪／句尾殘響常幻想出的整句（比對前先去掉句尾標點、轉小寫）。
# 影片片尾類：會議裡幾乎不會真的有人這樣說，短片段就直接丟。
HALLUCINATION_SIGNATURES = {
    "thanks for watching",
    "thank you for watching",
    "thank you for watching this video",
    "please subscribe",
    "mbc",
    "subtitles by",
    "amara.org",
    "ご視聴ありがとうございました",
    "字幕",
    # v3.23 日文／韓文來源：Whisper 在靜音、音樂上常見的片尾句
    "チャンネル登録よろしくお願いします",
    "チャンネル登録お願いします",
    "시청해 주셔서 감사합니다",
    "시청해주셔서 감사합니다",
    "구독과 좋아요 부탁드립니다",
    "구독과 좋아요",
    "자막 제공",
}
# 客套類：會議裡真的有人會說（AMI 實測真的「Thank you」比幻覺多），所以只在串流 VAD
# 幾乎沒聽到人聲時才丟（v3.11 以前只看長度 < 2.2 秒，AMI 上 15 句真的 Thank you 吃掉 13 句）。
HALLUCINATION_POLITE = {
    "thank you",
    "thank you very much",
    "thank you so much",
    "thanks",
    "thanks a lot",
    "thank you all",
    "thank you everyone",
    "you",
    "bye",
    "bye bye",
    "ありがとうございました",
    "ありがとうございます",
    "감사합니다",
    "고맙습니다",
    "شكرا",
    "شكرًا",
    "شكراً",
    "موسيقى",  # 「音樂」：聽到音樂時寫的標記
}
HALLUCINATION_EXACT = HALLUCINATION_SIGNATURES | HALLUCINATION_POLITE  # 舊名稱保留
# v3.13：歌曲／影片片尾工作人員名單（v3.12 錄影時雙向對話出現「詞、作曲、編曲 初音ミク」）：
# 會議裡不會有人一口氣說兩個以上的職稱，或提到 VOCALOID 歌手名
CREDIT_WORD_RE = re.compile(r"作詞|作词|作曲|編曲|编曲|混音|母帶|母带|作詞家|演唱|字幕製作|字幕制作|翻譯字幕|翻译字幕")
CREDIT_NAME_RE = re.compile(r"初音ミク|初音未來|初音未来|ボーカロイド|VOCALOID|鏡音|巡音", re.IGNORECASE)
# v3.26（#51）：中文來源在音樂／鈴聲上的片尾字幕句（tools/whisper_voice_bench.py --lang zh 的鈴聲 4 分鐘冒出「字幕志愿者 李宗盛」）。
# 會議、影片對白裡不會有人這樣講，整句只要出現就丟（不看長度）。
CREDIT_LINE_RE = re.compile(
    r"字幕志[愿願]者|字幕由.{0,24}(?:提供|製作|制作)|字幕\s*by(?![a-z])|[请請]不吝[点點][赞贊讚]|明[镜鏡][与與][点點][点點]|中文字幕\s*[:：]?\s*[志製制]", re.IGNORECASE)
# 整句只有「職稱 人名」（詞曲 李宗盛、作詞：某某）：中間要有空白或冒號（真的在講「作曲很難」不會有），人名 2～5 個字
# 不放「字幕／翻譯／校對」：這個程式的使用者真的會講「字幕 太小了」；那幾種片尾句由 CREDIT_LINE_RE 處理
_CREDIT_ROLE = r"(?:[詞词]曲|作[詞词]|作曲|[編编]曲|演唱|[監监]製|[监監]制|制作人|製作人)"
CREDIT_ROLE_NAME_RE = re.compile(
    # 單一職稱，或用・、/ 接起來的幾個（詞・作曲 李宗盛；接起來時才接受單一個「詞」「曲」字）
    r"^(?:" + _CREDIT_ROLE + r"|(?:" + _CREDIT_ROLE + r"|[詞词曲])(?:\s*[・·、/&]\s*(?:" + _CREDIT_ROLE + r"|[詞词曲]))+)"
    # 後面要是人名：2～5 個字，而且不含常用虛詞（「演唱 很好聽」「作曲 不容易」是真的在講話）
    r"[\s:：]+(?![\u4e00-\u9fff·]*[很的了是不要好太也都就嗎吗吧呢啊有在會会能可沒没])[\u4e00-\u9fff·]{2,5}[\s。.]*$")
# v4.0.11 阿拉伯文：沒有人講話的聲音（ESC-50 風聲、雨聲、機器聲…）上，large-v3-turbo 幾乎每次都寫「請訂閱頻道」或「翻譯：某某」
# （影片片尾）。訂閱那句整句相符就丟；「翻譯＋兩個不帶冠詞的詞」也可能是真的在講話，只在沒聽到多少人聲時丟。
AR_SUBSCRIBE_RE = re.compile(r"^(?:اشتركوا في القناة[\s.!،]*)+$")
AR_CREDIT_RE = re.compile(r"^ترجمة(?:\s+(?!ال)[\u0621-\u064A]+){2}[\s.]*$")
AR_CREDIT_MIN_VOICED_S = 1.0
# 客套句要有多少「串流 VAD 判為語音」的秒數才算真的有人說（tools/asr_halluc_bench.py 調出來的）
POLITE_MIN_VOICED_S = 0.20  # AMI 幻覺謝謝 0～0.19 秒；TTS 快速「Bye.」0.22 秒要留著
POLITE_MIN_VOICED_PER_WORD_S = 0.10
# 詞彙表提示會讓 Whisper 冒出的「謝謝」（含句首多加的 "Thank you very much for ..."）
PROMPT_THANKS_RE = re.compile(r"\bthank(?:s| you)\b|ありがとう|謝謝|谢谢", re.IGNORECASE)


def hotword_echo(text: str, glossary_keys) -> bool:
    """v3.14：Whisper 在音樂／非語音段把詞彙表（hotwords）念出來，例「C, ETA, TB, ASAP, ELA, TBD, ASAR, TBT, ASAL, TB」
    （使用者看中文新聞時原文行一直出現）。判斷：≥3 個片段、七成以上是全大寫縮寫或詞彙表詞，且至少 2 個正好是詞彙表詞。
    一般句子（We need the BOM, ETA and TBD ASAP.／PVT 的 ETA 是下週）裡普通字或中文佔多數，不算。"""
    keys = {k.strip().casefold() for k in glossary_keys if k and k.strip()}
    items = [t.strip(".。!?！？\"'「」()（）") for t in re.split(r"[,，、;；\s]+", text.strip())]
    items = [t for t in items if t]
    if len(items) < 3 or not keys:
        return False
    exact = sum(t.casefold() in keys for t in items)
    acr = sum(t.casefold() in keys or re.fullmatch(r"[A-Z0-9]{1,6}", t) is not None for t in items)
    return exact >= 2 and acr >= 0.7 * len(items)


def ensure_nvidia_dll_paths() -> None:
    """確保 Windows 下（含 PyInstaller 打包環境）能正確載入 CUDA DLL。"""
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    from . import cuda_pack

    candidate_dirs: List[Path] = [
        cuda_pack.pack_dir(),  # v4.0：需要時才下載的 NVIDIA 加速包
        BUNDLE_DIR,
        BUNDLE_DIR / "_internal",
        Path(sys.prefix),
    ]
    for nv_base in (
        BUNDLE_DIR / "nvidia",
        BUNDLE_DIR / "_internal" / "nvidia",
        Path(sys.prefix) / "Lib" / "site-packages" / "nvidia",
    ):
        if nv_base.exists():
            for sub in nv_base.iterdir():
                bin_dir = sub / "bin"
                if bin_dir.is_dir():
                    candidate_dirs.append(bin_dir)

    extra_bins: List[str] = []
    for d in candidate_dirs:
        if d.is_dir():
            s = str(d)
            extra_bins.append(s)
            if hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(s)
                except OSError:
                    pass
    if extra_bins:
        os.environ["PATH"] = os.pathsep.join(extra_bins) + os.pathsep + os.environ.get("PATH", "")


class _CudaPackMissing(RuntimeError):
    """v4.0：有 NVIDIA 顯示卡，但加速包（app/cuda_pack.py）還沒下載。"""


_NVCUDA: Optional[ctypes.WinDLL] = None

# 探測失敗後的重試間隔（秒）；混合顯卡 dGPU 從省電狀態喚醒時，首次 cuDevicePrimaryCtxRetain
# 可能觸發 access violation (reading 0x8)，稍待即恢復。
CUDA_PROBE_RETRY_DELAYS_S: tuple[float, ...] = (1.5, 3.0)


def _load_nvcuda() -> ctypes.WinDLL:
    """載入 nvcuda.dll 並設定 argtypes/restype（確保 64 位元指標正確傳遞）。"""
    global _NVCUDA
    if _NVCUDA is None:
        nv = ctypes.WinDLL("nvcuda.dll")
        res = ctypes.c_int
        p_ctx = ctypes.POINTER(ctypes.c_void_p)
        p_size = ctypes.POINTER(ctypes.c_size_t)
        for name, args in (
            ("cuInit", [ctypes.c_uint]),
            ("cuDeviceGet", [ctypes.POINTER(ctypes.c_int), ctypes.c_int]),
            ("cuDevicePrimaryCtxRetain", [p_ctx, ctypes.c_int]),
            ("cuCtxSetCurrent", [ctypes.c_void_p]),
            ("cuMemGetInfo_v2", [p_size, p_size]),
            ("cuDevicePrimaryCtxRelease_v2", [ctypes.c_int]),
        ):
            fn = getattr(nv, name)
            fn.argtypes = args
            fn.restype = res
        _NVCUDA = nv
    return _NVCUDA


CUDA_ERROR_NO_DEVICE = 100


def _need_vram_mb(model_name: str, compute_type: str) -> float:
    low_name = (model_name or "").lower()
    if "large" in low_name:
        return 2800.0 if compute_type == "float16" else 1700.0
    if "medium" in low_name:
        return 1800.0 if compute_type == "float16" else 1100.0
    if "small" in low_name:
        return 900.0 if compute_type == "float16" else 600.0
    if "base" in low_name:
        return 450.0
    return 350.0


def _probe_driver(need_mb: float) -> tuple[str, str]:
    """用 ctypes 直接問 NVIDIA 驅動（存取違規會變成 OSError，接得住）。
    回傳 (狀態, 說明)：ok／no_device（沒有 NVIDIA 顯示卡或驅動）／low_vram／error（暫時性，值得重試）。"""
    try:
        nv = _load_nvcuda()
    except FileNotFoundError:
        return "no_device", "無 CUDA GPU 裝置"
    except OSError as exc:
        if getattr(exc, "winerror", None) == 126 or "could not find module" in str(exc).lower():
            return "no_device", "無 CUDA GPU 裝置"
        return "error", f"CUDA 驅動存取例外 ({exc})"
    try:
        rc = nv.cuInit(0)
        if rc == CUDA_ERROR_NO_DEVICE:
            return "no_device", "無 CUDA GPU 裝置"
        if rc != 0:
            return "error", f"cuInit 失敗 (CUresult={rc})"
        dev = ctypes.c_int(0)
        rc = nv.cuDeviceGet(ctypes.byref(dev), 0)
        if rc != 0:
            return "error", f"cuDeviceGet 失敗 (CUresult={rc})"
        ctx = ctypes.c_void_p()
        rc = nv.cuDevicePrimaryCtxRetain(ctypes.byref(ctx), dev)
        if rc != 0:
            return "error", f"cuDevicePrimaryCtxRetain 失敗 (CUresult={rc})"
        try:
            nv.cuCtxSetCurrent(ctx)
            free_b = ctypes.c_size_t(0)
            tot_b = ctypes.c_size_t(0)
            if nv.cuMemGetInfo_v2(ctypes.byref(free_b), ctypes.byref(tot_b)) == 0:
                free_mb = free_b.value / 1048576.0
                if free_mb < need_mb:
                    return "low_vram", f"可用顯存不足 ({free_mb:.0f} MB < {need_mb:.0f} MB)"
        finally:
            try:
                nv.cuDevicePrimaryCtxRelease_v2(dev)
            except Exception:
                pass
    except OSError as exc:
        # ctypes 將 Win32 SEH (0xC0000005) 轉為 OSError；多為 dGPU 喚醒中之類的暫時性狀態
        return "error", f"CUDA 驅動存取例外 ({exc})"
    except Exception as exc:
        return "error", f"CUDA 初始化偵測失敗 ({exc})"
    return "ok", "CUDA OK"


def cuda_device_count_safe() -> int:
    """顯示卡數量（自我檢查、測試用）。驅動現在不正常時回 -1，不去呼叫 ctranslate2
    （v3.27 #52：驅動異常時 ctranslate2.get_cuda_device_count() 是整個程序直接當掉，接不住）。"""
    state, _reason = _probe_driver(0.0)
    if state == "no_device":
        return 0
    if state == "error":
        return -1
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return -1


def _probe_cuda_once(model_name: str, compute_type: str) -> tuple[bool, str, bool]:
    """單次 CUDA 驅動探測。回傳 (ok, reason, transient)；transient=True 表示值得延遲重試。
    v3.27（#52）順序：先用 ctypes 問驅動，確認正常才呼叫 ctranslate2。3.26 以前先呼叫
    ctranslate2.get_cuda_device_count()，驅動異常時（實測：這台開了很多程式、顯示卡記憶體用掉 10／12 GB 的時候，新程序的 cuInit 存取違規；確切原因沒查到）
    那一行會讓整個程式直接消失，連退回 CPU 的機會都沒有。"""
    state, reason = _probe_driver(_need_vram_mb(model_name, compute_type))
    if state != "ok":
        return False, reason, state == "error"
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() <= 0:
            return False, "無 CUDA GPU 裝置", False
    except Exception as exc:
        return False, f"ctranslate2 查詢失敗 ({exc})", False
    return True, "CUDA OK", False


def probe_cuda_whisper_safe(
    model_name: str = "tiny",
    compute_type: str = "int8_float16",
    deep_probe: bool = False,
    retry_delays_s: Optional[tuple[float, ...]] = None,
    on_retry: Optional[Callable[[str], None]] = None,
) -> tuple[bool, str]:
    """安全偵測 NVIDIA CUDA 裝置與剩餘顯存是否可初始化 Whisper，攔截底層驅動存取違規。

    暫時性失敗（驅動存取違規、cuInit/cuDeviceGet/cuDevicePrimaryCtxRetain 失敗）會依
    retry_delays_s 延遲後於本行程重試；只有本行程探測成功才回傳 True，確保後續
    WhisperModel(device="cuda") 不在已知異常的驅動狀態下執行。
    """
    delays = CUDA_PROBE_RETRY_DELAYS_S if retry_delays_s is None else retry_delays_s
    total = len(delays) + 1
    first_reason = ""
    for attempt in range(1, total + 1):
        ok, reason, transient = _probe_cuda_once(model_name, compute_type)
        if ok:
            if attempt > 1:
                _log.warning("CUDA probe recovered on attempt %d/%d (first failure: %s)", attempt, total, first_reason)
                reason = f"CUDA OK（第 {attempt} 次嘗試成功；首次失敗：{first_reason}）"
            break
        first_reason = first_reason or reason
        if not transient or attempt == total:
            if attempt > 1:
                reason = f"{reason}（已重試 {attempt - 1} 次）"
            _log.warning("CUDA probe failed (attempt %d/%d, transient=%s): %s", attempt, total, transient, reason)
            return False, reason
        delay = delays[attempt - 1]
        msg = f"CUDA 偵測失敗，{delay:g} 秒後重試（{attempt}/{total - 1}）：{reason}"
        _log.warning(msg)
        if on_retry is not None:
            try:
                on_retry(msg)
            except Exception:
                pass
        time.sleep(delay)

    # v4.0：顯示卡是好的，但 CUDA 程式庫要另外下載。一定要在載入模型之前擋下來（少了 cudnn_ops 會整個程式直接消失）
    from . import cuda_pack

    if not cuda_pack.available():
        return False, cuda_pack.why_not()

    if deep_probe:
        try:
            if getattr(sys, "frozen", False):
                cmd = [sys.executable, "--cuda-whisper-probe", model_name, compute_type]
            else:
                root_dir = str(Path(__file__).resolve().parent.parent)
                cmd = [
                    sys.executable,
                    str(Path(root_dir) / "launcher.py"),
                    "--cuda-whisper-probe",
                    model_name,
                    compute_type,
                ]
            flags = 0x08000000 if os.name == "nt" else 0
            proc = subprocess.run(cmd, timeout=25, creationflags=flags)
            if proc.returncode != 0:
                return False, f"CUDA Whisper 子行程測試退出碼 {proc.returncode}"
        except Exception as exc:
            return False, f"CUDA 子行程偵測失敗 ({exc})"

    return True, reason


def _phrase_key(text: str) -> str:
    """'Thank you very much!' → 'thank you very much'；'Thank you. Thank you.' → 'thank you'（重複的整句算一句）。"""
    s = re.sub(r"\s+", " ", text).strip().lower()
    parts = [p.strip(" ,，、") for p in re.split(r"[.!?。！？…]+", s) if p.strip(" ,，、")]
    if parts and all(p == parts[0] for p in parts):
        return parts[0]
    return s.strip(" .!?。！？…,，")


_NUMBER_WORDS = {"zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
                 "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty"}
COUNTING_MIN_NUMBERS = 10  # 少於這麼多個數字不算「數數」
COUNTING_ALWAYS_DROP = 30  # 一段話裡數到 30 個以上（真人測麥克風數兩輪 1…10 約 20 個）（Whisper 在音樂／靜音時的典型幻覺「1, 2, 3, … 44, 44.」）
COUNTING_MAX_PER_S = 3.0  # 真的有人在數：每秒不會超過約 3 個數字


def counting_hallucination(text: str, duration_s: float, voiced_s: float = -1.0) -> bool:
    """v3.19：整句幾乎都是數字（1, 2, 3, …）而且多到不像真人在數 → Whisper 幻覺。

    真人測麥克風會數「1, 2, 3 … 10, test test」，那種保留：數字要占八成以上、至少 10 個，
    而且有 COUNTING_ALWAYS_DROP 個以上，或比語音秒數講得出來的還多（每秒 > COUNTING_MAX_PER_S 個）。
    """
    tokens = re.findall(r"[A-Za-z]+|\d+", text)
    if len(tokens) < COUNTING_MIN_NUMBERS:
        return False
    nums = [t for t in tokens if t.isdigit() or t.lower() in _NUMBER_WORDS]
    if len(nums) < COUNTING_MIN_NUMBERS or len(nums) < 0.8 * len(tokens):
        return False
    if len(nums) >= COUNTING_ALWAYS_DROP:
        return True
    seconds = voiced_s if voiced_s >= 0 else duration_s
    return len(nums) > COUNTING_MAX_PER_S * max(seconds, 0.1)


# 防重複的「連續 3 個符號不能再出現一次」（no_repeat_ngram_size）：Whisper 的詞表裡，泰文一個字常拆成好幾個符號，
# 同一個詞第二次出現就被逼著寫成別的字（ยอดเยี่ยม 第二次變 ยอจเยี้ยม）。這些語言只留 repetition_penalty，不用這一條。
# 只列實測有變好的語言；repetition_penalty 不能一起拿掉：拿掉後會卡在同一段一直寫（數字見 CLAUDE.md）。
NO_REPEAT_NGRAM = 3
LOOSE_NGRAM_LANGS = frozenset({"th", "ar"})
STRICT_NGRAM_MODELS = frozenset({"tiny", "tiny.en", "base", "base.en"})
LOOP_RATIO = 2.0  # 放寬後的結果，文字壓縮比超過這個數字＝卡在重複（泰文正常句最高 1.73，人工做的重複句最低 2.09）


# v4.0.11：這些語言用小模型聽不準（數字見 CLAUDE.md），開始監聽時提醒一次
_SMALL_MODELS = frozenset({"tiny", "base", "small"})
WEAK_ASR = {"ar": _SMALL_MODELS, "th": _SMALL_MODELS}


def running_model(label: str, cfg: AppConfig) -> str:
    """現在真的在跑哪一個語音模型：沒有顯示卡時可能暫用 base，跟設定的不一樣。label＝WhisperASR.backend_label。"""
    m = re.search(r"暫用 ([\w.-]+)|極省記憶體 CPU INT8 \(([\w.-]+)\)|內顯 Vulkan（.*，(base|small)）", label or "")
    return next((g for g in m.groups() if g), "") if m else str(cfg.whisper_model or "")


def weak_asr_language(lang: str, label: str, cfg: AppConfig) -> bool:
    """這種語言用現在的語音模型常常聽錯嗎？雲端辨識不算（用的是大模型）。"""
    if cfg.asr_provider != "local_whisper":
        return False
    return running_model(label, cfg).lower() in WEAK_ASR.get((lang or "").lower(), ())


def needs_loose_ngram(lang: Optional[str], model: str) -> bool:
    """model＝真的在跑的語音模型（running_model）。tiny／base 不放寬：量過沒有比較準，沒有人講話時卻常卡在重複。"""
    return (lang or "").lower() in LOOSE_NGRAM_LANGS and (model or "").lower() not in STRICT_NGRAM_MODELS


# 太短、壓縮比看不出來的：同一個字母連寫 6 次以上（牛叫聲寫成一長串 ว），或同一個詞連續 4 次以上（警笛聲寫成「喔 喔 喔 喔」）
_SHORT_LOOP_RE = re.compile(r"(\w)\1{5,}|(?<!\S)(\S+)(?:\s+\2){3,}(?!\S)")


def looks_looped(text: str) -> bool:
    from .whisper_cpp import compression_ratio, stuck_repeat

    return compression_ratio(text) > LOOP_RATIO or stuck_repeat(text) or _SHORT_LOOP_RE.search(text) is not None


def _loosen_before_decode(info) -> bool:
    """faster-whisper 的 transcribe() 先回傳偵測到的語言，拿第一段時才開始寫字，而且讀的就是 info.transcription_options 這一份。
    回傳有沒有真的放寬（引擎沒有這一份設定就照原本的限制）。"""
    opts = getattr(info, "transcription_options", None)
    if opts is None or not hasattr(opts, "no_repeat_ngram_size"):
        return False
    opts.no_repeat_ngram_size = 0
    return True


def _is_hallucination(text: str, duration_s: float, avg_logprob: float, voiced_s: float = -1.0) -> bool:
    """voiced_s：這段音訊裡串流 VAD 判為語音的秒數（SegmentedEvent.voiced_s）；< 0 = 不知道（interim、舊呼叫端）。"""
    clean = re.sub(r"\s+", " ", text).strip()
    if not clean:
        return True
    if AR_SUBSCRIBE_RE.match(clean):
        return True
    if AR_CREDIT_RE.match(clean) and (duration_s < 2.2 if voiced_s < 0 else voiced_s < AR_CREDIT_MIN_VOICED_S):
        return True
    key = _phrase_key(clean)
    if key in HALLUCINATION_SIGNATURES and duration_s < 2.2:
        return True
    if (CREDIT_NAME_RE.search(clean) or CREDIT_LINE_RE.search(clean) or CREDIT_ROLE_NAME_RE.match(clean)
            or len(set(CREDIT_WORD_RE.findall(clean))) >= 2):
        return True
    if key in HALLUCINATION_POLITE:
        if voiced_s < 0:
            if duration_s < 2.2:
                return True
        else:
            words = max(1, len(key.split()))
            if voiced_s < max(POLITE_MIN_VOICED_S, POLITE_MIN_VOICED_PER_WORD_S * words):
                return True
    if duration_s < 1.2 and avg_logprob < -1.15:
        return True
    if re.fullmatch(r"[\W_]+", clean):
        return True
    if counting_hallucination(clean, duration_s, voiced_s):
        return True
    return False


@dataclass
class CloudSttError(RuntimeError):
    """v3.36.1 雲端語音辨識這一次沒有成功。kind：stt_gate 的種類（額度／金鑰／設定／服務端／連線）；
    status：HTTP 狀態（沒有回應是 0）；retry_after：服務說幾秒後再試（沒說是 None）。"""

    def __init__(self, message: str, kind: str, status: int = 0, retry_after: Optional[float] = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = int(status)
        self.retry_after = retry_after


# 雲端服務回的語言是英文全名（"english"），程式其他地方用代碼
CLOUD_LANG_CODES = {
    "english": "en", "chinese": "zh", "mandarin": "zh", "cantonese": "yue", "japanese": "ja", "korean": "ko", "german": "de",
    "french": "fr", "spanish": "es", "italian": "it", "portuguese": "pt", "russian": "ru", "vietnamese": "vi", "thai": "th",
    "indonesian": "id", "malay": "ms", "dutch": "nl", "turkish": "tr", "polish": "pl", "arabic": "ar", "hindi": "hi",
    "ukrainian": "uk", "swedish": "sv", "tagalog": "tl",
}
CLOUD_KIND_TEXT = {
    stt_gate.KIND_QUOTA: "額度用完", stt_gate.KIND_AUTH: "金鑰被拒絕", stt_gate.KIND_REQUEST: "設定被拒絕",
    stt_gate.KIND_SERVER: "服務異常", stt_gate.KIND_NETWORK: "連不上",
}
CLOUD_CONNECT_TIMEOUT_S = 3.0
CLOUD_INTERIM_TIMEOUT_S = 4.0  # 暫時結果等太久就沒有意義了
CLOUD_FINAL_TIMEOUT_S = 6.0  # 定稿：這麼多秒＋每秒聲音 0.3 秒（上傳），最多 CLOUD_FINAL_TIMEOUT_MAX_S
CLOUD_FINAL_TIMEOUT_MAX_S = 12.0
# 本機辨識已經可以接手時（智慧自動）：雲端等這麼久沒回來就由本機做，使用者不會覺得停住
CLOUD_QUICK_INTERIM_TIMEOUT_S = 2.5
CLOUD_NO_SPEECH_MAX = 0.85  # 跟本機辨識同一個數字（_run_whisper）
CLOUD_QUICK_FINAL_TIMEOUT_S = 4.0
# v3.38（#63）：雲端請求以前什麼提示都沒帶，
# 本機卻有「以下是繁體中文的會議內容。」＋詞彙表（hotwords）。雲端也送一樣的東西（OpenAI 相容 API 的 prompt 欄位），
# 順序跟 faster-whisper 一樣：詞彙表在前、提示句在後（hotwords 接在 <|startofprev|> 後面，initial_prompt 再接上去）。
# False = 3.37 的送法（tools/cloud_video_bench.py 比較新舊用）。
CLOUD_PROMPT = True
CLOUD_PROMPT_MAX_TOKENS = 200  # Groq／OpenAI 的 prompt 上限 224 個 token；估得保守一點，超過就少放幾個詞
# 帶了 prompt 的結果卡在重複／把詞彙表或提示句念出來／冒出字幕組字樣 → 不帶 prompt 再問一次（定稿）或不要（暫時結果）。
# 量測（tools/cloud_video_bench.py，本機模擬、雲端那頭不做溫度重試的最壞情況）：沒有這一條時，App 切出來的短句片段帶 prompt
# 會寫成「請請請…」「請問我, 請問我, …」「中文字幕提供, …」，AISHELL 真人中文錯字率 5% → 19–34%。本機有 repetition_penalty 不會這樣。
CLOUD_LOOP_RATIO = 2.4  # 文字的壓縮比（OpenAI Whisper 自己判斷卡住的同一個數字）
CLOUD_REPEAT_CHUNK = 3  # 同一個片語（標點隔開、至少 2 個字）出現這麼多次 = 卡在重複


def cloud_lang_code(value, default: str) -> str:
    v = str(value or "").strip().lower()
    if not v:
        return default
    return CLOUD_LANG_CODES.get(v, v if len(v) <= 3 else default)


def cloud_segments_filter(text: str, segments) -> tuple[str, float]:
    """v3.36.1 雲端辨識回來的每一段都帶「這段不是人聲的機率」與把握度（OpenAI 相容的 verbose_json）。
    跟本機辨識用同一個標準：不是人聲的機率超過 CLOUD_NO_SPEECH_MAX 的那一段不要（音樂、音效被寫成字）。
    回傳 (文字, 平均把握度)。服務沒有給每一段的資料 → 原文字不動，把握度給 -0.2（跟以前一樣）。"""
    if not isinstance(segments, list) or not segments:
        return text, -0.2
    kept: List[str] = []
    lps: List[float] = []
    dropped = False
    for seg in segments:
        if not isinstance(seg, dict):
            return text, -0.2
        piece = str(seg.get("text") or "")
        if not piece.strip():
            continue
        try:
            nsp = float(seg.get("no_speech_prob") or 0.0)
            lp = float(seg.get("avg_logprob") if seg.get("avg_logprob") is not None else -0.3)
        except (TypeError, ValueError):
            nsp, lp = 0.0, -0.3
        if nsp > CLOUD_NO_SPEECH_MAX:
            dropped = True
            continue
        kept.append(piece)
        lps.append(lp)
    if not kept:
        return ("" if dropped else text), (-1.0 if dropped else -0.2)
    return ("".join(kept).strip() if dropped else text), sum(lps) / len(lps)


def cloud_prompt_trouble(text: str, segments, glossary_keys, tail: Optional[str]) -> str:
    """v3.38：帶 prompt 的雲端結果是不是被 prompt 帶壞了。回原因（loop／echo／thanks／credit），沒問題回空字串。"""
    from .whisper_cpp import compression_ratio, multi_byte_script, prompt_echo, stuck_repeat

    clean = re.sub(r"\s+", " ", text or "").strip()
    if not clean:
        return ""
    ratios = [compression_ratio(clean)]
    # v4.0.11：服務端用 UTF-8 位元組算，泰文等正常的長句也會超過門檻 → 這些文字只看上面自己算的
    for seg in segments if isinstance(segments, list) and not multi_byte_script(clean) else []:
        try:
            ratios.append(float(seg.get("compression_ratio") or 0.0))
        except (AttributeError, TypeError, ValueError):
            pass
    latin_only = re.fullmatch(r"[A-Za-z0-9\s,.!?'\-]+", clean) is not None  # No, no, no, I said no. 是真的會講的
    if max(ratios) > CLOUD_LOOP_RATIO or (stuck_repeat(clean) and not latin_only):
        return "loop"
    chunks = [c for c in re.split(r"[\s,，、。.!?！？;；:：]+", clean.casefold())
              if len(c) >= 3 or (len(c) >= 2 and ord(c[0]) >= 0x2E80)]  # 英文 no, no, no 這種真的會講的不算
    if chunks and max(chunks.count(c) for c in set(chunks)) >= CLOUD_REPEAT_CHUNK:
        return "loop"
    keys = [k for k in glossary_keys if str(k).strip()]
    if keys and hotword_echo(clean, keys) or prompt_echo(clean, tail):
        return "echo"
    items = [t.strip(".。!?！？\"'「」()（）") for t in re.split(r"[,，、;；\s]+", clean)]
    items = [t for t in items if t]
    folded = {str(k).strip().casefold() for k in keys}
    if len(items) >= 2 and all(t.casefold() in folded for t in items):  # 整句只是詞彙表裡的詞排在一起（陳冠廷, 林芷萱）
        return "echo"
    if keys and PROMPT_THANKS_RE.search(clean):
        return "thanks"
    if CREDIT_NAME_RE.search(clean) or CREDIT_LINE_RE.search(clean):
        return "credit"
    return ""


def prompt_tokens(text: str) -> float:
    """v3.38：估 prompt 會用掉幾個 token（保守：中日韓一個字算 2 個，其他一個字元算 0.35 個）。"""
    return sum(2.0 if ord(c) >= 0x2E80 else 0.35 for c in text)


def cloud_words(text: str, words) -> Optional[List[Tuple[str, float, float]]]:
    """v3.37 雲端辨識回來的每個詞的時間（verbose_json 的 words：[{"word", "start", "end"}]）→ 跟本機辨識一樣的
    [(這個詞在文字裡的那一段（含前面的空白與標點）, 開始秒, 結束秒)]，接起來就是回傳的文字本身，導讀才對得到畫面上的字。
    詞跟文字對不上（服務改寫過、順序不同）、時間往回或缺欄位 → None（導讀照速度前進，U18），寧可沒有也不要錯的。"""
    if not text or not isinstance(words, list) or not words:
        return None
    low = text.lower()
    pos, last_end = 0, -1.0
    out: List[Tuple[str, float, float]] = []
    for w in words:
        if not isinstance(w, dict):
            return None
        tok = str(w.get("word") or "").strip()
        try:
            start, end = float(w.get("start")), float(w.get("end"))
        except (TypeError, ValueError):
            return None
        if not tok:
            continue
        if end < start or end < last_end - 0.01:
            return None
        i = low.find(tok.lower(), pos)
        if i < 0 or (i - pos) > max(3, len(tok)) + 3:  # 中間跳過一大段 = 對不上
            return None
        out.append((text[pos:i + len(tok)], start, end))
        pos, last_end = i + len(tok), end
    if not out or len(text[pos:].strip()) > 3:  # 文字後面還有一大段沒有時間 → 不完整
        return None
    if pos < len(text):  # 句尾的標點接在最後一個詞後面：每段接起來就是整段文字
        w0, s0, e0 = out[-1]
        out[-1] = (w0 + text[pos:], s0, e0)
    return out


# v3.67：模型已經在這台電腦上就不連 Hugging Face。之前每次載入都先問一次網站有沒有新版（這台 0.45–0.8 秒，
# 網路慢或連不上時更久），模型其實從來沒變過。沒有完整的檔案才照舊去下載（使用者選了本機辨識）。
LOCAL_FIRST_MODEL = True


def whisper_model_on_disk(name: str) -> bool:
    """這個 Whisper 模型是不是已經完整在這台電腦上（不連網路、不下載）。"""
    if os.path.isdir(name):
        return True
    try:
        from faster_whisper.utils import download_model

        path = download_model(name, local_files_only=True)
    except Exception:  # noqa: BLE001 — 沒有就是沒有
        return False
    if not path:
        return False
    d = Path(path)
    return all((d / f).is_file() for f in ("model.bin", "config.json"))


def cpu_model_to_download(cfg: AppConfig, pack_id: str, has_nvidia: bool) -> str:
    """v4.0.10：停用這個加速包之後語音辨識會改用 CPU，而 CPU 要用的模型還沒下載 → 模型名稱；不用下載 → 空字串。
    （用顯示卡時只下載過大模型，CPU 跟不上大模型、要用 base；內顯用的是另一種格式的檔。）停用前先問使用者（U27）。"""
    from . import cuda_pack, igpu_asr

    dev = cfg.whisper_device
    if cfg.asr_provider != "local_whisper" or (cfg.whisper_compute_type or "") == "ultra_low_mem":
        return ""
    if not (pack_id == cuda_pack.PACK_ID and dev in ("auto", "cuda")
            or pack_id == igpu_asr.PACK_ID and (dev == "igpu" or (dev == "auto" and not has_nvidia))):
        return ""
    name = cfg.whisper_model if cfg.whisper_model in CPU_OK_MODELS else CPU_FALLBACK_MODEL
    return "" if whisper_model_on_disk(name) else name


def local_only_for(name: str, offline: bool) -> bool:
    """WhisperModel(local_files_only=)：雲端模式的備援永遠只用本機（U27）；本機辨識時模型已經完整在電腦上也只用本機。"""
    return bool(offline or (LOCAL_FIRST_MODEL and whisper_model_on_disk(name)))


class TranscriptSegment:
    utterance_id: int
    text: str
    language: str
    is_final: bool
    duration_s: float


class StreamingSileroVAD:
    """串流式 Silero VAD（保留 LSTM h/c 隱藏狀態）。"""

    def __init__(self) -> None:
        from faster_whisper.vad import get_vad_model

        vad_wrapper = get_vad_model()
        self._session = vad_wrapper.session
        self.reset_states()

    def reset_states(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)

    def prob(self, frame_512: np.ndarray) -> float:
        x = frame_512.astype(np.float32, copy=False).reshape(1, FRAME_SAMPLES)
        inp = np.concatenate([self._context, x], axis=1)
        out, self._h, self._c = self._session.run(
            None,
            {"input": inp, "h": self._h, "c": self._c},
        )
        self._context = x[:, -CONTEXT_SAMPLES:]
        return float(np.asarray(out).reshape(-1)[0])


def trim_process_memory() -> None:
    """回收未使用物件並收斂 Windows 工作集記憶體，降低長期執行記憶體佔用。"""
    gc.collect()
    try:
        h = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.psapi.EmptyWorkingSet(h)
    except Exception:
        pass


class WhisperASR:
    """支援本機 faster-whisper (CUDA int8_float16 / float16 / CPU int8) 與雲端 OpenAI 相容 STT。"""

    def __init__(self, cfg: AppConfig, on_status: Callable[[str], None]) -> None:
        self._cfg = cfg
        self._on_status = on_status
        self._lock = threading.Lock()
        self._model = None
        self._gpu_fallback = ""
        self.cuda_pack_missing = False  # v4.0：有 NVIDIA 顯示卡，但加速包還沒下載（或停用中），先用 CPU
        self._cuda_why = ""  # 是哪一種：cuda_pack.MISSING／OFF
        self._loaded_packs: tuple = ()  # v4.0.10：載入模型時哪些加速包是停用的（drop_if_packs_switched 用）
        # v3.29 內顯（Vulkan）辨識：這次為什麼沒用上（種類, 說明）；用上了或沒打算用是 None
        self.igpu_problem: Optional[Tuple[str, str]] = None
        self._igpu_retry = False  # 內顯這次試跑／載入失敗 → 下次按開始再試一次（跟顯示卡一樣，不輪詢）
        self._auto_igpu = False  # 設定是「自動」而且這台沒有 NVIDIA 顯示卡：自動模式也會用內顯加速包
        self._loaded_key: Optional[tuple] = None
        # v3.22.1：原文顏色導讀開著時，暫時結果要 Whisper 每個詞的時間（導讀照實際講到的字前進）
        self.want_words = False
        # v3.26：這次載入語音模型各段花的秒數（import／cuda_probe／model／first_run），啟動分段計時用；沒重新載入時是空的
        self.load_timing: dict = {}
        self._recent_zh: deque = deque(maxlen=3)  # v3.24 最近 3 句定稿是不是中文（判斷「來源設英文、其實在講中文」）
        self.last_words: Optional[List[Tuple[str, float, float]]] = None
        self._run_words: Optional[List[Tuple[str, float, float]]] = None
        self.download_fraction = 0.0  # v4.0.3：語音模型下載到幾成（畫面的進度條用）
        self._backend_label = "準備中"  # 本機模型的說明；雲端模式顯示的文字由 backend_label 組出來
        self._http = httpx.Client(timeout=httpx.Timeout(20.0, connect=5.0))
        # v3.36.1：雲端辨識被拒絕／連不上時由本機辨識接手（#56）
        self._gate = stt_gate.CloudGate()
        self._cloud_words_off: set = set()  # v3.37：(網址, 模型) 拒絕「每個詞的時間」這個參數 → 這次執行不再要
        self._cloud_prompt_off: set = set()  # v3.38：(網址, 模型) 拒絕 prompt 欄位 → 這次執行不再送
        self.cloud_prompt_retries: dict = {}  # v3.38：帶 prompt 的結果被帶壞、不帶再問的次數（原因 → 次數；量測與紀錄用）
        self._fb_lock = threading.Lock()
        self._fb_thread: Optional[threading.Thread] = None
        self._fb_state = ""  # 本機備援："" 還沒試、loading、ready、missing（這台沒有模型）、failed
        self._fb_tried: Optional[tuple] = None  # 哪一組設定試過了（沒有模型／失敗的不重試，下次按開始或改設定再試）
        self.on_route: Optional[Callable[[dict], None]] = None  # 走雲端還是本機的狀況變了（辨識執行緒或載入執行緒呼叫）
        self._route_seen: Optional[tuple] = None
        self.route_counts = {"cloud": 0, "local": 0, "skipped": 0}  # 雲端模式下每一次辨識最後由誰做（測試／診斷用）

    @property
    def backend_label(self) -> str:
        cfg = self._cfg
        if cfg.asr_provider != "local_whisper":
            return self._cloud_label(cfg)
        return self._backend_label

    def update_config(self, cfg: AppConfig) -> None:
        # 不拿 _lock：載入模型時整段握著它，改設定（例如切換翻譯模式）不能因此等好幾秒
        old = self._cfg
        if (old.stt_base_url, old.stt_api_key, old.stt_model) != (cfg.stt_base_url, cfg.stt_api_key, cfg.stt_model):
            self._gate.reset()  # 換了服務或金鑰：之前學到的上限與冷卻都不算
        if self._fb_state in ("missing", "failed") and self._fb_tried != self._model_key(cfg):
            self._fb_state = ""
        self._cfg = cfg

    def needs_model_load(self, cfg: Optional[AppConfig] = None) -> bool:
        target = cfg or self._cfg
        if target.asr_provider != "local_whisper":
            return False
        return not self._local_ready(target)

    def _local_ready(self, cfg: AppConfig) -> bool:
        """本機模型已經照這份設定載好了（不拿鎖：載入中不能卡住辨識執行緒）。"""
        return self._model is not None and self._loaded_key == self._model_key(cfg)

    # ------------------------------------------------------------ v3.36.1 雲端辨識的本機備援
    def _fallback_on(self, cfg: AppConfig) -> bool:
        """本機辨識會不會自動接手：只有翻譯選「智慧自動」時（自動切換只發生在智慧自動；
        自己選定單一模式時照選的來源做），而且使用者沒有把它關掉（鐵則 U1）。"""
        return (cfg.asr_provider != "local_whisper" and cfg.translator_provider == "auto_best"
                and bool(getattr(cfg, "stt_local_fallback", True)))

    @property
    def fallback_state(self) -> str:
        cfg = self._cfg
        if not self._fallback_on(cfg):
            return "off"
        return "ready" if self._local_ready(cfg) else (self._fb_state or "idle")

    def new_session(self) -> None:
        """按開始：上次沒有模型／載入失敗的備援再給一次機會（跟顯示卡重試一樣，不輪詢）。"""
        if self._fb_state in ("missing", "failed"):
            self._fb_state, self._fb_tried = "", None

    def preload_fallback(self) -> bool:
        """雲端模式：在背景把本機模型載好（只用這台已經有的檔案，絕不下載 — 鐵則 U27）。回傳有沒有開始載。"""
        cfg = self._cfg
        if not self._fallback_on(cfg) or self._local_ready(cfg):
            return False
        key = self._model_key(cfg)
        with self._fb_lock:
            if self._fb_thread is not None and self._fb_thread.is_alive():
                return False
            if self._fb_state in ("missing", "failed") and self._fb_tried == key:
                return False
            self._fb_state, self._fb_tried = "loading", key
            self._fb_thread = threading.Thread(target=self._fallback_load, args=(cfg,), name="AsrFallbackLoad", daemon=True)
            self._fb_thread.start()
        return True

    def _fallback_load(self, cfg: AppConfig) -> None:
        state = "failed"
        try:
            if cfg.whisper_device != "igpu" and (cfg.whisper_compute_type or "") != "ultra_low_mem" and not whisper_model_on_disk(cfg.whisper_model):
                state = "missing"
                _log.info("Cloud STT fallback: local model %s is not on this PC (never downloaded automatically)", cfg.whisper_model)
                return
            model = self._ensure_model(status_cb=lambda _msg: None)
            try:
                list(model.transcribe(np.zeros(8000, dtype=np.float32), beam_size=1, vad_filter=False)[0])
            except Exception:  # noqa: BLE001 — 暖機失敗不影響
                pass
            state = "ready"
            _log.info("Cloud STT fallback ready: %s", self._backend_label)
        except Exception as exc:  # noqa: BLE001 — 備援載不起來：雲端照舊，定稿失敗時用最後一次暫時結果收尾
            text = str(exc)
            state = "missing" if ("local_files_only" in text or "cached" in text.lower() or "snapshot" in text.lower()) else "failed"
            _log.warning("Cloud STT fallback could not load (%s): %s", state, text[:300])
        finally:
            self._fb_state = state
            self._route_note()

    def _cloud_label(self, cfg: AppConfig) -> str:
        kind, limited = self._gate.state()
        local = self._fallback_on(cfg) and self._local_ready(cfg)
        if kind:
            why = CLOUD_KIND_TEXT.get(kind, "不能用")
            return f"雲端 STT API（{why}，先用本機辨識）" if local else f"雲端 STT API（{why}）"
        if limited:
            return "雲端 STT API＋本機辨識（雲端次數有限）" if local else "雲端 STT API（次數有限）"
        return "雲端 STT API"

    def route_info(self) -> dict:
        kind, limited = self._gate.state()
        return {"kind": kind, "limited": limited, "fallback": self.fallback_state, "cool_s": self._gate.cool_left(),
                "budget": self._gate.budget}

    def _route_note(self) -> None:
        """走雲端還是本機的狀況有變才通知一次（事件帶動；畫面更新由管線做）。"""
        cfg = self._cfg
        if cfg.asr_provider == "local_whisper":
            return
        info = self.route_info()
        seen = (info["kind"], info["limited"], info["fallback"])
        if seen == self._route_seen:
            return
        prev, self._route_seen = self._route_seen, seen
        cb = self.on_route
        if cb is not None:
            try:
                cb(dict(info, prev=prev))
            except Exception:  # noqa: BLE001 — 通知失敗不能影響辨識
                _log.debug("on_route callback failed", exc_info=True)

    def _route_cloud(self, audio_16k: np.ndarray, cfg: AppConfig, is_final: bool, voiced_s: float) -> Optional[tuple[str, str]]:
        """雲端模式這一次怎麼辨識。回傳結果；None = 交給本機模型（已經載好）。
        雲端不能用、本機也接不了：定稿丟 CloudSttError（管線用最後一次暫時結果收尾），暫時結果回空字串。"""
        ccfg = cfg
        may_fall = self._fallback_on(cfg)
        local_ok = may_fall and self._local_ready(cfg)
        if self._gate.allow(is_final, local_ok):
            self._gate.note_sent(is_final)
            try:
                out = self._transcribe_cloud(audio_16k, ccfg, voiced_s, is_final, quick=local_ok)
            except CloudSttError as exc:
                cool = self._gate.on_fail(exc.kind, exc.retry_after)
                _log.warning("Cloud STT failed (%s, HTTP %s): local for %.0fs, fallback=%s", exc.kind, exc.status or "-", cool,
                             self.fallback_state)
                if may_fall:
                    self.preload_fallback()
                self._route_note()
                if may_fall and self._local_ready(cfg):
                    self.route_counts["local"] += 1
                    return None
                raise
            self._gate.on_ok()
            self.route_counts["cloud"] += 1
            self._route_note()
            return out
        self._route_note()
        if local_ok:
            self.route_counts["local"] += 1
            return None
        if may_fall:
            self.preload_fallback()
        self.route_counts["skipped"] += 1
        if is_final:
            kind = self._gate.kind or stt_gate.KIND_QUOTA
            raise CloudSttError(f"雲端語音辨識暫時不能用（{CLOUD_KIND_TEXT.get(kind, '不能用')}），本機辨識也還不能接手", kind)
        return "", ccfg.source_language

    def _model_key(self, cfg: AppConfig) -> tuple:
        """載入的模型是照哪些設定選的。會用內顯的時候多帶「加速包裝了／刪了幾次」與指定的顯示卡：
        使用者下載完加速包，下一次辨識就會重新選引擎（事件帶動，不掃資料夾）。"""
        key: tuple = (cfg.whisper_model, cfg.whisper_device, cfg.whisper_compute_type)
        if cfg.whisper_device == "igpu" or (cfg.whisper_device == "auto" and self._auto_igpu):
            from . import igpu_asr

            key += (igpu_asr.generation(), str(getattr(cfg, "igpu_device", "") or ""))
        return key

    def warmup(self, status_cb: Optional[Callable[[str], None]] = None) -> str:
        if self._cfg.asr_provider == "local_whisper":
            self.load_timing = {}
            fb = self._fb_thread
            if fb is not None and fb.is_alive():
                fb.join()  # 備援正在載同一個模型：等它，不要丟掉重載
            model = self._ensure_model(status_cb=status_cb)
            t_run = time.perf_counter()
            try:
                list(model.transcribe(np.zeros(8000, dtype=np.float32), beam_size=1, vad_filter=False)[0])
            except Exception:
                pass
            if self.load_timing:  # 這次真的有載入模型才記（已經載好的直接回來，不算）
                self.load_timing["first_run"] = time.perf_counter() - t_run
                _log.info("ASR load timing (%s): %s", self._backend_label,
                          ", ".join(f"{k} {v:.1f}s" for k, v in self.load_timing.items()))
            trim_process_memory()
        return self.backend_label

    def close(self) -> None:
        self._model = None
        self._http.close()
        gc.collect()

    @property
    def gpu_fallback(self) -> str:
        """v3.16：設定是自動（顯示卡優先）卻因顯示卡不能用而改用 CPU 時的原因；正常時是空字串。"""
        return self._gpu_fallback

    def _packs_off(self, cfg: AppConfig) -> tuple:
        """會影響這組設定選哪個引擎的加速包，現在哪些是停用的。"""
        from . import cuda_pack, igpu_asr, pack_switch

        dev = cfg.whisper_device
        ids = [cuda_pack.PACK_ID] if dev in ("auto", "cuda") else []
        igpu_off = [p for p in (igpu_asr.PACK_ID, igpu_asr.SMALL_PACK_ID) if dev in ("auto", "igpu") and pack_switch.is_off(p)]
        if igpu_off and dev == "auto" and cuda_device_count_safe() != 0:
            igpu_off = []  # 自動：有 NVIDIA 的電腦不走內顯，切內顯包不用重新載入
        return tuple(p for p in ids if pack_switch.is_off(p)) + tuple(igpu_off)

    def drop_if_packs_switched(self) -> bool:
        """v4.0.10：上次載入模型之後，使用者停用或啟用了加速包 → 丟掉模型，下次 warmup 照現在的狀態重新選引擎。
        只在按「開始翻譯」時呼叫：正在翻譯時不重載模型（會停頓幾秒，鐵則 U32）。"""
        with self._lock:
            if self._model is None or self._packs_off(self._cfg) == self._loaded_packs:
                return False
            self._model = None
            self._loaded_key = None
            self._gpu_fallback = ""
            self._igpu_retry = False
        gc.collect()
        return True

    def retry_gpu(self) -> bool:
        """v3.16：上次因顯示卡不能用改跑 CPU → 丟掉 CPU 模型，下次 warmup 重新試顯示卡（按開始時呼叫，不輪詢）。"""
        with self._lock:
            from . import cuda_pack

            got_pack = self.cuda_pack_missing and cuda_pack.available()  # v4.0：加速包剛下載好
            if not (self.gpu_fallback or self._igpu_retry or got_pack) or self._model is None:
                return False
            self._model = None
            self._loaded_key = None
            self._gpu_fallback = ""
            self._igpu_retry = False
        gc.collect()
        return True

    def _ensure_model(self, status_cb: Optional[Callable[[str], None]] = None):
        cfg = self._cfg
        key = self._model_key(cfg)
        notify = status_cb or self._on_status
        # v3.36.1：雲端模式載的是備援，使用者沒有選本機辨識 → 只用這台已經有的檔案，絕不下載（鐵則 U27）
        offline = cfg.asr_provider != "local_whisper"
        with self._lock:
            if self._model is not None and self._loaded_key == key:
                return self._model
            packs_off = self._packs_off(cfg)  # 載入前先記：載到一半才被停用的，下次按開始會重選
            self._gpu_fallback = ""
            self.cuda_pack_missing = False
            self.igpu_problem = None
            self._igpu_retry = False

            if self._model is not None:
                self._model = None
                self._loaded_key = None
                gc.collect()

            tm = self.load_timing = {}
            t_last = time.perf_counter()

            def tick(name: str) -> None:
                nonlocal t_last
                now = time.perf_counter()
                tm[name] = tm.get(name, 0.0) + (now - t_last)
                t_last = now

            ensure_nvidia_dll_paths()
            from faster_whisper import WhisperModel

            from . import cuda_pack

            tick("import")
            pref_ctype = cfg.whisper_compute_type or "int8_float16"
            self.download_fraction = 0.0

            def fetch(name: str) -> None:
                """v4.0.3（#112）：還沒下載過的模型先抓好，畫面上看得到大小和進度；失敗丟 ModelDownloadError。"""
                if not offline and not whisper_model_on_disk(name):
                    whisper_download.fetch(name, notify, lambda f: setattr(self, "download_fraction", f))
                    tick("download")
                self.download_fraction = 1.0

            if pref_ctype == "ultra_low_mem":
                eff_model = "tiny" if cfg.whisper_model == "tiny" else "base"
                fetch(eff_model)
                notify(f"正在載入極省記憶體模型 {eff_model} (CPU INT8) …")
                model = WhisperModel(
                    eff_model, device="cpu", compute_type="int8", cpu_threads=perf.thread_plan(cfg).whisper_cpu,
                    local_files_only=local_only_for(eff_model, offline),
                )
                self._model = model
                self._loaded_key = key
                self._loaded_packs = packs_off
                self._backend_label = f"極省記憶體 CPU INT8 ({eff_model})"
                tick("model")
                trim_process_memory()
                notify(f"極省記憶體模式已就緒 ({eff_model} CPU INT8)")
                return model

            notify(f"正在載入語音模型 {cfg.whisper_model}…")
            device_pref = cfg.whisper_device
            cpu_model = cfg.whisper_model
            if device_pref in ("auto", "cuda"):
                try:
                    cuda_ok, cuda_reason = probe_cuda_whisper_safe(
                        cfg.whisper_model, pref_ctype, on_retry=notify
                    )
                    tick("cuda_probe")
                    if cuda_reason in (cuda_pack.MISSING, cuda_pack.OFF):
                        raise _CudaPackMissing(cuda_reason)
                    if not cuda_ok:
                        raise RuntimeError(cuda_reason)
                    if cuda_reason != "CUDA OK":
                        notify(cuda_reason)
                    fetch(cfg.whisper_model)
                    ctypes_to_try = [pref_ctype] if pref_ctype == "float16" else [pref_ctype, "float16"]
                    last_exc: Optional[Exception] = None
                    for ctype in ctypes_to_try:
                        try:
                            model = WhisperModel(
                                cfg.whisper_model,
                                device="cuda",
                                compute_type=ctype,
                                cpu_threads=perf.thread_plan(cfg).whisper_gpu_host,
                                local_files_only=local_only_for(cfg.whisper_model, offline),
                            )
                            self._model = model
                            self._loaded_key = key
                            self._loaded_packs = packs_off
                            self._backend_label = f"CUDA {ctype} (GPU)"
                            tick("model")
                            trim_process_memory()
                            notify(f"語音模型 {cfg.whisper_model} 已就緒 ({self._backend_label})")
                            return model
                        except Exception as exc:
                            last_exc = exc
                    if last_exc is not None:
                        raise last_exc
                except _CudaPackMissing:
                    # v4.0：不是顯示卡有問題，是加速包還沒下載。先用 CPU，提示列會問要不要下載（U27）；裝好後按開始就改用顯示卡
                    self.cuda_pack_missing = True
                    if cfg.whisper_model not in CPU_OK_MODELS:
                        cpu_model = CPU_FALLBACK_MODEL
                    self._cuda_why = cuda_reason
                    _log.info("CUDA pack %s, using CPU %s", "disabled" if cuda_reason == cuda_pack.OFF else "not installed", cpu_model)
                    notify("NVIDIA 顯示卡加速包停用中，用 CPU 辨識…" if cuda_reason == cuda_pack.OFF
                           else "NVIDIA 顯示卡加速包還沒下載，先用 CPU 辨識…")
                except whisper_download.ModelDownloadError:
                    raise  # 不是顯示卡的問題：說清楚是下載失敗，不要默默換成 CPU 模型
                except Exception as exc:
                    if device_pref == "cuda":
                        raise RuntimeError(f"CUDA 載入 Whisper 失敗：{exc}") from exc
                    # v3.16：顯示卡記憶體被占滿時，large-v3-turbo 默默在 CPU 上跑了整場。
                    # 實測（tools/cpu_latency_bench.py fallback-*，16 緒）：large 每段 16 秒、只收到 31～42% 的話；
                    # small 4.5～6.6 秒；base 2.6 秒、全部收到 → 退回 CPU 時大模型暫用 base，下次按開始再試顯示卡。
                    self._gpu_fallback = str(exc)[:300] or type(exc).__name__
                    if cfg.whisper_model not in CPU_OK_MODELS:
                        cpu_model = CPU_FALLBACK_MODEL
                    _log.warning("Whisper CUDA unavailable, using CPU %s instead of %s: %s", cpu_model, cfg.whisper_model, self._gpu_fallback)
                    notify("顯示卡暫時不能用，改用 CPU 辨識…")

            # v3.29 內顯（Vulkan）辨識：設定選「內顯」，或選「自動」而這台沒有 NVIDIA 顯示卡。
            # 有 NVIDIA 卻暫時不能用（記憶體被占滿）的電腦照舊退回 CPU、下次按開始再試顯示卡，不改走內顯。
            use_igpu = device_pref == "igpu"
            if device_pref == "auto" and self._gpu_fallback:
                self._auto_igpu = cuda_device_count_safe() == 0
                use_igpu = self._auto_igpu
                key = self._model_key(cfg)
            if use_igpu:
                model = self._try_igpu(cfg, notify)
                tick("igpu")
                if model is not None:
                    self._model = model
                    self._loaded_key = key
                    self._loaded_packs = packs_off
                    self._gpu_fallback = ""  # 內顯接手了：不是「顯示卡不能用、先用 CPU」
                    trim_process_memory()
                    notify(f"語音模型已就緒（{self._backend_label}）")
                    return model
                if device_pref == "igpu" and cfg.whisper_model not in CPU_OK_MODELS:
                    cpu_model = CPU_FALLBACK_MODEL  # 大模型在 CPU 上跟不上（v3.16 實測），跟顯示卡不能用時一樣暫用 base

            cpu_thr = perf.thread_plan(cfg).whisper_cpu
            _log.info("Whisper CPU threads: %d (%s)", cpu_thr, perf.thread_plan(cfg).describe())
            fetch(cpu_model)
            model = WhisperModel(cpu_model, device="cpu", compute_type="int8", cpu_threads=cpu_thr,
                                 local_files_only=local_only_for(cpu_model, offline))
            self._model = model
            self._loaded_key = key
            self._loaded_packs = packs_off
            self._backend_label = "CPU int8" if cpu_model == cfg.whisper_model else f"CPU int8（顯示卡不能用，暫用 {cpu_model}）"
            if self.cuda_pack_missing:
                self._backend_label = (f"CPU int8（{self._cuda_why}）" if cpu_model == cfg.whisper_model
                                       else f"CPU int8（{self._cuda_why}，暫用 {cpu_model}）")
            if self.igpu_problem and (device_pref == "igpu" or self.igpu_problem[0] not in ("missing", "off")):
                why = {"missing": "內顯加速包還沒下載", "off": "內顯加速包停用中", "crashed": "內顯已停用", "no_device": "找不到可用的內顯"}.get(
                    self.igpu_problem[0], "內顯這次不能用")
                self._backend_label = f"CPU int8（{why}）" if cpu_model == cfg.whisper_model else f"CPU int8（{why}，暫用 {cpu_model}）"
            tick("model")
            trim_process_memory()
            notify(f"語音模型 {cpu_model} 已就緒 (CPU int8)")
            return model

    def _try_igpu(self, cfg: AppConfig, notify: Callable[[str], None]):
        """v3.29：用內顯加速包（app/igpu_asr.py）載入模型。成功回模型並設好說明文字；不能用回 None
        （呼叫端照舊載 CPU 模型），原因留在 igpu_problem。任何失敗都不可以讓辨識停擺。"""
        try:
            from . import igpu_asr

            model, label = igpu_asr.load_model(cfg.whisper_model, perf.thread_plan(cfg).whisper_gpu_host,
                                               str(getattr(cfg, "igpu_device", "") or ""), notify)
        except Exception as exc:  # noqa: BLE001 — IgpuUnavailable 與任何沒料到的錯都退回 CPU
            kind = str(getattr(exc, "kind", "failed"))
            self.igpu_problem = (kind, str(exc)[:240])
            self._igpu_retry = kind == "failed"
            if kind in ("missing", "off") and cfg.whisper_device != "igpu":
                return None  # 自動模式、沒裝加速包（或使用者停用了）：跟以前一樣跑 CPU，不用特別說
            _log.warning("iGPU ASR unavailable (%s): %s", kind, exc)
            notify("內顯辨識這次不能用，改用 CPU 辨識…")  # 詳細原因在紀錄檔與引擎說明裡（狀態列的字要翻得成英文）
            return None
        self._backend_label = label
        return model

    @staticmethod
    def _prefers_traditional(cfg: AppConfig) -> bool:
        if cfg.target_language in ("zh-TW", "zh-CN"):
            return cfg.target_language == "zh-TW"
        return getattr(cfg, "last_zh_target", "zh-TW") != "zh-CN"

    def _build_initial_prompt(self, cfg: AppConfig) -> Optional[str]:
        # Whisper 對中文語音預設輸出簡體；來源為中文且使用者偏好繁體時，以繁體提示句引導輸出繁體。
        # v3.49.1（#73）：來源「自動偵測」不再帶：中文提示句讓 large-v3-turbo 把英文句寫成中文
        # （AMI 1500 句 29.7%；拿掉後前 300 句 76 → 0）。自動偵測聽到的中文改由
        # pipeline._normalize_chinese 照使用者慣用的字體轉換（目標繁中／英文…都是繁體）。
        if cfg.source_language == "zh" and self._prefers_traditional(cfg):
            return TRADITIONAL_ZH_PROMPT
        return None

    def cloud_prompt(self, cfg: AppConfig, glossary: bool = True) -> Optional[str]:
        """v3.38（#63）：雲端請求的 prompt＝本機送給 Whisper 的同一組東西：詞彙表（跟 hotwords 同一份、同樣最多 24 個）在前，
        繁體提示句在後（離聲音最近，決定寫繁體）。放不下時從詞彙表後面少放幾個，提示句一定留著。沒東西可送 → None。"""
        if not CLOUD_PROMPT:
            return None
        tail = self._build_initial_prompt(cfg) or ""
        terms = [k.strip() for k in cfg.glossary.keys() if k.strip()][:24] if glossary else []
        while terms and prompt_tokens(", ".join(terms) + " " + tail) > CLOUD_PROMPT_MAX_TOKENS:
            terms.pop()
        out = " ".join(x for x in (", ".join(terms), tail) if x).strip()
        return out or None

    @staticmethod
    def _glossary_hotwords(cfg: AppConfig) -> Optional[str]:
        """詞彙表 → faster-whisper hotwords（v3.11 以前是 initial_prompt「Meeting vocabulary and acronyms: ….」）。
        AMI 實測（tools/asr_halluc_bench.py --prompt-variants）：舊提示句讓沒人說的「Thank you very much」等多冒 14 次／629 句，
        hotwords 7 次、專有名詞辨識率幾乎一樣（53 vs 54／64；不給 41／64）；剩下的由 transcribe() 的二次確認處理。"""
        terms = [k.strip() for k in cfg.glossary.keys() if k.strip()]
        return ", ".join(terms[:24]) or None

    def _run_whisper(self, model, audio_16k: np.ndarray, cfg: AppConfig, is_final: bool, hotwords: Optional[str],
                     words: bool = False):
        lang_arg = None if cfg.source_language == "auto" else cfg.source_language
        self._run_words = [] if words else None
        name = running_model(getattr(self, "_backend_label", ""), cfg)
        loose = needs_loose_ngram(lang_arg, name)

        def decode(ngram: int):
            segments, info = model.transcribe(
                audio_16k,
                language=lang_arg,
                beam_size=(2 if cfg.whisper_compute_type == "ultra_low_mem" else 3) if is_final else 1,
                best_of=1,
                temperature=0.0,
                repetition_penalty=1.15,
                no_repeat_ngram_size=ngram,
                compression_ratio_threshold=2.2,
                initial_prompt=self._build_initial_prompt(cfg),
                hotwords=hotwords,
                condition_on_previous_text=False,
                vad_filter=False,
                no_speech_threshold=0.65,
                word_timestamps=bool(words),
            )
            return segments, info

        def collect(segments):
            texts: List[str] = []
            logprobs: List[float] = []
            timed: List[tuple] = []
            for seg in segments:
                if getattr(seg, "no_speech_prob", 0.0) > 0.85:
                    continue
                t = seg.text.strip()
                if t:
                    texts.append(t)
                    logprobs.append(float(getattr(seg, "avg_logprob", -0.3)))
                    for w in (getattr(seg, "words", None) or []) if words else []:
                        timed.append((str(w.word), float(w.start), float(w.end)))
            return texts, logprobs, timed

        segments, info = decode(0 if loose else NO_REPEAT_NGRAM)
        if lang_arg is None and needs_loose_ngram(getattr(info, "language", None), name):
            loose = _loosen_before_decode(info)  # 自動偵測：聽出是泰文才放寬（還沒開始寫字，不用重算一次）
        texts, logprobs, timed = collect(segments)
        if loose and looks_looped(" ".join(texts)):
            # 放寬後卡在同一段一直寫 → 這一句照原本的限制再寫一次（U34：不能因為放寬多出亂出字）
            texts, logprobs, timed = collect(decode(NO_REPEAT_NGRAM)[0])
        if self._run_words is not None:
            self._run_words.extend(timed)
        merged = " ".join(texts).strip()
        # 過濾 Whisper 偶發口吃重複詞（如 "the, the, the, the..."、"Okay. Okay. Okay. Okay."）
        merged = re.sub(r"\b([A-Za-z0-9']+)(?:[\s,.!?;]+\1){3,}\b", r"\1", merged, flags=re.IGNORECASE).strip()
        avg_lp = sum(logprobs) / len(logprobs) if logprobs else -1.0
        return merged, avg_lp, info

    def transcribe(self, audio_16k: np.ndarray, is_final: bool, language: Optional[str] = None,
                   voiced_s: float = -1.0, breath_s: float = 0.0, silero_s: float = -1.0, record: bool = True) -> tuple[str, str]:
        """language：覆寫本次辨識語言（雙向對話的麥克風路用「我的語言」）；None = 依設定的來源語言。
        voiced_s：串流 VAD 在這段裡聽到人聲的秒數（SegmentedEvent.voiced_s），給幻覺過濾用；< 0 = 不知道。
        breath_s／silero_s：v3.26「加強氣音辨識」（SegmentedEvent 同名欄位）；整段幾乎都是靠補判切出來的
        （breath_rescued）→ Whisper 把握度不夠就不要，幻覺過濾只算 Silero 真的聽到的人聲。"""
        rescued = breath_rescued(is_final, breath_s, silero_s)
        self.last_words = None
        cfg = self._cfg
        if language and language != cfg.source_language:
            cfg = dataclasses.replace(cfg, source_language=language)
        duration_s = len(audio_16k) / SAMPLE_RATE
        if duration_s < 0.25:
            return "", cfg.source_language

        if cfg.asr_provider != "local_whisper":
            routed = self._route_cloud(audio_16k, cfg, is_final, voiced_s)
            if routed is not None:
                return routed

        model = self._ensure_model()
        hot = self._glossary_hotwords(cfg)
        want = bool(self.want_words) and not is_final
        self.last_words = None
        merged, avg_lp, info = self._run_whisper(model, audio_16k, cfg, is_final, hot, want)
        words = self._run_words
        if rescued and (not merged or avg_lp < BREATH_MIN_LOGPROB):
            return "", getattr(info, "language", None) or cfg.source_language  # 不再重聽（省電）
        if hot and PROMPT_THANKS_RE.search(merged):
            # 詞彙表提示會誘發「謝謝」：不帶詞彙表再聽一次，那次沒有謝謝就以那次為準（真的有人說謝謝時兩次都會有）
            alt, alt_lp, _alt_info = self._run_whisper(model, audio_16k, cfg, is_final, None, want)
            if not PROMPT_THANKS_RE.search(alt):
                merged, avg_lp, words = alt, alt_lp, self._run_words
        if hot and hotword_echo(merged, cfg.glossary.keys()):
            # 詞彙表被念出來（音樂、非語音段）：不帶詞彙表再聽一次；那次還是縮寫串就整段當成沒有人講話
            alt, alt_lp, _alt_info = self._run_whisper(model, audio_16k, cfg, is_final, None, want)
            merged, avg_lp, words = ("", alt_lp, None) if hotword_echo(alt, cfg.glossary.keys()) else (alt, alt_lp, self._run_words)
        detected_lang = getattr(info, "language", None) or cfg.source_language
        src_low = (cfg.source_language or "auto").lower()
        probs = dict(getattr(info, "all_language_probs", None) or ())
        if (is_final and not language and src_low not in ("auto", "zh", "ja", "ko") and merged and _han_count(merged) == 0
                and sum(self._recent_zh) >= 2):
            # 來源設成英文等、最近幾句卻都是中文：這句只有英文 → 先問 Whisper 這段聽起來是什麼語言（多一次編碼，
            # 只在最近是中文時才做；純英文會議不會多花）。實測來源 EN 念中文，8 句有 1 句被「翻」成英文。
            try:
                probs = dict(model.detect_language(audio_16k)[2])
            except Exception as exc:  # noqa: BLE001 — 偵測失敗就照原結果
                _log.debug("detect_language failed: %s", exc)
        heard_zh = (src_low not in ("zh", "ja", "ko") and _han_count(merged) == 0 and str(detected_lang).lower() != "zh"
                    and float(probs.get("zh", 0.0)) >= ZH_RECHECK_PROB)  # 判成英文但聽起來是中文
        if (mixed_language_flip(merged) or heard_zh) and src_low not in ("zh", "ja", "ko"):
            # v3.24：同一段裡有一整句英文又有中文 → 多半是中文被聽成英文（Whisper 偵測成英文或來源設英文時，
            # 會把中文「翻」成語意跑掉的英文；看中文影片冒出 "CCU is the best for you..."）。
            # 用中文再聽一次：那次是乾淨的中文就用它（標成 zh，設定不動，鐵則 U3）；真的講了一整句英文時，
            # 中文模式通常還是寫出英文，就保留原結果。
            zcfg = dataclasses.replace(cfg, source_language="zh")
            alt, alt_lp, _alt_info = self._run_whisper(model, audio_16k, zcfg, is_final, hot, want)
            if alt.strip() and not has_english_clause(alt) and _han_count(alt) >= 4:
                merged, avg_lp, words, detected_lang = alt, alt_lp, self._run_words, "zh"

        if rescued and avg_lp < BREATH_MIN_LOGPROB:
            return "", detected_lang
        if _is_hallucination(merged, duration_s, avg_lp, silero_s if rescued else voiced_s):
            return "", detected_lang

        if is_final and merged and not language and record:
            self._recent_zh.append(_han_count(merged) >= 2)
        self.last_words = (words or None) if (want and merged) else None  # 引擎沒給每個詞的時間 → None（導讀照速度前進，U18）
        return merged, detected_lang

    def record_final(self, text: str, language: Optional[str] = None) -> None:
        """v3.37：預先辨識的結果被定稿採用時，補記「最近幾句是不是中文」（預先辨識時不記：那句可能還沒講完）。"""
        if text and not language:
            self._recent_zh.append(_han_count(text) >= 2)

    def _transcribe_cloud(self, audio_16k: np.ndarray, cfg: AppConfig, voiced_s: float = -1.0,
                          is_final: bool = True, quick: bool = False, no_prompt: bool = False) -> tuple[str, str]:
        """quick：本機辨識已經可以接手 → 等雲端的時間縮短（雲端卡住時，使用者少等幾秒就由本機接手）。
        no_prompt：v3.38 帶 prompt 的結果被帶壞（cloud_prompt_trouble）時，不帶 prompt 再問一次。"""
        if not cfg.stt_api_key.strip():
            raise CloudSttError("雲端 STT 模式需要填入 API Key。", stt_gate.KIND_AUTH)

        pcm16 = np.clip(audio_16k * 32767.0, -32768, 32767).astype(np.int16)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm16.tobytes())
        buf.seek(0)

        base = cfg.stt_base_url.rstrip("/")
        headers = {"Authorization": f"Bearer {cfg.stt_api_key.strip()}"}
        data = {"model": cfg.stt_model, "response_format": "verbose_json"}
        if cfg.source_language != "auto":
            data["language"] = cfg.source_language
        # v3.37 導讀開著的暫時結果：跟服務要每個詞的時間（Groq／OpenAI 相容：verbose_json + timestamp_granularities[]），
        # 導讀就能跟著講者一個詞一個詞走（U19）；以前雲端沒有詞時間，導讀只能照速度推，中位數落後 2.2 秒（本機有詞時間 0.6–0.9 秒）。
        words_key = (base, cfg.stt_model)
        ask_words = bool(self.want_words) and not is_final and words_key not in self._cloud_words_off
        self.last_words = None
        optional = []  # 服務不認得（HTTP 400／422）時可以拿掉再送一次的欄位，照順序一次拿掉一個
        if ask_words:
            data["timestamp_granularities[]"] = ["word", "segment"]
            optional.append("timestamp_granularities[]")
        prompt = self.cloud_prompt(cfg) if words_key not in self._cloud_prompt_off and not no_prompt else None
        if prompt:
            data["prompt"] = prompt
            optional.append("prompt")

        dur = len(audio_16k) / SAMPLE_RATE
        read_s = min(CLOUD_FINAL_TIMEOUT_MAX_S, CLOUD_FINAL_TIMEOUT_S + 0.3 * dur) if is_final else CLOUD_INTERIM_TIMEOUT_S
        if quick:
            read_s = min(read_s, CLOUD_QUICK_FINAL_TIMEOUT_S + 0.2 * dur if is_final else CLOUD_QUICK_INTERIM_TIMEOUT_S)
        try:
            resp = self._http.post(
                f"{base}/audio/transcriptions",
                headers=headers,
                data=data,
                files={"file": ("speech.wav", buf.getvalue(), "audio/wav")},
                timeout=httpx.Timeout(read_s, connect=CLOUD_CONNECT_TIMEOUT_S),
            )
        except httpx.TimeoutException as exc:
            raise CloudSttError(f"雲端 STT 逾時（{read_s:g} 秒沒有回應）", stt_gate.KIND_NETWORK) from exc
        except httpx.HTTPError as exc:
            raise CloudSttError(f"雲端 STT 連不上（{type(exc).__name__}）", stt_gate.KIND_NETWORK) from exc
        while optional and resp.status_code in (400, 422):
            # 這個服務不認得這個參數：記住、這次不帶再送一次（不能讓它變成「設定被拒絕」冷卻 10 分鐘）
            field = optional.pop(0)
            if field == "prompt":
                self._cloud_prompt_off.add(words_key)
                _log.warning("Cloud STT rejected the prompt field (HTTP %s); not sending it again this run", resp.status_code)
            else:
                ask_words = False
                self._cloud_words_off.add(words_key)
                _log.warning("Cloud STT rejected word timestamps (HTTP %s); not asking again this run", resp.status_code)
            data.pop(field, None)
            try:
                resp = self._http.post(f"{base}/audio/transcriptions", headers=headers, data=data,
                                       files={"file": ("speech.wav", buf.getvalue(), "audio/wav")},
                                       timeout=httpx.Timeout(read_s, connect=CLOUD_CONNECT_TIMEOUT_S))
            except httpx.TimeoutException as exc:
                raise CloudSttError(f"雲端 STT 逾時（{read_s:g} 秒沒有回應）", stt_gate.KIND_NETWORK) from exc
            except httpx.HTTPError as exc:
                raise CloudSttError(f"雲端 STT 連不上（{type(exc).__name__}）", stt_gate.KIND_NETWORK) from exc
        if resp.status_code >= 400:
            raise CloudSttError(f"雲端 STT 錯誤 ({resp.status_code})：{resp.text[:200]}", stt_gate.kind_of_status(resp.status_code),
                                resp.status_code, stt_gate.parse_retry_after(resp.headers.get("retry-after")))
        try:
            payload = resp.json()
            text = (payload.get("text") or "").strip()
        except Exception as exc:  # noqa: BLE001 — 回來的不是預期的格式
            raise CloudSttError("雲端 STT 回應的格式不對", stt_gate.KIND_SERVER, resp.status_code) from exc
        lang = cloud_lang_code(payload.get("language"), cfg.source_language)
        if prompt and "prompt" in data:
            why = cloud_prompt_trouble(text, payload.get("segments"), cfg.glossary.keys(), self._build_initial_prompt(cfg))
            if why:
                self.cloud_prompt_retries[why] = self.cloud_prompt_retries.get(why, 0) + 1
                _log.info("Cloud STT result looked prompt-induced (%s); %s", why, "asking again without it" if is_final else "dropped (interim)")
                if not is_final:
                    return "", lang  # 暫時結果不值得多花一次請求：這次不顯示，下一次暫時結果或定稿會補上
                self._gate.note_sent(True)  # 多打的這一次也算進次數控制（每分鐘上限）
                return self._transcribe_cloud(audio_16k, cfg, voiced_s, is_final, quick, no_prompt=True)
        raw_text = text
        text, avg_lp = cloud_segments_filter(text, payload.get("segments"))
        if _is_hallucination(text, len(audio_16k) / SAMPLE_RATE, avg_lp, voiced_s):
            return "", lang
        if ask_words and text == raw_text:  # 有一段被濾掉時詞跟文字對不起來 → 不給（導讀照速度前進）
            self.last_words = cloud_words(text, payload.get("words"))
        return text, lang


# ---------------------------------------------------------------- v3.26「加強氣音辨識」（設定 breath_assist，預設關）
# Silero 對沒有聲帶振動的氣音幾乎不給分（Expresso 真人氣音只有 5% 音框過 0.45；放大音量、降門檻都沒用），
# Whisper 本身聽得懂氣音（給正確切段錯字率 8.8%）。所以只補「人聲偵測」這一關：音量明顯高過底噪而且連續一段時間
# → 先當成有人講話切出來；整句幾乎都是靠這樣補進來的，再由 Whisper 的把握度決定留不留。
# 量測：tools/whisper_voice_bench.py（英文 Expresso、中文 AISHELL6-Whisper、會議底噪、鈴聲音樂）。
BREATH_FLAG = 2  # _speech_flags 裡的標記：這個音框是氣音補判算進來的（Silero 判的是 True）
BREATH_SNR_DB = 12.0  # 音量要高過底噪這麼多
BREATH_WINDOW = 10  # 看最近幾個音框（每個 32 ms）
BREATH_NEED = 8  # 其中至少幾個高過底噪（約 0.26 秒）才算
# v3.27：開著之後用比較低的門檻判斷要不要關（氣音音量有起伏，小聲的音節常常只比底噪大 6～10 dB；
# 3.26 一低下去就關，中文真人氣音 180 句被切成 386 段、106 段短於 1 秒，Whisper 對碎片把握度低而丟掉一半）。
# 低門檻只用來「不關」，不能用來「開」。量測：tools/whisper_voice_bench.py（large-v3-turbo，整段錯字率）：
# 中文氣音 180 句 安靜 53.3% → 32.1%（切成 386 → 209 段）、會議室雜音 56.8% → 43.4%；英文氣音 90 句 15.3% → 16.5%（小 20 dB 的 17.5% → 13.0%）；
# 一般講話中英文都在 ±0.5 個百分點內。代價：沒人講話時多送去辨識的聲音變多（4 分鐘會議室雜音 103 → 125 秒、安靜房間 28 → 45 秒）。
# 試過「低門檻最多撐 0.3／0.8 秒」：撐越短中文越差、英文沒有比較好，所以不限時；試過「跟平常的環境音量比」：沒有差別。
BREATH_HOLD_DB = 6.0
BREATH_HOLD_NEED = 5  # 最近 BREATH_WINDOW 個音框裡至少幾個高過低門檻就維持開著
# 這一段開著的期間 Silero 自己已經聽到這麼多個音框（約 0.3 秒）的人聲 = 一般講話，不用低門檻（跟 3.26 一樣一低就關）。
# 沒有這一條時，設定打開後一般講話在會議室雜音下逐句錯字率 8.9% → 12.6%（句尾被雜音拖長、整句改走嚴格的把握度而被丟掉）；有這一條是 9.7%。
BREATH_VOICED_RUN = 10
BREATH_NOISE_MIN = 2e-4  # 底噪估計的下限（約 -74 dBFS）：系統播放沒聲音時是純 0，沒有下限的話任何一點聲音都會過
BREATH_NOISE_RISE = 1.003  # 底噪估計每個音框最多升這麼多（往下立刻跟）：持續的聲音約 15 秒後不再算「高過底噪」
BREATH_WARMUP = 31  # 開始後前幾個有聲音的音框（約 1 秒）直接拿來當底噪（不然要十幾秒才追上，這段時間什麼聲音都會過）
BREATH_NO_SIGNAL = 1e-6  # 音量低於這個 = 沒有訊號（系統播放沒聲音時是純 0）：不是「很安靜的環境」，不拿來更新底噪
BREATH_SILERO_S = 0.4  # 整句裡 Silero 自己聽到的人聲不到這麼多秒 = 這句是靠補判切出來的
BREATH_MIN_LOGPROB = -0.75  # 靠補判切出來的句子：Whisper 平均把握度低於這個就不要（一般句子寬很多）


class BreathGate:
    """氣音補判（只在使用者打開「加強氣音辨識」時才會被呼叫）。逐音框、只看過去。"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._noise = BREATH_NOISE_MIN
        self._warm = BREATH_WARMUP
        self._warm_sum = 0.0
        self._hist: deque[bool] = deque([False] * BREATH_WINDOW, maxlen=BREATH_WINDOW)
        self._hold: deque[bool] = deque([False] * BREATH_WINDOW, maxlen=BREATH_WINDOW)
        self._open = False
        self._voiced_n = 0

    def step(self, frame_512: np.ndarray, voiced: bool = False) -> bool:
        r = float(np.sqrt(np.mean(np.square(frame_512, dtype=np.float64))))
        hold = False
        if r < BREATH_NO_SIGNAL:
            self._hist.append(False)
        elif self._warm > 0:
            self._warm -= 1
            self._warm_sum += r
            self._noise = max(BREATH_NOISE_MIN, self._warm_sum / (BREATH_WARMUP - self._warm))
            self._hist.append(False)
        else:
            self._noise = max(BREATH_NOISE_MIN, min(self._noise * BREATH_NOISE_RISE, r))
            snr = 20.0 * math.log10(r / self._noise)
            self._hist.append(snr >= BREATH_SNR_DB)
            hold = snr >= BREATH_HOLD_DB
        self._hold.append(hold)
        if sum(self._hist) >= BREATH_NEED:
            self._open = True
        elif self._open and (self._voiced_n >= BREATH_VOICED_RUN or sum(self._hold) < BREATH_HOLD_NEED):
            self._open = False
        self._voiced_n = self._voiced_n + bool(voiced) if self._open else 0
        return self._open


def breath_rescued(is_final: bool, breath_s: float, silero_s: float) -> bool:
    """這段是不是「靠氣音補判切出來的」：定稿看 Silero 自己聽到的秒數；邊講邊出的暫時結果句子還短，
    要補判的音框比 Silero 的多才算（不然每句開頭的暫時結果都會被當成氣音而變嚴）。"""
    if breath_s <= 0 or silero_s < 0 or silero_s >= BREATH_SILERO_S:
        return False
    return bool(is_final) or breath_s > silero_s


@dataclass
class SegmentedEvent:
    utterance_id: int
    audio: np.ndarray
    is_final: bool
    t_start: float
    t_end: float
    speaker_emb_hint: Optional[np.ndarray] = None
    split_by_speaker_change: bool = False
    # v3.11：這段音訊裡串流 VAD 判為語音的秒數（用串流中的旗標，比事後對切片重跑 VAD 準：短切片沒有前後文）
    voiced_s: float = -1.0
    # v3.26「加強氣音辨識」：靠氣音補判算進來的秒數（0 = 沒有或沒開）、Silero 自己聽到的秒數（-1 = 沒有補判的音框）
    breath_s: float = 0.0
    silero_s: float = -1.0
    # v3.37：句尾預先辨識。停頓 PREFINAL_SILENCE_MS 時先送一份「如果就此講完，定稿會用的音訊」（跟定稿那份一模一樣：
    # 定稿只留最後 5 個靜音音框，這時也是）；畫面不顯示，等真的停滿 vad_silence_ms 才用它的結果。
    speculative: bool = False
    # v3.41：最後一個有聲音的音框結束的時間（定稿＝這之後又靜音 vad_silence_ms 才送出；量「講完到譯文」從這裡算）。0 = 不知道
    t_voice_end: float = 0.0
    # v3.37：暫時結果送出時，句尾已經連續靜音幾個音框（比預先辨識的音框數少 = 預先辨識之後又講話了，那份作廢）
    tail_silence: int = 0


# v3.37：停頓多久先辨識（定稿要停 vad_silence_ms，預設 0.75 秒）
PREFINAL_SILENCE_MS = 300.0


def prefinal_frames() -> int:
    return max(6, int(round(PREFINAL_SILENCE_MS / ((FRAME_SAMPLES / SAMPLE_RATE) * 1000.0))))


def _flags_voiced_s(flags: List[bool]) -> float:
    return sum(1 for f in flags if f) * FRAME_SAMPLES / SAMPLE_RATE


def _flags_breath(flags: List[bool]) -> dict:
    """給 SegmentedEvent 的 breath_s／silero_s：沒有補判的音框就是空的（事件跟沒開這個設定時完全一樣）。"""
    n = sum(1 for f in flags if f == BREATH_FLAG)
    if not n:
        return {}
    unit = FRAME_SAMPLES / SAMPLE_RATE
    return {"breath_s": n * unit, "silero_s": sum(1 for f in flags if f and f != BREATH_FLAG) * unit}


def _quiet_cut_index(frames: List[np.ndarray], flags: List[bool], frame_ms: float) -> int:
    """在最近約 1.5 秒（不含最後 0.1 秒）內找切點：優先最後一個非語音框，否則取能量最低的框。"""
    n = len(frames)
    window = max(4, int(round(1500.0 / frame_ms)))
    lo = max(0, n - window)
    hi = max(lo, n - 4)
    for i in range(hi, lo - 1, -1):
        if not flags[i]:
            return i
    best_i, best_e = hi, float("inf")
    for i in range(lo, hi + 1):
        e = float(np.mean(np.square(frames[i].astype(np.float32))))
        if e < best_e:
            best_i, best_e = i, e
    return best_i


def _recent_pause_cut(flags: List[bool], min_pause: int, lookback: int, min_keep: int) -> Optional[int]:
    """最近 lookback 個 frame 內，最後一段長度 ≥ min_pause、且之後已恢復說話的停頓；回傳停頓最後一個 frame 的索引。
    切點之前至少要保留 min_keep 個 frame，避免切出太短的句子。找不到回傳 None。"""
    n = len(flags)
    lo = max(min_keep, n - lookback)
    i = n - 1
    while i >= lo and flags[i]:  # 跳過最後一段正在講的話
        i -= 1
    while i >= lo:
        end = i
        while i >= lo and not flags[i]:
            i -= 1
        if end - i >= min_pause and end < n - 1:
            return end
        while i >= lo and flags[i]:
            i -= 1
    return None


TRADITIONAL_ZH_PROMPT = "以下是繁體中文的會議內容。"


class UtteranceSegmenter:
    """結合 Silero VAD、聲紋換人偵測與滑動預覽視窗，將 16kHz 音訊流切成 Interim + Final 語句（執行緒安全）。"""

    def __init__(self, cfg: AppConfig, encoder: Optional[VoiceprintEncoder] = None) -> None:
        self._cfg = cfg
        self._lock = threading.Lock()
        self._vad: Optional[StreamingSileroVAD] = None
        self._encoder = encoder or VoiceprintEncoder()
        self._speaker_det = SpeakerChangeDetector(self._encoder)
        self._pre_roll: deque[np.ndarray] = deque(maxlen=10)
        self._speech_frames: List[np.ndarray] = []
        self._speech_flags: List[bool] = []
        self._speaking = False
        self._silence_frames = 0
        self._frames_since_interim = 0
        self._utterance_id = 0
        self._utt_start_ts = 0.0
        self._source_kind = "meeting"
        self._last_frame_speech = False
        self._breath = BreathGate()
        self.prefinal = False  # v3.37：pipeline 打開（只有本機辨識：雲端按次計費、有每分鐘上限）
        # v3.51 半句：停頓夠了要定稿時，hold_check(utterance_id) 說「這句還沒講完」（辨識到的字沒有句尾）
        # → 多等 half_hold_ms；這段時間又開口就接在同一句裡（不切成兩張卡、整句一起翻）。0＝不等（3.50 以前）
        self.half_hold_ms = 0
        self.hold_check: Optional[Callable[[int], bool]] = None
        self.holds = 0  # 多等過幾次（量測用）
        self.hold_joins = 0  # 多等之後又開口、接成同一句的次數
        self._held = False

    @property
    def last_frame_speech(self) -> bool:
        """最近一個 frame 是否被 VAD 判定為語音（雙向對話防回音用）。"""
        return self._last_frame_speech

    def set_source_kind(self, kind: str) -> None:
        with self._lock:
            self._source_kind = (kind or "meeting").strip() or "meeting"

    def ensure_vad_loaded(self) -> None:
        with self._lock:
            if self._vad is None:
                self._vad = StreamingSileroVAD()

    def is_vad_loaded(self) -> bool:
        with self._lock:
            return self._vad is not None

    def update_config(self, cfg: AppConfig) -> None:
        with self._lock:
            self._cfg = cfg

    def reset(self) -> None:
        with self._lock:
            if self._vad is not None:
                self._vad.reset_states()
            self._pre_roll.clear()
            self._speech_frames.clear()
            self._speech_flags.clear()
            self._speaking = False
            self._silence_frames = 0
            self._frames_since_interim = 0
            self._utt_start_ts = 0.0
            self._last_frame_speech = False
            self._breath.reset()
            self._speaker_det.reset()

    def flush_pending(self) -> Optional[SegmentedEvent]:
        """切換音訊來源或停止前，將尚未送出的有效口語片段送出並重設狀態。"""
        with self._lock:
            res: Optional[SegmentedEvent] = None
            if self._speaking and len(self._speech_frames) >= 10:
                res = SegmentedEvent(
                    utterance_id=self._utterance_id,
                    audio=np.concatenate(self._speech_frames),
                    is_final=True,
                    t_start=self._utt_start_ts,
                    t_end=time.time(),
                    speaker_emb_hint=self._speaker_det.anchor_embedding,
                    voiced_s=_flags_voiced_s(self._speech_flags),
                    **_flags_breath(self._speech_flags),
                )
            if self._vad is not None:
                self._vad.reset_states()
            self._pre_roll.clear()
            self._speech_frames.clear()
            self._speech_flags.clear()
            self._speaking = False
            self._silence_frames = 0
            self._frames_since_interim = 0
            self._utt_start_ts = 0.0
            self._speaker_det.reset()
            return res

    def _speaker_split(self, split_hit, now: float, frame_ms: float, events: List[SegmentedEvent]) -> None:
        """確定換人：切點之前定稿成上一位的句子，之後的音訊接續成新的一句（呼叫端需持有 self._lock）。"""
        split_idx, anc_emb = split_hit
        cut_frames = self._speech_frames[:split_idx]
        t_cut = min(now, self._utt_start_ts + (split_idx * (frame_ms / 1000.0)))
        if len(cut_frames) >= 10:
            events.append(
                SegmentedEvent(
                    utterance_id=self._utterance_id,
                    audio=np.concatenate(cut_frames),
                    is_final=True,
                    t_start=self._utt_start_ts,
                    t_end=t_cut,
                    speaker_emb_hint=anc_emb,
                    split_by_speaker_change=True,
                    voiced_s=_flags_voiced_s(self._speech_flags[:split_idx]),
                    t_voice_end=t_cut,
                    **_flags_breath(self._speech_flags[:split_idx]),
                )
            )
        self._utterance_id += 1
        self._speech_frames = list(self._speech_frames[split_idx:])
        self._speech_flags = list(self._speech_flags[split_idx:])
        self._utt_start_ts = t_cut
        self._silence_frames = min(self._silence_frames, len(self._speech_frames))
        self._frames_since_interim = 0
        self._speaker_det.seed_after_split(self._speech_frames)

    def _settle_speaker(self, now: float, frame_ms: float, events: List[SegmentedEvent]) -> None:
        """v4.0（#107）：這句要結束了、但還有一個疑似換人沒判斷完 → 用現有的音訊先決定（真的換人就先切開）。"""
        hit = self._speaker_det.settle(self._speech_frames, self._silence_frames)
        if hit is not None:
            self._speaker_split(hit, now, frame_ms, events)

    def _cut_and_carry(self, cut: int, now: float, frame_ms: float, events: List[SegmentedEvent]) -> None:
        """在第 cut 個 frame（含）切出一句 final，其餘音訊接續成下一句（呼叫端需持有 self._lock）。"""
        cut_frames = self._speech_frames[: cut + 1]
        rem_frames = self._speech_frames[cut + 1 :]
        rem_flags = self._speech_flags[cut + 1 :]
        t_cut = min(now, self._utt_start_ts + (len(cut_frames) * (frame_ms / 1000.0)))
        if len(cut_frames) >= 10:
            events.append(
                SegmentedEvent(
                    utterance_id=self._utterance_id,
                    audio=np.concatenate(cut_frames),
                    is_final=True,
                    t_start=self._utt_start_ts,
                    t_end=t_cut,
                    speaker_emb_hint=self._speaker_det.anchor_embedding,
                    voiced_s=_flags_voiced_s(self._speech_flags[: cut + 1]),
                    **_flags_breath(self._speech_flags[: cut + 1]),
                )
            )
        self._utterance_id += 1
        self._speech_frames = list(rem_frames)
        self._speech_flags = list(rem_flags)
        self._utt_start_ts = t_cut
        self._silence_frames = 0
        self._frames_since_interim = 0
        if self._speech_frames:
            self._speaker_det.seed_after_split(self._speech_frames)
        else:
            self._speaking = False
            self._speaker_det.reset()

    def push_frame(self, frame_512: np.ndarray, ts: Optional[float] = None) -> List[SegmentedEvent]:
        """ts：這個音框實際錄到的時間（epoch 秒）。v3.23：辨識在同一條執行緒跑，期間音框會排隊，
        用處理當下的時間會把說話開始時間算晚（導讀因此落後）；有給 ts 就用錄到的時間。"""
        events: List[SegmentedEvent] = []
        now = time.time() if ts is None else float(ts)
        with self._lock:
            if self._vad is None:
                self._vad = StreamingSileroVAD()
            prob = self._vad.prob(frame_512)
            cfg = self._cfg
            is_speech = prob >= cfg.vad_threshold
            self._last_frame_speech = is_speech  # 雙向對話防回音只看 Silero（補判不算，行為跟以前一樣）
            flag = is_speech
            if getattr(cfg, "breath_assist", False) and cfg.asr_provider != "openai_compatible_stt":
                # v3.26：使用者打開「加強氣音辨識」才做（雲端辨識按次計費又拿不到把握度，不補判）
                if self._breath.step(frame_512, is_speech) and not is_speech:
                    is_speech, flag = True, BREATH_FLAG
            frame_ms = (FRAME_SAMPLES / SAMPLE_RATE) * 1000.0
            silence_limit_frames = max(6, int(round(cfg.vad_silence_ms / frame_ms)))
            interim_limit_frames = max(8, int(round((cfg.interim_interval_s * 1000.0) / frame_ms)))
            max_frames = max(60, int(round((cfg.max_utterance_s * 1000.0) / frame_ms)))

            if not self._speaking:
                if is_speech:
                    self._utterance_id += 1
                    self._speaking = True
                    self._silence_frames = 0
                    self._frames_since_interim = 0
                    pre = list(self._pre_roll)
                    self._speech_frames = pre + [frame_512]
                    self._speech_flags = [False] * len(pre) + [flag]
                    self._utt_start_ts = now - (len(self._speech_frames) * (frame_ms / 1000.0))
                    self._pre_roll.clear()
                    self._speaker_det.reset()
                else:
                    self._pre_roll.append(frame_512)
                return events

            self._speech_frames.append(frame_512)
            self._speech_flags.append(flag)
            self._frames_since_interim += 1
            if is_speech:
                if self._held:
                    self.hold_joins += 1  # 多等的時候又開口：接在同一句
                    self._held = False
                self._silence_frames = 0
            else:
                self._silence_frames += 1

            total_frames = len(self._speech_frames)
            if getattr(cfg, "adaptive_split", True):
                # 自適應斷句：超過目標長度後，所需停頓大幅縮短（約 45% → 160 ms），
                # 在下一個換氣／短句間隙就送翻譯，避免整段講完才出字幕、讀者跟不上。
                soft_frames = max(30, int(round(float(getattr(cfg, "adaptive_split_s", 4.0)) * 1000.0 / frame_ms)))
                min_pause = max(5, int(round(160.0 / frame_ms)))
                if total_frames > soft_frames:
                    # 一超過目標長度，所需停頓立刻降到原本的 45%（最多 200 ms），並在 3 秒內線性降到 160 ms
                    ramp = max(1, int(round(3000.0 / frame_ms)))
                    progress = min(1.0, (total_frames - soft_frames) / float(ramp))
                    cap = max(min_pause, int(round(200.0 / frame_ms)))
                    silence_limit_frames = max(min_pause, min(cap, int(round(silence_limit_frames * 0.45 * (1.0 - progress)))))
                    if total_frames == soft_frames + 1 and self._silence_frames == 0:
                        # v3.6.0：剛超過目標長度時，若最近 1.2 秒內已經有過夠長的停頓（例如逗號剛好落在 3.9 秒），
                        # 直接切在那個停頓，不必再等下一個停頓才送出
                        cut = _recent_pause_cut(self._speech_flags, min_pause, int(round(1200.0 / frame_ms)), int(round(1500.0 / frame_ms)))
                        if cut is not None:
                            self._settle_speaker(now, frame_ms, events)
                            if events:
                                return events
                            self._cut_and_carry(cut, now, frame_ms, events)
                            return events
                if total_frames >= max_frames:
                    self._settle_speaker(now, frame_ms, events)
                    if events:
                        return events
                    # 到達硬上限：不在字中間硬切，改切在最近 1.5 秒內最安靜的位置，其餘音訊接續到下一句
                    cut = _quiet_cut_index(self._speech_frames, self._speech_flags, frame_ms)
                    self._cut_and_carry(cut, now, frame_ms, events)
                    return events
            hold_frames = 0
            if (self.half_hold_ms > 0 and self.hold_check is not None and self._silence_frames >= silence_limit_frames
                    and total_frames < int(max_frames * 0.78)):
                try:
                    if self.hold_check(self._utterance_id):
                        hold_frames = int(round(self.half_hold_ms / frame_ms))
                except Exception:  # noqa: BLE001 — 判斷失敗就照原本的時間定稿
                    hold_frames = 0
                if hold_frames and self._silence_frames == silence_limit_frames:
                    self.holds += 1
                    self._held = True
            should_finalize = (
                self._silence_frames >= silence_limit_frames + hold_frames
                or total_frames >= max_frames
                or (total_frames >= int(max_frames * 0.78) and not is_speech and self._silence_frames >= 4)
            )

            if should_finalize:
                self._settle_speaker(now, frame_ms, events)
                trim_n = max(0, self._silence_frames - 5)
                usable = self._speech_frames[:-trim_n] if trim_n > 0 else self._speech_frames
                if len(usable) >= 10:  # >= 320ms
                    audio = np.concatenate(usable)
                    events.append(
                        SegmentedEvent(
                            utterance_id=self._utterance_id,
                            audio=audio,
                            is_final=True,
                            t_start=self._utt_start_ts,
                            t_end=now,
                            speaker_emb_hint=self._speaker_det.anchor_embedding,
                            voiced_s=_flags_voiced_s(self._speech_flags[: len(usable)]),
                            t_voice_end=now - self._silence_frames * frame_ms / 1000.0,
                            **_flags_breath(self._speech_flags[: len(usable)]),
                        )
                    )
                self._speech_frames.clear()
                self._speech_flags.clear()
                self._speaking = False
                self._held = False
                self._silence_frames = 0
                self._frames_since_interim = 0
                self._utt_start_ts = 0.0
                self._speaker_det.reset()
                return events

            spec_n = prefinal_frames()
            if (self.prefinal and not is_speech and self._silence_frames == spec_n and spec_n < silence_limit_frames + hold_frames
                    and getattr(cfg, "asr_provider", "local_whisper") == "local_whisper"):
                # v3.37：句尾預先辨識（見 SegmentedEvent.speculative）。音訊跟停滿之後的定稿完全相同
                trim_n = max(0, spec_n - 5)
                usable = self._speech_frames[:-trim_n] if trim_n > 0 else self._speech_frames
                if len(usable) >= 10:
                    events.append(
                        SegmentedEvent(
                            utterance_id=self._utterance_id,
                            audio=np.concatenate(usable),
                            is_final=True,
                            t_start=self._utt_start_ts,
                            t_end=now,
                            speaker_emb_hint=self._speaker_det.anchor_embedding,
                            voiced_s=_flags_voiced_s(self._speech_flags[: len(usable)]),
                            speculative=True,
                            **_flags_breath(self._speech_flags[: len(usable)]),
                        )
                    )

            # 換人講話即刻切分（如同停頓立即定稿送出前一位發言者，後端音訊無縫銜接成新語句）
            if cfg.enable_speaker_diarization and cfg.speaker_change_split:
                split_hit = self._speaker_det.step(
                    self._speech_frames,
                    self._speech_flags,
                    sensitivity=cfg.speaker_sensitivity,
                    source_kind=self._source_kind,
                )
                if split_hit is not None:
                    self._speaker_split(split_hit, now, frame_ms, events)
                    self._frames_since_interim = interim_limit_frames  # 移到下一張卡的字馬上重新出現，不必再等一次更新
                    return events

            if self._frames_since_interim >= interim_limit_frames and total_frames >= 14:
                self._frames_since_interim = 0
                audio = np.concatenate(self._speech_frames)
                events.append(
                    SegmentedEvent(
                        utterance_id=self._utterance_id,
                        audio=audio,
                        is_final=False,
                        t_start=self._utt_start_ts,
                        t_end=now,
                        speaker_emb_hint=self._speaker_det.anchor_embedding,
                        tail_silence=self._silence_frames,
                        **_flags_breath(self._speech_flags),
                    )
                )

            return events
