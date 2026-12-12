# Plan: add the LLM step on local Ollama models

Status: built 2026-12-07 as the "Your XO" panel (`src/wows_advisor/llm.py`). Still open from
this plan: measuring VRAM, time and FPS with the game running (step 5) to confirm the default.

2026-12-07, briefing quality: `battle_facts()` now carries `what_sinks_us`, a deterministic
ranking of the dangers to our ship's class (from the matchup facts' categories), and the watch
line must be about its first entry (otherwise it is replaced by that entry). Caps go in by letter
with their owner, map areas by compass code; lines naming a cap, grid square, wave or shell
that isn't in the facts are cut (`bad_references()`). Past damage from `knowledge/lessons/`
(`debrief.py`, after each battle) goes in as `lessons`. xo-eval before and after, same replays:
the baseline invented "D and C caps" and "caps B 14, A 15, C 16", ranked a destroyer's HE over
a battleship overmatching a cruiser's bow, and planned "waves" in a domination battle.
The original plan follows.

## What the LLM adds

The spec's two judgment outputs, which rules can't do well:

1. **Priority targets:** the 1–2 enemy ships worth killing first, weighing threat to us, value
   to their team (radar, carrier) and how killable they are (exposed, low HP, in our range).
2. **Strategic call:** which flank, how aggressive, push or hold.

Both show as a short "Advisor's read" panel that appears under the deterministic card a few
seconds after the battle loads. The deterministic card never waits for it.

## Models on this PC

| Model | Size | Fit for this |
| --- | --- | --- |
| gemma4:e4b | 6.6 GB | **Default for in-game use.** Leaves VRAM for the game; fast enough. |
| gpt-oss:20b | 13 GB | Better reasoning, but 13 GB on a 16 GB 4080 while the game runs is unlikely to fit; test first. |
| gemma4:26b, qwen3-coder:30b | 18 GB | Too big to share the GPU with the game. Not for this. |

The deciding constraint is the GPU: World of Warships, the model and anything else running all
share 16 GB. Measure before choosing (step 5).

## How it works

- The server calls Ollama at `http://127.0.0.1:11434/api/chat` after each battle loads, in a
  background thread, with a 20 s timeout.
- **Facts in, not recall:** the prompt carries the battle as JSON: our ship and its notes, each
  enemy with class, tier, threat score, concealment, radar/hydro, torps, gimmick, and the team
  compositions. The model is told to use only these facts. Small models don't know WoWS ships
  reliably; they can reason over a table.
- **Structured output:** Ollama's `format` takes a JSON schema, so the answer comes back as
  `{targets: [{ship, why}], plan: {flank, aggression, reason}}`. Reject any target name that
  isn't in the roster.
- `keep_alive: "10m"` keeps the model loaded between battles in a session, then frees the GPU.
- Config in `config.toml`: `llm_enabled`, `llm_model`, `llm_timeout_s`. Off by default.

## Known gap: maps

The strategic call needs map knowledge (caps, chokes, islands) that the advisor doesn't have;
the roster gives only the map's name. Until a `knowledge/maps/` file exists for a map, the call
should cover aggression and target order only and skip flank advice.

## Build steps

1. `llm.py`: Ollama client (stdlib `urllib`), prompt builder, JSON schema, name validation.
2. Server: after `add_roster`, start the LLM job; push an `advice` event when it returns, or a
   short "advisor unavailable" status on timeout or when Ollama isn't running.
3. Page: "Advisor's read" panel under the flags; a quiet placeholder while it thinks.
4. `wows-advisor llm-eval`: run the prompt over all past replays and print each answer with its
   time, for reading the quality offline without playing.
5. Measure with the game running: VRAM (`nvidia-smi`), time to first answer, and any FPS drop,
   for gemma4:e4b and gpt-oss:20b. Pick the default from that.
6. Guardrails: never block the feed on the model; validate every ship name; log answers so bad
   advice can be traced to its inputs.

## Before building: test the current system

Play a session with the feed open on the right monitor and check:

- [ ] Double-click the desktop shortcut; the window opens and shows the last battle.
- [ ] The new battle appears when the loading screen starts, before the gates drop.
- [ ] The threat ranking makes sense for your ship; note ships whose rating feels wrong.
- [ ] Note any enemy that shows "no notes yet".
- [ ] Note what you wished the feed told you: that is the LLM step's real job description.
- [ ] Game performance is unaffected (the feed uses no GPU).
