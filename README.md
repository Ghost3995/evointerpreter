English | [繁體中文](README.zh-TW.md) | [ไทย](README.th.md) | [العربية](README.ar.md)

# EvoInterpreter (EI)

**Real-time translated subtitles for Windows: meetings, videos and live streams, translated while people are still talking.**
English ⇄ Chinese plus Japanese, Korean, German, French, Spanish, Vietnamese, Thai, Arabic and more. Speech is recognized on your own PC; translation can run fully offline, through free online services, or through a local LLM (LM Studio / Ollama).

**譯活**：Windows 上的即時翻譯字幕。開會、看影片、聽直播，對方還在講就看到翻譯。[繁體中文說明在這裡](README.zh-TW.md)。

**ภาษาไทย**: คำบรรยายแปลสดสำหรับ Windows ใช้ได้ทั้งการประชุม วิดีโอ และไลฟ์ [อ่านคำอธิบายภาษาไทย](README.th.md)

<p dir="rtl"><strong>العربية</strong>: ترجمة فورية على الشاشة لنظام Windows في الاجتماعات ومقاطع الفيديو والبث المباشر. <a href="README.ar.md">اقرأ الشرح بالعربية</a></p>

## Demo video

How to use the app, in just under 5 minutes (made with version 4.0.5).

https://github.com/user-attachments/assets/ea7a1200-9f75-4a2a-b918-fc906c7492c4

