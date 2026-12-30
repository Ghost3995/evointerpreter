"""收集安裝檔裡每個元件的授權全文 → app/licenses/third-party/<元件>.txt（隨 app 資料夾一起安裝）。

  .venv\\Scripts\\python.exe tools\\collect_licenses.py            # 重新收集（換套件版本後跑一次，會上網抓原生程式庫的條文）
  .venv\\Scripts\\python.exe tools\\collect_licenses.py --check dist\\EvoInterpreter   # 打包後：每個檔案都對應得到條文才算過

PyInstaller 只會替幾個套件帶上 *.dist-info，所以不能說「條文在 _internal 的 dist-info 裡」。
"""
from __future__ import annotations

import argparse
import fnmatch
import importlib.metadata as md
import re
import sys
import urllib.request
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "app" / "licenses" / "third-party"
# 只在開發／打包時用、不進 App 的套件
DEV_ONLY = {"pyinstaller-hooks-contrib", "altgraph", "pefile", "pywin32-ctypes", "ruff", "pyside6-pdf", "pyside6-webengine"}
NVIDIA_DOWNLOAD = {"nvidia-cublas-cu12", "nvidia-cudnn-cu12", "nvidia-cuda-nvrtc-cu12"}  # 不在安裝檔裡，使用者按了才下載
QT = {"pyside6", "pyside6-addons", "pyside6-essentials", "shiboken6"}
LICENSE_FILE = re.compile(r"(?i)^(licen[cs]e|copying|notice|thirdpartynotices|authors)")
GH = "https://raw.githubusercontent.com/"
APACHE = "https://www.apache.org/licenses/LICENSE-2.0.txt"
# 套件自己沒帶條文、或是別人編進去的原生程式庫：從原專案對應的版本抓
FETCH: Dict[str, List[str]] = {
    "ctranslate2": [GH + "OpenNMT/CTranslate2/v4.9.1/LICENSE"],
    "tokenizers": [GH + "huggingface/tokenizers/v0.23.3/LICENSE"],
    "flatbuffers": [GH + "google/flatbuffers/v25.12.19/LICENSE"],
    "ffmpeg": [GH + "FFmpeg/FFmpeg/n8.1.3/LICENSE.md", GH + "FFmpeg/FFmpeg/n8.1.3/COPYING.LGPLv3"],
    "bwlame": [GH + "basswood-io/bwlame/v4.1.0/LICENSE"],
    "opus": [GH + "xiph/opus/v1.6.1/COPYING"],
    "dav1d": ["https://code.videolan.org/videolan/dav1d/-/raw/1.5.4/COPYING"],
    "svt-av1": ["https://gitlab.com/AOMediaCodec/SVT-AV1/-/raw/v4.3.0/LICENSE.md", "https://gitlab.com/AOMediaCodec/SVT-AV1/-/raw/v4.3.0/PATENTS.md"],
    "libvpx": [GH + "webmproject/libvpx/v1.17.0/LICENSE", GH + "webmproject/libvpx/v1.17.0/PATENTS"],
    "libwebp": [GH + "webmproject/libwebp/v1.6.0/COPYING", GH + "webmproject/libwebp/v1.6.0/PATENTS"],
    "libvmaf": [GH + "Netflix/vmaf/v3.2.1/LICENSE"],
    "libvpl": [GH + "intel/libvpl/v2.17.0/LICENSE"],
    "nv-codec-headers": [GH + "FFmpeg/nv-codec-headers/n13.0.19.1/include/ffnvcodec/nvEncodeAPI.h"],
    "amf-headers": [GH + "GPUOpen-LibrariesAndSDKs/AMF/v1.5.3/LICENSE.txt"],
    "gcc-runtime": [GH + "gcc-mirror/gcc/releases/gcc-14/COPYING.RUNTIME"],
    "libiconv": [GH + "basswood-io/bwlame/v4.1.0/LICENSE"],
    "winpthreads": [GH + "mingw-w64/mingw-w64/master/mingw-w64-libraries/winpthreads/COPYING"],
    "zlib": [GH + "madler/zlib/v1.3.1/LICENSE"],
    "openssl": [APACHE],
    "libffi": [GH + "libffi/libffi/v3.4.4/LICENSE"],
    "sqlite": ["https://www.sqlite.org/copyright.html"],
    "expat": [GH + "libexpat/libexpat/R_2_6_4/expat/COPYING"],
    "mpdecimal": [GH + "python/cpython/3.11/Modules/_decimal/libmpdec/mpdecimal.h"],
    "xz": ["https://raw.githubusercontent.com/tukaani-project/xz/v5.2.5/COPYING"],
    "silero-vad": [GH + "snakers4/silero-vad/v6.0/LICENSE"],
    "3d-speaker": [GH + "modelscope/3D-Speaker/main/LICENSE"],
    "mesa-llvmpipe": ["https://gitlab.freedesktop.org/mesa/mesa/-/raw/main/docs/license.rst"],
}
# 套件有帶條文，但只是一段聲明或少了內附的原生程式庫 → 再加上這些
ALSO = {"pyaudiowpatch": [GH + "PortAudio/portaudio/v19.7.0/LICENSE.txt", APACHE]}
NOTE = {
    "sqlite": "SQLite is in the public domain: https://www.sqlite.org/copyright.html\n",
    "openssl": "OpenSSL 3 (libcrypto-3-x64.dll, libssl-3-x64.dll). Copyright 1998-2024 The OpenSSL Project Authors.\n",
    "microsoft-cpp-runtime": (
        "Microsoft Visual C++ Runtime and Universal C Runtime (msvcp140*.dll, vcruntime140*.dll, ucrtbase.dll, api-ms-win-*.dll)\n"
        "Copyright (c) Microsoft Corporation. All rights reserved.\n\n"
        "These files are Microsoft redistributables (\"Distributable Code\"), shipped unmodified as part of this program under the\n"
        "Microsoft Software License Terms for Visual Studio:\n"
        "  https://visualstudio.microsoft.com/license-terms/\n"
        "  https://learn.microsoft.com/visualstudio/releases/2022/redistribution\n"
        "They are not covered by this program's GPL license. The Python license file (python.txt) repeats Microsoft's conditions\n"
        "for the copies that come with Python.\n"),
    "qt": (
        "Qt 6.12 and Qt for Python (PySide6, shiboken6). Copyright (C) The Qt Company Ltd. and other contributors.\n"
        "Used under the GNU LGPL version 3 (text below; the GNU GPL version 3 it refers to is LICENSE.txt in the program folder).\n"
        "The Qt and PySide6 DLLs are separate files in _internal\\PySide6 and _internal\\shiboken6 and may be replaced.\n"
        "Source code: https://download.qt.io/official_releases/qt/6.12/ and https://download.qt.io/official_releases/QtForPython/pyside6/\n"
        "Third-party code inside Qt: https://doc.qt.io/qt-6/licenses-used-in-qt.html\n\n"),
    "nv-codec-headers": "Only the license comment at the top of the header applies here (MIT).\n",
    "mpdecimal": "Only the license comment at the top of the header applies here (BSD-2-Clause).\n",
}
HEAD_COMMENT_ONLY = {"nv-codec-headers", "mpdecimal"}
# 打包後的檔案 → 條文檔。依序比對（fnmatch，小寫、/ 分隔，相對於 _internal）；對不到＝新東西沒寫授權
FILES: List[Tuple[str, str]] = [
    ("app/models/campplus*", "3d-speaker"), ("app/models/*", "unlisted-model"), ("faster_whisper/assets/silero*", "silero-vad"),
    ("app/*", ""), ("runtime_abi_v1.txt", ""), ("*.dist-info/*", ""),
    ("audio_helper/*", "dotnet-runtime"),
    ("av.libs/avcodec*", "ffmpeg"), ("av.libs/avdevice*", "ffmpeg"), ("av.libs/avfilter*", "ffmpeg"), ("av.libs/avformat*", "ffmpeg"),
    ("av.libs/avutil*", "ffmpeg"), ("av.libs/swresample*", "ffmpeg"), ("av.libs/swscale*", "ffmpeg"),
    ("av.libs/libsvtav1*", "svt-av1"), ("av.libs/libdav1d*", "dav1d"), ("av.libs/libgcc*", "gcc-runtime"), ("av.libs/libstdc++*", "gcc-runtime"),
    ("av.libs/libiconv*", "libiconv"), ("av.libs/libopus*", "opus"), ("av.libs/libsharpyuv*", "libwebp"), ("av.libs/libwebp*", "libwebp"),
    ("av.libs/libvmaf*", "libvmaf"), ("av.libs/libvpl*", "libvpl"), ("av.libs/libvpx*", "libvpx"), ("av.libs/libwinpthread*", "winpthreads"),
    ("av.libs/zlib*", "zlib"), ("av.libs/libx264*", ""), ("av.libs/libx265*", ""),  # x264／x265 是我們自己的空檔案
    ("av/*", "av"), ("ctranslate2/libiomp5md.dll", "../Intel-OpenMP-LICENSE"), ("ctranslate2/cudnn64_9.dll", "../NVIDIA-cuDNN-LICENSE"),
    ("ctranslate2/*", "ctranslate2"), ("numpy.libs/msvcp*", "microsoft-cpp-runtime"), ("numpy.libs/*", "numpy"), ("numpy/*", "numpy"),
    ("onnxruntime/*", "onnxruntime"), ("pyside6/opengl32sw.dll", "mesa-llvmpipe"),
    ("pyside6/msvcp*", "microsoft-cpp-runtime"), ("pyside6/vcruntime*", "microsoft-cpp-runtime"), ("shiboken6/msvcp*", "microsoft-cpp-runtime"),
    ("shiboken6/vcruntime*", "microsoft-cpp-runtime"), ("pyside6/*", "qt"), ("shiboken6/*", "qt"),
    ("_portaudio*", "pyaudiowpatch"), ("libcrypto*", "openssl"), ("libssl*", "openssl"), ("libffi*", "libffi"), ("sqlite3.dll", "sqlite"),
    ("pyexpat.pyd", "expat"), ("_decimal.pyd", "mpdecimal"), ("_lzma.pyd", "xz"),
    ("msvcp*", "microsoft-cpp-runtime"), ("vcruntime*", "microsoft-cpp-runtime"), ("ucrtbase.dll", "microsoft-cpp-runtime"),
    ("api-ms-win-*", "microsoft-cpp-runtime"), ("python3*.dll", "python"), ("base_library.zip", "python"), ("*.pyd", "python"),
    ("yaml/*", "pyyaml"), ("setuptools/*", "setuptools"),
]


