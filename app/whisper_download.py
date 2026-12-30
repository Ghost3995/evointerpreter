"""v4.0.3（#112）：第一次用本機辨識時下載語音模型，畫面上看得到大小和進度。

以前下載藏在 WhisperModel() 裡，畫面只有「正在載入語音模型」（large-v3-turbo 約 1.6 GB，慢的網路要等很久），
沒有網路時只看到英文的 ConnectError。這裡先把檔案抓好（同一個快取位置、同一組檔案），再交給 faster-whisper 從本機載入。
"""
from __future__ import annotations

import errno
import logging
import threading
import time
from typing import Callable, Optional

_log = logging.getLogger("tlt.whisper_download")

# 下載量（MB，10^6 位元組）；2026-12-24 從 Hugging Face 的檔案清單加總。只用來在還不知道總量時先說大小
MODEL_MB = {"tiny": 78, "base": 148, "small": 486, "medium": 1531, "large-v3-turbo": 1622, "large-v3": 3091}
ALLOW_PATTERNS = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]  # 跟 faster_whisper.utils 一樣
REPORT_EVERY_S = 0.5


class ModelDownloadError(RuntimeError):
    """訊息是給使用者看的中文，直接顯示。"""


def size_text(mb: float) -> str:
    return f"{mb / 1000.0:.1f} GB" if mb >= 1000 else f"{mb:.0f} MB"


def progress_text(name: str, done_mb: float, total_mb: float) -> str:
    total_mb = max(total_mb, done_mb, 1.0)
    return (f"第一次使用，正在下載語音模型 {name}：{size_text(done_mb)}／{size_text(total_mb)}"
            f"（{min(100, int(done_mb * 100 / total_mb))}%）")


def failure_text(name: str, exc: BaseException) -> str:
    """下載失敗的原因用看得懂的話說。詳細的英文錯誤只寫進紀錄檔。"""
    size = size_text(MODEL_MB[name]) if name in MODEL_MB else ""
    need = f"（約 {size}）" if size else ""
    seen: Optional[BaseException] = exc
    while seen is not None:
        if isinstance(seen, OSError) and getattr(seen, "errno", None) == errno.ENOSPC or getattr(seen, "winerror", None) == 112:
            return f"語音模型 {name} 下載失敗：磁碟空間不夠{need}。清出空間後按「再試一次」"
        seen = seen.__cause__ or seen.__context__
    return f"語音模型 {name} 還沒下載完{need}：連不上下載網站 huggingface.co。確認網路後按「再試一次」"


class _Progress:
    """兩條進度條（從網路收到的、寫進硬碟的）看走得比較前面的那條：大檔案是全部收完才一次寫入，
    只看寫入的會從 0% 直接跳到 100%。最多每 REPORT_EVERY_S 秒回報一次。"""

    def __init__(self, name: str, notify: Callable[[str], None], on_fraction: Optional[Callable[[float], None]]) -> None:
        self._name, self._notify, self._on_fraction = name, notify, on_fraction
        self._lock = threading.Lock()
        self._done = {"net": 0.0, "disk": 0.0}
        self._last = 0.0

    def add(self, bar: str, n: float, total: Optional[float]) -> None:
        with self._lock:
            self._done[bar] += float(n or 0)
            now = time.monotonic()
            if now - self._last < REPORT_EVERY_S:
                return
            self._last = now
            done_mb = max(self._done.values()) / 1e6
        # 總量是檔案一個一個加進來的，一開始偏小 → 不要顯示得比已知的大小還小
        total_mb = max(float(total or 0) / 1e6, float(MODEL_MB.get(self._name, 0)), done_mb, 1.0)
        if self._on_fraction is not None:
            self._on_fraction(min(1.0, done_mb / total_mb))
        self._notify(progress_text(self._name, done_mb, total_mb))


def _bar_class(progress: _Progress):
    from faster_whisper.utils import disabled_tqdm

    class _Bar(disabled_tqdm):
        def __init__(self, *args, **kwargs) -> None:
            self._tlt_bar = ("disk" if "Reconstruct" in str(kwargs.get("desc") or "") else "net") if kwargs.get("unit") == "B" else ""
            super().__init__(*args, **kwargs)

        def update(self, n=1):
            if self._tlt_bar:
                progress.add(self._tlt_bar, n, getattr(self, "total", None))
            return super().update(n)

    return _Bar


def fetch(name: str, notify: Callable[[str], None], on_fraction: Optional[Callable[[float], None]] = None) -> None:
    """把模型檔抓到 Hugging Face 的快取。失敗丟 ModelDownloadError。"""
    from faster_whisper.utils import _MODELS
    from huggingface_hub import snapshot_download

    repo = name if "/" in name else _MODELS.get(name)
    if not repo:
        return  # 不認得的名字：交給 WhisperModel 自己報錯
    notify(progress_text(name, 0.0, float(MODEL_MB.get(name, 0))) if name in MODEL_MB else f"第一次使用，正在下載語音模型 {name}…")
    t0 = time.monotonic()
    try:
        snapshot_download(repo, allow_patterns=ALLOW_PATTERNS, tqdm_class=_bar_class(_Progress(name, notify, on_fraction)))
    except Exception as exc:  # noqa: BLE001 — 網路、磁碟、網站的錯都變成看得懂的一句話
        _log.warning("Speech model %s download failed after %.0fs: %s: %s", name, time.monotonic() - t0, type(exc).__name__, exc)
        raise ModelDownloadError(failure_text(name, exc)) from exc
    _log.info("Speech model %s downloaded in %.0fs", name, time.monotonic() - t0)
