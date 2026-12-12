from wows_advisor import presets
from wows_advisor.config import load_config


def test_the_biggest_preset_the_card_holds():
    assert presets.recommend(None).name == "measured only"
    assert presets.recommend(6).name == "measured only"
    assert presets.recommend(8).settings["llm_briefing"] is False
    assert presets.recommend(16).settings["llm_report_model"] == "gpt-oss:20b"
    assert presets.recommend(48).settings["llm_report_model"] == "gemma4:26b"


def test_every_preset_is_a_valid_config(tmp_path):
    for p in presets.PRESETS:
        cfg = tmp_path / "config.toml"
        cfg.write_text(presets.toml(p.settings) + "\n", encoding="utf-8")
        c = load_config(cfg)
        for k, v in p.settings.items():
            assert getattr(c, k) == v, (p.name, k)
