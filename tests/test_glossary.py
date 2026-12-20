"""Only synthetic terms in an isolated directory. No network or microphone."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from duologue import live
from duologue.glossary import Glossary, MAX_ACTIVE, Term, protect, unprotect


class GlossaryTests(unittest.TestCase):
    def test_empty_and_disabled_keep_original_sessions(self):
        empty = Glossary()
        disabled = Glossary([Term('虚构', 'Example', enabled=False)])
        for leg in ('me', 'them'):
            setup = live._setup(leg)
            self.assertEqual(setup, live._setup(leg, empty))
            self.assertEqual(setup, live._setup(leg, disabled))
            self.assertNotIn('customVocabulary', setup)

    def test_name_only_used_once_per_direction(self):
        names = ['Blueport', 'NorthLight', 'NorthLight Studio', 'C++']
        book = Glossary([Term.from_words(name) for name in names])
        for leg in ('me', 'them'):
            config = json.loads(live._setup(leg, book))['setup']
            self.assertEqual(config['inputAudioTranscription']['customVocabulary'], names)
            instruction = config['systemInstruction']['parts'][0]['text']
            for name in names:
                self.assertIn(json.dumps(name), instruction)
            self.assertEqual(instruction.count('Blueport'), 1)
            self.assertNotIn('preferred translations', instruction)
        self.assertEqual(Term.from_words('Blueport', 'blueport').fields, ('Blueport', ''))

    def test_directional_words_and_data_escaping(self):
        book = Glossary([Term.from_words('Blue "Port" Labs', '星瀾科技'), Term(en='Northlight'), Term(zh='海盐')])
        for leg, words in [('me', ['星澜科技', 'Northlight', '海盐']), ('them', ['Blue "Port" Labs', 'Northlight'])]:
            setup = json.loads(live._setup(leg, book))['setup']
            self.assertEqual(setup['inputAudioTranscription']['customVocabulary'], words)
            text = setup['systemInstruction']['parts'][0]['text']
            self.assertIn('"Northlight"', text)
            self.assertIn('Blue \\"Port\\" Labs', text)
        self.assertEqual(Glossary([Term(zh='海盐')]).hints('them'), ([], ''))

    def test_validation_and_collision_handling(self):
        for rows in ([Term()], [Term('星澜', '星岚')], [Term(en='1234')],
                     [Term('价' * 61)], [Term('词条', 'Brand\nName')],
                     [Term('星澜', 'Star'), Term('星瀾', 'Star2')],
                     [Term(en='Alpha'), Term('品牌', 'ALPHA')],
                     [Term(en=f'Name{i}') for i in range(MAX_ACTIVE + 1)]):
            with self.subTest(rows=rows[:2]), self.assertRaises(ValueError):
                Glossary(rows)
        book = Glossary([Term(en='Alpha'), Term(en='ALPHA', enabled=False)])
        self.assertEqual(len(book.active), 1)

    def test_saved_word_list_keeps_names_and_flags_not_guesses(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'terms.dat'
            data = [{'zh': '', 'en': 'Blueport', 'enabled': True, 'zh_aliases': '蓝港', 'en_aliases': 'Blue Port'},
                    {'zh': '起订量', 'en': 'MOQ', 'enabled': False}]
            path.write_bytes(protect(json.dumps(data).encode()))
            book = Glossary.load(path)
            self.assertEqual(book.terms, (Term(en='Blueport'), Term('起订量', 'MOQ', False)))
            self.assertNotIn('Blue Port', book.hints('me')[1])
            book.save(path)
            saved = json.loads(unprotect(path.read_bytes()))
            self.assertEqual(set(saved[0]), {'zh', 'en', 'enabled'})

    def test_encrypted_storage_and_bad_file_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'app' / 'glossary.dat'
            self.assertFalse(Glossary.load(path).terms)
            self.assertFalse(path.exists())
            book = Glossary([Term('星澜科技', 'Blueport Labs'), Term(en='Hidden', enabled=False)])
            book.save(path)
            data = path.read_bytes()
            self.assertNotIn(b'Blueport Labs', data)
            self.assertNotIn('星澜科技'.encode(), data)
            self.assertEqual(Glossary.load(path).terms, book.terms)
            broken = data[:-5]
            path.write_bytes(broken)
            with self.assertRaisesRegex(ValueError, '原文件未改动'):
                Glossary.load(path)
            self.assertEqual(path.read_bytes(), broken)


@unittest.skipUnless(sys.platform == 'win32', 'Windows DPAPI migration')
class WindowsGlossaryMigrationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / 'Duologue' / 'glossary.dat'
        self.legacy = root / 'MeetingBridge' / 'glossary.dat'
        self.enterContext(patch('duologue.glossary.PATH', self.path))
        self.book = Glossary([Term('星澜', 'Blueport', False), Term('星澜', 'Blueport')])

    def test_only_missing_windows_default_uses_legacy_file(self):
        self.assertFalse(Glossary.load(self.path).terms)
        self.book.save(self.legacy)
        with patch('duologue.glossary.PATH', self.path.with_name('other.dat')):
            self.assertFalse(Glossary.load(self.path).terms)
        with patch('duologue.glossary.sys', platform='darwin'):
            self.assertFalse(Glossary.load(self.path).terms)
        self.assertFalse(self.path.parent.exists())

    def test_migrates_original_ciphertext_with_duplicate_and_flags(self):
        self.book.save(self.legacy)
        original = self.legacy.read_bytes()
        migrated = Glossary.load(self.path)
        self.assertEqual(migrated.terms, self.book.terms)
        self.assertEqual(migrated.active, self.book.active)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.legacy.read_bytes(), original)

    def test_existing_empty_or_corrupt_file_never_falls_back(self):
        self.book.save(self.legacy)
        Glossary().save(self.path)
        empty = self.path.read_bytes()
        self.assertFalse(Glossary.load(self.path).terms)
        self.assertEqual(self.path.read_bytes(), empty)
        self.path.write_bytes(b'')
        with self.assertRaisesRegex(ValueError, '术语库无法读取'):
            Glossary.load(self.path)
        self.assertEqual(self.path.read_bytes(), b'')

    def test_rejects_undecryptable_or_invalid_legacy_before_copy(self):
        self.legacy.parent.mkdir()
        row = {'zh': '', 'en': 'Blueport', 'enabled': True}
        for data in (b'broken', protect(json.dumps([row, row]).encode())):
            with self.subTest(size=len(data)):
                self.legacy.write_bytes(data)
                with self.assertRaisesRegex(ValueError, '旧版术语库迁移失败'):
                    Glossary.load(self.path)
                self.assertFalse(self.path.exists())
                self.assertEqual(self.legacy.read_bytes(), data)

    def test_failed_publish_reports_error_and_allows_retry(self):
        self.book.save(self.legacy)
        with patch.object(Path, 'rename', side_effect=FileNotFoundError):
            with self.assertRaisesRegex(ValueError, '旧版术语库迁移失败'):
                Glossary.load(self.path)
        self.assertEqual(list(self.path.parent.iterdir()), [])
        self.assertEqual(Glossary.load(self.path).terms, self.book.terms)

    def test_concurrently_created_file_wins(self):
        self.book.save(self.legacy)
        winner = Glossary([Term(en='Northlight')])
        rename = Path.rename

        def concurrent_save(source, target):
            winner.save(target)
            return rename(source, target)

        with patch.object(Path, 'rename', concurrent_save):
            self.assertEqual(Glossary.load(self.path).terms, winner.terms)
        self.assertEqual(Glossary.load(self.path).terms, winner.terms)

    def test_scene_groups_and_portable_encrypted_roundtrip_and_merge(self):
        book = Glossary([
            Term('起订量', 'MOQ', True, '外贸报价'),
            Term(en='Northlight', enabled=True, group='产品'),
            Term('样品', 'sample', False, '通用'),
        ])
        self.assertEqual(book.groups, ('外贸报价', '产品'))
        self.assertEqual(book.terms[2].group, '')  # 通用 normalizes to default empty group

        with self.assertRaises(ValueError):
            book.export_portable('123')

        blob = book.export_portable('sync-pass-2026')
        self.assertTrue(blob.startswith(b'DLG1'))
        self.assertNotIn(b'Northlight', blob)
        restored = Glossary.import_portable(blob, 'sync-pass-2026')
        self.assertEqual(restored.terms, book.terms)

        # Wrong passphrase or tampered byte fails MAC verification cleanly.
        with self.assertRaises(ValueError):
            Glossary.import_portable(blob, 'wrong-pass')
        tampered = bytearray(blob)
        tampered[40] ^= 0xFF
        with self.assertRaises(ValueError):
            Glossary.import_portable(bytes(tampered), 'sync-pass-2026')

        # Merge deduplicates case-insensitively and imports conflicting enabled terms disabled.
        extra = Glossary([
            Term(en='northlight', enabled=True, group='产品'),
            Term('起订量', 'minimum order quantity', True, '外贸报价'),
            Term(en='Blueport', enabled=True, group='客户'),
        ])
        merged, added = book.merge(extra)
        self.assertEqual(added, 2)
        self.assertEqual(len(merged.terms), 5)
        conflict = next(t for t in merged.terms if t.en == 'minimum order quantity')
        self.assertFalse(conflict.enabled)
        blueport = next(t for t in merged.terms if t.en == 'Blueport')
        self.assertTrue(blueport.enabled)
        self.assertEqual(blueport.group, '客户')


if __name__ == '__main__':
    unittest.main()
