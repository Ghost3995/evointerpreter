"""v3.11 語者合併回歸測試。

執行：.\\.venv\\Scripts\\python.exe tests\\test_speaker_merge.py
- 聲紋叢集（合成聲紋向量）：手動合併（句數、範例、名字繼承、別名鏈、麥克風不可併）、
  Teams 字幕同名自動合併（聲音相近一次就併；聲音差很多要第二次同名證據；視窗標題推測的名字不算）、
  不同名字的兩人聲音再像也不併、沒有名字時聲音收斂自動合併（句數不足不併）、改成已有的名字＝合併、
  保留較早出現的語者、合併後新句子歸到合併後的語者
- pipeline：合併／改名事件訊號、逐字稿 jsonl 記錄，匯出字幕套用最後的名字（含改名，過去匯出不會更新）
- 介面：字幕卡（含歷史快取）改成合併後的名稱與顏色；語者管理視窗第二次開啟後仍會更新（過去停在第一次的內容）；
  「合併到…」選單；右鍵字幕卡上的語者徽章跳出「改名／與…合併」選單（不再落到「加入專有名詞」）；英文介面
"""
from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

import numpy as np  # noqa: E402

import app.config as cfg_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="tlt_spkmerge_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

from app import speaker_id as sid_mod  # noqa: E402
from app.speaker_id import SpeakerRegistry  # noqa: E402

ok = True
RNG = np.random.default_rng(7)
DIM = 192


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    ok &= bool(cond)
    return bool(cond)


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return (v / np.linalg.norm(v)).astype(np.float32)


def voice():
    """一位講者的「真實聲紋方向」。"""
    return unit(RNG.standard_normal(DIM))


def sample(base, noise=0.55):
    """同一人的一句話：真實方向＋雜訊（與 base 的 cos 約 0.85）。"""
    return unit(base + noise * unit(RNG.standard_normal(DIM)))


def blend(a, b, t):
    return unit((1 - t) * a + t * b)


def at_angle(a, b, deg, noise=0.03):
    """在 a、b 張成的平面上、與 a 夾 deg 度的聲紋（cos = cos(deg)），加少量雜訊。"""
    u = unit(b - float(np.dot(a, b)) * a)
    r = np.radians(deg)
    return unit(np.cos(r) * a + np.sin(r) * u + noise * unit(RNG.standard_normal(DIM)))


class FakeEncoder:
    def embed(self, audio, strip_silence=True):
        return None


AUDIO_2S = np.zeros(32000, dtype=np.float32)


def say(reg, emb, name="", src="", dur=AUDIO_2S):
    return reg.identify_utterance(dur, "system_loopback", uia_name=name, uia_source=src, emb_hint=emb)


