"""v3.20 健檢：安裝後 `--self-test` 的顯示卡檢查不能跟程式自己的背景準備搶顯示卡。

執行：.\\.venv\\Scripts\\python.exe tests\\test_health_320.py
- 3.19 安裝後自我檢查寫「CPU int8 OK（CUDA 子行程退出碼 3221225477）」，3.12／3.14 是「CUDA float16 OK」。
  原因：自我檢查先建 QML 引擎＋bridge（背景開始準備：Whisper 載到顯示卡、Hy-MT3 用 CUDA 啟動），
  再叫子行程探測 → 兩邊同時初始化 CUDA → 0xC0000005。開發版實測：舊順序失敗、探測移到最前面連兩次 CUDA OK。
- 右下角通知的來源寫「Python」→ 建立視窗前設定 AppUserModelID（跟捷徑同一個）；
  自我檢查與自動測試不跳通知（TLT_QUIET_NOTIFY=1）——那則「快捷鍵無法使用」就是開發測試跳出來的。
- 這裡檢查程式順序（真的跑一次要 30 秒以上，而且要顯示卡；發版前用 `launcher.py --self-test` 看 repo 裡的 self_test.log）。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ok = True


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    ok &= bool(cond)


def _call_lines(fn: ast.FunctionDef, name: str) -> list[int]:
    out = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            f = node.func
            called = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
            if called == name:
                out.append(node.lineno)
    return out


def section_notify():
    print("[右下角通知]")
    import os

    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app import ui_overlay as uo

    app = QApplication.instance() or QApplication(sys.argv)
    check("有 set_app_user_model_id，ID 跟安裝程式捷徑一樣",
          getattr(uo, "APP_USER_MODEL_ID", "") == "EvoInterpreter.Desktop.App"
          and 'MyAppUserModelId "EvoInterpreter.Desktop.App"' in (ROOT / "installer" / "common.iss").read_text(encoding="utf-8"))
    src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    body = src[src.index("def create_overlay_engine"):]
    check("建立視窗時先設定 AppUserModelID", body.index("set_app_user_model_id()") < body.index("OverlayBridge(cfg)"))

    shown = []

    class FakeTray:
        def showMessage(self, *a):
            shown.append(a)

    class Fake:
        _tray = FakeTray()
        _disposed = False

    old = os.environ.pop("TLT_QUIET_NOTIFY", None)
    try:
        uo.OverlayBridge.notify_tray(Fake(), "t", "m")
        app.processEvents()
        check("平常會跳通知", len(shown) == 1, shown)
        os.environ["TLT_QUIET_NOTIFY"] = "1"
        uo.OverlayBridge.notify_tray(Fake(), "t", "m")
        app.processEvents()
        check("TLT_QUIET_NOTIFY=1（自我檢查、測試）不跳", len(shown) == 1, shown)
    finally:
        if old is None:
            os.environ.pop("TLT_QUIET_NOTIFY", None)
        else:
            os.environ["TLT_QUIET_NOTIFY"] = old
    entry_src = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    st = entry_src[entry_src.index("def _run_self_test"):]
    check("自我檢查設定 TLT_QUIET_NOTIFY", 'os.environ["TLT_QUIET_NOTIFY"] = "1"' in st[:400])


def main():
    print("[自我檢查的顯示卡探測順序]")
    tree = ast.parse((ROOT / "app" / "entry.py").read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run_self_test")
    probe = _call_lines(fn, "probe_cuda_whisper_safe")
    engine = _call_lines(fn, "create_overlay_engine")
    asr = _call_lines(fn, "WhisperASR")
    check("自我檢查有顯示卡探測", bool(probe))
    check("探測在建 QML 引擎／bridge 之前", probe and engine and min(probe) < min(engine), (probe, engine))
    check("探測在建 WhisperASR 之前", probe and asr and min(probe) < min(asr), (probe, asr))
    section_notify()
    print("ALL_HEALTH_320_PASSED" if ok else "SOME_HEALTH_320_FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
