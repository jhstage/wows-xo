"""The XO: a short briefing from a local model (Ollama), built only from the feed's own facts.

The deterministic card never waits for this. After a battle loads, the server asks the local
model for a briefing in a background thread and pushes it to the page when it arrives. The
prompt carries the battle as JSON (our ship, each enemy's matchup facts, the map notes, the
operation's waves); the model is told to use nothing else, since small models don't know World
of Warships ships reliably. The answer is JSON in a fixed shape (Ollama's ``format`` schema),
and any target that isn't a ship in this battle is dropped.

Ollama is only ever called on this machine (127.0.0.1); it is never started from here. If it
isn't running, the XO panel says so and everything else works as before.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import roles

DEFAULT_MODEL = "gemma4:e4b"  # 6 GB: leaves the 4080 room for the game; gpt-oss:20b is too big alongside it
DEFAULT_URL = "http://127.0.0.1:11434"
CONTEXT_TOKENS = 8192  # the prompt is ~2k tokens; a small context keeps the KV cache (VRAM) small
KEEP_ALIVE = "20m"  # stay loaded between battles in a session, then give the GPU back
TIMEOUT_S = 90  # the first call of a session also loads the model

SYSTEM = """You are the executive officer (XO) on the bridge of the captain's warship in World of Warships.
You get this battle as JSON. Use ONLY those facts: never add ship knowledge, numbers or tactics that
are not in the JSON. If the JSON doesn't say it, don't claim it.

Write for a captain glancing over mid-battle: terse, specific to OUR ship against THESE enemies,
no beginner advice, no pleasantries. Name ships and give numbers from the facts. Address the
captain as "Captain" at most once.

Each enemy has a type (gunboat destroyer, high-firepower cruiser, brawling battleship...) and
how_it_fights. The first time you name a ship, give its type: "Kitakaze (gunboat destroyer)".
Explain a threat through its type, so the lesson carries over to other ships of that type: "Kitakaze
(gunboat destroyer) out-guns you inside its 12.5 km range: shoot it first" teaches more than
"Kitakaze is dangerous". enemy_types counts the types in this battle.

what_sinks_us is already ranked for our ship's class: the first entry is the biggest danger.
Don't re-rank it from the other facts. lessons is what hurt the captain in this ship in past
battles, with the after-action lessons drawn from them; use them when they fit this lineup.

- briefing: 2 or 3 orders, each at most 10 words, in the imperative ("Fight from the C islands",
  "Bow-in to Hsienyang"): what decides this battle for our ship. Orders, not explanations.
- targets: up to 2 enemy ships to kill first, each with a reason from the facts (threat to us,
  radar or carrier value to their team, how exposed it is to our guns). Use exact ship names.
- opening: one sentence, at most 25 words: what to do in the first minutes. In an operation,
  plan around the waves and the objective; in a domination battle, around caps and spawn sides.
- watch: one sentence, at most 16 words, about the FIRST entry of what_sinks_us: name that
  danger and the ship in it.
- keys: 2 or 3 keys to victory, each at most 14 words: what wins this battle for our ship against
  these types: which type to deal with first and how, the objective, the timing of the waves.

captain_record is how the captain has actually done in this ship: goals measured from past
after-action reports (the number, the target, the drill that moves it, and when it went wrong),
costliest_in_recent_battles (the damage that cost most lately, who dealt it, at what range, and the
change that cuts it), what THESE enemies did to the captain before, and these_types_before: how
much damage each type in this lineup has done to the captain in this ship lately. Use it in a key
to victory: the type that has cost most is the one to plan against. Build the plan on it: a line
that ties a goal or a past hit to a ship in this lineup beats a line about the ship in general. When
a ship in this lineup is of the class and weapon in costliest_in_recent_battles, say which one and
give the change with its range.

