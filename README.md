# Duologue

**Speak Mandarin. Your meeting hears English in your own voice.**

**Zero bots in the participant list. Zero cloud recordings. Catches 500 vs 5,000 and currency flips in 0 ms.**

Duologue is a local, MIT-licensed desktop interpreter for Mandarin–English meetings on **macOS (Apple Silicon)** and **Windows 11 (x64)**. Works with Zoom, Google Meet, Microsoft Teams, Tencent Meeting, Lark/Feishu, or any browser call — without inviting a third-party bot or handing your calls to a SaaS server.

Website: [duologue-meeting.vercel.app](https://duologue-meeting.vercel.app/) · [中文官网](https://duologue-meeting.vercel.app/zh/) · [Latest Release & SHA256SUMS](https://github.com/shanezchang/meeting-bridge/releases/latest)

## Why Duologue instead of commercial meeting translation bots

| | Duologue (MIT · BYOK) | Commercial Meeting Bot SaaS | Human Interpreter |
|---|---|---|---|
| **Meeting bot joins call?** | **Never** — runs locally via OS audio | Usually yes (visible in participant list) | Human joins call |
| **Voice identity** | **Auto-clones your voice live** or **15s permanent clone** | Generic robotic or fixed synthetic voice | Interpreter's voice |
| **Numbers / currency / negation guard** | **0 ms inline local check** (`⚠ Check: Numbers / Currency / Negation`) | None | Human recall |
| **Interrupted mid-sentence?** | **`Ctrl+Alt+X` / `Control+Option+X` instant flush** (stays unmuted) | Keeps talking over the client | Stops naturally |
| **Estimated cost (BYOK Gemini)** | **~$2.50/hr** two-way · **~$0.35/hr** subtitles-only | $30–$100+/month + usage caps | $80–$200+/hr |
| **Recordings & transcripts** | **Never saved to disk**; encrypted local glossary | Stored on vendor cloud by default | Confidential NDA |

## Screenshots

| Live session with 0 ms fact guard & interrupt | Calm idle workbench (EN / 中文 switchable) |
| --- | --- |
| ![Live](docs/screenshots/live.png) | ![Idle](docs/screenshots/idle.png) |

| 15-second personal voice cloning wizard | Dark floating overlay (last 3 captions) |
| --- | --- |
| ![Voice Clone](docs/screenshots/voice-clone.png) | ![Overlay](docs/screenshots/overlay.png) |

*Native renders with synthetic sample captions and devices. Supports instant **EN / 中文** interface switching in the top bar.*

## 60-Second Zero-Cable Try

You do **not** need a virtual audio cable or a live meeting to test Duologue:

1. Download the [latest release](https://github.com/shanezchang/meeting-bridge/releases/latest) (verify `SHA256SUMS`) or build from source below.
2. Open Duologue → click **Guide** (`引导`) → paste your [Google AI Studio Gemini API key](https://aistudio.google.com/apikey) (saved only to macOS Keychain or Windows Credential Manager).
3. Put on headphones and click **Speak 5s Mandarin → Hear English**. You hear your own Mandarin translated into English within seconds — no virtual driver required.
4. Ready for a call? Switch to **Subtitles** (`只看字幕`) for zero-driver English → Chinese live subtitles, or install BlackHole 2ch (macOS) / VB-CABLE (Windows) for full **Two-way** (`双向同传`) speech.

## Install

### Option 1 — Prebuilt binaries (fastest)

Download from [GitHub Releases](https://github.com/shanezchang/meeting-bridge/releases/latest) and verify `SHA256SUMS`:

- **macOS (Apple Silicon, macOS 14+)**: `Duologue-arm64.dmg` (drag `Duologue.app` to Applications; ad-hoc signed, not Apple notarized).
- **Windows 11 (x64)**: `Duologue-Windows-x64.zip` (unzip and run `Duologue.exe`; Windows Inno Setup recipe in `packaging/Duologue.iss`).

Package manager templates ready for release taps are in `packaging/homebrew/duologue.rb` (Homebrew Cask) and `packaging/winget/` (WinGet).

### Option 2 — Build from source (`uv`)

```sh
git clone https://github.com/shanezchang/meeting-bridge
cd meeting-bridge
# macOS (Apple Silicon, Xcode Command Line Tools + uv)
bash scripts/build-mac.command
# Windows 11 (x64, PowerShell + uv)
./scripts/build.ps1 -Install
```

Run the offline test suite (no mic, network, or paid API call required):

```sh
uv sync --locked --group build
uv run --locked --group build python -m unittest discover -s tests -v
```

## Core Capabilities (1.2.0)

- **Two outgoing translation engines**:
  - **Fast S2S (`极速同传`)**: Cleaned `gemini-4-live-translate` (~1.9s TTFA) with automatic real-time voice timbre mirroring or 8 locked preset voices.
  - **High-Precision (`高精精译`)**: Dedicated `gemini-transcribe-live-1` (1,000-term custom vocabulary + interim streaming) → `gemini-3.5-flash-lite` (shared cross-leg dialogue memory, filler removal, inline self-correction) → `gemini-3.8-flash-lite-tts` streaming audio.
- **Pure-Python Local Audio DSP (zero numpy/ONNX bloat)**: 24 kHz → 16 kHz anti-aliased decimation, 80 Hz high-pass filter, 256-point STFT Wiener spectral denoiser, multi-feature speech VAD that rejects keyboard/mouse clicks, speech-gated AGC, and pitch-preserving WSOLA tempo catch-up (`1.08x / 1.14x / 1.20x`) when outgoing audio queues past 3 seconds.
- **15-Second Permanent Personal Voice Cloning**: Built-in wizard using Google's official Voices API (`POST /v1beta/voices`, `store=True`, Paid Tier 1+). Records reference speech + Google's verbatim consent phrase in RAM only (zeroed immediately on submit/close), previews in headphones, and supports 1-click cloud deletion (`DELETE /v1beta/voices/{id}`). Auto-selects High-Precision mode.
- **0 ms Business-Critical Fact Verification**: Locally compares numbers/magnitudes (Arabic, Chinese numerals, English number words), currencies (`USD/CNY/EUR/GBP/HKD/JPY`), percentages, and strong negation polarity on every finalized caption, highlighting mismatches inline without delaying playback.
- **Pre-meeting Context & Shared Cross-Leg Memory**: One-line meeting context plus chronological shared memory across both speakers keeps product names, prices, and pronouns consistent when answering the other party's questions.
- **Instant Outgoing Interrupt & Global Shortcuts**:
  - `Ctrl+Alt+M` (Windows) / `Control+Option+M` (macOS): toggle outgoing mute (never touches meeting app mic).
  - `Ctrl+Alt+X` (Windows) / `Control+Option+X` (macOS): immediately flush queued & in-flight English speech when the other person interrupts, without muting or disconnecting.
- **Scene-Grouped Glossary & Windows ↔ macOS Encrypted Sync**: Organize up to 500 terms (100 active) by meeting group, toggle whole groups in one click, and export/import passphrase-encrypted `.dlg` bundles (PBKDF2-HMAC-SHA256 + Encrypt-then-MAC) across Windows and Mac.

## Audio Routing & Privacy Boundaries

- **Two-way wiring**: Set the meeting app's **microphone** to `BlackHole 2ch` (macOS) or `CABLE Output` (Windows). Keep both the OS default output and meeting **speaker** on physical headphones. Windows monitors all 3 default playback roles every 0.5s during a call (even while muted) and stops Duologue if output switches to VB-CABLE.
- **Browser capture**: macOS ScreenCaptureKit captures per app and Windows WASAPI captures per process tree — mute or close unrelated browser tabs so their audio is not sent to Gemini.
- **Data boundaries**: No Duologue account or backend server. Audio is streamed directly to Google Gemini only during an active call or explicitly confirmed preview/clone step. No recordings are written to disk; captions stay in memory (last 200 blocks); API keys stay in OS Keychain / Credential Manager.

## Project Layout

| Path | Purpose |
|---|---|
| `src/duologue/dsp.py` | Pure-Python STFT Wiener denoiser, multi-feature VAD, AGC, and pitch-preserving WSOLA tempo catch-up |
| `src/duologue/live.py`, `http_stream.py` | Dual-engine Gemini streaming (`fast` S2S + `smart` cascade), cross-leg dialogue memory, Voices API REST client |
| `src/duologue/verify.py` | Zero-latency local number, currency, percentage, and negation mismatch guard |
| `src/duologue/voice_clone.py`, `onboarding.py` | 15s personal voice cloning wizard & 60-second zero-cable Quick Start |
| `src/duologue/ui.py`, `overlay.py`, `i18n.py` | Bilingual (`EN / 中文`) Qt workbench, collapsible options drawer, floating overlay |
| `src/duologue/glossary.py`, `glossary_dialog.py` | Scene-grouped local encrypted glossary + cross-platform `.dlg` encrypted sync |
| `src/duologue/audio.py`, `mac_audio.py`, `native/macos/` | Windows WASAPI process-loopback & macOS ScreenCaptureKit / CoreAudio / Keychain bridge |
| `packaging/`, `docs/LAUNCH_PLAYBOOK.md` | PyInstaller spec, Homebrew Cask, WinGet manifests, Inno Setup script & release checklist |

## License

MIT © 2026 Shane Chang. Issues, feedback, and PRs are welcome on [GitHub](https://github.com/shanezchang/meeting-bridge).
