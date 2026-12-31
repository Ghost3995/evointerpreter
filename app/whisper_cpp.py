"""whisper.cpp（Vulkan）語音辨識引擎（v3.29）。

為什麼有這個：沒有 NVIDIA 顯示卡的電腦，語音辨識以前只能跑 CPU（faster-whisper base）。
重點是分擔 CPU：中低階電腦不會因為開著 App 就整天滿載，字也不會等三秒以上才出來。
whisper.cpp 的 Vulkan 版可以用內顯／AMD／Intel 顯示卡跑同一個 Whisper 模型。實測（tools/igpu_asr_bench.py --live，
Radeon 610M、限制 4 核 8 緒）：說話時這個行程用掉的 CPU 從 2.3 顆核心降到 0.08 顆，準確度一樣。

做法：ctypes 直接呼叫加速包裡的 whisper.dll（Whisper.net.Runtime.Vulkan 1.9.1 的原生 DLL＝whisper.cpp f24588a，MIT）。
不加 pip 套件（QuickUpdate 只換 app/ 也能發）。`WhisperCppModel` 長得像 faster-whisper 的 WhisperModel
（transcribe()／detect_language()），所以 vad_asr.WhisperASR 的幻聽過濾、詞彙表二次確認、中文重聽都照原樣走。

跟 faster-whisper 不一樣、要知道的地方：
  * 沒有 repetition_penalty／no_repeat_ngram_size（whisper.cpp 沒有）；卡在重複的整段在 transcribe() 裡丟掉，
    並且照句長限制最多解幾個符號（max_tokens_for），不讓它一路重複到 220 個。
  * 一律 greedy 解碼：whisper.cpp 的 beam search 每一步的候選是照機率抽的，同一段聲音每次結果都不一樣
    （實測 CPU、內顯都是；底噪上偶爾抽出一句像樣的字）。greedy 每次一樣，整條流程的錯字率差不多
    （英文 14.6% 對 CPU 引擎 16.0%、中文 28.6% 對 27.2%）。
  * whisper.cpp 自己的「沒人講話就跳過」關掉（no_speech_thold 設成 2）：它讀的是上一次解碼留下的數值。
  * hotwords 與 initial_prompt 合成一段提示（faster-whisper 的 hotwords 本來也是放在同一個位置）。
  * 每個詞的時間（原文顏色導讀 U19，v3.30）：載入模型時打開 whisper.cpp 的 DTW 對齊（base／small 各有寫死的注意力頭），
    transcribe(word_timestamps=True) 才讀出來。t_dtw 實測是「這個符號講完」的時間，不是開始（words_from_tokens）。
    SAPI 念的句子對標準答案：base 誤差中位 57 毫秒、九成 125（faster-whisper CPU base 75／140）；多花的時間量不出來。
    認不出大小的模型、結構對不上、開了 DTW 載入失敗 → 不開，words 是 None，導讀退回照速度前進（U18）。
  * 「沒有人在講話」的機率自己算（_no_speech_locked）：whisper.cpp 回報的那個是餵完語言與任務符號才算的，靜音也是 0.00。
    自己算的跟 faster-whisper 對得上（靜音 0.93 對 0.74、鈴聲 0.6–0.8 對 0.65–0.74、真人 0.01 對 0.01–0.05），多 4.5 毫秒。
  * 編碼長度照句長縮短（audio_ctx，下限 768 格）：實測 256 格會亂掉、512 以上才安全、768 幾乎不影響準確度而快約 2 倍。
  * 結構超過 8 位元組，Win64 呼叫慣例本來就是傳指標，所以直接把 *_by_ref 拿到的指標交給函式。
    whisper_full_params 只宣告到 beam_search 為止；layout_problem() 用預設值確認結構對得上這個 DLL，對不上就不用（退回 CPU）。
"""

from __future__ import annotations

import ctypes
import math
import os
import re
import threading
import zlib
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np

from .diagnostics import get_logger

_log = get_logger("tlt.whisper_cpp")

SR = 16000
DLL_NAMES = ("whisper.dll", "ggml-whisper.dll", "ggml-base-whisper.dll", "ggml-cpu-whisper.dll", "ggml-vulkan-whisper.dll")
STRATEGY_GREEDY, STRATEGY_BEAM = 0, 1
CTX_FLOOR, CTX_PAD, CTX_MAX = 768, 64, 1500  # 編碼長度（每 20 ms 一格）：下限、在句長之外多留、整個 30 秒
MIN_SAMPLES = 1600  # 不到 0.1 秒 whisper.cpp 不處理
GGML_LOG_WARN, GGML_LOG_ERROR = 3, 4


