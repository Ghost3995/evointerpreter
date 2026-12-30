# 第三方元件與授權（Third-party notices）

譯活 EvoInterpreter 使用下列開源軟體與模型。各元件的著作權屬於其原作者，依各自的授權條款使用。
第 1 節每個元件的授權全文都在安裝資料夾的 `_internal\app\licenses\`（逐一元件的在 `third-party\`，檔名就是元件名稱），GPL-3.0 全文是程式資料夾裡的 `LICENSE.txt`。

最後盤點：v4.0.3（2026-12-25）。條文由 `tools\collect_licenses.py` 收集；打包時會檢查安裝檔裡的每個檔案都對應得到條文，缺一個就不能打包。

## 1. 隨安裝檔附帶的程式庫

| 元件 | 版本 | 授權 | 說明 |
|---|---|---|---|
| Python | 3.11 | PSF-2.0 | 執行環境 |
| OpenSSL（`libcrypto-3-x64.dll`、`libssl-3-x64.dll`，Python 內附） | 3.x | Apache-2.0 | 加密連線 |
| SQLite（Python 內附） | 3.x | 公有領域 | 本機辭典的索引 |
| libffi / libexpat / libmpdec / XZ Utils（liblzma）（Python 內附） | — | MIT / MIT / BSD-2-Clause / 公有領域 | Python 標準程式庫的相依元件 |
| Microsoft Visual C++ Runtime、Universal C Runtime（`msvcp140*.dll`、`vcruntime140*.dll`、`ucrtbase.dll`、`api-ms-win-*.dll`） | 14.x | Microsoft 軟體授權條款（可再散布元件） | 各程式庫的執行環境 |
| .NET Runtime（編進 `audio_helper\TeamsAudioCapture.exe`） | 8.0 | MIT（內附元件見條文檔） | 只抓 Teams 聲音的小程式 |
| PySide6 / PySide6_Essentials / PySide6_Addons / shiboken6（Qt for Python） | 6.12 | LGPL-3.0（Qt 亦為 LGPL-3.0） | 介面；以動態連結方式使用，可自行替換 Qt／PySide6 的 DLL（PySide6_Pdf、PySide6_WebEngine 只在開發環境，未打包；只有 GPL-3.0 的附加模組，例如 Qt Graphs、Data Visualization、Virtual Keyboard、Quick Timeline、Shader Tools，也沒有打包） |
| Mesa llvmpipe（`opengl32sw.dll`，PySide6 內附） | — | MIT | 沒有顯示卡驅動時的軟體繪圖 |
| faster-whisper | 1.2.1 | MIT | 語音辨識 |
| CTranslate2 | 4.9.1 | MIT | Whisper／Argos 推論。套件內附下面三項 |
| Intel OpenMP Runtime（`libiomp5md.dll`，CTranslate2 內附） | 2025.3.0 | Intel End User License Agreement for Developer Tools | CPU 多執行緒。條文：`licenses\Intel-OpenMP-LICENSE.txt` |
| Intel oneMKL（編進 `ctranslate2.dll`） | 版本未標示 | Intel Simplified Software License | CPU 運算。條文：`licenses\Intel-oneMKL-LICENSE.txt` |
| NVIDIA cuDNN 載入器（`cudnn64_9.dll`，0.3 MB，CTranslate2 內附） | 9.10.2 | NVIDIA 專有授權（可再散布元件） | 只負責載入真正的 cuDNN 檔案。條文：`licenses\NVIDIA-cuDNN-LICENSE.txt` |
| onnxruntime | 1.32.0 | MIT | Silero VAD、CAM++ 聲紋、Kokoro 語音推論 |
| Silero VAD（模型檔，faster-whisper 套件內附） | v6 | MIT | 語音偵測 |
| 3D-Speaker CAM++（模型檔 `iic/speech_campplus_sv_zh_en_16k-common_advanced`） | — | Apache-2.0 | 說話者聲紋 |
| tokenizers | 0.23 | Apache-2.0 | 斷詞 |
| huggingface_hub / hf-xet | 2.5 / 1.8 | Apache-2.0 | 下載模型 |
| numpy | 2.4 | BSD-3-Clause（含 0BSD、MIT、Zlib 子元件） | 數值運算 |
| PyAudioWPatch（PortAudio） | 0.2.12 | Apache-2.0（PortAudio：MIT） | WASAPI 收音與播放 |
| av（PyAV） | 18.1.1 | BSD-3-Clause；內附的 FFmpeg 8.1.3 為 **LGPL-3.0-or-later**（沒有開 GPL 選項）。套件原本附的 libx264／libx265（GPL，只用來編碼影片）沒有放進安裝檔，換成同名的空檔案（原始碼在 `installer\encoder_stubs`） | faster-whisper 的相依套件；影片檔雙語字幕用它讀出聲音。見第 4 節 |
| FFmpeg 內附的程式庫：bwlame（LAME）、libiconv | 4.1.0 / — | LGPL-2.1（or later）| PyAV 套件的 `av.libs` |
| FFmpeg 內附的程式庫：opus、libvpx、libwebp、dav1d、SVT-AV1、libvmaf、libvpl、zlib、nv-codec-headers、amf-headers、winpthreads | — | BSD-3-Clause / BSD-2-Clause / BSD-3-Clause-Clear / BSD-2-Clause-Patent / MIT / Zlib | PyAV 套件的 `av.libs` |
| GCC runtime（`libgcc_s_seh-1.dll`、`libstdc++-6.dll`，PyAV 內附） | — | GPL-3.0-or-later，附 GCC Runtime Library Exception | FFmpeg 的執行環境 |
| psutil | 7.2 | BSD-3-Clause | 系統資源 |
| httpx / httpx2 / httpcore / httpcore2 / h11 / anyio / idna | — | BSD-3-Clause / MIT | 網路連線（雲端辨識、翻譯、更新檢查） |
| certifi | 2026.11 | MPL-2.0 | 根憑證 |
| truststore | 0.10 | MIT | 使用 Windows 憑證存放區 |
| tqdm | 4.70 | MPL-2.0 AND MIT | 下載進度 |
| filelock / fsspec / packaging / PyYAML / protobuf / flatbuffers / typing_extensions / colorama / click / setuptools | — | MIT / BSD / Apache-2.0 / PSF-2.0 | 上述套件的相依套件 |
| PyInstaller bootloader | 6.22 | GPL-2.0-or-later，附「打包例外」條款 | 打包工具；例外條款允許以任何授權散布打包後的程式 |
| chinese-xinhua 詞庫資料（pwxcoo/chinese-xinhua，© 2018 PWXCOO） | — | MIT | 成語／片語校正用的成語、讀音、兩字詞表（`app/data/idioms_zh.txt`、`zh_pinyin.txt`、`zh_words2.txt`，由 `tools/build_phrase_data.py` 精簡產生） |
| SCOWL 英文常用字表（Spell Checker Oriented Word Lists，© 2000-2018 Kevin Atkinson 等） | 2020.12.07 | 寬鬆授權（允許使用、修改、散布，保留著作權聲明） | 會前備詞用來分辨人名／專有名詞與一般英文字（`app/data/words_en_common.txt`，size 50 的小寫字）；生詞本用 size 10＋20 當「基本字」（`app/data/words_en_basic.txt`） |

## 2. 隨選下載的模型與引擎（不在安裝檔內，使用者在 App 裡按下載才取得）

| 項目 | 授權 | 說明 |
|---|---|---|
| NVIDIA cuBLAS / cuDNN（CUDA 12；開發環境另有 NVRTC，套件 nvidia-cuda-nvrtc-cu12，未打包） | NVIDIA 專有授權（可再散布元件） | ⚡ NVIDIA 顯示卡加速。使用者按下載才從 NVIDIA 發佈在 PyPI 的官方套件抓，只取出四個 DLL，這四個不在安裝檔裡（安裝檔只有第 1 節列的小載入器）；從 3.x 升級的電腦沿用原本已經裝好的檔案 |
| Whisper 語音模型（faster-whisper 轉換版，Systran 等） | MIT | 語音辨識模型 |
| Hy-MT3-1.8B（騰訊混元翻譯模型，GGUF） | Apache-2.0 | 🧠 AI 高品質離線翻譯 |
| Hy-MT3-7B（騰訊混元翻譯模型，GGUF Q4_K_M） | Apache-2.0 | 🧠 AI 離線翻譯・7B 高品質（NVIDIA 顯示卡，按了才下載） |
| llama.cpp（ggml-org 官方 Windows 版） | MIT | Hy-MT3 推論引擎 |
| Argos Translate 語言包（argos-net.com，衍生自 OPUS-MT） | CC-BY-4.0（原始 OPUS-MT 模型）；Argos Translate 為 MIT | 逐語言離線翻譯包。署名：Helsinki-NLP OPUS-MT、Argos Open Technologies |
| Kokoro-82M v1.0（hexgrad，ONNX int8 與 voices 檔，取自 kokoro-onnx） | Apache-2.0 | 🔊 念給對方聽的英文語音 |
| espeak-ng（`espeak-ng.dll` 與 `espeak-ng-data`，取自 PyPI espeakng-loader） | **GPL-3.0-or-later** | 英文轉音標，Kokoro 語音需要。以獨立 DLL 執行期載入、隨選下載，不與本程式一起散布。見第 4 節 |
| 國家教育研究院學術名詞（opendata.naer.edu.tw，129 個領域的英中對照 CSV） | 政府資料開放授權條款第 1 版 | 📖 辭典：加專有名詞時不連網查譯名。使用者按下載才從國教院的網站抓，在本機建成索引，不隨本程式散布。資料來源：國家教育研究院樂詞網 |
| whisper.cpp（ggml-org；Vulkan 版原生 DLL，取自 NuGet 的 Whisper.net.Runtime.Vulkan 1.9.1） | MIT（whisper.cpp 與 Whisper.net 皆為 MIT） | ⚡ 內顯語音辨識加速：用內顯或 AMD／Intel 顯示卡跑語音辨識。使用者按下載才從 nuget.org 抓，只取出五個原生 DLL，不隨本程式散布 |
| Whisper 語音模型（OpenAI；ggml 量化版 base／small，取自 Hugging Face ggerganov/whisper.cpp） | MIT | ⚡ 內顯語音辨識用的模型。使用者按下載才抓 |
| CC-CEDICT（MDBG，中英對照辭典） | CC BY-SA 4.0 | 📖 辭典：加專有名詞時不連網查中英對照。使用者按下載才從 mdbg.net 抓，在本機建成索引，不隨本程式散布。署名：CC-CEDICT 社群／MDBG |

## 3. 外部服務（使用者自己設定才會連線）

雲端語音辨識與翻譯（OpenAI 相容 API、Groq、Google 翻譯等）、本機 LM Studio／Ollama：依各服務自身的使用條款；
本程式不附帶任何服務金鑰。API 金鑰以 Windows DPAPI 加密存在本機設定檔（v3.22 起）。

## 4. 本程式的授權，以及跟上面元件的關係

譯活 EvoInterpreter 採用 GNU GPL 3.0（`LICENSE`），另外允許搭配 NVIDIA CUDA、Intel OpenMP 和 Intel oneMKL 程式庫使用（`LICENSE-EXCEPTION.md`）；這些程式庫維持各自的授權，不受 GPL 規範。

- **FFmpeg（PyAV 內附）是 LGPL-3.0-or-later**，以 DLL 動態連結，可自行替換（條文 `licenses\LGPL-3.0.txt`；原始碼與編譯設定：<https://github.com/PyAV-Org/pyav-ffmpeg> 8.1.3-1、<https://ffmpeg.org/releases/ffmpeg-8.1.3.tar.xz>）；**espeak-ng 是 GPL-3.0-or-later**，使用者按下載才取得：都可以跟 GPL-3.0 的程式一起使用。
- **NLLB-200（非商業授權）已在 v3.38.2 移除**：不再提供下載、不再用來翻譯；以前下載過的檔案只在使用者自己的電腦上，📦 離線包清單會標「已停止支援」並可刪除。
- **Microsoft Teams** 為 Microsoft 的商標；本程式與 Microsoft 無關，也不使用 Teams 官方標誌。
