"""Local-only checks. No microphone, meeting app, or default endpoint is opened.

The optional MB_TEST_ROG_TONES=1 test uses two isolated process trees, each
rendering its own very low-level sub-audible sine to the named USB headset.
"""

from array import array
from contextlib import contextmanager, ExitStack
import math
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

if sys.platform != 'win32':
    raise unittest.SkipTest('Windows WASAPI only')

from duologue import audio


@contextmanager
def _isolated(*args):
    # The root itself never renders. A nested child, if requested, does.
    code = "import sys, subprocess; sys.stdin.buffer.read(1)"
    if args:
        code += "; subprocess.run([sys.executable, '-I', '-B', '-c', *sys.argv[1:]], check=True, timeout=8)"
    # The Windows venv launcher adds a process generation. Use the interpreter
    # directly so this is the same root -> audio child shape as a browser.
    p = subprocess.Popen([sys._base_executable, "-I", "-B", "-c", code, *args], stdin=subprocess.PIPE)
    try:
        yield p
    finally:
        p.stdin.close()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=2)


class AudioTests(unittest.TestCase):
    def test_metadata_only(self):
        with patch.object(audio, "_initialize", side_effect=AssertionError), \
                patch.object(audio, "_loopback", side_effect=AssertionError):
            choices = audio.devices()
        self.assertIsInstance(choices["cable_output"], bool)
        self.assertIsInstance(choices["cable_default"], bool)
        for group in ("meetings", "mics", "cables"):
            for key, name in choices[group]:
                self.assertTrue(key and name)
        self.assertFalse(any(key.startswith(f"{os.getpid()}:") for key, _ in choices["meetings"]))

    def test_cable_is_not_a_friendly_name_match(self):
        allowed = audio._is_cable
        self.assertTrue(allowed("CABLE Input", "VB-Audio Virtual Cable", "ROOT"))
        self.assertFalse(allowed("CABLE Output", "VB-Audio Virtual Cable", "ROOT"))
        self.assertTrue(allowed("CABLE Output", "VB-Audio Virtual Cable", "ROOT", capture=True))
        self.assertFalse(allowed("CABLE Output", "VB-Audio Virtual Cable", "USB", capture=True))
        self.assertFalse(allowed("CABLE In 16ch", "VB-Audio Virtual Cable", "ROOT"))
        self.assertFalse(allowed("CABLE Input", "ROG Delta Origin", "USB"))
        self.assertFalse(allowed("CABLE Input", "VB-Audio Virtual Cable", "HDAUDIO"))
        self.assertFalse(allowed("CABLE Input", "VB-Audio Virtual Cable Fake", "ROOT"))

    def test_meeting_labels_and_active_renderer_priority(self):
        class Process:
            def __init__(self, pid):
                self.pid = pid

            def name(self):
                return {21: "WeMeetApp.exe", 22: "Other.exe", 23: "chrome.exe", 24: "Feishu.exe"}[self.pid]

            def create_time(self):
                return 1.0

        def windows(visit, arg):
            for pid in (21, 22, 23):
                visit(pid, arg)

        with patch.object(audio.win32gui, "EnumWindows", windows), \
                patch.object(audio.win32gui, "IsWindowVisible", return_value=True), \
                patch.object(audio.win32gui, "GetWindowTextLength", return_value=1), \
                patch.object(audio.win32gui, "GetWindowLong", return_value=0), \
                patch.object(audio.win32process, "GetWindowThreadProcessId", lambda hwnd: (0, hwnd)), \
                patch.object(audio, "_excluded", return_value=set()), \
                patch.object(audio.psutil, "Process", Process):
            items = audio._meetings({24})
        self.assertEqual([key for key, _ in items], [f"{pid}:1000000" for pid in (24, 21, 23, 22)])
        self.assertIn("正在播放 · 飞书", items[0][1])
        self.assertIn("腾讯会议", items[1][1])

    def test_fail_closed_before_opening_any_stream(self):
        with _isolated() as p, patch.object(audio, "_activate") as activate, \
                patch.object(audio, "_loopback") as loopback:
            for args in [(None, os.getpid(), None), (None, None, None),
                         (None, f"{p.pid}:1", None), ("mic", p.pid, None),
                         (None, p.pid, "cable"), ("mic", p.pid, "default")]:
                errors = []
                io = audio.AudioIO(*args, None, None, errors.append)
                with self.assertRaises(RuntimeError):
                    io.start()
                io.stop()
                self.assertEqual(errors, [])  # startup errors are synchronous
            activate.assert_not_called()
            loopback.assert_not_called()

    def test_bounded_translation_and_clear_without_hardware(self):
        io = audio.AudioIO("mic", None, "cable", None, None, None)
        io._running = True
        io._flush = audio.event.CreateEvent(None, False, False, None)
        try:
            io.play(bytes(audio._MAX_PLAY))
            io.play(b"\x01\x00")
            self.assertEqual(io._take(audio._MAX_PLAY + 2), bytes(audio._MAX_PLAY - 2) + b"\x01\x00")
            io.play(bytes(480))
            io.clear()
            self.assertEqual(io._take(480), b"")
            self.assertEqual(audio.event.WaitForSingleObject(io._flush, 0), 0)
        finally:
            io._flush.Close()
            io.stop()

    def test_simulated_duplex_routing_and_unplug(self):
        streams, closed, errors = {}, [], []
        mic, remote, rendered = [], [], []
        wrote, unplugged, failed = threading.Event(), threading.Event(), threading.Event()

        class FakeStream:
            def __init__(self, stack, label, *, process=None, endpoint=None, output=False):
                self.label = label
                self.key = "remote" if process else endpoint
                self.output = output
                self.signal = audio.event.CreateEvent(None, False, False, None)
                stack.callback(self.signal.Close)
                streams[self.key] = self

            def start(self, stack):
                stack.callback(closed.append, self.key)

            def capture(self, callback):
                callback(self.key.encode())

            def render(self, take):
                rendered.append(take(2400))
                wrote.set()

            def check(self):
                if self.output and unplugged.is_set():
                    raise OSError("device invalidated")

        def error(msg):
            errors.append(msg)
            failed.set()

        with _isolated() as p, patch.object(audio, "_Stream", FakeStream), \
                patch.object(audio, "_device", side_effect=lambda stack, key, capture: key):
            io = audio.AudioIO("mic", p.pid, "cable", mic.append, remote.append, error)
            try:
                io.start()
                self.assertEqual([k for k, v in streams.items() if v.output], ["cable"])
                for key in ("mic", "remote"):
                    audio.event.SetEvent(streams[key].signal)
                io.play(b"translated")
                audio.event.SetEvent(streams["cable"].signal)
                self.assertTrue(wrote.wait(1))
                unplugged.set()
                self.assertTrue(failed.wait(2))
            finally:
                io.stop()
        self.assertEqual(rendered, [b"translated"])
        self.assertEqual(mic, [b"mic"])
        self.assertEqual(set(remote), {b"remote"})
        self.assertEqual(sorted(closed), ["cable", "mic", "remote"])
        self.assertEqual(len(errors), 1)
        self.assertIn("CABLE Input", errors[0])

    def test_silent_target_caption_only_and_exit(self):
        with _isolated() as p:
            chunks, mic, errors = [], [], []
            received, failed = threading.Event(), threading.Event()

            def remote(data):
                chunks.append(data)
                if len(chunks) >= 5:
                    received.set()

            def error(msg):
                errors.append(msg)
                failed.set()

            key = audio._token(audio.psutil.Process(p.pid))
            io = audio.AudioIO(None, key, None, mic.append, remote, error)
            with patch.object(audio, "_device", side_effect=AssertionError):
                try:
                    io.start()
                    io.play(b"\x01\x00" * 500)
                    io.clear()
                    self.assertTrue(received.wait(2), errors)
                    p.stdin.close()
                    self.assertTrue(failed.wait(2), errors)
                finally:
                    io.stop()
                    io.stop()
            self.assertFalse(io._thread.is_alive())
            self.assertEqual(mic, [])
            self.assertEqual(len(errors), 1)
            self.assertIn("会议进程已退出", errors[0])
            self.assertTrue(all(len(chunk) == 2400 for chunk in chunks))
            # Windows' float-to-PCM16 conversion dithers even digital silence.
            self.assertLessEqual(max(map(abs, array("h", b"".join(chunks)))), 2)

    @unittest.skipUnless(os.getenv("MB_TEST_ROG_TONES") == "1", "explicit ROG tone test only")
    def test_real_process_tree_isolation(self):
        with ExitStack() as stack:
            roots = [_isolated(_TONE, str(hz), sys.prefix) for hz in (9, 15)]
            procs = [stack.enter_context(root) for root in roots]
            buffers = [[], []]
            for p, chunks in zip(procs, buffers):
                io = audio.AudioIO(None, p.pid, None, None, chunks.append, lambda _: None)
                stack.callback(io.stop)
                io.start()
            for p in procs:
                p.stdin.close()
            deadline = time.monotonic() + 1.7
            while time.monotonic() < deadline:
                time.sleep(0.1)
                children = {audio._token(c) for p in procs for c in audio.psutil.Process(p.pid).children()}
                active = {key for key, name in audio.devices()["meetings"] if name.startswith("正在播放")}
                if len(children & active) == 2:
                    break
            else:
                self.fail("The two synthetic renderers were not available for explicit selection")
            for p in procs:
                self.assertEqual(p.wait(timeout=10), 0)
        for hz, other, chunks in [(9, 15, buffers[0]), (15, 9, buffers[1])]:
            self.assertGreaterEqual(len(chunks), 24)
            # One full second away from both stream edges.
            samples = array("h", b"".join(chunks[-24:-4]))
            wanted, rejected = _amplitude(samples, hz), _amplitude(samples, other)
            print(f"{hz} Hz: own {wanted:.2f} LSB, unrelated {rejected:.2f} LSB")
            self.assertGreater(wanted, 4)
            self.assertLess(rejected, wanted * 0.1)


def _amplitude(samples, hz):
    step = math.tau * hz / len(samples)
    return 2 * math.hypot(*(sum(x * f(step * i) for i, x in enumerate(samples))
                            for f in (math.sin, math.cos))) / len(samples)


_TONE = r"""
import array, math, sys
sys.path.insert(0, sys.argv[2] + '/Lib/site-packages')
import sounddevice as sd
# No default, speakers or microphone. Only the explicitly named WASAPI headset.
idx, = [i for i,d in enumerate(sd.query_devices()) if d['max_output_channels'] >= 2
        and 'ROG Delta Origin' in d['name'] and sd.query_hostapis(d['hostapi'])['name'] == 'Windows WASAPI']
rate = int(sd.query_devices(idx)['default_samplerate'])
step = math.tau * int(sys.argv[1]) / rate
tone = array.array('f', (0.0005 * math.sin(step * i) for i in range(rate * 2) for c in range(2)))
with sd.RawOutputStream(device=idx, channels=2, samplerate=rate, dtype='float32') as out:
    out.write(tone)
"""


if __name__ == "__main__":
    unittest.main()
