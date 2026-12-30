"""v3.25 畫面文字辨識（本機 Windows 內建 OCR，不裝任何套件、不連網）。

給「影片名牌自動填講者」用（app/name_cards.py）：
- capture_window_gray()：PrintWindow 把目標視窗畫成灰階位元組（寬度縮到 MAX_W 以內），全程在記憶體，不寫檔。
- OcrWorker：一個常駐的 PowerShell 子行程（Windows.Media.Ocr），畫面用 base64 從 stdin 送進去，
  逐行逐字（含位置）從 stdout 讀回來。每張約 0.1 秒；不用每次重開 PowerShell（重開一次要 0.5 秒以上）。
  卡住或壞掉：逾時就砍掉重開，最多重開 MAX_RESTARTS 次，之後這次執行不再用（不影響字幕）。

記錄檔只寫次數與耗時，不寫辨識到的文字（U15）。
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import logging
import os
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

import numpy as np

_log = logging.getLogger(__name__)

MAX_W = 1280  # 送去辨識的畫面寬度上限（4K 全螢幕的名牌縮到這個寬度仍有 30 px 以上）
MIN_SIDE = 160
BLACK_MEAN = 6.0  # 平均亮度低於這個值 = 抓到全黑（受保護的影片、硬體疊加層）：不辨識


@dataclass(frozen=True)
class OcrWord:
    text: str
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True)
class OcrLine:
    words: Tuple[OcrWord, ...]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def x(self) -> int:
        return min(w.x for w in self.words)

    @property
    def y(self) -> int:
        return min(w.y for w in self.words)

    @property
    def right(self) -> int:
        return max(w.x + w.w for w in self.words)

    @property
    def h(self) -> int:
        return max(w.h for w in self.words)


# ---------------------------------------------------------------------------
# 視窗 → 灰階畫面
# ---------------------------------------------------------------------------


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


def _win():
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    g32 = ctypes.WinDLL("gdi32", use_last_error=True)
    u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u32.IsWindow.argtypes = [wt.HWND]
    u32.IsIconic.argtypes = [wt.HWND]
    u32.GetWindowDC.argtypes = [wt.HWND]
    u32.GetWindowDC.restype = wt.HDC
    u32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    u32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    g32.CreateCompatibleDC.argtypes = [wt.HDC]
    g32.CreateCompatibleDC.restype = wt.HDC
    g32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    g32.CreateCompatibleBitmap.restype = wt.HBITMAP
    g32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    g32.SelectObject.restype = wt.HGDIOBJ
    g32.DeleteObject.argtypes = [wt.HGDIOBJ]
    g32.DeleteDC.argtypes = [wt.HDC]
    g32.SetStretchBltMode.argtypes = [wt.HDC, ctypes.c_int]
    g32.StretchBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.DWORD]
    g32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
    return u32, g32


_WIN = None


def to_gray(bgra: np.ndarray) -> np.ndarray:
    """(h, w, 4) BGRA → (h, w) 灰階。"""
    b, g, r = bgra[..., 0].astype(np.uint16), bgra[..., 1].astype(np.uint16), bgra[..., 2].astype(np.uint16)
    return ((b * 29 + g * 150 + r * 77) >> 8).astype(np.uint8)


def stretch_contrast(w: int, h: int, gray: bytes) -> bytes:
    """把亮度拉開到整個範圍（第 2–98 百分位）。實測真的瀏覽器畫面：原圖 9 張讀到 6 張、拉開後 9 張全讀到；
    但畫出來的測試圖相反（21 → 16），所以兩種都試（name_cards.read_cards）。"""
    a = np.frombuffer(gray, dtype=np.uint8)
    lo, hi = np.percentile(a, (2, 98))
    if hi - lo < 40:
        return gray
    return np.clip((a.astype(np.float32) - lo) * (255.0 / (hi - lo)), 0, 255).astype(np.uint8).tobytes()


def capture_window_gray(hwnd: int, max_w: int = MAX_W) -> Optional[Tuple[int, int, bytes]]:
    """把視窗目前的畫面抓成灰階 (寬, 高, 位元組)。縮小、最小化、抓不到、全黑都回 None。只在記憶體，不寫檔。"""
    global _WIN
    if os.name != "nt" or not hwnd:
        return None
    if _WIN is None:
        _WIN = _win()
    u32, g32 = _WIN
    if not u32.IsWindow(hwnd) or u32.IsIconic(hwnd):
        return None
    rect = wt.RECT()
    if not u32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w < MIN_SIDE or h < MIN_SIDE:
        return None
    scale = min(1.0, max_w / float(w))
    ow, oh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    hdc_win = u32.GetWindowDC(hwnd)
    if not hdc_win:
        return None
    dc_full = bmp_full = old_full = dc_out = bmp_out = old_out = None
    try:
        dc_full = g32.CreateCompatibleDC(hdc_win)
        bmp_full = g32.CreateCompatibleBitmap(hdc_win, w, h)
        if not dc_full or not bmp_full:
            return None
        old_full = g32.SelectObject(dc_full, bmp_full)
        if not (u32.PrintWindow(hwnd, dc_full, 2) or u32.PrintWindow(hwnd, dc_full, 0)):  # 2 = 含 GPU 合成的內容（瀏覽器）
            return None
        src_dc, src_bmp = dc_full, bmp_full
        if (ow, oh) != (w, h):
            dc_out = g32.CreateCompatibleDC(hdc_win)
            bmp_out = g32.CreateCompatibleBitmap(hdc_win, ow, oh)
            if not dc_out or not bmp_out:
                return None
            old_out = g32.SelectObject(dc_out, bmp_out)
            g32.SetStretchBltMode(dc_out, 4)  # HALFTONE：縮小時取平均，字不會斷筆
            if not g32.StretchBlt(dc_out, 0, 0, ow, oh, dc_full, 0, 0, w, h, 0x00CC0020):
                return None
            src_dc, src_bmp = dc_out, bmp_out
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth, bmi.biHeight, bmi.biPlanes, bmi.biBitCount = ow, -oh, 1, 32
        buf = (ctypes.c_ubyte * (ow * oh * 4))()
        # GetDIBits 要求點陣圖沒有被選進 DC
        g32.SelectObject(src_dc, old_out if src_dc is dc_out else old_full)
        got = g32.GetDIBits(hdc_win, src_bmp, 0, oh, buf, ctypes.byref(bmi), 0)
        if src_dc is dc_out:
            old_out = None
        else:
            old_full = None
        if got <= 0:
            return None
        gray = to_gray(np.frombuffer(buf, dtype=np.uint8).reshape(oh, ow, 4))
        if float(gray.mean()) < BLACK_MEAN:
            return None
        return ow, oh, gray.tobytes()
    except Exception:
        return None
    finally:
        if dc_out and old_out:
            g32.SelectObject(dc_out, old_out)
        if dc_full and old_full:
            g32.SelectObject(dc_full, old_full)
        for obj in (bmp_out, bmp_full):
            if obj:
                g32.DeleteObject(obj)
        for dc in (dc_out, dc_full):
            if dc:
                g32.DeleteDC(dc)
        u32.ReleaseDC(hwnd, hdc_win)


# ---------------------------------------------------------------------------
# 常駐的 OCR 子行程
# ---------------------------------------------------------------------------

_PS_WORKER = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $eng) {
  foreach ($tag in 'zh-Hant-TW', 'en-US') {
    try { $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage((New-Object Windows.Globalization.Language $tag)) } catch { }
    if ($eng) { break }
  }
}
if (-not $eng) { 'NOENGINE'; exit 3 }
'READY ' + $eng.RecognizerLanguage.LanguageTag
$stdin = [Console]::In
while ($true) {
  $head = $stdin.ReadLine()
  if ($head -eq $null -or $head -eq 'Q') { break }
  $data = $stdin.ReadLine()
  if ($data -eq $null) { break }
  $p = $head.Split(' ')
  try {
    $bytes = [Convert]::FromBase64String($data)
    $buf = [System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::AsBuffer($bytes)
    $sb = [Windows.Graphics.Imaging.SoftwareBitmap]::CreateCopyFromBuffer($buf, [Windows.Graphics.Imaging.BitmapPixelFormat]::Gray8, ([int]$p[1]), ([int]$p[2]))
    $t = $asTask.MakeGenericMethod([Windows.Media.Ocr.OcrResult]).Invoke($null, @($eng.RecognizeAsync($sb)))
    if (-not $t.Wait(3500)) { throw 'timeout' }
    foreach ($ln in $t.Result.Lines) {
      $parts = foreach ($wd in $ln.Words) {
        $r = $wd.BoundingRect
        ([string][Math]::Round($r.X)) + ',' + ([string][Math]::Round($r.Y)) + ',' + ([string][Math]::Round($r.Width)) + ',' + ([string][Math]::Round($r.Height)) + ',' + $wd.Text
      }
      'L' + "`t" + ($parts -join "`t")
    }
    $sb.Dispose()
    'END ' + $p[0]
  } catch { 'ERR ' + $p[0] }
}
"""