def section_registry():
    print("[registry]")
    if not hasattr(SpeakerRegistry, "merge_speakers"):
        check("SpeakerRegistry has merge support", False, "no merge_speakers()")
        return
    a, b, c = voice(), voice(), voice()
    reg = SpeakerRegistry(FakeEncoder())
    ida = say(reg, sample(a))[0]
    for _ in range(3):
        say(reg, sample(a))
    idb = say(reg, sample(b))[0]
    say(reg, sample(b))
    check("distinct voices -> two speakers", ida != idb and len(reg.list_profiles()) == 2, reg.list_profiles())
    reg.assign_custom_name(idb, "Bob")
    before = {p["speaker_id"]: p for p in reg.list_profiles()}
    res = reg.merge_speakers(idb, ida)
    after = reg.list_profiles()
    check("manual merge: one speaker left, sample counts summed",
          res is not None and len(after) == 1 and after[0]["sample_count"] == before[ida]["sample_count"] + before[idb]["sample_count"], after)
    check("manual merge: target keeps its id/color, inherits the name it lacked",
          res == (ida, "Bob", before[ida]["color"]) and after[0]["display_name"] == "Bob", res)
    ev = reg.take_merge_events()
    check("merge event emitted once (src, dst, reason manual)", len(ev) == 1 and ev[0][:2] == (idb, ida) and ev[0][4] == "manual"
          and reg.take_merge_events() == [], ev)
    check("alias: old id resolves to the merged speaker", reg.resolve_id(idb) == ida)
    check("rename through an old (merged) id renames the merged speaker", reg.assign_custom_name(idb, "Bob Lee") == "Bob Lee"
          and reg.list_profiles()[0]["display_name"] == "Bob Lee")
    check("merge with itself / unknown -> None", reg.merge_speakers(ida, ida) is None and reg.merge_speakers("spk_99", ida) is None)
    idx = say(reg, sample(b))[0]
    check("after merge, a new sentence of the merged voice goes to the merged speaker", idx == ida, idx)
    mic = reg.identify_utterance(AUDIO_2S, "microphone")[0]
    check("mic (me) can never be merged", reg.merge_speakers(mic, ida) is None and reg.merge_speakers(ida, mic) is None)

    # 鏈狀別名：c 併入 b、b 併入 a → c 指向 a
    reg = SpeakerRegistry(FakeEncoder())
    i1 = say(reg, sample(a))[0]
    i2 = say(reg, sample(b))[0]
    i3 = say(reg, sample(c))[0]
    reg.merge_speakers(i3, i2)
    reg.merge_speakers(i2, i1)
    check("chained merges resolve to the final speaker", reg.resolve_id(i3) == i1 and len(reg.list_profiles()) == 1)

    print("[auto merge: same Teams name]")
    # 聲音相近（同一人前期被拆開）＋字幕同名一次 → 立即合併
    reg = SpeakerRegistry(FakeEncoder())
    ia = say(reg, sample(a), "Alice Chen", "live_captions")[0]
    for _ in range(2):
        say(reg, sample(a), "Alice Chen", "live_captions")
    saved = sid_mod.NAME_MERGE_MIN_SIM
    ib = say(reg, at_angle(a, b, 66))[0]  # cos≈0.41：低於配對門檻 0.45 → 被拆成新語者，但高於同名合併下限 0.30
    if ib == ia:
        check("setup: second cluster created", False, "near voice matched the first cluster")
    else:
        got = say(reg, at_angle(a, b, 66), "Alice Chen", "live_captions")
        profs = reg.list_profiles()
        check("same name + similar voice -> merged on the first caption", got[0] == ia and len(profs) == 1, profs)
        ev = reg.take_merge_events()
        check("kept the older speaker (its color and number)", ev and ev[-1][1] == ia and ev[-1][4] == "same_name", ev)
    sid_mod.NAME_MERGE_MIN_SIM = saved

    # 聲音差很多：一次同名不併（可能字幕配錯），第二次才併
    reg = SpeakerRegistry(FakeEncoder())
    ia = say(reg, sample(a), "Alice Chen", "live_captions")[0]
    ib = say(reg, sample(b))[0]
    say(reg, sample(b), "Alice Chen", "live_captions")
    n1 = len(reg.list_profiles())
    say(reg, sample(b), "Alice Chen", "live_captions")
    n2 = len(reg.list_profiles())
    check("same name but very different voice: not merged on one caption, merged on the second", n1 == 2 and n2 == 1, (n1, n2))

    # 視窗標題推測（chat_peer）不算證據
    reg = SpeakerRegistry(FakeEncoder())
    say(reg, sample(a), "Alice Chen", "live_captions")
    say(reg, sample(b))
    for _ in range(3):
        say(reg, sample(b), "Alice Chen", "chat_peer")
    check("window-title guesses (chat_peer) never trigger a merge", len(reg.list_profiles()) == 2, reg.list_profiles())

    # AMI 實測找到的問題：字幕偶爾配錯人，講很多話的人累積幾次錯名字不能被併進別人
    reg = SpeakerRegistry(FakeEncoder())
    say(reg, sample(a), "Alice Chen", "live_captions")
    for _ in range(3):
        say(reg, sample(a), "Alice Chen", "live_captions")
    for _ in range(8):
        say(reg, sample(b), "Bob Wu", "live_captions")
    for _ in range(3):
        say(reg, sample(b), "Alice Chen", "live_captions")  # 配錯的字幕
    check("occasional wrong caption names never merge an established speaker into someone else",
          sorted(p["display_name"] for p in reg.list_profiles()) == ["Alice Chen", "Bob Wu"], reg.list_profiles())
    reg = SpeakerRegistry(FakeEncoder())
    say(reg, sample(a), "Alice Chen", "live_captions")
    ib = say(reg, sample(b))[0]
    for _ in range(2):
        say(reg, sample(b), "Bob Wu", "live_captions")
    say(reg, sample(b), "Alice Chen", "live_captions")
    say(reg, sample(b), "Alice Chen", "live_captions")
    check("a split speaker whose captions are mostly another name is not merged (no majority)", len(reg.list_profiles()) == 2,
          reg.list_profiles())

    # 使用者手動指定成別人的不併
    reg = SpeakerRegistry(FakeEncoder())
    say(reg, sample(a), "Alice Chen", "live_captions")
    ib = say(reg, sample(b))[0]
    reg.assign_custom_name(ib, "Bob")
    for _ in range(3):
        say(reg, sample(b), "Alice Chen", "live_captions")
    check("a speaker the user named differently is never auto-merged by caption", len(reg.list_profiles()) == 2, reg.list_profiles())

    print("[auto merge: voice convergence]")
    reg = SpeakerRegistry(FakeEncoder())
    ia = say(reg, sample(a))[0]
    for _ in range(3):
        say(reg, sample(a))
    # 同一人換了收音情況：先被拆成新語者，之後越講越像 → 中心收斂後合併
    def drift_scenario(name_a="", name_b=""):
        reg = SpeakerRegistry(FakeEncoder())
        ia = say(reg, at_angle(a, b, 0), name_a, "live_captions" if name_a else "")[0]
        for _ in range(3):
            say(reg, at_angle(a, b, 0))
        ib = say(reg, at_angle(a, b, 66))[0]
        if name_b:
            reg.assign_custom_name(ib, name_b)
        crosses = []
        for deg in (45, 40, 35, 30, 30, 30, 30, 30):
            say(reg, at_angle(a, b, deg))
            pa, pb = reg._profiles.get(ia), reg._profiles.get(ib)
            if pa is not None and pb is not None:
                crosses.append(round(pa.cross_similarity(pb), 2))
        return reg, ia, ib, crosses

    reg, ia, ib, crosses = drift_scenario()
    ev = reg.take_merge_events()
    check("drifted voice first split, then auto-merged when centroids converge",
          ib != ia and len(reg.list_profiles()) == 1 and ev and ev[-1][:2] == (ib, ia) and str(ev[-1][4]).startswith("voice "), (crosses, ev))
    check("voice merge waits until the centroids are close (not on the first sentences)", len(crosses) >= 2, crosses)

    reg = SpeakerRegistry(FakeEncoder())
    ia = say(reg, sample(a))[0]
    for _ in range(2):
        say(reg, sample(a))
    ib = say(reg, sample(b))[0]
    for _ in range(5):
        say(reg, sample(b))
    check("two genuinely different voices are never voice-merged", len(reg.list_profiles()) == 2, reg.list_profiles())

    reg, ia, ib, crosses = drift_scenario("Alice", "Bob")
    names = sorted(p["display_name"] for p in reg.list_profiles())
    check("same converging voices but different names are never voice-merged", names == ["Alice", "Bob"] and max(crosses) >= sid_mod.VOICE_MERGE_SIM,
          (names, crosses))

    print("[auto merge: stale one-off speakers]")
    # AMI 實測：4 人會議常衝到 12 位語者，多出的是只有一兩句（短句／兩人同時講）的假語者
    def stale_scenario(tiny_emb, name="", src=""):
        reg = SpeakerRegistry(FakeEncoder())
        ia = say(reg, at_angle(a, b, 0))[0]
        for _ in range(3):
            say(reg, at_angle(a, b, 0))
        say(reg, sample(c, 0.2))
        for _ in range(3):
            say(reg, sample(c, 0.2))
        it = say(reg, tiny_emb, name, src)[0]
        counts = []
        for k in range(sid_mod.SMALL_STALE_UTTS + 1):
            say(reg, at_angle(a, b, 0) if k % 2 else sample(c, 0.2))
            counts.append(len(reg.list_profiles()))
        return reg, ia, it, counts

    reg, ia, it, counts = stale_scenario(at_angle(a, b, 68))  # cos≈0.37：低於配對門檻、但最像 A
    ev = reg.take_merge_events()
    check("a one-off speaker that never comes back is absorbed into the closest voice (only after it goes stale)",
          counts[0] == 3 and counts[-1] == 2 and ev and ev[-1][:2] == (it, ia) and str(ev[-1][4]).startswith("small")
          and reg.resolve_id(it) == ia, (counts, ev))
    reg, ia, it, counts = stale_scenario(at_angle(a, b, 68), "Dana Lin", "live_captions")
    check("a one-off speaker with a Teams name is kept", counts[-1] == 3, counts)
    reg, ia, it, counts = stale_scenario(unit(RNG.standard_normal(DIM)))
    check("a one-off speaker unlike anyone is kept", counts[-1] == 3, counts)
    saved = sid_mod.SMALL_ABSORB_SIM
    sid_mod.SMALL_ABSORB_SIM = None
    reg, ia, it, counts = stale_scenario(at_angle(a, b, 68))
    sid_mod.SMALL_ABSORB_SIM = saved
    check("absorption can be switched off (SMALL_ABSORB_SIM = None)", counts[-1] == 3, counts)

    print("[rename to an existing name]")
    reg = SpeakerRegistry(FakeEncoder())
    ia = say(reg, sample(a))[0]
    ib = say(reg, sample(b))[0]
    reg.assign_custom_name(ia, "Carol")
    out = reg.assign_custom_name(ib, "carol")
    ev = reg.take_merge_events()
    check("renaming to another speaker's name merges them (case-insensitive)", out == "carol" and len(reg.list_profiles()) == 1
          and ev and ev[0][:2] == (ib, ia) and ev[0][4] == "renamed_same", (out, ev))
    reg = SpeakerRegistry(FakeEncoder())
    ia = say(reg, sample(a))[0]
    ib = say(reg, sample(b))[0]
    reg.assign_custom_name(ib, "Dave")
    check("renaming to a new name does not merge", len(reg.list_profiles()) == 2 and reg.take_merge_events() == [])


