"""Command line: `wows-advisor <command>` (or `python -m wows_advisor <command>`)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from .advice import build_report, render_text
from .arena import ArenaReadError, latest_replay, load_roster, read_arena_info
from .config import KNOWLEDGE_DIR, SAMPLES_DIR, load_config
from .knowledge import load_knowledge, stub_for
from .registry import REGISTRY_PATH, ShipRegistry, class_from_index, fetch_from_wg_api


def _replays_dir(cfg) -> Path:
    if not cfg.replays_dir or not cfg.replays_dir.is_dir():
        sys.exit("Replays folder not found. Set replays_dir in config.toml or WOWS_REPLAYS_DIR.")
    return cfg.replays_dir


def _report_for(roster, layout=None) -> str:
    registry = ShipRegistry.load()
    kb = load_knowledge()
    for err in kb.errors:
        print(f"[knowledge base] {err}", file=sys.stderr)
    from .maps import load_maps

    return render_text(build_report(roster, registry, kb, load_maps(), layout))


def cmd_watch(args, cfg) -> None:
    replays = _replays_dir(cfg)
    print(f"Watching {replays} for battles. Ctrl+C to stop.")
    from .watcher import watch

    watch(replays, lambda roster: print("\n" + _report_for(roster), flush=True))


EDGE_PATHS = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]


def _open_window(url: str) -> None:
    """Open the feed as a frameless Edge app window; fall back to the default browser."""
    import subprocess
    import webbrowser

    edge = next((p for p in EDGE_PATHS if p.exists()), None)
    if edge:
        # Maximized on whichever monitor the window was last on; F11 makes it true full screen.
        subprocess.Popen([str(edge), f"--app={url}", "--start-maximized"])
    else:
        webbrowser.open(url)


def cmd_ui(args, cfg) -> None:
    replays = Path(args.replays_dir) if args.replays_dir else _replays_dir(cfg)
    from .server import Feed, serve
    from .watcher import start

    from .llm import client_for

    xo = None
    if cfg.llm_enabled and not args.no_xo:
        xo = client_for(cfg)
    feed = Feed(replays, xo if cfg.llm_briefing else None)  # off: the model only writes the reports
    from .coach import Coach, latest_report

    # After-action reports and the session report: on the game-time model between battles, on the
    # report model once the game is closed; plain facts if the XO is off.
    feed.coach = Coach(xo, cfg.llm_report_model if xo else None, registry_loader=ShipRegistry.load,
                       game_dir=feed.game_dir, publish_aar=feed.set_aar, publish_report=feed.set_report,
                       publish_status=feed.push_status, in_battle=feed.in_battle, replays_dir=replays,
                       coaching=cfg.coaching, make_client=lambda model, _url: client_for(cfg, model))
    feed.report = latest_report()
    feed.seed_from_replays(args.recent)
    feed.coach.start()
    try:
        server = serve(feed, args.port)
    except OSError:
        url = f"http://127.0.0.1:{args.port}/"
        print(f"Port {args.port} is busy; the feed is probably already running at {url}")
        if not args.no_window:
            _open_window(url)
        return
    voice = talk = None
    if cfg.voice or args.voice:
        from .voice import Voice

        voice = Voice(feed.newest, feed.in_battle, _speaker(cfg, feed), cfg.voice_phases, feed.said)
        voice.start()
        feed.voice = True
        talk = _start_talk(cfg, feed, voice)
    elif cfg.talk_key:
        print("Talk is off: it answers out loud, so it needs the voice on (voice = true).", flush=True)

    def on_battle(roster) -> None:
        print(f"Battle loaded: {feed.on_battle(roster)['map']}", flush=True)

    observer = start(replays, on_battle, feed.error, on_replay=feed.learn_replay)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Battle feed at {url}\nWatching {replays}\n{'Voice callouts on' if voice else 'Voice off'}\n"
          "Close this window or press Ctrl+C to stop.", flush=True)
    if not args.no_window:
        _open_window(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        observer.stop()
        feed.coach.stop()
        server.server_close()
        if talk:
            talk.stop()
        if voice:
            voice.stop()


def _speaker(cfg, feed):
    """The voice the config asks for: the neural one if it's set up, Windows' own otherwise."""
    from .voice import Speaker

    def failed(status, where, line):
        if status == "error":
            feed.error(f"Voice failed: {where}")

    if cfg.voice_engine == "neural":
        from . import neural

        if not neural.ready():
            print("Neural voice not set up (wows-advisor talk-setup); using Windows' voice.", flush=True)
        else:
            speaker = neural.NeuralSpeaker(cfg.voice_style, cfg.voice_volume, cfg.voice_rate, cfg.voice_device,
                                           cfg.voice_radio, on_result=failed)
            try:
                speaker.start()
                speaker.start = lambda: None  # loaded already; Voice.start calls it again
                return speaker
            except Exception as exc:
                print(f"Neural voice failed to load ({exc}); using Windows' voice.", flush=True)
    return Speaker(cfg.voice_volume, cfg.voice_rate, cfg.voice_name, cfg.voice_device, on_result=failed)


def _start_talk(cfg, feed, voice):
    """Push-to-talk, if a key is set and the parts are installed; otherwise say why not."""
    if not cfg.talk_key:
        return None
    from . import talk

    code = talk.key_code(cfg.talk_key)
    need = talk.missing()
    why = (f"talk_key {cfg.talk_key!r} isn't a key name I know (see talk.py)" if code is None else
           f"missing packages: {', '.join(need)} (pip install -e .[talk])" if need else
           "the speech model isn't downloaded (wows-advisor talk-setup)" if not talk.model_ready() else None)
    if why:
        print(f"Talk is off: {why}.", flush=True)
        return None
    try:
        loop = talk.Talk(talk.key_reader(code), talk.Recorder(cfg.talk_mic), talk.Recognizer(), feed.newest,
                         voice._say, on_heard=lambda heard, reply: print(f"[talk] heard: {heard!r}", flush=True))
    except Exception as exc:
        print(f"Talk is off: {exc}", flush=True)
        return None
    loop.start()
    print(f"Talk on: hold {cfg.talk_key.upper()} and ask.", flush=True)
    return loop


def cmd_talk_setup(args, cfg) -> None:
    """Install check and downloads for push-to-talk and the neural voice. Asks before each download."""
    import importlib.util

    from . import neural, talk

    need = talk.missing() + (["kokoro_onnx"] if importlib.util.find_spec("kokoro_onnx") is None else [])
    if need:
        print(f"Missing packages: {', '.join(need)}. Install them first:\n  .venv\\Scripts\\pip install -e .[talk]")
        raise SystemExit(1)
    if _battle_loaded(cfg):
        print("A battle is loaded; run talk-setup between battles (it downloads and loads models).")
        raise SystemExit(1)
    steps = [("speech model", f"faster-whisper {talk.STT_MODEL}, about 145 MB, from Hugging Face (Systran)",
              talk.model_ready, talk.download_model),
             ("neural voice", "Kokoro int8 model and voices, about 115 MB, from github.com/thewh1teagle/kokoro-onnx",
              neural.ready, neural.download)]
    for name, what, ready, fetch in steps:
        if ready():
            print(f"{name}: ready")
            continue
        if not args.yes and _ask(f"Download the {name}: {what}? [y/N] ") != "y":
            print(f"{name}: skipped")
            continue
        fetch()
        print(f"{name}: ready")
    print("Then in config.toml: voice = true, voice_engine = 'neural', talk_key = 'XBUTTON2' (or another key).")


def _ask(prompt: str) -> str:
    """A yes/no answer from the keyboard; no keyboard (run from a script) is a no."""
    try:
        return input(prompt).strip().lower()
    except EOFError:
        print()
        return ""


def _battle_loaded(cfg) -> bool:
    return (_replays_dir(cfg) / "tempArenaInfo.json").exists()


def cmd_show(args, cfg) -> None:
    path = Path(args.path) if args.path else latest_replay(_replays_dir(cfg))
    if not path:
        sys.exit("No replays found.")
    try:
        roster = load_roster(path)
    except ArenaReadError as exc:
        sys.exit(str(exc))
    layout = None
    if path.suffix.lower() == ".wowsreplay":
        from .replay import layout_from_file

        try:
            layout = layout_from_file(path)
        except (OSError, ValueError):
            pass
    print(f"[{path.name}]")
    print(_report_for(roster, layout))


def cmd_extract_samples(args, cfg) -> None:
    replays = sorted(_replays_dir(cfg).glob("*.wowsreplay"), key=lambda p: p.stat().st_mtime, reverse=True)
    SAMPLES_DIR.mkdir(exist_ok=True)
    for path in replays[: args.count]:
        out = SAMPLES_DIR / (path.stem + ".arena.json")
        out.write_text(json.dumps(read_arena_info(path), indent=1, ensure_ascii=False), encoding="utf-8")
        print(out.relative_to(SAMPLES_DIR.parent))


def cmd_setup(args, cfg) -> None:
    """The one-time steps, in order; each is skipped once done. --check only reports."""
    from . import firstrun

    steps = firstrun.run(check=args.check)
    left = [s for s in steps if s.state == "todo"]
    if not left:
        print("\nSetup is complete. Start the feed with Battle Feed.cmd or wows-advisor ui.")
    elif args.check:
        print(f"\n{len(left)} step(s) left: run wows-advisor setup to do them.")
    else:
        print(f"\n{len(left)} step(s) left: sort out what each one says, then run wows-advisor setup again.")
    if left:
        sys.exit(1)


def cmd_sync_ships(args, cfg) -> None:
    if not cfg.wg_app_id:
        sys.exit("No Wargaming application ID. Set wg_app_id in config.toml or WOWS_APP_ID.")
    registry = fetch_from_wg_api(cfg.wg_app_id, cfg.realm)
    registry.save(source=f"Wargaming Public API encyclopedia/ships ({cfg.realm})")
    print(f"Saved {len(registry)} ships to {REGISTRY_PATH.relative_to(REGISTRY_PATH.parents[1])}")


def cmd_sync_maps(args, cfg) -> None:
    if not cfg.wg_app_id:
        sys.exit("No Wargaming application ID. Set wg_app_id in config.toml or WOWS_APP_ID.")
    from .gamefiles import game_dir_from_replays
    from .maps import MAP_KNOWLEDGE_DIR, sync_maps

    game = game_dir_from_replays(_replays_dir(cfg))
    print(f"Reading map files from {game}")
    n = sync_maps(cfg.wg_app_id, cfg.realm, game, refresh=args.refresh)
    print(f"Wrote {n} map entries to {MAP_KNOWLEDGE_DIR.relative_to(MAP_KNOWLEDGE_DIR.parents[1])}; "
          "minimap images are in data/maps.")


def cmd_learn_layouts(args, cfg) -> None:
    from .gamefiles import game_dir_from_replays
    from .layouts import LAYOUT_DIR, learn_from_replays
    from .operations import OPS_DIR, is_scripted, learn, run_from_file

    replays = _replays_dir(cfg)
    print(f"Reading cap and spawn positions from {replays}")
    n = learn_from_replays(replays)
    print(f"Updated {n} map layout(s) in {LAYOUT_DIR.relative_to(LAYOUT_DIR.parents[1])}.")
    print("Reading operation and event waves")
    registry, game, ops = ShipRegistry.load(), game_dir_from_replays(replays), 0
    for path in sorted(replays.glob("*.wowsreplay"), key=lambda p: p.stat().st_mtime):
        if path.name == "temp.wowsreplay":
            continue
        try:
            if not is_scripted(load_roster(path)):
                continue
            run = run_from_file(path)
        except (ArenaReadError, OSError, ValueError) as exc:
            print(f"  {path.name}: skipped ({exc})")
            continue
        if learn(run, registry, game, key=path.name):
            ops += 1
            print(f"  {run.scenario}: {sum(1 for b in run.bots if b.team == run.enemy_team)} enemies")
    print(f"Updated {ops} operation file(s) in {OPS_DIR.relative_to(OPS_DIR.parents[1])}.")


def cmd_xo_eval(args, cfg) -> None:
    """Brief past battles with the local model, to read the XO's quality without playing.
    With --aar, also write each battle's after-action report, to tune it without playing."""
    from .advice import report_to_dict
    from .gamefiles import game_dir_from_replays
    from .debrief import analyse_file, relevant
    from .llm import XOUnavailable, brief, client_for
    from .maps import load_maps
    from .replay import layout_from_file

    replays = _replays_dir(cfg)
    if (replays / "tempArenaInfo.json").exists() and not args.force:
        sys.exit("A battle is loaded: the model would compete with the game for the GPU. Use --force to run anyway.")
    client = client_for(cfg, args.model)
    aar_client = None
    if args.aar:
        from .coach import game_running, report_model

        name = args.aar_model or report_model(client, cfg.llm_report_model) or cfg.llm_model
        if name != cfg.llm_model and game_running() is not False and not args.force:
            print(f"The game client is running: the AAR uses {cfg.llm_model}, not {name} "
                  "(close the game for the report model, or pass --force).")
            name = cfg.llm_model
        aar_client = client_for(cfg, name)
    registry, kb, maps, game = ShipRegistry.load(), load_knowledge(), load_maps(), game_dir_from_replays(replays)
    names = {i.name for i in registry.ships.values()}
    paths = [p for p in sorted(replays.glob("*.wowsreplay"), key=lambda p: p.stat().st_mtime) if p.name != "temp.wowsreplay"]
    for path in paths[-args.count:]:
        if (replays / "tempArenaInfo.json").exists() and not args.force:
            sys.exit("A battle just loaded: stopping, so the game has the GPU.")
        roster = load_roster(path)
        try:
            layout = layout_from_file(path)
        except (OSError, ValueError):
            layout = None
        battle = report_to_dict(build_report(roster, registry, kb, maps, layout, game))
        # Lessons from battles before this one only, as the live feed would have had them.
        battle["lessons"] = relevant(battle["us"]["name"], battle["enemies"], battle["started"])
        from . import roles
        from .growth import for_battle
        battle["growth"] = for_battle(battle["us"]["name"], [e["name"] for e in battle["enemies"]], battle["started"],
                                      classes={i.name: i.class_short for i in registry.ships.values()},
                                      types=roles.labels_by_name(registry, kb, roles.table(game)),
                                      enemy_types=battle.get("enemy_types"))
        for g in (battle["growth"] or {}).get("goals") or []:
            print(f"  goal: {g['text']} [{g['recent_text']}]")
        print(f"\n=== {path.name}")
        if not args.no_brief:
            try:
                xo = brief(battle, client)
            except XOUnavailable as exc:
                sys.exit(f"XO unavailable: {exc}")
            battle["xo"] = {"state": "ready", **xo}
            print(f"[{xo['model']}, {xo['seconds']} s]")
            for line in xo["briefing"]:
                print(f"  - {line}")
            for k in xo.get("keys") or []:
                print(f"  key: {k}")
            for t in xo["targets"]:
                print(f"  target {t['ship']}" + (f" ({t['type']})" if t.get("type") else "") + f": {t['why']}")
            print(f"  opening: {xo['opening']}\n  watch: {xo['watch']}\n  goal line: {xo.get('goal')}")
        if aar_client is None:
            continue
        from . import aar
        from .coach import _names_in

        try:
            record = aar.build_facts(analyse_file(path, registry, game, maps), battle, registry, game)
        except Exception as exc:
            print(f"  AAR: could not read the replay: {exc!r}")
            continue
        if args.facts:
            print(json.dumps(record["facts"], indent=1, ensure_ascii=False))
        sh = record.get("short") or {}
        print("  --- short [measured]")
        for k in ("verdict", "trouble", "drill"):
            if sh.get(k):
                print(f"  {sh[k]}")
        if args.short:
            continue
        try:
            report = aar.write_aar(record, aar_client, names | _names_in(record),
                                   context=None if aar_client.model == cfg.llm_model else aar.REPORT_CONTEXT)
        except XOUnavailable as exc:
            sys.exit(f"AAR model unavailable: {exc}")
        print(f"  --- after action [{report['model']}, {report['seconds']} s"
              + (f", {report['filled']} point(s) from the facts" if report["filled"] else "") + "]")
        for line in report["cost"]:
            print(f"  cost: {line}")
        print(f"  worked: {report['worked']}\n  xo call: {report['xo_call']}\n  lesson: {report['lesson']}")
        for c in report.get("goal_check") or []:
            print(f"  goal check: {c['text']}")
        for d in report["dropped"]:
            print(f"  dropped: {d}")


