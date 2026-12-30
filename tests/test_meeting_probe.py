"""v3.9.0 Teams 會議實測工具（tools/teams_meeting_probe.py）設定隔離測試。

執行：.\\.venv\\Scripts\\python.exe tests\\test_meeting_probe.py
（不需要 Teams、不開 QML、不開音訊裝置：entry.main 與 UIA 掃描器以假物件取代；
「真正的」config.json 放在暫存目錄；探測輸出寫在 tests\\_artifacts\\teams_probe_*，測完刪除）
確認：探測強制開啟的選項與執行中的 cfg.save() 不會寫回使用者真正的 config.json。
"""
import importlib.util
import json
import shutil
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.config as cfg_mod  # noqa: E402

FORCED = {"capture_chat_speaker_names": True, "enable_speaker_diarization": True, "wizard_done": True}
ARTIFACTS = ROOT / "tests" / "_artifacts"


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:200]) if detail and not cond else ''}")
    return bool(cond)


def load_probe():
    spec = importlib.util.spec_from_file_location("teams_meeting_probe", ROOT / "tools" / "teams_meeting_probe.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_real_config(path: Path) -> bytes:
    """寫一份「使用者真正的」設定：三個選項都關閉、目前版本（load 不會因升級而自動存檔）、自訂詞彙。"""
    d = asdict(cfg_mod.AppConfig())
    d.update({k: False for k in FORCED})
    d["glossary"] = {"MYTERM": "我的詞"}
    d["window_x"] = 321
    data = json.dumps(d, ensure_ascii=False, indent=2).encode("utf-8")
    path.write_bytes(data)
    return data


def main() -> int:
    ok = True
    probe = load_probe()
    orig_load = cfg_mod.AppConfig.__dict__["load"]
    orig_dir, orig_path = cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH

    with tempfile.TemporaryDirectory() as tmp:
        real_dir = Path(tmp) / "real"
        real_dir.mkdir()
        real = real_dir / "config.json"

        # --- 1. 可單獨測試的隔離函式
        print("[1] isolate_probe_config")
        fn = getattr(probe, "isolate_probe_config", None)
        ok &= check("probe exposes isolate_probe_config()", callable(fn))
        if callable(fn):
            before = write_real_config(real)
            cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = real_dir, real
            out = Path(tmp) / "probe_out"
            out.mkdir()
            try:
                copy = fn(cfg_mod, out)
                cfg = cfg_mod.AppConfig.load()
                ok &= check("forced values applied to probe cfg", all(getattr(cfg, k) is v for k, v in FORCED.items()),
                            {k: getattr(cfg, k) for k in FORCED})
                ok &= check("user's own settings still used (copied)", cfg.glossary == {"MYTERM": "我的詞"} and cfg.window_x == 321,
                            (cfg.glossary, cfg.window_x))
                cfg.window_x = 999  # 模擬視窗位置存檔
                cfg.save()
                ok &= check("real config.json byte-identical after save", real.read_bytes() == before)
                saved = json.loads(Path(copy).read_text(encoding="utf-8"))
                ok &= check("save went to the probe copy", Path(copy).parent == out and saved.get("window_x") == 999
                            and all(saved.get(k) is True for k in FORCED), saved.get("window_x"))
                # v3.9.0：--audio-mode 也只套在副本
                cfg_mod.AppConfig.load = orig_load
                cfg_mod.CONFIG_PATH = real
                fn(cfg_mod, out, {"audio_mode": "teams_process"})
                cfg2 = cfg_mod.AppConfig.load()
                cfg2.save()
                ok &= check("--audio-mode applied to probe cfg only", cfg2.audio_mode == "teams_process"
                            and json.loads(real.read_text(encoding="utf-8")).get("audio_mode") != "teams_process"
                            and real.read_bytes() == before, cfg2.audio_mode)
                rm = getattr(probe, "remove_probe_config", None)
                if callable(rm):
                    rm(out)
                    ok &= check("remove_probe_config deletes the copy", not (out / "config.json").exists())
            finally:
                cfg_mod.AppConfig.load = orig_load
                cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = orig_dir, orig_path

        # --- 2. 端對端：跑 probe.main()，以假的 entry.main 模擬 app 讀設定後存檔
        print("[2] probe.main() end-to-end (fake entry.main, fake UIA scanner)")
        before = write_real_config(real)
        cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = real_dir, real

        from app import entry
        from app import uia_speakers as U

        class FakeScanner:
            def open(self):
                return False

            def close(self):
                pass

        seen = {}

        def fake_entry_main():
            cfg = cfg_mod.AppConfig.load()
            seen.update({k: getattr(cfg, k) for k in FORCED})
            cfg.window_x = 999  # 模擬 geometry / 自動更新檢查存檔
            cfg.last_update_check = 1.0
            cfg.save()
            return 0

        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        existing = set(ARTIFACTS.glob("teams_probe_*"))
        saved_attrs = (entry.main, U._UiaScanner, sys.argv)
        entry.main, U._UiaScanner = fake_entry_main, FakeScanner
        sys.argv = ["teams_meeting_probe.py", "--seconds", "1"]
        try:
            rc = probe.main()
        finally:
            entry.main, U._UiaScanner, sys.argv = saved_attrs
            cfg_mod.AppConfig.load = orig_load
            cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = orig_dir, orig_path
        new_dirs = set(ARTIFACTS.glob("teams_probe_*")) - existing
        ok &= check("probe.main() returned 0", rc == 0, rc)
        ok &= check("app saw forced values", seen == FORCED, seen)
        after = real.read_bytes()
        ok &= check("real config.json byte-identical after probe run", after == before)
        raw = json.loads(after.decode("utf-8"))
        ok &= check("real config keys unchanged", all(raw.get(k) is False for k in FORCED) and raw.get("window_x") == 321
                    and raw.get("last_update_check") == 0.0, {k: raw.get(k) for k in (*FORCED, "window_x", "last_update_check")})
        ok &= check("probe output keeps no config copy (API key)", not any((d / "config.json").exists() for d in new_dirs),
                    [str(d) for d in new_dirs])
        for d in new_dirs:
            shutil.rmtree(d, ignore_errors=True)

    print("ALL_MEETING_PROBE_CHECKS_PASSED" if ok else "MEETING_PROBE_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
