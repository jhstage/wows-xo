"""Battle orders: the game plan as one card you can read in three seconds.

Not a briefing to read before the fight: a job, a way to win, two ships to hunt, two to react
to, and one short order per phase of the battle, the current phase lit as the clock runs (and
spoken when it changes). Everything comes from what the threat board already knows: the matchup
facts, the ships' roles, the team lists and the battle clock. No live enemy data, and no model:
the card is there the moment the battle loads.

  job      what your ship is for in this lineup        "Destroyer hunter"
  win      the condition that decides the battle       "Their 4 DDs die by 12:00"
  hunt     ships you beat, with the reason             "Kitakaze: radar beats its 6.1 km"
  meet     ships to react to, wherever they show up    "Yamato: bow in, past 15 km"
  phases   one order each for opening, mid, endgame    "DDs down? Push a cap"
"""

from __future__ import annotations

from collections import Counter

OPENING_S = 240  # the first four minutes of the battle (after the countdown)
ENDGAME_S = 300  # the last five minutes
PREBATTLE_S = 30  # load to "battle starts" (voice.py uses the same)

# Our role -> (job, icon, opening, mid, endgame). Orders are four words or so: a glance, not a read.
JOBS: dict[str, tuple[str, str, str, str, str]] = {
    "DD_Art": ("Cap fighter", "swords", "Contest the nearest cap", "Hunt their destroyers", "Cap and spot, stay alive"),
    "DD_Hybrid": ("Spotter", "eye", "Spot the cap for your team", "Torpedo whoever is lit", "Take empty caps"),
    "DD_Auxiliary": ("Torpedo ambusher", "ripple", "Spot, don't duel", "Torpedo the battleship line",
                     "Torpedo the pushers"),
    "CA_Controller": ("Destroyer hunter", "radar", "Follow your DDs to the caps", "Radar their DDs out of caps",
                      "Hold caps, keep cover"),
    "CA_Spammer": ("Fire starter", "flame", "Find cover near a cap", "Burn battleships from cover",
                   "Finish the damaged"),
    "CA_Hybrid": ("Line holder", "shield", "Angle in behind your battleships", "Punish broadsides",
                  "Hold the flank"),
    "CA_Auxiliary": ("Support", "lifebuoy", "Stay with your team", "Screen against destroyers", "Finish the damaged"),
    "BB_Close": ("Brawler", "anchor", "Push with your cruisers", "Close in, secondaries on", "Push the last caps"),
    "BB_Mid": ("Line holder", "anchor", "Angle toward a cap", "Tank and trade, stay angled", "Push what's weak"),
    "BB_Far": ("Sniper", "crosshair", "Find a long sight line", "Punish broadsides at range", "Close in on stragglers"),
    "CV_Universalist": ("Strike leader", "plane", "Spot their destroyers", "Strike isolated ships",
                        "Strike what holds caps"),
    "CV_Anti-Large": ("Strike leader", "plane", "Spot their destroyers", "Strike their battleships",
                      "Strike what holds caps"),
    "SS_Close": ("Hunter-killer", "sonar", "Dive toward a flank", "Torpedo the isolated", "Harass the cap holders"),
    "SS_Far": ("Hunter-killer", "sonar", "Dive toward a flank", "Torpedo from range", "Harass the cap holders"),
}
CLASS_JOB = {"DD": "DD_Hybrid", "CA": "CA_Hybrid", "BB": "BB_Mid", "CV": "CV_Universalist", "SS": "SS_Close"}

# A matchup fact in our favour -> the hunt reason, a few words.
EDGE = {"spotting": "you spot it first", "range": "you outrange it", "our_ap": "AP beats its bow",
        "our_torps": "torp it unseen", "he": "its HE can't hurt you", "ap_bow": "bow-on bounces it",
        "tier": "lower tier"}
# A matchup fact against us -> what to do when you meet it.
REACT = {"radar": "stay out of {radar}", "hydro": "no smoke near it", "spotting": "move only behind cover",
         "range": "close behind islands", "ap_bow": "angle away and kite", "ap_citadel": "never show broadside",
         "he": "break line of sight", "torps": "keep turning", "tier": "trade only from cover"}
ROLE_REACT = {"DD_Art": "outrange it, never chase", "DD_Hybrid": "watch for torpedoes",
              "DD_Auxiliary": "change course often", "CA_Spammer": "break line of sight",
              "CA_Hybrid": "stay angled", "CA_Controller": "kill it in the open", "CA_Auxiliary": "stay out of torp range",
              "BB_Close": "keep it at range", "BB_Mid": "stay angled", "BB_Far": "close behind cover",
              "CV_Universalist": "stay in your AA", "CV_Anti-Large": "stay in your AA",
              "SS_Close": "turn when pinged", "SS_Far": "turn when pinged"}


def _clock(seconds_left: float) -> str:
    s = max(0, int(seconds_left))
    return f"{s // 60}:{s % 60:02d}"


def _role_key(row, table) -> str | None:
    from .advice import row_role

    r = row_role(row, table)
    return r["key"] if r else None


def _radar_km(row) -> float | None:
    c = row.kb.consumable("radar") if row.kb else None
    return c.get("range_km") if c else None


