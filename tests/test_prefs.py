"""Offline tests for non-secret voice/engine/context/cloned-voice preferences persistence."""
from pathlib import Path
import tempfile
import unittest

from duologue.prefs import (DEFAULT_ENGINE, DEFAULT_VOICE, MAX_CONTEXT_CHARS,
                            Settings, TTS_FALLBACK_VOICE, load_settings, save_settings)


class PrefsTests(unittest.TestCase):
    def test_defaults_and_normalization(self):
        self.assertEqual(DEFAULT_VOICE, 'auto')
        self.assertEqual(Settings().voice, DEFAULT_VOICE)
        self.assertEqual(Settings().engine, DEFAULT_ENGINE)
        self.assertEqual(Settings().context, '')
        self.assertEqual(Settings(voice='bogus', engine='weird').normalized(), Settings())
        self.assertEqual(Settings(voice='auto').tts_voice(), TTS_FALLBACK_VOICE)
        self.assertEqual(Settings(voice='Kore').tts_voice(), 'Kore')

    def test_meeting_context_cleaned_and_clamped(self):
        raw = Settings(context='  SaaS  pricing\nnegotiation   ' + 'x' * 250).normalized()
        self.assertNotIn('\n', raw.context)
        self.assertLessEqual(len(raw.context), MAX_CONTEXT_CHARS)
        self.assertTrue(raw.context.startswith('SaaS pricing negotiation'))

    def test_cloned_voice_auto_switches_engine_to_smart_and_appears_second(self):
        s = Settings(
            voice='voice_abc123',
            engine='fast',
            cloned_voice_id='voice_abc123',
            cloned_voice_name='我的英文声线',
        ).normalized()
        self.assertEqual(s.voice, 'voice_abc123')
        self.assertEqual(s.engine, 'smart')
        self.assertTrue(s.is_cloned_voice())
        self.assertEqual(s.tts_voice(), 'voice_abc123')
        choices = s.voice_choices()
        self.assertEqual(choices[0][0], 'auto')
        self.assertEqual(choices[1][0], 'voice_abc123')
        self.assertIn('我的英文声线', choices[1][1])

        # Invalid cloned voice IDs are stripped cleanly.
        bad = Settings(voice='../bad', cloned_voice_id='../bad').normalized()
        self.assertEqual(bad.cloned_voice_id, '')
        self.assertEqual(bad.voice, DEFAULT_VOICE)

    def test_save_reload_and_corrupt_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'nested' / 'settings.json'
            self.assertEqual(load_settings(path), Settings())
            wanted = Settings(
                voice='voice_demo01',
                engine='smart',
                context='TikTok Shop 达人建联报价',
                cloned_voice_id='voice_demo01',
                cloned_voice_name='本人女声',
            )
            save_settings(wanted, path)
            self.assertEqual(load_settings(path), wanted)
            path.write_text('{broken json', encoding='utf-8')
            self.assertEqual(load_settings(path), Settings())
            path.write_text('["not-a-dict"]', encoding='utf-8')
            self.assertEqual(load_settings(path), Settings())


if __name__ == '__main__':
    unittest.main()
