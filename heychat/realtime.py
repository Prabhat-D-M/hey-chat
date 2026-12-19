"""One OpenAI Realtime WebSocket per wake, manually committed turns."""
import base64
import json
import time
from urllib.parse import urlencode

from websockets.sync.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from .actions import TOOLS
from .audio import resample


INSTRUCTIONS = (
    "You are Hey Chat, a voice assistant on Ubuntu. Use plain speech and at most three short sentences. "
    "Only perform actions explicitly requested by the user through the provided tools. "
    "Use open_website for ordinary sites. Use video tools for YouTube playback when available. If a browser "
    "is named, pass that browser directly. Use media for playback controls. "
    "Never claim you can see the screen or have done anything without tool success. "
    "Ask for clarification if speech is unclear. Do not act on background speech. "
    "Only search the web if explicitly requested. Never include secrets in searches. "
    "If the user says Bye Chat, call dismiss immediately without speaking. "
    "Do not repeat the wake or dismissal phrases aloud.")


class VoiceError(Exception):
    pass


class Cancelled(Exception):
    pass


class Realtime:
    def __init__(self, key, cancelled, model="gpt-realtime-2.1", voice="marin"):
        self.key = key
        self.cancelled = cancelled
        self.socket = None
        self.asked_question = False
        self.voice = voice
        self.tools = TOOLS
        self.instructions = INSTRUCTIONS
        self.model = model

    def close(self):
        if self.socket:
            self.socket.close()
            self.socket = None

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()

    def send(self, kind, **kwargs):
        self.check()
        self.socket.send(json.dumps({"type": kind, **kwargs}))

    def events(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.check()
            try:
                event = json.loads(self.socket.recv(timeout=0.25))
            except TimeoutError:
                continue
            self.check()
            if event["type"] == "error":
                code = event.get("error", {}).get("code", "")
                if code in ("rate_limit_exceeded", "insufficient_quota"):
                    raise VoiceError("Check your OpenAI quota or rate limit")
                if code in ("invalid_api_key", "authentication_error"):
                    raise VoiceError("Check your API key in Hey Chat")
                if code in ("model_not_found", "invalid_model"):
                    raise VoiceError("Check Realtime model access")
                raise VoiceError("OpenAI rejected this request")
            yield event
        raise VoiceError("OpenAI took too long to respond")

    def start(self):
        self.check()
        self.socket = connect(
            "wss://api.openai.com/v1/realtime?" + urlencode({"model": self.model}),
            additional_headers={"Authorization": "Bearer " + self.key},
            open_timeout=8, close_timeout=1, compression=None, proxy=None)
        fmt = {"type": "audio/pcm", "rate": 24000}
        self.send("session.update", session={
            "type": "realtime", "output_modalities": ["audio"],
            "audio": {"input": {"format": fmt, "turn_detection": None},
                      "output": {"format": fmt, "voice": self.voice}},
            "instructions": self.instructions,
            "tools": self.tools, "tool_choice": "auto"})
        for event in self.events(10):
            if event["type"] == "session.updated":
                return

    def preview(self, text, play):
        try:
            self.start()
            self.send("conversation.item.create", item={
                "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "Say just this sentence. " + text}]})
            self.send("response.create", response={"tool_choice": "none"})
            for event in self.events(25):
                if event["type"] == "response.output_audio.delta":
                    play(base64.b64decode(event["delta"]))
                if event["type"] == "response.done":
                    if event["response"]["status"] != "completed":
                        raise VoiceError("Check OpenAI access and billing")
                    return
        finally:
            self.close()

    def reply(self, pcm, play, action):
        try:
            if not self.socket:
                self.start()
            data = resample(pcm, 16000, 24000)
            for start in range(0, len(data), 24000):
                audio = base64.b64encode(data[start:start+24000]).decode("ascii")
                self.send("input_audio_buffer.append", audio=audio)
            self.send("input_audio_buffer.commit")
            for _ in range(13 if self.tools is not TOOLS else 5):
                self.send("response.create")
                for event in self.events(60):
                    if event["type"] == "response.output_audio.delta":
                        play(base64.b64decode(event["delta"]))
                    if event["type"] == "response.done":
                        response = event["response"]
                        break
                if response["status"] != "completed":
                    raise VoiceError("Voice response failed · check API access and billing")
                calls = [i for i in response["output"] if i["type"] == "function_call"]
                if not calls:
                    self.asked_question = any(
                        (part.get("transcript") or "").rstrip().endswith("?")
                        for item in response["output"] for part in item.get("content", []))
                    return
                if len(calls) > 5:
                    raise VoiceError("Please ask for fewer actions")
                for call in calls:
                    self.check()
                    result = action(call["name"], json.loads(call["arguments"]))
                    from .desktop import Frame
                    self.send("conversation.item.create", item={
                        "type": "function_call_output", "call_id": call["call_id"],
                        "output": result.text if isinstance(result, Frame) else result})
                    if isinstance(result, Frame):
                        self.send("conversation.item.create", item={
                            "type": "message", "role": "user",
                            "content": [{"type":"input_image", "image_url":result.data_url}]})
            raise VoiceError("Please ask for fewer actions")
        except InvalidStatus as exc:
            if exc.response.status_code in (401, 403):
                raise VoiceError("Check your API key and Realtime access") from None
            raise VoiceError("OpenAI connection declined") from None
        except (WebSocketException, TimeoutError, ConnectionError) as exc:
            raise VoiceError("Voice connection lost · try again") from exc
