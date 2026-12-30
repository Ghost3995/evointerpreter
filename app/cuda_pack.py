"""v4.0 NVIDIA 顯示卡加速包：語音辨識（faster-whisper）與 AI 離線翻譯（llama.cpp）用顯示卡跑要的 CUDA 12 數學程式庫。

3.x 把這四個 DLL（共 865 MB）包在安裝檔裡，沒有 NVIDIA 顯示卡的人也得下載。4.0 不再附，改成需要時才下載（鐵則 U27：
提示寫清楚大小，使用者按了才下載）。從 3.x 升級的人不用重抓：安裝程式把舊版裡同樣的檔案搬過來（installer/setup.iss，
先比對這裡的 SHA-256）。

來源是 NVIDIA 放在 PyPI 的官方套件。兩個套件一共 1.2 GB，我們只要裡面四個檔案，所以用 HTTP Range 只抓那四段
（共約 594 MB）：網址、位置、大小、解開後的 SHA-256 全部寫死；雜湊不符就丟掉，不會留下半套。
檔案只有驗證通過才會以正式檔名出現，所以「四個檔案都在、大小都對」就是裝好了。"""
from __future__ import annotations

import os
import shutil
import sys
import threading
import time
import uuid
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .config import BUNDLE_DIR, OFFLINE_MODELS_DIR
from .diagnostics import get_logger

_log = get_logger("tlt.cuda_pack")

PACK_ID = "cuda12"
OFF = "NVIDIA 顯示卡加速包停用中"  # v4.0.10：使用者在 📦 清單停用了（檔案還在）
MISSING = "NVIDIA 顯示卡加速包還沒下載"  # vad_asr.probe_cuda_whisper_safe 的原因；_ensure_model 用它分辨「沒裝」和「壞了」


@dataclass(frozen=True)
class Member:
    """一個 wheel（ZIP）裡的一個檔案：從 offset 起的 packed 個位元組是它的壓縮內容（deflate）。"""

    name: str
    url: str
    offset: int
    packed: int
    size: int
    sha256: str


_CUBLAS = ("https://files.pythonhosted.org/packages/20/e2/fc9a0e985249d873150276d5afb02e39a66817fedbf1a385724393e505ed/"
           "nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl")
_CUDNN = ("https://files.pythonhosted.org/packages/c7/bd/1d6709d2223e99f04079f16005f8ae6e11a14ee16b5eab6833686cf72fe1/"
          "nvidia_cudnn_cu12-9.28.1.4-py3-none-win_amd64.whl")
# installer/setup.iss 有同一份名單（tests/test_400.py 比對兩邊一致）
MEMBERS: Tuple[Member, ...] = (
    Member("cudnn_cnn64_9.dll", _CUDNN, 167718284, 1896726, 2872944,
           "556639d57c09ec3e988281a9804e8339052c82868b37d290add25994d2ade66f"),
    Member("cudnn_ops64_9.dll", _CUDNN, 628494689, 67791680, 90087024,
           "489e72dfa697c425c947768585e15bfb78700dd09cf4db1714be0ea2146f08d1"),
    Member("cublas64_12.dll", _CUBLAS, 63, 78836235, 102518272,
           "52ce5ba0ec5327d39be6021f0f9362d2ed4d64d7206f9b5afc06398d827b8e82"),
    Member("cublasLt64_12.dll", _CUBLAS, 78836363, 474126831, 668673536,
           "71705a7cf0923f4ab034d0d2620bbfc989ff669ac3d79f868b7a7c597ca559c5"),
)


def pack_dir(base_dir: Optional[Path] = None) -> Path:
    return (Path(base_dir) if base_dir is not None else OFFLINE_MODELS_DIR) / PACK_ID


def switched_off() -> bool:
    """v4.0.10：使用者停用了加速包 → 語音辨識和 AI 離線翻譯都不用 NVIDIA 顯示卡。"""
    from . import pack_switch

    return pack_switch.is_off(PACK_ID, pack_dir().parent)


def why_not() -> str:
    """不能用的原因：停用中（OFF）或還沒下載（MISSING）；可以用回空字串。"""
    return OFF if switched_off() else ("" if available() else MISSING)


def dll_dirs() -> List[Path]:
    """可能放著這些 DLL 的資料夾：加速包、程式資料夾（3.x 的包法）、開發環境的 NVIDIA 套件。"""
    out = [pack_dir(), BUNDLE_DIR, BUNDLE_DIR / "_internal"]
    if not getattr(sys, "frozen", False):
        for sub in ("cublas", "cudnn"):
            out.append(Path(sys.prefix) / "Lib" / "site-packages" / "nvidia" / sub / "bin")
    return [d for d in out if d.is_dir()]


def available() -> bool:
    """四個 DLL 都找得到（不管是哪裡來的）。缺任何一個都不能用顯示卡：ctranslate2 少了 cudnn_ops 是整個程式直接消失，接不住。"""
    if switched_off():
        return False
    dirs = dll_dirs()
    return all(any((d / m.name).is_file() for d in dirs) for m in MEMBERS)


def should_offer(adapters: Optional[List[str]] = None) -> bool:
    """要不要主動問：這台有 NVIDIA 顯示卡和它的驅動，但沒有加速包。只看顯示卡名稱，不碰驅動。"""
    from . import igpu_asr

    names = igpu_asr.display_adapters() if adapters is None else adapters
    root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    return any(igpu_asr.is_nvidia(n) for n in names) and (root / "System32" / "nvcuda.dll").is_file() and not available()


