from pathlib import Path

import pytest

from wows_advisor import config, firstrun, layouts, llm, maps, registry

ROOT = Path(__file__).parents[1]
APP_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    """A clone with nothing set up: no config.toml, no data, no learned layouts, no model server."""
    (tmp_path / "config.example.toml").write_text(
        (ROOT / "config.example.toml").read_text(encoding="utf-8"), encoding="utf-8")
    ships = tmp_path / "knowledge" / "ships"
    ships.mkdir(parents=True)
    for var in ("WOWS_APP_ID", "WOWS_REPLAYS_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.setattr(config, "detect_replays_dir", lambda: None)
    monkeypatch.setattr(firstrun, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(firstrun, "KNOWLEDGE_DIR", ships)
    monkeypatch.setattr(registry, "REGISTRY_PATH", tmp_path / "data" / "ships.json")
    monkeypatch.setattr(maps, "MAP_IMAGE_DIR", tmp_path / "data" / "maps")
    monkeypatch.setattr(layouts, "LAYOUT_DIR", tmp_path / "knowledge" / "layouts")

    class NoServer:
        model = "gemma4:e4b"

        def check(self):
            raise llm.XOUnavailable("Ollama isn't running")

    def no_api(app_id, realm):
        raise RuntimeError("Wargaming API error: INVALID_APPLICATION_ID")

    monkeypatch.setattr(registry, "fetch_from_wg_api", no_api)  # never the network in a test
    monkeypatch.setattr(llm, "client_for", lambda cfg, model=None: NoServer())
    return tmp_path


def states(steps):
    return {s.name: s.state for s in steps}


def test_check_only_reports_and_writes_nothing(fresh):
    steps = firstrun.run(check=True, ask=lambda: pytest.fail("--check must not ask"), log=lambda *a: None)
    s = states(steps)
    assert s["config.toml"] == s["Wargaming application ID"] == s["Ship registry"] == "todo"
    assert s["XO model"] == "optional"
    assert not (fresh / "config.toml").exists()


def test_setup_copies_the_config_and_saves_the_typed_app_id(fresh):
    steps = firstrun.run(ask=lambda: APP_ID, log=lambda *a: None)
    s = states(steps)
    assert s["config.toml"] == "did" and s["Wargaming application ID"] == "did"
    text = (fresh / "config.toml").read_text(encoding="utf-8")
    assert f"\nwg_app_id = '{APP_ID}'\n" in text and "# wg_app_id" not in text
    assert config.load_config(fresh / "config.toml").wg_app_id == APP_ID
    # The API refused the ID: said plainly, and the rest still ran.
    assert s["Ship registry"] == "todo" and "INVALID_APPLICATION_ID" in steps[3].note
    # No replays folder: the maps wait for it, and say so.
    assert s["Replays folder"] == "todo" and s["Maps and minimaps"] == "todo"


def test_only_an_app_id_shaped_value_is_written(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("realm = 'na'\n", encoding="utf-8")
    with pytest.raises(ValueError):
        firstrun.write_app_id(path, "abc'\nllm_allow_remote = true\n#")
    firstrun.write_app_id(path, APP_ID)
    assert path.read_text(encoding="utf-8") == f"realm = 'na'\nwg_app_id = '{APP_ID}'\n"


def test_nothing_runs_while_a_battle_is_loaded(fresh, monkeypatch):
    replays = fresh / "replays"
    replays.mkdir()
    (replays / "tempArenaInfo.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("WOWS_REPLAYS_DIR", str(replays))
    lines = []
    steps = firstrun.run(ask=lambda: None, log=lines.append)
    assert "Ship registry" not in states(steps)
    assert states(steps)["The rest"] == "todo"  # so setup never calls itself complete mid-battle
    assert any("battle is loaded" in line for line in lines)


def test_the_last_line_says_what_to_run(fresh, capsys):
    from wows_advisor import cli

    with pytest.raises(SystemExit):
        cli.main(["setup", "--check"])
    assert capsys.readouterr().out.rstrip().endswith("step(s) left: run wows-advisor setup to do them.")
