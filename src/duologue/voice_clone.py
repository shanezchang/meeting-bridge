"""Guided 15-second personal voice cloning dialog using Google Gemini Voices API.

Records two in-memory 24 kHz mono 16-bit WAV clips on the selected physical mic
(reference speech + Google's mandatory verbatim consent statement), creates a
persistent replicated voice (`store=True`), previews it through verified
physical headphones, and supports immediate cloud deletion (`DELETE /v1beta/voices/{id}`).

Raw recordings never touch disk and are zeroed out as soon as upload finishes or
the dialog closes.
"""
import io
from math import log10
from struct import iter_unpack
import threading
from time import monotonic
import wave

from PySide6.QtCore import Qt, QThread, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QProgressBar, QPushButton, QSizePolicy, QVBoxLayout,
)

from duologue import live
from duologue.http_stream import (KeepAliveClient, StreamError, create_replicated_voice,
                                  delete_replicated_voice, synthesize_speech)
from duologue.prefs import DEFAULT_VOICE, Settings
from duologue.ui import MACOS, text_label

_RATE = 24_000
_FRAME_BYTES = 2_400  # 50 ms mono PCM16 @ 24 kHz
_FLOOR_DB = -60
_AUDIBLE_RMS = 104  # ~-50 dBFS
_STARTUP_TIMEOUT = 65.0 if MACOS else 6.0

_SOURCE_MIN_SEC = 10.0
_SOURCE_MAX_SEC = 18.0
_CONSENT_MIN_SEC = 2.5
_CONSENT_MAX_SEC = 12.0

CONSENT_PHRASES = (
    ('zh-CN', '中文授权句', '我是此声音的拥有者并授权谷歌使用此声音创建语音合成模型'),
    ('en-US', 'English', 'I am the owner of this voice and I consent to Google using this voice to create a synthetic voice model.'),
)
_SAMPLE_SCRIPT = (
    '「大家好，今天我们主要沟通下一季度的合作方案与交付节奏。'
    '重点确认产品规格、起订量、单价和物流周期，确保双方时间表对齐。'
    '如果细节确认无误，我们下周就能安排首批样品发出。」'
)
_PREVIEW_ENGLISH = (
    'Hi everyone, thanks for joining today. Our minimum order quantity is five hundred units, '
    'and we can ship the first batch of samples next Tuesday morning.'
)

_STYLE = """
QDialog { background: %(canvas)s; }
QLabel#warning { color: %(danger)s; }
QLabel#quote {
    background: %(control)s; color: %(ink)s; border: 1px solid %(rule)s;
    border-radius: 6px; padding: 8px 10px; font-size: 13px;
}
QLabel#consent_quote {
    background: %(control)s; color: %(accent)s; border: 1px solid %(accent)s;
    border-radius: 6px; padding: 8px 10px; font-size: 14px; font-weight: bold;
}
QLineEdit {
    background: %(surface)s; color: %(ink)s; border: 1px solid %(rule)s;
    border-radius: 6px; padding: 4px 9px; min-height: 28px;
}
QLineEdit:focus { border-color: %(accent)s; }
QProgressBar { background: %(control)s; border: none; border-radius: 3px; }
QProgressBar::chunk { background: %(accent)s; border-radius: 3px; }
"""


def pcm24_to_wav(pcm: bytes) -> bytes:
    """Wrap raw 24 kHz mono signed 16-bit PCM into an in-memory RIFF WAV byte string."""
    if len(pcm) % 2:
        pcm = pcm[:-1]
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(_RATE)
        wf.writeframes(pcm)
    return buf.getvalue()


def _dbfs(pcm: bytes) -> int:
    count = len(pcm) // 2
    if not count:
        return _FLOOR_DB
    power = sum(x * x for x, in iter_unpack('<h', pcm)) / count
    return max(_FLOOR_DB, round(10 * log10(max(1, power) / 32768 ** 2)))


def _is_audible(pcm: bytes) -> bool:
    samples = memoryview(pcm).cast('h')
    return bool(samples) and sum(v * v for v in samples) >= len(samples) * _AUDIBLE_RMS ** 2


def _zero_buffer(buf: bytearray | None) -> None:
    if buf is not None:
        for i in range(len(buf)):
            buf[i] = 0
        buf.clear()


def _wrapped(text: str, name: str = 'note') -> QLabel:
    label = text_label(text, name)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


