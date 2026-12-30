"""v3.21 念給對方聽：把「我說的話」的英文用本機 Kokoro 語音念出來，送進 Teams。

- 語音包（隨選下載，跟 AI 離線翻譯一樣固定網址＋SHA256、可續傳）：Kokoro-82M v1.0 int8 ONNX 模型、
  voices-v1.0.bin、espeak-ng（英文字轉音標；從 espeakng-loader wheel 取 DLL 與資料）。
  不需要新的 Python 套件：onnxruntime／numpy 已內建，espeak-ng 直接用 ctypes 呼叫，所以快速更新包就能發。
- 送進 Teams：裝了 VB-CABLE 時念到「CABLE Input」，Teams 麥克風選「CABLE Output」；
  同時把真正的麥克風轉送進 CABLE（念的時候暫停轉送，對方只聽到語音），對方照常聽得到我本人說話。
  沒有 VB-CABLE 就從喇叭播放，Teams 分享畫面時勾選「包含電腦音效」對方才聽得到。
- 全部事件驅動：念句子用佇列（阻塞等待），聲音用 PortAudio callback，裝置變更走 audio_capture 的 _GATE 重新列舉。
"""

from __future__ import annotations

import collections
import ctypes
import json
import os
import queue
import re
import shutil
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from . import pack_switch
from .diagnostics import get_logger
from .local_mt import Artifact, sha256_file

_log = get_logger("tlt.voice_out")

VOICE_PACK_ID = "voice_kokoro"
SAMPLE_RATE = 24000
MAX_PHONEMES = 500  # 模型上限 510（含頭尾）

_KOKORO = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
MODEL = Artifact("kokoro-v1.0.int8.onnx", f"{_KOKORO}/kokoro-v1.0.int8.onnx",
                 "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb", 92361271)
VOICES = Artifact("voices-v1.0.bin", f"{_KOKORO}/voices-v1.0.bin",
                  "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d", 28214398)
ESPEAK = Artifact("espeakng_loader-0.2.4-py3-none-win_amd64.whl",
                  "https://files.pythonhosted.org/packages/9d/ed/a3d872fbad4f3a3f3db0e8c31768ab14e77cd77306de16b8b20b1e1df7ea/"
                  "espeakng_loader-0.2.4-py3-none-win_amd64.whl",
                  "41f1e08ac9deda2efd1ea9de0b81dab9f5ae3c4b24284f76533d0a7b1dd7abd7", 9437292)
ARTIFACTS = (MODEL, VOICES, ESPEAK)

# (voice id, 顯示名稱, espeak 語言)；英文語音只留四個好分辨的
VOICE_CHOICES = (
    ("af_heart", "女聲（美式）", "en-us"),
    ("am_michael", "男聲（美式）", "en-us"),
    ("bf_emma", "女聲（英式）", "en"),
    ("bm_george", "男聲（英式）", "en"),
)
DEFAULT_VOICE = "af_heart"
VB_CABLE_URL = "https://vb-audio.com/Cable/"
CABLE_PLAYBACK = "CABLE Input"   # 播放端：我們念到這裡
CABLE_RECORDING = "CABLE Output"  # 錄音端：Teams 麥克風選這個
MIC_BUFFER_MAX_S = 0.25  # 麥克風轉送最多積這麼久，超過丟掉舊的（不讓延遲越積越大）
TAIL_GUARD_S = 0.35  # 喇叭播放時，播完後這段時間系統音訊仍當作自己的聲音

_VOCAB_PATH = Path(__file__).with_name("kokoro_vocab.json")
_PUNCT = ';:,.!?¡¿—…"«»“”(){}[]'
# 數字中間的 . , :（2.3、1,250、10:30）不是標點；標點前後的空白照原文保留（跟 phonemizer 一樣）
_PUNCT_RE = re.compile(r"(\s*(?:(?!(?<=\d)[.,:](?=\d))[" + re.escape(_PUNCT) + r"])+\s*)")
_CJK_RE = re.compile(r"[　-〿぀-ヿ㐀-鿿가-힯＀-￯]+")
_LANG_FLAG_RE = re.compile(r"\([a-z]{2,3}(?:-[a-z0-9]+)?\)")


