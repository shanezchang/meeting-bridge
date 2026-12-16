# Duologue

Duologue is a local desktop meeting interpreter for Mandarin–English meetings on macOS (Apple Silicon) and Windows. It starts idle, never joins the meeting as a bot, and has no server of its own.

- **Subtitles** — the other side speaks English; you read Simplified Chinese subtitles in a small always-on-top window.
- **Two-way interpretation** — you speak Mandarin; your voice is translated into English speech and routed into the meeting through a virtual audio cable (BlackHole 2ch on macOS, VB-CABLE on Windows), while the other side hears the translation.

Website: [duologue-meeting.vercel.app](https://duologue-meeting.vercel.app/) · [中文](https://duologue-meeting.vercel.app/zh/)

Audio is processed only while you explicitly start a session: the selected meeting application (or browser) is captured per application on macOS via ScreenCaptureKit and per audio session on Windows via WASAPI, optionally together with a physical microphone. Nothing is recorded, and no meeting bot or account is involved.

## Screenshots

| Idle | Live |
| --- | --- |
| ![Idle](docs/screenshots/idle.png) | ![Live](docs/screenshots/live.png) |

*Offscreen renders of the UI with sample device data and sample captions.*

[Download Duologue 1.0.2](https://github.com/shanezchang/meeting-bridge/releases/tag/v1.0.2) for Apple Silicon or Windows x64. The release includes SHA-256 checksums for both downloads.

## Requirements

- macOS 14 or later on Apple Silicon, or Windows 11 (x64).
- A Gemini API key with access to the `gemini-4-live-translate` model (Gemini Live API).
- A physical microphone and headphones for two-way interpretation.
- A virtual audio device for two-way interpretation:
  - macOS: [BlackHole 2ch](https://existential.audio/blackhole/)
  - Windows: [VB-CABLE](https://vb-audio.com/Cable/)
- For building from source: `uv` (it installs the pinned Python 3.13.14 from `.python-version` and syncs `uv.lock`), and Xcode Command Line Tools on macOS.

## Build

### macOS (Apple Silicon)

```sh
bash scripts/build-mac.command
```

Runs the native unit tests, builds `libDuologue.dylib` (CoreAudio, ScreenCaptureKit, Keychain) and packages `Duologue.app` with PyInstaller. The script checks the app’s ad hoc signature, Info.plist and icon, runs the offline self-check and separately verifies `dist/macos-<stamp>/Duologue-arm64.dmg` with `hdiutil verify`.

### Windows (x64)

```powershell
./scripts/build.ps1             # build only
./scripts/build.ps1 -Install    # build and add a Desktop shortcut
```

Output: `dist/<stamp>/Duologue/Duologue.exe`. Building locally or in CI requires no Gemini API key. You only need one to start a live session.

Both build scripts run `uv sync --locked --group build` first, so the environment comes from `pyproject.toml`, the pinned Python in `.python-version` and the committed `uv.lock`.

### Tests

```sh
uv sync --locked --group build
uv run --locked python -m unittest -v tests.test_mac tests.test_live.TestCalls
```

Other test modules: `tests.test_ui`, `tests.test_glossary`, `tests.test_audio` (Windows only). The macOS native tests need `build/macos/libDuologue.dylib`, which `scripts/build-mac.command` compiles first.

## Setup and use

1. While idle, click **设置密钥** (Set key) to save your Gemini API key in the macOS login Keychain or Windows Credential Manager. If you already have a saved key, Duologue reuses it without displaying it.
2. Choose a mode:
   - **只看字幕** (Subtitles only): capture the selected meeting application and show Chinese subtitles for English speech. No microphone, virtual cable, or BlackHole/VB-CABLE is required.
   - **双向同传** (Two-way): choose a physical microphone and the virtual cable for English speech: `BlackHole 2ch` on Mac or `CABLE Input` on Windows.
3. Choose the meeting application:
   - macOS uses per-application ScreenCaptureKit capture. Grant **Screen & System Audio Recording** when prompted (restart the app after changing the setting), and **Microphone** for two-way mode.
   - Windows enumerates per-process WASAPI sessions; select the meeting app that is actually playing audio.
   - Browser capture isn’t limited to one tab. Close or mute other tabs first; their audio may also be sent to Gemini.
4. For two-way calls, set the meeting **microphone** to `BlackHole 2ch` (Mac) or `CABLE Output` (Windows). Set both the system default output and the meeting **speaker** to physical headphones. Keep alerts off the virtual cable. For subtitles only, mute yourself in the meeting app.
5. Click **开始同传** / **开始字幕**. Everything runs locally except the audio/subtitle stream sent to the Gemini Live API.

**If playback switches to the cable, mute yourself in the meeting app immediately.** Stopping Duologue cannot prevent other apps from sending audio directly into the meeting through the cable.

On Windows, Duologue checks the default playback devices before starting two-way interpretation and periodically throughout the call, even while muted. If any default uses VB-CABLE or cannot be verified, Duologue blocks or stops interpretation and prompts you to mute in the meeting app.

### Glossary

The **术语库** (glossary) editor stores personal names, product names and preferred translations (for example `起订量 ↔ MOQ`). Up to 500 entries can be saved, up to 100 active at once (3000 characters total). Active entries are sent to Gemini with the session as transcription vocabulary and translation hints. The file is encrypted at rest: AES-256-CBC + HMAC-SHA256 with keys in the login Keychain on macOS, DPAPI on Windows.

### Upgrading from 译声

Quit the old app before opening the new one.

- **Windows:** launch `Duologue.exe` instead of `Yisheng.exe`. On first launch, Duologue validates and copies the encrypted `%LOCALAPPDATA%\MeetingBridge\glossary.dat` only if `%LOCALAPPDATA%\Duologue\glossary.dat` does not exist. It leaves the original file intact and never overwrites an existing glossary.
- **Mac:** open `Duologue.app`, not `译声.app`. They are separate bundles but use the same Keychain service (`dev.walle.yisheng`). macOS may ask you to authorize Keychain access, screen recording or microphone access again.

## Privacy and security

- No meeting bot, account or backend service; Duologue talks only to the Gemini Live API.
- Starts idle and captures nothing until the user starts a session. Only the explicitly selected application/process is captured, never system loopback; a session runs until stopped or the captured app exits.
- API key and glossary keys are stored in the OS keychain/credential store; raw transport errors are never shown or saved, so URLs and keys cannot leak into the UI.
- Audio is not recorded; transcripts stay only in the window (last 200 blocks).
- The glossary file is encrypted for the current OS user.

## Project layout

| Path | Purpose |
| --- | --- |
| `src/duologue/` | Python package — `main.py` entry point and controller, `ui.py` Qt Widgets window, `live.py` Gemini Live Translate sessions, `mac_audio.py` / `mac_native.py` / `audio.py` audio backends, `glossary.py` / `glossary_dialog.py` glossary |
| `src/duologue/samples/` | Synthetic demo audio and sample transcript |
| `native/macos/` | Objective-C bridge: ScreenCaptureKit capture, CoreAudio HAL/AudioQueue, Keychain, AES/HMAC envelope |
| `packaging/Duologue.spec` | PyInstaller bundle definition for macOS and Windows |
| `scripts/` | `build-mac.command`, `build.ps1`, `make-icons.py` |
| `tests/` | unittest suite (UI, Gemini session logic, glossary, macOS and Windows audio) |
| `assets/` | App icon sources and generated icns/ico/png |
| `docs/` | `DESIGN.md`, `PRODUCT.md` and UI screenshots |
| `site/` | English and Chinese project website (static, deployed on Vercel) |
| `pyproject.toml`, `uv.lock`, `.python-version` | uv project metadata, lockfile and pinned Python version |

## Known limitations

- `Duologue.app` inside the DMG is signed ad hoc and has not been notarized by Apple. Gatekeeper may block it. Check the DMG’s SHA-256 separately against `SHA256SUMS` on the release page.
- The interface copy is currently Chinese (the tool is built around Mandarin–English meetings).
- Two-way interpretation depends on the meeting app accepting `BlackHole 2ch` / `CABLE Output` as its microphone.
- Gemini Live Translate requires a funded API key; model availability may vary by region or account.

## License

MIT — see [LICENSE](LICENSE).
