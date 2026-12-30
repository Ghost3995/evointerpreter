"""v3.75 一鍵更新的安全核心：更新說明檔（manifest）的簽章驗證，以及安裝檔的下載與核對。

- 簽章用 Windows 內建的 CNG（bcrypt.dll）ECDSA P-256 + SHA-256，不新增套件，QuickUpdate 就能帶。
- 只相信 App 內建的公鑰；下載來源（GitHub、轉接程式）都當成不可信。
- 任何一項不符就拋 UpdateRejected 並刪除檔案，絕不執行。
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import re
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional, Tuple
from urllib.parse import urlsplit

import httpx

SCHEMA = 1
PRODUCT = "EvoInterpreter"
MAX_MANIFEST = 64 * 1024
MAX_INSTALLER = 2 * 1024 ** 3
CHUNK = 1 << 18
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.exe")
_VER_RE = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}")
_LOOPBACK = ("127.0.0.1", "::1")


class UpdateRejected(RuntimeError):
    """檔案或說明不可信（簽章、版本、大小、雜湊不符）。"""


class NotNewer(UpdateRejected):
    """簽章正確，但不比目前的版本新（已是最新，或有人重放舊版）。"""


class UpdateCancelled(RuntimeError):
    pass


class UpdateBusy(RuntimeError):
    """檔案正被別的程式拿著（多半是防毒在掃描剛下載的檔）。跟內容不符是兩回事：檔案留著，等一下再試。"""


class InstallerGone(RuntimeError):
    """下載好的檔案不見了（多半是防毒移走）：要重新下載。"""


BUSY_WAIT_S = 6.0  # 剛下載完常被掃描一下子：先等這麼久


def _when_free(fn: Callable[[], object], cancel: threading.Event) -> object:
    """檔案被別人拿著就等一下再試（只在背景執行緒用），等不到 → UpdateBusy。"""
    end = time.monotonic() + BUSY_WAIT_S
    while True:
        try:
            return fn()
        except PermissionError as exc:
            if cancel.is_set():
                raise UpdateCancelled() from exc
            if time.monotonic() >= end:
                raise UpdateBusy(f"file in use ({exc.winerror})") from exc
            cancel.wait(0.2)


# ---- CNG ----
_ECS1 = 0x31534345  # BCRYPT_ECDSA_PUBLIC_P256_MAGIC
_bcrypt = ctypes.WinDLL("bcrypt")
_H = ctypes.c_void_p
_bcrypt.BCryptOpenAlgorithmProvider.argtypes = [ctypes.POINTER(_H), wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.ULONG]
_bcrypt.BCryptCloseAlgorithmProvider.argtypes = [_H, wintypes.ULONG]
_bcrypt.BCryptImportKeyPair.argtypes = [_H, _H, wintypes.LPCWSTR, ctypes.POINTER(_H), ctypes.c_char_p, wintypes.ULONG, wintypes.ULONG]
_bcrypt.BCryptVerifySignature.argtypes = [_H, ctypes.c_void_p, ctypes.c_char_p, wintypes.ULONG, ctypes.c_char_p, wintypes.ULONG, wintypes.ULONG]
_bcrypt.BCryptDestroyKey.argtypes = [_H]
for _f in ("BCryptOpenAlgorithmProvider", "BCryptCloseAlgorithmProvider", "BCryptImportKeyPair", "BCryptVerifySignature", "BCryptDestroyKey"):
    getattr(_bcrypt, _f).restype = ctypes.c_long


def verify_p256(public_xy: bytes, data: bytes, signature: bytes) -> bool:
    """public_xy = X||Y（64 bytes）、signature = r||s（64 bytes）。任何錯誤都回 False。"""
    if len(public_xy) != 64 or len(signature) != 64:
        return False
    alg, key = _H(), _H()
    if _bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(alg), "ECDSA_P256", None, 0) != 0:
        return False
    try:
        blob = _ECS1.to_bytes(4, "little") + (32).to_bytes(4, "little") + public_xy
        if _bcrypt.BCryptImportKeyPair(alg, None, "ECCPUBLICBLOB", ctypes.byref(key), blob, len(blob), 0) != 0:
            return False
        try:
            digest = hashlib.sha256(data).digest()
            return _bcrypt.BCryptVerifySignature(key, None, digest, len(digest), signature, len(signature), 0) == 0
        finally:
            _bcrypt.BCryptDestroyKey(key)
    finally:
        _bcrypt.BCryptCloseAlgorithmProvider(alg, 0)


# ---- manifest ----
@dataclass(frozen=True)
class Manifest:
    version: str
    file: str
    size: int
    sha256: str
    disk_mb: int = 0  # 下載＋安裝要的空間


def version_key(text: str) -> Tuple[int, ...]:
    return tuple(int(x) for x in text.split("."))


def version_in_name(name: str) -> str:
    m = re.search(r"(?<![\d.])(\d{1,4}\.\d{1,4}\.\d{1,4})(?!\d)", name)
    return m.group(1) if m else ""


def _unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("duplicate key")
    return out


def open_envelope(data: bytes) -> Tuple[bytes, bytes]:
    """update.json = {"manifest": base64, "signature": base64}：說明與簽章放同一個檔，換版時不會抓到一新一舊。"""
    if len(data) > MAX_MANIFEST * 2:
        raise UpdateRejected("envelope too large")
    try:
        d = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        return base64.b64decode(d["manifest"], validate=True), d["signature"].encode("ascii")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise UpdateRejected("bad envelope") from exc


def make_envelope(raw: bytes, signature_b64: bytes) -> bytes:
    return json.dumps({"manifest": base64.b64encode(raw).decode(), "signature": signature_b64.decode()}).encode()


def read_manifest(raw: bytes, signature_b64: bytes, public_keys: Iterable[bytes], current_version: str) -> Manifest:
    """先驗簽章、再解析內容；只接受比目前新的版本（擋降級與重放舊檔）。"""
    if len(raw) > MAX_MANIFEST or len(signature_b64) > 1024:
        raise UpdateRejected("manifest too large")
    try:
        sig = base64.b64decode(signature_b64.strip(), validate=True)
    except ValueError as exc:
        raise UpdateRejected("bad signature encoding") from exc
    if not any(verify_p256(k, raw, sig) for k in public_keys):
        raise UpdateRejected("signature mismatch")
    try:
        d = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except ValueError as exc:
        raise UpdateRejected("manifest is not valid JSON") from exc
    if not isinstance(d, dict) or type(d.get("schema")) is not int or d["schema"] != SCHEMA or d.get("product") != PRODUCT:
        raise UpdateRejected("manifest is for something else")
    ver, name, size, sha = d.get("version"), d.get("file"), d.get("size"), d.get("sha256")
    if not isinstance(ver, str) or not _VER_RE.fullmatch(ver):
        raise UpdateRejected("bad version")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise UpdateRejected("bad file name")
    if type(size) is not int or not 0 < size <= MAX_INSTALLER:
        raise UpdateRejected("bad size")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise UpdateRejected("bad hash")
    disk = d.get("disk_mb", 0)
    if type(disk) is not int or not 0 <= disk <= 100_000:
        raise UpdateRejected("bad disk size")
    if version_key(ver) <= version_key(current_version):
        raise NotNewer("not newer than the installed version")
    return Manifest(ver, name, size, sha, disk)


# ---- 來源 ----
def test_source(value: Optional[str]) -> Optional[str]:
    """公開前試用的來源：只收 http://127.0.0.1:port 或 http://[::1]:port，其他一律忽略。"""
    if not value:
        return None
    try:
        u = urlsplit(value)
        ok = (u.scheme == "http" and u.hostname in _LOOPBACK and u.port and u.username is None and u.password is None
              and u.path in ("", "/") and not u.query and not u.fragment)
    except ValueError:
        return None
    return f"http://{'[::1]' if u.hostname == '::1' else u.hostname}:{u.port}" if ok else None


