# -*- coding: utf-8 -*-
"""v4.0.3、v4.0.4：公開前清查的修正（#108–#124）。全部鎖螢幕可跑：不開看得到的視窗、只連這台電腦的假伺服器、不下載。

A 雲端模型：預設不是停用的、舊設定自動換、模型不存在說清楚、不收的參數拿掉重送（#108）
B 個人資訊與授權全文：原始碼裡沒有這台電腦的帳號／電腦名稱、沒有使用者的原話；每個元件都有條文（#109）
C 金鑰一家一把：升級、換服務、存檔加密、給同事的設定包不帶（#110）
D 同時只開一個：真的開第二個行程（#111）
E 第一次下載語音模型：大小、進度、沒網路、空間不夠、再試一次（#112）
F 沒有試用期的字眼（#113）
G 回報預覽列出每個檔；有空格的使用者名稱也遮（#114）；漏翻檢查在 test_i18n_scan（#115）
H README：未簽章與 SHA-256、檔名、版本、連結的檔案都在（#116）
I 舊的 Windows 10 抓不到單一程式的聲音時說清楚（#117）
J 智慧自動：本機位址沒開就不要每句先試（#118）
K 精靈的目標語言跟著介面語言；新安裝詞彙表是空的（#119）

舊版（4.0.2）跑這支要失敗。
"""
from __future__ import annotations

import errno
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
TMP = Path(tempfile.mkdtemp(prefix="ei403_"))

import app.config as cfg_mod  # noqa: E402

cfg_mod.USER_DATA_DIR = TMP / "user"
cfg_mod.CONFIG_PATH = TMP / "user" / "config.json"
cfg_mod.OFFLINE_MODELS_DIR = TMP / "user" / "offline_models"
(TMP / "user").mkdir()

from app import cloud_models as cm  # noqa: E402
from app import i18n  # noqa: E402
from app.config import AppConfig  # noqa: E402

FAILS: list = []
PASSES = 0


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}  -> {detail!r}"[:700])


def raised(fn):
    try:
        fn()
    except BaseException as exc:  # noqa: BLE001
        return exc
    return None


def key(prefix: str) -> str:
    return prefix + "test" + "0123456789" * 4  # 假金鑰（執行時才組出來，secret_scan 不會誤報）


def load_config(raw: dict) -> AppConfig:
    cfg_mod.CONFIG_PATH.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    cfg_mod.model_replaced = None
    return AppConfig.load()


# ---------------------------------------------------------------- A
class Fake(BaseHTTPRequestHandler):
    bodies: list = []
    auth: list = []
    mode = "ok"

    def log_message(self, *_a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):  # noqa: N802
        self._json({"data": [{"id": "only-model"}]})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        Fake.bodies.append(body)
        Fake.auth.append(self.headers.get("Authorization", ""))
        if Fake.mode == "gone":
            return self._json({"error": {"code": "model_decommissioned", "message": "The model `x` has been decommissioned"}}, 400)
        if Fake.mode == "picky" and set(body) - {"model", "messages", "stream"}:
            return self._json({"error": {"message": "Unsupported parameter: 'temperature' is not supported with this model."}}, 400)
        return self._json({"choices": [{"message": {"content": "我們下週出貨。"}}]})


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    srv.handle_error = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/v1"


