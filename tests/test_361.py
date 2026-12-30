"""v3.61 測試：介面語言第二輪＋好讀配色（藍圖 3.61）。

藍圖：「9 種機器翻譯的長句做回譯檢查、德文與泰文設定視窗量版面；有感改善：新增高對比與大字配色」。
- 量出來的問題（3.60）：德文設定視窗有一個勾選框 1431 px 寬，「音訊」頁要左右捲 864 px、整個視窗被撐到 1119 px；
  英文、泰文、日文…也都要捲；詞彙表頁的說明、快捷鍵頁把視窗撐到 991 px 高；北歐霜白的辨識中原文 4.1:1（低於 WCAG AA）。
- 全部在鎖螢幕能跑：真的設定視窗（offscreen）、真的字幕視窗。舊版（3.60）沒有高對比配色、版面量測失敗。
執行：.\\.venv\\Scripts\\python.exe tests\\test_361.py
"""
from __future__ import annotations

import csv
import gc
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

FAILS: list = []
TMP = Path(tempfile.mkdtemp(prefix="tlt361_"))


def check(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  -> {str(detail)[:400]}" if not ok and detail != "" else ""), flush=True)
    if not ok:
        FAILS.append(name)


def pump(sec: float) -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.monotonic() + sec
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def _lum(h: str) -> float:
    h = h.lstrip("#")
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def contrast(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


# ---------------------------------------------------------------- A 配色
def section_a():
    print("[A] 好讀配色：高對比黑／白，所有配色的字至少 WCAG AA")
    from app import config as cfg_mod

    S = cfg_mod.SKIN_PRESETS
    for sid, light in (("high_contrast_dark", False), ("high_contrast_light", True)):
        check(f"有 {sid}", sid in S)
        if sid not in S:
            continue
        p = S[sid]
        check(f"{sid}：欄位跟其他配色一樣", set(p) == set(S["obsidian_studio"]), set(S["obsidian_studio"]) ^ set(p))
        check(f"{sid}：is_light={light}", p["is_light"] is light)
        live_tail = p["accent"] if light else "#FBBF24"  # QML cardTranslation.liveColor：淺色用 accent，深色固定琥珀
        for name, fg, bg, need in (("定稿譯文／卡片", p["text_primary"], p["bg_card"], 7.0),
                                   ("定稿譯文／辨識中卡片", p["text_primary"], p["bg_card_live"], 7.0),
                                   ("原文／卡片", p["text_secondary"], p["bg_card"], 7.0),
                                   ("辨識中原文／辨識中卡片", p["secondary"], p["bg_card_live"], 7.0),
                                   ("按鈕字／按鈕", p["accent_text"], p["accent"], 7.0),
                                   ("預翻譯尾段（橘字）／辨識中卡片", live_tail, p["bg_card_live"], 4.5),
                                   ("邊框／底", p["border"], p["bg_base"], 3.0)):
            r = contrast(fg, bg)
            check(f"{sid}：{name} 對比 {r:.1f} ≥ {need}", r >= need)
        check(f"{sid}：預翻譯尾段跟定稿字分得出來（不同顏色）", live_tail.lower() != p["text_primary"].lower())
    for sid, p in S.items():
        for name, fg, bg in (("原文", p["text_secondary"], p["bg_card"]), ("辨識中原文", p["secondary"], p["bg_card_live"]),
                             ("譯文", p["text_primary"], p["bg_card"])):
            r = contrast(fg, bg)
            check(f"{sid}：{name}對比 {r:.1f} ≥ 4.5（WCAG AA）", r >= 4.5)
    qml = (ROOT / "app" / "qml" / "SubtitleOverlay.qml").read_text(encoding="utf-8")
    check("字幕視窗的配色選單有兩個高對比", 'value: "high_contrast_dark"' in qml and 'value: "high_contrast_light"' in qml)
    en = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))["strings"]
    for k in ("🎨 高對比黑", "🎨 高對比白", "高對比黑 (High Contrast Dark)", "高對比白 (High Contrast Light)"):
        check(f"英文表有「{k}」", k in en)
    for lang in ("ja", "de", "th"):
        t = json.loads((ROOT / "app" / f"i18n_{lang}.json").read_text(encoding="utf-8"))["strings"]
        v = t.get("🎨 高對比白", "")
        check(f"{lang}：「高對比白」不是翻成「光線／照明」", v and not any(b in v for b in ("Licht", "แสง", "ライト")), v)


