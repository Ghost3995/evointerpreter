"""內顯語音辨識加速包（v3.29）：下載、驗證、選裝置、子行程試跑、當機保護。引擎本體在 whisper_cpp.py。

為什麼：沒有 NVIDIA 顯示卡的電腦，語音辨識只能跑 CPU。
重點是分擔 CPU：中低階電腦不會因為開著 App 就整天滿載，字也不會等三秒以上才出來。
實測（tools/igpu_asr_bench.py --live，Radeon 610M、限制 4 核 8 緒）：說話時這個行程用掉的 CPU 從 2.3 顆核心降到 0.08 顆。

鐵則 U27：不放進安裝檔、不自動下載。兩個加速包都在 📦 清單裡，使用者按了才抓：
  * asr_igpu        Vulkan 推論程式（Whisper.net.Runtime.Vulkan 1.9.1 的原生 DLL＝whisper.cpp，MIT）＋ base 模型，約 92 MB
  * asr_igpu_small  small 模型（中文錯字率約少一半；要先有上面那一包），約 181 MB
網址與 SHA256 寫死；解壓出來的 DLL 也逐一比對 SHA256。

安全（#52 的教訓：顯示卡驅動的呼叫可能讓整個行程直接消失，try/except 接不住）：
  1. 每次要在 App 裡載入之前，先開一個子行程做一樣的事（列裝置、載入模型、辨識一小段）。子行程死掉或逾時 → 不用，退回 CPU。
  2. 子行程過了、App 自己載入時還是可能死：載入前寫一個記號檔，第一次辨識成功才刪。連續 CRASH_LIMIT 次留著記號＝
     連續當在載入中 → 停用內顯（退回 CPU、狀態列說明），到設定重新選一次「內顯」或重新下載加速包才會再試。
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from .config import OFFLINE_MODELS_DIR, USER_DATA_DIR
from .diagnostics import get_logger
from . import pack_switch
from .local_mt import Artifact, sha256_file

_log = get_logger("tlt.igpu_asr")

PACK_ID = "asr_igpu"
SMALL_PACK_ID = "asr_igpu_small"
PACK_IDS = (PACK_ID, SMALL_PACK_ID)

RUNTIME = Artifact(
    "whisper.net.runtime.vulkan.1.9.1.nupkg",
    "https://api.nuget.org/v3-flatcontainer/whisper.net.runtime.vulkan/1.9.1/whisper.net.runtime.vulkan.1.9.1.nupkg",
    "25fbea771d8aaffc4588a1d6aa1345a7bbc74912a8ada895d1695bbacfc1135a",
    36867136,
)
_HF = "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/"
MODEL_BASE = Artifact("ggml-base-q5_1.bin", _HF + "ggml-base-q5_1.bin",
                      "422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898", 59707625)
MODEL_SMALL = Artifact("ggml-small-q5_1.bin", _HF + "ggml-small-q5_1.bin",
                       "ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb", 190085487)
RUNTIME_PREFIX = "build/win-x64/"
DLLS = {  # 檔名 → (大小, SHA256)：nupkg 裡 build/win-x64/ 底下的五個檔
    "whisper.dll": (484864, "56fe7c2e626fc0c981e87638d3e8c8bec39de8877636ac885929212b81ddb9ed"),
    "ggml-whisper.dll": (67072, "4566056b3a710ffdf89c7627aa3ab7a73fb0f78374e14f13198628dcbf27cc2d"),
    "ggml-base-whisper.dll": (636928, "0faff6ab28a1e10dfc7319dc92608259d1f68aacb897b8dbff60323dce46bcb8"),
    "ggml-cpu-whisper.dll": (782848, "98120d5ebb99beb37a319d9de624ffdb61bfe528a9829f9a6a1a55af3dab06c5"),
    "ggml-vulkan-whisper.dll": (58013696, "e325725c18b88bed00443a2ca4ac3d6fdb7587fb055b52c623df3b04e87fb039"),
}
SMALL_MODELS = ("small", "medium", "large")  # 設定的語音模型是這些開頭、而且裝了 small 包 → 內顯用 small；其餘用 base
CRASH_LIMIT = 2
PROBE_TIMEOUT_S = 90.0
PROBE_ARG = "--igpu-probe"
MARKER_PATH = USER_DATA_DIR / "igpu_asr.loading"

_GEN = [0]  # 加速包裝好／刪掉就加一：WhisperASR 的模型鍵值帶著它，裝好之後下一次辨識就會重新選引擎（不輪詢、不掃資料夾）
_PROBE_OK: dict = {}  # (推論程式資料夾, 模型檔, 指定裝置) → 子行程試跑成功的結果；同一次執行不重複試


class IgpuUnavailable(RuntimeError):
    """這次不能用內顯辨識。kind：missing（沒裝加速包）／crashed（連續當機已停用）／no_device（沒有可用的顯示卡）／
    failed（試跑或載入失敗，下次按開始可以再試）。"""

    def __init__(self, reason: str, kind: str = "failed") -> None:
        super().__init__(reason)
        self.kind = kind


def generation() -> int:
    return _GEN[0]


def _bump() -> None:
    _GEN[0] += 1
    _PROBE_OK.clear()


# ---------------------------------------------------------------- 加速包


class IgpuPack:
    """一個加速包的下載、驗證、解壓與狀態（跟語音包 voice_out.VoicePack 同一套作法）。"""

    def __init__(self, base_dir: Optional[Path] = None, pack_id: str = PACK_ID) -> None:
        if pack_id not in PACK_IDS:
            raise ValueError(pack_id)
        self.pack_id = pack_id
        self.base_dir = Path(base_dir) if base_dir is not None else OFFLINE_MODELS_DIR
        self.dir = self.base_dir / pack_id
        self.manifest_path = self.dir / "manifest.json"

    @property
    def model(self) -> Artifact:
        return MODEL_SMALL if self.pack_id == SMALL_PACK_ID else MODEL_BASE

    @property
    def runtime_dir(self) -> Path:
        return self.base_dir / PACK_ID / "runtime"  # 推論程式只有一份，在第一包裡

    @property
    def model_path(self) -> Path:
        return self.dir / self.model.name

    def artifacts(self) -> Tuple[Artifact, ...]:
        return (RUNTIME, MODEL_BASE) if self.pack_id == PACK_ID else (MODEL_SMALL,)

    def manifest(self) -> dict:
        try:
            return json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def _runtime_present(self) -> bool:
        rt = self.runtime_dir
        try:
            return all((rt / n).is_file() and (rt / n).stat().st_size == size for n, (size, _h) in DLLS.items())
        except OSError:
            return False

    def is_installed(self) -> bool:
        m = self.manifest()
        if m.get("model_sha256") != self.model.sha256:
            return False
        try:
            if not (self.model_path.is_file() and self.model_path.stat().st_size == self.model.size):
                return False
        except OSError:
            return False
        return self.pack_id != PACK_ID or (m.get("runtime_sha256") == RUNTIME.sha256 and self._runtime_present())

    @staticmethod
    def download_mb(pack_id: str = PACK_ID) -> float:
        arts = (RUNTIME, MODEL_BASE) if pack_id == PACK_ID else (MODEL_SMALL,)
        return round(sum(a.size for a in arts) / (1024 * 1024), 1)

    def _runtime_verified(self, cancel: Optional[threading.Event] = None) -> bool:
        """資料夾裡的五個 DLL 大小與 SHA256 都對（刪包時 DLL 正在用、刪不掉留下來的，下次安裝驗過就直接用）。"""
        if not self._runtime_present():
            return False
        return all(sha256_file(self.runtime_dir / n, cancel) == h for n, (_s, h) in DLLS.items())

    def install(self, on_progress: Callable[[float, str], None], cancel: threading.Event, client=None) -> None:
        """下載＋驗證＋解壓。可續傳（.part）；任何一個檔案 SHA256 不符就整個失敗、不留下半套。"""
        import httpx

        from .local_mt import HymtEngine

        self.dir.mkdir(parents=True, exist_ok=True)
        dl_dir = self.dir / ".download"
        dl_dir.mkdir(exist_ok=True)
        arts = [a for a in self.artifacts() if not (a is RUNTIME and self._runtime_verified(cancel))]
        total = sum(a.size for a in arts) or 1
        done_before = 0
        own = client is None
        cli = client or httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0), follow_redirects=True)
        try:
            for a in arts:
                dest = (dl_dir if a is RUNTIME else self.dir) / a.name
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
            if RUNTIME in arts:
                on_progress(0.98, "正在解壓縮推論程式…")
                self._extract_runtime(dl_dir / RUNTIME.name, cancel)
            info = {"model": self.model.name, "model_sha256": self.model.sha256,
                    "installed_at": time.strftime("%Y-%m-%d %H:%M:%S")}
            if self.pack_id == PACK_ID:
                info["runtime_sha256"] = RUNTIME.sha256
            tmp = self.manifest_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.manifest_path)
            shutil.rmtree(dl_dir, ignore_errors=True)
        finally:
            if own:
                cli.close()
        if self.pack_id == PACK_ID:
            reset_crash()  # 重新下載＝使用者想再試一次
        _bump()

    def _extract_runtime(self, nupkg: Path, cancel: threading.Event) -> None:
        stage = self.dir / ".runtime.new"
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir()
        with zipfile.ZipFile(nupkg) as zf:
            for name, (size, digest) in DLLS.items():
                info = zf.getinfo(RUNTIME_PREFIX + name)  # 只取寫死的五個檔名，壓縮檔裡其他東西一律不碰
                if info.file_size != size:
                    raise RuntimeError(f"推論程式大小不符：{name}")
                out = stage / name
                with zf.open(info) as src, out.open("wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                if cancel.is_set():
                    raise InterruptedError("已取消下載")
                if sha256_file(out, cancel) != digest:
                    raise RuntimeError(f"推論程式驗證失敗（SHA256 不符）：{name}")
        # 一個檔一個檔換上去：舊的 DLL 正在用（這次執行載入過）換不掉時，內容一樣就留著，不一樣才請使用者重開 App
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        for name, (_size, digest) in DLLS.items():
            dest = self.runtime_dir / name
            try:
                os.replace(stage / name, dest)
            except OSError:
                if not (dest.is_file() and sha256_file(dest, cancel) == digest):
                    raise RuntimeError("舊的推論程式正在使用中，請重新啟動 App 之後再下載一次") from None
        shutil.rmtree(stage, ignore_errors=True)

    def uninstall(self) -> None:
        """先刪安裝紀錄（＝立刻算沒裝），再刪檔案；正在用的 DLL 刪不掉沒關係，下次安裝會驗證後沿用或換掉。"""
        try:
            self.manifest_path.unlink(missing_ok=True)
        except OSError:
            pass
        shutil.rmtree(self.dir, ignore_errors=True)
        _bump()


def wants_small(whisper_model: str) -> bool:
    return str(whisper_model or "").lower().startswith(SMALL_MODELS)


def model_for(whisper_model: str, base_dir: Optional[Path] = None) -> Tuple[Optional[IgpuPack], str]:
    """照設定的語音模型選內顯要跑哪一個：(加速包, 'base'｜'small')；第一包沒裝回 (None, '')。"""
    base = IgpuPack(base_dir, PACK_ID)
    if not base.is_installed() or pack_switch.is_off(PACK_ID, base.base_dir):
        return None, ""
    if wants_small(whisper_model):
        small = IgpuPack(base_dir, SMALL_PACK_ID)
        if small.is_installed() and not pack_switch.is_off(SMALL_PACK_ID, base.base_dir):
            return small, "small"
    return base, "base"


# ---------------------------------------------------------------- 選裝置

_SOFTWARE_KEYS = ("llvmpipe", "lavapipe", "swiftshader", "basic render", "microsoft direct3d12", "software")


def is_nvidia(name: str) -> bool:
    n = (name or "").lower()
    return "nvidia" in n or "geforce" in n or "quadro" in n


def is_software(name: str) -> bool:
    n = (name or "").lower()
    return any(k in n for k in _SOFTWARE_KEYS)


def pick_device(devices: List[tuple], want: str = "") -> Optional[tuple]:
    """從 whisper.cpp 看到的 Vulkan 裝置選一個：[(編號, 名稱, 可用 MB, 全部 MB)] → 那一筆，沒有可用的回 None。
    指定了名稱（設定 igpu_device，比對不分大小寫的一部分）就用那一個；沒指定＝第一個不是 NVIDIA、不是軟體模擬的
    （NVIDIA 走原本的 CUDA，比較快；軟體模擬只會更慢）。"""
    w = (want or "").strip().lower()
    if w:
        return next((d for d in devices if w in str(d[1]).lower() and not is_software(d[1])), None)
    return next((d for d in devices if not is_nvidia(d[1]) and not is_software(d[1])), None)


class _DisplayDevice(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("DeviceName", ctypes.c_wchar * 32), ("DeviceString", ctypes.c_wchar * 128),
                ("StateFlags", ctypes.c_ulong), ("DeviceID", ctypes.c_wchar * 128), ("DeviceKey", ctypes.c_wchar * 128)]


def display_adapters() -> List[str]:
    """這台電腦的顯示卡名稱（EnumDisplayDevicesW，不碰 Vulkan／驅動，所以不會當）。"""
    names: List[str] = []
    try:
        user32 = ctypes.windll.user32
        i = 0
        while i < 64:
            dd = _DisplayDevice()
            dd.cb = ctypes.sizeof(dd)
            if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
                break
            name = dd.DeviceString.strip()
            if name and name not in names:
                names.append(name)
            i += 1
    except Exception as exc:  # noqa: BLE001
        _log.debug("EnumDisplayDevicesW failed: %s", exc)
    return names


def vulkan_loader_present() -> bool:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return (Path(root) / "System32" / "vulkan-1.dll").is_file()


def maybe_has_igpu(adapters: Optional[List[str]] = None, vulkan: Optional[bool] = None) -> bool:
    """看起來有內顯（或 AMD／Intel 顯示卡）而且有 Vulkan：值得問使用者要不要下載加速包。只是便宜的猜測，
    真的能不能用要等下載後子行程試跑才知道。"""
    names = display_adapters() if adapters is None else adapters
    ok = vulkan_loader_present() if vulkan is None else vulkan
    return bool(ok) and any(not is_nvidia(n) and not is_software(n) for n in names)


def should_offer(adapters: Optional[List[str]] = None, vulkan: Optional[bool] = None) -> bool:
    """要不要主動問「下載內顯加速包嗎」：看起來有內顯，而且這台沒有 NVIDIA 顯示卡
    （有 NVIDIA 的電腦走 CUDA、跑的是更大的模型，換成內顯是變差，不主動問；使用者自己在設定選「內顯」仍然可以）。"""
    names = display_adapters() if adapters is None else adapters
    return maybe_has_igpu(names, vulkan) and not any(is_nvidia(n) for n in names)


# ---------------------------------------------------------------- 當機記號


def crash_count(path: Optional[Path] = None) -> int:
    try:
        return max(0, int((path or MARKER_PATH).read_text(encoding="ascii").strip() or "0"))
    except Exception:  # noqa: BLE001
        return 0


def mark_loading(path: Optional[Path] = None) -> int:
    """要在 App 裡載入內顯模型之前呼叫：記號檔的數字加一。回傳加完的數字。"""
    p = path or MARKER_PATH
    n = crash_count(p) + 1
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(n), encoding="ascii")
    except OSError as exc:
        _log.warning("Cannot write the iGPU loading marker: %s", exc)
    return n


def mark_ok(path: Optional[Path] = None) -> None:
    try:
        (path or MARKER_PATH).unlink(missing_ok=True)
    except OSError:
        pass


reset_crash = mark_ok  # 使用者在設定重新選「內顯」或重新下載加速包：清掉記號，再給一次機會


def retry(path: Optional[Path] = None) -> None:
    """使用者說要再試一次內顯（設定裡重新選「內顯」按確定）：清掉當機記號，下一次辨識重新選引擎。"""
    mark_ok(path)
    _bump()


def disabled_by_crash(path: Optional[Path] = None) -> bool:
    return crash_count(path) >= CRASH_LIMIT


# ---------------------------------------------------------------- 子行程試跑


def _probe_audio() -> "object":
    import numpy as np

    t = np.arange(16000, dtype=np.float32) / 16000.0
    return (0.05 * np.sin(2 * np.pi * (220.0 + 400.0 * t) * t)).astype(np.float32)  # 1 秒的滑音：不是話，只是讓整條路跑一遍


def run_probe_child(argv: List[str]) -> int:
    """子行程（entry.main 看到 --igpu-probe 就進來）：<結果檔> <推論程式資料夾> <模型檔> <指定裝置或 ->。
    每做一步先把「做到哪」寫進結果檔，死在哪一步父行程看得出來。打包版沒有 stdout，所以用檔案。"""
    out, runtime, model, want = Path(argv[0]), Path(argv[1]), Path(argv[2]), (argv[3] if len(argv) > 3 else "-")
    state: dict = {"stage": "start"}

    def save(**kw) -> None:
        state.update(kw)
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, out)

    try:
        save(stage="load_dll")
        from . import whisper_cpp

        lib = whisper_cpp.lib_for(runtime)
        save(stage="devices")
        devices = lib.devices()
        dev = pick_device(devices, "" if want == "-" else want)
        save(stage="pick", devices=[[d[0], d[1], d[2], d[3]] for d in devices])
        if dev is None:
            save(ok=False, kind="no_device", reason="沒有找到可以用的內顯或 AMD／Intel 顯示卡（Vulkan）")
            return 0
        save(stage="load_model", device=dev[0], name=dev[1])
        t0 = time.perf_counter()
        m = whisper_cpp.WhisperCppModel(lib, model, dev[0], threads=2, device_name=dev[1])
        load_s = time.perf_counter() - t0
        save(stage="decode", load_s=round(load_s, 2))
        t0 = time.perf_counter()
        m.transcribe(_probe_audio(), language="en", beam_size=1)
        first_s = time.perf_counter() - t0
        t0 = time.perf_counter()
        m.transcribe(_probe_audio(), language="en", beam_size=1)
        save(stage="done", ok=True, first_s=round(first_s, 2), decode_s=round(time.perf_counter() - t0, 2))
        m.close()
        return 0
    except Exception as exc:  # noqa: BLE001 — 任何例外都寫回去，父行程退回 CPU
        try:
            save(ok=False, kind="failed", reason=f"{type(exc).__name__}: {str(exc)[:200]}")
        except Exception:  # noqa: BLE001
            pass
        return 3


def _probe_cmd(out: Path, runtime: Path, model: Path, want: str) -> List[str]:
    tail = [PROBE_ARG, str(out), str(runtime), str(model), want or "-"]
    if getattr(sys, "frozen", False):
        return [sys.executable, *tail]
    return [sys.executable, str(Path(__file__).resolve().parent.parent / "launcher.py"), *tail]


def probe(runtime: Path, model: Path, want: str = "", timeout: float = PROBE_TIMEOUT_S,
          cmd: Optional[Callable[[Path], List[str]]] = None) -> dict:
    """開子行程試跑一次。回傳 {"ok": True, "device": 編號, "name": 名稱, "load_s", "decode_s", …}
    或 {"ok": False, "kind", "reason"}。子行程當掉、逾時、沒寫結果都算失敗（reason 會說停在哪一步）。
    cmd：測試用，給結果檔路徑、回傳要執行的命令（預設＝這個 App 自己加 --igpu-probe）。"""
    key = (str(runtime).lower(), str(model).lower(), (want or "").lower())
    if key in _PROBE_OK:
        return _PROBE_OK[key]
    tmp_dir = Path(tempfile.mkdtemp(prefix="tlt_igpu_"))
    out = tmp_dir / "probe.json"
    res: dict
    try:
        flags = 0x08000000 if os.name == "nt" else 0
        rc: Optional[int]
        try:
            rc = subprocess.run(cmd(out) if cmd else _probe_cmd(out, runtime, model, want), timeout=timeout, creationflags=flags,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        except subprocess.TimeoutExpired:
            rc = None
        try:
            data = json.loads(out.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            data = {}
        stage = str(data.get("stage", "沒有開始"))
        if rc == 0 and data.get("ok") is True:
            res = data
        elif data.get("ok") is False:
            res = {"ok": False, "kind": str(data.get("kind", "failed")), "reason": str(data.get("reason", ""))[:240]}
        elif rc is None:
            res = {"ok": False, "kind": "failed", "reason": f"內顯試跑超過 {timeout:.0f} 秒沒有回應（停在 {stage}）"}
        else:
            res = {"ok": False, "kind": "failed", "reason": f"內顯試跑時程式結束（停在 {stage}，退出碼 0x{rc & 0xFFFFFFFF:08X}）"}
    except Exception as exc:  # noqa: BLE001
        res = {"ok": False, "kind": "failed", "reason": f"內顯試跑沒辦法啟動：{type(exc).__name__}"}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    if res.get("ok"):
        _PROBE_OK[key] = res
    return res


# ---------------------------------------------------------------- 載入（WhisperASR 用）


def load_model(whisper_model: str, threads: int, want_device: str = "", notify: Optional[Callable[[str], None]] = None,
               base_dir: Optional[Path] = None, marker: Optional[Path] = None, probe_fn: Optional[Callable[..., dict]] = None):
    """照設定載入內顯語音模型。成功回 (模型, 說明文字)；不能用丟 IgpuUnavailable（呼叫端退回 CPU）。"""
    pack, size = model_for(whisper_model, base_dir)
    if pack is None:
        if IgpuPack(base_dir, PACK_ID).is_installed():  # v4.0.10：檔案在，是使用者停用了
            raise IgpuUnavailable("內顯加速包停用中", "off")
        raise IgpuUnavailable("內顯加速包還沒下載", "missing")
    if disabled_by_crash(marker):
        raise IgpuUnavailable("前幾次用內顯辨識時程式不正常結束，已停用；到設定重新選一次「內顯」可以再試", "crashed")
    if notify:
        notify("正在確認內顯可以用來辨識…")
    res = (probe_fn or probe)(pack.runtime_dir, pack.model_path, want_device)
    if not res.get("ok"):
        raise IgpuUnavailable(str(res.get("reason") or "內顯試跑失敗"), str(res.get("kind") or "failed"))
    from . import whisper_cpp

    mark_loading(marker)
    try:
        lib = whisper_cpp.lib_for(pack.runtime_dir)
        dev = pick_device(lib.devices(), want_device)
        if dev is None or str(dev[1]) != str(res.get("name")):
            mark_ok(marker)  # 不是當機，是裝置清單跟試跑時不一樣（剛插拔外接顯示卡之類）
            raise IgpuUnavailable("顯示卡清單跟試跑時不一樣，這次先不用內顯", "failed")
        if notify:
            notify(f"正在把語音模型載入內顯（{size}）…")
        model = whisper_cpp.WhisperCppModel(lib, pack.model_path, dev[0], threads=threads, device_name=str(dev[1]))
        model.transcribe(_probe_audio(), language="en", beam_size=1)
    except IgpuUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 — 接得住的失敗不算當機
        mark_ok(marker)
        raise IgpuUnavailable(f"內顯模型載入失敗：{type(exc).__name__}: {str(exc)[:160]}", "failed") from exc
    mark_ok(marker)
    _log.info("iGPU ASR ready: %s on %s (probe load %.2fs, decode %.2fs)", size, dev[1],
              float(res.get("load_s", 0.0)), float(res.get("decode_s", 0.0)))
    return model, f"內顯 Vulkan（{dev[1]}，{size}）"
