# Duologue 1.2.0 Open-Source Launch & Cold-Start Playbook

Built on compliant launch discipline (no fake accounts, no vote trading, no inflated benchmarks, verifiable proof first).

## 1. Six Go / No-Go Gates Before Publishing `v1.2.0`

Do not publish or promote publicly until all six gates pass:

1. **Positioning (10-second test)**: Any non-developer reading README/homepage immediately understands: *Zero meeting bot, speaks English in your own voice, catches 500 vs 5,000 and currency flips in 0 ms, BYOK ~$2.5/hr*.
2. **Dogfooding & Product Proof**: Owner completes at least 2 real live meetings on 1.2.0 (testing `Auto Clone` with STFT denoiser + `15s Personal Voice Clone` + `Ctrl+Alt+X` interrupt), plus 5–10 target beta users complete the 60-second Quick Start from scratch without assistance.
3. **Reproducible Demo Asset**: Record one **30–45 second unedited screen + real audio video** (not static mockups):
   - `0–5s` Hook: Speak Mandarin ("起订量是 500 件，不是 5,000 件，单价 12.5 美元") -> instant English speech in your own voice enters Zoom/Meet with **zero bot in participant list**.
   - `5–18s` Side-by-side proof: Show opponent English -> Chinese overlay subtitles + live `⚠ Check: Numbers / Currency / Negation` red badge catching a bad quote.
   - `18–30s` Control & privacy: Hit `Ctrl+Alt+X` instant interrupt when interrupted; show 15s Voice Clone wizard & local encrypted glossary.
   - `30–40s` Cost & CTA: BYOK Gemini cost (~$2.5/hr duplex, ~$0.35/hr subtitles-only), MIT open-source, download link.
4. **Trust & Boundaries**: Clearly state ad-hoc signing (not Apple notarized), audio sent directly to Google Gemini (no Duologue server), SynthID watermark on cloned voices, and `SHA256SUMS` published on GitHub Release.
5. **Low-Friction Install**: Publish Windows ZIP + Mac ARM64 DMG on GitHub Releases, update SHA-256 in `packaging/homebrew/duologue.rb` and `packaging/winget/`, enable GitHub **Issues** and **Discussions** (`Q&A`, `Show and tell`).
6. **Support Readiness**: Owner commits to `< 48h` Issue response during the first 72 hours after release.

## 2. Target Seed ICP (High Sovereignty × High Frequency)

Prioritize users who **own their meeting data** and take frequent bilingual calls:

- **Tier 1 (Highest fit)**: Cross-border e-commerce / foreign-trade founders, indie SaaS founders selling overseas, freelance consultants / agency owners quoting US/EU clients.
- **Avoid first**: Junior corporate employees who cannot authorize sending client audio to a personal Gemini API key.

### 5–10 User Think-Aloud Beta Checklist (30 min, screen share + consent to record)

- Watch them install -> open **60-Second Quick Start** -> enter key -> run **5-second zero-cable voice try** without jumping in to rescue them.
- Target threshold: **>= 60%** complete the 5-second voice try within **3 minutes** without hand-holding.
- Closing 5 questions: (1) How would you describe this tool in one sentence? (2) What felt best? (3) Where did you hesitate or get stuck? (4) Would you be very disappointed if it disappeared tomorrow? (5) What is the single next thing you would add?

## 3. Compliant Open-Source Launch Relay (T-1 -> T+14)

- **T-1 (Quiet publish)**: Merge `feat/engine-v2-voice` -> `main`, tag `v1.2.0`, verify Windows + Mac GitHub Actions builds, verify unauthenticated downloads & `SHA256SUMS`, deploy updated bilingual site, update Homebrew tap & WinGet PR. Do not announce yet.
- **T0–T+2 (Overseas-first burst for Star velocity)**:
  - Post 30–45s real audio-video demo on **X** (concise numbers + side-by-side comparison, link in reply or clean card) + **Show HN** (honest technical build post: pure-Python STFT Wiener denoiser + WSOLA + zero-bot ScreenCaptureKit/WASAPI).
  - Post tailored, non-spammy threads in **Reddit** (`r/macapps`, `r/SideProject`, `r/LocalLLaMA`) respecting each subreddit's rules; reply personally within the first 2 hours.
  - Track hourly velocity (`timestamp, total_stars, delta_1h, delta_24h, channel`) rather than vanity impressions.
- **T+3–T+7 (Domestic wave & long-tail)**:
  - Share real latency/cost engineering breakdown & demo clip on **V2EX**, **LINUX DO**, **Jike**, and **Xiaohongshu** (real founder voice, exact cost numbers, zero hype).
  - Ship a fast `v1.2.1` bugfix release addressing the top 3 real user issues collected in T0–T+3 (gives new stargazers a natural second touchpoint).
- **Do NOT spend on paid ads or Product Hunt yet** until organic activation (>= 30% completing first call/voice try) and real user testimonials are proven.
