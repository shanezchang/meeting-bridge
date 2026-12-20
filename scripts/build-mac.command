#!/bin/bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
    printf '%s\n' 'Run this in a native terminal on an Apple Silicon Mac; Windows and Rosetta are not supported.' >&2
    exit 1
fi
if (( $(sw_vers -productVersion | cut -d. -f1) < 14 )); then
    printf '%s\n' 'macOS 14 or later is required.' >&2
    exit 1
fi
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
export MACOSX_DEPLOYMENT_TARGET=14.0
if ! xcode-select -p >/dev/null 2>&1; then
    printf '%s\n' 'Run xcode-select --install first, then try again.' >&2
    exit 1
fi
if ! command -v uv >/dev/null; then
    printf '%s\n' 'Install uv first (for example: brew install uv), then try again.' >&2
    exit 1
fi
stamp="$(date +%Y%m%d-%H%M%S)-$$"
work="$root/build/macos/$stamp"
dest="$root/dist/macos-$stamp"
mkdir -p "$work" "$dest"

printf '%s\n' 'Building Apple Silicon audio and keychain components…'
xcrun --sdk macosx clang -dynamiclib -arch arm64 -mmacosx-version-min=14.0 \
    -fobjc-arc -fblocks -O2 -Wall -Werror=implicit-function-declaration -Werror=return-type \
    -install_name @rpath/libDuologue.dylib \
    native/macos/Bridge.m native/macos/Capture.m native/macos/Devices.m native/macos/Secure.m \
    -framework Foundation -framework AppKit -framework Security -framework CoreGraphics \
    -framework CoreAudio -framework AudioToolbox -framework AVFoundation \
    -framework CoreMedia -framework ScreenCaptureKit \
    -o "$root/build/macos/libDuologue.dylib"

uv sync --locked --group build
uv run --locked --group build python -E -s -B -X utf8 -m unittest -v \
    tests.test_mac tests.test_dsp tests.test_verify tests.test_prefs \
    tests.test_live.SetupAndClauseTrackerTests tests.test_live.TestCalls tests.test_live.StreamTimingTests \
    tests.test_audition tests.test_hotkey tests.test_overlay tests.test_preflight \
    tests.test_voice_clone tests.test_onboarding
uv run --locked --group build python -I -B -X utf8 -m PyInstaller --workpath "$work" --distpath "$dest" "$root/packaging/Duologue.spec"
app="$dest/Duologue.app"
# Keep a stable designated requirement across rebuilds so macOS TCC grants and
# keychain trust survive app updates (ad-hoc default would pin the cdhash).
/usr/bin/codesign --force --deep --sign - --identifier dev.walle.yisheng \
    --requirements '=designated => identifier "dev.walle.yisheng"' "$app"
for binary in "$app/Contents/MacOS/Duologue" "$app/Contents/Frameworks/libDuologue.dylib"; do
    arch="$(xcrun lipo -archs "$binary")"
    printf '%s: %s\n' "$binary" "$arch"
    [[ "$arch" == arm64 ]]
done
/usr/bin/codesign --verify --deep --strict --verbose=2 "$app"
icon_name="$(/usr/bin/plutil -extract CFBundleIconFile raw "$app/Contents/Info.plist")"
[[ -f "$app/Contents/Resources/$icon_name" ]]
[[ "$(/usr/bin/plutil -extract CFBundleDisplayName raw "$app/Contents/Info.plist")" == Duologue ]]
version="$(uv version --short)"
[[ "$(/usr/bin/plutil -extract CFBundleShortVersionString raw "$app/Contents/Info.plist")" == "$version" ]]
[[ "$(/usr/bin/plutil -extract CFBundleVersion raw "$app/Contents/Info.plist")" == "$version" ]]
[[ -n "$(/usr/bin/plutil -extract NSHumanReadableCopyright raw "$app/Contents/Info.plist")" ]]
[[ "$(/usr/bin/plutil -extract LSApplicationCategoryType raw "$app/Contents/Info.plist")" == public.app-category.productivity ]]
QT_QPA_PLATFORM=offscreen "$app/Contents/MacOS/Duologue" --self-check

mkdir "$work/image" "$work/mount"
/usr/bin/ditto "$app" "$work/image/Duologue.app"
ln -s /Applications "$work/image/Applications"
dmg="$dest/Duologue-arm64.dmg"
/usr/bin/hdiutil create -quiet -volname 'Duologue' -srcfolder "$work/image" -format UDZO "$dmg"
/usr/bin/hdiutil verify "$dmg"
/usr/bin/hdiutil attach -readonly -nobrowse -mountpoint "$work/mount" "$dmg"
trap '/usr/bin/hdiutil detach "$work/mount"' EXIT
[[ "$(readlink "$work/mount/Applications")" == /Applications ]]
/usr/bin/codesign --verify --deep --strict "$work/mount/Duologue.app"
QT_QPA_PLATFORM=offscreen "$work/mount/Duologue.app/Contents/MacOS/Duologue" --self-check
/usr/bin/shasum -a 256 "$dmg"
printf 'Built: %s\n' "$dmg"
