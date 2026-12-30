from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

# 限制底層數學庫與 CUDA 記憶體保留量，降低 Windows Virtual Private Bytes
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")
os.environ.setdefault("CT2_CUDA_ALLOCATOR", "cuda_malloc_async")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

# 讓 PyInstaller 分析打包所有底層依賴，但保持 app/* 位於外部 _internal/app 以便數秒快速增量更新
if False:  # pragma: no cover
    import collections
    import copy
    import ctypes
    import ctypes.wintypes
    import dataclasses
    import difflib
    import datetime
    import faulthandler
    import gc
    import httpx
    import io
    import json
    import logging
    import logging.handlers
    import math
    import numpy
    import onnxruntime
    import pyaudiowpatch
    import queue
    import re
    import subprocess
    import threading
    import time
    import traceback
    import wave
    import ctranslate2
    import faster_whisper
    import faster_whisper.vad
    from PySide6 import QtCore, QtGui, QtNetwork, QtQml, QtQuick, QtQuickControls2, QtWidgets
    # v3.70：app/ 用到的其他模組也列出來（QuickUpdate 只換 app/，打包時沒收進來的模組新版就用不了；
    # 以前靠別的套件順便帶進來，tests/test_370.py 對照 app/ 的 import 檢查）
    import av
    import os
    import pathlib
    import base64
    import calendar
    import contextlib
    import csv
    import email
    import email.utils
    import faster_whisper.utils
    import gzip
    import hashlib
    import html
    import huggingface_hub
    import shiboken6
    import platform
    import psutil
    import secrets
    import shutil
    import socket
    import sqlite3
    import statistics
    import struct
    import tempfile
    import typing
    import urllib.parse
    import uuid
    import xml.sax.saxutils
    import zipfile


_check_dir = ""  # --install-check 用的暫存資料夾（只刪自己建的）
INSTALL_CHECK_LIMIT_S = 150.0  # 比 installer/check_start.ps1 的 180 秒短：先由自己結束


def _guard_install_check(folder: str) -> None:
    """v4.0.5（#126）：在載入任何一個 app 模組之前就開始計時，卡住就自己結束，安裝程式不會一直等。"""
    import shutil
    import threading

    def _stop() -> None:
        shutil.rmtree(folder, ignore_errors=True)
        os._exit(21)

    t = threading.Timer(float(os.environ.get("EI_TEST_CHECK_LIMIT") or INSTALL_CHECK_LIMIT_S), _stop)
    t.daemon = True
    t.start()


def _bootstrap() -> int:
    if "--install-check" not in sys.argv:
        return _run()
    try:
        return _run()
    except BaseException:  # noqa: BLE001 — 檔案不完整、載入失敗：回報沒過，不要跳錯誤視窗等人按
        if _check_dir:
            import shutil

            shutil.rmtree(_check_dir, ignore_errors=True)
        os._exit(3)


def _run() -> int:
    if "--install-check" in sys.argv:
        # v4.0：安裝程式問「新版開得起來嗎」。使用者的資料一個字都不能動，所以在載入 app 之前就換成空的資料夾
        global _check_dir
        import tempfile

        os.environ["LOCALAPPDATA"] = _check_dir = tempfile.mkdtemp(prefix="ei_check_")
        _guard_install_check(_check_dir)
        os.environ["QT_QPA_PLATFORM"] = "offscreen"  # 不在畫面上閃一個視窗
    if getattr(sys, "frozen", False):
        bundle_dir = str(Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)))
    else:
        bundle_dir = str(Path(__file__).resolve().parent)

    if bundle_dir not in sys.path:
        sys.path.insert(0, bundle_dir)

    entry = importlib.import_module("app.entry")
    return int(entry.main())


if __name__ == "__main__":
    raise SystemExit(_bootstrap())
