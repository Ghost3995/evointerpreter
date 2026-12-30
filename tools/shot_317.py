"""v3.17 會議助理視窗截圖（假筆記，不用 LLM）→ tests/_artifacts/shots_317/assistant_panel.png。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from app import assistant_panel as ap  # noqa: E402
from app import meeting_assistant as ma  # noqa: E402
from app import meeting_summary as ms  # noqa: E402

app = QApplication.instance() or QApplication([])
ep = ms.SummaryEndpoint("http://127.0.0.1:1234/v1", "", "llama-3-taiwan-8b-instruct", "LM Studio：llama-3-taiwan-8b-instruct", False)
a = ma.LiveAssistant(lambda: ep, lambda: "zh-TW", request=lambda e, p: "{}")
a.enable(True)
a.notes = ma.Notes(["遙控器以簡單直覺為主，避免太多細小按鈕", "考慮加入類似手機的選單與小螢幕", "生產成本上限 12.5 歐元，售價約 25 歐元"],
                   [ma.Todo("購買一個市面上的遙控器做比較", "產品經理", "下次會議前"), ma.Todo("把簡報放到共享資料夾", "王小明", ""),
                    ma.Todo("整理使用者需求")])
a.status = "18:05 更新（LM Studio：llama-3-taiwan-8b-instruct）"
a.pending = ["x", "y"]
panel = ap.AssistantPanel(a, lambda: True)
panel.show()
for _ in range(20):
    app.processEvents()
out = ROOT / "tests" / "_artifacts" / "shots_317"
out.mkdir(parents=True, exist_ok=True)
panel.grab().save(str(out / "assistant_panel.png"))
print(out / "assistant_panel.png")
