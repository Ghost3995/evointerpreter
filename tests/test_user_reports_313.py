"""v3.13 回報的 bug 的回歸測試，不需要解鎖螢幕（offscreen Qt）。

1. 說話者管理視窗：翻譯中每句都會更新句數，過去整張表重建 → 「指定姓名」下拉選單一打開就被關掉；
   預設文字還變成名單第一個（「隱藏成員名單」）。
2. 與會者名單：Discord 等介面字樣（隱藏成員名單、vipp (頻道) 成員名單、正在說話、成員、已靜音、文字（限制級））
   不能當人名；換到別的程式（Discord → YouTube）不沿用舊名單。
3. 字幕匯出：按「匯出 .srt／.ass…」直接開存檔對話框（檔案類型是 .srt／.ass），預設用最新一份逐字稿；
   過去先跳只有 .jsonl／.txt 的開啟對話框，使用者以為存不成字幕。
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
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import app.config as cfg_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="tlt_reports313_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

FAILED: list = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail!r}"))
    if not cond:
        FAILED.append(name)


def pump(app, sec=0.05):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def section_speaker_dialog(app):
    print("[speaker manager: dropdown survives live updates]")
    from PySide6.QtWidgets import QComboBox

    from app.ui_overlay import SpeakerManagerDialog

    roster = ["Ghost", "ghost9527"]

    def prof(n, name="語者 1", sid="spk_1"):
        return {"speaker_id": sid, "display_name": name, "auto_name": "語者 1" if sid == "spk_1" else "語者 2",
                "color": "#4EA3FF", "sample_count": n, "uia_bound_name": "", "custom_name": ""}

    renamed = []
    dlg = SpeakerManagerDialog(lambda s, n: renamed.append((s, n)), lambda: None, lambda: None)
    dlg.show()
    dlg.refresh_data([prof(10)], "Discord", [], roster)
    pump(app)
    combos = [c for c in dlg.findChildren(QComboBox) if c.isVisible()]
    check("one name box per speaker", len(combos) == 1, len(combos))
    cmb = combos[0]
    check("name box starts with the speaker's current name (not the first roster entry)", cmb.currentText() == "語者 1",
          cmb.currentText())
    check("roster offered as choices", [cmb.itemText(i) for i in range(cmb.count())] == roster)

    cmb.showPopup()
    pump(app, 0.2)
    opened = cmb.view().isVisible()
    for n in range(11, 16):  # 翻譯中：每句都更新句數
        dlg.refresh_data([prof(n)], "Discord", [], roster)
        pump(app, 0.02)
    check("dropdown stays open while sentence counts update", opened and cmb.view().isVisible(), (opened, cmb.view().isVisible()))
    same = [c for c in dlg.findChildren(QComboBox) if c.isVisible()]
    check("same name box kept (not rebuilt)", same == [cmb], same)
    check("sentence count still updated", dlg.tbl.item(0, 0).text().endswith("(15句)"), dlg.tbl.item(0, 0).text())

    dlg.refresh_data([prof(16), prof(1, "語者 2", "spk_2")], "Discord", [], roster)  # 新語者出現 → 需要重建
    pump(app)
    check("new speaker while the dropdown is open → rebuild waits", dlg.tbl.rowCount() == 1 and cmb.view().isVisible(),
          dlg.tbl.rowCount())
    cmb.hidePopup()
    pump(app, 0.2)
    check("…and happens right after the dropdown closes", dlg.tbl.rowCount() == 2, dlg.tbl.rowCount())

    boxes = [dlg.tbl.cellWidget(r, 2) for r in range(dlg.tbl.rowCount())]
    boxes[0].setCurrentText("Alice")  # 使用者正在輸入名字
    dlg.refresh_data([prof(17), prof(2, "語者 2", "spk_2")], "Discord", [], roster + ["Bob"])
    pump(app)
    check("typed name kept across updates", boxes[0].currentText() == "Alice", boxes[0].currentText())
    check("new roster names appear in the box", "Bob" in [boxes[1].itemText(i) for i in range(boxes[1].count())])
    dlg.refresh_data([prof(18), prof(3, "語者 2", "spk_2"), prof(1, "語者 3", "spk_3")], "Discord", [], roster)
    pump(app)
    box0 = dlg.tbl.cellWidget(0, 2)
    check("typed name kept even when the table is rebuilt (third speaker)", box0.currentText() == "Alice", box0.currentText())
    dlg.refresh_data([prof(19, "Carol"), prof(3, "語者 2", "spk_2"), prof(1, "語者 3", "spk_3")], "Discord", [], roster)
    pump(app)
    box1 = dlg.tbl.cellWidget(1, 2)
    check("untouched box follows a rename", dlg.tbl.item(0, 1).text() == "Carol" and box1.currentText() == "語者 2",
          (dlg.tbl.item(0, 1).text(), box1.currentText()))
    dlg.close()
    dlg.deleteLater()


def section_roster_filter():
    print("[roster: interface words are not people]")
    from app import uia_speakers as us

    junk = ["隱藏成員名單", "vipp (頻道) 成員名單", "正在說話", "成員", "已靜音", "文字（限制級）", "文字 (有限制的)",
            "Show Member List", "Voice (Locked)", "Members"]
    got = {j: us.clean_person_name(j) for j in junk}
    check("interface words rejected", not any(got.values()), {k: v for k, v in got.items() if v})
    for real in ("Ghost", "ghost9527", "Aaron Chen", "陳小明", "Chen, Alex", "Anna (Guest)"):
        check(f"real name kept: {real}", us.clean_person_name(real) != "", us.clean_person_name(real))

    nodes = [us.UiaNodeInfo(depth=3, name=n, automation_id="", control_type=50007, item_status="", in_roster_zone=True)
             for n in ("隱藏成員名單", "vipp (頻道) 成員名單", "Ghost", "ghost9527", "正在說話", "成員", "已靜音", "文字（限制級）")]
    snap = us.parse_uia_observations("vipp | Discord", "Discord", nodes, source_kind="meeting")
    check("Discord window roster = only the people", snap.roster == ["Ghost", "ghost9527"], snap.roster)

    tracker = us.ChatAppSpeakerMonitor(enabled=False)
    tracker._record_snapshot(us.UiaSpeakerSnapshot(timestamp=1, app_name="Discord", roster=["Ghost", "ghost9527"]))
    tracker._record_snapshot(us.UiaSpeakerSnapshot(timestamp=2, app_name="Discord", roster=["Ken"]))
    check("same program: roster accumulates", tracker.get_latest_info()[2] == ["Ghost", "ghost9527", "Ken"],
          tracker.get_latest_info()[2])
    tracker._record_snapshot(us.UiaSpeakerSnapshot(timestamp=3, app_name="", roster=[]))
    check("no window for a moment: roster kept", len(tracker.get_latest_info()[2]) == 3)
    tracker._record_snapshot(us.UiaSpeakerSnapshot(timestamp=4, app_name="YouTube", source_kind="media_host", media_host="vipp"))
    app_lbl, _, ros = tracker.get_latest_info()
    check("switched to YouTube: Discord names dropped", ros == ["vipp"], (app_lbl, ros))


def section_window_title_speaker():
    """v3.12 錄影時：鎖定視窗後講者名變成目標視窗標題（「tk」、「LunaTranslator」），逐字稿每行標【tk】。"""
    import app.uia_speakers as us

    print("[window title is not a speaker name]")
    for title, app_name in (("tk", "tk"), ("LunaTranslator", "LunaTranslator"), ("文件1 - Word", "Word"),
                            ("Untitled - Notepad", "Notepad"), ("tk", "Chrome")):
        got = us.extract_media_host_from_title(title, app_name)
        check(f"general app title {title!r} ({app_name}) → no speaker", got == "", got)
        snap = us.parse_uia_observations(title, app_name, [], source_kind="general_app")
        check(f"  snapshot media_host empty for {title!r}", snap.media_host == "", snap.media_host)
    for title, app_name, want in (
        ("Trying New Setup - PewDiePie - YouTube - Google Chrome", "YouTube", "PewDiePie"),
        ("【亮哥精選｜郭正亮】@funseeTW @郭正亮頻道 - YouTube - Google Chrome", "YouTube", "郭正亮"),
        ("lecture01.mp4 - VLC media player", "VLC", ""),  # v3.26（#49）：檔名（片名）不是講者
    ):
        got = us.extract_media_host_from_title(title, app_name)
        check(f"media title still gives the host: {want}", got == want, got)


def section_export(app):
    print("[subtitle export: save dialog shows .srt / .ass]")
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    import app.ui_overlay as ui
    from app.config import AppConfig

    tdir = _TMP / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)
    real = (ui.TRANSCRIPTS_DIR, QFileDialog.getOpenFileName, QFileDialog.getSaveFileName, QMessageBox.information,
            QMessageBox.warning, ui.subprocess.Popen)
    ui.TRANSCRIPTS_DIR = tdir
    t0 = 1_700_000_000.0

    def write(name, text, mtime):
        p = tdir / name
        rows = [{"t_start": t0 + i * 3, "t_end": t0 + i * 3 + 2, "original": f"{text} {i}", "translation": f"譯文 {i}",
                 "speaker": "Alex", "language": "en"} for i in range(3)]
        p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
        os.utime(p, (mtime, mtime))
        return p

    old = write("teams_transcript_20261201_090000.jsonl", "old meeting", time.time() - 3600)
    new = write("teams_transcript_20261205_085731.jsonl", "new meeting", time.time())
    opened, saves, infos = [], [], []

    def fake_open(*a, **k):
        opened.append(a)
        return str(old), ""

    save_to = {"path": ""}

    def fake_save(parent, title, default, filt, *a, **k):
        saves.append((title, default, filt))
        return save_to["path"], ""

    QFileDialog.getOpenFileName = staticmethod(fake_open)
    QFileDialog.getSaveFileName = staticmethod(fake_save)
    QMessageBox.information = staticmethod(lambda *a, **k: infos.append(a))
    QMessageBox.warning = staticmethod(lambda *a, **k: infos.append(("warn",) + a))
    ui.subprocess.Popen = lambda *a, **k: None
    try:
        drawer = ui.TranscriptDrawer(AppConfig())
        drawer.show()
        pump(app)
        check("label names the newest transcript", new.name in drawer._lbl_export_src.text(), drawer._lbl_export_src.text())

        save_to["path"] = str(_TMP / "out_srt")  # 沒打副檔名
        drawer._btn_export_srt.click()
        pump(app)
        check("export .srt: no 'open transcript' dialog first", not opened, opened)
        check("export .srt: save dialog lists .srt and suggests a .srt name",
              len(saves) == 1 and "*.srt" in saves[0][2] and "jsonl" not in saves[0][2] and saves[0][1].endswith(".srt")
              and Path(saves[0][1]).stem == new.stem, saves)
        srt = _TMP / "out_srt.srt"
        body = srt.read_text(encoding="utf-8-sig") if srt.exists() else ""
        check("written file is SRT (extension added, cues, newest meeting)",
              body.startswith("1\n") and "-->" in body and "new meeting 0" in body and "譯文 0" in body, body[:200])

        saves.clear()
        save_to["path"] = str(_TMP / "out.ass")
        drawer._btn_export_ass.click()
        pump(app)
        check("export .ass: save dialog lists .ass", len(saves) == 1 and "*.ass" in saves[0][2] and saves[0][1].endswith(".ass"), saves)
        ass = (_TMP / "out.ass").read_text(encoding="utf-8-sig") if (_TMP / "out.ass").exists() else ""
        check("written file is ASS", "[Script Info]" in ass and "Dialogue:" in ass, ass[:200])

        drawer._btn_export_pick.click()  # 改選舊的一場
        pump(app)
        check("'choose transcript' opens the transcript picker", len(opened) == 1)
        check("label shows the chosen transcript", old.name in drawer._lbl_export_src.text(), drawer._lbl_export_src.text())
        saves.clear()
        save_to["path"] = str(_TMP / "old.srt")
        drawer._btn_export_srt.click()
        pump(app)
        body = (_TMP / "old.srt").read_text(encoding="utf-8-sig") if (_TMP / "old.srt").exists() else ""
        check("export uses the chosen transcript", "old meeting 0" in body and Path(saves[0][1]).stem == old.stem, (saves, body[:80]))

        saves.clear()
        save_to["path"] = ""
        drawer._btn_export_srt.click()
        pump(app)
        check("save dialog cancelled → nothing written, no message", len(saves) == 1 and not [i for i in infos if i and i[0] == "warn"])

        for p in tdir.iterdir():
            p.unlink()
        drawer._export_src = None
        infos.clear()
        saves.clear()
        drawer._btn_export_srt.click()
        pump(app)
        check("no transcript yet → explains instead of an empty dialog", not saves and infos, (saves, infos))
        drawer.close()
        drawer.deleteLater()
    finally:
        (ui.TRANSCRIPTS_DIR, QFileDialog.getOpenFileName, QFileDialog.getSaveFileName, QMessageBox.information,
         QMessageBox.warning, ui.subprocess.Popen) = real


def main():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    section_speaker_dialog(app)
    section_roster_filter()
    section_window_title_speaker()
    section_export(app)
    pump(app)
    print("ALL_USER_REPORTS_313_CHECKS_PASSED" if not FAILED else f"SOME_USER_REPORTS_313_CHECKS_FAILED ({len(FAILED)})")
    sys.exit(0 if not FAILED else 1)


if __name__ == "__main__":
    main()
