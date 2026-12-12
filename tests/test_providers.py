import json
import urllib.error

import pytest

from wows_advisor import llm
from wows_advisor.config import load_config


def test_config_picks_the_provider_and_its_default_url(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text("llm_provider = 'openai'\nllm_model = 'qwen3-8b'\n", encoding="utf-8")
    c = load_config(cfg)
    assert c.llm_provider == "openai" and c.llm_url == "http://127.0.0.1:1234/v1"
    client = llm.client_for(c)
    assert isinstance(client, llm.OpenAIClient) and client.model == "qwen3-8b"
    assert isinstance(llm.client_for(load_config(tmp_path / "none.toml")), llm.OllamaClient)


def test_battle_facts_stay_on_this_pc_unless_allowed():
    with pytest.raises(ValueError, match="llm_allow_remote"):
        llm.OpenAIClient("m", "https://api.example.com/v1")
    assert llm.OpenAIClient("m", "https://api.example.com/v1", "key", allow_remote=True).api_key == "key"
    with pytest.raises(ValueError):
        llm.OllamaClient("m", "http://192.168.1.5:11434")


class Server(llm.OpenAIClient):
    """An OpenAI-compatible server in memory: answers, or refuses JSON schemas like some do."""

    def __init__(self, reply, schema_ok=True, finish="stop"):
        super().__init__("m")
        self.reply, self.schema_ok, self.finish, self.bodies = reply, schema_ok, finish, []

    def _call(self, path, body=None, timeout=2):
        if path == "/models":
            return {"data": [{"id": "m"}]}
        self.bodies.append(json.loads(json.dumps(body)))
        if body["response_format"]["type"] == "json_schema" and not self.schema_ok:
            raise urllib.error.HTTPError(path, 400, "no schema", {}, None)
        return {"choices": [{"message": {"content": self.reply}, "finish_reason": self.finish}]}


def test_openai_client_asks_for_the_schema_and_reads_the_answer():
    s = Server('{"briefing": ["a"]}')
    s.check()
    assert s.chat("sys", "user", {"type": "object"}, think="low") == {"briefing": ["a"]}
    assert s.bodies[0]["response_format"]["json_schema"]["schema"] == {"type": "object"}
    assert s.bodies[0]["reasoning_effort"] == "low"


def test_openai_client_falls_back_to_a_json_object_with_the_schema_in_the_prompt():
    s = Server('Here you go: ```{"briefing": ["b"]}```', schema_ok=False)
    assert s.chat("sys", "user", {"type": "object"}) == {"briefing": ["b"]}
    assert s.bodies[1]["response_format"] == {"type": "json_object"}
    assert "JSON schema" in s.bodies[1]["messages"][0]["content"]


def test_openai_client_reports_a_cut_off_answer_and_a_missing_model():
    with pytest.raises(llm.XOUnavailable, match="ran out of context"):
        Server('{"briefing": [', finish="length").chat("s", "u", {})
    s = Server("{}")
    s.model = "other"
    with pytest.raises(llm.XOUnavailable, match="isn't offered"):
        s.check()
