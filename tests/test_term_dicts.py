"""v3.26 本機辭典：加專有名詞時先查裝在這台電腦上的辭典，維基只當補充。

需求：除了維基，也用公開的開源字典；不預設下載，用得到時才提示，由使用者自己決定要不要下載。

  A. 文字整理：查詢鍵、拆多個譯名、去編號／括號／記號、CC-CEDICT 反查鍵
  B. 下載＋建索引（假的下載端，不連網）：裝好能查；少幾個檔還能用、少太多算失敗；被轉到別的網域、檔案過大、
     壓縮檔壞掉、中途取消都失敗而且不留半套；重裝失敗不弄壞原本裝好的
  C. 查詢：英→繁中（台灣用語優先）、英→簡中（有大陸譯名用大陸譯名）、中→英、複數／冠詞／連字號、不列原詞、
     其他語言組合回空清單、奇怪的輸入不出錯、查詢完全不連網、log 不記詞
  D. 離線包清單：兩個辭典包在清單裡、不是翻譯包（裝了也不算「有離線翻譯」，U14）、下載／刪除走同一套
  E. 加詞視窗（鐵則 U27：不自動下載，使用者看到提示自己按）：
     - 沒有辭典：跟 3.25 一樣線上查；第一次查完才問一次要不要下載；沒按「下載辭典」之前什麼都不下載；「不用了」不再問
     - 有辭典：「🔎 查譯名」只查本機，沒按「線上再查」絕不連網；線上結果接在後面、不重複；點了才填
     - 辭典壞掉不影響加詞；英文介面沒有中文
  F. 主程式的接法、安裝檔不含辭典、預設設定
  G. 真的辭典（開發機 tests\\_artifacts\\dicts\\packs 有才跑；沒有就略過並印出來）
"""
from __future__ import annotations

import gzip
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import httpx  # noqa: E402

from app import term_dicts as td  # noqa: E402
from app.term_lookup import Candidate  # noqa: E402

FAILS: list = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:400]) if detail != '' and not cond else ''}", flush=True)
    if not cond:
        FAILS.append(name)


# ---------------------------------------------------------------- 測試用的小辭典（格式跟真的一樣）
HEAD4 = "序號,英文名稱,中文名稱,來源網站\n"
HEAD5 = "序號,英文名稱,中文名稱,中國大陸譯名,來源網站\n"
SRC = "https://terms.naer.edu.tw/"
NAER_FILES = {
    "電子計算機學術名詞": ("電子計算機", HEAD4 + "\n".join([
        f"1,firmware,韌體,{SRC}", f"2,software,軟體,{SRC}", f"3,real-time; realtime,即時；實時,{SRC}", f"4,mouse,2.滑鼠,{SRC}",
        f"5,hard disk{{=HD}},硬碟,{SRC}", f"6,(1) Log,圓材,{SRC}", f"7,printed circuit board,印刷電路板,{SRC}",
        f'8,latency,"等待時間，潛伏期",{SRC}', f"9,real time,實時[的],{SRC}", f"10,machine learning,機器學習,{SRC}",
        f"11,Machhine Learning,機器學習,{SRC}", f"12,100 metres,100公尺(田徑),{SRC}", f"13,stakeholder,利害關係人,{SRC}",
        f"14,,空的英文,{SRC}", f"15,no chinese,abc,{SRC}", f'16,"barometer, aneroid",無液氣壓計,{SRC}'])),
    "電機工程學術名詞": ("電機工程", HEAD4 + "\n".join([
        f"1,firmware,塑體；韌體,{SRC}", f"2,software,軟體,{SRC}", f"3,latency,延時,{SRC}", f"4,stakeholder,利害相關者,{SRC}",
        f"5,machine learning,機器學習,{SRC}", f"6,Real-Time,即時,{SRC}"])),
    "兩岸對照名詞-計算機學術名詞": ("計算機", HEAD5 + "\n".join([
        f"1,software,軟體,软件,{SRC}", f"2,firmware,韌體,固件,{SRC}", f"3,network,網路,网络,{SRC}", f"4,stakeholder,利害關係人,利益相关者,{SRC}"])),
}
for _i in range(9):  # 再九個領域：湊到 12 個檔，測「少一個還能用、少太多算失敗」
    NAER_FILES[f"測試{_i}學術名詞"] = (f"測試{_i}", HEAD4 + "\n".join(f"{n},term{_i}x{n},詞{_i}之{n},{SRC}" for n in range(1, 6)) + f"\n9,software,軟體,{SRC}")

CEDICT_TEXT = "\n".join([
    "# CC-CEDICT", "#! license=https://creativecommons.org/licenses/by-sa/4.0/",
    "軟體 软体 [ruan3 ti3] /(of an animal) soft-bodied/(Tw) software/",
    "軟件 软件 [ruan3 jian4] /software/",
    "韌體 韧体 [ren4 ti3] /firmware (Tw)/",
    "固件 固件 [gu4 jian4] /firmware/",
    "滑鼠 滑鼠 [hua2 shu3] /(computer) mouse (Tw)/",
    "鼠標 鼠标 [shu3 biao1] /(computing) mouse/",
    "財政大臣 财政大臣 [cai2 zheng4 da4 chen2] /finance minister/UK chancellor of exchequer/",
    "鄭 郑 [Zheng4] /surname Zheng/",
    "學習 学习 [xue2 xi2] /to learn/to study/",
    "雲 云 [yun2] /cloud/CL:朵[duo3]/",
    "涉眾 涉众 [she4 zhong4] /the stakeholders/a stakeholder/",
    "這行格式不對",
]) + "\n"


