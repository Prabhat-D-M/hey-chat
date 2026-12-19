"""Speech synthesis for offline mode and text-based agents."""
from functools import lru_cache
from queue import SimpleQueue
import re
import textwrap
import threading

import numpy as np

from .audio import BASE
from .realtime import Cancelled, VoiceError


# Speaker IDs are specific to the bundled Kokoro v1.0 voice table.
LOCAL_VOICES = {
    "heart": ("Heart · US", 3), "bella": ("Bella · US", 2),
    "michael": ("Michael · US", 16), "fenrir": ("Fenrir · US", 14),
    "emma": ("Emma · UK", 21), "george": ("George · UK", 26),
}
NATIVE_VOICES = ("marin", "cedar", "coral", "sage", "ash", "verse")
SAMPLE = "Hi there. How can I help you today?"
_lock = threading.Lock()


@lru_cache(maxsize=1)
def synthesizer():
    import sherpa_onnx as sherpa
    root = BASE / "kokoro"
    model = sherpa.OfflineTtsKokoroModelConfig(
        model=str(root / "model.int8.onnx"), voices=str(root / "voices.bin"),
        tokens=str(root / "tokens.txt"), data_dir=str(root / "espeak-ng-data"),
        lexicon=str(root / "lexicon-us-en.txt"), lang="en-us")
    cfg = sherpa.OfflineTtsConfig(
        model=sherpa.OfflineTtsModelConfig(kokoro=model, num_threads=4, provider="cpu"),
        max_num_sentences=1)
    return sherpa.OfflineTts(cfg)


def warm_up():
    try:
        with _lock:
            synthesizer()
    except Exception:
        # The interpreter can still capture and display requests.
        pass


def speak(text, voice, play, cancelled):
    """Start playing the first sentence while Kokoro renders the rest."""
    audio = SimpleQueue()

    def emit(samples, progress):
        if cancelled.is_set():
            return 0
        # Moderate gain at full system volume. Never amplify quiet passages.
        signal = np.asarray(samples, dtype=np.float32)
        if signal.size:
            gain = min(.78, .055 / max(.001, float(np.sqrt(np.mean(signal**2)))))
            audio.put(np.clip(signal * (gain * 32767), -32767, 32767).astype("<i2").tobytes())
        return 1  # Sherpa 1.13 continues when the callback returns 1.

    def generate():
        try:
            with _lock:
                if cancelled.is_set():
                    return
                tts = synthesizer()
                clean = re.sub(r"[`*_#]", "", text).strip()
                for part in textwrap.wrap(clean, 450):
                    if cancelled.is_set():
                        break
                    tts.generate(part, sid=LOCAL_VOICES[voice][1], speed=1.0, callback=emit)
        except Exception:
            audio.put(VoiceError("Voice unavailable · check the Kokoro installation"))
        finally:
            audio.put(None)

    threading.Thread(target=generate, daemon=True).start()
    played = False
    while (chunk := audio.get()) is not None:
        if cancelled.is_set():
            raise Cancelled()
        if isinstance(chunk, VoiceError):
            raise chunk
        play(chunk)
        played = True
    if not played and not cancelled.is_set():
        raise VoiceError("No speech generated")
