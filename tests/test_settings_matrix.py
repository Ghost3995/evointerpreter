"""v3.24.1 設定組合矩陣＋時序情境（2026-12-06 全部 bug 回顧後新增的系統性測試層）。

回顧結論：回報的 bug 多半不是單一函式錯，而是「某個設定組合 × 某種時序」沒人測過——
例如 自動消失 × 晚到的譯文 × 停頓後第一句（#33）、一句模式 × 白字停留 × 講很快（#25）、
隱藏恢復 × 導讀（#29）、快速接話 × 導讀（#26）。以前每個測試只測自己那一格。

A. 模型矩陣：句數 1／2／3 × 白字停留 開／關 × 短句合併 開／關 × 自動消失 開／關（24 種）
   × 8 種時序情境（一般、快速接話、譯文晚到、長停頓後第一句、定稿一邊翻一邊顯示（v3.33）、隱藏後恢復、辨識改寫、短句合併），
   每 50 ms 檢查不變式：
   I1 畫面上的卡不超過設定句數（U10）
   I2 同時只有一句在導讀（U23 補充／#29）
   I3 導讀分界只往前（U2）
   I4 藏起來的卡沒有新字就不回來（U22）
   F1 每一句定稿都上過畫面（#33 停頓後第一句沒顯示）
   F2 最後一句連同譯文留在畫面上
B. 真視窗矩陣：一般／電影 × 1／2／3 句 × 原文 開／關 × 講者名 開／關（24 種），真的 QML：
   看得到的卡不超過句數、原文行跟著開關（U1）、講者名只在一般模式且開著時出現（#10）、
   卡片不超出視窗左右（#4、#14）、電影模式置中（U24）。
C. 切換來回不改到別的設定（#10 雙向對話把講者名打開沒還原那一類）：每個工具列開關按兩次，
   設定要跟原本一模一樣。

執行：.\\.venv\\Scripts\\python.exe tests\\test_settings_matrix.py
"""
from __future__ import annotations

import dataclasses
import itertools
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import app.config as cfg_mod  # noqa: E402

_tmp = tempfile.mkdtemp(prefix="tlt_matrix_")
cfg_mod.USER_DATA_DIR = Path(_tmp)
cfg_mod.CONFIG_PATH = Path(_tmp) / "config.json"

from PySide6.QtCore import QMetaObject, QPointF, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.pipeline import SubtitleItem  # noqa: E402

FAILS: list = []
PASSES = 0


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
    else:
        FAILS.append(name)
        print(f"[FAIL] {name} {detail}"[:900])


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- A. 模型矩陣
S = [
    ("Good morning everyone, the new build is ready for testing.", "大家早安，新版本可以開始測試了。"),
    ("The hardware team fixed the power issue yesterday.", "硬體團隊昨天修好了電源問題。"),
    ("Please confirm the schedule before Friday.", "請在週五前確認時程。"),
    ("We will ship the samples next week.", "我們下週寄出樣品。"),
    ("Does anyone have questions about the plan?", "大家對計畫有問題嗎？"),
    ("Let's move on to the next topic.", "我們進入下一個主題。"),
]


def sc_normal():
    ev, t = [], 0.0
    for i, (o, tr) in enumerate(S[:5], start=1):
        words = o.split()
        ev += [(t, "partial", i, " ".join(words[:3])), (t + 0.6, "partial", i, " ".join(words[:6])),
               (t + 1.5, "final", i, o), (t + 2.0, "tr", i, tr)]
        t += 2.6
    return ev


def sc_fast():
    """快速接話（#26）：兩個人輪流，每句一出現就是定稿，0.9 秒一句。"""
    ev, t = [], 0.0
    for i, (o, tr) in enumerate(S, start=1):
        ev += [(t, "final", i, o, f"spk_{1 + i % 2}"), (t + 0.4, "tr", i, tr)]
        t += 0.9
    return ev


def sc_late_tr():
    """譯文晚到：第 1 句的譯文在第 2 句已經出現後才到。"""
    return [(0.0, "final", 1, S[0][0]), (0.5, "partial", 2, "The hardware team"), (1.5, "final", 2, S[1][0]),
            (2.5, "tr", 1, S[0][1]), (3.0, "tr", 2, S[1][1]), (4.2, "final", 3, S[2][0]), (4.6, "tr", 3, S[2][1])]


