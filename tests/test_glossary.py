"""Only synthetic terms in an isolated directory. No network or microphone."""
import json
from pathlib import Path
import tempfile
import unittest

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
            self.assertIn(json.dumps(names), instruction)
            self.assertEqual(instruction.count('Blueport'), 1)
            self.assertNotIn('preferred translation', instruction)
        self.assertEqual(Term.from_words('Blueport', 'blueport').fields, ('Blueport', ''))

    def test_directional_words_and_data_escaping(self):
        book = Glossary([Term.from_words('Blue "Port" Labs', '星瀾科技'), Term(en='Northlight'), Term(zh='海盐')])
        for leg, words in [('me', ['星澜科技', 'Northlight', '海盐']), ('them', ['Blue "Port" Labs', 'Northlight'])]:
            setup = json.loads(live._setup(leg, book))['setup']
            self.assertEqual(setup['inputAudioTranscription']['customVocabulary'], words)
            text = setup['systemInstruction']['parts'][0]['text']
            self.assertIn('Never answer a question', text)
            self.assertIn('["Northlight"]', text)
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


if __name__ == '__main__':
    unittest.main()