class _CloneWorker(QThread):
    level = Signal(int, float)  # (dbfs, elapsed_seconds)
    progress = Signal(str)

    def __init__(self, parent, action: str, **kwargs):
        super().__init__(parent)
        self.action = action
        self.kwargs = kwargs
        self.cancel = threading.Event()
        self.finish_early = threading.Event()
        self.error = ''
        self.result = None

    def run(self):
        try:
            if self.cancel.is_set():
                return
            if self.action == 'record':
                self.result = self._record()
            elif self.action == 'create':
                self.result = self._create()
            elif self.action == 'delete':
                self._delete()
            elif self.action == 'preview':
                self._preview()
        except (live.CallError, StreamError, ValueError) as exc:
            self.error = str(exc)
        except Exception:
            self.error = {
                'record': '录音失败，请检查所选实体麦克风和系统权限。',
                'create': '创建云端声线失败，请检查网络、密钥和录音质量后重试。',
                'delete': '删除云端声线失败，请检查网络和密钥后重试。',
                'preview': '试听克隆声线失败，请确认已连接实体耳机并检查网络。',
            }.get(self.action, '操作失败，请重试。')

    def _record(self) -> tuple[bytearray, float]:
        mic = self.kwargs['mic']
        probe_inputs = self.kwargs['probe_inputs']
        min_sec = self.kwargs['min_sec']
        max_sec = self.kwargs['max_sec']
        max_frames = int(round(max_sec * 20))
        min_frames = int(round(min_sec * 20))
        frames = bytearray()
        audible_count = 0
        frame_count = 0
        deadline = monotonic() + _STARTUP_TIMEOUT
        started = False

        def stop_check():
            if self.cancel.is_set():
                return True
            if self.finish_early.is_set() and frame_count >= min_frames:
                return True
            return frame_count >= max_frames or monotonic() >= deadline

        def on_mic(pcm: bytes):
            nonlocal started, deadline, audible_count, frame_count
            if stop_check():
                return
            if len(pcm) != _FRAME_BYTES:
                raise ValueError('麦克风采集帧不完整，请重试。')
            if not started:
                started = True
                deadline = monotonic() + max_sec + 2.0
            frames.extend(pcm)
            frame_count += 1
            if _is_audible(pcm):
                audible_count += 1
            self.level.emit(_dbfs(pcm), frame_count / 20.0)

        probe_inputs(mic, None, on_mic, lambda _: None, stop_check)
        if self.cancel.is_set():
            _zero_buffer(frames)
            return bytearray(), 0.0
        duration = frame_count / 20.0
        if frame_count < min_frames:
            _zero_buffer(frames)
            raise ValueError(f'有效录音时长不足 {min_sec:.0f} 秒（当前 {duration:.1f} 秒），请重新录制。')
        min_audible = max(4, int(frame_count * 0.08))
        if audible_count < min_audible:
            _zero_buffer(frames)
            raise ValueError('未录到清晰人声，请检查麦克风是否静音后重录。')
        return frames, duration

    def _create(self) -> str:
        key = live._credential()
        if self.cancel.is_set():
            return ''
        self.progress.emit('正在上传两段录音并校验本人声纹…')
        source_wav = pcm24_to_wav(bytes(self.kwargs['source_pcm']))
        consent_wav = pcm24_to_wav(bytes(self.kwargs['consent_pcm']))
        return create_replicated_voice(
            key, source_wav, consent_wav,
            display_name=self.kwargs['display_name'],
            cancel=self.cancel.is_set,
        )

    def _delete(self) -> None:
        key = live._credential()
        if self.cancel.is_set():
            return
        self.progress.emit('正在从 Google 云端永久删除该声线…')
        delete_replicated_voice(key, self.kwargs['voice_id'], cancel=self.cancel.is_set)

    def _preview(self) -> None:
        key = live._credential()
        if self.cancel.is_set():
            return
        voice_id = self.kwargs['voice_id']
        preview_player = self.kwargs['preview_player']
        self.progress.emit('正在用你的克隆声线合成英文试听句…')
        client = KeepAliveClient()
        audio = bytearray()
        try:
            synthesize_speech(
                client, key, _PREVIEW_ENGLISH,
                voice=voice_id, on_chunk=audio.extend, cancel=self.cancel.is_set,
            )
        finally:
            client.close()
        if self.cancel.is_set():
            return
        if not audio:
            raise StreamError('未收到克隆声线音频，请确认云端声线未过期。')
        self.progress.emit('正在通过实体耳机播放克隆英文效果…')
        with preview_player(self.cancel) as player:
            try:
                for i in range(0, len(audio), _FRAME_BYTES):
                    if self.cancel.is_set():
                        break
                    player.write(bytes(audio[i:i + _FRAME_BYTES]))
            finally:
                if self.cancel.is_set():
                    player.abort()


