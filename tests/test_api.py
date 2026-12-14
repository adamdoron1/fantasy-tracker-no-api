"""Smoke tests of the FastAPI layer (ftna.main): routes, request validation, response shapes and error mapping.

The services / stattracker / watch / crawl functions each endpoint calls are replaced by recorders, so these
tests check what the API passes in and hands back, not the logic behind it.
"""
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ftna import headshots, main, services, stattracker, store, watch
from ftna.config import ROOT
from ftna.crawl import CrawlState, Job, crawl

LEAGUE = "1234"


@pytest.fixture(autouse=True)
def quiet_watch_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """main starts the watchers' background loop on import; keep it from touching the patched functions."""
    monkeypatch.setattr(watch, "_tick", lambda: None)


@pytest.fixture
def client() -> TestClient:
    # The app maps exceptions to JSON itself; let the test see those responses instead of the raise.
    return TestClient(main.app, raise_server_exceptions=False)


@pytest.fixture
def fresh_crawl(monkeypatch: pytest.MonkeyPatch) -> CrawlState:
    status = CrawlState(state="running", pages_total=3)
    monkeypatch.setattr(crawl, "status", status)
    return status


def recorder(monkeypatch: pytest.MonkeyPatch, target: object, name: str, result: object = None) -> list[tuple]:
    """Replace target.name with a function that records its arguments and returns ``result``."""
    calls: list[tuple] = []

    def fake(*args, **kwargs):
        calls.append(args + tuple(kwargs.items()))
        return result(*args, **kwargs) if callable(result) else result

    monkeypatch.setattr(target, name, fake)
    return calls


def seed_league(**extra) -> dict:
    league = {"league_id": LEAGUE, "name": "Test league", "scoring_type": "roto", "my_team_id": "3",
              "fetched_at": "2026-11-20T10:00:00", "teams": {"3": {"name": "Mine"}, "4": {"name": "Theirs"}},
              **extra}
    store.save_league(league)
    return league


def raises(exc: Exception) -> Callable:
    def boom(*args, **kwargs):
        raise exc
    return boom


# --- errors ----------------------------------------------------------------------------

@pytest.mark.parametrize(("exc", "status", "message"), [
    (KeyError("League 9 hasn't been refreshed"), 404, "League 9 hasn't been refreshed"),
    (ValueError("bad span"), 400, "bad span"),
    (RuntimeError("kaput"), 500, "kaput"),
])
def test_exceptions_become_json_errors(client, monkeypatch, exc, status, message):
    monkeypatch.setattr(services, "standings", raises(exc))
    r = client.get(f"/api/league/{LEAGUE}/standings")
    assert r.status_code == status
    assert r.json() == {"error": message}


# --- leagues -----------------------------------------------------------------------------

def test_leagues_lists_saved_leagues(client):
    assert client.get("/api/leagues").json() == []
    seed_league()
    [lg] = client.get("/api/leagues").json()
    assert lg["id"] == LEAGUE and lg["my_team"] == "Mine" and lg["num_teams"] == 2
    assert set(lg) == {"id", "name", "scoring_type", "my_team", "my_team_id", "num_teams", "fetched_at", "warnings"}


# --- crawl ----------------------------------------------------------------------------------

def test_crawl_start_passes_one_lineup_as_a_list(client, monkeypatch, fresh_crawl):
    calls = recorder(monkeypatch, crawl, "start", None)
    r = client.post("/api/crawl/start", json={"leagues": [LEAGUE], "history": False,
                                               "lineup": {"league_id": LEAGUE, "team_id": "3"}})
    assert r.status_code == 200
    assert r.json() == {"job": None, "status": {**fresh_crawl.__dict__}}
    [(leagues, history, lineups, backfill)] = calls
    assert (leagues, history, backfill) == ([LEAGUE], False, None)
    assert lineups == [{"league_id": LEAGUE, "team_id": "3", "date": None, "moves": {}, "watch": None}]