def cmd_session_report(args, cfg) -> None:
    """Write the session report for your latest night of battles (the feed does this when the game closes)."""
    from .coach import Coach, session_replays
    from .gamefiles import game_dir_from_replays

    replays = _replays_dir(cfg)
    # The report is measured, with no model: it only reads replays and after-action records.
    coach = Coach(None, None, registry_loader=ShipRegistry.load, game_dir=game_dir_from_replays(replays),
                  replays_dir=replays)
    day = None
    if args.date:
        from datetime import date

        try:
            day = date.fromisoformat(args.date)
        except ValueError:
            sys.exit(f"--date wants YYYY-MM-DD, not {args.date!r}.")
    paths = session_replays(replays, day=day)
    print(f"{len(paths)} battle(s) in the " + (f"session of {day}." if day else "latest session."))
    path = coach.write_session_report(paths)
    print(f"Wrote {path}" if path else "No battles to report on.")


def cmd_debrief(args, cfg) -> None:
    """What damaged you in recent battles, from the finished replays; adds them to your lessons."""
    from .debrief import debrief_file, remember
    from .gamefiles import game_dir_from_replays
    from .maps import load_maps

    replays = _replays_dir(cfg)
    registry, maps, game = ShipRegistry.load(), load_maps(), game_dir_from_replays(replays)
    paths = [p for p in sorted(replays.glob("*.wowsreplay"), key=lambda p: p.stat().st_mtime) if p.name != "temp.wowsreplay"]
    learned = 0
    for path in paths[-args.count:]:
        try:
            card = debrief_file(path, registry, game, maps)
        except Exception as exc:
            print(f"\n=== {path.name}\n  could not read it: {exc!r}")
            continue
        print(f"\n=== {path.name}: {card['ship']} on {card['map']}, took {card['taken']} in {card['hits']} hits")
        for line in card["lines"]:
            print(f"  {line}")
        if not args.no_learn and remember(card):
            learned += 1
    if not args.no_learn:
        print(f"\nAdded {learned} battle(s) to knowledge/lessons/.")


