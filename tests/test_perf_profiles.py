"""電腦等級 Profile、執行緒預算、v11 設定遷移與設定頁保留欄位回歸測試。

執行：.\\.venv\\Scripts\\python.exe tests\\test_perf_profiles.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.config as cfg_mod  # noqa: E402
from app import perf  # noqa: E402
from app.perf import HardwareInfo  # noqa: E402


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


def main() -> int:
    ok = True
    print("[recommend]")
    cases = [
        (HardwareInfo(7.8, 4, 2), "entry"),
        (HardwareInfo(7.8, 8, 4), "entry"),
        (HardwareInfo(15.7, 8, 4), "standard"),
        (HardwareInfo(15.7, 16, 8), "standard"),
        (HardwareInfo(15.7, 12, 6, ["RTX 3050 Laptop GPU"], 4.0), "advanced"),
        (HardwareInfo(31.6, 16, 8, ["RTX 4060"], 8.0), "advanced"),
        (HardwareInfo(31.6, 24, 12, ["RTX 4070 Ti"], 12.0), "flagship"),
        (HardwareInfo(7.8, 8, 4, ["GTX 1650"], 4.0), "advanced"),
        (HardwareInfo(15.7, 8, 4, ["MX450"], 2.0), "standard"),
    ]
    for hw, want in cases:
        got = perf.recommend_profile(hw)
        ok &= check(f"{hw.summary()} -> {want}", got == want, got)

    print("[thread plan]")

    class C:  # minimal cfg stand-in
        def __init__(self, profile, cap=0):
            self.perf_profile, self.cpu_thread_budget = profile, cap

    p = perf.thread_plan(C("entry"), logical=4, physical=2)
    ok &= check("entry 2C/4T: no core reserved on dual-core (Whisper would be 1 thread)", p.budget == 2 and p.whisper_cpu == 2 and min(p.nmt, p.speaker) >= 1, p)
    p = perf.thread_plan(C("entry"), logical=8, physical=4)
    ok &= check("entry 4C/8T: whisper leaves a core for NMT", p.budget == 3 and p.whisper_cpu == 2 and p.speaker == 1, p)
    p = perf.thread_plan(C("standard"), logical=16, physical=8)
    ok &= check("standard 8C/16T: whisper 6, nmt >= 2", p.budget == 7 and p.whisper_cpu == 6 and p.nmt >= 2, p)
    p = perf.thread_plan(C("custom"), logical=32, physical=16)
    ok &= check("custom 16C/32T: whisper capped at 8, nmt 4", p.budget == 15 and p.whisper_cpu == 8 and p.nmt == 4, p)
    p = perf.thread_plan(C("custom", cap=2), logical=32, physical=16)
    ok &= check("user cap 2 respected", p.budget == 2 and p.whisper_cpu == 2 and p.nmt == 1, p)
    p = perf.thread_plan(C("custom", cap=999), logical=32, physical=16)
    ok &= check("user cap clamped to logical", p.budget == 32, p)

    print("[apply_profile]")
    c = cfg_mod.AppConfig()
    changed = perf.apply_profile(c, "entry")
    ok &= check("entry sets base/cpu/no diarization", c.whisper_model == "base" and c.whisper_device == "cpu" and not c.enable_speaker_diarization and c.perf_profile == "entry", changed)
    c2 = cfg_mod.AppConfig()
    perf.apply_profile(c2, "standard")
    # v3.14 tools\cpu_latency_bench.py：沒有顯卡時 small 每段譯文 5～8 秒才出現，base 才能 ≤4 秒
    ok &= check("standard (no GPU) uses base on CPU with diarization", c2.whisper_model == "base" and c2.whisper_device == "cpu"
                and c2.enable_speaker_diarization, c2.whisper_model)
    ok &= check("non-perf fields untouched", c.target_language == "zh-TW" and c.subtitle_overlay_opacity == 0.05)
    ok &= check("unknown profile is a no-op", perf.apply_profile(c, "nope") == [] and c.perf_profile == "entry")

    print("[config migration]")
    with tempfile.TemporaryDirectory() as tmp:
        orig_dir, orig_path = cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH
        cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"
        try:
            fresh = cfg_mod.AppConfig.load()
            ok &= check("fresh install -> perf_profile '' (auto-detect on first run)", fresh.perf_profile == "" and fresh.config_version == cfg_mod.CONFIG_VERSION)
            old = json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8"))
            for k in ("perf_profile", "cpu_thread_budget", "remember_last_source", "last_locked_exe", "sub_tb_show_pause"):
                old.pop(k, None)
            old.update(config_version=10, whisper_model="medium", whisper_compute_type="ultra_low_mem")
            cfg_mod.CONFIG_PATH.write_text(json.dumps(old), encoding="utf-8")
            up = cfg_mod.AppConfig.load()
            ok &= check("v10 upgrade -> 'custom', user values kept", up.perf_profile == "custom" and up.whisper_model == "medium" and up.whisper_compute_type == "ultra_low_mem", (up.perf_profile, up.whisper_model))
            ok &= check("v10 upgrade -> new defaults filled", up.sub_tb_show_pause is True and up.remember_last_source is True and up.config_version == cfg_mod.CONFIG_VERSION)
            saved = json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8"))
            ok &= check("upgrade persisted to disk", saved.get("perf_profile") == "custom" and saved.get("config_version") == cfg_mod.CONFIG_VERSION)

            print("[settings dialog round trip]")
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance() or QApplication(sys.argv)
            from app.ui_overlay import SettingsDialog

            base = cfg_mod.AppConfig()
            base.perf_profile = "custom"
            base.last_locked_exe, base.last_locked_title = "chrome.exe", "Some Video - YouTube"
            base.subtitle_font_px, base.subtitle_font_family = 30, "PMingLiU"
            sd = SettingsDialog(base)
            out = sd.build_updated_config()
            ok &= check("fields the dialog doesn't own survive save", (out.last_locked_exe, out.last_locked_title, out.subtitle_font_px, out.subtitle_font_family) == ("chrome.exe", "Some Video - YouTube", 30, "PMingLiU"))
            sd._select_combo_data(sd.cmb_perf_profile, "flagship")
            sd._on_perf_profile_chosen()
            out = sd.build_updated_config()
            ok &= check("choosing flagship updates widgets -> saved config", out.perf_profile == "flagship" and out.whisper_model == "large-v3-turbo" and out.whisper_compute_type == "float16" and abs(out.interim_interval_s - 0.6) < 1e-6, (out.whisper_model, out.whisper_compute_type, out.interim_interval_s))
            sd.spn_thread_budget.setValue(4)
            out = sd.build_updated_config()
            ok &= check("thread budget saved + label updated", out.cpu_thread_budget == 4 and "可用 4 緒" in sd.lbl_thread_plan.text(), sd.lbl_thread_plan.text())
            ok &= check("still keeps last source after profile change", out.last_locked_exe == "chrome.exe")
            sd.deleteLater()
            app.processEvents()
        finally:
            cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = orig_dir, orig_path

    print("[this machine]")
    hw = perf.detect_hardware()
    print(f"  INFO  {hw.summary()} -> recommend {perf.recommend_profile(hw)}; {perf.thread_plan(C(perf.recommend_profile(hw))).describe()}")
    ok &= check("detection returns sane values", hw.ram_gb > 1 and hw.logical_cores >= hw.physical_cores >= 1)

    print("ALL_PERF_PROFILE_CHECKS_PASSED" if ok else "PERF_PROFILE_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