def section_a():
    print("[A] 雲端模型")
    from app import meeting_summary
    from app.config import PROVIDER_PRESETS

    retired = {"llama-3.3-70b-versatile", "deepseek-chat", "gemini-2.5-flash", "gpt-4o-mini", "qwen/qwen3.6-27b"}
    used = {k: v["default_model"] for k, v in PROVIDER_PRESETS.items() if cm.host_of(v["base_url"]) in cm.DEFAULT_MODELS}
    check("五家雲端的預設模型都不是停用的", len(used) == 5 and not retired & set(used.values()), used)
    check("會後摘要借用辨識金鑰時也不用停用的模型", not retired & set(meeting_summary.STT_CHAT_MODELS.values()), meeting_summary.STT_CHAT_MODELS)
    for host, names in cm.REPLACED_MODELS.items():
        olds = list(names)
        cfg = load_config({"config_version": 17, "translator_provider": "custom", "translator_base_url": f"https://{host}/v1",
                           "translator_model": olds[0]})
        check(f"舊設定的 {olds[0]} 自動換成 {cm.DEFAULT_MODELS[host]}", cfg.translator_model == cm.DEFAULT_MODELS[host]
              and cfg_mod.model_replaced == (olds[0], cm.DEFAULT_MODELS[host]), (cfg.translator_model, cfg_mod.model_replaced))
    cfg = load_config({"config_version": 17, "translator_base_url": "https://api.groq.com/openai/v1", "translator_model": "my-own-model"})
    check("使用者自己選的模型不動", cfg.translator_model == "my-own-model" and cfg_mod.model_replaced is None, cfg.translator_model)
    cfg = load_config({"config_version": 17, "translator_base_url": "http://127.0.0.1:1234/v1", "translator_model": "gpt-4o-mini"})
    check("同名但不是那一家的也不動", cfg.translator_model == "gpt-4o-mini", cfg.translator_model)

    openai = {"config_version": 18, "translator_base_url": "https://api.openai.com/v1", "translator_model": "gpt-4o-mini"}
    if cm.date.today().isoformat() < "2027-01-14":
        check("還沒停用的模型，使用者選回去就照他的（U1）", load_config(openai).translator_model == "gpt-4o-mini", "")
    check("過了停用日才換", cm.current_model(openai["translator_base_url"], "gpt-4o-mini", False, "2027-01-13") == "gpt-4o-mini"
          and cm.current_model(openai["translator_base_url"], "gpt-4o-mini", False, "2027-01-14") == cm.DEFAULT_MODELS[cm.HOST_OPENAI])

    base = {"model": "x", "messages": [], "temperature": 0.1, "max_tokens": 300, "frequency_penalty": 0.1, "stop": ["\n"]}
    p = cm.tune_payload("https://api.openai.com/v1", {**base, "model": "gpt-6-luna"})
    check("OpenAI 新模型：不送取樣參數、思考關掉、上限夠大", not {"temperature", "stop", "max_tokens", "frequency_penalty"} & set(p)
          and p.get("reasoning_effort") == "none" and p.get("max_completion_tokens") == cm.REASONING_MAX_TOKENS, p)
    p = cm.tune_payload("https://api.deepseek.com/v1", {**base, "model": "deepseek-flash"})
    check("DeepSeek：即時字幕關掉思考", p.get("thinking") == {"type": "disabled"}, p)
    p = cm.tune_payload("http://127.0.0.1:1234/v1", dict(base))
    check("本機 LLM 的請求一個字都沒變", p == base, p)

    from app import translator as tr_mod

    srv, url = serve()
    real = tr_mod._is_loopback_url
    tr_mod._is_loopback_url = lambda u: False  # 當成雲端
    try:
        def make():
            c = AppConfig(translator_provider="custom", translator_base_url=url, translator_model="m1", translator_api_key="k",
                          source_language="en", target_language="zh-TW")
            return tr_mod.LiveTranslator(c)

        Fake.mode = "picky"
        Fake.bodies.clear()
        t = make()
        out = t.translate("We ship next week.", detected_lang="en")
        n = len(Fake.bodies)
        check("伺服器不收某個參數：拿掉再送一次就翻出來", out == "我們下週出貨。" and n == 2, (out, n))
        t.translate("We ship the camera next month.", detected_lang="en")
        check("之後同一個模型直接用不帶參數的（不會每句送兩次）", len(Fake.bodies) == n + 1, len(Fake.bodies))
        t.close()
        gone = [(400, "The model `x-1` has been deprecated"), (404, "This model is no longer available"),
                (404, "models/gemini-1 is no longer supported"),
                (400, r'{"error":{"message":"The model \"x-1\" has been deprecated"}}'), (400, "model_decommissioned: the model was removed")]
        param = "`temperature` is deprecated for this model."
        check("「這個參數 deprecated」不當成模型停用（#122）", all(cm.is_model_missing(*g) for g in gone)
              and not cm.is_model_missing(400, param) and cm.is_param_error(400, param), [g for g in gone if not cm.is_model_missing(*g)])
        Fake.mode = "gone"
        t = make()
        err = raised(lambda: t.translate("We ship next week.", detected_lang="en"))
        check("模型停用：說是哪一個、去哪裡重選", err is not None and "m1" in str(err) and "偵測模型" in str(err), err)
        t.close()
        ep = meeting_summary.SummaryEndpoint(base_url=url, api_key="k", model="m2", label="x", is_cloud=True)
        err = raised(lambda: meeting_summary._chat(ep, "摘要"))
        check("會後摘要：模型停用也說清楚", err is not None and "m2" in str(err) and "停用" in str(err) and "API 錯誤" not in str(err), err)
        Fake.mode = "picky"
        Fake.bodies.clear()
        got = [meeting_summary._chat(ep, "摘要"), meeting_summary._chat(ep, "摘要")]
        check("會後摘要：不收的參數拿掉再送，之後直接不帶", got == ["我們下週出貨。"] * 2 and len(Fake.bodies) == 3, (got, len(Fake.bodies)))
    finally:
        tr_mod._is_loopback_url = real
        Fake.mode = "ok"
        srv.shutdown()


