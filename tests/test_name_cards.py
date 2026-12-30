"""v3.25 影片名牌自動填講者（畫面上有「國民黨主席 鄭麗文」這種名牌時自動填講者）。

  A. 找名牌：職稱＋姓名（同一行有空格、連在一起、上下兩行、英文）認得；字幕、跑馬燈、署名、網頁小字、分頁列不算
  B. 真的辨識：把新聞畫面畫出來，用 Windows 內建 OCR（常駐子行程）讀，不同字型、大小、縮放都找得到名牌；
     真的視窗用 PrintWindow 擷取也找得到
  C. 看畫面的節奏：有辨識結果才看（不輪詢）、最少間隔 2 秒、一直沒有名牌就放慢、同時只看一張；
     名牌只算在「講這句話的時候」
  D. 名字歸給誰：同一位講者兩句以上、說話時只出現這張名牌才填；使用者取的名字永遠優先（U1）；
     旁白（講話時輪流出現很多人的名牌）不會被填成其中一位；填錯了會自己取消；頻道名／片名不會蓋回去
  E. 設定組合與管線：四個條件（名牌開關、畫面 OCR、抓取人名、音訊來源）少一個就完全不擷取；會議視窗永遠不看；
     換影片名牌歸零；停止監聽就收掉子行程
  F. 壞掉不影響字幕：辨識子行程卡住、中途結束、沒有辨識語言 → 當作沒看到，重開有上限
  G. 隱私與設定畫面：記錄檔沒有名字；不寫檔、不連網；設定頁有開關（中英文）
"""
from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

from app import name_cards as nc  # noqa: E402
from app import screen_ocr as so  # noqa: E402
from app.screen_ocr import OcrLine, OcrWord  # noqa: E402
from app.speaker_id import SpeakerRegistry  # noqa: E402

FAILS: list = []
RNG = np.random.default_rng(25)
AUDIO = np.zeros(16000 * 3, dtype=np.float32)
W, H = 1280, 720


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAILS.append(name)


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / (np.linalg.norm(v) + 1e-9)


def zh_line(text: str, x: int, y: int, h: int = 36) -> OcrLine:
    """像 Windows OCR 的中文輸出：一個字一個詞；text 裡的空格 = 畫面上的空格（字距變大）。"""
    words, cx = [], x
    for ch in text:
        if ch == " ":
            cx += int(h * 0.45)
            continue
        words.append(OcrWord(ch, cx, y, h, h))
        cx += h + max(2, int(h * 0.12))
    return OcrLine(tuple(words))


def en_line(text: str, x: int, y: int, h: int = 32) -> OcrLine:
    words, cx = [], x
    for wd in text.split(" "):
        w = int(len(wd) * h * 0.55)
        words.append(OcrWord(wd, cx, y, w, h))
        cx += w + int(h * 0.3)
    return OcrLine(tuple(words))


def names(lines, w=W, h=H):
    return [c.name for c in nc.find_name_cards(lines, w, h)]


TICKER = zh_line("快訊 立法院今三讀通過預算案 在野黨團表示將提釋憲", 28, 610, 32)
CRAWL = zh_line("台股收盤 美元 明日天氣北部多雲時晴", 28, 668, 21)
LOGO = en_line("TVBS LIVE", 1040, 32, 24)