def norm(s: str) -> str:
    return re.sub(r"[-_.]+", "-", s.lower())


def shipped_packages() -> Dict[str, md.Distribution]:
    """會進安裝檔的 Python 套件（正規化名稱 → 套件）。"""
    out = {norm(d.metadata["Name"]): d for d in md.distributions()}
    return {n: d for n, d in sorted(out.items()) if n not in DEV_ONLY | NVIDIA_DOWNLOAD}


def license_for(package: str) -> str:
    return "qt" if package in QT else package


def package_texts(dist: md.Distribution) -> List[Tuple[str, str]]:
    found = []
    for f in dist.files or []:
        rel = str(f).replace("\\", "/")
        in_info = ".dist-info/" in rel
        top = norm(dist.metadata["Name"]).replace("-", "_")
        if LICENSE_FILE.match(Path(rel).name) and (in_info or rel.count("/") == 1 and rel.split("/")[0] == top) and not rel.endswith(".py"):
            found.append((rel, Path(str(dist.locate_file(f))).read_text(encoding="utf-8", errors="replace")))
    return found


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "license-collector"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read().decode("utf-8", errors="replace")


def _write(name: str, parts: List[Tuple[str, str]]) -> None:
    body = NOTE.get(name, "")
    if name in HEAD_COMMENT_ONLY:
        parts = [(src, txt[: txt.index("*/") + 2]) for src, txt in parts]
    if name != "sqlite":  # 公有領域：說明就夠，不存整頁網頁
        body += "\n".join(f"===== {src} =====\n\n{txt.strip()}\n" for src, txt in parts)
    body = "\n".join(ln.rstrip() for ln in body.replace("\r\n", "\n").split("\n"))
    (OUT / f"{name}.txt").write_text(body, encoding="utf-8", newline="\n")


