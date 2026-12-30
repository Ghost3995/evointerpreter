"""v3.50 測試：框選翻譯（藍圖 3.50：「對方分享的簡報、聊天、網頁看不懂 → 框起來 → 本機 OCR 讀出來 → 翻譯；
框到的人名、術語可以加進專有名詞」）。

全部在鎖著的螢幕也能跑（測試先以鎖螢幕能跑的模擬為首要考量）：
A 文字整理（L6，從使用者會看到的結果寫）：中文字之間不加空白、黏在一起的英文字拆開、0/o l/i 形近字修回來、
  型號和數字不動、換行接回同一段、項目符號各自一段、小字放大、結果視窗不蓋住框。
B 翻譯：每段各翻、跟目標同語言的段落不送翻譯（中文照目標字體）、一段失敗不影響其他段、全失敗才報錯；
  框選翻譯不混進會議的前後文（真的 LiveTranslator，假的翻譯引擎）。
C 框選畫面（L3，真視窗 + 送滑鼠事件）：凍結的畫面、任何方向拖、裁到的是實際像素（125%／200% 縮放）、
  手滑點一下不算、Esc／右鍵取消、兩個螢幕只要一個框、框完凍結畫面丟掉、抓不到畫面就不開。
D 真的 OCR（L2）：畫一張英文簡報 → 真的 Windows OCR → 段落 → 結果視窗；複製、勾選術語加到詞彙表最前面。
E 真視窗（L3）：兩種模式工具列都有 🔍（U36、U30）、預設不顯示、勾了才出現、按了開始框選；
  系統匣、快捷鍵、設定兩種清單；結果視窗開著時再框一次會先藏起來（不框到自己）、取消就回來；不寫任何圖檔。
舊版（3.49.1）沒有框選翻譯：A 就失敗。
"""
from __future__ import annotations

import copy
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtCore import QEvent, QMetaObject, QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QAction, QColor, QFont, QImage, QMouseEvent, QPainter, QPixmap  # noqa: E402
from PySide6.QtQuick import QQuickItem  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import hotkeys as hk  # noqa: E402
from app.screen_ocr import OcrLine, OcrWord  # noqa: E402

try:
    from app import region_translate as rt
    from app import region_dialogs as rd
except ImportError:  # 3.49.1 以前沒有框選翻譯
    rt = rd = None

_tmp = tempfile.TemporaryDirectory()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(_tmp.name), Path(_tmp.name) / "config.json"  # 不碰真的設定檔

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def pump(sec):
    app = QApplication.instance()
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_until(pred, sec=5.0):
    end = time.time() + sec
    while time.time() < end:
        QApplication.instance().processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