def test_crawl_start_defaults_and_backfill(client, monkeypatch, fresh_crawl):
    calls = recorder(monkeypatch, crawl, "start", Job(id=7, url="https://x", kind="home"))
    r = client.post("/api/crawl/start", json={"backfill": {"start": "2026-11-01"}})
    assert r.json()["job"]["id"] == 7 and r.json()["job"]["kind"] == "home"
    assert calls == [(None, True, None, {"start": "2026-11-01", "end": None})]


@pytest.mark.parametrize("body", [
    {"leagues": "1234"},  # not a list
    {"lineup": {"league_id": LEAGUE}},  # team_id missing
    {"lineups": [{"league_id": LEAGUE, "team_id": "3", "moves": {"p1": 5}}]},  # a slot must be a string
])
def test_crawl_start_rejects_bad_bodies(client, monkeypatch, body):
    calls = recorder(monkeypatch, crawl, "start", None)
    assert client.post("/api/crawl/start", json=body).status_code == 422
    assert calls == []


def test_crawl_next_hands_out_a_job(client, monkeypatch, fresh_crawl):
    recorder(monkeypatch, crawl, "next", Job(id=2, url="https://basketball.fantasysports.yahoo.com/nba/1234",
                                              kind="standings", league_id=LEAGUE))
    body = client.post("/api/crawl/next").json()
    assert body["job"]["url"].endswith("/1234") and body["job"]["league_id"] == LEAGUE
    assert body["status"]["state"] == "running"


def test_crawl_result_forwards_the_page(client, monkeypatch, fresh_crawl):
    calls = recorder(monkeypatch, crawl, "submit", None)
    page = {"id": 5, "status": 200, "final_url": "https://y", "html": "<html></html>"}
    assert client.post("/api/crawl/result", json=page).json()["job"] is None
    assert calls == [(5, 200, "https://y", "<html></html>", "")]
    assert client.post("/api/crawl/result", json={"id": 5, "status": 200}).status_code == 422
    assert client.post("/api/crawl/result", json={**page, "id": "five"}).status_code == 422


def test_crawl_status_and_cancel(client, monkeypatch, fresh_crawl):
    assert client.get("/api/crawl/status").json()["pages_total"] == 3
    calls = recorder(monkeypatch, crawl, "cancel", None)
    assert client.post("/api/crawl/cancel").json() == {"job": None, "status": {**fresh_crawl.__dict__}}
    assert calls == [()]


# --- standings / team prices / pricing ------------------------------------------------------

def test_standings_parses_per_game(client, monkeypatch):
    calls = recorder(monkeypatch, services, "standings", {"rows": []})
    assert client.get(f"/api/league/{LEAGUE}/standings").json() == {"rows": []}
    client.get(f"/api/league/{LEAGUE}/standings?per_game=true")
    assert calls == [(LEAGUE, False), (LEAGUE, True)]
    assert client.get(f"/api/league/{LEAGUE}/standings?per_game=maybe").status_code == 422


def test_standings_history(client, monkeypatch):
    calls = recorder(monkeypatch, services, "standings_history", {"days": []})
    assert client.get(f"/api/league/{LEAGUE}/standings-history").json() == {"days": []}
    assert calls == [(LEAGUE,)]


def test_team_prices_needs_a_team(client, monkeypatch):
    calls = recorder(monkeypatch, services, "team_prices", {"players": [{"name": "X", "actual": 12.5}]})
    assert client.get(f"/api/league/{LEAGUE}/team-prices").status_code == 422
    r = client.get(f"/api/league/{LEAGUE}/team-prices", params={"team": "4"})
    assert r.json()["players"][0]["actual"] == 12.5
    assert calls == [(LEAGUE, "4")]