def sc_pause():
    """長停頓後的第一句（#33）：停 8 秒（自動消失 6 秒會先把字幕藏起來），第 1 句的譯文修正在藏起來之後才到。"""
    return [(0.0, "partial", 1, "Good morning"), (1.0, "final", 1, S[0][0]), (1.5, "tr", 1, S[0][1]),
            (8.0, "tr", 1, "大家早，新版本可以開始測試了。"),
            (9.0, "partial", 2, "The hardware"), (10.0, "final", 2, S[1][0]), (10.6, "tr", 2, S[1][1])]


def sc_hide_restore():
    """視窗隱藏又叫回（#29、U21）：隱藏期間只收到定稿，叫回時 catch_up。"""
    return [(0.0, "partial", 1, "Good morning"), (1.0, "final", 1, S[0][0]), (1.4, "tr", 1, S[0][1]),
            (3.0, "final", 2, S[1][0]), (3.5, "tr", 2, S[1][1]), (5.0, "final", 3, S[2][0]), (5.4, "tr", 3, S[2][1]),
            (6.0, "catch_up"), (6.2, "partial", 4, "We will ship"), (7.0, "final", 4, S[3][0]), (7.5, "tr", 4, S[3][1])]


def sc_rewrite():
    """辨識改寫前面的字（標點、大小寫）（U2：導讀只往前）。"""
    return [(0.0, "partial", 1, "Hello everyone welcome"), (0.5, "partial", 1, "Hello everyone, welcome to"),
            (1.0, "partial", 1, "Hello, everyone. Welcome to the"), (1.6, "final", 1, "Hello, everyone. Welcome to the meeting."),
            (2.0, "tr", 1, "大家好，歡迎參加會議。"), (2.6, "final", 2, S[1][0]), (3.0, "tr", 2, S[1][1])]


def sc_short_merge():
    return [(0.0, "final", 1, "OK."), (0.2, "tr", 1, "好。"), (0.8, "final", 2, "Yes."), (1.0, "tr", 2, "是。"),
            (1.6, "final", 3, S[2][0]), (2.0, "tr", 3, S[2][1])]


def sc_stream():
    """v3.33 定稿一邊翻一邊顯示：辨識定稿後，譯文先以橘字一段一段變長（pend），整句翻完才是定稿（trfin）。
    第 2 句還在變長時第 3 句已經開始講（快速接話）。"""
    return [(0.0, "partial", 1, "Good morning everyone"), (1.0, "partial", 1, S[0][0]),
            (1.3, "pend", 1, "大家早安，"), (1.6, "pend", 1, "大家早安，新版本可以"), (1.9, "pend", 1, "大家早安，新版本可以開始測"),
            (2.2, "trfin", 1, S[0][0], S[0][1]),
            (2.4, "partial", 2, "The hardware team"), (3.2, "partial", 2, S[1][0]), (3.5, "pend", 2, "硬體團隊昨天"),
            (3.6, "partial", 3, "Please confirm"), (3.9, "pend", 2, "硬體團隊昨天修好了電"), (4.2, "trfin", 2, S[1][0], S[1][1]),
            (4.6, "partial", 3, S[2][0]), (4.9, "pend", 3, "請在週五"), (5.3, "trfin", 3, S[2][0], S[2][1])]


SCENARIOS = {"一般": sc_normal, "快速接話": sc_fast, "譯文晚到": sc_late_tr, "長停頓後第一句": sc_pause, "定稿一邊翻一邊顯示": sc_stream,
             "隱藏後恢復": sc_hide_restore, "辨識改寫": sc_rewrite, "短句合併": sc_short_merge}
AUTO_CLEAR_S = 6.0


def _guide_running(plan, now):
    if hasattr(plan, "running"):
        return plan.running(now)
    # 3.23 以前沒有 running()：還沒走到句尾、或還有之後的節點
    return bool(plan.text) and bool(plan.knots) and (plan.position(now) < len(plan.text) or plan.knots[-1][1] > now)