def collect() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    bad = []
    for old in OUT.glob("*.txt"):
        old.unlink()
    for name, dist in shipped_packages().items():
        if name in QT or name in FETCH:
            continue
        texts = package_texts(dist) + [(u, _get(u)) for u in ALSO.get(name, [])]
        if texts:
            _write(name, texts)
        else:
            bad.append(name)
    for name, urls in FETCH.items():
        try:
            _write(name, [(u, _get(u)) for u in urls])
        except Exception as exc:  # noqa: BLE001
            bad.append(f"{name}: {type(exc).__name__} {exc}")
    _write("qt", [("LGPL-3.0", (ROOT / "app" / "licenses" / "LGPL-3.0.txt").read_text(encoding="utf-8"))])
    _write("microsoft-cpp-runtime", [])
    _write("python", [("LICENSE.txt", (Path(sys.base_prefix) / "LICENSE.txt").read_text(encoding="utf-8", errors="replace"))])
    nuget = Path.home() / ".nuget" / "packages"
    packs = sorted((nuget / "microsoft.netcore.app.runtime.win-x64").glob("8.*"))
    if packs:
        _write("dotnet-runtime", [(f, (packs[-1] / f).read_text(encoding="utf-8", errors="replace")) for f in ("LICENSE.TXT", "THIRD-PARTY-NOTICES.TXT")])
    else:
        bad.append("dotnet-runtime: no runtime pack in the NuGet cache")
    print(f"{len(list(OUT.glob('*.txt')))} license files, {sum(p.stat().st_size for p in OUT.glob('*.txt')) // 1024} KB")
    for b in bad:
        print("MISSING", b)
    return 1 if bad else 0