def _hunt(enemies, us_radar: float | None, our_cls: str | None) -> list[dict]:
    """Up to two ships you beat: most edge, least threat."""
    picks = []
    for row in enemies:
        m = row.matchup
        if not m or m.threat is None:
            continue
        radar_hunt = bool(us_radar and row.cls == "DD" and m.conceal_km and us_radar > m.conceal_km)
        if m.threat >= 3 and not radar_hunt:
            continue
        edges = sorted((f for f in m.facts if f.kind == "advantage" and f.cat in EDGE), key=lambda f: f.weight)
        reason, score = (EDGE[edges[0].cat] if edges else None), -sum(f.weight for f in edges)
        # Our radar against a destroyer that hides behind its concealment: the cleanest hunt there is.
        if radar_hunt:
            reason, score = f"radar beats its {m.conceal_km:g} km", score + 1.0
        elif row.cls == "DD" and our_cls == "DD" and reason is None:
            continue
        if reason:  # a radar hunt goes for the most dangerous destroyer; any other, the safest target
            picks.append((score + (0.4 if radar_hunt else -0.4) * m.threat, row.name, reason))
    picks.sort(key=lambda p: -p[0])
    out, named = [], set()
    for _score, name, why in picks:  # two ships of one name are one order
        if name not in named:
            named.add(name)
            out.append({"ship": name, "why": why})
    return out[:2]


def _meet(enemies, hunted: set[str], table) -> list[dict]:
    """Up to two ships to react to, wherever they show up: the biggest threats, each with one move."""
    out = []
    for row in sorted((r for r in enemies if r.threat and r.threat >= 2 and r.name not in hunted),
                      key=lambda r: -(r.threat or 0)):
        if any(o["ship"] == row.name for o in out):
            continue
        m = row.matchup
        danger = max((f for f in m.facts if f.kind == "danger" and f.cat in REACT), key=lambda f: f.weight,
                     default=None) if m else None
        if danger is not None:
            radar = _radar_km(row)
            what = REACT[danger.cat].format(radar=f"{radar:g} km" if radar else "its radar")
        else:
            what = ROLE_REACT.get(_role_key(row, table) or "", "keep your distance")
        out.append({"ship": row.name, "do": what, "threat": row.threat})
        if len(out) == 2:
            break
    return out


def _win(report, enemies, allies, by: str) -> str:
    """The one condition that decides this battle, from the two lineups and the mode."""
    op = report.operation
    if op:
        goal = (op.get("goal") or "").split(".")[0].split(",")[0].strip()
        return goal or "Complete the objective"
    theirs = sum(1 for r in enemies if r.cls == "DD")
    ours = sum(1 for r in allies if r.cls == "DD") + (1 if report.our_cls == "DD" else 0)
    radar = sum(1 for r in allies if _radar_km(r)) + (1 if _radar_km(report.us) else 0)
    if any(r.cls == "CV" for r in enemies):
        return "Stay in AA groups, never alone"
    if theirs > ours and theirs >= 2:
        return f"Their {theirs} DDs die by {by}"
    if ours > theirs:
        return f"Win the caps early: {ours} DDs vs {theirs}"
    if theirs and radar >= 2:
        return f"Radar decides the caps: {radar} on your side"
    return "Trade better, then push the caps"


def build(report) -> dict | None:
    """The orders card for a report (advice.MatchReport), or None with nothing to go on."""
    us, enemies, allies = report.us, report.enemies, report.allies
    if not report.our_cls or not enemies:
        return None
    table = report.roles
    key = _role_key(us, table) or CLASS_JOB.get(report.our_cls)
    job, icon, opening, mid, endgame = JOBS.get(key or "", JOBS["BB_Mid"])
    us_radar = _radar_km(us)
    if us_radar and key != "CA_Controller" and sum(1 for r in enemies if r.cls == "DD") >= 2:
        job, icon, mid = "Destroyer hunter", "radar", "Radar their DDs out of caps"
    elif key == "CA_Controller" and not us_radar:  # hydro, not radar: the hunt is close in, near islands
        icon, mid = "sonar", "Hunt DDs near islands"
    duration = report.roster.duration_s or 1200
    hunt = _hunt(enemies, us_radar, report.our_cls)
    meet = _meet(enemies, {h["ship"] for h in hunt}, table)
    # Times in the game's own countdown, so they match the timer on screen.
    mid_from, end_from = duration - OPENING_S, ENDGAME_S
    return {
        "job": job, "icon": icon,
        "win": _win(report, enemies, allies, _clock(end_from + (mid_from - end_from) // 2)),
        "hunt": hunt, "meet": meet,
        "phases": [
            {"name": "Opening", "order": opening, "from_s": PREBATTLE_S, "left": _clock(duration)},
            {"name": "Mid", "order": mid, "from_s": PREBATTLE_S + OPENING_S, "left": _clock(mid_from)},
            {"name": "Endgame", "order": endgame, "from_s": PREBATTLE_S + duration - ENDGAME_S, "left": _clock(end_from)},
        ],
        "lineup": dict(Counter(r.cls for r in enemies)),
    }
