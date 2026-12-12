# What the advisor is for: the functionality goal

Agreed 8 Dec 2026, before publishing. Three phases: the functionality below, then bring-your-own-model,
then the public repo.

The XO is for an experienced player. It names ships when the lineup is known and teaches the ship
*type* behind the name, so the lesson carries over to ships the player has never memorised. It only
gives feedback when there is something worth saying.

## 1. Pre-battle briefing: names and specifics, when the lineup is known

- Every enemy carries a type label. It comes from the role the game itself gives each ship (its
  `archetype` in GameParams); ships the game leaves undefined get one estimated from their numbers in
  `knowledge/ships/` (`roles.py`):
  - destroyers: gunboat, hybrid, torpedo;
  - cruisers: high-firepower, heavy hybrid, area-control (radar/hydro), support;
  - radar, noted on any class that carries it;
  - battleships: brawling, mid-range, long-range;
  - carriers (including anti-heavy) and submarines (close and long range).
- **Random, co-op, brawl:** the briefing names the 2–3 real threats by name and type with the reason
  in numbers ("Kitakaze, gunboat destroyer: out-shoots you inside 9 km"), 2–3 keys to victory, and
  the captain's own recent record against those types in this ship.
- **Operations with learned runs:** which types arrive in which wave, when and where; what each did
  to the captain in earlier runs; keys to victory tied to the objective.
- **Operations on a first run:** the likely threat types from the operation's level and objective,
  without pretending to know the lineup.
- **Modes the tool can't read** (events such as Horrors of the Abyss): say "no intel for this mode"
  instead of guessing.

Status (8 Dec): built. Types on the card, the enemy detail, the waves and the voice; the briefing names
threats as "Kitakaze (gunboat destroyer)", gives 2–3 keys to victory and the captain's damage taken from
each type in this ship lately; event battles say there's no intel. First-run operations get a "likely
threats" line: the class shares and commonest types your other operations within a tier of your ship
sent, shown only once two operations and eight enemies are learned, and labelled as a pattern.

## 2. After-action report: names the ship, teaches the type

- "Kitakaze gave you the most trouble. It's a gunboat destroyer: fast-firing small guns that win
  inside 9 km. Next time, shoot it first or open the range."
- 0–3 costs, each only above a damage threshold; a clean battle says so.
- A coaching-length setting:
  - **short** (default): at most 3 lines (verdict, top problem with its type and fix, one drill), for
    the small model during play;
  - **long**: the full report, on a bigger model;
  - **short-then-long**: short while playing, rewritten long when the game closes (the coach's model
    tiering already switches models then).

Status (8 Dec): built. `coaching` = short / long / short-then-long (the default: short while the game
runs, long on the report model once it's closed; it is plain short when no model is installed). The
short report is measured, with no model. Costs count only above 3k and a tenth of the damage taken; a
battle under 5k taken is clean and gets no lesson. Santander reads clean; the 20:58 Newport battle names
Kitakaze as a gunboat destroyer in both lengths.

## 3. Night report: measured, and organised by type

- Drills by the captain's class against the enemy type and weapon, with ship names as examples only.
- Goals tracked across all ships ("torpedo damage taken"), not one ship at a time.

Status (8 Dec): built. The night's drills group by our class against the enemy type and weapon,
worded for the type with the night's ships as examples ("Cruisers, gunboat destroyer torpedoes: ...
(Harugumo, Kitakaze)"). The night report's goals are across all ships; a ship with fewer than 3
battles is briefed on them too. The per-battle drills (AAR, briefing) still name the ships.

## 4. Voice

- "XO online" when a battle loads, so silence means something is broken.
- A log of every callout, a `voice-test` command, and an output-device setting.
- In modes it can't read, one spoken line saying so.

Status (8 Dec): built. "XO online" at load, and "No intel for this mode" instead of a target in
event battles. Each line picks the output device afresh (the feed had kept the device it started
with, which is why it went quiet after the switch to the headset), or `voice_device`; every line is
logged in data/voice.log, failures show on the page, and `wows-advisor voice-test` checks it.

## Done when

The 13 battles of 8 Dec run back through the tool and:

- Santander (870 taken) reads as clean;
- the 20:58 Newport battle names Kitakaze as a gunboat destroyer;
- the Horrors of the Abyss battles say there's no intel for that mode;
- every briefing names its threats by type.

Those battles become regression fixtures, with player names removed before anything goes public.

Status (8 Dec): done. `tests/fixtures/dec08/` holds the 13 battles (roster with players renamed, debrief,
after-action facts) and the game's roles for their ships; `tests/test_regression_dec08.py` runs the
checks above without the game installed. `scripts/make_fixtures.py --date YYYY-MM-DD --name NAME` adds
another night, and refuses to write a file that still holds a player's name. One gap it showed: an
operation-only ship missing from the ship registry ("ship #4287509776") can't be typed.

## Then

- **Phase 2, bring your own model:** speak the OpenAI-compatible chat API (Ollama, LM Studio,
  llama.cpp and vLLM all serve it); model presets by graphics-card memory for short and long
  coaching; `wows-advisor model-check` to run a player's model over sample replays and say whether
  it is good enough; a README section on how it works and where to point a coding agent.
  Status (8 Dec): built. `llm_provider = 'openai'` speaks the OpenAI API (`OpenAIClient`), with a
  JSON-object fallback for servers without schemas; `presets.py` and `model-check` (over the dec08
  fixtures); `docs/models.md` covers servers, presets, the pass marks and a coding agent's map.
- **Phase 3, publish:** a fresh repo under a GitHub no-reply address, a license, `knowledge/lessons/`
  shipped empty, the learned layouts and operations included.
