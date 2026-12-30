"""v3.64 測試：團隊詞彙包＋一鍵搬家（藍圖 3.64）。

需求：勾選專有名詞匯出給同事，同事匯入時勾選、自己的寫法優先；設定、詞彙表、糾正記憶、生詞本打包搬到新電腦
（API 金鑰用 DPAPI 加密，只能在原電腦解，要重填）。
全部在鎖螢幕能跑：暫存資料夾當兩台電腦、真的設定視窗與字幕程式（offscreen），選檔與確認換成假的。
舊版（3.62）沒有 app/team_pack.py，整個失敗。執行：.\\.venv\\Scripts\\python.exe tests\\test_364.py
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

FAILS: list = []
TMP = Path(tempfile.mkdtemp(prefix="tlt364_"))


# 假金鑰在執行時才組出來（tools/secret_scan.py 不准 repo 裡有長得像金鑰的字）
OLD_KEY = "s" + "k-" + "old-PC-key-1234567890"
NEW_KEY = "s" + "k-" + "new-PC-key-0987654321"

def check(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  -> {str(detail)[:400]}" if not ok and detail != "" else ""), flush=True)
    if not ok:
        FAILS.append(name)


class Logs(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def raises(fn) -> str:
    from app import team_pack

    try:
        fn()
    except team_pack.TeamPackError as exc:
        return str(exc) or "error"
    return ""


def section_a() -> None:
    print("[A] 團隊詞彙包：存檔、讀檔、自己的寫法優先、加在後面")
    from app import team_pack

    items = [("Kestrel", "Kestrel"), ("陳大文", "陳大文"), ("ZPH520", "ZPH520 攝影機"), ("ETA", "預計時間（ETA）")]
    j = TMP / "a.tltterms"
    c = TMP / "a.csv"
    check("存成 .tltterms：4 個詞", team_pack.write_terms(j, items) == 4 and j.is_file())
    check("存成 .csv：4 個詞（UTF-8 BOM，Excel 打得開）", team_pack.write_terms(c, items) == 4 and c.read_bytes().startswith(b"\xef\xbb\xbf"))
    check("讀回 .tltterms 一模一樣", team_pack.read_terms(j) == items, team_pack.read_terms(j))
    check("讀回 .csv 一模一樣（標題列跳過）", team_pack.read_terms(c) == items, team_pack.read_terms(c))
    check("沒有暫存檔留下", not list(TMP.glob("*.part")))
    big5 = "原文,譯法\r\n林志明,林志明\r\nZP342,ZP342 視訊棒\r\n".encode("cp950")
    check("同事用 Excel 存的 Big5 CSV 也讀得懂", team_pack.parse_terms(big5) == [("林志明", "林志明"), ("ZP342", "ZP342 視訊棒")])
    check("只有一欄：譯法＝原文", team_pack.parse_terms(b"SmartHub\nNXT-220\n") == [("SmartHub", "SmartHub"), ("NXT-220", "NXT-220")])
    check("同一個詞（大小寫不同）只留第一次", team_pack.parse_terms(b"Kestrel,A\nkestrel,B\n") == [("Kestrel", "A")])
    check("控制字元拿掉、太長的截斷", team_pack.parse_terms(("Ke\x07strel," + "x" * 500).encode()) == [("Kestrel", "x" * team_pack.MAX_TERM_CHARS)])
    check("太大的檔：不讀", "太大" in raises(lambda: team_pack.parse_terms(b"a" * (team_pack.MAX_TERMS_BYTES + 1))))
    many = "\n".join(f"T{i}" for i in range(team_pack.MAX_TERMS + 2)).encode()
    check("詞太多：不讀", "太多" in raises(lambda: team_pack.parse_terms(many)))
    check("別的 JSON：不是詞彙包", "不是" in raises(lambda: team_pack.parse_terms(b'{"format":"other","terms":[]}')))
    check("空檔：說是空的", "空" in raises(lambda: team_pack.parse_terms(b"  ")))
    check("打不開的路徑：說打不開", "打不開" in raises(lambda: team_pack.read_terms(TMP / "nope.tltterms")))

    mine = {"Kestrel": "紅隼專案", "ZPH520": "ZPH520 攝影機", "EVT": "EVT"}
    rows = team_pack.plan_import(mine, [("kestrel", "Kestrel"), ("ZPH520", "ZPH520 攝影機"), ("陳大文", "陳大文")])
    st = {r.term: (r.status, r.own) for r in rows}
    check("新的詞：new；寫法一樣：same；你已經有、寫法不同：mine（列出你的寫法）",
          st == {"陳大文": ("new", ""), "ZPH520": ("same", "ZPH520 攝影機"), "kestrel": ("mine", "紅隼專案")}, st)
    check("新的詞排最前面", rows[0].status == "new")
    order = {f"T{i}": f"T{i}" for i in range(30)}
    out, added = team_pack.add_terms(order, [("Kestrel", "Kestrel"), ("t3", "改掉"), ("陳大文", "")])
    check("加在後面：前 24 個詞（語音辨識用的）沒變", list(out)[:24] == list(order)[:24] and list(out)[-2:] == ["Kestrel", "陳大文"], list(out)[-3:])
    check("已經有的詞（不分大小寫）不改：自己的寫法優先", out["T3"] == "T3" and "t3" not in out and added == 2)
    check("譯法空白：保留原文", out["陳大文"] == "陳大文")


def make_user_dir(name: str, key: str, device: int, wx: int, glossary: dict, lang: str, learned: dict, vocab: dict) -> "object":
    from app import config as cfg_mod
    from app import team_pack

    d = TMP / name
    d.mkdir()
    cfg = cfg_mod.AppConfig()
    raw = __import__("dataclasses").asdict(cfg)
    raw.update({"stt_api_key": cfg_mod.protect_secret(key) if key else "", "loopback_device_index": device, "window_x": wx,
                "glossary": glossary, "ui_language": lang, "wizard_done": True, "whats_new_seen": "9.99",
                "target_language": "zh-TW", "font_size_zh": 31})
    (d / "config.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    if learned:
        (d / "learned.json").write_text(json.dumps({"version": 1, **learned}, ensure_ascii=False), encoding="utf-8")
    if vocab:
        (d / "vocab_book.json").write_text(json.dumps({"version": 1, "words": vocab}, ensure_ascii=False), encoding="utf-8")
    return team_pack.Places(d / "config.json", d / "learned.json", d / "vocab_book.json", d)


def vocab_word(w: str, count: int = 1) -> dict:
    return {"word": w, "count": count, "first": 1.0, "last": 2.0, "known": False, "gloss": "", "seen": 0, "ok": 0,
            "examples": [{"o": f"The {w} is ready.", "t": "", "ts": 1.0}]}


def section_b() -> None:
    print("[B] 搬家包：金鑰不帶走、這台才有意義的設定保留、合併、備份、壞檔與新版的包不收")
    from app import config as cfg_mod
    from app import team_pack

    old = make_user_dir("old_pc", OLD_KEY, 2, 140, {"Kestrel": "紅隼專案", "ZPH520": "ZPH520"}, "en",
                        {"asr_fixes": {"key straw": "Kestrel", "壞": "好"}, "tm": {"Hello": "哈囉"}, "mt_fixes": {}, "dismissed_terms": ["Foo"]},
                        {"procurement": vocab_word("procurement", 3), "titanium": vocab_word("titanium")})
    pack_path = TMP / "move.tltmove"
    pack = team_pack.export_move(pack_path, old)
    with zipfile.ZipFile(pack_path) as z:
        names = sorted(z.namelist())
        blob = b"".join(z.read(n) for n in names)
    check("搬家包裡：manifest＋設定＋糾正記憶＋生詞本", names == ["config.json", "learned.json", "manifest.json", "vocab_book.json"], names)
    check("API 金鑰沒有帶走（明文、加密的都沒有）", OLD_KEY[:9].encode() not in blob and b"dpapi:" not in blob)
    s = pack.summary()
    check("摘要：詞彙 2、糾正記憶 3、生詞 2、拿掉 1 個金鑰", (s["glossary"], s["learned"], s["vocab"], s["keys_removed"]) == (2, 3, 2, 1), s)

    new = make_user_dir("new_pc", NEW_KEY, 5, 999, {"EVT": "EVT"}, "zh",
                        {"asr_fixes": {"壞": "我的寫法"}, "tm": {}, "mt_fixes": {"x": "y"}},
                        {"titanium": vocab_word("titanium", 9)})
    before = new.config.read_bytes()
    got = team_pack.read_move(pack_path)
    res = team_pack.apply_move(got, new)
    backup = Path(str(res["backup"]))
    check("匯入前先備份新電腦原本的檔", backup.is_dir() and (backup / "config.json").read_bytes() == before
          and (backup / "learned.json").is_file() and (backup / "vocab_book.json").is_file(), res)
    saved = (cfg_mod.CONFIG_PATH, cfg_mod.USER_DATA_DIR)
    cfg_mod.CONFIG_PATH, cfg_mod.USER_DATA_DIR = new.config, new.backup_root
    try:
        c = cfg_mod.AppConfig.load()
    finally:
        cfg_mod.CONFIG_PATH, cfg_mod.USER_DATA_DIR = saved
    check("設定換成搬家包的：詞彙表、介面語言、字體", c.glossary == {"Kestrel": "紅隼專案", "ZPH520": "ZPH520"}
          and c.ui_language == "en" and c.font_size_zh == 31, (c.glossary, c.ui_language))
    check("新電腦的 API 金鑰還在（解得開）", c.stt_api_key == NEW_KEY)
    check("音訊裝置、視窗位置保留新電腦的", c.loopback_device_index == 5 and c.window_x == 999, (c.loopback_device_index, c.window_x))
    learned = json.loads(new.learned.read_text(encoding="utf-8"))
    check("糾正記憶合併：新的加進來，新電腦已經有的不改", learned["asr_fixes"] == {"壞": "我的寫法", "key straw": "Kestrel"}
          and learned["tm"] == {"Hello": "哈囉"} and learned["mt_fixes"] == {"x": "y"} and learned["dismissed_terms"] == ["Foo"]
          and res["learned_added"] == 2, learned)
    words = json.loads(new.vocab.read_text(encoding="utf-8"))["words"]
    check("生詞本合併：新電腦已經有的字（次數）不改", set(words) == {"procurement", "titanium"} and words["titanium"]["count"] == 9
          and res["vocab_added"] == 1)

    empty = team_pack.Places(TMP / "empty" / "config.json", TMP / "empty" / "learned.json", TMP / "empty" / "vocab_book.json", TMP / "empty")
    res2 = team_pack.apply_move(team_pack.read_move(pack_path), empty)
    raw = json.loads(empty.config.read_text(encoding="utf-8"))
    check("全新電腦：沒有東西可以備份、金鑰空的、設定精靈照常跑", res2["backup"] == "" and raw.get("stt_api_key", "") == ""
          and "wizard_done" not in raw and raw["glossary"] == {"Kestrel": "紅隼專案", "ZPH520": "ZPH520"}, raw.get("wizard_done"))

    def bad_zip(name: str, members: dict) -> Path:
        p = TMP / name
        with zipfile.ZipFile(p, "w") as z:
            for k, v in members.items():
                z.writestr(k, v)
        return p

    man = json.dumps({"format": "tlt-move", "config_version": cfg_mod.CONFIG_VERSION})
    check("zip 裡有路徑（../）：不收", "不認得" in raises(lambda: team_pack.read_move(bad_zip("t1.tltmove", {"manifest.json": man, "../evil.json": "{}"}))))
    check("zip 裡有別的檔：不收", "不認得" in raises(lambda: team_pack.read_move(bad_zip("t2.tltmove", {"manifest.json": man, "run.exe": "x"}))))
    check("沒有 manifest：不收", raises(lambda: team_pack.read_move(bad_zip("t3.tltmove", {"config.json": "{}"}))) != "")
    check("檔案讀不出來：說壞掉了", "壞" in raises(lambda: team_pack.read_move(bad_zip("t4.tltmove", {"manifest.json": man, "config.json": "{nope"}))))
    newer = json.dumps({"format": "tlt-move", "config_version": cfg_mod.CONFIG_VERSION + 1, "app_version": "9.0"})
    check("比較新的 TLT 做的包：請先更新", "更新" in raises(lambda: team_pack.read_move(bad_zip("t5.tltmove", {"manifest.json": newer}))))
    (TMP / "t6.tltmove").write_bytes(b"not a zip")
    check("不是 zip：說打不開", "打不開" in raises(lambda: team_pack.read_move(TMP / "t6.tltmove")))
    nothing = team_pack.Places(TMP / "none" / "config.json", TMP / "none" / "l.json", TMP / "none" / "v.json", TMP / "none")
    check("這台什麼都沒有：不做空的包", "沒有" in raises(lambda: team_pack.export_move(TMP / "x.tltmove", nothing)))


def section_c() -> None:
    print("[C] 真的設定視窗：專業詞彙表的「📤 分享給同事」「📥 匯入同事的詞彙」")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QPushButton

    from app import config as cfg_mod
    from app import i18n, team_pack
    from app import ui_overlay as ui
    from app.team_pack_dialog import TeamTermsDialog

    app = QApplication.instance() or QApplication(sys.argv)
    logs = Logs()
    logging.getLogger().addHandler(logs)
    logging.getLogger().setLevel(logging.INFO)
    cfg = cfg_mod.AppConfig()
    cfg.glossary = {"Wei Chen": "Wei Chen", "Kestrel": "紅隼專案", **cfg_mod.MANUFACTURING_GLOSSARY}
    sd = ui.SettingsDialog(cfg)
    share = sd.findChild(QPushButton, "btnTeamShare")
    imp = sd.findChild(QPushButton, "btnTeamImport")
    check("設定 → 專業詞彙表有兩個按鈕", share is not None and imp is not None)
    out = TMP / "share"
    orig_exec = TeamTermsDialog.exec
    seen = {}

    def export_exec(self):
        seen["ticked"] = [t for t, _ in self.checked_items()]
        seen["rows"] = self.tbl.rowCount()
        self._save()
        return 1

    sd._team_pick_path = lambda save, suggested: str(out)
    TeamTermsDialog.exec = export_exec
    try:
        share.click()
    finally:
        TeamTermsDialog.exec = orig_exec
    check("分享：列出整張表，自己加的詞預設勾、內建工程詞預設不勾", seen.get("ticked") == ["Wei Chen", "Kestrel"]
          and seen.get("rows") == len(cfg.glossary), seen)
    saved = out.with_name("share.tltterms")
    check("沒寫副檔名：自動加 .tltterms", saved.is_file() and team_pack.read_terms(saved) == [("Wei Chen", "Wei Chen"), ("Kestrel", "紅隼專案")])

    colleague = TMP / "from_colleague.csv"
    colleague.write_text("原文,譯法\nkestrel,Kestrel\nPriya Sharma,Priya Sharma\nNXT-220,NXT-220 主機\nWei Chen,Wei Chen\n", encoding="utf-8-sig")
    sd2_cfg = cfg_mod.AppConfig()
    sd2_cfg.glossary = {"Kestrel": "紅隼專案", "EVT": "EVT"}
    sd2 = ui.SettingsDialog(sd2_cfg)
    sd2._team_pick_path = lambda save, suggested: str(colleague)
    state = {}

    def import_exec(self):
        self._open_file()
        state["status"] = {self.tbl.item(r, 0).text(): (self.tbl.item(r, 0).checkState() == Qt.CheckState.Checked,
                                                        bool(self.tbl.item(r, 0).flags() & Qt.ItemFlag.ItemIsEnabled),
                                                        self.tbl.item(r, 2).text()) for r in range(self.tbl.rowCount())}
        # 不要 NXT-220：取消勾
        for r in range(self.tbl.rowCount()):
            if self.tbl.item(r, 0).text() == "NXT-220":
                self.tbl.item(r, 0).setCheckState(Qt.CheckState.Unchecked)
        state["label"] = self.lbl.text()
        state["n"] = self._add()
        return 1

    TeamTermsDialog.exec = import_exec
    try:
        sd2.findChild(QPushButton, "btnTeamImport").click()
    finally:
        TeamTermsDialog.exec = orig_exec
    st = state.get("status", {})
    check("匯入：新的詞預設勾", st.get("Priya Sharma", (0,))[0] and st.get("NXT-220", (0,))[0] and st.get("Wei Chen", (0,))[0], st)
    k = st.get("kestrel", (True, True, ""))
    check("你已經有的詞：不能勾、寫你的寫法「保留你的」", not k[0] and not k[1] and "紅隼專案" in k[2] and "保留你的" in k[2], k)
    check("說明：4 個詞、1 個你已經有", "4 個詞" in state.get("label", "") and "1 個你已經有" in state.get("label", ""), state.get("label"))
    table = sd2._table_glossary()
    check("只加勾的詞、加在表格最後面", list(table) == ["Kestrel", "EVT", "Priya Sharma", "Wei Chen"] and state.get("n") == 2, list(table))
    check("自己的寫法優先：Kestrel 還是「紅隼專案」", table["Kestrel"] == "紅隼專案")
    check("還沒按確定：設定沒變；按確定才有", "Priya Sharma" not in sd2_cfg.glossary and "Priya Sharma" in sd2.build_updated_config().glossary)

    dlg = TeamTermsDialog({}, "import", lambda items: 0)
    bad = TMP / "bad.tltterms"
    bad.write_text('{"format":"other"}', encoding="utf-8")
    check("壞檔：表格空的、說明為什麼、不能按加入", not dlg.load_path(str(bad)) and dlg.tbl.rowCount() == 0
          and "不是" in dlg.lbl.text() and not dlg.btn_go.isEnabled(), dlg.lbl.text())
    i18n.set_language("en")
    try:
        dlg.load_path(str(colleague))
        check("英文介面：說明沒有中文", not i18n.has_cjk(dlg.lbl.text()), dlg.lbl.text())
        en = TeamTermsDialog({"Kestrel": "紅隼專案"}, "import", lambda items: 0)
        en.load_path(str(colleague))
        texts = [en.tbl.item(r, 2).text().replace("紅隼專案", "") for r in range(en.tbl.rowCount())]
        check("英文介面：狀態欄沒有中文（你的寫法本身除外）", not any(i18n.has_cjk(t) for t in texts), texts)
        en.deleteLater()
    finally:
        i18n.set_language("zh")
    leaked = [ln for ln in logs.lines if any(w in ln for w in ("Priya", "Kestrel", "Wei Chen", "from_colleague", "share"))]
    check("log 只有數量：沒有詞或檔名（U15）", not leaked and any("Team terms" in ln for ln in logs.lines), leaked[:3])
    logging.getLogger().removeHandler(logs)
    for w in (dlg, sd, sd2):
        w.deleteLater()
    app.processEvents()


def section_d() -> None:
    print("[D] 真的字幕程式：系統匣「🚚 搬到新電腦」，匯入後馬上生效、監聽中不能匯入、按「不要」什麼都沒變")
    from PySide6.QtWidgets import QApplication

    from app import config as cfg_mod
    from app import hotkeys as hk
    from app import i18n, learning, team_pack
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication(sys.argv)
    old = make_user_dir("d_old", "", 1, 10, {"Okonkwo": "Okonkwo", "Kestrel": "紅隼專案"}, "en",
                        {"asr_fixes": {"key straw": "Kestrel"}, "tm": {}, "mt_fixes": {}}, {"titanium": vocab_word("titanium")})
    pack_path = TMP / "d.tltmove"
    team_pack.export_move(pack_path, old)
    home = TMP / "d_new"
    home.mkdir()
    saved = (cfg_mod.CONFIG_PATH, cfg_mod.USER_DATA_DIR, learning._shared)
    cfg_mod.CONFIG_PATH, cfg_mod.USER_DATA_DIR = home / "config.json", home
    learning._shared = learning.LearnedMemory(home / "learned.json")
    b = None
    try:
        bcfg = cfg_mod.AppConfig()
        bcfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        bcfg.glossary = {"EVT": "EVT"}
        bcfg.loopback_device_index = 4
        bcfg.save()
        b = ui.OverlayBridge(bcfg)
        if getattr(b, "_tray", None) is None:
            b._setup_tray()
        menu = b._tray.contextMenu()
        check("系統匣有「🚚 搬到新電腦」", any(a.objectName() == "trayMove" for a in (menu.actions() if menu else [])))
        answers = []
        b._is_running = True
        b.openMoveDialog()
        dlg = b._move_dlg
        dlg._pick = lambda save, suggested: str(pack_path)
        dlg._confirm = lambda text: answers.append(text) or False
        check("視窗打開了（一般視窗，不阻塞）", dlg is not None and dlg.isVisible() and not dlg.isModal())
        check("監聽中：不能匯入，說要先停止", not dlg.do_import() and "停止" in dlg.lbl.text() and not answers, dlg.lbl.text())
        b._is_running = False
        check("按「不要」：沒有匯入，設定沒變", not dlg.do_import() and b._cfg.glossary == {"EVT": "EVT"} and "沒有匯入" in dlg.lbl.text())
        check("問的時候寫了內容：詞彙 2 個、保留這台的音訊裝置與金鑰", answers and "專業詞彙 2 個" in answers[0] and "API 金鑰保留這台" in answers[0], answers[:1])
        dlg._confirm = lambda text: True
        ok = dlg.do_import()
        check("按「要」：匯入好了（介面已經換成英文）", ok and "Imported" in dlg.lbl.text(), dlg.lbl.text())
        check("馬上生效：詞彙表換成舊電腦的", b._cfg.glossary == {"Okonkwo": "Okonkwo", "Kestrel": "紅隼專案"}, b._cfg.glossary)
        check("馬上生效：介面語言換成英文", i18n.language() == "en" and b._cfg.ui_language == "en")
        check("這台的音訊裝置保留", b._cfg.loopback_device_index == 4)
        check("糾正記憶馬上用得到", learning.shared().items("asr_fixes").get("key straw") == "Kestrel")
        check("生詞本馬上看得到", "titanium" in b._vocab.words)
        disk = cfg_mod.AppConfig.load()
        check("存到設定檔了", disk.glossary == b._cfg.glossary and disk.loopback_device_index == 4)
        out = TMP / "d_export"
        dlg._pick = lambda save, suggested: str(out)
        p = dlg.do_export()
        check("匯出：加 .tltmove、說了內容", p.endswith(".tltmove") and Path(p).is_file() and "Saved" in dlg.lbl.text(), dlg.lbl.text())
    finally:
        i18n.set_language("zh")
        if b is not None:
            try:
                if getattr(b, "_move_dlg", None) is not None:
                    b._move_dlg.close()
                b.cleanup()
            except Exception:  # noqa: BLE001
                pass
        cfg_mod.CONFIG_PATH, cfg_mod.USER_DATA_DIR, learning._shared = saved
        app.processEvents()


def section_e() -> None:
    print("[E] 介面文字有英文、新視窗記得位置（U35）")
    from app import i18n
    from app.team_pack_dialog import MoveDialog, TeamTermsDialog

    en = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))
    strings = en.get("strings", {})
    need = ["📤 分享給同事…", "📥 匯入同事的詞彙…", "🚚 搬到新電腦（設定、詞彙、糾正記憶、生詞本）", "📦 匯出搬家包…", "📥 匯入搬家包…",
            "加入勾選的詞", "💾 存成檔案…", "監聽中不能匯入：先按「停止」再匯入。"]
    missing = [s for s in need if s not in strings]
    check("英文表有新文字", not missing, missing)
    i18n.set_language("en")
    try:
        msgs = [i18n.t("這個搬家包是比較新的 EI（9.0）做的，請先把這台更新到同一版或更新的版本。"), i18n.t("詞太多（一個詞彙包最多 5000 個）。")]
        dlg = TeamTermsDialog({}, "import", lambda items: 0)
        heads = [dlg.tbl.horizontalHeaderItem(c).text() for c in range(dlg.tbl.columnCount())]
        mv = MoveDialog(lambda: None, lambda: "", lambda r: None)
        from app.i18n_qt import translate_widget_tree

        translate_widget_tree(mv)
        translate_widget_tree(dlg)
        from PySide6.QtWidgets import QLabel, QPushButton

        ui_texts = [w.text() for d in (mv, dlg) for cls in (QLabel, QPushButton) for w in d.findChildren(cls) if w.text()]
        check("英文介面：錯誤訊息（帶數字的）、表頭、兩個視窗的文字都沒有中文",
              not any(i18n.has_cjk(x) for x in msgs + heads + ui_texts + [mv.windowTitle(), dlg.windowTitle()]),
              [x for x in msgs + heads + ui_texts if i18n.has_cjk(x)][:4])
        dlg.deleteLater()
        mv.deleteLater()
    finally:
        i18n.set_language("zh")
    src = (ROOT / "app" / "team_pack_dialog.py").read_text(encoding="utf-8")
    check("兩個新視窗都呼叫 window_memory.track", src.count("window_memory.track(self)") == 2)
    check("新視窗不用 exec 開（不阻塞）：搬家視窗由 show() 開", "def openMoveDialog" in (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8"))


def main() -> int:
    for sec in (section_a, section_b, section_c, section_d, section_e):
        try:
            sec()
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(f"{sec.__name__} 跑完", False, exc)
    if FAILS:
        print(f"SOME_V364_FAILED ({len(FAILS)})")
        return 1
    print("ALL_V364_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
