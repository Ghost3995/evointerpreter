"""v3.25 影片名牌：對真的視窗實測（擷取 → Windows OCR → 找名牌）。

兩種用法：
  .venv\\Scripts\\python.exe tools\\name_card_probe.py --title "YouTube"        對標題含這段字的現有視窗看 N 次（預設 5 次、每 2 秒）
  .venv\\Scripts\\python.exe tools\\name_card_probe.py --browser                 自己開一個瀏覽器視窗（獨立的暫存設定檔，不動使用者的瀏覽器）
                                                                              顯示新聞名牌的測試頁，擷取辨識後關掉自己開的那一個

印出每次擷取到的畫面大小、辨識行數、耗時與名牌。這是開發用的檢查工具，名字只印在主控台，不寫檔。
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import name_cards as nc  # noqa: E402
from app import screen_ocr as so  # noqa: E402

PAGE = """<!doctype html><meta charset="utf-8"><title>TLT name card probe</title>
<style>body{margin:0;background:linear-gradient(120deg,#283c5a,#96786a,#1e1e28);height:100vh;overflow:hidden;font-family:"Microsoft JhengHei",sans-serif;color:#fff}
.card{position:absolute;left:8%;bottom:20%;background:rgba(10,40,120,.9);padding:.6vw 1.6vw}.t{font-size:1.8vw}.n{font-size:3.4vw;font-weight:700}
.tick{position:absolute;left:0;right:0;bottom:8%;background:#c81414;font-size:2.6vw;font-weight:700;padding:.4vw 2vw}</style>
<div class="card"><div class="t">國民黨中常會後受訪</div><div class="n">國民黨主席 鄭麗文</div></div>
<div class="tick">快訊　立法院今三讀通過預算案　在野黨團表示將提釋憲</div>"""

VIDEO_PAGE = """<!doctype html><meta charset="utf-8"><title>TLT name card probe</title>
<style>body{margin:0;background:#000;overflow:hidden}video{width:100vw;height:100vh;object-fit:contain}</style>
<video src="card.mp4" autoplay muted loop playsinline></video>"""


def make_video(path: Path, seconds: int = 4, fps: int = 25) -> bool:
    """用 App 內附的 PyAV 把畫出來的新聞畫面（含名牌、會動的橫條）編成一小段影片，讓瀏覽器真的走影片解碼。"""
    try:
        import av
        import numpy as np
        from PySide6.QtCore import QRect, Qt
        from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QLinearGradient, QPainter

        _app = QGuiApplication.instance() or QGuiApplication([])
        out = av.open(str(path), "w")
        st = out.add_stream("libx264", rate=fps)
        st.width, st.height, st.pix_fmt = 1280, 720, "yuv420p"
        for i in range(seconds * fps):
            img = QImage(1280, 720, QImage.Format.Format_RGB888)
            p = QPainter(img)
            g = QLinearGradient(0, 0, 1280, 720)
            g.setColorAt(0, QColor(40, 60, 90)); g.setColorAt(0.5, QColor(150, 120, 100)); g.setColorAt(1, QColor(30, 30, 40))  # noqa: E702
            p.fillRect(0, 0, 1280, 720, g)
            p.fillRect((i * 9) % 1280, 60, 80, 14, QColor(255, 220, 0))
            p.fillRect(80, 494, 600, 100, QColor(10, 40, 120, 230))
            p.setPen(QColor(255, 255, 255))
            p.setFont(QFont("Microsoft JhengHei", 17)); p.drawText(QRect(100, 498, 560, 40), Qt.AlignmentFlag.AlignLeft, "國民黨中常會後受訪")  # noqa: E702
            p.setFont(QFont("Microsoft JhengHei", 29, QFont.Weight.Bold)); p.drawText(QRect(100, 532, 560, 60), Qt.AlignmentFlag.AlignLeft, "國民黨主席 鄭麗文")  # noqa: E702
            p.fillRect(0, 600, 1280, 54, QColor(200, 20, 20))
            p.setFont(QFont("Microsoft JhengHei", 26, QFont.Weight.Bold)); p.drawText(QRect(26, 603, 1230, 50), Qt.AlignmentFlag.AlignLeft, "快訊　立法院今三讀通過預算案")  # noqa: E702
            p.end()
            arr = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(720, img.bytesPerLine())[:, : 1280 * 3].reshape(720, 1280, 3)
            for pkt in st.encode(av.VideoFrame.from_ndarray(np.ascontiguousarray(arr), format="rgb24")):
                out.mux(pkt)
        for pkt in st.encode():
            out.mux(pkt)
        out.close()
        return True
    except Exception as exc:
        print(f"做不出測試影片：{type(exc).__name__}: {exc}")
        return False


BROWSERS = (r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")


def find_windows(title_part: str = "", pid: int = 0) -> list:
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    found = []
    proto = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(hwnd, _lp):
        if not u32.IsWindowVisible(hwnd):
            return True
        n = u32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        u32.GetWindowTextW(hwnd, buf, n + 1)
        p = wt.DWORD(0)
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if buf.value and ((title_part and title_part.lower() in buf.value.lower()) or (pid and p.value == pid)):
            found.append((int(hwnd), buf.value))
        return True

    u32.EnumWindows(proto(cb), 0)
    return found


def look(hwnd: int, worker: so.OcrWorker, times: int, gap_s: float, show: bool = False) -> int:
    hits = 0
    for i in range(times):
        t0 = time.perf_counter()
        frame = so.capture_window_gray(hwnd)
        cap_ms = (time.perf_counter() - t0) * 1000
        if frame is None:
            print(f"  #{i + 1}: 擷取不到畫面（縮小、全黑或受保護） {cap_ms:.0f} ms")
        else:
            w, h, gray = frame
            lines = worker.recognize(w, h, gray)
            cards = nc.read_cards(worker, w, h, gray)
            hits += bool(cards)
            print(f"  #{i + 1}: {w}×{h}，擷取 {cap_ms:.0f} ms，辨識 {worker.last_ms:.0f} ms，{len(lines or [])} 行字，名牌 {[(c.title, c.name) for c in cards]}")
            if show:
                import numpy as np

                print(f"     平均亮度 {np.frombuffer(gray, dtype=np.uint8).mean():.0f}；" + " / ".join(f"[y{ln.y} h{ln.h}] {ln.text}" for ln in lines or []))
        if i < times - 1:
            time.sleep(gap_s)
    return hits


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    try:  # 跟 App（Qt 6）一樣用實際像素；不設的話高縮放螢幕上只抓得到視窗左上角
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="")
    ap.add_argument("--browser", action="store_true")
    ap.add_argument("--times", type=int, default=5)
    ap.add_argument("--gap", type=float, default=2.0)
    ap.add_argument("--show", action="store_true", help="印出讀到的每一行字")
    ap.add_argument("--video", action="store_true", help="--browser 時播一段真的影片（走瀏覽器的影片解碼與合成），不是靜態網頁")
    ap.add_argument("--locked", action="store_true", help="螢幕鎖定時測：叫瀏覽器不要因為被蓋住就停止畫內容")
    a = ap.parse_args()
    worker = so.OcrWorker()
    try:
        if a.browser:
            exe = next((b for b in BROWSERS if os.path.exists(b)), "")
            if not exe:
                print("找不到 Chrome／Edge")
                return 2
            tmp = Path(tempfile.mkdtemp(prefix="tlt_ncprobe_"))
            page = tmp / "card.html"
            if a.video and make_video(tmp / "card.mp4"):
                page.write_text(VIDEO_PAGE, encoding="utf-8")
                extra_v = ["--autoplay-policy=no-user-gesture-required"]
            else:
                page.write_text(PAGE, encoding="utf-8")
                extra_v = []
            # 螢幕鎖定時瀏覽器會以為視窗被蓋住而停止畫內容：--locked 關掉那個判斷，才量得到擷取本身行不行
            extra = ["--disable-features=CalculateNativeWinOcclusion", "--disable-backgrounding-occluded-windows",
                     "--disable-renderer-backgrounding"] if a.locked else []
            proc = subprocess.Popen([exe, f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check",
                                     "--window-size=1280,760", "--window-position=60,60", *extra, *extra_v, f"--app={page.as_uri()}"])
            try:
                hwnd = 0
                for _ in range(40):
                    time.sleep(0.25)
                    wins = find_windows("TLT name card probe")
                    if wins:
                        hwnd = wins[0][0]
                        break
                if not hwnd:
                    print("瀏覽器視窗沒有出現")
                    return 3
                time.sleep(1.5)
                print(f"瀏覽器：{Path(exe).name}")
                hits = look(hwnd, worker, a.times, a.gap, a.show)
                print(f"RESULT browser {hits}/{a.times}")
                return 0 if hits == a.times else 1
            finally:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)  # 只關自己開的這一個
                time.sleep(0.8)
                shutil.rmtree(tmp, ignore_errors=True)
        wins = find_windows(a.title) if a.title else []
        if not wins:
            print("找不到視窗；用 --title 給標題的一部分，或 --browser")
            return 2
        hwnd, title = wins[0]
        print(f"視窗：{title[:60]}")
        hits = look(hwnd, worker, a.times, a.gap, a.show)
        print(f"RESULT {hits}/{a.times}")
        return 0
    finally:
        worker.close()


if __name__ == "__main__":
    raise SystemExit(main())
