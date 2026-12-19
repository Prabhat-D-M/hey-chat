"""Local sound processing. Mono PCM16, 16 kHz, 20 ms frames."""
from collections import deque
from pathlib import Path
import ctypes as c
import subprocess
import threading

import numpy as np
import vosk
import json
from functools import lru_cache
from .actions import APPS, FOLDERS
import webrtcvad

BASE = Path(__file__).resolve().parent.parent
FRAME = 640
RECORD = ["pw-record", "--rate=16000", "--channels=1", "--format=s16", "--latency=30ms",
          "-P", '{ application.name = "Hey Chat" media.name = "Voice activation" }', "-"]


def samples(pcm):
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768


def resample(pcm, rate, new_rate):
    data = np.frombuffer(pcm, dtype="<i2")
    return np.interp(np.arange(0, len(data), rate/new_rate), np.arange(len(data)), data).astype("<i2").tobytes()


@lru_cache(maxsize=1)
def model():
    vosk.SetLogLevel(-1)
    return vosk.Model(str(BASE / "vosk-model"))


# Acoustically similar alternatives keep the decoder from forcing all speech
# into one of two commands. Only the first two phrases actually trigger.
KEYWORDS = ["hey chat", "bye chat", "[unk]", "hey jack", "hey cat", "hi chat",
            "hey check", "hey check this out", "a chat", "pay check", "hey chad", "by chance", "hey john",
            "take that", "they had"]


class Keywords:
    # Vosk estimates word frequencies from this list. Weight "hey chat" twice
    # so the extra near misses don't drown out a wake followed by a command.
    grammar = json.dumps(KEYWORDS + [
        "hey chet", "hey champ", "hey chatty", "hey check your phone", "hey chip", "hey chat"])

    def __init__(self):
        self.reset()

    def reset(self):
        self.reference = self.command = b""
        self.vad = webrtcvad.Vad(1)
        self.previous = b""
        self._begin()

    def _begin(self):
        # A fresh decoder anchors word timestamps to this utterance.
        self.rec = vosk.KaldiRecognizer(model(), 16000, self.grammar)
        self.rec.SetWords(True)
        self.segment = bytearray()
        self.pre = deque(maxlen=12)
        self.quiet = self.length = 0

    def _wake(self, words):
        if len(words) < 2 or [w["word"] for w in words[:2]] != ["hey", "chat"]:
            return ""
        hey, chat = words[:2]
        if (hey["conf"] < .55 or chat["conf"] < .40 or
                hey["conf"] + chat["conf"] < 1.15 or
                hey["end"] - hey["start"] < .09 or chat["end"] - chat["start"] < .15 or
                chat["start"] - hey["end"] > .18 or chat["end"] - hey["start"] > 1.5):
            return ""
        start = round(hey["start"] * 16000) * 2
        end = min(len(self.segment), round(chat["end"] * 16000) * 2)
        if end - start < 32000 * .30:
            return ""
        reference = bytes(self.segment[start:end])
        power = float(np.mean(samples(reference)**2))
        if power < .0025**2:
            return ""
        # The decoder can split continuous speech at an arbitrary boundary.
        # Require a distinct onset relative to the preceding 360 ms, including
        # audio before that boundary. Allow 40 ms for imprecise word timing.
        before = (self.previous + self.segment[:start])[-20*FRAME:-2*FRAME]
        background = 0.
        count = len(before) // FRAME
        if count >= 5:
            frames = samples(before[-count*FRAME:]).reshape(count, -1)
            background = np.percentile(np.mean(frames**2, axis=1), 75)
            if power < background * 5:
                return ""
        # Keep post-wake audio even when the decoder omitted a partial word.
        # The next frame belongs to the live capture path, never this buffer.
        tail = bytes(self.segment[end:])
        floor = max(.002**2, background*3, power*.01)
        if len(words) > 2 or (len(tail) > 4*FRAME and np.mean(samples(tail[4*FRAME:])**2) > floor):
            self.command = tail
        elif chat["conf"] < .58:
            # A standalone wake has a clearer word ending and could otherwise
            # arm a new listening window on a similar sounding name.
            return ""
        self.reference = reference
        return "wake"

    def push(self, pcm):
        self.reference = self.command = b""
        active = self.vad.is_speech(pcm, 16000)
        if not self.length and not active:
            self.pre.append(pcm)
            if len(self.pre) == self.pre.maxlen:
                self.previous = b""  # A full quiet lead-in makes older audio stale.
            return ""
        self.quiet = 0 if active else self.quiet + 1
        self.length += 1
        if self.pre:
            self.segment.extend(b"".join(self.pre))
            self.rec.AcceptWaveform(bytes(self.segment))
            self.pre.clear()
        self.segment.extend(pcm)
        endpoint = self.rec.AcceptWaveform(pcm)
        if self.quiet < 10 and self.length < 300 and not endpoint:
            return ""
        self.rec.AcceptWaveform(bytes(6400))
        result = json.loads(self.rec.FinalResult())
        text = result["text"]
        if text == "bye chat" or text.endswith(" bye chat"):
            event = "sleep"
        else:
            event = self._wake(result.get("result", []))
        self.previous = bytes(self.segment[-12*FRAME:])
        self._begin()
        return event


