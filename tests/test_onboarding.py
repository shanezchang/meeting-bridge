"""Offline unit tests for 60-second zero-cable onboarding dialog and bilingual strings."""
import unittest

from PySide6.QtWidgets import QApplication

from duologue.i18n import tr
from duologue.onboarding import QuickStartDialog


class OnboardingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['test_onboarding', '-platform', 'offscreen'])

    def test_zero_cable_try_and_subtitles_shortcut_bilingual(self):
        calls = []

        def fake_audition(mic, cancel, report):
            report('正在播放英文试听…')
            calls.append(mic)

        sub_picked = []
        dlg = QuickStartDialog(
            None, has_key=False, mic_id='mic-1', mic_label='USB Mic',
            audition_fn=fake_audition, on_set_key=lambda: True,
            on_install_cable=lambda: None, has_cable=False,
        )
        self.addCleanup(dlg.shutdown)
        dlg.use_subtitles_requested.connect(lambda: sub_picked.append(True))

        # Cannot try before key is set; setting key enables 5s voice try immediately (no cable needed).
        self.assertFalse(dlg.try_btn.isEnabled())
        dlg.key_btn.click()
        self.assertTrue(dlg.try_btn.isEnabled())

        dlg.try_btn.click()
        while dlg.worker is not None:
            self.app.processEvents()
            w = dlg.worker
            if w is not None:
                w.wait(50)
        self.app.processEvents()
        self.assertEqual(calls, ['mic-1'])
        self.assertIn('试听完成', dlg.try_status.text())

        dlg.sub_btn.click()
        self.assertEqual(sub_picked, [True])

    def test_i18n_en_and_zh_keys_exist(self):
        self.assertEqual(tr('mode_duplex', 'zh'), '双向同传')
        self.assertEqual(tr('mode_duplex', 'en'), 'Two-way')
        self.assertEqual(tr('btn_interrupt', 'en'), 'Interrupt')


if __name__ == '__main__':
    unittest.main()