Every line must be something the captain can do or check: a trigger and an action, with a number
or a name from the facts (a ship, a range in km, a time, a region, an angle). "Stay above 8 km
from Harugumo until it is spotted: it sees you at 9.8 km, you see it at 6 km" is a line. "Maintain
situational awareness", "use cover", "position carefully" or "avoid broadside" on its own are
not lines: never write them.

- goal: one sentence, at most 28 words: this battle's growth goal from captain_record (its number
  and target) and how to hit it against THIS lineup, naming the ship that will test it. If
  captain_record has no goals, leave it empty.

Places: name caps only by the letters in "caps", and map areas only by the codes in "regions"
(NW, N, NE, W, C, E, SW, S, SE). There is no grid: never write squares like "D 16" or "B14".
If "caps" is empty, don't name any cap. Mention waves only in an operation."""

SCHEMA = {
    "type": "object",
    "properties": {
        "briefing": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 4},
        "targets": {
            "type": "array", "maxItems": 2,
            "items": {"type": "object", "properties": {"ship": {"type": "string"}, "why": {"type": "string"}},
                      "required": ["ship", "why"]},
        },
        "opening": {"type": "string"},
        "watch": {"type": "string"},
        "goal": {"type": "string"},
        "keys": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 3},
    },
    "required": ["briefing", "targets", "opening", "watch", "goal", "keys"],
}


class XOUnavailable(Exception):
    """The model server isn't running, the model isn't installed, or the answer was unusable."""


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def _local_only(url: str, allow_remote: bool) -> None:
    """Battle facts go to the model: by default only to a server on this PC."""
    host = urllib.parse.urlparse(url).hostname
    if host not in LOCAL_HOSTS and not allow_remote:
        raise ValueError(f"llm_url must point at this machine (127.0.0.1), not {host}; "
                         "set llm_allow_remote = true to send battle facts to another machine")


def _json_answer(content: str | None) -> dict:
    """The model's JSON object, also when it is wrapped in prose or a code fence."""
    try:
        out = json.loads(content or "")
    except (TypeError, json.JSONDecodeError):
        m = re.search(r"\{.*\}", content or "", re.S)
        try:
            out = json.loads(m.group(0)) if m else None
        except json.JSONDecodeError:
            out = None
    if not isinstance(out, dict):
        raise XOUnavailable("the model's answer wasn't valid JSON")
    return out