def sets_file(tmp: Path) -> Path:
    p = tmp / "naer_sets.txt"
    p.write_text("# test\n" + "\n".join(f"{subj}\t{stem}" for stem, (subj, _) in NAER_FILES.items()) + "\n", encoding="utf-8")
    return p


class FakeNet:
    """假的下載端（httpx.MockTransport）。記下每個請求；可以讓某些檔 404、轉到別的網域、塞超大檔、給壞掉的壓縮檔。"""

    def __init__(self, missing=(), redirect_to="", big=False, bad_gz=False, cancel_after=None):
        self.calls: list = []
        self.missing, self.redirect_to, self.big, self.bad_gz = set(missing), redirect_to, big, bad_gz
        self.cancel_after = cancel_after  # (第幾個請求之後, threading.Event)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url))
        self.calls.append(url)
        if self.cancel_after and len(self.calls) >= self.cancel_after[0]:
            self.cancel_after[1].set()
        if self.redirect_to and str(request.url) != self.redirect_to:
            return httpx.Response(302, headers={"Location": self.redirect_to})
        if url == td.CEDICT_URL or request.url.host not in td.ALLOWED_HOSTS:
            if self.bad_gz:
                return httpx.Response(200, content=b"this is not gzip")
            return httpx.Response(200, content=b"x" * (td.CEDICT_GZ_CAP + 10) if self.big else gzip.compress(CEDICT_TEXT.encode("utf-8")))
        stem = url[len(td.NAER_BASE + td.NAER_PREFIX):-4] if url.startswith(td.NAER_BASE + td.NAER_PREFIX) else ""
        if stem not in NAER_FILES or stem in self.missing:
            return httpx.Response(404)
        return httpx.Response(200, content=("﻿" + NAER_FILES[stem][1]).encode("utf-8"))

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._handle), follow_redirects=True)


def install(base: Path, pid: str, net: FakeNet, cancel=None) -> str:
    """裝一個辭典包；成功回 ""，失敗回錯誤訊息。"""
    try:
        td.DictPack(base, pid).install(lambda p, s: None, cancel or threading.Event(), client=net.client())
        return ""
    except td.PackError as exc:
        return str(exc) or "PackError"


def leftovers(base: Path) -> list:
    return sorted(p.name for p in base.iterdir() if p.name.startswith("."))


# ---------------------------------------------------------------- A
def section_text():
    print("[A] 文字整理")
    check("查詢鍵不分大小寫、連字號當空白", td.en_key("Real-Time") == td.en_key("real time") == "real time")
    check("查詢鍵去掉開頭編號與頭尾標點", td.en_key("(1) Log.") == "log" and td.en_key("  Machine   Learning ") == "machine learning")
    check("中文多個譯名拆開（；與，）", td.zh_pieces("塑體；韌體") == ["塑體", "韌體"] and td.zh_pieces("等待時間，潛伏期") == ["等待時間", "潛伏期"])
    check("中文去掉編號與括號說明", td.zh_pieces("2.滑鼠") == ["滑鼠"] and td.zh_pieces("100公尺(田徑)") == ["100公尺"], (td.zh_pieces("2.滑鼠"), td.zh_pieces("100公尺(田徑)")))
    check("有可省略字記號、沒有漢字、太長的不要", td.zh_pieces("實時[的]") == [] and td.zh_pieces("abc") == [] and td.zh_pieces("很" * 60) == [])
    check("英文只用分號拆、逗號不拆、去掉 {=HD}", td.en_pieces("1st Mate; chief Mate") == ["1st Mate", "chief Mate"]
          and td.en_pieces("barometer, aneroid") == ["barometer, aneroid"] and td.en_pieces("hard disk{=HD}") == ["hard disk"])
    check("CC-CEDICT 反查鍵：去括號、to／冠詞另給不帶的鍵", td.gloss_keys("(Tw) software") == ["software"] and "learn" in td.gloss_keys("to learn")
          and "stakeholder" in td.gloss_keys("a stakeholder") and td.gloss_keys("(computer) mouse (Tw)") == ["mouse"], td.gloss_keys("(computer) mouse (Tw)"))
    check("CC-CEDICT 指向別的詞條、姓氏、量詞不算", td.gloss_keys("CL:朵[duo3]") == [] and td.gloss_keys("surname Zheng") == [] and td.gloss_keys("variant of 雲") == [])
    rows = list(td.parse_naer_csv(("﻿" + NAER_FILES["電子計算機學術名詞"][1]).encode("utf-8")))
    keys = {(k, zh) for k, zh, _en, _cn in rows}
    check("國教院 CSV：一列多個英文／中文都展開", {("real time", "即時"), ("real time", "實時"), ("realtime", "即時"), ("realtime", "實時")} <= keys, sorted(keys)[:8])
    check("國教院 CSV：空的、沒有中文的列跳過", not any(zh in ("空的英文", "abc") or not k for k, zh in keys))
    try:
        list(td.parse_naer_csv("a,b\n1,2\n".encode("utf-8")))
        ok = False
    except td.PackError:
        ok = True
    check("國教院 CSV 欄位不對 → 當成壞檔", ok)
    ents = list(td.parse_cedict(CEDICT_TEXT))
    check("CC-CEDICT：註解與格式不對的行跳過", len(ents) == 11 and ents[0][0] == "軟體" and ents[0][3][-1] == "(Tw) software", len(ents))
    real = td.naer_sets()
    check("程式內附的國教院檔案清單：一百多個領域、沒有重複的檔名", 100 <= len(real) <= 200 and len({s for _, s in real}) == len(real), len(real))
    check("檔案清單很小（辭典內容不放進安裝檔）", td.NAER_SETS_FILE.stat().st_size < 20_000, td.NAER_SETS_FILE.stat().st_size)


