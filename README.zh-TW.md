[English](README.md) | 繁體中文 | [ไทย](README.th.md) | [العربية](README.ar.md)

# 譯活 EvoInterpreter（EI）

**Windows 上的即時翻譯字幕：開會、看影片、聽直播，對方還在講就看到翻譯。**
英文⇄中文，加上日、韓、德、法、西、越、泰、阿拉伯等語言。語音在你的電腦上辨識；翻譯可以完全離線、走免費線上服務，或接你電腦上的本機大語言模型（LM Studio／Ollama）。

## 示範影片

約四分鐘看完怎麼用（以 4.0.5 版製作）。

https://github.com/user-attachments/assets/2add0ae0-2f79-45c8-88d4-fbd416389329

[看英文版影片](README.md#demo-video)。影片裡當例子的片段是 NASA Goddard 的 [NASA's Guide To Black Hole Safety](https://www.youtube.com/watch?v=aMTwtb3TVIk)。

---

## 主力功能

### 雙向即時翻譯
- **英 → 中**：Teams、Zoom、Google Meet、YouTube、線上課程的英文變成繁體（或簡體）中文字幕。
- **中 → 英**：來源選麥克風，你講中文，畫面出英文。
- **🔁 雙向對話**：系統音訊是對方、麥克風是你，兩邊往相反方向翻，在同一條時間軸上標示「對方／我」，有防回音（建議戴耳機）。
- 來源可以設「自動偵測」應付多語會議；原文和譯文可以一起顯示。

### 翻譯方式（隨時切換，翻譯中也能切）

| 方式 | 適合 | 需要 |
|---|---|---|
| **AI 離線翻譯**（Hy-MT3，在你的電腦上跑） | 重視隱私、沒網路、品質好 | 在 📦 清單下載一次（App 會問你，不會自己下載） |
| **免費線上**（Google、MyMemory） | 不用設定，馬上能用 | 網路 |
| **離線語言包**（Argos） | 較舊的電腦、單一語言組合 | 每個語言組合下載一次 |
| **本機大語言模型**（LM Studio／Ollama） | 用自己的模型、看得懂上下文 | 電腦上跑著模型 |
| 雲端 API（OpenAI、Gemini、Groq、DeepSeek、Mistral、自訂） | 已經有 API 金鑰 | API Key |

- **智慧自動**（預設）：挑這台電腦上最好用的；某個來源壞了會無縫換別的，字幕不會停。
- 免費的 Google 翻譯用的不是 Google 正式提供的介面，隨時可能被限制或停用；用「智慧自動」時會自動換別的來源。
- **專有名詞表**：人名、產品代號、術語的翻法，每種翻譯方式都會套用，也讓語音辨識更準。「📋 會前備詞」讀邀請、議程或簡報（.pptx、.docx、.xlsx、.ics、.eml），列出建議加入的詞。

### 本機語音辨識
- Whisper 在你的電腦上跑，**聲音不上傳**（除非你自己改用雲端辨識）。
- NVIDIA 顯卡（可選的加速包，約 594 MB）、內顯（可選的 Vulkan 加速包）或 CPU 都能用；第一次啟動會照你的硬體挑設定。加速包是你按了才下載。

### 會議工具
- **會議小幫手**：有人點你名或問你問題，那句會亮起來；「剛剛講了什麼」整理最近 5 分鐘；快速回話把你打的字翻成對方的語言。
- **會議助理與會議摘要**：用你設定好的 LLM（用雲端服務一定先問你）。
- **📓 生詞本**：會中聽到較難的英文字自動收集，附原句和本機辭典解釋；可以複習或匯出 CSV（Excel、Anki）。
- **開會自動開始**：Teams 開始用麥克風就自動開始翻譯（預設關）。
- **影片檔 → 雙語 .srt**：把影片拖到字幕視窗上。
- 說話者辨識、雙語逐字稿（`.srt`／`.ass`／`.docx`）、逐字稿搜尋、電影模式（透明字幕條）、可自訂快捷鍵、12 種介面語言。

---

## 安裝

1. 到 **[Releases](https://github.com/Ghost3995/evointerpreter/releases)** 下載 `EvoInterpreter-Setup-v*.exe`（約 200 MB）並執行。**這裡是唯一的官方下載處**，別的地方拿到的安裝檔不是我們做的。
2. 有 NVIDIA 顯卡：第一次開始翻譯時會問你要不要下載加速包；不下載也能用，只是改用 CPU。
3. 之後更新：有新版時程式會通知你，按一下就更新；設定、詞彙表和逐字稿都會保留。

**Windows 說「不明的發行者」怎麼辦**：安裝檔沒有買程式碼簽章憑證，所以 Windows 會顯示「Windows 已保護您的電腦」。先確認檔案沒有被換過：在 PowerShell 執行下面這行，結果要跟 Releases 頁面上那個檔案的 SHA-256 一樣，再按「其他資訊 → 仍要執行」。不一樣就不要執行。

```powershell
Get-FileHash .\EvoInterpreter-Setup-v*.exe -Algorithm SHA256
```

**從 3.x（Teams 即時翻譯字幕）升級**：直接執行 4.0 的安裝檔就會接手。安裝程式確認 4.0 開得起來才會移除 3.x；你的設定、詞彙表、逐字稿和下載過的模型都會沿用。

**4.x 之間更新**：新版在你的電腦上開不起來，或裝到一半失敗時，安裝程式會自動退回原本的版本，設定不受影響。

**移除**：Windows 設定 → 應用程式。移除只會刪掉程式，**下載的模型、設定和逐字稿會留著**；不要的話自己刪掉 `%LOCALAPPDATA%\EvoInterpreter`（從 3.x 升級的是 `%LOCALAPPDATA%\TeamsLiveTranslator`）和 `%USERPROFILE%\.cache\huggingface\hub` 裡名稱有 `faster-whisper` 的資料夾。

**系統需求**：Windows 10／11（64 位元）。只抓 Teams 或 🎯 鎖定某個程式的聲音，需要 Windows 11（或組建 20348 以上）；較舊的 Windows 10 可能不支援，請改用「系統音訊」。建議 16 GB 記憶體。有 NVIDIA 顯卡（4 GB 顯存以上）辨識更快；只有內顯也能用。

## 快速開始

1. 開啟程式，等它顯示準備好。第一次會下載語音模型，只下載一次（沒有 NVIDIA 顯卡約 150 MB，有的話約 1.6 GB），畫面上看得到進度。
2. 選**音訊來源**：系統音訊（最推薦：Teams、Zoom、Meet、瀏覽器都適用）、只抓 Teams、用 🎯 鎖定某個視窗、麥克風，或 🔁 雙向對話。Windows 不讓別的程式單獨擷取 Teams 會議的聲音，所以會議中有人講話時，同一個喇叭上其他程式的聲音也會一起收進來。要顯示 Teams 講者的名字，請在會議裡打開 Teams 的即時字幕；不必鎖定視窗。
3. 選**來源 → 目標語言**和翻譯方式。
4. 按 **▶ 開始翻譯**。

## 隱私

- 語音辨識在你的電腦上進行，除非你自己選雲端辨識，聲音不會上傳。
- 用 AI 離線翻譯、離線語言包或本機大語言模型時，文字也不會離開你的電腦。
- 用免費線上翻譯或雲端 API 時，辨識出的文字會送到那個服務。任何會把會議內容送到雲端做摘要的功能，每場會議都會先問你。
- 翻譯瀏覽器裡的 YouTube 影片時，程式會查頻道名稱：把影片網址送到 YouTube（oEmbed）。不想要的話，在設定關掉講者名稱擷取。
- 程式每天問一次 GitHub 有沒有新版（不會送出你的資料），可以在「設定 → 關於」關掉。
- 模型從 Hugging Face、GitHub、PyPI、NuGet 和辭典網站下載；跟任何下載一樣，那些網站會看到你的 IP 位址。
- 送到 GitHub 的回報是公開的。回報包裡有程式和 Windows 版本、處理器和顯示卡型號、使用次數、一串隨機的安裝代號，還有遮蔽過的紀錄；送出前按「預覽內容」可以全部看過。
- log 和回報問題的資料不含會議內容、視窗標題或金鑰；API 金鑰加密存放（Windows DPAPI）。

## 第三方元件與授權

本程式使用下列元件。完整清單（含版本與說明）在 [`app/THIRD_PARTY_NOTICES.md`](app/THIRD_PARTY_NOTICES.md)，安裝檔也附了一份。

| 元件 | 用途 | 授權 |
|---|---|---|
| Python | 執行環境 | PSF-2.0 |
| PySide6 (Qt for Python) | 使用者介面 | LGPL-3.0 |
| faster-whisper | 語音辨識 | MIT |
| CTranslate2 | Whisper／Argos 推論 | MIT |
| onnxruntime | 語音偵測、說話者聲紋、語音輸出 | MIT |
| numpy | 數值運算 | BSD-3-Clause |
| PyAudioWPatch (PortAudio) | 收音與播放 | Apache-2.0 |
| av (PyAV) | 讀影片檔的聲音 | BSD-3-Clause |
| psutil | 資源檢查 | BSD-3-Clause |
| NVIDIA cuBLAS / cuDNN | 顯卡加速（下載；安裝檔只有小小的 cuDNN 載入器） | NVIDIA proprietary |
| Intel OpenMP Runtime | CPU 多執行緒（CTranslate2 內附） | Intel End User License Agreement for Developer Tools |
| Intel oneMKL | CPU 運算（CTranslate2 內附） | Intel Simplified Software License |
| Whisper speech models | 語音辨識模型（下載） | MIT |
| Silero VAD | 語音偵測 | MIT |
| 3D-Speaker CAM++ | 說話者聲紋（安裝檔內附） | Apache-2.0 |
| Hy-MT3-1.8B | AI 離線翻譯（下載） | Apache-2.0 |
| llama.cpp | Hy-MT3 推論引擎（下載） | MIT |
| whisper.cpp | 內顯語音辨識（下載） | MIT |
| Argos Translate language packs | 離線語言包（下載） | CC-BY-4.0 |
| Kokoro-82M | 英文語音輸出（下載） | Apache-2.0 |
| espeak-ng | 語音輸出的音標（下載） | GPL-3.0-or-later |
| CC-CEDICT | 本機辭典（下載） | CC BY-SA 4.0 |
| SCOWL | 英文字表 | Permissive (keep copyright notice) |

## 授權

Copyright (C) 2026 Ghost3995

譯活 EvoInterpreter 是自由軟體，採用 [GNU GPL 3.0](LICENSE)，另外允許搭配 NVIDIA CUDA、Intel OpenMP 和 Intel oneMKL 程式庫使用（[`LICENSE-EXCEPTION.md`](LICENSE-EXCEPTION.md)）。本程式不提供任何保證。Microsoft Teams 是 Microsoft 的商標；本程式與 Microsoft 無關。

## 贊助

喜歡的話可以贊助開發：[PayPal](https://www.paypal.me/Ghost3995)、[Ko-fi](https://ko-fi.com/ghost3995)，或在「設定 → 關於」用街口、支付寶掃碼。不贊助功能也完全一樣。

## 開發者

從原始碼執行（需要 Python 3.11 與 [uv](https://github.com/astral-sh/uv)）：

```powershell
uv venv --python 3.11 .venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

只抓 Teams 或某個程式的聲音，還需要一個錄音小程式，用 .NET 8 SDK 建置一次：

```powershell
dotnet publish audio_helper\TeamsAudioCapture.csproj -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -o audio_helper\publish_standalone
```

- 架構、打包流程與注意事項：[`CLAUDE.md`](CLAUDE.md)（英文）。
- 測試：`tests\run_all.py`。
- 打包：先建置錄音小程式，並需要 Inno Setup 6 和 Visual Studio Build Tools（C++）。`installer\build_release.ps1`（只改 `app\` 時加 `-PatchOnly` 產出 QuickUpdate）。