def cmd_kb_check(args, cfg) -> None:
    kb = load_knowledge()
    for err in kb.errors:
        print(err)
    print(f"{len(kb.entries)} valid entries, {len(kb.errors)} problem(s).")
    if kb.errors:
        sys.exit(1)


def cmd_kb_stubs(args, cfg) -> None:
    """Create stub entries for the ships seen most often in your replays."""
    registry = ShipRegistry.load()
    kb = load_knowledge()
    seen: Counter[str] = Counter()
    names: dict[str, tuple[str, str | None]] = {}
    for path in _replays_dir(cfg).glob("*.wowsreplay"):
        try:
            roster = load_roster(path)
        except ArenaReadError:
            continue
        names.setdefault(roster.our_ship_index, (roster.our_ship_label, class_from_index(roster.our_ship_index)))
        seen[roster.our_ship_index] += 1
        for v in [*roster.allies, *roster.enemies]:
            info = registry.get(v.ship_id)
            if info:
                names[info.index] = (info.name, info.class_short)
                seen[info.index] += 1
    if not registry:
        print("Registry is empty, so only your own ships are known. Run `sync-ships` for the rest.")

    KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
    made = 0
    for index, count in seen.most_common():
        if made >= args.limit:
            break
        if kb.get(index):
            continue
        name, cls = names[index]
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or index.lower()
        target = KNOWLEDGE_DIR / f"{slug}.yaml"
        if target.exists():
            continue
        target.write_text(stub_for(index, name, cls), encoding="utf-8")
        print(f"{target.relative_to(KNOWLEDGE_DIR.parents[1])}  (seen {count}x)")
        made += 1
    print(f"{made} stub(s) created.")