def section_find():
    print("A. 找名牌")
    check("同一行、中間有空格：國民黨主席 鄭麗文", names([zh_line("國民黨主席 鄭麗文", 104, 542), TICKER, CRAWL, LOGO]) == ["鄭麗文"],
          names([zh_line("國民黨主席 鄭麗文", 104, 542), TICKER, CRAWL, LOGO]))
    check("姓名在前、職稱在後：鄭麗文 國民黨主席", names([zh_line("鄭麗文 國民黨主席", 104, 542)]) == ["鄭麗文"])
    check("職稱與姓名連在一起：立法委員王世堅", names([zh_line("立法委員王世堅", 104, 542)]) == ["王世堅"], names([zh_line("立法委員王世堅", 104, 542)]))
    card = nc.find_name_cards([zh_line("行政院長 卓榮泰", 104, 542)], W, H)
    check("職稱也記下來", card and card[0].title == "行政院長", card)
    check("上下兩行（職稱在上、名字較大）：輝達執行長／黃仁勳",
          names([zh_line("輝達執行長", 101, 504, 22), zh_line("黃仁勳", 102, 542, 36), TICKER]) == ["黃仁勳"])
    check("上下兩行（名字在上）", names([zh_line("黃仁勳", 102, 500, 36), zh_line("輝達執行長", 101, 546, 22)]) == ["黃仁勳"])
    check("兩行、名字明顯較大時，不常見的姓／譯名也算（澤倫斯基）",
          names([zh_line("烏克蘭總統", 101, 504, 22), zh_line("澤倫斯基", 102, 542, 36)]) == ["澤倫斯基"])
    check("兩行、字一樣大時要常見姓氏（「台北市長」下面的「受訪畫面」不是人名）",
          names([zh_line("台北市長", 101, 504, 30), zh_line("受訪畫面", 102, 542, 30)]) == [])
    check("英文兩行：Rachel Reeves／Chancellor of the Exchequer",
          names([en_line("Chancellor of the Exchequer", 101, 505, 25), en_line("Rachel Reeves", 104, 544, 32)]) == ["Rachel Reeves"])
    check("英文 OCR 把 l 讀成 I、空格不見也認得（RacheI Reeves／Chancellorofthe Exchequer）",
          names([en_line("Chancellorofthe Exchequer", 101, 505, 25), en_line("RacheI Reeves", 104, 544, 32)]) == ["Rachel Reeves"],
          names([en_line("Chancellorofthe Exchequer", 101, 505, 25), en_line("RacheI Reeves", 104, 544, 32)]))
    check("英文同一行：Jensen Huang, CEO of Nvidia", names([en_line("Jensen Huang, CEO of Nvidia", 104, 544, 32)]) == ["Jensen Huang"])
    two = names([zh_line("立法委員 王世堅", 60, 542), zh_line("立法委員 黃國昌", 700, 542)])
    check("兩人同框：兩張都回", two == ["王世堅", "黃國昌"], two)
    check("同一個名字只回一次", names([zh_line("立法委員 王世堅", 60, 542), zh_line("立法委員 王世堅", 700, 300)]) == ["王世堅"])
    check("職稱與姓名被 OCR 拆成同一列的兩段（中間是全形空格）也認得",
          names([zh_line("立法委員", 152, 809, 35), zh_line("王世堅", 352, 810, 35)], 1920, 1080) == ["王世堅"])
    check("英文職稱被 OCR 拆開（ChanceI lor the Exchequer）也認得",
          names([en_line("ChanceI lor the Exchequer", 100, 501, 21), en_line("Rachel Reeves", 100, 536, 32)]) == ["Rachel Reeves"])
    check("罕用字：常見姓氏開頭可以有一個（蘇姿丰）", names([zh_line("超微執行長 蘇姿丰", 104, 542)]) == ["蘇姿丰"])

    print("   不是名牌的")
    check("一般字幕不算", names([zh_line("我們今年會持續擴大在台灣的投資", 417, 434, 27)]) == [])
    check("跑馬燈、台標不算", names([TICKER, CRAWL, LOGO]) == [])
    check("「行政院長 表示」的「表示」不是人名", names([zh_line("行政院長 表示", 104, 542)]) == [])
    check("「立法院長韓國瑜表示將提」：整行不是剛好職稱＋姓名", names([zh_line("立法院長韓國瑜表示將提", 104, 542)]) == [])
    check("報導署名不算（記者 王小明、攝影 李大同）",
          names([zh_line("記者 王小明", 104, 542), zh_line("攝影 李大同", 104, 600), zh_line("記者王小明 台北報導", 104, 300)]) == [])
    check("三段以上不猜（立法委員 王世堅 質詢）", names([zh_line("立法委員 王世堅 質詢", 104, 542)]) == [])
    check("字太小不算（網頁留言、影片標題：字高不到畫面的 2.2%）",
          names([zh_line("立法委員 王世堅", 104, 542, 13)]) == [] and names([zh_line("立法委員 王世堅", 104, 542, 17)]) == ["王世堅"])
    check("視窗最上緣（分頁、標題列）不算", names([zh_line("立法委員 王世堅", 104, 40, 30)]) == [])
    check("英文：Breaking News／President speaks now 不是名牌",
          names([en_line("Breaking News", 104, 505, 32), en_line("President speaks now", 104, 544, 30)]) == [])
    check("英文：兩行都是職稱（Prime Minister／Minister of Finance）不算",
          names([en_line("Prime Minister", 104, 505, 32), en_line("Minister of Finance", 104, 544, 30)]) == [])
    check("兩行離很遠（不是同一張名牌）不算", names([zh_line("輝達執行長", 101, 200, 22), zh_line("黃仁勳", 102, 542, 36)]) == [])
    check("兩行左右錯很開不算", names([zh_line("輝達執行長", 800, 504, 22), zh_line("黃仁勳", 102, 542, 36)]) == [])
    check("OCR 讀壞的字（爿禺女）不當人名，就算排版像名牌",
          names([zh_line("爿禺女", 154, 500, 40), zh_line("台北市長", 153, 548, 22)]) == [] and names([zh_line("台北市長 爿禺女", 104, 542)]) == [])
    check("同一列但離很遠的兩段不接在一起", names([zh_line("立法委員", 60, 542), zh_line("王世堅", 700, 542)]) == [])
    frag = nc.drop_fragments([nc.NameCard("黃國", "立法委員"), nc.NameCard("黃國昌", "立法委員"), nc.NameCard("王世堅", "立法委員")])
    check("同一張名牌讀成長短兩種只留長的", [c.name for c in frag] == ["黃國昌", "王世堅"], frag)
    check("空畫面、沒有字", names([]) == [] and nc.find_name_cards([zh_line("王世堅", 1, 1)], 0, 0) == [])
    check("格式不對的子行程輸出不會出錯", so.parse_line("L\tbad") is None and so.parse_line("X") is None
          and so.parse_line("L\t1,2,3,4,立\t5,6,7,8,a,b").words[1].text == "a,b")


# ---------------------------------------------------------------------------
# B. 真的 OCR
# ---------------------------------------------------------------------------


