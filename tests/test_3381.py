"""v3.38.1：PotPlayer 全螢幕後置頂的 TLT 浮不上來（#64）、電影模式切回一般模式八句只看到六句（#65）。

A（#64，3.37）：播放器切到全螢幕後，已經置頂的字幕視窗浮不上來；
  回到一般模式再切回電影模式就正常（切模式會重設置頂）。用真的視窗：
  1. 置頂標記被別人拿掉（SetWindowPos HWND_NOTOPMOST）：下一個視窗事件就補回，Qt 的置頂旗標也一致。
  2. 播放器的全螢幕視窗不是前景視窗（前景是它的主視窗）：蓋住字幕時照樣放回它上面。
  3. Alt+Tab 叫回 TLT 自己：放到別的置頂視窗上面。
  4. 不跟別的置頂程式來回搶：一秒內最多放回幾次；只蓋到一小角的置頂小視窗不算。
B（#65）：電影模式的一兩句切回一般模式之後，八句只顯示六句。
  真的 QML 視窗（一般 8 句、自適開，電影 2 句、自適開）：
  1. 電影模式放大的字級不帶到一般模式（兩個模式各記各的自動縮放字級）。
  2. 切回一般模式：八句都在視窗裡。
  3. 再切回電影模式：回到電影模式自己的字級。
  4. 放不下時縮小不會被後面的更新一直往後延（字幕一直更新時也會縮）。
  螢幕鎖著時 Qt 不畫畫面、QML 的計時器不走：測試在計時器該響的時候自己呼叫 runAutoFit（跟它響了做的事一樣）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_3381.py
"""
import ctypes
import ctypes.wintypes
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QMetaObject, QPointF, Qt  # noqa: E402
from PySide6.QtQml import QQmlEngine, QQmlExpression  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import app.config as cfg_mod  # noqa: E402
from app import topmost_guard as tg  # noqa: E402
from app.pipeline import SubtitleItem  # noqa: E402

OK = True
u = ctypes.windll.user32
u.GetWindow.restype = ctypes.c_void_p
u.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
u.GetTopWindow.restype = ctypes.c_void_p
u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
NOMOVE_NOSIZE_NOACT = 0x0001 | 0x0002 | 0x0010
HWND_TOPMOST, HWND_NOTOPMOST = -1, -2


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail != '' and not cond else ''}", flush=True)


def run(name, fn, *a):
    try:
        return fn(*a)
    except Exception as e:  # noqa: BLE001
        check(f"{name} 跑得完", False, repr(e))
        return None


