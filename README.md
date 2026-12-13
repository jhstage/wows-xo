# wows-xo: a World of Warships match advisor

A fully local tool for World of Warships (PC). When a battle loads, the client writes
`tempArenaInfo.json` into its replays folder. The advisor watches for that file, reads both
rosters, joins each ship to a hand-maintained tactical knowledge base and prints advice framed
around your ship.

**Status:** an XO for your second monitor. Every enemy is scored against your ship; maps,
caps and spawn sides are read at battle start; operations get a contact timeline learned from
your earlier runs; a local model (Ollama) writes a short briefing from those facts. Nothing
leaves the PC.

## Setup

You need Python 3.11 or later, and a free Wargaming application ID from
[developers.wargaming.net](https://developers.wargaming.net) (for the ship list and maps).

```powershell
git clone https://github.com/jhstage/wows-xo
cd wows-xo
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.lock  # exact versions, checked
.\.venv\Scripts\python.exe -m pip install --no-deps -e .
.\.venv\Scripts\wows-advisor.exe setup
```

`setup` does the one-time steps in order and skips any already done, so it's safe to run again:
it copies `config.example.toml` to `config.toml`, asks for your free
[Wargaming application ID](https://developers.wargaming.net/) at a hidden prompt, downloads the
ship registry, reads the maps from the game's files, fetches the ships' pros and cons from the
wiki, and checks the XO's local model. `setup --check` only says what's done and what's left.
It waits while a battle is loaded. By hand, the same steps are `sync-ships`, `sync-maps`,
`kb-draft --wiki-text` and, optionally, `learn-layouts` (caps and spawns from your past replays).

The replays folder is found automatically for the Steam install. Replay saving must stay on,
or the client never writes `tempArenaInfo.json`.

## Battle feed window

Double-click **`Battle Feed.cmd`** (or run `wows-advisor ui`). For a desktop shortcut, run
`scripts\create-desktop-shortcut.ps1` once. It opens a frameless, maximized window
meant for a second monitor; drag it there once and Edge remembers where it goes. Press F11 in
it for true full screen. The page sizes itself to the window so a whole 12v12 battle fits
without scrolling: the threat board on the left, the map and the top two threats in full in the
middle, your XO's briefing, the enemy read and your team on the right, and the battle clock in
the top bar. Nothing needs a click mid-battle (clicking would take focus from the game). When a
battle loads, it shows the enemy team ranked by threat to your ship, each with the two or three facts
that set its score: who spots whom first, gun range, overmatch, HE against your plating,
torpedoes, radar. The two biggest threats also get every fact, their gimmick and gear. Between
battles you can click any ship to put it first there. Until a battle loads it shows your last
finished battle from its replay.

**Battle orders.** Above the XO's briefing, one card holds the plan, built to read in three
seconds: your job in this lineup ("Destroyer hunter"), the condition that wins it ("Their 4 DDs
die by 10:30"), two ships to hunt with the reason ("Kitakaze: radar beats its 6.1 km"), two to
react to wherever they show up ("Yamato: angle away and kite"), and one short order for each
phase of the battle. The clock lights the phase you're in, and with the voice on, the XO says
each phase's order as it begins. It comes from the same matchup facts as the threat board, with
no local model involved, so it's there the moment the battle loads.

The map panel shows the minimap (north up) with a compass grid: green cells have island cover,
amber cells are open sea. Its notes put the matchups on the map: where your ship should fight,
which open water favors the ships that outrange you, which islands hide torpedo launches or
radar, and caps against each side's destroyers. Hover the map name for the wiki's description.

Once the battle starts (the countdown), the feed reads the start of the live replay the client
writes (`temp.wowsreplay`): the cap circles, your ship and your team's spawn. Nothing past the
first second is read, so no enemy position is ever used. The minimap then draws the caps
(green: your home cap, red: theirs), your spawn (solid diamond), your ship (dot) and the enemy
spawn (dashed), mirrored from yours across the map's symmetry. The notes switch to "your SE",
"their NW" and list the caps by distance from you. Each battle's layout is saved to
`knowledge/layouts/`, so caps show at the loading screen next time on that map and mode.

### Your XO

A few seconds after the battle loads, the right column gets a briefing from a local model
(Ollama, LM Studio, llama.cpp or any OpenAI-compatible server; see
[docs/models.md](docs/models.md)): two to four lines on what decides the battle for your ship, the one or two
ships to sink first and why, an opening move, and the danger most likely to sink you. It is
written only from the facts on the page (the model is told to add nothing), any ship it names
that isn't in the battle is dropped, and it is redone once the caps and spawn sides are known.
The default model is `gemma4:e4b` (6 GB), which leaves the GPU room for the game; set
`llm_model` in `config.toml` to try another, or `llm_enabled = false` to switch it off. If
the model server isn't running, the panel says so and everything else works as before; the
advisor never starts it itself. `wows-advisor model-check` suggests models for your graphics
card and tests yours over sample battles. `wows-advisor xo-eval` runs the briefing over your last few replays, to
judge it without playing (it refuses while a battle is loaded, so it doesn't take the game's GPU);
with `--aar` it writes the after-action reports too (below).

The model doesn't weigh the threats itself: the advisor ranks what actually sinks your class
(a cruiser: battleship AP in the broadside, then torpedoes, heavy-cruiser AP, carriers, HE; a
battleship: torpedoes first; a destroyer: radar, hydro, being spotted) and the XO's "watch"
line is always about the first of those. Caps are passed by letter, once the battle start
shows them; a briefing line that names a cap, grid square ("D 16"), wave or shell that isn't
in the facts is dropped.

### After the battle: what hurt you

When the finished replay is written, the advisor reads the damage your own ship took (who hit
you, with what: AP or HE and caliber, secondaries, torpedoes, fire, flooding, planes) and puts
a "What hurt you" card at the top of the right column. Each battle is kept per ship in
`knowledge/lessons/<ship>.yaml`, and the next briefing in that ship gets the lessons that fit
the new lineup ("Damage you took in your last 6 battles in Takahashi: BB AP 31%, ..."). This
reads only finished replays, after the battle, and only damage to your ship. Shell types come
from the game's own data, read once per game build into `data/ammo.json`.
`wows-advisor debrief --count N` prints the same for past replays and adds them to the lessons.

### After action: what cost you, and did the XO's call hold

After the debrief comes the **after-action report**, in two lengths (`coaching` in config.toml).

The **short** report is three lines, measured from the replay with no model, so it's there the moment
you're back in port:

> Survived; took 58.8k, dealt 98.0k, sank Shimanto, Azuma, Roon.
> Kitakaze gave you the most trouble: 24.9k (100 mm HE). It's a gunboat destroyer: fast-firing guns
> that out-damage bigger ships up close, whatever your angle.
> Next battle: From 6:00 on, when Kitakaze and Z-52 are spotted inside 9 km, make them your first
> target or turn away and open the range; you sailed at them bow-in at 99% speed and took 24.3k.

It names the ship that cost most and teaches its type (and says when it hurt you with something its
type isn't known for, like a gunboat's torpedoes). Only a ship that dealt at least 3k, and a tenth
of all you took, counts as a cost; a battle under 5k taken in all is **clean** and says so
("Clean battle: only 870 taken in all. Nothing to change.") instead of inventing a problem.

The **long** report is written by the model: one point per cost over that threshold (none in a
clean battle, and then no lesson either), one on what worked, whether its own pre-battle call
held ("The XO's call missed: BB AP into your broadside was 9% of your damage; the most was BB
secondaries 91%"), and one lesson for the next battle in that ship. It is written from facts
the advisor reads from the finished replay, after the battle (every ship's position is fair to
read once it is over):

- the debrief: who hurt you, with what, and when;
- your own ship's track against the shooter's: for each big hit, whether you were broadside,
  angled or bow-in to it (and the angle), the range, your speed as a share of your top speed, and
  where on the map; how much of the gun damage landed while you were broadside; time spent dead
  in the water;
- the battle's timeline: first damage, the half-way mark of what you took, your kills, the big
  hits, when and by whom you were sunk; and the damage you dealt;
- the XO's own briefing, checked against what actually hurt you: held, partly (the ship it named
  did the damage, with another weapon), missed, or untested (you took little damage).

Like the briefing, every ship the report names and every number and time it gives must be in
those facts; a clause that isn't is dropped, and a point that is lost is replaced by a plain one
from the facts. The lesson goes into `knowledge/lessons/<ship>.yaml` with the battle, so the next
briefing in that ship gets it ("After-action lesson (Conquest): ..."). Each report, with its
facts, is also kept in `data/aar/<replay>.json`, so a restarted feed shows it again.

**Which length, which model.** The game shares the GPU, so nothing is written while a battle is
loaded. `coaching = 'short-then-long'` (the default) shows the short report between battles and
writes the long one once the game client is closed; `'short'` never calls the model for reports;
`'long'` writes the long one between battles on `llm_model` (gemma4:e4b). Once the game client is
closed, the bigger `llm_report_model` writes or rewrites the night's long AARs (default `auto`: the first of gpt-oss:20b and gemma4:26b that Ollama has;
gpt-oss fits the 4080's 16 GB, gemma4:26b spills onto the CPU). It unloads two minutes after its
last report. Without Ollama (or with `--no-xo`) the AAR shows the facts plainly.

**Session report.** When the game closes (after the report model has rewritten the night's AARs),
the advisor writes a report on the night: every battle no more than two hours apart, per ship:
damage taken and dealt per battle, damage-type shares, what sank you and who, how often the XO's
call held, the growth goals, and two or three things to practise next time. All of it is measured,
with no model. Each ship gets a trend line: whether the night got better or worse (the first
battles against the last, per battle), how the sinkings went (how many, how early, none in the
last few), and what cost most, with the single hit that took a quarter or more of it. The practise
drills are built from the hits (`drills.py`), by your class against the enemy type and weapon
that cost most over the night ("Cruisers, gunboat destroyer torpedoes": a sinking counts extra, and
damage that came back battle after battle more than a one-off). The change is written for the type
("when gunboat destroyers are within 8 km and you can't see them, turn or change speed every 20 s"),
so it holds against ships you haven't met; the night's ships that dealt it are named as examples,
with the range, minute and how you were sailing, and a number to beat next session or the growth
goal it serves. The same builder gives each AAR its "next battle" line and the XO's briefing its
drills from your last 8 battles in the ship; those name the ships themselves.

**Goals** are measured over your last 8 battles. The night report sets them across all your ships
(turning from torpedoes is a habit, not a ship); before a battle the XO uses the ship's own goals
once it has 3 battles in it, and the all-ship goals until then.
Without hits to work from, the report falls back to the night's AAR lessons, then to each ship's
biggest damage type. It is saved as markdown in `data/reports/` (with a JSON copy for the page)
and shown on the feed between battles, where the top threats sit during one.
`wows-advisor session-report` writes it by hand for your latest night (`--date 2026-12-07` for an
earlier one).

### Operations and events

Operations are scripted: the enemy arrives in waves, and the roster at load lists only some of
it (often none). After each operation, the advisor reads the finished replay and learns the
script into `knowledge/operations/<scenario>.yaml`: every enemy ship, when it usually first
shows up, and where (bearing and distance from your spawn), plus the ships you must protect and
the operation's name and objective from the game's own text. The next time you play it:

- the left column becomes a **contact rail**: waves in order of first contact, each with its
  time and bearing and its ships scored against yours; past waves fold to one line, and only the
  next two expand;
- the **minimap** marks your spawn and where each wave was first spotted, labelled with its
  contact time; the next wave turns amber and past ones fade. Operation maps are sized from the
  game's `space.settings` (its bounds less a two-chunk border), checked against ship tracks in
  your replays;
- the top bar shows the **battle clock** (time since the battle loaded, the same clock the
  waves are timed on) and the next contact: "Contact in 1:12: 3 cruisers, S 25 km";
- the objective and the ships to protect sit under the XO, and the XO plans around the waves.

The rail's title says how many runs the timeline was learned from; a wave seen in fewer runs
than that is flagged ("1 of 3 runs"). A different difficulty of the same operation reuses the
timeline but not the ships (they differ by tier). The first time you play an operation there is
no timeline yet: the board says it is learning, and shows the game's own objective and briefing,
the enemies (if any) and friendly ships the roster lists at load; the waves are learned from
that battle. Nothing about the enemy is read from the live battle: the timeline comes only from
your finished replays.

### Spoken callouts

So you can hear the XO without looking away from the game. Off by default; turn it on with
`voice = true` in `config.toml` (or `wows-advisor ui --voice`). It uses Windows' own voice,
spoken by the advisor itself (a hidden PowerShell process driving SAPI), so the feed page never
needs a click and no window opens. In a live battle it says:

- at load, "XO online.", so silence means something is broken; in a mode the advisor can't read
  (event ships it can't identify), "XO online. No intel for this mode." and nothing more;
- once, as the briefing is ready: the XO's first target ("Sink the Yamato first."), or with the
  XO off, the top threat on the page;
- in operations, 30 s and 10 s before each learned wave: "Contact in thirty seconds: three
  cruisers, south." then "Ten seconds, south.";
- in other battles, "About eight minutes left." (`voice_phases = [8]`; add more minutes, or `[]`
  for none). The clock counts from load, so this assumes about 30 s of countdown.

Each line also shows for a few seconds in the top bar, after "XO:". A callout more than a few
seconds late (the feed started mid-battle) is skipped, and it all stops when the battle ends.
`voice_volume` (0-100, default 60), `voice_rate` (-10 to 10, default 1) and `voice_name` (e.g.
`'Zira'`) tune it; see `config.example.toml`.

Each line goes to Windows' default output device at that moment, so switching to a headset
mid-session is followed; `voice_device = 'Headset'` (part of the device's name) pins one. Every
line is logged in `data/voice.log` with the device it played on, or why it failed, and a failure
shows on the page. If it goes quiet, `wows-advisor voice-test` lists the voices and output devices
and speaks a test line ("Said ... on default: Headset Earphone (...)"); `--device` tries another.

**Talk to your XO.** Hold a key, ask, let go, and the XO answers out loud: "What about the
Yamato?" ("Yamato: severe threat. A P overmatches your bow. Angle away and kite."), "Who has
radar?", "Torpedoes?", "Who should I shoot?", "What's my job?", "How much time?", "Say again".
Answers come from the battle on the page (the matchup facts and the orders), so they're instant
and need no model. Speech recognition runs on your CPU (faster-whisper), primed with this
battle's ship names so it hears "Kitakaze" rather than "kitty casey"; nothing leaves the PC and
no audio is kept. The key is only checked, the way Discord's push-to-talk checks it, never taken
from the game, so choose one the game doesn't use: a mouse side button is ideal.

The same extras give the XO a better voice: a neural voice (Kokoro, on the CPU) over a ship's
radio, squelch and all, in place of Windows' voice. To set both up, once:

```powershell
.venv\Scripts\pip install -e .[talk]
.venv\Scripts\wows-advisor talk-setup
```

`talk-setup` asks before each download (the speech model, about 145 MB; the voice, about 115 MB)
and puts them in `data/models`. Then set `voice_engine = 'neural'` and `talk_key = 'XBUTTON2'`
in `config.toml` and restart the feed. Without the extras everything else works as before, and
the feed says why talk is off.

Distances marked `~` assume a typical build: permanent camo, Concealment Expert and, at tier VIII
and up, the concealment upgrade. Hover a "seen at" value for the base number.

A minimized "Battle feed server" window keeps the feed running; close it to stop. The feed
listens on `127.0.0.1:8765` only. Edits to `knowledge/ships/*.yaml` apply from the next battle,
with no restart.

## Commands

| Command | Does |
| --- | --- |
| `wows-advisor ui [--voice] [--no-xo]` | battle feed window (see above); `--voice` turns on spoken callouts for this run |
| `wows-advisor watch` | wait for battles; print advice in the terminal as each one loads |
| `wows-advisor show [file]` | advice for a `tempArenaInfo.json` or `.wowsreplay` (default: newest replay) |
| `wows-advisor setup` | the one-time setup steps, in order, each skipped once done (`--check`: report only) |
| `wows-advisor sync-ships` | download the ship registry from the Wargaming API |
| `wows-advisor sync-maps [--refresh]` | build `knowledge/maps/*.yaml` and `data/maps/*.png` from the game files, API and wiki |
| `wows-advisor learn-layouts` | learn caps and spawns per map and mode, and operation waves, from your replays (`knowledge/layouts/`, `knowledge/operations/`); the feed also does this after each battle |
| `wows-advisor xo-eval [--count N] [--model M] [--aar] [--aar-model M] [--facts]` | run the XO briefing over recent replays and print it with its timing; `--aar` also writes each battle's after-action report (on the report model if the game is closed), with the facts it came from (`--facts`) and every clause the fact check dropped, for tuning without playing |
| `wows-advisor model-check [--model M] [--report-model M] [--presets]` | suggest models for your graphics card, then run yours over the sample battles and say whether each is good enough ([docs/models.md](docs/models.md)) |
| `wows-advisor session-report [--date YYYY-MM-DD]` | write the session report for your latest night of battles (or that date's) into `data/reports/` (the feed does this when the game closes) |
| `wows-advisor debrief [--count N] [--no-learn]` | what damaged you in recent battles, by ship and damage type; adds them to `knowledge/lessons/` (the feed also does this after each battle) |
| `wows-advisor kb-check` | validate `knowledge/ships/*.yaml` |
| `wows-advisor kb-stubs` | create stub entries for the ships you meet most |
| `wows-advisor kb-draft` | draft an entry for every ship that has none: API numbers plus the wiki (`--tiers 1-5`); run after `sync-ships` when a patch adds ships |
| `wows-advisor kb-draft --game` | ships with no wiki page: consumables from the game's files, pros and cons from their numbers ranked against their class and tier |
| `wows-advisor talk-setup` | checks and downloads what push-to-talk and the neural voice need, asking before each download |
| `wows-advisor kb-draft --wiki-text` | fill in the drafted ships' gimmick and weaknesses (the wiki's pros and cons): a public clone ships without them |
| `wows-advisor extract-samples` | save arena JSON from recent replays to `samples/` (git-ignored) |

Every `.wowsreplay` file carries the same arena JSON in its header, so past battles work as test
input for `show` without launching the game.

## Layout

```
src/wows_advisor/
  arena.py      roster from tempArenaInfo.json or a replay header
  watcher.py    watchdog on the replays folder, once per battle
  registry.py   shipId -> ship identity (Wargaming API, cached in data/ships.json)
  knowledge.py  YAML knowledge base: load + validate
  matchup.py    each enemy against your ship: facts and threat score
  maps.py       map entries, sync-maps, and map notes for a battle
  terrain.py    cover / open-sea measurements from a minimap's land mask
  replay.py     replay packet stream: caps and spawn at battle start, spawn mirroring
  blowfish.py   the cipher finished replays use (pure Python)
  layouts.py    caps and spawns per map and mode, learned from replays
  operations.py operation and event waves, learned from finished replays; game text
  llm.py        the XO briefing on a local Ollama model: threat ranking, answer checks
  debrief.py    after a battle: what damaged your ship, and per-ship lessons for the XO
  aar.py        after-action report: facts from the finished replay, the model's report, fact checks
  coach.py      model tiering (game running or not), the AAR queue, and the session report
  drills.py     practise drills from the hits: who, what range, which minute, a number to beat
  roles.py      ship types (gunboat destroyer, brawling battleship...) from the game's archetypes
  voice.py      spoken callouts (Windows SAPI): wave warnings, first target, minutes left
  gamefiles.py  read-only reader for the game's packed files (idx + pkg)
  advice.py     join + deterministic rules + terminal output / JSON for the feed
  server.py     local battle feed: HTTP + live events on 127.0.0.1
  web/          the feed page
  cli.py        commands
knowledge/      _template.yaml, ships/, maps/, layouts/, operations/, lessons/ (your tactical data)
docs/           knowledge-base-schema.md
tests/          fixtures are anonymized rosters from real battles
```

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\ruff.exe check .
```

GitHub Actions runs both, and the leak scan, on Windows with Python 3.11 and 3.13 for every push and
pull request (`.github/workflows/ci.yml`). Dependencies come from `requirements.lock`: exact versions
with hashes, so a changed or substituted package fails the install. To update them, edit the bounds
in `pyproject.toml` and run
`uv pip compile pyproject.toml --extra dev --generate-hashes --python-version 3.11 --python-platform windows -o requirements.lock`.

`tests/test_regression_dec08.py` runs the 13 battles of 8 Dec 2026 back through the advisor (the
"done when" of `docs/goals.md`): every briefing names threats by type, Santander (870 taken) reads
clean, the Newport battle names Kitakaze as a gunboat destroyer, Horrors of the Abyss says there's no
intel. The fixtures hold the rosters with every player renamed; `scripts/make_fixtures.py` builds them
from another night, and refuses to write one that still holds a player's name.

## Keeping your data out of git

Your settings, lessons, learned layouts and operations, and everything under `data/` stay on your PC:
`.gitignore` leaves them out. To have git refuse a commit or push that would carry them, or your
email, in-game name, app ID or a `C:\Users\<you>` path, install the leak scan in your clone:

```powershell
.\.venv\Scripts\python.exe scripts\leak_scan.py --install
```

Then list your own words (email, in-game name, app ID) one per line in `.git\info\private-words`.
That file is inside `.git`, so it is never committed. `scripts\leak_scan.py --tree` checks every
tracked file at once. The scan names the file, line and rule, never what it matched.

## License and credits

MIT (see `LICENSE`). A fan project, not affiliated with or endorsed by Wargaming. World of
Warships and its ship and map names are Wargaming's. Ship numbers and names come from the
Wargaming public API and the game files on your own PC; map descriptions are fetched from the
official wiki by `sync-maps` on your machine, and the drafted ships' pros and cons by
`kb-draft --wiki-text`; neither is shipped here.