# ---------------------------------------------------------------- B
def section_install(tmp: Path) -> Path:
    print("[B] 下載＋建索引（不連網）")
    base = tmp / "packs"
    base.mkdir()
    net = FakeNet()
    check("還沒裝：沒有辭典", td.installed(base) == [] and td.lookup("software", "zh-TW", base) == [])
    err = install(base, td.NAER_PACK_ID, net)
    pack = td.DictPack(base, td.NAER_PACK_ID)
    check("國教院：裝得起來", err == "" and pack.is_installed(), err)
    check("國教院：每個領域各抓一次、只連指定網域", len(net.calls) == len(NAER_FILES) and all(c.startswith(td.NAER_BASE) for c in net.calls), len(net.calls))
    check("國教院：裝完只留索引檔（原始檔、暫存檔都清掉）", [p.name for p in pack.dir.iterdir()] == [td.DB_NAME] and leftovers(base) == [], ([p.name for p in pack.dir.iterdir()], leftovers(base)))
    check("國教院：記下筆數與檔案數", pack.meta().get("files") == str(len(NAER_FILES)) and int(pack.meta().get("rows", "0")) > 40, pack.meta())
    net2 = FakeNet()
    err = install(base, td.CEDICT_PACK_ID, net2)
    check("CC-CEDICT：裝得起來、只抓一個檔", err == "" and td.DictPack(base, td.CEDICT_PACK_ID).is_installed() and net2.calls == [td.CEDICT_URL], (err, net2.calls))
    check("兩個都裝好", td.installed(base) == list(td.PACK_IDS))

    b2 = tmp / "b2"
    b2.mkdir()
    check("國教院少一個檔（改名了）還是能用", install(b2, td.NAER_PACK_ID, FakeNet(missing=["測試0學術名詞"])) == "" and td.DictPack(b2, td.NAER_PACK_ID).meta().get("files") == "11")
    b3 = tmp / "b3"
    b3.mkdir()
    err = install(b3, td.NAER_PACK_ID, FakeNet(missing=[s for s in NAER_FILES if s.startswith("測試")]))
    check("國教院少太多檔 → 失敗、不留半套", "不完整" in err and td.installed(b3) == [] and leftovers(b3) == [] and not (b3 / td.NAER_PACK_ID).exists(), (err, leftovers(b3)))
    for label, net_bad, pid, word in (
        ("被轉到別的網域", FakeNet(redirect_to="https://evil.example/cedict.gz"), td.CEDICT_PACK_ID, "不是預期的來源"),
        ("被轉到沒加密的網址", FakeNet(redirect_to="http://www.mdbg.net/x.gz"), td.CEDICT_PACK_ID, "不是預期的來源"),
        ("檔案大得不合理", FakeNet(big=True), td.CEDICT_PACK_ID, "大太多"),
        ("壓縮檔壞掉", FakeNet(bad_gz=True), td.CEDICT_PACK_ID, "解不開"),
    ):
        err = install(b3, pid, net_bad)
        check(f"{label} → 失敗（{word}）、不留半套", word in err and td.installed(b3) == [] and leftovers(b3) == [], (err, leftovers(b3)))
    err = install(b3, td.NAER_PACK_ID, FakeNet(redirect_to="https://evil.example/a.csv"))
    check("國教院全部被轉到別的網域 → 失敗", err != "" and td.installed(b3) == [], err)
    ev = threading.Event()
    net_c = FakeNet(cancel_after=(3, ev))
    err = install(b3, td.NAER_PACK_ID, net_c, cancel=ev)
    check("下載到一半取消 → 停下來、不留半套", "取消" in err and len(net_c.calls) <= 4 and td.installed(b3) == [] and leftovers(b3) == [], (err, len(net_c.calls)))
    before = td.DictPack(base, td.CEDICT_PACK_ID).meta()
    err = install(base, td.CEDICT_PACK_ID, FakeNet(bad_gz=True))
    check("重新下載失敗：原本裝好的照樣能用", err != "" and td.DictPack(base, td.CEDICT_PACK_ID).meta() == before and td.lookup("學習", "en", base) != [], err)
    return base


