"""v3.25「加入專有名詞」線上查譯名（bug #28：Chancellor 翻成「大學者」，使用者要能查到常見譯名再自己選）。

需求：按了才查（按＝同意）、只送出那一個詞、結果列成清單附來源、不自動填。
  A. 送出去的東西：只有那個詞（加上服務自己回傳的編號與條目名）；最多 3 個請求；不是一個詞就完全不送
  B. 查到的結果：用真實回應（Chancellor，2026-12-07 錄的）——繁體、台灣用語、去掉括號、不列英文原樣的「譯名」
  C. 查不成：被限流（429）、斷線、回傳看不懂 → 給使用者看得懂的訊息，不丟其他例外；部分失敗保留已有結果
  D. 加詞視窗：開視窗不連網；按 🔎 才查；查完「譯法」還是空的；點了才填；查詢失敗照樣能加詞；英文介面沒有中文
  E. log 不記詞本身
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import httpx  # noqa: E402

from app import term_lookup  # noqa: E402
from app.term_lookup import LookupFailed  # noqa: E402

FAILS: list = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAILS.append(name)


# ---- 真實回應（2026-12-07 用 Chancellor 查到的，裁掉用不到的欄位；另加一筆「软件」驗證台灣用語）----
WD_SEARCH = {"search": [
    {"id": "Q21482565", "label": "Chancellor", "description": "family name"},
    {"id": "Q56675831", "label": "Chancellor", "description": "male given name"},
    {"id": "Q373085", "label": "chancellor", "description": "executive position in a government"},
    {"id": "Q61061", "label": "chancellor", "description": "leader of a university or a college"},
    {"id": "Q4970706", "label": "Federal Chancellor of Germany", "description": "head of government of the Federal Republic of Germany"},
    {"id": "Q7397", "label": "software", "description": "non-tangible executable component of a computer"},
]}


def _lab(**kw):
    return {k.replace("_", "-"): {"language": k.replace("_", "-"), "value": v} for k, v in kw.items()}


WD_GET = {"entities": {
    "Q21482565": {"labels": _lab(en="Chancellor", zh_hant="錢斯洛", zh_tw="錢斯洛"), "descriptions": _lab(en="family name"), "sitelinks": {}},
    "Q56675831": {"labels": _lab(en="Chancellor", zh="钱塞勒", zh_hant="錢斯洛", zh_tw="錢斯洛"), "descriptions": _lab(en="male given name"),
                  "sitelinks": {}},
    "Q373085": {"labels": _lab(en="chancellor", zh_hant="chancellor", zh_tw="chancellor", zh="chancellor", zh_cn="chancellor"),
                "descriptions": _lab(en="executive position in a government"), "sitelinks": {"zhwiki": {"title": "Chancellor (职称)"}}},
    "Q61061": {"labels": _lab(en="chancellor", zh="校監"), "descriptions": _lab(en="leader of a university or a college"),
               "sitelinks": {"zhwiki": {"title": "校監"}}},
    "Q4970706": {"labels": _lab(en="Federal Chancellor of Germany", zh_hant="聯邦總理 (德國)", zh="德国联邦总理", zh_cn="联邦总理"),
                 "descriptions": _lab(en="head of government of the Federal Republic of Germany"), "sitelinks": {}},
    "Q7397": {"labels": _lab(en="software", zh="软件"), "descriptions": _lab(en="non-tangible executable component of a computer", zh="计算机程序"),
              "sitelinks": {"zhwiki": {"title": "软件"}}},
}}
WP_VARIANTS = {"query": {"pages": [
    {"title": "软件", "varianttitles": {"zh-tw": "軟體", "zh-cn": "软件", "zh-hk": "軟件"}},
    {"title": "校監", "varianttitles": {"zh-tw": "校監", "zh-cn": "校监", "zh-hk": "校監"}},
    {"title": "Chancellor (职称)", "varianttitles": {"zh-tw": "Chancellor (職稱)", "zh-cn": "Chancellor (职称)"}},
]}}
WP_LANGLINKS = {"query": {"pages": [{"pageid": 1, "title": "Jensen Huang", "langlinks": [{"lang": "zh", "title": "黄仁勋"}]}]}}
WP_DISAMBIG = {"query": {"pages": [{"pageid": 2, "title": "Mercury", "pageprops": {"disambiguation": ""},
                                    "langlinks": [{"lang": "zh", "title": "Mercury"}]}]}}


class Fake:
    """假的 Wikimedia：記下每個請求；可以指定某一步回什麼。"""

    def __init__(self, search=WD_SEARCH, get=WD_GET, variants=WP_VARIANTS, langlinks=WP_LANGLINKS, fail=None):
        self.requests: list = []
        self.search, self.get, self.variants, self.langlinks = search, get, variants, langlinks
        self.fail = fail or {}  # 步驟名 → httpx.Response 或例外

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.requests.append((url.hostname, params, dict(request.headers)))
        action = params.get("action")
        step = {"wbsearchentities": "search", "wbgetentities": "get"}.get(action) or ("variants" if "inprop" in params else "langlinks")
        if step in self.fail:
            res = self.fail[step]
            if isinstance(res, Exception):
                raise res
            return res
        return httpx.Response(200, json=getattr(self, step))

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler), headers={"User-Agent": term_lookup.USER_AGENT})


def section_sent():
    print("A. 送出去的東西")
    fake = Fake()
    term_lookup.lookup("Chancellor", "zh-TW", client=fake.client())
    hosts = {h for h, _, _ in fake.requests}
    check("只連 Wikidata 與維基百科", hosts <= {"www.wikidata.org", "zh.wikipedia.org", "en.wikipedia.org"}, hosts)
    check("一次查詢最多 3 個請求（額度每分鐘 10 次）", 1 <= len(fake.requests) <= 3, len(fake.requests))
    allowed_keys = {"action", "search", "language", "uselang", "type", "limit", "format", "ids", "props", "languages", "sitefilter",
                    "titles", "prop", "inprop", "formatversion", "redirects", "lllang", "ppprop"}
    keys = {k for _, p, _ in fake.requests for k in p}
    check("參數只有查詢需要的欄位", keys <= allowed_keys, keys - allowed_keys)
    served = {"Chancellor"} | set(WD_GET["entities"]) | {v["sitelinks"]["zhwiki"]["title"] for v in WD_GET["entities"].values() if v["sitelinks"]}
    free_text = []
    for _, p, _ in fake.requests:
        for k in ("search", "ids", "titles"):
            free_text += [x for x in p.get(k, "").split("|") if x]
    check("送出的文字只有那個詞，和服務自己回傳的編號／條目名", set(free_text) <= served, set(free_text) - served)
    ua = fake.requests[0][2].get("user-agent", "")
    check("User-Agent 有 App 名稱與版本，沒有信箱或使用者資料", ua.startswith("EvoInterpreter/") and "@" not in ua
          and "Users" not in ua and "python-httpx" not in ua.split(" ")[0], ua)
    for bad, why in (("", "空的"), ("x" * 61, "超過 60 字"), ("first line\nsecond line", "有換行（是句子不是詞）")):
        fake = Fake()
        try:
            term_lookup.lookup(bad, "zh-TW", client=fake.client())
            ok = False
        except LookupFailed as exc:
            ok = exc.kind == "not_a_term"
        check(f"不是一個詞（{why}）→ 完全不送", ok and not fake.requests, len(fake.requests))
    for term, lang in (("鄭麗文", "zh"), ("ソフトウェア", "ja"), ("소프트웨어", "ko"), ("TSMC", "en")):
        fake = Fake()
        term_lookup.lookup(term, "en", client=fake.client())
        check(f"「{term}」用 {lang} 搜尋", fake.requests[0][1].get("language") == lang, fake.requests[0][1].get("language"))


def section_results():
    print("B. 查到的結果（真實回應）")
    out = term_lookup.lookup("Chancellor", "zh-TW", client=Fake().client())
    texts = [c.text for c in out]
    check("有結果而且不超過上限", 0 < len(out) <= term_lookup.MAX_RESULTS, len(out))
    check("姓氏「錢斯洛」只列一次（兩筆同名合併）", texts.count("錢斯洛") == 1, texts)
    check("大學的「校監」有列出", "校監" in texts, texts)
    de = next((c for c in out if c.text == "聯邦總理"), None)
    check("「聯邦總理 (德國)」去掉括號，括號內容放在說明", de is not None and "德國" in de.note and "Federal Chancellor of Germany" in de.note,
          de)
    check("英文原樣的「chancellor」不當成譯名", not any(t.casefold() == "chancellor" or "Chancellor" in t for t in texts), texts)
    check("中文目標的候選都有漢字", all(term_lookup._HAN.search(t) for t in texts), texts)
    check("台灣用語：软件 → 軟體（維基百科地區寫法，不是逐字轉繁）", "軟體" in texts and "軟件" not in texts and "软件" not in texts, texts)
    check("順序照搜尋結果（姓氏在前、軟體在後）", texts.index("錢斯洛") < texts.index("校監") < texts.index("軟體"), texts)
    check("每筆都有來源與連結", all(c.source in (term_lookup.SRC_WIKIDATA, term_lookup.SRC_WIKIPEDIA) and c.url.startswith("https://")
                           for c in out), [(c.source, c.url) for c in out])
    check("說明是英文名稱＋描述，方便分辨", any("leader of a university" in c.note for c in out if c.text == "校監"),
          [c.note for c in out if c.text == "校監"])
    cn = [c.text for c in term_lookup.lookup("Chancellor", "zh-CN", client=Fake().client())]
    check("簡體目標給簡體", "校监" in cn and "软件" in cn and "錢斯洛" not in cn, cn)
    fake = Fake(search={"search": [{"id": "Q1"}]}, get={"entities": {"Q1": {
        "labels": _lab(zh="鄭麗文", en="Cheng Li-wun"), "descriptions": _lab(en="Taiwanese politician"), "sitelinks": {"enwiki": {"title": "Cheng Li-wun"}}}}})
    en = term_lookup.lookup("鄭麗文", "en", client=fake.client())
    check("中文詞查英文譯名", [c.text for c in en] == ["Cheng Li-wun"] and len(fake.requests) == 2, [c.text for c in en])
    # Wikidata 搜不到 → 維基百科條目的跨語言連結
    fake = Fake(search={"search": []}, variants={"query": {"pages": [{"title": "黄仁勋", "varianttitles": {"zh-tw": "黃仁勳", "zh-cn": "黄仁勋"}}]}})
    out = term_lookup.lookup("Jensen Huang", "zh-TW", client=fake.client())
    check("Wikidata 搜不到時用維基百科條目名，而且是台灣寫法（黃仁勳，不是逐字轉的「勛」）",
          [c.text for c in out] == ["黃仁勳"] and out[0].source == term_lookup.SRC_WIKIPEDIA and len(fake.requests) == 3,
          [(c.text, c.source) for c in out])
    out = term_lookup.lookup("Mercury", "zh-TW", client=Fake(search={"search": []}, langlinks=WP_DISAMBIG).client())
    check("消歧義頁不算結果", out == [], out)
    out = term_lookup.lookup("Zzyzzyx", "zh-TW", client=Fake(search={"search": []}, langlinks={"query": {"pages": [{"title": "Zzyzzyx", "missing": True}]}}).client())
    check("查無結果回空清單（不是錯誤）", out == [], out)


def section_failures():
    print("C. 查不成")
    limited = httpx.Response(429, text="You are making too many requests to the API.", headers={"retry-after": "37"})

    def fails(fake, term="Chancellor"):
        try:
            term_lookup.lookup(term, "zh-TW", client=fake.client())
        except LookupFailed as exc:
            return exc
        except Exception as exc:  # noqa: BLE001
            return exc
        return None

    exc = fails(Fake(fail={"search": limited}))
    check("被限流（429）→ rate_limited，帶等待秒數，訊息叫使用者稍後再試或直接輸入",
          isinstance(exc, LookupFailed) and exc.kind == "rate_limited" and exc.retry_after_s == 37 and "稍後再試" in exc.message, exc)
    fake = Fake(fail={"search": limited})
    fails(fake)
    check("被拒絕後不重試（不輪詢）", len(fake.requests) == 1, len(fake.requests))
    exc = fails(Fake(fail={"search": httpx.ConnectError("no route")}))
    check("斷線 → offline", isinstance(exc, LookupFailed) and exc.kind == "offline", exc)
    exc = fails(Fake(fail={"search": httpx.ReadTimeout("slow")}))
    check("逾時 → offline", isinstance(exc, LookupFailed) and exc.kind == "offline", exc)
    exc = fails(Fake(fail={"search": httpx.Response(200, text="<html>captive portal</html>")}))
    check("回傳不是 JSON（例如飯店登入頁）→ bad_response", isinstance(exc, LookupFailed) and exc.kind == "bad_response", exc)
    exc = fails(Fake(fail={"get": httpx.Response(503, text="busy")}))
    check("伺服器錯誤 → offline", isinstance(exc, LookupFailed) and exc.kind == "offline", exc)
    out = term_lookup.lookup("Chancellor", "zh-TW", client=Fake(fail={"variants": limited}).client())
    texts = [c.text for c in out]
    check("只有地區寫法那一步被拒絕：已有的結果照給（本機轉繁體）", "校監" in texts and "錢斯洛" in texts and "軟件" in texts, texts)
    cn = [c.text for c in term_lookup.lookup("Chancellor", "zh-TW", client=Fake().client())]
    check("地區寫法查得到時不列逐字轉換的那個（軟件）", "軟體" in cn and "軟件" not in cn, cn)
    check("逾時設定：連線 3 秒、整體 6 秒（不會讓視窗等很久）", term_lookup.TIMEOUT.connect == 3.0 and term_lookup.TIMEOUT.read == 6.0)


def section_dialog():
    print("D. 加詞視窗")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from app import i18n, i18n_qt
    from app.quick_term import QuickTermDialog

    app = QApplication.instance() or QApplication([])
    i18n_qt.install_qt_translator(app)
    calls: list = []
    saved: list = []
    cands = term_lookup.lookup("Chancellor", "zh-TW", client=Fake().client())

    def fake_lookup(term, target):
        calls.append((term, target))
        return cands

    def make(lookup_fn=fake_lookup, preset="Chancellor", original="The Chancellor will make a statement to the House today."):
        dlg = QuickTermDialog({}, lambda k, v: saved.append((k, v)), original=original, translation="大學者今天將向議會發表聲明。",
                              preset_term=preset, target_lang="zh-TW", lookup_fn=lookup_fn)
        dlg.show()
        app.processEvents()
        return dlg

    dlg = make()
    check("開視窗不會查（沒按就不連網）", calls == [], calls)
    check("有「🔎 線上查譯名」按鈕，有詞才可以按", dlg.btn_lookup.isEnabled() and "線上查譯名" in dlg.btn_lookup.text())
    check("結果清單一開始不顯示", not dlg.lst_lookup.isVisible() and not dlg.lbl_lookup.isVisible())
    check("提示有說只送出那個詞", "只會送出" in dlg.btn_lookup.toolTip() and "不會送出字幕" in dlg.btn_lookup.toolTip(), dlg.btn_lookup.toolTip())
    dlg.btn_lookup.click()
    app.processEvents()
    check("按了才查，而且只查一次、只給那個詞（不是整句字幕）", calls == [("Chancellor", "zh-TW")], calls)
    check("結果列成清單", dlg.lst_lookup.isVisible() and dlg.lst_lookup.count() == len(cands), dlg.lst_lookup.count())
    lines = [dlg.lst_lookup.item(i).text() for i in range(dlg.lst_lookup.count())]
    check("每一列有譯名、說明、來源", any("校監" in s and "leader of a university" in s and "〔" in s for s in lines), lines[:3])
    check("查完「譯法」還是空的（不自動填）", dlg.txt_value.text() == "", dlg.txt_value.text())
    check("查完沒有自動存", saved == [], saved)
    row = next(i for i in range(dlg.lst_lookup.count()) if dlg.lst_lookup.item(i).data(Qt.ItemDataRole.UserRole) == "校監")
    dlg.lst_lookup.itemClicked.emit(dlg.lst_lookup.item(row))
    check("點了才填進「譯法」，填的是譯名本身（沒有說明文字）", dlg.txt_value.text() == "校監", dlg.txt_value.text())
    dlg.txt_value.setText("校長")
    dlg.btn_save.click()
    check("填入後還可以改，存的是使用者最後的字（設定優先）", saved == [("Chancellor", "校長")], saved)

    saved.clear()
    dlg = make(preset="")
    check("還沒有詞時按鈕不能按", not dlg.btn_lookup.isEnabled())
    dlg.txt_term.setText("Chancellor")
    check("輸入詞之後可以按", dlg.btn_lookup.isEnabled())
    dlg.close()

    def limited(term, target):
        raise LookupFailed("rate_limited", term_lookup.MSG_RATE_LIMITED, 37)

    dlg = make(lookup_fn=limited)
    dlg.btn_lookup.click()
    app.processEvents()
    check("被限流：視窗顯示看得懂的訊息與等待秒數", "稍後再試" in dlg.lbl_lookup.text() and "37" in dlg.lbl_lookup.text(), dlg.lbl_lookup.text())
    check("查詢失敗後按鈕恢復、照樣能加詞", dlg.btn_lookup.isEnabled() and dlg.btn_save.isEnabled())
    dlg.txt_value.setText("財政大臣")
    dlg.btn_save.click()
    check("查詢失敗不影響加詞", saved == [("Chancellor", "財政大臣")], saved)

    def boom(term, target):
        raise RuntimeError("unexpected")

    dlg = make(lookup_fn=boom)
    dlg.btn_lookup.click()
    app.processEvents()
    check("查詢程式出錯也只顯示訊息，視窗不壞", dlg.lbl_lookup.isVisible() and "直接輸入" in dlg.lbl_lookup.text(), dlg.lbl_lookup.text())
    dlg.close()
    dlg = make(lookup_fn=lambda term, target: [])
    dlg.btn_lookup.click()
    app.processEvents()
    check("查無結果：顯示「查無結果」", "查無結果" in dlg.lbl_lookup.text() and not dlg.lst_lookup.isVisible(), dlg.lbl_lookup.text())
    dlg.close()

    # 英文介面：按鈕、提示、狀態都是英文；候選譯名本身是中文（那是要填的值）
    i18n.set_language("en")
    try:
        dlg = make()
        check("英文介面：按鈕與提示是英文", not i18n.has_cjk(dlg.btn_lookup.text()) and not i18n.has_cjk(dlg.btn_lookup.toolTip()),
              (dlg.btn_lookup.text(), dlg.btn_lookup.toolTip()))
        dlg.btn_lookup.click()
        app.processEvents()
        check("英文介面：查到幾個的說明是英文", not i18n.has_cjk(dlg.lbl_lookup.text().replace("「", "").replace("」", "")), dlg.lbl_lookup.text())
        check("英文介面：來源名稱是英文", all("維基百科" not in dlg.lst_lookup.item(i).text() for i in range(dlg.lst_lookup.count())))
        dlg.close()
        for fn in (limited, lambda term, target: []):
            dlg = make(lookup_fn=fn)
            dlg.btn_lookup.click()
            app.processEvents()
            check("英文介面：失敗／查無結果訊息是英文", not i18n.has_cjk(dlg.lbl_lookup.text()), dlg.lbl_lookup.text())
            dlg.close()
    finally:
        i18n.set_language("zh")
    src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    check("主程式開加詞視窗時帶入目標語言", "target_lang=self._cfg.target_language" in src)


def section_log():
    print("E. log 不記詞本身")
    records: list = []

    class Grab(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    h = Grab()
    logging.getLogger().addHandler(h)
    old = logging.getLogger("app.term_lookup").level
    logging.getLogger("app.term_lookup").setLevel(logging.DEBUG)
    try:
        term_lookup.lookup("Chancellor", "zh-TW", client=Fake().client())
        try:
            term_lookup.lookup("Chancellor", "zh-TW", client=Fake(fail={"search": httpx.Response(429, text="x")}).client())
        except LookupFailed:
            pass
        term_lookup.lookup("Chancellor", "zh-TW", client=Fake(fail={"variants": httpx.Response(429, text="x")}).client())
    finally:
        logging.getLogger().removeHandler(h)
        logging.getLogger("app.term_lookup").setLevel(old)
    mine = [m for m in records if "Term lookup" in m]
    check("有記數量", any("candidates" in m for m in mine), mine)
    check("log 沒有詞、沒有譯名", not any("chancellor" in m.lower() or "校監" in m or "錢斯洛" in m for m in records), mine)


def section_bug28():
    print("F. bug #28：Chancellor 翻成「大學者」——查到、選了、之後每一句都用選的譯法")
    from app import translator

    cands = term_lookup.lookup("Chancellor of the Exchequer", "zh-TW", client=Fake(
        search={"search": [{"id": "Q531471"}]},
        get={"entities": {"Q531471": {"labels": _lab(en="Chancellor of the Exchequer", zh_tw="財政大臣", zh="财政大臣"),
                                      "descriptions": _lab(en="Minister for Finance in the United Kingdom"), "sitelinks": {}}}}).client())
    check("職稱查得到常見譯名（財政大臣）", [c.text for c in cands] == ["財政大臣"], cands)
    glossary = {"Chancellor": cands[0].text}
    prot, mapping = translator.protect_terms("The Chancellor will make a statement today.", glossary, "zh-TW")
    out, ok = translator.restore_terms(prot.replace("The", "").replace("will make a statement today.", "今天將發表聲明。"), mapping)
    check("加進詞彙表後，翻譯時這個詞固定用選的譯法（不再是大學者）", ok and "財政大臣" in out and "大學者" not in out and "Chancellor" not in prot, (prot, out))


def main() -> int:
    section_sent()
    section_results()
    section_failures()
    section_dialog()
    section_log()
    section_bug28()
    print("ALL_TERM_LOOKUP_PASSED" if not FAILS else f"TERM_LOOKUP_FAILED {len(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
