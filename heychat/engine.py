"""Keep wake and dismissal responsive even when a request or playback blocks."""
from dataclasses import dataclass
from queue import Queue
import logging
import math
import os
import select
import subprocess
import threading
import time

import numpy as np
from .actions import run_action
from . import control
from .desktop import SCREEN_TOOLS, SCREEN_RULES
from .audio import FRAME, RECORD, Keywords, Dictation, Speaker, Utterance, samples, confirmed
from .realtime import VoiceError, Cancelled
from .providers import client, OFFLINE, REALTIME
from .speech import speak, warm_up
from .intent import directed, normalized, semantics
from .listening import Focus, extractor
from .playback import Playback


@dataclass
class Status:
    phase: str = "off"
    caption: str = ""
    level: float = 0
    shared: bool = False


class Session:
    def __init__(self, engine, desktop=None, wake=b""):
        self.engine = engine
        self.cancelled = threading.Event()
        self.model = engine.model
        self.voice = engine.voice
        self.testing = engine.testing
        self.cloud = None if self.testing else client(
            self.model, engine.key, self.cancelled, engine.native_voice)
        self.desktop = desktop
        self.confirmation = None
        self.controls = control.Controller(self)
        if self.cloud:
            self.cloud.tools = control.TOOLS + (SCREEN_TOOLS if desktop else [])
            self.cloud.instructions += control.RULES + (SCREEN_RULES if desktop else "")
        self.queue = Queue()
        self.speaker = Speaker()
        self.started = self.idle = time.monotonic()
        self.listening = True
        self.utterance = Utterance()
        self.focus = Focus(wake)
        self.pending = bytearray()
        self.question = False
        self.last_request = ""

    def stop(self):
        self.cancelled.set()
        if self.desktop:
            self.desktop.closed.set()
            from gi.repository import GLib
            GLib.idle_add(self.desktop.close)
        self.speaker.stop()
        self.queue.put(None)

    def report(self, phase, caption="", level=0):
        with self.engine.lock:
            if self.cancelled.is_set():
                raise Cancelled()
            self.engine.status = Status(phase, caption, level, self.desktop is not None)

    def review(self, question):
        # Approval has its own capture window. Don't accept a previous answer,
        # loudspeaker playback, or the tail of a spoken response as permission.
        self.speaker.drain()
        if self.cancelled.wait(.32):
            raise Cancelled()
        answer = Queue()
        with self.engine.lock:
            self.report("review", question)
            self.confirmation = (Utterance(), answer)
        try:
            for _ in range(200):
                if self.cancelled.wait(.1):
                    raise Cancelled()
                if not answer.empty():
                    pcm = answer.get_nowait()
                    reason, _ = self.focus.check(pcm, self.engine.playback)
                    if (self.focus.established and not reason and confirmed(pcm)
                            and normalized(self.engine.transcribe(pcm, self.cancelled)) == "confirm action"):
                        self.report("working", "Applying action")
                        return
                    break
            self.engine.dismiss(self)
            raise Cancelled()
        finally:
            self.confirmation = None

    def action(self, name, args, *, local=False):
        try:
            return self.controls.execute(name, args, run_action, local=local)
        except (Cancelled, VoiceError):
            raise
        except Exception as exc:
            logging.warning("Action failed (%s)", type(exc).__name__)
            return "I couldn't complete that action."

    def play(self, pcm):
        self.report("speaking", self.engine.status.caption)
        self.speaker.play(pcm)

    def respond(self, pcm):
        """The sole ingress for a captured turn. Fail closed before any side effect."""
        reason, voice = self.focus.check(pcm, self.engine.playback)
        if reason:
            return reason
        transcript = self.engine.transcribe(pcm, self.cancelled)
        if not transcript:
            return "Unclear speech"
        self.controls.reset()
        steps = control.plan(transcript, self.last_request)
        command = steps[0] if steps else None
        if command and command[0] == "dismiss":
            self.engine.dismiss(self)
            raise Cancelled()
        if not directed(transcript, follow_up=self.focus.established, question=self.question,
                        local=bool(command), recent=time.monotonic() - self.idle < 10,
                        previous=self.last_request):
            return "Background conversation"
        if not self.testing and not self.cloud and not command:
            return "Outside offline commands"
        if self.cancelled.is_set():
            raise Cancelled()
        self.focus.accept(voice, pcm)
        self.last_request = transcript
        self.question = False
        if self.testing:
            return ""
        self.report("working")
        if command and command[0] == "request_sharing":
            if self.desktop:
                reply = "You're already sharing this screen."
            elif self.cloud and self.engine.request_sharing:
                self.engine.request_sharing(self)
                return ""
            else:
                reply = "Choose a cloud model and save its key to share a screen."
        elif steps:
            if not all(control.valid(n, a) for n, a in steps):
                reply = "I couldn't validate the whole request. Nothing was changed."
            else:
                results = []
                for index, (name, args) in enumerate(steps):
                    result = self.action(name, args, local=True)
                    results.append(result)
                    if index + 1 < len(steps) and not control.can_continue(name, result):
                        results.append("I stopped before the next step.")
                        break
                reply = " ".join(results)
            if (self.cloud and self.model.protocol != "realtime" and
                    all(n in control.PUBLIC_MEMORY for n, a in steps)):
                self.cloud.turns.append([{"role":"user", "content":transcript},
                                         {"role":"assistant", "content":reply}])
                self.cloud.turns = self.cloud.turns[-5:]
        elif self.cloud and self.model.protocol == "realtime":
            self.cloud.reply(pcm, self.play, self.action)
            self.question = self.cloud.asked_question
            return ""
        elif self.cloud:
            self.report("working", transcript)
            reply = self.cloud.reply(transcript, self.action)
        else:
            return "Outside offline commands"
        self.question = reply.rstrip().endswith("?")
        self.report("working", reply)
        speak(reply, self.voice, self.play, self.cancelled)
        return ""

    def run(self):
        try:
            while (pcm := self.queue.get()) is not None:
                if self.cancelled.is_set():
                    return
                try:
                    reason = self.respond(pcm)
                    del pcm
                    if not reason and not self.testing:
                        self.speaker.drain()
                        self.cancelled.wait(.32)
                except Cancelled:
                    return
                except Exception as exc:
                    logging.warning("Voice turn failed (%s)", type(exc).__name__)
                    msg = str(exc) if isinstance(exc, VoiceError) else "Check the local models, network or audio"
                    self.report("error", msg)
                    self.speaker.stop()
                    if self.cloud:
                        self.cloud.close()
                    self.cancelled.wait(3)
                    self.engine.dismiss(self)
                    return
                with self.engine.lock:
                    if self.cancelled.is_set():
                        return
                    if not reason:
                        self.idle = time.monotonic()
                    elif time.monotonic() - self.idle > (30 if self.focus.established else 12):
                        self.engine.dismiss(self)
                        return
                    if self.testing:
                        self.engine.test_count += 1
                        self.engine.test_result = reason or "Request accepted"
                    # Preserve the onset of a real command spoken while a rejected
                    # clip was checked. Never replay audio across an accepted turn.
                    if reason and self.pending and len(self.pending) <= 32000:
                        speech = self.utterance.push(bytes(self.pending))
                        self.pending.clear()
                        if speech == b"":
                            self.engine.dismiss(self)
                            return
                        if speech:
                            self.queue.put(speech)
                            continue
                    self.pending.clear()
                    self.report("listening", "Local test" if self.testing else "")
                    self.listening = True
        except Cancelled:
            pass
        finally:
            self.focus.clear()
            self.last_request = ""
            self.speaker.stop()
            if self.cloud:
                self.cloud.close()


