"""v3.71：翻譯中不讓電腦睡眠／螢幕不關閉＋升版時不再誤報「可能閃退」（#82）。

需求：翻譯時電腦不睡眠、螢幕不關閉（設定加一個勾選，預設關，只在監聽期間生效，停止監聽就恢復）；升版誤報閃退一併修。
  A 電源要求（app/keep_awake.py）：真的向 Windows 要，讀 Windows 真的狀態（CallNtPowerInformation）；放掉後回到原樣；
    拿不到也不影響翻譯
  B 真的 bridge：預設關不擋；勾了只有監聽中才擋；停止、強制中斷、取消勾選、結束程式都放掉；設定視窗有勾選、預設不勾、
    存得進去；英文介面有英文
  C 安裝程式：app 開著時安裝 → 關閉腳本真的關掉安裝目錄裡的 TLT（別的目錄的不動）、留下紙條；
    下次啟動看到紙條不算「沒有正常結束」；沒紙條才算；只有那一場真的有閃退紀錄才叫「閃退」
  D Windows 關機／登出：真的視窗收到真的 WM_ENDSESSION → 記號拿掉（取消關機的 WM_ENDSESSION(FALSE) 不動）
  E 提示文字：沒有閃退紀錄不說「閃退」
全部可在鎖螢幕跑。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

from app import config as cfg_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="tlt371_"))
cfg_mod.USER_DATA_DIR = TMP / "user"
cfg_mod.CONFIG_PATH = TMP / "user" / "config.json"
(TMP / "user" / "logs").mkdir(parents=True)

FAILS: list = []
PASSES = 0
ES_SYS, ES_DISP = 0x1, 0x2


def check(name, ok, detail=""):
    global PASSES
    if ok:
        PASSES += 1
        print("  PASS  " + name)
    else:
        FAILS.append(name)
        print("  FAIL  " + name + f"  -> {str(detail)[:300]}")


def section_power():
    print("[A] 電源要求（真的 Windows API）")
    from app import keep_awake

    st = keep_awake.system_execution_state
    before = st()
    check("讀得到 Windows 目前的電源狀態", before is not None, before)
    ka = keep_awake.KeepAwake()
    try:
        check("hold(True) 真的拿到", ka.hold(True) is True and ka.active)
        now = st() or 0
        check("拿到時 Windows 狀態有「系統要醒著」和「螢幕要亮著」", (now & ES_SYS) and (now & ES_DISP), hex(now))
        check("重複 hold(True) 不出錯、還是擋著", ka.hold(True) and ka.active)
    finally:
        ka.hold(False)
    after = st()
    check("放掉後回到原樣", after == before, (before, after))
    ka.close()
    ka.close()  # 關兩次也沒事

    class Broken:
        def create(self, reason):
            return 0

    bad = keep_awake.KeepAwake(api_factory=Broken)
    check("拿不到電源要求 → 不丟例外、回報沒擋", bad.hold(True) is False and bad.failed and not bad.active)
    check("原因字串寫得出是 EI 擋的（powercfg /requests 看得到）", "EvoInterpreter" in keep_awake.REASON)
    src = (ROOT / "app" / "keep_awake.py").read_text(encoding="utf-8")
    check("不用計時器、不輪詢（U11）", "QTimer" not in src and "sleep(" not in src)


def section_bridge():
    print("[B] 真的 bridge 與設定視窗")
    from PySide6.QtWidgets import QApplication, QCheckBox

    from app import hotkeys as hk
    from app import i18n
    from app import keep_awake
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication([])
    check("預設關（U1）", cfg_mod.AppConfig().keep_awake_listening is False)
    before = keep_awake.system_execution_state()
    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    engine, bridge = ui.create_overlay_engine(app, cfg)
    ka = bridge._keep_awake
    try:
        bridge.set_running_state(True)
        check("沒勾：開始監聽也不擋", not ka.active and keep_awake.system_execution_state() == before)
        bridge.set_running_state(False)
        new = cfg_mod.AppConfig(**{**cfg.__dict__})
        new.keep_awake_listening = True
        bridge._apply_new_config(new)
        check("勾了但還沒監聽：不擋", not ka.active)
        bridge.set_running_state(True)
        now = keep_awake.system_execution_state() or 0
        check("勾了＋監聽中：擋睡眠和關螢幕（Windows 真的狀態）", ka.active and (now & ES_SYS) and (now & ES_DISP), hex(now))
        bridge.set_running_state(False)
        check("按停止：放掉", not ka.active and keep_awake.system_execution_state() == before)
        bridge.set_running_state(True)
        bridge.on_aborted_notice("⛔ 已強制中斷翻譯")
        check("強制中斷：放掉", not ka.active)
        bridge.set_running_state(True)
        off = cfg_mod.AppConfig(**{**bridge._cfg.__dict__})
        off.keep_awake_listening = False
        bridge._apply_new_config(off)
        check("監聽中取消勾選：馬上放掉", not ka.active)
        on = cfg_mod.AppConfig(**{**bridge._cfg.__dict__})
        on.keep_awake_listening = True
        bridge._apply_new_config(on)
        check("監聽中再勾回來：馬上擋", ka.active)
        before_other = {k: v for k, v in bridge._cfg.__dict__.items() if k != "keep_awake_listening"}
        check("切這個設定不動其他設定", before_other == {k: v for k, v in off.__dict__.items() if k != "keep_awake_listening"})

        dlg = ui.SettingsDialog(bridge._cfg)
        chk = dlg.findChild(QCheckBox, "chkKeepAwake") if dlg is not None else None
        check("設定視窗有「翻譯中不讓電腦睡眠、螢幕不關閉」勾選", chk is not None and "睡眠" in chk.text(), chk and chk.text())
        if dlg is not None and chk is not None:
            check("設定視窗照設定顯示（勾著）", chk.isChecked())
            chk.setChecked(False)
            got = dlg.build_updated_config()
            check("取消勾選存得進設定", got is not None and got.keep_awake_listening is False, type(got))
            dlg.deleteLater()
        i18n.set_language("en")
        try:
            t = i18n.t("翻譯中不讓電腦睡眠、螢幕不關閉") + i18n.t("不讓電腦睡眠：")
        finally:
            i18n.set_language("zh")
        check("英文介面有英文（沒有中文字）", t and not any("\u4e00" <= c <= "\u9fff" for c in t), t)
    finally:
        bridge.cleanup()
        check("結束程式：放掉", not ka.active and keep_awake.system_execution_state() == before)
        del engine
        bridge.deleteLater()
        app.processEvents()


def _spawn_fake(folder: Path, name: str = "EvoInterpreter.exe") -> subprocess.Popen:
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / name
    shutil.copy2(r"C:\Windows\System32\PING.EXE", exe)
    return subprocess.Popen([str(exe), "-n", "60", "127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)


def section_installer():
    print("[C] app 開著時安裝（真的跑安裝程式的關閉腳本）")
    from app import diagnostics as d

    target = TMP / "Programs" / "EvoInterpreter"
    other = TMP / "Other" / "EvoInterpreter"
    lad = TMP / "LocalAppData"
    inside, outside = _spawn_fake(target), _spawn_fake(other)
    try:
        time.sleep(0.5)
        env = dict(os.environ, LOCALAPPDATA=str(lad))
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                            str(ROOT / "installer" / "close_ei.ps1"), "-TargetDir", str(target)],
                           env=env, capture_output=True, text=True, timeout=60)
        check("關閉腳本正常結束", r.returncode == 0, r.stderr[-300:])
        try:
            inside.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        check("安裝目錄裡的 TLT 被關掉", inside.poll() is not None)
        check("別的目錄的 TLT 不動", outside.poll() is None)
        note = lad / "EvoInterpreter" / "logs" / "closed_by_installer.txt"
        check("留下「安裝程式關的」紙條，上面只有 pid", note.exists() and note.read_text().strip() == str(inside.pid),
              note.read_text() if note.exists() else "沒有紙條")
    finally:
        for p in (inside, outside):
            if p.poll() is None:
                p.kill()
    # 下一次啟動
    logs = TMP / "user" / "logs"
    marker, crash = logs / "running.marker", logs / "crash_native.log"

    def old_marker(pid):
        marker.write_text(json.dumps({"pid": pid, "version": "3.70.0", "started": "2026-12-15T09:00:00"}), encoding="utf-8")

    note2 = logs / "closed_by_installer.txt"
    old_marker(inside.pid)
    note2.write_text(str(inside.pid), encoding="ascii")
    r1 = d.begin_run(marker=marker, note=note2, crash_log=crash)
    check("紙條上有上一場的 pid → 不算沒有正常結束、不提示", r1 == {}, r1)
    check("紙條用過就刪", not note2.exists())
    check("這一場的記號寫好了", json.loads(marker.read_text())["pid"] == os.getpid())
    old_marker(inside.pid)
    note2.write_text("99999991", encoding="ascii")
    r2 = d.begin_run(marker=marker, note=note2, crash_log=crash)
    check("紙條是別的 pid → 照樣算沒有正常結束", bool(r2) and r2.get("crashed") is False, r2)
    old_marker(inside.pid)
    r3 = d.begin_run(marker=marker, note=note2, crash_log=crash)
    check("沒有紙條 → 算沒有正常結束，但沒有閃退紀錄就不是閃退", bool(r3) and r3.get("crashed") is False, r3)
    pid = inside.pid
    crash.write_text(f"\n=== Session start 2026-12-15T09:00:00 pid={pid} ===\n"
                     "Windows fatal exception: code 0x8001010d\n\nThread 0x1 (most recent call first):\n  File \"x.py\"\n"
                     f"\n=== Session start 2026-12-15T10:00:00 pid={pid + 1} ===\n"
                     "Windows fatal exception: access violation\n", encoding="utf-8")
    old_marker(pid)
    r4 = d.begin_run(marker=marker, crash_log=crash, note=note2)
    check("那一場只有 Windows 內部例外（不是閃退）→ crashed False", r4.get("crashed") is False, r4)
    old_marker(pid + 1)
    r5 = d.begin_run(marker=marker, crash_log=crash, note=note2)
    check("那一場真的有 access violation → crashed True", r5.get("crashed") is True, r5)
    marker.unlink()
    check("上一場正常結束 → {}", d.begin_run(marker=marker, crash_log=crash, note=note2) == {})
    s = (ROOT / "installer" / "common.iss").read_text(encoding="utf-8-sig")
    check("安裝程式帶著關閉腳本、關之前先跑它、拿不到時照舊關",
          'Source: "close_ei.ps1"; Flags: dontcopy' in s and "ExtractTemporaryFile('close_ei.ps1')" in s
          and s.index("close_ei.ps1');") < s.index("Exec('powershell.exe', PsCmd"))
    for iss in ("setup.iss", "setup_patch.iss"):
        s = (ROOT / "installer" / iss).read_text(encoding="utf-8-sig")
        check(f"{iss}：安裝前先關掉開著的程式", '#include "common.iss"' in s and "CloseRunning(TargetDir)" in s)
    from app import stability

    log = logs / "translator.log"
    log.write_text("2026-12-15 09:17:07 [INFO] tlt: Previous run was closed by the installer (v3.58.0, started x)\n"
                   "2026-12-15 09:18:07 [WARNING] tlt: Previous run did not end normally (v3.70.0, started y)\n",
                   encoding="utf-8")
    check("穩定紀錄：安裝程式關的不算「沒有正常結束」", stability.collect(logs)["abnormal_ends"] == 1,
          stability.collect(logs)["abnormal_ends"])


CHILD = r'''
import ctypes, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
os.environ["QT_QPA_PLATFORM"] = "windows"
from PySide6.QtWidgets import QApplication, QWidget
from app import diagnostics as d
from app import ui_overlay as ui
d.RUN_MARKER = Path(sys.argv[2])
d.RUN_MARKER.write_text("{}", encoding="utf-8")
app = QApplication([])
w = QWidget(); w.setWindowTitle("tlt371 end session probe"); w.resize(120, 80); w.show(); app.processEvents()
f = ui.GlobalHotkeyFilter(); app.installNativeEventFilter(f)
hwnd = int(w.winId())
u = ctypes.windll.user32
u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
u.SendMessageW(hwnd, 0x0016, 0, 0)
print("after_cancel", d.RUN_MARKER.exists(), flush=True)
u.SendMessageW(hwnd, 0x0016, 1, 0)
print("after_end", d.RUN_MARKER.exists(), flush=True)
'''


def section_endsession():
    print("[D] Windows 關機／登出（真的視窗收到真的 WM_ENDSESSION）")
    marker = TMP / "endsession.marker"
    r = subprocess.run([sys.executable, "-c", CHILD, str(ROOT), str(marker)], capture_output=True, text=True, timeout=120)
    out = r.stdout
    check("取消關機（WM_ENDSESSION FALSE）：記號不動", "after_cancel True" in out, out + r.stderr[-300:])
    check("真的要關機（WM_ENDSESSION TRUE）：記號拿掉，下次不說沒有正常結束", "after_end False" in out, out + r.stderr[-300:])


def section_notice():
    print("[E] 提示文字")
    from PySide6.QtWidgets import QApplication

    from app import hotkeys as hk
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication([])
    for crashed in (False, True):
        cfg = cfg_mod.AppConfig()
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = ui.create_overlay_engine(app, cfg)
        try:
            bridge.notify_last_run_abnormal({"version": "3.70.0", "started": "x", "crashed": crashed})
            text = (bridge._notice or ("", ""))[1]
            if crashed:
                check("有閃退紀錄：說「閃退了」", "閃退了" in text, text)
            else:
                check("沒有閃退紀錄：不說「可能閃退」，說沒有正常結束", "可能閃退" not in text and "沒有正常結束" in text, text)
        finally:
            bridge.cleanup()
            del engine
            bridge.deleteLater()
            app.processEvents()


def main() -> int:
    section_power()
    section_bridge()
    section_installer()
    section_endsession()
    section_notice()
    print(f"\npassed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_V371_FAILED")
        return 1
    print("ALL_V371_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