def run_model(lines, dwell, merge, auto_clear, name, script):
    from app.ui_overlay import SubtitleListModel

    clk = Clock()
    m = SubtitleListModel(lines, clock=clk)
    m.set_pacing(dwell, merge)
    m._guide_clock = clk
    guides = getattr(m, "_guide", {})
    t0 = clk.t
    state: dict = {}
    pend: dict = {}  # uid -> 橘字（還沒定稿的譯文）
    seen_final: set = set()
    last_fresh: dict = {}
    violations: list = []
    hidden_snapshot: dict = {}  # uid -> 藏起來時的原文
    clear_at = [None]
    ev = sorted(script(), key=lambda e: e[0])
    end = ev[-1][0] + 3.0

    def visible_rows():
        out = []
        for r in range(m.rowCount()):
            ix = m.index(r, 0)
            if not (hasattr(m, "HiddenRole") and m.data(ix, m.HiddenRole)):  # 舊版（3.23）沒有隱藏，拿掉就是不在
                out.append((m.data(ix, m.UtteranceIdRole), str(m.data(ix, m.OriginalRole) or ""),
                            str(m.data(ix, m.TranslationRole) or ""), m.data(ix, m.FreshFromRole), bool(m.data(ix, m.IsLiveRole))))
        return out

    def upsert(uid):
        o, tr, fin, spk = state[uid]
        m.upsert(SubtitleItem(uid, "", "en", o, tr, fin, speaker_id=spk, speaker_name=spk, speaker_color="#fff", pending=pend.get(uid, "")))
        if auto_clear:
            clear_at[0] = clk.t + AUTO_CLEAR_S

    def inspect():
        now = clk.t
        vis = visible_rows()
        if len(vis) > lines:
            violations.append(f"I1 {now - t0:.2f}s 畫面 {len(vis)} 張 > {lines}")
        running = [u for u, *_ in vis if u in guides and _guide_running(guides[u], now)]
        if len(running) > 1:
            violations.append(f"I2 {now - t0:.2f}s 同時導讀 {running}")
        for u, o, _tr, fresh, live in vis:
            fresh = int(fresh or 0)
            if live and fresh and fresh < last_fresh.get((u, o[:12]), 0):
                violations.append(f"I3 {now - t0:.2f}s 分界倒退 uid={u} {last_fresh[(u, o[:12])]}→{fresh}")
            last_fresh[(u, o[:12])] = max(fresh, last_fresh.get((u, o[:12]), 0))
            for uid, (so, _str, fin, _spk) in state.items():
                if fin and so and so in o:
                    seen_final.add(uid)
        for uid, text in hidden_snapshot.items():
            if any(u == uid for u, *_ in vis) and state.get(uid, ("",))[0] == text:
                violations.append(f"I4 {now - t0:.2f}s 藏起來的第 {uid} 句沒有新字卻回到畫面")

    i = 0
    while clk.t - t0 <= end + 1e-9:
        rel = clk.t - t0
        while i < len(ev) and ev[i][0] <= rel + 1e-9:
            e = ev[i]
            i += 1
            kind = e[1]
            if kind == "catch_up":
                m.catch_up()
                continue
            uid = e[2]
            o, tr, fin, spk = state.get(uid, ("", "", False, "spk_1"))
            if kind == "partial":
                o = e[3]
            elif kind == "final":
                o, fin = e[3], True
                if len(e) > 4:
                    spk = e[4]
            elif kind == "tr":
                tr = e[3]
            elif kind == "pend":  # v3.33：定稿翻到一半的譯文（橘字）
                pend[uid] = e[3]
            elif kind == "trfin":  # 整句翻完：定稿（白字），橘字清掉
                o, tr, fin = e[3], e[4], True
                pend.pop(uid, None)
            state[uid] = (o, tr, fin, spk)
            upsert(uid)
        if auto_clear and clear_at[0] is not None and clk.t >= clear_at[0]:
            clear_at[0] = None
            for u, *_ in visible_rows():
                hidden_snapshot[u] = state.get(u, ("",))[0]
            (m.hide_visible if hasattr(m, "hide_visible") else m.clear_visible)()  # 3.23 是把卡拿掉
            if (m.visible_count() if hasattr(m, "visible_count") else m.rowCount()) > 0:
                clear_at[0] = clk.t + AUTO_CLEAR_S
        # 有新字的卡會被叫回來：從 hidden_snapshot 拿掉
        for u in list(hidden_snapshot):
            if state.get(u, ("",))[0] != hidden_snapshot[u]:
                hidden_snapshot.pop(u)
        m._pace_tick()
        inspect()
        clk.t += 0.05

    missing = sorted(u for u, (o, _tr, fin, _s) in state.items() if fin and len(o) >= 2 and u not in seen_final)
    if missing:
        violations.append(f"F1 定稿沒上過畫面：第 {missing} 句")
    last = max(state)
    lo, ltr, _f, _s = state[last]
    vis = visible_rows()
    if not any(lo in o and (not ltr or ltr in tr) for _u, o, tr, *_ in vis):
        violations.append(f"F2 最後一句（含譯文）不在畫面：{[(u, o[-20:], tr[-12:]) for u, o, tr, *_ in vis]}")
    return violations