class LayoutError(RuntimeError):
    """whisper_full_params 的結構對不上這個 DLL（換了 whisper.cpp 版本）。"""


class _CtxParams(ctypes.Structure):  # struct whisper_context_params（whisper.h，f24588a）
    _fields_ = [("use_gpu", ctypes.c_bool), ("flash_attn", ctypes.c_bool), ("gpu_device", ctypes.c_int),
                ("dtw_token_timestamps", ctypes.c_bool), ("dtw_aheads_preset", ctypes.c_int), ("dtw_n_top", ctypes.c_int),
                ("dtw_n_heads", ctypes.c_size_t), ("dtw_heads", ctypes.c_void_p), ("dtw_mem_size", ctypes.c_size_t)]


class _TokenData(ctypes.Structure):  # struct whisper_token_data
    _fields_ = [("id", ctypes.c_int32), ("tid", ctypes.c_int32), ("p", ctypes.c_float), ("plog", ctypes.c_float),
                ("pt", ctypes.c_float), ("ptsum", ctypes.c_float), ("t0", ctypes.c_int64), ("t1", ctypes.c_int64),
                ("t_dtw", ctypes.c_int64), ("vlen", ctypes.c_float)]


# 每個詞的時間（v3.30）：whisper.cpp 的 DTW 對齊（跟 OpenAI／faster-whisper 的 word_timestamps 同一種算法）。
# 要在載入模型時就打開，並且告訴它這個模型用哪幾個注意力頭（enum whisper_alignment_heads_preset 的值）。
DTW_PRESETS = {"tiny": 4, "base": 6, "small": 8, "medium": 10}
DTW_MEM_DEFAULT = 128 * 1024 * 1024
NO_SPACE_LANGS = ("zh", "ja", "th", "lo", "my", "yue")  # 詞之間不空格的語言：一個字（一段解得出來的位元組）算一個詞


def dtw_preset_for(model_file: str) -> int:
    """ggml-base-q5_1.bin → 6；認不出大小、或只有英文的 .en 模型 → 0（不開，沒有每個詞的時間）。"""
    name = Path(model_file).name.lower()
    if not name.startswith("ggml-"):
        return 0
    size = name[5:].split(".")[0].split("-")[0]
    return 0 if ".en" in name else DTW_PRESETS.get(size, 0)


def ctx_layout_problem(p: "_CtxParams") -> str:
    """預設值讀出來是不是 whisper.cpp 的預設值（＝後面 DTW 的欄位位置對得上這個 DLL）；對不上就不開 DTW。"""
    if p.dtw_token_timestamps or p.dtw_aheads_preset != 0 or p.dtw_n_top != -1 or p.dtw_mem_size != DTW_MEM_DEFAULT:
        return f"dtw 預設值不對（{p.dtw_token_timestamps}, {p.dtw_aheads_preset}, {p.dtw_n_top}, {p.dtw_mem_size}）"
    return ""


class Word:
    """跟 faster-whisper 的 Word 同名的欄位。"""

    __slots__ = ("word", "start", "end")

    def __init__(self, word: str, start: float, end: float) -> None:
        self.word, self.start, self.end = word, start, end

    def __repr__(self) -> str:
        return f"Word({self.word!r}, {self.start:.2f}, {self.end:.2f})"


def words_from_tokens(tokens: List[Tuple[bytes, int]], language: str, start_cs: int = 0) -> List[Word]:
    """[(符號的位元組, t_dtw)] → 詞。t_dtw（1/100 秒）實測是「這個符號講完」的時間（＝下一個符號開始），
    所以詞的開始＝前一個符號講完、結束＝自己最後一個符號講完；第一個詞從 start_cs 開始。
    中文一個字常常拆成兩三個符號，要湊到解得出 UTF-8 才算一個字。時間沒算出來（-1）或往回走 → 回空的（不要給錯的時間）。"""
    no_space = (language or "").lower() in NO_SPACE_LANGS
    out: List[Word] = []
    buf, prev, begin = b"", int(start_cs), None
    for raw, t in tokens:
        if t < 0 or t < prev:
            return []
        if begin is None:
            begin = prev
        buf += raw
        prev = int(t)
        try:
            piece = buf.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if out and not no_space and not piece.startswith(" "):
            out[-1].word += piece
            out[-1].end = prev / 100.0
        else:
            out.append(Word(piece, begin / 100.0, prev / 100.0))
        buf, begin = b"", None
    return out


