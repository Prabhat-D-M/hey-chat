"""Local conversation safety, with generated audio and stubbed network and actions."""
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from heychat.audio import FRAME, Keywords, Utterance, resample
from heychat.engine import Engine, Session, Status
from heychat.intent import directed
from heychat.providers import CATALOG, OFFLINE
from heychat.realtime import Cancelled
from heychat.speech import speak


class Requests(unittest.TestCase):
    def test_direct_and_incidental(self):
        for text in ("Explain how batteries work", "What's the capital of Japan?",
                     "Search Google for jazz festivals", "Can you see my screen?",
                     "Click on the search box", "Scroll down", "Tell me a joke",
                     "Open YouTube in Brave", "What about London?"):
            with self.subTest(text=text):
                self.assertTrue(directed(text, follow_up=True, recent=True))
        for text in ("He said open the browser", "Oh", "[Music]", "thanks for watching",
                     "How was your day?", "What are you doing after work?", "I was talking to her",
                     "Would you pass the salt?", "Can you open the door?",
                     "Do you want coffee?", "I need to open this project later",
                     "Open YouTube and subscribe to my channel", "yes", "hey chat"):
            with self.subTest(text=text):
                self.assertFalse(directed(text, follow_up=True, recent=True))

    def test_context(self):
        self.assertFalse(directed("yes", recent=True, follow_up=True))
        self.assertTrue(directed("yes", recent=True, question=True, follow_up=True))
        self.assertFalse(directed("yes", recent=False, question=True, follow_up=True))
        self.assertFalse(directed("And Germany?", recent=False, follow_up=True))
        self.assertTrue(directed("And Germany?", recent=True, follow_up=True,
                                 previous="What is the capital of France?"))
        self.assertTrue(directed("Germany?", recent=True, follow_up=True,
                                 previous="What is the capital of France?"))
        self.assertFalse(directed("And so many.", recent=True, follow_up=True,
                                  previous="What is the capital of France?"))
        self.assertTrue(directed("In Firefox instead", recent=True, follow_up=True))
        self.assertFalse(directed("confirm action", recent=True, question=True))


class Acoustics(unittest.TestCase):
    def test_noise_stays_out(self):
        noise = np.random.default_rng(1117).normal(0, 200, 16000 * 4)
        noise += 600 * np.sin(2*np.pi * np.arange(len(noise)) * 80 / 16000)
        noise[::3871] = 21000
        detector = Utterance()
        self.assertIsNone(detector.push(noise.astype("<i2").tobytes() + bytes(64000)))
        self.assertIsNone(detector.started)

    def test_reject_echoed_wake_and_preview(self):
        e = Engine()
        e.status = Status("standby")
        with patch.object(e.playback, "echo", return_value=True) as check:
            e.frame(bytes(FRAME), "wake", b"command", b"wake")
            check.assert_called_once_with(b"wakecommand")
            self.assertIsNone(e.session)
        e.set_preview(True)
        e.frame(bytes(FRAME), "wake")
        self.assertIsNone(e.session)
        e.set_preview(False)
        e.frame(bytes(FRAME), "wake")
        self.assertIsNone(e.session)


def render(text, voice="heart"):
    parts = []
    speak(text, voice, parts.append, threading.Event())
    return bytes(8000) + resample(b"".join(parts), 24000, 16000) + bytes(32000)


def feed(engine, detector, pcm):
    for i in range(0, len(pcm) - FRAME + 1, FRAME):
        frame = pcm[i:i+FRAME]
        with engine.lock:
            engine.frame(frame, detector.push(frame), detector.command, detector.reference)
    deadline = time.monotonic() + 10
    while engine.session and not engine.session.listening and time.monotonic() < deadline:
        time.sleep(.02)