def section_pipeline():
    print("[pipeline + transcript export]")
    import app.pipeline as pl
    from app import subtitle_export

    cfg = cfg_mod.AppConfig()
    cfg.auto_save_transcript = True
    p = pl.TranslationPipeline(cfg)
    merged, renamed = [], []
    p.speakers_merged.connect(lambda *a: merged.append(a))
    p.speaker_renamed.connect(lambda *a: renamed.append(a))
    if not hasattr(p, "merge_speaker"):
        check("pipeline.merge_speaker exists", False)
        p.shutdown()
        return
    jsonl = _TMP / "t.jsonl"
    jsonl.write_text("", encoding="utf-8")
    p._session_jsonl = jsonl
    a, b = voice(), voice()
    reg = p._speaker_registry
    ia = say(reg, sample(a))[0]
    ib = say(reg, sample(b))[0]
    t0 = time.time()
    for i, (spk, name) in enumerate([(ia, "語者 1"), (ib, "語者 2"), (ia, "語者 1")]):
        item = pl.SubtitleItem(utterance_id=i + 1, timestamp="10:00:00", language="en", original=f"line {i}", translation=f"譯 {i}",
                               is_final=True, speaker_id=spk, speaker_name=name, t_start=t0 + i * 3, t_end=t0 + i * 3 + 2)
        p._append_transcript_file(item)
    p.rename_speaker(ia, "Alice")
    p.merge_speaker(ib, ia)
    check("merge emits speakers_merged(src, dst, name, color)", merged and merged[-1][:3] == (ib, ia, "Alice"), merged)
    check("rename emits speaker_renamed", renamed and renamed[-1] == (ia, "Alice"), renamed)
    recs = [json.loads(x) for x in jsonl.read_text(encoding="utf-8").splitlines() if x.strip()]
    check("transcript jsonl records speaker_id and speaker events", all("speaker_id" in r for r in recs if "original" in r)
          and sum(1 for r in recs if r.get("event") == "speaker") == 2, recs)
    entries = subtitle_export._load_jsonl(jsonl)
    check("exported subtitles use the final name for renamed and merged speakers", [e.speaker for e in entries] == ["Alice"] * 3,
          [e.speaker for e in entries])
    # 舊格式（沒有 speaker_id）照舊
    old = _TMP / "old.jsonl"
    old.write_text(json.dumps({"t_start": t0, "t_end": t0 + 1, "speaker": "語者 3", "original": "x", "translation": "y"}) + "\n", encoding="utf-8")
    check("old transcripts without speaker ids still export", [e.speaker for e in subtitle_export._load_jsonl(old)] == ["語者 3"])
    p.shutdown()