def cmd_kb_draft(args, cfg) -> None:
    """First-draft knowledge entries for every ship that has none (API numbers plus the wiki)."""
    if args.wiki_text:
        from . import kbdraft

        print("Fetching each drafted ship's pros and cons from the wiki, a few seconds each...")
        filled, lost = kbdraft.fill_all(KNOWLEDGE_DIR)
        print(f"Filled {filled} entries" + (f"; {lost} could not be fetched (run it again later)" if lost else "")
              + ". Restart the battle feed to use them.")
        return
    if args.game:
        filled = _fill_from_game(cfg)
        print(f"Filled {filled} ships that have no wiki page, from the game's files and their numbers.")
        return
    if not cfg.wg_app_id:
        sys.exit("No Wargaming application ID. Set wg_app_id in config.toml or WOWS_APP_ID.")
    from . import kbdraft

    registry = ShipRegistry.load()
    lo, _, hi = (args.tiers or "1-11").partition("-")
    todo = kbdraft.missing(registry, KNOWLEDGE_DIR, range(int(lo), int(hi or lo) + 1))
    if args.limit:
        todo = todo[:args.limit]
    if not todo:
        print("Every ship in the registry has an entry. (Run sync-ships after a patch to pick up new ships.)")
        return
    print(f"Drafting {len(todo)} ship(s) without an entry: Wargaming API and the wiki, a few seconds each...")
    written = kbdraft.draft(kbdraft.Api(cfg.wg_app_id, cfg.realm), todo, KNOWLEDGE_DIR)
    filled = _fill_from_game(cfg) if cfg.replays_dir and cfg.replays_dir.is_dir() else 0
    print(f"Wrote {len(written)} entries to {KNOWLEDGE_DIR.relative_to(KNOWLEDGE_DIR.parents[1])}"
          + (f" ({filled} with no wiki page, filled from the game's files)" if filled else "")
          + ". Restart the battle feed to use them.")


