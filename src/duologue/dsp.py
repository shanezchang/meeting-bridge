"""Pure-Python real-time DSP for Duologue capture conditioning and tempo catch-up.

Provides:
1. 24 kHz -> 16 kHz anti-aliased decimation and 80 Hz DC/rumble high-pass filter.
2. 256-point radix-2 STFT Wiener spectral denoiser (Ephraim-Malah decision-directed
   a priori SNR estimator) to remove stationary room/fan/AC hiss while preserving
   vocal fundamental and formants (stabilizing zero-shot voice replication).
3. Multi-feature speech VAD (speech-band energy ratio + spectral flatness + onset
   confirmation + hangover) that rejects isolated keyboard/mouse clicks and desk
   taps without adding streaming latency.
4. Speech-gated AGC, soft noise gate, soft-knee limiter, and 100 ms packetizer.
5. Pitch-preserving WSOLA time-scale catch-up (1.0x-1.25x at 24 kHz) so long
   queued outgoing speech catches up smoothly without chipmunk pitch shift.
"""
from array import array
import math

INPUT_RATE = 16_000
CAPTURE_RATE = 24_000
CHUNK_MS = 100
CHUNK_BYTES = INPUT_RATE * 2 * CHUNK_MS // 1000  # 3200 bytes (100 ms @ 16 kHz)

# --- Precomputed 256-point radix-2 STFT tables (16 ms frame, 8 ms hop @ 16 kHz) ---
_FFT_N = 256
_FFT_HALF = _FFT_N // 2  # 128
_FFT_BINS = _FFT_HALF + 1  # 129 unique real-FFT bins (0..8000 Hz, 62.5 Hz/bin)
_LOG2_N = 8

# Periodic sqrt-Hann window: analysis * synthesis sums to exact 1.0 at 50% overlap.
_STFT_WIN = tuple(math.sin(math.pi * (i + 0.5) / _FFT_N) for i in range(_FFT_N))

# Bit-reversal permutation for radix-2 DIT FFT.
def _build_bitrev() -> tuple[int, ...]:
    out = [0] * _FFT_N
    for i in range(_FFT_N):
        r = 0
        x = i
        for _ in range(_LOG2_N):
            r = (r << 1) | (x & 1)
            x >>= 1
        out[i] = r
    return tuple(out)


_BITREV = _build_bitrev()

# Precomputed twiddle tables for forward (-2pi) and inverse (+2pi) FFT stages.
def _build_twiddles(sign: float) -> tuple[tuple[tuple[float, ...], tuple[float, ...]], ...]:
    stages = []
    half = 1
    while half < _FFT_N:
        step = sign * math.pi / half
        wr = tuple(math.cos(step * k) for k in range(half))
        wi = tuple(math.sin(step * k) for k in range(half))
        stages.append((wr, wi))
        half <<= 1
    return tuple(stages)


_FWD_TWIDDLES = _build_twiddles(-1.0)
_INV_TWIDDLES = _build_twiddles(1.0)


def _fft256(src_r, src_i, inverse: bool = False):
    """In-place-style 256-point radix-2 FFT returning (real, imag) lists."""
    bitrev = _BITREV
    ar = [src_r[j] for j in bitrev]
    ai = [src_i[j] for j in bitrev] if src_i is not None else [0.0] * _FFT_N
    twiddles = _INV_TWIDDLES if inverse else _FWD_TWIDDLES
    half = 1
    for wr_tab, wi_tab in twiddles:
        span = half << 1
        for start in range(0, _FFT_N, span):
            mid = start + half
            for k in range(half):
                i0 = start + k
                i1 = mid + k
                wr = wr_tab[k]
                wi = wi_tab[k]
                r1 = ar[i1]
                j1 = ai[i1]
                tr = wr * r1 - wi * j1
                ti = wr * j1 + wi * r1
                r0 = ar[i0]
                j0 = ai[i0]
                ar[i0] = r0 + tr
                ai[i0] = j0 + ti
                ar[i1] = r0 - tr
                ai[i1] = j0 - ti
        half = span
    if inverse:
        inv_n = 1.0 / _FFT_N
        for i in range(_FFT_N):
            ar[i] *= inv_n
    return ar, ai


