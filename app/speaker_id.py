from __future__ import annotations

import math
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from . import perf
from .config import BUNDLE_DIR
from .diagnostics import get_logger

_log = get_logger("tlt.speaker")

SAMPLE_RATE = 16000
SPEAKER_PALETTE = (
    "#4EA3FF",
    "#3CE396",
    "#FFB84D",
    "#C97BFF",
    "#FF6E7A",
    "#4DDCE6",
    "#D9E052",
    "#FF8FB8",
)

# v3.11：語者合併
# 名字來源可信（Teams 即時字幕／正在說話）時，同一個名字出現在兩個聲紋叢集 → 視為同一人。
# 字幕偶爾配錯人（AMI 實測：10% 配錯時舊規則「累積 2 票就併」把 4 人併成 1 人），所以：
#   這個名字要是本語者字幕票的多數（≥ NAME_MERGE_VOTES 票且 ≥ NAME_MERGE_SHARE），也要是對方的主要名字；
#   或本語者是剛拆出來的小叢集（≤ NAME_MERGE_YOUNG 句、只收過這個名字）且聲音不算太遠（≥ NAME_MERGE_MIN_SIM）。
NAME_SOURCES = ("live_captions", "active_speaker")
# v3.25 影片名牌：同一位講者至少幾句話「說話時畫面上有這個名牌」才填；而且要是其他名牌加起來的 3 倍以上
# （旁白講話時畫面上會輪流出現很多人的名牌，不能把旁白填成其中一位）
CARD_BIND_VOTES = 2
CARD_DOMINANCE = 3
CARD_SOURCE = "name_card"
NAME_MERGE_VOTES = 2
NAME_MERGE_SHARE = 0.6  # 該名字須占這位語者字幕名字票數的多數（字幕偶爾配錯人，不能只看票數）
NAME_MERGE_YOUNG = 4  # 只有剛被拆出來的小語者（≤ 這麼多句）才可憑一次同名＋聲音相近就合併
NAME_MERGE_MIN_SIM = 0.30
# 沒有名字時：兩個叢集的中心越講越像（同一人前期被拆成兩個）→ 自動合併。兩邊都要有足夠句數，中心才穩。
VOICE_MERGE_SIM = 0.75  # AMI 實測：0.62～0.71 曾把兩位不同的人併在一起（同場地遠端混音聲紋偏像），0.75 無誤併
VOICE_MERGE_MIN_SAMPLES = 3
MIN_PEEK_EMBED_S = 1.0  # v3.15：interim 短於這個長度不算聲紋，直接沿用上一位講者（省 CPU）
MAX_REMOTE_SPEAKERS = 12
RETIRED_GROUPS_MAX = 8  # v3.27（#53）：記住最近幾部影片各自的講者，回到同一部時找回來
# 開新語者所需的最短句長（秒）：會議／影片。太短的句子聲紋不穩，容易多出只講一兩句的假語者。
MIN_NEW_SPEAKER_S = 1.25
MIN_NEW_SPEAKER_MEDIA_S = 1.60
# 小語者回收：只有 ≤ SMALL_CLUSTER_SAMPLES 句、之後連續 SMALL_STALE_UTTS 句都沒再出現、也沒有名字的語者，
# 聲音與某位語者相似度 ≥ SMALL_ABSORB_SIM 就併過去（None = 關閉）。
SMALL_CLUSTER_SAMPLES = 2
SMALL_STALE_UTTS = 8
SMALL_ABSORB_SIM: Optional[float] = 0.30  # AMI 4 場：中靈敏度歸對語音 69.6% → 75.0%，語者數 48 → 37（每場上限 12）
# v3.65：會議的「語者 N」重用被併掉的號碼（False = 3.64：號碼一路往上加）
REUSE_LABELS = True
# v3.65：靈敏度「低／中」的會議：開新語者要 ≥ 1.6 秒的句子（同影片）、小語者 4 句沒再出現就回收。
# AMI 4 場（3.64 的切句）：中靈敏度 有字幕名字 多編出 10 → 3 位、錯合併 178 → 146、歸對 77.6% → 82.5%；
# 沒名字 24 → 20、96 → 76、72.2% → 75.1%；低靈敏度也都變好。高靈敏度沒名字時錯合併的語音變多（5.8% → 8.7%），
# 而且選「高」就是要多分人，所以高維持 3.64。None = 3.64。
CALM_SENSITIVITIES: Optional[Tuple[str, ...]] = ("low", "medium")
MIN_NEW_SPEAKER_CALM_S = 1.60
SMALL_STALE_CALM_UTTS = 4

# (split_cos, fast_split_cos, cluster_match_cos)
_SENSITIVITY_PRESETS: Dict[str, Tuple[float, float, float]] = {
    "low": (0.34, 0.21, 0.38),
    "medium": (0.44, 0.28, 0.45),
    "high": (0.54, 0.38, 0.52),
}


def _build_mel_banks(
    num_bins: int = 80,
    num_fft: int = 512,
    sr: int = SAMPLE_RATE,
    low_freq: float = 20.0,
    high_freq: float = 8000.0,
) -> np.ndarray:
    mel_low = 1127.0 * math.log(1.0 + low_freq / 700.0)
    mel_high = 1127.0 * math.log(1.0 + high_freq / 700.0)
    mel_delta = (mel_high - mel_low) / (num_bins + 1)
    fft_bin_width = sr / num_fft
    num_fft_bins = num_fft // 2 + 1
    bins = np.zeros((num_bins, num_fft_bins), dtype=np.float32)
    freqs = np.arange(num_fft_bins, dtype=np.float32) * fft_bin_width
    freqs_mel = 1127.0 * np.log(1.0 + freqs / 700.0)
    for m in range(num_bins):
        left_mel = mel_low + m * mel_delta
        center_mel = mel_low + (m + 1) * mel_delta
        right_mel = mel_low + (m + 2) * mel_delta
        up = (freqs_mel - left_mel) / (center_mel - left_mel)
        down = (right_mel - freqs_mel) / (right_mel - center_mel)
        bins[m] = np.maximum(0.0, np.minimum(up, down))
    return bins


_MEL_BANK = _build_mel_banks()
_POVEY_WIN = np.power(0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(400) / 399.0), 0.85).astype(np.float32)


