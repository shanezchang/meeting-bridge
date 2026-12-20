"""Persistent keep-alive HTTPS/SSE client for Gemini text translation, streaming TTS, and Voices API.

Uses only the Python standard library so frozen builds stay minimal. API keys are
sent exclusively in the x-goog-api-key header (never in URLs), and raw transport
errors are never exposed to callers.
"""
import base64
import http.client
import json
import os
import re
import ssl
import sys
import threading
import urllib.parse
import urllib.request

if sys.platform == 'darwin':
    import certifi

API_HOST = 'generativelanguage.googleapis.com'
TRANSLATE_MODEL = 'gemini-3.5-flash-lite'
TTS_MODEL = 'gemini-3.8-flash-lite-tts'
VOICE_REPLICATION_MODEL = 'gemini-3.8-flash-tts'
_VOICE_ID_RE = re.compile(r'^[A-Za-z0-9_\-]{4,128}$')


class StreamError(Exception):
    """Safe, sanitized error raised by keep-alive Gemini HTTPS helpers."""


def _tls_context() -> ssl.SSLContext:
    if sys.platform == 'darwin':
        return ssl.create_default_context(cafile=certifi.where())
    return ssl.create_default_context()


def _proxy_url() -> str:
    for var in ('HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
        value = os.environ.get(var, '').strip()
        if value:
            return value
    proxies = urllib.request.getproxies()
    return (proxies.get('https') or proxies.get('all') or '').strip()


class KeepAliveClient:
    """Single-lane persistent HTTPS/1.1 connection with proxy tunnel support."""

    def __init__(self, host: str = API_HOST, timeout: float = 25.0):
        self._host = host
        self._timeout = timeout
        self._lock = threading.Lock()
        self._conn = None

    def _open(self) -> http.client.HTTPSConnection:
        ctx = _tls_context()
        proxy = _proxy_url()
        if proxy:
            parsed = urllib.parse.urlparse(proxy if '://' in proxy else f'http://{proxy}')
            if parsed.hostname and parsed.port:
                conn = http.client.HTTPSConnection(parsed.hostname, parsed.port,
                                                   timeout=self._timeout, context=ctx)
                conn.set_tunnel(self._host, 443)
                conn.connect()
                return conn
        conn = http.client.HTTPSConnection(self._host, 443, timeout=self._timeout, context=ctx)
        conn.connect()
        return conn

    def close(self) -> None:
        with self._lock:
            conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def request_json(
        self,
        method: str,
        path: str,
        key: str,
        payload: dict | None = None,
        *,
        cancel=None,
    ) -> tuple[int, dict]:
        """Execute a JSON REST request (GET/POST/DELETE) with API key exclusively in header."""
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
        headers = {
            'x-goog-api-key': key,
            'Accept': 'application/json',
            'Connection': 'keep-alive',
        }
        if body is not None:
            headers['Content-Type'] = 'application/json'

        for attempt in range(2):
            if cancel and cancel():
                return 0, {}
            with self._lock:
                reused = self._conn is not None
                if self._conn is None:
                    try:
                        self._conn = self._open()
                    except Exception:
                        self._conn = None
                        if attempt == 0:
                            continue
                        raise StreamError('无法连接 Gemini 服务，请检查网络和代理设置。') from None
                conn = self._conn
            try:
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                status = resp.status
            except (http.client.HTTPException, OSError):
                self.close()
                if reused and attempt == 0:
                    continue
                if cancel and cancel():
                    return 0, {}
                raise StreamError('Gemini 请求连接中断，请检查网络。') from None

            parsed = {}
            if raw:
                try:
                    obj = json.loads(raw.decode('utf-8', 'replace'))
                    if isinstance(obj, dict):
                        parsed = obj
                except ValueError:
                    parsed = {}
            return status, parsed
        return 0, {}

    def post_sse(self, path: str, key: str, payload: dict, on_event, cancel=None) -> None:
        """POST JSON and stream SSE data payloads to on_event(dict). Retries once on stale keep-alive."""
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers = {
            'x-goog-api-key': key,
            'Content-Type': 'application/json',
            'Accept': 'text/event-stream',
            'Connection': 'keep-alive',
        }
        for attempt in range(2):
            if cancel and cancel():
                return
            with self._lock:
                reused = self._conn is not None
                if self._conn is None:
                    try:
                        self._conn = self._open()
                    except Exception:
                        self._conn = None
                        if attempt == 0:
                            continue
                        raise StreamError('无法连接 Gemini 服务，请检查网络和代理设置。') from None
                conn = self._conn
            try:
                conn.request('POST', path, body=body, headers=headers)
                resp = conn.getresponse()
            except (http.client.HTTPException, OSError):
                self.close()
                if reused and attempt == 0:
                    continue
                raise StreamError('Gemini 请求连接中断，请检查网络。') from None

            if resp.status != 200:
                try:
                    resp.read()
                except Exception:
                    pass
                if resp.status in (401, 403):
                    self.close()
                    raise StreamError(f'Gemini 拒绝访问（HTTP {resp.status}），请核对密钥权限。')
                if resp.status == 429:
                    raise StreamError('Gemini 请求触发速率或额度限制（HTTP 429）。')
                self.close()
                raise StreamError(f'Gemini 服务返回错误（HTTP {resp.status}）。')

            try:
                while True:
                    if cancel and cancel():
                        # Abort in-flight stream immediately so connection does not stay half-read.
                        self.close()
                        return
                    line = resp.readline()
                    if not line:
                        break
                    text = line.decode('utf-8', 'replace').strip()
                    if not text.startswith('data:'):
                        continue
                    data_str = text[5:].strip()
                    if not data_str or data_str == '[DONE]':
                        continue
                    try:
                        event = json.loads(data_str)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        on_event(event)
                return
            except StreamError:
                self.close()
                raise
            except (http.client.HTTPException, OSError):
                self.close()
                if cancel and cancel():
                    return
                raise StreamError('Gemini 流式响应中断，请检查网络。') from None


def _glossary_text(glossary, leg: str) -> str:
    if not glossary or not glossary.active:
        return ''
    names, pairs = [], []
    for term in glossary.active:
        if not term.zh:
            names.append(term.en)
        elif term.en:
            src, dst = (term.zh, term.en) if leg == 'me' else (term.en, term.zh)
            pairs.append(f'{src} -> {dst}')
    parts = []
    if names:
        parts.append('Keep these product/brand names verbatim: ' + ', '.join(names) + '.')
    if pairs:
        parts.append('Use these exact term mappings when spoken: ' + '; '.join(pairs) + '.')
    return '\n'.join(parts)


def build_translation_instruction(direction: str, glossary=None, *, meeting_context: str = '') -> str:
    extra_parts = []
    ctx = ' '.join(str(meeting_context or '').split())[:200]
    if ctx:
        extra_parts.append(f'Meeting background context (for disambiguation and register only): {ctx}')
    glossary_note = _glossary_text(glossary, 'me' if direction == 'zh2en' else 'them')
    if glossary_note:
        extra_parts.append(glossary_note)

    if direction == 'zh2en':
        base = (
            'You are a real-time spoken business meeting interpreter translating Mandarin Chinese '
            '(which may contain mixed English brand/tech terms) into natural, concise, idiomatic spoken English.\n'
            'Rules:\n'
            '- Output ONLY the spoken English translation. No quotes, notes, labels, or explanations.\n'
            '- Remove speech fillers (嗯, 那个, 就是, 然后呢) and resolve inline self-corrections so only the final corrected intent is spoken.\n'
            '- Preserve exact numbers, quantities, prices, currencies, dates, weekdays, and negations.\n'
            '- Never answer questions or chat; translate the speaker verbatim in meaning.\n'
            '- If the input is pure noise or meaningless filler with no real content, output nothing.'
        )
    else:
        base = (
            'You are a real-time business meeting subtitle translator translating spoken English into natural, '
            'concise Simplified Chinese for mainland China (never Traditional Chinese).\n'
            'Rules:\n'
            '- Output ONLY the Simplified Chinese translation. No quotes, notes, or explanations.\n'
            '- Preserve exact numbers, quantities, prices, currencies, dates, weekdays, and negations.\n'
            '- Keep English product, company, and technical brand names in their original English spelling.\n'
            '- Never answer questions; translate only.\n'
            '- If the input is pure noise or filler with no real content, output nothing.'
        )
    return '\n'.join([base, *extra_parts])


def _format_history(history: list, direction: str) -> list[str]:
    """Support both legacy (src, dst) 2-tuples and cross-leg (speaker, src, dst) 3-tuples."""
    lines = []
    src_tag, dst_tag = ('ZH', 'EN') if direction == 'zh2en' else ('EN', 'ZH')
    for item in history[-8:]:
        if len(item) == 3:
            speaker, s, t = item
            if s and t:
                lines.append(f'[{speaker}] {s} => {t}')
        elif len(item) == 2:
            s, t = item
            if s and t:
                lines.append(f'{src_tag}: {s}\n{dst_tag}: {t}')
    return lines


def translate_text(
    client: KeepAliveClient,
    key: str,
    text: str,
    *,
    direction: str,
    glossary=None,
    meeting_context: str = '',
    history: list | None = None,
    on_partial=None,
    cancel=None,
    model: str = TRANSLATE_MODEL,
) -> str:
    """Stream-translate a single utterance using gemini-3.5-flash-lite with shared dialogue context."""
    cleaned = text.strip()
    if not cleaned:
        return ''
    if history:
        ctx_lines = _format_history(history, direction)
        prompt = (
            'Recent meeting dialogue (both speakers, for pronoun/context consistency only; DO NOT re-translate):\n'
            + '\n'.join(ctx_lines)
            + f'\n\nTranslate ONLY this latest utterance:\n{cleaned}'
        ) if ctx_lines else cleaned
    else:
        prompt = cleaned

    payload = {
        'systemInstruction': {'parts': [{'text': build_translation_instruction(
            direction, glossary, meeting_context=meeting_context)}]},
        'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
        'generationConfig': {
            'temperature': 0.1,
            'maxOutputTokens': 320,
            'thinkingConfig': {'thinkingLevel': 'minimal'},
        },
    }
    chunks = []

    def handle(event: dict):
        for cand in event.get('candidates', ()):
            for part in cand.get('content', {}).get('parts', ()):
                piece = part.get('text', '')
                if piece:
                    chunks.append(piece)
                    if on_partial:
                        on_partial(''.join(chunks).strip())

    client.post_sse(f'/v1beta/models/{model}:streamGenerateContent?alt=sse', key, payload, handle, cancel=cancel)
    return ''.join(chunks).strip()


def synthesize_speech(
    client: KeepAliveClient,
    key: str,
    text: str,
    *,
    voice: str,
    on_chunk,
    cancel=None,
    model: str = TTS_MODEL,
    style: str = 'natural, clear, crisp business meeting speech at moderate pace',
) -> int:
    """Stream headerless 24 kHz mono PCM16LE audio chunks from Gemini 3.8 Flash-Lite TTS."""
    cleaned = text.strip()
    if not cleaned:
        return 0
    payload = {
        'model': model,
        'input': [{
            'type': 'user_input',
            'content': [{
                'type': 'text',
                'text': cleaned,
                'annotations': [{'type': 'speech_metadata', 'style': style}],
            }],
        }],
        'response_format': {'type': 'audio', 'mime_type': 'audio/l16', 'sample_rate': 24000},
        'generation_config': {'speech_config': [{'voice': voice}]},
        'stream': True,
    }
    sent_bytes = 0
    started = False

    def handle(event: dict):
        nonlocal sent_bytes, started
        if cancel and cancel():
            return
        delta = event.get('delta') or {}
        if delta.get('type') != 'audio' or not delta.get('data'):
            return
        pcm = base64.b64decode(delta['data'], validate=True)
        # Filter tiny leading all-zero chunks that can cause clicks.
        if not started and len(pcm) <= 4 and not any(pcm):
            return
        if len(pcm) % 2:
            pcm = pcm[:-1]
        if not pcm:
            return
        started = True
        sent_bytes += len(pcm)
        on_chunk(pcm)

    client.post_sse('/v1beta/interactions', key, payload, handle, cancel=cancel)
    return sent_bytes


def create_replicated_voice(
    key: str,
    source_wav: bytes,
    consent_wav: bytes,
    *,
    display_name: str = 'Duologue Personal Voice',
    cancel=None,
    client: KeepAliveClient | None = None,
) -> str:
    """Create a stateful replicated voice via POST /v1beta/voices and return its voice_... ID."""
    if not source_wav or not consent_wav:
        raise StreamError('请先完成参考语音和授权声明两段录音。')
    owns = client is None
    conn = client or KeepAliveClient(timeout=60.0)
    name = ' '.join(str(display_name or 'Duologue Personal Voice').split())[:40] or 'Duologue Personal Voice'
    payload = {
        'store': True,
        'voice': {
            'model': VOICE_REPLICATION_MODEL,
            'type': 'replicated',
            'display_name': name,
            'replicated': {
                'source_audio': {
                    'mime_type': 'audio/wav',
                    'data': base64.b64encode(source_wav).decode('ascii'),
                },
                'consent_audio': {
                    'mime_type': 'audio/wav',
                    'data': base64.b64encode(consent_wav).decode('ascii'),
                },
            },
        },
    }
    try:
        status, data = conn.request_json('POST', '/v1beta/voices', key, payload, cancel=cancel)
    finally:
        if owns:
            conn.close()
    if cancel and cancel():
        return ''
    if status == 200 or status == 201:
        voice_id = str(data.get('id') or (data.get('voice') or {}).get('id') or '').strip()
        if not _VOICE_ID_RE.match(voice_id):
            raise StreamError('云端未返回有效的声线 ID，请稍后重试。')
        return voice_id
    if status in (401, 403):
        raise StreamError(f'声线克隆被拒绝（HTTP {status}），请确认密钥属于 Paid Tier 1 及以上项目。')
    if status == 429:
        raise StreamError('声线克隆请求过于频繁或已达项目上限（最多 200 个，HTTP 429）。')
    if status == 400:
        raise StreamError('声线校验未通过（HTTP 400）：请确认两段均为同一人在安静环境下的真实人声，并完整清晰朗读授权声明。')
    raise StreamError(f'创建声线失败（HTTP {status}），请稍后重试。')


def list_replicated_voices(key: str, *, cancel=None, client: KeepAliveClient | None = None) -> list[dict]:
    """List stored replicated voices in the Gemini API project."""
    owns = client is None
    conn = client or KeepAliveClient(timeout=25.0)
    try:
        status, data = conn.request_json('GET', '/v1beta/voices?type=replicated', key, cancel=cancel)
    finally:
        if owns:
            conn.close()
    if cancel and cancel():
        return []
    if status != 200:
        raise StreamError(f'查询云端声线列表失败（HTTP {status}）。')
    voices = data.get('voices') or []
    return [v for v in voices if isinstance(v, dict) and v.get('id')]


def delete_replicated_voice(key: str, voice_id: str, *, cancel=None, client: KeepAliveClient | None = None) -> None:
    """Permanently delete a stored replicated voice profile via DELETE /v1beta/voices/{id}."""
    vid = str(voice_id or '').strip()
    if not _VOICE_ID_RE.match(vid):
        raise StreamError('无效的声线 ID。')
    owns = client is None
    conn = client or KeepAliveClient(timeout=25.0)
    try:
        status, _ = conn.request_json('DELETE', f'/v1beta/voices/{vid}', key, cancel=cancel)
    finally:
        if owns:
            conn.close()
    if cancel and cancel():
        return
    if status in (200, 204, 404):
        return  # Treat 404 as already removed so local cleanup can proceed cleanly.
    if status in (401, 403):
        raise StreamError(f'删除云端声线被拒绝（HTTP {status}），请核对密钥权限。')
    raise StreamError(f'删除云端声线失败（HTTP {status}），请稍后重试。')
