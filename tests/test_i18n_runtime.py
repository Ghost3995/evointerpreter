"""英文介面：執行中才組出來的文字也要是英文（v3.24.1，拍英文介面示範影片時發現 6 處中文）。

tools/collect_i18n.py 只看原始碼裡寫死的字串；狀態列、離線包表格、講者標籤這些是執行時用變數組出來、或視窗顯示之後
才更新的，舊的檢查看不到。這裡把「實際會顯示的字」真的做出來，再檢查有沒有中文：
  A. pipeline／介面送出的狀態提示（原始碼裡每一個用變數組的狀態句，代入各種實際值）
  B. 狀態列的引擎資訊（UI | ASR | 譯 | 聲紋，各種引擎名稱）
  C. 雙向對話的講者標籤（預設的「對方／我」；使用者自己取的名字不動）
  D. 逐字稿視窗的「逐字稿：最新一份」
  E. 另存回報包的預設檔名
  F. 離線包視窗：表格每一格、每個按鈕、狀態（未下載／下載中／已安裝／失敗）
"""
from __future__ import annotations

import ast
import itertools
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

FAILS: list = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAILS.append(name)


# 狀態句裡的變數代入什麼：名字對得上的用實際會出現的值，其餘用不含中文的代表值
def _samples() -> dict:
    from app.pipeline import AUDIO_MODE_LABELS

    return {
        "mode_label": list(AUDIO_MODE_LABELS.values()),
        "hint": ["可點擊「▶ 開始翻譯」", "背景準備中…"],
        "peer": ["對方", "Bob"],
        "me": ["我", "Amy"],
        "where": ["顯卡", "CPU"],
        "reason": ["有聲音但 12 秒沒有辨識結果"],
        "short": ["[chrome.exe] Weekly sync"],
        "route": ["離線 NMT (en→zt)", "AI 離線翻譯 (Hy-MT3)"],
    }


def _fstring_samples(node: ast.JoinedStr, samples: dict) -> list:
    parts = []
    for v in node.values:
        if isinstance(v, ast.Constant):
            parts.append([str(v.value)])
        else:
            expr = v.value
            name = expr.id if isinstance(expr, ast.Name) else ""
            parts.append(samples.get(name, ["3"]))
    return ["".join(c) for c in itertools.product(*parts)]


def section_status():
    print("A. 狀態提示：原始碼裡每一個用變數組出來的狀態句，代入實際值後英文介面沒有中文")
    from app import i18n

    samples = _samples()
    total = 0
    bad = []
    for path in sorted((ROOT / "app").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            target = None
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "emit" \
                    and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "status_changed" and node.args:
                target = node.args[0]
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Attribute) \
                    and node.targets[0].attr == "_status_text":
                target = node.value
            if not isinstance(target, ast.JoinedStr):
                continue
            for text in _fstring_samples(target, samples):
                total += 1
                en = i18n.t_en(text)
                if i18n.has_cjk(en):
                    bad.append(f"{path.name}:{node.lineno} {text[:50]} → {en[:50]}")
    check(f"用變數組的狀態句 {total} 種代入結果都翻成英文", total >= 20 and not bad, bad[:8])
    for label in samples["mode_label"]:
        en = i18n.t_en(f"已切換來源：{label}（背景準備中…）")
        check(f"切換來源後的提示（{label}）是英文", not i18n.has_cjk(en), en)


