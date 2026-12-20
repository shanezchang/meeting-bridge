"""Local non-secret preferences: voice, translation engine, meeting context, and cloned voice ID."""
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from duologue.i18n import (DEFAULT_LANG, ENGINE_LABELS_EN, LANGS, VOICE_LABELS_EN,
                           detect_os_lang, tr)

if sys.platform == 'darwin':
    PATH = Path.home() / 'Library' / 'Application Support' / 'dev.walle.yisheng' / 'settings.json'
else:
    PATH = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'Duologue' / 'settings.json'

# Verified Google Extended Voice Library presets supported by both
# gemini-4-live-translate (speechConfig) and gemini-3.8-flash-lite-tts.
VOICES = (
    ('auto', '自动复刻本人声线', '默认由 Gemini 即时模仿你的音色、节奏与语调，无需提前录音'),
    ('Erinome', '女声 · 清晰精准', '吐字清晰、稳重专业，固定女声不漂移'),
    ('Kore', '女声 · 商务干练', '坚定直接、节奏利落，适合汇报与谈判'),
    ('Sulafat', '女声 · 温和亲切', '温暖自然、亲和力强，适合日常沟通'),
    ('Gacrux', '女声 · 成熟专业', '成熟沉稳、有权威感，适合对外沟通'),
    ('Aoede', '女声 · 轻松自然', '轻快随和，适合轻松讨论'),
    ('Algieba', '男声 · 沉稳商务', '音色圆润沉稳，适合商务顾问场景'),
    ('Iapetus', '男声 · 清晰明快', '发音清晰干脆，适合技术沟通'),
    ('Achird', '男声 · 友好自然', '温和亲切，适合团队交流'),
)
VOICE_IDS = frozenset(v[0] for v in VOICES)
DEFAULT_VOICE = 'auto'
TTS_FALLBACK_VOICE = 'Erinome'

ENGINES = (
    ('fast', '极速同传', '边说边译，约 1.9 秒开口，适合高频连续对话'),
    ('smart', '高精精译', '专用实时识别 + 文本大模型精译 + 流式语音，输入法级识别与去口癖纠错'),
)
ENGINE_IDS = frozenset(e[0] for e in ENGINES)
DEFAULT_ENGINE = 'fast'

MAX_CONTEXT_CHARS = 200
_VOICE_ID_RE = re.compile(r'^[A-Za-z0-9_\-]{4,128}$')


def _clean_line(value: str, limit: int) -> str:
    return ' '.join(str(value or '').split())[:limit]


def _clean_voice_id(value: str) -> str:
    text = str(value or '').strip()
    return text if _VOICE_ID_RE.match(text) else ''


@dataclass(frozen=True)
class Settings:
    voice: str = DEFAULT_VOICE
    engine: str = DEFAULT_ENGINE
    context: str = ''
    cloned_voice_id: str = ''
    cloned_voice_name: str = ''
    lang: str = DEFAULT_LANG
    onboarding_seen: bool = False

    def normalized(self) -> 'Settings':
        cloned_id = _clean_voice_id(self.cloned_voice_id)
        cloned_name = _clean_line(self.cloned_voice_name, 40) if cloned_id else ''
        if cloned_id and not cloned_name:
            cloned_name = '本人专属声线'
        valid_voices = VOICE_IDS | ({cloned_id} if cloned_id else set())
        voice = self.voice if self.voice in valid_voices else DEFAULT_VOICE
        engine = self.engine if self.engine in ENGINE_IDS else DEFAULT_ENGINE
        # Google's replicated voice IDs work on Gemini 3.8 TTS (smart), not gemini-4-live-translate (fast).
        if cloned_id and voice == cloned_id:
            engine = 'smart'
        context = _clean_line(self.context, MAX_CONTEXT_CHARS)
        lang = self.lang if self.lang in LANGS else DEFAULT_LANG
        return Settings(
            voice=voice,
            engine=engine,
            context=context,
            cloned_voice_id=cloned_id,
            cloned_voice_name=cloned_name,
            lang=lang,
            onboarding_seen=bool(self.onboarding_seen),
        )

    def is_cloned_voice(self, voice_id: str | None = None) -> bool:
        target = self.voice if voice_id is None else voice_id
        return bool(self.cloned_voice_id and target == self.cloned_voice_id)

    def voice_choices(self, lang: str | None = None) -> tuple[tuple[str, str, str], ...]:
        """Return ordered (id, label, desc) tuples localized for `lang`."""
        clean = self.normalized()
        active_lang = lang or clean.lang
        base = tuple(
            (vid, VOICE_LABELS_EN[vid][0], VOICE_LABELS_EN[vid][1]) if (active_lang == 'en' and vid in VOICE_LABELS_EN)
            else (vid, lbl, desc)
            for vid, lbl, desc in VOICES
        )
        if not clean.cloned_voice_id:
            return base
        cloned_entry = (
            clean.cloned_voice_id,
            f'{tr("cloned_prefix", active_lang)}{clean.cloned_voice_name}',
            tr('cloned_desc', active_lang),
        )
        return (base[0], cloned_entry, *base[1:])

    def engine_choices(self, lang: str | None = None) -> tuple[tuple[str, str, str], ...]:
        active_lang = lang or self.lang
        return tuple(
            (eid, ENGINE_LABELS_EN[eid][0], ENGINE_LABELS_EN[eid][1]) if (active_lang == 'en' and eid in ENGINE_LABELS_EN)
            else (eid, lbl, desc)
            for eid, lbl, desc in ENGINES
        )

    def tts_voice(self) -> str:
        """TTS always requires a concrete voice name or cloned voice ID."""
        clean = self.normalized()
        if clean.is_cloned_voice():
            return clean.cloned_voice_id
        return TTS_FALLBACK_VOICE if clean.voice == 'auto' or clean.voice not in VOICE_IDS else clean.voice


def load_settings(path: Path = PATH, *, default_lang: str | None = None) -> Settings:
    fallback_lang = default_lang if default_lang in LANGS else DEFAULT_LANG
    try:
        if not path.exists():
            return Settings(lang=fallback_lang).normalized()
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            return Settings(lang=fallback_lang).normalized()
        return Settings(
            voice=str(raw.get('voice', DEFAULT_VOICE)),
            engine=str(raw.get('engine', DEFAULT_ENGINE)),
            context=str(raw.get('context', '')),
            cloned_voice_id=str(raw.get('cloned_voice_id', '')),
            cloned_voice_name=str(raw.get('cloned_voice_name', '')),
            lang=str(raw.get('lang', fallback_lang)),
            onboarding_seen=bool(raw.get('onboarding_seen', False)),
        ).normalized()
    except (OSError, ValueError, TypeError):
        return Settings(lang=fallback_lang).normalized()


def save_settings(settings: Settings, path: Path = PATH) -> None:
    clean = settings.normalized()
    data = json.dumps(asdict(clean), ensure_ascii=False, indent=2).encode('utf-8')
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as folder:
            staged = Path(folder) / path.name
            staged.write_bytes(data)
            staged.replace(path)
    except OSError:
        pass  # Non-critical preference write must never break startup or a call.
