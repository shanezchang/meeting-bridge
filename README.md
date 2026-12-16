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

Prebuilt installers are attached to [GitHub Releases](https://github.com/shanezchang/meeting-bridge/releases/latest).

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

Runs the native unit tests, builds `libDuologue.dylib` (CoreAudio, ScreenCaptureKit, Keychain), packages `Duologue.app` with PyInstaller, verifies the signature, Info.plist and icon, runs the offline self-check, and writes `dist/macos-<stamp>/Duologue-arm64.dmg`.

### Windows (x64)

```powershell
./scripts/build.ps1             # build only
./scripts/build.ps1 -Install    # build and add a Desktop shortcut
```

Output: `dist/<stamp>/Duologue/Duologue.exe`. In CI, pass `-AllowMissingCredential` when no Gemini credential exists on the runner.

Both build scripts run `uv sync --locked --group build` first, so the environment comes from `pyproject.toml`, the pinned Python in `.python-version` and the committed `uv.lock`.

### Tests

```sh
uv sync --locked --group build
uv run --locked python -m unittest -v tests.test_mac tests.test_live.TestCalls
```

Other test modules: `tests.test_ui`, `tests.test_glossary`, `tests.test_audio` (Windows only). The macOS native tests need `build/macos/libDuologue.dylib`, which `scripts/build-mac.command` compiles first.

## Setup and use

1. Launch Duologue and click **设置密钥** (Set key) to store your Gemini API key. On macOS the key lives in the login Keychain; on Windows in the current user's Credential Manager (`api:gemini-sokuji`). The key is never displayed again and is not written to logs.
2. Choose a mode:
   - **只看字幕** (Subtitles only): capture the selected meeting application and show Chinese subtitles for English speech. No microphone, virtual cable, or BlackHole/VB-CABLE is required.
   - **双向同传** (Two-way): choose a physical microphone and the virtual cable. The English translation of your Mandarin is played into the cable.
3. Choose the meeting application:
   - macOS uses per-application ScreenCaptureKit capture. Grant **Screen & System Audio Recording** when prompted (restart the app after changing the setting), and **Microphone** for two-way mode.
   - Windows enumerates per-process WASAPI sessions; select the meeting app that is actually playing audio.
4. In the meeting app set the **microphone** to `BlackHole 2ch` (Windows: `CABLE Output`) and the **speaker** to your headphones. Keep the system default output and alert sound on a physical device; in subtitles-only mode, mute your microphone in the meeting app.
5. Click **开始同传** / **开始字幕**. Everything runs locally except the audio/subtitle stream sent to the Gemini Live API.

### Glossary

The **术语库** (glossary) editor stores personal names, product names and preferred translations (for example `起订量 ↔ MOQ`). Up to 500 entries can be saved, up to 100 active at once (3000 characters total). Active entries are sent to Gemini with the session as transcription vocabulary and translation hints. The file is encrypted at rest: AES-256-CBC + HMAC-SHA256 with keys in the login Keychain on macOS, DPAPI on Windows.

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

- macOS builds are arm64 only and are ad-hoc signed by the local build (not notarized). Builds distributed to other Macs need a Developer ID signature and notarization; otherwise macOS will refuse to open them.
- The interface copy is currently Chinese (the tool is built around Mandarin–English meetings).
- Two-way interpretation depends on the meeting app accepting `BlackHole 2ch` / `CABLE Output` as its microphone; browsers are captured as one application/process and may include audio from other tabs.
- Gemini Live Translate requires a funded API key; model availability may vary by region or account.

## License

MIT — see [LICENSE](LICENSE).
