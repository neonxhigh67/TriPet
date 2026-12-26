"""Ultra-soft in-memory notification chimes using Windows winsound (zero external assets)."""

import io
import math
import struct
import sys
import time
import wave
from functools import lru_cache

SAMPLE_RATE = 22050
MIN_GAP = 1.1

# (freq_hz, duration_s, gain) tuples per chime style; kept gentle (~16-18% peak amplitude).
CHIMES = {
    "done": ((1046.5, 0.11, 0.16), (1318.5, 0.17, 0.18)),
    "warning": ((880.0, 0.11, 0.15), (739.99, 0.16, 0.15)),
    "break": ((783.99, 0.22, 0.14),),
}

_last_played = 0.0


@lru_cache(maxsize=8)
def render_chime(kind):
    notes = CHIMES.get(kind, CHIMES["done"])
    pcm = bytearray()
    for freq, dur, gain in notes:
        total = int(SAMPLE_RATE * dur)
        attack = max(1, int(SAMPLE_RATE * 0.012))
        for i in range(total):
            t = i / SAMPLE_RATE
            env = (i / attack) if i < attack else math.exp(-4.8 * (t - 0.012) / max(dur, 0.05))
            # Soft bell: fundamental + gentle 2nd harmonic
            val = 0.82 * math.sin(2 * math.pi * freq * t) + 0.18 * math.sin(4 * math.pi * freq * t)
            sample = max(-32767, min(32767, int(32767 * gain * env * val)))
            pcm.extend(struct.pack("<h", sample))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm)
    return buf.getvalue()


def play_chime(kind="done", *, enabled=True, force=False):
    global _last_played
    if not enabled or sys.platform != "win32":
        return False
    now = time.monotonic()
    if not force and now - _last_played < MIN_GAP:
        return False
    _last_played = now
    try:
        import winsound

        data = render_chime(kind)
        winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        return True
    except (ImportError, RuntimeError, OSError):
        return False