def section_model_matrix():
    combos = list(itertools.product((1, 2, 3), (True, False), (True, False), (False, True)))
    total = 0
    for (lines, dwell, merge, ac), (name, script) in itertools.product(combos, SCENARIOS.items()):
        tag = f"{lines}句 停留{'開' if dwell else '關'} 合併{'開' if merge else '關'} 自動消失{'開' if ac else '關'} × {name}"
        try:
            v = run_model(lines, dwell, merge, ac, name, script)
        except Exception as e:  # noqa: BLE001
            v = [f"例外 {type(e).__name__}: {e}"]
        total += 1
        check(f"A {tag}", not v, "; ".join(v[:4]))
    print(f"A 模型矩陣：{total} 種組合×情境")


# ---------------------------------------------------------------- B. 真視窗矩陣
def _walk(root):
    stack = [root]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(n.childItems())


def _halign(node):
    """QQuickText::HAlignment 沒有 Python 轉換器：在 QML 裡算。回傳 Qt.AlignmentFlag 的數值。"""
    from PySide6.QtQml import QQmlEngine, QQmlExpression

    r = QQmlExpression(QQmlEngine.contextForObject(node), node, "horizontalAlignment + 0").evaluate()
    return int(r[0] if isinstance(r, tuple) else r)


def section_qml_matrix(app):
    from app.ui_overlay import create_overlay_engine

    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    cfg.source_language = "en"
    cfg.target_language = "zh-TW"
    cfg.subtitle_mode = False
    cfg.subtitle_auto_clear = False
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def layout():
        for n in _walk(win.contentItem()):
            if n.objectName() == "subtitleList":
                QMetaObject.invokeMethod(n, "forceLayout")
        app.processEvents()

    def cards():
        layout()
        out = []
        for n in _walk(win.contentItem()):
            if n.objectName() == "cardTranslation" and n.isVisible() and str(n.property("text") or ""):
                p = n.mapToItem(win.contentItem(), QPointF(0, 0))
                out.append((n, p.x(), n.width()))
        return out

    def node_visible(name):
        return [n.isVisible() for n in _walk(win.contentItem()) if n.objectName() == name]

    def speaker_pills():
        return [n.isVisible() for n in _walk(win.contentItem())
                if "Text" in n.metaObject().className() and str(n.property("text") or "").startswith("語者 ")]

    long_tr = "這是一句很長的譯文，用來確認卡片在視窗變窄的時候會換行而不是跑到視窗外面去，" * 2
    uid = [100]
    try:
        win.show()
        pump(0.6)
        model = bridge.subtitle_model
        for cinema, lines, orig, spk in itertools.product((False, True), (1, 2, 3), (True, False), (True, False)):
            if bool(bridge._cfg.subtitle_mode) != cinema:
                bridge.toggleSubtitleMode()
                pump(0.5)
            bridge.setQuickMaxVisibleLines(lines)
            if bool(bridge._cfg.show_original) != orig:
                bridge.toggleShowOriginal()
            want_spk = bool(bridge._cfg.subtitle_show_speaker_name if cinema else bridge._cfg.show_speaker_name)
            if want_spk != spk:
                bridge.toggleShowSpeakerName()
            model.clear() if hasattr(model, "clear") else None
            for k in range(4):
                uid[0] += 1
                model.upsert(SubtitleItem(uid[0], "", "en", f"Sentence number {uid[0]} for the matrix test.",
                                          long_tr if k == 3 else f"矩陣測試第 {uid[0]} 句。", True,
                                          speaker_id="spk_1", speaker_name="語者 1", speaker_color="#fff"))
                pump(0.05)
            pump(0.5)
            tag = f"{'電影' if cinema else '一般'} {lines}句 原文{'開' if orig else '關'} 講者{'開' if spk else '關'}"
            cs = cards()
            check(f"B {tag}：看得到的卡 ≤ {lines}", 0 < len(cs) <= lines, len(cs))
            ow = win.contentItem().width()
            check(f"B {tag}：卡片不超出視窗左右", all(x >= -1 and x + w <= ow + 1 for _n, x, w in cs),
                  [(round(x), round(w), round(ow)) for _n, x, w in cs])
            ov = node_visible("cardOriginal")
            check(f"B {tag}：原文行跟著開關（U1）", (any(ov) if orig else not any(ov)), ov)
            pills = speaker_pills()
            check(f"B {tag}：講者名只在一般模式且開著時出現（#10）", (any(pills) if (spk and not cinema) else not any(pills)), pills)
            if cinema:
                check(f"B {tag}：電影模式置中（U24）", all(_halign(n) == int(Qt.AlignmentFlag.AlignHCenter)
                                                     for n, _x, _w in cs), [_halign(n) for n, _x, _w in cs])
    finally:
        try:
            bridge.cleanup()
        except Exception:  # noqa: BLE001
            pass
        win.hide()
        engine.deleteLater()
        app.processEvents()
    return bridge