def test_pricing_passes_defaults_and_clamps_overweight(client, monkeypatch):
    calls = recorder(monkeypatch, services, "pricing", {"players": []})
    assert client.post("/api/pricing", json={}).json() == {"players": []}
    assert calls[-1] == ([], None, 12, 200, None, False, None, 0.0, False, None, False, None)
    span = {"kind": "last_games", "games": 5, "min_minutes": 20}
    client.post("/api/pricing", json={"punt_categories": ["to/g"], "nteams": 10, "budget": 100,
                                      "league_id": LEAGUE, "max_overweight": -2, "per_player_weights": True,
                                      "span": span, "projection_weight_games": 15, "team_pct": True, "team_pct_team": "3"})
    assert calls[-1] == (["to/g"], None, 10, 100, LEAGUE, False, 15.0, 0.0, True, span, True, "3")


@pytest.mark.parametrize("body", [{"punt_categories": "to/g"}, {"nteams": "twelve"}, {"span": [1, 2]}])
def test_pricing_rejects_bad_bodies(client, monkeypatch, body):
    calls = recorder(monkeypatch, services, "pricing", {})
    assert client.post("/api/pricing", json=body).status_code == 422
    assert calls == []


# --- lineup / balance ---------------------------------------------------------------------

def test_lineup_of_an_unknown_league_is_404(client):
    r = client.get("/api/league/999/lineup")
    assert r.status_code == 404
    assert "999" in r.json()["error"]


def test_lineup_before_it_was_read(client, monkeypatch):
    seed_league()
    monkeypatch.setattr(crawl, "lineups", {})
    assert client.get(f"/api/league/{LEAGUE}/lineup").json() == {
        "team_id": "3", "team_name": "Mine", "date": None, "players": None, "empty": None}


def test_lineup_adds_each_players_actual_price(client, monkeypatch):
    seed_league()
    form = {"date": "2026-11-25", "empty": ["UTIL"], "crumb": "secret",
            "players": [{"id": "p1", "name": "Nikola Jokic", "slot": "C"}, {"id": "p2", "name": "Nobody", "slot": "BN"}]}
    monkeypatch.setattr(crawl, "lineups", {(LEAGUE, "3"): form})
    calls = recorder(monkeypatch, services, "season_prices", {"nikola jokic": 61.2})
    body = client.get(f"/api/league/{LEAGUE}/lineup").json()
    assert calls == [(2,)]  # priced for the league's team count
    assert body["date"] == "2026-11-25" and body["empty"] == ["UTIL"]
    assert "crumb" not in body
    assert [(p["id"], p["season_price"]) for p in body["players"]] == [("p1", 61.2), ("p2", None)]


def test_balance_passes_the_date(client, monkeypatch):
    calls = recorder(monkeypatch, services, "balance_plans", {"plans": []})
    assert client.get("/api/balance").json() == {"plans": []}
    client.get("/api/balance", params={"date": "2026-11-26"})
    assert calls == [(None,), ("2026-11-26",)]


# --- watchers / watch poll ---------------------------------------------------------------------

WATCHER = {"league_id": LEAGUE, "team_id": "3", "date": "2026-11-25", "player_id": "p1", "player_name": "A B",
           "nba_team": "DEN", "slot": "UTIL", "trigger_name": "C D", "trigger_team": "LAL"}


def test_add_watcher_splits_off_its_place(client, monkeypatch):
    calls = recorder(monkeypatch, watch, "add", {"id": "w1"})
    assert client.post("/api/watchers", json={**WATCHER, "place": "first"}).json() == {"id": "w1"}
    [(w, place)] = calls
    assert place == "first" and "place" not in w
    assert w["trigger"] == "out" and w["every_min"] == 2 and w["bench_id"] == ""


def test_check_watcher_sends_the_whole_body(client, monkeypatch):
    calls = recorder(monkeypatch, watch, "check", {"problems": [], "warnings": [], "clashes": []})
    r = client.post("/api/watchers/check", json={**WATCHER, "trigger": "starts"})
    assert r.json() == {"problems": [], "warnings": [], "clashes": []}
    assert calls[0][0]["trigger"] == "starts" and calls[0][0]["place"] is None


