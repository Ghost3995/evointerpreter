"""測試用的假 OCR 子行程（test_name_cards.py）：照 screen_ocr 的協定回話，模擬正常、卡住、中途結束、沒有辨識語言。

用法：fake_ocr_worker.py ok|hang|die|noengine|slowstart
"""
import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "ok"
out = sys.stdout.buffer


def say(text: str) -> None:
    out.write(text.encode("utf-8") + b"\n")
    out.flush()


if mode == "noengine":
    say("NOENGINE")
    sys.exit(3)
if mode == "slowstart":
    time.sleep(60)
say("READY zh-Hant-TW")
for head in sys.stdin.buffer:
    head = head.decode("ascii", "replace").strip()
    if head == "Q":
        break
    sys.stdin.buffer.readline()  # 畫面資料
    rid = head.split(" ")[0]
    if mode == "hang":
        time.sleep(60)
    if mode == "die":
        sys.exit(1)
    say("L\t10,500,30,30,立\t42,500,30,30,委\t95,500,30,30,王\t127,500,30,30,世\t159,500,30,30,堅")
    say("END " + rid)