# ---------------------------------------------------------------- C
def section_lookup(base: Path, tmp: Path):
    print("[C] 查詢")

    def texts(term, target="zh-TW", b=base):
        return [c.text for c in td.lookup(term, target, b)]

    got = td.lookup("firmware", "zh-TW", base)
    check("英→繁中：最多領域用的譯名排第一", got and got[0].text == "韌體" and got[0].source == td.SRC_NAER, [(c.text, c.source) for c in got])
    check("英→繁中：說明寫出領域", got and "電子計算機" in got[0].note and "計算機" in got[0].note, got[0].note if got else "")
    check("英→繁中：台灣目標不列大陸寫法（固件、軟件）", "固件" not in texts("firmware") and "軟件" not in texts("software"), (texts("firmware"), texts("software")))
    check("英→繁中：同一個譯名不重複", texts("software").count("軟體") == 1 and texts("firmware").count("韌體") == 1, texts("software"))
    check("英→簡中：有大陸譯名就用（软件、固件、网络）", texts("software", "zh-CN")[:1] == ["软件"] and "固件" in texts("firmware", "zh-CN") and texts("network", "zh-CN") == ["网络"],
          (texts("software", "zh-CN"), texts("firmware", "zh-CN"), texts("network", "zh-CN")))
    check("大小寫、連字號、多的空白都查得到", texts("Real-Time") == texts("real time") == texts("  REAL   TIME ") and "即時" in texts("real-time"), texts("Real-Time"))
    check("複數查不到時試單數", texts("printed circuit boards") == ["印刷電路板"] and texts("stakeholders")[:1] == ["利害關係人"], (texts("printed circuit boards"), texts("stakeholders")))
    check("前面有冠詞也查得到", "利害關係人" in texts("the stakeholder"), texts("the stakeholder"))
    check("編號、記號清掉後查得到", texts("log") == ["圓材"] and texts("hard disk") == ["硬碟"] and texts("mouse")[:1] == ["滑鼠"], (texts("log"), texts("hard disk"), texts("mouse")))
    check("一般辭典補上學術名詞沒有的（learn → 學習）", texts("learn") == ["學習"] and td.lookup("learn", "zh-TW", base)[0].source == td.SRC_CEDICT, texts("learn"))
    check("中→英：辭典的英文解釋，量詞／姓氏不列", texts("雲", "en") == ["cloud"] and texts("鄭", "en") == [] and texts("學習", "en") == ["to learn", "to study"], (texts("雲", "en"), texts("學習", "en")))
    check("中→英：簡體輸入也查得到", texts("软体", "en") and "software" in texts("软体", "en") and "firmware" in texts("韧体", "en"), texts("软体", "en"))
    check("中→英：學術名詞的英文接在後面、不重複", texts("機器學習", "en")[0] == "machine learning" and len(set(t.casefold() for t in texts("機器學習", "en"))) == len(texts("機器學習", "en")), texts("機器學習", "en"))
    check("不列跟原詞一樣的", "software" not in [t.casefold() for t in texts("software")])
    check("最多列 10 個", all(len(td.lookup(t, "zh-TW", base)) <= td.MAX_LOCAL for t in ("software", "firmware", "latency")))
    check("查不到 → 空清單", texts("Kubernetes") == [] and texts("Chancellor of the Exchequer") == [])
    check("其他語言組合交給線上查（回空清單）", texts("software", "ja") == [] and texts("ソフトウェア") == [] and texts("소프트웨어") == [] and texts("軟體", "zh-TW") == [] and texts("software", "en") == [])
    odd = ["", "   ", "x" * 200, "a\nb", "' OR '1'='1", 'software"; DROP TABLE t; --', "%", "軟體' OR 1=1 --"]
    ok = True
    for o in odd:
        try:
            r = td.lookup(o, "zh-TW", base) + td.lookup(o, "en", base)
            ok &= r == []
        except Exception as exc:  # noqa: BLE001
            ok = False
            print("      ", repr(o), type(exc).__name__, exc)
    check("奇怪的輸入不出錯、查不到東西", ok)
    check("注入字串沒有破壞辭典", texts("software")[:1] == ["軟體"])
    bad = tmp / "bad"
    (bad / td.NAER_PACK_ID).mkdir(parents=True)
    (bad / td.NAER_PACK_ID / td.DB_NAME).write_bytes(b"not a database at all")
    check("索引檔壞掉：當作沒裝、查詢回空清單不出錯", td.installed(bad) == [] and td.lookup("software", "zh-TW", bad) == [])

    # 查詢完全不連網：把 httpx 的連線動作換成會爆的
    real_send = httpx.Client.send
    hits: list = []

    def boom(self, request, **kw):
        hits.append(str(request.url))
        raise AssertionError("lookup must not use the network")

    httpx.Client.send = boom
    try:
        r1, r2 = texts("firmware"), texts("學習", "en")
    finally:
        httpx.Client.send = real_send
    check("查詢完全不連網", hits == [] and r1 and r2, hits)

    records: list = []

    class Grab(logging.Handler):
        def emit(self, rec):
            records.append(rec.getMessage())

    h = Grab()
    logging.getLogger().addHandler(h)
    old = td._log.level
    td._log.setLevel(logging.DEBUG)
    try:
        td.lookup("stakeholder", "zh-TW", base)
        td.lookup("利害關係人", "en", base)
    finally:
        logging.getLogger().removeHandler(h)
        td._log.setLevel(old)
    joined = "\n".join(records)
    check("log 不記查的詞與結果（只記筆數）", "stakeholder" not in joined.lower() and "利害" not in joined and "candidates" in joined, joined[:200])