[Watch the Chinese version](README.zh-TW.md#%E7%A4%BA%E7%AF%84%E5%BD%B1%E7%89%87). The clip used as an example inside the video is [NASA's Guide To Black Hole Safety](https://www.youtube.com/watch?v=aMTwtb3TVIk) by NASA Goddard.

---

## Main features

### Two-way live translation
- **English → Chinese** for Teams, Zoom, Google Meet, YouTube and courses (Traditional or Simplified Chinese).
- **Chinese → English** with the microphone as the source: you speak Chinese, the screen shows English.
- **Two-way conversation**: system audio is the other side, the microphone is you; both are translated in opposite directions on one timeline, labelled and colour-coded, with echo protection (headphones recommended).
- The source can be set to auto-detect for mixed-language meetings; the original and the translation can be shown together.

### Translation engines (switch at any time, even while translating)

| Engine | Good for | Needs |
|---|---|---|
| **AI offline translation** (Hy-MT3, on your PC) | Privacy, no network, good quality | A one-time download from the 📦 list (the app asks; nothing is downloaded by itself) |
| **Free online** (Google, MyMemory) | Getting started with no setup | Internet |
| **Offline language packs** (Argos) | Older PCs, single language pairs | A one-time download per pair |
| **Local LLM** (LM Studio / Ollama) | Your own model, context-aware | A model running on your PC |
| Cloud APIs (OpenAI, Gemini, Groq, DeepSeek, Mistral, custom) | You already have an API key | API key |

- **Smart auto** (default) picks what works best on this PC and switches seamlessly when a source fails, without stopping the subtitles.
- The free Google translation uses an interface that Google does not officially offer, so it can be limited or stop at any time. Smart auto then moves on to another source.
- **Glossary**: your own names, product codes and terms are used by every engine and also help speech recognition. "📋 Meeting prep terms" reads an invite, agenda or slides (.pptx, .docx, .xlsx, .ics, .eml) and suggests terms to add.

### Speech recognition on your PC
- Whisper runs locally; **audio is not uploaded** (unless you choose cloud speech recognition yourself).
- NVIDIA GPU (optional acceleration pack, about 594 MB), integrated GPU (optional Vulkan pack) or CPU; the first start picks settings for your hardware. Packs are downloaded only when you click.

### Meeting tools
- **Meeting helper**: a sentence that names you or asks you a question is highlighted; "🗒 What did I miss" summarizes the last 5 minutes; a quick-reply box translates what you type.
- **Meeting assistant and summary** with an LLM you configured (cloud services always ask first).
- **📓 Vocabulary book**: harder English words heard in a meeting are collected with their sentence, with meanings from local dictionaries; review them or export to CSV (Excel, Anki).
- **Auto-start** when Teams starts using the microphone (off by default).
- **Video files → bilingual .srt**: drop a video on the subtitle window.
- Speaker identification, bilingual transcripts (`.srt` / `.ass` / `.docx`), transcript search, cinema mode (a transparent subtitle strip), customizable hotkeys, 12 UI languages.

---

## Install

1. Download `EvoInterpreter-Setup-v*.exe` (about 200 MB) from **[Releases](https://github.com/Ghost3995/evointerpreter/releases)** and run it. **This is the only official download place**; installers from anywhere else are not ours.
2. With an NVIDIA GPU: the first time you start translating, the app asks whether to download the acceleration pack. Without it the app still works, on the CPU.
3. Later updates: the app tells you when there is a new version and updates with one click. Settings, glossary and transcripts are kept.

**If Windows says "Unknown publisher"**: the installer has no code-signing certificate, so Windows shows "Windows protected your PC". First make sure the file was not altered: run the line below in PowerShell; the result must match the SHA-256 shown for that file on the Releases page. Then choose "More info → Run anyway". If it does not match, do not run it.

```powershell
Get-FileHash .\EvoInterpreter-Setup-v*.exe -Algorithm SHA256
```

**Upgrading from 3.x (Teams Live Translator)**: just run the 4.0 installer. It removes 3.x only after it has checked that 4.0 starts; your settings, glossary, transcripts and downloaded models carry over.

**Updating within 4.x**: if the new version does not start on your PC, or the installation fails part-way, the installer goes back to the version you had. Your settings are not affected.

**Uninstall**: Windows Settings → Apps. This removes the program only; **downloaded models, settings and transcripts stay**. To remove those too, delete `%LOCALAPPDATA%\EvoInterpreter` (`%LOCALAPPDATA%\TeamsLiveTranslator` if you upgraded from 3.x) and the folders with `faster-whisper` in their name under `%USERPROFILE%\.cache\huggingface\hub`.

**Requirements**: Windows 10 / 11 (64-bit). Capturing only Teams, or one program locked with 🎯, needs Windows 11 (or build 20348 and later); older Windows 10 may not support it, so use system audio there. 16 GB RAM recommended. An NVIDIA GPU (4 GB VRAM or more) makes recognition faster; integrated graphics also work.

## Quick start

1. Open the app and wait until it says it is ready. The first start downloads the speech model once (about 150 MB without an NVIDIA GPU, 1.6 GB with one); the progress is shown.
2. Pick the **audio source**: system audio (recommended: Teams, Zoom, Meet and browsers), Teams only, a window you lock with 🎯, your microphone, or 🔁 two-way conversation. Windows does not let other programs capture Teams meeting audio on its own, so while someone speaks in a meeting, other programs playing on the same speaker are captured too. To see Teams speaker names, turn on live captions in the Teams meeting; you do not need to lock the window.
3. Pick **source → target language** and the translation engine.
4. Press **▶ Start**.

## Privacy

- Speech recognition runs on your PC; audio is not uploaded unless you choose cloud recognition.
- With AI offline translation, offline packs or a local LLM, the text never leaves your PC either.
- With free online translation or a cloud API, the recognized text is sent to that service. Anything that sends meeting text to the cloud for summaries asks first, every meeting.
- When you translate a YouTube video in a browser, the app looks up the channel name: it sends the video's address to YouTube (oEmbed). Turn off speaker-name capture in Settings to stop this.
- Once a day the app asks GitHub whether there is a new version (nothing about you is sent). You can turn this off in Settings → About.
- Models are downloaded from Hugging Face, GitHub, PyPI, NuGet and the dictionary sites; those sites see your IP address, as with any download.
- Issue reports are public on GitHub. The report package contains app and Windows versions, CPU and GPU model, usage counts, a random install ID, and masked logs; "Preview" shows all of it before you send anything.
- Logs and issue reports never contain meeting text, window titles or keys; API keys are stored encrypted (Windows DPAPI).

## Third-party components

The app is built on these components. The full list, with versions and notes, is in [`app/THIRD_PARTY_NOTICES.md`](app/THIRD_PARTY_NOTICES.md) (also shipped with the installer).

| Component | Purpose | License |
|---|---|---|
| Python | Runtime | PSF-2.0 |
| PySide6 (Qt for Python) | User interface | LGPL-3.0 |
| faster-whisper | Speech recognition | MIT |
| CTranslate2 | Whisper / Argos inference | MIT |
| onnxruntime | Voice activity, speaker voiceprints, speech output | MIT |
| numpy | Numerics | BSD-3-Clause |
| PyAudioWPatch (PortAudio) | Audio capture and playback | Apache-2.0 |
| av (PyAV) | Video file audio | BSD-3-Clause |
| psutil | Resource check | BSD-3-Clause |
| NVIDIA cuBLAS / cuDNN | GPU acceleration (download; the installer has only a small cuDNN loader) | NVIDIA proprietary |
| Intel OpenMP Runtime | CPU threads (inside CTranslate2) | Intel End User License Agreement for Developer Tools |
| Intel oneMKL | CPU computing (inside CTranslate2) | Intel Simplified Software License |
| Whisper speech models | Speech recognition model (download) | MIT |
| Silero VAD | Voice activity detection | MIT |
| 3D-Speaker CAM++ | Speaker voiceprints (included) | Apache-2.0 |
| Hy-MT3-1.8B | AI offline translation (download) | Apache-2.0 |
| llama.cpp | Hy-MT3 inference engine (download) | MIT |
| whisper.cpp | Integrated-GPU speech recognition (download) | MIT |
| Argos Translate language packs | Offline language packs (download) | CC-BY-4.0 |
| Kokoro-82M | English speech output (download) | Apache-2.0 |
| espeak-ng | Phonemes for speech output (download) | GPL-3.0-or-later |
| CC-CEDICT | Local dictionary (download) | CC BY-SA 4.0 |
| SCOWL | English word lists | Permissive (keep copyright notice) |

## License

Copyright (C) 2026 Ghost3995

EvoInterpreter is free software under the [GNU GPL 3.0](LICENSE), with an additional permission to use it together with the NVIDIA CUDA, Intel OpenMP and Intel oneMKL libraries ([`LICENSE-EXCEPTION.md`](LICENSE-EXCEPTION.md)). It comes with no warranty. Microsoft Teams is a trademark of Microsoft; this project is not affiliated with Microsoft.

## Support the project

If you like it, you can support development through [PayPal](https://www.paypal.me/Ghost3995) or [Ko-fi](https://ko-fi.com/ghost3995), or scan the JKoPay / Alipay codes under Settings → About. Every feature works the same without a donation.

## For developers

Run from source (Python 3.11 and [uv](https://github.com/astral-sh/uv)):

```powershell
uv venv --python 3.11 .venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Capturing only Teams or one program also needs the small audio helper. Build it once with the .NET 8 SDK:

```powershell
dotnet publish audio_helper\TeamsAudioCapture.csproj -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -o audio_helper\publish_standalone
```

- Architecture, packaging and pitfalls: [`CLAUDE.md`](CLAUDE.md).
- Tests: `tests\run_all.py`.
- Packaging: build the audio helper first; needs Inno Setup 6 and Visual Studio Build Tools (C++). `installer\build_release.ps1` (`-PatchOnly` builds a QuickUpdate when only `app\` changed).
