"""Model catalogue, non-secret preferences, and per-conversation API clients."""
from dataclasses import dataclass
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests

from .actions import TOOLS
from .desktop import Frame
from .speech import LOCAL_VOICES, NATIVE_VOICES
from .realtime import Cancelled, Realtime, VoiceError, INSTRUCTIONS


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    provider: str
    protocol: str


OFFLINE = Model("offline", "Basic commands", "offline", "local")
REALTIME = Model("gpt-realtime-2.1", "GPT-Realtime 2.1", "openai", "realtime")
CATALOG = (OFFLINE, REALTIME,
           Model("gpt-6.3-astra", "GPT-6.3 Astra", "openai", "responses"),
           Model("gpt-5.5", "GPT-5.5", "openai", "responses"),
           Model("claude-sonnet-5-5", "Claude Sonnet 5.5", "anthropic", "messages"),
           Model("claude-opus-5-5", "Claude Opus 5.5", "anthropic", "messages"),
           Model("claude-fable-5-2", "Claude Fable 5.2", "anthropic", "messages"))
PROVIDERS = {"offline": "On this device", "openai": "OpenAI", "anthropic": "Anthropic"}
HOSTS = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com/v1"}


class Preferences:
    def __init__(self, path, default="offline", override=None):
        self.path = Path(path)
        self.provider = default
        self.voice = "heart"
        self.native_voice = "marin"
        self.selected = {}
        for model in CATALOG:
            self.selected.setdefault(model.provider, model)
        try:
            data = json.loads(self.path.read_text())
            if isinstance(data, dict) and isinstance(data.get("models"), dict):
                provider = data.get("provider")
                if isinstance(data.get("voice"), str) and data["voice"] in LOCAL_VOICES:
                    self.voice = data["voice"]
                if data.get("native_voice") in NATIVE_VOICES:
                    self.native_voice = data["native_voice"]
                if isinstance(provider, str) and provider in PROVIDERS:
                    self.provider = provider
                for model in CATALOG:
                    if data["models"].get(model.provider) == model.id:
                        self.selected[model.provider] = model
        except (ValueError, OSError):
            pass
        for model in CATALOG:
            if override == model.id:
                self.provider = model.provider
                self.selected[self.provider] = model

    @property
    def current(self):
        return self.selected[self.provider]

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"provider": self.provider, "voice": self.voice, "native_voice": self.native_voice,
                "models": {p: m.id for p, m in self.selected.items()}}
        with NamedTemporaryFile("w", dir=self.path.parent, delete=False) as f:
            json.dump(data, f)
        Path(f.name).replace(self.path)


def valid_key(provider, key):
    if len(key) < 20 or not key.isascii() or not key.isprintable() or " " in key:
        return False
    if provider == "anthropic":
        return key.startswith("sk-ant-")
    return provider == "openai" and key.startswith("sk-") and not key.startswith("sk-ant-")


def request(model, key, path, payload=None):
    if not valid_key(model.provider, key):
        raise VoiceError("Check the key for " + PROVIDERS[model.provider])
    headers = ({"x-api-key": key, "anthropic-version": "2026-10-21"}
               if model.provider == "anthropic" else {"Authorization": "Bearer " + key})
    try:
        with requests.Session() as session:
            # Prevent credentials from being sent on to redirected hosts.
            session.trust_env = False
            response = session.request("POST" if payload else "GET", HOSTS[model.provider] + path,
                                       headers=headers, json=payload, timeout=(6, 40 if payload else 8),
                                       allow_redirects=False)
            if response.status_code != 200:
                message = {400: "Request rejected · check model and billing",
                           401: "Invalid API key", 402: "Check API billing",
                           403: "No access to this model", 404: "Model unavailable",
                           429: "API quota or rate limit reached",
                           529: "Provider busy · try later"}.get(response.status_code, "API unavailable")
                raise VoiceError(message)
            return response.json()
    except (requests.RequestException, ValueError):
        raise VoiceError("Could not reach " + PROVIDERS[model.provider]) from None


