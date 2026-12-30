"""v3.50 框選翻譯的前置量測：Windows 內建 OCR 讀簡報上的英文有多準。

這台（和使用者、同事的電腦）通常只裝了中文 OCR 引擎（zh-Hant-TW），英文引擎要另外裝語言功能。
這支工具把「簡報畫面」畫成圖（Qt 離屏繪製，螢幕鎖著也能跑），模擬 Teams 分享畫面被縮小的情況，
送進 app/screen_ocr.OcrWorker（跟 App 同一個常駐子行程），算字錯率（WER，英文）／字錯率（CER，中文）。

另外 --pptx <檔案>：用真的 PowerPoint 把每張投影片匯出成圖（需要 Office），文字從 .pptx 讀，當參考答案。

結果寫到 tests/_artifacts/region_ocr_bench.json；只寫數字，不寫辨識到的文字。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

SLIDES_EN = [
    ("Q3 Product Roadmap Review", [
        "Ship the ZPH520 firmware update to all regions by October 15",
        "Reduce average support ticket response time below four hours",
        "Finalize the procurement contract with the Taipei vendor",
        "Migrate the remaining dashboards to the new analytics platform",
        "Open question: who owns the European launch checklist?",
    ]),
    ("Customer Feedback Summary", [
        "Users want faster pairing with Bluetooth headsets",
        "Several enterprise accounts requested single sign-on support",
        "Battery life complaints dropped by 37 percent after the patch",
        "The onboarding video is too long and should be split into chapters",
        "Next step: schedule interviews with five pilot customers",
    ]),
    ("Budget and Headcount", [
        "Engineering headcount stays flat until the next fiscal year",
        "Marketing budget shifts toward trade shows in the second half",
        "Cloud hosting costs increased because of the new video pipeline",
        "We need approval for two contractors on the mobile project",
        "Risk: the exchange rate may affect component pricing",
    ]),
    ("Action Items", [
        "Kevin will send the revised schedule before Friday",
        "Grace to confirm the shipping date with the logistics team",
        "Legal review of the partner agreement is still pending",
        "Update the training slides for the sales kickoff meeting",
        "Follow up on the certification test results next week",
    ]),
]

SLIDES_ZH = [
    ("第三季產品規劃", [
        "十月十五日前完成所有地區的韌體更新",
        "客服回覆時間平均要降到四小時以內",
        "與台北供應商的採購合約本月定案",
        "剩下的報表移到新的分析平台",
    ]),
]

FONTS = ["Segoe UI", "Calibri", "Arial", "Times New Roman"]
SCALES = [1.0, 0.75, 0.55, 0.4]  # 1920 寬的投影片在分享畫面裡被縮成的比例（0.4 ≈ Teams 小視窗）
THEMES = [("light", (255, 255, 255), (20, 20, 20)), ("dark", (24, 40, 72), (245, 245, 245))]


def render_slide(title, bullets, font, theme, scale, w=1920, h=1080):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QImage, QPainter

    _name, bg, fg = theme
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(*bg))
    p = QPainter(img)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    p.setPen(QColor(*fg))
    f = QFont(font)
    f.setPixelSize(64)
    f.setBold(True)
    p.setFont(f)
    p.drawText(110, 90, w - 220, 120, Qt.AlignLeft | Qt.AlignVCenter, title)
    f.setBold(False)
    f.setPixelSize(40)
    p.setFont(f)
    y = 270
    for b in bullets:
        p.drawText(110, y, 40, 60, Qt.AlignLeft | Qt.AlignVCenter, "•")
        p.drawText(160, y, w - 270, 60, Qt.AlignLeft | Qt.AlignVCenter, b)
        y += 120
    p.end()
    if scale != 1.0:
        img = img.scaled(int(w * scale), int(h * scale), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return qimage_gray(img)


def qimage_gray(img):
    from PySide6.QtGui import QImage

    g = img.convertToFormat(QImage.Format_Grayscale8)
    w, h, bpl = g.width(), g.height(), g.bytesPerLine()
    arr = np.frombuffer(g.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)[:, :w]
    return w, h, np.ascontiguousarray(arr).tobytes()


def _edit(a, b):
    d = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(b) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(b)]


def norm_words(s):
    return re.findall(r"[a-z0-9]+", s.lower())


def norm_chars(s):
    return [c for c in s if "一" <= c <= "鿿" or c.isalnum()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pptx", default="")
    ap.add_argument("--no-upscale", action="store_true")
    ap.add_argument("--join", default="app", choices=["app", "space"], help="app = app/region_translate.join_words（有的話）")
    args = ap.parse_args()

    from PySide6.QtGui import QGuiApplication

    # offscreen 平台沒有字型，畫出來全是方塊：用一般的 Windows 平台（不開視窗，螢幕鎖著也能畫）
    qapp = QGuiApplication.instance() or QGuiApplication(["x"])  # noqa: F841
    from app import screen_ocr

    try:
        from app.region_translate import lines_text, recognize
    except Exception:
        lines_text = recognize = None
    use_app_join = args.join == "app" and lines_text is not None

    def text_of(lines):
        if use_app_join:
            return lines_text(lines)
        return "\n".join(ln.text for ln in lines)

    ocr = screen_ocr.OcrWorker()
    res = {"upscale": not args.no_upscale, "engine": "", "join": "app" if use_app_join else "space", "en": {}, "zh": {}, "ms": []}
    for font in FONTS:
        for theme in THEMES:
            for sc in SCALES:
                errs = refs = 0
                for title, bullets in SLIDES_EN:
                    w, h, g = render_slide(title, bullets, font, theme, sc)
                    t0 = time.perf_counter()
                    lines = recognize(ocr, w, h, g, upscale=not args.no_upscale)[0] if recognize else ocr.recognize(w, h, g)
                    res["ms"].append(round((time.perf_counter() - t0) * 1000))
                    ref = norm_words(" ".join([title] + bullets))
                    hyp = norm_words(text_of(lines or []))
                    errs += _edit(ref, hyp)
                    refs += len(ref)
                res["en"][f"{font}|{theme[0]}|{sc}"] = round(errs / max(1, refs), 4)
        for sc in SCALES:
            errs = refs = 0
            for title, bullets in SLIDES_ZH:
                w, h, g = render_slide(title, bullets, "Microsoft JhengHei", THEMES[0], sc)
                lines = recognize(ocr, w, h, g, upscale=not args.no_upscale)[0] if recognize else ocr.recognize(w, h, g)
                ref = norm_chars("".join([title] + bullets))
                hyp = norm_chars(text_of(lines or []))
                errs += _edit(ref, hyp)
                refs += len(ref)
            res["zh"][f"JhengHei|light|{sc}"] = round(errs / max(1, refs), 4)
    res["engine"] = ocr.language
    ocr.close()
    by_scale = {}
    for k, v in res["en"].items():
        by_scale.setdefault(k.split("|")[2], []).append(v)
    res["en_by_scale"] = {k: round(sum(v) / len(v), 4) for k, v in by_scale.items()}
    res["ms_median"] = sorted(res["ms"])[len(res["ms"]) // 2] if res["ms"] else None
    del res["ms"]
    out = ROOT / "tests" / "_artifacts" / "region_ocr_bench.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("upscale", res["upscale"], "engine", res["engine"], "join", res["join"], "ms_median", res["ms_median"])
    print("EN WER by scale", res["en_by_scale"])
    print("ZH CER", res["zh"])
    worst = sorted(res["en"].items(), key=lambda kv: -kv[1])[:6]
    print("EN worst", worst)
    return 0


if __name__ == "__main__":
    sys.exit(main())