def _screen_locked():
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq LogonUI.exe", "/NH"], capture_output=True, text=True, timeout=10).stdout
        return "LogonUI.exe" in out
    except Exception:
        return False


def _badge_right_click(app, lang, two):
    from PySide6.QtCore import QMetaObject, QPointF, Qt, QTimer
    from PySide6.QtTest import QTest

    from app import config as cfg_mod, i18n
    from app.pipeline import SubtitleItem
    from app.ui_overlay import create_overlay_engine

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    cfg.show_speaker_name = True
    cfg.ui_language = lang
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    try:
        pump(0.6)
        bridge.set_speakers_info(two)
        for i, (s_id, nm) in enumerate([("spk_1", "Alice"), ("spk_2", "語者 2")]):
            bridge.on_subtitle_update(SubtitleItem(utterance_id=i + 1, timestamp="10:00:00", language="en", original=f"Hello number {i}",
                                                   translation=f"哈囉 {i}", is_final=True, speaker_id=s_id, speaker_name=nm,
                                                   speaker_color="#3CE396"))
        pump(0.6)
        # v3.73：螢幕關著時（鎖著一陣子後）Qt 不畫、ListView 不會自己排版 → 卡片沒產生。forceLayout() 直接排（鎖螢幕也能跑）
        from PySide6.QtQuick import QQuickItem

        for lv in win.findChildren(QQuickItem, "subtitleList"):
            QMetaObject.invokeMethod(lv, "forceLayout")
        pump(0.3)
        target = None

        def walk(it):
            nonlocal target
            for c in it.childItems():
                if c.metaObject().className().startswith("QQuickText") and c.property("text") == i18n.t("語者 2") and c.isVisible():
                    target = c
                walk(c)

        walk(win.contentItem())
        if target is None:
            check(f"[{lang}] speaker badge visible on the card", False,
                  "Windows is locked (LogonUI running): QML does not render, unlock and rerun" if _screen_locked() else "")
            return
        pt = target.mapToScene(QPointF(target.width() / 2, target.height() / 2)).toPoint()
        seen = {}

        def grab():
            menu = getattr(bridge, "_speaker_menu", None)
            if menu is not None:
                seen["top"] = [a.text() for a in menu.actions()]
                subs = [a.menu() for a in menu.actions() if a.menu() is not None]
                seen["sub"] = [a.text() for a in subs[0].actions()] if subs else []
                menu.close()

        QTimer.singleShot(250, grab)
        QTest.mouseClick(win, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, pt)
        pump(0.5)
        if lang == "zh":
            check("right-click badge: menu with rename + 'merge with…' listing the other speaker",
                  seen.get("top", [None])[0] == "✏️ 改名…" and any("與…合併" in t for t in seen.get("top", [])) and seen.get("sub") == ["Alice（3 句）"], seen)
        else:
            check("right-click badge menu is English in English UI", seen.get("top", [None])[0] == "✏️ Rename…"
                  and any("Merge" in t for t in seen.get("top", [])) and seen.get("sub") == ["Alice (3 sentences)"], seen)
        # 合併後：字幕卡改名、語者清單少一位、紀錄面板多一行說明（不回頭改舊紀錄）
        bridge.on_speakers_merged("spk_2", "spk_1", "Alice", "#4EA3FF")
        pump(0.3)
        m = bridge.subtitle_model
        names = [m.data(m.index(r, 0), m.SpeakerNameRole) for r in range(m.rowCount())]
        note = "（「語者 2」已併入「Alice」）" if lang == "zh" else "(“Speaker 2” was merged into “Alice”)"
        drawer_text = bridge._drawer._editor.toPlainText()
        check(f"[{lang}] after merge: cards renamed, speaker list shrinks, history gets a note",
              set(names) == {"Alice"} and [p["speaker_id"] for p in bridge._speakers_info] == ["spk_1"]
              and note in drawer_text and f"【{i18n.t('語者 2')}】" in drawer_text, (names, bridge._speakers_info, drawer_text[-200:]))
    finally:
        bridge.cleanup()
        win.hide()
        win = None
        pump(0.2)
        engine = None
        bridge.deleteLater()
        app.processEvents()
        bridge = None
        gc.collect()


