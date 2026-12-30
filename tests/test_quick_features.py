"""語言互換、快速加入專有名詞、詞彙表代號保護、匯出按鈕流程、設定檔容錯。

執行：.\\.venv\\Scripts\\python.exe tests\\test_quick_features.py
"""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.config as cfg_mod  # noqa: E402

_tmp = tempfile.mkdtemp()
cfg_mod.USER_DATA_DIR = Path(_tmp)
cfg_mod.CONFIG_PATH = Path(_tmp) / "config.json"

from PySide6.QtWidgets import QApplication  # noqa: E402


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:200]) if detail and not cond else ''}")
    return bool(cond)


def main() -> int:
    ok = True
    qapp = QApplication.instance() or QApplication(sys.argv)
    import app.ui_overlay as ui
    from app.quick_term import QuickTermDialog, clean_term, join_tokens, tokenize
    from app.translator import protect_terms, restore_terms

    print("[swap languages]")
    bridge = ui.OverlayBridge(cfg_mod.AppConfig())

    def swap_case(src, dst, detected="", last_zh="zh-TW"):
        bridge._cfg.source_language, bridge._cfg.target_language = src, dst
        bridge._cfg.last_zh_target = last_zh
        bridge._detected_lang = detected
        bridge.swapLanguages()
        return bridge._cfg.source_language, bridge._cfg.target_language

    ok &= check("auto→繁中 (nothing detected) => 中文→英文", swap_case("auto", "zh-TW") == ("zh", "en"), swap_case("auto", "zh-TW"))
    ok &= check("auto→繁中 (detected JA) => 中文→日文", swap_case("auto", "zh-TW", "JA") == ("zh", "ja"), swap_case("auto", "zh-TW", "JA"))
    ok &= check("英文→繁中 => 中文→繁中? no: 中文→英文", swap_case("en", "zh-TW") == ("zh", "en"))
    ok &= check("中文→英文 => 英文→繁中 (remembers Traditional)", swap_case("zh", "en", last_zh="zh-TW") == ("en", "zh-TW"))
    ok &= check("中文→英文 => 英文→簡中 when Simplified was last used", swap_case("zh", "en", last_zh="zh-CN") == ("en", "zh-CN"))
    ok &= check("日文→英文 => 英文→日文", swap_case("ja", "en") == ("en", "ja"))
    ok &= check("swap is its own inverse", swap_case(*swap_case("de", "zh-TW")) == ("de", "zh-TW"))

    print("[quick term helpers]")
    toks = tokenize("Please check the EVT build on Wi-Fi 6 and C++ 陳大文")
    ok &= check("tokenizer keeps EVT / Wi-Fi / C++ / CJK chars", {"EVT", "Wi-Fi", "C++", "陳", "大", "文"} <= set(toks), toks)
    ok &= check("consecutive latin words joined with space", join_tokens(["the", "Ghost", "Lab", "team"], [1, 2]) == "Ghost Lab")
    ok &= check("consecutive CJK chars joined without space", join_tokens(["陳", "大", "文", "說"], [0, 1, 2]) == "陳大文")
    ok &= check("selection order follows the sentence", join_tokens(["a", "Ghost", "Lab"], [2, 1]) == "Ghost Lab")
    ok &= check("clean_term strips punctuation/quotes", clean_term("「EVT」，") == "EVT" and clean_term("  Ghost   Lab. ") == "Ghost Lab")

    print("[quick term dialog]")
    saved = {}
    gl = {"EVT": "EVT（工程驗證測試）"}
    dlg = QuickTermDialog(gl, lambda k, v: saved.update({k: v}), original="The pcb and Ghost Lab update", translation="…")
    items = [dlg.lst_tokens.item(i).text() for i in range(dlg.lst_tokens.count())]
    for name in ("Ghost", "Lab"):
        dlg.lst_tokens.item(items.index(name)).setSelected(True)
    ok &= check("clicking chips fills the term", dlg.txt_term.text() == "Ghost Lab", dlg.txt_term.text())
    dlg._save()
    ok &= check("empty translation = keep original", saved == {"Ghost Lab": "Ghost Lab"}, saved)
    saved.clear()
    dlg2 = QuickTermDialog(gl, lambda k, v: saved.update({k: v}), preset_term="evt")
    ok &= check("existing term detected (case-insensitive)", "已在詞彙表" in dlg2.lbl_status.text(), dlg2.lbl_status.text())
    dlg2.txt_value.setText("工程驗證")
    dlg2._save()
    ok &= check("updating keeps the existing key spelling", saved == {"EVT": "工程驗證"}, saved)

    print("[bridge quick add]")
    bridge._add_glossary_term("Zeta", "Zeta 專案")
    ok &= check("term saved to config and persisted", cfg_mod.AppConfig.load().glossary.get("Zeta") == "Zeta 專案")
    ok &= check("status message shown", "已加入專有名詞" in bridge._status_text, bridge._status_text)

    print("[glossary protection]")
    p, m = protect_terms("Zeta and zeta-2 and Zetas", {"Zeta": "Z"})
    ok &= check("whole-word match only (zeta-2 is a different word? no: '-' is a boundary)", p.count("Zxa") == 2 and "Zetas" in p, p)
    out, all_ok = restore_terms("Zxa 與 zx a 與 Zxab", {"Zxa": "Z"})
    ok &= check("restore tolerates spacing/case, not inside longer words", out == "Z 與 Z 與 Zxab" and all_ok, out)

    print("[export button flow]")
    from app import ui_overlay

    trans_dir = Path(_tmp) / "transcripts"
    trans_dir.mkdir(exist_ok=True)
    src = trans_dir / "teams_transcript_20260101_000000.txt"
    src.write_text("[10:00:00] (en) Hello\n-> 你好\n\n[10:00:03] (en) Bye\n-> 再見\n\n", encoding="utf-8")
    dst = Path(_tmp) / "out.srt"
    orig = (ui_overlay.TRANSCRIPTS_DIR, ui_overlay.QFileDialog.getOpenFileName, ui_overlay.QFileDialog.getSaveFileName,
            ui_overlay.QMessageBox.information, ui_overlay.subprocess.Popen)
    shown = []
    try:
        ui_overlay.TRANSCRIPTS_DIR = trans_dir
        ui_overlay.QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (str(src), ""))
        ui_overlay.QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(dst), ""))
        ui_overlay.QMessageBox.information = staticmethod(lambda *a, **k: shown.append(a[2] if len(a) > 2 else ""))
        ui_overlay.subprocess.Popen = lambda *a, **k: None
        drawer = ui_overlay.TranscriptDrawer(cfg_mod.AppConfig())
        drawer._export_subtitles(".srt")
        ok &= check("「匯出 .srt」 button path runs end to end", dst.exists() and "00:00:00,000 -->" in dst.read_text(encoding="utf-8-sig"), shown)
        ok &= check("drawer has quick-add context menu hook", hasattr(drawer, "on_add_term"))
    finally:
        (ui_overlay.TRANSCRIPTS_DIR, ui_overlay.QFileDialog.getOpenFileName, ui_overlay.QFileDialog.getSaveFileName,
         ui_overlay.QMessageBox.information, ui_overlay.subprocess.Popen) = orig

    print("[config robustness]")
    bad_inputs = {
        "garbage": "{not json",
        "empty": "",
        "wrong types": json.dumps({"vad_silence_ms": "fast", "adaptive_split_s": None, "glossary": ["x"], "subtitle_w": "big", "config_version": "x"}),
        "array": "[1,2,3]",
        "unknown keys": json.dumps({"no_such_field": 1, "whisper_model": "small"}),
        "huge numbers": json.dumps({"subtitle_max_visible_lines": 999, "subtitle_overlay_opacity": 50, "subtitle_w": -5}),
    }
    for name, content in bad_inputs.items():
        cfg_mod.CONFIG_PATH.write_text(content, encoding="utf-8")
        try:
            c = cfg_mod.AppConfig.load()
            sane = isinstance(c.glossary, dict) and 1 <= int(c.subtitle_max_visible_lines) <= 3 and 0.0 <= float(c.subtitle_overlay_opacity) <= 1.0
            ok &= check(f"config '{name}' loads without crashing and stays sane", sane, vars(c) if not sane else "")
        except Exception as exc:  # noqa: BLE001
            ok &= check(f"config '{name}' loads without crashing", False, repr(exc))

    print("[config: no silent data loss]")
    cfg_mod.CONFIG_PATH.write_text(json.dumps({
        "config_version": "x", "whisper_model": "large-v3-turbo", "glossary": {"MYTERM": "我的詞"}, "window_x": 777,
        "vad_silence_ms": "fast", "interim_interval_s": "0.9", "font_auto_fit": "yes", "loopback_device_index": "3",
    }), encoding="utf-8")
    c = cfg_mod.AppConfig.load()
    ok &= check("one bad field doesn't wipe the others", c.whisper_model == "large-v3-turbo" and c.glossary.get("MYTERM") == "我的詞" and c.window_x == 777, (c.whisper_model, c.window_x))
    ok &= check("bad int falls back to default type", isinstance(c.vad_silence_ms, int) and c.vad_silence_ms == cfg_mod.AppConfig().vad_silence_ms, repr(c.vad_silence_ms))
    ok &= check("numeric strings / yes are coerced", c.interim_interval_s == 0.9 and c.font_auto_fit is True and c.loopback_device_index == 3, (c.interim_interval_s, c.font_auto_fit, c.loopback_device_index))
    import numpy as np
    from app.vad_asr import FRAME_SAMPLES, UtteranceSegmenter
    seg = UtteranceSegmenter(c)
    seg._speaking = True
    seg.push_frame(np.zeros(FRAME_SAMPLES, np.float32))
    ok &= check("segmenter runs with the repaired config (previously TypeError)", True)
    for old_b in Path(_tmp).glob("config.broken-*.json"):
        old_b.unlink()
    cfg_mod.CONFIG_PATH.write_text('{"whisper_model": "large-v3-turbo", "glossary": {"MYTERM": "x"}', encoding="utf-8")
    c = cfg_mod.AppConfig.load()
    c.save()
    backups = list(Path(_tmp).glob("config.broken-*.json"))
    ok &= check("truncated JSON is backed up before defaults overwrite it", len(backups) == 1 and "MYTERM" in backups[0].read_text(encoding="utf-8"), [b.name for b in backups])
    ok &= check("atomic save leaves no temp file", not list(Path(_tmp).glob("config.json.tmp")) and json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8")))

    # HANDOFF §4 D：Qt 物件依序釋放，避免結束時原生崩潰
    for w in (dlg, dlg2, drawer):
        w.deleteLater()
    bridge.cleanup()
    bridge.deleteLater()
    qapp.processEvents()
    print("ALL_QUICK_FEATURE_CHECKS_PASSED" if ok else "QUICK_FEATURE_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
