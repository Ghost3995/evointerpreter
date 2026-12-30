import os
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np

print("=== 1. OfflineNmtManager & LiveTranslator Test ===")
from app.config import APP_VERSION, AppConfig
from app.offline_nmt import OFFLINE_PACK_CATALOG, OfflineNmtManager, OfflinePackMissingError
from app.translator import LiveTranslator

assert APP_VERSION == "3.0.0", f"Unexpected APP_VERSION: {APP_VERSION}"
print(f"Catalog packs: {len(OFFLINE_PACK_CATALOG)}")
assert len(OFFLINE_PACK_CATALOG) >= 27
for p in OFFLINE_PACK_CATALOG:
    assert p.size_mb > 10.0 and p.url.startswith("https://"), p

with tempfile.TemporaryDirectory(prefix="tlt_nmt_") as tmp:
    mgr = OfflineNmtManager(base_dir=Path(tmp))
    assert mgr.installed_pack_count() == 0
    assert mgr.total_installed_mb() == 0.0
    assert not mgr.can_translate("en", "zh-TW")

    # Verify missing pack error message is actionable
    cfg_nmt = AppConfig(translator_provider="offline_nmt", source_language="en", target_language="zh-TW")
    tr = LiveTranslator(cfg_nmt, offline_mgr=mgr)
    try:
        tr.translate("Hello team", detected_lang="en", is_interim=False)
        raise AssertionError("Expected OfflinePackMissingError")
    except OfflinePackMissingError as exc:
        print("Missing pack error ok:", exc)
        assert "離線包" in str(exc) or "下載" in str(exc)

    # Real download test of en_zt (67.5 MB)
    t0 = time.perf_counter()
    events = []
    ok = mgr.download_pack("en_zt", on_update=lambda: events.append(mgr.list_packs()[0]["progress"]))
    dl_s = time.perf_counter() - t0
    assert ok is True
    assert mgr.installed_pack_count() == 1
    disk_mb = mgr.total_installed_mb()
    print(f"Downloaded en_zt in {dl_s:.2f}s, disk={disk_mb:.1f} MB, updates={len(events)}")
    assert disk_mb > 50.0
    assert mgr.can_translate("en", "zh-TW")

    zh_out = tr.translate("Please confirm the hardware deployment schedule with our engineering team before Friday.", detected_lang="en", is_interim=False)
    print("Offline NMT en->zh-TW:", zh_out)
    assert len(zh_out) >= 4 and any("\u4e00" <= ch <= "\u9fff" for ch in zh_out)

    # Test seamless mode switches (no crash, preserves cache/ctx, updates label)
    for prov in ("free_builtin", "lm_studio", "ollama", "auto_best", "offline_nmt"):
        new_cfg = AppConfig(translator_provider=prov, source_language="en", target_language="zh-TW")
        tr.update_config(new_cfg)
        lbl = tr.current_backend_label()
        print(f"  Switch -> {prov}: label='{lbl}'")
        assert lbl

    tr.abort_inflight()
    tr.reset_abort()
    mgr.delete_pack("en_zt")
    assert mgr.installed_pack_count() == 0
    tr.close()


print("\n=== 2. WhisperASR ultra_low_mem Tier Test ===")
from app.vad_asr import WhisperASR, ensure_nvidia_dll_paths

ensure_nvidia_dll_paths()
cfg_low = AppConfig(whisper_compute_type="ultra_low_mem", whisper_model="small", source_language="en")
asr = WhisperASR(cfg_low, on_status=lambda _: None)
t0 = time.perf_counter()
asr.warmup()
print(f"Whisper ultra_low_mem loaded in {time.perf_counter() - t0:.2f}s -> label={asr.backend_label}")
assert "CPU" in asr.backend_label and "base" in asr.backend_label

with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
    wav_path = Path(tf.name)
try:
    import subprocess
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{str(wav_path)}'); "
        "$s.Speak('Please confirm the hardware deployment schedule before Friday.'); "
        "$s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        if nch > 1:
            pcm = pcm.reshape(-1, nch).mean(axis=1)
        if sr != 16000:
            x_old = np.linspace(0.0, 1.0, len(pcm), endpoint=False)
            x_new = np.linspace(0.0, 1.0, int(round(len(pcm) * 16000 / sr)), endpoint=False)
            pcm = np.interp(x_new, x_old, pcm).astype(np.float32)
    txt, det_lang = asr.transcribe(pcm, is_final=True)
    print(f"ultra_low_mem transcribe ({det_lang}): {txt}")
    assert "hardware" in txt.lower() or "schedule" in txt.lower() or "friday" in txt.lower(), f"Bad ASR: {txt}"
