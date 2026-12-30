from __future__ import annotations

import ctypes
import os
import sys
import threading
import time

# 限制底層數學庫與 CUDA 記憶體保留量，降低 Windows Virtual Private Bytes
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")
os.environ.setdefault("CT2_CUDA_ALLOCATOR", "cuda_malloc_async")
# 使用 basic render loop 搭配 Direct3D 11：保有完整 D3D11 GPU 硬體加速，同時避開多螢幕跨線程 GIL/DXGI 鎖死
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
# v3.39.1（#66）：basic render loop 在 UI 執行緒畫，Qt 的 D3D11 每一格先等交換鏈的「可以畫下一格」訊號（frame latency
# waitable object，最多等 1 秒）。拉視窗邊框時交換鏈一直改大小，這個訊號常常不來，整個視窗卡 1 秒（放大縮小會 lag）。
# 0 = 不用這個訊號（畫面照樣跟螢幕更新同步），拉邊框不再卡。ui_overlay.create_overlay_engine 也會設（測試、工具不經過這裡）。
os.environ.setdefault("QT_D3D_MAX_FRAME_LATENCY", "0")

from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
from PySide6.QtWidgets import QApplication

from app import perf
from app.config import APP_USER_MODEL_ID, APP_VERSION, USER_DATA_DIR, AppConfig, resolve_audio_helper_exe
from app.diagnostics import UIHangWatchdog, get_logger, setup_diagnostics
from app.pipeline import TranslationPipeline
from app.speaker_id import VoiceprintEncoder
from app.ui_overlay import create_app_icon, create_overlay_engine
from app.vad_asr import WhisperASR, cuda_device_count_safe, ensure_nvidia_dll_paths, probe_cuda_whisper_safe

_SINGLE_INSTANCE_MUTEX = None


def _register_instance_mutex() -> None:
    """註冊具名 Mutex 讓 Inno Setup 更新檔可自動優雅關閉執行中的程式。4.0 改名後名稱刻意不變：跟 3.x 是同一個程式。"""
    global _SINGLE_INSTANCE_MUTEX
    try:
        k32 = ctypes.windll.kernel32
        _SINGLE_INSTANCE_MUTEX = k32.CreateMutexW(None, False, "Local\\TeamsLiveTranslatorSingleInstance")
    except Exception:
        pass


def _run_self_test() -> int:
    os.environ["TLT_QUIET_NOTIFY"] = "1"  # v3.20：安裝時的自我檢查不跳右下角通知
    ensure_nvidia_dll_paths()
    # v3.20：顯示卡探測放在最前面。以前先建 QML 引擎＋bridge，bridge 會在背景開始準備（Whisper 載到顯示卡、
    # Hy-MT3 llama-server 用 CUDA 啟動），子行程探測跟它們同時初始化 CUDA → 0xC0000005，自我檢查誤報「CPU 備援」。
    cuda_ok, cuda_reason = probe_cuda_whisper_safe("tiny", "float16", deep_probe=True)
    os.environ.setdefault("QSG_RENDER_LOOP", "basic")
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication(sys.argv)
    app.setWindowIcon(create_app_icon())

    cfg = AppConfig.load()
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    import ctranslate2

    cuda_count = cuda_device_count_safe()  # v3.27 #52：驅動異常時回 -1，不呼叫會讓程序當掉的函式
    helper_exists = resolve_audio_helper_exe().exists()
    asr = WhisperASR(cfg, on_status=lambda _: None)
    backend = asr.backend_label
    if cuda_ok:
        from faster_whisper import WhisperModel

        _ = WhisperModel("tiny", device="cuda", compute_type="float16")
        backend = "CUDA float16 OK"
    else:
        from faster_whisper import WhisperModel

        _ = WhisperModel("tiny", device="cpu", compute_type="int8", cpu_threads=2)
        backend = f"CPU int8 OK (CUDA fallback: {cuda_reason})"
    asr.close()

    spk_enc = VoiceprintEncoder()
    spk_ok = spk_enc.ensure_loaded()

    USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
    log_path = USER_DATA_DIR / "self_test.log"
    log_path.write_text(
        f"app_version={APP_VERSION}\n"
        f"app_icon_ok={not app.windowIcon().isNull()}\n"
        f"graphicsApi={win.graphicsApi()}\n"
        f"cuda_count={cuda_count}\n"
        f"asr_check={backend}\n"
        f"speaker_encoder={spk_enc.backend_name} ({spk_ok})\n"
        f"helper_exists={helper_exists}\n",
        encoding="utf-8",
    )
    ret = 0 if helper_exists else 1
    bridge.cleanup()
    win = None
    del engine
    bridge.deleteLater()
    app.processEvents()
    del bridge
    import gc

    gc.collect()
    del app
    return ret


