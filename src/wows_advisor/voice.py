"""Spoken callouts: the XO you can hear without looking away from the game.

Off unless ``voice = true`` in config.toml (or ``wows-advisor ui --voice``). Speech is Windows'
own SAPI voice, driven from Python through one hidden PowerShell process, so the feed page never
needs a click (browsers block speech until the page has had a user gesture).

What is said, for the battle on screen while it is live:
  - at load: "XO online", so silence means something is broken; in a mode the advisor can't read
    (event ships it can't identify), "XO online. No intel for this mode." and nothing more;
  - once, when the briefing is ready: the XO's first target (or the top threat, with the XO off);
  - operations: 30 s and 10 s before each wave learned from earlier runs;
  - other battles: "about N minutes left" at the minutes in ``voice_phases``;
  - the battle orders (orders.py): the job and opening order when the battle starts, then each
    phase's order as it begins ("Mid game. Radar their destroyers out of caps.").

Only what the page already shows: our roster, the XO's briefing and the waves learned from
finished replays. Never live enemy positions.

Every line is logged to data/voice.log with the device it played on (or the error), and
``wows-advisor voice-test`` speaks a test line and lists the voices and output devices. Each line
picks the output device afresh: Windows' default at that moment (a headset switched to mid-session
is followed), or the one named by ``voice_device``.
"""

from __future__ import annotations

import base64
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import DATA_DIR

LOG_PATH = DATA_DIR / "voice.log"
LOG_MAX_BYTES = 512_000  # then the log starts over (the last one kept as voice.log.1)

WAVE_WARNINGS_S = (30, 10)  # seconds before each wave's usual contact time
LATE_S = 4  # a callout this late (the feed started mid-battle, a hiccup) is dropped, not said
TARGET_STALE_S = 180  # don't announce the top target once the battle is this far along
PREBATTLE_S = 30  # load to "battle starts": the countdown, roughly; the clock counts from load
TICK_S = 0.5

NUMBERS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
           "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
           "eighteen", "nineteen", "twenty"]
SECONDS = {30: "thirty", 20: "twenty", 15: "fifteen", 10: "ten", 5: "five"}
CLASS_WORD = {"DD": "destroyer", "CA": "cruiser", "BB": "battleship", "CV": "carrier", "SS": "submarine",
              "?": "ship"}
COMPASS = {"N": "north", "NE": "northeast", "E": "east", "SE": "southeast", "S": "south",
           "SW": "southwest", "W": "west", "NW": "northwest", "C": "center"}


def number(n: int) -> str:
    return NUMBERS[n] if 0 <= n < len(NUMBERS) else str(n)


def mix(classes: dict | None) -> str:
    """{"CA": 3, "DD": 1} -> "three cruisers, one destroyer"."""
    parts = []
    for cls, n in (classes or {}).items():
        word = CLASS_WORD.get(cls, cls)
        parts.append(f"{number(n)} {word}{'s' if n != 1 else ''}")
    return ", ".join(parts) or "contacts"


def bearing(where: str | None) -> str:
    """"SW 13 km" -> "southwest". The distance stays on the page; spoken, it is noise."""
    if not where:
        return ""
    return COMPASS.get(where.split()[0].upper(), "")


@dataclass
class Callout:
    id: str  # once per battle: e.g. "wave2-30"
    at_s: float  # seconds since load when it is due
    text: str


def plan(battle: dict, phases: list[int] | tuple[int, ...] = (8,)) -> list[Callout]:
    """Every timed callout for a battle, from its clock basis (seconds since load)."""
    out: list[Callout] = []
    op = battle.get("operation")
    if op:
        for n, w in enumerate(op.get("waves") or []):
            where = bearing(w.get("where"))
            what = mix(w.get("classes")) + (f", {where}" if where else "")
            first = True  # the first warning names the ships; a later one just the time and bearing
            for lead in WAVE_WARNINGS_S:
                at = w["contact_s"] - lead
                if at <= 0:
                    continue
                secs = SECONDS.get(lead, str(lead))
                if first:
                    text = f"Contact in {secs} seconds: {what}."
                else:
                    text = f"{secs.capitalize()} seconds{', ' + where if where else ''}."
                out.append(Callout(f"wave{n}-{lead}", at, text))
                first = False
    elif battle.get("duration_s"):
        for minutes in sorted(set(phases), reverse=True):
            at = PREBATTLE_S + battle["duration_s"] - minutes * 60
            if at > PREBATTLE_S:
                out.append(Callout(f"left{minutes}",
                                   at, f"About {number(minutes)} minute{'s' if minutes != 1 else ''} left."))
    orders = battle.get("orders")
    if orders and not no_intel(battle):
        for i, ph in enumerate(orders.get("phases") or []):
            order = spoken(ph["order"])
            text = f"Orders: {orders['job']}. {order}." if i == 0 else f"{ph['name']} game. {order}." \
                if ph["name"] == "Mid" else f"{ph['name']}. {order}."
            out.append(Callout(f"orders-{ph['name'].lower()}", ph["from_s"], text))
    return sorted(out, key=lambda c: c.at_s)