# ---------------------------------------------------------------- C. 切換來回不改別的設定
GEOMETRY_KEYS = ("window_", "subtitle_window_", "_x", "_y", "_w", "_h", "geometry", "last_",
                 "_screen", "_dpr")  # v3.71.1：存位置時一起存的螢幕名與縮放比例


def section_toggle_roundtrip(app):
    from app.ui_overlay import create_overlay_engine

    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def snap():
        d = dataclasses.asdict(bridge._cfg)
        return {k: v for k, v in d.items() if not any(g in k for g in GEOMETRY_KEYS)}

    toggles = [("toggleSubtitleMode", ()), ("toggleShowOriginal", ()), ("toggleShowSpeakerName", ()),
               ("toggleAutoClear", ()), ("toggleSubtitleToolbarVisible", ())]
    try:
        win.show()
        pump(0.5)
        for mode in (False, True):
            if bool(bridge._cfg.subtitle_mode) != mode:
                bridge.toggleSubtitleMode()
                pump(0.4)
            for name, args in toggles:
                fn = getattr(bridge, name, None)
                if fn is None:
                    continue
                before = snap()
                fn(*args)
                pump(0.3)
                fn(*args)
                pump(0.3)
                after = snap()
                diff = {k: (before[k], after.get(k)) for k in before if before[k] != after.get(k)}
                check(f"C {'電影' if mode else '一般'}模式 {name} 按兩次設定不變", not diff, diff)
            before = snap()
            n = int(bridge._cfg.subtitle_max_visible_lines if mode else bridge._cfg.max_visible_lines)
            bridge.setQuickMaxVisibleLines(1 if n != 1 else 2)
            pump(0.2)
            bridge.setQuickMaxVisibleLines(n)
            pump(0.2)
            after = snap()
            diff = {k: (before[k], after.get(k)) for k in before if before[k] != after.get(k)}
            check(f"C {'電影' if mode else '一般'}模式 句數改了又改回，設定不變", not diff, diff)
    finally:
        try:
            bridge.cleanup()
        except Exception:  # noqa: BLE001
            pass
        win.hide()
        engine.deleteLater()
        app.processEvents()


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    t = time.time()
    section_model_matrix()
    print(f"  {time.time() - t:.1f}s")
    if "--model-only" not in sys.argv:
        section_qml_matrix(app)
        section_toggle_roundtrip(app)
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        return 1
    print("ALL_SETTINGS_MATRIX_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
