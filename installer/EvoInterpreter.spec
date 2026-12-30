# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

PROJECT_ROOT = Path(SPECPATH).resolve().parent

datas = [
    (str(PROJECT_ROOT / "audio_helper" / "publish_standalone" / "TeamsAudioCapture.exe"), "audio_helper"),
    (str(PROJECT_ROOT / "installer" / "runtime_abi_v1.txt"), "."),
]
# 將 app/*.py 與 app/qml/* 放到外部 _internal/app，不編入 PYZ 內核，以支援 2 秒快速增量更新
app_dir = PROJECT_ROOT / "app"
for f in app_dir.rglob("*"):
    if f.is_file() and "__pycache__" not in f.parts and f.suffix.lower() not in (".pyc", ".pyo"):
        rel_parent = f.parent.relative_to(PROJECT_ROOT).as_posix()
        datas.append((str(f), rel_parent))

datas += collect_data_files("faster_whisper")

binaries = []
binaries += collect_dynamic_libs("ctranslate2")
binaries += collect_dynamic_libs("onnxruntime")

# v4.0：NVIDIA 的 cuBLAS／cuDNN（864 MB）不放進安裝檔，需要時才下載（app/cuda_pack.py）。ctranslate2 自己帶的 cudnn64_9.dll 照舊。

excludes = [
    "app",
    "app.audio_capture",
    "app.config",
    "app.diagnostics",
    "app.entry",
    "app.pipeline",
    "app.translator",
    "app.ui_overlay",
    "app.vad_asr",
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtSensors",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSerialPort",
    "PySide6.QtNfc",
    "PySide6.QtBluetooth",
    "tkinter",
    "matplotlib",
    "scipy",
    "torch",
]

a = Analysis(
    [str(PROJECT_ROOT / "launcher.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        "faster_whisper",
        "faster_whisper.vad",
        "ctranslate2",
        "onnxruntime",
        "pyaudiowpatch",
        "httpx",
        "numpy",
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtNetwork",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        "PySide6.QtQuickControls2",
        "PySide6.QtWidgets",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

DROP_SUBSTRINGS = (
    "qt6webengine",
    "qt6pdf",
    "qt6quick3d",
    "qt6charts",
    "qt6multimedia",
    "qt6designer",
    "qt6help",
    "qtwebengine",
    # v4.0.3：Qt 的這幾個附加模組只有 GPL-3.0（沒有 LGPL），App 用不到 → 不放進安裝檔
    "qt6datavisualization", "/qml/qtdatavisualization",
    "qt6graphs", "/qml/qtgraphs",
    "qt6virtualkeyboard", "qtvirtualkeyboardplugin", "/qml/qtquick/virtualkeyboard",
    "qt6quicktimeline", "/qml/qtquick/timeline",
    "qt6shadertools", "/qml/qt5compat",
    "/qml/qtcharts", "/qml/qtquick3d",
)


def _keep_binary(entry) -> bool:
    dest_lower = entry[0].replace("\\", "/").lower()
    src_lower = entry[1].replace("\\", "/").lower()
    if any(s in dest_lower for s in DROP_SUBSTRINGS):
        return False
    # nvidia 套件裡的檔案一個都不放（hook 會自動帶進來）
    return not (dest_lower.startswith("nvidia/") or "/site-packages/nvidia/" in src_lower)


seen_dest = set()
filtered_bins = []
for b in a.binaries:
    key = b[0].replace("\\", "/").lower()
    if key in seen_dest:
        continue
    if _keep_binary(b):
        seen_dest.add(key)
        filtered_bins.append(b)
# v4.0.2：不放 x264／x265（GPL，只用來編碼影片，App 用不到）；FFmpeg 的 avcodec 需要這兩個檔名，換成空的替身
stubbed = []
for i, b in enumerate(filtered_bins):
    name = Path(b[0]).name.lower()
    for lib in ("libx264", "libx265"):
        if name.startswith(lib):
            stub = PROJECT_ROOT / "build" / "encoder_stubs" / f"no_{lib[3:]}.dll"
            if not stub.is_file():
                raise SystemExit(f"{stub} is missing: run installer\\encoder_stubs\\build.ps1 first")
            filtered_bins[i] = (b[0], str(stub), b[2])
            stubbed.append(lib)
if sorted(stubbed) != ["libx264", "libx265"]:
    raise SystemExit(f"expected exactly one libx264 and one libx265 in PyAV, found {stubbed}")
a.binaries = filtered_bins
a.datas = [d for d in a.datas if not any(s in d[0].replace("\\", "/").lower() for s in DROP_SUBSTRINGS)]

pyz = PYZ(a.pure)

icon_path = PROJECT_ROOT / "installer" / "app_icon.ico"

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="EvoInterpreter",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(icon_path) if icon_path.exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="EvoInterpreter",
)