# ---------------------------------------------------------------- D
def section_manager(tmp: Path):
    print("[D] 離線包清單")
    from app import offline_nmt

    cat = offline_nmt.OFFLINE_PACK_CATALOG
    specs = {s.pack_id: s for s in cat}
    check("清單裡有兩個辭典包", all(pid in specs and specs[pid].kind == "dict" and specs[pid].title.startswith("📖") for pid in td.PACK_IDS))
    check("AI 離線翻譯仍是翻譯包的第一個（v4.0：前面只有 NVIDIA 顯示卡加速）", [s.kind for s in cat[:2]] == ["cuda", "hymt"], [s.kind for s in cat[:2]])
    check("辭典包的說明寫出來源與授權", "政府資料開放授權" in specs[td.NAER_PACK_ID].note and "CC BY-SA 4.0" in specs[td.CEDICT_PACK_ID].note)
    check("辭典包下載量都在 100 MB 以下", all(specs[pid].size_mb < 100 for pid in td.PACK_IDS), [specs[pid].size_mb for pid in td.PACK_IDS])
    base = tmp / "mgr"
    mgr = offline_nmt.OfflineNmtManager(base)
    rows = {p["pack_id"]: p for p in mgr.list_packs()}
    check("還沒下載：顯示「未下載（約 … MB）」", all((not rows[pid]["installed"]) and "未下載" in rows[pid]["status_text"] for pid in td.PACK_IDS), rows[td.NAER_PACK_ID]["status_text"])
    net = FakeNet()
    for pid in td.PACK_IDS:  # 走管理員的下載流程，只把連線換成假的
        pack = mgr.dicts[pid]
        real = pack.install
        pack.install = lambda prog, ev, client=None, real=real: real(prog, ev, client=net.client())
    seen: list = []
    ok = mgr.download_pack(td.NAER_PACK_ID, on_update=lambda: seen.append(next(p for p in mgr.list_packs() if p["pack_id"] == td.NAER_PACK_ID)["status_text"]))
    check("從清單下載國教院：成功、狀態有進度", ok and mgr.is_installed(td.NAER_PACK_ID) and any("下載辭典" in s for s in seen) and "已就緒" in seen[-1], seen[-3:])
    check("下載中的狀態查得到（給提示用）", mgr.is_downloading(td.NAER_PACK_ID) is False)
    check("從清單下載 CC-CEDICT：成功", mgr.download_pack(td.CEDICT_PACK_ID) and mgr.is_installed(td.CEDICT_PACK_ID))
    check("裝了辭典不算「有離線翻譯」（U14）", not mgr.can_translate("en", "zh-TW") and mgr.missing_message("en", "zh-TW") != "", mgr.missing_message("en", "zh-TW"))
    check("辭典查得到", [c.text for c in td.lookup("firmware", "zh-TW", base)][:1] == ["韌體"])
    mgr.delete_pack(td.NAER_PACK_ID)
    check("刪除：只刪那一個", not mgr.is_installed(td.NAER_PACK_ID) and mgr.is_installed(td.CEDICT_PACK_ID) and not (base / td.NAER_PACK_ID).exists())
    bad = FakeNet(bad_gz=True)
    mgr.delete_pack(td.CEDICT_PACK_ID)
    pack = mgr.dicts[td.CEDICT_PACK_ID]
    real2 = td.DictPack.install
    pack.install = lambda prog, ev, client=None: real2(pack, prog, ev, client=bad.client())
    ok = mgr.download_pack(td.CEDICT_PACK_ID)
    st = next(p for p in mgr.list_packs() if p["pack_id"] == td.CEDICT_PACK_ID)["status_text"]
    check("下載失敗：清單顯示失敗原因、可以再試", (not ok) and "失敗" in st and "解不開" in st, st)


# ---------------------------------------------------------------- E
class Host:
    """假的辭典介面（真的在 ui_overlay._TermDictHost）。"""

    def __init__(self, installed=False, hint=True, results=None, boom=""):
        self.is_installed, self.hint, self.results, self.boom = installed, hint, results or [], boom
        self.lookups: list = []
        self.downloads = 0
        self.hint_off = 0

    def installed(self):
        if self.boom == "installed":
            raise RuntimeError("boom")
        return self.is_installed

    def lookup(self, term, target):
        self.lookups.append((term, target))
        if self.boom == "lookup":
            raise RuntimeError("boom")
        return list(self.results)

    def hint_wanted(self):
        return self.hint and not self.is_installed

    def start_download(self):
        self.downloads += 1

    def set_hint_off(self):
        self.hint_off += 1
        self.hint = False


