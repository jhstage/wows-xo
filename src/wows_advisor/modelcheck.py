"""``wows-advisor model-check``: run a player's own models over sample battles and say whether they'll do.

The samples are the 8 Dec 2026 regression battles (tests/fixtures/dec08): real rosters with the players'
names taken out, their debriefs and after-action facts. The briefing model must answer fast enough to land
before the battle starts, with lines of its own that pass the advisor's checks; the report model must
answer at all, and say what cost the battle without the measured lines filling in for it.
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from . import aar, operations, roles
from .coach import _names_in
from .advice import build_report, report_to_dict
from .arena import parse_roster
from .knowledge import load_knowledge
from .llm import XOUnavailable, brief
from .registry import ShipRegistry

SAMPLES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "dec08"
BRIEF_MAX_S = 30.0  # the loading screen and countdown: a slower briefing arrives once the shooting starts
REPORT_MAX_S = 300.0  # between battles: a slower report is still waiting when the next one ends
REPORT_TIMEOUT_S = 600.0


@dataclass
class Result:
    job: str  # "briefing" or "report"
    model: str
    runs: list[dict] = field(default_factory=list)
    verdict: str = ""
    good: bool = False


def samples(folder: Path = SAMPLES) -> list[dict]:
    """The sample battles, oldest first; roles.json (the game's ship types) is loaded alongside."""
    files = sorted(folder.glob("2*.json"))
    if not files:
        raise FileNotFoundError(f"no sample battles in {folder}")
    if (folder / "operations").is_dir():  # the samples' own operation timelines, frozen with them
        operations.OPS_DIR = folder / "operations"
    table = folder / "roles.json"
    if table.exists() and roles._table is None:
        roles._table = json.loads(table.read_text(encoding="utf-8"))
    return [{"name": p.stem, **json.loads(p.read_text(encoding="utf-8"))} for p in files]


def briefing_battles(battles: list[dict], n: int) -> list[dict]:
    """One battle per map and mode, events left out (they get "no intel", no model)."""
    seen, out = set(), []
    for b in battles:
        a = b["arena"]
        key = (a.get("mapDisplayName"), a.get("gameType"))
        if a.get("gameType") != "EventBattle" and key not in seen:
            seen.add(key)
            out.append(b)
    return out[:n]


def report_battles(battles: list[dict], n: int) -> list[dict]:
    """The battles with the most to report (costs worth naming), costliest first."""
    costly = [b for b in battles if (b["record"].get("facts") or {}).get("costs_to_report")]
    costly.sort(key=lambda b: -len(b["record"]["facts"]["costs_to_report"]))
    return costly[:n]


def card(battle: dict, registry, kb) -> dict:
    return report_to_dict(build_report(parse_roster(battle["arena"]), registry, kb), "replay")


def check_briefing(client, battles: list[dict], registry, kb, say=print) -> Result:
    r = Result("briefing", client.model)
    for b in battles:
        try:
            xo = brief(card(b, registry, kb), client)
            run = {"battle": b["name"], "ok": True, "seconds": xo["seconds"], "kept": xo.get("kept", 0),
                   "lines": len(xo["briefing"]), "first": xo["briefing"][0]}
        except XOUnavailable as exc:
            run = {"battle": b["name"], "ok": False, "error": str(exc)}
        r.runs.append(run)
        say("  " + _line(run))
    ok = [x for x in r.runs if x["ok"]]
    if len(ok) < len(r.runs):
        r.verdict = f"not good enough: {len(r.runs) - len(ok)} of {len(r.runs)} briefings failed ({_first_error(r)})"
        return r
    slow = statistics.median(x["seconds"] for x in ok)
    own = sum(1 for x in ok if x["kept"] >= 2)
    if slow > BRIEF_MAX_S:
        r.verdict = (f"too slow for the briefing: {slow:.0f} s a battle (under {BRIEF_MAX_S:.0f} s lands before "
                     f"the shooting starts). Try a smaller model, or set llm_briefing = false")
    elif own < len(ok) / 2:
        r.verdict = (f"weak: its own lines passed the checks in only {own} of {len(ok)} battles, so the briefing "
                     f"is mostly the measured threat list. Try a bigger model")
    else:
        r.good = True
        r.verdict = f"good enough: {slow:.0f} s a battle, its own lines kept in {own} of {len(ok)} battles"
    return r


def check_report(client, battles: list[dict], registry, context: int | None = None, say=print) -> Result:
    r = Result("report", client.model)
    names = {i.name for i in registry.ships.values()}
    for b in battles:
        record = b["record"]
        wanted = len(record["facts"]["costs_to_report"])
        try:
            out = aar.write_aar(record, client, names | _names_in(record), timeout=REPORT_TIMEOUT_S,
                                context=context)
            run = {"battle": b["name"], "ok": True, "seconds": out["seconds"], "costs": wanted,
                   "filled": out["filled"], "dropped": len(out["dropped"]), "first": (out["cost"] or [""])[0]}
        except XOUnavailable as exc:
            run = {"battle": b["name"], "ok": False, "error": str(exc)}
        r.runs.append(run)
        say("  " + _line(run))
    ok = [x for x in r.runs if x["ok"]]
    if len(ok) < len(r.runs):
        r.verdict = f"not good enough: {len(r.runs) - len(ok)} of {len(r.runs)} reports failed ({_first_error(r)})"
        return r
    slow = max(x["seconds"] for x in ok)
    wanted = sum(x["costs"] for x in ok)
    filled = sum(x["filled"] for x in ok)
    if slow > REPORT_MAX_S:
        r.verdict = f"too slow: {slow:.0f} s for one report (aim for under {REPORT_MAX_S:.0f} s). Try a smaller model"
    elif wanted and filled > wanted / 2:
        r.verdict = (f"weak: the measured lines had to fill {filled} of {wanted} costs it should have named. "
                     f"Try a bigger model, or coaching = \"short\"")
    else:
        r.good = True
        r.verdict = (f"good enough: up to {slow:.0f} s a report, named {wanted - filled} of {wanted} costs itself"
                     + (f", {sum(x['dropped'] for x in ok)} lines dropped by the checks" if any(x['dropped'] for x in ok)
                        else ""))
    return r


def _first_error(r: Result) -> str:
    return next(x["error"] for x in r.runs if not x["ok"])


def _line(run: dict) -> str:
    if not run["ok"]:
        return f"{run['battle'][:15]}  failed: {run['error']}"
    if "kept" in run:
        return f"{run['battle'][:15]}  {run['seconds']:5.1f} s  own lines {run['kept']}/{run['lines']}  {run['first']}"
    return (f"{run['battle'][:15]}  {run['seconds']:5.1f} s  costs named {run['costs'] - run['filled']}/{run['costs']}"
            f"  {run['first']}")


def load() -> tuple[ShipRegistry, dict]:
    return ShipRegistry.load(), load_knowledge()