def section_a2():
    print("[A2] 真的字幕視窗：換成高對比，顏色真的變；系統匣與設定的配色清單也有")
    try:
        from PySide6.QtWidgets import QApplication

        from app import config as cfg_mod
        from app import hotkeys as hk
        from app import ui_overlay as uo
    except Exception as exc:  # noqa: BLE001
        check("Qt 可以用", False, exc)
        return
    app = QApplication.instance() or QApplication(sys.argv)
    cfg_mod.USER_DATA_DIR = TMP / "ud"
    cfg_mod.USER_DATA_DIR.mkdir(exist_ok=True)
    cfg_mod.CONFIG_PATH = cfg_mod.USER_DATA_DIR / "config.json"
    engine = bridge = win = None
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.whats_new_seen = "9.99"
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = uo.create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        win.show()
        pump(0.3)
        check("系統匣配色選單有兩個高對比", {"high_contrast_dark", "high_contrast_light"} <= set(bridge._skin_actions))
        for sid, base, text in (("high_contrast_dark", "#000000", "#ffffff"), ("high_contrast_light", "#ffffff", "#000000")):
            bridge.setQuickThemeSkin(sid)
            pump(0.2)
            got_base = win.property("cBgBase").name()
            got_text = win.property("cTextPrimary").name()
            check(f"{sid}：視窗底色 {got_base}、字 {got_text}", (got_base, got_text) == (base, text), (got_base, got_text))
            check(f"{sid}：存進設定", bridge._cfg.theme_skin == sid)
        dlg = uo.SettingsDialog(bridge._cfg)
        ids = [dlg.cmb_theme_skin.itemData(i) for i in range(dlg.cmb_theme_skin.count())]
        check("設定視窗配色清單有兩個高對比", {"high_contrast_dark", "high_contrast_light"} <= set(ids), ids)
        css = uo.build_dialog_stylesheet("high_contrast_light", 13)
        check("設定視窗樣式表用高對比白的顏色", "#943500" in css and "#FFFFFF" in css.upper())
        dlg.deleteLater()
    finally:
        if bridge is not None:
            bridge.cleanup()
        if win is not None:
            win.hide()
        win = None
        pump(0.2)
        engine = None  # noqa: F841
        if bridge is not None:
            bridge.deleteLater()
            app.processEvents()
        bridge = None
        gc.collect()


# ---------------------------------------------------------------- B 版面
def section_b():
    print("[B] 設定視窗 12 種介面語言：每一頁都不用左右捲、沒有截字、視窗不被撐寬撐高（真的視窗，每頁切過去量）")
    import subprocess

    from app import i18n

    def run(langs, scale=100):
        # 用 Windows 真的平台量（offscreen 平台的字型是「Sans Serif」，字寬跟使用者看到的不一樣）；鎖螢幕也能開視窗
        out = TMP / f"layout_{scale}.json"
        env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
        subprocess.run([sys.executable, str(ROOT / "tools" / "settings_layout_probe.py"), *langs, "--scale", str(scale),
                        "--json", str(out)], cwd=str(ROOT), env=env, capture_output=True, timeout=900)
        return json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {}

    langs = list(i18n.LANGS)
    res = run(langs)
    check("量版面的工具有結果", set(res) == set(langs), list(res))
    if set(res) != set(langs):
        return
    for lang in langs:
        r = res[lang]
        check(f"{lang}：沒有截字", not r["clipped"], r["clipped"][:3])
        check(f"{lang}：沒有一頁要左右捲", not r["hscroll"], [h[:3] for h in r["hscroll"]][:3])
        w, h = r["size"]
        check(f"{lang}：視窗 {w}×{h} 沒被撐大（≤ 820×760；預設 760 寬）", w <= 820 and h <= 760, (w, h))
    print("  （大字：全域縮放 150%）")
    big = run(["de", "th", "en", "zh"], scale=150)
    for lang, r in big.items():
        check(f"大字 {lang}：沒有截字、不用左右捲", not r["clipped"] and not r["hscroll"], (r["clipped"][:2], [h[:3] for h in r["hscroll"]][:2]))


