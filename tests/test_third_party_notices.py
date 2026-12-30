"""v3.22 公開前健檢：第三方授權聲明（app/THIRD_PARTY_NOTICES.md）跟實際用到的東西對得上。

執行：.\.venv\Scripts\python.exe tests\test_third_party_notices.py
- 開發環境裡會打包進 App 的每個 Python 套件都要寫進聲明（新增套件忘了寫就失敗）；只用來打包／檢查的工具除外。
- 每種隨選下載的離線包（Whisper、VAD、CAM++、Hy-MT3＋llama.cpp、Argos、Kokoro＋espeak-ng）都要有授權。
- 有限制的授權要講清楚：espeak-ng 是 GPL，PyAV 內附 FFmpeg 是 LGPL（v4.0.2 起不放 x264／x265）。NLLB（非商業）v3.38.2 已移除，聲明要寫已移除。
- 聲明放在 app\ 資料夾（QuickUpdate 會帶到），「關於與支持」有按鈕打開它；英文介面有翻譯。
"""
from __future__ import annotations

import importlib.metadata as md
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ok = True
# 只在開發／打包時用、不進 App 的套件
DEV_ONLY = {"pyinstaller", "pyinstaller-hooks-contrib", "altgraph", "pefile", "pywin32-ctypes", "ruff",
            "pyside6-pdf", "pyside6-webengine"}
NVIDIA = {"nvidia-cublas-cu12": "cublas", "nvidia-cudnn-cu12": "cudnn", "nvidia-cuda-nvrtc-cu12": "nvrtc"}


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:400]}"))
    ok &= bool(cond)


def norm(s: str) -> str:
    return re.sub(r"[-_.]+", "-", s.lower())


def main() -> int:
    path = ROOT / "app" / "THIRD_PARTY_NOTICES.md"
    check("聲明檔在 app 資料夾", path.is_file(), path)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    low = norm(text)

    print("[1] 打包的 Python 套件都有寫")
    missing = []
    for d in md.distributions():
        name = norm(d.metadata["Name"])
        if name in DEV_ONLY:
            continue
        key = NVIDIA.get(name, name)
        if key not in low:
            missing.append(d.metadata["Name"])
    check("每個套件都在聲明裡", not missing, missing)

    print("[2] 隨選下載的模型與引擎")
    for word in ("Whisper", "Silero VAD", "CAM++", "Hy-MT3", "llama.cpp", "Argos", "OPUS-MT", "Kokoro", "espeak-ng"):
        check(f"有 {word}", word.lower() in text.lower())
    from app import offline_nmt  # noqa: E402

    kinds = {p.kind for p in offline_nmt.OFFLINE_PACK_CATALOG}
    words = {"argos": "Argos", "hymt": "Hy-MT3", "hymt7b": "Hy-MT3-7B", "voice": "Kokoro", "dict": "CC-CEDICT", "asr": "whisper.cpp", "cuda": "cuBLAS"}
    check("內顯辨識加速包的來源與授權都寫了（v3.29）", "Whisper.net.Runtime.Vulkan" in text and "ggerganov/whisper.cpp" in text
          and "nuget.org" in text)
    check("辭典包兩個來源與授權都寫了（v3.26）", "CC BY-SA 4.0" in text and "政府資料開放授權條款第 1 版" in text and "國家教育研究院" in text)
    check("離線包每一種都對應得到聲明", kinds <= set(words) and all(words[k] in text for k in kinds), kinds)

    print("[3] 有限制的授權講清楚")
    check("NLLB 不在授權表（v3.38.2 已移除）", not any("NLLB" in ln and ln.startswith("|") for ln in text.splitlines()))
    check("聲明寫 NLLB 已移除", any("NLLB" in ln and "移除" in ln for ln in text.splitlines()))
    espeak_line = next((ln for ln in text.splitlines() if ln.startswith("| espeak-ng")), "")
    check("espeak-ng 標 GPL-3.0", "GPL-3.0" in espeak_line, espeak_line)
    av_line = next((ln for ln in text.splitlines() if ln.startswith("| av")), "")
    check("PyAV 註明內附 FFmpeg 是 LGPL、沒有放 x264／x265（v4.0.2）", "FFmpeg" in av_line and "LGPL-3.0" in av_line and "encoder_stubs" in av_line, av_line)
    check("PySide6 標 LGPL-3.0", any("PySide6" in ln and "LGPL-3.0" in ln for ln in text.splitlines()))
    check("CAM++ 標 Apache-2.0", any("CAM++" in ln and "Apache-2.0" in ln for ln in text.splitlines()))
    check("離線包清單已沒有 NLLB（v3.38.2）", "nllb" not in kinds and "nllb_200_int8" in offline_nmt.RETIRED_PACKS, kinds)
    check("不使用 Teams 官方標誌的聲明", "Teams" in text and "商標" in text)

    print("[3b] 套件內附的專有程式庫（v4.0.1）")
    exc = (ROOT / "LICENSE-EXCEPTION.md").read_text(encoding="utf-8")
    pkg = Path(str(md.distribution("ctranslate2").locate_file("ctranslate2")))
    bundled = {p.name for p in pkg.glob("*.dll")} - {"ctranslate2.dll"}
    check("CTranslate2 內附的每個 DLL，授權聲明和 GPL 附加條款都有寫", bundled and all(f"`{n}`" in text and f"`{n}`" in exc for n in bundled), bundled)
    check("ctranslate2.dll 裡有 Intel oneMKL：兩邊都有寫", b"Math Kernel Library" not in (pkg / "ctranslate2.dll").read_bytes() or ("oneMKL" in text and "Math Kernel Library" in exc))
    check("附加條款沒有說安裝檔裡不含這些檔案", "not part of this repository or of the installer" not in exc)
    refs = re.findall(r"`licenses\\([^`]+)`", text)
    check("聲明提到的授權條文檔都在 app\\licenses，而且會隨安裝檔裝上", len(refs) >= 3 and all((ROOT / "app" / "licenses" / r).stat().st_size > 1000 for r in refs), refs)

    print("[4] 安裝與介面")
    iss = (ROOT / "installer" / "setup_patch.iss").read_text(encoding="utf-8")
    check("QuickUpdate 整個 app 資料夾都會裝（含聲明）", 'Source: "..\\app\\*"' in iss)
    ui = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    check("關於頁有「第三方授權」按鈕", 'QPushButton("第三方授權")' in ui and "_open_third_party_notices" in ui)
    from app import ui_overlay  # noqa: E402

    check("按鈕開的路徑就是這個檔", ui_overlay.THIRD_PARTY_NOTICES_PATH.resolve() == path.resolve(), ui_overlay.THIRD_PARTY_NOTICES_PATH)
    from app import i18n  # noqa: E402

    i18n.set_language("en")
    try:
        check("英文介面：按鈕", i18n.t("第三方授權") == "Third-party licenses", i18n.t("第三方授權"))
        for s in (offline_nmt.RETIRED_NOTE, offline_nmt.RETIRED_STATUS):
            check("英文介面：停止支援的包", not i18n.has_cjk(i18n.t(s)), i18n.t(s))
        check("英文介面：找不到檔案", not i18n.has_cjk(i18n.t("找不到 THIRD_PARTY_NOTICES.md，請重新安裝。")))
    finally:
        i18n.set_language("zh")

    print("ALL_NOTICES_CHECKS_PASSED" if ok else "NOTICES_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
