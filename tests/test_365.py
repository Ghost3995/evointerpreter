"""v3.65 語者分辨第二輪（藍圖 3.65：「用真實場次核對講者切換次數與『語者 1』共名；有感改善：幾個人的會議不再編出一長串『語者 N』」）。

先量（`tools/spk_bench.py --fresh` + AMI 4 場，每場 4 人）：3.64 每場開出 38～184 個「語者 N」號碼（大多後來被併掉，
但號碼一路往上加）；最後剩的語者也多編出 10～24 位。3.65：
  A 會議的「語者 N」用目前還在的語者沒用到的最小號碼（被併掉的號碼空出來）；影片的編號（語者 1／旁白…）不變
  B 靈敏度「低／中」：開新語者要 ≥ 1.6 秒的句子、只講一兩句的小語者 4 句沒再出現就回收；「高」維持 3.64
  C 真素材（tests/_artifacts 有 AMI 切句快取才跑）：4 人的會議最高號碼 ≤ 12；多編出的語者、錯合併都不比 3.64 多
全部可在鎖螢幕跑。
"""

from __future__ import annotations

import pickle
import re
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from app import config as cfg_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="tlt_365_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

from app import speaker_id as sid_mod  # noqa: E402
from app.speaker_id import SpeakerRegistry  # noqa: E402

FAILS: list = []
PASSES = 0
RNG = np.random.default_rng(365)
DIM = 192


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print("  PASS  " + name)
    else:
        FAILS.append(name)
        print("  FAIL  " + name + f"  -> {str(detail)[:300]}")
    return bool(cond)


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return (v / np.linalg.norm(v)).astype(np.float32)


def voice():
    return unit(RNG.standard_normal(DIM))


def sample(base, noise=0.35):
    return unit(base + noise * unit(RNG.standard_normal(DIM)))


class NoEncoder:
    def embed(self, audio, strip_silence=True):
        return None


def secs(s):
    return np.zeros(int(16000 * s), dtype=np.float32)


def say(reg, emb, dur=2.0, sens="medium", kind="meeting"):
    return reg.identify_utterance(secs(dur), "system_loopback", source_kind=kind, sensitivity=sens, emb_hint=emb)


def labels(reg):
    return [p["auto_name"] for p in reg.list_profiles()]


def section_a():
    print("[A] 會議的語者號碼重用")
    if not hasattr(sid_mod, "REUSE_LABELS"):
        check("speaker_id 有 REUSE_LABELS", False, "3.64 沒有")
        return
    a, b, c, d = voice(), voice(), voice(), voice()
    reg = SpeakerRegistry(NoEncoder())
    for v in (a, b, c):
        for _ in range(3):
            say(reg, sample(v))
    check("三個人 → 語者 1 2 3", labels(reg) == ["語者 1", "語者 2", "語者 3"], labels(reg))
    ids = [p["speaker_id"] for p in reg.list_profiles()]
    reg.merge_speakers(ids[1], ids[0])
    reg.take_merge_events()
    check("語者 2 併進語者 1 → 剩 語者 1 3", labels(reg) == ["語者 1", "語者 3"], labels(reg))
    new_id = say(reg, sample(d))[0]
    check("下一位新的人拿到空出來的「語者 2」", labels(reg)[-1] == "語者 2", labels(reg))
    check("新的人的 id 不是被併掉的那個（逐字稿的合併紀錄不會指錯人）", new_id not in ids and reg.resolve_id(ids[1]) == ids[0],
          (new_id, ids))
    prof = {p["speaker_id"]: p for p in reg.list_profiles()}
    check("空出來的號碼用回那個號碼的顏色", prof[new_id]["color"] == sid_mod.SPEAKER_PALETTE[1], prof[new_id]["color"])
    # 使用者取的名字：號碼照算（名字蓋過號碼顯示）
    reg2 = SpeakerRegistry(NoEncoder())
    for v in (a, b):
        for _ in range(3):
            say(reg2, sample(v))
    p0 = reg2.list_profiles()[0]["speaker_id"]
    reg2.assign_custom_name(p0, "Alice")
    say(reg2, sample(c))
    check("取了名字的語者 1 號碼還是占著（新的人是語者 3）", labels(reg2)[-1] == "語者 3", labels(reg2))
    # 影片：照 3.20.1 的算法（語者 1、旁白、旁白 2…）不變
    reg3 = SpeakerRegistry(NoEncoder())
    for v in (a, b, c):
        for _ in range(3):
            say(reg3, sample(v), kind="media_host")
    check("影片的編號不變（語者 1、旁白、旁白 2）", labels(reg3) == ["語者 1", "旁白", "旁白 2"], labels(reg3))
    # 關掉 = 3.64
    sid_mod.REUSE_LABELS = False
    try:
        reg4 = SpeakerRegistry(NoEncoder())
        for v in (a, b, c):
            for _ in range(3):
                say(reg4, sample(v))
        i4 = [p["speaker_id"] for p in reg4.list_profiles()]
        reg4.merge_speakers(i4[1], i4[0])
        say(reg4, sample(d))
        check("REUSE_LABELS=False → 3.64 的「語者 4」", labels(reg4)[-1] == "語者 4", labels(reg4))
    finally:
        sid_mod.REUSE_LABELS = True


