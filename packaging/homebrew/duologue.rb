# Homebrew Cask template for Duologue (Apple Silicon, macOS 14+).
# Publish to a tap repo (e.g. shanezchang/homebrew-tap/Casks/duologue.rb) after
# uploading v1.2.0 assets and updating `sha256` from the release SHA256SUMS.
cask "duologue" do
  arch arm: "arm64"

  version "1.2.0"
  sha256 "REPLACE_WITH_V1_2_0_DMG_SHA256"

  url "https://github.com/shanezchang/meeting-bridge/releases/download/v#{version}/Duologue-#{arch}.dmg"
  name "Duologue"
  desc "Local Mandarin-English meeting interpreter with zero bots, voice cloning, and 0 ms fact checks"
  homepage "https://duologue-meeting.vercel.app/"

  depends_on macos: ">= :sonoma"
  depends_on arch: :arm64

  app "Duologue.app"

  caveats <<~EOS
    Duologue is ad-hoc signed (not Apple notarized).
    Two-way speech mode also requires BlackHole 2ch:
      brew install --cask blackhole-2ch
    Subtitles-only mode works with zero extra audio drivers.
  EOS

  zap trash: [
    "~/Library/Application Support/dev.walle.yisheng",
  ]
end