@dataclass
class OllamaClient:
    """Ollama's own API: structured output, context size and keep-alive all set per call."""

    model: str = DEFAULT_MODEL
    url: str = DEFAULT_URL
    allow_remote: bool = False
    provider = "ollama"

    def __post_init__(self):
        _local_only(self.url, self.allow_remote)

    def models(self) -> set[str]:
        """The installed models' names (raises when the server doesn't answer)."""
        return {m.get("name") for m in self._call("/api/tags").get("models") or []}

    def _call(self, path: str, body: dict | None = None, timeout: float = 2) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url.rstrip("/") + path, data=data,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())

    def check(self) -> None:
        """Raise XOUnavailable unless Ollama answers and has the model."""
        try:
            tags = self._call("/api/tags")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise XOUnavailable("Ollama isn't running") from exc
        names = {m.get("name") for m in tags.get("models") or []}
        if self.model not in names and f"{self.model}:latest" not in names:
            raise XOUnavailable(f"model {self.model} isn't installed in Ollama")

    def chat(self, system: str, user: str, schema: dict, timeout: float = TIMEOUT_S,
             keep_alive: str | None = None, think: str | None = None, context: int | None = None) -> dict:
        """The model's JSON answer. ``think`` ("low", "medium", "high") sets the reasoning effort of models
        that have one, such as gpt-oss; a model without it is asked again without. ``context`` widens the
        context window (tokens) for a long prompt, such as a night of battles with the reasoning on top."""
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "format": schema,
            "keep_alive": keep_alive or KEEP_ALIVE,
            "options": {"num_ctx": context or CONTEXT_TOKENS, "temperature": 0.3},
        }
        if think:
            body["think"] = think
        try:
            try:
                answer = self._call("/api/chat", body, timeout=timeout)
            except urllib.error.HTTPError as exc:
                if not think or exc.code != 400:
                    raise
                body.pop("think")
                answer = self._call("/api/chat", body, timeout=timeout)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise XOUnavailable(f"Ollama call failed: {exc}") from exc
        try:
            content = answer["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise XOUnavailable("the model's answer wasn't valid JSON") from exc
        if isinstance(answer, dict) and answer.get("done_reason") == "length":
            raise XOUnavailable(f"the model ran out of context ({body['options']['num_ctx']} tokens) before it "
                                f"finished the answer")
        return _json_answer(content)


@dataclass
class OpenAIClient:
    """Any server with the OpenAI chat-completions API: LM Studio, llama.cpp's llama-server, vLLM, Ollama's
    /v1, or a hosted one (with llm_allow_remote). ``url`` is the API base, e.g. http://127.0.0.1:1234/v1.

    The context size and how long the model stays loaded are the server's settings here, not per call;
    a server that rejects a JSON schema is asked for a plain JSON object with the schema in the prompt."""

    model: str = DEFAULT_MODEL
    url: str = "http://127.0.0.1:1234/v1"
    api_key: str = ""
    allow_remote: bool = False
    provider = "openai"

    def __post_init__(self):
        _local_only(self.url, self.allow_remote)

    def _call(self, path: str, body: dict | None = None, timeout: float = 2) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.url.rstrip("/") + path, data=data, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())

    def models(self) -> set[str]:
        return {m.get("id") for m in self._call("/models", timeout=5).get("data") or []}

    def check(self) -> None:
        """Raise XOUnavailable unless the server answers and offers the model."""
        try:
            names = self.models()
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise XOUnavailable(f"no model server at {self.url}") from exc
        if names and self.model not in names:  # some servers serve one model under any name
            raise XOUnavailable(f"model {self.model} isn't offered by the server at {self.url}")

    def chat(self, system: str, user: str, schema: dict, timeout: float = TIMEOUT_S,
             keep_alive: str | None = None, think: str | None = None, context: int | None = None) -> dict:
        """The model's JSON answer. ``think`` becomes reasoning_effort; ``keep_alive`` and ``context`` are
        the server's own settings on this API and are ignored."""
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0.3,
            "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}},
        }
        if think:
            body["reasoning_effort"] = think
        try:
            try:
                answer = self._call("/chat/completions", body, timeout=timeout)
            except urllib.error.HTTPError as exc:
                if exc.code not in (400, 422):
                    raise
                # No schema support (or no reasoning_effort): a plain JSON object, the schema in the prompt.
                body.pop("reasoning_effort", None)
                body["response_format"] = {"type": "json_object"}
                body["messages"][0]["content"] = (system + "\n\nAnswer with one JSON object matching this "
                                                  "JSON schema:\n" + json.dumps(schema))
                answer = self._call("/chat/completions", body, timeout=timeout)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise XOUnavailable(f"model server call failed: {exc}") from exc
        try:
            choice = answer["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise XOUnavailable("the model's answer wasn't valid JSON") from exc
        if choice.get("finish_reason") == "length":
            raise XOUnavailable("the model ran out of context or output tokens before it finished the answer "
                                "(raise the context length in the model server)")
        return _json_answer(content)


Client = OllamaClient | OpenAIClient
PROVIDERS = ("ollama", "openai")


def client_for(cfg, model: str | None = None) -> Client:
    """The model client the config asks for: Ollama's API, or any OpenAI-compatible server."""
    model = model or cfg.llm_model
    if cfg.llm_provider == "openai":
        return OpenAIClient(model, cfg.llm_url, cfg.llm_api_key, cfg.llm_allow_remote)
    return OllamaClient(model, cfg.llm_url, cfg.llm_allow_remote)


def _clock(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


# What actually sinks each class, most deadly first. Each danger picks its ships from the
# matchup facts (by category) or, where the class alone is enough, from the enemy's class.
# A cruiser dies to battleship AP in its broadside before anything else; a battleship to
# torpedoes it doesn't see; a destroyer to being lit up.
DANGERS: dict[str, list[tuple[str, dict]]] = {
    "CA": [
        ("BB AP into your broadside", {"cls": {"BB"}, "cats": {"ap_bow"}}),
        ("Torpedoes", {"cats": {"torps"}}),
        ("Heavy cruiser AP citadels", {"cats": {"ap_citadel"}}),
        ("Carrier strikes", {"cls": {"CV"}}),
        ("HE/SAP through your ends", {"cats": {"he"}}),
        ("Radar and hydro", {"cats": {"radar", "hydro"}}),
        ("Spotted first", {"cats": {"spotting"}}),
        ("Outranged", {"cats": {"range"}}),
    ],
    "BB": [
        ("Torpedoes", {"cats": {"torps"}}),
        ("BB AP", {"cls": {"BB"}, "cats": {"ap_bow"}}),
        ("Carrier strikes", {"cls": {"CV"}}),
        ("HE/SAP and fires", {"cats": {"he"}}),
        ("Outranged", {"cats": {"range"}}),
        ("Spotted first", {"cats": {"spotting"}}),
    ],
    "DD": [
        ("Radar", {"cats": {"radar"}}),
        ("Hydro", {"cats": {"hydro"}}),
        ("Spotted first", {"cats": {"spotting"}}),
        ("Carrier planes", {"cls": {"CV"}}),
        ("Enemy destroyers' guns", {"cls": {"DD"}}),
        ("Outranged", {"cats": {"range"}}),
    ],
    "SS": [
        ("Hydro", {"cats": {"hydro"}}),
        ("Enemy destroyers", {"cls": {"DD"}}),
        ("Carrier planes", {"cls": {"CV"}}),
        ("Radar", {"cats": {"radar"}}),
        ("Spotted first", {"cats": {"spotting"}}),
    ],
}


def what_sinks_us(our_cls: str | None, enemies: list[dict], limit: int = 4) -> list[dict]:
    """The dangers to our ship's class, most deadly first, each with the enemy ships that bring it.

    Deterministic, from the matchup facts, so the model doesn't weigh every fact equally (it once
    called a destroyer's HE the danger most likely to sink a cruiser over a Lion that overmatched
    its bow). Unknown class: by threat score."""
    out = []
    for danger, rule in DANGERS.get(our_cls or "", []):
        ships = []
        for e in enemies:
            facts = [f for f in e.get("all_facts") or [] if f.get("kind") == "danger" and f.get("cat") in rule.get("cats", ())]
            if not facts and e.get("cls") not in rule.get("cls", ()):
                continue
            ships.append((e, facts))
        if not ships:
            continue
        # Within a danger: ships with a specific fact first, then by threat to us.
        ships.sort(key=lambda sf: (not sf[1], -(sf[0].get("threat") or 0)))
        out.append({
            "danger": danger,
            "ships": [e["name"] + (f": {facts[0].get('short') or facts[0]['text']}" if facts else "") for e, facts in ships[:3]],
        })
        if len(out) >= limit:
            break
    if not out:
        ranked = sorted((e for e in enemies if e.get("threat")), key=lambda e: -e["threat"])
        out = [{"danger": "Highest threat to us", "ships": [e["name"] for e in ranked[:3]]}] if ranked else []
    return out


def _caps(b: dict) -> list[str]:
    """Cap letters this battle, with whose they are, from the live layout; [] when unknown."""
    layout = (b.get("map_info") or {}).get("layout") or {}
    word = {"us": "our home cap", "them": "their home cap"}
    return [f"{c['letter']} ({word.get(c.get('owner'), 'neutral')})" for c in layout.get("caps") or [] if c.get("letter")]


CLASS_WORDS = {"DD": "destroyers", "CA": "cruisers", "BB": "battleships", "CV": "carriers", "SS": "submarines"}


def _type_mix(types: dict | None) -> str:
    """{'gunboat destroyer': 2} -> '2 gunboat destroyers'."""
    return ", ".join(f"{n} {label}{'s' if n != 1 else ''}" for label, n in (types or {}).items())


def no_intel(b: dict) -> str | None:
    """Why the XO can't brief this battle (event ships it can't identify), or None if it can."""
    enemies = b.get("enemies") or []
    unknown = [e for e in enemies if not e.get("role") and (e.get("cls") in (None, "?") or not e.get("tier"))]
    if len(enemies) >= 3 and len(unknown) * 2 >= len(enemies):
        return (f"No intel for this mode: {len(unknown)} of {len(enemies)} enemy ships are ones the advisor "
                f"can't identify (event ships).")
    return None


def typed(lines: list[str], b: dict, seen: set[str]) -> list[str]:
    """Each enemy's type after its first mention ("Kitakaze (gunboat destroyer)"), where the model left it
    out; a type the model put in brackets after a name is checked and put right."""
    kinds = {e["name"]: e["role"]["label"] for e in b.get("enemies") or [] if e.get("role")}
    labels = {label for label, _ in roles.ROLES.values()}
    out = []
    for line in lines:
        for name, label in sorted(kinds.items(), key=lambda kv: -len(kv[0])):
            hits = list(re.finditer(rf"(?<![\w-]){re.escape(name)}(?![\w-])", line))
            for i, m in reversed(list(enumerate(hits))):  # from the end, so earlier offsets stay valid
                after = line[m.end():]
                bracket = re.match(r"\s*\(([^)]*)\)", after)
                if bracket and bracket.group(1).strip().casefold() in labels:
                    line = f"{line[:m.end()]} ({label}){after[bracket.end():]}"
                elif (i == 0 and not bracket and name not in seen
                      and label.casefold() not in after[:40].casefold()):  # "Kitakaze, a gunboat destroyer"
                    line = f"{line[:m.end()]} ({label}){after}"
            if hits:
                seen.add(name)
        out.append(line)
    return out


def battle_facts(b: dict) -> dict:
    """The battle as the model sees it: the feed's facts, trimmed to what matters."""
    us = b.get("us") or {}
    kb = us.get("kb") or {}
    enemies = []
    for e in b.get("enemies") or []:
        row = {"ship": e["name"], "class": e["cls"], "tier": e["tier"], "threat_to_us_0_3": e["threat"],
               "facts_vs_us": [f["text"] for f in e.get("all_facts") or []][:5]}
        if e.get("role"):
            row["type"], row["how_it_fights"] = e["role"]["label"], e["role"]["note"]
        ekb = e.get("kb") or {}
        spot = [f"{c['name']} {c['range_km']} km" for c in ekb.get("consumables") or []
                if c.get("name") in ("radar", "hydro") and c.get("range_km")]
        if spot:
            row["spotting"] = spot
        if e.get("expected"):
            x = e["expected"]
            row["usually_appears"] = " ".join(filter(None, [_clock(x.get("contact_s")), x.get("seen") and f"({x['seen']} of our spawn)"]))
        enemies.append(row)
    enemies.sort(key=lambda r: -(r["threat_to_us_0_3"] or 0))
    m = b.get("map_info") or {}
    op = b.get("operation")
    facts = {
        "mode": " ".join(filter(None, [b.get("mode"), m.get("mode")])),
        "map": m.get("name") or b.get("map"),
        "our_ship": {
            "name": us.get("name"), "class": us.get("cls"), "tier": us.get("tier"),
            "type": (us.get("role") or {}).get("label"),
            "gun_range_km": kb.get("gun_range_km"), "seen_at_km": kb.get("concealment_km"),
            "gimmick": kb.get("gimmick"), "playstyle": kb.get("playstyle"),
            "consumables": [c["name"] for c in kb.get("consumables") or []],
        },
        "what_sinks_us": what_sinks_us(us.get("cls"), b.get("enemies") or []),
        "enemies": enemies[:12],
        "enemy_types": b.get("enemy_types") or {},
        "our_team": b.get("ally_mix"),
        "team_read": b.get("flags") or [],
        "map_notes": [n["text"] for n in m.get("notes") or []],
        "regions": REGIONS,
    }
    if not op:
        facts["caps"] = _caps(b)
    if b.get("lessons"):
        facts["lessons"] = b["lessons"]
    g = b.get("growth") or {}
    if g.get("goals") or g.get("record") or g.get("drills") or g.get("vs_types"):
        facts["captain_record"] = {
            "goals": [{"goal": x["text"], "recent_battles": x["recent_text"], "drill": x["drill"],
                       "when_it_went_wrong": x["evidence"]} for x in g.get("goals") or []],
            "costliest_in_recent_battles": [{"damage": x["threat"], "change": x["action"], "evidence": x["evidence"],
                                             "target": x["target"]} for x in g.get("drills") or []],
            "these_enemies_before": g.get("record") or [],
            "these_types_before": [x["text"] for x in g.get("vs_types") or []],
        }
    if op:
        facts["operation"] = {
            "name": op.get("name"), "objective": op.get("goal"), "protect": op.get("friendly") or [],
            "learned_from_runs": op.get("runs"),
            "waves": [f"{_clock(w['contact_s'])}: " + (_type_mix(w.get("types")) or f"{w['count']} ship(s)")
                      + (f", {w['where']} of our spawn" if w.get("where") else "")
                      for w in op.get("waves") or []],
        }
        if op.get("runs") and not op.get("exact"):
            facts["operation"]["note"] = ("Waves learned on another difficulty: the timing and the types hold, "
                                          "the ships differ by tier.")
        if not op.get("runs"):
            facts["operation"]["note"] = "First run: the enemy force is unknown; plan around the objective."
            if likely := op.get("likely"):
                # Shares and the commonest types, not counts: a pattern across operations, not this lineup.
                facts["operation"]["other_operations_at_this_tier_sent"] = ", ".join(
                    [f"{p}% {CLASS_WORDS.get(c, c)}" for c, p in likely["classes"].items()]
                    + [f"most often {', '.join(likely['types'])}"] * bool(likely.get("types")))
    return facts


def _short(text: str, words: int) -> str:
    parts = str(text).split()
    return " ".join(parts[:words]) + ("…" if len(parts) > words else "")


# ---------------------------------------------------------------- checking the answer

REGIONS = ["NW", "N", "NE", "W", "C", "E", "SW", "S", "SE"]
_GRID = re.compile(r"\b[A-L]\s?-?\d{1,2}\b(?!\s*(?:km|s\b|%|mm|kt))")
_CAP_AFTER = re.compile(r"\b(?i:caps?)\s+((?:[A-Z]\b(?:\s*(?:,|/|&|and|or)\s*)?)+)")
_CAP_BEFORE = re.compile(r"\b((?:[A-Z]\b\s*(?:,|/|&|and|or)?\s*)+)(?i:(?:home\s+|neutral\s+)?caps?)\b")
_REGION_CAP = re.compile(r"\b(?:NW|NE|SW|SE)(?:\s*(?:,|/|&|and|or)\s*[A-Z]{1,2})*\s+(?i:caps?)\b")  # a region is not a cap
_SHELL = re.compile(r"\b(AP|HE|SAP)\b")


def _cap_letters(text: str) -> set[str]:
    letters = set()
    for m in (*_CAP_AFTER.finditer(text), *_CAP_BEFORE.finditer(text)):
        letters.update(re.findall(r"\b[A-Z]\b", m.group(1)))
    return letters - {"I"}


def bad_references(text: str, b: dict) -> list[str]:
    """Places, phases and shells the text names that the facts don't have."""
    bad = [m.group(0) for m in _GRID.finditer(text)]
    caps = {c[0] for c in _caps(b)} if not b.get("operation") else set()
    bad += [f"cap {c}" for c in sorted(_cap_letters(text) - caps)]
    bad += [m.group(0) for m in _REGION_CAP.finditer(text)]
    if not b.get("operation") and re.search(r"\bwaves?\b", text, re.I):
        bad.append("waves")
    # "Forrest Sherman's SAP": the shell must be in that ship's facts or its knowledge entry.
    for e in b.get("enemies") or []:
        name = e.get("name") or ""
        for m in re.finditer(re.escape(name) + r"(?:'s)?((?:\W+\w+){0,3})", text):
            for shell in _SHELL.findall(m.group(1)):
                known = " ".join(f.get("text", "") for f in e.get("all_facts") or [])
                if shell not in _SHELL.findall(known) and shell not in ((e.get("kb") or {}).get("shells") or []):
                    bad.append(f"{name} {shell}")
    return bad


def _clean(text: str, b: dict, words: int) -> str:
    """The text without its clauses that name things not in the facts ("" if little is left)."""
    text = str(text or "").strip()
    # Small models slip into LaTeX for maths: "$\le 25\%$" -> "≤25%".
    for tex, plain in ((r"\le", "≤"), (r"\ge", "≥"), (r"\%", "%"), (r"\times", "×"), ("$", "")):
        text = text.replace(tex, plain)
    text = re.sub(r"([≤≥])\s+(?=\d)", r"\1", text)
    if not bad_references(text, b):
        return _short(text, words)
    kept = [c for c in re.split(r"(?<=[,;:.])\s+", text) if not bad_references(c, b)]
    out = " ".join(kept).strip().rstrip(",;:")
    if len(out.split()) < 4:
        return ""
    return _short(out if out.endswith((".", "!", "?")) else out + ".", words)


def _watch(answer: str, b: dict, ranking: list[dict]) -> str:
    """The watch line must be about the top danger; otherwise say the top danger plainly."""
    text = _clean(answer, b, 20)
    if not ranking:
        return text
    top = ranking[0]
    names = [s.split(":")[0] for s in top["ships"]]
    if text and any(n.casefold() in text.casefold() for n in names):
        return text
    first = top["ships"][0]
    name, _, why = first.partition(": ")
    return _short(f"{top['danger']}: {name}" + (f", {why[0].lower() + why[1:]}" if why else "") + ".", 20)


TRUISMS = re.compile(r"situational awareness|use (?:the )?cover|position(?:ing)? (?:carefully|better|well)|"
                     r"better positioning|stay alert|be careful|be aware|play (?:safe|smart)|"
                     r"maintain (?:distance|awareness|angles?)|avoid (?:broadside|exposure|being)|"
                     r"focus fire|stay with (?:the|your) team|improve|prioriti[sz]e (?:survival|safety)", re.I)
_PLACE = re.compile(r"\b(?:NW|NE|SW|SE|N|S|E|W|C)\b")


def concrete(text: str, b: dict) -> bool:
    """A line the captain can act on: it carries a number, a region or a ship in this battle; a stock
    phrase ("avoid broadside", "use cover") passes only with a number in it."""
    names = {e["name"].casefold() for e in b.get("enemies") or []}
    names |= {e["role"]["label"].casefold() for e in b.get("enemies") or [] if e.get("role")}
    names |= {str(f).casefold() for f in (b.get("operation") or {}).get("friendly") or [] if f}  # ships to protect
    has_number = bool(re.search(r"\d", text))
    if TRUISMS.search(text) and not has_number:
        return False
    return (has_number or any(n in text.casefold() for n in names) or bool(_PLACE.search(text))
            or bool(_cap_letters(text)))


def threat_lines(b: dict, most: int = 2) -> list[str]:
    """The top threats from the card, by name and type with their first fact: the measured fallback."""
    out = []
    for e in sorted(b.get("enemies") or [], key=lambda e: -(e.get("threat") or 0)):
        facts = [f["text"] for f in e.get("all_facts") or []]
        if e.get("role") and facts and all(not x.startswith(e["name"] + " ") for x in out):
            out.append(f"{e['name']} ({e['role']['label']}): {facts[0][0].lower() + facts[0][1:]}")
        if len(out) >= most:
            break
    return out


def record_lines(b: dict) -> list[str]:
    """Briefing lines straight from the measured record, for when the model's are unusable."""
    g = b.get("growth") or {}
    return [*(x["text"] for x in (g.get("vs_types") or [])[:1]), *(g.get("record") or [])[:2], *(f"{x['threat']}: {x['action']}" for x in (g.get("drills") or [])[:1]),
            *(x["text"] for x in (g.get("goals") or [])[:2])][:4]


def brief(b: dict, client: OllamaClient) -> dict:
    """Ask the XO for this battle. Returns {briefing, keys, targets, opening, watch, goal, model, seconds}.
    A battle full of ships it can't identify gets a plain "no intel" instead of guesses."""
    why = no_intel(b)
    if why:
        op = b.get("operation") or {}
        return {"briefing": [why] + ([f"Objective: {op['goal']}"] if op.get("goal") else []), "keys": [],
                "targets": [], "opening": "", "watch": "", "goal": None, "no_intel": True, "model": None,
                "seconds": 0}
    client.check()
    started = time.monotonic()
    facts = battle_facts(b)
    answer = client.chat(SYSTEM, json.dumps(facts, ensure_ascii=False), SCHEMA)
    names = {e["name"].casefold(): e["name"] for e in b.get("enemies") or []}
    targets = []
    for t in answer.get("targets") or []:
        ship = re.sub(r"\s*\([^)]*\)\s*$", "", str(t.get("ship", "")).strip())  # "Kitakaze (gunboat destroyer)"
        name = names.get(ship.casefold())
        if name and all(x["ship"] != name for x in targets):
            targets.append({"ship": name, "why": _clean(t.get("why", ""), b, 22)})
    lines = [x for x in (_clean(x, b, 14) for x in answer.get("briefing") or [] if str(x).strip())
             if x and concrete(x, b)][:3]
    kept = len(lines)  # the model's own lines that passed the checks; the rest are measured
    if len(lines) < 2:  # the model wrote truisms: the card's top threats and the measured record say more
        lines += [x for x in threat_lines(b) + record_lines(b) if x not in lines][:max(0, 3 - len(lines))]
    if not lines:
        raise XOUnavailable("the model returned an empty briefing")
    goal = _clean(answer.get("goal", ""), b, 32)
    if goal and not concrete(goal, b):
        goal = ""
    keys = [x for x in (_clean(x, b, 16) for x in answer.get("keys") or [] if str(x).strip())
            if x and concrete(x, b)][:3]
    opening = (lambda o: o if o and concrete(o, b) else "")(_clean(answer.get("opening", ""), b, 30))
    seen: set[str] = set()  # each ship's type once, at its first mention
    lines = typed(lines, b, seen)
    kinds = {e["name"]: e["role"]["label"] for e in b.get("enemies") or [] if e.get("role")}
    return {
        "briefing": lines,
        "keys": typed(keys, b, seen),
        "targets": [{**t, **({"type": kinds[t["ship"]]} if t["ship"] in kinds else {})} for t in targets[:2]],
        "opening": typed([opening], b, seen)[0] if opening else "",
        "watch": (lambda w: typed([w], b, seen)[0] if w else w)(_watch(answer.get("watch", ""), b, facts["what_sinks_us"])),
        "goal": goal or None,
        "kept": kept,
        "model": client.model,
        "seconds": round(time.monotonic() - started, 1),
    }