def _run_install_check() -> int:
    """v4.0：升級時安裝程式在移除 3.x 之前先跑這個。只看「程式本身有沒有裝好、開不開得起來」：原生元件載得進來、字幕視窗建得起來、
    收音程式在。時間上限與載入失敗由 launcher.py 處理（#126）。不連網路、不下載、不碰顯示卡、不讀寫使用者的資料（launcher.py 已經把資料夾換成空的暫存資料夾）。"""
    import shutil
    from pathlib import Path

    os.environ["TLT_QUIET_NOTIFY"] = "1"
    code = 1
    try:
        import av  # noqa: F401
        import ctranslate2  # noqa: F401
        import faster_whisper  # noqa: F401
        import onnxruntime  # noqa: F401
        import pyaudiowpatch  # noqa: F401

        app = QApplication(sys.argv)
        engine, bridge = create_overlay_engine(app, AppConfig())
        ok = bool(engine.rootObjects()) and resolve_audio_helper_exe().exists() and not os.environ.get("EI_TEST_FAIL_CHECK")
        bridge.cleanup()
        del engine
        code = 0 if ok else 2
    except Exception:  # noqa: BLE001
        code = 3
    if Path(os.environ.get("LOCALAPPDATA", "")).name.startswith("ei_check_"):
        shutil.rmtree(os.environ["LOCALAPPDATA"], ignore_errors=True)
    os._exit(code)  # 檢查完就結束，不等 Qt 收尾


def _run_cuda_whisper_probe() -> int:
    ensure_nvidia_dll_paths()
    args = sys.argv[sys.argv.index("--cuda-whisper-probe") + 1 :]
    m_name = args[0] if len(args) > 0 else "tiny"
    c_type = args[1] if len(args) > 1 else "float16"
    from faster_whisper import WhisperModel

    from app.vad_asr import local_only_for

    _ = WhisperModel(m_name, device="cuda", compute_type=c_type, local_files_only=local_only_for(m_name, False))
    return 0


def _log_startup(logger, stage: str) -> None:
    """v3.18：啟動各階段距離程式開始（含 PyInstaller 解開與 import）的秒數，寫進 translator.log 方便比較版本。"""
    try:
        import psutil

        since = time.time() - psutil.Process().create_time()
        logger.info("Startup: %s %.1fs after process start", stage, since)
    except Exception:  # noqa: BLE001
        pass


# v3.67：翻譯流程在載入字幕畫面之前建立、開始準備模型（跟畫面同時進行）。
EARLY_PREPARE = True


def _log_first_frame(engine, logger) -> None:
    """v3.67：視窗真的畫出第一格的時間（「window loaded」只是 QML 載入完，畫面要等事件迴圈跑起來才出現）。"""
    try:
        wins = [o for o in engine.rootObjects() if isinstance(o, QQuickWindow)]
    except Exception:  # noqa: BLE001
        return
    if not wins:
        return
    win = wins[0]

    def _once() -> None:
        try:
            win.frameSwapped.disconnect(_once)
        except (RuntimeError, TypeError):
            return
        _log_startup(logger, "first frame")

    win.frameSwapped.connect(_once)


