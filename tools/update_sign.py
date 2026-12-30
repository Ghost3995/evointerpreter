"""v3.75 一鍵更新的簽章工具（只在開發者的電腦上用；私鑰不進 repo、不進安裝檔）。

  python tools/update_sign.py keygen main            產生金鑰，私鑰用 Windows 帳號加密存在 ~/.evointerpreter_signing/main.key，印出公鑰
  python tools/update_sign.py export main D:/x.txt   匯出私鑰備份（沒有加密！放隨身碟或密碼管理器，不要留在電腦上）
  python tools/update_sign.py restore main D:/x.txt  從備份還原
  python tools/update_sign.py sign 安裝檔.exe --version 4.0.0 --disk-mb 3000   在安裝檔旁邊寫出 update.json
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import sys
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import self_update, signed_update as su  # noqa: E402
from app.config import protect_secret, unprotect_secret  # noqa: E402

KEY_DIR = Path.home() / ".evointerpreter_signing"
_PRIV_MAGIC = 0x32534345  # BCRYPT_ECDSA_PRIVATE_P256_MAGIC
_b, _H = su._bcrypt, su._H
_UL = wintypes.ULONG
for _n, _a in {
    "BCryptGenerateKeyPair": [_H, ctypes.POINTER(_H), _UL, _UL],
    "BCryptFinalizeKeyPair": [_H, _UL],
    "BCryptExportKey": [_H, _H, wintypes.LPCWSTR, ctypes.c_char_p, _UL, ctypes.POINTER(_UL), _UL],
    "BCryptSignHash": [_H, ctypes.c_void_p, ctypes.c_char_p, _UL, ctypes.c_char_p, _UL, ctypes.POINTER(_UL), _UL],
}.items():
    getattr(_b, _n).argtypes, getattr(_b, _n).restype = _a, ctypes.c_long


def _ok(status: int, what: str) -> None:
    if status != 0:
        raise OSError(f"{what} failed: 0x{status & 0xFFFFFFFF:08X}")


def _algorithm():
    alg = _H()
    _ok(_b.BCryptOpenAlgorithmProvider(ctypes.byref(alg), "ECDSA_P256", None, 0), "open")
    return alg


def generate() -> bytes:
    """回傳 X||Y||d（96 bytes）。"""
    alg, key, n = _algorithm(), _H(), _UL()
    _ok(_b.BCryptGenerateKeyPair(alg, ctypes.byref(key), 256, 0), "generate")
    _ok(_b.BCryptFinalizeKeyPair(key, 0), "finalize")
    buf = ctypes.create_string_buffer(104)
    _ok(_b.BCryptExportKey(key, None, "ECCPRIVATEBLOB", buf, 104, ctypes.byref(n), 0), "export")
    _b.BCryptDestroyKey(key)
    _b.BCryptCloseAlgorithmProvider(alg, 0)
    return buf.raw[8:104]


def sign(private: bytes, data: bytes) -> bytes:
    if len(private) != 96:
        raise ValueError("private key must be 96 bytes")
    alg, key, n = _algorithm(), _H(), _UL()
    blob = _PRIV_MAGIC.to_bytes(4, "little") + (32).to_bytes(4, "little") + private
    _ok(_b.BCryptImportKeyPair(alg, None, "ECCPRIVATEBLOB", ctypes.byref(key), blob, len(blob), 0), "import")
    sig = ctypes.create_string_buffer(64)
    _ok(_b.BCryptSignHash(key, None, hashlib.sha256(data).digest(), 32, sig, 64, ctypes.byref(n), 0), "sign")
    _b.BCryptDestroyKey(key)
    _b.BCryptCloseAlgorithmProvider(alg, 0)
    return base64.b64encode(sig.raw)


def envelope_for(private: bytes, installer: Path, version: str, disk_mb: int = 0) -> bytes:
    h = hashlib.sha256()
    with installer.open("rb") as f:
        while chunk := f.read(su.CHUNK):
            h.update(chunk)
    raw = json.dumps({"schema": su.SCHEMA, "product": su.PRODUCT, "version": version, "file": installer.name,
                      "size": installer.stat().st_size, "sha256": h.hexdigest(), "disk_mb": disk_mb}, indent=1).encode()
    env = su.make_envelope(raw, sign(private, raw))
    su.read_manifest(*su.open_envelope(env), (private[:64],), "0.0.0")  # 自己先照 App 的規則讀一次
    return env


def _key_path(name: str) -> Path:
    return KEY_DIR / f"{name}.key"


def load(name: str) -> bytes:
    text, _plain = unprotect_secret(_key_path(name).read_text(encoding="ascii"))
    if not text:
        raise SystemExit("這把金鑰解不開（只有產生它的 Windows 帳號能用），請用備份還原。")
    return bytes.fromhex(text)


def store(name: str, private: bytes) -> None:
    p = _key_path(name)
    if p.exists():
        raise SystemExit(f"{p} 已經存在，不覆蓋。")
    text = protect_secret(private.hex())
    if not text.startswith("dpapi:"):
        raise SystemExit("Windows 加密失敗，沒有存檔。")
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="ascii")


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for cmd in ("keygen", "export", "restore"):
        s = sub.add_parser(cmd)
        s.add_argument("name")
        if cmd != "keygen":
            s.add_argument("file", type=Path)
    s = sub.add_parser("sign")
    s.add_argument("installer", type=Path)
    s.add_argument("--version", required=True)
    s.add_argument("--disk-mb", type=int, default=0)
    s.add_argument("--key", default="main")
    a = ap.parse_args()
    if a.cmd == "keygen":
        private = generate()
        store(a.name, private)
        print("public key:", private[:64].hex())
    elif a.cmd == "export":
        if a.file.exists():
            raise SystemExit("檔案已經存在，不覆蓋。")
        a.file.write_text(load(a.name).hex(), encoding="ascii")
        print("exported; public key:", load(a.name)[:64].hex())
    elif a.cmd == "restore":
        private = bytes.fromhex(a.file.read_text(encoding="ascii").strip())
        if not su.verify_p256(private[:64], b"check", base64.b64decode(sign(private, b"check"))):
            raise SystemExit("備份內容不對。")
        store(a.name, private)
        print("public key:", private[:64].hex())
    else:
        private = load(a.key)
        if private[:64] not in self_update.public_keys():
            raise SystemExit("這把金鑰的公鑰不在 app/self_update.py 的 PUBLIC_KEYS_HEX，App 不會接受。")
        out = a.installer.with_name("update.json")
        out.write_bytes(envelope_for(private, a.installer, a.version, a.disk_mb))
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