def test_watcher_takes_more_conditions(client, monkeypatch):
    calls = recorder(monkeypatch, watch, "add", {"id": "w1"})
    more = [{"trigger_name": "Joel Embiid", "trigger_team": "PHI"}]
    client.post("/api/watchers", json={**WATCHER, "also": more})
    assert calls[0][0]["also"] == [{**more[0], "trigger": "out", "join": "and"}]
    client.post("/api/watchers", json=WATCHER)
    assert calls[1][0]["also"] == []
    bad = {**WATCHER, "also": [{"trigger_name": "Joel Embiid"}]}  # no team
    assert client.post("/api/watchers", json=bad).status_code == 422


@pytest.mark.parametrize("missing", ["trigger_name", "slot", "date"])
def test_watcher_without_a_required_field_is_422(client, monkeypatch, missing):
    calls = recorder(monkeypatch, watch, "add", {})
    body = {k: v for k, v in WATCHER.items() if k != missing}
    assert client.post("/api/watchers", json=body).status_code == 422
    assert calls == []


def test_watcher_list_and_management(client, monkeypatch):
    recorder(monkeypatch, watch, "listing", [{"id": "w1"}])
    reorder = recorder(monkeypatch, watch, "reorder", [{"id": "w1"}])
    remove = recorder(monkeypatch, watch, "remove", [])
    clear_past = recorder(monkeypatch, watch, "clear_past", [])
    assert client.get("/api/watchers").json() == [{"id": "w1"}]
    assert client.post("/api/watchers/w1/reorder", json={"step": -1}).status_code == 200
    assert client.post("/api/watchers/w1/reorder", json={"step": "up"}).status_code == 422
    assert client.post("/api/watchers/w1/remove").json() == []
    assert client.post("/api/watchers/clear-past").json() == []
    assert client.post("/api/watchers/w1/reorder", json={"step": 1, "among": ["w2"]}).status_code == 200
    assert (reorder, remove, clear_past) == ([("w1", -1, None), ("w1", 1, ["w2"])], [("w1",)], [()])


def test_autobench_il_pick(client, monkeypatch):
    calls = recorder(monkeypatch, watch, "set_il_pick", {"enabled": True})
    client.post("/api/autobench/il-pick", json={"league_id": "9", "swap": True, "player_id": "55", "name": "A B"})
    client.post("/api/autobench/il-pick", json={"league_id": "9", "swap": False})
    assert calls == [("9", True, "55", "A B"), ("9", False, "", "")]
    assert client.post("/api/autobench/il-pick", json={"league_id": "9"}).status_code == 422


def test_autobench_settings(client, monkeypatch):
    calls = recorder(monkeypatch, watch, "set_autobench", {"enabled": True})
    assert client.post("/api/autobench", json={"enabled": True, "excluded": ["9"]}).json() == {"enabled": True}
    assert calls == [(True, 3, ["9"])]
    assert client.post("/api/autobench", json={"every_min": 5}).status_code == 422


def test_watch_poll_and_page(client, monkeypatch):
    poll = {"fetches": [{"id": "w1", "url": "https://y"}], "runs": []}
    recorder(monkeypatch, watch, "poll", poll)
    assert client.post("/api/watch/poll").json() == poll
    pages = recorder(monkeypatch, watch, "page", None)
    assert client.post("/api/watch/page", json={"id": "st-1234-3", "status": 200, "html": "<x>"}).json() == {"ok": True}
    assert client.post("/api/watch/page", json={"id": "w1", "status": 0, "error": "offline"}).status_code == 200
    assert pages == [("st-1234-3", 200, "<x>", ""), ("w1", 0, "", "offline")]
    assert client.post("/api/watch/page", json={"status": 200}).status_code == 422


# --- stats tracker ---------------------------------------------------------------------------------

