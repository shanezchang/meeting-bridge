"""Session vocabulary with scene groups and encrypted local/portable persistence."""
import hashlib
import hmac
import json
import os
import sys
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from opencc import OpenCC
from PySide6.QtCore import QIODevice, QSaveFile

if sys.platform == 'darwin':
    from duologue.mac_native import protect, unprotect
    PATH = Path.home() / 'Library' / 'Application Support' / 'dev.walle.yisheng' / 'glossary.dat'
else:
    import pywintypes
    import win32crypt
    PATH = Path(os.environ['LOCALAPPDATA']) / 'Duologue' / 'glossary.dat'

    def protect(data):
        try:
            return win32crypt.CryptProtectData(data, 'Duologue', None, None, None, 1)
        except pywintypes.error as exc:
            raise OSError from exc

    def unprotect(data):
        try:
            return win32crypt.CryptUnprotectData(data, None, None, None, 1)[1]
        except pywintypes.error as exc:
            raise OSError from exc

MAX_ROWS = 500
MAX_ACTIVE = 100
_PORTABLE_MAGIC = b'DLG1'
_PBKDF2_ITERS = 200_000
simplify = OpenCC('t2s').convert


def _has_han(text):
    return any(unicodedata.name(c, '').startswith('CJK ') for c in text)


def _clean_group(value: str) -> str:
    text = ' '.join(unicodedata.normalize('NFKC', str(value or '')).split())[:24]
    return '' if text in ('通用', 'General') else text


@dataclass(frozen=True)
class Term:
    zh: str = ''
    en: str = ''
    enabled: bool = True
    group: str = ''

    @property
    def fields(self):
        return (self.zh, self.en) if self.zh else (self.en, '')

    @classmethod
    def from_words(cls, word, translation='', enabled=True, group=''):
        word, translation = word.strip(), translation.strip()
        clean_group = _clean_group(group)
        if word.casefold() == translation.casefold():
            translation = ''
        if word and not _has_han(word) and (not translation or _has_han(translation)):
            return cls(translation, word, enabled, clean_group)
        return cls(word, translation, enabled, clean_group)


def _word(text, chinese, row):
    text = unicodedata.normalize('NFKC', text).strip()
    if not text:
        return ''
    if len(text) > 60 or not text.isprintable() or not any(c.isalpha() for c in text):
        raise ValueError(f'第 {row} 行：每个词限 60 字，不能只含数字或符号。')
    for char in text:
        if not char.isalpha():
            continue
        name = unicodedata.name(char, '')
        if 'LATIN ' not in name and not (chinese and name.startswith('CJK ')):
            raise ValueError(f'第 {row} 行：请使用中文或英文，指定译法时请填对应的另一种语言。')
    text = ' '.join(text.split())
    return simplify(text) if chinese else text


def _read_if_present(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _xor_ctr(data: bytes, enc_key: bytes, nonce: bytes) -> bytes:
    """Stdlib SHA-256 CTR keystream XOR (identical across Windows & macOS)."""
    out = bytearray(len(data))
    blocks = (len(data) + 31) // 32
    pos = 0
    for counter in range(blocks):
        stream = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, 'big')).digest()
        chunk = data[pos:pos + 32]
        for i, b in enumerate(chunk):
            out[pos + i] = b ^ stream[i]
        pos += len(chunk)
    return bytes(out)


