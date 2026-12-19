import base64
import json
import threading
import unittest
from unittest.mock import patch

from heychat.actions import run_action, local_command
from heychat.audio import FRAME, Keywords, LocalVoice, Offline, resample
from heychat.engine import Engine, Status
from heychat.realtime import Realtime, Cancelled


class Desktop(unittest.TestCase):
    def test_local(self):
        self.assertEqual(local_command("Open Calculator."), ("open_app", {"app": "calculator"}))
        self.assertEqual(local_command("set volume to fifty two percent"), ("set_volume", {"percent": 52}))
        self.assertEqual(local_command("open my downloads"), ("open_folder", {"folder": "Downloads"}))
        self.assertEqual(local_command("bye chat"), ("dismiss", {}))
        self.assertIsNone(local_command("open my shell"))

    def test_restrictions(self):
        for name, args in [
            ("open_app", {"app": "files", "extra": "x"}), ("open_app", {"app": "echo"}),
            ("open_folder", {"folder": "../"}), ("set_volume", {"percent": True}),
            ("set_volume", {"percent": 101}), ("set_volume", {"percent": -1}),
            ("web_search", {"query": 5}), ("run_shell", {"command": "date"}),
        ]:
            self.assertTrue(run_action(name, args).startswith(("Invalid", "Unsupported")))

    def test_session_timeout_and_stale_reply(self):
        e = Engine()
        e.status = Status("standby")
        e.wake()
        old = e.session
        old.idle -= 50
        e.frame(bytes(FRAME), "")
        self.assertIsNone(e.session)
        e.wake()
        with self.assertRaises(Cancelled):
            old.action("local_time", {})
        e.dismiss(old)
        self.assertEqual(e.status.phase, "listening")
        e.configure(locked=True)
        self.assertIsNone(e.session)


class Speech(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        voice = LocalVoice()
        cls.samples = {}
        for variant in ("en-us", "en-us+m6", "en", "en+f3", "en-gb-scotland"):
            voice.lib.espeak_SetVoiceByName(variant.encode())
            for phrase in ["Hey chat", "Bye chat", "open calculator", "what time is it",
                           "hey jack", "hey cat", "hey check this out"]:
                data = bytes(12800) + resample(voice.say(phrase), 24000, 16000) + bytes(38400)
                cls.samples[variant, phrase] = data[:len(data)//FRAME*FRAME]

    def test_synthesized_phrases(self):
        detector = Keywords()
        commands = Offline()
        for (voice, phrase), pcm in self.samples.items():
            with self.subTest(voice=voice, phrase=phrase):
                hits = [hit for i in range(0, len(pcm), FRAME)
                        if (hit := detector.push(pcm[i:i+FRAME]))]
                self.assertEqual(hits, {"Hey chat": ["wake"], "Bye chat": ["sleep"]}.get(phrase, []))
                if phrase in ("open calculator", "what time is it"):
                    self.assertEqual(commands.transcribe(pcm), phrase)

    def test_conversation_and_interruption(self):
        detector = Keywords()
        engine = Engine()
        engine.status = Status("standby")
        playing = threading.Event()
        stopped = threading.Event()

        class FakeSpeaker:
            def play(self, pcm):
                if len(pcm):
                    playing.set()
                stopped.wait(4)

            def stop(self):
                stopped.set()

            def drain(self):
                pass

        def feed(phrase):
            pcm = self.samples["en-us", phrase]
            for i in range(0, len(pcm), FRAME):
                f = pcm[i:i+FRAME]
                engine.frame(f, detector.push(f))

        with patch("heychat.engine.Speaker", FakeSpeaker):
            feed("Hey chat")
            self.assertEqual(engine.status.phase, "listening")
            feed("what time is it")
            self.assertTrue(playing.wait(12))
            self.assertIn("It's", engine.status.caption)
            feed("Bye chat")
            self.assertTrue(stopped.is_set())
            self.assertEqual(engine.status.phase, "standby")


class RealtimeTests(unittest.TestCase):
    @patch("heychat.realtime.connect")
    def test_tool_and_voice(self, connect):
        client = Realtime("test-token", threading.Event())
        socket = connect.return_value
        socket.recv.side_effect = [json.dumps(e) for e in [
            {"type": "session.created"}, {"type": "session.updated"},
            {"type": "response.done", "response": {"status": "completed", "output": [
                {"type": "function_call", "call_id": "abc", "name": "local_time", "arguments": "{}"}]}},
            {"type": "response.output_audio.delta", "delta": base64.b64encode(b"audio").decode()},
            {"type": "response.done", "response": {"status": "completed", "output": []}}]]
        chunks = []
        client.reply(bytes(32000), chunks.append, run_action)
        sent = [json.loads(c.args[0]) for c in socket.send.call_args_list]
        self.assertEqual(sent[0]["type"], "session.update")
        self.assertEqual(sent[-2]["item"]["call_id"], "abc")
        self.assertIn("It's", sent[-2]["item"]["output"])
        self.assertEqual(chunks, [b"audio"])
        self.assertEqual(sum(len(base64.b64decode(e["audio"])) for e in sent if "audio" in e), 48000)
        client.cancelled.set()
        with self.assertRaises(Cancelled):
            client.reply(bytes(32000), chunks.append, run_action)
        client.close()