def test_stattracker_refresh_wraps_the_fetches(client, monkeypatch):
    fetches = [{"id": f"st-{LEAGUE}-3", "url": "https://y"}]
    calls = recorder(monkeypatch, stattracker, "refresh", lambda league_id, direct: fetches if direct else [])
    assert client.post(f"/api/league/{LEAGUE}/stattracker/refresh", json={}).json() == {"fetches": []}
    assert client.post(f"/api/league/{LEAGUE}/stattracker/refresh", json={"direct": True}).json() == {"fetches": fetches}
    assert calls == [(LEAGUE, ("direct", False)), (LEAGUE, ("direct", True))]
    assert client.post(f"/api/league/{LEAGUE}/stattracker/refresh", json={"direct": "sometimes"}).status_code == 422


def test_stattracker_tables(client, monkeypatch):
    tables = {"totals": [], "per_game": [], "updated": "2026-11-25T20:00:00"}
    calls = recorder(monkeypatch, stattracker, "tables", tables)
    assert client.get(f"/api/league/{LEAGUE}/stattracker").json() == tables
    assert calls == [(LEAGUE,)]


def test_stattracker_tables_of_unrefreshed_league_says_so(client):
    assert "error" in client.get("/api/league/999/stattracker").json()


# --- settings / player weights -----------------------------------------------------------------

def test_stats_settings_round_trip(client, monkeypatch):
    cleared = recorder(monkeypatch, services, "clear_caches", None)
    before = client.get("/api/settings/stats").json()
    assert set(before) == {"projection_weight_games", "source"}
    r = client.post("/api/settings/stats", json={"projection_weight_games": 7})
    assert r.json()["projection_weight_games"] == 7.0
    assert client.get("/api/settings/stats").json()["projection_weight_games"] == 7.0
    assert cleared == [()]


def test_stats_settings_validation(client):
    assert client.post("/api/settings/stats", json={}).status_code == 422
    r = client.post("/api/settings/stats", json={"projection_weight_games": -1})
    assert r.status_code == 400 and "negative" in r.json()["error"]


def test_player_weights(client, monkeypatch):
    recorder(monkeypatch, services, "player_weights", {"players": [], "names": []})
    sets = recorder(monkeypatch, services, "set_player_weight", {"players": [{"name": "A"}]})
    removes = recorder(monkeypatch, services, "remove_player_weight", {"players": []})
    assert client.get("/api/player-weights").json() == {"players": [], "names": []}
    assert client.post("/api/player-weights", json={"name": "A", "weight": 30}).json() == {"players": [{"name": "A"}]}
    client.post("/api/player-weights/remove", json={"name": "A"})
    assert sets == [("A", 30.0, "")] and removes == [("A",)]
    assert client.post("/api/player-weights", json={"weight": 3}).status_code == 422
    assert client.post("/api/player-weights", json={"name": "A", "weight": "lots"}).status_code == 422


# --- punts / do-not-roster ---------------------------------------------------------------------------

def test_punts_keep_only_puntable_categories(client):
    r = client.post(f"/api/league/{LEAGUE}/punts", json={"categories": ["to/g", "rebounds", "ft%"]})
    assert r.json() == ["to/g", "ft%"]
    assert store.load_punts() == {LEAGUE: ["to/g", "ft%"]}
    assert client.post(f"/api/league/{LEAGUE}/punts", json={"categories": []}).json() == []
    assert store.load_punts() == {}
    assert client.post(f"/api/league/{LEAGUE}/punts", json={}).status_code == 422


def test_team_punts_are_set_per_team_and_mine_go_to_my_punt(client):
    seed_league()
    url = f"/api/league/{LEAGUE}/team-punts"
    assert client.post(url, json={"team_id": "4", "categories": ["fg%", "to/g"]}).json() == ["fg%", "to/g"]
    assert client.post(url, json={"team_id": "4", "categories": ["rebounds"]}).status_code == 400
    assert store.load_team_punts() == {LEAGUE: {"4": ["fg%", "to/g"]}}
    client.post(url, json={"team_id": "4", "categories": []})  # punts nothing: still set
    assert store.load_team_punts() == {LEAGUE: {"4": []}}
    client.post(url, json={"team_id": "4", "categories": None})  # back to the rules
    assert store.load_team_punts() == {}
    client.post(url, json={"team_id": "3", "categories": ["ft%"]})  # my team: Set lineups' punt
    assert store.load_punts() == {LEAGUE: ["ft%"]} and store.load_team_punts() == {}
    assert client.post(url, json={"team_id": "9", "categories": []}).status_code == 404