def draw_frame(card="", title="", sub="", font="Microsoft JhengHei", scale=1.0, page=False, card_above=False):
    """1920×1080 的新聞畫面：台標、名牌（深色底）、字幕、紅色跑馬燈、黑色小字跑馬燈；page=True 時右邊加網頁小字。"""
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter

    img = QImage(1920, 1080, QImage.Format.Format_RGB32)
    p = QPainter(img)
    g = QLinearGradient(0, 0, 1920, 1080)
    g.setColorAt(0, QColor(40, 60, 90)); g.setColorAt(0.5, QColor(150, 120, 100)); g.setColorAt(1, QColor(30, 30, 40))  # noqa: E702
    p.fillRect(0, 0, 1920, 1080, g)
    p.setPen(QColor(255, 255, 255))
    left = Qt.AlignmentFlag.AlignLeft
    p.setFont(QFont(font, int(30 * scale), QFont.Weight.Bold))
    p.drawText(QRect(1300, 150, 580, 70), Qt.AlignmentFlag.AlignRight, "TVBS 新聞台 LIVE")
    if card or title:
        p.fillRect(120, 740, 900, 150, QColor(10, 40, 120, 230))
        big, small = QFont(font, int(44 * scale), QFont.Weight.Bold), QFont(font, int(26 * scale))
        if card_above:
            p.setFont(big); p.drawText(QRect(150, 738, 860, 100), left, card)  # noqa: E702
            p.setFont(small); p.drawText(QRect(150, 832, 860, 60), left, title)  # noqa: E702
        else:
            p.setFont(small); p.drawText(QRect(150, 748, 860, 60), left, title)  # noqa: E702
            p.setFont(big); p.drawText(QRect(150, 800, 860, 90), left, card)  # noqa: E702
    if sub:
        p.setFont(QFont(font, int(34 * scale)))
        p.drawText(QRect(300, 640, 1320, 70), Qt.AlignmentFlag.AlignHCenter, sub)
    p.fillRect(0, 900, 1920, 80, QColor(200, 20, 20))
    p.setFont(QFont(font, int(40 * scale), QFont.Weight.Bold))
    p.drawText(QRect(40, 905, 1840, 75), left, "快訊　立法院今三讀通過預算案　在野黨團表示將提釋憲")
    p.fillRect(0, 990, 1920, 60, QColor(20, 20, 20))
    p.setFont(QFont(font, int(26 * scale)))
    p.drawText(QRect(40, 995, 1840, 55), left, "台股收盤 23,456.78　美元 32.15　明日天氣：北部多雲時晴 18-24 度")
    if page:  # 影片旁邊的網頁文字：標題 15pt、留言 11pt（裡面剛好有「職稱 姓名」）
        p.fillRect(1100, 240, 800, 480, QColor(250, 250, 250))
        p.setPen(QColor(20, 20, 20))
        p.setFont(QFont(font, 15, QFont.Weight.Bold)); p.drawText(QRect(1120, 250, 760, 40), left, "立法委員 王世堅 質詢全程直播")  # noqa: E702
        p.setFont(QFont(font, 11))
        for i, t in enumerate(("立法委員 黃國昌", "行政院長 卓榮泰", "台北市長 蔣萬安", "3 天前　講得很好", "國民黨主席 鄭麗文")):
            p.drawText(QRect(1120, 310 + i * 44, 760, 36), left, t)
    p.end()
    return img


def gray_of(img, width=None):
    from PySide6.QtCore import Qt

    if width and width != img.width():
        img = img.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
    arr = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)[:, : img.width()]
    return img.width(), img.height(), so.to_gray(arr).tobytes()


def section_real_ocr():
    print("B. 真的辨識（Windows 內建 OCR）")
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication, QLabel

    app = QApplication.instance() or QApplication([])
    worker = so.OcrWorker()
    w, h, gray = gray_of(draw_frame("國民黨主席 鄭麗文", "國民黨中常會後受訪"), 1280)
    t = time.perf_counter()
    lines = worker.recognize(w, h, gray)
    first_s = time.perf_counter() - t
    read = lambda fw, fh, g: [c.name for c in nc.read_cards(worker, fw, fh, g)]  # noqa: E731
    if lines is None and worker.disabled:
        print("  SKIP  這台電腦沒有可用的 Windows OCR 辨識語言（功能會自動停用，不影響字幕）")
        return
    check("子行程起得來、讀得到字", bool(lines), (lines, worker.disabled))
    check("辨識語言有記下來", bool(worker.language), worker.language)
    found = nc.find_name_cards(lines or [], w, h)
    check("讀到「鄭麗文」，職稱「國民黨主席」", [(c.name, c.title) for c in found] == [("鄭麗文", "國民黨主席")], [(c.name, c.title) for c in found])

    have = QFontDatabase.families()
    fonts = [f for f in ("Microsoft JhengHei", "DFKai-SB", "MingLiU") if f in have]
    en_fonts = [f for f in ("Segoe UI", "Arial", "Times New Roman") if f in have]
    cases = [
        ("國民黨主席 鄭麗文", "國民黨中常會後受訪", {}, "鄭麗文"),
        ("立法委員　王世堅", "立法院質詢", {"scale": 0.7}, "王世堅"),
        ("黃仁勳", "輝達執行長", {"sub": "我們今年會持續擴大在台灣的投資"}, "黃仁勳"),
        ("蔣萬安", "台北市長", {"card_above": True}, "蔣萬安"),
        ("行政院長 卓榮泰", "", {}, "卓榮泰"),
        ("立法委員 黃國昌", "", {"scale": 0.5}, "黃國昌"),
        ("衛福部長 石崇良", "記者會", {"scale": 0.55}, "石崇良"),
    ]
    en_cases = [("Rachel Reeves", "Chancellor of the Exchequer", {}, "Rachel Reeves"),
                ("Jensen Huang", "Founder and CEO, NVIDIA", {"card_above": True}, "Jensen Huang")]
    total = hit = 0
    misses = []
    times = []
    for font, card, title, kw, want in [(f, *c) for f in fonts for c in cases] + [(f, *c) for f in en_fonts for c in en_cases]:
        if True:
            for width in (1920, 1280):
                fw, fh, g = gray_of(draw_frame(card, title, font=font, **kw), width)
                t0 = time.perf_counter()
                got = read(fw, fh, g)
                times.append((time.perf_counter() - t0) * 1000)
                total += 1
                if got == [want]:
                    hit += 1
                else:
                    misses.append((font, card, width, got))
    print(f"     中文 {len(fonts)} 種字型 × {len(cases)} 張、英文 {len(en_fonts)} 種字型 × {len(en_cases)} 張，各 2 種縮放：{hit}/{total} 讀對；每張 {np.median(times):.0f} ms（第一張含啟動 {first_s:.1f} s）")
    check("畫出來的名牌 ≥ 90% 讀對", total > 0 and hit >= 0.9 * total, misses)
    check("沒有讀出不存在的人名（讀不到可以，不能讀錯人）", all(not got for _f, _c, _w, got in misses), misses)
    check("每張辨識（含沒找到時的第二次嘗試）< 400 ms", float(np.median(times)) < 400, np.median(times))

    for width in (1920, 1280):
        fw, fh, g = gray_of(draw_frame("", "", sub="這是一般字幕，沒有名牌"), width)
        got = read(fw, fh, g)
        check(f"沒有名牌的畫面（字幕、跑馬燈）：什麼都不回（寬 {width}）", got == [], got)
    fw, fh, g = gray_of(draw_frame("立法委員 王世堅", "立法院質詢", page=True), 1280)
    got = read(fw, fh, g)
    check("影片旁邊網頁的標題、留言裡有「職稱 姓名」也不算（字小），只認影片裡的名牌", got == ["王世堅"], got)

    # 真的視窗：PrintWindow 擷取 → 辨識（鎖定畫面時視窗可能畫不出來：那就列為待解鎖後確認）
    from PySide6.QtGui import QPixmap

    lbl = QLabel()
    lbl.setWindowTitle("tlt name card test")
    lbl.setPixmap(QPixmap.fromImage(draw_frame("國民黨主席 鄭麗文", "國民黨中常會後受訪").scaledToWidth(1280)))
    lbl.setGeometry(40, 40, 1280, 720)
    lbl.show()
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    frame = so.capture_window_gray(int(lbl.winId()))
    if frame is None:
        print("  SKIP  真的視窗擷取不到畫面（螢幕鎖定中？）：解鎖後要再確認一次")
    else:
        fw, fh, g = frame
        check("擷取的畫面寬度不超過上限、位元組數正確", fw <= so.MAX_W + 40 and len(g) == fw * fh, (fw, fh, len(g)))
        got = read(fw, fh, g)
        check("真的視窗（PrintWindow）擷取後讀到「鄭麗文」", got == ["鄭麗文"], got)
        watcher = nc.NameCardWatcher(worker=worker)
        cards = watcher.scan_now(int(lbl.winId()))
        check("整條路（擷取 → 辨識 → 找名牌 → 記下時間）", [c.name for c in cards] == ["鄭麗文"]
              and watcher.names_between(time.time() - 5, time.time() + 1) == ["鄭麗文"], cards)
    lbl.showMinimized()
    for _ in range(10):
        app.processEvents()
        time.sleep(0.02)
    check("縮小的視窗不擷取", so.capture_window_gray(int(lbl.winId())) is None)
    lbl.close()
    lbl.deleteLater()
    check("關掉的視窗、0 都回 None", so.capture_window_gray(0) is None and so.capture_window_gray(0x7FFFFFF0) is None)
    worker.close()
    check("收掉後子行程結束", worker._proc is None)