def line(*words, y=0, h=20, x=10, gap=8):
    out, cx = [], x
    for w in words:
        ww = max(6, len(w) * h // 2)
        out.append(OcrWord(w, cx, y, ww, h))
        cx += ww + gap
    return OcrLine(tuple(out))


def mouse(widget, kind, pos, button=Qt.MouseButton.LeftButton):
    types = {"press": QEvent.Type.MouseButtonPress, "move": QEvent.Type.MouseMove, "release": QEvent.Type.MouseButtonRelease}
    held = Qt.MouseButton.NoButton if kind == "release" else button
    btn = Qt.MouseButton.NoButton if kind == "move" else button
    p = QPointF(pos)
    ev = QMouseEvent(types[kind], p, QPointF(widget.mapToGlobal(pos)), btn, held, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, ev)


def drag(widget, a, b):
    mouse(widget, "press", a)
    mid = QPoint((a.x() + b.x()) // 2, (a.y() + b.y()) // 2)
    mouse(widget, "move", mid)
    mouse(widget, "move", b)
    mouse(widget, "release", b)


def test_logic() -> None:
    print("[A] 文字整理")
    if rt is None:
        check("有框選翻譯（app/region_translate.py）", False)
        return
    check("中文字之間不加空白、英文字之間有空白、中英之間有空白",
          rt.join_words(["採購", "合約", "本月"]) == "採購合約本月" and rt.join_words(["Q3", "plan"]) == "Q3 plan"
          and rt.join_words(["導入", "Teams", "會議"]) == "導入 Teams 會議", rt.join_words(["導入", "Teams", "會議"]))
    check("黏在一起的英文字拆開（theplan → the plan）", rt.split_merged("theplan") == "the plan", rt.split_merged("theplan"))
    check("認得的字、人名、短字不拆（Bluetooth、Smith、plan）",
          [rt.split_merged(t) for t in ("Bluetooth", "Smith", "plan", "procurement")] == ["Bluetooth", "Smith", "plan", "procurement"])
    check("形近字修回來（0/o、l/i、1/l）：c0ntract → contract、ltems → Items、fina1 → final",
          [rt.fix_confusions(t) for t in ("c0ntract", "ltems", "fina1")] == ["contract", "Items", "final"],
          [rt.fix_confusions(t) for t in ("c0ntract", "ltems", "fina1")])
    check("數字和型號不動（2025、ZPH520、ZP342、Q3）",
          [rt.fix_confusions(t) for t in ("2025", "ZPH520", "ZP342", "Q3")] == ["2025", "ZPH520", "ZP342", "Q3"])
    lines = [line("Project", "Kestrel", "update", y=0, h=40),
             line("•", "The", "procurement", "contract", "with", "the", "supplier", "will", "be", y=80),
             line("signed", "this", "month.", y=106),
             line("•", "Move", "the", "remaining", "reports", "to", "the", "new", y=150),
             line("analytics", "platform.", y=176)]
    paras = [p.text for p in rt.paragraphs(lines)]
    check("標題、兩個項目各一段；換行接回同一句；項目符號拿掉",
          paras == ["Project Kestrel update",
                    "The procurement contract with the supplier will be signed this month.",
                    "Move the remaining reports to the new analytics platform."], paras)
    hy = rt.paragraphs([line("A", "multi-", y=0), line("line", "word", y=26)])
    check("斷行連字號接回（multi- line → multiline）", hy[0].text == "A multiline word", hy[0].text)
    zh = rt.paragraphs([line("與台北供應商的", y=0, h=30), line("採購合約本月定案", y=38, h=30)])
    check("中文換行接回不加空白", zh[0].text == "與台北供應商的採購合約本月定案", zh[0].text)
    check("小字先放大再辨識（字高 12 px → 2.5 倍），夠大的字不放大",
          abs(rt.upscale_factor(12, 800, 400) - 2.5) < 0.01 and rt.upscale_factor(30, 800, 400) == 1.0
          and rt.upscale_factor(23, 800, 400) == 1.0)
    check("放大不超過 OCR 能收的邊長", rt.upscale_factor(8, 2000, 500) * 2000 <= rt.OCR_MAX_SIDE + 1)
    check("任何方向拖都可以（右下往左上）", rt.normalize_rect(300, 200, 100, 50) == (100, 50, 200, 150))
    check("太小的框（手滑點一下）不算", not rt.region_ok(5, 40) and rt.region_ok(40, 40))
    scr = (0, 0, 1920, 1040)
    pos = rt.result_position((100, 100, 600, 300), (500, 400), scr)
    check("結果視窗放在框的右邊、不蓋住框", pos[0] >= 712 and not rt._overlaps((pos[0], pos[1], 500, 400), (100, 100, 600, 300)), pos)
    pos = rt.result_position((1300, 100, 600, 300), (500, 400), scr)
    check("右邊放不下 → 放左邊", pos[0] + 500 <= 1300 - 1 and pos[0] >= 0, pos)
    pos = rt.result_position((0, 0, 1920, 1040), (500, 400), scr)
    check("框住整個螢幕 → 疊在上面但完整在螢幕裡",
          0 <= pos[0] <= 1920 - 500 and 0 <= pos[1] <= 1040 - 400, pos)
    items = [("Hello", "你好"), ("Q3", "Q3")]
    check("複製：譯文／原文／雙語",
          (rt.plain_text(items), rt.plain_text(items, "original"), rt.plain_text(items, "both"))
          == ("你好\nQ3", "Hello\nQ3", "Hello\n你好\n\nQ3"))


def test_translate() -> None:
    print("[B] 翻譯")
    if rt is None:
        check("有框選翻譯", False)
        return
    calls = []

    def fake(text, lang):
        calls.append((text, lang))
        if "boom" in text:
            raise RuntimeError("engine down")
        return f"譯[{text}]"

    out, failed = rt.translate_paragraphs(["Plan for Q3", "这里是简体后面", "boom now", "日本語のテキストです"], fake, "auto", "zh-TW")
    check("英文段落送翻譯、語言標 en", calls[0] == ("Plan for Q3", "en") and out[0][1] == "譯[Plan for Q3]", calls)
    check("中文段落不送翻譯，照目標（繁中）字體顯示", out[1][1] == "這裡是簡體後面" and all("這" not in c[0] for c in calls), out[1])
    check("一段翻譯失敗：那段空白、其他段照常", out[2][1] == "" and failed == 1 and out[3][1].startswith("譯["), (out, failed))
    check("日文段落照字形標 ja", ("日本語のテキストです", "ja") in calls, calls)
    calls.clear()
    out, _f = rt.translate_paragraphs(["这里是简体"], fake, "auto", "zh-CN")
    check("目標簡中：中文段落轉簡體、不送翻譯", out == [("这里是简体", "这里是简体")] and not calls, out)

    class FakeOcr:
        def __init__(self, lines):
            self.lines = lines
            self.calls = 0

        def recognize(self, w, h, gray):
            self.calls += 1
            return self.lines

    lines = [line("Project", "Kestrel", "update", y=0, h=40), line("•", "Ship", "it", "now.", y=80, h=40)]
    res = rt.run(FakeOcr(lines), 200, 120, bytes(200 * 120), lambda t, lang: "譯：" + t, "en", "zh-TW")
    check("OCR → 段落 → 每段翻譯", [t for _p, t in res.items] == ["譯：Project Kestrel update", "譯：Ship it now."] and not res.error,
          res)
    check("框到的全部原文留給找術語", res.text == "Project Kestrel update\nShip it now.", res.text)
    check("沒辨識能力 → error=ocr", rt.run(FakeOcr(None), 200, 120, bytes(200 * 120), fake, "en", "zh-TW").error == "ocr")
    check("框裡沒字 → error=empty", rt.run(FakeOcr([]), 200, 120, bytes(200 * 120), fake, "en", "zh-TW").error == "empty")
    res = rt.run(FakeOcr(lines), 200, 120, bytes(200 * 120), lambda t, lang: 1 / 0, "en", "zh-TW")
    check("要翻的段落全部失敗 → error=translate，原文還在", res.error == "translate" and [p for p, _t in res.items] == ["Project Kestrel update", "Ship it now."])
    many = [line(f"Line{i}", "text.", y=i * 80, h=40) for i in range(rt.MAX_PARAGRAPHS + 5)]
    res = rt.run(FakeOcr(many), 200, 120, bytes(200 * 120), lambda t, lang: t, "en", "zh-TW")
    check(f"字太多只翻前 {rt.MAX_PARAGRAPHS} 段並說明", len(res.items) == rt.MAX_PARAGRAPHS and res.truncated)
    stop = {"n": 0}

    def aborting():
        stop["n"] += 1
        return stop["n"] > 1

    res = rt.run(FakeOcr(lines), 200, 120, bytes(200 * 120), lambda t, lang: t, "en", "zh-TW", abort=aborting)
    check("關 App 時中途停（不再翻後面的段）", len(res.items) == 1, res.items)

    # 不混進會議的前後文：真的 LiveTranslator + 假的 AI 離線翻譯
    from app import translator as tr

    class FakeMgr:
        def hymt_usable(self, dst):
            return True

        def hymt_translate(self, t, s, d, interim=False):
            return "譯：" + t

    cfg = cfg_mod.AppConfig()
    cfg.translator_provider = "auto_best"
    cfg.glossary = {}
    lt = tr.LiveTranslator(cfg, offline_mgr=FakeMgr())
    lt.translate("We ship next week.", "en")
    n0 = len(lt._context)
    from app.pipeline import TranslationPipeline

    has = hasattr(TranslationPipeline, "translate_text")
    got = TranslationPipeline.translate_text(SimpleNamespace(_translator=lt), "Slide title here", "en") if has else ""
    check("管線的框選翻譯用使用者設定的翻譯", got == "譯：Slide title here", got)
    check("框選翻譯不放進會議的前後文（下一句會議翻譯看不到簡報字）", n0 == 1 and len(lt._context) == 1, list(lt._context))
    lt.translate("Then we test it.", "en")
    check("之後的會議句照常進前後文", len(lt._context) == 2)


def _slide_image(w=900, h=500, dpr=1.0) -> QImage:
    img = QImage(int(w * dpr), int(h * dpr), QImage.Format.Format_RGB32)
    img.fill(QColor(255, 255, 255))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    p.setPen(QColor(20, 20, 20))
    f = QFont("Segoe UI")
    f.setPixelSize(int(44 * dpr))
    f.setBold(True)
    p.setFont(f)
    p.drawText(QRect(int(40 * dpr), int(30 * dpr), int(800 * dpr), int(70 * dpr)), Qt.AlignmentFlag.AlignLeft, "Kestrel rollout plan")
    f.setBold(False)
    f.setPixelSize(int(30 * dpr))
    p.setFont(f)
    rows = ["• The ZPH520 contract will be signed in March.", "• Move the remaining reports to the new platform."]
    for i, r in enumerate(rows):
        p.drawText(QRect(int(40 * dpr), int((150 + i * 90) * dpr), int(840 * dpr), int(60 * dpr)), Qt.AlignmentFlag.AlignLeft, r)
    p.end()
    return img


def _pix(img: QImage, dpr: float) -> QPixmap:
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(dpr)
    return pm


class FakeScreen:
    def __init__(self, rect: QRect):
        self._r = rect

    def geometry(self):
        return QRect(self._r)


def test_selector() -> None:
    print("[C] 框選畫面（真視窗，送滑鼠事件）")
    if rd is None:
        check("有框選畫面", False)
        return
    for dpr in (1.0, 1.25, 2.0):
        img = QImage(int(400 * dpr), int(300 * dpr), QImage.Format.Format_RGB32)
        img.fill(QColor(255, 255, 255))
        p = QPainter(img)
        p.fillRect(QRect(int(100 * dpr), int(50 * dpr), int(100 * dpr), int(100 * dpr)), QColor(255, 0, 0))
        p.end()
        sel = rd.RegionSelector(_pix(img, dpr), QRect(0, 0, 400, 300))
        sel.show()
        pump(0.1)
        got = []
        sel.selected.connect(lambda r, im, got=got: got.append((QRect(r), im)))
        drag(sel, QPoint(200, 150), QPoint(100, 50))  # 右下往左上
        ok = len(got) == 1
        r, im = got[0] if ok else (QRect(), QImage())
        exp = int(round(100 * dpr))
        check(f"縮放 {int(dpr * 100)}%：裁到實際像素（{exp}×{exp}）、內容就是框住的那塊",
              ok and r == QRect(100, 50, 100, 100) and abs(im.width() - exp) <= 1 and abs(im.height() - exp) <= 1
              and QColor(im.pixel(im.width() // 2, im.height() // 2)) == QColor(255, 0, 0),
              (got and (r, im.width(), im.height())))
        sel.close()
    sel = rd.RegionSelector(_pix(_slide_image(), 1.0), QRect(0, 0, 900, 500))
    sel.show()
    pump(0.05)
    got, cancel = [], []
    sel.selected.connect(lambda r, im: got.append(r))
    sel.cancelled.connect(lambda: cancel.append(1))
    drag(sel, QPoint(50, 50), QPoint(53, 52))
    check("手滑點一下不算，框選畫面還開著", not got and not cancel and sel.isVisible())
    QTest.keyClick(sel, Qt.Key.Key_Escape)
    check("Esc 取消", cancel == [1])
    mouse(sel, "press", QPoint(30, 30), Qt.MouseButton.RightButton)
    check("右鍵取消", cancel == [1, 1])
    sel.close()

    shots = {0: _pix(_slide_image(400, 300), 1.0), 1: _pix(_slide_image(400, 300), 1.0)}
    screens = [FakeScreen(QRect(0, 0, 400, 300)), FakeScreen(QRect(400, 0, 400, 300))]
    order = []

    def grab(sc):
        order.append(screens.index(sc))
        return shots[screens.index(sc)]

    cap = rd.RegionCapture(screens, grab)
    done = []
    cap.finished.connect(lambda im, r: done.append((im, r)))
    check("兩個螢幕各抓一張、各蓋一個框選畫面", cap.start() and len(cap.selectors) == 2 and order == [0, 1])
    sels = list(cap.selectors)
    check("框選中再按一次不會再開一組", not cap.start() and len(cap.selectors) == 2)
    drag(sels[1], QPoint(20, 30), QPoint(220, 130))
    check("在第二個螢幕框 → 回傳全域位置（x 加上第一個螢幕寬）",
          len(done) == 1 and done[0][1] == QRect(420, 30, 200, 100) and done[0][0].width() == 200, done and done[0][1])
    pump(0.1)
    check("框好後兩個螢幕的框選畫面都關掉、凍結畫面丟掉",
          not cap.selectors and not cap.active and all(s._pix.isNull() for s in sels))
    cap = rd.RegionCapture(screens, grab)
    done.clear()
    cap.finished.connect(lambda im, r: done.append((im, r)))
    cap.start()
    QTest.keyClick(cap.selectors[0], Qt.Key.Key_Escape)
    check("Esc 取消 → 回傳空的、全部關掉", done == [(None, None)] and not cap.selectors)
    cap = rd.RegionCapture(screens, lambda sc: QPixmap())
    check("抓不到畫面 → 不開框選畫面", not cap.start() and not cap.selectors and not cap.active)


def _ocr_available():
    from app.screen_ocr import OcrWorker

    w = OcrWorker()
    try:
        img = _slide_image()
        gw, gh, gray = rd.qimage_gray(img)
        lines = w.recognize(gw, gh, gray)
        return w, lines
    except Exception:  # noqa: BLE001
        w.close()
        return None, None


def test_real_ocr() -> None:
    print("[D] 真的 Windows OCR + 結果視窗")
    if rd is None:
        check("有框選翻譯", False)
        return
    worker, lines = _ocr_available()
    if worker is None or lines is None:
        print("  ENV   這台電腦沒有可用的 Windows OCR 語言：只測「不能辨識」的說明")
        res = rt.run(SimpleNamespace(recognize=lambda w, h, g: None), 10, 10, bytes(100), lambda t, lang: t, "en", "zh-TW")
        check("不能辨識 → 說明而不是空白", res.error == "ocr")
        return
    try:
        gw, gh, gray = rd.qimage_gray(_slide_image())
        res = rt.run(worker, gw, gh, gray, lambda t, lang: "譯：" + t, "en", "zh-TW")
        paras = [p for p, _t in res.items]
        text = " ".join(paras).lower()
        check("真的 OCR 讀出英文簡報的三段（標題 + 兩個項目）", len(paras) == 3, paras)
        words = ["kestrel", "rollout", "plan", "zph520", "contract", "signed", "march", "remaining", "reports", "platform"]
        hit = [w for w in words if w in text]
        check("關鍵字幾乎都讀對（≥ 8/10；粗體標題的 K 偶爾被讀成 l(，見 tools/region_ocr_bench.py）", len(hit) >= 8, (hit, paras))
        small = _slide_image().scaled(450, 250, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        sw, sh, sg = rd.qimage_gray(small)
        res2 = rt.run(worker, sw, sh, sg, lambda t, lang: t, "en", "zh-TW")
        t2 = " ".join(p for p, _t in res2.items).lower()
        check("縮成一半（Teams 小視窗）先放大再讀，關鍵字 ≥ 8/10",
              res2.scale > 1.0 and sum(w in t2 for w in words) >= 8, (res2.scale, t2))

        copied, added = [], []

        def add_terms(items):
            added.extend(items)
            return len(items)

        def work(w, h, g):
            return rt.run(worker, w, h, g, lambda t, lang: "譯：" + t, "en", "zh-TW")

        dlg = rd.RegionResultDialog(work, copied.append, add_terms, lambda: {"Kestrel": "Kestrel"}, lambda: None)
        dlg.show()
        dlg.run(_slide_image())
        check("結果視窗：辨識中按鈕不能按", not dlg.btn_copy.isEnabled() and dlg.busy)
        check("辨識和翻譯在背景，結果送回畫面", wait_until(lambda: not dlg.busy, 20))
        html = dlg.view.toPlainText()
        check("每段原文 + 譯文都顯示", "譯：" in html and "ZPH520" in html and "remaining" in html, html[:200])
        check("複製譯文 → 只有譯文", dlg.copy("translation").startswith("譯：") and copied and copied[-1].startswith("譯："), copied)
        check("複製原文 → 只有原文", "譯：" not in dlg.copy("original"))
        terms = [cb.text() for cb in dlg.term_boxes]
        check("框到的產品名列成術語候選；詞彙表裡已有的（Kestrel）不列", "ZPH520" in terms and "Kestrel" not in terms, terms)
        for cb in dlg.term_boxes:
            cb.setChecked(cb.text() == "ZPH520")
        n = dlg.add_ticked()
        check("勾選的詞加入詞彙表，加過的變灰不能再加", n == 1 and added == [("ZPH520", "ZPH520")]
              and not dlg.btn_terms.isEnabled(), (n, added))
        seq1 = dlg.run(_slide_image())
        seq2 = dlg.run(_slide_image(dpr=1.0))
        check("連框兩次：只顯示最新那次", seq2 == seq1 + 1 and wait_until(lambda: not dlg.busy, 20))
        dlg.close()
        dlg.deleteLater()
    finally:
        worker.close()


def _visible(item) -> bool:
    if item is None:
        return False
    it = item
    while it is not None:
        if not it.isVisible() or it.opacity() <= 0.01:
            return False
        it = it.parentItem()
    return item.width() > 0


def test_window() -> None:
    print("[E] 真視窗：工具列、系統匣、快捷鍵、設定、整個流程")
    if rd is None:
        check("有框選翻譯", False)
        return
    from app.ui_overlay import SettingsDialog, create_overlay_engine

    app = QApplication.instance()
    engine = bridge = win = None
    before = {p.name for p in Path(_tmp.name).rglob("*")}
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.subtitle_mode = False
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        win.show()
        pump(0.5)

        def apply(**changes):
            new = copy.deepcopy(bridge._cfg)
            for k, v in changes.items():
                setattr(new, k, v)
            bridge._apply_new_config(new)
            pump(0.3)

        nb, cb = win.findChild(QQuickItem, "regionBtn"), win.findChild(QQuickItem, "cinemaTbRegion")
        check("兩種模式的工具列都有 🔍（U36）", nb is not None and cb is not None)
        check("預設不顯示（沒動過的人工具列跟以前一樣）", not _visible(nb) and not bridge._cfg.tb_show_region and not bridge._cfg.sub_tb_show_region)
        apply(tb_show_region=True)
        check("一般模式勾了 → 🔍 出現", _visible(nb))
        sd = SettingsDialog(bridge._cfg)
        check("設定的兩種模式清單都有 🔍 框選翻譯（U30、U36）",
              "tb_show_region" in sd._tb_checks and "sub_tb_show_region" in sd._sub_tb_checks
              and sd._tb_checks["tb_show_region"].text().startswith("🔍") and sd._sub_tb_checks["sub_tb_show_region"].text().startswith("🔍"))
        icons = [c.text().split(" ")[0] for c in sd._tb_checks.values()]
        check("一般模式清單圖示不重複（🔍 沒跟別的撞）", len(icons) == len(set(icons)), [i for i in icons if icons.count(i) > 1])
        icons = [c.text().split(" ")[0] for c in sd._sub_tb_checks.values()]
        check("電影模式清單圖示不重複", len(icons) == len(set(icons)), [i for i in icons if icons.count(i) > 1])
        sd.deleteLater()
        from app import toolbar_presets as tbp

        mv = tbp.preset_values(tbp.MEETING)
        check("「會議」一鍵設定兩種模式都有 🔍", mv.get("tb_show_region") and mv.get("sub_tb_show_region"))
        a = bridge.findChild(QAction, "trayRegion")
        check("系統匣選單有「🔍 框選翻譯」", a is not None and a.text().startswith("🔍"))
        check("可以設快捷鍵（預設沒有鍵）", "region_translate" in bridge._tray_hk_actions and "region_translate" in hk.ACTION_LABELS
              and not hk.DEFAULT_HOTKEYS.get("region_translate"))
        src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
        check("快捷鍵接到同一個動作", '"region_translate": self.startRegionTranslate' in src)

        # 整個流程：按 🔍 → 凍結畫面（假的螢幕截圖）→ 拖框 → 結果視窗
        slide = _pix(_slide_image(), 1.0)
        orig_grab = rd.grab_screen
        rd.grab_screen = lambda sc: slide
        copied = []
        bridge._clipboard_set = copied.append
        bridge.set_region_translator(lambda text, lang: "譯：" + text)
        try:
            QMetaObject.invokeMethod(nb, "clicked")
            pump(0.2)
            cap = bridge._region_capture
            check("按 🔍 → 每個螢幕蓋一個凍結畫面", cap is not None and cap.active and len(cap.selectors) == len(QApplication.screens()))
            if cap is not None and cap.selectors:
                drag(cap.selectors[0], QPoint(10, 10), QPoint(890, 480))
                pump(0.2)
            dlg = bridge._region_dlg
            check("拖好 → 結果視窗開啟（一般視窗，不是 exec）", dlg is not None and dlg.isVisible() and not dlg.isModal())
            ok = dlg is not None and wait_until(lambda: not dlg.busy, 25)
            check("結果出來了", ok and dlg.result is not None, dlg and dlg.lbl_status.text())
            if ok and dlg.result is not None and dlg.result.error != "ocr":
                check("用設定的翻譯翻了每一段", dlg.result.items and all(t.startswith("譯：") for _p, t in dlg.result.items), dlg.result.items)
                dlg.copy("translation")
                check("複製走 App 的剪貼簿（貼上是使用者自己做）", copied and copied[-1].startswith("譯："))
                for c in dlg.term_boxes:
                    c.setChecked(c.text() == "ZPH520")
                if any(c.isChecked() for c in dlg.term_boxes):
                    first_before = list(bridge._cfg.glossary)[:1]
                    dlg.add_ticked()
                    check("勾選的術語加到詞彙表最前面（辨識只看前 24 個）並存檔",
                          list(bridge._cfg.glossary)[0] == "ZPH520" and cfg_mod.CONFIG_PATH.exists(), (first_before, list(bridge._cfg.glossary)[:3]))
                else:
                    check("框到 ZPH520 這個術語候選", False, [c.text() for c in dlg.term_boxes])
            # 結果視窗開著再按 🔍：先藏起來，取消就回來
            QMetaObject.invokeMethod(nb, "clicked")
            pump(0.2)
            cap = bridge._region_capture
            check("再框一次：結果視窗先藏起來（不會框到自己）", dlg is not None and not dlg.isVisible() and cap is not None and cap.active)
            if cap is not None and cap.selectors:
                QTest.keyClick(cap.selectors[0], Qt.Key.Key_Escape)
                pump(0.2)
            check("取消 → 結果視窗回來、內容不變", dlg is not None and dlg.isVisible() and dlg.result is not None)
            rd.grab_screen = lambda sc: QPixmap()
            bridge.startRegionTranslate()
            pump(0.1)
            check("抓不到螢幕 → 狀態列說明，不卡住", bridge._region_capture is None and "抓不到" in bridge._status_text, bridge._status_text)

            # 電影模式
            bridge.toggleSubtitleMode()
            pump(0.5)
            win.setProperty("cinFade", 1.0)
            pump(0.2)
            check("電影模式預設也不顯示", not _visible(cb))
            apply(sub_tb_show_region=True)
            win.setProperty("cinFade", 1.0)
            pump(0.2)
            check("電影模式勾了 → 🔍 出現", _visible(cb))
            rd.grab_screen = lambda sc: slide
            QMetaObject.invokeMethod(cb, "clicked")
            pump(0.2)
            cap = bridge._region_capture
            check("電影模式按 🔍 一樣開始框選", cap is not None and cap.active)
            if cap is not None and cap.selectors:
                mouse(cap.selectors[0], "press", QPoint(5, 5), Qt.MouseButton.RightButton)
                pump(0.2)
            bridge.toggleSubtitleMode()
            pump(0.4)
        finally:
            rd.grab_screen = orig_grab
        after = {p.name for p in Path(_tmp.name).rglob("*")}
        imgs = [n for n in after - before if re.search(r"\.(png|jpe?g|bmp|gif|tiff?)$", n, re.I)]
        check("整個流程沒有寫出任何圖檔（框到的畫面只在記憶體）", not imgs, imgs)
        rsrc = (ROOT / "app" / "region_dialogs.py").read_text(encoding="utf-8") + (ROOT / "app" / "region_translate.py").read_text(encoding="utf-8")
        check("框選翻譯的程式不存圖、不寫檔", not re.search(r"\.save\(|open\([^)]*['\"]w", rsrc))
    finally:
        if bridge is not None:
            if getattr(bridge, "_region_dlg", None) is not None:
                bridge._region_dlg.close()
            bridge.cleanup()
            check("關 App：OCR 背景程序也關掉", getattr(bridge, "_region_ocr", None) is None or bridge._region_ocr._proc is None
                  or bridge._region_ocr._proc.poll() is not None)
        if win is not None:
            win.hide()


def main() -> int:
    # 一般平台：offscreen 沒有字型，畫出來的字 OCR 讀不到
    app = QApplication.instance() or QApplication(sys.argv)  # noqa: F841
    test_logic()
    test_translate()
    test_selector()
    test_real_ocr()
    test_window()
    print("ALL_V350_PASSED" if OK else "V350_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
