"""Local acoustic validation. A speaker anchor lives for exactly one session."""
from functools import lru_cache

from .audio import speech_level
from .speaker_check import SpeakerCheck


@lru_cache(maxsize=1)
def extractor():
    return SpeakerCheck()


class Focus:
    def __init__(self, wake):
        self.wake = wake
        self.level = speech_level(wake)
        self.anchor = None
        self.established = False

    def clear(self):
        self.wake = b""
        self.anchor = None
        self.established = False

    def check(self, pcm, playback):
        if playback.echo(pcm):
            return "Computer playback", None
        if speech_level(pcm) < max(.0025, .23 * self.level):
            return "Too quiet or distant", None
        verifier = extractor()
        if self.wake:
            self.anchor = verifier.embedding(self.wake)
            self.wake = b""
            if self.anchor is None:
                # A failed spoken wake must never become a manual wake.
                return "Unclear wake phrase", None
        voice = verifier.embedding(pcm)
        if voice is None or (self.level and not verifier.accepts(
                self.anchor, voice, follow_up=self.established)):
            return "Different or unclear voice", None
        # Check sections independently. A good match on the first few words
        # should not carry an entire second speaker through a long recording.
        if len(pcm) >= 4 * 32000:
            for pos in range(0, len(pcm) - 32000, 2 * 32000):
                part = pcm[pos:pos + 2 * 32000]
                if not verifier.accepts(voice if self.anchor is None else self.anchor,
                                        verifier.embedding(part)):
                    return "Mixed or unclear voices", None
        return "", voice

    def accept(self, voice, pcm):
        if not self.established:
            self.anchor = voice if self.anchor is None else SpeakerCheck.blend(self.anchor, voice)
            self.level = speech_level(pcm)
            self.established = True
