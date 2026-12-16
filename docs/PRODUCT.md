# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Static HTML, CSS and a small ES module; no framework, no build step. Deployed as a static Vercel project with root directory `site/`.

## Users

People in Mandarin–English meetings — mainly Mandarin speakers who need to follow English speakers and be understood in English. The public website serves developers, meeting-heavy professionals, and peers evaluating the open-source project.

## Product Purpose

Duologue is a local desktop meeting interpreter for macOS (Apple Silicon) and Windows. It shows Simplified Chinese subtitles for the other side's English and, in two-way mode, plays an English translation of the user's Mandarin into the meeting through a virtual audio cable. The website introduces the product, explains how it works and its limits, and links to the source and release downloads.

## Positioning

A desktop interpreter, not a meeting bot: separate Gemini Live Translate sessions, per-application or per-process capture, a locally encrypted glossary and no saved recordings. Preflight checks are opt-in. The voice preview sends a short microphone sample to Gemini only after confirmation and plays the English translation through headphones. It uses Gemini’s default instant voice replication, not a saved voice profile.

## Operating Context

Users install a local app, store a Gemini API key in the OS keychain/credential store, pick a meeting application, a microphone and a virtual audio device, then start a session during a call. Two-way mode routes translated speech into the meeting's microphone input (BlackHole 2ch on macOS, VB-CABLE on Windows).

## Capabilities and Constraints

- macOS 14 or later on Apple Silicon; Windows 11 (x64).
- Requires a Gemini API key with access to `gemini-4-live-translate`.
- Two-way interpretation requires a physical microphone, headphones and a virtual audio device; subtitles-only mode requires neither a microphone nor a virtual audio device.
- macOS builds are ad-hoc signed and not notarized; distribution to other Macs needs Developer ID signing and notarization.
- The app interface copy is Chinese; repository documentation and the English website are in English, with a Chinese site at `/zh/`.
- MIT license. Current release: v1.1.0 (first public release v1.0.0).

## Brand Commitments

- Name: Duologue. Mark: two staggered subtitle bars (short on top, long below). Palette from `docs/DESIGN.md`: paper `#F4F6F7`, ink `#172629`, deep teal `#00675D`, with the dark palette for the closing download section.
- Public site origin: `https://duologue-meeting.vercel.app`
- Source: `https://github.com/shanezchang/meeting-bridge`

## Evidence on Hand

- Real Qt window screenshots rendered offscreen with synthetic device data and captions: `docs/screenshots/idle.png`, `docs/screenshots/live.png`.
- GitHub release v1.1.0 assets: `Duologue-arm64.dmg`, `Duologue-Windows-x64.zip`, `SHA256SUMS`.
- No user testimonials, usage numbers or benchmarks exist; do not invent them.

## Product Principles

- Show the real mechanism — two routes, per-app capture, virtual cable — instead of claims.
- State limits plainly: notarization gap, Chinese UI copy, Gemini API key, virtual audio driver.
- Quiet, editorial presentation consistent with the app's `docs/DESIGN.md`.

## Accessibility & Inclusion

- Body and placeholder text ≥ 4.5:1 contrast, visible keyboard focus, responsive down to narrow mobile widths, and reduced-motion respected.