# ---- 下載 ----
def _hash_file(path: Path, cancel: threading.Event):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            if cancel.is_set():
                raise UpdateCancelled()
            h.update(chunk)
    return h


def download(client: httpx.Client, url: str, m: Manifest, folder: Path, on_progress: Callable[[int, int], None],
             cancel: threading.Event) -> Path:
    """下載到 .part（可續傳），大小與 SHA-256 都對才改名。斷線保留 .part；內容不符就刪掉；已經下載好的直接用。"""
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / m.file
    part = folder / f"{m.file}.{m.sha256[:16]}.part"  # 檔名帶雜湊：不會接到別版的半個檔
    if dest.exists():  # 上次下載好但還沒裝（監聽中、安裝沒完成）：不用整個重下
        if dest.stat().st_size == m.size and _when_free(lambda: _hash_file(dest, cancel), cancel).hexdigest() == m.sha256:
            on_progress(m.size, m.size)
            return dest
        _when_free(dest.unlink, cancel)
    if part.exists() and part.stat().st_size > m.size:
        _when_free(part.unlink, cancel)
    have = part.stat().st_size if part.exists() else 0
    h = _when_free(lambda: _hash_file(part, cancel), cancel) if have else hashlib.sha256()
    if have < m.size:
        with client.stream("GET", url, headers={"Range": f"bytes={have}-"} if have else {}) as r:
            r.raise_for_status()
            if have and r.status_code != 206:  # 伺服器不支援續傳：從頭來
                have, h = 0, hashlib.sha256()
            elif have and not r.headers.get("content-range", "").startswith(f"bytes {have}-"):
                raise UpdateRejected("wrong range")
            with _when_free(lambda: open(part, "ab" if have else "wb"), cancel) as f:
                for chunk in r.iter_bytes(CHUNK):
                    if cancel.is_set():
                        raise UpdateCancelled()
                    if have + len(chunk) > m.size:
                        f.close()
                        _when_free(part.unlink, cancel)
                        raise UpdateRejected("file is larger than signed")
                    f.write(chunk)
                    h.update(chunk)
                    have += len(chunk)
                    on_progress(have, m.size)
    if have != m.size:
        raise httpx.ReadError("connection closed early")
    if h.hexdigest() != m.sha256:
        _when_free(part.unlink, cancel)
        raise UpdateRejected("hash mismatch")
    _when_free(lambda: os.replace(part, dest), cancel)
    return dest


