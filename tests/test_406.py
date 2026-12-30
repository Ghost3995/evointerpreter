# -*- coding: utf-8 -*-
"""v4.0.6：設定檔壞掉時文字不離開這台電腦（#129）、每個模組的紀錄都寫進紀錄檔（#128）。鎖螢幕可跑：不開看得到的視窗、不連網路。

A 設定檔壞掉（五種壞法）→ 預設值、翻譯留在這台電腦、原檔有備份；全新安裝不受影響
B 真的走一次程式開啟的流程：精靈不把翻譯改成智慧自動、主畫面說一次、10 種語言都有
C 紀錄：getLogger(__name__) 的模組也寫進 translator.log，一筆一次，不帶檔名和文件文字
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
TMP = Path(tempfile.mkdtemp(prefix="ei406_"))

from app import config as C, i18n  # noqa: E402

PASSES = 0
FAILS: list = []


def check(name: str, ok: bool, info=None) -> None:
    global PASSES
    if ok:
        PASSES += 1
        print(f"  ok   {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL {name}: {info}")


def _use(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    C.USER_DATA_DIR, C.CONFIG_PATH = folder, folder / "config.json"
    return C.CONFIG_PATH


def section_a():
    print("[A] 設定檔壞掉")
    from app.translator import LiveTranslator

    good = json.dumps({"config_version": C.CONFIG_VERSION, "wizard_done": True, "translator_provider": "offline_nmt", "perf_profile": "custom"})
    kinds = {"寫到一半": good[:60].encode(), "不是設定（清單）": b"[1, 2]", "空的": b"", "全是 0（斷電）": b"\0" * 300, "不是 UTF-8": b"\xff\xfe\xfa{" * 5}
    for name, data in kinds.items():
        p = _use(TMP / f"a_{len(name)}_{len(data)}")
        p.write_bytes(data)
        cfg = C.AppConfig.load()
        check(f"A1 {name}：翻譯留在這台電腦", cfg.translator_provider == "offline_nmt" and LiveTranslator(cfg)._resolve_endpoint(cfg)[0] == "offline", cfg.translator_provider)
        check(f"A2 {name}：語音也在這台電腦辨識", cfg.asr_provider == "local_whisper", cfg.asr_provider)
        check(f"A3 {name}：程式知道要說明", C.settings_broken is True)
        kept = [b.read_bytes() for b in p.parent.glob("config.broken-*.json")]
        check(f"A4 {name}：原檔有備份（空的不用）", kept == ([data] if data else []), kept)
        cfg.save()
        again = C.AppConfig.load()
        check(f"A5 {name}：存檔再開，還是不上網，也不再說壞掉", again.translator_provider == "offline_nmt" and C.settings_broken is False)
    p = _use(TMP / "a_migrate")
    p.write_text(good, encoding="utf-8")
    real = C.cloud_models.current_model
    C.cloud_models.current_model = lambda *a, **k: 1 / 0
    try:
        cfg = C.AppConfig.load()
    finally:
        C.cloud_models.current_model = real
    check("A6 讀得懂但轉換時出錯：一樣留在這台電腦", cfg.translator_provider == "offline_nmt" and C.settings_broken is True)
    p = _use(TMP / "a_fresh")
    check("A7 全新安裝：照舊是智慧自動", C.AppConfig.load().translator_provider == "auto_best" and C.settings_broken is False)
    p.write_text(json.dumps({"config_version": C.CONFIG_VERSION, "translator_provider": "auto_best", "wizard_done": True}), encoding="utf-8")
    check("A8 好的設定檔：使用者選的不動", C.AppConfig.load().translator_provider == "auto_best" and C.settings_broken is False)


_MAIN_CHILD = r"""
import json, logging, sys
from pathlib import Path
from unittest.mock import MagicMock
root, d = Path(sys.argv[1]), Path(sys.argv[2])
sys.path[:0] = [str(root), str(root / "tests")]
from app import config as C
C.USER_DATA_DIR, C.CONFIG_PATH = d, d / "config.json"
import app.diagnostics as D
D.begin_run = lambda *a, **k: {}
D.end_run = lambda *a, **k: None
D.take_failed_update = lambda *a, **k: ""
from app import entry as E, i18n, self_update
from PySide6.QtCore import QTimer
i18n.windows_ui_language = lambda: "ja"
self_update.cleanup = lambda *a, **k: None
E._register_instance_mutex = lambda: None
E.setup_diagnostics = lambda: logging.getLogger("t406")
E.UIHangWatchdog = E.TranslationPipeline = MagicMock()
E._log_first_frame = lambda *a: None
QTimer.singleShot = staticmethod(lambda ms, fn: fn())
bridge, seen = MagicMock(), {}
def overlay(app, cfg, before_qml=None):
    seen["cfg"] = cfg
    i18n.set_language(cfg.ui_language)
    if before_qml:
        before_qml(bridge)
    return MagicMock(), bridge
