"""Writes tools/hymt7b_soak.ps1 from tools/hymt7b_soak.tpl.ps1 with 200 FLORES-200 devtest English sentences embedded (v3.59)."""
import json
from pathlib import Path

root = Path(__file__).resolve().parents[1]
src = root / "tests/_artifacts/flores200_dl/flores200_dataset/devtest/eng_Latn.devtest"
lines = [x.strip() for x in src.read_text(encoding="utf-8").splitlines() if x.strip()][:200]
sent_json = json.dumps(lines, ensure_ascii=True)
tpl = (root / "tools" / "hymt7b_soak.tpl.ps1").read_text(encoding="utf-8")
out = tpl.replace("__SENTENCES_JSON__", sent_json.replace("'", "''"))
(root / "tools" / "hymt7b_soak.ps1").write_text(out, encoding="utf-8-sig")
print(len(out))
