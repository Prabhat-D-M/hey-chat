import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from heychat import providers as p
from heychat.audio import Dictation, LocalVoice, resample
from heychat.engine import Engine, Status
from heychat.realtime import Cancelled, Realtime, VoiceError

SONNET = next(m for m in p.CATALOG if m.id == "claude-sonnet-5-5")
OPUS = next(m for m in p.CATALOG if m.id == "claude-opus-5-5")
ASTRA = next(m for m in p.CATALOG if m.protocol == "responses")
KEY_A = "sk-ant-" + "a"*28
KEY_O = "sk-proj-" + "b"*28


class Providers(unittest.TestCase):
    def setUp(self):
        self.cancel = threading.Event()

    def test_settings(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"heychat/models.json"
            prefs = p.Preferences(path)
            self.assertEqual(prefs.current, p.OFFLINE)
            prefs.selected["openai"] = ASTRA
            prefs.selected["anthropic"] = OPUS
            prefs.provider = "anthropic"
            prefs.save()
            loaded = p.Preferences(path)
            self.assertEqual(loaded.current, OPUS)
            self.assertEqual(loaded.selected["openai"], ASTRA)
            self.assertEqual(set(json.loads(path.read_text())), {"models","provider","voice","native_voice"})
            path.write_text('{"provider":"unknown","models":{}}')
            self.assertEqual(p.Preferences(path).current, p.OFFLINE)
            self.assertFalse(any("haiku" in m.id or "mini" in m.id for m in p.CATALOG))

    def test_provider_change_cancels_session(self):
        engine = Engine(KEY_A, SONNET)
        engine.status = Status("standby")
        engine.wake()
        old = engine.session
        self.assertIsInstance(old.cloud, p.Claude)
        engine.configure(model=p.REALTIME, key=KEY_O)
        self.assertTrue(old.cancelled.is_set())
        self.assertIsNone(engine.session)
        self.assertIsInstance(p.client(engine.model, engine.key, self.cancel), Realtime)
        self.assertIsNone(p.client(SONNET, "", self.cancel))
        self.assertIsNone(p.client(p.OFFLINE, KEY_A, self.cancel))

    @patch("heychat.providers.requests.Session")
    def test_credentials_and_models(self, session):
        send = session.return_value.__enter__.return_value.request
        send.return_value.status_code = 200
        for model, key in [(OPUS, KEY_A), (ASTRA, KEY_O)]:
            send.return_value.json.return_value = {"id": model.id}
            p.check_access(model, key)
            args, kwargs = send.call_args
            self.assertEqual(args, ("GET", p.HOSTS[model.provider]+"/models/"+model.id))
            self.assertFalse(kwargs["allow_redirects"])
            self.assertIsNone(kwargs["json"])
            if model == OPUS:
                self.assertEqual(kwargs["headers"]["x-api-key"], key)
                self.assertNotIn("Authorization", kwargs["headers"])
            else:
                self.assertEqual(kwargs["headers"], {"Authorization": "Bearer "+key})
        for model, key in [(OPUS, KEY_O), (ASTRA, KEY_A)]:
            with self.assertRaises(VoiceError):
                p.check_access(model, key)
        self.assertEqual(send.call_count, 2)
        send.return_value.status_code = 401
        with self.assertRaisesRegex(VoiceError, "Invalid API key"):
            p.check_access(SONNET, KEY_A)

    @patch("heychat.providers.request")
    def test_anthropic_tools_and_memory(self, request):
        blocks = [{"type":"thinking", "thinking":"", "signature":"opaque"},
                  {"type":"tool_use", "name":"local_time", "input":{}, "id":"callA"},
                  {"type":"tool_use", "name":"battery", "input":{}, "id":"callB"}]
        answer = {"stop_reason":"end_turn", "content":[{"type":"text", "text":"Answer."}]}
        request.side_effect = [{"stop_reason":"tool_use", "content":blocks}, answer, answer]
        agent = p.client(SONNET, KEY_A, self.cancel)
        perform = Mock(side_effect=["noon", "50 percent"])
        self.assertEqual(agent.reply("Time and battery?", perform), "Answer.")
        self.assertEqual(perform.call_count, 2)
        agent.reply("What about tomorrow?", perform)
        model, key, path, payload = request.call_args.args
        self.assertEqual((model, key, path), (SONNET, KEY_A, "/messages"))
        self.assertEqual(payload["model"], SONNET.id)
        self.assertIn("input_schema",payload["tools"][0])
        self.assertEqual(payload["messages"][1]["content"], blocks)
        self.assertEqual([b["tool_use_id"] for b in payload["messages"][2]["content"]], ["callA", "callB"])
        self.assertEqual(payload["messages"][-1]["content"], "What about tomorrow?")
        agent.close()
        self.assertEqual(agent.turns, [])

    @patch("heychat.providers.request")
    def test_responses_tools(self, request):
        call = {"type":"function_call", "name":"battery", "arguments":"{}", "call_id":"c"}
        request.side_effect = [{"status":"completed", "output":[call]},
                               {"status":"completed", "output":[{"type":"message", "content":[
                                   {"type":"output_text", "text":"Half full."}]}]}]
        agent = p.client(ASTRA, KEY_O, self.cancel)
        self.assertEqual(agent.reply("Battery?", lambda *_:"50%"), "Half full.")
        model, key, path, payload = request.call_args.args
        self.assertEqual((model, key, path), (ASTRA, KEY_O, "/responses"))
        self.assertFalse(payload["store"])
        self.assertEqual(payload["input"][-1], {"type":"function_call_output", "call_id":"c","output":"50%"})

    @patch("heychat.providers.request")
    def test_cancel_before_tool(self, request):
        def delayed(*args):
            self.cancel.set()
            return {"stop_reason":"tool_use", "content":[
                {"type":"tool_use", "name":"open_app", "input":{"app":"files"}, "id":"abc"}]}
        request.side_effect = delayed
        perform = Mock()
        with self.assertRaises(Cancelled):
            p.client(SONNET, KEY_A, self.cancel).reply("open files", perform)
        perform.assert_not_called()

    @patch("heychat.providers.request")
    @patch("heychat.engine.Speaker")
    def test_local_audio_claude_roundtrip(self, speaker, request):
        request.return_value = {"stop_reason":"end_turn", "content":[{"type":"text","text":"Paris."}]}
        engine = Engine(KEY_A, SONNET)
        fixture = LocalVoice()
        pcm = bytes(9600) + resample(fixture.say("What is the capital of France?"),24000,16000) + bytes(24000)
        from heychat.engine import Session
        session = Session(engine)
        session.respond(pcm)
        sent = request.call_args.args[-1]["messages"][0]["content"]
        self.assertIn("france", sent.lower())
        self.assertEqual(engine.status.caption, "Paris.")
        self.assertGreater(len(speaker.return_value.play.call_args.args[0]), 16000)
        session.stop()