# ---------------------------------------------------------------- C 換行與語言切換
def section_c():
    print("[C] 自動換行：只換顯示，換語言時照原文重翻；泰文沒空白不切；群組標題太長只留括號前")
    try:
        from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QGroupBox, QVBoxLayout

        from app import i18n
        from app import i18n_qt as iq
    except Exception as exc:  # noqa: BLE001
        check("Qt 可以用", False, exc)
        return
    app = QApplication.instance() or QApplication(sys.argv)
    iq.install_qt_translator(app)
    zh = "講到一半就先翻譯已講完的子句（逗號、句號處），同一句的譯文一段段接上"
    gzh = "主視窗工具列顯示項目（勾選即列於上方工具列；開始／設定／視窗按鈕固定顯示）"
    dlg = QDialog()
    lay = QVBoxLayout(dlg)
    cb = QCheckBox(zh)
    grp = QGroupBox(gzh)
    lay.addWidget(cb)
    lay.addWidget(grp)
    dlg.setProperty(iq.WRAP_PROP, 260)
    try:
        for lang in ("de", "en", "th", "zh"):
            i18n.set_language(lang)
            dlg.show()
            pump(0.05)
            iq.retranslate_open_windows()
            want = i18n.t(zh)
            one = iq.unwrapped_text(cb)
            check(f"{lang}：勾選框照原文翻（換行前的字 = 這個語言的翻譯）", one == want, (one[:60], want[:60]))
            check(f"{lang}：太寬就換行，換行後拼回來一字不差", ("\n" in cb.text()) == (cb.fontMetrics().horizontalAdvance(want) > 260)
                  and cb.text().replace("\n", " ").replace("  ", " ") in (want, want.replace("\n", " ")) or
                  cb.text().replace("\n", "") == want.replace(" ", "").replace("\n", "") or cb.text().replace("\n", " ") == want, cb.text()[:80])
            iq.fit_group_title(grp, 200)
            gwant = i18n.t(gzh)
            check(f"{lang}：群組標題縮短後，滑鼠提示是完整的字", grp.title() == gwant or (gwant.startswith(grp.title().rstrip("…")) and grp.toolTip()),
                  (grp.title(), grp.toolTip()[:40]))
            dlg.hide()
            grp.setToolTip("")
        fm = cb.fontMetrics()
        th = "การตั้งค่าเสียงและการระบุตัวตนของผู้พูดทั้งหมด"
        check("泰文一長串沒有空白：不在字中間切", iq.wrap_lines(th, fm, 60) == th)
        latin = "Show committed parts while the sentence is still being spoken"
        out = iq.wrap_lines(latin, fm, 150)
        check("英文在空白處換行，字不變", "\n" in out and out.replace("\n", " ") == latin, out)
        cjk = iq.wrap_lines(zh, fm, 150)
        check("中文在字與字之間換行，字不變", "\n" in cjk and cjk.replace("\n", "") == zh, cjk)
    finally:
        i18n.set_language("zh")
        dlg.deleteLater()
        pump(0.05)


# ---------------------------------------------------------------- D 回譯檢查
def section_d():
    print("[D] 回譯檢查：工具在、標出的翻壞句子已修、修正有套進語言表")
    tool = ROOT / "tools" / "i18n_backcheck.py"
    check("有 tools/i18n_backcheck.py", tool.is_file())
    src = tool.read_text(encoding="utf-8") if tool.is_file() else ""
    check("只挑 ≥ 80 字、沒有標籤的一行長句", "MIN_EN = 80" in src and '"<" not in v' in src)
    check("重翻要高 10 分以上才換（不拿回譯挑措辭）", "GAIN = 10.0" in src)
    apply_src = (ROOT / "tools" / "i18n_apply_hand.py").read_text(encoding="utf-8")
    check("i18n_apply_hand 先套 backfix 再套人工", "BACKFIX" in apply_src and apply_src.index("back = load_hand(BACKFIX)") < apply_src.index("data[\"strings\"].update(pairs)"))
    hand = {}
    with (ROOT / "tools" / "i18n_hand.tsv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f, delimiter="\t"))
    head = rows[0]
    for r in rows[1:]:
        if r and r[0]:
            hand[r[0]] = dict(zip(head[1:], r[1:]))
    bf = ROOT / "tools" / "i18n_backfix.tsv"
    if bf.is_file():
        with bf.open(encoding="utf-8", newline="") as f:
            brows = list(csv.reader(f, delimiter="\t"))
        bhead = brows[0]
        for r in brows[1:]:
            for lang, v in zip(bhead[1:], r[1:]):
                if not v or hand.get(r[0], {}).get(lang):
                    continue
                t = json.loads((ROOT / "app" / f"i18n_{lang}.json").read_text(encoding="utf-8"))["strings"]
                check(f"{lang}：回譯重翻的「{r[0][:16]}」有套進表", t.get(r[0]) == v)
    th = json.loads((ROOT / "app" / "i18n_th.json").read_text(encoding="utf-8"))["strings"]
    k = "🎙 按住說話：要念給對方聽，請到 ⚙ 設定 →「音訊、辨識與語者」打開「念給對方聽」"
    check("泰文「按住說話」提示不再是半句（有說要去設定打開）", "การตั้งค่า" in th.get(k, "") and "อ่านให้อีกฝ่ายฟัง" in th.get(k, ""), th.get(k, ""))
    ja = json.loads((ROOT / "app" / "i18n_ja.json").read_text(encoding="utf-8"))["strings"]
    k2 = "按住說話（雙向對話：按住才收我的聲音，放開念英文給對方）"
    check("日文「按住說話」說清楚放開會念英文給對方", "離すと英語で相手に" in ja.get(k2, ""), ja.get(k2, ""))


def main() -> int:
    section_a()
    section_a2()
    section_b()
    section_c()
    section_d()
    print(f"failed {len(FAILS)}: {FAILS}" if FAILS else "", flush=True)
    print("ALL_V361_PASSED" if not FAILS else "SOME_V361_FAILED")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