class _FullParams(ctypes.Structure):  # struct whisper_full_params 到 beam_search 為止（後面的回呼、文法、VAD 不動）
    _fields_ = [
        ("strategy", ctypes.c_int), ("n_threads", ctypes.c_int), ("n_max_text_ctx", ctypes.c_int), ("offset_ms", ctypes.c_int),
        ("duration_ms", ctypes.c_int), ("translate", ctypes.c_bool), ("no_context", ctypes.c_bool), ("no_timestamps", ctypes.c_bool),
        ("single_segment", ctypes.c_bool), ("print_special", ctypes.c_bool), ("print_progress", ctypes.c_bool),
        ("print_realtime", ctypes.c_bool), ("print_timestamps", ctypes.c_bool), ("token_timestamps", ctypes.c_bool),
        ("thold_pt", ctypes.c_float), ("thold_ptsum", ctypes.c_float), ("max_len", ctypes.c_int), ("split_on_word", ctypes.c_bool),
        ("max_tokens", ctypes.c_int), ("debug_mode", ctypes.c_bool), ("audio_ctx", ctypes.c_int), ("tdrz_enable", ctypes.c_bool),
        ("suppress_regex", ctypes.c_char_p), ("initial_prompt", ctypes.c_char_p), ("carry_initial_prompt", ctypes.c_bool),
        ("prompt_tokens", ctypes.c_void_p), ("prompt_n_tokens", ctypes.c_int), ("language", ctypes.c_char_p),
        ("detect_language", ctypes.c_bool), ("suppress_blank", ctypes.c_bool), ("suppress_nst", ctypes.c_bool),
        ("temperature", ctypes.c_float), ("max_initial_ts", ctypes.c_float), ("length_penalty", ctypes.c_float),
        ("temperature_inc", ctypes.c_float), ("entropy_thold", ctypes.c_float), ("logprob_thold", ctypes.c_float),
        ("no_speech_thold", ctypes.c_float), ("greedy_best_of", ctypes.c_int), ("beam_size", ctypes.c_int),
        ("beam_patience", ctypes.c_float),
    ]


def layout_problem(p: "_FullParams", strategy: int) -> str:
    """預設值看起來不對＝結構對不上這個 DLL，不可以用。回傳問題說明，沒問題回空字串。"""
    want = [("thold_pt", 0.01), ("thold_ptsum", 0.01), ("temperature_inc", 0.2), ("entropy_thold", 2.4), ("logprob_thold", -1.0),
            ("no_speech_thold", 0.6)]
    for name, val in want:
        if abs(getattr(p, name) - val) > 1e-4:
            return f"{name}={getattr(p, name)!r}（預期 {val}）"
    if not 1 <= p.n_threads <= 256:
        return f"n_threads={p.n_threads}"
    if (p.language or b"") != b"en":
        return f"language={p.language!r}（預期 en）"
    if strategy == STRATEGY_BEAM and p.beam_size != 5:
        return f"beam_size={p.beam_size}（預期 5）"
    if strategy == STRATEGY_GREEDY and p.greedy_best_of != 5:
        return f"greedy.best_of={p.greedy_best_of}（預期 5）"
    return ""


def audio_ctx_for(n_samples: int, floor: int = CTX_FLOOR, pad: int = CTX_PAD) -> int:
    """這一句需要的編碼長度：句長（20 ms 一格）＋pad，不低於 floor、不超過整個 30 秒。"""
    return int(min(CTX_MAX, max(floor, math.ceil(n_samples / SR * 50) + pad)))


def max_tokens_for(n_samples: int) -> int:
    """這一句最多解幾個符號。whisper.cpp 沒有 repetition_penalty，底噪上會卡在「曲 曲 曲…」一路寫到上限 220 個
    （實測 1.4 秒的底噪要解 1.2 秒、用掉 0.75 秒 CPU）。真人講話每秒不到 10 個符號，給兩倍再加 32 個的餘裕，
    超過就停：寫到一半的重複句由下面的規則丟掉。"""
    return int(TOKENS_BASE + TOKENS_PER_S * n_samples / SR)


