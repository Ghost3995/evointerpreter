"""v4.0.2：安裝檔不放 x264／x265（GPL，只用來編碼影片），換成同名的空檔案；讀影片聲音的結果不能變。

執行：.\\.venv\\Scripts\\python.exe tests\\test_402.py（要先有 build\\encoder_stubs，installer\\encoder_stubs\\build.ps1 會做）
"""
from __future__ import annotations

import hashlib
import importlib.metadata as md
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pefile

ROOT = Path(__file__).resolve().parents[1]
FAILS: list = []
STUBS = {"libx264": "no_x264", "libx265": "no_x265"}
CHILD = r'''
import sys, glob, os, json, hashlib
sys.path.insert(0, sys.argv[1])
import av
out = {"from": av.__file__, "codecs": len(av.codecs_available)}
for f in sorted(glob.glob(sys.argv[2] + "/a.*")):
    h, n = hashlib.sha256(), 0
    with av.open(f) as c:
        r = av.AudioResampler(format="flt", layout="mono", rate=16000)
        for fr in c.decode(audio=0):
            for g in r.resample(fr):
                a = g.to_ndarray(); h.update(a.tobytes()); n += a.size
        pics = 0
        if c.streams.video:
            c.seek(0); pics = sum(1 for _ in c.decode(video=0))
    out[os.path.basename(f)] = [n, h.hexdigest(), pics]
try:
    from fractions import Fraction
    e = av.CodecContext.create("libx264", "w"); e.width = e.height = 64; e.pix_fmt = "yuv420p"; e.time_base = Fraction(1, 25); e.open(); out["x264"] = "opens"
except Exception:
    out["x264"] = "refused"
print(json.dumps(out))
'''


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:400]}"))
    if not cond:
        FAILS.append(name)


def libs() -> Path:
    return Path(str(md.distribution("av").locate_file("av.libs")))


def names_needed(lib: str) -> set:
    codec = next(libs().glob("avcodec-*.dll"))
    return {i.name.decode() for e in pefile.PE(str(codec)).DIRECTORY_ENTRY_IMPORT if e.dll.decode().startswith(lib) for i in e.imports if i.name}


def section_names():
    print("[A] 空檔案補得齊 FFmpeg 要的每個名字")
    for lib, stub in STUBS.items():
        src = (ROOT / "installer" / "encoder_stubs" / f"{stub}.c").read_text(encoding="utf-8")
        have = set(re.findall(r"\b(x26[45]_\w+)\s*[(\[]", src))
        need = names_needed(lib)
        check(f"A1 {lib}：{len(need)} 個名字都有（PyAV 換版本時會變）", need and need <= have, sorted(need - have))
        others = [p.name for p in libs().glob("*.dll") if not p.name.startswith(("avcodec", "libx26"))
                  and any(e.dll.decode().startswith(lib) for e in getattr(pefile.PE(str(p)), "DIRECTORY_ENTRY_IMPORT", []))]
        check(f"A2 只有 avcodec 用到 {lib}", not others, others)
    import ctypes
    import os

    import av  # noqa: F401  先載入，相依的 DLL 才找得到

    os.add_dll_directory(str(libs()))
    c = ctypes.CDLL(str(next(libs().glob("avcodec-*.dll"))))
    c.avcodec_configuration.restype = c.avcodec_license.restype = ctypes.c_char_p
    check("A3 FFmpeg 沒有開 GPL 選項，自己回報 LGPL", b"--enable-gpl" not in c.avcodec_configuration() and b"--enable-nonfree" not in c.avcodec_configuration()
          and c.avcodec_license().startswith(b"LGPL"), c.avcodec_license())


def make_media(folder: Path):
    from fractions import Fraction

    import av
    import numpy as np

    x = (np.sin(np.arange(48000 * 4) * 2 * np.pi * 440 / 48000) * 9000).astype(np.int16)
    for ext, codec, rate, video in (("mp4", "aac", 48000, "libx264"), ("mkv", "libopus", 48000, "libx265"), ("mov", "aac", 48000, "libx264"),
                                    ("m4a", "aac", 44100, ""), ("webm", "libopus", 48000, ""), ("mp3", "libmp3lame", 44100, ""),
                                    ("flac", "flac", 48000, ""), ("wav", "pcm_s16le", 48000, "")):
        with av.open(str(folder / f"a.{ext}"), "w") as c:
            v = c.add_stream(video, rate=Fraction(25)) if video else None
            if v:
                v.width, v.height, v.pix_fmt = 320, 240, "yuv420p"
            s = c.add_stream(codec, rate=rate)
            for i in range(50 if v else 0):
                for p in v.encode(av.VideoFrame.from_ndarray(np.full((240, 320, 3), i * 5, np.uint8), format="rgb24")):
                    c.mux(p)
            for p in v.encode() if v else ():
                c.mux(p)
            f = av.AudioFrame.from_ndarray(x.reshape(1, -1), format="s16", layout="mono")
            f.sample_rate = 48000
            r = av.AudioResampler(format=s.format.name, layout=s.layout.name, rate=rate, frame_size=s.codec_context.frame_size or None)
            for g in r.resample(f) + r.resample(None):
                for p in s.encode(g):
                    c.mux(p)
            for p in s.encode(None):
                c.mux(p)


