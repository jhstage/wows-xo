# Bring your own model

The advisor works without any model. The threat list, ship types, operation waves, the short
after-action report, the drills and the night report are all measured from the game files and
your replays. A model adds two things:

- **The XO's briefing**, while the battle loads. This runs during play, next to the game, so it
  needs a small, fast model. It must arrive before the shooting starts.
- **The long after-action report.** This runs between battles or once the game is closed, so it
  can use a bigger model.

Whatever a model writes is checked before you see it:

- A ship, cap, grid square, wave or shell that isn't in the battle is dropped.
- A line with nothing concrete in it is replaced with a measured one.
- Every ship gets its type at first mention.

A weak model therefore makes the advisor less useful, but never wrong.

## Which server

Any server with Ollama's API or the OpenAI chat-completions API works. Set it in `config.toml`:

| Server | `llm_provider` | `llm_url` (default) | Model names |
| --- | --- | --- | --- |
| [Ollama](https://ollama.com) | `ollama` (default) | `http://127.0.0.1:11434` | Ollama tags, e.g. `gemma4:e4b` |
| [LM Studio](https://lmstudio.ai) | `openai` | `http://127.0.0.1:1234/v1` | as LM Studio lists them |
| llama.cpp `llama-server` | `openai` | e.g. `http://127.0.0.1:8080/v1` | any (it serves one model) |
| vLLM | `openai` | e.g. `http://127.0.0.1:8000/v1` | the served model's name |
| Ollama through its OpenAI API | `openai` | `http://127.0.0.1:11434/v1` | Ollama tags |

```toml
llm_provider = 'openai'
llm_url = 'http://127.0.0.1:1234/v1'
llm_model = 'qwen3-8b'
llm_report_model = 'gpt-oss-20b'
```

Notes:

- **Context and keep-alive.** On the OpenAI API, the context length and how long a model stays
  loaded are the server's own settings, not per call. Give the report model at least 16k tokens
  of context: a reasoning model like gpt-oss spends much of it thinking.
- **JSON schema.** A server that won't take a JSON schema is asked for a plain JSON object, with
  the schema written into the prompt.
- **`llm_api_key`** (or the `WOWS_LLM_API_KEY` environment variable) is sent as a bearer token,
  for servers that want one.
- **Remote servers.** Battle facts stay on your PC by default: a `llm_url` on another machine is
  refused unless you set `llm_allow_remote = true`. That includes a hosted API.

## Presets by graphics-card memory

The game needs the graphics card while it runs, so the briefing model has to fit beside it.
`wows-advisor model-check --presets` lists the presets, and plain `model-check` suggests one for
your card.

| Card memory | Preset | Briefing (during play) | Long reports |
| --- | --- | --- | --- |
| under 8 GB | measured only | none | none: `coaching = 'short'` |
| 8 GB | reports after the game | none: `llm_briefing = false` | `gemma4:e4b` |
| 12 GB | small XO | `gemma4:e4b` | `gemma4:e4b` |
| 16 GB | small XO, big reports | `gemma4:e4b` | `gpt-oss:20b` |
| 24 GB and up | small XO, biggest reports | `gemma4:e4b` | `gemma4:26b` |

Only the 16 GB preset has been played with (an RTX 4080 SUPER). The others follow from the model
sizes, so check yours with `model-check`.

## Is my model good enough?

```powershell
.\.venv\Scripts\wows-advisor.exe model-check
```

This runs your configured models over sample battles: the 8 Dec 2026 regression battles in
`tests/fixtures/dec08`, real rosters with every player's name taken out. It reports one line per
battle, then a verdict per model.

- **Briefing model.** Every battle must get an answer. The briefing must take under 30 seconds
  (the median, so it lands before the shooting starts). The model's own lines must pass the checks
  in at least half the battles; otherwise the briefing is mostly the measured threat list.
- **Report model.** Every battle must get an answer. No report may take over 300 seconds. The model
  must name at least half of the costs itself, rather than leave them to the measured lines.

`--model` and `--report-model` try another model without editing the config.
`--briefing-only` skips the report model, which only runs once the game is closed. `model-check`
refuses while a battle is loaded, so it never takes the game's graphics card.

## For a coding agent

To adapt the advisor to another model or server, point the agent at these:

- **`src/wows_advisor/llm.py`.**
  - `OllamaClient`, `OpenAIClient` and `client_for(cfg)`: the two APIs. A new backend needs
    `model`, `check()`, `models()` and `chat(system, user, schema, ...)`, returning the parsed
    JSON object.
  - `SYSTEM` and `SCHEMA`: the briefing prompt and the answer shape.
  - `battle_facts()`: what the model is told.
  - `brief()`: how the answer is checked (`concrete`, `typed`, `_clean`).
- **`src/wows_advisor/aar.py`.** `SYSTEM`, `SCHEMA`, `build_facts()` and `write_aar()`: the same,
  for the after-action report.
- **`src/wows_advisor/presets.py`:** the presets.
- **`src/wows_advisor/modelcheck.py`:** the pass marks.
- **`tests/test_providers.py`, `tests/test_modelcheck.py`, `tests/test_regression_dec08.py`:**
  tests that run without a model or the game. Keep them passing.

Rules the advisor keeps, which a change shouldn't break:

- Facts stay on this PC unless the player sets `llm_allow_remote`.
- Nothing loads a model while a battle is loaded: the briefing model is the only exception.
- Nothing reads the live enemy roster or positions from the battle in progress.