def unmapped(internal: Path) -> List[str]:
    """打包好的資料夾裡，對不到條文檔的檔案。"""
    out = []
    for f in sorted(p for p in Path(internal).rglob("*") if p.is_file()):
        rel = f.relative_to(internal).as_posix().lower()
        lic = next((name for pat, name in FILES if fnmatch.fnmatch(rel, pat)), None)
        if lic is None:  # 剩下的是「套件名/檔案」
            lic = norm(rel.split("/")[0])
        if lic and not (OUT / f"{lic}.txt").resolve().is_file():
            out.append(f"{rel} -> {lic}")
    return out


def build_paths(dist: Path) -> List[str]:
    """打包好的檔案裡有沒有這台電腦的帳號路徑（編譯器會把原始碼／符號檔的位置寫進 exe）。"""
    user = re.escape(Path.home().name.encode())
    ascii_pat = re.compile(rb"(?i)users[\\/]+" + user + rb"[\\/]")
    wide_pat = re.compile(re.escape(f"Users\\{Path.home().name}\\".encode("utf-16le")), re.I)
    return [p.relative_to(dist).as_posix() for p in sorted(Path(dist).rglob("*"))
            if p.is_file() and (lambda b: ascii_pat.search(b) or wide_pat.search(b))(p.read_bytes())]


def check(dist: Path) -> int:
    internal = dist / "_internal" if (dist / "_internal").is_dir() else dist
    bad = [f"package {n}" for n in shipped_packages() if not (OUT / f"{license_for(n)}.txt").is_file()] + unmapped(internal)
    if not (internal / "app" / "licenses" / "third-party" / "python.txt").is_file():
        bad.append("license texts are not in the build")
    bad += [f"build machine path inside {f}" for f in build_paths(dist)]
    print("LICENSES_OK" if not bad else "LICENSES_MISSING\n" + "\n".join(bad[:60]))
    return 1 if bad else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", type=Path)
    a = ap.parse_args()
    sys.exit(check(a.check) if a.check else collect())
