"""Offline tests for pure-Python STFT denoiser, multi-feature VAD, AGC, and WSOLA tempo catch-up."""
from array import array
import math
import random
import time
import unittest

from duologue.dsp import (AudioPreprocessor, CHUNK_BYTES, TempoCatchup,
                          resample_24k_to_16k, time_scale_pcm24)


def _sine(freq: float, duration: float, rate: int = 24_000, amp: int = 8000, dc: int = 0) -> bytes:
    n = int(rate * duration)
    samples = array('h', (max(-32768, min(32767, int(dc + amp * math.sin(2 * math.pi * freq * i / rate))))
                          for i in range(n)))
    return samples.tobytes()


def _voiced(f0: float, duration: float, rate: int = 24_000, amp: int = 5000) -> bytes:
    """Synthetic voiced vowel with fundamental + 3 harmonics (mimics female vocal formants)."""
    n = int(rate * duration)
    samples = array('h')
    for i in range(n):
        t = 2.0 * math.pi * f0 * i / rate
        v = amp * (0.55 * math.sin(t) + 0.30 * math.sin(2 * t) + 0.12 * math.sin(3 * t) + 0.06 * math.sin(4 * t))
        samples.append(max(-32768, min(32767, int(v))))
    return samples.tobytes()


def _white_noise(duration: float, rate: int = 24_000, amp: int = 1200, seed: int = 42) -> bytes:
    rng = random.Random(seed)
    n = int(rate * duration)
    samples = array('h', (int(rng.uniform(-amp, amp)) for _ in range(n)))
    return samples.tobytes()


def _mix(a: bytes, b: bytes) -> bytes:
    sa, sb = array('h'), array('h')
    sa.frombytes(a)
    sb.frombytes(b)
    n = min(len(sa), len(sb))
    return array('h', (max(-32768, min(32767, sa[i] + sb[i])) for i in range(n))).tobytes()


def _rms(pcm: bytes) -> float:
    s = array('h')
    s.frombytes(pcm)
    return math.sqrt(sum(v * v for v in s) / max(1, len(s)))


def _zcr_freq(pcm: bytes, rate: int = 24_000) -> float:
    s = array('h')
    s.frombytes(pcm)
    if len(s) < 2:
        return 0.0
    crossings = sum(1 for i in range(1, len(s)) if (s[i - 1] < 0 <= s[i]) or (s[i - 1] >= 0 > s[i]))
    return crossings * rate / (2.0 * len(s))