def extract_fbank_80(audio_16k: np.ndarray) -> np.ndarray:
    """萃取符合 3D-Speaker / Kaldi 規格之 80 維 Log-Mel FBank 特徵 (global-mean CMVN)。"""
    x = audio_16k.astype(np.float32, copy=False)
    win_len, hop = 400, 160
    if len(x) < win_len:
        x = np.pad(x, (0, win_len - len(x)))
    num_frames = 1 + (len(x) - win_len) // hop
    idx = np.arange(win_len)[None, :] + (np.arange(num_frames) * hop)[:, None]
    frames = x[idx].copy()
    frames -= frames.mean(axis=1, keepdims=True)
    first = frames[:, :1] * (1.0 - 0.97)
    rest = frames[:, 1:] - 0.97 * frames[:, :-1]
    frames = np.concatenate([first, rest], axis=1)
    frames *= _POVEY_WIN[None, :]
    spec = np.fft.rfft(frames, n=512, axis=1)
    power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
    mel = power @ _MEL_BANK.T
    log_mel = np.log(np.maximum(mel, 1.1920929e-07)).astype(np.float32)
    log_mel -= log_mel.mean(axis=0, keepdims=True)
    return log_mel


def _trim_silence(audio_16k: np.ndarray, rms_thresh: float = 0.008) -> np.ndarray:
    """只保留具說話能量的片段以確保聲紋特徵穩定。"""
    step = 160
    n = len(audio_16k)
    if n < step * 3:
        return audio_16k
    usable = (n // step) * step
    blocks = audio_16k[:usable].reshape(-1, step)
    rms = np.sqrt(np.mean(blocks * blocks, axis=1))
    mask = rms >= rms_thresh
    if not np.any(mask):
        return np.empty(0, dtype=np.float32)
    return blocks[mask].reshape(-1)


class VoiceprintEncoder:
    """使用輕量化 3D-Speaker CAM++ ONNX 模型計算 192 維說話者聲紋向量（執行緒安全）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session = None
        self._input_name = "x"
        self._backend_name = "未載入"

    @property
    def backend_name(self) -> str:
        return self._backend_name

    @staticmethod
    def _find_model_path() -> Optional[Path]:
        candidates = [
            BUNDLE_DIR / "app" / "models" / "campplus_sv_zh_en.onnx",
            BUNDLE_DIR / "_internal" / "app" / "models" / "campplus_sv_zh_en.onnx",
            Path(__file__).resolve().parent / "models" / "campplus_sv_zh_en.onnx",
        ]
        for p in candidates:
            if p.is_file() and p.stat().st_size > 100_000:
                return p
        return None

    def ensure_loaded(self) -> bool:
        with self._lock:
            if self._session is not None:
                return True
            model_path = self._find_model_path()
            if model_path is None:
                self._backend_name = "頻譜聲紋備援"
                _log.warning("Speaker ONNX model not found; using spectral fallback.")
                return False
            try:
                import onnxruntime as ort

                opts = ort.SessionOptions()
                opts.intra_op_num_threads = perf.active_plan().speaker
                opts.inter_op_num_threads = 1
                sess = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
                self._session = sess
                self._input_name = sess.get_inputs()[0].name
                self._backend_name = "CAM++ ONNX"
                _log.info("Loaded speaker embedding model: %s", model_path.name)
                return True
            except Exception as exc:
                self._backend_name = "頻譜聲紋備援"
                _log.warning("Failed loading CAM++ ONNX model: %s", exc)
                return False

    def embed(self, audio_16k: np.ndarray, strip_silence: bool = True) -> Optional[np.ndarray]:
        if audio_16k is None or len(audio_16k) < int(0.32 * SAMPLE_RATE):
            return None
        voiced = _trim_silence(audio_16k) if strip_silence else audio_16k
        if len(voiced) < int(0.32 * SAMPLE_RATE):
            if len(audio_16k) >= int(0.35 * SAMPLE_RATE) and float(np.sqrt(np.mean(audio_16k * audio_16k))) >= 0.005:
                voiced = audio_16k
            else:
                return None

        # 上限取 4.2 秒以控制單句延遲在數十毫秒內
        max_samples = int(4.2 * SAMPLE_RATE)
        if len(voiced) > max_samples:
            voiced = voiced[:max_samples]

        if self._session is None:
            self.ensure_loaded()

        feats = extract_fbank_80(voiced)
        with self._lock:
            sess = self._session
            in_name = self._input_name

        if sess is not None:
            vec = sess.run(None, {in_name: feats[None, :, :]})[0].reshape(-1).astype(np.float32)
        else:
            # 備援頻譜特徵（統計量與跨帶對比，總長 160 維）
            mean_v = feats.mean(axis=0)
            std_v = feats.std(axis=0)
            vec = np.concatenate([mean_v, std_v]).astype(np.float32)

        norm = float(np.linalg.norm(vec))
        if norm <= 1e-8 or not np.isfinite(norm):
            return None
        return (vec / norm).astype(np.float32)


# v4.0（#107）：換人先當「疑似」，切點之後再聽 SPLIT_VERIFY_FRAMES 個音框（約 1.6 秒），拿切點前整段跟切點後整段比聲紋，
# 真的不像才切。以前只看尾端 0.8 秒，中文單人連續講話在「高」每分鐘誤切 16.8 次（真實會議 17 次以上），
# 句子被切碎、預覽出現過的字定稿不見。門檻是相似度：大於等於就當成同一個人（實測見 tests/test_split_verify.py 開頭）。
SPLIT_VERIFY_FRAMES = 50
SPLIT_SAME_COS: Dict[str, float] = {"low": 0.36, "medium": 0.42, "high": 0.48}
SPLIT_EARLY_FRAMES = 26  # 切點之後約 0.8 秒就非常不像（< SPLIT_EARLY_COS）→ 不用再等，馬上切（快速搶話）
SPLIT_EARLY_COS = 0.20
SPLIT_SHORT_SIDE = 38  # 切點的前面或後面不到約 1.2 秒：聲紋不準，要非常不像（< SPLIT_EARLY_COS）才切
SPLIT_MIN_TAIL_FRAMES = 14  # 句子先結束了：切點之後至少要有這麼長（約 0.45 秒）才判斷得出是不是別人


class SpeakerChangeDetector:
    """
    在語者連續發言期間監測即時聲紋變化：
    當新說話人接話（無明顯靜音停頓）時，找出最佳能量低谷邊界並回報斷點，
    讓系統如同偵測到停頓般立即定稿並翻譯前一位講者的句子。
    """

    def __init__(self, encoder: VoiceprintEncoder) -> None:
        self._encoder = encoder
        self._anchor_emb: Optional[np.ndarray] = None
        self._anchor_frozen = False
        self._probes_since_check = 0
        self._low_hits = 0
        self._anchor_skip_frames = 0
        self._pending_cut = 0  # 疑似換人的切點（音框索引）；0 = 沒有
        self._pending_same_cos = SPLIT_SAME_COS["medium"]
        self.splits_rejected = 0  # 再聽一下發現是同一個人、沒有切的次數

    def reset(self) -> None:
        self._pending_cut = 0
        self._anchor_emb = None
        self._anchor_frozen = False
        self._probes_since_check = 0
        self._low_hits = 0
        self._anchor_skip_frames = 0

    @property
    def anchor_embedding(self) -> Optional[np.ndarray]:
        return self._anchor_emb

    def seed_after_split(self, remaining_frames: List[np.ndarray]) -> None:
        # 保留已說出之新語者開頭片段，並在計算新基準聲紋時略過前 10 幀可能重疊的尾音，避免混入前一位說話者特徵
        self.reset()
        self._anchor_skip_frames = min(len(remaining_frames), 10)

    def step(
        self,
        speech_frames: List[np.ndarray],
        is_speech_flags: List[bool],
        sensitivity: str = "medium",
        source_kind: str = "meeting",
    ) -> Optional[Tuple[int, Optional[np.ndarray]]]:
        total = len(speech_frames)
        self._probes_since_check += 1
        if self._pending_cut:
            after_n = total - self._pending_cut
            if after_n < SPLIT_VERIFY_FRAMES:
                if self._pending_cut < SPLIT_SHORT_SIDE or after_n < SPLIT_EARLY_FRAMES or (after_n - SPLIT_EARLY_FRAMES) % 7:
                    return None
                sim = self._cut_similarity(speech_frames, self._pending_cut)
                if sim is None or sim >= SPLIT_EARLY_COS:
                    return None
            return self.settle(speech_frames)
        split_cos, fast_cos, _ = _SENSITIVITY_PRESETS.get(sensitivity, _SENSITIVITY_PRESETS["medium"])
        if source_kind in ("media_host", "general_app"):
            # 影片／單人頻道講者情緒語氣起伏大，門檻收緊至僅明確換人時才主動切斷
            split_cos = min(split_cos, 0.27 if sensitivity == "low" else (0.32 if sensitivity == "medium" else 0.42))
            fast_cos = min(fast_cos, 0.19)

        # 1) 建立／補強當前發聲主講者聲紋基準
        anc_start = min(total, self._anchor_skip_frames)
        voiced_after_skip = sum(1 for f in is_speech_flags[anc_start:] if f)
        if self._anchor_emb is None:
            if voiced_after_skip >= 28 and (total - anc_start) >= 34:  # ~1.1s 乾淨語音
                anc = self._encoder.embed(np.concatenate(speech_frames[anc_start:]))
                if anc is not None:
                    self._anchor_emb = anc
                    self._probes_since_check = 0
            return None

        if not self._anchor_frozen and total in (anc_start + 54, anc_start + 70):
            chunk_end = min(total, anc_start + 64)
            mid_emb = self._encoder.embed(np.concatenate(speech_frames[anc_start:chunk_end]))
            if mid_emb is not None and float(np.dot(self._anchor_emb, mid_emb)) >= split_cos + 0.14:
                blended = 0.72 * self._anchor_emb + 0.28 * mid_emb
                n = float(np.linalg.norm(blended))
                if n > 1e-8:
                    self._anchor_emb = (blended / n).astype(np.float32)
            if total >= anc_start + 68:
                self._anchor_frozen = True

        # 2) 每隔 ~224ms (7 幀) 取尾端 0.80s 清晰說話區段比對是否換人
        tail_frames = 25  # ~800ms @ 32ms/frame
        if total < anc_start + 52 or self._probes_since_check < 7:
            return None
        self._probes_since_check = 0

        tail_voiced = sum(1 for f in is_speech_flags[-tail_frames:] if f)
        if tail_voiced < 15:
            return None

        tail_audio = np.concatenate(speech_frames[-tail_frames:])
        if float(np.sqrt(np.mean(tail_audio * tail_audio))) < 0.012:
            return None

        tail_emb = self._encoder.embed(tail_audio)
        if tail_emb is None:
            return None

        sim = float(np.dot(self._anchor_emb, tail_emb))
        if sim < split_cos:
            self._low_hits += 1
            if self._low_hits >= 2 or (sim < fast_cos and tail_voiced >= 18):
                self._pending_cut = self._cut_index(speech_frames, is_speech_flags, total)
                self._pending_same_cos = SPLIT_SAME_COS.get(sensitivity, SPLIT_SAME_COS["medium"])
                self._low_hits = 0
        else:
            self._low_hits = 0
        return None

    def _cut_similarity(self, speech_frames: List[np.ndarray], cut: int) -> Optional[float]:
        """切點前整段跟切點後（最多 SPLIT_VERIFY_FRAMES）的聲紋相似度；算不出來回 None。"""
        start = min(self._anchor_skip_frames, max(0, cut - 20))
        before = self._encoder.embed(np.concatenate(speech_frames[start:cut]))
        after = self._encoder.embed(np.concatenate(speech_frames[cut : cut + SPLIT_VERIFY_FRAMES]))
        return None if before is None or after is None else float(np.dot(before, after))

    def settle(self, speech_frames: List[np.ndarray], silence: int = 0) -> Optional[Tuple[int, Optional[np.ndarray]]]:
        """v4.0（#107）：有疑似換人時，用切點前後各自整段的聲紋決定要不要切。
        聽滿 SPLIT_VERIFY_FRAMES 時由 step() 呼叫；句子要先結束（停頓、太長）時由切句器呼叫，有多少音訊就用多少。
        silence：句尾已經安靜幾個音框（不算進新講者講的長度，不然只剩一小段會被當雜音丟掉）。
        聲紋算不出來就不切：少切一次只是兩個人在同一張卡，誤切會把字弄丟。"""
        cut, self._pending_cut = self._pending_cut, 0
        tail = len(speech_frames) - silence - cut
        if not cut or self._anchor_emb is None or tail < SPLIT_MIN_TAIL_FRAMES:
            return None
        sim = self._cut_similarity(speech_frames, cut)
        if sim is None:
            return None
        if sim >= (SPLIT_EARLY_COS if min(cut, tail) < SPLIT_SHORT_SIDE else self._pending_same_cos):
            self.splits_rejected += 1
            self._probes_since_check = 0
            return None
        _log.info("Speaker change split confirmed (sim=%.3f, split_idx=%d/%d, rejected so far %d)", sim, cut, len(speech_frames), self.splits_rejected)
        return cut, self._anchor_emb.copy()

    def _cut_index(self, speech_frames: List[np.ndarray], is_speech_flags: List[bool], total: int) -> int:
        """換人時的切點：在 [total-28 .. total-14]（約 0.45～0.9 秒前）搜尋短時能量最低谷作為乾淨切點。
        v3.14：原本 [total-18 .. total-8] 中位數晚 0.40 秒、58% 切太晚（新講者開頭被併到上一句，
        出現過「Thank you, everyone」→「everyone.」）；AMI 4 場會議 416 次換人（tools\split_bench.py）
        改成這個範圍：中位數 +0.02 秒、太晚 40%、平均誤差 0.64 → 0.53 秒。"""
        target_center = max(22, total - 21)
        lo = max(20, total - 28)
        hi = total - 14
        best_idx = target_center
        if lo < hi:
            energies = [float(np.mean(speech_frames[k] * speech_frames[k])) for k in range(lo, hi + 1)]
            best_idx = lo + int(np.argmin(energies))
        return best_idx


@dataclass
class SpeakerProfile:
    speaker_id: str
    auto_name: str
    color: str
    centroid: Optional[np.ndarray] = None
    exemplars: List[np.ndarray] = field(default_factory=list)
    uia_bound_name: str = ""
    uia_bound_source: str = ""  # v3.9.0：live_captions／active_speaker／chat_peer／media_host
    custom_name: str = ""
    hint_name: str = ""  # v4.0.9（#134）：只從一句很短的字幕猜的名字，只拿來顯示：不算票、不參加合併，有更可靠的名字就讓位
    sample_count: int = 1
    last_seen: float = 0.0
    name_votes: Dict[str, int] = field(default_factory=dict)  # v3.11：可信來源給這個叢集各名字的次數
    card_votes: Dict[str, int] = field(default_factory=dict)  # v3.25：這位講者說話時畫面上出現各名牌的句數（小寫）
    last_utt: int = 0  # v3.11：最後一次被分到的句子序號（小語者回收用）

    @property
    def display_name(self) -> str:
        if self.custom_name:
            return self.custom_name
        if self.uia_bound_name:
            return self.uia_bound_name
        return self.hint_name or self.auto_name

    @property
    def sure_name(self) -> str:
        """不含猜的名字（hint_name）：拿名字找語者時用這個。"""
        return self.custom_name or self.uia_bound_name or self.auto_name

    def max_similarity(self, emb: np.ndarray) -> float:
        best = float(np.dot(self.centroid, emb)) if self.centroid is not None else -1.0
        for ex in self.exemplars:
            s = float(np.dot(ex, emb))
            if s > best:
                best = s
        return best

    def cross_similarity(self, other: "SpeakerProfile") -> float:
        """兩個叢集的聲音相似度：中心對中心（比逐一範例取最大值穩定，不會被單一句誤配拉高）。"""
        if self.centroid is None or other.centroid is None:
            return -1.0
        return float(np.dot(self.centroid, other.centroid))

    def absorb(self, other: "SpeakerProfile") -> None:
        """把另一個叢集併進來：中心依句數加權、保留差異大的範例、名字缺的才繼承。"""
        if other.centroid is not None:
            if self.centroid is None:
                self.centroid = other.centroid
            else:
                w_self = max(1, self.sample_count)
                w_other = max(1, other.sample_count)
                blended = (w_self * self.centroid + w_other * other.centroid) / float(w_self + w_other)
                n = float(np.linalg.norm(blended))
                if n > 1e-8:
                    self.centroid = (blended / n).astype(np.float32)
        for ex in other.exemplars:
            if not self.exemplars or max(float(np.dot(e, ex)) for e in self.exemplars) < 0.86:
                if len(self.exemplars) >= 6:
                    self.exemplars.pop(1)
                self.exemplars.append(ex)
        if not self.custom_name and other.custom_name:
            self.custom_name = other.custom_name
        if not self.uia_bound_name and other.uia_bound_name:
            self.uia_bound_name = other.uia_bound_name
            self.uia_bound_source = other.uia_bound_source
        for nm, v in other.name_votes.items():
            self.name_votes[nm] = self.name_votes.get(nm, 0) + v
        for nm, v in other.card_votes.items():
            self.card_votes[nm] = self.card_votes.get(nm, 0) + v
        self.sample_count += other.sample_count
        self.last_seen = max(self.last_seen, other.last_seen)
        self.last_utt = max(self.last_utt, other.last_utt)

    def names(self) -> List[str]:
        return [n.lower() for n in (self.custom_name, self.uia_bound_name) if n]

    def add_sample(self, emb: Optional[np.ndarray], blend: bool = True) -> None:
        if emb is None:
            return
        if self.centroid is None:
            self.centroid = emb
        elif blend:
            blended = 0.80 * self.centroid + 0.20 * emb
            n = float(np.linalg.norm(blended))
            if n > 1e-8:
                self.centroid = (blended / n).astype(np.float32)
        if not self.exemplars:
            self.exemplars.append(emb)
        else:
            # v3.15 評測過「相似度低於門檻的句子不當樣本」：AMI 預設靈敏度（medium）準確率 0.842→0.828、最差會議 0.744→0.680，
            # 不上（同一人語調變化大的句子正好靠這些樣本認回來）。tools/spk_bench.py --quick，報告 tests/_artifacts/spk_bench/report_q_*.md
            max_ex = max(float(np.dot(ex, emb)) for ex in self.exemplars)
            if max_ex < 0.86:
                if len(self.exemplars) >= 6:
                    self.exemplars.pop(1)
                self.exemplars.append(emb)


class SpeakerRegistry:
    """管理所有說話者聲紋叢集、防止單一講者短句誤拆、與視窗／頻道人名自動綁定及手動改名。"""

    def __init__(self, encoder: VoiceprintEncoder) -> None:
        self._encoder = encoder
        self._lock = threading.Lock()
        self._profiles: Dict[str, SpeakerProfile] = {}
        self._order: List[str] = []
        self._next_idx = 1
        self._last_remote_id: Optional[str] = None
        self._alias: Dict[str, str] = {}  # v3.11：被合併掉的 id → 併入的 id
        self._merge_events: List[Tuple[str, str, str, str, str]] = []  # (src, dst, 名稱, 顏色, 原因)
        self._utt_seq = 0
        self._retired_groups: Dict[str, List[str]] = {}  # v3.27：影片（程式＋標題，只放記憶體）→ 那時的講者 id

    def reset_session(self) -> None:
        with self._lock:
            self._profiles.clear()
            self._order.clear()
            self._next_idx = 1
            self._last_remote_id = None
            self._alias.clear()
            self._merge_events.clear()
            self._utt_seq = 0
            self._retired_groups.clear()

    def switch_media(self, old_key: str, new_key: str) -> Tuple[int, int]:
        """v3.27（#53）：出聲的影片從 old_key 換成 new_key。目前的講者退場、記在 old_key 名下；new_key 是之前看過的 → 那時的講者回來。
        以前只有「退場」：視窗來回切一次，同一個人就變成新的「語者 1」，回到原來的影片也找不回原來那位（實際紀錄：一部影片 20 個「語者 1」）。
        key 只放在記憶體裡比對，不寫紀錄、不存檔。回傳 (退場幾位, 回來幾位)。"""
        with self._lock:
            leaving = [sid for sid in self._order if sid != "mic_self"]
            if old_key and leaving:
                self._retired_groups.pop(old_key, None)
                self._retired_groups[old_key] = leaving
                while len(self._retired_groups) > RETIRED_GROUPS_MAX:
                    self._retired_groups.pop(next(iter(self._retired_groups)))
            back: List[str] = []
            for sid in (self._retired_groups.pop(new_key, []) if new_key else []):
                sid = self._resolve_locked(sid)
                if sid in self._profiles and sid not in back:
                    back.append(sid)
            self._order = [sid for sid in self._order if sid == "mic_self"] + back
            self._last_remote_id = None
            return len(leaving), len(back)

    def retire_remote(self) -> int:
        """v3.20.1：換看另一部影片 → 之前的講者不再拿來比對（避免新影片的人被標成上一部的片名）。
        資料留著（已顯示的字幕卡、逐字稿的名字不變），只是退出比對與講者清單；編號繼續往上（逐字稿的 id 不重複）。"""
        with self._lock:
            n = len([sid for sid in self._order if sid != "mic_self"])
            self._order = [sid for sid in self._order if sid == "mic_self"]
            self._last_remote_id = None
            return n

    # ---- v3.11 合併 ----
    def resolve_id(self, speaker_id: str) -> str:
        with self._lock:
            return self._resolve_locked(speaker_id)

    def _resolve_locked(self, speaker_id: str) -> str:
        seen = 0
        while speaker_id in self._alias and seen < 64:
            speaker_id = self._alias[speaker_id]
            seen += 1
        return speaker_id

    def _merge_locked(self, src: SpeakerProfile, dst: SpeakerProfile, reason: str) -> SpeakerProfile:
        dst.absorb(src)
        self._profiles.pop(src.speaker_id, None)
        if src.speaker_id in self._order:
            self._order.remove(src.speaker_id)
        self._alias[src.speaker_id] = dst.speaker_id
        for k, v in list(self._alias.items()):
            if v == src.speaker_id:
                self._alias[k] = dst.speaker_id
        if self._last_remote_id == src.speaker_id:
            self._last_remote_id = dst.speaker_id
        self._merge_events.append((src.speaker_id, dst.speaker_id, dst.display_name, dst.color, reason))
        _log.info("Speakers merged (%s): %s -> %s (%d samples)", reason, src.speaker_id, dst.speaker_id, dst.sample_count)
        return dst

    def _older_first(self, a: SpeakerProfile, b: SpeakerProfile) -> Tuple[SpeakerProfile, SpeakerProfile]:
        """回傳 (要保留的, 要併掉的)：保留較早出現的（使用者已經習慣它的名字與顏色）。"""
        ia = self._order.index(a.speaker_id) if a.speaker_id in self._order else 1 << 30
        ib = self._order.index(b.speaker_id) if b.speaker_id in self._order else 1 << 30
        return (a, b) if ia <= ib else (b, a)

    def merge_speakers(self, src_id: str, dst_id: str) -> Optional[Tuple[str, str, str]]:
        """手動合併：src 併入 dst（dst 的名字與顏色保留）。回傳 dst 的 (id, 名稱, 顏色)。"""
        with self._lock:
            src_id, dst_id = self._resolve_locked(src_id), self._resolve_locked(dst_id)
            src, dst = self._profiles.get(src_id), self._profiles.get(dst_id)
            if src is None or dst is None or src is dst or "mic_self" in (src_id, dst_id):
                return None
            self._merge_locked(src, dst, "manual")
            return dst.speaker_id, dst.display_name, dst.color

    def take_merge_events(self) -> List[Tuple[str, str, str, str, str]]:
        with self._lock:
            ev, self._merge_events = self._merge_events, []
            return ev

    def _names_conflict(self, a: SpeakerProfile, b: SpeakerProfile) -> bool:
        na, nb = a.names(), b.names()
        return bool(na and nb and not set(na) & set(nb))

    @staticmethod
    def _dominant_name(p: SpeakerProfile) -> str:
        """這位語者「確定」的名字：手動命名優先；否則字幕票數 ≥ NAME_MERGE_VOTES 且占多數者。"""
        if p.custom_name:
            return p.custom_name.lower()
        if not p.name_votes:
            return ""
        name, v = max(p.name_votes.items(), key=lambda kv: kv[1])
        return name if v >= NAME_MERGE_VOTES and v >= NAME_MERGE_SHARE * sum(p.name_votes.values()) else ""

    def _maybe_merge_by_name_locked(self, prof: SpeakerProfile, name: str) -> SpeakerProfile:
        low = name.lower()
        if prof.custom_name and prof.custom_name.lower() != low:
            return prof  # 使用者已手動指定成別人
        mine = self._dominant_name(prof)
        if mine and mine != low:
            return prof  # 這位語者大多數字幕都是別的名字：這次是字幕配錯
        own_votes = prof.name_votes.get(low, 0)
        young = prof.sample_count <= NAME_MERGE_YOUNG and own_votes == sum(prof.name_votes.values())
        for other in [self._profiles[sid] for sid in list(self._order) if sid in self._profiles]:
            if other is prof or other.speaker_id == "mic_self":
                continue
            bound_top = other.uia_bound_name.lower() == low and other.name_votes.get(low, 0) >= max(other.name_votes.values(), default=0)
            if self._dominant_name(other) != low and not (bound_top and not other.custom_name):
                continue
            if mine == low or (young and prof.cross_similarity(other) >= NAME_MERGE_MIN_SIM):
                keep, drop = self._older_first(other, prof)
                return self._merge_locked(drop, keep, "same_name")
        return prof

    def _maybe_merge_by_voice_locked(self, prof: SpeakerProfile) -> SpeakerProfile:
        if prof.sample_count < VOICE_MERGE_MIN_SAMPLES or prof.centroid is None:
            return prof
        best, best_sim = None, VOICE_MERGE_SIM
        for other in [self._profiles[sid] for sid in self._order if sid in self._profiles]:
            if other is prof or other.speaker_id == "mic_self" or other.sample_count < VOICE_MERGE_MIN_SAMPLES:
                continue
            if self._names_conflict(prof, other):
                continue
            sim = prof.cross_similarity(other)
            if sim >= best_sim:
                best, best_sim = other, sim
        if best is None:
            return prof
        keep, drop = self._older_first(best, prof)
        return self._merge_locked(drop, keep, f"voice {best_sim:.2f}")

    @staticmethod
    def _free_label_locked(remote_profiles: List["SpeakerProfile"]) -> int:
        used = set()
        for p in remote_profiles:
            m = re.fullmatch(r"語者 (\d+)", p.auto_name or "")
            if m:
                used.add(int(m.group(1)))
        n = 1
        while n in used:
            n += 1
        return n

    def _absorb_stale_small_locked(self, stale_utts: Optional[int] = None) -> None:
        """只講過一兩句、之後再也沒出現、也沒名字的語者，多半是短句／重疊語音拆出來的假語者：併進聲音最像的語者。"""
        thr = SMALL_ABSORB_SIM
        if thr is None:
            return
        for sid in list(self._order):
            p = self._profiles.get(sid)
            if (p is None or sid == "mic_self" or p.sample_count > SMALL_CLUSTER_SAMPLES or p.custom_name or p.uia_bound_name
                    or p.centroid is None or self._utt_seq - p.last_utt < (SMALL_STALE_UTTS if stale_utts is None else stale_utts)):
                continue
            best, best_sim = None, thr
            for oid in self._order:
                o = self._profiles.get(oid)
                if o is None or o is p or oid == "mic_self" or o.sample_count <= p.sample_count:
                    continue
                sim = o.max_similarity(p.centroid)
                if sim >= best_sim:
                    best, best_sim = o, sim
            if best is not None:
                self._merge_locked(p, best, f"small {best_sim:.2f}")

    def vote_name_card(self, speaker_id: str, name: str) -> Optional[str]:
        """v3.25：這位講者說這句話時，畫面上（只）出現了 name 這張名牌。
        填名字的條件：沒有使用者自己取的名字、沒有會議來源的名字；這個名牌至少 CARD_BIND_VOTES 句、
        是這位講者其他名牌加起來的 CARD_DOMINANCE 倍以上；別的講者沒有這個名字、票數也沒有比較多。
        已經靠名牌填了名字、後來發現他講話時常出現別的名牌（其實是旁白）→ 取消，回到原本的稱呼。
        名字有變回傳新的顯示名稱，沒變回傳 None。"""
        cleaned = (name or "").strip()
        if not cleaned:
            return None
        low = cleaned.lower()
        with self._lock:
            prof = self._profiles.get(self._resolve_locked(speaker_id))
            if prof is None or prof.speaker_id == "mic_self":
                return None
            prof.card_votes[low] = prof.card_votes.get(low, 0) + 1
            before = prof.display_name
            if prof.uia_bound_source == CARD_SOURCE and prof.uia_bound_name:
                cur = prof.uia_bound_name.lower()
                rivals = sum(v for n, v in prof.card_votes.items() if n != cur)
                if prof.card_votes.get(cur, 0) < CARD_DOMINANCE * rivals:
                    prof.uia_bound_name = ""
                    prof.uia_bound_source = ""
            if not prof.uia_bound_name or prof.uia_bound_source == "media_host":
                votes = prof.card_votes[low]
                rivals = sum(v for n, v in prof.card_votes.items() if n != low)
                taken = any(
                    o is not prof and (low in o.names() or o.card_votes.get(low, 0) >= votes)
                    for o in (self._profiles[sid] for sid in self._order if sid in self._profiles)
                )
                if votes >= CARD_BIND_VOTES and votes >= CARD_DOMINANCE * rivals and not taken:
                    prof.uia_bound_name = cleaned
                    prof.uia_bound_source = CARD_SOURCE
            after = prof.display_name
            return after if after != before else None

    def list_profiles(self) -> List[dict]:
        with self._lock:
            return [
                {
                    "speaker_id": p.speaker_id,
                    "display_name": p.display_name,
                    "auto_name": p.auto_name,
                    "uia_bound_name": p.uia_bound_name,
                    "custom_name": p.custom_name,
                    "color": p.color,
                    "sample_count": p.sample_count,
                }
                for sid in self._order
                if (p := self._profiles.get(sid)) is not None
            ]

    def late_caption_name(self, speaker_id: str, name: str) -> Optional[str]:
        """v4.0（#106）：定稿時字幕還沒出來、幾秒內才配到的名字，套到那句的語者身上。
        規則跟定稿當下配到字幕（live_captions）一樣：手動命名過的不動（U1）；記一票；還沒名字就綁上；
        只有標題猜的（chat_peer）或才一兩句的語者才改成字幕的名字；之後照同名合併。不加聲紋樣本（沒有新的聲音）。
        回傳名字有變時的新顯示名稱，否則 None；合併事件照常由 take_merge_events() 取得。"""
        name = (name or "").strip()
        if not name:
            return None
        with self._lock:
            prof = self._profiles.get(self._resolve_locked(speaker_id))
            if prof is None or prof.speaker_id == "mic_self" or prof.custom_name:
                return None
            before = prof.display_name
            low = name.lower()
            prof.name_votes[low] = prof.name_votes.get(low, 0) + 1
            if not prof.uia_bound_name or (prof.uia_bound_name != name and (
                    prof.sample_count <= 2 or prof.uia_bound_source == "chat_peer")):
                if prof.uia_bound_source != CARD_SOURCE or not prof.uia_bound_name:
                    prof.uia_bound_name = name
                    prof.uia_bound_source = "live_captions"
            prof = self._maybe_merge_by_name_locked(prof, name)
            after = prof.display_name
            return after if after != before else None

    def hint_caption_name(self, speaker_id: str, name: str) -> Optional[str]:
        """v4.0.9（#134）：很短的句子（「好。」）從字幕猜到的名字：只給才講過一兩句、還沒有任何名字的語者顯示用。
        短句的聲紋和字幕都可能對錯人，所以不記票、不綁定、不合併；之後長句配到的名字直接蓋過去。回傳新顯示名稱或 None。"""
        name = (name or "").strip()
        with self._lock:
            prof = self._profiles.get(self._resolve_locked(speaker_id))
            if (not name or prof is None or prof.speaker_id == "mic_self" or prof.names() or prof.hint_name
                    or prof.sample_count > 2):
                return None
            prof.hint_name = name
            return prof.display_name

    def assign_custom_name(self, speaker_id: str, new_name: str) -> Optional[str]:
        """手動改名；改成另一位語者已有的名字 = 使用者認定是同一人 → 合併（保留較早出現的那位）。
        合併時可用 take_merge_events() 取得事件。回傳改名後（或併入後）的顯示名稱。"""
        cleaned = (new_name or "").strip()
        with self._lock:
            prof = self._profiles.get(self._resolve_locked(speaker_id))
            if prof is None:
                return None
            prof.custom_name = cleaned
            if cleaned and prof.speaker_id != "mic_self":
                low = cleaned.lower()
                for other in [self._profiles[sid] for sid in list(self._order) if sid in self._profiles]:
                    if other is not prof and other.speaker_id != "mic_self" and low in other.names():
                        keep, drop = self._older_first(other, prof)
                        keep.custom_name = cleaned
                        return self._merge_locked(drop, keep, "renamed_same").display_name
            return prof.display_name

    def peek_speaker(
        self,
        audio_16k: Optional[np.ndarray],
        audio_mode: str,
        uia_name: str = "",
        source_kind: str = "meeting",
        sensitivity: str = "medium",
        enable_diarization: bool = True,
        emb_hint: Optional[np.ndarray] = None,
    ) -> Tuple[str, str, str]:
        """v3.15：即時預覽（interim）只查「像誰」，不新增語者、不加聲紋樣本、不投名字票、不合併。

        interim 是同一句的前半段，以前每次都走 identify_utterance：同一句被當成好幾個樣本、名字票重複計算，
        還會在預覽時新增／合併語者。定稿時才真正更新語者資料。還沒有任何語者時回傳空的（定稿再決定）。
        """
        with self._lock:
            if audio_mode == "microphone":
                prof = self._profiles.get("mic_self")
                return (prof.speaker_id, prof.display_name, prof.color) if prof else ("", "", "#4EA3FF")
            remote = [self._profiles[sid] for sid in self._order if sid != "mic_self" and sid in self._profiles]
            if not remote:
                return "", "", "#4EA3FF"
            last = self._profiles.get(self._last_remote_id or "") or remote[-1]
        emb = emb_hint
        dur_s = (len(audio_16k) / SAMPLE_RATE) if audio_16k is not None else 0.0
        if enable_diarization and emb is None and audio_16k is not None and dur_s >= MIN_PEEK_EMBED_S:
            emb = self._encoder.embed(audio_16k)
        with self._lock:
            best, best_sim = None, -1.0
            if emb is not None:
                for p in remote:
                    sim = p.max_similarity(emb)
                    if sim > best_sim:
                        best, best_sim = p, sim
                _, _, base_match = _SENSITIVITY_PRESETS.get(sensitivity, _SENSITIVITY_PRESETS["medium"])
                if best_sim < base_match:
                    best = None
            if best is None and uia_name:
                low = uia_name.lower()
                best = next((p for p in remote if p.sure_name.lower() == low or p.uia_bound_name.lower() == low), None)
            best = best or last
            return best.speaker_id, best.display_name, best.color

    def identify_utterance(
        self,
        audio_16k: Optional[np.ndarray],
        audio_mode: str,
        mic_label: str = "我 (麥克風)",
        uia_name: str = "",
        uia_source: str = "",
        source_kind: str = "meeting",
        sensitivity: str = "medium",
        enable_diarization: bool = True,
        emb_hint: Optional[np.ndarray] = None,
    ) -> Tuple[str, str, str, bool]:
        """
        辨識該段語音屬於哪位講者，防止單講者短句分裂，並結合聊天／媒體頻道人名。
        回傳：(speaker_id, display_name, color, newly_bound_name)
        """
        now = time.time()
        if audio_mode == "microphone":
            with self._lock:
                prof = self._profiles.get("mic_self")
                if prof is None:
                    prof = SpeakerProfile(
                        speaker_id="mic_self",
                        auto_name=mic_label or "我 (麥克風)",
                        color="#3CE396",
                        last_seen=now,
                    )
                    self._profiles["mic_self"] = prof
                    self._order.insert(0, "mic_self")
                else:
                    prof.auto_name = mic_label or "我 (麥克風)"
                    prof.sample_count += 1
                    prof.last_seen = now
                return prof.speaker_id, prof.display_name, prof.color, False

        dur_s = (len(audio_16k) / SAMPLE_RATE) if audio_16k is not None else 0.0
        emb = emb_hint
        if enable_diarization and emb is None and audio_16k is not None:
            emb = self._encoder.embed(audio_16k)

        _, _, base_match = _SENSITIVITY_PRESETS.get(sensitivity, _SENSITIVITY_PRESETS["medium"])
        is_media = source_kind in ("media_host", "general_app")
        # 影片／廣播來源對單講者提高容錯，避免語調起伏或短句跳出假語者
        match_thresh = (
            (0.25 if sensitivity == "low" else (0.30 if sensitivity == "medium" else 0.36))
            if is_media
            else base_match
        )
        calm = bool(CALM_SENSITIVITIES) and sensitivity in CALM_SENSITIVITIES
        min_new_dur = MIN_NEW_SPEAKER_MEDIA_S if is_media else (max(MIN_NEW_SPEAKER_S, MIN_NEW_SPEAKER_CALM_S) if calm else MIN_NEW_SPEAKER_S)

        with self._lock:
            remote_profiles = [
                self._profiles[sid]
                for sid in self._order
                if sid != "mic_self" and sid in self._profiles
            ]

            best_prof: Optional[SpeakerProfile] = None
            best_sim = -1.0

            if emb is not None and remote_profiles:
                for p in remote_profiles:
                    sim = p.max_similarity(emb)
                    if sim > best_sim:
                        best_sim = sim
                        best_prof = p

            # 若沒有取得明確聲紋，優先沿用同名 UIA 講者或上一位講者
            if best_prof is None and uia_name:
                for p in remote_profiles:
                    if p.sure_name.lower() == uia_name.lower() or p.uia_bound_name.lower() == uia_name.lower():
                        best_prof = p
                        break

            should_create_new = False
            if not remote_profiles:
                should_create_new = True
            elif not enable_diarization:
                best_prof = remote_profiles[0]
            elif emb is not None and best_sim < match_thresh and dur_s >= min_new_dur and len(remote_profiles) < MAX_REMOTE_SPEAKERS:
                should_create_new = True
            elif best_prof is None:
                best_prof = (
                    self._profiles.get(self._last_remote_id or "")
                    or remote_profiles[-1]
                )

            # 短句 (< min_new_dur) 即使相似度偏低也沿用上一位／最相似者，絕不隨便新增語者編號
            if not should_create_new and best_prof is None and remote_profiles:
                best_prof = self._profiles.get(self._last_remote_id or "") or remote_profiles[0]

            if should_create_new:
                idx = self._next_idx
                self._next_idx += 1
                sid = f"spk_{idx}"
                color = SPEAKER_PALETTE[(idx - 1) % len(SPEAKER_PALETTE)]
                # v3.20.1：影片的旁白編號照「這部影片」算（換影片後從頭來，不會一路「旁白 8」）
                pos = len(remote_profiles) + 1
                if is_media and pos >= 2:
                    auto_label = "旁白" if pos == 2 else f"旁白 {pos - 1}"
                elif is_media:
                    auto_label = f"語者 {pos}"
                elif REUSE_LABELS:
                    # v3.65：會議的編號用「目前還在的語者沒用到的最小號碼」。被併掉的語者號碼空出來給下一位，
                    # 4 人的會議不會一路編到「語者 60」（AMI 4 場實測：每場開過 55～70 個 id，大多被併掉）
                    pos = self._free_label_locked(remote_profiles)
                    auto_label = f"語者 {pos}"
                    color = SPEAKER_PALETTE[(pos - 1) % len(SPEAKER_PALETTE)]
                else:
                    auto_label = f"語者 {idx}"
                best_prof = SpeakerProfile(
                    speaker_id=sid,
                    auto_name=auto_label,
                    color=color,
                    centroid=emb,
                    exemplars=[emb] if emb is not None else [],
                    uia_bound_name="",
                    last_seen=now,
                )
                self._profiles[sid] = best_prof
                self._order.append(sid)
            else:
                assert best_prof is not None
                best_prof.sample_count += 1
                best_prof.last_seen = now
                if emb is not None and dur_s >= 0.85:
                    best_prof.add_sample(emb, blend=(best_sim >= match_thresh))

            assert best_prof is not None
            self._last_remote_id = best_prof.speaker_id

            if uia_name and uia_source in NAME_SOURCES:
                low = uia_name.lower()
                best_prof.name_votes[low] = best_prof.name_votes.get(low, 0) + 1

            newly_bound = False
            if uia_name and not best_prof.custom_name:
                if uia_source == "media_host":
                    # 媒體／YouTube 來源只將頻道主／主講人綁定於主講者 (spk_1)，不蓋掉已分離的旁白
                    if best_prof.speaker_id == remote_profiles[0].speaker_id if remote_profiles else True:
                        # v3.25：畫面名牌認出的人名比頻道名／片名準，不被蓋回去
                        if best_prof.uia_bound_name != uia_name and best_prof.uia_bound_source != CARD_SOURCE:
                            best_prof.uia_bound_name = uia_name
                            best_prof.uia_bound_source = uia_source
                            newly_bound = True
                elif not best_prof.uia_bound_name:
                    if uia_source in ("live_captions", "active_speaker") or (
                        uia_source == "chat_peer" and len([p for p in remote_profiles if p.uia_bound_name]) == 0
                    ):
                        best_prof.uia_bound_name = uia_name
                        best_prof.uia_bound_source = uia_source
                        newly_bound = True
                elif best_prof.uia_bound_name != uia_name and (
                    (uia_source == "live_captions" and best_prof.sample_count <= 2)
                    # v3.9.0：只靠視窗標題推測的名字，之後字幕／正在說話給出真名時改用真名
                    or (uia_source in ("live_captions", "active_speaker") and best_prof.uia_bound_source == "chat_peer")
                ):
                    best_prof.uia_bound_name = uia_name
                    best_prof.uia_bound_source = uia_source
                    newly_bound = True

            # v3.11：同名合併（可信來源）→ 聲音收斂合併
            if uia_name and uia_source in NAME_SOURCES and best_prof.speaker_id != "mic_self":
                best_prof = self._maybe_merge_by_name_locked(best_prof, uia_name)
            if enable_diarization and best_prof.speaker_id != "mic_self":
                best_prof = self._maybe_merge_by_voice_locked(best_prof)
            self._utt_seq += 1
            best_prof.last_utt = self._utt_seq
            if enable_diarization and SMALL_ABSORB_SIM is not None:
                self._absorb_stale_small_locked(SMALL_STALE_CALM_UTTS if calm else SMALL_STALE_UTTS)
            self._last_remote_id = best_prof.speaker_id

            return best_prof.speaker_id, best_prof.display_name, best_prof.color, newly_bound
