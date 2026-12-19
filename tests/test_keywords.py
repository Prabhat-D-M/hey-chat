"""Exercise the on-device wake gate with generated audio, never a microphone."""
import unittest

import numpy as np

from heychat.audio import FRAME, Keywords, LocalVoice, resample, samples


class WakeGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        voice = LocalVoice()
        voice.lib.espeak_SetVoiceByName(b"en-us")
        phrases = [
            "Hey chat", "Hey chat, open YouTube in Brave.", "Bye chat",
            "Hey champ", "Hey chatty", "Hey check your phone",
            "I think he said hey chat open calculator.",
            "You have to say, Hey Chat, before the question.",
        ]
        cls.audio = {text: bytes(12800) + resample(voice.say(text), 24000, 16000)
                     + bytes(38400) for text in phrases}

    def setUp(self):
        self.detector = Keywords()

    def events(self, pcm):
        for i in range(0, len(pcm) - FRAME + 1, FRAME):
            event = self.detector.push(pcm[i:i+FRAME])
            if event:
                yield event, i+FRAME, self.detector.reference, self.detector.command

    def test_single_wake_and_cancellation(self):
        event, = self.events(self.audio["Hey chat"])
        self.assertEqual(event[0], "wake")
        self.assertGreater(len(event[2]), 32000 * .3)
        self.assertEqual(event[3], b"")
        self.assertEqual(self.detector.reference, b"")
        event, = self.events(self.audio["Bye chat"])
        self.assertEqual(event[0], "sleep")
        self.assertEqual(event[2:], (b"", b""))

    def test_split_has_no_overlapping_or_missing_samples(self):
        pcm = self.audio["Hey chat, open YouTube in Brave."]
        event, end, wake, command = next(self.events(pcm))
        self.assertEqual(event, "wake")
        self.assertGreater(len(command), 32000 * .2)
        self.assertTrue(pcm[:end].endswith(wake + command))
        self.assertLess(len(wake), 32000)
        self.detector.reset()
        self.assertEqual((self.detector.command, self.detector.reference), (b"", b""))
        self.assertEqual(list(self.events(pcm[end:])), [])

    def test_conversation_and_similar_words(self):
        for text, pcm in self.audio.items():
            if not text.startswith(("Hey chat,", "Bye chat")) and text != "Hey chat":
                with self.subTest(text=text):
                    self.assertEqual(list(self.events(pcm)), [])

    def test_silence_noise_and_distant_wake(self):
        noise = np.random.default_rng(115).normal(0, 180, 48000).astype("<i2").tobytes()
        faint = (samples(self.audio["Hey chat"]) * 120).astype("<i2").tobytes()
        self.assertEqual(list(self.events(bytes(32000) + noise + faint)), [])

    def test_quiet_gap_required_across_decoder_boundaries(self):
        # Simulate a split in continuous speech right before a quoted phrase.
        words = [{"word":"hey", "conf":1., "start":.12, "end":.33},
                 {"word":"chat", "conf":1., "start":.33, "end":.72}]
        self.detector.previous = b"\x00\x08" * 3840
        self.detector.segment.extend(bytes(3840) + b"\x00\x08" * 9600)
        self.assertEqual(self.detector._wake(words), "")
        self.detector.previous = bytes(7680)
        self.assertEqual(self.detector._wake(words), "wake")
        words[1]["conf"] = .25
        self.assertEqual(self.detector._wake(words), "")
