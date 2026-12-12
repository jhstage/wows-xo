import pytest

from wows_advisor.llm import OllamaClient, XOUnavailable, battle_facts, brief

BATTLE = {
    "mode": "Co-op", "map": "16_OC_bees_to_honey", "ally_mix": "4 BB", "flags": ["Watch first: Akatsuki"],
    "us": {"name": "Ipiranga", "cls": "BB", "tier": 8, "kb": {"gun_range_km": 18.7, "concealment_km": 11.9,
                                                                "consumables": [{"name": "repair"}]}},
    "map_info": {"name": "Hotspot", "mode": "Domination, 2 caps", "notes": [{"text": "You start S."}]},
    "enemies": [{"name": "Akatsuki", "cls": "DD", "tier": 7, "threat": 2, "kb": None, "expected": None,
                 "all_facts": [{"text": "Sees you first: you're spotted at ~11.9 km, it only at ~6.3 km"}]}],
}


class FakeClient(OllamaClient):
    def __init__(self, answer, needs=("Akatsuki", "11.9")):
        super().__init__()
        self.answer = answer
        self.needs = needs

    def check(self):
        pass

    def chat(self, system, user, schema, timeout=0):
        assert all(n in user for n in self.needs)  # the model gets the feed's facts
        return self.answer


def test_xo_only_names_ships_in_the_battle():
    xo = brief(BATTLE, FakeClient({
        "briefing": ["Akatsuki spots you first at 11.9 km.", "Hold 12 km " + "word " * 40],
        "targets": [{"ship": "akatsuki", "why": "torps"}, {"ship": "Yamato", "why": "made up"}],
        "opening": "Hold B.", "watch": "Torpedoes.",
    }))
    assert [t["ship"] for t in xo["targets"]] == ["Akatsuki"]
    assert len(xo["briefing"][1].split()) <= 21  # cut to a glance


def test_xo_refuses_empty_answers_and_remote_hosts():
    with pytest.raises(XOUnavailable):
        brief(BATTLE, FakeClient({"briefing": [], "targets": [], "opening": "", "watch": ""}))
    with pytest.raises(ValueError):
        OllamaClient(url="http://192.168.1.5:11434")


def test_battle_facts_carry_operation_waves():
    b = dict(BATTLE, operation={"name": "Raptor Rescue", "goal": "Escort.", "friendly": ["Raptor"], "runs": 2,
                                "waves": [{"contact_s": 95, "count": 3, "where": "W 13 km"}]})
    facts = battle_facts(b)
    assert facts["operation"]["waves"] == ["1:35: 3 ship(s), W 13 km of our spawn"]
    assert facts["enemies"][0]["facts_vs_us"][0].startswith("Sees you first")


# A cruiser against a Lion that overmatches its bow and a Z-46 whose HE pens its ends, with the
# destroyer scored higher: the XO once called the HE "the danger most likely to sink us".
CRUISER = {
    "mode": "Random", "map": "41_Conquest", "ally_mix": "", "flags": [],
    "us": {"name": "Takahashi", "cls": "CA", "tier": 10, "kb": {"gun_range_km": 16.5}},
    "map_info": {"name": "Conquest", "mode": "Domination, 3 caps", "notes": [],
                 "layout": {"caps": [{"letter": "A", "owner": "us"}, {"letter": "B", "owner": None},
                                     {"letter": "C", "owner": "them"}]}},
    "lessons": ["In your last 3 battles in Takahashi: BB AP did 40% of the damage you took."],
    "enemies": [
        {"name": "Z-46", "cls": "DD", "tier": 10, "threat": 3, "kb": {"shells": ["HE"]}, "all_facts": [
            {"text": "Its HE (32 mm pen) gets through your 25 mm ends, every 3 s", "short": "HE pens your ends (32 vs 25 mm, 3 s)",
             "kind": "danger", "cat": "he"},
            {"text": "Sees you first", "short": "Sees you first (11 vs 6 km)", "kind": "danger", "cat": "spotting"}]},
        {"name": "Lion", "cls": "BB", "tier": 10, "threat": 2, "kb": {"shells": ["AP", "HE"]}, "all_facts": [
            {"text": "Its 419 mm AP overmatches your 25 mm bow: angling won't bounce it",
             "short": "Overmatches your bow (419 mm)", "kind": "danger", "cat": "ap_bow"}]},
        {"name": "Shimakaze", "cls": "DD", "tier": 10, "threat": 2, "kb": None, "all_facts": [
            {"text": "Can torp you unspotted", "short": "Stealth torps 20 km", "kind": "danger", "cat": "torps"}]},
    ],
}


