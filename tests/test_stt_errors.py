"""雲端 STT 未填金鑰的防呆，以及重複錯誤節流。

執行：.\\.venv\\Scripts\\python.exe tests\\test_stt_errors.py
"""
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.config as cfg_mod  # noqa: E402

_tmp = Path(tempfile.mkdtemp())
cfg_mod.USER_DATA_DIR = _tmp
cfg_mod.CONFIG_PATH = _tmp / "config.json"

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:200]) if detail and not cond else ''}")
    return bool(cond)


def main() -> int:
    ok = True
    qapp = QApplication(sys.argv)
    from app.pipeline import STT_KEY_MISSING_MSG, TranslationPipeline

    print("[pipeline refuses to start without a cloud STT key]")
    cfg = cfg_mod.AppConfig()
    cfg.asr_provider = "openai_compatible_stt"
    cfg.stt_api_key = ""
    pipe = TranslationPipeline(cfg)
    errors, statuses, running = [], [], []
    pipe.error_occurred.connect(errors.append)
    pipe.status_changed.connect(statuses.append)
    pipe.running_changed.connect(running.append)
    prepared = []
    pipe._do_prepare = lambda: prepared.append(1) or True
    t0 = time.monotonic()
    pipe._do_start()
    ok &= check("start refused with a clear message", errors == [STT_KEY_MISSING_MSG] and STT_KEY_MISSING_MSG in statuses, errors)
    ok &= check("no model preparation / running state", not prepared and True not in running and not pipe._running, (prepared, running))
    ok &= check("busy state released", pipe._busy is False)
    ok &= check(f"returns immediately ({(time.monotonic() - t0) * 1000:.0f} ms)", time.monotonic() - t0 < 0.5)

    print("[repeated errors are throttled]")
    errors.clear()
    for _ in range(50):
        try:
            raise RuntimeError("雲端 STT 錯誤 (429)：rate limit")
        except RuntimeError as exc:
            pipe._report_repeated_error("ASR transcribe error", f"語音辨識失敗：{exc}", window_s=0.3)
    ok &= check("50 identical errors -> shown once", len(errors) == 1, len(errors))
    time.sleep(0.35)
    try:
        raise RuntimeError("雲端 STT 錯誤 (429)：rate limit")
    except RuntimeError as exc:
        pipe._report_repeated_error("ASR transcribe error", f"語音辨識失敗：{exc}", window_s=0.3)
    ok &= check("after the window, shown again with the repeat count", len(errors) == 2 and "又發生 49 次" in errors[-1], errors[-1:])
    pipe._report_repeated_error("ASR transcribe error", "語音辨識失敗：另一種錯誤", window_s=0.3)
    ok &= check("a different error is not suppressed", len(errors) == 3)
    pipe.shutdown()

    print("[settings dialog guard]")
    from app.ui_overlay import SettingsDialog

    orig_q = QMessageBox.question
    try:
        for answer, expect_closed, expect_provider in (
            (QMessageBox.StandardButton.Yes, True, "local_whisper"),
            (QMessageBox.StandardButton.No, False, "openai_compatible_stt"),
        ):
            QMessageBox.question = staticmethod(lambda *a, _ans=answer, **k: _ans)
            c = cfg_mod.AppConfig()
            c.asr_provider = "openai_compatible_stt"
            c.stt_api_key = ""
            dlg = SettingsDialog(c)
            dlg.show()
            qapp.processEvents()
            dlg.done(QDialog.DialogCode.Accepted)
            qapp.processEvents()
            closed = not dlg.isVisible()
            prov = dlg.build_updated_config().asr_provider
            ok &= check(f"answer {answer.name}: closed={closed}, provider={prov}", closed == expect_closed and prov == expect_provider, (closed, prov))
            dlg.close()
            dlg.deleteLater()
        QMessageBox.question = staticmethod(lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not ask")))
        c = cfg_mod.AppConfig()
        c.asr_provider = "openai_compatible_stt"
        c.stt_api_key = "gsk_dummy_key_for_test"
        dlg = SettingsDialog(c)
        ok &= check("with a key filled in, no prompt", dlg._stt_settings_ok())
        dlg.deleteLater()
    finally:
        QMessageBox.question = orig_q
    qapp.processEvents()
    print("ALL_STT_ERROR_CHECKS_PASSED" if ok else "STT_ERROR_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