def _one_byte_brahmic(text: str) -> str:
    """印地、孟加拉、泰、寮文這一區（U+0900–U+0EFF）的字換成一個位元組的字。UTF-8 一個字三個位元組、前兩個幾乎都一樣，
    正常的長句壓縮比就會超過 2.4（FLEURS 泰文 349 句有 14 句），整句被當成卡在重複丟掉。"""
    return "".join(chr(ord(c) & 0x7F) if 0x0900 <= ord(c) <= 0x0EFF else c for c in text)


def multi_byte_script(text: str) -> bool:
    """文字以 _one_byte_brahmic 換算的那幾種文字為主。"""
    n = sum(0x0900 <= ord(c) <= 0x0EFF for c in text)
    return n > 0.5 * len(re.sub(r"\s+", "", text))


def compression_ratio(text: str) -> float:
    """文字長度 ÷ 壓縮後長度（OpenAI Whisper 判斷「卡在重複」的算法）：正常句子約 1，「曲 曲 曲 曲…」這種會到 5 以上。"""
    raw = _one_byte_brahmic(text).encode("utf-8")
    return len(raw) / len(zlib.compress(raw)) if raw else 0.0


NO_SPEECH_THOLD_OFF = 2.0  # 機率不會超過 1 ＝ whisper.cpp 自己那一條永遠不成立
TOKENS_BASE, TOKENS_PER_S = 32, 20  # max_tokens_for()
REPEAT_MIN_UNITS = 6  # 至少這麼多個字／詞才判「卡在重複」（「對對對」這種真的會講的短句不碰）
REPEAT_SHARE = 0.6  # 同一個字／詞佔到這個比例就算
ECHO_MIN_CHARS = 6  # 跟提示句重疊至少這麼多個字才算「把提示句念出來」


def _units(text: str) -> List[str]:
    """拆成比對用的單位：中日韓一個字一個、其他語言一個詞一個；標點與空白不算。"""
    out: List[str] = []
    word = ""
    for ch in text.casefold():
        if ch.isalnum() and ord(ch) < 0x2E80:
            word += ch
            continue
        if word:
            out.append(word)
            word = ""
        if ch.isalnum():
            out.append(ch)
    if word:
        out.append(word)
    return out


def stuck_repeat(text: str) -> bool:
    """短短一句幾乎都是同一個字（「詞曲 曲曲 曲 曲 曲」）：太短，壓縮比算不出來（zlib 有固定開銷），用數的。
    實測中文、開「加強氣音辨識」時 4 分鐘底噪冒出這一句；faster-whisper 有 repetition_penalty 不會寫成這樣。"""
    units = _units(text)
    if len(units) < REPEAT_MIN_UNITS:
        return False
    top = max(units.count(u) for u in set(units))
    return top / len(units) >= REPEAT_SHARE


def prompt_echo(text: str, initial_prompt: Optional[str]) -> bool:
    """把提示句（「以下是繁體中文的會議內容。」）當成聽到的話寫出來：整句就是提示句的一段。
    只比提示句，不比詞彙表（詞彙表被念出來由 vad_asr.hotword_echo 處理：那邊會不帶詞彙表再聽一次）。"""
    if not initial_prompt:
        return False
    got, ref = "".join(_units(text)), "".join(_units(initial_prompt))
    return len(got) >= ECHO_MIN_CHARS and got in ref


def join_prompt(initial_prompt: Optional[str], hotwords: Optional[str]) -> str:
    """詞彙表（hotwords）在前、提示句在後，合成一段（faster-whisper 也是把 hotwords 放在提示的最前面）。"""
    return " ".join(x.strip() for x in (hotwords, initial_prompt) if x and x.strip())


_LOG_CB_T = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p)


def _on_native_log(level: int, text: Optional[bytes], _user) -> None:
    # 只留警告與錯誤，而且只記長度有限的一行（載入訊息裡有模型路徑＝使用者資料夾，不寫進紀錄）
    if level in (GGML_LOG_WARN, GGML_LOG_ERROR) and text:
        line = text.decode("utf-8", "replace").strip()
        if line and ":\\" not in line and ":/" not in line:
            _log.warning("whisper.cpp: %s", line[:200])