# ---------------------------------------------------------------- B
def _public_files():
    """會放進公開 repo 的文字檔（HANDOFF.md 和設計草稿不放）。"""
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True).stdout.decode("utf-8")
    for f in out.split("\0"):
        if not f or f == "HANDOFF.md" or f.startswith((".stitch/", "app/licenses/third-party/", "app/data/")):
            continue
        p = ROOT / f
        if p.suffix.lower() in {".py", ".md", ".qml", ".json", ".ps1", ".iss", ".spec", ".tsv", ".txt", ".cs", ".bat", ".toml", ".yml"} and p.is_file():
            yield f, p.read_text(encoding="utf-8", errors="replace")


def section_b():
    print("[B] 個人資訊、授權全文")
    # 不把要找的名字寫在這裡：用這台電腦自己的帳號和電腦名稱去找（開發機上跑就是開發者的）
    names = {n for n in (os.environ.get("COMPUTERNAME", ""), Path(os.environ.get("USERPROFILE") or "x").name) if len(n) >= 6}
    mail = subprocess.run(["git", "config", "user.email"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    if "@" in mail and "noreply" not in mail:
        names.add(mail)
    quote = re.compile(r"使用者(?:（|\(|\s)?\s?(?:20\d\d-)?\d{1,2}[-/]\d{1,2}|使用者(?:的話|原話|拍板|親口)|使用者回報|使用者截圖|使用者[：:]「")
    me = {"tests/test_403.py"}
    who, said, n = [], [], 0
    for f, text in _public_files():
        n += 1
        low = text.lower()
        who += [f for name in names if name.lower() in low]
        if f not in me:
            said += [f"{f}:{i}" for i, ln in enumerate(text.splitlines(), 1) if quote.search(ln)]
    check(f"公開的檔案裡沒有這台電腦的帳號、電腦名稱、信箱（{n} 個檔）", n > 200 and not who, sorted(set(who))[:8])
    check("沒有使用者的原話或私下日期", not said, said[:8])

    sys.path.insert(0, str(ROOT / "tools"))
    import collect_licenses as cl

    have = {p.stem for p in cl.OUT.glob("*.txt")}
    check(f"授權全文 {len(have)} 份，每份都有內容", len(have) >= 50 and all(p.stat().st_size > 60 for p in cl.OUT.glob("*.txt")), len(have))
    import importlib.metadata as md

    skip = {cl_name.lower() for cl_name in (cl.DEV_ONLY | cl.NVIDIA_DOWNLOAD | cl.QT)} | {"pyinstaller", "pip", "setuptools"}
    want = {re.sub(r"[-_.]+", "-", d.metadata["Name"].lower()) for d in md.distributions()} - skip
    norm = {re.sub(r"[-_.]+", "-", h.lower()) for h in have}
    check("會打包的每個 Python 套件都有條文", not want - norm, sorted(want - norm))
    fake = TMP / "fakedist"
    fake.mkdir()
    (fake / "a.exe").write_bytes(b"\0" + f"C:\\Users\\{Path.home().name}\\src\\a.pdb".encode() + b"\0")
    (fake / "b.exe").write_bytes(f"C:\\Users\\{Path.home().name}\\src".encode("utf-16le"))
    (fake / "c.exe").write_bytes(b"/_/audio_helper/obj/x.cs")
    check("打包檢查抓得到 exe 裡留著的開發電腦路徑（#120）", cl.build_paths(fake) == ["a.exe", "b.exe"], cl.build_paths(fake))
    helper = ROOT / "audio_helper" / "publish_standalone"
    check("錄音小程式裡沒有開發電腦的路徑，也沒有附符號檔", (helper / "TeamsAudioCapture.exe").is_file() and not cl.build_paths(helper)
          and not list(helper.glob("*.pdb")), cl.build_paths(helper))
    build = (ROOT / "installer" / "build_release.ps1").read_text(encoding="utf-8-sig")
    check("打包腳本在做安裝檔之前檢查條文", 0 < build.find("collect_licenses.py") < build.find("& $iscc"), "")


# ---------------------------------------------------------------- C
def section_c():
    print("[C] 金鑰一家一把")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    groq, gem = "https://api.groq.com/openai/v1", "https://generativelanguage.googleapis.com/v1beta/openai"
    k_groq, k_gem = key("gsk_"), key("AIza")
    cfg = load_config({"config_version": 17, "translator_provider": "groq", "translator_base_url": groq, "translator_api_key": k_groq,
                       "translator_model": "openai/gpt-oss-120b"})
    check("升級：金鑰收到它自己那一家，欄位照舊", cfg.translator_api_keys == {cm.HOST_GROQ: k_groq} and cfg.translator_api_key == k_groq,
          (list(cfg.translator_api_keys), bool(cfg.translator_api_key)))
    cfg = load_config({"config_version": 17, "translator_provider": "gemini", "translator_base_url": gem, "translator_api_key": k_groq})
    check("升級：看得出是別家的金鑰不會留在這一家", cfg.translator_api_key == "" and cfg.translator_api_keys == {cm.HOST_GROQ: k_groq},
          list(cfg.translator_api_keys))
    cfg.translator_api_keys = {cm.HOST_GROQ: k_groq, cm.HOST_GEMINI: k_gem}
    cfg.save()
    raw = cfg_mod.CONFIG_PATH.read_text(encoding="utf-8")
    check("存檔裡沒有明文金鑰", k_groq not in raw and k_gem not in raw and cm.HOST_GEMINI in raw)
    check("讀回來一樣", AppConfig.load().translator_api_keys == cfg.translator_api_keys)

    from app.ui_overlay import SettingsDialog

    cfg = AppConfig(translator_provider="groq", translator_base_url=groq, translator_api_key=k_groq, translator_model="openai/gpt-oss-120b",
                    translator_api_keys={cm.HOST_GROQ: k_groq})
    sd = SettingsDialog(cfg)
    try:
        box = sd.cmb_provider

        def pick(name):
            i = box.findData(name)
            box.setCurrentIndex(i)
            app.processEvents()
            return sd.txt_trans_key.text(), sd.txt_trans_url.text(), sd.cmb_trans_model.currentText()

        got = pick("gemini")
        check("設定視窗換到 Gemini：金鑰欄位是空的（不把 Groq 的送過去）", got[0] == "" and cm.host_of(got[1]) == cm.HOST_GEMINI, got[1:])
        check("模型也換成 Gemini 的預設", got[2] == cm.DEFAULT_MODELS[cm.HOST_GEMINI], got[2])
        sd.txt_trans_key.setText(k_gem)
        got = pick("groq")
        check("換回 Groq：原本的金鑰回來了", got[0] == k_groq, bool(got[0]))
        got = pick("gemini")
        check("再換到 Gemini：剛剛打的也記著", got[0] == k_gem, bool(got[0]))
    finally:
        sd.deleteLater()

    from PySide6.QtWidgets import QLineEdit

    k_openai, openai = key("sk-proj-"), "https://api.openai.com/v1"
    url_box, key_box = QLineEdit(groq), QLineEdit()
    slot = cm.KeySlot(url_box, key_box)
    slot.load({cm.HOST_GROQ: k_groq}, groq, k_groq)
    key_box.selectAll()
    key_box.insert(k_openai)  # 使用者先貼新金鑰，再改網址（#121）
    url_box.setText(openai)
    slot.sync()
    check("先貼 OpenAI 金鑰再把網址改過去：金鑰留著，Groq 那把沒被蓋掉", key_box.text() == k_openai
          and slot.stored() == {cm.HOST_GROQ: k_groq, cm.HOST_OPENAI: k_openai}, sorted(slot.stored()))
    slot.load({cm.HOST_GROQ: k_groq}, groq, k_groq)
    key_box.selectAll()
    key_box.insert(k_openai)
    url_box.setText(gem)
    slot.sync()
    check("改到第三家：不把 OpenAI 的送過去，收到它自己那一家", key_box.text() == ""
          and slot.stored() == {cm.HOST_GROQ: k_groq, cm.HOST_OPENAI: k_openai}, sorted(slot.stored()))

    k_plain = "sk-" + "0123456789abcdef" * 2  # 好幾家都用 sk-，看不出是哪一家，但一定不是 Groq 的（#123）
    for name, new_url in (("OpenAI", openai), ("DeepSeek", "https://api.deepseek.com")):
        slot.load({cm.HOST_GROQ: k_groq}, groq, k_groq)
        url_box.setText(groq)
        key_box.selectAll()
        key_box.insert(k_plain)
        url_box.setText(new_url)
        slot.sync()
        check(f"Groq 網址下先貼 sk- 金鑰再改成 {name}：金鑰留著，Groq 那把沒被蓋掉", key_box.text() == k_plain
              and slot.stored() == {cm.HOST_GROQ: k_groq, cm.host_of(new_url): k_plain}, sorted(slot.stored()))
    slot.load({cm.HOST_GROQ: k_groq}, groq, k_groq)
    url_box.setText(groq)
    key_box.selectAll()
    key_box.insert(k_plain)
    url_box.setText(openai)
    slot.sync(typed_ok=False)
    check("改用選單換服務：認不出的金鑰不存到 Groq 名下", key_box.text() == "" and slot.stored() == {cm.HOST_GROQ: k_groq}, sorted(slot.stored()))
    slot.load({cm.HOST_GROQ: k_groq}, groq, k_groq)
    url_box.setText(groq)
    key_box.selectAll()
    key_box.insert(k_groq + "new")
    url_box.setText(openai)
    slot.sync()
    check("換了一把新的 Groq 金鑰再改網址：存回 Groq，不送給 OpenAI", key_box.text() == "" and slot.stored() == {cm.HOST_GROQ: k_groq + "new"}, sorted(slot.stored()))

    from app import team_pack

    load_config({"config_version": 18, "translator_base_url": groq, "translator_api_key": k_groq,
                 "translator_api_keys": {cm.HOST_GROQ: k_groq, cm.HOST_GEMINI: k_gem}, "stt_api_keys": {cm.HOST_GROQ: k_groq}})
    import zipfile

    pack = TMP / "move.zip"
    made = team_pack.export_move(pack, team_pack.Places.here())
    with zipfile.ZipFile(pack) as z:
        body = b"".join(z.read(n) for n in z.namelist()).decode("utf-8")
        moved = json.loads(z.read("config.json"))
    check("搬到新電腦的包：每一家的金鑰都清空（#120）", not any(moved.get(k) for k in ("translator_api_key", "stt_api_key", "translator_api_keys", "stt_api_keys"))
          and "dpapi:" not in body and k_groq not in body and made is not None, {k: bool(moved.get(k)) for k in moved if "api_key" in k})
    check("給同事的設定包不帶任何一把", {"translator_api_keys", "stt_api_keys", "translator_api_key", "stt_api_key"} <= set(team_pack.KEEP_HERE))


# ---------------------------------------------------------------- D
CHILD = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from app import single_instance as si
one = si.SingleInstance(sys.argv[2])
mode = sys.argv[3]
if mode == "first":
    ok = one.acquire(5000)
    from PySide6.QtCore import QCoreApplication
    app = QCoreApplication([])
    answer = sys.argv[4] == "answer"
    def show():
        print("shown", flush=True)
        return answer
    one.listen(show, app)
    print("ready" if ok else "refused", flush=True)
    app.exec()
else:
    t = time.monotonic()
    ok = one.acquire(int(sys.argv[4]))
    print(("start" if ok else "hand-over") + " %.1f" % (time.monotonic() - t), flush=True)
"""


def section_d():
    print("[D] 同時只開一個")
    script = TMP / "single_child.py"
    script.write_text(CHILD, encoding="utf-8")

    def run(*args):
        return subprocess.Popen([sys.executable, str(script), str(ROOT), *map(str, args)], stdout=subprocess.PIPE, text=True,
                                creationflags=0x08000000)

    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    check("App 開啟時先問有沒有另一個，才建立視窗", 0 < entry.find("only_one.acquire()") < entry.rfind("QApplication(sys.argv")
          and "only_one.listen(bridge.show_from_second_start" in entry)
    data = TMP / "one"
    a = run(data, "first", "answer")
    try:
        check("第一個照常開啟", a.stdout.readline().strip() == "ready")
        out = run(data, "second", 15000).communicate(timeout=60)[0].split()
        check("第二個不開，由第一個把視窗叫出來", out[:1] == ["hand-over"] and a.stdout.readline().strip() == "shown", out)
        out = run(TMP / "other", "second", 15000).communicate(timeout=60)[0].split()
        check("用別的設定資料夾（開發版）的不受影響", out[:1] == ["start"], out)
    finally:
        a.kill()
        a.wait()
    out = run(data, "second", 15000).communicate(timeout=60)[0].split()
    check("第一個閃退後馬上能再開（Windows 自動放開）", out[:1] == ["start"] and float(out[1]) < 5, out)
    b = run(data, "first", "closing")
    try:
        b.stdout.readline()
        c = run(data, "second", 30000)
        b.stdout.readline()  # 收到了但正在關閉，不回應
        time.sleep(0.5)
        b.kill()
        out = c.communicate(timeout=60)[0].split()
        check("第一個正在關閉：等它結束就接手（更新後重新啟動）", out[:1] == ["start"] and float(out[1]) < 25, out)
    finally:
        b.kill()
    d = run(data, "first", "closing")
    try:
        d.stdout.readline()
        out = run(data, "second", 1500).communicate(timeout=60)[0].split()
        check("第一個當住沒回應：時間到還是開得起來", out[:1] == ["start"], out)
    finally:
        d.kill()


# ---------------------------------------------------------------- E
def section_e():
    print("[E] 第一次下載語音模型")
    import faster_whisper.utils as fw_utils
    import huggingface_hub

    from app import whisper_download as wd

    said, frac = [], []
    prog = wd._Progress("large-v3-turbo", said.append, frac.append)
    prog._last = -10
    prog.add("net", 811e6, 100e6)
    check("進度有大小和百分比", said and "811 MB" in said[0] and "1.6 GB" in said[0] and "50%" in said[0] and abs(frac[0] - 0.5) < 0.01, (said, frac))
    full = OSError(errno.ENOSPC, "No space left on device")
    check("空間不夠說空間不夠", "空間不夠" in wd.failure_text("small", full) and "486 MB" in wd.failure_text("small", full))
    wrapped = RuntimeError("x")
    wrapped.__cause__ = full
    check("包在別的錯誤裡也認得", "空間不夠" in wd.failure_text("small", wrapped))

    real = huggingface_hub.snapshot_download
    seen: dict = {}

    def fail(repo, **kw):
        seen.update(kw, repo=repo)
        raise ConnectionError("[Errno 11001] getaddrinfo failed")

    huggingface_hub.snapshot_download = fail
    try:
        said.clear()
        err = raised(lambda: wd.fetch("large-v3-turbo", said.append))
        check("沒網路：中文說明原因和下一步，不是英文錯誤", isinstance(err, wd.ModelDownloadError) and "huggingface.co" in str(err)
              and "再試一次" in str(err) and "getaddrinfo" not in str(err), err)
        check("開始下載前就看得到要多大", said and "1.6 GB" in said[0], said)
        check("下載的就是辨識用的那一份", seen.get("repo") == fw_utils._MODELS["large-v3-turbo"], seen.get("repo"))
    finally:
        huggingface_hub.snapshot_download = real

    from PySide6.QtWidgets import QApplication

    from app.ui_overlay import OverlayBridge

    app = QApplication.instance() or QApplication([])
    b = OverlayBridge(AppConfig())
    asked: list = []
    b.prepare_requested.connect(lambda: asked.append(1))
    msg = wd.failure_text("large-v3-turbo", ConnectionError("x"))
    b.on_prepare_failed(msg)
    check("主畫面出現提示和「再試一次」", b._notice == ("prepare_failed", msg) and b.NOTICE_ACTIONS["prepare_failed"] == "再試一次", b._notice)
    b.acceptNotice()
    app.processEvents()
    check("按了就重新準備", asked == [1] and b._notice is None, (asked, b._notice))
    b.on_prepare_failed(msg)
    check("又失敗會再提示一次", b._notice == ("prepare_failed", msg), b._notice)
    cfg_mod.model_replaced = ("llama-3.3-70b-versatile", "openai/gpt-oss-120b")
    b.dismissNotice()
    b.notify_model_replaced()
    check("模型換掉時主畫面說一次", b._notice and b._notice[0] == "model_replaced" and "openai/gpt-oss-120b" in b._notice[1]
          and cfg_mod.model_replaced is None, b._notice)
    b.deleteLater()


# ---------------------------------------------------------------- F
def section_f():
    print("[F] 沒有試用期的字眼")
    pat = re.compile(r"試用回饋|用 LINE 傳|傳給開發者。|向開發者索取|trial feedback", re.I)
    bad = []
    for p in [*(ROOT / "app").glob("*.py"), *(ROOT / "app" / "qml").glob("*.qml"), *(ROOT / "app").glob("i18n_*.json"), *ROOT.glob("README*.md")]:
        for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if pat.search(ln) and not ln.lstrip().startswith("#"):
                bad.append(f"{p.name}:{i}")
    check("介面、對照表和 README 都沒有試用期的說法", not bad, bad[:8])


# ---------------------------------------------------------------- G
def section_g():
    print("[G] 回報預覽與遮蔽")
    import zipfile

    from app import feedback

    old = {k: os.environ.get(k) for k in ("USERNAME", "USERPROFILE")}
    home = "C:\\" + "Users\\" + "Mei Ling"  # 分開寫，secret_scan 才不會當成真的路徑
    os.environ["USERNAME"], os.environ["USERPROFILE"] = "Mei Ling", home
    try:
        out = feedback.sanitize_text(f'open "{home}\\AppData\\x.log"; by mei ling; {home}/a'.replace("Ling/", "Ling\\"))
        check("有空格的使用者名稱整個遮掉", "ling" not in out.lower() and out.count("<user>") == 3, out)
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    logs = {"live_translator.log": "ok"}
    extra = {"usage_summary.json": '{"sessions": 3}'}
    md = "# 回報\n內容"
    dst = feedback.write_bundle(TMP / "r.zip", md, logs, images=[("a.png", b"x")], extra=extra)
    names = zipfile.ZipFile(dst).namelist()
    text = feedback.preview_text(md, logs, ["a.png"], extra)
    check("回報包裡的每個檔在預覽都看得到", len(names) == 4 and all(n in text for n in names), (names, text[:200]))
    check("使用摘要的內容也看得到", '{"sessions": 3}' in text)


# ---------------------------------------------------------------- H
def section_h():
    print("[H] README")
    zh, en = ((ROOT / n).read_text(encoding="utf-8") for n in ("README.zh-TW.md", "README.md"))
    th, ar = ((ROOT / n).read_text(encoding="utf-8") for n in ("README.th.md", "README.ar.md"))
    check("講清楚安裝檔沒有數位簽章、怎麼核對", all("SHA-256" in t and "Get-FileHash" in t and w in t for t, w in (
        (zh, "不明的發行者"), (en, "Unknown publisher"), (th, "Unknown publisher"), (ar, "Unknown publisher"))))
    check("講清楚舊的 Windows 10 的限制", all("20348" in t for t in (zh, en, th, ar)))
    bad = []
    for name, t in (("zh", zh), ("en", en), ("th", th), ("ar", ar)):
        for link in re.findall(r"\]\((?!https?:|#|mailto:)([^)\s]+)\)|src=\"(?!https?:)([^\"]+)\"", t):
            rel = (link[0] or link[1]).split("#")[0]
            if rel and not (ROOT / rel).exists():
                bad.append(f"{name}:{rel}")
    check("連到的檔案都在", not bad, bad)


# ---------------------------------------------------------------- I
def section_i():
    print("[I] 舊的 Windows 10")
    from app import audio_capture as ac

    check("組建 19045：說清楚要改用系統音訊", "系統音訊" in ac.per_app_audio_problem(19045) and "19045" in ac.per_app_audio_problem(19045))
    check("支援的版本不多話", ac.per_app_audio_problem(20348) == "" and ac.per_app_audio_problem(26100) == "")
    check("查不到版本時不亂講", ac.per_app_audio_problem(0) == "")


# ---------------------------------------------------------------- J
def section_j():
    print("[J] 智慧自動遇到沒開的本機位址")
    from app import translator as tr_mod

    real = tr_mod.LMSTUDIO_AUTO_URL, tr_mod.OLLAMA_AUTO_URL
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = f"http://127.0.0.1:{s.getsockname()[1]}/v1"
    tr_mod.LMSTUDIO_AUTO_URL = tr_mod.OLLAMA_AUTO_URL = dead
    srv, alive = serve()
    try:
        def resolve(url, model="auto"):
            t = tr_mod.LiveTranslator(AppConfig(translator_provider="auto_best", translator_base_url=url, translator_api_key="old-key",
                                                translator_model=model, source_language="en", target_language="zh-TW"))
            try:
                return t._resolve_endpoint(t._cfg)
            finally:
                t.close()

        r = resolve(dead)
        check("留著舊金鑰＋LM Studio 沒開：直接用線上翻譯", r[0] == "online", r)
        r = resolve(dead.replace("/v1", "/other"))
        check("別的本機位址沒開也一樣", r[0] == "online", r)
        r = resolve(alive)
        check("自己架的伺服器有開：用它，模型問它有什麼", r[0] == "openai_compat" and r[1] == alive and r[3] == "only-model", r)
        r = resolve("https://api.groq.com/openai/v1")
        check("有設雲端服務：用那一家現在的模型", r[0] == "openai_compat" and r[3] == cm.DEFAULT_MODELS[cm.HOST_GROQ], r)
    finally:
        tr_mod.LMSTUDIO_AUTO_URL, tr_mod.OLLAMA_AUTO_URL = real
        srv.shutdown()


# ---------------------------------------------------------------- K
def section_k():
    print("[K] 精靈語言、詞彙表")
    from PySide6.QtWidgets import QApplication

    from app import first_run_wizard as wz

    app = QApplication.instance() or QApplication([])
    keep = i18n.language()
    try:
        check("建議的語言：日文介面 → 英翻日；英文介面 → 自動翻英；中文 → 英翻繁中",
              [i18n.languages_for_ui(x) for x in ("ja", "en", "zh")] == [("en", "ja"), ("auto", "en"), ("en", "zh-TW")])
        dlg = wz.FirstRunWizard(AppConfig(ui_language="zh"), first_run=True, on_ui_language=lambda c: i18n.set_language(c))
        got = {}
        for lang in ("zh", "ja", "en"):
            dlg.cmb_ui_lang.setCurrentIndex(dlg.cmb_ui_lang.findData(lang))
            app.processEvents()
            got[lang] = (dlg.cmb_src.currentData(), dlg.cmb_dst.currentData())
        check("精靈裡換介面語言，翻譯成的語言跟著換", got == {x: i18n.languages_for_ui(x) for x in got}, got)
        from app import offline_nmt

        titles = [s.title for s in offline_nmt.OFFLINE_PACK_CATALOG]
        wrong = []
        for lang in i18n.LANGS:
            i18n.set_language("zh")
            dlg._suggest_languages(lang)
            dlg._refresh_language_page()
            src, dst = dlg.languages()
            hint = dlg.lbl_pack_hint.text()
            if "萬用包" in hint or not any("AI 高品質離線翻譯" in t for t in titles) \
                    or any(offline_nmt.pack_spec(p) is None for p in offline_nmt.packs_for_route(src, dst)):
                wrong.append((lang, src, dst, hint))
            if not offline_nmt.packs_for_route(src, dst) and "AI 高品質離線翻譯" not in hint:
                wrong.append((lang, src, dst, hint))
        check("每種介面語言的預設組合：精靈提到的離線包都還下載得到", not wrong, wrong)
        i = dlg.cmb_dst.findData("ko")
        dlg.cmb_dst.setCurrentIndex(i)
        dlg.cmb_dst.activated.emit(i)
        dlg.cmb_ui_lang.setCurrentIndex(dlg.cmb_ui_lang.findData("ja"))
        app.processEvents()
        check("自己選過就不再替他換", dlg.cmb_dst.currentData() == "ko", dlg.cmb_dst.currentData())
        dlg.deleteLater()
    finally:
        i18n.set_language(keep)
    check("新安裝的詞彙表是空的", AppConfig().glossary == {}, AppConfig().glossary)
    mine = {"RMA": "退修"}
    check("已經在用的人自己的詞彙不動", load_config({"config_version": 17, "glossary": mine}).glossary == mine)
    check("製造業詞彙還能一鍵加入", len(cfg_mod.MANUFACTURING_GLOSSARY) == 16)
    from app.ui_overlay import SettingsDialog

    sd = SettingsDialog(AppConfig(glossary={"MP": "國會議員"}))
    sd._add_manufacturing_terms()
    g = sd._table_glossary()
    check("加入時不蓋掉自己的詞", g.get("MP") == "國會議員" and len(g) == 16, g)
    sd.deleteLater()


def main() -> int:
    for fn in (section_a, section_b, section_c, section_d, section_e, section_f, section_g, section_h, section_i, section_j, section_k):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 — 舊版沒有這些模組，也要算失敗而不是中斷
            import traceback

            traceback.print_exc()
            check(f"{fn.__name__} 跑完", False, repr(exc))
    print(f"\n{PASSES} passed, {len(FAILS)} failed")
    print("ALL_V403_PASSED" if not FAILS else f"V403_FAILED: {FAILS}")
    sys.stdout.flush()
    return 1 if FAILS else 0


if __name__ == "__main__":
    import quick_exit  # 直接結束行程，不跑 DLL 收尾

    rc = main()
    shutil.rmtree(TMP, ignore_errors=True)
    quick_exit.end_process(rc)
