"""v3.46 影片檔雙語字幕（藍圖 3.46：「拖入影片檔，背景整部翻完存成同名 .srt（PotPlayer 自動載入）；讀聲音用已打包的 PyAV」）。

流程：PyAV 讀出聲音 → 16 kHz 單聲道 → 跟即時字幕同一個切句器（Silero VAD）→ 每句用 App 已經載入的辨識、翻譯
（同一套幻覺過濾、成語校正、使用者教過的改法、繁體轉換）→ 依影片時間寫成雙語 .srt。

規則（保守）：
- 只在沒有即時監聽時做：按「開始翻譯」就先暫停，停止監聽後從暫停的那句接著做（兩邊共用同一個辨識模型）。
- 只用本機辨識：整部影片的聲音不會送到雲端（設定是雲端語音辨識就說明，不自己改設定，U1）。
- 不覆蓋任何已經存在的檔案：同名 .srt 已經有了就寫成「片名.目標語言.srt」（PotPlayer 一樣會自動載入），再有就加 (2)…。
- 紀錄只有次數與秒數，沒有檔名、沒有句子（U15）。
- v3.59（藍圖 3.59「長片與長會」）：關掉程式（或當掉）下次接著做——每 CHECKPOINT_EVERY 句、關程式時存一份進度
  （USER_DATA_DIR/video_resume，檔案大小與修改時間不同就不用）；下次開啟時提示，使用者按了才接著做。
  使用者自己按取消、做完、失敗 → 進度刪掉。做的時候顯示大約還要多久。
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Protocol

import numpy as np

from app import subtitle_export
from app.diagnostics import get_logger
from app.subtitle_export import SubtitleEntry

_log = get_logger("tlt.video")

SAMPLE_RATE = 16000
FRAME_SAMPLES = 512
VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".m4v", ".ts", ".m2ts", ".mts", ".flv", ".mpg", ".mpeg",
              ".3gp", ".vob", ".rmvb", ".rm"}
AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma"}
MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS
MAX_LINE_S = 7.0  # 一句字幕最長顯示秒數（字幕慣例；切句器本身最長一段是 max_utterance_s）
TRANSCRIPT_PREFIX = "teams_transcript_"  # v3.56：跟即時監聽的逐字稿同一套檔名，逐字稿中心才列得出來
STATES = ("queued", "waiting", "running", "paused", "done", "failed", "cancelled")
CHECKPOINT_EVERY = 20  # v3.59：每幾句存一次進度（當掉也只差這幾句）
CHECKPOINT_VERSION = 1
ETA_MIN_PROGRESS = 0.02  # 至少做了這麼多（以這次開始算）才估剩餘時間
ETA_MIN_ACTIVE_S = 10.0


class Cancelled(Exception):
    pass


def is_media(path) -> bool:
    try:
        p = Path(path)
        return p.suffix.lower() in MEDIA_EXTS and p.is_file()
    except (OSError, ValueError):
        return False


def output_path(media: Path, target_lang: str) -> Path:
    """同名 .srt；已經有了（可能是使用者自己的字幕）就不碰它，改寫「片名.目標語言.srt」，再有就加 (2)、(3)…。"""
    media = Path(media)
    first = media.with_suffix(".srt")
    if not first.exists():
        return first
    tag = (target_lang or "tlt").strip() or "tlt"
    cand = media.with_name(f"{media.stem}.{tag}.srt")
    n = 2
    while cand.exists():
        cand = media.with_name(f"{media.stem}.{tag} ({n}).srt")
        n += 1
    return cand


def media_duration(path: Path) -> float:
    import av

    with av.open(str(path)) as c:
        if c.duration:
            return float(c.duration) / 1_000_000.0
        for s in c.streams.audio:
            if s.duration and s.time_base:
                return float(s.duration * s.time_base)
    return 0.0


def iter_audio_16k(path: Path, cancel: Optional[threading.Event] = None, block_s: float = 4.0,
                   start_s: float = 0.0) -> Iterator[np.ndarray]:
    """依序吐出 16 kHz 單聲道 float32 音訊（每塊約 block_s 秒）。沒有聲音軌 → ValueError。
    start_s（v3.59 接著做）：從影片的這個時間開始（跳到之前的關鍵點再把多的樣本丟掉，第一個樣本＝start_s）。"""
    import av

    with av.open(str(path)) as c:
        if not c.streams.audio:
            raise ValueError("no audio")
        stream = c.streams.audio[0]
        stream.thread_type = "AUTO"
        res = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
        buf: List[np.ndarray] = []
        have = 0
        want = int(block_s * SAMPLE_RATE)
        skip = None if start_s > 0 else 0  # 還要丟掉幾個樣本（None＝看到第一個有時間的 frame 再算）
        if start_s > 0:  # 在聲音軌上跳（不指定會照影像軌的關鍵畫面跳，差很多）；早 1 秒跳，多的樣本下面丟掉
            if stream.time_base:
                c.seek(int(max(0.0, start_s - 1.0) / stream.time_base), stream=stream, backward=True, any_frame=False)

        def take(frames, t_frame):
            nonlocal have, skip
            for f in frames or []:
                a = f.to_ndarray().reshape(-1).astype(np.float32, copy=False)
                if skip is None:
                    t0 = t_frame if t_frame is not None else 0.0
                    skip = max(0, int(round((start_s - t0) * SAMPLE_RATE)))
                if skip:
                    cut = min(skip, a.size)
                    a, skip = a[cut:], skip - cut
                if a.size:
                    buf.append(a)
                    have += a.size

        for frame in c.decode(stream):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            t_frame = float(frame.pts * frame.time_base) if frame.pts is not None and frame.time_base else None
            take(res.resample(frame), t_frame)
            if have >= want:
                yield np.concatenate(buf)
                buf.clear()
                have = 0
        take(res.resample(None), None)
        if buf:
            yield np.concatenate(buf)


class Engine(Protocol):
    """App 這邊提供的辨識與翻譯（pipeline.file_engine()）。"""

    def problem(self) -> str: ...  # 空字串 = 可以做；否則是給人看的原因

    def make_segmenter(self): ...

    def transcribe(self, ev) -> tuple: ...  # (text, lang)；沒有話 → ("", lang)

    def translate(self, text: str, lang: str) -> str: ...

    def target_language(self) -> str: ...


@dataclass
class VideoJob:
    path: Path
    state: str = "queued"
    progress: float = 0.0  # 0–1，依影片時間
    duration_s: float = 0.0
    lines: int = 0
    out_path: Optional[Path] = None
    transcript_path: Optional[Path] = None  # v3.56：存進逐字稿中心的那一場（.jsonl）
    speakers: int = 0
    error: str = ""
    started: float = 0.0
    took_s: float = 0.0
    cancel: threading.Event = field(default_factory=threading.Event)
    resume: Optional[dict] = None  # v3.59：上次存的進度（接著做）
    keep_checkpoint: bool = False  # v3.59：關程式造成的取消 → 進度留著；使用者自己取消 → 刪掉
    start_progress: float = 0.0  # 這次從哪裡開始（估剩餘時間用）
    paused_s: float = 0.0  # 這次暫停（即時監聽）的總秒數
    paused_at: float = 0.0
    entries: Optional[List[SubtitleEntry]] = None  # v3.66：存好的字幕（校對用，只在記憶體）
    srt_sig: Optional[dict] = None  # v3.66：存檔當下 .srt 的大小與時間（校對完只換掉沒被別人改過的檔）
    layout: str = "tr_top"

    @property
    def name(self) -> str:
        return self.path.name

    def eta_s(self, now: Optional[float] = None) -> Optional[float]:
        """v3.59：大約還要幾秒（照這次開始後的速度；暫停的時間不算）。太早估不準 → None。"""
        if self.state != "running" or not self.started:
            return None
        now = time.monotonic() if now is None else now
        active = now - self.started - self.paused_s
        done = self.progress - self.start_progress
        if active < ETA_MIN_ACTIVE_S or done < ETA_MIN_PROGRESS:
            return None
        return max(0.0, active / done * (1.0 - self.progress))


# ---- v3.59 接著做的進度檔 ----
def file_sig(path: Path) -> dict:
    st = Path(path).stat()
    return {"size": int(st.st_size), "mtime": round(float(st.st_mtime), 3)}


def checkpoint_path(folder: Path, media: Path) -> Path:
    key = hashlib.sha1(str(Path(media).resolve()).lower().encode("utf-8")).hexdigest()[:20]
    return Path(folder) / f"{key}.json"


def save_checkpoint(folder: Path, job: "VideoJob", lines: List[SubtitleEntry], keys: List[str], pos_s: float,
                    target: str, gen: int) -> None:
    """做到哪裡（影片時間）、已經做好的句子、講者鍵、目標語言。寫到 .part 再換名（寫到一半當掉也不會壞）。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    data = {"v": CHECKPOINT_VERSION, "path": str(Path(job.path).resolve()), "sig": file_sig(job.path),
            "duration_s": round(float(job.duration_s), 3), "pos_s": round(float(pos_s), 3), "target": target, "gen": gen,
            "lines": [[round(e.start, 3), round(e.end, 3), e.original, e.translation, e.language] for e in lines],
            "keys": list(keys)}
    out = checkpoint_path(folder, job.path)
    tmp = out.with_name(out.name + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, out)