finally:
    wav_path.unlink(missing_ok=True)
asr.close()


print("\n=== 3. UIA Media Host / OCR Clean / CoreAudio Peaks / SpeakerRegistry Anti-Fragmentation ===")
from app.uia_speakers import (
    _UiaScanner,
    _clean_ocr_host_candidates,
    extract_media_host_from_title,
    inspect_window_under_point,
)
from app.speaker_id import SpeakerRegistry, VoiceprintEncoder

host1 = extract_media_host_from_title("【亮哥精選｜郭正亮】@funseeTW @郭正亮頻道 - YouTube - Google Chrome", "Chrome")
print("Title host 1:", host1)
assert host1 == "郭正亮", host1

host2 = extract_media_host_from_title("Trying New Setup - PewDiePie - YouTube - Google Chrome", "Chrome")
print("Title host 2:", host2)
assert host2 == "PewDiePie", host2

host3 = extract_media_host_from_title("Tech Deep Dive @LinusTech - YouTube - Google Chrome", "Chrome")
print("Title host 3:", host3)
assert host3 == "LinusTech", host3

ocr_cand = _clean_ocr_host_candidates(
    ["訂閱", "觀看次數：12,345次", "郭正亮頻道", "分享"],
    "新聞分析 - YouTube - Google Chrome",
)
print("OCR host cand:", ocr_cand)
assert ocr_cand == "郭正亮", ocr_cand

scanner = _UiaScanner()
peaks = scanner.get_active_audio_peaks()
print(f"CoreAudio active audio sessions dict count: {len(peaks)}")
scanner.close()

cand_pt = inspect_window_under_point(10, 10, os.getpid())
print("inspect_window_under_point(10,10):", cand_pt)

enc = VoiceprintEncoder()
assert enc.ensure_loaded(), "CAM++ failed to load"
reg = SpeakerRegistry(enc)


def synth_clip(voice_hint: str, rate: int, text: str) -> np.ndarray:
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        p = Path(tf.name)
    try:
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$v = ($s.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Name -like '*{voice_hint}*' }} | Select-Object -First 1); "
            "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
            f"$s.Rate = {rate}; "
            f"$s.SetOutputToWaveFile('{str(p)}'); "
            f"$s.Speak('{text}'); "
            "$s.Dispose()"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
        with wave.open(str(p), "rb") as wf:
            sr = wf.getframerate()
            nch = wf.getnchannels()
            pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
            if nch > 1:
                pcm = pcm.reshape(-1, nch).mean(axis=1)
            if sr != 16000:
                xo = np.linspace(0.0, 1.0, len(pcm), endpoint=False)
                xn = np.linspace(0.0, 1.0, int(round(len(pcm) * 16000 / sr)), endpoint=False)
                pcm = np.interp(xn, xo, pcm).astype(np.float32)
            return pcm
    finally:
        p.unlink(missing_ok=True)


# Test 6 varied utterances of the same primary speaker (short, fast, slow, calm)
clips = [
    ("Hanhan", 0, "所以要先確認時間，這個安排的原因大家要了解"),
    ("Hanhan", 4, "今天先把上週的進度看完，再決定下一步要怎麼安排"),
    ("Hanhan", 0, "哇塞"),  # very short utterance that used to split!
    ("Hanhan", -1, "大家都希望可以順利地把這個問題討論清楚再往下做"),
    ("Hanhan", 3, "不希望兩邊各做各的，這對整個專案都不是好事"),
    ("Hanhan", 0, "我們再觀察接下來這幾天測試的結果與回報"),
]
seen_ids = set()
seen_names = set()
for idx, (vh, rt, txt) in enumerate(clips):
    pcm = synth_clip(vh, rt, txt)
    sid, sname, _, _ = reg.identify_utterance(
        audio_16k=pcm,
        audio_mode="system_loopback",
        mic_label="我",
        uia_name="郭正亮",
        uia_source="media_host",
        source_kind="media_host",
        sensitivity="medium",
        enable_diarization=True,
    )
    print(f"  Same-speaker clip #{idx+1} ({len(pcm)/16000:.2f}s): {sid} -> {sname}")
    seen_ids.add(sid)
    seen_names.add(sname)

assert len(seen_ids) == 1 and seen_names == {"郭正亮"}, f"Fragmentation detected: ids={seen_ids}, names={seen_names}"

