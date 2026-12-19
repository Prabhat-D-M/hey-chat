"""Use synthetic in-memory speech only. No capture, playback or API calls."""
from concurrent.futures import ThreadPoolExecutor
import threading
import unittest

import numpy as np

from heychat.audio import resample
from heychat.speaker_check import SpeakerCheck
from heychat.speech import speak


def synthetic(text, voice):
    parts = []
    speak(text, voice, parts.append, threading.Event())
    return resample(b"".join(parts), 24000, 16000)


class SpeakerContinuity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.check = SpeakerCheck()

    def test_fail_closed(self):
        for pcm in (b"", b"\x01", bytes(32000), b"\x00\x7f" * 800):
            self.assertIsNone(self.check.embedding(pcm))
        self.assertFalse(self.check.matches(bytes(32000), bytes(32000)))
        self.assertFalse(self.check.accepts(None, None, follow_up=True))
        self.assertFalse(self.check.accepts(np.array([1.]), np.array([np.nan])))
        self.assertIsNone(self.check.blend(None, np.array([1.])))

    def test_follow_up_requires_more_evidence(self):
        reference = np.array([1., 0.])
        candidate = np.array([.3, np.sqrt(.91)])
        self.assertTrue(self.check.accepts(reference, candidate))
        self.assertFalse(self.check.accepts(reference, candidate, follow_up=True))

    def test_wake_and_follow_up(self):
        wake = synthetic("Hey chat.", "emma")
        command = synthetic("What time is it?", "emma")
        follow = synthetic("Open Brave.", "emma")
        other = synthetic("What time is it?", "michael")
        self.assertTrue(self.check.matches(wake, bytes(3200) + command + bytes(24000)))
        self.assertFalse(self.check.matches(wake, other))
        with ThreadPoolExecutor(max_workers=3) as workers:
            a, b, same, different = workers.map(self.check.embedding, (wake, command, follow, other))
        anchor = self.check.blend(a, b)
        self.assertAlmostEqual(np.linalg.norm(anchor), 1, places=5)
        self.assertTrue(self.check.accepts(anchor, same, follow_up=True))
        self.assertFalse(self.check.accepts(anchor, different, follow_up=True))
