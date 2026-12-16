#!/bin/bash
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
cd "$root"
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
    printf '%s\n' '请在 Apple 芯片 Mac 的原生终端运行，不支持 Windows 或 Rosetta。' >&2
    exit 1
fi
if (( $(sw_vers -productVersion | cut -d. -f1) < 14 )); then
    printf '%s\n' '需要 macOS 14 或更高版本。' >&2
    exit 1
fi
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
export MACOSX_DEPLOYMENT_TARGET=14.0
if ! xcode-select -p >/dev/null 2>&1; then
    printf '%s\n' '请先在终端运行 xcode-select --install，安装苹果命令行工具后重试。' >&2
    exit 1
fi
if ! command -v uv >/dev/null; then
    printf '%s\n' '请先安装 uv（如已装 Homebrew，可运行 brew install uv），然后重试。' >&2
    exit 1
fi
stamp="$(date +%Y%m%d-%H%M%S)-$$"
work="$root/build/macos/$stamp"
dest="$root/dist/macos-$stamp"
mkdir -p "$work" "$dest"

printf '%s\n' '编译 Apple Silicon 音频与钥匙串组件…'
xcrun --sdk macosx clang -dynamiclib -arch arm64 -mmacosx-version-min=14.0 \
    -fobjc-arc -fblocks -O2 -Wall -Werror=implicit-function-declaration -Werror=return-type \
    -install_name @rpath/libDuologue.dylib \
    macos/Bridge.m macos/Capture.m macos/Devices.m macos/Secure.m \
    -framework Foundation -framework AppKit -framework Security -framework CoreGraphics \
    -framework CoreAudio -framework AudioToolbox -framework AVFoundation \
    -framework CoreMedia -framework ScreenCaptureKit \
    -o "$root/build/macos/libDuologue.dylib"

run=(uv run --no-config --isolated --no-project --python 3.13.14 --default-index https://pypi.org/simple
     --with-requirements "$root/requirements.txt" --with pyinstaller==6.22.3 --with pyinstaller-hooks-contrib==2026.11)
"${run[@]}" python -E -s -B -X utf8 -m unittest -v test_mac test_live.TestCalls
"${run[@]}" python -I -B -X utf8 -m PyInstaller --workpath "$work" --distpath "$dest" "$root/Duologue.spec"
app="$dest/Duologue.app"
for binary in "$app/Contents/MacOS/Duologue" "$app/Contents/Frameworks/libDuologue.dylib"; do
    arch="$(xcrun lipo -archs "$binary")"
    printf '%s: %s\n' "$binary" "$arch"
    [[ "$arch" == arm64 ]]
done
/usr/bin/codesign --verify --deep --strict --verbose=2 "$app"
icon_name="$(/usr/bin/plutil -extract CFBundleIconFile raw "$app/Contents/Info.plist")"
[[ -f "$app/Contents/Resources/$icon_name" ]]
[[ "$(/usr/bin/plutil -extract CFBundleDisplayName raw "$app/Contents/Info.plist")" == Duologue ]]
[[ "$(/usr/bin/plutil -extract CFBundleShortVersionString raw "$app/Contents/Info.plist")" == 1.0.0 ]]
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
printf '构建完成：%s\n' "$dmg"