# ---------------------------------------------------------------------------
# C. 節奏
# ---------------------------------------------------------------------------


class FakeWorker:
    def __init__(self, lines=None):
        self.lines = lines
        self.calls = 0
        self.closed = 0
        self.last_ms = 1.0

    def recognize(self, w, h, gray):
        self.calls += 1
        return list(self.lines or [])

    def close(self):
        self.closed += 1


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


def section_rhythm():
    print("C. 看畫面的節奏")
    now = [1000.0]
    captures = []

    def cap(hwnd):
        captures.append((hwnd, now[0]))
        return 4, 4, b"\x80" * 16

    worker = FakeWorker([zh_line("立法委員 王世堅", 104, 542)])
    wt = nc.NameCardWatcher(capture=cap, worker=worker, clock=lambda: now[0])
    wt_find = nc.find_name_cards
    nc.find_name_cards = lambda lines, w, h: wt_find(lines, W, H)  # 假畫面 4×4，名牌大小照 1280×720 算
    try:
        check("沒有視窗（0）不擷取", wt.request_scan(0) is False and captures == [])
        check("第一次要求：排進去", wt.request_scan(77) is True)
        check("背景執行緒真的看了一次", wait_for(lambda: wt.scans == 1) and captures == [(77, 1000.0)], captures)
        check("2 秒內再要求：不看", [wt.request_scan(77) for _ in range(20)] == [False] * 20 and wt.scans == 1)
        now[0] += 1.9
        check("1.9 秒：還不看", wt.request_scan(77) is False)
        now[0] += 0.2
        check("超過 2 秒：再看一次", wt.request_scan(77) is True and wait_for(lambda: wt.scans == 2))
        check("名牌記下來了（含時間）", wt.names_between(999.0, 1003.0) == ["王世堅"])
        check("名牌只算在這句話的時間內（前後的不算）", wt.names_between(1000.5, 1001.9) == [] and wt.names_between(1002.2, 1003.0) == [])
        check("看到兩次以上的名字才進名單候選", wt.recent_names() == ["王世堅"] and wt.recent_names(min_times=3) == [])
        wt._seen.append((1002.5, "王世", "立法委員"))
        check("這次只讀到一半（王世）、之前讀到過完整的 → 算完整的那個", wt.names_between(1002.4, 1002.6) == ["王世堅"]
              and wt.names_between(999.0, 1003.0) == ["王世堅"] and wt.recent_names(3) == ["王世堅"])
        wt._seen.pop()

        # 一直沒有名牌（電影）：放慢
        worker.lines = [zh_line("我們今年會持續擴大在台灣的投資", 300, 500, 27)]
        gaps = []
        now[0] = 2000.0  # 整數起點：0.5 秒一步的加總沒有浮點誤差
        wt.request_scan(77)
        wait_for(lambda: wt.scans == 3 and not wt._busy)
        for _ in range(15):
            before = wt.scans
            step = 0.0
            while not wt.request_scan(77):
                now[0] += 0.5
                step += 0.5
                assert step < 60
            wait_for(lambda b=before: wt.scans == b + 1 and not wt._busy)
            gaps.append(step)
        check("連續 5 張沒名牌 → 間隔 4 秒，再 5 張 → 8 秒，不再更久", gaps[:4] == [2.0] * 4 and gaps[4:9] == [4.0] * 5 and gaps[9:] == [8.0] * 6, gaps)
        worker.lines = [zh_line("立法委員 王世堅", 104, 542)]
        now[0] += 8.0
        wt.request_scan(77)
        wait_for(lambda: wt.cards_found >= 3)
        check("又看到名牌 → 間隔回到 2 秒", wt.gap_s() == 2.0, wt.gap_s())

        # 同時只看一張
        import threading

        gate = threading.Event()
        slow = FakeWorker([])
        slow.recognize = lambda w, h, g: (gate.wait(5), [])[1]  # type: ignore[method-assign]
        wt2 = nc.NameCardWatcher(capture=cap, worker=slow, clock=lambda: now[0])
        n0 = len(captures)
        wt2.request_scan(5)
        wait_for(lambda: len(captures) == n0 + 1)
        now[0] += 30
        check("上一張還在辨識：新的要求不排隊、不重複擷取", wt2.request_scan(5) is False and len(captures) == n0 + 1)
        gate.set()
        wait_for(lambda: wt2.scans == 1)
        now[0] += 3
        check("辨識完才接下一張", wt2.request_scan(5) is True and wait_for(lambda: wt2.scans == 2))
        wt2.stop()

        # 舊的丟掉、換影片歸零、停止
        now[0] += nc.NameCardWatcher.KEEP_S + 10
        wt.request_scan(77)
        wait_for(lambda: wt.names_between(now[0] - 1, now[0] + 1) == ["王世堅"])
        check("太久以前看到的名牌不留", len(wt._seen) == 1, len(wt._seen))
        wt.reset()
        check("換影片：名牌歸零", wt.names_between(0, now[0] + 9) == [] and wt.recent_names(1) == [])
        wt.stop()
        now[0] += 10
        check("停止後不再擷取、子行程收掉", wt.request_scan(77) is False and worker.closed == 1)
        check("背景執行緒結束（不留著空轉）", wait_for(lambda: not wt._thread.is_alive()))
        wt.resume()
        check("重新開始後可以再看", wt.request_scan(77) is True and wait_for(lambda: wt._busy is False and wt.scans >= 1))
        wt.stop()

        # 擷取不到（全黑、縮小）或辨識不可用：當作沒看到
        wt3 = nc.NameCardWatcher(capture=lambda hwnd: None, worker=FakeWorker([zh_line("立法委員 王世堅", 104, 542)]), clock=lambda: now[0])
        check("擷取不到畫面：不辨識、沒有名牌", wt3.scan_now(5) == [] and wt3._worker.calls == 0)
        none_worker = FakeWorker()
        none_worker.recognize = lambda w, h, g: None  # type: ignore[method-assign]
        wt4 = nc.NameCardWatcher(capture=cap, worker=none_worker, clock=lambda: now[0])
        check("辨識不可用：沒有名牌、不出錯", wt4.scan_now(5) == [])
    finally:
        nc.find_name_cards = wt_find
    src = (ROOT / "app" / "name_cards.py").read_text(encoding="utf-8") + (ROOT / "app" / "screen_ocr.py").read_text(encoding="utf-8")
    check("不用計時器、不睡著輪詢（U11）", "QTimer" not in src and "time.sleep" not in src and "self._wake.wait()" in src)
    check("全黑的畫面（受保護的影片）不送去辨識", so.BLACK_MEAN > 0 and "gray.mean()) < BLACK_MEAN" in src)