class Conversations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wake = render("Hey chat, open YouTube in Brave.")
        cls.time = render("What time is it?")
        cls.other = render("Open calculator.", "george")
        cls.chatter = render("I was talking to my sister.")
        cls.confirmation = render("Confirm action.")

    @patch("heychat.engine.speak")
    @patch("heychat.engine.run_action", return_value="Done.")
    @patch("heychat.engine.client")
    def test_continuous_followups_no_second_wake(self, client, action, say):
        e = Engine()
        e.status = Status("standby")
        client.return_value = None
        d = Keywords()
        self.addCleanup(e.dismiss)
        feed(e, d, self.time)
        self.assertIsNone(e.session)
        feed(e, d, self.wake)
        action.assert_called_once_with("open_website", {"site":"youtube", "browser":"brave"})
        self.assertTrue(e.session.listening)
        old_idle = e.session.idle
        feed(e, d, self.other)
        feed(e, d, self.chatter)
        self.assertEqual(old_idle, e.session.idle)
        self.assertEqual(action.call_count, 1)
        feed(e, d, self.time)
        self.assertEqual(action.call_count, 2)
        action.assert_called_with("local_time", {})
        self.assertEqual(say.call_count, 2)
        e.session.idle -= 31
        e.frame(bytes(FRAME), "")
        self.assertIsNone(e.session)

    @patch("heychat.engine.speak")
    @patch("heychat.engine.run_action")
    @patch("heychat.engine.client")
    def test_local_dry_run_never_starts_cloud(self, client, action, say):
        e = Engine("test-token", CATALOG[1])
        e.status = Status("standby")
        e.set_test(True)
        self.addCleanup(e.dismiss)
        d = Keywords()
        feed(e, d, self.wake)
        self.assertEqual(e.test_result, "Request accepted")
        feed(e, d, self.other)
        self.assertEqual(e.test_result, "Different or unclear voice")
        feed(e, d, self.chatter)
        self.assertEqual(e.test_result, "Background conversation")
        feed(e, d, self.time)
        self.assertEqual(e.test_result, "Request accepted")
        e.set_test(False)
        self.assertIsNone(e.session)
        client.assert_not_called()
        action.assert_not_called()
        say.assert_not_called()

    @patch("heychat.engine.speak")
    @patch("heychat.engine.run_action")
    def test_all_protocols_gate_before_dispatch(self, action, say):
        for m in (OFFLINE, CATALOG[1], CATALOG[2], CATALOG[4]):
            with self.subTest(model=m.id):
                e = Engine("no-credentials", m)
                e.transcribe = Mock(return_value="Did you finish your homework?")
                s = Session(e)
                self.addCleanup(s.stop)
                if s.cloud:
                    s.cloud.reply = Mock(return_value="Done.")
                with patch.object(e.playback, "echo", return_value=True):
                    self.assertEqual(s.respond(self.time), "Computer playback")
                e.transcribe.assert_not_called()
                self.assertEqual(s.respond(self.chatter), "Background conversation")
                self.assertFalse(s.focus.established)
                if s.cloud:
                    s.cloud.reply.assert_not_called()
                action.assert_not_called()
                say.assert_not_called()

    def test_approval_needs_matching_speaker_and_exact_words(self):
        for phrase, echo, allow in [("confirm action", True, False), ("I said confirm action", False, False),
                                      ("confirm action", False, True)]:
            with self.subTest(phrase=phrase, echo=echo):
                e = Engine()
                s = Session(e)
                e.session = s
                e.transcribe = Mock(return_value=phrase)
                reason, voice = s.focus.check(self.time, e.playback)
                self.assertFalse(reason)
                s.focus.accept(voice, self.time)
                answers = []
                def review():
                    try:
                        s.review("Click?")
                        answers.append(True)
                    except Cancelled:
                        answers.append(False)
                with patch.object(e.playback, "echo", return_value=echo):
                    worker = threading.Thread(target=review)
                    worker.start()
                    for _ in range(200):
                        if s.confirmation:
                            break
                        time.sleep(.01)
                    self.assertIsNotNone(s.confirmation)
                    s.confirmation[1].put(self.confirmation)
                    worker.join(3)
                    e.dismiss()
                self.assertEqual(answers, [allow])
