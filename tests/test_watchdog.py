"""UI 卡頓看門狗與離線包徽章快取回歸測試。

執行：.\\.venv\\Scripts\\python.exe tests\\test_watchdog.py（約 15 秒；主執行緒會刻意被阻塞兩次）
- 拖曳／縮放視窗（WM_ENTERSIZEMOVE～WM_EXITSIZEMOVE）期間的停頓不記為卡頓
- 真正的卡頓仍會被偵測並寫入 hang log
- 離線包徽章不再每次刷新都掃描磁碟
"""
import ctypes
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

import app.config as cfg_mod  # noqa: E402

_tmp = Path(tempfile.mkdtemp())
cfg_mod.USER_DATA_DIR = _tmp
cfg_mod.CONFIG_PATH = _tmp / "config.json"

import app.diagnostics as dg  # noqa: E402

dg.HANG_LOG = _tmp / "hang.log"

from PySide6.QtQuick import QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


def hangs() -> int:
    return dg.HANG_LOG.read_text(encoding="utf-8").count("UI HANG") if dg.HANG_LOG.exists() else 0


def main() -> int:
    ok = True
    qapp = QApplication(sys.argv)
    import app.ui_overlay as ui
    from app.offline_nmt import OfflineNmtManager

    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    engine, bridge = ui.create_overlay_engine(qapp, cfg)
    win = engine.rootObjects()[0]
    wd = dg.UIHangWatchdog(threshold_s=3.5)
    wd.start()
    bridge.set_watchdog(wd)

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            qapp.processEvents()
            time.sleep(0.01)

    try:
        pump(1.2)
        print("[watchdog]")
        hwnd = int(win.winId())
        send = ctypes.windll.user32.SendMessageW
        send(hwnd, 0x0231, 0, 0)  # WM_ENTERSIZEMOVE：Windows 開始拖曳
        qapp.processEvents()
        time.sleep(4.5)  # 主執行緒停在 Windows 的移動迴圈裡
        send(hwnd, 0x0232, 0, 0)  # WM_EXITSIZEMOVE
        pump(1.5)
        ok &= check("window drag is not logged as a UI hang", hangs() == 0, hangs())
        time.sleep(4.5)  # 真的卡住
        pump(1.5)
        ok &= check("a real 4.5 s freeze is still detected", hangs() == 1, hangs())

        print("[offline pack badge cache]")
        packs = _tmp / "packs"
        (packs / "en_zt" / "model").mkdir(parents=True)
        (packs / "en_zt" / "model" / "model.bin").write_bytes(b"x" * 2_000_000)
        om = OfflineNmtManager(packs)
        bridge.set_offline_manager(om)
        first_mb = om.total_installed_mb()
        bridge.offlinePackBadgeText
        t0 = time.perf_counter()
        for _ in range(200):
            bridge.offlinePackBadgeText
        per_call_ms = (time.perf_counter() - t0) * 1000 / 200
        ok &= check(f"badge refresh is cached ({per_call_ms:.3f} ms/call)", per_call_ms < 0.2, per_call_ms)
        (packs / "en_zt" / "model" / "extra.bin").write_bytes(b"x" * 3_000_000)
        ok &= check("cached size is reused until invalidated", om.total_installed_mb() == first_mb, (first_mb, om.total_installed_mb()))
        om.invalidate_usage_cache()
        ok &= check("after install/delete (invalidate) the size updates", om.total_installed_mb() > first_mb, (first_mb, om.total_installed_mb()))
    finally:
        wd.stop()
        bridge.cleanup()
        del engine
        bridge.deleteLater()
        qapp.processEvents()

    print("ALL_WATCHDOG_CHECKS_PASSED" if ok else "WATCHDOG_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