def section_dialog():
    print("[E] 加詞視窗")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from app import i18n, i18n_qt
    from app.quick_term import QuickTermDialog

    app = QApplication.instance() or QApplication([])
    i18n_qt.install_qt_translator(app)
    online_calls: list = []
    online = [Candidate("韌體", "firmware", "Wikidata", "https://www.wikidata.org/wiki/Q1"), Candidate("固件", "", "維基百科", "https://zh.wikipedia.org/wiki/x")]
    local = [Candidate("韌體", "電子計算機、電機工程", td.SRC_NAER, td.URL_NAER), Candidate("塑體", "電機工程", td.SRC_NAER, td.URL_NAER)]

    def fake_online(term, target):
        online_calls.append((term, target))
        return list(online)

    def make(host, preset="firmware", lookup_fn=fake_online):
        dlg = QuickTermDialog({}, lambda k, v: None, original="Please update the firmware before the meeting.", translation="請在會議前更新固件。",
                              preset_term=preset, target_lang="zh-TW", lookup_fn=lookup_fn, dict_host=host)
        dlg.show()
        app.processEvents()
        return dlg

    def items(dlg):
        return [dlg.lst_lookup.item(i).data(Qt.ItemDataRole.UserRole) for i in range(dlg.lst_lookup.count())]

    # -- 沒有辭典介面：跟 3.25 完全一樣
    dlg = make(None)
    dlg.btn_lookup.click()
    app.processEvents()
    check("沒有辭典功能時跟 3.25 一樣（線上查、沒有多的按鈕與提示）", "線上查譯名" in dlg.btn_lookup.text() and len(online_calls) == 1
          and not dlg.btn_online.isVisible() and not dlg.box_dict_hint.isVisible() and items(dlg) == ["韌體", "固件"], (dlg.btn_lookup.text(), items(dlg)))
    dlg.close()

    # -- 還沒裝辭典：線上查；查完才問一次要不要下載；沒按就不下載
    online_calls.clear()
    host = Host(installed=False, hint=True)
    dlg = make(host)
    check("沒裝辭典：按鈕是「🔎 線上查譯名」，開視窗不查、不問、不下載", "線上查譯名" in dlg.btn_lookup.text() and online_calls == [] and host.lookups == []
          and host.downloads == 0 and not dlg.box_dict_hint.isVisible())
    dlg.btn_lookup.click()
    app.processEvents()
    check("沒裝辭典：照樣線上查得到", online_calls == [("firmware", "zh-TW")] and items(dlg) == ["韌體", "固件"] and host.lookups == [], (online_calls, items(dlg)))
    check("第一次查譯名後才出現「要不要下載辭典」的提示，寫出大小", dlg.box_dict_hint.isVisible() and "40 MB" in dlg.lbl_dict_hint.text()
          and dlg.btn_dict_get.isVisible() and dlg.btn_dict_skip.isVisible(), dlg.lbl_dict_hint.text())
    check("只是看到提示，沒按之前什麼都不下載（U27）", host.downloads == 0)
    dlg.btn_dict_get.click()
    app.processEvents()
    check("按「下載辭典」才開始下載（一次），提示改成下載中、按鈕收起來", host.downloads == 1 and not dlg.btn_dict_get.isVisible() and not dlg.btn_dict_skip.isVisible()
          and "下載中" in dlg.lbl_dict_hint.text(), dlg.lbl_dict_hint.text())
    check("下載時照樣能加詞", dlg.btn_save.isEnabled() and dlg.txt_value.text() == "")
    dlg.close()

    host = Host(installed=False, hint=True)
    dlg = make(host)
    dlg.btn_lookup.click()
    app.processEvents()
    dlg.btn_dict_skip.click()
    app.processEvents()
    check("按「不用了」：記下來、提示收起來、沒有下載", host.hint_off == 1 and host.downloads == 0 and not dlg.box_dict_hint.isVisible())
    dlg.btn_lookup.click()
    app.processEvents()
    check("按過「不用了」之後再查不再問", not dlg.box_dict_hint.isVisible())
    dlg.close()

    # -- 有辭典：只查本機；沒按「線上再查」絕不連網
    online_calls.clear()
    host = Host(installed=True, results=local)
    dlg = make(host)
    check("有辭典：按鈕是「🔎 查譯名」，提示說不連網", dlg.btn_lookup.text().endswith("查譯名") and "線上" not in dlg.btn_lookup.text() and "不連網" in dlg.btn_lookup.toolTip(), (dlg.btn_lookup.text(), dlg.btn_lookup.toolTip()))
    dlg.btn_lookup.click()
    app.processEvents()
    check("有辭典：按「查譯名」只查本機，完全沒有線上查詢", host.lookups == [("firmware", "zh-TW")] and online_calls == [], online_calls)
    lines = [dlg.lst_lookup.item(i).text() for i in range(dlg.lst_lookup.count())]
    check("本機結果列成清單，標出來源與領域", items(dlg) == ["韌體", "塑體"] and all("〔國教院學術名詞〕" in ln for ln in lines) and "電機工程" in lines[0], lines)
    check("查完「譯法」還是空的（不自動填）", dlg.txt_value.text() == "")
    check("查完本機才出現「線上再查」，不問下載", dlg.btn_online.isVisible() and not dlg.box_dict_hint.isVisible() and "本機辭典" in dlg.lbl_lookup.text(), dlg.lbl_lookup.text())
    dlg.btn_online.click()
    app.processEvents()
    check("按「線上再查」才送出，而且只送那一個詞", online_calls == [("firmware", "zh-TW")], online_calls)
    check("線上結果接在本機結果後面、不重複", items(dlg) == ["韌體", "塑體", "固件"], items(dlg))
    check("線上查完「線上再查」收起來", not dlg.btn_online.isVisible())
    dlg.lst_lookup.itemClicked.emit(dlg.lst_lookup.item(1))
    app.processEvents()
    check("點了才填進「譯法」", dlg.txt_value.text() == "塑體")
    dlg.btn_lookup.click()
    app.processEvents()
    check("再按「查譯名」：清單重新只有本機結果", items(dlg) == ["韌體", "塑體"] and len(online_calls) == 1, items(dlg))
    dlg.close()

    host = Host(installed=True, results=[])
    dlg = make(host, preset="Kubernetes")
    dlg.btn_lookup.click()
    app.processEvents()
    check("本機辭典沒有這個詞：說明＋可以按「線上再查」，不自動連網", "沒有這個詞" in dlg.lbl_lookup.text() and dlg.btn_online.isVisible() and len(online_calls) == 1 and not dlg.lst_lookup.isVisible(), dlg.lbl_lookup.text())
    dlg.btn_online.click()
    app.processEvents()
    check("線上再查有結果就列出來", items(dlg) == ["韌體", "固件"] and len(online_calls) == 2, items(dlg))
    dlg.close()

    # -- 辭典壞掉不影響加詞
    n0 = len(online_calls)
    dlg = make(Host(installed=True, boom="installed"))
    dlg.btn_lookup.click()
    app.processEvents()
    check("辭典狀態讀不到：當作沒有辭典，照舊線上查", "線上查譯名" in dlg.btn_lookup.text() and len(online_calls) == n0 + 1 and items(dlg) == ["韌體", "固件"])
    dlg.close()
    dlg = make(Host(installed=True, boom="lookup"))
    dlg.btn_lookup.click()
    app.processEvents()
    check("辭典查詢出錯：只顯示訊息，視窗不壞、照樣能加詞、可以線上再查", dlg.lbl_lookup.isVisible() and dlg.btn_save.isEnabled() and dlg.btn_lookup.isEnabled() and dlg.btn_online.isVisible(), dlg.lbl_lookup.text())
    dlg.close()
    dlg = make(Host(installed=True, results=local), preset="")
    check("還沒有詞時兩顆查詢按鈕都不能按", not dlg.btn_lookup.isEnabled() and not dlg.btn_online.isEnabled())
    dlg.close()

    # -- 英文介面
    i18n.set_language("en")
    try:
        dlg = make(Host(installed=True, results=local))
        dlg.btn_lookup.click()
        app.processEvents()
        strip = lambda s: s.replace("「", "").replace("」", "")  # noqa: E731
        check("英文介面（有辭典）：按鈕、提示、說明、線上再查都是英文", not any(i18n.has_cjk(strip(s)) for s in (dlg.btn_lookup.text(), dlg.btn_lookup.toolTip(), dlg.lbl_lookup.text(), dlg.btn_online.text(), dlg.btn_online.toolTip())),
              (dlg.btn_lookup.text(), dlg.lbl_lookup.text(), dlg.btn_online.text()))
        check("英文介面：來源名稱是英文（譯名本身是中文，那是要填的值）", all("國教院" not in dlg.lst_lookup.item(i).text() for i in range(dlg.lst_lookup.count())), dlg.lst_lookup.item(0).text())
        dlg.close()
        dlg = make(Host(installed=True, results=[]))
        dlg.btn_lookup.click()
        app.processEvents()
        check("英文介面：本機沒有這個詞的說明是英文", not i18n.has_cjk(strip(dlg.lbl_lookup.text())), dlg.lbl_lookup.text())
        dlg.close()
        host = Host(installed=False, hint=True)
        dlg = make(host)
        dlg.btn_lookup.click()
        app.processEvents()
        check("英文介面（沒辭典）：下載提示與兩顆按鈕是英文", dlg.box_dict_hint.isVisible() and not any(i18n.has_cjk(s) for s in (dlg.lbl_dict_hint.text(), dlg.btn_dict_get.text(), dlg.btn_dict_skip.text())),
              (dlg.lbl_dict_hint.text(), dlg.btn_dict_get.text()))
        dlg.btn_dict_get.click()
        app.processEvents()
        check("英文介面：下載中的說明是英文", not i18n.has_cjk(strip(dlg.lbl_dict_hint.text())), dlg.lbl_dict_hint.text())
        dlg.close()
        for msg in ("失敗：辭典下載不完整，請稍後再試", "失敗：下載中斷（ConnectError）", "失敗：伺服器回應 503", "失敗：已取消", "下載辭典 3/129…", "建立辭典索引…",
                    "「📖 辭典：CC-CEDICT（中英對照）」下載完成，加專有名詞時可以不連網查譯名", "本機辭典已就緒", "本機辭典下載失敗",
                    "「📖 辭典：國教院學術名詞（英中對照）」下載失敗，可在 📦 離線包重試（仍可線上查譯名）"):
            check(f"英文介面：狀態文字「{msg[:14]}…」翻得出來", not i18n.has_cjk(i18n.t(msg)), i18n.t(msg))
    finally:
        i18n.set_language("zh")