# ---------------------------------------------------------------------------
# D. 名字歸給誰
# ---------------------------------------------------------------------------


class FakeEncoder:
    def embed(self, audio, strip_silence=True):
        return None


def speak(reg, emb, **kw):
    kw.setdefault("source_kind", "media_host")
    return reg.identify_utterance(AUDIO, "system_loopback", emb_hint=emb, **kw)


def section_votes():
    print("D. 名字歸給誰")
    check("有 vote_name_card", hasattr(SpeakerRegistry, "vote_name_card"))
    if not hasattr(SpeakerRegistry, "vote_name_card"):
        return
    v1, v2, v3 = (unit(RNG.standard_normal(192)) for _ in range(3))
    reg = SpeakerRegistry(FakeEncoder())
    a, name_a, _, _ = speak(reg, v1)
    b, name_b, _, _ = speak(reg, v2)
    check("一開始是自動稱呼", (name_a, name_b) == ("語者 1", "旁白"), (name_a, name_b))
    check("只看到一句：不填", reg.vote_name_card(a, "鄭麗文") is None and reg.list_profiles()[0]["display_name"] == "語者 1")
    check("第二句也是同一張名牌：填上", reg.vote_name_card(a, "鄭麗文") == "鄭麗文" and reg.list_profiles()[0]["display_name"] == "鄭麗文")
    check("已經填了：再看到不重複通知", reg.vote_name_card(a, "鄭麗文") is None)
    check("同一個名字不會再填給另一位講者", [reg.vote_name_card(b, "鄭麗文") for _ in range(3)] == [None] * 3
          and reg.list_profiles()[1]["display_name"] == "旁白")

    # U1：使用者取的名字永遠優先
    reg = SpeakerRegistry(FakeEncoder())
    a, _, _, _ = speak(reg, v1)
    reg.assign_custom_name(a, "阿文")
    check("使用者取了名字：名牌看幾次都不改", [reg.vote_name_card(a, "鄭麗文") for _ in range(5)] == [None] * 5
          and reg.list_profiles()[0]["display_name"] == "阿文")
    reg = SpeakerRegistry(FakeEncoder())
    a, _, _, _ = speak(reg, v1)
    reg.vote_name_card(a, "鄭麗文"), reg.vote_name_card(a, "鄭麗文")
    reg.assign_custom_name(a, "主席")
    check("名牌填了之後使用者改名：用使用者的", reg.list_profiles()[0]["display_name"] == "主席" and reg.vote_name_card(a, "鄭麗文") is None)
    reg.assign_custom_name(a, "")
    check("使用者清掉自己取的名字：回到名牌的名字", reg.list_profiles()[0]["display_name"] == "鄭麗文")

    # 旁白：講話時畫面上輪流出現很多人的名牌
    reg = SpeakerRegistry(FakeEncoder())
    nar, _, _, _ = speak(reg, v1)
    seq = ["鄭麗文", "王世堅", "鄭麗文", "黃國昌", "卓榮泰", "鄭麗文", "王世堅"]
    out = [reg.vote_name_card(nar, n) for n in seq]
    check("旁白不會被填成其中一位（票數最多的也不到其他名牌加起來的 3 倍）", out == [None] * len(seq) and reg.list_profiles()[0]["display_name"] == "語者 1", out)

    # 填錯了會自己取消
    reg = SpeakerRegistry(FakeEncoder())
    nar, _, _, _ = speak(reg, v1)
    check("旁白一開始剛好連兩句都是同一張名牌：先填上", [reg.vote_name_card(nar, "鄭麗文") for _ in range(2)][-1] == "鄭麗文")
    back = reg.vote_name_card(nar, "王世堅")
    check("之後他講話時出現別人的名牌：取消，回到原本的稱呼", back == "語者 1" and reg.list_profiles()[0]["display_name"] == "語者 1", back)
    soundbite, _, _, _ = speak(reg, v2)
    r = [reg.vote_name_card(soundbite, "鄭麗文") for _ in range(3)]
    check("真正的鄭麗文要比旁白多票才填（不搶）", r == [None, None, "鄭麗文"], r)

    # 頻道名／片名
    reg = SpeakerRegistry(FakeEncoder())
    a, n0, _, _ = speak(reg, v1, uia_name="中天新聞", uia_source="media_host")
    check("先被標成頻道名", n0 == "中天新聞", n0)
    reg.vote_name_card(a, "鄭麗文")
    check("名牌兩句後：人名取代頻道名", reg.vote_name_card(a, "鄭麗文") == "鄭麗文")
    _, n1, _, bound = speak(reg, v1, uia_name="中天新聞", uia_source="media_host")
    check("之後頻道名不會蓋回去", n1 == "鄭麗文" and bound is False, (n1, bound))

    # 會議來源的名字不動
    reg = SpeakerRegistry(FakeEncoder())
    m, n0, _, _ = speak(reg, v1, uia_name="Dana Lee", uia_source="live_captions", source_kind="meeting")
    check("會議字幕給的名字：名牌不改", n0 == "Dana Lee" and [reg.vote_name_card(m, "鄭麗文") for _ in range(4)] == [None] * 4)
    reg = SpeakerRegistry(FakeEncoder())
    me, _, _, _ = reg.identify_utterance(AUDIO, "microphone", emb_hint=v1)
    check("麥克風本人不受名牌影響", [reg.vote_name_card(me, "鄭麗文") for _ in range(3)] == [None] * 3)
    check("空名字、不存在的講者不出錯", reg.vote_name_card(me, "") is None and reg.vote_name_card("spk_99", "鄭麗文") is None)

    # 合併後票數留著
    reg = SpeakerRegistry(FakeEncoder())
    a, _, _, _ = speak(reg, v1)
    b, _, _, _ = speak(reg, v3)
    reg.vote_name_card(a, "鄭麗文"), reg.vote_name_card(b, "鄭麗文")
    reg.merge_speakers(b, a)
    check("兩個其實是同一人、合併後各一票加起來：再一句就填", reg.vote_name_card(a, "鄭麗文") == "鄭麗文" or reg.list_profiles()[0]["display_name"] == "鄭麗文",
          reg.list_profiles())
    check("被併掉的 id 也認得", reg.vote_name_card(b, "鄭麗文") is None and reg.list_profiles()[0]["display_name"] == "鄭麗文")