def drop_checkpoint(folder: Optional[Path], media: Path) -> None:
    if folder is None:
        return
    try:
        checkpoint_path(folder, media).unlink(missing_ok=True)
    except OSError:
        pass


def read_checkpoint(p: Path) -> Optional[dict]:
    """讀一份進度；格式不對、影片不見了或改過（大小、修改時間不同）→ None。"""
    try:
        d = json.loads(Path(p).read_text(encoding="utf-8"))
        if d.get("v") != CHECKPOINT_VERSION or not isinstance(d.get("lines"), list) or not isinstance(d.get("keys"), list):
            return None
        media = Path(str(d["path"]))
        if not is_media(media) or file_sig(media) != d.get("sig"):
            return None
        if len(d["keys"]) != len(d["lines"]) or not (0.0 <= float(d["pos_s"]) <= float(d.get("duration_s") or 0) + 1.0):
            return None
        return d
    except (OSError, ValueError, KeyError, TypeError):
        return None


def pending_checkpoints(folder: Optional[Path]) -> List[dict]:
    """還能接著做的進度（舊的、壞的、影片不見或改過的順手刪掉——那是本程式自己的檔案）。依最後修改時間，新的在前。"""
    if folder is None or not Path(folder).is_dir():
        return []
    out = []
    for p in sorted(Path(folder).glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        d = read_checkpoint(p)
        if d is None:
            try:
                p.unlink()
            except OSError:
                pass
            continue
        out.append(d)
    return out


def build_entries(lines: List[SubtitleEntry]) -> List[SubtitleEntry]:
    """依影片時間（不從 0 重算）：每句至少 MIN_DURATION_S、最多 MAX_LINE_S，不跟下一句重疊。"""
    out = sorted((e for e in lines if (e.original or e.translation).strip()), key=lambda e: e.start)
    for i, e in enumerate(out):
        nxt = out[i + 1].start if i + 1 < len(out) else None
        end = min(max(e.end, e.start + subtitle_export.MIN_DURATION_S), e.start + MAX_LINE_S)
        if nxt is not None and end > nxt - subtitle_export.GAP_S:
            end = max(e.start + 0.1, nxt - subtitle_export.GAP_S)
        e.start, e.end = round(e.start, 3), round(end, 3)
    return out


# v3.66 存檔格式：雙語譯文在上（3.46 起的樣子）／雙語原文在上／只有譯文（沒有譯文的句子＝同語言，放原文）
LAYOUTS = ("tr_top", "orig_top", "translation")
LAYOUT_LABELS = {"tr_top": "雙語（譯文在上）", "orig_top": "雙語（原文在上）", "translation": "只有譯文"}


def norm_layout(layout: str) -> str:
    return layout if layout in LAYOUTS else "tr_top"


def srt_text(entries: List[SubtitleEntry], layout: str = "tr_top") -> str:
    layout = norm_layout(layout)
    if layout == "translation":
        return subtitle_export.to_srt(entries, mode="translation", include_speaker=False)
    if layout == "tr_top":
        return subtitle_export.to_srt(entries, mode="bilingual", include_speaker=False)
    flipped = [SubtitleEntry(e.start, e.end, e.translation, e.original, e.speaker, e.language) for e in entries]
    return subtitle_export.to_srt(flipped, mode="bilingual", include_speaker=False)  # 雙語是「第二欄在上」：對調＝原文在上


def write_srt(entries: List[SubtitleEntry], out: Path, layout: str = "tr_top", replace_sig: Optional[dict] = None) -> None:
    """寫到 .part 再換名。out 已經存在：只有在 replace_sig 跟現在的檔一樣（＝還是我們上次寫的那個，沒被別人改過）時才換掉，
    否則 FileExistsError（做的這段時間使用者自己放了一個同名檔、或在別的程式改過）。"""
    text = srt_text(entries, layout)
    tmp = out.with_name(out.name + ".part")
    tmp.write_text(text, encoding="utf-8-sig", newline="\r\n")  # 有 BOM：舊播放器也認得 UTF-8
    if out.exists() and (replace_sig is None or file_sig(out) != replace_sig):
        tmp.unlink(missing_ok=True)
        raise FileExistsError(str(out))
    os.replace(tmp, out)


def save_reviewed(job: "VideoJob", entries: List[SubtitleEntry], layout: str) -> Path:
    """v3.66 校對完存檔：換掉這部影片上次存的 .srt（檔案沒被別的程式動過才換；動過就另存「名稱 (2).srt」，不蓋掉別人的），
    逐字稿中心那一場的原文／譯文也一起改（其他紀錄照留）。回傳存到哪裡。"""
    layout = norm_layout(layout)
    out = job.out_path
    if out is None:
        raise FileNotFoundError("這部影片還沒存過字幕")
    try:
        write_srt(entries, out, layout, replace_sig=job.srt_sig)
    except FileExistsError:
        out = unique_path(out)
        write_srt(entries, out, layout)
    job.out_path, job.srt_sig, job.layout = out, file_sig(out), layout
    job.entries = [SubtitleEntry(e.start, e.end, e.original, e.translation, e.speaker, e.language) for e in entries]
    if job.transcript_path is not None and Path(job.transcript_path).is_file():
        try:
            update_transcript(Path(job.transcript_path), entries)
        except (OSError, ValueError) as exc:  # 字幕已經存好；逐字稿改不了只記一行
            _log.warning("Reviewed transcript not updated (%s)", exc.__class__.__name__)
    _log.info("Video subtitles reviewed: %d lines saved", len(entries))
    return out


def unique_path(p: Path) -> Path:
    n = 2
    while True:
        c = p.with_name(f"{p.stem} ({n}){p.suffix}")
        if not c.exists():
            return c
        n += 1


def update_transcript(path: Path, entries: List[SubtitleEntry]) -> None:
    """逐字稿那一場第 i 句（utt = i+1）換成校對後的原文／譯文；事件列與其他欄位不動。"""
    rows = path.read_text(encoding="utf-8").splitlines()
    out = []
    for line in rows:
        try:
            d = json.loads(line) if line.strip() else None
        except ValueError:
            d = None
        if isinstance(d, dict) and "event" not in d and isinstance(d.get("utt"), int) and 1 <= d["utt"] <= len(entries):
            e = entries[d["utt"] - 1]
            d["original"], d["translation"] = e.original, e.translation
            line = json.dumps(d, ensure_ascii=False)
        out.append(line)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def same_fix_rows(texts: List[str], src: str, skip: int = -1) -> List[int]:
    """v3.66「其他句也一起改」：哪幾句也有 src（英文照整個字比，大小寫不分；中文照字串）。"""
    if not src.strip():
        return []
    if re.search(r"[A-Za-z0-9]", src) and not re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", src):
        pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(src) + r"(?![A-Za-z0-9])", re.IGNORECASE)
        hit = pat.search
    else:
        def hit(t, _s=src):
            return _s in t
    return [i for i, t in enumerate(texts) if i != skip and t and hit(t)]


