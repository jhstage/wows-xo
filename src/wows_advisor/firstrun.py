"""`wows-advisor setup`: the one-time steps, in order, each skipped once it's done.

Each step looks at what is already on disk and says one of: done (nothing to do), did it, still to
do (with what's missing), or optional. `--check` only reports. Nothing runs while a battle is loaded.
The Wargaming application ID is typed at a hidden prompt (or set in WOWS_APP_ID), never passed on
the command line, where it would land in the shell's history.
"""

from __future__ import annotations

import getpass
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from . import config as config_mod
from .config import KNOWLEDGE_DIR, PROJECT_ROOT, load_config

APP_ID = re.compile(r"[A-Za-z0-9]{16,64}")  # WG application IDs are 32 hex digits; nothing else gets written
APP_ID_LINE = re.compile(r"^#?\s*wg_app_id\s*=.*$", re.M)


@dataclass
class Step:
    name: str
    state: str  # "ok" (already done), "did" (done now), "todo", "optional"
    note: str = ""


def write_app_id(path: Path, app_id: str) -> None:
    """Put ``wg_app_id`` into config.toml: in place of the template's commented line, else at the end."""
    if not APP_ID.fullmatch(app_id):
        raise ValueError("That doesn't look like a Wargaming application ID (letters and digits only).")
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    line = f"wg_app_id = '{app_id}'"
    text = APP_ID_LINE.sub(line, text, count=1) if APP_ID_LINE.search(text) else text.rstrip("\n") + f"\n{line}\n"
    path.write_text(text, encoding="utf-8")


def _ask_app_id() -> str | None:
    if not sys.stdin or not sys.stdin.isatty():
        return None
    print("  Get one free at https://developers.wargaming.net/ (My applications > Add application,\n"
          "  type 'Server'). Paste it here; it isn't shown. Leave empty to skip.")
    return getpass.getpass("  Application ID: ").strip() or None


def battle_loaded(cfg) -> bool:
    return bool(cfg.replays_dir and (cfg.replays_dir / "tempArenaInfo.json").exists())