# --- Precomputed WSOLA Hann window (20 ms @ 24 kHz, 10 ms synthesis hop) ---
_WSOLA_WIN_LEN = 480
_WSOLA_HOP = 240
_WSOLA_SEARCH = 64
_WSOLA_HANN = tuple(0.5 - 0.5 * math.cos(2.0 * math.pi * i / _WSOLA_WIN_LEN)
                    for i in range(_WSOLA_WIN_LEN))


def _soft_limit(sample: float) -> int:
    """Soft-knee limiter keeping peaks cleanly inside signed 16-bit range."""
    if sample > 26_000.0:
        excess = (sample - 26_000.0) / 6_767.0
        sample = 26_000.0 + 6_767.0 * (excess / (1.0 + excess))
    elif sample < -26_000.0:
        excess = (-26_000.0 - sample) / 6_767.0
        sample = -26_000.0 - 6_767.0 * (excess / (1.0 + excess))
    val = int(round(sample))
    return 32_767 if val > 32_767 else (-32_768 if val < -32_768 else val)


def resample_24k_to_16k(pcm24: bytes) -> bytes:
    """Stateless 24 kHz -> 16 kHz anti-aliased decimation for mono PCM16LE."""
    if not pcm24:
        return b''
    if len(pcm24) % 2:
        raise ValueError('PCM16 frame must have an even byte length')
    src = array('h')
    src.frombytes(pcm24)
    n = len(src)
    if n < 3:
        return b''
    # Light 3-tap anti-aliasing low-pass [0.25, 0.5, 0.25] before 3:2 decimation.
    out = array('h')
    append = out.append
    prev = src[0]
    i = 0
    while i + 2 < n:
        s0, s1, s2 = src[i], src[i + 1], src[i + 2]
        f0 = (prev + (s0 << 1) + s1) >> 2
        f1 = (s0 + (s1 << 1) + s2) >> 2
        s3 = src[i + 3] if i + 3 < n else s2
        f2 = (s1 + (s2 << 1) + s3) >> 2
        append(f0)
        append((f1 + f2) >> 1)
        prev = s2
        i += 3
    return out.tobytes()


