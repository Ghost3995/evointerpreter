"""v3.75 一鍵更新：查有沒有簽章過的新版、下載、核對、啟動安裝程式。

來源是 UPDATE_REPO 的 GitHub Release，每一版附兩個檔：update.json（簽章過的說明）與安裝檔。
- 只有使用者按了才下載（U27）；監聽中不安裝；不降級；檔案不符就刪掉、不執行。
- App 裡沒有任何 GitHub 登入資料。公開之前用 TLT_UPDATE_TEST=http://127.0.0.1:埠 指到這台電腦上的轉接程式試（tools/update_relay.py），
  其他位址一律不收，簽章照樣要對。
- 安裝程式負責：關掉舊的程式 → 安裝 → 打開新的；裝不成就把舊的打開。這裡只在它還沒關掉我們之前失敗時說明。
"""
from __future__ import annotations

import contextlib
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

import httpx

from . import signed_update as su
from .config import APP_VERSION, USER_DATA_DIR

UPDATE_REPO = "Ghost3995/evointerpreter"
PAGE_URL = f"https://github.com/{UPDATE_REPO}/releases/latest"
# 內建公鑰（X||Y 的十六進位，64 bytes）：第一把平常用，第二把備用。私鑰只在開發者手上（tools/update_sign.py）。
# 空的＝還沒有正式金鑰：一鍵更新關閉，照舊只開下載頁面。
PUBLIC_KEYS_HEX: Tuple[str, ...] = ("c4cfaa3a4d7a69ca15c65a18c4a4e8f5428869bc913a9e760fa741e69c9cea70d18567d3c677343cd20f1e9dc7e54538ea44ce2a310ef8c4d54ffc4211aa1860",)
TEST_ENV = "TLT_UPDATE_TEST"
SETUP_ARGS = ("/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-")
_HTTPS_HOSTS = ("github.com",)
_HTTPS_SUFFIX = ".githubusercontent.com"


class NotPublished(RuntimeError):
    """還沒有公開的新版（404）。"""


def public_keys() -> Tuple[bytes, ...]:
    return tuple(bytes.fromhex(k) for k in PUBLIC_KEYS_HEX)


def test_base() -> Optional[str]:
    return su.test_source(os.environ.get(TEST_ENV))


def _base() -> str:
    return test_base() or f"https://github.com/{UPDATE_REPO}/releases"


def manifest_url() -> str:
    return f"{_base()}/latest/download/update.json"


def installer_url(m: su.Manifest) -> str:
    return f"{_base()}/download/v{m.version}/{m.file}"


def _guard(request: httpx.Request) -> None:
    """每一次連線（含轉址）都檢查：正式只准 GitHub 的 https，試用只准這台電腦。"""
    u, base = request.url, test_base()
    if base:
        ok = str(u).startswith(base + "/")
    else:
        ok = u.scheme == "https" and (u.host in _HTTPS_HOSTS or u.host.endswith(_HTTPS_SUFFIX))
    if not ok:
        raise su.UpdateRejected("redirected to an unexpected host")


def make_client() -> httpx.Client:
    return httpx.Client(follow_redirects=True, trust_env=not test_base(), timeout=httpx.Timeout(30.0, connect=6.0),
                        headers={"User-Agent": f"EvoInterpreter/{APP_VERSION}"}, event_hooks={"request": [_guard]})


def install_dir() -> Optional[Path]:
    """已安裝的程式資料夾；開發模式（python main.py）沒有。"""
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None


def can_install() -> bool:
    """這台能不能一鍵更新：有內建公鑰、是安裝版、安裝資料夾不用系統管理員就能寫。"""
    d = install_dir()
    if not PUBLIC_KEYS_HEX or d is None:
        return False
    try:
        with tempfile.TemporaryFile(dir=d):
            return True
    except OSError:
        return False


def check(client: Optional[httpx.Client] = None, current: str = APP_VERSION) -> Optional[su.Manifest]:
    """有新版 → Manifest；已是最新 → None。還沒公開 → NotPublished；連不上 → httpx.HTTPError；內容不可信 → UpdateRejected。"""
    c = client or make_client()
    try:
        data = b""
        with c.stream("GET", manifest_url()) as r:
            if r.status_code == 404:
                raise NotPublished()
            r.raise_for_status()
            for chunk in r.iter_bytes():
                data += chunk
                if len(data) > su.MAX_MANIFEST * 2:
                    raise su.UpdateRejected("envelope too large")
    finally:
        if client is None:
            c.close()
    raw, sig = su.open_envelope(data)
    try:
        return su.read_manifest(raw, sig, public_keys(), current)
    except su.NotNewer:
        return None


def download_dir() -> Path:
    return USER_DATA_DIR / "updates"


def short_of_space(m: su.Manifest) -> int:
    """下載＋安裝的空間不夠時回需要的 MB，夠就回 0（查不到不擋）。"""
    need = max(m.disk_mb, m.size // 1_000_000 + 1)
    try:
        free = min(shutil.disk_usage(p).free for p in {USER_DATA_DIR, install_dir() or USER_DATA_DIR})
    except OSError:
        return 0
    return need if free < need * 1_000_000 else 0


def download(m: su.Manifest, on_progress: Callable[[int, int], None], cancel: threading.Event,
             client: Optional[httpx.Client] = None) -> Path:
    c = client or make_client()
    try:
        return su.download(c, installer_url(m), m, download_dir(), on_progress, cancel)
    finally:
        if client is None:
            c.close()


def clean_env(env: Dict[str, str]) -> Dict[str, str]:
    """給安裝程式（和它之後打開的新版）乾淨的環境：不帶 PyInstaller、Qt 和這次試用的變數。"""
    drop = ("_PYI", "_MEI", "QT_", "QML", "QSG_", "PYTHON", TEST_ENV)
    return {k: v for k, v in env.items() if not k.upper().startswith(drop)}


def prepare(path: Path, m: su.Manifest, cancel: threading.Event) -> su.LockedInstaller:
    """（背景執行緒）鎖住檔案、再核對一次；內容不符就刪掉。回傳鎖著的檔案，交給 start_installer 或用 with 放開。"""
    try:
        return su.LockedInstaller(path, m, cancel).__enter__()
    except su.UpdateRejected:
        su._when_free(path.unlink, cancel)
        raise


def start_installer(locked: su.LockedInstaller) -> subprocess.Popen:
    """啟動鎖著的安裝檔。鎖到程序建立好才放，中間換不掉。"""
    path = locked.path
    with contextlib.closing(locked):
        if getattr(sys, "frozen", False):
            ctypes.windll.kernel32.SetDllDirectoryW(None)  # PyInstaller 設的 DLL 路徑不要傳給安裝程式
        return subprocess.Popen([str(path), *SETUP_ARGS, f"/UPDATEFROM={APP_VERSION}", f"/LOG={path.with_suffix('.log')}"],
                                env=clean_env(dict(os.environ)), cwd=str(path.parent), close_fds=True)


def cleanup(installed: str = APP_VERSION) -> None:
    """開啟時清掉已經用不到的安裝檔：已裝好（或更舊）的版本。還沒下載完的新版留著續傳。"""
    d = download_dir()
    if not d.is_dir():
        return
    for p in d.iterdir():
        v = su.version_in_name(p.name)
        if v and su.version_key(v) <= su.version_key(installed) and p.suffix in (".exe", ".part"):
            try:
                p.unlink()
            except OSError:
                pass