def section_backend():
    print("B. 狀態列的引擎資訊（UI | ASR | 譯 | 聲紋）")
    from app import i18n
    from app.offline_nmt import HYMT_LABEL

    asr = ["準備中", "雲端 STT API", "極省記憶體 CPU INT8 (small)", "CUDA float16 (GPU)", "CPU int8", "CPU int8（顯示卡不能用，暫用 base）",
           # v3.29 內顯辨識
           "內顯 Vulkan（AMD Radeon(TM) Graphics，base）", "內顯 Vulkan（Intel(R) Iris(R) Xe Graphics，small）",
           "CPU int8（內顯加速包還沒下載）", "CPU int8（內顯已停用）", "CPU int8（找不到可用的內顯）", "CPU int8（內顯這次不能用）",
           "CPU int8（內顯這次不能用，暫用 base）", "CPU int8（內顯加速包還沒下載，暫用 base）",
           "CPU int8（NVIDIA 顯示卡加速包還沒下載）", "CPU int8（NVIDIA 顯示卡加速包還沒下載，暫用 base）"]  # v4.0
    # v3.36.1 雲端辨識的狀況（次數有限、各種不能用的原因 × 有沒有本機接手）：照程式真的會組出來的字
    from app.vad_asr import CLOUD_KIND_TEXT

    asr += ["雲端 STT API＋本機辨識（雲端次數有限）", "雲端 STT API（次數有限）"]
    for why in list(CLOUD_KIND_TEXT.values()) + ["不能用"]:
        asr += [f"雲端 STT API（{why}，先用本機辨識）", f"雲端 STT API（{why}）"]
    mt = [HYMT_LABEL, "線上自動(Google)", "線上自動(MyMemory)", "線上 Google (GTX)", "線上 Google (Clients5)", "線上 MyMemory",
          "離線 NMT (en→zt)", "離線 NMT (ja→en→zt)", "離線包未下載", "LM Studio: qwen", "Ollama: llama3", "auto_best"]
    spk = ["關閉", "未載入", "頻譜聲紋備援", "CAM++ ONNX"]
    bad = []
    for a, m, s in itertools.product(asr, mt, spk):
        en = i18n.t_en(f"UI: D3D11 GPU | ASR: {a} | 譯: {m} | 聲紋: {s}")
        if i18n.has_cjk(en):
            bad.append(en)
    check(f"引擎資訊 {len(asr) * len(mt) * len(spk)} 種組合都是英文", not bad, bad[:4])
    en = i18n.t_en(f"UI: D3D11 GPU | ASR: CUDA float16 (GPU) | 譯: {HYMT_LABEL} | 聲紋: CAM++ ONNX")
    check("「譯: AI 離線翻譯」翻成英文", "AI offline" in en and "MT:" in en, en)
    # 引擎名稱清單要跟程式同步：程式裡出現新的中文引擎名稱而這裡沒列，就提醒補上
    src = (ROOT / "app" / "vad_asr.py").read_text(encoding="utf-8") + (ROOT / "app" / "speaker_id.py").read_text(encoding="utf-8")
    import re

    names = set(re.findall(r'_backend_(?:label|name) = f?"([^"{]*[一-鿿][^"{]*)', src))
    missing = [n for n in names if not any(x.startswith(n.strip()) for x in asr + spk)]
    check("程式裡的引擎名稱都在這份清單裡", not missing, missing)


def section_two_way():
    print("C. 雙向對話的講者標籤")
    from app import i18n, two_way

    i18n.set_language("en")
    try:
        check("預設的「對方」在英文介面顯示 Them", two_way.display_name("對方", "對方") == "Them", two_way.display_name("對方", "對方"))
        check("預設的「我」在英文介面顯示 Me", two_way.display_name("我", "我") == "Me")
        check("沒填名字也一樣", two_way.display_name("", "對方") == "Them" and two_way.display_name("  ", "我") == "Me")
        check("使用者自己取的名字不動（設定優先，U1）", two_way.display_name("王經理", "對方") == "王經理"
              and two_way.display_name("Amy", "我") == "Amy")
    finally:
        i18n.set_language("zh")
    check("中文介面維持「對方／我」", two_way.display_name("", "對方") == "對方" and two_way.display_name("我", "我") == "我")
    src = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    check("pipeline 的講者標籤與狀態提示都走 display_name", src.count("two_way.display_name(") >= 4 and 'or "對方"' not in src
          and 'or "我"' not in src)


