"""v3.20.1 從本機影片《星际巡舰(2012) 2160p DTS》改看 FB 影片，字幕卡還標著上一部的片名，
而且跟「旁白 8」交錯出現。

執行：.\\.venv\\Scripts\\python.exe tests\\test_media_switch.py
- 原因：影片的主講者綁著上一部的片名；新影片（瀏覽器的 FB 標題抓不到講者）的聲音被比對到上一部的講者（影片的比對門檻
  本來就放寬），名字就沿用；新冒出來的人編號一路往上（旁白 8）。片名直接拿檔名，帶著 2160p、DTS、簡體。
- 現在：出聲的影片換了（程式＋視窗標題；整句期間都是同一個視窗）→ 之前的講者退出比對，新影片的講者從頭來
  （語者 1、旁白、旁白 2…；已顯示的卡片與逐字稿名字不變）；片名去掉發行標籤與年份，目標繁中時轉繁體。
  會議、一般程式之間換標題不算；別的程式響一聲（句子期間換過視窗）不算。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import uia_speakers as us  # noqa: E402
from app.speaker_id import SpeakerRegistry  # noqa: E402

ok = True
RNG = np.random.default_rng(11)
AUDIO = np.zeros(16000 * 3, dtype=np.float32)


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    ok &= bool(cond)


def unit(v):
    return v / np.linalg.norm(v)


def section_names():
    print("[片名]")
    c = getattr(us, "clean_release_name", None)
    check("有 clean_release_name", c is not None)
    if c is None:
        return
    check("星际巡舰(2012) 2160p DTS → 星际巡舰", c("星际巡舰(2012) 2160p DTS") == "星际巡舰", c("星际巡舰(2012) 2160p DTS"))
    check("Battleship.2012.2160p.UHD.BluRay.x265-RARBG → Battleship", c("Battleship.2012.2160p.UHD.BluRay.x265-RARBG") == "Battleship",
          c("Battleship.2012.2160p.UHD.BluRay.x265-RARBG"))
    check("片名就是年份（2046）不動", c("2046") == "2046")
    check("沒有標籤的一般標題不動", c("Web Summit keynote") == "Web Summit keynote")
    # v3.26（#49）：片名不可以當講者名（3.20.1 只是把片名清乾淨，使用者要的是根本不要用片名）
    got = us.extract_media_host_from_title("星际巡舰(2012) 2160p DTS.mkv - PotPlayer", "PotPlayer")
    check("播放器標題裡的片名不當講者", got == "", got)
    check("長檔名也一樣",
          us.extract_media_host_from_title("Battleship.2012.2160p.UHD.BluRay.x265-RARBG.mkv - VLC", "VLC") == "")


def snap(title, kind="media_host", proc="potplayermini64.exe", ts=10.0):
    return us.UiaSpeakerSnapshot(timestamp=ts, window_title=title, source_kind=kind, process_name=proc)


def section_context():
    print("[正在出聲的影片]")
    key = getattr(us, "media_context_key", None)
    fn = getattr(us.ChatAppSpeakerMonitor, "media_context", None)
    check("有 media_context_key／media_context", key is not None and fn is not None)
    if key is None or fn is None:
        return
    check("通知數字「(3) 」不算換標題", key(snap("(3) Facebook", proc="chrome.exe")) == key(snap("Facebook", proc="chrome.exe")))
    check("不同程式同標題不同", key(snap("Video", proc="vlc.exe")) != key(snap("Video", proc="chrome.exe")))

    def mon(history):
        return SimpleNamespace(_lock=threading.Lock(), _enabled=True, _history=history, _latest=history[-1] if history else snap("", ts=0.0))

    a = snap("星际巡舰(2012) 2160p DTS.mkv - PotPlayer", ts=10.0)
    b = snap("Facebook", kind="general_app", proc="chrome.exe", ts=10.5)
    check("整句都是同一個視窗 → 回報它", fn(mon([a]), 9.5, 11.0) == ("media_host", key(a)))
    check("句子期間換過視窗（別的程式響一聲）→ 不回報", fn(mon([a, b]), 9.5, 11.0) == ("", ""))
    check("沒有掃描結果 → 不回報", fn(mon([]), 9.5, 11.0) == ("", ""))


class FakeEncoder:
    def embed(self, audio, strip_silence=True):
        return None


def section_registry():
    print("[講者從頭來]")
    reg = SpeakerRegistry(FakeEncoder())
    check("有 retire_remote", hasattr(reg, "retire_remote"))
    if not hasattr(reg, "retire_remote"):
        return
    v1 = unit(RNG.standard_normal(192))
    v2 = unit(RNG.standard_normal(192))
    sid, name, _, _ = reg.identify_utterance(AUDIO, "system_loopback", uia_name="超級戰艦", uia_source="media_host",
                                             source_kind="media_host", emb_hint=v1)
    check("上一部影片：主講者標片名", name == "超級戰艦", name)
    for _ in range(6):
        reg.identify_utterance(AUDIO, "system_loopback", source_kind="media_host", emb_hint=unit(RNG.standard_normal(192)))
    check("上一部影片冒出很多旁白", len(reg.list_profiles()) >= 5, len(reg.list_profiles()))
    reg.retire_remote()
    near = unit(v1 + 0.15 * v2)  # 新影片的人，聲音跟上一部主講者有點像
    sid2, name2, _, _ = reg.identify_utterance(AUDIO, "system_loopback", source_kind="general_app", emb_hint=near)
    check("換影片後：新的人不會被標成上一部的片名", name2 != "超級戰艦" and sid2 != sid, (sid2, name2))
    check("新影片第一位叫「語者 1」", name2 == "語者 1", name2)
    _, name3, _, _ = reg.identify_utterance(AUDIO, "system_loopback", source_kind="general_app", emb_hint=v2)
    check("新影片第二位叫「旁白」（不是旁白 8）", name3 == "旁白", name3)
    check("講者清單只剩新影片的人", [p["display_name"] for p in reg.list_profiles()] == ["語者 1", "旁白"],
          [p["display_name"] for p in reg.list_profiles()])
    check("舊講者的 id 還認得（已顯示的卡片、逐字稿）", reg.resolve_id(sid) == sid)
    reg2 = SpeakerRegistry(FakeEncoder())
    for i in range(3):
        _, n, _, _ = reg2.identify_utterance(AUDIO, "system_loopback", source_kind="meeting", emb_hint=unit(RNG.standard_normal(192)))
    check("會議的「語者 N」編號照舊", n == "語者 3", n)


class FakeReg:
    def __init__(self):
        self.retired = 0

    def retire_remote(self):
        self.retired += 1
        return 3

    def switch_media(self, _old_key, _new_key):  # v3.27：字幕流程改呼叫這個（退場幾位、回來幾位）
        self.retired += 1
        return 3, 0


def section_pipeline():
    print("[字幕流程：什麼時候算換影片]")
    from app.pipeline import TranslationPipeline

    fn = getattr(TranslationPipeline, "_check_media_change", None)
    check("有 _check_media_change", fn is not None)
    if fn is None:
        return
    seq = []
    fake = SimpleNamespace(_uia_monitor=SimpleNamespace(media_context=lambda a, b: seq[-1]), _speaker_registry=FakeReg(), _media_ctx=None)
    ev = SimpleNamespace(t_start=0.0, t_end=1.0)

    def feed(ctx):
        seq.append(ctx)
        fn(fake, ev)
        return fake._speaker_registry.retired

    check("第一句只記下來", feed(("media_host", "pot|星际巡舰.mkv")) == 0)
    check("同一部影片不動", feed(("media_host", "pot|星际巡舰.mkv")) == 0)
    check("句子期間換過視窗（不確定）不動", feed(("", "")) == 0)
    check("本機播放器 → 瀏覽器 FB：講者從頭來", feed(("general_app", "chrome.exe|Facebook")) == 1)
    check("一般程式之間換標題不算", feed(("general_app", "chrome.exe|Gmail")) == 1)
    check("換到 YouTube 影片：從頭來", feed(("media_host", "chrome.exe|Talk - YouTube")) == 2)
    check("會議不算", feed(("meeting", "ms-teams.exe|Meeting")) == 2)
    src = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    body = src[src.index("    def _resolve_speaker("):]
    body = body[:body.index("\n    def ")]
    check("只在定稿句檢查（即時預覽不動講者資料）", "if commit and" in body and "self._check_media_change(ev)" in body)
    check("片名／頻道名照目標轉繁體", "chinese_original_tw(uia_name" in body)


def main():
    section_names()
    section_context()
    section_registry()
    section_pipeline()
    print("ALL_MEDIA_SWITCH_PASSED" if ok else "SOME_MEDIA_SWITCH_FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