E.create_overlay_engine = overlay
E.QApplication.exec = lambda self=None: 0
sys.argv = ["x"]
rc = E.main()
cfg = seen["cfg"]
print("RESULT " + json.dumps({"rc": rc, "wizard": [list(c.args) for c in bridge.openFirstRunWizard.call_args_list],
    "told": bridge.notify_settings_broken.call_count, "provider": cfg.translator_provider, "ui": cfg.ui_language, "target": cfg.target_language}))
"""


def _start(folder: Path) -> dict:
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", _MAIN_CHILD, str(ROOT), str(folder)], capture_output=True, text=True, encoding="utf-8",
                       timeout=120, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("RESULT ")), "")
    return json.loads(line[7:]) if line else {"error": (r.stdout + r.stderr)[-500:]}


def section_b():
    print("[B] 開啟時")
    d = TMP / "b"
    d.mkdir()
    (d / "config.json").write_text("{broken", encoding="utf-8")
    got = _start(d)
    check("B1 開得起來、主畫面說一次", got.get("rc") == 0 and got.get("told") == 1, got)
    check("B2 精靈照樣出現，但不當成新安裝", got.get("wizard") == [[False]], got)
    check("B3 介面和目標語言照 Windows 的語言", (got.get("ui"), got.get("target")) == ("ja", "ja"), got)
    check("B4 開好之後翻譯還是留在這台電腦", got.get("provider") == "offline_nmt", got)
    d = TMP / "b_new"
    d.mkdir()
    got = _start(d)
    check("B5 全新安裝：精靈照舊、不說設定檔壞掉", got.get("rc") == 0 and got.get("wizard") == [[True]] and got.get("told") == 0 and got.get("provider") == "auto_best", got)

    # v4.0.7（#130）：精靈按 X 關掉（wizard_done 還是 False），下次開啟再跳精靈
    def _reopen(name: str, provider: str) -> dict:
        folder = TMP / name
        folder.mkdir()
        (folder / "config.json").write_text(json.dumps({"config_version": C.CONFIG_VERSION, "wizard_done": False, "translator_provider": provider}),
                                            encoding="utf-8")
        return _start(folder)

    again = _start(TMP / "b") if (TMP / "b" / "config.json").read_text(encoding="utf-8") != "{broken" else _reopen("b_again", "offline_nmt")
    check("B11 壞掉後按 X 關掉精靈，第二次開啟也不當成新安裝", again.get("wizard") == [[False]] and again.get("provider") == "offline_nmt" and again.get("told") == 0, again)
    got = _reopen("b_own", "offline_nmt")
    check("B12 新安裝按 X 後自己選了離線翻譯：精靈不改它", got.get("wizard") == [[False]], got)
    got = _reopen("b_x", "auto_best")
    check("B13 新安裝按 X、什麼都沒改：下次照樣當成新安裝", got.get("wizard") == [[True]], got)

    from app.first_run_wizard import USAGE_MEETING, apply_wizard_choices

    cfg = C.AppConfig(translator_provider="offline_nmt")
    check("B6 跑完精靈也不會換成智慧自動", apply_wizard_choices(cfg, USAGE_MEETING, "en", "zh-TW", False, None).translator_provider == "offline_nmt")
    check("B7 新安裝跑完精靈是智慧自動", apply_wizard_choices(cfg, USAGE_MEETING, "en", "zh-TW", True, None).translator_provider == "auto_best")

    from PySide6.QtWidgets import QApplication

    from app.ui_overlay import OverlayBridge

    app = QApplication.instance() or QApplication([])
    b = OverlayBridge(C.AppConfig())
    b.notify_settings_broken()
    check("B8 提示列只有「知道了」", b._notice and b._notice[0] == "settings_broken" and b.noticeAction == "" and b.NOTICE_DISMISS["settings_broken"] == "知道了", b._notice)
    keep, texts = i18n.language(), {}
    try:
        for lang in i18n.LANGS:
            i18n.set_language(lang)
            texts[lang] = b.noticeText
    finally:
        i18n.set_language(keep)
    rest = {k: v for k, v in texts.items() if not k.startswith("zh")}
    check("B9 每種語言都翻好", len(rest) == 10 and len(set(rest.values())) == 10 and all("⚙" in v and "設定檔壞掉" not in v for v in rest.values()), texts)
    b.dismissNotice()
    check("B10 按了就收起來", b._notice is None, b._notice)
    b.cleanup()
    b.deleteLater()
    app.processEvents()


_LOG_CHILD = r"""
import logging, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import app.diagnostics as D
d = Path(sys.argv[2])
D.LOGS_DIR, D.LOG_FILE, D.CRASH_NATIVE_LOG, D.HANG_LOG = d, d / "translator.log", d / "crash_native.log", d / "hang.log"
D.setup_diagnostics()
D.setup_diagnostics()
from app import recovery, window_memory
recovery.RecoveryLog(d / "recovery.jsonl").record("stall", "marker-406", 1.5)
window_memory._log.warning("marker-407")
logging.getLogger("tlt.audio").info("marker-408")
logging.getLogger("httpx").warning("marker-409")
logging.shutdown()
"""


def section_c():
    print("[C] 紀錄")
    d = TMP / "logs"
    d.mkdir()
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", _LOG_CHILD, str(ROOT), str(d)], capture_output=True, text=True, encoding="utf-8", timeout=90)
    log = (d / "translator.log").read_text(encoding="utf-8") if (d / "translator.log").exists() else r.stderr[-400:]
    counts = [log.count(f"marker-{n}") for n in (406, 407, 408, 409)]
    check("C1 自動恢復和視窗位置的紀錄寫得進去，每筆一次", counts[:2] == [1, 1], (counts, log[-400:]))
    check("C2 原本就有的照舊，每筆一次；別人的套件不寫", counts[2:] == [1, 0], counts)
    bad, own = [], []
    for p in sorted((ROOT / "app").glob("*.py")):
        src = p.read_text(encoding="utf-8")
        for name in re.findall(r"getLogger\(([^)]*)\)", src):
            if name == "__name__":
                own.append((p.name, src))
            elif name != "name" and not re.match(r"""["'](tlt|app)["'.]""", name):
                bad.append((p.name, name))
    check("C3 每個模組的紀錄都接到檔案", not bad and len(own) >= 10, (bad, len(own)))
    trace = [n for n, src in own if re.search(r"exc_info|_log\.exception", src)]
    check("C4 這次接上的模組不寫整段錯誤內容（可能帶檔名或文件文字）", not trace, trace)


def main() -> int:
    for fn in (section_a, section_b, section_c):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 — 舊版沒有這些，也要算失敗而不是中斷
            import traceback

            traceback.print_exc()
            check(f"{fn.__name__} 跑完", False, repr(exc))
    print(f"\n{PASSES} passed, {len(FAILS)} failed")
    print("ALL_V406_PASSED" if not FAILS else f"V406_FAILED: {FAILS}")
    sys.stdout.flush()
    return 1 if FAILS else 0


if __name__ == "__main__":
    import quick_exit  # 直接結束行程，不跑 DLL 收尾

    rc = main()
    shutil.rmtree(TMP, ignore_errors=True)
    quick_exit.end_process(rc)