def section_dialogs():
    print("D–F. 視窗裡顯示之後才更新的文字")
    from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel

    import app.config as cfg_mod
    from app import feedback, i18n, i18n_qt
    from app.ui_overlay import OfflinePacksDialog, TranscriptDrawer

    app = QApplication.instance() or QApplication([])
    i18n_qt.install_qt_translator(app)
    tmp = Path(tempfile.mkdtemp(prefix="tlt_i18n_rt_"))
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = tmp, tmp / "config.json"
    i18n.set_language("en")
    try:
        # D. 逐字稿視窗
        cfg = cfg_mod.AppConfig()
        drawer = TranscriptDrawer(cfg)
        fake = tmp / "transcript_20261206_120000.jsonl"
        fake.write_text("", encoding="utf-8")
        drawer._latest_transcript = lambda: fake
        drawer.show()
        app.processEvents()
        drawer._update_export_source_label()
        app.processEvents()
        text = drawer._lbl_export_src.text()
        check("「逐字稿：最新一份」是英文，檔名還在", not i18n.has_cjk(text) and fake.name in text, text)
        drawer._export_src = fake
        drawer._update_export_source_label()
        check("指定某一份逐字稿時也是英文", not i18n.has_cjk(drawer._lbl_export_src.text()), drawer._lbl_export_src.text())
        drawer._export_src = None
        drawer._latest_transcript = lambda: None
        drawer._update_export_source_label()
        check("還沒有逐字稿時也是英文", not i18n.has_cjk(drawer._lbl_export_src.text()), drawer._lbl_export_src.text())
        drawer.close()

        # E. 回報包檔名
        name = feedback.default_bundle_path().name
        check("另存回報包的預設檔名沒有中文", not i18n.has_cjk(name) and name.startswith("EvoInterpreter-") and name.endswith(".zip"), name)

        # F. 離線包視窗：真的目錄（包名、說明），四種狀態各放幾個
        from app.offline_nmt import OFFLINE_PACK_CATALOG

        class FakeMgr:
            def list_packs(self):
                out = []
                for i, spec in enumerate(OFFLINE_PACK_CATALOG):
                    state = i % 4
                    out.append({
                        "pack_id": spec.pack_id, "title": spec.title, "note": spec.note, "size_mb": spec.size_mb,
                        "installed": state == 2, "installed_mb": 512.3 if state == 2 else 0.0, "downloading": state == 1,
                        "progress": 0.42 if state == 1 else 0.0,
                        "status_text": ["未下載（約 %.1f MB）" % spec.size_mb, "準備下載 (%.1f MB)…" % spec.size_mb, "已安裝",
                                        "失敗：HTTPSConnectionPool timeout"][state],
                        "kind": getattr(spec, "kind", ""),
                    })
                return out

            def total_installed_mb(self):
                return 1024.6

            def __getattr__(self, _name):
                return lambda *a, **k: None

        dlg = OfflinePacksDialog(FakeMgr())
        dlg.show()
        app.processEvents()
        dlg.refresh_rows()  # 下載進度更新時會再呼叫：之後也要是英文
        app.processEvents()
        bad = []
        tbl = dlg.tbl
        for r in range(tbl.rowCount()):
            for c in range(tbl.columnCount()):
                it = tbl.item(r, c)
                if it is not None and i18n.has_cjk(it.text()):
                    bad.append(f"格({r},{c}) {it.text()[:30]}")
        for w in dlg.findChildren(QLabel) + dlg.findChildren(QAbstractButton):
            if i18n.has_cjk(w.text()):
                bad.append(f"{type(w).__name__} {w.text()[:30]}")
        check(f"離線包視窗 {tbl.rowCount()} 列（未下載／下載中／已安裝／失敗）更新後全部是英文", tbl.rowCount() >= 4 and not bad, bad[:8])
        i18n.set_language("zh")
        i18n_qt.retranslate_open_windows()
        dlg.refresh_rows()
        app.processEvents()
        check("切回中文介面：包名還是中文原文", i18n.has_cjk(tbl.item(0, 0).text()), tbl.item(0, 0).text())
        dlg.close()
    finally:
        i18n.set_language("zh")
    name = feedback.default_bundle_path().name
    check("中文介面的回報包檔名維持「回報」", "回報" in name, name)


def main() -> int:
    section_status()
    section_backend()
    section_two_way()
    section_dialogs()
    print("ALL_I18N_RUNTIME_PASSED" if not FAILS else f"I18N_RUNTIME_FAILED {len(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
