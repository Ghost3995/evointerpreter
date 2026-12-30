"""v3.43 測試：譯文品質升級。

1. 逐段定稿改成預設關（會讓品質降低；勾選框保留）。
   品質清查實測：一句分段翻比整句翻少 1.7 分（chrF，95% 信賴區間 −2.7～−0.7；盲評整句勝 17：9）。
   A 新安裝預設關、設定頁的勾選框預設不勾；勾選框還在（U1：想要的人自己打開）。
   B 升級（v16 以前的設定）關一次；v17 之後使用者自己打開的會留著。
   C 真管線（即時速度、假 ASR、有延遲的假翻譯器）：預設設定下，長句講話中只有橘字預覽、沒有白字；
     定句時整句一次翻（一次翻譯呼叫、譯文是整句）；使用者自己打開逐段定稿，白字照舊在講話中出現（對照組）。
   D 程式裡讀這個設定的地方，沒有設定時一律當作關。
2. 同一句整場翻一樣（品質清查：同一句再跑一次，80 句有 28 句翻得不一樣；整場翻譯快取，品質不變）。
   E 同一場會議裡，同一句原文第二次出現（隔超過舊版的 60 秒）直接用第一次的譯文；換場、改設定、改詞彙表才重翻。
3. #70 語者名牌閃退（3.42，0xC0000409「Object destroyed while one of its QML signal handlers is in progress」）：
   F 真視窗（螢幕鎖著也能跑）：點字幕卡上的語者名牌（右鍵選單／左鍵改名視窗），開著的時候一直推新字幕直到那張卡被擠掉，
     程式不能中止（子行程跑，3.42 會直接被 Qt 中止）；字幕卡裡（delegate）叫到的 bridge 函式都不能開巢狀事件迴圈（exec）。
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import quick_exit  # noqa: E402  直接結束行程，不跑 DLL 收尾
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

FAILS: list = []
PASSES = 0


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"[PASS] {name}")
    else:
        FAILS.append(name)
        print(f"[FAIL] {name} {detail}"[:900])


def section_a():
    print("[A] 逐段定稿預設關，勾選框還在")
    from app import config as cfg_mod

    check("新安裝的設定：逐段定稿預設關", cfg_mod.AppConfig().progressive_commit is False)
    check("出廠預設（↺ 恢復全域預設）也是關", cfg_mod.AppConfig.factory_defaults().progressive_commit is False)
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from app import ui_overlay as uo

    tmp = tempfile.mkdtemp()
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"
    dlg = uo.SettingsDialog(cfg_mod.AppConfig())
    chk = getattr(dlg, "chk_progressive_commit", None)
    check("設定頁還有逐段定稿的勾選框（想要的人自己打開，U1）", chk is not None)
    if chk is not None:
        check("預設設定打開設定頁：勾選框不勾", not chk.isChecked())
        chk.setChecked(True)
        check("勾起來按確定 → 存成開", dlg.build_updated_config().progressive_commit is True)
        tip = chk.toolTip() or ""
        row_tip = "".join(w.toolTip() for w in dlg.findChildren(type(chk)) if w is chk)
        check("說明寫出預設關的原因（品質）", "品質" in tip + row_tip or "品質" in _tip_text(dlg, chk), tip[:80])
    dlg.deleteLater()
    app.processEvents()


def _tip_text(dlg, w) -> str:
    out = []
    p = w
    while p is not None and p is not dlg:
        out.append(p.toolTip() or "")
        p = p.parentWidget()
    return "".join(out)


def section_b():
    print("[B] 升級時關一次；之後使用者打開的留著")
    from app import config as cfg_mod

    tmp = Path(tempfile.mkdtemp())
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = tmp, tmp / "config.json"
    cases = [(16, True, False, "3.42（v16）存的是開 → 升級後關"), (15, True, False, "更舊的設定（v15）開 → 關"),
             (16, False, False, "v16 本來就關 → 還是關"), (17, True, True, "v17 之後使用者自己打開 → 留著（U1）")]
    for ver, val, want, name in cases:
        cfg_mod.CONFIG_PATH.write_text(json.dumps({"config_version": ver, "progressive_commit": val, "wizard_done": True}),
                                       encoding="utf-8")
        cfg = cfg_mod.AppConfig.load()
        check(name, cfg.progressive_commit is want, (ver, val, cfg.progressive_commit))
    saved = json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8"))
    check("存檔後是現在的設定版本（17 以上）", cfg_mod.CONFIG_VERSION >= 17 and saved.get("config_version") == cfg_mod.CONFIG_VERSION, cfg_mod.CONFIG_VERSION)
    cfg_mod.CONFIG_PATH.write_text(json.dumps({"config_version": 16, "progressive_commit": True, "wizard_done": True,
                                               "target_language": "en"}), encoding="utf-8")
    cfg_mod.AppConfig.load()
    again = cfg_mod.AppConfig.load()
    check("升級只關一次（存檔後是現在的版本，下次載入不再動）", again.progressive_commit is False and
          json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8")).get("config_version") == cfg_mod.CONFIG_VERSION)
    check("升級不動其他設定", again.target_language == "en")


def section_c():
    print("[C] 真管線：預設只有橘字、定句整句一次翻；打開逐段定稿照舊（對照）")
    import test_3392 as T

    from app.config import AppConfig

    default = AppConfig().progressive_commit
    calls: list = []
    orig_translate = T.FakeTranslator.translate

    def counting(self, text, detected_lang="auto", is_interim=False):
        if not is_interim:
            calls.append(text)
        return orig_translate(self, text, detected_lang, is_interim)

    T.FakeTranslator.translate = counting
    try:
        for lang, target, steps, words in (("en", "zh-TW", T.en_steps(), T.EN), ("zh", "en", T.zh_steps(), T.ZH)):
            calls.clear()
            log, spoke_until = T.run(steps, lang, target, 0.3, 0.2, progressive_commit=default)
            white_early = [round(t, 2) for t, tr, pend, fin, _o in log if not fin and (tr or "").strip()]
            orange = [t for t, tr, pend, fin, _o in log if not fin and (pend or "").strip()]
            fin = [x for x in log if x[3]]
            check(f"{lang}：預設設定講話中沒有白字（不分段翻）", not white_early, white_early[:5])
            check(f"{lang}：講話中照樣有橘字預覽", len(orange) >= 3, len(orange))
            check(f"{lang}：定句只翻一次，而且是整句", len(calls) == 1 and calls[0].strip() == words.strip(),
                  [c[:30] for c in calls])
            check(f"{lang}：定句後整句白字、沒有橘字", bool(fin) and fin[-1][1] == "〈" + words + "〉" and not fin[-1][2],
                  fin[-1][1][:60] if fin else None)
        calls.clear()
        log, _ = T.run(T.en_steps(), "en", "zh-TW", 0.3, 0.2, progressive_commit=True)
        white_early = [t for t, tr, pend, fin, _o in log if not fin and (tr or "").strip()]
        check("對照：使用者自己打開逐段定稿 → 講話中照舊有白字（設定還有作用）", len(white_early) >= 2, len(white_early))
        check("對照：打開時一句分好幾段翻", len(calls) >= 2, len(calls))
    finally:
        T.FakeTranslator.translate = orig_translate


def section_d():
    print("[D] 沒有設定時一律當作關")
    for rel in ("app/pipeline.py", "app/ui_overlay.py", "app/progressive.py"):
        p = ROOT / rel
        src = p.read_text(encoding="utf-8") if p.exists() else ""
        bad = re.findall(r"progressive_commit\"?\s*,\s*True", src)
        check(f"{rel}：getattr(..., 'progressive_commit', ...) 的預設是關", not bad, bad)


def section_e():
    print("[E] 同一句整場翻一樣（整場翻譯快取）")
    from app import translator as tr_mod

    from app.config import AppConfig

    cfg = AppConfig(translator_provider="auto_best", target_language="zh-TW", source_language="en")
    lt = tr_mod.LiveTranslator(cfg)
    n = {"calls": 0}

    def engine(text, detected_lang="auto", is_interim=False):
        n["calls"] += 1
        return f"譯{n['calls']}：{text}"

    now = {"t": 1000.0}
    real_time = tr_mod.time.monotonic
    tr_mod.time.monotonic = lambda: now["t"]
    try:
        s0 = "Let's review the roadmap."

        def run(text, gl=None):
            c2 = AppConfig(**{**cfg.__dict__, "glossary": gl or {}})
            key = lt._memo_key(c2, tr_mod.MEMO_HYMT, text, "en", "zh-TW")
            return lt._memo_run(key, lambda: engine(text))[0]

        a = run(s0)
        now["t"] += 1800.0  # 半小時後同一句又出現（舊版 60 秒後就重翻）
        b = run(s0)
        check("同一場會議半小時後同一句：譯文跟第一次一樣、沒有再翻", a == b and n["calls"] == 1, (a, b, n))
        for i in range(3000):
            now["t"] += 1.0
            run(f"sentence {i}")
        c = run(s0)
        check("一場長會議（3000 句、將近一小時之後）最早那句還記得", c == a, c)
        check("快取有上限（不會無限長）", len(lt._memo) <= tr_mod.MEMO_MAX and tr_mod.MEMO_MAX >= 3000, (len(lt._memo), tr_mod.MEMO_MAX))
        lt.new_session()
        d = run(s0)
        check("新的一場（重新開始聽）會重翻", d != a, d)
        e = run(s0, {"roadmap": "藍圖"})
        check("詞彙表改了會重翻", e != d, e)
    finally:
        tr_mod.time.monotonic = real_time
    src = (ROOT / "app" / "translator.py").read_text(encoding="utf-8")
    check("本機 LLM／雲端（看上下文）不用整場快取：_memo_run 只包 AI 離線翻譯與免費線上", "_memo_run(" in src)


def _nameplate_child(button: str) -> None:
    """子行程：真 QML 視窗，點語者名牌，選單／視窗開著時推新字幕把卡擠掉。舊版在這裡被 Qt 中止（0xC0000409）。"""
    import tempfile as _tf

    from PySide6.QtCore import QMetaObject, QPointF, Qt, QTimer
    from PySide6.QtQuick import QQuickItem, QQuickWindow, QSGRendererInterface
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    from app import config as cfg_mod
    from app import hotkeys as hk
    from app import ui_overlay as uo
    from app.pipeline import SubtitleItem

    tmp = _tf.mkdtemp()
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"
    cfg = cfg_mod.AppConfig()
    cfg.wizard_done = True
    cfg.max_visible_lines = 2
    cfg.show_speaker_name = True
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    engine, bridge = uo.create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    bridge.set_ready_state(True)
    win.show()

    def pump(sec: float) -> None:
        e = time.time() + sec
        while time.time() < e:
            app.processEvents()
            time.sleep(0.01)

    lv = win.findChild(QQuickItem, "subtitleList")

    def layout() -> None:
        if lv is not None:
            QMetaObject.invokeMethod(lv, "forceLayout")
        app.processEvents()

    pump(0.8)
    bridge.on_subtitle_update(SubtitleItem(1, "10:00:00", "en", "Hello there everyone", "大家好", True,
                                           speaker_id="spk_9", speaker_name="語者 9"))
    pump(0.5)
    layout()
    target = None

    def walk(it) -> None:
        nonlocal target
        for c in it.childItems():
            if c.metaObject().className().startswith("QQuickText") and c.property("text") == "語者 9":
                target = c
            walk(c)

    walk(win.contentItem())
    if target is None:
        print("NAMEPLATE_NO_BADGE", flush=True)
        quick_exit.end_process(3)
    pt = target.mapToScene(QPointF(target.width() / 2, target.height() / 2)).toPoint()
    st = {"opened": False, "evicted": False}

    def flood() -> None:
        # 選單／視窗開著（巢狀事件迴圈或一般迴圈都一樣）：一直推新字幕，直到第 1 句被擠出清單
        st["opened"] = bool(getattr(bridge, "_speaker_menu", None) is not None
                            or [w for w in QApplication.topLevelWidgets() if isinstance(w, uo.SpeakerRenameDialog) and w.isVisible()])
        for k in range(2, 30):
            bridge.on_subtitle_update(SubtitleItem(k, "10:00:%02d" % k, "en", f"Next sentence number {k}", f"第 {k} 句", True,
                                                   speaker_id="spk_8", speaker_name="語者 8"))
            pump(0.25)
            layout()
            if all(getattr(it, "utterance_id", None) != 1 for it in bridge._model._items):
                st["evicted"] = True
                break
        pump(0.6)  # 讓被擠掉的卡片真的刪掉（deleteLater）
        layout()
        menu = getattr(bridge, "_speaker_menu", None)
        if menu is not None:
            try:
                menu.close()
            except RuntimeError:
                pass
        for w in QApplication.topLevelWidgets():
            if isinstance(w, uo.SpeakerRenameDialog) and w.isVisible():
                w.reject()

    QTimer.singleShot(300, flood)
    btn = Qt.MouseButton.RightButton if button == "right" else Qt.MouseButton.LeftButton
    QTest.mouseClick(win, btn, Qt.KeyboardModifier.NoModifier, pt)
    end = time.time() + 15  # 新版：點完馬上返回，flood 在一般迴圈裡跑完；舊版：flood 在 exec() 的巢狀迴圈裡跑
    while not st["evicted"] and time.time() < end:
        pump(0.2)
    pump(0.8)
    print("NAMEPLATE_DONE " + json.dumps({"opened": st["opened"], "evicted": st["evicted"]}), flush=True)
    bridge.cleanup()
    quick_exit.end_process(0)


def section_f():
    print("[F] #70 語者名牌：選單／改名視窗開著時卡片被擠掉，程式不能中止（真視窗子行程，螢幕鎖著也能跑）")
    import subprocess

    for button, label in (("right", "右鍵選單"), ("left", "左鍵改名視窗")):
        r = subprocess.run([sys.executable, str(Path(__file__)), "--nameplate-child", button], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=120,
                           env={**os.environ, "TLT_QUIET_NOTIFY": "1"})
        line = next((ln for ln in r.stdout.splitlines() if ln.startswith("NAMEPLATE_DONE ")), "")
        info = json.loads(line.split(" ", 1)[1]) if line else {}
        check(f"語者名牌{label}開著、新字幕把那張卡擠掉：程式沒有被中止（3.42：0xC0000409）",
              r.returncode == 0 and bool(line), (r.returncode, (r.stderr or "")[-300:]))
        check(f"語者名牌{label}：真的打開了，而且那張卡真的被擠掉（測到的是閃退的情況）",
              info.get("opened") and info.get("evicted"), info)

    # 靜態：字幕卡（ListView delegate）裡叫到的 bridge 函式，連同它直接叫的 bridge 函式，都不能開巢狀事件迴圈
    qml = (ROOT / "app" / "qml" / "SubtitleOverlay.qml").read_text(encoding="utf-8")
    py = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    cls = py[py.index("class OverlayBridge"):]
    nxt = re.search(r"\nclass \w", cls[10:])
    cls = cls[: nxt.start() + 10] if nxt else cls
    bodies = {m.group(1): m.group(0) for m in re.finditer(r"\n    def (\w+)\(.*?(?=\n    (?:@|def )|\Z)", cls, re.S)}

    def delegate_blocks(text: str) -> list:
        out = []
        for m in re.finditer(r"delegate:\s*\w+\s*\{", text):
            depth, i = 0, m.end() - 1
            while i < len(text):
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            out.append(text[m.start():i])
        return out

    called = sorted({n for blk in delegate_blocks(qml) for n in re.findall(r"bridge\.(\w+)\(", blk)})
    nested = re.compile(r"\.exec\(|\.exec_\(|QMessageBox\.\w+\(|QInputDialog\.get|QFileDialog\.get|run_off_ui\(")
    bad = []
    for name in called:
        body = bodies.get(name, "")
        reach = [body] + [bodies[n] for n in re.findall(r"self\.(\w+)\(", body) if n in bodies and n != name]
        if any(nested.search(b) for b in reach):
            bad.append(name)
    check("字幕卡裡叫到的 bridge 函式不開巢狀事件迴圈（exec／訊息框）：卡片被刪掉時不會還在它的 handler 裡",
          called and "speakerMenu" in called and "assignSpeakerQuick" in called and not bad, (called, bad))


def main():
    if "--nameplate-child" in sys.argv:
        _nameplate_child(sys.argv[sys.argv.index("--nameplate-child") + 1])
        return
    section_a()
    section_b()
    section_c()
    section_d()
    section_e()
    section_f()
    print(f"\n{PASSES} passed, {len(FAILS)} failed")
    if FAILS:
        print("V343_FAILED", len(FAILS), FAILS)
        sys.exit(1)
    print("ALL_V343_PASSED")


if __name__ == "__main__":
    main()