def pump(app, sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def above(a, b):
    """a 在 b 上面（Z 順序從最上面往下數）。"""
    h = u.GetTopWindow(None)
    while h:
        if int(h) == int(a):
            return True
        if int(h) == int(b):
            return False
        h = u.GetWindow(h, 2)
    return False


def section_a_topmost(app):
    print("[A] 置頂：標記被拿掉要補回、不是前景的全螢幕視窗、Alt+Tab 叫回 TLT（#64）")
    import subprocess

    from app.ui_overlay import create_overlay_engine

    cfg = cfg_mod.AppConfig(always_on_top=True, subtitle_mode=True)
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    # 「別的程式」：另一個行程裡的播放器主視窗、全螢幕視窗、小浮窗（守護跟真的程式一樣跳過自己行程的視窗）
    player = subprocess.Popen([sys.executable, "-I", str(ROOT / "tests" / "fake_player_windows.py")], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, bufsize=1)

    def cmd(line):
        player.stdin.write(line + "\n")
        player.stdin.flush()
        player.stdout.readline()

    guard = getattr(bridge, "_topmost_guard", None)
    try:
        hw_line = player.stdout.readline().split()
        ph = {k: int(v) for k, v in (x.split("=") for x in hw_line[1:])}
        bridge.set_ready_state(True)
        pump(app, 1.0)
        hw = int(win.winId())
        if guard is None:
            check("程式有置頂守護", False)
            return
        _r = ctypes.wintypes.RECT()  # v3.71.1：實體像素（假播放器是 Per-Monitor V2；字幕視窗可能在 100% 的測試用螢幕）
        ctypes.windll.user32.GetWindowRect(hw, ctypes.byref(_r))
        x, y, w, h = _r.left, _r.top, _r.right - _r.left, _r.bottom - _r.top
        cmd(f"geom main {x - 30} {y - 30} 500 300")
        cmd(f"geom full {x - 10} {y - 10} {w + 20} {h + 20}")  # 整個蓋住字幕
        cmd(f"geom tip {x + 4} {y + 4} 60 30")  # 只蓋一小角
        cmd("show main")
        guard.foreground = lambda: ph["main"]  # 前景是播放器的主視窗（螢幕鎖著時前景換不了，直接指定）
        pump(app, 0.6)

        def nudge(cond):
            """等真的「頂層視窗順序變了」事件；螢幕鎖著事件不一定送到時，送同一個事件。"""
            pump(app, 0.6)
            if not cond():
                guard._on_reorder(None, tg.EVENT_OBJECT_REORDER, guard._desktop, tg.OBJID_CLIENT, 0, 0, 0)
                pump(app, 0.6)

        # 1. 置頂標記被拿掉
        check("一開始字幕是置頂的", tg.is_topmost(hw))
        u.SetWindowPos(hw, HWND_NOTOPMOST, 0, 0, 0, 0, NOMOVE_NOSIZE_NOACT)
        check("（模擬）別人把字幕的置頂標記拿掉", not tg.is_topmost(hw))
        nudge(lambda: tg.is_topmost(hw))
        check("置頂標記被別人拿掉：下一個視窗事件就補回", tg.is_topmost(hw))
        check("Qt 的置頂旗標也一致（切模式那樣整套補回）", bool(win.flags() & Qt.WindowType.WindowStaysOnTopHint))
        check("補回有記次數（記錄檔只記次數）", getattr(guard, "flag_restores", 0) >= 1, getattr(guard, "flag_restores", None))

        # 2. 不是前景的全螢幕視窗蓋上來
        u.SetWindowPos(hw, HWND_TOPMOST, 0, 0, 0, 0, NOMOVE_NOSIZE_NOACT)
        pump(app, 0.5)
        cmd("show full")
        cmd("top full")
        check("（模擬）播放器的全螢幕視窗跑到字幕上面", above(ph["full"], hw))
        nudge(lambda: above(hw, ph["full"]))
        check("播放器的全螢幕視窗不是前景視窗：照樣放回它上面", above(hw, ph["full"]))

        # 4a. 只蓋一小角的置頂小視窗不算
        cmd("hide full")
        pump(app, 0.5)
        cmd("show tip")
        cmd("top tip")
        nudge(lambda: False)
        check("只蓋到一小角的置頂小視窗：不搶（它留在上面）", above(ph["tip"], hw))
        cmd("hide tip")

        # 4b. 不跟別的置頂程式來回搶：對方每次都把自己放回上面
        cmd("show full")
        pump(app, 0.5)
        pump(app, getattr(tg, "COVER_REASSERT_WINDOW_S", 1.0))
        n0 = getattr(guard, "cover_reasserts", 0)
        t0 = time.time()
        for _ in range(12):
            cmd("top full")
            guard._location_settled()
            app.processEvents()
        took = time.time() - t0
        done = getattr(guard, "cover_reasserts", 0) - n0
        limit = getattr(tg, "COVER_REASSERT_MAX", 0)
        check("別的置頂程式一直把自己放上來：兩秒內最多放回幾次（不來回搶）",
              took < 1.0 and 0 < done <= max(1, limit), (done, limit, round(took, 2)))
        pump(app, getattr(tg, "COVER_REASSERT_WINDOW_S", 1.0) + 0.2)

        # 3. Alt+Tab 叫回 TLT 自己
        cmd("top full")
        pump(app, 0.1)
        if not above(ph["full"], hw):
            cmd("top full")
        check("（模擬）別的置頂視窗在字幕上面", above(ph["full"], hw))
        guard.foreground = lambda: hw
        guard._foreground_changed(hw)  # 前景換成字幕視窗自己（螢幕鎖著時 Alt+Tab 送不出去，送同一個事件）
        pump(app, 0.2)
        check("Alt+Tab 叫回 TLT 自己：放到別的置頂視窗上面", above(hw, ph["full"]))
    finally:
        try:
            cmd("quit")
        except Exception:  # noqa: BLE001
            pass
        try:
            player.wait(5)
        except Exception:  # noqa: BLE001
            player.kill()
        try:
            bridge.cleanup()
        except Exception:  # noqa: BLE001
            pass
        win.hide()
        engine.deleteLater()
        app.processEvents()


def _walk(n):
    st = [n]
    while st:
        x = st.pop()
        yield x
        st.extend(x.childItems())


SENTS = [("Of course you will.", "當然你會。"), ("So I'm jumping into", "所以我就跳進去，"), ("to, uh,", "呃，"),
         ("Not an oven", "不是烤箱"), ("essentially.", "基本上。"), ("Yeah.", "是的。"), ("Okay so what now?", "好，那現在呢？"),
         ("We go.", "我們走。"), ("Right.", "對。"), ("And then the cake is done.", "然後蛋糕就好了。"), ("Nice.", "很好。"),
         ("Good night.", "晚安。")]


def section_b_lines(app):
    print("[B] 電影模式一兩句切回一般模式八句：八句都看得到（#65）")
    from app.ui_overlay import create_overlay_engine

    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.subtitle_mode = True
    cfg.subtitle_auto_clear = False
    cfg.max_visible_lines, cfg.subtitle_max_visible_lines = 8, 2
    cfg.font_auto_fit, cfg.font_auto_fit_mode, cfg.normal_font_px = True, "balanced", 0
    cfg.subtitle_font_auto_fit = True
    cfg.show_original = True
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    def ev(expr):
        r = QQmlExpression(QQmlEngine.contextForObject(win), win, expr).evaluate()
        return r[0] if isinstance(r, tuple) else r

    def find(name):
        return [n for n in _walk(win.contentItem()) if n.objectName() == name]

    def layout():
        for n in find("subtitleList"):
            QMetaObject.invokeMethod(n, "forceLayout")
        app.processEvents()

    def settle(rounds=40):
        """自動縮放跑到停（計時器該響的時候自己呼叫 runAutoFit）。"""
        for _ in range(rounds):
            layout()
            pump(app, 0.03)
            if not ev("autoFitTimer.running"):
                layout()
                if not ev("autoFitTimer.running"):
                    return
            ev("autoFitTimer.stop()")
            ev("runAutoFit()")

    def inside():
        layout()
        lst = find("subtitleList")[0]
        top = lst.mapToItem(win.contentItem(), QPointF(0, 0)).y()
        bottom = top + lst.height()
        n = 0
        for c in find("cardTranslation"):
            if not c.isVisible() or not str(c.property("text") or ""):
                continue
            y = c.mapToItem(win.contentItem(), QPointF(0, 0)).y()
            n += int(y >= top - 1 and y + c.height() <= bottom + 1)
        return n

    # v3.73：寫這支測試時主螢幕（175 %）只有約 880 邏輯像素高，1130 被 Windows 壓成螢幕高，字 60 一定放不下；
    # 搬到 2560 高的直放測試螢幕後 1130 真的有 1130，「（準備）字放大到放不下」不成立 → 那台用 900。
    # 主螢幕照舊 1130。
    sys.path.insert(0, str(ROOT / "tests"))
    import qt_test_screen

    TEST_H = 1130 if qt_test_screen.test_screen().availableGeometry().height() < 1130 else 900
    try:
        win.show()
        pump(app, 0.6)
        win.setWidth(960)
        win.setHeight(TEST_H)
        pump(app, 0.3)
        model = bridge.subtitle_model
        for i, (o, t) in enumerate(SENTS):
            model.upsert(SubtitleItem(i + 1, "", "en", o, t, True, speaker_id="spk_1", speaker_name="語者 1", speaker_color="#fff"))
            pump(app, 0.05)
        settle()
        win.setProperty("autoFitZh", 43)  # 電影模式兩句：自動縮放把字放大到塞滿視窗（43）
        layout()
        cinema_zh = int(win.property("autoFitZh"))
        bridge.toggleSubtitleMode()
        win.setWidth(960)
        win.setHeight(TEST_H)
        app.processEvents()
        zh_now = int(win.property("autoFitZh"))
        check("電影模式放大的字級不帶到一般模式", zh_now != cinema_zh and zh_now <= int(bridge.effFontZh) + 1,
              (cinema_zh, zh_now, bridge.effFontZh))
        settle()
        n = inside()
        check("切回一般模式：八句都在視窗裡", n == 8, (n, model.rowCount(), win.property("autoFitZh")))
        bridge.toggleSubtitleMode()
        app.processEvents()
        check("再切回電影模式：回到電影模式自己的字級", int(win.property("autoFitZh")) == cinema_zh,
              (cinema_zh, win.property("autoFitZh")))
        bridge.toggleSubtitleMode()  # 一般模式
        app.processEvents()
        settle()
        # 4. 放不下時：一直有更新也會縮
        # v3.75：螢幕亮著時計時器真的會走，等版面的這段時間它會先把字縮好（完整測試偶爾失敗的原因）→ 每一輪都放大、停掉計時器再看
        for _ in range(40):
            win.setProperty("autoFitZh", 60)
            ev("autoFitTimer.stop()")
            layout()
            ev("autoFitTimer.stop()")
            if float(find("subtitleList")[0].property("contentHeight")) > find("subViewport")[0].height():
                break
            time.sleep(0.02)
        check("（準備）字放大到放不下", float(find("subtitleList")[0].property("contentHeight")) > find("subViewport")[0].height())
        ev("scheduleAutoFit(true, true)")
        due1 = ev("autoFitDueMs")
        pump(app, 0.1)
        ev("scheduleAutoFit(true, true)")  # 字幕又更新了（暫時結果）
        ev("scheduleAutoFit(true, false)")
        due2 = ev("autoFitDueMs")
        check("放不下時縮小不會被後面的更新一直往後延", due1 is not None and due1 > 0 and due1 == due2, (due1, due2))
        import locked_sim

        if locked_sim.screen_locked():
            # 螢幕鎖著：Qt 不重排字（改字級後卡片高度不會更新），只能看縮小有沒有做
            ev("autoFitTimer.stop()")
            ev("runAutoFit()")
            check("一直有更新時照樣縮小（螢幕鎖著：看字級）", int(win.property("autoFitZh")) < 60, win.property("autoFitZh"))
        else:
            settle()
            n = inside()
            check("一直有更新時縮完：八句都在視窗裡", n == 8, (n, win.property("autoFitZh")))
    finally:
        try:
            bridge.cleanup()
        except Exception:  # noqa: BLE001
            pass
        win.hide()
        engine.deleteLater()
        app.processEvents()


def section_c_registry():
    print("[C] 問題清單 #64、#65")
    import test_bug_registry as reg

    rows = {r[0]: r for r in reg.BUGS}
    for n in (64, 65):
        r = rows.get(n)
        check(f"#{n} 已修好、有擋住它的測試", bool(r) and r[-1] == "fixed" and len(r[5]) >= 2, r[-1] if r else None)


def main():
    app = QApplication.instance() or QApplication([])
    tmp = Path(tempfile.mkdtemp(prefix="tlt_v3381_"))
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = tmp, tmp / "config.json"
    sys.path.insert(0, str(ROOT / "tests"))
    run("section_a_topmost", section_a_topmost, app)
    run("section_b_lines", section_b_lines, app)
    run("section_c_registry", section_c_registry)
    print("ALL_V3381_PASSED" if OK else "V3381_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