# ---------------------------------------------------------------------------
# E. 設定組合與管線
# ---------------------------------------------------------------------------


class FakeWatcher:
    def __init__(self):
        self.requests = []
        self.resets = 0
        self.stops = 0
        self.resumes = 0
        self.between = []
        self.recent = []

    def request_scan(self, hwnd):
        self.requests.append(hwnd)
        return True

    def names_between(self, t0, t1):
        return list(self.between)

    def recent_names(self, min_times=2):
        return list(self.recent)

    def reset(self):
        self.resets += 1

    def stop(self):
        self.stops += 1

    def resume(self):
        self.resumes += 1


def section_pipeline():
    print("E. 設定組合與管線")
    from app import config as cfg_mod
    from app import uia_speakers as us
    from app.pipeline import TranslationPipeline as TP

    check("有名牌開關，預設開", getattr(cfg_mod.AppConfig(), "ocr_name_cards", None) is True)
    for fn in ("_name_cards_on", "_name_card_scan", "_name_card_vote"):
        check(f"管線有 {fn}", hasattr(TP, fn))
    if not hasattr(TP, "_name_cards_on"):
        return

    def fake(cards=True, ocr=True, names=True, mode="system_loopback", hwnd=4242):
        cfg = cfg_mod.AppConfig()
        cfg.ocr_name_cards, cfg.enable_ocr_speaker_lookup, cfg.capture_chat_speaker_names, cfg.audio_mode = cards, ocr, names, mode
        roster = []
        mon = SimpleNamespace(media_window=lambda: hwnd, add_roster_names=roster.extend)
        ns = SimpleNamespace(_cfg=cfg, _uia_monitor=mon, _name_cards=FakeWatcher(), _speaker_registry=SpeakerRegistry(FakeEncoder()), roster=roster)
        ns._name_cards_on = lambda: TP._name_cards_on(ns)
        return ns

    bad = []
    n_on = 0
    for cards in (True, False):
        for ocr in (True, False):
            for names_on in (True, False):
                for mode in ("system_loopback", "teams_only", "microphone", "two_way"):
                    ns = fake(cards, ocr, names_on, mode)
                    TP._name_card_scan(ns)
                    want = cards and ocr and names_on and mode in ("system_loopback", "teams_only")
                    n_on += want
                    if bool(ns._name_cards.requests) != want:
                        bad.append((cards, ocr, names_on, mode, ns._name_cards.requests))
    check(f"32 種設定組合：四個條件都成立（{n_on} 種）才擷取，少一個就完全不擷取", not bad and n_on == 2, bad)
    ns = fake(hwnd=0)
    TP._name_card_scan(ns)
    check("出聲的不是影片（會議、一般程式）：不擷取", ns._name_cards.requests == [])
    ns = fake(cards=False)
    ns._name_cards = None
    TP._name_card_scan(ns)
    check("開關關著：連辨識用的子行程都不建立", ns._name_cards is None)

    # 哪些視窗算影片
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=True)
    check("監看器有 media_window", hasattr(mon, "media_window"))

    def latest(kind, hwnd=99, age=0.0):
        mon._latest = us.UiaSpeakerSnapshot(timestamp=time.time() - age, hwnd=hwnd, source_kind=kind, window_title="x", app_name="x")

    latest("media_host")
    check("影音平台／播放器：看", mon.media_window() == 99)
    latest("meeting")
    check("會議視窗：永遠不看", mon.media_window() == 0)
    mon.set_locked_window({"hwnd": 99, "exe": "ms-teams.exe"})
    latest("meeting")
    check("就算使用者鎖定的是會議視窗也不看", mon.media_window() == 0)
    latest("general_app")
    check("使用者鎖定的一般視窗：看", mon.media_window() == 99)
    mon.set_locked_window(None)
    latest("general_app")
    check("沒鎖定的一般程式（文件、遊戲）：不看", mon.media_window() == 0)
    latest("media_host", age=30)
    check("很久沒更新的視窗資訊：不看", mon.media_window() == 0)
    mon.set_enabled(False)
    latest("media_host")
    check("「抓取人名」關掉：不看", mon.media_window() == 0)
    mon.set_enabled(True)
    mon._known_roster = ["Dana"]
    mon.add_roster_names(["鄭麗文", "dana", "鄭麗文", ""])
    check("名牌上的人名進名單候選（不重複）", mon._known_roster == ["Dana", "鄭麗文"], mon._known_roster)

    # 投票
    ev = SimpleNamespace(t_start=100.0, t_end=104.0)
    ns = fake()
    sid, _, _, _ = speak(ns._speaker_registry, unit(RNG.standard_normal(192)))
    ns._name_cards.between = ["鄭麗文"]
    r1 = TP._name_card_vote(ns, ev, sid)
    r2 = TP._name_card_vote(ns, ev, sid)
    check("同一位講者兩句話期間都只有這張名牌 → 第二句填上", (r1, r2) == ("", "鄭麗文"), (r1, r2))
    ns = fake()
    sid, _, _, _ = speak(ns._speaker_registry, unit(RNG.standard_normal(192)))
    ns._name_cards.between = ["王世堅", "黃國昌"]
    check("這句話期間出現兩張名牌（兩人同框、換鏡頭）：不算給任何人", [TP._name_card_vote(ns, ev, sid) for _ in range(4)] == [""] * 4)
    ns._name_cards.between = []
    ns._name_cards.recent = ["王世堅"]
    TP._name_card_vote(ns, ev, sid)
    check("看到兩次以上的名字加進講者名單候選", ns.roster == ["王世堅"], ns.roster)
    ns = fake(cards=False)
    sid, _, _, _ = speak(ns._speaker_registry, unit(RNG.standard_normal(192)))
    ns._name_cards.between = ["鄭麗文"]
    check("開關關掉後：先前看到的名牌也不再填", [TP._name_card_vote(ns, ev, sid) for _ in range(3)] == [""] * 3)
    ns = fake()
    ns._cfg.target_language = "zh-TW"
    sid, _, _, _ = speak(ns._speaker_registry, unit(RNG.standard_normal(192)))
    ns._name_cards.between = ["郑丽文"]
    TP._name_card_vote(ns, ev, sid)
    check("簡體名牌照目標語言顯示繁體", TP._name_card_vote(ns, ev, sid) == "鄭麗文")

    src = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    body = src.split("def _resolve_speaker", 1)[1].split("\n    def ", 1)[0]
    check("會議來源不擷取、不投票", body.count('source_kind != "meeting"') >= 2, body.count('source_kind != "meeting"'))
    check("名牌改了名字會通知字幕卡並寫進逐字稿", "card_name" in body and "speaker_renamed.emit" in body and "_record_speaker_event" in body)
    media = src.split("def _check_media_change", 1)[1].split("\n    def ", 1)[0]
    check("換影片時名牌歸零", "_name_cards" in media and "cards.reset()" in media)
    stop = src.split("def _do_stop", 1)[1].split("\n    def ", 1)[0]
    check("停止監聽、關程式、關設定時收掉辨識子行程", "_name_cards.stop()" in stop and src.count("_name_cards.stop()") >= 3)


