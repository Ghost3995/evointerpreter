"""v3.39：工具列 🔒 排列鎖、拖曳換位置、右上角 × 拿掉。

需求（L6，測試照這些寫）：
- 工具列每一個框框都可以自己換位置；兩種模式都要；順序要記住。
- 工具列上的鎖：🔒 預設鎖著＝平常使用；🔓 解鎖後每個框框都能拖到任何地方；再鎖上就固定並記住。
- 滑到框框上右上角出現 ×，按了就拿掉，設定裡對應的勾選也取消；× 在框框右上角，滑鼠離開就不見（只有解鎖時才有 ×）。
- 工具列是一排，視窗窄了才換行：整條工具列只有一個順序。
- 只有設定的「↺ 恢復全域預設」會把順序放回出廠；一鍵設定、切模式、升級都不動它。
- 只有成對的（來源 ⇄ 目標語言）算一個框框；📚 📋 📺 各自一個框框，各自能拿掉。
- 📋 📺 原本共用一個勾選（在「音訊、辨識與語者」）→ 拆成每種模式各兩個勾選，放進兩種模式的工具列清單；升級時都沿用舊勾選。
A 設定與升級；B 設定視窗；C 真視窗（一般模式、電影模式、重開、恢復全域預設、一鍵設定）。滑鼠用 QTest 送到視窗（螢幕鎖著也能跑）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_339.py
"""
import copy
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QMetaObject, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtQml import QQmlEngine, QQmlExpression  # noqa: E402
from PySide6.QtQuick import QQuickItem  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import app.config as cfg_mod  # noqa: E402

OK = True
PEERS = ("tb_show_peer_copy", "tb_show_peer_window", "sub_tb_show_peer_copy", "sub_tb_show_peer_window")


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail != '' and not cond else ''}", flush=True)
    return bool(cond)


def run(name, fn, *a):
    try:
        return fn(*a)
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check(f"{name} 跑得完", False, repr(e))
        return None