def section_ui():
    print("[UI]")
    from PySide6.QtCore import QPointF, Qt, QTimer
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QTableWidget

    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication.instance() or QApplication(sys.argv)
    from app import i18n
    from app.pipeline import SubtitleItem
    from app.ui_overlay import SpeakerManagerDialog, SubtitleListModel, create_overlay_engine

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    m = SubtitleListModel(max_items=2)
    for i, (s_id, nm, col) in enumerate([("spk_1", "語者 1", "#111111"), ("spk_2", "語者 2", "#222222"), ("spk_2", "語者 2", "#222222"), ("spk_1", "語者 1", "#111111")]):
        m.upsert(SubtitleItem(utterance_id=i + 1, timestamp="", language="en", original=f"o{i}", translation=f"t{i}", is_final=True,
                              speaker_id=s_id, speaker_name=nm, speaker_color=col))
    if not hasattr(m, "reassign_speaker"):
        check("model.reassign_speaker exists", False)
    else:
        m.reassign_speaker("spk_2", "spk_1", "Alice", "#111111")
        m.set_max_items(4)
        rows = [(it.speaker_id, it.speaker_name, it.speaker_color) for it in m._items]
        check("cards (incl. history beyond the visible rows) show the merged speaker", rows == [("spk_1", "Alice", "#111111")] * 4, rows)

    profiles = [{"speaker_id": "spk_1", "display_name": "Alice", "auto_name": "語者 1", "color": "#4EA3FF", "sample_count": 3, "uia_bound_name": "", "custom_name": ""}]
    merges = []
    try:
        dlg = SpeakerManagerDialog(lambda *a: None, lambda: None, lambda: None, on_merge=lambda s, d: merges.append((s, d)))
    except TypeError:
        dlg = SpeakerManagerDialog(lambda *a: None, lambda: None, lambda: None)
    dlg.show()
    dlg.refresh_data(profiles, "", [], [])
    pump(0.1)
    dlg.apply_theme("obsidian_studio", 13)  # 第二次開啟（openSpeakerManager 的 else 分支）
    two = profiles + [{"speaker_id": "spk_2", "display_name": "語者 2", "auto_name": "語者 2", "color": "#3CE396", "sample_count": 2, "uia_bound_name": "", "custom_name": ""}]
    dlg.refresh_data(two, "", [], [])
    pump(0.1)
    shown = [t for t in dlg.findChildren(QTableWidget) if t.isVisible()]
    check("speaker manager reopened: the visible table updates (2 rows)", len(shown) == 1 and shown[0].rowCount() == 2,
          [(t.rowCount(), t.isVisible()) for t in dlg.findChildren(QTableWidget)])
    if hasattr(dlg, "_show_merge_menu"):
        def pick():
            menu = app.activePopupWidget()
            acts = [a for a in menu.actions()] if menu else []
            pick.texts = [a.text() for a in acts]
            if acts:
                acts[0].trigger()
            if menu:
                menu.close()
        pick.texts = []
        QTimer.singleShot(150, pick)
        dlg._show_merge_menu("spk_2", dlg)
        pump(0.2)
        check("manager 'merge into…' menu lists the other speaker and merges", pick.texts == ["Alice（3 句）"] and merges == [("spk_2", "spk_1")],
              (pick.texts, merges))
    else:
        check("manager has a merge menu", False)
    dlg.close()
    dlg.deleteLater()
    pump(0.1)

    # 右鍵字幕卡上的語者徽章（真的 QML、真的滑鼠事件）
    for lang in ("zh", "en"):
        _badge_right_click(app, lang, two)
    i18n.set_language("zh")


def main():
    t0 = time.time()
    section_registry()
    section_pipeline()
    section_ui()
    print(f"({time.time() - t0:.1f}s)")
    print("ALL_SPEAKER_MERGE_CHECKS_PASSED" if ok else "SOME_SPEAKER_MERGE_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
