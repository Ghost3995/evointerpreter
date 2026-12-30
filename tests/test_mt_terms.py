"""v3.12：AI 離線翻譯（Hy-MT3）的詞彙表流程。

盲評結果（tools/mt_prompt_bench.py，tests/_artifacts/mt_bench/v312/）：
  譯法以原詞開頭的名詞（RMA（退換貨授權）、FAE（…））照舊用 Zxa 代號；
  譯法是中文詞的（ETA→預計時間（ETA）、TBD→待定（TBD）、ASAP→盡快）不遮，讓模型照文法翻，再用程式補註解；
  代號換回後留下的「）  報告」「仍是 待定」中文間空白要清掉。
離線語言包與線上服務仍全部用代號（只有 Hy-MT3 換流程）。

不需要模型：用假的 Hy-MT3（記下收到的句子、照表回譯文）。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import AppConfig  # noqa: E402
from app.translator import LiveTranslator, protect_terms  # noqa: E402

GLOSSARY = {
    "Teams": "Teams", "Avex": "Avex", "FAE": "FAE（現場應用工程師）", "BOM": "BOM（物料清單）",
    "EVT": "EVT（工程驗證測試）", "DVT": "DVT（設計驗證測試）", "MP": "MP（量產）", "EOL": "EOL（停產）",
    "RMA": "RMA（退換貨授權）", "PCB": "PCB", "SKU": "SKU", "QA": "QA", "ETA": "預計時間（ETA）",
    "TBD": "待定（TBD）", "ASAP": "盡快",
}

FAILED: list = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail!r}"))
    if not cond:
        FAILED.append(name)


class FakeHymt:
    """假的 Hy-MT3：table 依「收到的句子」回譯文；沒列到的句子回 default。"""

    def __init__(self):
        self.table: dict = {}
        self.default = ""
        self.seen: list = []
        self._ready = True

    def ready(self):
        return self._ready

    def run(self, text):
        self.seen.append(text)
        return self.table.get(text, self.default)


class FakeMgr:
    def __init__(self):
        self.hymt = FakeHymt()
        self.argos_seen: list = []
        self.argos_table: dict = {}

    def hymt_usable(self, dst):
        return True

    def hymt_translate(self, text, src, dst, interim=False):
        return self.hymt.run(text)

    def translate(self, text, src, dst, *, use_hymt=True, interim=False):
        if use_hymt and self.hymt_usable(dst):
            return self.hymt.run(text), "AI 離線翻譯"
        self.argos_seen.append(text)
        return self.argos_table.get(text, "離線包譯文 " + text), "離線 NMT"

    def can_translate(self, *a, **k):
        return True

    def describe_route(self, *a, **k):
        return "AI 離線翻譯"


def make(provider="auto_best", dst="zh-TW"):
    cfg = AppConfig()
    cfg.translator_provider = provider
    cfg.source_language, cfg.target_language = "en", dst
    cfg.glossary = dict(GLOSSARY)
    mgr = FakeMgr()
    tr = LiveTranslator(cfg, offline_mgr=mgr)
    tr._resolve_endpoint = lambda c: ("offline", "", "", "")
    return tr, mgr


def zx(text):
    """這句送給 Hy-MT3 時各詞的代號（用全部詞彙表算出來的，只用來找句中位置）。"""
    return re.findall(r"Zx[a-z]", text)


def section_hymt_path():
    print("[Hy-MT3 path: nouns masked, Chinese-word terms left for the model]")
    tr, mgr = make()
    src = "Please send the RMA report ASAP."
    mgr.hymt.default = "請盡快寄送 Zxa 報告。"
    out = tr.translate(src, detected_lang="en")
    sent = mgr.hymt.seen[0] if mgr.hymt.seen else ""
    check("ASAP is sent to Hy-MT3 as the word itself (not a placeholder)", "ASAP" in sent and len(zx(sent)) == 1, sent)
    check("RMA is still protected with a Zxa placeholder", "RMA" not in sent and "Zxa" in sent, sent)
    check("RMA restored with its note and no stray space before Chinese", out == "請盡快寄送 RMA（退換貨授權）報告。", out)

    tr, mgr = make()
    src = "ETA for the EVT samples is still TBD."
    mgr.hymt.default = "Zxa 樣本的預計時間仍為待定。"
    out = tr.translate(src, detected_lang="en")
    sent = mgr.hymt.seen[0] if mgr.hymt.seen else ""
    check("ETA / TBD left as words, EVT masked", sent.startswith("ETA for the Zx") and sent.endswith("still TBD."), sent)
    check("Chinese-first terms annotated after translation (預計時間（ETA）、待定（TBD）)",
          out == "EVT（工程驗證測試）樣本的預計時間（ETA）仍為待定（TBD）。", out)

    tr, mgr = make()
    mgr.hymt.default = "EVT 樣本的 ETA 仍然 TBD。"
    out = tr.translate("ETA for the EVT samples is still TBD.", detected_lang="en")
    check("model kept the English word → annotated in place", "預計時間（ETA）" in out and "待定（TBD）" in out, out)

    # 已經有完整寫法：不可重複加註
    tr, mgr = make()
    mgr.hymt.default = "Zxa 樣本的預計時間（ETA）仍為待定（TBD）。"
    out = tr.translate("ETA for the EVT samples is still TBD.", detected_lang="en")
    check("no double annotation", out.count("（ETA）") == 1 and out.count("（TBD）") == 1, out)

    # 代號弄丟 → 原句重翻，名詞也要補註解
    tr, mgr = make()
    src = "Can the FAE check the PCB on the returned unit?"
    mgr.hymt.table[src] = "FAE 可以檢查退回機台的 PCB 嗎？"
    mgr.hymt.default = "可以檢查退回機台的電路板嗎？"  # 帶代號那次：兩個代號都弄丟
    out = tr.translate(src, detected_lang="en")
    check("placeholder lost → retranslated with the raw sentence", len(mgr.hymt.seen) == 2 and mgr.hymt.seen[1] == src, mgr.hymt.seen)
    check("retranslation still gets the noun note", out == "FAE（現場應用工程師）可以檢查退回機台的 PCB 嗎？", out)

    # 英文與中文之間的空白保留（台灣排版常見），只清中文之間的
    tr, mgr = make()
    mgr.hymt.default = "讓我在 Zxa 上分享螢幕。"
    out = tr.translate("Let me share my screen in Teams.", detected_lang="en")
    check("space between Latin and Chinese kept", out == "讓我在 Teams 上分享螢幕。", out)

    # 詞的一部分不可被當成術語（MPEG 不是 MP）
    tr, mgr = make()
    mgr.hymt.default = "這個 MPEG 檔案的預計時間是週五。"
    out = tr.translate("The MPEG file ETA is Friday.", detected_lang="en")
    check("MPEG untouched; ETA annotated", "MPEG 檔案" in out and "MP（量產）" not in out and "預計時間（ETA）" in out, out)


def section_glossary_guarantee():
    print("[glossary still enforced]")
    # 模型換了別的說法（「儘速」而不是詞彙表的「盡快」）→ 退回全部代號的舊做法
    tr, mgr = make()
    src = "Please send the RMA report ASAP."
    mgr.hymt.default = "請儘速寄送 Zxa 報告。"
    mgr.hymt.table["Please send the Zxa report Zxb."] = "請 Zxb 寄送 Zxa 報告。"
    out = tr.translate(src, detected_lang="en")
    check("other wording for a glossary word → retranslated with placeholders", len(mgr.hymt.seen) == 2
          and mgr.hymt.seen[1] == "Please send the Zxa report Zxb.", mgr.hymt.seen)
    check("…and the glossary wording is used", "盡快" in out and "RMA（退換貨授權）" in out and "儘速" not in out, out)

    tr, mgr = make()
    mgr.hymt.default = "Zxa 的預計完成時間為下週五。"  # 「預計時間」「ETA」都不在 → 無法補註
    mgr.hymt.table["The Zxa build is delayed, so the Zxb is next Friday."] = "Zxa 版本延後，Zxb 為下週五。"
    out = tr.translate("The EVT build is delayed, so the ETA is next Friday.", detected_lang="en")
    check("note cannot be added → placeholder fallback keeps 預計時間（ETA）", "預計時間（ETA）" in out and "EVT（工程驗證測試）" in out, out)

    # 中文原詞（人名）→ 英文譯法：照舊用代號（不可交給模型自由翻）
    tr, mgr = make(dst="en")
    tr._cfg.source_language = "zh-TW"
    tr._cfg.glossary = {"王小明": "Wang Xiaoming", "ASAP": "盡快"}
    mgr.hymt.default = "Zxa said he will reply soon."
    out = tr.translate("王小明說他會盡快回覆", detected_lang="zh")
    sent = mgr.hymt.seen[0] if mgr.hymt.seen else ""
    check("Chinese-key entry (name) still masked", "王小明" not in sent and "Zxa" in sent, sent)
    check("name restored from glossary", out == "Wang Xiaoming said he will reply soon.", out)

    tr, mgr = make()
    tr._cfg.glossary = {"Puck": "運算盒"}
    mgr.hymt.default = "把線接到運算盒上。"
    out = tr.translate("Connect the cable to the Puck.", detected_lang="en")
    check("English word → plain Chinese wording: kept when the model uses it (one call)", out == "把線接到運算盒上。"
          and len(mgr.hymt.seen) == 1 and "Puck" in mgr.hymt.seen[0], (out, mgr.hymt.seen))


def section_other_targets_and_engines():
    print("[other targets / engines unchanged]")
    tr, mgr = make(dst="en")
    tr._cfg.source_language = "zh-TW"
    mgr.hymt.default = "Please send the Zxa report ASAP."
    out = tr.translate("請盡快寄 RMA 報告", detected_lang="zh")
    check("English target: no Chinese notes added", not re.search(r"[一-鿿]", out), out)

    # 離線語言包（Hy-MT3 不在）：仍全部用代號
    tr, mgr = make(provider="offline_nmt")
    mgr.hymt._ready = False
    mgr.hymt_usable = lambda dst: False
    mgr.argos_table["Please send the Zxa report Zxb."] = "請寄送 Zxa 報告 Zxb。"
    out = tr.translate("Please send the RMA report ASAP.", detected_lang="en")
    sent = mgr.argos_seen[0] if mgr.argos_seen else ""
    check("offline packs: ASAP still masked (Zxa for every term)", "ASAP" not in sent and len(zx(sent)) == 2, sent)
    check("offline packs: no stray spaces between Chinese after restoring placeholders", out == "請寄送RMA（退換貨授權）報告盡快。"
          or out == "請寄送 RMA（退換貨授權）報告盡快。", out)

    prot, mapping = protect_terms("Please send the RMA report ASAP.", GLOSSARY, "zh-TW")
    check("protect_terms itself unchanged (online services)", len(mapping) == 2 and "ASAP" not in prot, prot)

    # 提供者選 offline_nmt、但 Hy-MT3 已就緒：走 Hy-MT3 專屬流程
    tr, mgr = make(provider="offline_nmt")
    mgr.hymt.default = "請盡快寄送 Zxa 報告。"
    out = tr.translate("Please send the RMA report ASAP.", detected_lang="en")
    sent = mgr.hymt.seen[0] if mgr.hymt.seen else ""
    check("offline provider + Hy-MT3 ready: same Hy-MT3 glossary flow", "ASAP" in sent and out == "請盡快寄送 RMA（退換貨授權）報告。", (sent, out))


def main():
    section_hymt_path()
    section_glossary_guarantee()
    section_other_targets_and_engines()
    print("ALL_MT_TERMS_CHECKS_PASSED" if not FAILED else f"SOME_MT_TERMS_CHECKS_FAILED ({len(FAILED)})")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