def test_do_not_roster_and_roster_if_starting_exclude_each_other(client):
    mark = {"player_id": "p1", "name": "A B", "on": True}
    assert client.post(f"/api/league/{LEAGUE}/roster-if-starting", json=mark).json() == {"p1": "A B"}
    assert client.post(f"/api/league/{LEAGUE}/do-not-roster", json=mark).json() == {"p1": "A B"}
    assert store.load_roster_if_starting() == {}
    assert client.get(f"/api/league/{LEAGUE}/do-not-roster").json() == {"p1": "A B"}
    client.post(f"/api/league/{LEAGUE}/roster-if-starting", json=mark)
    assert client.get(f"/api/league/{LEAGUE}/do-not-roster").json() == {}
    assert client.post(f"/api/league/{LEAGUE}/do-not-roster", json={**mark, "on": False}).json() == {}
    assert client.post(f"/api/league/{LEAGUE}/do-not-roster", json={"player_id": "p1", "name": "A B"}).status_code == 422


# --- availability / price trends / headshot / meta ----------------------------------------------------

def test_availability(client, monkeypatch):
    calls = recorder(monkeypatch, services, "availability", {"players": [], "leagues": []})
    assert client.get("/api/availability").json() == {"players": [], "leagues": []}
    assert calls == [()]


def test_price_trends_optional_league(client, monkeypatch):
    calls = recorder(monkeypatch, services, "price_trends", {"days": [], "players": {}})
    assert client.get("/api/price-trends").json() == {"days": [], "players": {}}
    client.get("/api/price-trends", params={"league_id": LEAGUE})
    client.get("/api/price-trends", params={"start": "2026-11-01", "end": "2026-11-20"})
    assert calls == [(None, None, None), (LEAGUE, None, None), (None, "2026-11-01", "2026-11-20")]


def test_game_log_needs_a_player_and_maps_unknown_ones_to_404(client, monkeypatch):
    calls = recorder(monkeypatch, services, "game_log", {"games": []})
    assert client.get("/api/game-log").status_code == 422
    assert client.get("/api/game-log", params={"player": "a b", "league_id": LEAGUE}).json() == {"games": []}
    assert calls == [("a b", LEAGUE)]
    monkeypatch.setattr(services, "game_log", lambda *a: (_ for _ in ()).throw(KeyError("No box scores for x")))
    assert client.get("/api/game-log", params={"player": "x"}).status_code == 404


def test_price_math_optional_league(client, monkeypatch):
    calls = recorder(monkeypatch, services, "price_math", {"events": []})
    assert client.get("/api/price-math").json() == {"events": []}
    client.get("/api/price-math", params={"league_id": LEAGUE})
    assert calls == [(None,), (LEAGUE,)]


def test_headshot_is_a_cached_png(client, monkeypatch):
    png = b"\x89PNG\r\n\x1a\nfake"
    calls = recorder(monkeypatch, headshots, "headshot", png)
    r = client.get("/api/headshot", params={"name": "Nikola Jokic"})
    assert r.status_code == 200 and r.content == png
    assert r.headers["content-type"] == "image/png"
    assert "max-age" in r.headers["cache-control"]
    assert calls == [("Nikola Jokic",)]


def test_headshot_of_an_unknown_player_is_404(client, monkeypatch):
    recorder(monkeypatch, headshots, "headshot", None)
    assert client.get("/api/headshot", params={"name": "Nobody"}).status_code == 404
    assert client.get("/api/headshot").status_code == 422


def test_meta_reports_the_shipped_extension_version(client):
    manifest = json.loads(Path(ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert client.get("/api/meta").json() == {"extension_version": manifest["version"]}
