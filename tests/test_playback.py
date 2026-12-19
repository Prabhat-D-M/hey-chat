"""Generated speech and fake PipeWire pipes only. No real speaker or mic."""
from contextlib import contextmanager
import os
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

from heychat import playback
from heychat.audio import LocalVoice, resample, samples


def pcm(data):
    return np.clip(data * 32767, -32767, 32767).astype("<i2").tobytes()


class OutputMatching(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        voice = LocalVoice()
        cls.video = samples(resample(voice.say("Hey chat, open YouTube in Brave."), 24000, 16000))
        cls.command = samples(resample(voice.say("What is the capital of France?"), 24000, 16000))
        voice.lib.espeak_SetVoiceByName(b"en-us+m6")
        cls.other = samples(resample(voice.say("Hey chat, open YouTube in Brave."), 24000, 16000))

    def setUp(self):
        self.playback = playback.Playback()
        self.playback._history.extend(pcm(np.pad(self.video, (17013, 12905))))
        self.playback._last = time.monotonic()

    def test_video_delay_room_and_noise(self):
        room = np.r_[.21, .51, .2, np.zeros(59), -.22, np.zeros(112), .15]
        echo = np.convolve(self.video, room) * .17
        noise = np.random.default_rng(216).normal(0, .0005, len(echo))
        for clip in (self.video, -self.video * .05, echo + noise, self.video[:9800]):
            self.assertTrue(self.playback.echo(pcm(np.pad(clip, (1137, 8001)))))
        drift = np.interp(np.arange(0, len(echo), 1.0002), np.arange(len(echo)), echo)
        self.assertTrue(self.playback.echo(pcm(drift)))

    def test_different_speech_and_louder_command(self):
        n = min(len(self.command), len(self.video))
        mixed = self.command[:n] + .28 * self.video[:n]
        for clip in (self.other, self.command, mixed, self.video[::-1], np.zeros(32000), self.video[:320]):
            self.assertFalse(self.playback.echo(pcm(clip)))

    def test_idle_or_stopped(self):
        self.playback._last -= 3
        self.assertFalse(self.playback.echo(pcm(self.video)))
        self.playback.stop()
        self.assertFalse(self.playback._history)
        self.assertFalse(self.playback.echo(pcm(self.video)))


class Monitor(unittest.TestCase):
    @patch("heychat.playback.subprocess.check_output")
    def test_never_target_a_source(self, inspect):
        for metadata in ('* media.class = "Audio/Source"\n* object.serial = "99"',
                         '* media.class = "Audio/Sink"\n* object.serial = "0"',
                         '* media.class = "Audio/Sink"\n* object.serial = "default"',
                         ''):
            inspect.return_value = metadata
            with self.assertRaises(OSError):
                playback._default_sink()
        inspect.return_value = '  * media.class = "Audio/Sink"\n  * object.serial = "1465"'
        self.assertEqual(playback._default_sink(), "1465")
        self.assertEqual(inspect.call_args.args[0][-1], "@DEFAULT_AUDIO_SINK@")

    @patch("heychat.playback.HISTORY", 1024)
    @patch("heychat.playback._default_sink", side_effect=["1412", "1501"])
    def test_stream_switch_buffer_limit_and_teardown(self, sink):
        opened = []
        pipes = []
        closed = []

        @contextmanager
        def pipe(args):
            read, write = os.pipe()
            try:
                with os.fdopen(read, "rb") as stream:
                    os.write(write, b"\x01" * 2048)
                    pipes.append(write)
                    opened.append(args)
                    yield stream
            finally:
                os.close(write)
                closed.append(args)

        def wait_for(test):
            for _ in range(100):
                if test():
                    return
                time.sleep(.01)
            self.fail("Monitor did not respond to fake PipeWire events")

        monitor = playback.Playback()
        with patch("heychat.playback._pipe", pipe):
            try:
                monitor.start()
                monitor.start()
                wait_for(lambda: len(monitor._history) == 1024)
                os.write(pipes[0], b"new default")
                wait_for(lambda: len(opened) >= 3)
                self.assertEqual(len(opened), 3)
                for args, serial in zip(opened[1:], ("1412", "1501")):
                    self.assertEqual(args[-3:], ["--target", serial, "-"])
                    self.assertIn("stream.capture.sink = true", args[-4])
                    self.assertIn("node.dont-fallback = true", args[-4])
            finally:
                monitor.stop()
        self.assertFalse(monitor._history)
        self.assertCountEqual(closed, opened)
