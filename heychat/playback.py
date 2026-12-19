"""Local-only check for speech leaking from the computer's own speakers."""
from contextlib import contextmanager
import os
import re
import select
import subprocess
import threading
import time

import numpy as np

RATE = 16_000
HISTORY = 6 * RATE * 2  # PCM16 bytes
# stream.monitor (distinct from stream.capture.sink) would give peak levels
# instead of a waveform on PipeWire 1.0. Keep the link passive when idle.
MONITOR = [
    "pw-record", "--rate=16000", "--channels=1", "--format=s16", "--latency=30ms",
    "-P", '{ application.name = "Hey Chat" media.name = "Playback reference" '
          'stream.capture.sink = true node.passive = true '
          'node.dont-fallback = true node.dont-reconnect = true node.dont-move = true }',
]


def _default_sink():
    """Use a validated sink serial. Never issue an untargeted capture command."""
    info = subprocess.check_output(["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"],
        stderr=subprocess.DEVNULL, timeout=1, text=True, errors="replace")
    props = dict(re.findall(r'^\s*\*?\s*([\w.]+)\s*=\s*"([^"]*)"', info, re.M))
    serial = props.get("object.serial", "")
    if props.get("media.class") != "Audio/Sink" or not re.fullmatch(r"[1-9]\d*", serial):
        raise OSError("No output monitor")
    return serial


@contextmanager
def _pipe(args):
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            yield proc.stdout
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=.2)
            except subprocess.TimeoutExpired:
                proc.kill()


def _read(pipe):
    data = os.read(pipe.fileno(), 8192)
    if not data:
        raise OSError("PipeWire disconnected")
    return data


def _signal(pcm):
    # Pre-emphasize consonants. This also suppresses DC, hum and vowel pitch.
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    return x[1:] - .94 * x[:-1]


def _matches(mic, monitor):
    """Estimate delay by normalized cross-correlation, then verify spectral coherence."""
    x = _signal(mic[-3 * RATE * 2:])
    y = _signal(monitor)
    if min(x.size, y.size) < RATE // 7:
        return False
    # Trim quiet padding so the test also works when playback stops before
    # the microphone's end-of-speech detector releases the utterance.
    block = RATE // 100
    energy = np.mean(x[:x.size//block*block].reshape(-1, block)**2, axis=1)
    active = np.flatnonzero(energy > max(4, .003 * energy.max()))
    if len(active) < 10 or np.max(np.abs(y)) < 5:
        return False
    x = x[active[0]*block : (active[-1]+1)*block]
    y = np.pad(y, RATE//5)
    if len(y) < len(x):
        return False
    # Only the valid lags are used, so an FFT covering y suffices.
    n = 1 << (len(y)-1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(y, n) * np.conj(np.fft.rfft(x, n)), n)
    sums = np.cumsum(np.r_[0., y*y], dtype=np.float64)
    power = sums[len(x):] - sums[:-len(x)]
    scores = np.abs(corr[:len(power)]) / np.sqrt(np.sum(x*x)*np.maximum(power, 4*len(x)))
    lag = int(np.argmax(scores))
    if scores[lag] < .14:
        return False
    # Estimate how much of the mic's energy is explained by a consistent
    # acoustic path from playback. A faint video behind a foreground speaker
    # can also have a correlation peak, so that peak alone is insufficient.
    y = y[lag:lag+len(x)]
    window = np.hanning(512).astype(np.float32)

    def spectrum(data):
        frames = np.lib.stride_tricks.sliding_window_view(data, len(window))[::128]
        return np.fft.rfft(frames * window)

    a, b = spectrum(x), spectrum(y)
    # Refine the estimate in ~400 ms groups to tolerate slow drift between
    # the speaker clock and a separate USB or Bluetooth microphone.
    groups = np.linspace(0, len(a), max(1, round(len(a)/50)), endpoint=False, dtype=int)
    cross = np.add.reduceat(a * b.conj(), groups, axis=0)
    playback_power = np.add.reduceat(np.abs(b)**2, groups, axis=0)
    explained = np.sum(np.abs(cross)**2 / (playback_power + 1))
    return bool(explained > .45 * np.sum(np.abs(a)**2))


class Playback:
    """Bounded speaker-output history, independent of the microphone stream."""
    def __init__(self):
        self._lock = threading.Lock()
        self._history = bytearray()
        self._last = 0.
        self._stop = None
        self._worker = None

    def start(self):
        with self._lock:
            if self._stop is None:
                self._stop = threading.Event()
                self._worker = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
                self._worker.start()

    def stop(self):
        with self._lock:
            if self._stop:
                self._stop.set()
                self._stop = None
            worker, self._worker = self._worker, None
            self._history.clear()
        if worker:
            worker.join(timeout=.4)

    def echo(self, pcm):
        with self._lock:
            if not self._history or time.monotonic() - self._last > 2:
                return False
            reference = bytes(self._history)
        return _matches(pcm, reference)

    def _run(self, stop):
        while not stop.is_set():
            try:
                # A metadata event invalidates the target, e.g. on headphone
                # changes. Resolve the new default rather than moving a stream.
                with _pipe(["pw-metadata", "-m", "0", "default.audio.sink"]) as events:
                    if select.select([events], [], [], .1)[0]:
                        _read(events)
                    while not stop.is_set():
                        sink = _default_sink()
                        if stop.is_set():
                            return
                        with _pipe([*MONITOR, "--target", sink, "-"]) as stream:
                            self._collect(stream, events, stop)
            except (OSError, subprocess.SubprocessError):
                # Monitor unavailable. Keep local speech and speaker checks active.
                with self._lock:
                    if not stop.is_set():
                        self._history.clear()
                stop.wait(3)

    def _collect(self, stream, events, stop):
        pending = b""
        while not stop.is_set():
            ready, _, _ = select.select([stream, events], [], [], .1)
            if events in ready:
                _read(events)
                with self._lock:
                    if not stop.is_set():
                        self._history.clear()
                return
            chunk = b""
            if stream in ready:
                chunk = pending + _read(stream)
                split = len(chunk) & ~1
                chunk, pending = chunk[:split], chunk[split:]
            with self._lock:
                if stop.is_set():
                    return
                now = time.monotonic()
                if now - self._last > 2:
                    self._history.clear()
                if chunk:
                    self._history.extend(chunk)
                    del self._history[:-HISTORY]
                    self._last = now