class WhisperCppLib:
    """whisper.dll 與 ggml-vulkan-whisper.dll：載入、宣告函式、確認結構對得上。一個資料夾載入一次（lib_for）。"""

    def __init__(self, runtime: Path) -> None:
        runtime = Path(runtime)
        missing = [n for n in DLL_NAMES if not (runtime / n).is_file()]
        if missing:
            raise FileNotFoundError(f"加速包缺少檔案：{', '.join(missing)}")
        self.runtime = runtime
        self._dll_dir = os.add_dll_directory(str(runtime))  # 留著：物件被回收時這個資料夾會從搜尋路徑移除
        self.vk = ctypes.CDLL(str(runtime / "ggml-vulkan-whisper.dll"))
        self.lib = lib = ctypes.CDLL(str(runtime / "whisper.dll"))
        vp, ci, cf = ctypes.c_void_p, ctypes.c_int, ctypes.c_float
        fp = ctypes.POINTER(cf)
        lib.whisper_context_default_params_by_ref.restype = ctypes.POINTER(_CtxParams)
        lib.whisper_free_context_params.argtypes = [vp]
        lib.whisper_full_default_params_by_ref.restype = ctypes.POINTER(_FullParams)
        lib.whisper_full_default_params_by_ref.argtypes = [ci]
        lib.whisper_free_params.argtypes = [vp]
        lib.whisper_init_from_file_with_params.restype = vp
        lib.whisper_init_from_file_with_params.argtypes = [ctypes.c_char_p, vp]
        lib.whisper_free.argtypes = [vp]
        lib.whisper_full.restype = ci
        lib.whisper_full.argtypes = [vp, vp, fp, ci]
        for name, res, args in (
            ("whisper_full_n_segments", ci, [vp]),
            ("whisper_full_get_segment_text", ctypes.c_char_p, [vp, ci]),
            ("whisper_full_n_tokens", ci, [vp, ci]),
            ("whisper_full_get_token_id", ci, [vp, ci, ci]),
            ("whisper_full_get_token_p", cf, [vp, ci, ci]),
            ("whisper_full_get_token_data", _TokenData, [vp, ci, ci]),
            ("whisper_full_get_token_text", ctypes.c_char_p, [vp, ci, ci]),
            ("whisper_token_eot", ci, [vp]),
            ("whisper_lang_max_id", ci, []),
            ("whisper_lang_str", ctypes.c_char_p, [ci]),
            ("whisper_pcm_to_mel", ci, [vp, fp, ci, ci]),
            ("whisper_lang_auto_detect", ci, [vp, ci, ci, fp]),
            ("whisper_is_multilingual", ci, [vp]),
            ("whisper_decode", ci, [vp, ctypes.POINTER(ci), ci, ci, ci]),
            ("whisper_get_logits", fp, [vp]),
            ("whisper_n_vocab", ci, [vp]),
            ("whisper_token_sot", ci, [vp]),
            ("whisper_token_nosp", ci, [vp]),
        ):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = res, args
        for strategy in (STRATEGY_GREEDY, STRATEGY_BEAM):
            pp = lib.whisper_full_default_params_by_ref(strategy)
            try:
                bad = layout_problem(pp.contents, strategy)
            finally:
                lib.whisper_free_params(pp)
            if bad:
                raise LayoutError(f"whisper_full_params 的結構對不上這個 DLL：{bad}")
        self._log_cb = _LOG_CB_T(_on_native_log)  # 留著參考：被回收的話原生程式會呼叫到已釋放的位址
        try:
            lib.whisper_log_set.argtypes = [_LOG_CB_T, vp]
            lib.whisper_log_set(self._log_cb, None)
        except AttributeError:
            pass

    def devices(self) -> List[Tuple[int, str, int, int]]:
        """whisper.cpp 看到的 Vulkan 裝置：[(編號, 名稱, 可用 MB, 全部 MB)]。第一次呼叫會初始化顯示卡驅動
        （驅動有問題時可能整個行程當掉 → 第一次一律在子行程裡做，見 igpu_asr.probe()）。"""
        vk = self.vk
        vk.ggml_backend_vk_get_device_count.restype = ctypes.c_int
        vk.ggml_backend_vk_get_device_description.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t]
        vk.ggml_backend_vk_get_device_memory.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
        out = []
        for i in range(vk.ggml_backend_vk_get_device_count()):
            buf = ctypes.create_string_buffer(256)
            vk.ggml_backend_vk_get_device_description(i, buf, 256)
            free, total = ctypes.c_size_t(0), ctypes.c_size_t(0)
            vk.ggml_backend_vk_get_device_memory(i, ctypes.byref(free), ctypes.byref(total))
            out.append((i, buf.value.decode("utf-8", "replace"), free.value >> 20, total.value >> 20))
        return out


