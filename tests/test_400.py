# -*- coding: utf-8 -*-
"""v4.0：改名譯活 EvoInterpreter、NVIDIA 元件改成需要時才下載、從 3.x 升級的安裝程式、贊助視窗。
全部鎖螢幕可跑（不開真視窗、只連這台電腦、不用顯示卡、不碰已安裝的程式與真的捷徑）。

A 改名後的資料放哪裡：3.x 的人照用原本的資料夾；App 和安裝程式的關閉腳本選到同一個；視窗標題新舊都認得是自己
B NVIDIA 加速包：分段下載、續傳、竄改、伺服器不支援分段、取消、空間不夠、使用中刪除
C 沒有加速包時：不載入顯示卡版（會整個程式消失）→ 用 CPU、說清楚；下載好後按開始就換成顯示卡；AI 離線翻譯同理
D 提示列：監聽中才問、按了才下載（U27）、「不用了」記住、不用 GPU 的設定不問
E 安裝程式：檔案清單跟 App 一致；先確認新版開得起來才動 3.x；失敗退回；安裝檔不含 NVIDIA 的檔案
F 捷徑與釘選：3.x 的改成指到新版
G 贊助視窗：不擋功能、不自動連網；授權檔
H 新介面字 12 種語言

舊版（3.75.1）跑這支要失敗。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
TMP = Path(tempfile.mkdtemp(prefix="ei400_"))

import httpx  # noqa: E402

import app.config as cfg_mod  # noqa: E402

cfg_mod.USER_DATA_DIR = TMP / "user"
cfg_mod.CONFIG_PATH = TMP / "user" / "config.json"
cfg_mod.OFFLINE_MODELS_DIR = TMP / "user" / "offline_models"
(TMP / "user").mkdir()

from app import cuda_pack as cp  # noqa: E402
from app import i18n  # noqa: E402

cp.OFFLINE_MODELS_DIR = cfg_mod.OFFLINE_MODELS_DIR
FAILS: list = []
PASSES = 0
REAL_MEMBERS = cp.MEMBERS


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}  -> {detail!r}"[:600])


def raised(fn):
    try:
        fn()
    except BaseException as exc:  # noqa: BLE001
        return exc
    return None


# ---------------------------------------------------------------- A
def _layout(name: str, files) -> Path:
    base = TMP / "layouts" / name
    base.mkdir(parents=True)
    for f in files:
        p = base / f
        p.mkdir(parents=True) if f.endswith("/") else (p.parent.mkdir(parents=True, exist_ok=True), p.write_text("{}"))
    return base


def section_rename():
    print("[A] 改名後的資料資料夾、視窗標題")
    new, old = "EvoInterpreter", "TeamsLiveTranslator"
    cases = [
        ("全新安裝", [], new),
        ("從 3.x 升級（有設定檔）", [f"{old}/config.json"], old),
        ("3.x 設定檔不見了、模型還在", [f"{old}/offline_models/"], old),
        ("只剩空的舊資料夾", [f"{old}/logs/"], new),
        ("4.0 已經用過、之後又裝了 3.x", [f"{new}/config.json", f"{old}/config.json"], new),
        ("新資料夾只有 logs，設定還在舊的", [f"{new}/logs/", f"{old}/config.json"], old),
    ]
    for i, (name, files, want) in enumerate(cases):
        base = _layout(str(i), files)
        got = cfg_mod.pick_user_data_dir(base).name
        check(f"A1 {name} → {want}", got == want, got)
        # 安裝程式關掉開著的 App 前留的紙條要放在同一個資料夾，不然下次會誤報「沒有正常結束」（#82）
        prog = TMP / "prog" / str(i)
        prog.mkdir(parents=True)
        exe = prog / "TeamsLiveTranslator.exe"
        shutil.copy2(r"C:\Windows\System32\PING.EXE", exe)
        p = subprocess.Popen([str(exe), "-n", "60", "127.0.0.1"], stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            time.sleep(0.3)
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                            str(ROOT / "installer" / "close_ei.ps1"), "-TargetDir", str(prog)],
                           env=dict(os.environ, LOCALAPPDATA=str(base)), capture_output=True, timeout=60)
            note = base / want / "logs" / "closed_by_installer.txt"
            check("A2 　安裝程式關掉 3.x、紙條放同一個資料夾", p.wait(10) is not None and note.is_file() and note.read_text().strip() == str(p.pid),
                  [str(x.relative_to(base)) for x in base.rglob("*")])
        finally:
            if p.poll() is None:
                p.kill()
    check("A3 新舊視窗標題都認得是自己（不會拿自己的字幕當會議視窗）",
          all(cfg_mod.is_own_title(t) for t in ("譯活 EvoInterpreter", "Teams 即時翻譯字幕")), cfg_mod.OWN_TITLES)
    check("A4 別人的視窗不會誤認", not any(cfg_mod.is_own_title(t) for t in ("Meeting | Microsoft Teams", "", "YouTube - Google Chrome")))
    check("A5 安裝程式的捷徑 ID 跟 App 一樣（釘選不會變兩個圖示）",
          f'MyAppUserModelId "{cfg_mod.APP_USER_MODEL_ID}"' in (ROOT / "installer" / "common.iss").read_text(encoding="utf-8-sig"))
    check("A6 更新、回報都指向新的 repo", cfg_mod.PROJECT_REPO == "Ghost3995/evointerpreter")


# ---------------------------------------------------------------- B
class Wheel:
    """假的套件伺服器：一個大檔案裡放著幾段壓縮過的 DLL，只認 Range。"""

    def __init__(self):
        self.raw = {f"fake{i}.dll": os.urandom(200_000) + bytes(300_000) for i in range(3)}
        blob, members = b"HEAD" * 50, []
        for name, data in self.raw.items():
            c = zlib.compressobj(6, zlib.DEFLATED, -15)
            z = c.compress(data) + c.flush()
            members.append(cp.Member(name, "https://files.pythonhosted.org/x.whl", len(blob), len(z), len(data), hashlib.sha256(data).hexdigest()))
            blob += z + b"PADDING"
        self.blob, self.members = blob, tuple(members)
        self.log: list = []
        self.mode = "ok"

    def __call__(self, req: httpx.Request) -> httpx.Response:
        rng = req.headers.get("range", "")
        self.log.append(rng)
        if self.mode == "norange":
            return httpx.Response(200, content=self.blob)
        if self.mode == "500":
            return httpx.Response(500)
        a, b = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", rng).groups())
        body = self.blob[a:b + 1]
        if self.mode == "tamper":
            body = body[:100] + bytes([body[100] ^ 1]) + body[101:]
        if self.mode == "cut":
            body = body[: len(body) // 2]
        if self.mode == "long":
            body += b"x" * 10
        return httpx.Response(206, content=body)

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))


def section_pack():
    print("[B] NVIDIA 加速包")
    w = Wheel()
    cp.MEMBERS = w.members
    never = threading.Event()
    try:
        base = TMP / "packs"
        base.mkdir()
        pack = cp.CudaPack(base)
        prog: list = []
        check("B1 還沒下載：不算已安裝", not pack.is_installed())
        pack.install(lambda f, t: prog.append(f), never, client=w.client())
        good = all((pack.dir / n).read_bytes() == d for n, d in w.raw.items())
        check("B2 下載、解開、逐一核對後才算裝好", pack.is_installed() and good and not list(pack.dir.glob("*.part")) and not list(pack.dir.glob("*.new")))
        check("B3 只抓需要的那幾段，不抓整包", len(w.log) == 3 and all(r for r in w.log), w.log)
        check("B4 進度只往前走", prog == sorted(prog) and prog[-1] <= 1.0, prog)
        w.log.clear()
        pack.install(lambda f, t: None, never, client=w.client())
        check("B5 已經裝好就不再下載", w.log == [])

        pack = cp.CudaPack(TMP / "packs2")
        w.mode = "cut"
        exc = raised(lambda: pack.install(lambda f, t: None, never, client=w.client()))
        part = next(pack.dir.glob("*.part"))
        have = part.stat().st_size
        check("B6 斷線：說下載不完整、留著已下載的", "不完整" in str(exc) and have > 0 and not pack.is_installed(), exc)
        w.mode = "ok"
        w.log.clear()
        pack.install(lambda f, t: None, never, client=w.client())
        check("B7 再按一次從斷掉的地方接著下載", pack.is_installed() and w.log[0].startswith(f"bytes={w.members[0].offset + have}-"), w.log[:1])

        for mode, word in (("tamper", "SHA256"), ("long", "不符"), ("norange", "分段")):
            pack = cp.CudaPack(TMP / f"packs_{mode}")
            w.mode = mode
            exc = raised(lambda pack=pack: pack.install(lambda f, t: None, never, client=w.client()))
            left = [p.name for p in pack.dir.iterdir()]
            check(f"B8 {mode}：拒絕、不留下任何檔案", word in str(exc) and left == [], (exc, left))
        w.mode = "ok"
        pack = cp.CudaPack(TMP / "packs_cancel")
        stop = threading.Event()
        stop.set()
        check("B9 取消：停下來、不算裝好", isinstance(raised(lambda: pack.install(lambda f, t: None, stop, client=w.client())), InterruptedError)
              and not pack.is_installed())
        real_usage = shutil.disk_usage
        cp.shutil.disk_usage = lambda p: real_usage(p)._replace(free=1000)
        w.log.clear()
        try:
            exc = raised(lambda: cp.CudaPack(TMP / "packs_full").install(lambda f, t: None, never, client=w.client()))
        finally:
            cp.shutil.disk_usage = real_usage
        check("B10 磁碟空間不夠：還沒下載就先說", "磁碟空間不足" in str(exc) and w.log == [], exc)

        pack = cp.CudaPack(base)
        with open(pack.dir / w.members[0].name, "rb"):  # 有程式正拿著這個檔
            pack.uninstall()
            check("B11 正在使用中也能移除（立刻算沒裝）", not pack.is_installed())
        cp.CudaPack(base)
        check("B12 刪不掉的留到下次開啟再清掉", not list(base.glob(".cuda12.old-*")), list(base.iterdir()))
    finally:
        cp.MEMBERS = REAL_MEMBERS
    check("B13 真的清單：只從官方 PyPI 用 https 下載，每個檔都有 SHA-256",
          len(REAL_MEMBERS) == 4 and all(m.url.startswith("https://files.pythonhosted.org/packages/") and re.fullmatch(r"[0-9a-f]{64}", m.sha256) for m in REAL_MEMBERS))


# ---------------------------------------------------------------- C
class FakeFw:
    loads: list = []

    def __init__(self, model, device="cpu", compute_type="int8", **_k):
        self.model, self.device = model, device
        FakeFw.loads.append((model, device))

    def transcribe(self, *_a, **_k):
        return iter(()), type("I", (), {"language": "en", "language_probability": 1.0})()


def section_engine():
    print("[C] 沒有加速包時的語音辨識與 AI 離線翻譯")
    import faster_whisper

    from app import local_mt
    from app import vad_asr as va
    from app.config import AppConfig

    saved = faster_whisper.WhisperModel, va._probe_cuda_once, va.cuda_device_count_safe, cp.available, va.subprocess.run
    faster_whisper.WhisperModel = FakeFw
    va._probe_cuda_once = lambda *_a: (True, "CUDA OK", False)  # 顯示卡和驅動都正常
    va.cuda_device_count_safe = lambda: 1
    have = {"v": False}
    cp.available = lambda: have["v"]
    try:
        check("C1 探測：驅動正常但檔案沒下載 → 說是加速包沒下載，不是顯示卡壞掉", va.probe_cuda_whisper_safe(retry_delays_s=()) == (False, cp.MISSING),
              va.probe_cuda_whisper_safe(retry_delays_s=()))
        for dev in ("auto", "cuda"):
            for model in ("large-v3-turbo", "base"):
                have["v"] = False
                FakeFw.loads.clear()
                status: list = []
                asr = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model=model, whisper_device=dev), status.append)
                asr.warmup()
                check(f"C2 {dev}＋{model}：一次都沒有載入顯示卡版、用 CPU base", FakeFw.loads and all(x == ("base", "cpu") for x in FakeFw.loads), FakeFw.loads)
                check("C3 　引擎列寫清楚原因、不說「顯示卡不能用」", cp.MISSING in asr.backend_label and not asr.gpu_fallback
                      and any(cp.MISSING in s for s in status), (asr.backend_label, status))
                check("C4 　還沒下載好：按開始不會重新載入", asr.retry_gpu() is False)
                have["v"] = True
                FakeFw.loads.clear()
                again = asr.retry_gpu()
                asr.warmup()
                check("C5 　下載好之後按開始 → 改用顯示卡和原本選的模型", again and (model, "cuda") in FakeFw.loads and asr.backend_label.startswith("CUDA"),
                      (again, FakeFw.loads, asr.backend_label))
        have["v"] = False
        FakeFw.loads.clear()
        asr = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model="small", whisper_device="cpu"), lambda s: None)
        asr.warmup()
        check("C6 設定選 CPU：完全不提加速包（U1）", asr.backend_label == "CPU int8" and not asr.cuda_pack_missing, asr.backend_label)
    finally:
        faster_whisper.WhisperModel, va._probe_cuda_once, va.cuda_device_count_safe, cp.available, va.subprocess.run = saved

    eng = local_mt.HymtEngine(TMP / "mt")
    eng.installed_runtime = lambda: "cuda"
    saved_dirs = local_mt.cublas_dirs
    tried: list = []

    class Srv:
        def __init__(self, *_a, ngl, **_k):
            tried.append(ngl)
            raise RuntimeError("stop here")

    saved_srv = local_mt.LlamaServer
    local_mt.LlamaServer = Srv
    try:
        for libs, want in (([], [0]), ([TMP], [99, 0])):
            local_mt.cublas_dirs = lambda libs=libs: libs
            tried.clear()
            eng._start_worker(eng._gen if hasattr(eng, "_gen") else 0, 2)
            check(f"C7 AI 離線翻譯：{'有' if libs else '沒有'}加速包 → 啟動方式 {want}", tried == want, tried)
        local_mt.cublas_dirs = lambda: []
        eng._too_slow = True
        slow = not eng.usable() and eng.too_slow()
        eng.gpu_libs_ready()
        check("C8 CPU 上太慢的結論，加速包下載好就作廢", slow and eng._too_slow is False)
        exc = raised(lambda: local_mt.HymtBigEngine(TMP / "mt", eng).install("cuda", lambda f, t: None, threading.Event()))
        check("C9 7B 要顯示卡：先請使用者下載加速包", "NVIDIA 顯示卡加速" in str(exc), exc)
    finally:
        local_mt.cublas_dirs, local_mt.LlamaServer = saved_dirs, saved_srv


# ---------------------------------------------------------------- D, G（同一個視窗）
def section_window():
    print("[D] 提示列")
    from PySide6.QtCore import QMetaObject, QObject
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtWidgets import QApplication, QDialog

    from app import offline_nmt as on
    from app import ui_overlay as uo
    from app.config import AppConfig

    app = QApplication.instance() or QApplication([])

    def pump(sec=0.15):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    offer = {"v": True}
    saved = cp.should_offer
    cp.should_offer = lambda *a, **k: offer["v"]
    engine, bridge = uo.create_overlay_engine(app, AppConfig(asr_provider="local_whisper", whisper_model="base", whisper_device="auto"))
    win = engine.rootObjects()[0]
    downloads: list = []
    trays: list = []
    cpu = f"UI: D3D11 GPU | ASR: CPU int8（{cp.MISSING}） | 譯: Google | 聲紋: 關閉"
    try:
        mgr = on.OfflineNmtManager(TMP / "packs_d")
        bridge._offline_mgr = mgr
        bridge._ensure_offline_mgr = lambda: mgr
        bridge.start_pack_download = lambda pid, on_update=None: (downloads.append(pid), True)[1]
        bridge.notify_tray = lambda t, m, delay_ms=0: trays.append((t, m))
        bar = win.findChild(QQuickItem, "igpuHintBar")
        bridge.set_ready_state(True)
        bridge.set_backend_info(cpu)
        pump()
        check("D1 還沒開始監聽：不問", not bar.property("visible"))
        bridge.set_running_state(True)
        pump()
        size = f"{cp.CudaPack.download_mb():.0f} MB"
        check("D2 監聽中用 CPU 跑、這台有 NVIDIA → 問，寫出大小", bool(bar.property("visible")) and size in bridge.igpuHintText and "NVIDIA" in bridge.igpuHintText,
              bridge.igpuHintText)
        check("D3 還沒按之前什麼都沒下載（U27）", downloads == [])
        QMetaObject.invokeMethod(win.findChild(QObject, "igpuHintAccept"), "clicked")
        pump()
        check("D4 按了才下載加速包，設定不動", downloads == [cp.PACK_ID] and bridge._cfg.whisper_device == "auto" and not bar.property("visible"), downloads)
        bridge._on_cuda_pack_finished(True, "x")
        bridge._on_cuda_pack_finished(False, "⚡ NVIDIA 顯示卡加速")
        check("D5 下載好與失敗都說接下來怎麼辦", "開始翻譯" in trays[0][1] and "重試" in trays[1][1], trays)
        for name, on_, off_ in (
            ("設定選 CPU", lambda: setattr(bridge._cfg, "whisper_device", "cpu"), lambda: setattr(bridge._cfg, "whisper_device", "auto")),
            ("沒有 NVIDIA（或已經有檔案）", lambda: offer.update(v=False), lambda: offer.update(v=True)),
            ("已經用顯示卡跑", lambda: setattr(bridge, "_backend_info", cpu.replace("CPU int8", "CUDA float16")), lambda: setattr(bridge, "_backend_info", cpu)),
        ):
            on_()
            bridge._cuda_offer_ok = None
            bridge._igpu_offer_ok = False
            bridge._igpu_hint_check()
            check(f"D6 不問：{name}", "NVIDIA" not in bridge.igpuHintText, bridge.igpuHintText)
            off_()
        bridge._cuda_offer_ok = None
        bridge._igpu_hint_check()
        pump()
        QMetaObject.invokeMethod(win.findChild(QObject, "igpuHintDismiss"), "clicked")
        pump()
        check("D7 「不用了」存檔記住、沒有下載", AppConfig.load().cuda_hint_off is True and downloads == [cp.PACK_ID] and not bar.property("visible"))
        bridge._igpu_need_dismissed = False  # 下次開啟
        bridge._igpu_hint_check()
        check("D8 之後都不再問", "NVIDIA" not in bridge.igpuHintText)

        print("[G] 贊助視窗、關於、授權")
        from PySide6.QtGui import QImage

        from app import donate_dialog as dd

        opened: list = []
        d = dd.DonateDialog(open_url=opened.append)
        d.show()
        pump()
        check("G1 兩張掃碼圖都在、縮放後夠大（掃得到）", all(not x.pixmap().isNull() and x.pixmap().deviceIndependentSize().height() >= 180 for x in d.qr_labels) and len(d.qr_labels) == 2)
        check("G2 打開時不連任何網址", opened == [])
        d.btn_paypal.click()
        d.btn_kofi.click()
        check("G3 PayPal、Ko-fi 按了才開，網址是使用者定案的那兩個", opened == ["https://www.paypal.me/Ghost3995", "https://ko-fi.com/ghost3995"], opened)
        d.close()
        src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
        body = src[src.index("def _open_donate"):src.index("def _open_feedback")]
        check("G4 贊助視窗不卡住別的視窗（open，不用 exec）", "dlg.open()" in body and "exec" not in body)
        uses = [p.name for p in (ROOT / "app").glob("*.py") if "donate" in p.read_text(encoding="utf-8").lower()]
        check("G5 只有設定頁打得開贊助視窗，沒有任何功能跟它有關", sorted(uses) == ["donate_dialog.py", "ui_overlay.py"] and src.count("DonateDialog(") == 1, uses)
        check("G6 是 QDialog 且關得掉", isinstance(d, QDialog) and not d.isVisible())
        # v4.0.8：兩張圖中間是譯活圖示，不是頭像或照片；內容和原本的條碼解碼核對過，換圖要重新核對再改這裡
        want = {
            "alipay.png": "f46e29bcdc7d7d4fd1db3f9799df4d1b1e069ea55b87277888b71dd2d80c1f9a",
            "jkopay.png": "a723135759a0c05e685bf506aaa7c1eff428ba453e6bdcfc06913881e6977b82",
        }
        have = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT / "app" / "donate").iterdir() if p.is_file()}
        check("G9 掃碼圖就是解碼核對過的那兩張，資料夾裡沒有別的圖", have == want, sorted(have))
        blue = []
        for name in want:
            img = QImage(str(ROOT / "app" / "donate" / name))
            mid = img.width() // 2  # 條碼在上面，左右置中；圖示的左緣一定是藍底
            c = img.pixelColor(mid - int(img.width() * 0.07), mid)
            blue.append(c.blue() > 150 and c.red() < 80)
        check("G10 兩張圖中間是譯活圖示（藍底）", blue == [True, True], blue)
    finally:
        cp.should_offer = saved
        bridge.cleanup()
        win = None
        del engine
        bridge.deleteLater()
        app.processEvents()
    lic = (ROOT / "LICENSE").read_text(encoding="utf-8")
    check("G7 LICENSE 是完整的 GPL-3.0", "GNU GENERAL PUBLIC LICENSE" in lic[:200] and "Version 3, 29 June 2007" in lic[:300] and len(lic) > 34000)
    check("G8 關於頁寫明官方下載處與授權", "lbl_official" in src and "GPL-3.0" in src)
    line = cfg_mod.COPYRIGHT
    places = ["README.md", "README.zh-TW.md", "README.th.md", "README.ar.md", "LICENSE-EXCEPTION.md", "installer/common.iss"]
    missing = [p for p in places if line not in (ROOT / p).read_text(encoding="utf-8-sig")]
    missing += [p for p in ("installer/setup.iss", "installer/setup_patch.iss") if "AppCopyright={#MyAppCopyright}" not in (ROOT / p).read_text(encoding="utf-8-sig")]
    check("G11 著作權人在四份 README、附加條款、安裝檔和關於頁都一樣", not missing and line == "Copyright (C) 2026 Ghost3995" and "QLabel(COPYRIGHT)" in src, missing)


# ---------------------------------------------------------------- E
def section_installer():
    print("[E] 安裝程式")
    rd = lambda n: (ROOT / "installer" / n).read_text(encoding="utf-8-sig")  # noqa: E731
    setup, common, patch, spec = rd("setup.iss"), rd("common.iss"), rd("setup_patch.iss"), rd("EvoInterpreter.spec")
    pairs = dict(re.findall(r"MoveCudaFile\('([^']+)', '([0-9a-f]{64})'\)", setup))
    check("E1 從 3.x 搬過來的檔案清單跟加速包一模一樣", pairs == {m.name: m.sha256 for m in REAL_MEMBERS}, pairs)
    check("E2 安裝檔不含 NVIDIA 的檔案", "REQUIRED_NVIDIA" not in spec and "/site-packages/nvidia/" in spec and "cublas64" not in spec.lower() and "cudnn_ops" not in spec.lower())
    guid = re.search(r'MyAppGuid "([^"]+)"', common).group(1)
    check("E3 4.0 用新的安裝識別碼，不會蓋到 3.x", guid != "8F5E3B4A-4C91-4E2F-9A67-7C9D1B3E2F10" and "AppId={{{#MyAppGuid}}" in setup and "AppId={{{#MyAppGuid}}" in patch)
    body = setup[setup.index("procedure UpgradeFromOldVersion"):setup.index("function UpgradeOk")]
    run = setup[setup.index("procedure CurStepChanged"):setup.index("function GetCustomSetupExitCode")]
    steps = [run.index(x) for x in ("CheckFailed := not NewVersionStarts()", "if CheckFailed then\n    Exit;", "UpgradeFromOldVersion();")]
    steps += [run.index("UpgradeFromOldVersion();") + body.index(x) for x in ("MoveCudaFile('cudnn_cnn", "RepairShortcuts(", "RemoveOldVersion()")]
    check("E4 順序：確認新版開得起來 → 沒過就停 → 搬檔案 → 改釘選 → 最後才移除 3.x", steps == sorted(steps), steps)
    end = setup[setup.index("procedure DeinitializeSetup"):]
    check("E5 沒裝成：把 3.x 開回來；3.x 的檔案不在安裝程式的刪除清單", "StartApp(OldDir" in end and "TeamsLiveTranslator" not in setup[:setup.index("[Code]")])
    check("E6 從 App 裡更新：裝完自動開新版（完整檔與更新檔都會）", all("if IsAppUpdate() then" in s and "/UPDATEFROM" in common for s in (setup, patch)))
    check("E7 版本號跟 App 一致", f'MyAppVersion "{cfg_mod.APP_VERSION}"' in common)
    check("E8 授權檔一起裝進去", '"..\\LICENSE"' in setup and '"..\\LICENSE-EXCEPTION.md"' in setup)
    from app import self_update

    check("E9 App 帶給安裝程式的參數它看得懂", "/UPDATEFROM=" in (ROOT / "app" / "self_update.py").read_text(encoding="utf-8") and "/SILENT" in self_update.SETUP_ARGS)
    # 新版開不開得起來的檢查：真的跑一次；使用者的資料夾一個字都不能多
    lad = TMP / "check_lad"
    lad.mkdir()
    before = set(Path(tempfile.gettempdir()).glob("ei_check_*"))
    r = subprocess.run([sys.executable, str(ROOT / "launcher.py"), "--install-check"], env=dict(os.environ, LOCALAPPDATA=str(lad)), capture_output=True, timeout=120)
    check("E10 --install-check 正常時回 0", r.returncode == 0, (r.returncode, r.stderr[-300:]))
    check("E11 不碰使用者的資料、暫存資料夾自己清掉", not any(lad.iterdir()) and set(Path(tempfile.gettempdir()).glob("ei_check_*")) <= before)
    r = subprocess.run([sys.executable, str(ROOT / "launcher.py"), "--install-check"], env=dict(os.environ, EI_TEST_FAIL_CHECK="1"), capture_output=True, timeout=120)
    check("E12 開不起來時回非 0", r.returncode != 0, r.returncode)


# ---------------------------------------------------------------- F
def section_isolation():
    """2026-12-23：安裝測試把使用者真的 3.75.1 移除了（先裝 4.0 當基底，之後才拿開 3.x 的機碼）。"""
    print("[I] 安裝測試碰不到真的安裝")
    s = (ROOT / "installer" / "test_install_isolated.ps1").read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    body = s[s.index("    $env:LOCALAPPDATA = $data\n"):s.index("\nfinally {")]
    first = min(i for i in (body.find("= Install "), body.find("Start-Process")) if i > 0)
    hide = body.find('foreach ($k in $keys.Values) { Invoke-Reg @("delete", $k, "/f")')
    check("I1 執行任何安裝程式之前，先把真的安裝的機碼拿開", 0 < hide < first, (hide, first))
    fn = s[s.index("function Install("):]
    check("I2 每次執行安裝程式前都確認機碼沒有指到真的安裝", 0 < fn.find("    Assert-Isolated\n") < fn.find("Start-Process $exe"))
    check("I3 真的安裝被動到時，測試結果是失敗", "-not $r.real_install_unchanged" in s and "exit 1" in s)


def section_shortcuts():
    print("[F] 捷徑與釘選（暫存資料夾裡的捷徑）")
    new_dir, old_dir, desk = TMP / "NewApp", TMP / "OldApp", TMP / "Desk"
    pins = TMP / "User Pinned" / "TaskBar"
    for d in (new_dir, old_dir, desk, pins):
        d.mkdir(parents=True)
    (new_dir / "EvoInterpreter.exe").write_bytes(b"MZ")
    (old_dir / "TeamsLiveTranslator.exe").write_bytes(b"MZ")
    (old_dir / "other.exe").write_bytes(b"MZ")
    mk = "$w=New-Object -ComObject WScript.Shell;" + "".join(
        f"$s=$w.CreateShortcut('{p}');$s.TargetPath='{t}';$s.Save();" for p, t in (
            (desk / "Teams Live Translator.lnk", old_dir / "TeamsLiveTranslator.exe"),
            (pins / "Teams Live Translator.lnk", old_dir / "TeamsLiveTranslator.exe"),
            (desk / "My notes.lnk", old_dir / "other.exe")))
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", mk], check=True, timeout=60, capture_output=True)
    script = ROOT / "installer" / "repair_shortcuts.ps1"
    cmd = f"& '{script}' -AppDir '{new_dir}' -AppName '譯活 EvoInterpreter' -ScanRoots @('{desk}','{pins}')"
    r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd], capture_output=True, text=True, timeout=120)
    rd = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;$w=New-Object -ComObject WScript.Shell;"
          f"Get-ChildItem '{desk}','{pins}' -Filter *.lnk | % {{ $_.FullName + '|' + $w.CreateShortcut($_.FullName).TargetPath }}")
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", rd], capture_output=True, text=True, encoding="utf-8", timeout=60).stdout
    got = {Path(a).relative_to(TMP).as_posix(): Path(b).name for a, b in (ln.split("|") for ln in out.splitlines() if "|" in ln)}
    check("F1 桌面的 3.x 圖示變成新版（名字也換，3.x 的移除程式不會刪到）", got.get("Desk/譯活 EvoInterpreter.lnk") == "EvoInterpreter.exe" and "Desk/Teams Live Translator.lnk" not in got, (got, r.stdout, r.stderr[-300:]))
    check("F2 工作列釘選指到新版、檔名不變（Windows 靠檔名認）", got.get("User Pinned/TaskBar/Teams Live Translator.lnk") == "EvoInterpreter.exe", got)
    check("F3 別的捷徑不動", got.get("Desk/My notes.lnk") == "other.exe", got)


# ---------------------------------------------------------------- H
def section_i18n():
    print("[H] 新介面字 12 種語言")
    texts = {"⚡ NVIDIA 顯示卡加速", cp.MISSING, "NVIDIA 顯示卡加速包還沒下載，先用 CPU 辨識…", "正在下載 NVIDIA 顯示卡加速包…（📦 離線包可以看進度）",
             "顯示卡加速包下載失敗", "顯示卡加速已就緒", "下載伺服器不支援分段下載，請稍後再試", "支持開發"}
    texts |= set(re.findall(r'(?:QLabel|QPushButton)\("([^"]+)"\)', (ROOT / "app" / "donate_dialog.py").read_text(encoding="utf-8")))
    for lang in ("en", "ja", "ko", "vi", "th", "id", "es", "de", "fr", "pt"):
        table = json.loads((ROOT / "app" / f"i18n_{lang}.json").read_text(encoding="utf-8"))["strings"]
        miss = [t for t in texts if not table.get(t)]
        check(f"H1 {lang}：每句都有", not miss, miss)
    size = f"{cp.CudaPack.download_mb():.0f}"
    built = [f"這台有 NVIDIA 顯示卡，但語音辨識現在用 CPU 跑。下載加速包（約 {size} MB）就能改用顯示卡，比較快也比較準",
             "「⚡ NVIDIA 顯示卡加速」下載失敗，可在 📦 離線包重試（照舊用 CPU）", "磁碟空間不足（還需要約 1.4 GB）", "請先下載「⚡ NVIDIA 顯示卡加速」",
             f"CPU int8（{cp.MISSING}，暫用 base）"]
    bad = [i18n.t_en(t) for t in built if i18n.has_cjk(i18n.t_en(t))]
    check("H2 執行時組出來的字也都是英文", not bad, bad)


def main() -> int:
    logging.disable(logging.CRITICAL)
    try:
        for fn in (section_rename, section_pack, section_engine, section_window, section_installer, section_isolation, section_shortcuts, section_i18n):
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                import traceback

                traceback.print_exc()
                check(f"{fn.__name__} ran without exceptions", False, repr(exc))
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"passed {PASSES}, failed {len(FAILS)}")
    print("SOME_400_CHECKS_FAILED" if FAILS else "ALL_400_PASSED")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