class _SpectralDenoiser:
    """256-pt STFT Wiener denoiser with Ephraim-Malah DD estimator + spectral VAD features.

    Processes 16 kHz floating-point samples in 8 ms (128-sample) hops with sqrt-Hann
    WOLA synthesis. Preserves vocal harmonics (125-3400 Hz) while attenuating stationary
    room hiss/fan/AC noise and reporting per-hop speech features for impulse rejection.
    """

    def __init__(self, *, oversub: float = 1.35, gain_floor: float = 0.14, alpha_dd: float = 0.92):
        self.oversub = oversub
        self.gain_floor = gain_floor
        self.alpha_dd = alpha_dd
        self.reset()

    def reset(self):
        self._in = [0.0] * _FFT_HALF  # Previous hop for 50% overlap analysis
        self._pending = []  # Unconsumed samples < 128
        self._ola = [0.0] * _FFT_HALF  # Overlap-add tail from previous synthesis frame
        self._noise = [2_000.0] * _FFT_BINS  # Initial conservative quiet-room PSD (~15 RMS)
        self._prev_gain = [1.0] * _FFT_BINS
        self._prev_gamma = [1.0] * _FFT_BINS
        self._noise_initialized = False

    def process_block(self, samples: list[float], *, apply_denoise: bool = True) -> tuple[list[float], list[tuple[float, float, float]]]:
        """Process 16 kHz floats; return (output_samples, hop_features).

        Each hop feature tuple is (speech_rms, spectral_flatness, speech_band_ratio).
        """
        buf = self._pending
        buf.extend(samples)
        out = []
        features = []
        win = _STFT_WIN
        half = _FFT_HALF
        n_fft = _FFT_N
        bins = _FFT_BINS
        noise = self._noise
        prev_gain = self._prev_gain
        prev_gamma = self._prev_gamma
        alpha_dd = self.alpha_dd
        one_minus_dd = 1.0 - alpha_dd
        oversub = self.oversub
        g_floor = self.gain_floor
        log_fn = math.log
        exp_fn = math.exp
        sqrt_fn = math.sqrt

        pos = 0
        total = len(buf)
        while pos + half <= total:
            cur_hop = buf[pos:pos + half]
            pos += half
            prev_hop = self._in
            # Windowed analysis frame (256 samples).
            frame = [0.0] * n_fft
            for i in range(half):
                frame[i] = prev_hop[i] * win[i]
                frame[i + half] = cur_hop[i] * win[i + half]
            self._in = cur_hop

            ar, ai = _fft256(frame, None, inverse=False)

            # Compute bin powers and multi-feature speech metrics on speech band (125-3437 Hz: k=2..55).
            speech_sum = 0.0
            log_sum = 0.0
            high_sum = 0.0
            powers = [0.0] * bins
            for k in range(bins):
                p = ar[k] * ar[k] + ai[k] * ai[k]
                powers[k] = p
                if 2 <= k <= 55:
                    speech_sum += p
                    log_sum += log_fn(p + 1.0)
                elif k >= 56:
                    high_sum += p

            speech_mean = speech_sum / 54.0
            high_mean = high_sum / 73.0
            # Parseval-scaled RMS approximation in vocal band.
            speech_rms = sqrt_fn(speech_sum * 2.0) / n_fft
            flatness = exp_fn(log_sum / 54.0) / (speech_mean + 1.0) if speech_mean > 1.0 else 1.0
            total_band = speech_sum + high_sum
            speech_ratio = (speech_sum / total_band) if total_band > 1.0 else 0.0
            features.append((speech_rms, flatness, speech_ratio))

            # Seed noise floor from first quiet/flat frame (never from a tonal speech frame).
            is_flat_noise = flatness > 0.45 or speech_rms < 120.0
            if not self._noise_initialized:
                if is_flat_noise:
                    for k in range(bins):
                        noise[k] = max(500.0, min(powers[k], 5e8))
                self._noise_initialized = True

            # Frame-level voice presence hint: tonal & vocal-band dominant.
            voiced_frame = (speech_rms >= 140.0) and (flatness < 0.52) and (speech_ratio > 0.55)

            if apply_denoise:
                # Per-bin noise floor update + Ephraim-Malah DD Wiener gain.
                for k in range(bins):
                    p = powers[k]
                    nk = noise[k]
                    gamma = p / (nk if nk > 1.0 else 1.0)

                    # Adaptive noise floor tracking: fast decay, slow rise only when not strong speech.
                    if p < nk:
                        nk = 0.78 * nk + 0.22 * p
                    elif (not voiced_frame) and (flatness > 0.40 or gamma < 2.5):
                        nk = 0.94 * nk + 0.06 * min(p, nk * 4.0)
                    elif gamma < 1.8:
                        nk = 0.97 * nk + 0.03 * p
                    noise[k] = nk if nk > 200.0 else 200.0

                    # Recompute a posteriori SNR with updated floor.
                    gamma = p / noise[k]
                    excess = gamma - 1.0
                    if excess < 0.0:
                        excess = 0.0
                    xi = alpha_dd * (prev_gain[k] * prev_gain[k] * prev_gamma[k]) + one_minus_dd * excess
                    gain = xi / (xi + oversub)
                    if gain < g_floor:
                        gain = g_floor
                    # Attenuate DC (k=0) and sub-80 Hz rumble (k=1).
                    if k == 0:
                        gain = 0.0
                    elif k == 1:
                        gain *= 0.25

                    prev_gain[k] = gain
                    prev_gamma[k] = gamma if gamma < 100.0 else 100.0

                    ar[k] *= gain
                    ai[k] *= gain
                    if 0 < k < half:
                        mk = n_fft - k
                        ar[mk] *= gain
                        ai[mk] *= gain

                synth, _ = _fft256(ar, ai, inverse=True)
                ola = self._ola
                for i in range(half):
                    out.append(ola[i] + synth[i] * win[i])
                self._ola = [synth[i + half] * win[i + half] for i in range(half)]
            else:
                out.extend(prev_hop)

        del buf[:pos]
        return out, features