def replace_in(text: str, src: str, dst: str) -> str:
    if re.search(r"[A-Za-z0-9]", src) and not re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", src):
        pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(src) + r"(?![A-Za-z0-9])", re.IGNORECASE)
        return pat.sub(lambda m: dst, text)
    return text.replace(src, dst)


def transcript_stamp(media: Path, duration_s: float, folder: Path) -> str:
    """v3.56：逐字稿中心用時間排場次。錄影檔的最後修改時間通常是錄完的時候 → 往前推片長＝大約開始的時間。
    跟資料夾裡已有的場次同一秒就往後挪一秒（不覆蓋任何一場）。"""
    try:
        t = Path(media).stat().st_mtime - max(0.0, duration_s)
    except OSError:
        t = time.time()
    t = max(t, 86400.0)
    names = {p.name for p in Path(folder).iterdir()} if Path(folder).is_dir() else set()
    while True:
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(t))
        if not any(n.startswith(TRANSCRIPT_PREFIX + stamp) for n in names):
            return stamp
        t += 1.0


def write_transcript(entries: List[SubtitleEntry], speaker_ids: List[str], media: Path, duration_s: float, folder: Path) -> Path:
    """v3.56：整部影片存成逐字稿中心的一場（跟即時監聽同樣的 jsonl：時間＝開始時間＋影片時間、講者、語言、原文、譯文）。
    第一行是 {"event":"media"}（檔名與片長，逐字稿中心顯示 🎬 用；匯出字幕時略過）。寫到 .part 再換名，做到一半不會留半場。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = transcript_stamp(media, duration_s, folder)
    base = time.mktime(time.strptime(stamp, "%Y%m%d_%H%M%S"))
    out = folder / f"{TRANSCRIPT_PREFIX}{stamp}.jsonl"
    rows = [json.dumps({"event": "media", "name": Path(media).name, "duration_s": round(float(duration_s), 1)}, ensure_ascii=False)]
    for i, e in enumerate(entries):
        rows.append(json.dumps({
            "utt": i + 1, "t_start": round(base + e.start, 3), "t_end": round(base + e.end, 3),
            "clock": time.strftime("%H:%M:%S", time.localtime(base + e.start)),
            "speaker": e.speaker, "speaker_id": speaker_ids[i] if i < len(speaker_ids) else "",
            "language": e.language, "original": e.original, "translation": e.translation,
        }, ensure_ascii=False))
    tmp = out.with_name(out.name + ".part")
    tmp.write_text("\n".join(rows) + "\n", encoding="utf-8")
    os.replace(tmp, out)
    return out


def run_job(job: VideoJob, engine: Engine, gate: Optional[Callable[[VideoJob], None]] = None,
            on_progress: Optional[Callable[[VideoJob], None]] = None) -> None:
    """整部做完（在背景執行緒呼叫）。gate(job)：每句之前呼叫，可以在裡面等（暫停）；job.cancel 設了就停。"""
    job.started = time.monotonic()
    job.state = "running"
    ckpt_dir = None
    try:
        why = engine.problem()
        if why:
            raise RuntimeError(why)
        try:
            job.duration_s = media_duration(job.path)
        except Exception as exc:  # 讀不了就是不支援的檔案
            raise RuntimeError("讀不到這個檔案的聲音") from exc
        seg = engine.make_segmenter()
        speaker = getattr(engine, "speaker", None)  # v3.56：分講者（引擎沒有就不分）
        lines: List[SubtitleEntry] = []
        sids: List[str] = []
        pos = 0  # 已經送進切句器的樣本數＝影片時間
        rest = np.zeros(0, np.float32)
        # v3.59 接著做：進度資料夾（引擎沒提供就不存）、上次的進度
        dir_fn = getattr(engine, "resume_dir", None)
        ckpt_dir = dir_fn() if dir_fn is not None else None
        target = engine.target_language()
        resolve0 = getattr(engine, "resolve_speaker", None) or (lambda s: s)
        old = job.resume
        if old is not None and (old.get("target") != target or ckpt_dir is None):
            old = None  # 目標語言換了：整部重做（不混兩種語言）
        gen = int(old.get("gen", 0)) + 1 if old is not None else 0
        restored: List[str] = []  # 上次做好的句子的講者鍵（已經是最後的 id）
        start_s = 0.0
        if old is not None:
            for st, en, orig, trans, lang in old["lines"]:
                lines.append(SubtitleEntry(float(st), float(en), str(orig), str(trans), "", str(lang)))
            restored = [str(k) for k in old["keys"]]
            start_s = float(old["pos_s"])
            pos = int(start_s * SAMPLE_RATE) // FRAME_SAMPLES * FRAME_SAMPLES
            job.lines = len(lines)
            if job.duration_s > 0:
                job.progress = job.start_progress = min(0.99, pos / SAMPLE_RATE / job.duration_s)
            _log.info("Video subtitles resumed at %.0f s of %.0f s (%d lines)", start_s, job.duration_s, len(lines))
        sids = [""] * len(lines)
        last_end = [start_s]

        def key_of(i: int) -> str:
            """講者鍵：上次的照舊；這次的加上第幾次接著做（不跟上次的編號撞在一起）。"""
            if i < len(restored):
                return restored[i]
            return f"g{gen}:{resolve0(sids[i])}" if sids[i] else ""

        def checkpoint() -> None:
            if ckpt_dir is None:
                return
            try:
                save_checkpoint(ckpt_dir, job, lines, [key_of(i) for i in range(len(lines))], last_end[0], target, gen)
            except OSError as exc:
                _log.warning("Video checkpoint not saved (%s)", exc.__class__.__name__)

        def handle(events):
            for ev in events:
                if not ev.is_final or getattr(ev, "speculative", False):
                    continue
                if gate is not None:
                    gate(job)
                if job.cancel.is_set():
                    raise Cancelled()
                job.state = "running"
                text, lang = engine.transcribe(ev)
                if not text:
                    continue
                tr = engine.translate(text, lang)
                if tr.strip() == text.strip():
                    tr = ""  # 同一種語言（例如中文影片、目標繁中）：只寫一行
                sid = ""
                if speaker is not None:
                    try:
                        sid = str(speaker(ev) or "")
                    except Exception:  # noqa: BLE001 分不出講者不影響字幕
                        sid = ""
                lines.append(SubtitleEntry(float(ev.t_start), float(ev.t_end), text, tr, "", lang or ""))
                sids.append(sid)
                job.lines = len(lines)
                last_end[0] = float(ev.t_end)
                if (len(lines) - len(restored)) % CHECKPOINT_EVERY == 0:
                    checkpoint()

        for block in iter_audio_16k(job.path, job.cancel, start_s=pos / SAMPLE_RATE):
            a = np.concatenate([rest, block]) if rest.size else block
            n = (a.size // FRAME_SAMPLES) * FRAME_SAMPLES
            for i in range(0, n, FRAME_SAMPLES):
                pos += FRAME_SAMPLES
                handle(seg.push_frame(a[i:i + FRAME_SAMPLES], pos / SAMPLE_RATE))
            rest = a[n:]
            if job.duration_s > 0:
                job.progress = min(0.99, pos / SAMPLE_RATE / job.duration_s)
            if on_progress is not None:
                on_progress(job)
            if job.cancel.is_set():
                raise Cancelled()
        tail = np.zeros(int(SAMPLE_RATE * 1.5) // FRAME_SAMPLES * FRAME_SAMPLES, np.float32)  # 片尾補一點靜音，最後一句才會定稿
        for i in range(0, tail.size, FRAME_SAMPLES):
            pos += FRAME_SAMPLES
            handle(seg.push_frame(tail[i:i + FRAME_SAMPLES], pos / SAMPLE_RATE))
        last = seg.flush_pending()
        if last is not None:
            last.is_final = True
            handle([last])
        names = getattr(engine, "speaker_names", None)
        resolve = getattr(engine, "resolve_speaker", None) or (lambda s: s)
        if old is None:
            name_of = names() if names is not None else {}
            for e, sid in zip(lines, sids):
                e.speaker = name_of.get(sid, "") if sid else ""
            order = {id(e): resolve(sid) for e, sid in zip(lines, sids)}
        else:  # v3.59 接著做：上次和這次的講者分開編號（同一個人可能變成兩位，說明裡寫了），依第一次出現排「語者 N」
            keys = [key_of(i) for i in range(len(lines))]
            num: dict = {}
            for k in keys:
                if k:
                    num.setdefault(k, len(num) + 1)
            for e, k in zip(lines, keys):
                e.speaker = f"語者 {num[k]}" if (k and names is not None) else ""
            order = {id(e): k for e, k in zip(lines, keys)}
        entries = build_entries(lines)
        if not entries:
            raise RuntimeError("整部都沒有聽到人講話，沒有產生字幕")
        out = output_path(job.path, engine.target_language())
        layout_fn = getattr(engine, "srt_layout", None)
        job.layout = norm_layout(layout_fn() if layout_fn is not None else "tr_top")
        write_srt(entries, out, job.layout)
        job.out_path, job.srt_sig = out, file_sig(out)
        job.entries = [SubtitleEntry(e.start, e.end, e.original, e.translation, e.speaker, e.language) for e in entries]
        folder_fn = getattr(engine, "transcript_dir", None)
        folder = folder_fn() if folder_fn is not None else None
        if folder is not None:  # 設定「自動存逐字稿」關了就不存（U1）
            try:
                job.transcript_path = write_transcript(entries, [order.get(id(e), "") for e in entries], job.path, job.duration_s, folder)
                job.speakers = len({e.speaker for e in entries if e.speaker})
            except OSError as exc:  # 字幕已經存好；逐字稿存不了只記一行
                _log.warning("Video transcript not saved (%s)", exc.__class__.__name__)
        job.lines, job.progress, job.state = len(entries), 1.0, "done"
        drop_checkpoint(ckpt_dir, job.path)
    except Cancelled:
        job.state = "cancelled"
        if ckpt_dir is not None:
            if job.keep_checkpoint:  # 關程式：存到最後一句，下次接著做
                checkpoint()
            else:  # 使用者自己取消：不留
                drop_checkpoint(ckpt_dir, job.path)
    except Exception as exc:
        job.state, job.error = "failed", str(exc)[:200] or exc.__class__.__name__
        _log.warning("Video subtitles failed (%s)", exc.__class__.__name__)
        drop_checkpoint(locals().get("ckpt_dir"), job.path)
    finally:
        job.took_s = time.monotonic() - job.started
        if job.state == "done":
            _log.info("Video subtitles done: %.0f s of media, %d lines, %.0f s", job.duration_s, job.lines, job.took_s)
        if on_progress is not None:
            on_progress(job)


class VideoQueue:
    """一次做一部，依加入順序。set_gate(ready, listening)：模型準備好、而且沒有在即時監聽才往下做（事件，不輪詢）。"""

    def __init__(self, engine_factory: Callable[[], Engine], on_change: Callable[[VideoJob], None]) -> None:
        self._engine_factory = engine_factory
        self._on_change = on_change
        self.jobs: List[VideoJob] = []
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._ready = False
        self._listening = False
        self._closed = False
        self._thread: Optional[threading.Thread] = None

    # ---- 狀態
    def set_gate(self, ready: Optional[bool] = None, listening: Optional[bool] = None) -> None:
        with self._lock:
            if ready is not None:
                self._ready = bool(ready)
            if listening is not None:
                self._listening = bool(listening)
            self._wake.notify_all()

    def gate_open(self) -> bool:
        return self._ready and not self._listening

    def _wait_gate(self, job: VideoJob) -> None:
        with self._lock:
            while not (self.gate_open() or job.cancel.is_set() or self._closed):
                self._wake.wait()

    def wait_reason(self) -> str:
        if self._listening:
            return "listening"
        if not self._ready:
            return "not_ready"
        return ""

    # ---- 工作
    def add(self, paths, resumes: Optional[List[dict]] = None) -> List[VideoJob]:
        """加入排隊。resumes（v3.59）：上次存的進度（pending_checkpoints），從那裡接著做。"""
        added = []
        items = [(Path(p), None) for p in paths] + [(Path(str(d["path"])), d) for d in (resumes or [])]
        with self._lock:
            known = {str(j.path).lower() for j in self.jobs if j.state in ("queued", "waiting", "running", "paused")}
            for p, ck in items:
                if not is_media(p) or str(p).lower() in known:
                    continue
                job = VideoJob(p, resume=ck)
                if ck is not None:
                    dur = float(ck.get("duration_s") or 0)
                    job.duration_s, job.lines = dur, len(ck.get("lines") or [])
                    job.progress = min(0.99, float(ck["pos_s"]) / dur) if dur > 0 else 0.0
                self.jobs.append(job)
                known.add(str(p).lower())
                added.append(job)
            if added:
                self._ensure_thread()
                self._wake.notify_all()
        for j in added:
            self._on_change(j)
        return added

    def cancel(self, job: VideoJob) -> None:
        job.cancel.set()
        if job.state in ("queued", "waiting"):
            job.state = "cancelled"
            self._on_change(job)
        with self._lock:
            self._wake.notify_all()

    def busy(self) -> bool:
        return any(j.state in ("queued", "waiting", "running", "paused") for j in self.jobs)

    def close(self) -> None:
        """關程式：做到一半的存好進度（run_job 收到取消時存）；還在排隊、沒開始的也記下來，下次一起問要不要接著做。"""
        with self._lock:
            self._closed = True
            waiting = [j for j in self.jobs if j.state in ("queued", "waiting") and not j.cancel.is_set() and j.resume is None]
            for j in self.jobs:
                j.keep_checkpoint = True
                j.cancel.set()
            self._wake.notify_all()
        if waiting:
            try:
                eng = self._engine_factory()
                folder = eng.resume_dir() if hasattr(eng, "resume_dir") else None
                tgt = eng.target_language()
            except Exception:  # noqa: BLE001 記不下來就算了（下次重新拖進來）
                folder = None
            for j in waiting if folder is not None else []:
                try:
                    save_checkpoint(folder, j, [], [], 0.0, tgt, 0)
                except OSError:
                    pass
        t = self._thread
        if t is not None:
            t.join(timeout=5)
        self._thread = None

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="video-subs", daemon=True)
            self._thread.start()

    def _next(self) -> Optional[VideoJob]:
        with self._lock:
            while not self._closed:
                for j in self.jobs:
                    if j.state == "queued":
                        return j
                self._wake.wait()
        return None

    def _gate(self, job: VideoJob) -> None:
        if self.gate_open() or job.cancel.is_set():
            return
        job.state = "paused"
        job.paused_at = time.monotonic()
        self._on_change(job)
        self._wait_gate(job)
        job.paused_s += time.monotonic() - job.paused_at  # 暫停的時間不算進剩餘時間的估計
        if job.cancel.is_set():
            return
        job.state = "running"
        self._on_change(job)

    def _run(self) -> None:
        while True:
            job = self._next()
            if job is None:
                return
            if job.cancel.is_set():
                continue
            job.state = "waiting"
            self._on_change(job)
            self._wait_gate(job)  # 模型還沒好或正在監聽：先等（條件變數，不輪詢）
            if self._closed:
                return
            if job.cancel.is_set():
                job.state = "cancelled"
                self._on_change(job)
                continue
            run_job(job, self._engine_factory(), gate=self._gate, on_progress=self._on_change)


def interim_free(cfg):
    """影片檔不需要暫時結果、句尾預先辨識：把預覽間隔拉到最大，切句器只送定稿。"""
    return dataclasses.replace(cfg, interim_interval_s=10_000.0)