def test_ranking_puts_what_sinks_a_cruiser_first():
    from wows_advisor.llm import what_sinks_us
    ranked = what_sinks_us("CA", CRUISER["enemies"])
    assert [d["danger"] for d in ranked] == ["BB AP into your broadside", "Torpedoes", "HE/SAP through your ends",
                                             "Spotted first"]
    assert ranked[0]["ships"] == ["Lion: Overmatches your bow (419 mm)"]
    assert ranked[1]["ships"] == ["Shimakaze: Stealth torps 20 km"]


def test_ranking_for_a_battleship_puts_torpedoes_first():
    from wows_advisor.llm import what_sinks_us
    ranked = what_sinks_us("BB", CRUISER["enemies"])
    assert [d["danger"] for d in ranked][:2] == ["Torpedoes", "BB AP"]
    assert what_sinks_us(None, CRUISER["enemies"])[0] == {"danger": "Highest threat to us",
                                                          "ships": ["Z-46", "Lion", "Shimakaze"]}


def test_facts_carry_ranking_caps_regions_and_lessons():
    facts = battle_facts(CRUISER)
    assert facts["what_sinks_us"][0]["danger"] == "BB AP into your broadside"
    assert facts["caps"] == ["A (our home cap)", "B (neutral)", "C (their home cap)"]
    assert "NW" in facts["regions"] and facts["lessons"][0].startswith("In your last 3 battles")
    no_layout = dict(CRUISER, map_info={"name": "Conquest", "notes": []})
    assert battle_facts(no_layout)["caps"] == []  # unknown until the battle starts: name no caps
    assert "caps" not in battle_facts(dict(BATTLE, operation={"name": "Op", "waves": []}))


def test_xo_drops_places_and_claims_not_in_the_facts():
    from wows_advisor.llm import bad_references
    xo = brief(CRUISER, FakeClient({
        "briefing": ["Lion's 419 mm AP overmatches our bow.", "Push toward our D 16 cap.",
                     "Take B cap early; A is 6 km behind.", "Manage the waves from the north."],
        "targets": [{"ship": "Lion", "why": "Overmatches us, sits near caps D and C."}],
        "opening": "Hold B cap with the team, then push toward caps D and E.",
        "watch": "Z-46's HE is the danger most likely to sink us.",
    }, needs=("Lion", "419")))
    assert xo["briefing"] == ["Lion's 419 mm AP overmatches our bow.", "Take B cap early; A is 6 km behind."]
    assert xo["targets"] == [{"ship": "Lion", "why": ""}]  # too little left once the made-up caps go
    assert xo["opening"] == "Hold B cap with the team."
    # The watch is about the top danger, whatever the model weighed.
    assert xo["watch"] == "BB AP into your broadside: Lion, overmatches your bow (419 mm)."
    assert bad_references("Forrest Sherman's SAP shreds us.", {"enemies": [
        {"name": "Forrest Sherman", "all_facts": [], "kb": {"shells": ["HE"]}}]}) == ["Forrest Sherman SAP"]
    assert bad_references("Z-46's HE pens our ends.", CRUISER) == []
    assert bad_references("Deny the area near C and NE caps.", CRUISER) == ["NE caps"]
    assert bad_references("Hold C, then flank through NE.", CRUISER) == []


def test_xo_keeps_a_watch_on_the_top_danger():
    xo = brief(CRUISER, FakeClient({
        "briefing": ["Angle against Lion."], "targets": [], "opening": "Hold B.",
        "watch": "Lion's 419 mm AP will citadel you if you show broadside.",
    }, needs=("Lion",)))
    assert xo["watch"] == "Lion's 419 mm AP will citadel you if you show broadside."


def test_an_answer_cut_off_by_the_context_says_so():
    """8 Dec: a night of facts plus gpt-oss's reasoning ran past 8k tokens, and the report read 'not valid JSON'."""
    client = OllamaClient()
    sent = {}

    def call(path, body, timeout=0):
        sent.update(body)
        return {"message": {"content": '{"trends": [{"ship": "Takah'}, "done_reason": "length"}

    client._call = call
    with pytest.raises(XOUnavailable, match=r"ran out of context \(24576 tokens\)"):
        client.chat("system", "user", {}, context=24576)
    assert sent["options"]["num_ctx"] == 24576


def test_a_first_run_briefing_gets_the_pattern_as_shares():
    b = dict(BATTLE, operation={"name": "Op", "runs": 0, "waves": [],
                                "likely": {"classes": {"CA": 50, "DD": 38}, "types": {"gunboat destroyer": 4}}})
    op = battle_facts(b)["operation"]
    assert "First run" in op["note"]
    assert op["other_operations_at_this_tier_sent"] == "50% cruisers, 38% destroyers, most often gunboat destroyer"
