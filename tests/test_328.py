"""v3.28 回歸測試。

A–F（#54）：照使用者的操作走真的設定視窗——偵測模型、選一個、按確定、關掉、再打開、
按箭頭——清單要真的拉得出來（真視窗裡看得到、有幾列、列得出剛剛偵測到的模型），不是只看文字框裡的字。
以前的測試都是「開一次、用預設值」，沒有「選好、關掉、再打開」；檢查下拉清單留白的測試遇到空的清單就跳過。
G：設定視窗每一頁的每一個下拉選單，按箭頭都要有東西（預設設定與選好模型的設定各一次），以後再有空清單會被擋下來。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

from PySide6.QtWidgets import QApplication, QComboBox, QTabWidget  # noqa: E402

import app.config as cfg_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="tlt_328_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

from app import ui_overlay as uo  # noqa: E402

FAILS = []
DETECTED = ["qwen2.5-7b-instruct", "llama-3.2-taiwan-3b", "gemma-3-12b-it"]
PICKED = "llama-3.2-taiwan-3b"


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:500]}"), flush=True)
    if not cond:
        FAILS.append(name)


def pump(app, sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def items(cmb):
    return [cmb.itemText(i) for i in range(cmb.count())]


def forget_this_run():
    """當成 App 重新開過：這次執行中偵測到的清單沒了，只剩存檔裡的。"""
    getattr(uo, "_MODELS_SEEN_THIS_RUN", {}).clear()


def open_dialog(app, cfg):
    dlg = uo.SettingsDialog(cfg)
    dlg.move(40, 40)
    dlg.show()
    tabs = dlg.findChild(QTabWidget)
    for i in range(tabs.count()):  # 切到翻譯模型那一頁（跟使用者一樣要看得到才按得到）
        tabs.setCurrentIndex(i)
        if dlg.cmb_trans_model.isVisibleTo(dlg):
            break
    pump(app, 0.25)
    return dlg


def close_dialog(app, dlg):
    dlg.close()
    dlg.deleteLater()
    pump(app, 0.1)


def popup_rows(app, cmb):
    """按箭頭：清單真的出現在畫面上嗎、看得到幾列。回傳（看得到, 列數, 清單高度）。"""
    cmb.showPopup()
    pump(app, 0.2)
    view = cmb.view()
    shown = view.isVisible() and view.window().isVisible()
    rows = sum(1 for i in range(cmb.count()) if view.visualRect(cmb.model().index(i, cmb.modelColumn())).height() > 0)
    h = view.window().height() if shown else 0
    cmb.hidePopup()
    pump(app, 0.05)
    return shown, rows, h


def detect(app, dlg, models, loaded=""):
    """按「偵測模型」：走真的按鈕 → 背景執行緒 → 訊號（只把連線那一步換成假的）。"""
    keep = uo.fetch_available_models
    uo.fetch_available_models = lambda provider, url, key: (list(models), loaded)
    try:
        dlg.btn_refresh_models.click()
        end = time.time() + 5
        while time.time() < end and not dlg.btn_refresh_models.isEnabled():
            pump(app, 0.05)
    finally:
        uo.fetch_available_models = keep
    return dlg.btn_refresh_models.isEnabled()


def lm_cfg(**kw):
    cfg = cfg_mod.AppConfig()
    cfg.translator_provider = "lm_studio"
    cfg.translator_base_url = cfg_mod.PROVIDER_PRESETS["lm_studio"]["base_url"]
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)

    print("A #54 照使用者的操作：偵測 → 選一個 → 確定 → 關掉 → 再打開 → 按箭頭")
    forget_this_run()
    dlg = open_dialog(app, lm_cfg())
    check("按「偵測模型」會結束（按鈕恢復可按）", detect(app, dlg, DETECTED))
    cmb = dlg.cmb_trans_model
    check("偵測完：清單＝auto＋偵測到的模型", items(cmb) == ["auto"] + DETECTED, items(cmb))
    cmb.setCurrentIndex(cmb.findText(PICKED))
    saved = dlg.build_updated_config()
    close_dialog(app, dlg)
    check("按確定：選的模型存下來了", saved.translator_model == PICKED, saved.translator_model)

    dlg = open_dialog(app, saved)
    cmb = dlg.cmb_trans_model
    check("再打開：文字框裡是剛剛選的模型", cmb.currentText() == PICKED, cmb.currentText())
    shown, rows, h = popup_rows(app, cmb)
    check("選好模型、關掉再打開：按箭頭真的拉得出清單", shown and rows >= 2 and h > 20, (shown, rows, h, items(cmb)))
    check("偵測到的清單關掉再打開還在", items(cmb) == ["auto"] + DETECTED, items(cmb))
    check("清單裡目前選的那一列就是剛剛選的模型", cmb.currentIndex() == cmb.findText(PICKED) and cmb.currentIndex() > 0, cmb.currentIndex())
    cmb.setCurrentIndex(cmb.findText(DETECTED[2]))
    check("不用再按「偵測模型」就能從清單改選另一個", dlg.build_updated_config().translator_model == DETECTED[2])
    cmb.setCurrentIndex(0)
    check("也能改回 auto", dlg.build_updated_config().translator_model == "auto")
    close_dialog(app, dlg)

    print("B 重開 App 之後（清單跟著設定存檔，不是只留在這次執行）")
    saved.save()
    raw = json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8"))
    check("存檔裡有偵測到的模型名稱", raw.get("translator_models_seen") == DETECTED, raw.get("translator_models_seen"))
    for_key = str(raw.get("translator_models_seen_for", ""))
    check("存檔裡記的是「提供者|網址」，沒有金鑰", for_key.startswith("lm_studio|http") and "key" not in for_key.lower(), for_key)
    forget_this_run()
    loaded = cfg_mod.AppConfig.load()
    dlg = open_dialog(app, loaded)
    shown, rows, _h = popup_rows(app, dlg.cmb_trans_model)
    check("重開 App 再打開設定：箭頭拉得出來、模型都在", shown and items(dlg.cmb_trans_model) == ["auto"] + DETECTED, (shown, rows, items(dlg.cmb_trans_model)))
    again = dlg.build_updated_config()
    close_dialog(app, dlg)
    check("沒重新偵測就按確定：清單不會被清掉", again.translator_models_seen == DETECTED and again.translator_model == PICKED,
          (again.translator_models_seen, again.translator_model))

    print("C 沒按確定就關掉（取消），這次執行中再打開")
    forget_this_run()
    base = lm_cfg()
    dlg = open_dialog(app, base)
    detect(app, dlg, DETECTED)
    close_dialog(app, dlg)  # 沒有 build_updated_config ＝ 取消
    dlg = open_dialog(app, base)
    check("取消後再打開：剛剛偵測到的還拉得出來（設定本身沒被改）",
          items(dlg.cmb_trans_model) == ["auto"] + DETECTED and dlg.cmb_trans_model.currentText() == "auto" and base.translator_models_seen == [],
          (items(dlg.cmb_trans_model), dlg.cmb_trans_model.currentText()))
    check("偵測不到（伺服器沒開）：原本的清單留著，不會變空的", detect(app, dlg, []) and items(dlg.cmb_trans_model) == ["auto"] + DETECTED,
          items(dlg.cmb_trans_model))
    close_dialog(app, dlg)

    print("D 別的提供者或網址：不拿舊清單來用")
    forget_this_run()
    other_url = lm_cfg(translator_model=PICKED, translator_models_seen=list(DETECTED), translator_models_seen_for="lm_studio|http://127.0.0.1:9999/v1")
    dlg = open_dialog(app, other_url)
    check("網址不同：清單只有 auto 與目前選的那一個（仍然拉得出來）", items(dlg.cmb_trans_model) == ["auto", PICKED], items(dlg.cmb_trans_model))
    check("…箭頭拉得出來", popup_rows(app, dlg.cmb_trans_model)[0])
    close_dialog(app, dlg)
    dlg = open_dialog(app, saved)
    dlg.cmb_provider.setCurrentIndex(dlg.cmb_provider.findData("ollama"))
    pump(app, 0.1)
    check("在視窗裡換提供者：LM Studio 的模型不會留在清單裡當成 Ollama 的",
          not (set(items(dlg.cmb_trans_model)) & (set(DETECTED) - {dlg.cmb_trans_model.currentText()})), items(dlg.cmb_trans_model))
    check("換提供者之後清單也不是空的", dlg.cmb_trans_model.count() >= 1 and popup_rows(app, dlg.cmb_trans_model)[0], items(dlg.cmb_trans_model))
    switched = dlg.build_updated_config()
    check("換了提供者按確定：不會把 LM Studio 的清單存成 Ollama 的", switched.translator_models_seen == [] and switched.translator_models_seen_for.startswith("ollama|"),
          (switched.translator_models_seen, switched.translator_models_seen_for))
    dlg.cmb_provider.setCurrentIndex(dlg.cmb_provider.findData("lm_studio"))
    pump(app, 0.1)
    check("換回 LM Studio：它的清單回來了", set(DETECTED) <= set(items(dlg.cmb_trans_model)), items(dlg.cmb_trans_model))
    close_dialog(app, dlg)

    print("E 自己打的模型名稱、怪資料")
    forget_this_run()
    dlg = open_dialog(app, lm_cfg(translator_model="my-own-model"))
    cmb = dlg.cmb_trans_model
    check("自己打的名稱（沒偵測過）：文字還在、清單有 auto 與它", cmb.currentText() == "my-own-model" and items(cmb) == ["auto", "my-own-model"], (cmb.currentText(), items(cmb)))
    detect(app, dlg, DETECTED)
    check("偵測後：自己打的名稱不會被換掉，也還在清單裡", cmb.currentText() == "my-own-model" and items(cmb) == ["auto"] + DETECTED + ["my-own-model"], (cmb.currentText(), items(cmb)))
    cmb.setEditText("  typed-later  ")
    check("打字改名稱：存的是打的字", dlg.build_updated_config().translator_model == "typed-later")
    cmb.setEditText("")
    check("清空：存成 auto", dlg.build_updated_config().translator_model == "auto")
    detect(app, dlg, ["auto", "a", "a", " ", "b"])
    check("清單不重複、沒有空白列、auto 只有一個且在最前面", items(cmb) == ["auto", "a", "b"], items(cmb))
    close_dialog(app, dlg)
    cfg_mod.CONFIG_PATH.write_text(json.dumps({"translator_models_seen": ["ok", 5, None, "", "x" * 999] + ["m"] * 500, "translator_models_seen_for": 7}), encoding="utf-8")
    odd = cfg_mod.AppConfig.load()
    check("存檔裡的清單是怪資料：讀得進來、只留文字、有上限", odd.translator_models_seen[:2] == ["ok", "x" * 200] and len(odd.translator_models_seen) <= 200
          and isinstance(odd.translator_models_seen_for, str), (odd.translator_models_seen[:3], len(odd.translator_models_seen)))
    cfg_mod.CONFIG_PATH.write_text(json.dumps({"translator_models_seen": "not a list"}), encoding="utf-8")
    check("清單欄位不是清單：當成沒有", cfg_mod.AppConfig.load().translator_models_seen == [])
    old = cfg_mod.AppConfig()
    check("舊版設定（沒有這兩個欄位）：預設是空的", old.translator_models_seen == [] and old.translator_models_seen_for == "")

    print("F 預設設定（沒選過模型）")
    forget_this_run()
    dlg = open_dialog(app, cfg_mod.AppConfig())
    check("預設：文字是 auto、清單至少有 auto、箭頭拉得出來", dlg.cmb_trans_model.currentText() == "auto" and "auto" in items(dlg.cmb_trans_model)
          and popup_rows(app, dlg.cmb_trans_model)[0], (dlg.cmb_trans_model.currentText(), items(dlg.cmb_trans_model)))
    untouched = dlg.build_updated_config()
    close_dialog(app, dlg)
    check("預設設定開了就按確定：翻譯模型相關設定不變", (untouched.translator_model, untouched.translator_provider, untouched.translator_base_url, untouched.translator_models_seen)
          == ("auto", cfg_mod.AppConfig().translator_provider, cfg_mod.AppConfig().translator_base_url, []))

    print("G 設定視窗每一頁：看得到、可以按的下拉選單，按箭頭都要有東西")
    forget_this_run()
    for label, cfg in (("預設設定", cfg_mod.AppConfig()), ("選好本機模型", lm_cfg(translator_model=PICKED))):
        dlg = uo.SettingsDialog(cfg)
        dlg.move(40, 40)
        dlg.show()
        tabs = dlg.findChild(QTabWidget)
        empty, n = [], 0
        for i in range(tabs.count()):
            tabs.setCurrentIndex(i)
            pump(app, 0.15)
            for c in dlg.findChildren(QComboBox):
                if c.isVisibleTo(dlg) and c.isEnabled():
                    n += 1
                    if c.count() == 0:
                        empty.append((tabs.tabText(i), c.objectName() or c.currentText()[:16] or "?"))
        close_dialog(app, dlg)
        check(f"[{label}] {n} 個下拉選單沒有一個是空的", n >= 15 and not empty, (n, empty))

    print("ALL_V328_PASSED" if not FAILS else f"V328_FAILED: {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