def pump(app, sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def section_a_config():
    print("[A] 設定與升級")
    c = cfg_mod.AppConfig()
    check("新增的欄位都在", all(hasattr(c, k) for k in PEERS + ("tb_show_lock", "sub_tb_show_lock", "tb_order", "sub_tb_order")))
    if not hasattr(c, "tb_order"):
        return
    check("新安裝：🔒 兩種模式都顯示、📋 📺 不顯示、順序是出廠", c.tb_show_lock and c.sub_tb_show_lock
          and not any(getattr(c, k) for k in PEERS) and c.tb_order == [] and c.sub_tb_order == [])
    for old in (True, False):
        cfg_mod.CONFIG_PATH.write_text(json.dumps({"config_version": 15, "peer_buttons": old, "tb_show_history": False,
                                                   "tb_order": ["history", 3, "langs", "history", ""]}), encoding="utf-8")
        got = cfg_mod.AppConfig.load()
        check(f"升級：舊的 📋📺 勾選={old} → 四個新勾選都沿用", all(getattr(got, k) is old for k in PEERS), [getattr(got, k) for k in PEERS])
        check("升級：其他設定不變、順序清掉不合法的項目", got.tb_show_history is False and got.tb_order == ["history", "langs"], got.tb_order)
    cfg_mod.CONFIG_PATH.write_text(json.dumps({"config_version": 16, "peer_buttons": True, "tb_show_peer_copy": False}), encoding="utf-8")
    got = cfg_mod.AppConfig.load()
    check("已經是新版設定：不再拿舊勾選蓋掉", got.tb_show_peer_copy is False, got.tb_show_peer_copy)
    c.tb_order, c.sub_tb_order = ["history", "langs"], ["dictionary"]
    f = cfg_mod.AppConfig.factory_defaults(preserve_from=c)
    check("恢復全域預設：順序回到出廠", f.tb_order == [] and f.sub_tb_order == [])
    from app import toolbar_presets as tbp

    for name, _label in tbp.CHOICES:
        x = copy.deepcopy(c)
        tbp.apply_to_config(x, name)
        check(f"一鍵設定「{name}」不動順序、🔒 還在", x.tb_order == ["history", "langs"] and x.sub_tb_order == ["dictionary"]
              and x.tb_show_lock and x.sub_tb_show_lock)
    from app import toolbar_layout as tl

    check("× 對照：電影模式語言框＝來源⇄目標兩個勾選一起取消", tl.toolbar_item_fields(True, "langs") == ("sub_tb_show_langs", "sub_tb_show_swap"))
    check("× 對照：狀態框＝狀態、音量、語言徽章", set(tl.toolbar_item_fields(True, "status")) == {"sub_tb_show_status", "sub_tb_show_level", "sub_tb_show_lang_badge"})
    check("× 對照：📚 📋 📺 各自一個勾選", all(tl.toolbar_item_fields(cin, k) == ((("sub_" if cin else "") + f"tb_show_{k}"),)
                                         for cin in (False, True) for k in ("dictionary", "peer_copy", "peer_window")))
    check("沒有勾選的框框不能用 × 拿掉（🔒、開始、⚙、展開）", not any(tl.toolbar_item_fields(cin, k) for cin in (False, True)
                                                    for k in ("lock", "start", "settings", "expand", "voice_out")))
    fields = {f for f in cfg_mod.AppConfig.__dataclass_fields__}
    check("× 對照到的欄位都存在", all(f in fields for cin in (False, True) for k in tl.removable_keys(cin) for f in tl.toolbar_item_fields(cin, k)))


def section_b_settings(app):
    print("[B] 設定視窗：📋 📺 🔒 在兩種模式的工具列清單（U36）、恢復全域預設")
    from app.ui_overlay import SettingsDialog

    cfg = cfg_mod.AppConfig()
    cfg.tb_order, cfg.sub_tb_order = ["history", "langs"], ["dictionary", "lines"]
    dlg = SettingsDialog(cfg)
    n_specs = dict((a, lab) for a, lab, _t in dlg._toolbar_specs)
    c_specs = dict((a, lab) for a, lab, _t in dlg._cinema_toolbar_specs)
    for key, icon in (("peer_copy", "📋"), ("peer_window", "📺"), ("lock", "🔒")):
        check(f"兩種模式的清單都有 {icon}，圖示一樣", n_specs.get(f"tb_show_{key}", "").startswith(icon)
              and c_specs.get(f"sub_tb_show_{key}", "").startswith(icon), (n_specs.get(f"tb_show_{key}"), c_specs.get(f"sub_tb_show_{key}")))
    check("「音訊、辨識與語者」不再有共用的 📋📺 勾選", not hasattr(dlg, "chk_peer_buttons"))
    dlg._tb_checks["tb_show_peer_copy"].setChecked(True)
    dlg._sub_tb_checks["sub_tb_show_peer_window"].setChecked(True)
    new = dlg.build_updated_config()
    check("勾選各自存（一般 📋、電影 📺）", new.tb_show_peer_copy and not new.tb_show_peer_window
          and new.sub_tb_show_peer_window and not new.sub_tb_show_peer_copy)
    check("按確定不動工具列順序", new.tb_order == ["history", "langs"] and new.sub_tb_order == ["dictionary", "lines"], (new.tb_order, new.sub_tb_order))
    orig = QMessageBox.question
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    try:
        dlg._reset_all_defaults()
    finally:
        QMessageBox.question = orig
    new = dlg.build_updated_config()
    check("↺ 恢復全域預設 → 兩種模式的順序回到出廠", new.tb_order == [] and new.sub_tb_order == [], (new.tb_order, new.sub_tb_order))
    dlg.deleteLater()
    app.processEvents()


def _walk(item):
    yield item
    for c in item.childItems():
        yield from _walk(c)


class Win:
    def __init__(self, app, cfg):
        from app.ui_overlay import create_overlay_engine

        self.app = app
        self.engine, self.bridge = create_overlay_engine(app, cfg)
        self.win = self.engine.rootObjects()[0]
        self.bridge.set_ready_state(True)
        self.win.show()
        pump(app, 0.6)

    def ev(self, expr):
        r = QQmlExpression(QQmlEngine.contextForObject(self.win), self.win, expr).evaluate()
        return r[0] if isinstance(r, tuple) else r

    def find(self, name):
        return next((n for n in _walk(self.win.contentItem()) if n.objectName() == name), None)

    def _flow(self, cinema):
        name = "cinemaToolbarCard" if cinema else "controlDeckBox"
        root = self.find(name)
        for it in _walk(root):
            if it.inherits("QQuickFlow"):
                return it
        return None

    def layout(self, cinema):
        f = self._flow(cinema)
        QMetaObject.invokeMethod(f, "forceLayout")
        self.app.processEvents()

    def boxes(self, cinema):
        """{代號: item}（Flow 的直接子項目，依目前順序）。"""
        f = self._flow(cinema)
        out = {}
        for c in f.childItems():
            k = c.property("tbKey")
            if k:
                out[k] = c
        return out

    def order(self, cinema):
        return [k for k in self.boxes(cinema)]

    def shown_order(self, cinema):
        """畫面上看到的順序（由上而下、由左而右；只算顯示中的）。"""
        self.layout(cinema)
        b = [(round(it.y() / 6), it.x(), k) for k, it in self.boxes(cinema).items() if it.isVisible() and it.width() > 0]
        return [k for _y, _x, k in sorted(b)]

    def pt(self, item, fx=0.5, fy=0.5):
        p = item.mapToScene(QPointF(item.width() * fx, item.height() * fy))
        return QPoint(int(p.x()), int(p.y()))

    def move(self, p):
        QTest.mouseMove(self.win, p)
        pump(self.app, 0.05)

    def click(self, p):
        QTest.mouseMove(self.win, p)
        QTest.mouseClick(self.win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p)
        pump(self.app, 0.15)

    def drag(self, a, b):
        QTest.mouseMove(self.win, a)
        QTest.mousePress(self.win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, a)
        pump(self.app, 0.05)
        for i in range(1, 9):
            QTest.mouseMove(self.win, QPoint(a.x() + (b.x() - a.x()) * i // 8, a.y() + (b.y() - a.y()) * i // 8))
            pump(self.app, 0.02)
        QTest.mouseRelease(self.win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, b)
        pump(self.app, 0.2)

    def close(self):
        self.bridge.cleanup()
        del self.win
        self.engine.deleteLater()
        self.app.processEvents()


def arrange_checks(w, cinema, drag_key, before_key, close_key, close_fields):
    mode = "電影模式" if cinema else "一般模式"
    pre = "sub_tb_order" if cinema else "tb_order"
    w.layout(cinema)
    bx = w.boxes(cinema)
    lock = bx.get("lock")
    arr = w.find("cinemaTbArranger" if cinema else "normalTbArranger")
    xb = w.find("cinemaTbClose" if cinema else "normalTbClose")
    if not check(f"{mode}：有 🔒、排列層、×", lock is not None and arr is not None and xb is not None):
        return
    check(f"{mode}：預設鎖著，排列層不擋滑鼠", w.ev("toolbarUnlocked") is False and not arr.isVisible())
    target = bx[drag_key]
    w.move(w.pt(target, 0.9, 0.2))
    check(f"{mode}：鎖著時滑到框框上不出現 ×", not xb.isVisible())
    w.click(w.pt(lock))
    w.layout(cinema)  # 🔒 變成「🔓 排列中」變寬，後面的框框往後移（螢幕鎖著時 Flow 不會自己重排）
    check(f"{mode}：按 🔒 → 解鎖（🔓 排列中）", w.ev("toolbarUnlocked") is True and arr.isVisible(), w.ev("toolbarUnlocked"))
    check(f"{mode}：🔒 按鈕字變成「排列中」", "排列中" in str(lock.property("labelText")), lock.property("labelText"))
    w.move(w.pt(bx[close_key], 0.5, 0.6))
    check(f"{mode}：滑到框框上 → × 出現", xb.isVisible())
    if xb.isVisible():
        cb, bb = xb.mapToScene(QPointF(xb.width(), 0)), bx[close_key].mapToScene(QPointF(bx[close_key].width(), 0))
        check(f"{mode}：× 在這個框框的右上角上", abs(cb.x() - bb.x()) <= 1 and abs(cb.y() - bb.y()) <= 1, (cb, bb))
    w.move(w.pt(lock, 0.5, 0.5))
    check(f"{mode}：滑到 🔒 上不出現 ×（沒有勾選的框框不能拿掉）", not xb.isVisible())
    w.move(QPoint(5, w.win.height() - 5))
    check(f"{mode}：滑鼠離開工具列 → × 不見", not xb.isVisible())

    # 拖曳：drag_key 放到 before_key 的左半邊
    old = w.order(cinema)
    w.drag(w.pt(bx[drag_key]), w.pt(bx[before_key], 0.15, 0.5))
    new = w.order(cinema)
    exp = [k for k in old if k != drag_key]
    exp.insert(exp.index(before_key), drag_key)
    check(f"{mode}：拖曳 {drag_key} 放到 {before_key} 前面 → 順序對", new == exp, (old, new))
    so = w.shown_order(cinema)
    check(f"{mode}：畫面上 {drag_key} 真的排在 {before_key} 前面", drag_key in so and before_key in so
          and so.index(drag_key) == so.index(before_key) - 1, so)
    saved = getattr(w.bridge._cfg, pre)
    check(f"{mode}：順序記在設定裡（整條的順序）", saved == new, saved)
    disk = json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8")).get(pre)
    check(f"{mode}：已存檔", disk == new, disk)
    other = "tb_order" if cinema else "sub_tb_order"
    check(f"{mode}：另一個模式的順序沒被動到", getattr(w.bridge._cfg, other) == w.other_before, getattr(w.bridge._cfg, other))

    # ×：拿掉框框＝取消勾選
    tb = w.boxes(cinema)[close_key]
    w.move(w.pt(tb, 0.5, 0.6))
    w.move(w.pt(tb, 1.0, 0.0) + QPoint(-3, 3))
    check(f"{mode}：滑到 × 上（滑鼠游標變手指）", bool(w.find("cinemaTbArranger" if cinema else "normalTbArranger").property("closeHot")))
    w.click(w.pt(tb, 1.0, 0.0) + QPoint(-3, 3))
    check(f"{mode}：按 × → {close_key} 從工具列拿掉", not tb.isVisible())
    check(f"{mode}：設定裡對應的勾選取消", all(getattr(w.bridge._cfg, f) is False for f in close_fields),
          {f: getattr(w.bridge._cfg, f) for f in close_fields})
    disk = json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8"))
    check(f"{mode}：取消勾選已存檔", all(disk.get(f) is False for f in close_fields))
    check(f"{mode}：拿掉一個框框，其他框框順序不變", [k for k in w.order(cinema)] == new)

    # 再按 🔒 → 鎖上；鎖上後框框照常能按
    w.click(w.pt(w.boxes(cinema)["lock"]))
    check(f"{mode}：再按一下 🔒 → 鎖上、排列層不擋滑鼠", w.ev("toolbarUnlocked") is False and not arr.isVisible())
    check(f"{mode}：鎖上後順序固定（跟記住的一樣）", w.order(cinema) == new and getattr(w.bridge._cfg, pre) == new)
    return new


def section_c_window(app):
    print("[C] 真視窗：解鎖、拖曳、×、鎖上；兩種模式")
    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    cfg.wizard_done = True
    from app import hotkeys as hk

    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}  # 不註冊全域快捷鍵（不跟正在跑的正式版搶）
    cfg.subtitle_mode = False
    cfg.window_w, cfg.window_h = 1500, 700
    cfg.subtitle_w, cfg.subtitle_h = 1500, 240
    cfg.tb_show_peer_copy = cfg.tb_show_peer_window = True
    cfg.sub_tb_show_peer_copy = cfg.sub_tb_show_peer_window = True
    cfg.sub_tb_show_langs = cfg.sub_tb_show_swap = True
    cfg.save()
    w = Win(app, cfg)
    try:
        if not check("一般模式工具列有框框代號", "lock" in w.order(False), w.order(False)):
            return
        so = w.shown_order(False)
        check("一般模式出廠順序：🔒 第一個、📋 📺 📚 最後三個", so[0] == "lock" and so[-3:] == ["peer_copy", "peer_window", "dictionary"], so)
        check("一般模式：來源 ⇄ 目標語言是一個框框", "langs" in so and w.find("normalTbLangs") is not None)
        w.other_before = list(w.bridge._cfg.sub_tb_order)
        n_order = arrange_checks(w, False, "history", "audio_source", "speakers", ("tb_show_speakers",))
        # 切到電影模式：鎖上、一般模式的順序不動
        w.ev("toolbarUnlocked = true")
        w.bridge.toggleSubtitleMode()
        pump(app, 0.8)
        check("切到電影模式 → 排列鎖重新鎖上", w.ev("toolbarUnlocked") is False)
        check("切模式不動一般模式的順序", w.bridge._cfg.tb_order == n_order, w.bridge._cfg.tb_order)
        w.ev("cinFade = 1.0")
        w.move(QPoint(30, 12))
        pump(app, 0.8)
        cs = w.shown_order(True)
        check("電影模式出廠順序：🔒 在 ⋮⋮ 後面第一個、📋 📺 📚 最後三個", cs[:1] == ["lock"] and cs[-3:] == ["peer_copy", "peer_window", "dictionary"], cs)
        w.other_before = list(w.bridge._cfg.tb_order)
        c_order = arrange_checks(w, True, "dictionary", "lines", "langs", ("sub_tb_show_langs", "sub_tb_show_swap"))
    finally:
        w.close()
    pump(app, 0.3)

    print("[C2] 重開 App：兩種模式都照記住的順序")
    cfg2 = cfg_mod.AppConfig.load()
    w = Win(app, cfg2)
    try:
        check("重開後電影模式照記住的順序", w.order(True) == c_order, w.order(True))
        w.bridge.toggleSubtitleMode()
        pump(app, 0.8)
        check("重開後一般模式照記住的順序", w.order(False) == n_order, w.order(False))
        so = w.shown_order(False)
        check("重開後畫面上 history 在 audio_source 前面", so.index("history") == so.index("audio_source") - 1, so)

        print("[C3] 一鍵設定不動順序；↺ 恢復全域預設放回出廠")
        from app import toolbar_presets as tbp

        new = copy.deepcopy(w.bridge._cfg)
        tbp.apply_to_config(new, tbp.FULL)
        w.bridge._apply_new_config(new)
        pump(app, 0.4)
        check("套「完整」：順序不變", w.order(False) == n_order and w.bridge._cfg.tb_order == n_order)
        check("套「完整」：剛才拿掉的框框回來（勾選）", w.boxes(False)["speakers"].isVisible())
        reset = cfg_mod.AppConfig.factory_defaults(preserve_from=w.bridge._cfg)
        w.bridge._apply_new_config(reset)
        pump(app, 0.4)
        so = w.shown_order(False)
        check("恢復全域預設：一般模式回到出廠順序", w.order(False) == w.ev("controlDeck.defaultKeys").toVariant() and so[0] == "lock", so)
        check("恢復全域預設：電影模式也回到出廠", w.order(True) == w.ev("cinemaFlow.defaultKeys").toVariant(), w.order(True))
    finally:
        w.close()


def main():
    app = QApplication.instance() or QApplication([])
    tmp = Path(tempfile.mkdtemp(prefix="tlt_v339_"))
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = tmp, tmp / "config.json"
    run("section_a_config", section_a_config)
    run("section_b_settings", section_b_settings, app)
    run("section_c_window", section_c_window, app)
    print("ALL_V339_PASSED" if OK else "V339_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
