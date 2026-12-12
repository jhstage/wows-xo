"""Coaching after battles: the after-action reports and the night's session report, on the right model.

Model tiering. The game shares the GPU, so:
- while a battle is loaded, nothing here touches the model (jobs wait);
- while the game client is running (between battles), an AAR is written on the small game-time
  model (``llm_model``, gemma4:e4b by default), so it shows on the page before the next battle;
- how much is written depends on ``coaching``: "short" is three measured lines and never touches the
  model; "short-then-long" (the default) shows those while the game runs and writes the full report
  once it's closed; "long" writes the full report straight away, on the small model while the game runs;
- once the client is closed, the heavier report model (``llm_report_model``: by default the first
  of gpt-oss:20b and gemma4:26b that Ollama has) rewrites the night's AARs. Until then those jobs
  stay queued.

The session report is written when the game closes, after those rewrites: every battle of the night
(replays no more than two hours apart), per ship: how the night went, damage-type shares, what sank
you, how often the XO's call held, the goals, and two or three drills built from the hits. It is all
measured, with no model: 8 Dec's model-written trends listed numbers or fell back on stock remedies.
Markdown under data/reports/, and shown on the feed page between battles.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

from . import aar, debrief, drills, growth
from .config import DATA_DIR
from . import scores
from .llm import OllamaClient, XOUnavailable

REPORTS_DIR = DATA_DIR / "reports"
GAME_PROCESSES = ("worldofwarships64.exe", "worldofwarships32.exe", "worldofwarships.exe")
REPORT_MODELS = ("gpt-oss:20b", "gemma4:26b")  # gpt-oss fits the 4080's 16 GB; gemma4:26b spills to the CPU
REPORT_KEEP_ALIVE = "2m"  # give the GPU back soon after the night's reports
SESSION_GAP_S = 2 * 3600  # replays further apart than this are different sessions
POLL_S = 10.0


# ---------------------------------------------------------------- is the game running?


def game_running(names: tuple[str, ...] = GAME_PROCESSES) -> bool | None:
    """True if a World of Warships client process is running; None if it can't be told."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class Entry(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == wintypes.HANDLE(-1).value:
            return None
        try:
            e = Entry()
            e.dwSize = ctypes.sizeof(Entry)
            ok = k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                if e.szExeFile.lower() in names:
                    return True
                ok = k32.Process32NextW(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(snap)
        return False
    except Exception:
        return None


def report_model(client: OllamaClient | None, configured: str | None) -> str | None:
    """The heavy model: the configured one, or (``auto``) the first installed of REPORT_MODELS."""
    if configured and configured != "auto":
        return configured
    if client is None:
        return None
    try:
        names = client.models()
    except Exception:
        return None
    return next((m for m in REPORT_MODELS if m in names), None)


# ---------------------------------------------------------------- the worker


class Coach:
    """A queue of AAR jobs and the session report, run on a background thread when the GPU is free."""

    def __init__(self, live: OllamaClient | None, heavy_model: str | None, *, registry_loader, game_dir=None,
                 publish_aar=None, publish_report=None, publish_status=None, in_battle=lambda: False,
                 is_game_running=game_running, aar_dir: Path | None = None, reports_dir: Path = REPORTS_DIR,
                 lessons_dir: Path = debrief.LESSONS_DIR, replays_dir: Path | None = None, poll: float = POLL_S,
                 make_client=OllamaClient, coaching: str = "short-then-long", types_loader=None):
        self.coaching = coaching
        self.types_loader = types_loader  # ship name -> type; default: roles from the game and knowledge base
        self.live = live
        self.make_client = make_client
        self.heavy_model = heavy_model  # a model name, "auto" (resolved once Ollama answers), or None
        self.heavy: OllamaClient | None = None
        self._resolve_heavy()
        self.registry_loader = registry_loader
        self.game_dir = game_dir
        self.publish_aar = publish_aar or (lambda key, a: None)
        self.publish_report = publish_report or (lambda r: None)
        self.publish_status = publish_status or (lambda: None)
        self.in_battle = in_battle
        self.is_game_running = is_game_running
        self.aar_dir, self.reports_dir, self.lessons_dir = aar_dir, reports_dir, lessons_dir
        self.replays_dir = replays_dir
        self.poll = poll
        self.jobs: list[dict] = []
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.game: bool | None = None  # last seen: client running
        self.session_due = False
        self._battle: bool | None = None
        self._stop = False
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ queue

    def after_battle(self, key: str, an: debrief.Analysis, battle: dict | None) -> None:
        """A battle's replay was read: build its facts now (CPU only), write its AAR when the GPU allows."""
        try:
            record = aar.build_facts(an, battle, self.registry_loader(), self.game_dir)
        except Exception as exc:  # an unusual replay: no AAR, nothing else affected
            print(f"Could not build the after-action facts for {an.card.get('source')}: {exc!r}", flush=True)
            return
        job = {"key": key, "replay": an.card.get("source"), "ship": an.card.get("ship"),
               "started": an.card.get("started"), "map": an.card.get("map"), "record": record, "tier": None}
        self.publish_aar(key, {"state": "queued", **aar.deterministic(record),
                               "score": scores.for_replay(job["replay"], record, self.aar_dir)})
        with self.lock:
            self.jobs = [j for j in self.jobs if j["replay"] != job["replay"]] + [job]
        self.publish_status()
        self.wake.set()

    def resume(self, key: str, saved: dict) -> None:
        """An AAR written on the game-time model before a restart: queue its rewrite on the heavy model."""
        if not self._upgrades() or not saved.get("facts"):
            return
        job = {"key": key, "replay": saved.get("replay"), "ship": saved.get("ship"), "started": saved.get("started"),
               "map": saved.get("map"), "record": {"facts": saved["facts"], "meta": saved.get("meta") or {}},
               "tier": "quick"}
        with self.lock:
            if all(j["replay"] != job["replay"] for j in self.jobs):
                self.jobs.append(job)
        self.wake.set()

    def pending(self) -> int:
        with self.lock:
            return len(self.jobs)

    # ------------------------------------------------------------ running

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True, name="coach")
        self._thread.start()

    def stop(self) -> None:
        self._stop = True
        self.wake.set()

    def _loop(self) -> None:
        while not self._stop:
            try:
                self.step()
            except Exception as exc:  # never let coaching take the feed down
                print(f"Coach error: {exc!r}", flush=True)
            self.wake.wait(self.poll)
            self.wake.clear()

    def running(self) -> bool:
        """Client running, as far as can be told (unknown counts as running: the GPU stays the game's)."""
        return self.is_game_running() is not False

    def _resolve_heavy(self) -> None:
        if self.heavy is not None or not self.live or not self.heavy_model:
            return
        name = report_model(self.live, self.heavy_model)
        if name is None:
            return  # Ollama not up yet (auto): try again next pass
        self.heavy_model = name
        if name != self.live.model:
            self.heavy = self.make_client(name, self.live.url)
        else:
            self.heavy_model = None  # the same model: no rewrite to wait for

    def step(self) -> None:
        """One pass: note the game opening or closing, then run whatever the GPU allows."""
        self._resolve_heavy()
        running = self.running()
        battle = self.in_battle()
        if battle != self._battle:
            self._battle = battle
            self.publish_status()
        if running != self.game:
            if self.game and not running:
                self.session_due = True  # the game closed: the night is over
            self.game = running
            self.publish_status()
        while not self._stop and not self.in_battle():
            job = self._next(running)
            if job is None:
                break
            self._run(job, running)
            running = self.running()
        if self.session_due and not running and not self.in_battle() and not self._heavy_left():
            self.session_due = False
            self.write_session_report()

    def _upgrades(self) -> bool:
        """Whether a report written now is rewritten once the game closes."""
        if self.coaching == "short" or not self.live:
            return False
        return bool(self.heavy) or self.coaching == "short-then-long"

    def _heavy_left(self) -> bool:
        with self.lock:
            return self._upgrades() and any(j["tier"] != "full" for j in self.jobs)

    def _next(self, running: bool) -> dict | None:
        with self.lock:
            for j in self.jobs:
                if j["tier"] is None:  # not written at all yet: first
                    return j
            if not running and self._upgrades():
                return next((j for j in self.jobs if j["tier"] != "full"), None)
            return None

    def _run(self, job: dict, running: bool) -> None:
        """Write one AAR: on the heavy model once the client is closed, else the game-time one.
        Written while the game runs, it stays queued for the heavy model's rewrite."""
        heavy = self.heavy if self.heavy and not running else None
        names = {i.name for i in self.registry_loader().ships.values()} | _names_in(job["record"])
        out, reason = None, None
        measured_only = self.coaching == "short" or (self.coaching == "short-then-long" and running)
        for client in [c for c in (heavy, self.live) if c is not None and not measured_only]:
            try:
                out = aar.write_aar(job["record"], client, names,
                                    keep_alive=REPORT_KEEP_ALIVE if client is heavy else None,
                                    context=None if running else aar.REPORT_CONTEXT)
                break
            except XOUnavailable as exc:  # the heavy model missing or failing: the small one will do
                reason = str(exc)
        if out is None:
            out = {**aar.deterministic(job["record"]), **({"note": f"Facts only: {reason}"} if reason else {})}
        done = not self._upgrades() or not running  # nothing better is coming
        result = {"state": "ready", **out, "upgrade": not done,
                  "replay": job["replay"], "ship": job["ship"], "started": job["started"], "map": job["map"],
                  "facts": job["record"]["facts"], "meta": job["record"]["meta"]}
        aar.save(job["replay"], result, self.aar_dir)
        if out.get("model"):
            debrief.remember_aar(job["ship"], job["replay"], job["started"], result, self.lessons_dir)
        self.publish_aar(job["key"], {**_for_page(result), "score": scores.for_replay(job["replay"], directory=self.aar_dir)})
        with self.lock:
            job["tier"] = "full" if done else "quick"
            if done:
                self.jobs = [j for j in self.jobs if j is not job]
        self.publish_status()

    # ------------------------------------------------------------ the session report

    def write_session_report(self, replays: list[Path] | None = None) -> Path | None:
        """The night's report across its battles; written, published and returned (None: no battles)."""
        paths = replays if replays is not None else (session_replays(self.replays_dir) if self.replays_dir else [])
        records = []
        for p in paths:
            rec = aar.load(p.name, self.aar_dir)
            if rec is None:
                rec = self._facts_only(p)
            if rec:
                records.append(rec)
        if not records:
            return None
        reg = self.registry_loader()
        if self.types_loader:
            types = self.types_loader()
        else:
            from .knowledge import load_knowledge
            from . import roles

            types = roles.labels_by_name(reg, load_knowledge(), roles.table(self.game_dir))
        path = write_session(records, self.reports_dir, goals_dir=self.aar_dir or aar.AAR_DIR,
                             classes={i.name: i.class_short for i in reg.ships.values()}, types=types)
        self.publish_report(latest_report(self.reports_dir))
        return path

    def _facts_only(self, path: Path) -> dict | None:
        """A battle the feed didn't see: its facts, without a model."""
        from .maps import load_maps

        try:
            an = debrief.analyse_file(path, self.registry_loader(), self.game_dir, load_maps())
            record = aar.build_facts(an, None, self.registry_loader(), self.game_dir)
        except Exception as exc:
            print(f"Could not read {path.name} for the session report: {exc!r}", flush=True)
            return None
        return {**aar.deterministic(record), "facts": record["facts"], "meta": record["meta"],
                "replay": path.name, "ship": an.card.get("ship"), "started": an.card.get("started"),
                "map": an.card.get("map")}