# ---------------------------------------------------------------------------
# F. 子行程壞掉
# ---------------------------------------------------------------------------


def fake_popen(mode):
    def make():
        return subprocess.Popen([sys.executable, str(ROOT / "tests" / "fake_ocr_worker.py"), mode],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return make


def section_broken():
    print("F. 辨識子行程壞掉不影響字幕")
    gray = b"\x80" * 16
    w = so.OcrWorker(popen=fake_popen("ok"))
    lines = w.recognize(4, 4, gray)
    check("正常：讀回一行五個字（含位置）", lines is not None and len(lines) == 1 and lines[0].text == "立 委 王 世 堅" and lines[0].words[2].x == 95, lines)
    pid = w._proc.pid
    check("連續用同一個子行程（不每張重開）", w.recognize(4, 4, gray) is not None and w._proc.pid == pid)
    check("畫面大小不對不送出", w.recognize(4, 4, b"123") is None and w.recognize(0, 4, b"") is None)
    for _ in range(5):
        w.close()
        assert w.recognize(4, 4, gray) is not None
    check("正常關掉再開 5 次都可以（停止／開始監聽不算失敗）", not w.disabled and w._fails == 0, (w.disabled, w._fails))
    w.close()

    w = so.OcrWorker(popen=fake_popen("hang"))
    w.REQUEST_TIMEOUT_S = 0.4
    t = time.perf_counter()
    r = [w.recognize(4, 4, gray) for _ in range(5)]
    took = time.perf_counter() - t
    check("卡住：逾時就放棄，回「沒看到」", r == [None] * 5, r)
    check("重開有上限（3 次後這次執行不再用），不會一直卡", w.disabled and w._fails == 3 and took < 6, (w.disabled, w._fails, round(took, 1)))
    check("停用後立刻回、不再開子行程", w.recognize(4, 4, gray) is None and w._proc is None)

    w = so.OcrWorker(popen=fake_popen("die"))
    r = [w.recognize(4, 4, gray) for _ in range(5)]
    check("中途結束：回「沒看到」，重開有上限", r == [None] * 5 and w.disabled, (r, w.disabled))

    w = so.OcrWorker(popen=fake_popen("noengine"))
    check("這台電腦沒有辨識語言：直接停用、不重試", w.recognize(4, 4, gray) is None and w.disabled and w._fails == 1, (w.disabled, w._fails))

    w = so.OcrWorker(popen=fake_popen("slowstart"))
    w.START_TIMEOUT_S = 0.3
    check("啟動太久：放棄這次", w.recognize(4, 4, gray) is None and w._proc is None)
    w.close()

    def boom():
        raise OSError("no powershell")

    w = so.OcrWorker(popen=boom)
    check("找不到 PowerShell：不出錯，回「沒看到」", [w.recognize(4, 4, gray) for _ in range(5)] == [None] * 5 and w.disabled)

    wt = nc.NameCardWatcher(capture=lambda hwnd: (4, 4, gray), worker=so.OcrWorker(popen=fake_popen("die")))
    check("看畫面的工作遇到壞掉的子行程：沒有名牌、不出錯", wt.scan_now(1) == [] and wt.scan_now(1) == [])
    wt.stop()


# ---------------------------------------------------------------------------
# G. 隱私與設定畫面
# ---------------------------------------------------------------------------


def section_privacy_ui():
    print("G. 隱私與設定畫面")
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    root = logging.getLogger()
    old = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        wt = nc.NameCardWatcher(capture=lambda hwnd: (4, 4, b"\x80" * 16), worker=so.OcrWorker(popen=fake_popen("ok")))
        find = nc.find_name_cards
        nc.find_name_cards = lambda lines, w, h: [nc.NameCard("王世堅", "立法委員")]
        try:
            wt.scan_now(1)
        finally:
            nc.find_name_cards = find
        reg = SpeakerRegistry(FakeEncoder())
        sid, _, _, _ = speak(reg, unit(RNG.standard_normal(192)))
        reg.vote_name_card(sid, "王世堅"), reg.vote_name_card(sid, "王世堅")
        wt.stop()
    finally:
        root.removeHandler(handler)
        root.setLevel(old)
    logs = buf.getvalue()
    check("有記錄次數與耗時", "Name card watcher: 1 scans" in logs, logs[-300:])
    check("記錄檔沒有名字、職稱", "王世堅" not in logs and "立法委員" not in logs and "立 委" not in logs, logs[-300:])
    src = (ROOT / "app" / "name_cards.py").read_text(encoding="utf-8") + (ROOT / "app" / "screen_ocr.py").read_text(encoding="utf-8")
    check("不連網（沒有 httpx／socket／urllib／requests）", not any(x in src for x in ("httpx", "socket", "urllib", "requests")))
    import re

    check("畫面不寫檔（沒有 open／write_bytes／tempfile／圖檔）", not re.search(r"(?<![Pp])open\(|write_bytes|write_text|tempfile|\.bmp|\.png|\.jpg", src))
    pipe = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    check("管線記錄名牌改名時不寫名字", '_log.info("Speaker name changed by an on-screen name card (%s)", spk_id)' in pipe)

    from PySide6.QtWidgets import QApplication

    from app import config as cfg_mod
    from app import i18n, i18n_qt
    from app.ui_overlay import SettingsDialog

    app = QApplication.instance() or QApplication([])
    i18n_qt.install_qt_translator(app)
    sd = SettingsDialog(cfg_mod.AppConfig())
    check("設定頁有「影片名牌」開關，預設勾選", hasattr(sd, "chk_name_cards") and sd.chk_name_cards.isChecked())
    if hasattr(sd, "chk_name_cards"):
        check("存檔帶回設定", sd.build_updated_config().ocr_name_cards is True)
        sd.chk_name_cards.setChecked(False)
        out = sd.build_updated_config()
        check("取消勾選 → 存成關閉，其他講者設定不變", out.ocr_name_cards is False and out.enable_ocr_speaker_lookup is True
              and out.capture_chat_speaker_names == cfg_mod.AppConfig().capture_chat_speaker_names)
        sd.chk_ocr_lookup.setChecked(False)
        check("「畫面 OCR」關掉時，名牌開關變灰（用不到）", not sd.chk_name_cards.isEnabled())
        sd.chk_ocr_lookup.setChecked(True)
        check("再打開就可以勾", sd.chk_name_cards.isEnabled())
        en = i18n.t_en(sd.chk_name_cards.text())
        check("英文介面：開關文字是英文", en != sd.chk_name_cards.text() and not i18n.has_cjk(en), en)
    sd.deleteLater()
    off = cfg_mod.AppConfig()
    off.ocr_name_cards = False
    sd = SettingsDialog(off)
    check("原本關著：打開設定頁仍是關的（設定不被改回去）", not sd.chk_name_cards.isChecked() and sd.build_updated_config().ocr_name_cards is False)
    sd.deleteLater()
    app.processEvents()


def main() -> int:
    section_find()
    section_real_ocr()
    section_rhythm()
    section_votes()
    section_pipeline()
    section_broken()
    section_privacy_ui()
    print("ALL_NAME_CARDS_PASSED" if not FAILS else f"NAME_CARDS_FAILED {len(FAILS)}: {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