class AudioPreprocessor:
    """Stateful 24 kHz -> 16 kHz conditioner outputting 100 ms PCM16 frames."""

    def __init__(
        self,
        *,
        input_rate: int = CAPTURE_RATE,
        output_rate: int = INPUT_RATE,
        chunk_bytes: int = CHUNK_BYTES,
        enable_denoise: bool = True,
        enable_agc: bool = True,
        enable_gate: bool = True,
        target_rms: float = 4200.0,
        max_gain: float = 4.5,
        speech_rms: float = 160.0,
        gate_floor: float = 0.10,
        hangover_frames: int = 9,
    ):
        self.input_rate = input_rate
        self.output_rate = output_rate
        self.chunk_bytes = chunk_bytes
        self.enable_denoise = enable_denoise
        self.enable_agc = enable_agc
        self.enable_gate = enable_gate
        self.target_rms = target_rms
        self.max_gain = max_gain
        self.speech_rms = speech_rms
        self.gate_floor = gate_floor
        self.hangover_frames = hangover_frames
        self._denoiser = _SpectralDenoiser()
        self.reset()

    def reset(self):
        self._raw = array('h')
        self._prev_raw = 0
        self._hp_x = 0.0
        self._hp_y = 0.0
        self._gain = 1.0
        self._noise_floor = 80.0
        self._gate = 1.0
        self._hangover = 0
        self._speech_streak = 0
        self._denoiser.reset()
        self._out = bytearray()

    def _decimate(self, samples: array) -> array:
        if self.input_rate == self.output_rate:
            return samples
        if self.input_rate != 24_000 or self.output_rate != 16_000:
            raise ValueError(f'Unsupported resample ratio {self.input_rate} -> {self.output_rate}')
        self._raw.extend(samples)
        n = len(self._raw)
        if n < 4:
            return array('h')
        usable = ((n - 1) // 3) * 3
        src = self._raw
        prev = self._prev_raw
        out = array('h')
        append = out.append
        i = 0
        while i < usable:
            s0, s1, s2, s3 = src[i], src[i + 1], src[i + 2], src[i + 3]
            f0 = (prev + (s0 << 1) + s1) >> 2
            f1 = (s0 + (s1 << 1) + s2) >> 2
            f2 = (s1 + (s2 << 1) + s3) >> 2
            append(f0)
            append((f1 + f2) >> 1)
            prev = s2
            i += 3
        self._prev_raw = prev
        del self._raw[:usable]
        return out

    def process(self, pcm: bytes) -> list[bytes]:
        """Feed captured PCM16LE bytes and return zero or more conditioned 100 ms chunks."""
        if not pcm:
            return []
        if len(pcm) % 2:
            raise ValueError('PCM16 frame must have an even byte length')
        samples = array('h')
        samples.frombytes(pcm)
        mono = self._decimate(samples)
        if not mono:
            return []

        # 1st-order ~80 Hz high-pass filter (alpha = 0.969 @ 16 kHz).
        hp_x = self._hp_x
        hp_y = self._hp_y
        alpha = 0.969
        filtered = [0.0] * len(mono)
        for idx, s in enumerate(mono):
            y = (s - hp_x) + alpha * hp_y
            hp_x = float(s)
            hp_y = y
            filtered[idx] = y
        self._hp_x = hp_x
        self._hp_y = hp_y

        # STFT spectral denoising + multi-feature spectral analysis (8 ms hops).
        cleaned, hop_features = self._denoiser.process_block(filtered, apply_denoise=self.enable_denoise)
        if not cleaned:
            return []

        # Multi-feature VAD over the block's hops: rejects isolated broadband clicks/taps.
        threshold = max(self.speech_rms, self._noise_floor * 2.2)
        energy = sum(v * v for v in cleaned)
        rms = math.sqrt(energy / len(cleaned))

        speech_hops = 0
        max_streak = self._speech_streak
        cur_streak = self._speech_streak
        for s_rms, flatness, speech_ratio in hop_features:
            # Voice hop: above adaptive threshold, vocal-band concentrated, harmonic (low flatness).
            is_voice_hop = (
                s_rms >= threshold * 0.72
                and speech_ratio >= 0.55
                and flatness <= 0.52
            )
            if is_voice_hop:
                speech_hops += 1
                cur_streak += 1
                if cur_streak > max_streak:
                    max_streak = cur_streak
            else:
                cur_streak = 0
        self._speech_streak = cur_streak

        # Confirm speech onset only after >= 4 consecutive harmonic voice hops (~32 ms),
        # rejecting isolated 5-15 ms keyboard clicks and desk taps cleanly.
        if self._hangover > 0:
            active = speech_hops >= 1 or (rms >= threshold and any(f <= 0.60 for _, f, _ in hop_features))
        else:
            active = max_streak >= 4 and rms >= threshold * 0.65

        if active:
            self._hangover = self.hangover_frames
            self._noise_floor = min(self._noise_floor, rms * 0.5)
        else:
            if rms < self._noise_floor:
                self._noise_floor = 0.8 * self._noise_floor + 0.2 * rms
            else:
                self._noise_floor = 0.96 * self._noise_floor + 0.04 * min(rms, 600.0)
            if self._hangover > 0:
                self._hangover -= 1

        # Speech-gated AGC: only adjust gain upward when real speech is confirmed.
        if self.enable_agc and active and rms > 1.0:
            desired = min(self.max_gain, max(0.5, self.target_rms / rms))
            rate = 0.35 if desired < self._gain else 0.14
            self._gain += (desired - self._gain) * rate
        elif self.enable_agc and not active and self._hangover == 0:
            self._gain += (1.0 - self._gain) * 0.03

        # Soft noise gate with smooth attenuation envelope (fast open, smooth release).
        if self.enable_gate:
            target_gate = 1.0 if (active or self._hangover > 0) else self.gate_floor
            g_rate = 0.65 if target_gate > self._gate else 0.22
            self._gate += (target_gate - self._gate) * g_rate
        else:
            self._gate = 1.0

        scale = self._gain * self._gate
        out_samples = array('h', (_soft_limit(v * scale) for v in cleaned))
        self._out.extend(out_samples.tobytes())

        chunks = []
        step = self.chunk_bytes
        while len(self._out) >= step:
            chunks.append(bytes(self._out[:step]))
            del self._out[:step]
        return chunks

    def flush(self) -> bytes:
        """Return any buffered remainder padded to an even sample count."""
        if not self._out:
            return b''
        data = bytes(self._out)
        self._out.clear()
        return data


class TempoCatchup:
    """Stateful pitch-preserving WSOLA time-scale modifier for 24 kHz mono PCM16LE.

    Passes audio straight through at speed <= 1.005x (zero CPU / zero latency), and
    smoothly accelerates queued speech up to 1.25x using waveform-similarity
    overlap-add (20 ms Hann window, 10 ms synthesis hop, coarse-to-fine phase match).
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self._in = array('h')
        self._pos = 0  # Nominal analysis cursor in self._in
        self._prev_tail = None  # Trailing 240 samples of previous synthesis window (floats)
        self._ref_pos = 0  # Natural continuation index in self._in for phase reference

    def process(self, pcm24: bytes, speed: float = 1.0) -> bytes:
        if not pcm24:
            return b''
        if len(pcm24) % 2:
            raise ValueError('PCM16 frame must have an even byte length')
        speed = max(1.0, min(1.25, float(speed)))
        if speed <= 1.005 and not self._in and self._prev_tail is None:
            return pcm24

        samples = array('h')
        samples.frombytes(pcm24)
        self._in.extend(samples)

        win = _WSOLA_HANN
        win_len = _WSOLA_WIN_LEN
        hop = _WSOLA_HOP
        search = _WSOLA_SEARCH
        buf = self._in
        out = array('h')

        if self._prev_tail is None:
            if len(buf) < win_len:
                return b''
            # Emit first half directly, keep second half windowed for first overlap-add.
            out.extend(buf[:hop])
            self._prev_tail = [buf[hop + i] * win[hop + i] for i in range(hop)]
            self._pos = round(hop * speed)
            self._ref_pos = hop

        ha = round(hop * speed)
        # Need room for [pos - search, pos + search + win_len] and [ref_pos, ref_pos + hop].
        while self._pos + search + win_len <= len(buf) and self._ref_pos + hop <= len(buf):
            ref_start = self._ref_pos
            nom = self._pos
            lo = max(0, nom - search)
            hi = min(len(buf) - win_len, nom + search)

            if speed <= 1.005 or lo >= hi:
                best = nom
            else:
                # Coarse search (step 4, every 4th sample) -> fine search (+/- 3, every 2nd sample).
                best = nom
                best_err = 1 << 60
                for cand in range(lo, hi + 1, 4):
                    err = 0
                    for j in range(0, hop, 4):
                        d = buf[ref_start + j] - buf[cand + j]
                        err += d if d >= 0 else -d
                    if err < best_err:
                        best_err = err
                        best = cand
                f_lo = max(lo, best - 3)
                f_hi = min(hi, best + 3)
                best_err = 1 << 60
                for cand in range(f_lo, f_hi + 1):
                    err = 0
                    for j in range(0, hop, 2):
                        d = buf[ref_start + j] - buf[cand + j]
                        err += d if d >= 0 else -d
                    if err < best_err:
                        best_err = err
                        best = cand

            prev_tail = self._prev_tail
            for i in range(hop):
                val = prev_tail[i] + buf[best + i] * win[i]
                iv = int(round(val))
                out.append(32767 if iv > 32767 else (-32768 if iv < -32768 else iv))
            self._prev_tail = [buf[best + hop + i] * win[hop + i] for i in range(hop)]
            self._ref_pos = best + hop
            self._pos += ha

            # Compact consumed prefix periodically to keep memory bounded.
            drop = min(self._pos - search, self._ref_pos)
            if drop > 4096:
                del buf[:drop]
                self._pos -= drop
                self._ref_pos -= drop

        # If speed returned to 1.0x and backlog drained below window, stay aligned cleanly.
        if speed <= 1.005 and len(buf) - self._ref_pos < win_len:
            tail = self.flush()
            if tail:
                out.frombytes(tail)
        return out.tobytes()

    def flush(self) -> bytes:
        """Drain remaining buffered audio cleanly and return to passthrough state."""
        out = array('h')
        if self._prev_tail is not None:
            # Blend remaining tail with whatever unconsumed samples follow _ref_pos.
            win = _WSOLA_HANN
            hop = _WSOLA_HOP
            rem_start = self._ref_pos
            rem_len = max(0, len(self._in) - rem_start)
            for i in range(hop):
                add = self._in[rem_start + i] * win[i] if i < rem_len else 0.0
                iv = int(round(self._prev_tail[i] + add))
                out.append(32767 if iv > 32767 else (-32768 if iv < -32768 else iv))
            if rem_len > hop:
                out.extend(self._in[rem_start + hop:])
        elif self._in:
            out.extend(self._in)
        self.reset()
        return out.tobytes()


def time_scale_pcm24(pcm24: bytes, speed: float) -> bytes:
    """Stateless convenience wrapper around TempoCatchup for 24 kHz mono PCM16LE."""
    if not pcm24 or speed <= 1.005:
        return pcm24
    proc = TempoCatchup()
    return proc.process(pcm24, speed) + proc.flush()
