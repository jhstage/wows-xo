from types import SimpleNamespace as NS

import yaml

from wows_advisor import gamedata

DRAFT = '''# Auto-generated first draft (2026-12-06). Numbers: Wargaming API, top configuration, game 15.11;
# base values without camouflage, skills or upgrades.
# No wiki page found; numbers only.
# threat ratings are rule-based estimates from class, torpedoes, radar/hydro and guns: adjust from experience.
ship: PXSC999
name: "Testcruiser"
class: CA

verified:
  patch: "15.11"
  date: 2026-12-06
  source: api

firepower:
  main_caliber_mm: 152
  shells: [AP, HE]
  reload_s: 5.0
  range_km: 14.0

concealment:
  surface_km: 9.5
  air_km: 6

threat:
  DD: 2
  CA: 2
  BB: 2
  CV: 1
  SS: 1
counters:
  - "Spotted at 9.5 km by ships (base)"
'''
RADAR = {"name": "radar", "range_km": 10, "duration_s": 35, "notes": "Surveillance Radar: 10 km, 3 charges"}


def peer(conceal, rng, reload):
    return {"class": "CA", "concealment": {"surface_km": conceal},
            "firepower": {"range_km": rng, "reload_s": reload, "main_caliber_mm": 152}}


PEERS = [peer(10 + i * 0.2, 15 + i * 0.2, 8 + i * 0.1) for i in range(9)]  # all spot later, all reload slower


def test_a_numbers_only_draft_gets_ranked_pros_cons_and_its_consumables():
    out = gamedata.fill_entry(DRAFT, [RADAR], 8, PEERS)
    data = yaml.safe_load(out)
    assert data["verified"]["source"] == "game" and gamedata.FILLED.splitlines()[0] in out
    assert data["consumables"][0]["range_km"] == 10
    # Best concealment and reload of 10 tier VIII cruisers, and the radar: said as coming from the numbers.
    assert data["gimmick"].startswith("From its numbers: spotted at 9.5 km: best of 10 tier VIII cruisers")
    assert "Surveillance Radar 10 km" in data["gimmick"]
    # Shortest range of the ten, and no Repair Party: the weaknesses.
    assert "gun range 14 km: worst of 10 tier VIII cruisers" in data["weaknesses"]
    assert any(w.startswith("No Repair Party") for w in data["weaknesses"])
    assert data["threat"]["DD"] == 3  # radar raises the threat to destroyers
    assert data["counters"][0].startswith("Radar 10 km")
    assert gamedata.fill_entry(out, [RADAR], 8, PEERS) == out  # filled once only


def test_too_few_peers_means_no_ranking():
    good, bad = gamedata.standouts(yaml.safe_load(DRAFT), "CA", 8, PEERS[:2])
    assert good == [] and bad == []


def test_consumables_come_from_game_params(monkeypatch, tmp_path):
    def ability(ctype, **logic):
        return NS(typeinfo=NS(type="Ability"), name=None,
                  V=NS(consumableType=ctype, numConsumables=3, workTime=35.0, reloadTime=120.0, logic=NS(**logic)))

    gp = {
        "PCY020_RLSSearchPremium": ability("rls", distShip=333.33),
        "PCY016_SonarSearchPremium": ability("sonar", distShip=166.6666, distTorpedo=116.6666),
        "PCY009_CrashCrewPremium": ability("crashCrew"),
        "ship": NS(typeinfo=NS(type="Ship"), index="PXSC999", ShipAbilities=NS(
            AbilitySlot0=NS(slot=0, abils=[("PCY009_CrashCrewPremium", "V")]),
            AbilitySlot2=NS(slot=2, abils=[("PCY020_RLSSearchPremium", "V"), ("PCY016_SonarSearchPremium", "V")]))),
    }
    for key, item in gp.items():
        if item.typeinfo.type == "Ability":
            item.name = key
    monkeypatch.setattr("wows_advisor.debrief.game_params", lambda game_dir: gp)
    monkeypatch.setattr("wows_advisor.operations._catalog",
                        lambda game_dir: {"IDS_DOCK_CONSUME_TITLE_PCY020_RLSSEARCHPREMIUM": "Surveillance Radar"})
    cons = gamedata.ship_consumables(tmp_path)["PXSC999"]
    assert [c["name"] for c in cons] == ["radar", "hydro"]  # damage control left out: every ship has it
    assert cons[0]["range_km"] == 10 and cons[1]["range_km"] == 5
    assert cons[0]["notes"] == ("Surveillance Radar: 10 km, 3 charges, 35s action, 120s cooldown "
                                "(or SonarSearchPremium in the same slot)")
    assert "torpedoes at 3.5 km" in cons[1]["notes"]