# ---------------------------------------------------------------- F
def section_wiring():
    print("[F] 主程式的接法、安裝檔、預設設定")
    import types

    from app import config as cfg_mod
    from app import ui_overlay

    check("預設會問一次（term_dict_hint_off 預設關）", cfg_mod.AppConfig().term_dict_hint_off is False)
    saves: list = []
    started: list = []
    downloading: set = set()
    cfg = types.SimpleNamespace(term_dict_hint_off=False, save=lambda: saves.append(1))
    mgr = types.SimpleNamespace(is_downloading=lambda pid: pid in downloading)
    bridge = types.SimpleNamespace(_cfg=cfg, _ensure_offline_mgr=lambda: mgr, start_pack_download=lambda pid, on_update=None: started.append(pid) or True)
    host = ui_overlay._TermDictHost(bridge)
    real_installed = td.installed
    try:
        td.installed = lambda base_dir=None: []
        check("沒裝、沒在下載、沒按過不用了 → 會問", host.installed() is False and host.hint_wanted() is True)
        downloading.add(td.NAER_PACK_ID)
        check("正在下載 → 不問", host.hint_wanted() is False)
        downloading.clear()
        td.installed = lambda base_dir=None: [td.CEDICT_PACK_ID]
        check("裝了任何一個辭典 → 算有辭典、不問", host.installed() is True and host.hint_wanted() is False)
        td.installed = lambda base_dir=None: []
        host.set_hint_off()
        check("按「不用了」→ 存進設定檔、之後不問", cfg.term_dict_hint_off is True and saves == [1] and host.hint_wanted() is False)
        check("到這裡都還沒有下載任何東西", started == [])
        host.start_download()
        check("按「下載辭典」→ 兩個辭典包各下載一次（走離線包同一套背景下載）", started == list(td.PACK_IDS), started)
    finally:
        td.installed = real_installed
    src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    body = src.split("def _open_quick_term", 1)[1].split("\n    def ", 1)[0]
    check("主程式開加詞視窗時帶入辭典介面", "dict_host=_TermDictHost(self)" in body)
    host_src = src.split("class _TermDictHost", 1)[1].split("\nclass ", 1)[0]
    rest = src.replace(host_src, "")
    check("程式裡只有「下載辭典」那顆按鈕會下載辭典（沒有自動下載，U27）", "PACK_IDS" not in rest and "dict_naer" not in rest and "dict_cedict" not in rest
          and host_src.count("start_pack_download(") == 1)
    for name in ("entry.py", "pipeline.py", "first_run.py", "updater.py"):
        p = ROOT / "app" / name
        if p.is_file():
            t = p.read_text(encoding="utf-8")
            check(f"{name} 不碰辭典（啟動、開始監聽、第一次執行、更新都不會去下載）", "term_dicts" not in t and "dict_naer" not in t)
    data = [p for p in (ROOT / "app" / "data").iterdir() if p.is_file()]
    check("app/data 裡沒有辭典內容（只有檔案清單）", not any(p.suffix.lower() in (".csv", ".db", ".gz", ".u8") for p in data) and sum(p.stat().st_size for p in data) < 3_200_000,  # v3.48 加了 44 KB 的基本字表（SCOWL，不是辭典）；國教院／CC-CEDICT 是幾十 MB，照樣抓得到
          [(p.name, p.stat().st_size) for p in data])
    spec = (ROOT / "installer" / "EvoInterpreter.spec").read_text(encoding="utf-8", errors="replace")
    iss = (ROOT / "installer" / "setup.iss").read_text(encoding="utf-8", errors="replace")
    check("安裝檔設定沒有把辭典包進去", all(w not in spec + iss for w in ("cedict", "terms.db", "dict_naer", "dict_cedict")))
    tsrc = (ROOT / "app" / "term_dicts.py").read_text(encoding="utf-8")
    check("下載只走 https、指定兩個網域", td.NAER_BASE.startswith("https://opendata.naer.edu.tw/") and td.CEDICT_URL.startswith("https://www.mdbg.net/")
          and td.ALLOWED_HOSTS == {"opendata.naer.edu.tw", "www.mdbg.net"})
    check("查詢的 SQL 都用參數（不把詞拼進 SQL）", 'WHERE k = ?' in tsrc and 'WHERE zh = ?' in tsrc and 'WHERE g.k = ?' in tsrc and "trad = ? OR simp = ?" in tsrc)
    check("下載辭典的 User-Agent 不含個人資訊", "@" not in td.USER_AGENT and "github" not in td.USER_AGENT.lower(), td.USER_AGENT)