_LIBS: dict = {}
_LIBS_LOCK = threading.Lock()


def lib_for(runtime: Path) -> WhisperCppLib:
    key = str(Path(runtime).resolve()).lower()
    with _LIBS_LOCK:
        if key not in _LIBS:
            _LIBS[key] = WhisperCppLib(runtime)
        return _LIBS[key]


class Segment:
    """跟 faster-whisper 的 Segment 同名的欄位（WhisperASR._run_whisper 只用這幾個）。"""

    __slots__ = ("text", "avg_logprob", "no_speech_prob", "words")

    def __init__(self, text: str, avg_logprob: float, no_speech_prob: float) -> None:
        self.text, self.avg_logprob, self.no_speech_prob = text, avg_logprob, no_speech_prob
        self.words: Optional[List[Word]] = None  # transcribe(word_timestamps=True) 而且模型有開 DTW 才有


class Info:
    __slots__ = ("language", "language_probability", "all_language_probs")

    def __init__(self, language: str, prob: float = 1.0, all_probs: Optional[list] = None) -> None:
        self.language, self.language_probability, self.all_language_probs = language, prob, all_probs


class WhisperCppModel:
    """一個載入好的模型。transcribe()／detect_language() 的參數與回傳照 faster-whisper 的 WhisperModel。
    whisper.cpp 的 context 不能同時給兩個執行緒用，所以每次呼叫都上鎖。"""

    def __init__(self, lib: WhisperCppLib, model_path: Path, gpu_device: Optional[int], threads: int = 4, device_name: str = "",
                 word_times: bool = True) -> None:
        self._lib = lib
        self._lock = threading.Lock()
        self.threads = max(1, int(threads))
        self.device_name = device_name
        self.on_gpu = gpu_device is not None
        self.model_name = Path(model_path).name
        preset = dtw_preset_for(self.model_name) if word_times else 0
        self._ctx = None
        self.word_times = False
        for want_dtw in ((True, False) if preset else (False,)):
            cp = lib.lib.whisper_context_default_params_by_ref()
            try:
                c = cp.contents
                if want_dtw and ctx_layout_problem(c):
                    _log.warning("whisper.cpp: %s → 不開每個詞的時間", ctx_layout_problem(c))
                    continue
                c.use_gpu = self.on_gpu
                c.gpu_device = int(gpu_device or 0)
                if want_dtw:
                    # DTW 跟 flash_attn 不能同時開（whisper.cpp 會自己把 DTW 關掉）；實測關掉 flash_attn 速度沒有差
                    c.dtw_token_timestamps, c.dtw_aheads_preset, c.flash_attn = True, preset, False
                # MSVC 版的 whisper.cpp 把路徑當 UTF-8 轉成寬字元再開檔，中文使用者名稱的資料夾也開得了
                self._ctx = lib.lib.whisper_init_from_file_with_params(str(model_path).encode("utf-8"), cp)
            finally:
                lib.lib.whisper_free_context_params(cp)
            if self._ctx:
                self.word_times = want_dtw
                break
        if not self._ctx:
            raise RuntimeError(f"語音模型載入失敗：{self.model_name}")
        self._eot = lib.lib.whisper_token_eot(self._ctx)
        self._n_lang = lib.lib.whisper_lang_max_id() + 1
        self._sot = lib.lib.whisper_token_sot(self._ctx)
        self._nosp = lib.lib.whisper_token_nosp(self._ctx)
        self._n_vocab = lib.lib.whisper_n_vocab(self._ctx)

    def close(self) -> None:
        with self._lock:
            if self._ctx:
                self._lib.lib.whisper_free(self._ctx)
                self._ctx = None

    def __del__(self) -> None:  # noqa: D105
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    def _detect_locked(self, audio: np.ndarray) -> Tuple[str, float, list]:
        lib = self._lib.lib
        buf = audio.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
        if lib.whisper_pcm_to_mel(self._ctx, buf, len(audio), self.threads) != 0:
            raise RuntimeError("whisper_pcm_to_mel 失敗")
        probs = (ctypes.c_float * self._n_lang)()
        lid = lib.whisper_lang_auto_detect(self._ctx, 0, self.threads, probs)
        if lid < 0:
            raise RuntimeError(f"whisper_lang_auto_detect 回傳 {lid}")
        pairs = sorted(((lib.whisper_lang_str(i) or b"").decode("ascii", "replace"), float(probs[i])) for i in range(self._n_lang))
        pairs.sort(key=lambda x: -x[1])
        return (lib.whisper_lang_str(lid) or b"en").decode("ascii", "replace"), float(probs[lid]), pairs

    def _fill_words_locked(self, segs: List[Segment], language: str) -> None:
        """每一段的詞時間（DTW 在 whisper_full 裡已經算好，這裡只是讀出來）。要在 _no_speech_locked() 之後也沒關係：
        那一步只動解碼器，不動已經存好的結果。任何一段時間不對 → 全部不給（導讀退回照速度前進）。"""
        lib = self._lib.lib
        prev = 0
        filled: List[List[Word]] = []
        for i in range(len(segs)):
            toks: List[Tuple[bytes, int]] = []
            for j in range(lib.whisper_full_n_tokens(self._ctx, i)):
                td = lib.whisper_full_get_token_data(self._ctx, i, j)
                if td.id < self._eot:
                    toks.append((lib.whisper_full_get_token_text(self._ctx, i, j) or b"", int(td.t_dtw)))
            words = words_from_tokens(toks, language, prev)
            if toks and not words:
                return
            filled.append(words)
            if toks:
                prev = toks[-1][1]
        for seg, words in zip(segs, filled):
            seg.words = words

    def _no_speech_locked(self) -> float:
        """這段聲音「沒有人在講話」的機率（跟 OpenAI／faster-whisper 一樣：只餵 <|startoftranscript|>，看 <|nospeech|> 的機率）。
        whisper.cpp 自己回報的 no_speech_prob 是餵完語言與任務符號之後才算的，實測靜音也是 0.00，不能用。
        whisper_full() 之後編碼結果還留在 context 裡，所以只多跑一步解碼。失敗回 0（＝不靠這個過濾）。"""
        lib = self._lib.lib
        if not 0 <= self._nosp < self._n_vocab:
            return 0.0
        tok = (ctypes.c_int * 1)(self._sot)
        if lib.whisper_decode(self._ctx, tok, 1, 0, self.threads) != 0:
            return 0.0
        ptr = lib.whisper_get_logits(self._ctx)
        if not ptr:
            return 0.0
        # （不用 np.ctypeslib：打包版的 numpy 不一定帶這個子模組，QuickUpdate 只換 app/）
        raw = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_float * self._n_vocab)).contents
        logits = np.frombuffer(raw, dtype=np.float32).astype(np.float64)
        e = np.exp(logits - logits.max())
        return float(e[self._nosp] / e.sum())

    def detect_language(self, audio: np.ndarray) -> Tuple[str, float, list]:
        """這段聲音聽起來是什麼語言：(語言, 機率, [(語言, 機率), …])。"""
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        with self._lock:
            if not self._ctx:
                raise RuntimeError("模型已關閉")
            return self._detect_locked(audio)

    def transcribe(self, audio: np.ndarray, language: Optional[str] = None, beam_size: int = 1, initial_prompt: Optional[str] = None,
                   hotwords: Optional[str] = None, no_speech_threshold: Optional[float] = 0.6,
                   log_prob_threshold: Optional[float] = -1.0, compression_ratio_threshold: Optional[float] = 2.4,
                   word_timestamps: bool = False, **_unused) -> Tuple[List[Segment], Info]:
        """_unused：faster-whisper 才有的參數（repetition_penalty、no_repeat_ngram_size、word_timestamps…）照收不用。
        四個「整段不要」的規則（實測鈴聲、底噪上內顯引擎冒出的字比 faster-whisper 多，補上之後才一樣少）：
          * 短短一句幾乎都是同一個字（stuck_repeat）、把提示句念出來（prompt_echo）。
          * 沒有人在講話：no_speech 機率 > no_speech_threshold 而且平均把握度 ≤ log_prob_threshold（跟 faster-whisper 同一條）。
          * 卡在重複：整段文字的壓縮比 > compression_ratio_threshold。faster-whisper 靠 repetition_penalty／
            no_repeat_ngram_size 不讓它重複，whisper.cpp 沒有這兩個，所以重複成一串的整段丟掉。"""
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        lib = self._lib.lib
        with self._lock:
            if not self._ctx:
                raise RuntimeError("模型已關閉")
            if len(audio) < MIN_SAMPLES:
                return [], Info(language or "en")
            if language:
                info = Info(language)
            else:
                lang, prob, pairs = self._detect_locked(audio)
                info = Info(lang, prob, pairs)
            lang_b = info.language.encode("ascii", "replace")
            prompt_b = join_prompt(initial_prompt, hotwords).encode("utf-8")
            # 一律 greedy：whisper.cpp 的 beam search 每一步的候選是「照機率抽」出來的（不是取前幾名），
            # 同一段聲音每次結果都不一樣（實測 CPU 與內顯都是）；底噪上等於每次擲骰子，偶爾擲出一句像樣的字。
            # greedy 每次結果一樣，實測整條流程的錯字率沒有比較差。beam_size 照收不用。
            pp = lib.whisper_full_default_params_by_ref(STRATEGY_GREEDY)
            try:
                p = pp.contents
                p.n_threads = self.threads
                p.language = lang_b
                p.detect_language = False
                p.translate = False
                p.no_context = True  # ＝condition_on_previous_text=False
                p.no_timestamps = True
                p.token_timestamps = False
                p.print_progress = p.print_realtime = p.print_timestamps = p.print_special = False
                p.suppress_blank = True
                p.suppress_nst = True
                p.temperature = 0.0
                p.temperature_inc = 0.0  # 不重試（App 對 faster-whisper 也是只用 temperature 0）
                # whisper.cpp 自己的「沒人講話就跳過」關掉：它用的是上一次解碼留下的數值，而 _no_speech_locked()
                # 會留下一份 → 實測前一句是底噪時，下一句把握度低就整句不見。要不要丟由下面自己算的那一條決定。
                p.no_speech_thold = NO_SPEECH_THOLD_OFF
                p.initial_prompt = prompt_b or None
                p.carry_initial_prompt = bool(prompt_b)
                p.audio_ctx = audio_ctx_for(len(audio))
                p.max_tokens = max_tokens_for(len(audio))
                p.greedy_best_of = 1
                rc = lib.whisper_full(self._ctx, pp, audio.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), len(audio))
                if rc != 0:
                    raise RuntimeError(f"whisper_full 回傳 {rc}")
                n_seg = lib.whisper_full_n_segments(self._ctx)
                nsp = self._no_speech_locked() if n_seg else 0.0
                segs: List[Segment] = []
                all_lps: List[float] = []
                for i in range(n_seg):
                    text = (lib.whisper_full_get_segment_text(self._ctx, i) or b"").decode("utf-8", "replace").replace("�", "")
                    lps = []
                    for j in range(lib.whisper_full_n_tokens(self._ctx, i)):
                        if lib.whisper_full_get_token_id(self._ctx, i, j) < self._eot:  # 只算文字，不算控制符號
                            lps.append(math.log(max(float(lib.whisper_full_get_token_p(self._ctx, i, j)), 1e-10)))
                    segs.append(Segment(text, sum(lps) / len(lps) if lps else -1.0, nsp))
                    all_lps.extend(lps)
                if word_timestamps and self.word_times and segs:
                    self._fill_words_locked(segs, info.language)
                avg = sum(all_lps) / len(all_lps) if all_lps else -1.0
                if segs and no_speech_threshold is not None and nsp > no_speech_threshold and (
                        log_prob_threshold is None or avg <= log_prob_threshold):
                    return [], info
                whole = "".join(s.text for s in segs).strip()
                if segs and compression_ratio_threshold is not None and (
                        compression_ratio(whole) > compression_ratio_threshold or stuck_repeat(whole)):
                    return [], info
                if segs and prompt_echo(whole, initial_prompt):
                    return [], info
                return segs, info
            finally:
                lib.whisper_free_params(pp)