def main() -> int:
    if "--cuda-whisper-probe" in sys.argv:
        return _run_cuda_whisper_probe()
    if "--igpu-probe" in sys.argv:  # v3.29：內顯辨識的子行程試跑（驅動有問題時死的是這個子行程，不是 App）
        from . import igpu_asr

        return igpu_asr.run_probe_child(sys.argv[sys.argv.index("--igpu-probe") + 1:])
    if "--self-test" in sys.argv:
        return _run_self_test()
    if "--install-check" in sys.argv:
        return _run_install_check()

    from . import single_instance

    only_one = single_instance.SingleInstance(USER_DATA_DIR) if single_instance.wanted() else None
    if only_one is not None and not only_one.acquire():
        return 0  # v4.0.3（#111）：已經有一個在執行，它的視窗已經叫出來了
    _register_instance_mutex()
    ensure_nvidia_dll_paths()
    os.environ.setdefault("QSG_RENDER_LOOP", "basic")
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(create_app_icon())

    logger = setup_diagnostics()
    _log_startup(logger, "Qt started")  # v3.67：分段（imports + QApplication）
    from . import diagnostics as _diag

    last_run_abnormal = _diag.begin_run()  # v3.47：上次異常結束 → 下面在字幕視窗提示一次（可回報）
    watchdog = UIHangWatchdog(threshold_s=3.5)
    watchdog.start()

    from . import config as config_mod, i18n
    from .config import CONFIG_PATH, config_busy

    fresh_install = not CONFIG_PATH.exists()
    cfg = AppConfig.load()
    if fresh_install:
        # v3.40：第一次安裝，介面語言跟 Windows 的顯示語言（沒對應就 English）；之後使用者選的永遠優先（U1）
        cfg.ui_language = i18n.windows_ui_language()
        cfg.target_language = i18n.languages_for_ui(cfg.ui_language)[1]  # v4.0.3：略過精靈的人也翻成自己的語言
        cfg.save()
    settings_busy = config_busy()  # v3.74（#102）：設定檔被別的程式鎖住，這次用預設值、不寫回
    settings_broken = config_mod.settings_broken  # v4.0.6（#129）：設定檔壞掉，換成預設值，翻譯留在這台電腦
    if settings_busy or settings_broken:
        cfg.ui_language = i18n.windows_ui_language()
    if settings_broken:
        cfg.target_language = i18n.languages_for_ui(cfg.ui_language)[1]
    first_run_notice = ""
    if not cfg.perf_profile:
        # 全新安裝：偵測硬體並自動套用建議的電腦等級 profile（由舊版升級者為 custom，不覆寫既有設定）
        try:
            hw = perf.detect_hardware()
            pid = perf.recommend_profile(hw)
            perf.apply_profile(cfg, pid)
            logger.info("First run: detected %s -> profile %s", hw.summary(), pid)
            first_run_notice = f"已依偵測到的硬體套用「{perf.PROFILES[pid]['label']}」，可在 ⚙ 設定切換或微調"
        except Exception as exc:
            logger.warning("Hardware detection failed: %s", exc)
            cfg.perf_profile = perf.CUSTOM
        cfg.save()
    if settings_busy:
        first_run_notice = "設定檔正被其他程式使用，這次先用預設值，改的設定不會存檔；你原本的設定沒有被更動。請關閉程式再開一次"
        local_only_note = "這次只用這台電腦上的翻譯，文字不會送到網路上。"
    _log_startup(logger, "settings loaded")
    holder: dict = {}

    def _make_pipeline(bridge) -> None:
        """建立翻譯流程、接上字幕視窗，開始在背景準備模型。"""
        pipeline = holder["pipeline"] = TranslationPipeline(cfg)
        bridge.set_offline_manager(pipeline.offline_manager)
        bridge.set_reply_translator(pipeline.translate_reply)  # v3.44 快速回話
        bridge.set_reply_language(pipeline.reply_language)  # v3.54 建議回答
        bridge.set_region_translator(pipeline.translate_text)  # v3.50 框選翻譯
        bridge.set_name_variants(pipeline.my_name_variants)  # v3.58 會後紀錄包：交代給我的事
        bridge.set_file_engine(pipeline.file_engine)  # v3.46 影片檔雙語字幕

        bridge.start_requested.connect(pipeline.start)
        bridge.stop_requested.connect(pipeline.stop)
        bridge.abort_requested.connect(pipeline.abort_now)
        bridge.locked_window_changed.connect(pipeline.set_locked_window)
        bridge.config_updated.connect(pipeline.update_config)
        bridge.speaker_rename_requested.connect(pipeline.rename_speaker)
        bridge.speaker_merge_requested.connect(pipeline.merge_speaker)
        bridge.speaker_reset_requested.connect(pipeline.reset_speakers)
        bridge.speaker_scan_requested.connect(pipeline.scan_chat_speakers_now)
        bridge.mark_requested.connect(pipeline.record_mark)

        pipeline.subtitle_ready.connect(bridge.on_subtitle_update)
        pipeline.subtitle_removed.connect(bridge.on_subtitle_removed)
        pipeline.status_changed.connect(bridge.set_status)
        pipeline.level_changed.connect(bridge.set_audio_level)
        pipeline.error_occurred.connect(bridge.show_error)
        pipeline.aborted_notice.connect(bridge.on_aborted_notice)
        pipeline.perf_checked.connect(bridge.on_perf_checked)  # v3.47 資源及格線
        pipeline.prepare_failed.connect(bridge.on_prepare_failed)  # v4.0.3 語音模型沒下載完等：提示列「再試一次」
        bridge.prepare_requested.connect(pipeline.prepare)
        pipeline.local_llm_down.connect(bridge.on_local_llm_down)  # v3.47 本機 LLM 沒開
        pipeline.teams_call_changed.connect(bridge.on_teams_call)  # v3.72 Teams 通話中（靈敏度提示）
        pipeline.running_changed.connect(bridge.set_running_state)
        pipeline.backend_changed.connect(bridge.set_backend_info)
        pipeline.ready_changed.connect(bridge.set_ready_state)
        pipeline.busy_changed.connect(bridge.set_busy_state)
        pipeline.prepare_progress_changed.connect(bridge.set_prepare_progress)
        pipeline.speakers_changed.connect(bridge.set_speakers_info)
        pipeline.speaker_renamed.connect(bridge.on_speaker_renamed)
        pipeline.speakers_merged.connect(bridge.on_speakers_merged)
        pipeline.chat_roster_changed.connect(bridge.set_chat_roster_info)
        pipeline.recovery_alert.connect(bridge.notify_audio_outage)
        pipeline.asr_gpu_fallback.connect(bridge.notify_asr_gpu_fallback)
        bridge.power_event.connect(pipeline.on_power_event)
        bridge.display_active_changed.connect(pipeline.set_display_active)
        bridge.ptt_changed.connect(pipeline.ptt_hold)  # v3.52 按住說話

        def _first_ready(ready: bool) -> None:
            if ready and not getattr(_first_ready, "done", False):
                _first_ready.done = True
                _log_startup(logger, "ready to translate")

        pipeline.ready_changed.connect(_first_ready)

        # 畫面開啟後立即在背景非阻塞暖機 VAD + Whisper + 翻譯後端，完成後解鎖開始按鈕
        pipeline.prepare()

    # v3.67：模型在載入畫面（QML 約 0.8 秒）時就開始準備；False＝3.66，畫面載完才開始
    engine, bridge = create_overlay_engine(app, cfg, before_qml=_make_pipeline if EARLY_PREPARE else None)
    _log_startup(logger, "window loaded")
    _log_first_frame(engine, logger)
    if not EARLY_PREPARE:
        _make_pipeline(bridge)
    pipeline = holder["pipeline"]
    bridge.set_watchdog(watchdog)
    if only_one is not None:
        only_one.listen(bridge.show_from_second_start, app)
    if settings_broken:
        bridge.notify_settings_broken()
    if not cfg.wizard_done:
        # 新安裝：主視窗出現後顯示首次設定精靈（模型在背景照常暖機）
        from PySide6.QtCore import QTimer

        logger.info("First run wizard scheduled")

        def _wizard_then_notice() -> None:
            # 模態：精靈關閉後才繼續。翻譯方式已經不是預設的「智慧自動」＝不算新安裝，精靈不改它（#130）：
            # 設定檔壞掉後留在這台電腦的人、按 X 關掉精靈後自己選過的人，下次開啟再做精靈也一樣
            bridge.openFirstRunWizard(cfg.translator_provider == config_mod.AppConfig().translator_provider)
            if first_run_notice:
                bridge.notify_tray(i18n.t("譯活 EvoInterpreter"), i18n.t(first_run_notice), delay_ms=800)

        QTimer.singleShot(700, _wizard_then_notice)
    elif first_run_notice:
        text = i18n.t(first_run_notice) + (f"\n{i18n.t(local_only_note)}" if settings_busy else "")
        bridge.notify_tray(i18n.t("譯活 EvoInterpreter"), text, delay_ms=2500)
    if last_run_abnormal:
        bridge.notify_last_run_abnormal(last_run_abnormal)
    bridge.notify_update_failed(_diag.take_failed_update())  # v4.0.5：更新沒成功、已退回這一版
    if not settings_busy:
        bridge.maybe_show_whats_new()  # v3.47：升級後第一次開啟介紹一次新功能（只一次）
    from . import self_update

    threading.Thread(target=self_update.cleanup, name="UpdateCleanup", daemon=True).start()  # v3.75：裝好的安裝檔不留著佔空間
    bridge.notify_model_replaced()  # v4.0.3：雲端翻譯的模型停用了，已換成新的
    bridge.offer_video_resume()  # v3.59：上次影片字幕沒做完 → 問要不要接著做

    def _on_quit() -> None:
        logger.info("Application exiting...")
        watchdog.stop()
        bridge.cleanup()
        pipeline.shutdown()

    app.aboutToQuit.connect(_on_quit)

    try:
        return app.exec()
    finally:
        get_logger("tlt").info("Event loop terminated.")
        _diag.end_run()
        del engine
        bridge.deleteLater()
        app.processEvents()
        del bridge
        import gc

        gc.collect()
        del app