# ---------------------------------------------------------------- G
def section_real():
    print("[G] 真的辭典（開發機才有）")
    base = ROOT / "tests" / "_artifacts" / "dicts" / "packs"
    if td.installed(base) != list(td.PACK_IDS):
        print("  SKIP  tests\\_artifacts\\dicts\\packs 沒有真的辭典（用 tools\\term_dict_probe.py --install 下載）")
        return

    def texts(term, target="zh-TW"):
        return [c.text for c in td.lookup(term, target, base)]

    want = {"firmware": "韌體", "software": "軟體", "machine learning": "機器學習", "stakeholder": "利害關係人", "hard disk": "硬碟", "mouse": "滑鼠",
            "network": "網路", "information": "資訊", "printed circuit boards": "印刷電路板", "real-time": "即時", "amortization": "攤銷", "bill of materials": "材料清單"}
    got = {k: texts(k)[:1] for k in want}
    check("真的辭典：12 個常見詞第一個候選是台灣用語", all(got[k] == [v] for k, v in want.items()), {k: v for k, v in got.items() if v != [want[k]]})
    check("真的辭典：台灣目標不出現 軟件／硬盤／鼠標", not ({"軟件", "硬盤", "鼠標"} & set(texts("software") + texts("hard disk") + texts("mouse"))))
    check("真的辭典：簡體目標用大陸寫法（软件）", texts("software", "zh-CN")[:1] == ["软件"], texts("software", "zh-CN"))
    check("真的辭典：中→英（韌體、財政大臣、機器學習）", texts("韌體", "en")[:1] == ["firmware"] and "finance minister" in texts("財政大臣", "en") and texts("機器學習", "en")[:1] == ["machine learning"])
    check("真的辭典：人名、產品名查不到（交給線上查）", texts("Kubernetes") == [] and texts("Jensen Huang") == [])
    import time

    t0 = time.perf_counter()
    for k in want:
        td.lookup(k, "zh-TW", base)
    en_ms = (time.perf_counter() - t0) * 1000 / len(want)
    t0 = time.perf_counter()
    td.lookup("韌體", "en", base)
    zh_ms = (time.perf_counter() - t0) * 1000
    check(f"真的辭典：英→中每次 {en_ms:.1f} ms（≤ 50）、中→英 {zh_ms:.0f} ms（≤ 1500）", en_ms <= 50 and zh_ms <= 1500)
    rows = int(td.DictPack(base, td.NAER_PACK_ID).meta().get("rows", "0"))
    mb = sum(f.stat().st_size for f in base.rglob("*") if f.is_file()) / 1048576
    check(f"真的辭典：國教院 {rows} 筆（> 100 萬）、兩包共 {mb:.0f} MB（< 120）", rows > 1_000_000 and mb < 120)


def main() -> int:
    old = (td.NAER_MIN_ROWS, td.CEDICT_MIN_ROWS, td.NAER_SETS_FILE)
    section_text()
    with tempfile.TemporaryDirectory(prefix="tlt_dicts_") as d:
        tmp = Path(d)
        td.NAER_MIN_ROWS, td.CEDICT_MIN_ROWS, td.NAER_SETS_FILE = 40, 8, sets_file(tmp)  # 小辭典：門檻跟著縮小
        try:
            base = section_install(tmp)
            section_lookup(base, tmp)
            section_manager(tmp)
        finally:
            td.NAER_MIN_ROWS, td.CEDICT_MIN_ROWS, td.NAER_SETS_FILE = old
    section_dialog()
    section_wiring()
    section_real()
    print(f"failed {len(FAILS)}")
    if FAILS:
        return 1
    print("ALL_TERM_DICTS_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