class DspTests(unittest.TestCase):
    def test_stateless_resample_ratio_and_validation(self):
        pcm24 = _sine(1000, 0.1, rate=24_000, amp=10000)
        pcm16 = resample_24k_to_16k(pcm24)
        self.assertEqual(len(pcm16), CHUNK_BYTES)
        self.assertGreater(_rms(pcm16), 5000)
        self.assertEqual(resample_24k_to_16k(b''), b'')
        with self.assertRaises(ValueError):
            resample_24k_to_16k(b'odd')

    def test_stateful_packetizer_emits_100ms_16khz_chunks(self):
        dsp = AudioPreprocessor()
        frame50 = _sine(440, 0.05, rate=24_000, amp=4000)
        self.assertEqual(len(frame50), 2400)
        out = []
        for _ in range(10):
            out.extend(dsp.process(frame50))
        self.assertGreaterEqual(len(out), 4)
        self.assertTrue(all(len(c) == CHUNK_BYTES for c in out))
        self.assertEqual(len(dsp.flush()) % 2, 0)

    def test_high_pass_blocks_dc_and_low_rumble(self):
        dsp = AudioPreprocessor(enable_agc=False, enable_gate=False)
        dc_only = array('h', [5000] * 1200).tobytes()
        chunks = []
        for _ in range(10):
            chunks.extend(dsp.process(dc_only))
        self.assertTrue(chunks)
        self.assertLess(_rms(chunks[-1]), 300)

    def test_agc_boosts_quiet_speech_without_clipping_loud_speech(self):
        dsp = AudioPreprocessor(enable_agc=True, enable_gate=False)
        quiet = _sine(500, 0.05, rate=24_000, amp=1000)
        out_quiet = []
        for _ in range(20):
            out_quiet.extend(dsp.process(quiet))
        self.assertGreater(_rms(out_quiet[-1]), _rms(quiet) * 2.0)

        loud = _sine(500, 0.05, rate=24_000, amp=29000)
        out_loud = []
        for _ in range(10):
            out_loud.extend(dsp.process(loud))
        samples = array('h')
        samples.frombytes(out_loud[-1])
        self.assertLessEqual(max(abs(v) for v in samples), 32767)

    def test_soft_noise_gate_suppresses_idle_hiss_after_hangover(self):
        dsp = AudioPreprocessor(enable_agc=True, enable_gate=True, hangover_frames=3)
        hiss = _sine(1200, 0.05, rate=24_000, amp=70)
        out = []
        for _ in range(20):
            out.extend(dsp.process(hiss))
        self.assertLess(_rms(out[-1]), _rms(hiss) * 0.4)

    def test_spectral_wiener_denoiser_attenuates_stationary_noise_and_keeps_voice(self):
        # Disable AGC & gate so we measure pure STFT Wiener noise suppression.
        dsp = AudioPreprocessor(enable_denoise=True, enable_agc=False, enable_gate=False)
        noise = _white_noise(1.0, rate=24_000, amp=1400, seed=7)
        noise_in_rms = _rms(noise)
        noise_out = []
        for i in range(0, len(noise), 2400):
            noise_out.extend(dsp.process(noise[i:i + 2400]))
        self.assertTrue(noise_out)
        # After noise floor converges, stationary broadband noise must drop substantially (> 10 dB).
        noise_after_rms = _rms(noise_out[-1])
        self.assertLess(noise_after_rms, noise_in_rms * 0.35)

        # Now feed voiced female speech (F0=220 Hz) + same stationary noise.
        speech = _voiced(220.0, 0.6, rate=24_000, amp=6000)
        noisy_speech = _mix(speech, _white_noise(0.6, rate=24_000, amp=1400, seed=9))
        speech_out = []
        for i in range(0, len(noisy_speech), 2400):
            speech_out.extend(dsp.process(noisy_speech[i:i + 2400]))
        self.assertTrue(speech_out)
        # Voiced signal stays strong while background noise was crushed -> clean SNR gain.
        self.assertGreater(_rms(speech_out[-1]), noise_after_rms * 5.0)
        self.assertGreater(_rms(speech_out[-1]), _rms(speech) * 0.55)

    def test_multifeature_vad_rejects_isolated_keyboard_click_in_silence(self):
        dsp = AudioPreprocessor(enable_denoise=True, enable_agc=True, enable_gate=True, hangover_frames=5)
        quiet = _white_noise(0.5, rate=24_000, amp=40, seed=1)
        for i in range(0, len(quiet), 2400):
            dsp.process(quiet[i:i + 2400])
        self.assertEqual(dsp._hangover, 0)

        # Inject a sharp 5 ms high-frequency impulse (mechanical keyboard click) inside a 50 ms frame.
        rng = random.Random(123)
        click_samples = array('h', [0] * 1200)
        for i in range(400, 520):  # 5 ms burst
            click_samples[i] = int(rng.uniform(-9000, 9000)) * (1 if i % 2 == 0 else -1)
        dsp.process(click_samples.tobytes())
        # Single transient broadband burst must NOT latch the voice hangover open.
        self.assertEqual(dsp._hangover, 0)

        # Real 200 ms female voice must immediately open the VAD & hangover.
        voice = _voiced(210.0, 0.25, rate=24_000, amp=4500)
        for i in range(0, len(voice), 2400):
            dsp.process(voice[i:i + 2400])
        self.assertGreater(dsp._hangover, 0)

    def test_wsola_tempo_catchup_compresses_duration_and_preserves_pitch(self):
        tone = _sine(220.0, 1.5, rate=24_000, amp=12000)
        # 1.0x is exact zero-copy passthrough.
        self.assertEqual(time_scale_pcm24(tone, 1.0), tone)

        fast = time_scale_pcm24(tone, 1.20)
        ratio = len(fast) / len(tone)
        self.assertAlmostEqual(ratio, 1.0 / 1.20, delta=0.04)

        # Pitch must stay near 220 Hz (within +/- 5%), NOT jump to 264 Hz like resampling!
        orig_hz = _zcr_freq(tone, 24_000)
        fast_hz = _zcr_freq(fast[4800:-4800], 24_000)
        self.assertAlmostEqual(fast_hz, orig_hz, delta=10.0)
        self.assertGreater(_rms(fast), _rms(tone) * 0.85)

    def test_wsola_streaming_chunks_and_return_to_passthrough(self):
        catchup = TempoCatchup()
        tone = _voiced(200.0, 1.0, rate=24_000, amp=10000)
        parts = []
        # Stream 50 ms chunks at 1.14x, then drop back to 1.0x.
        for i in range(0, len(tone), 2400):
            spd = 1.14 if i < len(tone) // 2 else 1.0
            parts.append(catchup.process(tone[i:i + 2400], spd))
        parts.append(catchup.flush())
        joined = b''.join(parts)
        self.assertEqual(len(joined) % 2, 0)
        self.assertLess(len(joined), len(tone))
        self.assertGreater(len(joined), int(len(tone) * 0.88))

    def test_realtime_performance_budget(self):
        dsp = AudioPreprocessor(enable_denoise=True, enable_agc=True, enable_gate=True)
        frame = _voiced(220.0, 0.05, rate=24_000, amp=3500)
        t0 = time.monotonic()
        for _ in range(20):  # 1 second of audio
            dsp.process(frame)
        elapsed_ms = (time.monotonic() - t0) * 1000
        # Full STFT Wiener denoiser + VAD + AGC for 1s of audio must stay well under 120 ms.
        self.assertLess(elapsed_ms, 120)

        wsola = TempoCatchup()
        out_chunk = _voiced(220.0, 0.1, rate=24_000, amp=8000)
        t1 = time.monotonic()
        for _ in range(10):  # 1 second of 24 kHz output
            wsola.process(out_chunk, 1.14)
        wsola_ms = (time.monotonic() - t1) * 1000
        self.assertLess(wsola_ms, 100)


if __name__ == '__main__':
    unittest.main()