def section_decode():
    print("[B] 換成空檔案之後，讀出來的聲音一個樣本都不差")
    made = ROOT / "build" / "encoder_stubs"
    if not all((made / f"{s}.dll").is_file() for s in STUBS.values()):
        check("B0 build\\encoder_stubs 要先做好（installer\\encoder_stubs\\build.ps1）", False)
        return
    with tempfile.TemporaryDirectory(prefix="ei402_", ignore_cleanup_errors=True) as t:
        tmp = Path(t)
        make_media(tmp)
        site = libs().parent
        for d in ("av", "av.libs"):
            shutil.copytree(site / d, tmp / "site" / d)
        for lib, stub in STUBS.items():
            shutil.copyfile(made / f"{stub}.dll", next((tmp / "site" / "av.libs").glob(f"{lib}-*.dll")))
        res = []
        for where in (site, tmp / "site"):
            p = subprocess.run([sys.executable, "-X", "utf8", "-c", CHILD, str(where), str(tmp)], capture_output=True, text=True, encoding="utf-8", timeout=120)
            check(f"B1 讀得完（{'原本' if where == site else '空檔案'}）", p.returncode == 0, (p.returncode, p.stderr[-300:]))
            if p.returncode:
                return
            res.append(json.loads(p.stdout.strip().splitlines()[-1]))
        old, new = res
        check("B2 測的真的是換過的那一份", str(tmp).lower() in new["from"].lower() and str(tmp).lower() not in old["from"].lower(), new["from"])
        media = [k for k in old if k.startswith("a.")]
        check(f"B3 {len(media)} 種檔案（含 H.264、H.265 影片）讀出來完全一樣", len(media) == 8 and all(old[k] == new[k] and old[k][0] > 60000 for k in media),
              [(k, old[k][0], new[k][0]) for k in media if old[k] != new[k]])
        check("B4 H.264／H.265 的畫面照樣解得開", all(new[k][2] >= 50 for k in ("a.mp4", "a.mkv", "a.mov")), {k: new[k][2] for k in media})
        check("B5 只有編碼被拒絕", old["x264"] == "opens" and new["x264"] == "refused", (old["x264"], new["x264"]))


def section_package():
    print("[C] 打包")
    spec = (ROOT / "installer" / "EvoInterpreter.spec").read_text(encoding="utf-8")
    ps1 = (ROOT / "installer" / "build_release.ps1").read_text(encoding="utf-8")
    check("C1 打包前先做空檔案，spec 沒換到就停止", "encoder_stubs\\build.ps1" in ps1 and "encoder_stubs" in spec and 'sorted(stubbed) != ["libx264", "libx265"]' in spec)
    used = [f"{p.name}: {m}" for p in [*(ROOT / "app").rglob("*.py"), ROOT / "launcher.py"] for m in re.findall(r"add_stream\(|libx26[45]|h264_|hevc_", p.read_text(encoding="utf-8"))]
    check("C2 App 沒有任何地方編碼影片", not used, used)
    dist = ROOT / "dist" / "EvoInterpreter" / "_internal" / "av.libs"
    if not dist.is_dir():
        print("  INFO  還沒打包，不檢查 dist")
        return
    found = {lib: list(dist.glob(f"{lib}-*.dll")) for lib in STUBS}
    same = {lib: len(f) == 1 and hashlib.sha256(f[0].read_bytes()).digest() == hashlib.sha256((ROOT / "build" / "encoder_stubs" / f"{STUBS[lib]}.dll").read_bytes()).digest()
            for lib, f in found.items()}
    check("C3 dist 裡的兩個檔案是空檔案", all(same.values()), same)
    big = [p.name for p in dist.parent.rglob("*.dll") if p.stat().st_size > 500_000 and (b"H.264/MPEG-4 AVC codec - Copy" in (raw := p.read_bytes()) or b"HEVC encoder version" in raw)]
    check("C4 整個程式資料夾都找不到 x264／x265 的程式碼", not big, big)


def main() -> int:
    for section in (section_names, section_decode, section_package):
        section()
    print(f"V402_FAILED ({len(FAILS)})" if FAILS else "ALL_V402_PASSED")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
