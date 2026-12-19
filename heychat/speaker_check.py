"""Local speaker continuity for a single conversation.

The extractor is reusable. Only the caller holds the temporary reference.
Short clips, similar voices and replays can fool this heuristic. It cannot
authenticate a person or replace explicit action review.
"""
from pathlib import Path
import threading

import numpy as np

from .audio import samples


MODEL = (Path(__file__).resolve().parent.parent / "listening" /
         "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx")


def _unit(vector):
    norm = np.linalg.norm(vector)
    if not np.isfinite(norm) or norm < 1e-8:
        return None
    return vector / norm


class SpeakerCheck:
    # A short wake alone gives less evidence than a full accepted request.
    # A follow-up without an explicit wake must clear the higher threshold.
    WAKE_MIN = .24
    FOLLOW_UP_MIN = .35

    def __init__(self):
        import sherpa_onnx as sherpa
        if not MODEL.is_file():
            raise FileNotFoundError(MODEL)
        config = sherpa.SpeakerEmbeddingExtractorConfig(
            model=str(MODEL), num_threads=1, provider="cpu")
        self._extractor = sherpa.SpeakerEmbeddingExtractor(config)
        self._lock = threading.Lock()

    def embedding(self, pcm):
        """Return a unit vector from speech-checked mono 16 kHz PCM16."""
        if not pcm or len(pcm) % 2 or len(pcm) < 6400:
            return None
        signal = samples(pcm)
        # Trim quiet padding with 10 ms windows, retaining 30 ms for consonants.
        windows = signal[:len(signal) // 160 * 160].reshape(-1, 160)
        levels = np.sqrt(np.mean(windows ** 2, axis=1))
        active = np.flatnonzero(levels > max(.001, .05 * np.percentile(levels, 95)))
        if len(active) < 15:
            return None
        signal = signal[max(0, active[0] - 3) * 160:(active[-1] + 4) * 160]
        with self._lock:
            stream = self._extractor.create_stream()
            stream.accept_waveform(16000, signal)
            stream.input_finished()
            if not self._extractor.is_ready(stream):
                return None
            vector = np.asarray(self._extractor.compute(stream), dtype=np.float32)
        return _unit(vector)

    @staticmethod
    def blend(wake, first_command):
        """Anchor once per session to avoid drift towards other speakers."""
        if wake is None or first_command is None:
            return None
        return _unit(wake + 2 * first_command)

    @staticmethod
    def similarity(reference, candidate):
        """Cosine similarity between unit embeddings, or -1 for missing data."""
        if reference is None or candidate is None:
            return -1.
        score = float(np.dot(reference, candidate))
        return max(-1., min(1., score)) if np.isfinite(score) else -1.

    def accepts(self, reference, candidate, *, follow_up=False):
        threshold = self.FOLLOW_UP_MIN if follow_up else self.WAKE_MIN
        return self.similarity(reference, candidate) >= threshold

    def matches(self, reference, command):
        """Compare two PCM16 clips without storing either voice."""
        return self.accepts(self.embedding(reference), self.embedding(command))