SPOKEN = {"DDs": "destroyers", "DD": "destroyer", "AA": "A A", "CV": "carrier", "km": "kilometers",
          "vs": "versus", "HE": "H E", "AP": "A P"}


def spoken(text: str) -> str:
    """Card shorthand said in full: "DDs" is "destroyers" out loud, "15.7 km" is "15.7 kilometers"."""
    import re

    return re.sub(r"\b(DDs|DD|AA|CV|km|vs|HE|AP)\b", lambda m: SPOKEN[m.group(1)], text)


def no_intel(battle: dict) -> bool:
    from .llm import no_intel as why

    return bool(why(battle))


def online_line(battle: dict) -> str:
    """The first words at load: proof the voice works, and whether there is anything to say."""
    return "XO online. No intel for this mode." if no_intel(battle) else "XO online."


def log(text: str, path: Path | None = None) -> None:
    """One line of the voice log: what was said (or tried) and where."""
    path = path or LOG_PATH
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            path.replace(path.with_suffix(".log.1"))
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {text}\n")
    except OSError:
        pass


def target_line(battle: dict) -> str | None:
    """The one line at load: the XO's first target once the briefing is ready, else the top threat.

    None while the XO is still thinking."""
    xo = battle.get("xo")
    if (xo and xo.get("no_intel")) or no_intel(battle):
        return None  # "ship #4290000144" is no target to name
    if xo and xo.get("state") == "thinking":
        return None
    if xo and xo.get("state") == "ready" and xo.get("targets"):
        t = xo["targets"][0]
        return f"Sink the {t['ship']}" + (f", the {t['type']}," if t.get("type") else "") + " first."
    enemies = battle.get("enemies") or []  # ranked by threat, as on the page
    return f"Top threat: {enemies[0]['name']}." if enemies else None


def _safe(text: str) -> str:
    """Text that goes into the PowerShell script: letters, digits, spaces, a few marks."""
    return "".join(c for c in text if c.isalnum() or c in " -()")


class Speaker:
    """One hidden PowerShell process speaking lines through SAPI, in order, one at a time.

    Each line gets a new SAPI voice, so it plays on the output device of that moment: Windows' default
    (switching to a headset mid-session is followed), or the one whose name contains ``device``. The
    process reports each line back ("said" with the device, or "error"), and that goes to the log."""

    SCRIPT = r"""
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$want = '{name}'; $device = '{device}'
while ($null -ne ($line = [Console]::In.ReadLine())) {{
  if (-not $line) {{ continue }}
  try {{
    $v = New-Object -ComObject SAPI.SpVoice
    $v.Volume = {volume}; $v.Rate = {rate}
    if ($want) {{ foreach ($t in $v.GetVoices()) {{ if ($t.GetDescription() -like "*$want*") {{ $v.Voice = $t; break }} }} }}
    $out = $null
    if ($device) {{ foreach ($o in $v.GetAudioOutputs()) {{ if ($o.GetDescription() -like "*$device*") {{ $v.AudioOutput = $o; $out = $o.GetDescription(); break }} }} }}
    if (-not $out) {{ $out = 'default: ' + $v.AudioOutput.GetDescription() }}
    if ($device -and $out.StartsWith('default')) {{ $out = "no output matches '$device', $out" }}
    [void]$v.Speak($line, 0)
    [Console]::Out.WriteLine("said`t$out`t$line")
  }} catch {{ [Console]::Out.WriteLine("error`t" + $_.Exception.Message + "`t$line") }}
  [Console]::Out.Flush()
}}
"""

    LIST = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$v = New-Object -ComObject SAPI.SpVoice