def _fill_from_game(cfg) -> int:
    """Ships with no wiki page: consumables from the game's files, pros and cons from their numbers."""
    from .gamedata import fill_all
    from .gamefiles import game_dir_from_replays

    return fill_all(game_dir_from_replays(_replays_dir(cfg)))


def cmd_model_check(args, cfg) -> None:
    """Run your models over sample battles and say whether they're good enough; suggest a preset."""
    from . import modelcheck, presets
    from .coach import game_running, report_model
    from .llm import XOUnavailable, client_for

    gpu = presets.gpu_memory_gb()
    pick = presets.recommend(gpu[1] if gpu else None)
    print(f"Graphics card: {f'{gpu[0]}, {gpu[1]} GB' if gpu else 'unknown (no nvidia-smi)'}")
    print(f"Suggested preset: {pick.name}. {pick.why}")
    print("  " + presets.toml(pick.settings).replace(chr(10), chr(10) + "  "))
    if args.presets:
        for p in presets.PRESETS:
            print(f"\n{p.name} ({p.min_gb}+ GB): {p.why}\n  " + presets.toml(p.settings).replace(chr(10), chr(10) + "  "))
        return
    if not cfg.llm_enabled:
        print("\nThe XO is off (llm_enabled = false): nothing to check.")
        return
    replays = _replays_dir(cfg)
    if (replays / "tempArenaInfo.json").exists() and not args.force:
        sys.exit("A battle is loaded: the model would compete with the game for the GPU. Use --force to run anyway.")
    battles = modelcheck.samples()
    registry, kb = modelcheck.load()
    print(f"\nModel server: {cfg.llm_provider} at {cfg.llm_url}")
    results = []
    if cfg.llm_briefing and not args.report_only:
        client = client_for(cfg, args.model)
        try:
            client.check()
        except XOUnavailable as exc:
            sys.exit(f"Briefing model: {exc}")
        print(f"\nBriefing model {client.model}, during play ({args.battles} battles):")
        results.append(modelcheck.check_briefing(client, modelcheck.briefing_battles(battles, args.battles),
                                                 registry, kb))
    if cfg.coaching != "short" and not args.briefing_only:
        small = client_for(cfg)
        name = args.report_model or report_model(small, cfg.llm_report_model) or cfg.llm_model
        if name != cfg.llm_model and game_running() and not args.force:
            sys.exit(f"The game is running: close it to check the report model {name} (it runs once the game "
                     "is closed), or pass --briefing-only.")
        client = client_for(cfg, name)
        try:
            client.check()
        except XOUnavailable as exc:
            sys.exit(f"Report model: {exc}")
        n = max(1, args.battles - 1)
        print(f"\nReport model {client.model}, once the game is closed ({n} battles):")
        from . import aar

        results.append(modelcheck.check_report(client, modelcheck.report_battles(battles, n), registry,
                                               context=None if name == cfg.llm_model else aar.REPORT_CONTEXT))
    print()
    for r in results:
        print(f"{r.job.capitalize()} model {r.model}: {r.verdict}.")
    if any(not r.good for r in results):
        sys.exit(1)