def check_access(model, key):
    result = request(model, key, "/models/" + model.id)
    if not result.get("id"):
        raise VoiceError("Could not verify model access")


class TextAgent:
    """Keep turns in memory for this wake only. Each API retains its native tool messages."""
    def __init__(self, model, key, cancelled):
        self.model = model
        self.key = key
        self.cancelled = cancelled
        self.turns = []
        self.tools = TOOLS
        self.instructions = INSTRUCTIONS

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()

    def reply(self, transcript, action):
        history = [item for turn in self.turns for item in turn]
        turn = [{"role": "user", "content": transcript}]
        budget = 12 if self.tools is not TOOLS else 5
        steps = budget + 1
        for step in range(steps):
            self.check()
            output, calls, text = self.generate(history + turn)
            self.check()
            turn.extend(output)
            if not calls:
                if not text:
                    raise VoiceError("No spoken answer returned")
                # Don't re-send old screen images with subsequent user requests.
                turn = [item for item in turn if not (item.get("role") == "user" and
                        isinstance(item.get("content"), list) and item["content"][0]["type"] == "input_image")]
                for item in turn:
                    if item.get("role") == "user" and isinstance(item.get("content"), list):
                        for block in item["content"]:
                            if block["type"] == "tool_result" and isinstance(block["content"], list):
                                block["content"] = block["content"][0]["text"]
                self.turns = self.turns[-4:] + [turn]
                return text
            budget -= len(calls)
            if budget < 0 or step == steps-1:
                raise VoiceError("Please ask for fewer actions")
            results = []
            for ident, name, arguments in calls:
                self.check()
                results.append((ident, action(name, arguments)))
            turn.extend(self.results(results))

    def close(self):
        self.turns.clear()


class Claude(TextAgent):
    def generate(self, history):
        tools = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                 for t in self.tools]
        data = request(self.model, self.key, "/messages", {
            "model": self.model.id, "system": self.instructions, "max_tokens": 4096,
            "messages": history, "tools": tools})
        if data["stop_reason"] not in ("tool_use", "end_turn", "stop_sequence", "refusal"):
            raise VoiceError("Claude could not finish · try a shorter request")
        blocks = data["content"]
        calls = [(b["id"], b["name"], b["input"]) for b in blocks if b["type"] == "tool_use"]
        text = " ".join(b["text"] for b in blocks if b["type"] == "text").strip()
        return [{"role": "assistant", "content": blocks}], calls, text

    def results(self, results):
        blocks = []
        for ident, value in results:
            content = value
            if isinstance(value, Frame):
                content = [{"type": "text", "text": value.text}, {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg", "data": value.jpeg}}]
            blocks.append({"type": "tool_result", "tool_use_id": ident, "content": content})
        return [{"role": "user", "content": blocks}]


class Responses(TextAgent):
    def generate(self, history):
        data = request(self.model, self.key, "/responses", {
            "model": self.model.id, "instructions": self.instructions, "input": history,
            "tools": self.tools, "store": False, "include": ["reasoning.encrypted_content"],
            "max_output_tokens": 4096})
        if data["status"] != "completed":
            raise VoiceError("OpenAI could not finish · try a shorter request")
        output = data["output"]
        calls = [(i["call_id"], i["name"], json.loads(i["arguments"])) for i in output
                 if i["type"] == "function_call"]
        text = " ".join(b.get("text", b.get("refusal", "")) for i in output
                        if i["type"] == "message" for b in i["content"]).strip()
        return output, calls, text

    def results(self, results):
        items = []
        for ident, value in results:
            items.append({"type": "function_call_output", "call_id": ident,
                          "output": value.text if isinstance(value, Frame) else value})
        for _, value in results:
            if isinstance(value, Frame):
                items.append({"role": "user", "content": [
                    {"type": "input_image", "image_url": value.data_url}]})
        return items


def client(model, key, cancelled, native_voice="marin"):
    if model == OFFLINE or not key:
        return None
    if model.protocol == "realtime":
        return Realtime(key, cancelled, model.id, native_voice)
    return {"messages": Claude, "responses": Responses}[model.protocol](model, key, cancelled)