# Test distinct secondary narrator in media_host mode (>= 1.8s)
pcm_other = synth_clip("Zira", 0, "Meanwhile, international markets reacted sharply to the unexpected policy announcement from Washington earlier today.")
sid2, sname2, _, _ = reg.identify_utterance(
    audio_16k=pcm_other,
    audio_mode="system_loopback",
    mic_label="我",
    uia_name="郭正亮",
    uia_source="media_host",
    source_kind="media_host",
    sensitivity="medium",
    enable_diarization=True,
)
print(f"  Distinct narrator clip ({len(pcm_other)/16000:.2f}s): {sid2} -> {sname2}")
assert sid2 != next(iter(seen_ids)) and sname2.startswith("旁白"), f"Expected 旁白 for narrator, got {sid2}/{sname2}"


print("\n=== 4. QApplication + QML + OverlayBridge + Icon + Hotkeys + Dialogs Test ===")
from PySide6.QtCore import QtMsgType, qInstallMessageHandler
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
from PySide6.QtWidgets import QApplication

import app.config as cfg_mod
import app.ui_overlay as ui_mod

qml_warnings = []


def _msg_handler(msg_type, ctx, msg):
    if msg_type in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        s = str(msg)
        if "fromIccProfile:" in s:
            return
        qml_warnings.append(s)


qInstallMessageHandler(_msg_handler)

with tempfile.TemporaryDirectory(prefix="tlt_ui_") as ui_tmp:
    orig_cfg_path = cfg_mod.CONFIG_PATH
    cfg_mod.CONFIG_PATH = Path(ui_tmp) / "config.json"
    cfg_mod.OFFLINE_MODELS_DIR = Path(ui_tmp) / "offline_models"
    try:
        QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
        qapp = QApplication.instance() or QApplication([])
        cfg_ui = AppConfig()
        engine, bridge = ui_mod.create_overlay_engine(qapp, cfg_ui)
        engine_warnings = []
        engine.warnings.connect(lambda ws: engine_warnings.extend(str(w.toString()) for w in ws))
        mgr_ui = OfflineNmtManager(base_dir=Path(ui_tmp) / "offline_models")
        bridge.set_offline_manager(mgr_ui)

        win = engine.rootObjects()[0]
        assert not qapp.windowIcon().isNull(), "QApplication windowIcon is null!"
        assert not win.icon().isNull(), "QQuickWindow icon is null!"

        # Let 60ms timer reapply styles + icon run
        deadline = time.time() + 0.25
        while time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.02)

        import ctypes
        WM_GETICON = 0x007F
        hwnd = int(win.winId())
        hicon_big = ctypes.windll.user32.SendMessageW(hwnd, WM_GETICON, 1, 0)
        hicon_sm = ctypes.windll.user32.SendMessageW(hwnd, WM_GETICON, 0, 0)
        print(f"Win32 HWND={hwnd} HICON big={hicon_big} small={hicon_sm}")
        assert hicon_big != 0 and hicon_sm != 0, "Win32 WM_GETICON returned 0!"
        assert len(engine_warnings) == 0, f"QML engine warnings: {engine_warnings}"

        # Verify abort signal/alert banner
        abort_emits = []
        bridge.abort_requested.connect(lambda: abort_emits.append(1))
        bridge.abortNow()
        assert len(abort_emits) == 1
        assert bridge.abortAlertVisible is True
        assert "Ctrl+Alt+X" in bridge.abortAlertText

        # Verify seamless provider switch
        bridge.setQuickTranslatorProvider("offline_nmt")
        assert bridge.translatorProvider == "offline_nmt"

        # Verify window lock & unlock
        bridge.locked_window_changed.connect(lambda d: None)
        bridge.unlockTargetWindow()

        # Verify SettingsDialog new controls
        sdlg = ui_mod.SettingsDialog(cfg_ui)
        assert sdlg.cmb_whisper_compute.findData("ultra_low_mem") >= 0
        assert sdlg.cmb_audio_mode.findData("locked_window") >= 0
        assert hasattr(sdlg, "chk_ocr_lookup")
        for k in ("tb_show_window_picker", "tb_show_trans_engine", "tb_show_offline_packs"):
            assert k in sdlg._tb_checks
        built = sdlg.build_updated_config()
        assert built.config_version == 8
        sdlg.close()

        # Verify OfflinePacksDialog
        odlg = ui_mod.OfflinePacksDialog(mgr_ui)
        assert odlg.tbl.rowCount() == len(OFFLINE_PACK_CATALOG)
        odlg.close()

        bridge.cleanup()
        del engine
    finally:
        cfg_mod.CONFIG_PATH = orig_cfg_path

print("QML warnings count:", len(qml_warnings))
if qml_warnings:
    for w in qml_warnings:
        print("  WARN:", w)
    raise AssertionError(f"QML warnings emitted: {qml_warnings}")

print("\nALL V3.0.0 VERIFICATION CHECKS PASSED!")