def cmd_voice_test(args, cfg) -> None:
    """Speak one line the way the feed does, and say where it went: for when the voice goes quiet."""
    import threading

    from .voice import LOG_PATH, Speaker

    device = cfg.voice_device if args.device is None else args.device
    done, result = threading.Event(), {}

    def heard(status: str, where: str, line: str) -> None:
        result.update(status=status, where=where)
        done.set()

    speaker = Speaker(cfg.voice_volume, cfg.voice_rate, cfg.voice_name, device, on_result=heard)
    found = speaker.outputs()
    print("Voices:")
    for v in found["voices"]:
        print(f"  {v}")
    print("Output devices:")
    for o in found["outputs"]:
        print(f"  {o}")
    print(f"Windows' default now: {found['default']}")
    print(f"voice_device: {device!r}" + ("" if device else " (each line goes to Windows' default at that moment)"))
    if not cfg.voice:
        print("Note: voice is off in config.toml (voice = true turns it on for the feed).")
    if args.list:
        return
    if (_replays_dir(cfg) / "tempArenaInfo.json").exists() and not args.force:
        sys.exit("A battle is loaded: not speaking over it (pass --force).")
    speaker.say(args.text)
    if not done.wait(30):
        print("No answer from the speech process in 30 s.")
    elif result["status"] == "said":
        print(f"Said \"{args.text}\" on {result['where']}.")
    else:
        print(f"Speech failed: {result['where']}")
    speaker.stop()
    print(f"Every callout is logged in {LOG_PATH}")


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="wows-advisor", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("setup", help="the one-time setup steps, in order; each is skipped once done")
    p.add_argument("--check", action="store_true", help="only say what's done and what's left")
    sub.add_parser("watch", help="watch for battles and print advice as each one loads")
    p = sub.add_parser("ui", help="open the battle feed window (for a second monitor)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--recent", type=int, default=1, help="past battles to show at start (default 1)")
    p.add_argument("--no-window", action="store_true", help="don't open a window; just serve the feed")
    p.add_argument("--replays-dir", help="watch this folder instead of the game's")
    p.add_argument("--no-xo", action="store_true", help="don't ask the local model for briefings")
    p.add_argument("--voice", action="store_true", help="spoken callouts, even if config.toml has voice off")
    p = sub.add_parser("show", help="print advice for a tempArenaInfo.json or .wowsreplay (default: latest replay)")
    p.add_argument("path", nargs="?")
    p = sub.add_parser("extract-samples", help="save arena JSON from recent replays into samples/")
    p.add_argument("--count", type=int, default=5)
    sub.add_parser("sync-ships", help="download the ship registry from the Wargaming API")
    p = sub.add_parser("sync-maps", help="build map entries from the game files, Wargaming API and wiki")
    p.add_argument("--refresh", action="store_true", help="rewrite auto-generated entries (hand-edited ones are kept)")
    sub.add_parser("learn-layouts", help="learn caps and spawns per map, and operation waves, from your replays")
    p = sub.add_parser("xo-eval", help="run the XO briefing (local model) over recent replays")
    p.add_argument("--count", type=int, default=3)
    p.add_argument("--model", help="Ollama model to try (default: llm_model from config)")
    p.add_argument("--force", action="store_true", help="run even while a battle is loaded")
    p.add_argument("--aar", action="store_true", help="also write each battle's after-action report")
    p.add_argument("--aar-model", help="model for the AAR (default: the report model; llm_model while the game runs)")
    p.add_argument("--no-brief", action="store_true", help="skip the pre-battle briefing (the AAR then has no XO call)")
    p.add_argument("--facts", action="store_true", help="print the facts the AAR is written from")
    p.add_argument("--short", action="store_true", help="with --aar: only the short, measured report (no model)")
    p = sub.add_parser("session-report", help="write the session report for your latest night of battles")
    p.add_argument("--date", help="the night to report on, YYYY-MM-DD (default: the latest)")
    p = sub.add_parser("debrief", help="what damaged you in recent battles; adds them to your per-ship lessons")
    p.add_argument("--count", type=int, default=5)
    p.add_argument("--no-learn", action="store_true", help="print only; don't add to knowledge/lessons/")
    sub.add_parser("kb-check", help="validate knowledge/ships/*.yaml")
    p = sub.add_parser("kb-stubs", help="create stub entries for the ships you meet most")
    p.add_argument("--limit", type=int, default=10)
    p = sub.add_parser("kb-draft", help="draft entries for ships that have none (API numbers plus the wiki)")
    p.add_argument("--tiers", help="only these tiers, e.g. 1-5 or 11 (default: all)")
    p.add_argument("--limit", type=int, help="draft at most this many")
    p.add_argument("--game", action="store_true",
                   help="fill ships that have no wiki page from the game's files (consumables) and their numbers")
    p.add_argument("--wiki-text", action="store_true",
                   help="fill in the drafts' gimmick and weaknesses from the wiki (a fresh public clone has none)")
    p = sub.add_parser("model-check", help="run your models over sample battles and say whether they're good enough")
    p.add_argument("--model", help="briefing model to try (default: llm_model from config)")
    p.add_argument("--report-model", help="report model to try (default: llm_report_model from config)")
    p.add_argument("--battles", type=int, default=4, help="how many sample battles to brief (default 4)")
    p.add_argument("--briefing-only", action="store_true", help="check only the briefing model")
    p.add_argument("--report-only", action="store_true", help="check only the report model")
    p.add_argument("--presets", action="store_true", help="only list the model presets by graphics-card memory")
    p.add_argument("--force", action="store_true", help="run even while a battle is loaded or the game runs")
    p = sub.add_parser("talk-setup", help="check and download what push-to-talk and the neural voice need")
    p.add_argument("--yes", action="store_true", help="download without asking")
    p = sub.add_parser("voice-test", help="speak a test line, and list the voices and output devices")
    p.add_argument("--device", help="part of an output device's name (default: voice_device from config)")
    p.add_argument("--list", action="store_true", help="only list the voices and output devices")
    p.add_argument("--text", default="XO online. Voice check.", help="what to say")
    p.add_argument("--force", action="store_true", help="speak even while a battle is loaded")

    args = parser.parse_args(argv)
    cfg = load_config()
    {
        "setup": cmd_setup,
        "watch": cmd_watch,
        "ui": cmd_ui,
        "show": cmd_show,
        "extract-samples": cmd_extract_samples,
        "sync-ships": cmd_sync_ships,
        "sync-maps": cmd_sync_maps,
        "learn-layouts": cmd_learn_layouts,
        "debrief": cmd_debrief,
        "xo-eval": cmd_xo_eval,
        "session-report": cmd_session_report,
        "kb-check": cmd_kb_check,
        "kb-stubs": cmd_kb_stubs,
        "kb-draft": cmd_kb_draft,
        "talk-setup": cmd_talk_setup,
        "voice-test": cmd_voice_test,
        "model-check": cmd_model_check,
    }[args.command](args, cfg)