def parse_line(raw: str) -> Optional[OcrLine]:
    """子行程的一行「L<TAB>x,y,w,h,字<TAB>…」→ OcrLine；格式不對回 None。"""
    if not raw.startswith("L\t"):
        return None
    words = []
    for part in raw[2:].split("\t"):
        bits = part.split(",", 4)
        if len(bits) != 5 or not bits[4].strip():
            continue
        try:
            x, y, w, h = (int(float(b)) for b in bits[:4])
        except ValueError:
            continue
        words.append(OcrWord(bits[4].strip(), x, y, w, h))
    return OcrLine(tuple(words)) if words else None


def _default_popen() -> subprocess.Popen:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_WORKER],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags,
    )


class OcrWorker:
    """常駐 OCR 子行程。recognize() 同一時間只跑一張；不可用時回 None（呼叫端當作「這張沒看到字」）。"""

    START_TIMEOUT_S = 10.0
    REQUEST_TIMEOUT_S = 5.0
    MAX_RESTARTS = 2

    def __init__(self, popen: Optional[Callable[[], subprocess.Popen]] = None) -> None:
        self._popen = popen or _default_popen
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self._seq = 0
        self._fails = 0  # 啟動失敗、逾時、中途結束的次數（正常關閉再開不算）
        self.disabled = False
        self.language = ""
        self.last_ms = 0.0

    # -- 子行程 --
    def _reader(self, proc: subprocess.Popen, out: "queue.Queue[Optional[str]]") -> None:
        try:
            for raw in iter(proc.stdout.readline, b""):  # type: ignore[union-attr]
                out.put(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        except Exception:
            pass
        out.put(None)  # 子行程結束

    def _start_locked(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        self._kill_locked()
        if self.disabled:
            return False
        if self._fails > self.MAX_RESTARTS:
            self.disabled = True
            _log.warning("Screen OCR worker disabled for this run (failed %d times)", self._fails)
            return False
        try:
            proc = self._popen()
        except Exception as exc:
            self._fails += 1
            _log.warning("Screen OCR worker could not start: %s", type(exc).__name__)
            return False
        try:
            from .local_mt import _job

            _job().assign(proc)  # 主程式結束（含當掉）時子行程跟著結束
        except Exception:
            pass
        self._proc = proc
        self._lines = queue.Queue()
        threading.Thread(target=self._reader, args=(proc, self._lines), name="ScreenOcrReader", daemon=True).start()
        try:
            first = self._lines.get(timeout=self.START_TIMEOUT_S)
        except queue.Empty:
            first = None
        if not first or not first.startswith("READY"):
            if first == "NOENGINE":
                self.disabled = True  # 這台電腦沒有可用的辨識語言：不再重試
                _log.info("Screen OCR: no recognizer language installed")
            self._fails += 1
            self._kill_locked()
            return False
        self.language = first[5:].strip()
        _log.info("Screen OCR worker ready (%s)", self.language or "?")
        return True

    def _kill_locked(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
            for pipe in (proc.stdin, proc.stdout):
                if pipe:
                    pipe.close()
        except Exception:
            pass

    # -- 對外 --
    def recognize(self, w: int, h: int, gray: bytes) -> Optional[List[OcrLine]]:
        if w <= 0 or h <= 0 or len(gray) != w * h:
            return None
        with self._lock:
            if not self._start_locked():
                return None
            proc = self._proc
            assert proc is not None and proc.stdin is not None
            self._seq += 1
            rid = str(self._seq)
            t0 = time.perf_counter()
            try:
                proc.stdin.write(f"{rid} {w} {h}\n".encode("ascii") + base64.b64encode(gray) + b"\n")
                proc.stdin.flush()
            except Exception:
                self._fails += 1
                self._kill_locked()
                return None
            lines: List[OcrLine] = []
            deadline = time.monotonic() + self.REQUEST_TIMEOUT_S
            while True:
                try:
                    raw = self._lines.get(timeout=max(0.01, deadline - time.monotonic()))
                except queue.Empty:
                    raw = None
                    _log.warning("Screen OCR worker timed out; restarting")
                if raw is None:  # 逾時或子行程結束
                    self._fails += 1
                    self._kill_locked()
                    return None
                if raw == f"END {rid}":
                    self.last_ms = (time.perf_counter() - t0) * 1000.0
                    return lines
                if raw == f"ERR {rid}":
                    return []
                ln = parse_line(raw)
                if ln is not None:
                    lines.append(ln)

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is not None and proc.poll() is None and proc.stdin:
                try:
                    proc.stdin.write(b"Q\n")
                    proc.stdin.flush()
                except Exception:
                    pass
            self._kill_locked()