foreach ($t in $v.GetVoices()) {{ [Console]::Out.WriteLine("voice`t" + $t.GetDescription()) }}
foreach ($o in $v.GetAudioOutputs()) {{ [Console]::Out.WriteLine("output`t" + $o.GetDescription()) }}
[Console]::Out.WriteLine("default`t" + $v.AudioOutput.GetDescription())
"""

    def __init__(self, volume: int = 60, rate: int = 1, name: str = "", device: str = "",
                 on_result: Callable[[str, str, str], None] | None = None, log_path: Path | None = None):
        self.volume = max(0, min(100, int(volume)))
        self.rate = max(-10, min(10, int(rate)))
        self.name = _safe(name)
        self.device = _safe(device)
        self.on_result = on_result  # (status "said"/"error", device or error, line)
        self.log_path = log_path
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self.broken: str | None = None

    def _run_ps(self, script: str, **kw) -> subprocess.Popen:
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        return subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kw)  # never a window mid-battle

    def outputs(self, timeout: float = 20) -> dict:
        """{voices: [...], outputs: [...], default: str}: what SAPI can speak with, and where."""
        proc = self._run_ps(self.LIST.format(), stdin=subprocess.DEVNULL)
        out, _ = proc.communicate(timeout=timeout)
        found: dict = {"voices": [], "outputs": [], "default": None}
        for line in out.decode("utf-8", "replace").splitlines():
            kind, _, text = line.partition("\t")
            if kind == "voice":
                found["voices"].append(text)
            elif kind == "output":
                found["outputs"].append(text)
            elif kind == "default":
                found["default"] = text
        return found

    def _read(self, proc: subprocess.Popen) -> None:
        for raw in proc.stdout:
            status, _, rest = raw.decode("utf-8", "replace").rstrip("\r\n").partition("\t")
            where, _, line = rest.partition("\t")
            if status not in ("said", "error"):
                continue
            log(f"{status}: {line}  [{where}]", self.log_path)
            if self.on_result:
                self.on_result(status, where, line)

    def start(self) -> None:
        """Start the speech process now, before any battle, so the first callout isn't late."""
        with self._lock:
            self._ensure()

    def _ensure(self) -> None:
        if self._proc and self._proc.poll() is None:
            return
        script = self.SCRIPT.format(volume=self.volume, rate=self.rate, name=self.name, device=self.device)
        try:
            self._proc = self._run_ps(script, stdin=subprocess.PIPE)
            threading.Thread(target=self._read, args=(self._proc,), daemon=True, name="voice-log").start()
            self.broken = None
        except OSError as exc:
            self._proc = None
            self.broken = f"Voice unavailable: {exc}"
            log(f"error: could not start the speech process: {exc}", self.log_path)

    def say(self, text: str) -> None:
        line = " ".join(text.split()) + "\n"
        with self._lock:
            self._ensure()
            if not self._proc:
                log(f"error: {text}  [{self.broken or 'no speech process'}]", self.log_path)
                return
            try:
                self._proc.stdin.write(line.encode("utf-8"))
                self._proc.stdin.flush()
            except OSError as exc:
                self._proc = None  # it died; the next line starts a new one
                log(f"error: {text}  [the speech process had stopped: {exc}]", self.log_path)

    def stop(self) -> None:
        with self._lock:
            if self._proc:
                try:
                    self._proc.stdin.close()
                except OSError:
                    pass
                self._proc = None


@dataclass
class Callouts:
    """Decides what to say and when, for the newest live battle. ``tick`` is called about twice a second."""

    say: Callable[[str], None]
    phases: tuple[int, ...] = (8,)
    _said: dict[str, set[str]] = field(default_factory=dict)  # battle key -> callout ids done

    def tick(self, battle: dict | None, now_ms: float | None = None, in_battle: bool = True) -> list[str]:
        if not battle or battle.get("source") != "live" or not in_battle:
            return []
        now_ms = time.time() * 1000 if now_ms is None else now_ms
        done = self._said.setdefault(battle["key"], set())
        t0 = battle.get("clock_t0")
        elapsed = (now_ms - t0) / 1000 if t0 else None
        lines: list[str] = []

        if "online" not in done and (elapsed is None or elapsed < TARGET_STALE_S):
            done.add("online")
            lines.append(online_line(battle))
            if no_intel(battle):
                done.add("target")  # nothing to name

        if "target" not in done and (elapsed is None or elapsed < TARGET_STALE_S):
            text = target_line(battle)
            if text:
                done.add("target")
                lines.append(text)

        if elapsed is not None:
            for c in plan(battle, self.phases):
                if c.id in done or elapsed < c.at_s:
                    continue
                done.add(c.id)
                if elapsed - c.at_s <= LATE_S:
                    lines.append(c.text)

        for text in lines:
            self.say(text)
        return lines


class Voice:
    """The callouts loop: reads the feed's newest battle and speaks what is due."""

    def __init__(self, battle: Callable[[], dict | None], in_battle: Callable[[], bool],
                 speaker: Speaker, phases=(8,), on_say: Callable[[str], None] | None = None):
        self.battle = battle
        self.in_battle = in_battle
        self.speaker = speaker
        self.on_say = on_say
        self.callouts = Callouts(self._say, tuple(phases))
        self._stop = threading.Event()

    def _say(self, text: str) -> None:
        print(f"[voice {time.strftime('%H:%M:%S')}] {text}", flush=True)
        self.speaker.say(text)
        if self.on_say:
            self.on_say(text)

    def start(self) -> None:
        self.speaker.start()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                self.callouts.tick(self.battle(), in_battle=self.in_battle())
            except Exception as exc:  # never let the voice take the feed down
                print(f"[voice] {exc!r}", flush=True)

    def stop(self) -> None:
        self._stop.set()
        self.speaker.stop()
