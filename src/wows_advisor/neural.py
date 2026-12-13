"""The XO's better voice: a neural voice (Kokoro, on the CPU) through a ship's-radio filter.

``voice_engine = "neural"`` in config.toml picks it; Windows' own voice (voice.Speaker) stays the
default and the fallback. Same job as Speaker: ``say`` queues a line, one worker speaks them in
order so they never talk over each other.

The radio filter is what makes it sound like a crewman on the intercom rather than a text
reader: the band a radio carries (about 300 to 3,400 Hz), a little drive, a low hiss under the
words, and a squelch burst at each end. ``voice_radio = false`` gives the clean voice.

Needs the optional packages (``pip install -e .[talk]``) and the voice files
(``wows-advisor talk-setup``); without them the feed falls back to Windows' voice and says so.
"""

from __future__ import annotations

import queue
import threading
import urllib.request
from pathlib import Path
from typing import Callable

from .config import DATA_DIR
from .voice import log

VOICE_DIR = DATA_DIR / "models" / "kokoro"
RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = {"kokoro-v1.0.int8.onnx": 80_000_000, "voices-v1.0.bin": 25_000_000}  # name -> smallest sane size
DEFAULT_STYLE = "bm_george"  # a British male voice: a naval officer, not a sat-nav
BRITISH = ("bf_", "bm_")


def ready(voice_dir: Path = VOICE_DIR) -> bool:
    return all((voice_dir / name).is_file() and (voice_dir / name).stat().st_size >= size
               for name, size in FILES.items())


def download(voice_dir: Path = VOICE_DIR, report: Callable[[str], None] = print) -> None:
    """Fetch the voice files from the kokoro-onnx release (talk-setup asks first)."""
    voice_dir.mkdir(parents=True, exist_ok=True)
    for name, size in FILES.items():
        target = voice_dir / name
        if target.is_file() and target.stat().st_size >= size:
            continue
        report(f"Downloading {name}...")
        part = target.with_suffix(target.suffix + ".part")
        with urllib.request.urlopen(RELEASE + name, timeout=60) as resp, open(part, "wb") as fh:
            while chunk := resp.read(1 << 20):
                fh.write(chunk)
        if part.stat().st_size < size:
            part.unlink()
            raise RuntimeError(f"{name} came down too small; try again")
        part.replace(target)


def radio(samples, rate: int, seed: int = 7):
    """A clean voice -> the same words over a ship's radio."""
    import numpy as np

    x = np.asarray(samples, dtype="float32")
    if not x.size:
        return x
    level = float(np.max(np.abs(x))) or 1.0  # the input's level: what the band leaves stays in proportion
    # The band a radio carries, with soft edges so it doesn't ring.
    spec = np.fft.rfft(x)
    f = np.fft.rfftfreq(x.size, 1 / rate)
    band = np.clip((f - 250) / 150, 0, 1) * np.clip((3600 - f) / 400, 0, 1)
    x = np.fft.irfft(spec * band, n=x.size).astype("float32")
    # A little drive: the speaker pushed slightly too hard.
    x = np.tanh(2.2 * x / level) / np.tanh(2.2)
    rng = np.random.default_rng(seed)
    x = x + 0.012 * rng.standard_normal(x.size).astype("float32")

    def squelch(ms: int):
        n = int(rate * ms / 1000)
        burst = rng.standard_normal(n).astype("float32") * np.linspace(1, 0, n, dtype="float32") ** 2
        bs = np.fft.rfft(burst)
        bf = np.fft.rfftfreq(n, 1 / rate)
        return 0.25 * np.fft.irfft(bs * ((bf > 1500) & (bf < 5000)), n=n).astype("float32")

    gap = np.zeros(int(rate * 0.04), dtype="float32")
    return np.concatenate([squelch(90), gap, x * 0.85, gap, squelch(60)]).astype("float32")


class NeuralSpeaker:
    """Speaks lines with Kokoro, through the radio filter, on one output device."""

    def __init__(self, style: str = DEFAULT_STYLE, volume: int = 60, rate: int = 1, device: str = "",
                 radio_on: bool = True, voice_dir: Path = VOICE_DIR, log_path: Path | None = None,
                 on_result: Callable[[str, str, str], None] | None = None):
        self.style = style or DEFAULT_STYLE
        self.volume = max(0, min(100, int(volume))) / 100
        self.speed = max(0.7, min(1.4, 1.0 + int(rate) * 0.04))  # the SAPI rate scale, roughly
        self.device = device
        self.radio_on = radio_on
        self.voice_dir = voice_dir
        self.log_path = log_path
        self.on_result = on_result
        self.broken: str | None = None
        self._q: queue.Queue[str | None] = queue.Queue()
        self._engine = None
        self._sd = None

    def start(self) -> None:
        """Load the voice now, before any battle, so the first line isn't late."""
        try:
            import sounddevice as sd
            from kokoro_onnx import Kokoro

            self._sd = sd
            self._engine = Kokoro(str(self.voice_dir / "kokoro-v1.0.int8.onnx"), str(self.voice_dir / "voices-v1.0.bin"))
        except Exception as exc:
            self.broken = f"Neural voice unavailable: {exc}"
            log(f"error: {self.broken}", self.log_path)
            raise
        threading.Thread(target=self._run, daemon=True, name="neural-voice").start()

    def _output(self):
        if not self.device:
            return None  # Windows' default at that moment
        for i, d in enumerate(self._sd.query_devices()):
            if d["max_output_channels"] > 0 and self.device.lower() in d["name"].lower():
                return i
        return None

    def _run(self) -> None:
        while (text := self._q.get()) is not None:
            try:
                lang = "en-gb" if self.style.startswith(BRITISH) else "en-us"
                samples, rate = self._engine.create(text, voice=self.style, speed=self.speed, lang=lang)
                if self.radio_on:
                    samples = radio(samples, rate)
                device = self._output()
                self._sd.play(samples * self.volume, rate, device=device, blocking=True)
                where = self._sd.query_devices(device, "output")["name"] if device is not None else "default output"
                log(f"said: {text}  [{where}]", self.log_path)
                if self.on_result:
                    self.on_result("said", where, text)
            except Exception as exc:  # one bad line, not a dead voice
                log(f"error: {text}  [{exc}]", self.log_path)
                if self.on_result:
                    self.on_result("error", str(exc), text)

    def say(self, text: str) -> None:
        self._q.put(" ".join(text.split()))

    def stop(self) -> None:
        self._q.put(None)
