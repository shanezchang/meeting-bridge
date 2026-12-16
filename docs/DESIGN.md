---
name: duologue
archetype: high-density-workbench
---

# Duologue — personal meeting control window for macOS and Windows

An always-on-top caption window: connection controls sit above while idle, and during a call the transcript takes the room. It keeps the native title bar, system scaling and keyboard navigation. Start/stop is pinned to the bottom and is the only high-emphasis action in the window.

## Brand

- Name: **Duologue** (a conversation between two people). The interface copy is currently Chinese (the tool is built around Mandarin–English meetings).
- Mark: two staggered subtitle lines (short on top, long below), deep teal `#00675D` + ink `#172629`. The app icon is the same mark on a paper rounded square; `assets/icon.svg` is the source and `scripts/make-icons.py` generates `icon.icns` / `icon.ico` / `icon.png`.
- Top-bar lockup: 22 px single-colour mark + Duologue (18 px bold); the empty transcript shows the same mark as a 12% watermark in the top-left.
- No emoji or system symbols as brand marks; macOS applies the icon mask and appearance variants.

## Semantic colors

The Qt values are chosen at system startup from a contrast-calibrated palette, light or dark. macOS uses the local PingFang SC; the key field is only shown while idle, its input is always empty and never echoes the stored value. Virtual-device and permission instructions must match the current operating system.

| Role | Light | Dark |
| --- | --- | --- |
| Canvas / reading surface / control fill | `#F4F6F7` / `#FFFFFF` / `#E6ECEF` | `#151C20` / `#1E282D` / `#29383C` |
| Text / secondary / muted | `#172629` / `#40565A` / `#53686D` | `#EEF5F5` / `#C5D3D4` / `#9FB6B8` |
| Rule / danger | `#D1DDDE` / `#A03225` | `#3A4B4F` / `#FFAB98` |
| Accent / hover / on-accent | `#00675D` / `#00584F` / `#FFFFFF` | `#72DECD` / `#91EBDD` / `#072F2C` |

Body text on canvas ≥ 14:1, notes on control fill ≥ 4.9:1, primary button text ≥ 6.7:1. State is always also carried by Chinese text, never by colour alone for direction or mute.

## Reading and interaction

- Microsoft YaHei UI locally, falling back to Source Han Sans CN / Noto Sans SC; controls 14 px, notes 12–13 px; direction label first, Chinese ~20 px, English ~15 px. Numerals use tabular figures. Everything scales with system DPI.
- 16 px outer margin, 8 px control spacing, 1 px rules, 6–8 px radii. Device names must not stretch the window; captions wrap, select and scroll, and reviewing history does not snap back to the bottom.
- Idle never captures; the process must be chosen by hand. Missing devices, errors and synthetic samples are explained in place, not in dialogs. High-frequency actions, caption updates and mute have no animation; native pressed feedback and clear focus remain, respecting reduced-motion preferences.
- Rejected: neon gradients, glass caption surfaces, decorative shadows and card walls, meaningless waveforms, and external fonts; sample audio is never presented as a live call.
