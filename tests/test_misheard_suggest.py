"""v3.25 加詞視窗「常誤聽為」候選（從最近的字幕找讀音或拼字相近的寫法，做成勾選框，不自動填）。

  A. 英文：聽起來像（Cooper Netties ≈ Kubernetes）、拼字像（Chancelor）才列；詞本身加上下文、一般小寫單字不列
  B. 中文：同字數、每個字同音或近音（台灣口音）才列；意思不相干的句子不列
  C. 加詞視窗：候選是勾選框、預設不勾；沒勾就不會學；勾了才跟手打的一起送出；換詞重算而且不會自己打勾；
     「常誤聽為」輸入框永遠不會被自動填
  D. 只在本機比對（不連網）、夠快
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

from app import misheard_suggest as ms  # noqa: E402

FAILS: list = []

TEXTS = [
    "We deploy it on Cooper Netties every week.",
    "The Kuber Netis cluster is down again.",
    "Please check the time and the bill before the new bill of materials.",
    "I asked Jensen Wong about the roadmap, and Jensen Hwang agreed.",
    "The chancellor spoke. The Chancelor will resign. A councillor objected.",
    "ASAP is Zip, we build it today.",
    "正立文今天發表談話",
    "國民黨主席鄭力文表示會再研究",
    "今天天氣很好，我們去吃飯",
    "台積電的陳力文也來了",
]


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAILS.append(name)


def section_english():
    print("A. 英文")
    out = ms.suggest("Kubernetes", TEXTS)
    check("聽起來像的兩種寫法都找到（Cooper Netties、Kuber Netis）", out[:2] == ["Cooper Netties", "Kuber Netis"], out)
    out = ms.suggest("Jensen Huang", TEXTS)
    check("人名的兩種聽錯寫法", set(out) == {"Jensen Hwang", "Jensen Wong"}, out)
    out = ms.suggest("Chancellor", TEXTS)
    check("拼字差一個字母的列出（Chancelor）", "Chancelor" in out, out)
    check("詞本身加上下文不是聽錯（The chancellor、chancellor spoke）", not any("chancellor" in o.lower() for o in out), out)
    check("不帶冠詞、介系詞（A councillor、is Zip）", not any(o.split()[0].lower() in ("a", "the", "is") for o in out), out)
    check("一般小寫單字不列（bill、build）", ms.suggest("bill", TEXTS) == [] and ms.suggest("build", TEXTS) == [], (ms.suggest("bill", TEXTS), ms.suggest("build", TEXTS)))
    check("不相干的詞沒有候選（ASAP、EVT）", ms.suggest("ASAP", TEXTS) == [] and ms.suggest("EVT", TEXTS) == [])
    check("太短的詞不比對", ms.suggest("A", TEXTS) == [])
    check("已經在別處登記的寫法可以排除", "Cooper Netties" not in ms.suggest("Kubernetes", TEXTS, exclude=["cooper netties"]))
    many = [f"The Kuber Netis{i} node and Kooper Netes{i} pod." for i in range(20)]
    check("最多列 6 個", len(ms.suggest("Kubernetes", many)) <= ms.MAX_SUGGEST == 6, len(ms.suggest("Kubernetes", many)))
    check("清濁音、c／k 不分的發音骨架", ms.sound_key("Cooper Netties") == ms.sound_key("Kubernetes"), (ms.sound_key("Cooper Netties"), ms.sound_key("Kubernetes")))


def section_chinese():
    print("B. 中文")
    out = ms.suggest("鄭麗文", TEXTS)
    check("同音、近音的寫法找到（鄭力文、正立文）", set(out) == {"鄭力文", "正立文"}, out)
    check("只有一個字同音的不算（陳力文：陳≠鄭）", "陳力文" not in out, out)
    check("不相干的句子沒有候選", ms.suggest("蔡英文", TEXTS) == [], ms.suggest("蔡英文", TEXTS))
    check("單一個中文字不比對", ms.suggest("鄭", TEXTS) == [])
    check("簡體字幕也對得上（郑力文）", ms.suggest("鄭麗文", ["主席郑力文表示"]) == ["郑力文"], ms.suggest("鄭麗文", ["主席郑力文表示"]))
    check("中英混合的詞不比對（不亂猜）", ms.suggest("AI助理", TEXTS) == [])


def section_dialog():
    print("C. 加詞視窗")
    from PySide6.QtWidgets import QApplication

    from app import i18n, i18n_qt
    from app.quick_term import QuickTermDialog

    app = QApplication.instance() or QApplication([])
    i18n_qt.install_qt_translator(app)
    saved: list = []
    learned: list = []

    def make(preset="Kubernetes", texts=TEXTS, on_misheard=lambda v, t: learned.append((list(v), t))):
        dlg = QuickTermDialog({}, lambda k, v: saved.append((k, v)), original="We deploy it on Cooper Netties every week.",
                              preset_term=preset, on_misheard=on_misheard, recent_texts=texts, lookup_fn=lambda term, target: [])
        dlg.show()
        app.processEvents()
        return dlg

    dlg = make()
    boxes = [c.text() for c in dlg._heard_checks]
    check("候選列成勾選框", dlg.box_heard.isVisible() and boxes[:2] == ["Cooper Netties", "Kuber Netis"], boxes)
    check("預設都不勾", not any(c.isChecked() for c in dlg._heard_checks))
    check("「常誤聽為」輸入框沒有被自動填", dlg.txt_misheard.text() == "", dlg.txt_misheard.text())
    dlg.btn_save.click()
    check("沒勾就存：不會學任何寫法", learned == [] and saved == [("Kubernetes", "Kubernetes")], (learned, saved))

    saved.clear()
    dlg = make()
    dlg._heard_checks[0].setChecked(True)
    dlg.txt_misheard.setText("Kubernetis, Cooper Netties")
    dlg.btn_save.click()
    check("勾的跟手打的一起送出，不重複", learned == [(["Kubernetis", "Cooper Netties"], "Kubernetes")], learned)

    learned.clear()
    dlg = make()
    dlg._heard_checks[1].setChecked(True)
    dlg.txt_term.setText("Jensen Huang")
    app.processEvents()
    boxes = [c.text() for c in dlg._heard_checks]
    check("換一個詞：候選重算", set(boxes) == {"Jensen Hwang", "Jensen Wong"}, boxes)
    check("換詞後新的候選不會自己打勾", not any(c.isChecked() for c in dlg._heard_checks))
    dlg.txt_term.setText("ASAP")
    app.processEvents()
    check("沒有候選時整列收起來", not dlg.box_heard.isVisible() and dlg._heard_checks == [])
    dlg.txt_term.setText("Kubernetes")
    app.processEvents()
    dlg._heard_checks[0].setChecked(True)
    dlg.txt_misheard.setText("x")  # 觸發重新整理：候選沒變，勾選要留著
    app.processEvents()
    check("重新整理時使用者勾過的保留", dlg._heard_checks[0].isChecked() and not dlg._heard_checks[1].isChecked())
    dlg.close()

    dlg = make(texts=[])
    check("沒有最近的字幕：不顯示候選列", not dlg.box_heard.isVisible())
    dlg.close()
    dlg = make(on_misheard=None)
    check("沒有「常誤聽為」功能的入口：不顯示候選列", not dlg.box_heard.isVisible() and dlg._heard_checks == [])
    dlg.close()

    i18n.set_language("en")
    try:
        dlg = make(preset="鄭麗文")
        from PySide6.QtWidgets import QLabel

        labels = [w.text() for w in dlg.box_heard.findChildren(QLabel)]
        check("英文介面：說明文字是英文", labels and not any(i18n.has_cjk(t) for t in labels), labels)
        check("英文介面：候選是字幕上的原字，不翻譯", {c.text() for c in dlg._heard_checks} == {"鄭力文", "正立文"}, [c.text() for c in dlg._heard_checks])
        dlg.close()
    finally:
        i18n.set_language("zh")
    src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    check("主程式開加詞視窗時帶入最近的字幕原文", "recent_texts=list(self._recent_originals)" in src)


def section_local():
    print("D. 只在本機、夠快")
    src = (ROOT / "app" / "misheard_suggest.py").read_text(encoding="utf-8")
    check("比對模組不連網（沒有 httpx／socket／urllib）", not any(x in src for x in ("httpx", "socket", "urllib", "requests")))
    big = TEXTS * 30  # 300 句
    ms.suggest("鄭麗文", big)  # 第一次會載入拼音表
    t = time.perf_counter()
    for term in ("Kubernetes", "鄭麗文", "Jensen Huang"):
        ms.suggest(term, big)
    per = (time.perf_counter() - t) / 3
    print(f"     300 句比對一個詞 {per * 1000:.0f} ms")
    check("300 句比對一個詞 < 150 ms（打字時不卡）", per < 0.15, f"{per * 1000:.0f} ms")


def main() -> int:
    section_english()
    section_chinese()
    section_dialog()
    section_local()
    print("ALL_MISHEARD_SUGGEST_PASSED" if not FAILS else f"MISHEARD_SUGGEST_FAILED {len(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