def section_b():
    print("[B] 低／中靈敏度：短句不開新語者、小語者早點回收；高維持 3.64")
    if not hasattr(sid_mod, "CALM_SENSITIVITIES"):
        check("speaker_id 有 CALM_SENSITIVITIES", False, "3.64 沒有")
        return
    a, b = voice(), voice()
    for sens, expect_new in (("low", False), ("medium", False), ("high", True)):
        reg = SpeakerRegistry(NoEncoder())
        for _ in range(4):
            say(reg, sample(a), sens=sens)
        sid = say(reg, sample(b), dur=1.4, sens=sens)[0]
        n = len(reg.list_profiles())
        check(f"{sens}：1.4 秒的陌生聲音 {'開新語者' if expect_new else '不開新語者'}", (n == 2) == expect_new, (n, sid))
        reg = SpeakerRegistry(NoEncoder())
        for _ in range(4):
            say(reg, sample(a), sens=sens)
        say(reg, sample(b), dur=1.7, sens=sens)
        check(f"{sens}：1.7 秒的陌生聲音開新語者", len(reg.list_profiles()) == 2, labels(reg))
    # 小語者回收：只講一句、之後 a 連講 N 句
    stray = unit(voice())
    for sens, after, gone in (("medium", 4, True), ("medium", 3, False), ("high", 4, False), ("high", 8, True)):
        reg = SpeakerRegistry(NoEncoder())
        base = voice()
        for _ in range(4):
            say(reg, sample(base), sens=sens)
        # 與 base 有點像（≥ SMALL_ABSORB_SIM），但不到同一人
        near = unit(0.40 * base + 0.92 * stray)
        say(reg, near, sens=sens)
        before = len(reg.list_profiles())
        for _ in range(after):
            say(reg, sample(base), sens=sens)
        after_n = len(reg.list_profiles())
        check(f"{sens}：只講一句的小語者，之後 {after} 句沒再出現 → {'回收' if gone else '還在'}",
              before == 2 and (after_n == 1) == gone, (before, after_n, labels(reg)))
    sid_mod.CALM_SENSITIVITIES = None
    try:
        reg = SpeakerRegistry(NoEncoder())
        for _ in range(4):
            say(reg, sample(a))
        say(reg, sample(b), dur=1.4)
        check("CALM_SENSITIVITIES=None → 3.64（中靈敏度 1.4 秒也開新語者）", len(reg.list_profiles()) == 2, labels(reg))
    finally:
        sid_mod.CALM_SENSITIVITIES = ("low", "medium")


def section_c():
    print("[C] 真素材：AMI 會議（每場 4 人）")
    data = ROOT / "tests" / "_artifacts" / "spk_bench"
    meetings = [m for m in ("ES2004a", "IS1009a") if (data / f"cache_{m}_medium_v3.64.0.pkl").is_file()]
    if not meetings or not hasattr(sid_mod, "REUSE_LABELS"):
        check("AMI 切句快取（tools/spk_bench.py --sens medium --quick --fresh）", bool(meetings) and hasattr(sid_mod, "REUSE_LABELS"),
              "沒有快取：先跑 bench" if not meetings else "3.64")
        return
    import spk_bench as B

    import __main__
    __main__.Utt = B.Utt  # 快取是 spk_bench 以 __main__ 跑時存的
    seen: list = []
    orig = sid_mod.SpeakerProfile

    def wrap(*a, **k):
        seen.append(k.get("auto_name", ""))
        return orig(*a, **k)

    def run(m, names, new):
        sid_mod.REUSE_LABELS = new
        sid_mod.CALM_SENSITIVITIES = ("low", "medium") if new else None
        seen.clear()
        sid_mod.SpeakerProfile = wrap
        try:
            utts = pickle.loads((data / f"cache_{m}_medium_v3.64.0.pkl").read_bytes())
            r = B.replay(utts, "medium", sid_mod.VOICE_MERGE_SIM, None, names)
        finally:
            sid_mod.SpeakerProfile = orig
            sid_mod.REUSE_LABELS, sid_mod.CALM_SENSITIVITIES = True, ("low", "medium")
        top = max(int(x.group(1)) for a in seen if (x := re.fullmatch(r"語者 (\d+)", a)))
        return r, top

    for m in meetings:
        for names in ("none", "captions"):
            old, old_top = run(m, names, False)
            new, new_top = run(m, names, True)
            tag = f"{m} {'有字幕名字' if names == 'captions' else '沒名字'}"
            print(f"    {tag}: 最高號碼 {old_top} → {new_top}；最後語者 {old['clusters_all']} → {new['clusters_all']}（真的 {new['ref']} 位）；"
                  f"錯合併 {old['bad_merge']} → {new['bad_merge']}（語音 {old['bad_s_pct']}% → {new['bad_s_pct']}%）；"
                  f"歸對 {old['acc']:.3f} → {new['acc']:.3f}")
            check(f"{tag}：最高的「語者 N」≤ 12（3.64：{old_top}）", new_top <= 12 < old_top, (old_top, new_top))
            check(f"{tag}：多編出的語者沒變多", new["clusters_all"] <= old["clusters_all"], (old["clusters_all"], new["clusters_all"]))
            check(f"{tag}：錯合併沒變多（次數、語音比例）",
                  new["bad_merge"] <= old["bad_merge"] and new["bad_s_pct"] <= old["bad_s_pct"] + 0.5,
                  (old["bad_merge"], new["bad_merge"], old["bad_s_pct"], new["bad_s_pct"]))


def main() -> int:
    section_a()
    section_b()
    section_c()
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_V365_FAILED")
        return 1
    print("ALL_V365_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