class LockedInstaller:
    """核對後到啟動前都鎖住檔案（只許別人讀），避免中間被換掉。鎖不到 → UpdateBusy；鎖到了但內容不符 → UpdateRejected。"""

    def __init__(self, path: Path, m: Manifest, cancel: Optional[threading.Event] = None) -> None:
        self.path, self._m, self._h, self._cancel = path, m, None, cancel or threading.Event()

    def __enter__(self) -> "LockedInstaller":
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.CreateFileW.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = [wintypes.HANDLE]

        def lock() -> int:
            h = k.CreateFileW(str(self.path), 0x80000000, 1, None, 3, 0, None)  # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING
            if h == wintypes.HANDLE(-1).value:
                code = ctypes.get_last_error()
                if code in (5, 32, 33):  # 拒絕存取、共用衝突、部分被鎖住
                    raise PermissionError(13, "installer in use", str(self.path), code)
                if code in (2, 3):  # 檔案或資料夾不見了
                    raise InstallerGone(f"installer is gone ({code})")
                raise UpdateBusy(f"cannot open installer ({code})")
            return h

        self._k, self._h = k, _when_free(lock, self._cancel)
        try:
            if self.path.stat().st_size != self._m.size or _hash_file(self.path, self._cancel).hexdigest() != self._m.sha256:
                raise UpdateRejected("installer changed after download")
        except BaseException:
            self.__exit__()
            raise
        return self

    def close(self) -> None:
        self.__exit__()

    def __exit__(self, *_exc) -> None:
        if self._h is not None:
            self._k.CloseHandle(self._h)
            self._h = None