def _names_in(record: dict) -> set[str]:
    """Operation bots carry labels, not registry names: take them from the facts' damage table."""
    out = set()
    for line in (record.get("facts") or {}).get("damage_taken", {}).get("by_ship") or []:
        out.add(re.sub(r" \(ally\)$", "", line.split(": ")[0]))
    return out


def _for_page(result: dict) -> dict:
    return {k: v for k, v in result.items() if k not in ("facts", "meta")}


# ---------------------------------------------------------------- sessions


def session_replays(replays_dir: Path, gap_s: float = SESSION_GAP_S, day: date | None = None) -> list[Path]:
    """The newest run of finished replays no more than ``gap_s`` apart: tonight's battles, oldest first.
    With ``day``, the last run that started on that day instead."""
    paths = sorted((p for p in replays_dir.glob("*.wowsreplay") if p.name != "temp.wowsreplay"),
                   key=lambda p: p.stat().st_mtime)
    runs: list[list[Path]] = []
    for p in paths:
        if runs and p.stat().st_mtime - runs[-1][-1].stat().st_mtime <= gap_s:
            runs[-1].append(p)
        else:
            runs.append([p])
    if day is not None:
        runs = [r for r in runs if datetime.fromtimestamp(r[0].stat().st_mtime).date() == day]
    return runs[-1] if runs else []