class VoiceCloneDialog(QDialog):
    settings_updated = Signal(object)

    def __init__(self, parent, settings: Settings, mic, probe_inputs, preview_player):
        super().__init__(parent)
        self.lang = getattr(parent, 'lang', 'zh')
        en = self.lang == 'en'
        self.setWindowTitle('Duologue · 15-Second Personal Voice Clone' if en else 'Duologue · 15 秒永久克隆本人声线')
        colors = getattr(parent, 'colors', None)
        if colors:
            self.setStyleSheet(_STYLE % colors)
        self._settings = settings.normalized()
        self._mic = mic
        self._probe_inputs = probe_inputs
        self._preview_player = preview_player
        self._source_pcm: bytearray | None = None
        self._source_sec = 0.0
        self._consent_pcm: bytearray | None = None
        self._consent_sec = 0.0
        self._consent_lang = 1 if en else 0
        self.worker: _CloneWorker | None = None
        self._closed = False

        font = self.font()
        font.setFeature(QFont.Tag.fromString('tnum'), 1)
        self.setFont(font)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.addWidget(text_label('Personal Voice Cloning' if en else '永久个人声线克隆', 'brand'))
        header.addStretch()
        header.addWidget(text_label('Google Voices API · High-Precision Mode' if en else 'Google Voices API · 仅高精精译可用'))
        layout.addLayout(header)

        # Existing cloned voice management strip (visible only when a cloned voice is stored).
        self.existing_panel = QFrame()
        self.existing_panel.setObjectName('panel')
        ex_layout = QHBoxLayout(self.existing_panel)
        ex_layout.setContentsMargins(12, 8, 12, 8)
        ex_layout.setSpacing(8)
        self.existing_label = _wrapped('', 'field')
        self.preview_btn = QPushButton('Preview' if en else '耳机试听')
        self.preview_btn.setObjectName('small')
        self.delete_btn = QPushButton('Delete Cloud Voice' if en else '删除云端声线')
        self.delete_btn.setObjectName('small')
        ex_layout.addWidget(self.existing_label, 1)
        ex_layout.addWidget(self.preview_btn)
        ex_layout.addWidget(self.delete_btn)
        layout.addWidget(self.existing_panel)

        # Main 3-step workbench panel.
        panel = QFrame()
        panel.setObjectName('panel')
        grid = QGridLayout(panel)
        grid.setContentsMargins(12, 12, 12, 12)
        grid.setSpacing(8)
        grid.setColumnStretch(1, 1)

        # Row 0: Name
        name_lbl = text_label('Name' if en else '声线名称', 'field')
        name_lbl.setFixedWidth(56)
        grid.addWidget(name_lbl, 0, 0)
        self.name_input = QLineEdit(self._settings.cloned_voice_name or ('My Personal Voice' if en else '本人专属声线'))
        self.name_input.setMaxLength(40)
        self.name_input.setPlaceholderText('e.g. My Business Voice' if en else '例如：我的商务英文声线')
        grid.addWidget(self.name_input, 0, 1)

        # Row 1-3: Step 1 reference speech
        grid.addWidget(text_label('Step 1' if en else '第 1 步', 'field'), 1, 0, Qt.AlignTop)
        grid.addWidget(_wrapped(
            'Speak naturally for 10–18s in a quiet room on your selected mic (captures your voice timbre):' if en
            else '安静环境下用当前麦克风自然说 10–18 秒普通话（决定你的音色与语气），可照读下方示例：', 'field'
        ), 1, 1)
        self.script_box = _wrapped(_SAMPLE_SCRIPT, 'quote')
        grid.addWidget(self.script_box, 2, 1)
        self.rec_source_btn = QPushButton('Record 15s Sample' if en else '录制 15 秒参考语音')
        self.source_state = _wrapped('Not recorded yet (15s recommended)' if en else '尚未录制（建议 15 秒）')
        src_row = QHBoxLayout()
        src_row.setSpacing(10)
        src_row.addWidget(self.rec_source_btn)
        src_row.addWidget(self.source_state, 1)
        grid.addLayout(src_row, 3, 1)

        # Row 4-6: Step 2 mandatory Google consent phrase
        grid.addWidget(text_label('Step 2' if en else '第 2 步', 'field'), 4, 0, Qt.AlignTop)
        consent_head = QHBoxLayout()
        consent_head.setSpacing(8)
        consent_head.addWidget(_wrapped(
            'On the same mic, clearly read Google\'s exact consent phrase verbatim:' if en
            else '使用同一麦克风，一字不差地清晰朗读 Google 官方授权声明：', 'field'
        ), 1)
        self.lang_btn = QPushButton('Chinese phrase' if self._consent_lang else '切英文授权句')
        self.lang_btn.setObjectName('small')
        consent_head.addWidget(self.lang_btn)
        grid.addLayout(consent_head, 4, 1)
        self.consent_box = _wrapped(CONSENT_PHRASES[self._consent_lang][2], 'consent_quote')
        grid.addWidget(self.consent_box, 5, 1)
        self.rec_consent_btn = QPushButton('Record Consent' if en else '录制授权声明')
        self.consent_state = _wrapped('Not recorded yet (~4–8s)' if en else '尚未录制（读完即停，约 4–8 秒）')
        con_row = QHBoxLayout()
        con_row.setSpacing(10)
        con_row.addWidget(self.rec_consent_btn)
        con_row.addWidget(self.consent_state, 1)
        grid.addLayout(con_row, 6, 1)

        # Row 7: Live meter during recording
        grid.addWidget(text_label('Level' if en else '录音电平', 'field'), 7, 0)
        self.meter = QProgressBar()
        self.meter.setRange(_FLOOR_DB, 0)
        self.meter.setValue(_FLOOR_DB)
        self.meter.setTextVisible(False)
        self.meter.setFixedHeight(6)
        self.timer_label = text_label('0.0 s', 'field')
        self.timer_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.timer_label.setMinimumWidth(68)
        meter_row = QHBoxLayout()
        meter_row.setSpacing(8)
        meter_row.addWidget(self.meter, 1)
        meter_row.addWidget(self.timer_label)
        grid.addLayout(meter_row, 7, 1)

        layout.addWidget(panel)
        layout.addWidget(_wrapped(
            'Privacy: Raw recordings stay in RAM only, are never saved to disk, and are zeroed on submit or close. '
            'Google stores only extracted voice features in your project (1-year sliding TTL) and you can delete them '
            'immediately above. Generated speech carries SynthID watermark; selecting it switches engine to High-Precision.'
            if en else
            '隐私说明：原始录音仅在内存中暂存，不写入硬盘，提交或关闭后立即清零。'
            '创建后 Google 仅在你的项目中保存声学特征（一年未用自动过期），可随时在此一键删除；'
            '生成音频含 SynthID 水印，启用克隆声线会自动切换至「高精精译」模式。'
        ))

        footer = QHBoxLayout()
        self.status = _wrapped(
            ('Complete Step 1 & Step 2 recordings first.' if self._mic else 'Select a physical microphone first.')
            if en else
            ('请先完成第 1 步和第 2 步录音。' if self._mic else '请先在主窗口选择实体麦克风。'),
            'field',
        )
        footer.addWidget(self.status, 1)
        self.stop_rec_btn = QPushButton('Finish Recording' if en else '完成当前录音')
        self.stop_rec_btn.hide()
        self.create_btn = QPushButton('Create Personal Voice' if en else '创建本人声线')
        self.create_btn.setObjectName('primary')
        self.close_btn = QPushButton('Close' if en else '关闭')
        footer.addWidget(self.stop_rec_btn)
        footer.addWidget(self.create_btn)
        footer.addWidget(self.close_btn)
        layout.addLayout(footer)

        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

        self.lang_btn.clicked.connect(self._toggle_consent_lang)
        self.rec_source_btn.clicked.connect(lambda: self._start_record('source'))
        self.rec_consent_btn.clicked.connect(lambda: self._start_record('consent'))
        self.stop_rec_btn.clicked.connect(self._finish_or_stop_record)
        self.create_btn.clicked.connect(self._start_create)
        self.preview_btn.clicked.connect(self._start_preview)
        self.delete_btn.clicked.connect(self._confirm_delete)
        self.close_btn.clicked.connect(self.reject)
        self._sync_ui()
        self.ensurePolished()
        self.setMinimumSize(500, layout.heightForWidth(500))
        self.resize(580, self.minimumHeight())

    def _toggle_consent_lang(self):
        self._consent_lang = 1 - self._consent_lang
        _, _, phrase = CONSENT_PHRASES[self._consent_lang]
        self.consent_box.setText(phrase)
        self.lang_btn.setText('切中文授权句' if self._consent_lang else '切英文授权句')

    def _sync_ui(self):
        busy = self.worker is not None
        recording = busy and self.worker.action == 'record'
        has_cloned = bool(self._settings.cloned_voice_id)
        self.existing_panel.setVisible(has_cloned)
        if has_cloned:
            self.existing_label.setText(
                f'当前已绑定：{self._settings.cloned_voice_name}（ID: {self._settings.cloned_voice_id[:18]}…）'
            )
        self.preview_btn.setEnabled(not busy and has_cloned)
        self.delete_btn.setEnabled(not busy and has_cloned)
        self.name_input.setEnabled(not busy)
        self.lang_btn.setEnabled(not busy)
        self.rec_source_btn.setEnabled(not busy and self._mic is not None)
        self.rec_consent_btn.setEnabled(not busy and self._mic is not None)
        self.stop_rec_btn.setVisible(recording)
        self.stop_rec_btn.setEnabled(recording and not self.worker.cancel.is_set())
        ready_to_create = bool(self._source_pcm) and bool(self._consent_pcm)
        self.create_btn.setEnabled(not busy and ready_to_create)
        en = self.lang == 'en'
        self.rec_source_btn.setText(
            ('Re-record Sample' if self._source_pcm else 'Record 15s Sample') if en
            else ('重录参考语音' if self._source_pcm else '录制 15 秒参考语音')
        )
        self.rec_consent_btn.setText(
            ('Re-record Consent' if self._consent_pcm else 'Record Consent') if en
            else ('重录授权声明' if self._consent_pcm else '录制授权声明')
        )

    def _start_record(self, kind: str):
        if self.worker is not None or self._mic is None:
            return
        self._record_kind = kind
        min_sec = _SOURCE_MIN_SEC if kind == 'source' else _CONSENT_MIN_SEC
        max_sec = _SOURCE_MAX_SEC if kind == 'source' else _CONSENT_MAX_SEC
        self.meter.setValue(_FLOOR_DB)
        self.timer_label.setText('0.0 s')
        self.status.setText(
            '正在录制参考语音（说满 10 秒即可点击完成，最长 18 秒）…'
            if kind == 'source' else '请清晰朗读高亮授权声明，读完点击「完成当前录音」…'
        )
        self._launch(_CloneWorker(
            self, 'record', mic=self._mic, probe_inputs=self._probe_inputs,
            min_sec=min_sec, max_sec=max_sec,
        ))

    def _finish_or_stop_record(self):
        if self.worker is None or self.worker.action != 'record':
            return
        min_sec = self.worker.kwargs['min_sec']
        if self._last_elapsed >= min_sec:
            self.worker.finish_early.set()
            self.status.setText('正在收尾当前录音…')
        else:
            self.worker.cancel.set()
            self.status.setText('已取消本次录音。')
        self._sync_ui()

    def _start_create(self):
        if self.worker is not None or not self._source_pcm or not self._consent_pcm:
            return
        name = ' '.join(self.name_input.text().split())[:40] or '本人专属声线'
        self.status.setText('正在提交声纹验证并创建云端声线…')
        self._launch(_CloneWorker(
            self, 'create', source_pcm=self._source_pcm, consent_pcm=self._consent_pcm, display_name=name,
        ))

    def _start_preview(self):
        if self.worker is not None or not self._settings.cloned_voice_id:
            return
        self.status.setText('正在准备克隆声线试听…')
        self._launch(_CloneWorker(
            self, 'preview', voice_id=self._settings.cloned_voice_id, preview_player=self._preview_player,
        ))

    def _confirm_delete(self):
        if self.worker is not None or not self._settings.cloned_voice_id:
            return
        answer = QMessageBox.question(
            self, '删除云端克隆声线',
            f'将立即从 Google 云端永久删除「{self._settings.cloned_voice_name}」，并将译出音色恢复为「自动复刻本人声线」。确认删除吗？',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.status.setText('正在删除云端声线…')
        self._launch(_CloneWorker(self, 'delete', voice_id=self._settings.cloned_voice_id))

    def _launch(self, worker: _CloneWorker):
        self._last_elapsed = 0.0
        self.worker = worker
        worker.level.connect(self._on_level)
        worker.progress.connect(self._on_progress)
        worker.finished.connect(self._on_finished)
        self._sync_ui()
        worker.start()

    @Slot(int, float)
    def _on_level(self, db: int, elapsed: float):
        if self.worker is None or self.sender() is not self.worker:
            return
        self._last_elapsed = elapsed
        self.meter.setValue(db)
        max_sec = self.worker.kwargs.get('max_sec', 15.0)
        min_sec = self.worker.kwargs.get('min_sec', 10.0)
        self.timer_label.setText(f'{elapsed:.1f} / {max_sec:.0f} s')
        self.stop_rec_btn.setText('完成录音' if elapsed >= min_sec else '取消录音')

    @Slot(str)
    def _on_progress(self, message: str):
        if self.worker is not None and self.sender() is self.worker and not self.worker.cancel.is_set():
            self.status.setText(message)

    @Slot()
    def _on_finished(self):
        task = self.worker
        if task is None or self.sender() is not task:
            return
        self.worker = None
        task.wait()
        task.deleteLater()
        self.meter.setValue(_FLOOR_DB)

        if task.cancel.is_set():
            self.status.setText('已取消。')
        elif task.error:
            self.status.setText(task.error)
        elif task.action == 'record':
            buf, sec = task.result
            if self._record_kind == 'source':
                _zero_buffer(self._source_pcm)
                self._source_pcm, self._source_sec = buf, sec
                self.source_state.setText(f'已录制 {sec:.1f} 秒（仅内存暂存）')
            else:
                _zero_buffer(self._consent_pcm)
                self._consent_pcm, self._consent_sec = buf, sec
                self.consent_state.setText(f'已录制 {sec:.1f} 秒（仅内存暂存）')
            if self._source_pcm and self._consent_pcm:
                self.status.setText('两段录音已就绪，点击「创建本人声线」完成声纹验证。')
            else:
                self.status.setText('已完成一段录音，请继续录制另一段。')
        elif task.action == 'create':
            voice_id = task.result
            # Zero and wipe raw recordings immediately after cloud profile creation.
            _zero_buffer(self._source_pcm)
            _zero_buffer(self._consent_pcm)
            self._source_pcm = self._consent_pcm = None
            self.source_state.setText('已提交并从内存清除')
            self.consent_state.setText('已提交并从内存清除')
            name = task.kwargs['display_name']
            self._settings = Settings(
                voice=voice_id,
                engine='smart',
                context=self._settings.context,
                cloned_voice_id=voice_id,
                cloned_voice_name=name,
            ).normalized()
            self.settings_updated.emit(self._settings)
            self.status.setText('本人声线已创建并启用（已自动切换为「高精精译」）。可点击上方「耳机试听」体验效果。')
        elif task.action == 'delete':
            self._settings = Settings(
                voice=DEFAULT_VOICE,
                engine=self._settings.engine,
                context=self._settings.context,
                cloned_voice_id='',
                cloned_voice_name='',
            ).normalized()
            self.settings_updated.emit(self._settings)
            self.status.setText('云端声线已永久删除，已恢复为「自动复刻本人声线」。')
        elif task.action == 'preview':
            self.status.setText('克隆声线试听播放完毕（仅通过本机实体耳机播放）。')

        self._sync_ui()

    def _wipe_memory(self):
        _zero_buffer(self._source_pcm)
        _zero_buffer(self._consent_pcm)
        self._source_pcm = self._consent_pcm = None

    def done(self, result):
        if self._closed:
            return
        self._closed = True
        if self.worker is not None:
            self.worker.cancel.set()
            self.worker.wait()
            self.worker.deleteLater()
            self.worker = None
        self._wipe_memory()
        super().done(result)

    @Slot()
    def shutdown(self):
        if not self._closed:
            self.reject()