class Engine:
    def __init__(self, key="", model=REALTIME):
        self.key = key
        self.model = model if key else OFFLINE
        self.dictation = None
        self.voice = "heart"
        self.native_voice = "marin"
        self.request_sharing = None
        self.lock = threading.RLock()
        self.offline_lock = threading.Lock()
        self.playback = Playback()
        self.preview_until = 0.
        self.testing = self.reset_decoder = False
        self.test_result = ""
        self.test_count = 0
        self.enabled = self.locked = False
        self.status = Status()
        self.session = None
        self.runner = None
        self.generation = 0

    def configure(self, *, enabled=None, locked=None, key=None, model=None):
        with self.lock:
            if enabled is not None:
                self.enabled = enabled
            if locked is not None:
                self.locked = locked
            if model is not None:
                if model.provider != self.model.provider:
                    self.key = ""
                self.model = model
            if key is not None:
                self.key = key
            self.dismiss()
            self.generation += 1
            self.playback.stop()
            if not self.enabled or self.locked:
                self.status = Status("locked" if self.enabled else "off")
                return
            self.status = Status("starting")
            self.playback.start()
            self.runner = threading.Thread(target=self.capture, args=(self.generation,), daemon=True)
            self.runner.start()
            threading.Thread(target=self.prepare, args=(self.generation,), daemon=True).start()

    def prepare(self, generation):
        """Preload on a worker so the audio loop and preferences stay responsive."""
        try:
            warm_up()
            if generation == self.generation:
                with self.offline_lock:
                    if self.dictation is None:
                        self.dictation = Dictation()
            if generation == self.generation:
                extractor()
            if generation == self.generation and self.key:
                semantics()
        except Exception as exc:
            # The actual checks remain mandatory on every request.
            logging.warning("Model preload failed (%s)", type(exc).__name__)

    def transcribe(self, pcm, cancelled):
        with self.offline_lock:
            if cancelled.is_set():
                raise Cancelled()
            if self.dictation is None:
                self.dictation = Dictation()
            return self.dictation.transcribe(pcm, cancelled)

    def set_preview(self, active):
        with self.lock:
            self.dismiss()
            self.preview_until = float("inf") if active else time.monotonic() + .45

    def set_test(self, active):
        with self.lock:
            self.dismiss()
            self.testing = active
            self.reset_decoder = True
            self.test_result = ""
            self.test_count = 0

    def wake(self, desktop=None, *, reference=b""):
        with self.lock:
            if (self.status.phase != "standby" or time.monotonic() < self.preview_until
                    or (desktop and (not self.key or self.testing))):
                if desktop:
                    desktop.close()
                return
            self.session = Session(self, desktop, reference)
            self.session.report("listening", "Local test" if self.testing else "")
            if self.testing:
                self.test_count = 0
                self.test_result = "Listening for a request"
            threading.Thread(target=self.session.run, daemon=True).start()

    def dismiss(self, caller=None):
        with self.lock:
            if self.session and (caller is None or caller is self.session):
                self.session.stop()
                self.session = None
                self.status = Status("standby")
                self.reset_decoder = True

    def frame(self, pcm, keyword, command=b"", reference=b""):
        # Called with the lock held. ASR, speaker checks and network use a worker.
        session = self.session
        now = time.monotonic()
        if not session:
            if keyword != "wake" or now < self.preview_until:
                return
            if self.playback.echo(reference + command):
                if self.testing:
                    self.test_result = "Computer playback"
                return
            self.wake(reference=reference)
            session = self.session
            if not session or not command:
                return
            # The decoder has consumed the current frame. Feed the suffix once
            # in small timestamp order, then resume the live stream.
            pcm = command
        if keyword == "sleep" or now - session.started > 300:
            self.dismiss()
            return
        if session.confirmation:
            utterance, answer = session.confirmation
            speech = utterance.push(pcm)
            if speech is not None and answer.empty():
                session.confirmation = None
                answer.put(speech)
            return
        if not session.listening:
            if self.status.phase == "listening" and len(session.pending) <= 32000:
                session.pending.extend(pcm)
            return
        deadline = 30 if session.focus.established else 12
        if now - session.idle > deadline and session.utterance.started is None:
            self.dismiss()
            return
        level = math.sqrt(float(np.mean(samples(pcm)**2)))
        self.status.level = min(1, level * 16)
        speech = session.utterance.push(pcm)
        if speech == b"":
            self.dismiss()
        elif speech:
            session.listening = False
            self.status.level = 0
            session.queue.put(speech)

    def capture(self, generation):
        try:
            detector = Keywords()
            while generation == self.generation:
                try:
                    self.record(generation, detector)
                except OSError:
                    with self.lock:
                        if generation != self.generation:
                            return
                        self.dismiss()
                        self.status = Status("mic_error")
                        self.playback.stop()
                    time.sleep(3)
                    detector.reset()
        except Exception as exc:
            logging.error("Capture failed (%s)", type(exc).__name__)
            with self.lock:
                if generation == self.generation:
                    self.dismiss()
                    self.status = Status("failed")
                    self.playback.stop()

    def record(self, generation, detector):
        with subprocess.Popen(RECORD, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as rec:
            try:
                buf = bytearray()
                last = time.monotonic()
                while generation == self.generation:
                    if not select.select([rec.stdout], [], [], .15)[0]:
                        if time.monotonic() - last > 4:
                            raise OSError("Audio timed out")
                        continue
                    chunk = os.read(rec.stdout.fileno(), 8192)
                    if not chunk:
                        raise OSError("Microphone unavailable")
                    last = time.monotonic()
                    buf.extend(chunk)
                    while len(buf) >= FRAME:
                        pcm = bytes(buf[:FRAME])
                        del buf[:FRAME]
                        if time.monotonic() < self.preview_until:
                            self.reset_decoder = True
                            continue
                        if self.reset_decoder:
                            detector.reset()
                            self.reset_decoder = False
                        keyword = detector.push(pcm)
                        with self.lock:
                            if generation != self.generation:
                                return
                            if self.reset_decoder:
                                continue
                            if self.status.phase in ("starting", "mic_error"):
                                self.status = Status("standby")
                                self.playback.start()
                            self.frame(pcm, keyword, detector.command, detector.reference)
            finally:
                rec.terminate()