def _when(started: str | None) -> datetime | None:
    try:
        return datetime.strptime(started or "", "%d.%m.%Y %H:%M:%S")
    except ValueError:
        return None


_BIG_HIT = re.compile(r"^(?P<clock>\d+:\d\d) (?P<ship>.+?): (?P<kind>.+?) (?P<dmg>\d+(?:\.\d)?k|\d+)(?: \(\d+ hits\))?"
                      r"(?:, we were (?P<aspect>[\w-]+) to it \(\d+°\) at (?P<km>[\d.]+) km)?")
_NEAR = re.compile(r"broadside to the nearest enemy (\d+)% of the time")
_CLOCK = re.compile(r"(\d+):(\d\d)")


def _amount(text: str) -> float:
    return float(text[:-1]) * 1000 if text.endswith("k") else float(text)


def _weapon(kind: str) -> str:
    """'380 mm AP' or 'BB AP' -> 'AP'; 'BB torpedoes' -> 'torpedoes'; 'fire' -> 'fire'."""
    return kind.split()[-1] if kind else "?"


def _big_hits(record: dict) -> list[dict]:
    """A battle's big hits (the AAR facts' text), with weapon, damage and range read back out."""
    out = []
    for text in (record.get("facts") or {}).get("big_hits") or []:
        m = _BIG_HIT.match(text)
        if m:
            out.append({"text": text, "weapon": _weapon(m["kind"]), "damage": _amount(m["dmg"]),
                        "km": float(m["km"]) if m["km"] else None, "aspect": m["aspect"]})
    return out