class Glossary:
    def __init__(self, rows=()):
        terms, owners = [], {}
        for row, item in enumerate(rows, 1):
            if row > MAX_ROWS:
                raise ValueError(f'最多保存 {MAX_ROWS} 条术语。')
            if not isinstance(item.enabled, bool):
                raise ValueError('词条状态格式不正确。')
            zh = _word(item.zh, True, row)
            en = _word(item.en, False, row)
            if not (zh or en):
                raise ValueError(f'第 {row} 行：请填写术语。')
            group = _clean_group(getattr(item, 'group', ''))
            term = Term.from_words(zh, en, item.enabled, group)
            if term.enabled:
                for direction, source in (('me', term.zh or term.en), ('them', term.en)):
                    if not source:
                        continue
                    owner = owners.setdefault((direction, source.casefold()), row)
                    if owner != row:
                        raise ValueError(f'第 {row} 行和第 {owner} 行有重复或冲突的词，请修改或停用一行。')
            terms.append(term)
        self.terms = tuple(terms)
        self.active = tuple(t for t in self.terms if t.enabled)
        if len(self.active) > MAX_ACTIVE or sum(len(t.zh) + len(t.en) for t in self.active) > 3000:
            raise ValueError(f'每次最多启用 {MAX_ACTIVE} 条、标准词合计 3000 字，请停用暂时不用的词。')

    @property
    def groups(self) -> tuple[str, ...]:
        seen = []
        for term in self.terms:
            if term.group and term.group not in seen:
                seen.append(term.group)
        return tuple(seen)

    def hints(self, leg):
        sources, names, pairs = [], [], []
        for term in self.active:
            if not term.zh:
                # One spelling for both speakers, even in a mixed Mandarin sentence.
                sources.append(term.en)
                names.append(term.en)
            elif term.en:
                pair = [term.zh, term.en] if leg == 'me' else [term.en, term.zh]
                sources.append(pair[0])
                pairs.append(pair)
            elif leg == 'me':
                sources.append(term.zh)
        parts = []
        if names:
            listed = ', '.join(json.dumps(n, ensure_ascii=False) for n in names)
            parts.append(f'Keep these product and proper names verbatim without literal translation: {listed}.')
        if pairs:
            mapped = '; '.join(f'{json.dumps(s, ensure_ascii=False)} as {json.dumps(t, ensure_ascii=False)}'
                               for s, t in pairs)
            parts.append(f'Use these preferred translations when spoken in context: {mapped}.')
        instruction = (' ' + ' '.join(parts)) if parts else ''
        return sources, instruction

    def _serialize_rows(self) -> bytes:
        rows = []
        for t in self.terms:
            entry = {'zh': t.zh, 'en': t.en, 'enabled': t.enabled}
            if t.group:
                entry['group'] = t.group
            rows.append(entry)
        return json.dumps(rows, ensure_ascii=False).encode('utf-8')

    def save(self, path):
        payload = self._serialize_rows()
        try:
            encrypted = protect(payload)
            path.parent.mkdir(parents=True, exist_ok=True)
            file = QSaveFile(str(path))
            if not file.open(QIODevice.WriteOnly) or file.write(encrypted) != len(encrypted) or not file.commit():
                raise OSError
        except OSError:
            raise ValueError('无法保存术语库，请检查本机加密与存储权限。') from None

    def export_portable(self, passphrase: str) -> bytes:
        """Encrypt glossary with a user passphrase for cross-platform Windows <-> macOS transfer."""
        pwd = str(passphrase or '')
        if len(pwd.strip()) < 4:
            raise ValueError('迁移口令至少需要 4 个字符。')
        salt = os.urandom(16)
        nonce = os.urandom(16)
        derived = hashlib.pbkdf2_hmac('sha256', pwd.encode('utf-8'), salt, _PBKDF2_ITERS, dklen=64)
        ciphertext = _xor_ctr(self._serialize_rows(), derived[:32], nonce)
        body = _PORTABLE_MAGIC + salt + nonce + ciphertext
        tag = hmac.new(derived[32:], body, 'sha256').digest()
        return body + tag

    @classmethod
    def import_portable(cls, blob: bytes, passphrase: str) -> 'Glossary':
        """Decrypt and validate a portable glossary bundle created on Windows or macOS."""
        pwd = str(passphrase or '')
        min_len = len(_PORTABLE_MAGIC) + 16 + 16 + 32
        if not isinstance(blob, (bytes, bytearray)) or len(blob) < min_len or blob[:4] != _PORTABLE_MAGIC:
            raise ValueError('不是有效的 Duologue 加密词库文件。')
        salt = bytes(blob[4:20])
        nonce = bytes(blob[20:36])
        ciphertext = bytes(blob[36:-32])
        tag = bytes(blob[-32:])
        derived = hashlib.pbkdf2_hmac('sha256', pwd.encode('utf-8'), salt, _PBKDF2_ITERS, dklen=64)
        expected = hmac.new(derived[32:], bytes(blob[:-32]), 'sha256').digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError('口令不正确或文件已损坏。')
        try:
            rows = json.loads(_xor_ctr(ciphertext, derived[:32], nonce).decode('utf-8'))
            if not isinstance(rows, list):
                raise ValueError
            return cls(Term(row['zh'], row['en'], row['enabled'], row.get('group', '')) for row in rows)
        except (ValueError, TypeError, KeyError, UnicodeDecodeError):
            raise ValueError('加密词库内容格式无效。') from None

    def merge(self, other: 'Glossary') -> tuple['Glossary', int]:
        """Merge imported terms with case-insensitive deduplication; overflow/conflicts import disabled."""
        existing = list(self.terms)
        seen_pairs = {(t.zh.casefold(), t.en.casefold()) for t in existing}
        active_sources = set()
        active_count = len(self.active)
        active_chars = sum(len(t.zh) + len(t.en) for t in self.active)
        for t in self.active:
            if t.zh or t.en:
                active_sources.add(('me', (t.zh or t.en).casefold()))
            if t.en:
                active_sources.add(('them', t.en.casefold()))

        added = 0
        for item in other.terms:
            if len(existing) >= MAX_ROWS:
                break
            pair_key = (item.zh.casefold(), item.en.casefold())
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            want_on = item.enabled
            if want_on:
                keys = []
                if item.zh or item.en:
                    keys.append(('me', (item.zh or item.en).casefold()))
                if item.en:
                    keys.append(('them', item.en.casefold()))
                char_cost = len(item.zh) + len(item.en)
                if (active_count + 1 > MAX_ACTIVE or active_chars + char_cost > 3000
                        or any(k in active_sources for k in keys)):
                    want_on = False
                else:
                    active_count += 1
                    active_chars += char_cost
                    active_sources.update(keys)
            existing.append(Term(item.zh, item.en, want_on, item.group))
            added += 1
        return Glossary(existing), added

    @classmethod
    def _decode(cls, data):
        rows = json.loads(unprotect(data))
        if not isinstance(rows, list):
            raise ValueError
        return cls(Term(row['zh'], row['en'], row['enabled'], row.get('group', '')) for row in rows)

    @classmethod
    def load(cls, path):
        error = '术语库无法读取'
        try:
            data = _read_if_present(path)
            if data is not None:
                return cls._decode(data)
            if sys.platform != 'win32' or path != PATH:
                return cls()

            error = '旧版术语库迁移失败'
            data = _read_if_present(path.parent.with_name('MeetingBridge') / path.name)
            if data is None:
                return cls()
            book = cls._decode(data)
            path.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=path.parent) as folder:
                staged = Path(folder) / path.name
                staged.write_bytes(data)
                # On Windows rename publishes the validated ciphertext without replacing a racing writer.
                try:
                    staged.rename(path)
                except FileExistsError:
                    return cls._decode(path.read_bytes())
            return book
        except (OSError, ValueError, TypeError, KeyError):
            raise ValueError(f'{error}，原文件未改动。请核对登录用户和本机权限。') from None