# 喇叭播放時「自己的聲音」到這個時間（monotonic）為止：pipeline 收音時換成靜音，不會把念的英文又辨識一次
_SELF_UNTIL = [0.0]


def self_audio_active(now: Optional[float] = None) -> bool:
    return (time.monotonic() if now is None else now) < _SELF_UNTIL[0]


def voice_lang(voice: str) -> str:
    return next((lang for v, _n, lang in VOICE_CHOICES if v == voice), "en-us")


def speakable_text(text: str) -> str:
    """念之前整理：拿掉中日韓字（詞彙表註解「預計時間（ETA）」之類）、預覽符號、多餘空白。"""
    t = (text or "").replace("⋯", " ").replace("…", ", ")
    t = _CJK_RE.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip(" ,;")
    return t if re.search(r"[A-Za-z0-9]", t) else ""


def is_english_line(text: str) -> bool:
    """這段譯文是英文（可以念）：有英文字、中日韓字不到三成。"""
    t = (text or "").strip()
    letters = len(re.findall(r"[A-Za-z]", t))
    cjk = len(re.findall(r"[぀-ヿ㐀-鿿가-힯]", t))
    return letters >= 2 and cjk <= 0.3 * max(1, letters)


# ---------------------------------------------------------------- 語音包


class VoicePack:
    """Kokoro 語音包的下載、驗證、解壓與狀態（跟 AI 離線翻譯的 hymt3 同一套作法）。"""

    def __init__(self, base_dir: Path) -> None:
        self.dir = Path(base_dir) / VOICE_PACK_ID
        self.manifest_path = self.dir / "manifest.json"

    @property
    def model_path(self) -> Path:
        return self.dir / MODEL.name

    @property
    def voices_path(self) -> Path:
        return self.dir / VOICES.name

    @property
    def espeak_dir(self) -> Path:
        return self.dir / "espeak"

    def manifest(self) -> dict:
        try:
            return json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def usable(self) -> bool:
        """v4.0.10：裝好而且使用者沒有停用。要不要拿來念一律問這個；is_installed 只看檔案在不在。"""
        return self.is_installed() and not self.switched_off()

    def switched_off(self) -> bool:
        return pack_switch.is_off(VOICE_PACK_ID, self.dir.parent)

    def is_installed(self) -> bool:
        m = self.manifest()
        if m.get("model_sha256") != MODEL.sha256 or m.get("espeak") != ESPEAK.name:
            return False
        return (self.model_path.is_file() and self.model_path.stat().st_size == MODEL.size
                and self.voices_path.is_file() and self.voices_path.stat().st_size == VOICES.size
                and (self.espeak_dir / "espeak-ng.dll").is_file()
                and (self.espeak_dir / "espeak-ng-data" / "phontab").is_file())

    @staticmethod
    def download_mb() -> float:
        return sum(a.size for a in ARTIFACTS) / (1024 * 1024)

    def disk_mb(self) -> float:
        if not self.dir.is_dir():
            return 0.0
        return sum(p.stat().st_size for p in self.dir.rglob("*") if p.is_file()) / (1024 * 1024)

    def install(self, on_progress: Callable[[float, str], None], cancel: threading.Event, client=None) -> None:
        """下載＋驗證＋解壓。可續傳（.part）；任何一個檔案 SHA256 不符就整個失敗、不留下半套。"""
        import httpx

        from .local_mt import HymtEngine

        self.dir.mkdir(parents=True, exist_ok=True)
        dl_dir = self.dir / ".download"
        dl_dir.mkdir(exist_ok=True)
        total = sum(a.size for a in ARTIFACTS)
        done_before = 0
        own = client is None
        cli = client or httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0), follow_redirects=True)
        try:
            for a in ARTIFACTS:
                dest = (dl_dir if a is ESPEAK else self.dir) / a.name
                if not (dest.is_file() and dest.stat().st_size == a.size):
                    HymtEngine._download(cli, a, dest, lambda got, base=done_before: on_progress(
                        min(0.97, (base + got) / total),
                        f"下載中 {int(min(0.97, (base + got) / total) * 100)}%（{(base + got) / 1048576:.0f} / {total / 1048576:.0f} MB）"),
                        cancel)
                on_progress(min(0.97, (done_before + a.size) / total), f"驗證檔案 {a.name[:28]}…")
                if sha256_file(dest, cancel) != a.sha256:
                    dest.unlink(missing_ok=True)
                    raise RuntimeError(f"檔案驗證失敗（SHA256 不符）：{a.name}")
                done_before += a.size
            on_progress(0.98, "正在解壓縮語音資料…")
            stage = self.dir / ".espeak.new"
            shutil.rmtree(stage, ignore_errors=True)
            stage.mkdir()
            prefix = "espeakng_loader/"
            with zipfile.ZipFile(dl_dir / ESPEAK.name) as zf:
                for info in zf.infolist():
                    nm = info.filename.replace("\\", "/")
                    if not nm.startswith(prefix) or info.is_dir() or ".." in nm:
                        continue
                    rel = nm[len(prefix):]
                    if not (rel == "espeak-ng.dll" or rel.startswith("espeak-ng-data/")):
                        continue
                    out = stage / rel
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, out.open("wb") as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                    if cancel.is_set():
                        raise InterruptedError("已取消下載")
            if not (stage / "espeak-ng.dll").is_file():
                raise RuntimeError("語音資料缺少 espeak-ng.dll")
            shutil.rmtree(self.espeak_dir, ignore_errors=True)
            stage.replace(self.espeak_dir)
            tmp = self.manifest_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"model": MODEL.name, "model_sha256": MODEL.sha256, "espeak": ESPEAK.name,
                                       "installed_at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self.manifest_path)
            shutil.rmtree(dl_dir, ignore_errors=True)
        finally:
            if own:
                cli.close()

    def uninstall(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


# ---------------------------------------------------------------- 文字 → 音標 → 語音


class Espeak:
    """espeak-ng 的最小 ctypes 介面：只用 TextToPhonemes（IPA、含重音），跟 kokoro-onnx 經 phonemizer 得到的一樣。"""

    _lock = threading.Lock()  # espeak-ng 是整個行程共用狀態

    def __init__(self, dll_path: Path, data_dir: Path) -> None:
        self._dll = ctypes.cdll.LoadLibrary(str(dll_path))
        self._dll.espeak_Initialize.restype = ctypes.c_int
        self._dll.espeak_Initialize.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        self._dll.espeak_SetVoiceByName.argtypes = [ctypes.c_char_p]
        self._dll.espeak_TextToPhonemes.restype = ctypes.c_char_p
        self._dll.espeak_TextToPhonemes.argtypes = [ctypes.POINTER(ctypes.c_char_p), ctypes.c_int, ctypes.c_int]
        with self._lock:
            # 0x02 = AUDIO_OUTPUT_SYNCHRONOUS（不開音效裝置）
            if self._dll.espeak_Initialize(0x02, 0, str(data_dir).encode("utf-8"), 0) <= 0:
                raise RuntimeError("espeak-ng 初始化失敗")
        self._voice = ""

    def phonemes(self, text: str, lang: str = "en-us") -> str:
        """一段沒有標點的文字 → IPA。espeak 一次回一個子句，迴圈到文字用完。"""
        out = []
        with self._lock:
            if lang != self._voice:
                if self._dll.espeak_SetVoiceByName(lang.encode("ascii")) != 0:
                    raise RuntimeError(f"espeak-ng 沒有語言 {lang}")
                self._voice = lang
            buf = ctypes.c_char_p(text.encode("utf-8"))
            ptr = ctypes.pointer(buf)
            while ptr.contents.value:
                # textmode 1 = UTF-8；phonememode 0x02 = IPA
                r = self._dll.espeak_TextToPhonemes(ptr, 1, 0x02)
                if r:
                    out.append(r.decode("utf-8", "ignore").strip())
        return _LANG_FLAG_RE.sub("", " ".join(p for p in out if p)).strip()


def phonemize(espeak: Espeak, text: str, lang: str, vocab: dict) -> str:
    """保留標點（phonemizer preserve_punctuation 的作法）：標點之間的文字各自轉音標，標點原樣接回。"""
    parts = _PUNCT_RE.split(text)
    out = ""
    for i, part in enumerate(parts):
        if i % 2:
            mark = part.strip()
            out = out.rstrip() + (" " if part[:1].isspace() and out.strip() else "") + mark
            out += " " if part[-1:].isspace() else ""
        elif part.strip():
            out += espeak.phonemes(part.strip(), lang)
    out = re.sub(r"\s+", " ", out).strip()
    return "".join(ch for ch in out if ch in vocab)


def split_phonemes(ph: str, limit: int = MAX_PHONEMES) -> list:
    """太長就在標點（其次空白）切開，每段不超過模型上限。"""
    chunks = []
    while len(ph) > limit:
        cut = max(ph.rfind(p, 0, limit) for p in ".!?;:,")
        if cut <= 0:
            cut = ph.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit - 1
        chunks.append(ph[:cut + 1].strip())
        ph = ph[cut + 1:].strip()
    if ph:
        chunks.append(ph)
    return chunks


def trim_silence(audio: np.ndarray, thresh: float = 0.01, pad_s: float = 0.05) -> np.ndarray:
    idx = np.flatnonzero(np.abs(audio) > thresh)
    if idx.size == 0:
        return audio[:0]
    pad = int(pad_s * SAMPLE_RATE)
    return audio[max(0, idx[0] - pad): idx[-1] + pad]


class KokoroTts:
    """Kokoro-82M ONNX 推論（CPU）。第一次念時才載入（約 1–2 秒），之後每句約為語音長度的一半時間。"""

    def __init__(self, pack: VoicePack, threads: int = 0) -> None:
        import onnxruntime as ort

        self._vocab = json.loads(_VOCAB_PATH.read_text(encoding="utf-8"))
        self._espeak = Espeak(pack.espeak_dir / "espeak-ng.dll", pack.espeak_dir / "espeak-ng-data")
        opts = ort.SessionOptions()
        if threads > 0:
            opts.intra_op_num_threads = threads
        opts.log_severity_level = 3
        self._sess = ort.InferenceSession(str(pack.model_path), sess_options=opts, providers=["CPUExecutionProvider"])
        ins = {i.name: i for i in self._sess.get_inputs()}
        self._tok_name = "input_ids" if "input_ids" in ins else "tokens"
        self._speed_int = "int" in (ins.get("speed").type if "speed" in ins else "")
        with np.load(str(pack.voices_path)) as npz:
            self._voices = {v: npz[v] for v, _n, _l in VOICE_CHOICES if v in npz.files}
        self._lock = threading.Lock()

    def phonemes(self, text: str, voice: str = DEFAULT_VOICE) -> str:
        return phonemize(self._espeak, text, voice_lang(voice), self._vocab)

    def synth(self, text: str, voice: str = DEFAULT_VOICE, speed: float = 1.0) -> np.ndarray:
        """英文 → 24 kHz float32 單聲道。"""
        style_all = self._voices.get(voice) if voice in self._voices else self._voices[DEFAULT_VOICE]
        ph = self.phonemes(text, voice)
        pieces = []
        for chunk in split_phonemes(ph):
            tokens = [self._vocab[c] for c in chunk if c in self._vocab]
            if not tokens:
                continue
            style = style_all[min(len(tokens), len(style_all)) - 1]
            speed_v = np.array([max(1, round(speed))], dtype=np.int32) if self._speed_int else np.array([speed], dtype=np.float32)
            with self._lock:
                out = self._sess.run(None, {self._tok_name: np.array([[0, *tokens, 0]], dtype=np.int64),
                                            "style": np.asarray(style, dtype=np.float32), "speed": speed_v})
            pieces.append(trim_silence(np.asarray(out[0], dtype=np.float32).ravel()))
            pieces.append(np.zeros(int(0.12 * SAMPLE_RATE), dtype=np.float32))
        if not pieces:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(pieces[:-1]) if len(pieces) > 1 else pieces[0]


def resample(audio: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or audio.size == 0:
        return audio.astype(np.float32, copy=False)
    n = int(round(audio.size * dst / src))
    return np.interp(np.linspace(0, audio.size - 1, n), np.arange(audio.size), audio).astype(np.float32)


# ---------------------------------------------------------------- 聲音輸出

_COM = threading.local()


def _co_init() -> None:
    """開 WASAPI 串流的執行緒要先初始化 COM：PortAudio 只在第一個 Pa_Initialize 的執行緒做，
    其他執行緒（念句子的背景執行緒）沒做就會「Unanticipated host error」（實機測到）。每個執行緒做一次。"""
    if getattr(_COM, "done", False):
        return
    _COM.done = True
    try:
        ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED；已初始化過也沒關係
    except Exception:  # noqa: BLE001 — 非 Windows
        pass


def _wasapi_devices(p, pa) -> tuple:
    """(輸出裝置清單, 輸入裝置清單, 預設輸出, 預設輸入)；每項 (index, name, rate, channels)。"""
    info = p.get_host_api_info_by_type(pa.paWASAPI)
    outs, ins = [], []
    for i in range(p.get_device_count()):
        d = p.get_device_info_by_index(i)
        if d.get("hostApi") != info["index"] or d.get("isLoopbackDevice"):
            continue
        item = (i, str(d.get("name", "")), int(d.get("defaultSampleRate", 48000)))
        if int(d.get("maxOutputChannels", 0)) > 0:
            outs.append(item + (min(2, int(d["maxOutputChannels"])),))
        if int(d.get("maxInputChannels", 0)) > 0:
            ins.append(item + (max(1, int(d["maxInputChannels"])),))
    return outs, ins, info.get("defaultOutputDevice", -1), info.get("defaultInputDevice", -1)


def find_cable(outs) -> Optional[tuple]:
    return next((d for d in outs if d[1].startswith(CABLE_PLAYBACK)), None)


def cable_installed() -> bool:
    """有沒有裝 VB-CABLE（看得到「CABLE Input」播放裝置）。"""
    try:
        import pyaudiowpatch as pa

        from .audio_capture import _GATE

        p = _GATE.new_pa(pa)
        try:
            with _GATE.pa_lock:
                outs, _i, _do, _di = _wasapi_devices(p, pa)
            return find_cable(outs) is not None
        finally:
            _GATE.release_pa(p)
    except Exception:
        _log.exception("VB-CABLE detection failed")
        return False


class VoiceRouter:
    """把語音片段送到 CABLE Input（並把真麥克風轉送過去）或喇叭。

    在 audio_capture._GATE 註冊：裝置變更要求重新列舉時（_reopen／_wake），工作執行緒關掉串流再重開。
    """

    def __init__(self, mic_name: Callable[[], str] = lambda: "", passthrough: bool = True,
                 on_status: Callable[[str], None] = lambda s: None) -> None:
        self._mic_name = mic_name
        self.passthrough = passthrough
        self.mic_allowed: Callable[[], bool] = lambda: True  # v3.52 按住說話開著時不轉送真麥克風
        self._on_status = on_status
        self._reopen = threading.Event()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._clip: Optional[np.ndarray] = None
        self._clip_pos = 0
        self._clip_done = threading.Event()
        self._clip_done.set()
        self._mic_buf: collections.deque = collections.deque()
        self._mic_len = 0
        self.out_rate = 48000
        self.out_channels = 2
        self.mode = ""  # "cable" | "speaker" | ""（還沒開）
        self.avoid_cable = False  # v3.68 生詞本念發音：只念給自己聽，預設播放裝置是 CABLE Input 時改用別的喇叭
        self.device_name = ""
        self._thread: Optional[threading.Thread] = None

    # -- 生命週期
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        from .audio_capture import _GATE

        self._stop.clear()
        _GATE.register(self)
        self._thread = threading.Thread(target=self._run, name="voice-out", daemon=True)
        self._thread.start()

    def reopen(self) -> None:
        """設定變了（例如麥克風轉送開關）：關掉串流重開。"""
        self._reopen.set()
        self._wake.set()

    def stop(self) -> None:
        from .audio_capture import _GATE

        self._stop.set()
        self._wake.set()
        self._clip_done.set()
        if self._thread:
            self._thread.join(timeout=3)
        self._thread = None
        _GATE.unregister(self)

    # -- PortAudio callbacks
    def _mic_cb(self, in_data, frame_count, time_info, status, ch=1, rate=48000):
        import pyaudiowpatch as pa

        if in_data and self.passthrough and self.mode == "cable" and self.mic_allowed():
            arr = np.frombuffer(in_data, dtype=np.float32)
            if ch > 1:
                arr = arr.reshape(-1, ch).mean(axis=1)
            arr = resample(arr, rate, self.out_rate)
            with self._lock:
                self._mic_buf.append(arr)
                self._mic_len += arr.size
                limit = int(MIC_BUFFER_MAX_S * self.out_rate)
                while self._mic_len > limit and self._mic_buf:
                    self._mic_len -= self._mic_buf.popleft().size
        return (None, pa.paContinue)

    def _take_mic(self, n: int) -> np.ndarray:
        out = np.zeros(n, dtype=np.float32)
        filled = 0
        with self._lock:
            while filled < n and self._mic_buf:
                head = self._mic_buf[0]
                take = min(n - filled, head.size)
                out[filled:filled + take] = head[:take]
                filled += take
                if take == head.size:
                    self._mic_buf.popleft()
                else:
                    self._mic_buf[0] = head[take:]
                self._mic_len -= take
        return out

    def _out_cb(self, in_data, frame_count, time_info, status):
        import pyaudiowpatch as pa

        clip = self._clip
        if clip is not None:
            seg = clip[self._clip_pos:self._clip_pos + frame_count]
            self._clip_pos += seg.size
            mono = np.zeros(frame_count, dtype=np.float32)
            mono[:seg.size] = seg
            if self._clip_pos >= clip.size:
                self._clip = None
                self._clip_done.set()
            self._take_mic(frame_count)  # 念的時候丟掉麥克風（對方只聽到語音），也不讓轉送延遲累積
        else:
            mono = self._take_mic(frame_count)
        data = np.repeat(mono, self.out_channels) if self.out_channels > 1 else mono
        return (data.astype(np.float32).tobytes(), pa.paContinue)

    # -- 主迴圈：開串流、等事件（裝置變更／停止）
    def _run(self) -> None:
        import pyaudiowpatch as pa

        from .audio_capture import _GATE

        _co_init()
        while not self._stop.is_set():
            _GATE.wait_ready(self._stop)
            if self._stop.is_set():
                break
            self._wake.clear()
            self._reopen.clear()
            p = _GATE.new_pa(pa)
            streams = []
            try:
                with _GATE.pa_lock:
                    outs, ins, def_out, def_in = _wasapi_devices(p, pa)
                    cable = find_cable(outs)
                    if cable is not None:
                        self.mode, dev = "cable", cable
                    else:
                        self.mode = "speaker"
                        dev = next((d for d in outs if d[0] == def_out), outs[0] if outs else None)
                    if dev is None:
                        self.mode = ""
                        self._on_status("念給對方聽：找不到播放裝置")
                    elif self.mode == "speaker":
                        # 喇叭：平常不開串流（一直開著的播放串流會讓 Windows 不進睡眠），念的時候 play() 才開
                        self.out_rate, self.out_channels, self.device_name = dev[2], dev[3], dev[1]
                        _log.info("Voice out: no VB-CABLE, speaker mode (%s)", dev[1][:40])
                    else:
                        self.out_rate, self.out_channels, self.device_name = dev[2], dev[3], dev[1]
                        s = p.open(format=pa.paFloat32, channels=self.out_channels, rate=self.out_rate, output=True,
                                   output_device_index=dev[0], frames_per_buffer=int(self.out_rate * 0.02),
                                   stream_callback=self._out_cb)
                        streams.append(s)
                        if self.mode == "cable" and self.passthrough:
                            want = (self._mic_name() or "").strip()
                            real = [d for d in ins if not d[1].startswith(CABLE_RECORDING)]
                            mic = next((d for d in real if want and d[1].startswith(want)), None) \
                                or next((d for d in real if d[0] == def_in), real[0] if real else None)
                            if mic is not None:
                                ms = p.open(format=pa.paFloat32, channels=mic[3], rate=mic[2], input=True,
                                            input_device_index=mic[0], frames_per_buffer=int(mic[2] * 0.02),
                                            stream_callback=lambda a, b, c, d, ch=mic[3], r=mic[2]: self._mic_cb(a, b, c, d, ch, r))
                                streams.append(ms)
                                _log.info("Voice out: mic passthrough from %s", mic[1][:40])
                        for s in streams:
                            s.start_stream()
                        _log.info("Voice out opened: %s (%s, %d Hz)", self.mode, dev[1][:40], self.out_rate)
                # 等到停止或裝置變更（沒有計時輪詢）
                self._wake.wait()
            except Exception as e:
                _log.exception("Voice out stream failed")
                self.mode = ""
                self._on_status(f"念給對方聽：播放裝置打不開（{type(e).__name__}）")
                self._wake.wait(5.0)  # 打不開時 5 秒後重試一次（或等裝置事件）
            finally:
                with _GATE.pa_lock:
                    for s in streams:
                        try:
                            s.stop_stream()
                            s.close()
                        except Exception:
                            pass
                _GATE.release_pa(p)
                with self._lock:
                    self._mic_buf.clear()
                    self._mic_len = 0

    # -- 播放
    def play(self, audio24k: np.ndarray, wait: bool = True) -> bool:
        """把一段 24 kHz 語音排進輸出；wait=True 等播完。串流沒開就回 False。"""
        if not self.mode:
            return False
        clip = resample(audio24k, SAMPLE_RATE, self.out_rate)
        dur = clip.size / max(1, self.out_rate)
        if self.mode == "speaker":
            _SELF_UNTIL[0] = time.monotonic() + dur + TAIL_GUARD_S + 0.2
        self._clip_done.clear()
        self._clip_pos = 0
        if self.mode == "speaker":
            return self._play_speaker(clip, dur)
        self._clip = clip
        if wait:
            self._clip_done.wait(dur + 2.0)
        return True

    def _play_speaker(self, clip: np.ndarray, dur: float) -> bool:
        """喇叭模式：念的時候才開預設播放裝置，播完（PortAudio stop 會把緩衝播完）就關。"""
        import pyaudiowpatch as pa

        from .audio_capture import _GATE

        _co_init()
        p = _GATE.new_pa(pa)
        stream = None
        try:
            with _GATE.pa_lock:
                outs, _ins, def_out, _di = _wasapi_devices(p, pa)
                dev = next((d for d in outs if d[0] == def_out), outs[0] if outs else None)
                if dev is not None and self.avoid_cable and dev[1].startswith(CABLE_PLAYBACK):
                    dev = next((d for d in outs if not d[1].startswith(CABLE_PLAYBACK)), None)
                if dev is None:
                    return False
                if (dev[2], dev[3]) != (self.out_rate, self.out_channels):
                    self.out_rate, self.out_channels = dev[2], dev[3]
                    clip = resample(clip, int(round(clip.size / max(dur, 1e-6))), self.out_rate)
                self._clip = clip
                stream = p.open(format=pa.paFloat32, channels=self.out_channels, rate=self.out_rate, output=True,
                                output_device_index=dev[0], frames_per_buffer=int(self.out_rate * 0.02),
                                stream_callback=self._out_cb)
                stream.start_stream()
            self._clip_done.wait(dur + 2.0)
            return True
        finally:
            if stream is not None:
                with _GATE.pa_lock:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass
            _GATE.release_pa(p)
            self._clip = None
            self._clip_done.set()
            _SELF_UNTIL[0] = time.monotonic() + TAIL_GUARD_S

    def cancel(self) -> None:
        self._clip = None
        self._clip_done.set()
        _SELF_UNTIL[0] = 0.0

    def is_playing(self) -> bool:
        return not self._clip_done.is_set()


def speaker_only_router() -> "VoiceRouter":
    """v3.68 生詞本念單字和例句：只從自己的喇叭念（不開 CABLE、不轉送麥克風、不註冊裝置事件），念完就關裝置。

    不能用「念給對方聽」那條路：有 VB-CABLE 時那條路念到 Teams 的麥克風，開會中的人會聽到。
    """
    r = VoiceRouter(passthrough=False)
    r.mode = "speaker"
    r.avoid_cable = True
    return r


class VoiceSpeaker:
    """念句子的佇列：一次一句，新的「念最新一句」會蓋過還沒念的。合成與播放都在背景執行緒。"""

    def __init__(self, pack: VoicePack, router: VoiceRouter,
                 on_state: Callable[[str, str], None] = lambda state, detail: None,
                 tts_factory: Optional[Callable[[], object]] = None) -> None:
        self.pack = pack
        self.router = router
        self._on_state = on_state
        self._factory = tts_factory or (lambda: KokoroTts(pack))
        self._tts = None
        self._q: queue.Queue = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self.voice = DEFAULT_VOICE
        self.speed = 1.0
        self.last_error = ""
        self.spoken = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="voice-speak", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.router.cancel()
        self._q.put(None)
        if self._thread:
            self._thread.join(timeout=3)
        self._thread = None

    def say(self, text: str, replace: bool = True) -> bool:
        t = speakable_text(text)
        if not t:
            return False
        if replace:
            try:
                while True:
                    self._q.get_nowait()
            except queue.Empty:
                pass
        self._q.put(t)
        return True

    def _run(self) -> None:
        while True:
            text = self._q.get()
            if text is None:
                return
            try:
                if self._tts is None:
                    self._on_state("loading", "")
                    self._tts = self._factory()
                self._on_state("synth", text)
                t0 = time.perf_counter()
                audio = self._tts.synth(text, self.voice, self.speed)
                _log.info("Voice out: synthesized %.1f s of speech in %.2f s", audio.size / SAMPLE_RATE,
                          time.perf_counter() - t0)
                if audio.size == 0:
                    self._on_state("idle", "")
                    continue
                self._on_state("playing", text)
                if not self.router.play(audio, wait=True):
                    self.last_error = "no_device"
                    self._on_state("error", "no_device")
                    continue
                self.spoken += 1
                self._on_state("idle", "")
            except Exception as e:
                _log.exception("Voice out failed")
                self.last_error = type(e).__name__
                self._tts = None if isinstance(e, (OSError, RuntimeError)) else self._tts
                self._on_state("error", type(e).__name__)
