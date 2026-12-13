"""Push-to-talk: hold a key, ask the XO a question, let go, hear the answer.

Off unless ``talk_key`` is set in config.toml. While the feed runs, the key is checked about 30
times a second with Windows' GetAsyncKeyState: the same read-only check Discord's push-to-talk
uses. Nothing is sent to the game and the key isn't taken from it, so pick one the game doesn't
use (a mouse side button, XBUTTON1 or XBUTTON2, is ideal).

  hold the key   the microphone records (up to MAX_S seconds)
  let go         speech recognition (faster-whisper, on the CPU, primed with this battle's ship
                 names) turns it into text, and ask.py answers from the battle on the page

Needs the optional packages (``pip install -e .[talk]``) and the speech model
(``wows-advisor talk-setup``). Without them the feed runs as before and says why talk is off.
Audio never leaves the PC and nothing is kept: each question is dropped once it is answered.
"""

from __future__ import annotations

import ctypes
import threading
import time
from pathlib import Path
from typing import Callable

from .config import DATA_DIR

MODEL_DIR = DATA_DIR / "models"
STT_MODEL = "base.en"  # ~145 MB; fast on a CPU, and the ship names in the prompt carry the hard words
RATE = 16_000  # what the recognizer wants
MAX_S = 8.0  # a question longer than this is cut off
MIN_S = 0.3  # a tap shorter than this is a slip of the finger, not a question
POLL_S = 1 / 30
CPU_THREADS = 2  # leave the game its cores

# Key names for talk_key -> Windows virtual-key codes.
KEYS = {"XBUTTON1": 0x05, "XBUTTON2": 0x06, "MBUTTON": 0x04, "CAPSLOCK": 0x14, "SCROLLLOCK": 0x91,
        "PAUSE": 0x13, "INSERT": 0x2D, "HOME": 0x24, "END": 0x23, "PAGEUP": 0x21, "PAGEDOWN": 0x22,
        "RALT": 0xA5, "RCTRL": 0xA3, "RSHIFT": 0xA1, "APPS": 0x5D,
        "NUMPAD0": 0x60, "NUMPADPLUS": 0x6B, "NUMPADMINUS": 0x6D, "NUMPADSTAR": 0x6A}
KEYS.update({f"F{n}": 0x6F + n for n in range(1, 25)})
KEYS.update({chr(c): c for c in range(ord("A"), ord("Z") + 1)})
KEYS.update({str(d): 0x30 + d for d in range(10)})

WORDS = "XO, radar, hydro, torps, torpedoes, destroyer, cruiser, battleship, carrier, submarine, threat, job"


def key_code(name: str) -> int | None:
    """"XBUTTON2" -> 6; None for a name not in KEYS."""
    return KEYS.get((name or "").strip().upper().replace(" ", ""))


def key_reader(code: int) -> Callable[[], bool]:
    """A function that says whether the key is held now (Windows only)."""
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    return lambda: bool(user32.GetAsyncKeyState(code) & 0x8000)


def missing() -> list[str]:
    """The optional packages talk needs that aren't installed."""
    import importlib.util

    return [m for m in ("numpy", "sounddevice", "faster_whisper") if importlib.util.find_spec(m) is None]


def model_ready(model_dir: Path = MODEL_DIR) -> bool:
    return any(model_dir.glob(f"models--Systran--faster-whisper-{STT_MODEL}/snapshots/*/model.bin"))


class Recorder:
    """The microphone, open only while the key is held."""

    def __init__(self, device: str = ""):
        import sounddevice as sd

        self.sd = sd
        self.device = self._find(device) if device else None
        self._chunks: list = []
        self._stream = None

    def _find(self, part: str):
        for i, d in enumerate(self.sd.query_devices()):
            if d["max_input_channels"] > 0 and part.lower() in d["name"].lower():
                return i
        return None  # not found: Windows' default microphone

    def start(self) -> None:
        self._chunks = []
        self._stream = self.sd.InputStream(samplerate=RATE, channels=1, dtype="float32", device=self.device,
                                           callback=lambda data, frames, t, status: self._chunks.append(data.copy()))
        self._stream.start()

    def stop(self):
        import numpy as np

        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        return np.concatenate(self._chunks)[:, 0] if self._chunks else np.zeros(0, dtype="float32")


class Recognizer:
    """Speech to text, on the CPU, primed with the ship names it should expect."""

    def __init__(self, model_dir: Path = MODEL_DIR):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(STT_MODEL, device="cpu", compute_type="int8", cpu_threads=CPU_THREADS,
                                  download_root=str(model_dir), local_files_only=True)

    def __call__(self, audio, names: list[str]) -> str:
        prompt = f"{WORDS}. {', '.join(dict.fromkeys(names))}."
        segments, _info = self.model.transcribe(audio, language="en", beam_size=1, initial_prompt=prompt,
                                                condition_on_previous_text=False, vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()


def download_model(model_dir: Path = MODEL_DIR) -> Path:
    """Fetch the speech model into data/models (talk-setup asks first)."""
    from faster_whisper import download_model as fetch

    model_dir.mkdir(parents=True, exist_ok=True)
    return Path(fetch(STT_MODEL, cache_dir=str(model_dir)))


class Talk:
    """The push-to-talk loop. Every part is passed in, so it runs the same under test."""

    def __init__(self, held: Callable[[], bool], recorder, recognize: Callable, battle: Callable[[], dict | None],
                 say: Callable[[str], None], on_heard: Callable[[str, str], None] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.held, self.recorder, self.recognize = held, recorder, recognize
        self.battle, self.say, self.on_heard, self.clock = battle, say, on_heard, clock
        self.last: str | None = None
        self._since: float | None = None
        self._stop = threading.Event()

    def step(self) -> str | None:
        """One look at the key. Returns the answer when a question has just been answered."""
        down = self.held()
        if down and self._since is None:
            self._since = self.clock()
            self.recorder.start()
            return None
        if self._since is None:
            return None
        if down and self.clock() - self._since < MAX_S:
            return None
        took = self.clock() - self._since
        self._since = None
        audio = self.recorder.stop()
        if took < MIN_S:
            return None
        return self._answer(audio)

    def _answer(self, audio) -> str:
        from .ask import answer

        battle = self.battle()
        names = [r["name"] for r in (battle or {}).get("enemies") or []] + \
                [r["name"] for r in (battle or {}).get("allies") or []]
        try:
            heard = self.recognize(audio, names)
        except Exception as exc:  # a recognizer failure is a missed question, not a dead feed
            print(f"[talk] {exc!r}", flush=True)
            heard = ""
        reply = answer(battle, heard, last=self.last) if heard else "Say again."
        if self.on_heard:
            self.on_heard(heard, reply)
        self.say(reply)
        self.last = reply
        return reply

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="talk").start()

    def _run(self) -> None:
        while not self._stop.wait(POLL_S):
            try:
                self.step()
            except Exception as exc:  # never let talk take the feed down
                print(f"[talk] {exc!r}", flush=True)
                self._since = None

    def stop(self) -> None:
        self._stop.set()