def _label(record: dict) -> str:
    """'21:55 Trident': which battle of the night."""
    when = _when(record.get("started"))
    where = (record.get("map") or "").strip()
    return " ".join(x for x in (when.strftime("%H:%M") if when else None, where) if x) or "?"


def _seconds(clock: str | None) -> int | None:
    m = _CLOCK.search(clock or "")
    return int(m[1]) * 60 + int(m[2]) if m else None


def _avg(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _change(before: float, after: float) -> str:
    if after > before * 1.15:
        return "up"
    if after < before * 0.85:
        return "down"
    return "about the same"


def _deaths(rs: list[dict]) -> tuple[list[str], list[str]]:
    """Each sinking in a line, and what the sinkings have in common."""
    deaths = []
    for r in rs:
        m = r.get("meta") or {}
        if not m.get("sunk"):
            continue
        outcome = ((r.get("facts") or {}).get("battle") or {}).get("outcome") or "sunk"
        taken = m.get("taken") or 0
        top = max((m.get("by_type") or {}).items(), key=lambda kv: kv[1], default=None)
        big = max(_big_hits(r), key=lambda h: h["damage"], default=None)
        line = f"{_label(r)}: {outcome}" + (f" by {m['sunk_by']}" if m.get("sunk_by") else "") + f", took {aar._k(taken)}"
        if top and taken:
            line += f"; the biggest share {top[0]} ({round(top[1] / taken * 100)}%)"
        if big:
            line += f"; biggest hit {big['text']}"
        deaths.append({"line": line, "top": top[0] if top else None, "t": _seconds(outcome), "big": big,
                       "taken": taken})
    common = []
    if len(deaths) >= 2:
        n = len(deaths)
        weapons = Counter(_weapon(d["top"]) for d in deaths if d["top"])
        if weapons:
            w, k = weapons.most_common(1)[0]
            if k >= 2:
                common.append(f"{w} did the most damage in {k} of {n} deaths")
        times = [d["t"] for d in deaths]
        if all(t is not None for t in times):
            common.append(f"{'both' if n == 2 else f'all {n}'} came by {aar._clock(max(times))} into the battle")
        kms = [d["big"]["km"] for d in deaths if d["big"]]
        if len(kms) == n and all(k is not None for k in kms):
            common.append(f"the biggest hit in each landed at {max(kms):.1f} km or closer")
    return [d["line"] for d in deaths], common


def _halves(metas: list[dict]) -> tuple[int, float, float, float, float] | None:
    """The first battles against the last, per battle: (how many each, dealt then, dealt now, taken then, taken
    now). Battles with no damage either way left out; None under 4 battles."""
    played = [m for m in metas if (m.get("taken") or 0) or (m.get("dealt") or 0)]
    if len(played) < 4:
        return None
    h = len(played) // 2
    d0, d1 = (_avg([m.get("dealt") or 0 for m in part]) for part in (played[:h], played[-h:]))
    t0, t1 = (_avg([m.get("taken") or 0 for m in part]) for part in (played[:h], played[-h:]))
    return h, d0, d1, t0, t1


def trend(rs: list[dict], s: dict) -> str:
    """One measured sentence for a ship's night: how it went, how the sinkings went, and what cost most."""
    metas = [r.get("meta") or {} for r in rs]
    n = len(rs)
    k = aar._k
    parts = []
    if halves := _halves(metas):
        h, d0, d1, t0, t1 = halves
        taken, dealt = _change(t0, t1), _change(d0, d1)
        head = ("Better as the night went on" if taken == "down" and dealt != "down" or taken != "up" and dealt == "up"
                else "Worse as the night went on" if taken == "up" and dealt != "up" or taken != "down" and dealt == "down"
                else "Steady through the night" if taken == dealt == "about the same" else "Mixed through the night")
        parts.append(f"{head}: per battle, damage taken went from {k(t0)} to {k(t1)} and dealt from {k(d0)} to "
                     f"{k(d1)} (first {h} battles against the last {h})")
    elif n == 1:
        m = metas[0]
        outcome = ((rs[0].get("facts") or {}).get("battle") or {}).get("outcome") or ("sunk" if m.get("sunk") else "")
        head = (outcome[0].upper() + outcome[1:] + (f" by {m['sunk_by']}" if m.get("sunk_by") else "")
                if m.get("sunk") else "Survived")
        parts.append(f"{head}, taking {k(m.get('taken') or 0)} and dealing {k(m.get('dealt') or 0)}")
    else:
        parts.append(f"Over {n} battles, took {s['avg_taken']} and dealt {s['avg_dealt']} per battle")

    sunk = [i for i, m in enumerate(metas) if m.get("sunk")]
    if n > 1:
        if not sunk:
            parts.append(f"never sunk in {n}")
        else:
            line = f"sunk in {len(sunk)} of {n}"
            times = [_seconds(((rs[i].get("facts") or {}).get("battle") or {}).get("outcome")) for i in sunk]
            if len(sunk) > 1 and all(t is not None for t in times):
                line += f", {'both' if len(sunk) == 2 else 'all'} by {aar._clock(max(times))} into the battle"
            after = n - 1 - sunk[-1]
            if after >= 2:
                line += f", and none in the last {after}"
            parts.append(line)

    taken = sum(m.get("taken") or 0 for m in metas)
    if s.get("damage_shares"):
        top, _, share = s["damage_shares"][0].rpartition(" ")
        top = top.removeprefix("? ")  # the shooters' class unknown
        parts.append(f"{'most of the damage' if int(share.rstrip('%')) >= 50 else 'the biggest share'} came from "
                     f"{top} ({share})")
    worst = max((h for i, r in enumerate(rs) for h in drills.big_hits(r, {}, _label(r) if n > 1 else "")),
                key=lambda h: h.damage, default=None)
    if worst and taken and worst.damage / taken >= 0.25:
        parts.append(f"one hit was {round(worst.damage / taken * 100)}% of it: {worst.text()}")
    return "; ".join(parts) + "."


def _ship_facts(rs: list[dict]) -> dict:
    metas = [r.get("meta") or {} for r in rs]
    n = len(rs)
    taken = sum(m.get("taken") or 0 for m in metas)
    cats: Counter[str] = Counter()
    for m in metas:
        cats.update(m.get("by_type") or {})
    sunk = Counter(m.get("sunk_how") or "unknown" for m in metas if m.get("sunk"))
    killers = Counter(m.get("sunk_by") for m in metas if m.get("sunk") and m.get("sunk_by"))
    verdicts = Counter(m.get("verdict") for m in metas if m.get("verdict"))
    tested = verdicts["held"] + verdicts["partly"] + verdicts["missed"]
    broadside = [m["broadside_gun_share"] for m in metas if m.get("broadside_gun_share") is not None]
    s: dict = {
        "battles": n,
        "sunk": f"{sum(sunk.values())} of {n}",
        "avg_taken": aar._k(taken / n) if n else "0",
        "avg_dealt": aar._k(sum(m.get("dealt") or 0 for m in metas) / n) if n else "0",
        "damage_shares": [f"{c} {round(d / taken * 100)}%" for c, d in cats.most_common(4)] if taken else [],
    }
    if sunk:
        s["sunk_by_type"] = [f"{c} ({k})" for c, k in sunk.most_common(3)]
    if killers:
        s["sunk_by_ship"] = [f"{c} ({k})" for c, k in killers.most_common(3)]
    if tested:
        s["xo_call_held"] = f"{verdicts['held']} of {tested}" + (f", partly {verdicts['partly']}" if verdicts["partly"] else "")
    s["xo_briefed"] = f"{sum(verdicts.values())} of {n}"
    if broadside:
        s["gun_damage_taken_broadside"] = f"{round(sum(broadside) / len(broadside) * 100)}%"

    # The night in order: better or worse as it went on? (Battles with no damage either way left out.)
    s["battles_in_order"] = [f"{_label(r)}: dealt {aar._k(m.get('dealt') or 0)}, took {aar._k(m.get('taken') or 0)}"
                             + (f" in {length}" if (length := ((r.get('facts') or {}).get('battle') or {}).get('length'))
                                else "")
                             + (", sunk" if m.get("sunk") else "") for r, m in zip(rs, metas)]
    played = [m for m in metas if (m.get("taken") or 0) or (m.get("dealt") or 0)]
    if n - len(played):
        s["battles_without_damage"] = n - len(played)
    if halves := _halves(metas):
        h, d0, d1, t0, t1 = halves
        s["over_the_night"] = (f"first {h} battles: dealt {aar._k(d0)}, took {aar._k(t0)} per battle; last {h}: "
                               f"dealt {aar._k(d1)}, took {aar._k(t1)} (damage dealt {_change(d0, d1)}, "
                               f"damage taken {_change(t0, t1)})")

    deaths, common = _deaths(rs)
    if deaths:
        s["deaths"] = deaths
    if common:
        s["deaths_have_in_common"] = common

    # The hits that cost most, by weapon: how close, and how we were angled.
    by_weapon: dict[str, list[dict]] = defaultdict(list)
    tagged = []
    for r in rs:
        for hit in _big_hits(r):
            by_weapon[hit["weapon"]].append(hit)
            tagged.append((hit["damage"], f"{_label(r)}, {hit['text']}"))
    lines = []
    for w, hs in sorted(by_weapon.items(), key=lambda kv: -sum(h["damage"] for h in kv[1]))[:4]:
        kms = sorted(h["km"] for h in hs if h["km"] is not None)
        line = f"{w}: {len(hs)} big hit{'s' if len(hs) != 1 else ''}, {aar._k(sum(h['damage'] for h in hs))} in all"
        if len(kms) > 1:
            line += f", from {kms[0]:.1f} to {kms[-1]:.1f} km"
        elif kms:
            line += f", at {kms[0]:.1f} km"
        broad = sum(1 for h in hs if h["aspect"] == "broadside")
        if broad:
            line += f", {broad} while broadside to the shooter"
        lines.append(line)
    if lines:
        s["big_hits_by_weapon"] = lines
        s["biggest_hits"] = [t for _d, t in sorted(tagged, key=lambda x: -x[0])[:3]]

    # Exposure: in the battles that went best, were we more or less broadside than in the rest?
    rated = sorted(((m.get("dealt") or 0, m["broadside_gun_share"]) for m in metas
                    if m.get("broadside_gun_share") is not None and m.get("dealt")), key=lambda x: -x[0])
    if len(rated) >= 4:
        k = max(2, len(rated) // 3)
        best, rest = rated[:k], rated[k:]
        s["broadside_best_vs_rest"] = (
            f"in the {k} battles with the most damage dealt, {round(_avg([b for _d, b in best]) * 100)}% of the gun "
            f"damage taken landed while broadside to the shooter; in the other {len(rest)}, "
            f"{round(_avg([b for _d, b in rest]) * 100)}%")
    near = [int(m[1]) for r in rs for e in (r.get("facts") or {}).get("exposure") or [] if (m := _NEAR.search(e))]
    if near:
        s["broadside_to_nearest_enemy"] = f"{round(_avg(near))}% of the time an enemy was within 15 km (average)"

    aars = [{"battle": _label(r), "cost": r.get("cost") or [], "lesson": r.get("lesson") or ""}
            for r in rs if r.get("model")]
    if aars:
        s["after_action_reports"] = aars[-3:]
    return s


def session_facts(records: list[dict], goals_dir: Path | None = None) -> dict:
    """Per-ship patterns across the night, deterministic: what the report is written from.

    With ``goals_dir`` (the after-action records), each ship also gets its growth goals: how the
    night's battles did against the goals they were set, and the goals for next session."""
    by_ship: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        by_ship[r.get("ship") or "?"].append(r)
    first, last = _when(records[0].get("started")), _when(records[-1].get("started"))
    ships = {ship: _ship_facts(rs) for ship, rs in by_ship.items()}
    for ship, rs in by_ship.items():
        tonight = _goals_tonight(rs)
        if tonight:
            ships[ship]["goals_tonight"] = tonight
    out = {"battles": len(records), "from": first.strftime("%H:%M") if first else None,
           "to": last.strftime("%H:%M") if last else None, "ships": ships}
    if goals_dir is not None:  # across all ships: the habits carry from ship to ship
        nxt = growth.goals(growth.ALL_SHIPS, directory=goals_dir, count=3)
        if nxt:
            out["goals_next"] = [{"goal": g["text"], "recent": g["recent_text"], "drill": g["drill"]} for g in nxt]
    return out


def _goals_tonight(rs: list[dict]) -> list[str]:
    """Each goal the night's battles were set, with how often it was met and the values, in order."""
    seen: dict[str, list[dict]] = {}
    for r in rs:
        for c in r.get("goal_check") or []:
            if c.get("met") is not None:
                seen.setdefault(c["key"], []).append(c)
    out = []
    for key, cs in seen.items():
        m = growth.METRICS.get(key)
        if not m:
            continue
        sign = "≤" if m["better"] == "lower" else "≥"
        out.append(f"{m['label']} (goal {sign} {growth.fmt(key, cs[-1]['target'])}): met in "
                   f"{sum(1 for c in cs if c['met'])} of {len(cs)}, "
                   + " → ".join(growth.fmt(key, c["value"]) for c in cs))
    return out


def _plain_drill(ship: str, s: dict) -> str | None:
    """A drill from the facts alone, for when the model's are unusable: the ship's biggest danger."""
    if not s.get("damage_shares"):
        return None
    why = (s.get("deaths_have_in_common") or s.get("big_hits_by_weapon") or [None])[0]
    return f"{ship}: {s['damage_shares'][0]} of the damage you took" + (f"; {why}" if why else "") + "."


CLASS_GROUP = {"DD": "Destroyers", "CA": "Cruisers", "BB": "Battleships", "CV": "Carriers", "SS": "Submarines"}


def _our_class(record: dict, classes: dict[str, str]) -> str | None:
    """Our ship's class: from the registry, else the record's own 'Takahashi (CA)'."""
    m = re.search(r"\((\w\w)\)$", str((record.get("facts") or {}).get("our_ship") or ""))
    return classes.get(record.get("ship") or "") or (m[1] if m else None)


def write_session(records: list[dict], directory: Path = REPORTS_DIR, goals_dir: Path | None = None,
                  classes: dict[str, str] | None = None, types: dict[str, str] | None = None) -> Path:
    """Write the night's report as markdown (and JSON for the page); returns the markdown's path.

    ``classes`` (ship name to class, from the registry) lets the drills name the shooters' class in
    records written before the after-action records kept it themselves. With ``types`` (ship name to
    type, roles.labels_by_name) the drills are by our class against the enemy type and weapon
    ("Cruisers, gunboat destroyer HE"), with tonight's ships as examples."""
    records = sorted(records, key=lambda r: _when(r.get("started")) or datetime.min)
    facts = session_facts(records, goals_dir)
    by_ship: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        by_ship[r.get("ship") or "?"].append(r)
    trends = {ship: trend(rs, facts["ships"][ship]) for ship, rs in by_ship.items()}
    every = growth.goals(growth.ALL_SHIPS, directory=goals_dir, count=3) if goals_dir is not None else []
    if types:  # by our class, against the enemy type
        groups: dict[str, list[dict]] = defaultdict(list)
        for r in records:
            groups[CLASS_GROUP.get(_our_class(r, classes or {}), r.get("ship") or "?")].append(r)
        found = drills.build(groups, classes or {}, {g: [f"{_label(r)} ({r.get('ship')})" for r in rs]
                                                       for g, rs in groups.items()},
                             {g: every for g in groups}, types=types, generic=True, per_ship=3)
    else:
        goals = {ship: growth.goals(ship, directory=goals_dir) for ship in by_ship} if goals_dir is not None else {}
        found = drills.build(by_ship, classes or {}, {s: [_label(r) for r in rs] for s, rs in by_ship.items()}, goals)
    practise = [drills.line(d) for d in found]
    if len(practise) < 2:  # the night's own AAR lessons, newest first
        for r in reversed(records):
            lesson = r.get("lesson")
            if lesson and len(practise) < 3 and all(lesson not in p for p in practise):
                practise.append(f"{r.get('ship')}: {lesson}")
    if len(practise) < 2:  # then the facts: each ship's biggest danger, most-played ship first
        for ship, s in sorted(facts["ships"].items(), key=lambda kv: -kv[1]["battles"]):
            line = _plain_drill(ship, s)
            if line and len(practise) < 2 and all(not p.startswith(f"{ship}:") and not p.startswith(f"{ship},")
                                                  for p in practise):
                practise.append(line)
    first = _when(records[0].get("started")) or datetime.now()
    day = first.strftime("%Y-%m-%d")
    title = f"Session report: {first:%a %d %b %Y}, {facts['from'] or '?'}–{facts['to'] or '?'}"
    md = [f"# {title}", "",
          f"{facts['battles']} battle{'s' if facts['battles'] != 1 else ''}: "
          + ", ".join(f"{s} ({v['battles']})" for s, v in facts["ships"].items())
          + ". Measured from your replays, on this PC.", ""]
    if practise:
        md += ["## Practise next time", ""] + [f"{i}. {p}" for i, p in enumerate(practise, 1)] + [""]
    if facts.get("goals_next"):
        md += ["## Goals for next session", "",
               "Across all your ships, measured from your after-action reports. The XO briefs and checks each "
               "battle against the ship's own goals once it has a few battles, and these until then.", ""]
        for g in facts["goals_next"]:
            md.append(f"- {g['goal']}. Last battles: {g['recent']}. Drill: {g['drill']}.")
        md.append("")
    md += ["## Per ship", ""]
    for ship, s in facts["ships"].items():
        md.append(f"### {ship}: {s['battles']} battle{'s' if s['battles'] != 1 else ''}")
        md.append("")
        if ship in trends:
            md += [f"*{trends[ship]}*", ""]
        md.append(f"- Damage taken per battle {s['avg_taken']}, dealt {s['avg_dealt']}. Sunk {s['sunk']}"
                  + (f": {', '.join(s['sunk_by_type'])}" if s.get("sunk_by_type") else "") + ".")
        if s.get("sunk_by_ship"):
            md.append(f"- Sunk by: {', '.join(s['sunk_by_ship'])}.")
        if s.get("deaths_have_in_common"):
            md.append(f"- The deaths: {'; '.join(s['deaths_have_in_common'])}.")
        if s["damage_shares"]:
            md.append(f"- Damage taken: {', '.join(s['damage_shares'])}.")
        if s.get("big_hits_by_weapon"):
            md.append(f"- Big hits taken: {'; '.join(s['big_hits_by_weapon'])}.")
        if s.get("over_the_night"):
            md.append(f"- Over the night: {s['over_the_night']}.")
        if s.get("gun_damage_taken_broadside"):
            md.append(f"- Gun damage taken while broadside to the shooter: {s['gun_damage_taken_broadside']} (average)"
                      + (f"; {s['broadside_best_vs_rest']}" if s.get("broadside_best_vs_rest") else "") + ".")
        if s.get("xo_call_held"):
            md.append(f"- The XO's pre-battle call held in {s['xo_call_held']} battles where it was tested.")
        for line in s.get("goals_tonight") or []:
            md.append(f"- Goal: {line[0].upper() + line[1:]}.")
        md.append("")
    md += ["## Battles", "", "| Started | Ship | Map | Taken | Dealt | Result | XO call | Lesson |",
           "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in records:
        m = r.get("meta") or {}
        when = _when(r.get("started"))
        result = (f"sunk by {m.get('sunk_by') or '?'}" if m.get("sunk") else "survived")
        lesson = (r.get("lesson") or "").replace("|", "/")
        md.append(f"| {when:%H:%M} | {r.get('ship')} | {(r.get('map') or '').strip()} | {aar._k(m.get('taken') or 0)} | "
                  f"{aar._k(m.get('dealt') or 0)} | {result} | {m.get('verdict') or ''} | {lesson} |"
                  if when else f"| ? | {r.get('ship')} | | | | | | {lesson} |")
    md.append("")
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{day}_{first:%H%M}-session"
    path = directory / f"{stem}.md"
    path.write_text("\n".join(md), encoding="utf-8")
    page = {"title": title, "file": str(path.name), "written": datetime.now().strftime("%d.%m.%Y %H:%M"),
            "battles": facts["battles"], "practise": practise, "drills": found, "ships": facts["ships"],
            "goals_next": facts.get("goals_next") or [],
            "trends": [f"{s}: {t}" for s, t in trends.items()]}
    (directory / f"{stem}.json").write_text(json.dumps(page, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def latest_report(directory: Path = REPORTS_DIR) -> dict | None:
    """The newest session report, as the page shows it."""
    try:
        newest = max(directory.glob("*-session.json"), key=lambda p: p.stat().st_mtime)
        return json.loads(newest.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
