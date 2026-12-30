# -*- coding: utf-8 -*-
"""v3.75：一鍵更新＋檢查員 3.74 留下的兩項。全部鎖螢幕可跑（不開真視窗、只連這台電腦、不用顯示卡、不碰已安裝的程式）。

A 簽章與說明檔：竄改、別把金鑰、降級、重放、奇怪的檔名／大小／格式全部拒絕
B 下載：竄改、變大、斷線、續傳、不支援續傳、取消；啟動前鎖檔再核對
C 來源：正式只准 GitHub https（含轉址）、試用只准這台電腦；沒有公鑰＝照舊開下載頁面
D 更新視窗：真的下載 → 監聽中不安裝 → 停止後安裝；取消、斷線、竄改、安裝失敗都說得清楚；不自動下載（U27）
E 檢查更新的流程：先查簽章過的新版，還沒公開才查舊的下載頁面
F #104 設定檔讀不到時文字不離開這台電腦；#105 帶 BOM 的檔案不是壞掉
G 新介面字 12 種語言；安裝檔清單不含簽章工具

舊版（3.74.0）跑這支要失敗。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.pop("TLT_UPDATE_TEST", None)
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools"), str(ROOT / "tests")]

import httpx  # noqa: E402
from test_374 import Locked  # noqa: E402

FAILS: list = []
PASSES = 0


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}  -> {detail!r}"[:500])


def raised(fn):
    try:
        fn()
    except BaseException as exc:  # noqa: BLE001
        return exc
    return None


BODY = os.urandom(3_000_000)
NAME = "EvoInterpreter-Update-4.0.0.exe"
GOOD = {"schema": 1, "product": "EvoInterpreter", "version": "4.0.0", "file": NAME, "size": len(BODY),
        "sha256": hashlib.sha256(BODY).hexdigest(), "disk_mb": 10}
STATE: dict = {"mode": "ok", "ranges": [], "paths": [], "envelope": b"", "gate": None}


class Srv(BaseHTTPRequestHandler):
    """假的 GitHub Release：網址跟真的一樣。"""

    def log_message(self, *a):
        pass

    def do_GET(self):
        mode = STATE["mode"]
        STATE["paths"].append(self.path)
        if self.path == "/latest/download/update.json":
            if mode in ("404", "500"):
                self.send_error(int(mode))
                return
            body = STATE["envelope"]
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path != f"/download/v4.0.0/{NAME}":
            self.send_error(404)
            return
        if mode == "evil":
            self.send_response(302)
            self.send_header("Location", "http://example.com/x.exe")
            self.end_headers()
            return
        rng = self.headers.get("Range")
        STATE["ranges"].append(rng)
        body, start = BODY, 0
        if mode == "tamper":
            body = BODY[:-1] + bytes([BODY[-1] ^ 1])
        elif mode == "long":
            body = BODY + b"x"
        if rng and mode != "norange":
            start = int(rng[6:-1])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start + (mode == 'badrange')}-{len(body) - 1}/{len(body)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(body) - start))
        self.end_headers()
        try:
            if mode == "slow":
                self.wfile.write(body[:1_000_000])
                self.wfile.flush()
                STATE["gate"].wait(10)
                self.wfile.write(body[1_000_000:])
            else:
                self.wfile.write(body[start:start + 1_000_000] if mode == "cut" else body[start:])
        except OSError:
            pass
        self.close_connection = True


def section_manifest():
    print("A. 簽章與說明檔")
    import update_sign as K
    from app import signed_update as su

    key, other = K.generate(), K.generate()

    def read(changes=None, raw=None, sig=None, keys=None, cur="3.75.0"):
        raw = raw if raw is not None else json.dumps({**GOOD, **(changes or {})}).encode()
        return su.read_manifest(raw, sig or K.sign(key, raw), keys or (key[:64],), cur)

    def rejected(fn, kind=su.UpdateRejected):
        return isinstance(raised(fn), kind)

    m = read()
    check("A1 正確的說明檔收", (m.version, m.file, m.size, m.disk_mb) == ("4.0.0", NAME, len(BODY), 10), m)
    check("A2 備用公鑰簽的也收", read(keys=(other[:64], key[:64])).version == "4.0.0")
    check("A3 別把金鑰簽的不收", rejected(lambda: read(keys=(other[:64],))))
    check("A3 沒有內建公鑰＝什麼都不收", rejected(lambda: su.read_manifest(json.dumps(GOOD).encode(), K.sign(key, json.dumps(GOOD).encode()), (), "3.75.0")))
    raw = json.dumps(GOOD).encode()
    sig = K.sign(key, raw)
    check("A4 簽完再改內容不收", rejected(lambda: read(raw=raw.replace(b"4.0.0", b"4.0.1"), sig=sig)))
    for label, s in (("空的", b"="), ("不是 base64", b"!!!"), ("少一個位元組", base64.b64encode(b"x" * 63)), ("全 0", base64.b64encode(b"\0" * 64))):
        check(f"A5 簽章{label}不收", rejected(lambda s=s: read(raw=raw, sig=s)))
    check("A6 同一版＝不是新版", rejected(lambda: read(cur="4.0.0"), su.NotNewer))
    check("A6 降級不收", rejected(lambda: read(cur="4.0.1"), su.NotNewer))
    check("A6 版本照數字比（3.100 > 3.75）", read({"version": "3.100.0"}).version == "3.100.0")
    for label, ch in (("別的產品", {"product": "X"}), ("格式 2", {"schema": 2}), ("格式 true", {"schema": True}), ("檔名帶路徑", {"file": "..\\a.exe"}),
                      ("檔名帶斜線", {"file": "a/b.exe"}), ("不是 exe", {"file": "a.cmd"}), ("檔名帶冒號", {"file": "a.txt:b.exe"}),
                      ("檔名帶換行", {"file": "a.exe\n"}), ("大小 0", {"size": 0}), ("大小 true", {"size": True}), ("大小太大", {"size": 3 * 1024 ** 3}),
                      ("大小是文字", {"size": "5"}), ("雜湊大寫", {"sha256": "A" * 64}), ("版本帶字", {"version": "4.0.0-beta"}),
                      ("版本帶換行", {"version": "4.0.0\n"}), ("空間是負的", {"disk_mb": -1})):
        check(f"A7 {label}不收", rejected(lambda ch=ch: read(ch)))
    check("A8 重複的欄位不收", rejected(lambda: read(raw=raw[:-1] + b', "version": "9.0.0"}')))
    check("A8 不是物件不收", rejected(lambda: read(raw=b"[]")))
    env = su.make_envelope(raw, sig)
    check("A9 包起來再打開一樣", su.open_envelope(env) == (raw, sig))
    for label, e in (("空的", b""), ("清單", b"[]"), ("少欄位", b"{}"), ("數字", b'{"manifest": 1, "signature": 2}'), ("太大", b" " * 200_000),
                     ("巢狀太深", b"[" * 100_000), ("亂碼", b"\xff\xfe")):
        check(f"A9 壞掉的外層（{label}）不收", rejected(lambda e=e: su.open_envelope(e)))
    d = Path(tempfile.mkdtemp(prefix="t375_sign_"))
    (d / NAME).write_bytes(BODY)
    got = su.read_manifest(*su.open_envelope(K.envelope_for(key, d / NAME, "4.0.0", 10)), (key[:64],), "3.75.0")
    check("A10 簽章工具做的檔案 App 讀得懂", got == su.Manifest("4.0.0", NAME, len(BODY), GOOD["sha256"], 10), got)
    K.KEY_DIR = d / "keys"
    K.store("main", key)
    check("A11 私鑰存檔有加密、讀得回來", K.load("main") == key and key[64:].hex() not in (K.KEY_DIR / "main.key").read_text("ascii"))
    check("A11 已有的金鑰不覆蓋", isinstance(raised(lambda: K.store("main", other)), SystemExit) and K.load("main") == key)
    return key


def section_download(m, url):
    print("B. 下載與啟動前核對")
    from app import signed_update as su

    d = Path(tempfile.mkdtemp(prefix="t375_dl_"))
    with httpx.Client(trust_env=False) as c:
        def dl(mode, folder, cancel=None, prog=lambda a, b: None):
            STATE["mode"] = mode
            return su.download(c, url, m, folder, prog, cancel or threading.Event())

        seen = []
        p = dl("ok", d / "a", prog=lambda a, b: seen.append(a))
        check("B1 內容一樣、沒有留下半個檔", p.read_bytes() == BODY and list((d / "a").iterdir()) == [p])
        check("B1 進度只增不減、走到底", seen[-1] == len(BODY) and seen == sorted(seen))
        for mode, label in (("tamper", "改了一個位元組"), ("long", "比簽章寫的大")):
            check(f"B2 {label}：拒絕並刪掉", isinstance(raised(lambda mode=mode: dl(mode, d / mode)), su.UpdateRejected) and not list((d / mode).iterdir()))
        check("B3 斷線：算網路問題、留半個檔", isinstance(raised(lambda: dl("cut", d / "cut")), httpx.HTTPError) and len(list((d / "cut").iterdir())) == 1)
        have = next((d / "cut").iterdir()).stat().st_size
        STATE["ranges"].clear()
        check("B3 再按一次從斷的地方接", dl("ok", d / "cut").read_bytes() == BODY and STATE["ranges"] == [f"bytes={have}-"] and have > 0, STATE["ranges"])
        raised(lambda: dl("cut", d / "nr"))
        check("B4 伺服器不支援續傳：從頭來", dl("norange", d / "nr").read_bytes() == BODY)
        raised(lambda: dl("cut", d / "br"))
        check("B4 續傳位置不對：拒絕", isinstance(raised(lambda: dl("badrange", d / "br")), su.UpdateRejected))
        ev = threading.Event()
        check("B5 取消：沒有可以安裝的檔", isinstance(raised(lambda: dl("ok", d / "x", ev, lambda a, b: ev.set())), su.UpdateCancelled)
              and not (d / "x" / NAME).exists())
        with su.LockedInstaller(p, m):
            check("B6 核對後到啟動前：不能改、不能換、不能刪", all(isinstance(raised(f), OSError) for f in (
                lambda: open(p, "r+b"), lambda: os.replace(p, d / "moved.exe"), p.unlink)))
        with open(p, "r+b") as f:
            f.write(b"\0\0\0\0")
        check("B6 下載後被換掉：啟動前擋下", isinstance(raised(lambda: su.LockedInstaller(p, m).__enter__()), su.UpdateRejected))
        check("B6 擋下之後鎖有放開", raised(p.unlink) is None)


def section_source(key):
    print("C. 來源")
    from app import self_update as U, signed_update as su

    for v, want in (("http://127.0.0.1:8123", "http://127.0.0.1:8123"), ("http://[::1]:8123/", "http://[::1]:8123"), ("https://127.0.0.1:1", None),
                    ("http://example.com:80", None), ("http://127.0.0.1.example.com:80", None), ("http://127.0.0.1@example.com:80", None),
                    ("http://user@127.0.0.1:80", None), ("http://localhost:80", None), ("http://127.0.0.1", None), ("http://127.0.0.1:99999", None),
                    ("http://127.0.0.1:80/x", None), ("file:///c:/x", None), ("", None), (None, None)):
        check(f"C1 試用來源 {v!r}", su.test_source(v) == want, su.test_source(v))
    m = su.Manifest("4.0.0", NAME, 1, "0" * 64)
    check("C2 正式網址", U.manifest_url() == "https://github.com/Ghost3995/evointerpreter/releases/latest/download/update.json"
          and U.installer_url(m) == f"https://github.com/Ghost3995/evointerpreter/releases/download/v4.0.0/{NAME}")

    def ok(url):
        return raised(lambda: U._guard(httpx.Request("GET", url))) is None

    check("C3 正式：GitHub 與它的下載主機可以", ok("https://github.com/x") and ok("https://release-assets.githubusercontent.com/x"))
    check("C3 正式：http、別的網站、像的網站、這台電腦都不行", not any(ok(u) for u in (
        "http://github.com/x", "https://example.com/x", "https://github.com.example.com/x", "https://evilgithubusercontent.com/x", "http://127.0.0.1:1/x")))
    U.PUBLIC_KEYS_HEX = ()
    orig = U.install_dir
    U.install_dir = lambda: Path(tempfile.gettempdir())
    check("C4 沒有內建公鑰：不能一鍵更新", U.can_install() is False)
    U.PUBLIC_KEYS_HEX = (key[:64].hex(),)
    check("C4 有公鑰、資料夾能寫：可以", U.can_install() is True)
    U.install_dir = lambda: Path(tempfile.gettempdir()) / "t375_no_such_dir"
    check("C4 資料夾不能寫：不行（照舊開下載頁面）", U.can_install() is False)
    U.install_dir = orig
    check("C4 開發模式：不行", U.can_install() is False)
    env = U.clean_env({"PATH": "p", "_PYI_APPLICATION_HOME_DIR": "x", "_MEIPASS2": "x", "QT_PLUGIN_PATH": "x", "QSG_RENDER_LOOP": "x",
                       "TLT_UPDATE_TEST": "x", "LOCALAPPDATA": "l"})
    check("C5 給安裝程式的環境不帶這個程式的變數", env == {"PATH": "p", "LOCALAPPDATA": "l"}, env)


def pump(app, cond, seconds=15.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False


def section_dialog(key, m, base):
    print("D. 更新視窗")
    from PySide6.QtWidgets import QApplication

    from app import i18n, self_update as U, signed_update as su, window_memory
    from app.update_dialog import UpdateDialog

    app = QApplication.instance() or QApplication([])
    d = Path(tempfile.mkdtemp(prefix="t375_dlg_"))
    U.USER_DATA_DIR = d
    window_memory.USER_DATA_DIR = d
    os.environ["TLT_UPDATE_TEST"] = base
    i18n.set_language("zh")
    listening = [False]
    started = []

    class Proc:
        def __init__(self):
            self.done, self.code = threading.Event(), 0

        def wait(self):
            self.done.wait(10)
            return self.code

    def fake_start(*a):  # 真的鎖住、核對過的檔案，只是不執行（兩個參數＝84e2423 的寫法，留著讓這支能在舊程式上跑出失敗）
        if len(a) == 2:
            with su.LockedInstaller(*a):
                pass
        else:
            assert a[0]._h is not None
            a[0].close()
        started.append(Proc())
        return started[-1]

    real_start, U.start_installer = U.start_installer, fake_start

    def new():
        dlg = UpdateDialog(m, lambda: listening[0])
        dlg.show()
        app.processEvents()
        return dlg

    STATE.update(mode="ok", paths=[])
    dlg = new()
    pump(app, lambda: False, 0.3)
    check("D1 只打開視窗：沒有下載任何東西（U27）", STATE["paths"] == [] and not (d / "updates").exists())
    check("D1 說明有新舊版本", "v4.0.0" in dlg.lbl.text() and dlg.btn_go.text() == "下載並更新", dlg.lbl.text())
    listening[0] = True
    dlg.btn_go.click()
    check("D2 監聽中下載好：不安裝，說明怎麼做", pump(app, lambda: dlg.btn_go.text() == "立即安裝") and not started and "監聽" in dlg.lbl.text(), dlg.lbl.text())
    dlg.btn_go.click()
    check("D2 還在監聽再按：還是不裝", not started)
    listening[0] = False
    dlg.btn_go.click()
    check("D3 停止之後按：安裝", pump(app, lambda: len(started) == 1) and not dlg.btn_go.isVisible() and "正在安裝" in dlg.lbl.text(), dlg.lbl.text())
    started[-1].code = 5
    started[-1].done.set()
    check("D4 安裝程式沒做完就結束：說清楚、可以再試", pump(app, lambda: "沒有完成" in dlg.lbl.text()) and dlg.btn_go.isVisible())
    dlg.close()

    def fresh():
        for p in (d / "updates").glob("*"):
            p.unlink()

    fresh()
    started.clear()
    STATE["mode"] = "tamper"
    dlg = new()
    dlg.btn_go.click()
    check("D5 檔案被改過：不安裝、說明、刪掉", pump(app, lambda: "安全檢查" in dlg.lbl.text()) and not started and not list((d / "updates").iterdir()))
    STATE["mode"] = "cut"
    dlg.btn_go.click()
    check("D6 斷線：可以繼續下載", pump(app, lambda: dlg.btn_go.isVisible() and dlg.btn_go.text() == "繼續下載") and not started)
    STATE.update(mode="ok", ranges=[])
    dlg.btn_go.click()
    check("D6 繼續：接著下載並安裝", pump(app, lambda: len(started) == 1) and str(STATE["ranges"][0]).startswith("bytes="), STATE["ranges"])
    started[-1].done.set()
    pump(app, lambda: "沒有完成" in dlg.lbl.text())
    dlg.close()

    fresh()
    started.clear()
    STATE.update(mode="slow", gate=threading.Event())
    dlg = new()
    dlg.btn_go.click()
    check("D7 下載中：有進度、沒有第二顆開始鍵", pump(app, lambda: dlg.bar.value() > 0) and not dlg.btn_go.isVisible() and dlg.btn_later.text() == "取消下載")
    dlg.btn_later.click()
    STATE["gate"].set()
    check("D7 取消＝關掉視窗並停止，不會自己裝起來", pump(app, lambda: not dlg.busy()) and not pump(app, lambda: bool(started), 0.4) and not dlg.isVisible())
    STATE["mode"] = "evil"
    fresh()
    dlg = new()
    dlg.btn_go.click()
    check("D8 被轉到別的網站：拒絕", pump(app, lambda: "安全檢查" in dlg.lbl.text()) and not started)
    orig, U.short_of_space = U.short_of_space, lambda _m: 3000
    STATE.update(mode="ok", paths=[])
    dlg.btn_go.click()
    check("D9 空間不夠：先說要多少、不下載", "3.0 GB" in dlg.lbl.text() and STATE["paths"] == [], dlg.lbl.text())
    U.short_of_space = orig
    dlg.close()

    section_dialog_inspector(app, d, m, U, su, started, listening, new, fresh)
    U.start_installer = real_start
    fake = d / "updates" / "real.exe"
    fake.write_bytes(Path(os.environ["SystemRoot"], "System32", "whoami.exe").read_bytes())
    rm = su.Manifest("4.0.0", fake.name, fake.stat().st_size, hashlib.sha256(fake.read_bytes()).hexdigest())
    proc = U.start_installer(U.prepare(fake, rm, threading.Event()))
    check("D10 鎖住檔案時真的啟動得了，參數有靜默與記錄檔", proc.wait(20) is not None and "/SILENT" in proc.args and any(a.startswith("/LOG=") for a in proc.args), proc.args)
    names = ("EvoInterpreter-Update-3.75.0.exe", "EvoInterpreter-Update-4.0.0.exe", "EvoInterpreter-Update-4.1.0.exe.0123456789abcdef.part", "note.txt")
    fresh()
    for n in names:
        (d / "updates" / n).write_bytes(b"x")
    U.cleanup("4.0.0")
    left = sorted(p.name for p in (d / "updates").iterdir())
    check("D11 裝好的安裝檔清掉，還沒裝的新版留著續傳", left == [names[2], names[3]], left)

    import update_relay

    rel = Path(tempfile.mkdtemp(prefix="t375_relay_"))
    (rel / NAME).write_bytes(BODY)
    import update_sign as K
    (rel / "update.json").write_bytes(K.envelope_for(key, rel / NAME, "4.0.0", 10))
    (rel / "secret.txt").write_text("x")
    srv = update_relay.make_server(rel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    os.environ["TLT_UPDATE_TEST"] = f"http://127.0.0.1:{srv.server_port}"
    fresh()
    got = U.check(current="3.75.0")
    p = U.download(got, lambda a, b: None, threading.Event())
    check("D12 轉接程式：查到新版、下載、核對都通", p.read_bytes() == BODY)
    with httpx.Client(trust_env=False) as c:
        check("D12 轉接程式只送那兩個檔", all(c.get(os.environ["TLT_UPDATE_TEST"] + x).status_code == 404 for x in ("/secret.txt", "/../secret.txt", "/")))
    srv.shutdown()
    os.environ["TLT_UPDATE_TEST"] = base


def hold(path, access, share):
    """別的程式（防毒）拿著檔案。"""
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.CreateFileW.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.CreateFileW(str(path), access, share, None, 3, 0, None)
    assert h != wintypes.HANDLE(-1).value, ctypes.get_last_error()
    return lambda: k.CloseHandle(h)


def section_dialog_inspector(app, d, m, U, su, started, listening, new, fresh):
    print("D13. 檢查員 2026-12-23 找到的四個問題")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from app.update_dialog import UpdateDialog

    dest = d / "updates" / NAME

    def slow():
        fresh()
        started.clear()
        STATE.update(mode="slow", gate=threading.Event())
        dlg = new()
        dlg.btn_go.click()
        assert pump(app, lambda dlg=dlg: dlg.bar.value() > 0)
        return dlg

    dlg = slow()
    QTest.keyClick(dlg, Qt.Key.Key_Escape)
    STATE["gate"].set()
    check("D13 下載中按 Esc＝取消：不會在背景下載完裝起來", pump(app, lambda dlg=dlg: not dlg.busy()) and not pump(app, lambda: bool(started), 0.6)
          and not dlg.isVisible() and dlg._cancel.is_set())
    dlg.show()
    pump(app, lambda dlg=dlg: dlg.btn_go.text() == "繼續下載", 3)
    STATE["mode"] = "ok"
    dlg.btn_go.click()
    check("D13 之後打開還能接著下載並安裝", pump(app, lambda: len(started) == 1), dlg.lbl.text())
    started[-1].done.set()
    pump(app, lambda dlg=dlg: "沒有完成" in dlg.lbl.text())
    STATE["ranges"].clear()
    dlg.btn_go.click()
    check("D14 安裝沒完成再試一次：不重新下載", pump(app, lambda: len(started) == 2) and STATE["ranges"] == [], STATE["ranges"])
    started[-1].done.set()
    pump(app, lambda dlg=dlg: "沒有完成" in dlg.lbl.text())
    dlg.close()

    real = U.download
    done, go = threading.Event(), threading.Event()

    def late(*a, **k):  # 真的下載好了，畫面還沒收到結果
        got = real(*a, **k)
        done.set()
        go.wait(10)
        return got

    U.download = late
    for how in ("取消下載", "Esc"):
        fresh()
        started.clear()
        done.clear()
        go.clear()
        dlg = new()
        dlg.btn_go.click()
        pump(app, done.is_set)
        if how == "Esc":
            QTest.keyClick(dlg, Qt.Key.Key_Escape)
        else:
            dlg.btn_later.click()
        go.set()
        check(f"D15 最後一塊收完才按{how}：不安裝、鎖有放開", pump(app, lambda dlg=dlg: not dlg.busy()) and not pump(app, lambda: bool(started), 0.5)
              and not dlg.isVisible() and raised(lambda: open(dest, "r+b").close()) is None, dlg.lbl.text())
        dlg.close()
    U.download = real

    from app import ui_overlay as O

    class Bridge:  # 真的 _update_blocked
        _is_running = _settings_open = _is_busy = False
        _video_queue = _deck_queue = None
        _update_blocked = O.OverlayBridge._update_blocked

    b = Bridge()
    for label, field in (("打開設定", "_settings_open"), ("開始監聽", "_is_running")):
        fresh()
        started.clear()
        STATE.update(mode="slow", gate=threading.Event())
        dlg = b._update_dlg = UpdateDialog(m, b._update_blocked)
        dlg.show()
        dlg.btn_go.click()
        pump(app, lambda dlg=dlg: dlg.bar.value() > 0)
        setattr(b, field, True)
        STATE["gate"].set()
        check(f"D19 下載中{label}：下載完不安裝、說明怎麼做", pump(app, lambda dlg=dlg: dlg.btn_go.text() == "立即安裝", 5) and not started, dlg.lbl.text())
        setattr(b, field, False)
        STATE["ranges"].clear()
        dlg.btn_go.click()
        check(f"D19 {label}結束後按立即安裝：裝，不重下", pump(app, lambda: len(started) == 1) and STATE["ranges"] == [], STATE["ranges"])
        for p in started:
            p.done.set()
        pump(app, lambda dlg=dlg: "沒有完成" in dlg.lbl.text(), 3)
        dlg.close()

    # 核對大檔要好幾秒：在背景做，畫面不能停；核對途中按取消、開設定都不能裝
    STATE["mode"] = "ok"
    slow_hash = su._hash_file
    where, gate = [], threading.Event()

    def hashing(path, cancel):
        where.append(threading.current_thread() is threading.main_thread())
        if path == dest:
            gate.wait(0 if where[-1] else 5)
        return slow_hash(path, cancel)

    su._hash_file = hashing
    for label in ("取消", "打開設定"):
        fresh()
        started.clear()
        where.clear()
        gate.clear()
        dlg = b._update_dlg = UpdateDialog(m, b._update_blocked)
        dlg.show()
        dlg.btn_go.click()
        pump(app, lambda: bool(where), 5)
        if label == "取消":
            dlg.btn_later.click()
        else:
            b._settings_open = True
        gate.set()
        pump(app, lambda dlg=dlg: not dlg.busy())
        check(f"D20 啟動前核對時{label}：不安裝；核對不在畫面執行緒", not pump(app, lambda: bool(started), 0.5) and where and not any(where), (where, dlg.lbl.text()))
        b._settings_open = False
        dlg.close()
    su._hash_file = slow_hash

    fresh()
    started.clear()
    wait, su.BUSY_WAIT_S = getattr(su, "BUSY_WAIT_S", 0), 0.5
    release = [None]
    for access, share, label in ((0x80010000, 7, "許刪"), (0xC0000000, 3, "不許刪")):
        fresh()

        def held(*a, access=access, share=share, **k):
            got = real(*a, **k)
            release[0] = hold(got, access, share)
            return got

        U.download = held
        dlg = new()
        dlg.btn_go.click()
        ok = pump(app, lambda dlg=dlg: "其他程式使用" in dlg.lbl.text(), 8)
        check(f"D16 剛下載的檔被別的程式拿著（{label}）：說清楚、好檔留著、可以再試", ok and dest.exists() and not started
              and dlg.btn_go.text() == "再試一次" and dlg.btn_go.isVisible(), (dlg.lbl.text(), dest.exists()))
        release[0]()
        U.download = real
        STATE["ranges"].clear()
        dlg.btn_go.click()
        check(f"D16 放開後再試（{label}）：裝，不重下", pump(app, lambda: len(started) == 1, 5) and STATE["ranges"] == [], (dlg.lbl.text(), STATE["ranges"]))
        for p in started:
            p.done.set()
        pump(app, lambda dlg=dlg: "沒有完成" in dlg.lbl.text(), 3)
        started.clear()
        dlg.close()
    def gone(*a, **k):  # 下載好、核對前被防毒移走
        got = real(*a, **k)
        got.unlink()
        return got

    fresh()
    U.download = gone
    dlg = new()
    dlg.btn_go.click()
    check("D21 安裝檔不見了：說要重新下載，不說「不用重新下載」", pump(app, lambda dlg=dlg: "不見了" in dlg.lbl.text(), 8) and not started, dlg.lbl.text())
    U.download = real
    dlg.btn_go.click()
    check("D21 再試一次：重新下載並安裝", pump(app, lambda: len(started) == 1), dlg.lbl.text())
    check("D21 安裝程式啟動後算忙碌，不會被換成新的視窗", dlg.installing and dlg.busy())
    failed = []
    dlg.installFailed.connect(lambda: failed.append(1))
    started[-1].done.set()
    check("D21 安裝沒做完：恢復，而且通知主程式", pump(app, lambda: bool(failed)) and not dlg.installing and not dlg.busy())
    started.clear()
    fresh()
    dlg.btn_go.click()
    pump(app, lambda: len(started) == 1)
    started[-1].done.set()
    pump(app, lambda dlg=dlg: "沒有完成" in dlg.lbl.text())
    started.clear()
    su.BUSY_WAIT_S = 6.0
    release = hold(dest, 0xC0000000, 1)
    threading.Timer(0.7, release).start()
    STATE["ranges"].clear()
    dlg.btn_go.click()
    check("D16 只是掃描一下子：自己等到放開就裝，不重下", pump(app, lambda: len(started) == 1) and STATE["ranges"] == [], dlg.lbl.text())
    started[-1].done.set()
    pump(app, lambda dlg=dlg: "沒有完成" in dlg.lbl.text())
    fresh()
    (d / "updates" / f"{NAME}.{m.sha256[:16]}.part").write_bytes(BODY[:1000])
    release = hold(d / "updates" / f"{NAME}.{m.sha256[:16]}.part", 0xC0000000, 1)
    su.BUSY_WAIT_S = 0.5
    dlg.btn_go.click()
    check("D16 半個檔被拿著也一樣說清楚", pump(app, lambda dlg=dlg: "其他程式使用" in dlg.lbl.text(), 8), dlg.lbl.text())
    release()
    su.BUSY_WAIT_S = wait
    dest.write_bytes(BODY[:-1] + b"?")
    STATE["ranges"].clear()
    started.clear()
    dlg.btn_go.click()
    check("D17 之前下載好的檔被換過：丟掉重下，不拿來裝", pump(app, lambda: len(started) == 1) and len(STATE["ranges"]) == 1 and dest.read_bytes() == BODY)
    started[-1].done.set()
    pump(app, lambda dlg=dlg: "沒有完成" in dlg.lbl.text())
    listening[0] = True
    dlg.btn_go.click()
    pump(app, lambda dlg=dlg: dlg.btn_go.text() == "立即安裝")
    dlg.close()
    dlg = new()
    listening[0] = False
    STATE["ranges"].clear()
    dlg.btn_go.click()
    check("D18 下載好但當時在監聽、之後重開：不重新下載", pump(app, lambda: len(started) == 2) and STATE["ranges"] == [])
    started[-1].done.set()
    pump(app, lambda dlg=dlg: "沒有完成" in dlg.lbl.text())
    dlg.close()


def section_flow(key):
    print("E. 檢查更新的流程")
    import update_sign as K
    from app import self_update as U, updater

    raw = json.dumps({**GOOD, "version": "4.1.0", "file": "EvoInterpreter-Setup-v4.1.0.exe"}).encode()  # 比現在的版本新
    STATE.update(mode="ok", envelope=__import__("app.signed_update", fromlist=["x"]).make_envelope(raw, K.sign(key, raw)))
    old_calls = []
    orig = updater.fetch_latest, U.can_install
    updater.fetch_latest = lambda repo="": old_calls.append(repo) or updater.UpdateInfo("99.0.0", "https://github.com/old")
    U.can_install = lambda: True
    try:
        info = updater.check_for_update()
        check("E1 有簽章過的新版：可以一鍵更新", info.version == "4.1.0" and info.manifest is not None and not old_calls, info)
        STATE["mode"] = "404"
        info = updater.check_for_update()
        check("E2 新的還沒公開：照舊查舊的下載頁面", info.version == "99.0.0" and info.manifest is None and len(old_calls) == 1)
        STATE["mode"] = "500"
        exc = raised(updater.check_for_update)
        check("E3 GitHub 出錯：說連不上，不當成已是最新", isinstance(exc, updater.UpdateCheckError), exc)
        STATE.update(mode="ok", envelope=b"{}")
        exc = raised(updater.check_for_update)
        check("E4 說明檔不可信：不更新並說明", isinstance(exc, updater.UpdateCheckError) and "安全檢查" in str(exc), exc)
        newer = json.dumps({**GOOD, "version": "0.0.1"}).encode()
        STATE["envelope"] = __import__("app.signed_update", fromlist=["x"]).make_envelope(newer, K.sign(key, newer))
        check("E5 已是最新：回 None", updater.check_for_update() is None)
        U.can_install = lambda: False
        STATE["paths"].clear()
        check("E6 不能一鍵更新的電腦：完全照舊", updater.check_for_update().manifest is None and STATE["paths"] == [])
    finally:
        updater.fetch_latest, U.can_install = orig
    src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    body = src.split("def open_update_dialog", 1)[1].split("\n    def ", 1)[0]
    check("E7 更新視窗不阻塞（#70）、設定開著時等它關", ".exec(" not in body and "_settings_open" in body)


def section_flow_bridge():
    print("E8. 真的 OverlayBridge：通知、設定開著、監聽中")
    from PySide6.QtWidgets import QApplication

    from app import signed_update as su, ui_overlay as O, updater

    app = QApplication.instance() or QApplication([])

    class Fake:
        _disposed, _settings_open, _is_running, _is_busy = False, True, False, False
        _on_update_install_failed = staticmethod(lambda: None)
        _update_dlg = _update_after_settings = _video_queue = _deck_queue = None
        _dialog_style = staticmethod(lambda: "")
        _update_blocked = O.OverlayBridge._update_blocked

    b = Fake()
    info = updater.UpdateInfo("4.0.0", "u", manifest=su.Manifest("4.0.0", NAME, 5, "0" * 64))
    O.OverlayBridge.open_update_dialog(b, info)
    check("E8 設定開著：先記著，不開按不到的視窗", b._update_dlg is None and b._update_after_settings is info)
    b._settings_open = False
    O.OverlayBridge.open_update_dialog(b, info)
    first = b._update_dlg
    O.OverlayBridge.open_update_dialog(b, info)
    check("E8 設定關了：打開；再點一次是同一個視窗", first is not None and first.isVisible() and b._update_dlg is first)
    b._is_running = True
    check("E8 監聽中＝不能安裝", first._blocked() is True)
    b._is_running = False
    b._video_queue = type("Q", (), {"busy": lambda self: True})()
    check("E8 影片字幕製作中＝不能安裝", first._blocked() is True)
    b._video_queue = None
    check("E8 都停了：可以安裝（更新視窗自己不算）", first._blocked() is False)
    b._is_busy = True
    check("E8 正在啟動監聽＝不能安裝", first._blocked() is True)
    b._is_busy = False
    b._settings_open = True
    check("E8 下載中打開設定＝不能安裝（改到一半的設定不能不見）", first._blocked() is True)
    b._settings_open = False
    from PySide6.QtWidgets import QDialog

    other = QDialog()
    other.show()
    check("E8 還開著別的視窗＝不能安裝", first._blocked() is True)
    other.close()
    check("E8 關掉就可以", first._blocked() is False)
    first.close()
    app.processEvents()


def section_installing():
    print("E9. 安裝程式啟動後、關掉程式前：真的 OverlayBridge")
    from PySide6.QtWidgets import QApplication

    import app.config as C
    from app import signed_update as su, ui_overlay as O, updater
    from app.ui_overlay import OverlayBridge

    app = QApplication.instance() or QApplication([])
    b = OverlayBridge(C.AppConfig(wizard_done=True, auto_start_meeting=True))
    try:
        starts, opened = [], []
        b.start_requested.connect(lambda: starts.append(1))
        real_dialog, O.SettingsDialog = O.SettingsDialog, lambda *a, **k: opened.append(1) or (_ for _ in ()).throw(RuntimeError("opened"))
        b._is_ready = True
        b.open_update_dialog(updater.UpdateInfo("4.0.0", "u", manifest=su.Manifest("4.0.0", NAME, 5, "0" * 64)))
        dlg = b._update_dlg
        dlg.installing = True
        b.toggleRunning()
        check("E9 按開始（按鈕、快捷鍵、系統匣同一個）：不開始、說明原因", not starts and not b._is_busy and "正在安裝" in b._status_text, b._status_text)
        b.openSettings()
        check("E9 開設定：不開", not opened)
        # 真的麥克風監看先停掉：它晚到的「Teams 沒在用麥克風」會蓋掉下面假的（2026-12-23 完整測試紅過一次）
        if b._mic_watch is not None:
            b._mic_watch.stop()
        app.processEvents()
        b._mic_watch = type("W", (), {"stop": lambda self: None})()
        clock = [100.0]
        b._auto_meeting._clock = lambda: clock[0]
        b._auto_meeting.mic(True)
        clock[0] += 60
        b._auto_meeting_check()
        check("E9 會議自動開始：先不開始，也不記成已開始", not starts and not b._auto_meeting.auto_started)
        dlg._on_installer_exit(5)
        check("E9 安裝沒做完：會議自動開始補上", pump(app, lambda: starts == [1]) and b._auto_meeting.auto_started, (starts, b._status_text))
        b._is_busy, b._is_running = False, True
        dlg.installing = True
        stops = []
        b.stop_requested.connect(lambda: stops.append(1))
        b.toggleRunning()
        check("E9 停止監聽永遠可以按", stops == [1])
        dlg.installing = False
        dlg.close()
    finally:
        O.SettingsDialog = real_dialog
        b.cleanup()
        app.processEvents()


def section_settings_file():
    print("F. #104、#105")
    from app import config as C, safe_file
    from app.translator import FREE_PROVIDERS, ONLINE_PROVIDER_KEYS, LiveTranslator

    d = Path(tempfile.mkdtemp(prefix="t375_cfg_"))
    C.USER_DATA_DIR, C.CONFIG_PATH = d, d / "config.json"
    C.AppConfig(translator_provider="offline_nmt", glossary={"Kestrel": "紅隼"}, wizard_done=True, perf_profile="custom").save()
    lock = Locked(C.CONFIG_PATH)
    try:
        cfg = C.AppConfig.load()
    finally:
        lock.release()
    check("F1 設定檔鎖著：不用會連網路的翻譯", cfg.translator_provider == "offline_nmt" and cfg.translator_provider not in ONLINE_PROVIDER_KEYS
          and cfg.translator_provider in FREE_PROVIDERS, cfg.translator_provider)
    check("F1 真的翻譯流程選到離線", LiveTranslator(cfg)._resolve_endpoint(cfg)[0] == "offline")
    check("F1 語音辨識也在這台電腦", cfg.asr_provider == "local_whisper", cfg.asr_provider)
    raw = C.CONFIG_PATH.read_text(encoding="utf-8")
    C.CONFIG_PATH.write_text(raw, encoding="utf-8-sig")
    cfg = C.AppConfig.load()
    check("F2 設定檔被存成帶 BOM：設定都在、不當成壞掉", cfg.glossary == {"Kestrel": "紅隼"} and not list(d.glob("config.broken-*")), cfg.glossary)
    cfg.save()
    check("F2 存檔後恢復成一般 UTF-8", not C.CONFIG_PATH.read_bytes().startswith(b"\xef\xbb\xbf"))
    (d / "x.json").write_text("a\ufeffb", encoding="utf-8")
    check("F2 只拿掉開頭那一個", safe_file.read_text(d / "x.json") == "a\ufeffb")


def section_i18n():
    print("G. 介面字與打包")
    import re

    from app import i18n, updater

    texts = set()
    for f in ("update_dialog.py",):
        src = (ROOT / "app" / f).read_text(encoding="utf-8")
        texts |= set(re.findall(r'i18n\.t\("([^"]+)"\)', src)) | set(re.findall(r'"([^"]*[\u4e00-\u9fff][^"]*)"(?=, self\.|\) -> None)', src))
        texts |= set(re.findall(r'later="([^"]+)"', src))
    texts |= {"點此更新", "有新版本 v{new}。關閉設定視窗後，就會開啟更新視窗。", updater.BAD_SIGNATURE_MSG, "這次只用這台電腦上的翻譯，文字不會送到網路上。"}
    check("G1 收集到的句子夠多（沒有漏看）", len(texts) >= 20, sorted(texts))
    for lang in ("en", "ja", "ko", "vi", "th", "id", "es", "de", "fr", "pt"):
        table = json.loads((ROOT / "app" / f"i18n_{lang}.json").read_text(encoding="utf-8"))["strings"]
        miss = [t for t in texts if not table.get(t)]
        bad = [t for t in texts if table.get(t) and set(re.findall(r"{\w+}", t)) != set(re.findall(r"{\w+}", table[t]))]
        check(f"G2 {lang}：每句都有、代號都在", not miss and not bad, (miss, bad))
    check("G3 英文介面的錯誤整句是英文", not i18n.has_cjk(i18n.t_en(f"無法檢查更新：{updater.BAD_SIGNATURE_MSG}")))
    iss = (ROOT / "installer" / "setup_patch.iss").read_text(encoding="utf-8-sig")
    check("G4 簽章工具不進安裝檔", "tools" not in iss and "update_sign" not in iss)


def main() -> int:
    logging.disable(logging.CRITICAL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Srv)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    box: dict = {}

    def manifest():
        from app import signed_update as su

        box["key"] = section_manifest()
        box["m"] = su.Manifest("4.0.0", NAME, len(BODY), GOOD["sha256"], 10)

    for fn in (section_settings_file, manifest, lambda: section_download(box["m"], f"{base}/download/v4.0.0/{NAME}"), lambda: section_source(box["key"]),
               lambda: section_dialog(box["key"], box["m"], base), lambda: section_flow(box["key"]), section_flow_bridge, section_installing, section_i18n):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check("section ran without exceptions", False, repr(exc))
    srv.shutdown()
    print(f"passed {PASSES}, failed {len(FAILS)}")
    print("SOME_375_CHECKS_FAILED" if FAILS else "ALL_375_PASSED")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