class CudaPack:
    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self.dir = pack_dir(base_dir)
        self._sweep()

    def _sweep(self) -> None:
        """上次刪除時還在用、只能先改名的檔案，這次開起來就刪得掉了。"""
        for old in self.dir.parent.glob(f".{PACK_ID}.old-*"):
            shutil.rmtree(old, ignore_errors=True)

    def _have(self, m: Member) -> bool:
        try:
            return (self.dir / m.name).stat().st_size == m.size
        except OSError:
            return False

    def is_installed(self) -> bool:
        return all(self._have(m) for m in MEMBERS)

    @staticmethod
    def download_mb() -> float:
        return round(sum(m.packed for m in MEMBERS) / (1024 * 1024), 1)

    def install(self, on_progress: Callable[[float, str], None], cancel: threading.Event, client=None) -> None:
        """可續傳（.part）。一個檔案一個檔案來：抓完、解開、驗證都過才換成正式檔名。"""
        import httpx

        self.dir.mkdir(parents=True, exist_ok=True)
        todo = [m for m in MEMBERS if not self._have(m)]
        need = sum(m.packed for m in todo) + max((m.size for m in todo), default=0)
        have = sum(p.stat().st_size for p in self.dir.glob("*.part"))
        # 解開之後的大小也要算：每個檔案解完就刪掉壓縮檔，所以最多同時多一份
        need = max(need, sum(m.size for m in todo) + max((m.packed for m in todo), default=0)) - have
        if shutil.disk_usage(self.dir).free < need + 200 * 1024 * 1024:
            raise RuntimeError(f"磁碟空間不足（還需要約 {need / 1073741824 + 0.2:.1f} GB）")
        total = sum(m.packed for m in todo) or 1
        before = 0
        own = client is None
        cli = client or httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0), follow_redirects=True)

        def show(done: int) -> None:
            f = min(0.97, done / total)
            on_progress(f, f"下載中 {int(f * 100)}%（{done / 1048576:.0f} / {total / 1048576:.0f} MB）")

        try:
            for m in todo:
                part = self.dir / (m.name + ".part")
                self._fetch(cli, m, part, lambda got, base=before: show(base + got), cancel)
                before += m.packed
                on_progress(min(0.97, before / total), f"驗證檔案 {m.name[:28]}…")
                self._unpack(m, part, cancel)
        finally:
            if own:
                cli.close()

    @staticmethod
    def _fetch(cli, m: Member, part: Path, on_bytes: Callable[[int], None], cancel: threading.Event) -> None:
        have = part.stat().st_size if part.is_file() else 0
        if have > m.packed:
            part.unlink()
            have = 0
        if have < m.packed:
            rng = f"bytes={m.offset + have}-{m.offset + m.packed - 1}"
            # 不要讓伺服器或中間的代理再壓一層：我們要的是檔案裡那一段原本的位元組
            with cli.stream("GET", m.url, headers={"Range": rng, "Accept-Encoding": "identity"}) as r:
                r.raise_for_status()
                if r.status_code != 206:  # 不支援分段＝會送來整個套件的開頭，不是我們要的那一段
                    raise RuntimeError("下載伺服器不支援分段下載，請稍後再試")
                last = 0.0
                with part.open("ab") as f:
                    for chunk in r.iter_bytes(1 << 17):
                        if cancel.is_set():
                            raise InterruptedError("已取消下載")
                        f.write(chunk)
                        have += len(chunk)
                        if have > m.packed:
                            break
                        now = time.monotonic()
                        if now - last > 0.25:
                            last = now
                            on_bytes(have)
        if part.stat().st_size > m.packed:
            part.unlink()
            raise RuntimeError(f"下載內容不符：{m.name}")
        if part.stat().st_size != m.packed:
            raise RuntimeError(f"下載不完整：{m.name}")

    def _unpack(self, m: Member, part: Path, cancel: threading.Event) -> None:
        import hashlib

        tmp = self.dir / (m.name + ".new")
        h = hashlib.sha256()
        size = 0
        try:
            d = zlib.decompressobj(-15)
            with part.open("rb") as src, tmp.open("wb") as dst:
                while True:
                    chunk = src.read(1 << 20)
                    out = d.decompress(chunk) if chunk else d.flush()
                    h.update(out)
                    dst.write(out)
                    size += len(out)
                    if cancel.is_set():
                        raise InterruptedError("已取消下載")
                    if not chunk or size > m.size:
                        break
            if size != m.size or h.hexdigest() != m.sha256:
                raise zlib.error("digest")
        except zlib.error:
            tmp.unlink(missing_ok=True)
            part.unlink(missing_ok=True)  # 內容是壞的：續傳也救不回來，下次重抓這一個
            raise RuntimeError(f"檔案驗證失敗（SHA256 不符）：{m.name}") from None
        except InterruptedError:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, self.dir / m.name)
        part.unlink(missing_ok=True)

    def uninstall(self) -> None:
        """正在用的 DLL 刪不掉但可以改名：整個資料夾先改名（＝立刻算沒裝），刪不掉的下次開啟再刪。"""
        if not self.dir.exists():
            return
        old = self.dir.parent / f".{PACK_ID}.old-{uuid.uuid4().hex[:8]}"
        try:
            os.replace(self.dir, old)
        except OSError:  # 資料夾本身被占用：改成一個一個檔案搬走
            old.mkdir(exist_ok=True)
            for p in list(self.dir.iterdir()):
                try:
                    os.replace(p, old / p.name)
                except OSError as exc:
                    _log.warning("CUDA pack file could not be moved away: %s", type(exc).__name__)
        shutil.rmtree(old, ignore_errors=True)


def status() -> Dict[str, bool]:
    """診斷資訊用：每個 DLL 找不找得到（只有檔名，沒有路徑）。"""
    dirs = dll_dirs()
    return {m.name: any((d / m.name).is_file() for d in dirs) for m in MEMBERS}
