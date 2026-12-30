"""v3.40 測試：介面語言 12 種（① 简体中文 ② 日韓 ③ 越泰印尼 ④ 西德法葡，加上原本的繁中、English）。

切換方式（使用者同意的設計）：工具列的語言按鈕按下去是清單，每個語言用它自己的文字（不放國旗）；第一次安裝跟 Windows
的顯示語言，沒有對應的就用 English；之後使用者選的永遠優先（U1、U13）；設定精靈第一頁也是同一份清單；切換立即生效。

A 對照表：九種語言的表都有，每一句的 {0} 這類變數、開頭的圖示都還在；拉丁字母的語言、泰文、韓文沒有漏中文；人工校過的字都寫進去了
B 简体中文：繁體字轉簡體，兩岸用詞不同的換成大陸用語（視窗→窗口、設定→设置…），轉完沒有繁體字
C Windows 語言對應：台灣／香港／澳門 → 繁中，大陸／新加坡 → 简中，其他按語言，沒有對應 → English
D 工具列的語言按鈕：清單 12 種、用各自的文字（English 介面也看到「日本語」）、勾目前的；選了立即換、存進設定
E 設定精靈第一頁：同一份 12 種清單，選了立即換
F 第一次安裝才跟 Windows；已經有設定檔的人保留自己選的（U1）；沒設定時程式內預設仍是繁中
G 真視窗：12 種語言 × 一般／電影模式，工具列每顆按鈕、提示列的按鈕字都放得下（比繁中多出來的截斷就算失敗）
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ["TLT_NO_MENU_EXEC"] = "1"

FAILS: list = []
LATIN = ("en", "vi", "id", "es", "de", "fr", "pt")
_PH = re.compile(r"\{\d+\}")
_THAI = re.compile(r"[฀-๿]")
_HANGUL = re.compile(r"[가-힯]")


def check(name, cond, detail=""):
    if cond:
        print(f"[PASS] {name}")
    else:
        FAILS.append(name)
        print(f"[FAIL] {name} {detail}"[:900])


def _lead(s: str) -> str:
    """開頭的圖示／符號（emoji、⏳、▶…），不含字母、數字、中文。"""
    import unicodedata

    out = ""
    for ch in s:
        if not (unicodedata.category(ch).startswith("S") or ch == "️"):
            break
        out += ch
    return out


_T_CPU = "T:CPU int8（(.+)）"
_T_CLOUD = "T:雲端 STT API（([^，＋]+)）"
KNOWN_GAPS_372 = {  # 3.72.0 時各語言表裡沒有的（顯示英文）；只能變少，不能變多
    "ja": {"泰文 (ไทย)", "CPU int8", "雲端 STT API", "顯卡", " 句", "例句", _T_CPU, _T_CLOUD},
    "ko": {"泰文 (ไทย)", "CPU int8", "雲端 STT API", "顯卡", "T:以後辨識成「(.+?)」都改成「(.+?)」", _T_CPU, _T_CLOUD},
    "vi": {"義文"},
    "th": {"Google 翻譯 (GTX)", "原文詞彙", "曜石演播廳 (Obsidian Studio)", "CPU int8", "雲端 STT API", "顯卡", "詞", _T_CPU, _T_CLOUD},
}


def section_tables():
    print("A 對照表")
    from app import i18n

    en = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))
    check("12 種介面語言", len(i18n.LANGS) == 12 and i18n.LANGS[:2] == ("zh", "en"), i18n.LANGS)
    with (ROOT / "tools" / "i18n_hand.tsv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f, delimiter="\t"))
    head = rows[0][1:]
    for lang in i18n.TABLE_LANGS:
        if lang == "en":
            continue
        path = ROOT / "app" / f"i18n_{lang}.json"
        check(f"{lang}：對照表存在", path.exists())
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        st = data["strings"]
        cover = sum(1 for k in en["strings"] if k in st) / max(1, len(en["strings"]))
        check(f"{lang}：英文表的句子 ≥ 98 % 有這個語言的翻譯（其餘顯示英文）", cover >= 0.98, f"{cover:.3f}")
        bad_ph, bad_lead, bad_script = [], [], []
        for k, v in st.items():
            if sorted(_PH.findall(k)) != sorted(_PH.findall(v)):
                bad_ph.append((k, v))
            if _lead(k) and not v.startswith(_lead(k)):
                bad_lead.append((k, v))
            if i18n.has_cjk(en["strings"].get(k, "x")):
                continue  # 英文也保留中文的（語言名稱、範例）不算
            if lang in LATIN and i18n.has_cjk(v):
                bad_script.append((k, v))
            if lang == "th" and i18n.has_cjk(v):
                bad_script.append((k, v))
            if lang == "ko" and i18n.has_cjk(v) and not _HANGUL.search(v):
                bad_script.append((k, v))
        for pat, fmt in data["templates"]:
            n_groups = re.compile(pat).groups
            used = {int(x) for x in re.findall(r"\{(\d+)\}", fmt)}
            if used and max(used) >= n_groups:
                bad_ph.append((pat, fmt))
        check(f"{lang}：每句的 {{0}} 變數都還在、樣板沒有多出變數", not bad_ph, bad_ph[:4])
        check(f"{lang}：開頭的圖示都還在", not bad_lead, bad_lead[:4])
        check(f"{lang}：沒有漏掉中文（拉丁字母語言整句沒中文、韓文不是只有漢字）", not bad_script, bad_script[:4])
        # v3.73（3.72 檢查報告：3.72 新加的 3 句只有英文）：新版本新增的字，12 種語言一定要齊。
        # 3.72 以前就缺的（KNOWN_GAPS_372，顯示英文）凍結在這裡，清單外再缺一句就失敗。
        gaps = {k for k in en["strings"] if k not in st}
        have_t = {p for p, _ in data["templates"]}
        gaps |= {"T:" + p for p, _ in en.get("templates", []) if p not in have_t}
        new_gaps = sorted(gaps - KNOWN_GAPS_372.get(lang, set()))
        check(f"{lang}：新加的介面字都有這個語言（3.72 以前缺的 {len(KNOWN_GAPS_372.get(lang, ()))} 句之外一句都不缺）",
              not new_gaps, new_gaps[:5])
        col = head.index(lang) + 1
        miss = [r[0] for r in rows[1:] if r and len(r) > col and r[col] and st.get(r[0]) != r[col]]
        check(f"{lang}：人工校過的 {len(rows) - 1} 個字都寫進對照表", not miss, miss[:5])
    # 每種語言：常見的工具列字真的換掉了，不是中文
    for lang in i18n.TABLE_LANGS:
        i18n.set_language(lang)
        got = [i18n.t(s) for s in ("▶ 開始翻譯", "不用了", "🎬 電影模式", "智慧自動", "📖 原文：開")]
        check(f"{lang}：工具列常用字是這個語言", all(g and not (i18n.has_cjk(g) and lang in LATIN) for g in got)
              and got[0] != "▶ 開始翻譯", got)
    i18n.set_language("zh")


def section_cn():
    print("B 简体中文")
    from app import i18n

    i18n.set_language("zh-CN")
    cases = {"視窗設定": "窗口设置", "預設值": "默认值", "網路連線": "网络连线", "下載離線包": "下载离线包",
             "顯示卡記憶體": "显卡内存", "快速鍵": "快捷键", "工具列": "工具栏", "資料夾": "文件夹", "使用者": "用户"}
    bad = {k: i18n.t(k) for k, v in cases.items() if i18n.t(k) != v}
    check("兩岸用詞換成大陸用語、逐字轉簡體", not bad, bad)
    from app.zh_script import to_traditional

    sample = [i18n.t(s) for s in ("▶ 開始翻譯", "同時顯示原文與譯文對照", "📦 離線包", "介面語言（點一下選擇）")]
    still_trad = [s for s in sample if s != i18n.to_cn(to_traditional(s))]
    check("轉完沒有繁體字", not still_trad and sample[0] == "▶ 开始翻译", sample)
    check("动态句子也转（不靠对照表）", i18n.t("已複製 3 句（含時間）") == "已复制 3 句（含时间）", i18n.t("已複製 3 句（含時間）"))
    check("简体介面的语言徽章也是简体", i18n.short_label("繁中") == "繁中" and i18n.short_label("簡中") == "简中",
          (i18n.short_label("繁中"), i18n.short_label("簡中")))
    i18n.set_language("zh")


def section_windows():
    print("C Windows 語言對應")
    from app import i18n

    m = {0x0404: "zh", 0x0C04: "zh", 0x1404: "zh", 0x7C04: "zh", 0x0804: "zh-CN", 0x1004: "zh-CN", 0x0409: "en",
         0x0809: "en", 0x0411: "ja", 0x0412: "ko", 0x042A: "vi", 0x041E: "th", 0x0421: "id", 0x0C0A: "es",
         0x080A: "es", 0x0407: "de", 0x0807: "de", 0x040C: "fr", 0x0C0C: "fr", 0x0416: "pt", 0x0816: "pt",
         0x0419: "en", 0x0410: "en", 0x041F: "en", 0x0401: "en"}
    bad = {hex(k): (i18n.lang_for_langid(k), v) for k, v in m.items() if i18n.lang_for_langid(k) != v}
    check("台灣／香港／澳門 → 繁中；大陸／新加坡 → 简中；其他按語言；俄、義、土、阿 → English", not bad, bad)
    check("這台電腦的 Windows 語言能讀到、是 12 種之一", i18n.windows_ui_language() in i18n.LANGS, i18n.windows_ui_language())


def section_first_install():
    print("F 第一次安裝才跟 Windows，之後使用者選的優先")
    from app import config as cfg_mod

    check("程式內預設仍是繁中（沒有設定檔時才另外決定）", cfg_mod.AppConfig().ui_language == "zh")
    src = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    i = src.index("fresh_install = not CONFIG_PATH.exists()")
    j = src.index("cfg = AppConfig.load()", i)
    k = src.index("windows_ui_language()", j)
    check("entry：讀設定之前先看設定檔在不在，只有全新安裝才用 Windows 語言", i < j < k
          and "if fresh_install:" in src[j:k])


def section_ui(app):
    print("D 工具列的語言按鈕（清單）／ E 設定精靈 ／ G 真視窗放得下")
    from PySide6.QtQuick import QQuickItem

    from app import config as cfg_mod
    from app import hotkeys as hk
    from app import i18n
    from app.first_run_wizard import FirstRunWizard
    from app.i18n_qt import translate_widget_tree
    from app.term_suggest import Suggestion
    from app.ui_overlay import create_overlay_engine

    def pump(n=20):
        for _ in range(n):
            app.processEvents()

    def inherits(item, cls):
        mo = item.metaObject()
        while mo:
            if mo.className() == cls:
                return True
            mo = mo.superClass()
        return False

    def walk(item):
        yield item
        for ch in item.childItems():
            yield from walk(ch)

    def overflow(win):
        """看得到的按鈕：文字比按鈕裡能放的寬（沒有省略號，字會跑出按鈕）。回傳 {物件 id: 文字}。"""
        out = {}
        for it in walk(win.contentItem()):
            if not it.isVisible() or not inherits(it, "QQuickAbstractButton"):
                continue
            ci = it.property("contentItem")
            if ci is None or not inherits(ci, "QQuickText") or not ci.isVisible():
                continue
            txt = ci.property("text") or ""
            if not txt.strip():
                continue
            # 字可以吃進按鈕的內距，但不能超出按鈕（左右各留 2 px）
            if ci.property("truncated") or ci.property("implicitWidth") > it.width() - 4:
                out[id(it)] = (txt, round(ci.property("implicitWidth")), round(it.width()))
        return out

    saved = cfg_mod.AppConfig.save
    cfg_mod.AppConfig.save = lambda self: None  # 不寫到開發機的設定檔
    try:
        # D：清單
        cfg = cfg_mod.AppConfig()
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        try:
            i18n.set_language("en")
            bridge.uiLangChanged.emit()
            bridge.showUiLanguageMenu()
            menu = bridge._ui_lang_menu
            translate_widget_tree(menu)  # 選單顯示時的自動翻譯不能把語言名稱翻掉
            acts = menu.actions()
            names = [a.text() for a in acts]
            check("清單 12 種、每種用自己的文字（English 介面也看到「日本語」「简体中文」）",
                  names == [n for _c, n, _s in i18n.UI_LANGUAGES] and "日本語" in names and "简体中文" in names, names)
            check("清單勾的是目前的語言", [a.isChecked() for a in acts].count(True) == 1 and acts[1].isChecked())
            acts[3].trigger()  # 日本語
            pump()
            check("選了立即換：介面語言、設定、按鈕上的短字", i18n.language() == "ja" and bridge._cfg.ui_language == "ja"
                  and bridge.uiLangShort == "日" and bridge.uiLangName == "日本語",
                  (i18n.language(), bridge._cfg.ui_language, bridge.uiLangShort))
            btn = next((it for it in walk(win.contentItem()) if inherits(it, "QQuickAbstractButton")
                        and (it.property("labelText") == "日") and it.property("tbKey") == "ui_lang"), None)
            check("工具列的語言按鈕顯示「日」", btn is not None)
            bridge.setUiLanguage("xx")
            check("不認得的語言代碼 → 繁中", i18n.language() == "zh")
        finally:
            bridge.cleanup()
            engine.deleteLater()
            pump()
            del win, engine, bridge

        # E：精靈
        i18n.set_language("zh")
        got = []
        dlg = FirstRunWizard(cfg_mod.AppConfig(), first_run=True, on_ui_language=lambda c: (got.append(c), i18n.set_language(c)))
        items = [dlg.cmb_ui_lang.itemText(i) for i in range(dlg.cmb_ui_lang.count())]
        check("精靈第一頁的清單也是 12 種、各用自己的文字", items == [n for _c, n, _s in i18n.UI_LANGUAGES], items)
        dlg.cmb_ui_lang.setCurrentIndex(dlg.cmb_ui_lang.findData("ko"))
        dlg.show()
        pump()
        translate_widget_tree(dlg)
        items2 = [dlg.cmb_ui_lang.itemText(i) for i in range(dlg.cmb_ui_lang.count())]
        check("精靈選韓文：立即換、清單的語言名稱不被翻掉", got == ["ko"] and i18n.language() == "ko" and items2 == items, (got, items2[:3]))
        dlg.close()
        dlg.deleteLater()
        pump()
        i18n.set_language("zh")

        # G：真視窗
        extra: dict = {}
        counted = 0
        for cinema in (False, True):
            cfg = cfg_mod.AppConfig(subtitle_mode=cinema)
            cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
            for f in cfg_mod.AppConfig.__dataclass_fields__:
                if f.startswith(("tb_show_", "sub_tb_show_")):
                    setattr(cfg, f, True)
            engine, bridge = create_overlay_engine(app, cfg)
            win = engine.rootObjects()[0]
            win.show()
            mode = "電影" if cinema else "一般"
            try:
                bridge._pointer_inside = True
                bridge.pointerInsideChanged.emit()
                bridge._lang_hint = "zh"
                bridge._igpu_hint = "offer"
                bridge._missed_chip = 3
                bridge._suggester.current = Suggestion("term", ["ETA"], "the ETA is Friday", "")
                base = None
                for lang in i18n.LANGS:
                    i18n.set_language(lang)
                    bridge.uiLangChanged.emit()
                    bridge.prefsChanged.emit()
                    bridge.state_changed.emit()
                    pump(30)
                    win.contentItem().polish()
                    pump(10)
                    bad = overflow(win)
                    counted += 1
                    if base is None:
                        base = set(bad)
                    more = {k: v for k, v in bad.items() if k not in base}
                    if more:
                        extra[f"{mode}／{lang}"] = list(more.values())[:6]
                hint_ok = all(win.findChild(QQuickItem, n) is not None for n in ("termSuggestAccept", "langHintDismiss"))
                check(f"{mode}模式：提示列按鈕都在", hint_ok)
            finally:
                bridge.cleanup()
                win.hide()
                engine.deleteLater()
                pump()
                del win, engine, bridge
        i18n.set_language("zh")
        check(f"真視窗 12 種語言 × 兩種模式：工具列和提示列按鈕的字都放得下（{counted} 種組合）",
              not extra and counted == 24, json.dumps(extra, ensure_ascii=False)[:800])
    finally:
        cfg_mod.AppConfig.save = saved


def main() -> int:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv[:1])
    section_tables()
    section_cn()
    section_windows()
    section_first_install()
    section_ui(app)
    print("ALL_V340_PASSED" if not FAILS else f"V340_FAILED {len(FAILS)}: {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