def run(check: bool = False, ask=_ask_app_id, log=print) -> list[Step]:
    """Do (or with ``check``, only report) each setup step; returns what each one found."""
    steps: list[Step] = []

    def say(step: Step) -> Step:
        mark = {"ok": "done ", "did": "did  ", "todo": "TO DO", "optional": "maybe"}[step.state]
        log(f"[{mark}] {step.name}" + (f": {step.note}" if step.note else ""))
        steps.append(step)
        return step

    # 1. config.toml
    cfg_path, example = config_mod.CONFIG_PATH, PROJECT_ROOT / "config.example.toml"
    if cfg_path.is_file():
        say(Step("config.toml", "ok"))
    elif check:
        say(Step("config.toml", "todo", "copy config.example.toml to config.toml"))
    else:
        shutil.copyfile(example, cfg_path)
        say(Step("config.toml", "did", "copied from config.example.toml"))
    cfg = load_config(cfg_path)

    # 2. The Wargaming application ID (ship and map data come from the public API).
    if cfg.wg_app_id:
        say(Step("Wargaming application ID", "ok"))
    else:
        app_id = None if check or not cfg_path.is_file() else ask()
        if app_id:
            write_app_id(cfg_path, app_id)
            cfg = load_config(cfg_path)
            say(Step("Wargaming application ID", "did", "saved in config.toml"))
        else:
            say(Step("Wargaming application ID", "todo",
                     "needed for ships and maps: set wg_app_id in config.toml (or WOWS_APP_ID)"))

    # 3. The replays folder, and replays in it.
    replays = cfg.replays_dir
    if not replays or not replays.is_dir():
        say(Step("Replays folder", "todo", "not found: set replays_dir in config.toml"))
        replays = None
    elif not any(replays.glob("*.wowsreplay")):
        say(Step("Replays folder", "ok", f"{replays}; no replays yet: keep replay saving on in the game"))
    else:
        say(Step("Replays folder", "ok", str(replays)))
    if battle_loaded(cfg):
        say(Step("The rest", "todo", "a battle is loaded: setup waits until it ends, so nothing competes with the game"))
        return steps

    # 4-6. Data from the Wargaming API, the game files and the wiki.
    from . import kbdraft
    from .maps import MAP_IMAGE_DIR
    from .registry import REGISTRY_PATH, ShipRegistry, fetch_from_wg_api

    def needs_id(name: str, what: str) -> Step:
        return say(Step(name, "todo", f"{what}: needs the application ID"))

    if REGISTRY_PATH.is_file():
        say(Step("Ship registry", "ok", f"{len(ShipRegistry.load())} ships"))
    elif check:
        say(Step("Ship registry", "todo", "wows-advisor sync-ships"))
    elif not cfg.wg_app_id:
        needs_id("Ship registry", "wows-advisor sync-ships")
    else:
        log("  Downloading the ship registry...")
        try:
            registry = fetch_from_wg_api(cfg.wg_app_id, cfg.realm)
        except RuntimeError as exc:  # a wrong ID or no connection: say so, and carry on with the rest
            say(Step("Ship registry", "todo", f"{exc}. Check wg_app_id in config.toml and the realm"))
        else:
            registry.save(source=f"Wargaming Public API encyclopedia/ships ({cfg.realm})")
            say(Step("Ship registry", "did", f"{len(registry)} ships"))

    images = len(list(MAP_IMAGE_DIR.glob("*.png"))) if MAP_IMAGE_DIR.is_dir() else 0
    if images:
        say(Step("Maps and minimaps", "ok", f"{images} minimaps"))
    elif check or not replays:
        say(Step("Maps and minimaps", "todo", "wows-advisor sync-maps (reads the game's files)"))
    elif not cfg.wg_app_id:
        needs_id("Maps and minimaps", "wows-advisor sync-maps")
    else:
        from .gamefiles import game_dir_from_replays
        from .maps import sync_maps

        log("  Reading the maps from the game's files, a minute or two...")
        try:
            n = sync_maps(cfg.wg_app_id, cfg.realm, game_dir_from_replays(replays), log=lambda *a: None)
        except (RuntimeError, OSError) as exc:
            say(Step("Maps and minimaps", "todo", f"{exc}"))
        else:
            say(Step("Maps and minimaps", "did", f"{n} maps"))

    marked = [p for p in KNOWLEDGE_DIR.glob("*.yaml") if kbdraft.WIKI_TEXT_MARK in p.read_text(encoding="utf-8")]
    if not marked:
        say(Step("Ships' pros and cons", "ok"))
    elif check:
        say(Step("Ships' pros and cons", "todo", f"{len(marked)} ships: wows-advisor kb-draft --wiki-text"))
    else:
        log(f"  Fetching {len(marked)} ships' pros and cons from the wiki, a few seconds each...")
        filled, lost = kbdraft.fill_all(KNOWLEDGE_DIR)
        say(Step("Ships' pros and cons", "did" if not lost else "todo",
                 f"{filled} filled" + (f"; {lost} not fetched: run setup again later" if lost else "")))

    # 7. Caps, spawns and operation waves from earlier replays (the feed also learns after each battle).
    from .layouts import LAYOUT_DIR

    learned = LAYOUT_DIR.is_dir() and any(LAYOUT_DIR.glob("*.yaml"))
    if learned:
        say(Step("Layouts from your replays", "ok"))
    elif not replays or not any(replays.glob("*.wowsreplay")):
        say(Step("Layouts from your replays", "optional", "the feed learns them after each battle"))
    else:
        say(Step("Layouts from your replays", "optional",
                 "wows-advisor learn-layouts reads your past replays now; the feed also learns after each battle"))

    # 8. The XO's model: checked, never downloaded or started from here.
    if not cfg.llm_enabled:
        say(Step("XO model", "ok", "off (llm_enabled = false)"))
    else:
        from .llm import XOUnavailable, client_for

        client = client_for(cfg)
        try:
            client.check()
            say(Step("XO model", "ok", f"{client.model} at {cfg.llm_url}"))
        except XOUnavailable as exc:
            hint = f"ollama pull {client.model}" if cfg.llm_provider == "ollama" else "load it in your model server"
            say(Step("XO model", "optional", f"{exc}. Without it the feed shows the facts only; {hint}, "
                                             "then wows-advisor model-check"))
    return steps