class Utterance:
    """Stream only an armed turn through Silero. Return the first complete phrase.

    Keep our own short lead-in and tail. This avoids cutting off quiet consonants
    without forwarding the rest of the pause (or the next speaker) for inference.
    """
    def __init__(self):
        import sherpa_onnx as sherpa
        cfg = sherpa.VadModelConfig()
        cfg.silero_vad.model = str(BASE / "listening/silero_vad.onnx")
        cfg.silero_vad.threshold = .54
        cfg.silero_vad.min_speech_duration = .16
        cfg.silero_vad.min_silence_duration = .58
        cfg.silero_vad.max_speech_duration = 30
        if not cfg.validate():
            raise RuntimeError("Missing speech detector")
        self.vad = sherpa.VoiceActivityDetector(cfg, buffer_size_in_seconds=32)
        self.reset()

    def reset(self):
        self.vad.reset()
        self.audio = bytearray()
        self.started = None

    def push(self, frame):
        if not frame:
            return
        if len(frame) > FRAME:
            for pos in range(0, len(frame), FRAME):
                clip = self.push(frame[pos:pos+FRAME])
                if clip is not None:
                    return clip
            return
        self.audio.extend(frame)
        self.vad.accept_waveform(samples(frame))
        if self.started is None and self.vad.is_speech_detected():
            self.started = len(self.audio)
        if not self.vad.empty():
            segment = self.vad.front
            start = max(0, segment.start * 2 - 3840)
            end = (segment.start + len(segment.samples)) * 2 + 5120
            clip = bytes(self.audio[start:end])
            self.reset()
            return clip if len(clip) <= 25 * 32000 else b""
        if self.started is not None and len(self.audio) - self.started >= 25 * 32000:
            # Never execute a command cropped from continuous sound.
            self.reset()
            return b""


def speech_level(pcm):
    """Robust near-field level. A single loud knock should carry little weight."""
    n = len(pcm) // FRAME
    if n < 7:
        return 0.
    rms = np.sqrt(np.mean(samples(pcm[:n * FRAME]).reshape(n, -1) ** 2, axis=1))
    return float(np.percentile(rms, 85))


def confirmed(pcm):
    rec = vosk.KaldiRecognizer(model(), 16000, json.dumps(
        ["confirm action", "cancel", "stop", "no", "don't", "[unk]"]))
    rec.AcceptWaveform(pcm)
    return json.loads(rec.FinalResult())["text"] == "confirm action"


class Offline:
    def __init__(self):
        grammar = ["[unk]", "bye chat", "hey chat", "please can you could you the my",
                   "go to sleep", "open", "launch", "start", "battery level",
                   "what time is it", "what is the date today", "volume up", "volume down",
                   "mute", "un mute", "how much battery do i have left", "battery status",
                   "youtube", "you tube", "youtube music", "in brave", "in firefox", "google", "go to",
                   "pause music", "resume music", "next song", "previous track", "play video",
                   "clock", "web browser", "file manager", "v s code", "v l c",
                   "set the volume to percent", "zero one two three four five six seven eight nine",
                   "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen",
                   "twenty thirty forty fifty sixty seventy eighty ninety one hundred"]
        grammar += [a for a in APPS if a != "vlc"] + [f.lower() for f in FOLDERS]
        self.rec = vosk.KaldiRecognizer(model(), 16000, json.dumps(grammar))

    def transcribe(self, pcm):
        self.rec.Reset()
        self.rec.AcceptWaveform(pcm)
        return json.loads(self.rec.FinalResult())["text"]


class Dictation:
    """Local English recognition for every provider, including native voice."""
    def __init__(self):
        from pywhispercpp.model import Model
        path = BASE / "ggml-base.en-q5_1.bin"
        if not path.is_file():
            raise FileNotFoundError(path)
        self.model = Model(str(path), language="en", n_threads=4, no_context=True,
                           single_segment=True, no_timestamps=True, print_progress=False,
                           print_timestamps=False, print_realtime=False,
                           redirect_whispercpp_logs_to=None)

    def transcribe(self, pcm, cancelled):
        # Allow ample silence around short requests without encoding the
        # default 30 seconds of padding on every follow-up.
        context = min(1500, max(512, len(pcm) // 640 + 192))
        segments = self.model.transcribe(samples(pcm), abort_callback=cancelled.is_set,
                                         audio_ctx=context, extract_probability=True)
        if cancelled.is_set() or any(not s.probability >= .40 for s in segments):
            return ""
        return " ".join(s.text.strip() for s in segments).strip()


class LocalVoice:
    """Render offline replies into memory so dismissal can stop just our playback."""
    def __init__(self):
        self.lib = c.CDLL("libespeak-ng.so.1")
        self.rate = self.lib.espeak_Initialize(2, 0, None, 0)
        self.parts = []
        self.callback = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_int, c.c_void_p)(self.collect)
        self.lib.espeak_SetSynthCallback(self.callback)
        self.lib.espeak_SetVoiceByName(b"en-us+f3")
        self.lib.espeak_SetParameter(1, 165, 0)

    def collect(self, address, count, events):
        if address and count:
            self.parts.append(c.string_at(address, count * 2))
        return 0

    def say(self, text):
        self.parts.clear()
        data = text.encode()
        self.lib.espeak_Synth(data, len(data)+1, 0, 1, 0, 1, None, None)
        return resample(b"".join(self.parts), self.rate, 24000)


class Speaker:
    def __init__(self):
        self.process = None
        self.lock = threading.Lock()
        self.stopped = False

    def play(self, pcm):
        if not pcm:
            return
        with self.lock:
            if self.stopped:
                return
            if not self.process:
                self.process = subprocess.Popen(
                    ["pw-play", "--rate=24000", "--channels=1", "--format=s16", "--latency=40ms",
                     "-P", '{ application.name = "Hey Chat" }', "-"],
                    stdin=subprocess.PIPE)
            process = self.process
        process.stdin.write(pcm)
        process.stdin.flush()

    def drain(self):
        if self.process:
            self.process.stdin.close()
            if self.process.wait(timeout=5) and not self.stopped:
                raise OSError("Playback unavailable")
            self.process = None

    def stop(self):
        with self.lock:
            self.stopped = True
            if self.process and self.process.poll() is None:
                self.process.terminate()
