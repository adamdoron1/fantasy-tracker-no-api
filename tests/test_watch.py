"""Lineup watchers (watch.py): the safety checks before adding, the run-time priority rules,
roster-if-starting auto watchers, starting-lineup and Yahoo-status triggers, auto-bench and the
extension's poll / page round trip. Time and ESPN's scoreboard are faked; nothing reaches the network."""

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

from conftest import fixture_text
from ftna import services, stattracker, store, watch
from ftna import yahoo_pages as yp
from ftna.crawl import ET, CrawlState

TODAY = "2026-11-25"
LEAGUE = "1001"
TEAM = "3"


def et(hour: int, minute: int = 0, day: int = 25) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=ET)


# --- deterministic "now" -------------------------------------------------------------

class Clock:
    def __init__(self) -> None:
        self.now = et(14)

    def time(self) -> float:
        return self.now.timestamp()

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


_clock = Clock()


class FakeDateTime(datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: ANN001, ANN206 - mirrors datetime.now
        return _clock.now.astimezone(tz) if tz else _clock.now.replace(tzinfo=None)


# --- ESPN's scoreboard ------------------------------------------------------------------

def event(away: str, home: str, start: datetime, state: str = "pre") -> dict:
    """One game as ESPN's scoreboard lists it (ESPN's own abbreviations, e.g. "NY")."""
    return {"date": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
            "status": {"type": {"state": state}},
            "competitions": [{"competitors": [{"team": {"abbreviation": home}}, {"team": {"abbreviation": away}}]}]}


def default_board() -> dict[str, list[dict]]:
    return {"20261125": [
        event("CHA", "ATL", et(13), "in"),  # started before "now" (14:00 ET)
        event("NY", "BOS", et(19)),
        event("MIA", "PHI", et(19, 30)),
        event("LAL", "PHX", et(22)),
    ]}


@pytest.fixture(autouse=True)
def watch_state(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[dict]]:
    """Fresh watch.py state, a fixed clock (2026-11-25 14:00 ET), a canned ESPN scoreboard (returned:
    {date: events}, editable per test) and a fresh crawl status."""
    monkeypatch.setattr(watch, "_watchers", None)
    monkeypatch.setattr(watch, "_ab", None)
    monkeypatch.setattr(watch, "_cache", {})
    monkeypatch.setattr(watch, "_tests", {})
    _clock.now = et(14)
    monkeypatch.setattr(watch, "datetime", FakeDateTime)
    monkeypatch.setattr(watch, "time", SimpleNamespace(time=_clock.time, sleep=lambda s: None))
    board = default_board()
    calls: list[str] = []

    def fake_get_json(url: str, max_age: float) -> dict:
        calls.append(url)
        return {"events": board.get(url.rsplit("=", 1)[1], [])}

    monkeypatch.setattr(watch, "_get_json", fake_get_json)
    monkeypatch.setattr(watch.crawl, "status", CrawlState())
    monkeypatch.setattr(watch.crawl, "lineup_results", {})
    monkeypatch.setattr(watch.crawl, "lineups", {})
    (data_dir / "raw").mkdir()
    return board


def body(**kw) -> dict:
    """A watcher as the Watchers tab sends it: Brunson (NYK, 19:00) into the empty PG spot if Tatum is out."""
    return {"league_id": LEAGUE, "team_id": TEAM, "date": TODAY, "player_id": "6044", "player_name": "Jalen Brunson",
            "nba_team": "NYK", "player_status": "", "slot": "PG", "bench_id": "", "bench_name": "", "bench_team": "",
            "bench_locked": False, "trigger_name": "Jayson Tatum", "trigger_team": "BOS", "trigger": "out",
            "every_min": 2, **kw}


def stored(watch_id: str, state: str, priority: float, **kw) -> dict:
    """A watcher as saved in watchers.json."""
    return {**body(), "id": watch_id, "state": state, "priority": priority,
            "game_start": et(19).isoformat(), "deadline": et(19).isoformat(), "next_check": 0, "log": [], **kw}


def saved() -> list[dict]:
    return json.loads(watch.PATH.read_text(encoding="utf-8"))


def by_id(watch_id: str) -> dict:
    return next(w for w in watch._load() if w["id"] == watch_id)


def save_league() -> None:
    store.save_league({"league_id": LEAGUE, "name": "Test League", "my_team_id": TEAM, "teams": {}})


# --- check: deadlines ----------------------------------------------------------------------

def test_check_deadline_is_the_players_game_when_nobody_is_benched():
    res = watch.check(body())
    assert res["errors"] == [] and res["conflicts"] == []
    assert datetime.fromisoformat(res["deadline"]) == et(19)


def test_check_deadline_moves_up_to_the_benched_players_earlier_game():
    res = watch.check(body(player_id="7000", player_name="Luka Doncic", nba_team="LAL",
                           bench_id="6044", bench_name="Jalen Brunson", bench_team="NYK"))
    assert res["errors"] == []
    assert datetime.fromisoformat(res["deadline"]) == et(19)  # Brunson's 19:00, not Luka's 22:00
    assert any("can only act until 19:00 ET" in w for w in res["warnings"])


def test_check_deadline_stays_with_the_player_when_the_benched_player_plays_later():
    res = watch.check(body(bench_id="7000", bench_name="Luka Doncic", bench_team="LAL"))
    assert datetime.fromisoformat(res["deadline"]) == et(19)
    assert res["warnings"] == []


def test_check_benching_ignores_the_benched_players_game():
    """Sending a player to BN never locks anybody in: the benched player's game doesn't matter."""
    res = watch.check(body(slot="BN", bench_id="7000", bench_name="Terry Rozier", bench_team="CHA"))
    assert res["errors"] == []
    assert datetime.fromisoformat(res["deadline"]) == et(19)


@pytest.mark.parametrize("kw", [{"bench_team": "CHA"}, {"bench_team": "LAL", "bench_locked": True}])
def test_check_refuses_to_move_a_benched_player_whose_game_started(kw: dict):
    res = watch.check(body(bench_id="7000", bench_name="Some Starter", **kw))
    assert any("Some Starter's game has started" in e for e in res["errors"])


def test_check_refuses_when_the_players_game_started_or_he_has_none():
    started = watch.check(body(player_name="Trae Young", nba_team="ATL"))
    assert any("already started" in e for e in started["errors"])
    no_game = watch.check(body(player_name="Nikola Jokic", nba_team="DEN"))
    assert any("has no game" in e for e in no_game["errors"])
    assert no_game["deadline"] is None


def test_check_rejects_unknown_condition_and_team():
    res = watch.check(body(trigger="sneezes", trigger_team="XYZ"))
    assert any("Unknown condition" in e for e in res["errors"])
    assert any("Pick Jayson Tatum's NBA team" in e for e in res["errors"])


def test_check_lineup_trigger_confirmed_after_the_deadline_is_refused():
    """The Lakers confirm their lineup ~21:30, but Brunson's game (and the watcher) is over at 19:00."""
    res = watch.check(body(trigger="starts", trigger_name="LeBron James", trigger_team="LAL"))
    assert any("too late" in e for e in res["errors"])
    assert any(e.endswith("until 19:00 ET, when Jalen Brunson's game starts") for e in res["errors"])
    ok = watch.check(body(trigger="starts", trigger_name="Josh Hart", trigger_team="NYK"))
    assert ok["errors"] == []


def test_check_lineup_too_late_names_the_benched_player_whose_game_locks_him():
    """LeBron (LAL 22:00) in for Embiid (PHI 19:30): the Lakers confirm ~21:30, after Embiid is locked in the spot."""
    res = watch.check(body(player_id="23", player_name="LeBron James", nba_team="LAL", bench_id="21",
                           bench_name="Joel Embiid", bench_team="PHI", also=also(("LeBron James", "LAL", "starts"))))
    assert any(e.endswith("until 19:30 ET, when Joel Embiid's game starts and locks him in PG") for e in res["errors"])


def test_check_warns_when_the_watched_player_is_the_one_moved_in():
    res = watch.check(body(trigger_name="Jalen Brunson", trigger_team="NYK"))
    assert any("himself" in w for w in res["warnings"])


# --- check: clashes and priorities ---------------------------------------------------------

def test_two_watchers_filling_the_same_spot_clash():
    watch.add(body())
    res = watch.check(body(player_id="6021", player_name="Mikal Bridges"))
    assert len(res["conflicts"]) == 1
    assert "both put a player into the empty PG spot" in res["conflicts"][0]["text"]


def test_same_player_to_different_places_clash():
    watch.add(body())
    res = watch.check(body(slot="SG", trigger_name="Jaylen Brown"))
    assert "both move Jalen Brunson, to different places" in res["conflicts"][0]["text"]


def test_same_change_on_two_conditions_does_not_clash():
    watch.add(body())
    assert watch.check(body(trigger_name="Jaylen Brown"))["conflicts"] == []


@pytest.mark.parametrize("slot", ["ANY", "BN"])
def test_any_spot_and_bench_watchers_of_different_players_never_clash(slot: str):
    watch.add(body(slot=slot))
    assert watch.check(body(player_id="6021", player_name="Mikal Bridges", slot=slot))["conflicts"] == []


def test_watchers_of_other_lineups_or_finished_ones_do_not_clash():
    watch._load().extend([
        stored("other-league", "watching", 1, league_id="2002"),
        stored("other-day", "watching", 1, date="2026-11-26"),
        stored("expired", "expired", 1),
        stored("failed", "failed", 1),
    ])
    assert watch.check(body(player_id="6021", player_name="Mikal Bridges"))["conflicts"] == []


def test_a_done_watcher_still_clashes_and_says_so():
    watch._load().append(stored("d1", "done", 1))
    res = watch.check(body(player_id="6021", player_name="Mikal Bridges"))
    assert res["conflicts"][0]["id"] == "d1" and res["conflicts"][0]["text"].endswith("(already done)")


def test_roster_if_starting_pair_does_not_clash():
    watch.add(body(trigger="starts", trigger_name="Jalen Brunson", trigger_team="NYK", auto="ris"))
    pair = body(slot="BN", trigger="not_starting", trigger_name="Jalen Brunson", trigger_team="NYK", auto="ris")
    assert watch.check(pair)["conflicts"] == []


def test_add_with_a_clash_requires_choosing_who_wins():
    watch.add(body())
    with pytest.raises(ValueError, match="choose which wins"):
        watch.add(body(player_id="6021", player_name="Mikal Bridges"))


def test_add_first_puts_the_new_watcher_ahead_and_renumbers():
    watch.add(body())
    watch.add(body(player_id="6021", player_name="Mikal Bridges"), place="first")
    prio = {w["player_name"]: w["priority"] for w in watch.watchers()}
    assert prio == {"Mikal Bridges": 1, "Jalen Brunson": 2}


def test_add_last_puts_the_new_watcher_behind():
    watch.add(body())
    watch.add(body(player_id="6021", player_name="Mikal Bridges"), place="last")
    prio = {w["player_name"]: w["priority"] for w in watch.watchers()}
    assert prio == {"Jalen Brunson": 1, "Mikal Bridges": 2}


@pytest.mark.xfail(strict=True, reason="bug: add(place='first') with no clashing watcher (e.g. the clash ended "
                   "between /check and /add) crashes with 'min() iterable argument is empty' (watch.py:330)")
def test_add_first_without_any_clash_just_adds():
    watch.add(body(slot="BN", player_id="5843", player_name="Josh Hart"))  # same lineup, no clash
    watch.add(body(), place="first")
    assert len(watch.watchers()) == 2


def test_add_refuses_a_watcher_with_errors():
    with pytest.raises(ValueError, match="has no game"):
        watch.add(body(nba_team="DEN"))
    assert watch.watchers() == []


# --- persistence ----------------------------------------------------------------------------

def test_watchers_are_saved_and_survive_a_restart(monkeypatch: pytest.MonkeyPatch):
    added = watch.add(body())["watchers"][0]
    assert saved()[0]["id"] == added["id"]
    assert added["state"] == "watching" and datetime.fromisoformat(added["deadline"]) == et(19)
    monkeypatch.setattr(watch, "_watchers", None)  # a backend restart
    assert [w["id"] for w in watch.watchers()] == [added["id"]]


def test_watchers_saved_before_priorities_get_them_in_the_order_added():
    watch.PATH.write_text(json.dumps([{"id": "a"}, {"id": "b"}, {"id": "c", "priority": 9}]), encoding="utf-8")
    assert [w["priority"] for w in watch._load()] == [1, 2, 9]


def test_remove_and_clear_past_update_the_file():
    watch._load().extend([stored("old", "done", 1, date="2026-11-24"), stored("today", "watching", 1),
                          stored("tomorrow", "watching", 1, date="2026-11-26")])
    watch.clear_past()
    assert [w["id"] for w in saved()] == ["today", "tomorrow"]
    watch.remove("today")
    assert [w["id"] for w in saved()] == ["tomorrow"]


def test_reorder_swaps_priorities_within_the_lineup():
    watch._load().extend([stored("a", "watching", 1), stored("b", "watching", 2, player_id="6021"),
                          stored("x", "watching", 1, league_id="2002")])
    watch.reorder("b", -1)
    assert {w["id"]: w["priority"] for w in saved()} == {"a": 2, "b": 1, "x": 1}


def test_reorder_among_skips_the_other_watchers():
    """Set lineups' arrows move a "move in" watcher past the next such one, over a bench watcher in between."""
    watch._load().extend([stored("a", "watching", 1, slot="ANY"), stored("bn", "watching", 2, player_id="6021", slot="BN"),
                          stored("c", "watching", 3, player_id="9999", slot="ANY")])
    watch.reorder("c", -1, among=["a", "c"])
    assert {w["id"]: w["priority"] for w in saved()} == {"c": 1, "bn": 2, "a": 3}


# --- run time: one run per league, protected / may_bench / skipped ---------------------------

def test_lower_priority_watcher_never_moves_what_a_higher_one_placed():
    watch._load().extend([
        stored("hi", "done", 1, player_id="p1", slot="PG"),
        stored("lo", "triggered", 2, player_id="p2", slot="ANY"),
    ])
    run = watch.poll()["lineups"]
    assert len(run) == 1 and run[0]["watch"]["player_id"] == "p2"
    assert run[0]["watch"]["protected"] == ["p1"] and run[0]["watch"]["may_bench"] == []
    assert by_id("lo")["state"] == "sending"


def test_higher_priority_watcher_may_bench_what_a_lower_one_placed():
    watch._load().extend([
        stored("hi", "triggered", 1, player_id="p1", slot="PG"),
        stored("lo", "done", 2, player_id="p2", slot="PG"),
    ])
    run = watch.poll()["lineups"]
    assert run[0]["watch"] == {"player_id": "p1", "slot": "PG", "bench_id": "", "protected": [],
                               "may_bench": ["p2"], "bumpable": ["p2"], "reserve": []}


def test_any_spot_watcher_may_bump_every_lower_priority_watchers_player_lowest_last():
    watch._load().extend([
        stored("hi", "triggered", 1, player_id="p1", slot="ANY"),
        stored("lo", "done", 3, player_id="p3", slot="ANY"),
        stored("mid", "done", 2, player_id="p2", slot="C"),
    ])
    w = watch.poll()["lineups"][0]["watch"]
    assert w["bumpable"] == ["p2", "p3"] and w["protected"] == []


def test_lower_priority_watcher_after_a_clashing_higher_one_is_skipped():
    watch._load().extend([
        stored("hi", "done", 1, player_id="p1", slot="PG"),
        stored("lo", "triggered", 2, player_id="p2", slot="PG"),
    ])
    assert watch.poll()["lineups"] == []
    assert by_id("lo")["state"] == "skipped"
    assert "skipped: a higher-priority watcher already did" in by_id("lo")["log"][-1]
    assert saved()[1]["state"] == "skipped"


@pytest.mark.xfail(strict=True, reason="bug: while the higher watcher's run ended but _tick hasn't recorded it "
                   "('sending', not yet 'done'), poll() sends the clashing lower one with no protection "
                   "(watch.py:814 and :823 only look at state 'done')")
def test_lower_watcher_is_not_sent_unprotected_while_a_higher_ones_result_is_pending():
    watch._load().extend([
        stored("hi", "sending", 1, player_id="p1", slot="PG", sent_at=_clock.time() - 60),
        stored("lo", "triggered", 2, player_id="p2", slot="PG"),
    ])
    watch.crawl.status = CrawlState(state="done", started_at=_clock.time() - 50, finished_at=_clock.time() - 5)
    run = watch.poll()["lineups"]
    assert not run or "p1" in run[0]["watch"]["protected"]


def test_one_run_per_league_highest_priority_first():
    watch._load().extend([
        stored("second", "triggered", 2, player_id="p2", slot="SG"),
        stored("first", "triggered", 1, player_id="p1", slot="PG"),
        stored("elsewhere", "triggered", 1, player_id="p9", league_id="2002"),
    ])
    run = watch.poll()["lineups"]
    assert sorted((r["league_id"], r["watch"]["player_id"]) for r in run) == [(LEAGUE, "p1"), ("2002", "p9")]
    assert by_id("second")["state"] == "triggered"  # waits for the next poll


def test_nothing_is_sent_while_another_yahoo_run_is_going():
    watch._load().append(stored("w", "triggered", 1))
    watch.crawl.status = CrawlState(state="running", started_at=_clock.time())
    assert watch.poll()["lineups"] == []
    assert by_id("w")["state"] == "triggered"


def test_room_is_kept_for_pending_any_spot_watchers_by_priority():
    watch._load().extend([
        stored("run", "triggered", 1, player_id="p1", slot="PG"),
        stored("any3", "watching", 3, player_id="p3", slot="ANY"),
        stored("any2", "watching", 2, player_id="p2", slot="ANY"),
        stored("gone", "expired", 4, player_id="p4", slot="ANY"),
    ])
    assert watch.poll()["lineups"][0]["watch"]["reserve"] == ["p2", "p3"]


# --- the run's outcome (_tick) ------------------------------------------------------------

def test_sent_change_is_recorded_done_once_the_run_ends():
    watch._load().append(stored("w", "sending", 1, sent_at=_clock.time() - 30))
    watch.crawl.status = CrawlState(state="done", started_at=_clock.time() - 20)
    watch.crawl.lineup_results = {LEAGUE: {"state": "changed", "message": "Test League: moved Jalen Brunson to PG"}}
    watch._tick()
    # Moving a player in: its conditions are still checked until tip-off.
    assert by_id("w")["state"] == "placed" and by_id("w")["log"][-1].endswith(
        "moved Jalen Brunson to PG; its conditions are still checked until 19:00 ET")


def test_sent_bench_change_is_recorded_done_once_the_run_ends():
    watch._load().append(stored("w", "sending", 1, slot="BN", sent_at=_clock.time() - 30))
    watch.crawl.status = CrawlState(state="done", started_at=_clock.time() - 20)
    watch.crawl.lineup_results = {LEAGUE: {"state": "changed", "message": "Test League: benched Jalen Brunson"}}
    watch._tick()
    assert by_id("w")["state"] == "done"


def run_ends(message: str, state: str = "changed") -> None:
    watch.crawl.status = CrawlState(state="done", started_at=_clock.time() + 1)
    watch.crawl.lineup_results = {LEAGUE: {"state": state, "message": message}}
    watch._tick()


def test_placed_watcher_benches_its_player_again_when_its_conditions_stop_holding_and_can_move_him_in_again():
    page = fixture_text("watch_players_search.html")  # Tatum O
    watch._load().append(stored("w", "placed", 1, met=True, bench_id="7", bench_name="Josh Hart"))
    watch._tick()
    assert watch.poll()["fetches"] == [{"id": "w", "url": yp.team_players_url(LEAGUE, "BOS")}]  # still checked
    watch.page("w", 200, page)
    assert by_id("w")["state"] == "placed"  # still out: nothing to do
    watch.page("w", 200, page.replace(">O<", "><"))  # Tatum healthy again
    w = by_id("w")
    assert w["state"] == "triggered" and w["undo"] is True
    assert w["log"][-1].endswith("Jayson Tatum is ruled out no longer holds, benching Jalen Brunson again and putting Josh Hart back")
    (run,) = watch.poll()["lineups"]
    assert run["watch"]["slot"] == "BN" and run["watch"]["restore_id"] == "7" and run["watch"]["player_id"] == "6044"
    assert by_id("w")["state"] == "sending"
    run_ends("Test League: lineup changed: Jalen Brunson → BN, Josh Hart → PG")
    w = by_id("w")
    assert w["state"] == "watching" and "undo" not in w
    watch.page("w", 200, page)  # ruled out again: in again
    assert by_id("w")["state"] == "triggered" and not by_id("w").get("undo")


def test_placed_watcher_is_done_at_tip_off():
    watch._load().append(stored("w", "placed", 1, met=True))
    _clock.now = et(19, 1)
    watch._tick()
    assert by_id("w")["state"] == "done" and by_id("w")["log"][-1].endswith("Jalen Brunson stays in")


def test_placed_watcher_counts_as_done_for_priorities():
    watch._load().extend([stored("hi", "placed", 1, player_id="p1", slot="PG"),
                          stored("lo", "triggered", 2, player_id="p2", slot="ANY")])
    assert watch.poll()["lineups"][0]["watch"]["protected"] == ["p1"]


def test_no_spot_sends_it_back_to_watching_and_it_tries_again_once_its_conditions_hold(bbm: list[int]):
    watch._load().append(stored("w", "sending", 1, sent_at=_clock.time() - 30, trigger="starts",
                                trigger_name="Kelly Oubre", trigger_team="PHI", slot="ANY", met=True))
    watch.crawl.status = CrawlState(state="done", started_at=_clock.time() - 20)
    watch.crawl.lineup_results = {LEAGUE: {"state": "no_spot", "message": "Test League: nothing sent to Yahoo: no spot"}}
    watch._tick()
    w = by_id("w")
    assert w["state"] == "watching" and w["next_check"] == _clock.time() + 120
    assert w["log"][-1].endswith("no spot; watching again until 19:00 ET in case a spot opens")
    watch._tick()
    assert by_id("w")["state"] == "watching"  # not before its next check
    _clock.advance(120)
    watch._tick()  # Oubre still verified starting
    assert by_id("w")["state"] == "triggered"


def test_sent_change_the_extension_never_started_is_asked_again():
    watch._load().append(stored("w", "sending", 1, sent_at=_clock.time() - 121))
    watch._tick()
    assert by_id("w")["state"] == "triggered"


def test_watcher_expires_at_its_deadline_and_a_triggered_one_fails():
    watch._load().extend([stored("w", "watching", 1), stored("t", "triggered", 2, player_id="p2")])
    _clock.now = et(19)
    watch._tick()
    assert by_id("w")["state"] == "expired" and "didn't happen" in by_id("w")["log"][-1]
    assert by_id("t")["state"] == "failed" and "before the extension made the change" in by_id("t")["log"][-1]


def test_ended_watchers_are_archived_and_removed_after_24_hours():
    watch._load().extend([stored("w", "watching", 1), stored("t", "triggered", 2, player_id="p2"),
                          stored("old", "done", 3, player_id="p3")])  # ended before the archive existed
    _clock.now = et(19)
    watch._tick()
    assert by_id("w")["ended"] == by_id("t")["ended"] == by_id("old")["ended"] == et(19).isoformat(timespec="seconds")
    _clock.advance(24 * 3600 - 60)
    watch._tick()
    assert {w["id"] for w in watch.watchers()} == {"w", "t", "old"}
    watch._load().append(stored("new", "watching", 1, date="2026-11-27"))
    _clock.advance(120)
    watch._tick()
    assert [w["id"] for w in watch.watchers()] == ["new"]


def test_expiry_names_the_benched_players_game_when_it_set_the_deadline():
    watch._load().append(stored("w", "watching", 1, bench_id="b", bench_name="Jalen Brunson",
                                game_start=et(22).isoformat(), deadline=et(19).isoformat()))
    _clock.now = et(19, 1)
    watch._tick()
    assert "Jalen Brunson's game started (he's locked in PG)" in by_id("w")["log"][-1]


# --- Yahoo status triggers: fetch, retry timing, page ----------------------------------------

def test_status_watcher_asks_for_its_players_page_and_retries_after_fetch_retry_s():
    watch._load().append(stored("w", "watching", 1))
    watch._tick()
    assert by_id("w")["fetch_due"] and by_id("w")["next_check"] == _clock.time() + 120
    url = yp.team_players_url(LEAGUE, "BOS")
    assert watch.poll()["fetches"] == [{"id": "w", "url": url}]
    _clock.advance(watch.FETCH_RETRY_S)
    assert watch.poll()["fetches"] == []  # not yet: it's out with the extension
    _clock.advance(1)
    assert watch.poll()["fetches"] == [{"id": "w", "url": url}]


def test_page_that_came_back_is_not_asked_for_again():
    watch._load().append(stored("w", "watching", 1))
    watch._tick()
    watch.poll()
    watch.page("w", 200, fixture_text("watch_players_search.html").replace(">O<", "><"))
    _clock.advance(watch.FETCH_RETRY_S + 1)
    assert watch.poll()["fetches"] == []


@pytest.mark.parametrize("trigger, name, fires", [
    ("out", "Jayson Tatum", True),           # O
    ("out", "Jaylen Brown", False),          # GTD isn't out
    ("out_or_gtd", "Jaylen Brown", True),
    ("out_or_gtd", "Derrick White", False),  # healthy
    ("not_out", "Derrick White", True),      # healthy
    ("not_out", "Jaylen Brown", True),       # GTD isn't out
    ("not_out", "Jayson Tatum", False),      # O
])
def test_status_trigger_fires_only_on_its_status_marks(trigger: str, name: str, fires: bool):
    watch._load().append(stored("w", "watching", 1, trigger=trigger, trigger_name=name, fetch_due=True))
    watch.page("w", 200, fixture_text("watch_players_search.html"))
    w = saved()[0]
    assert w["state"] == ("triggered" if fires else "watching")
    assert w["fetch_due"] is False and w["checked"] == et(14).isoformat()
    if fires:
        assert w["log"][-1].endswith("moving Jalen Brunson to PG")


def test_page_reports_a_player_missing_from_yahoos_list():
    watch._load().append(stored("w", "watching", 1, trigger_name="Larry Bird"))
    watch.page("w", 200, fixture_text("watch_players_search.html"))
    assert by_id("w")["last_status"] == "not found on Yahoo" and by_id("w")["state"] == "watching"


def test_page_failures_keep_watching():
    watch._load().append(stored("w", "watching", 1))
    watch.page("w", 503, "", "")
    assert "HTTP 503; trying again" in by_id("w")["log"][-1]
    watch.page("w", 200, '<html><a href="/login">Sign in</a></html>')
    assert by_id("w")["last_status"] == "Yahoo logged out" and by_id("w")["state"] == "watching"


def test_page_does_not_retrigger_a_watcher_that_is_no_longer_watching():
    watch._load().append(stored("w", "expired", 1))
    watch.page("w", 200, fixture_text("watch_players_search.html"))
    assert by_id("w")["state"] == "expired" and by_id("w")["last_status"] == "O"


@pytest.mark.xfail(strict=True, reason="bug: watch.page / _test_page / _ab_page / bbm_lineups write into "
                   "DATA_DIR/raw without creating it (watch.py:676, :644, :522, :148), so on a fresh data "
                   "folder the first Yahoo check crashes and the watcher never sees the status")
def test_watcher_page_on_a_fresh_data_folder(data_dir: Path):
    shutil.rmtree(data_dir / "raw")
    watch._load().append(stored("w", "watching", 1))
    watch.page("w", 200, fixture_text("watch_players_search.html"))
    assert by_id("w")["state"] == "triggered"


def test_yahoo_status_reads_marks_and_matches_names_loosely():
    html = fixture_text("watch_players_search.html")
    assert watch.yahoo_status(html, "Jayson Tatum") == "O"
    assert watch.yahoo_status(html, "jaylen  brown") == "GTD"
    assert watch.yahoo_status(html, "Derrick White") == ""
    assert watch.yahoo_status(html, "Larry Bird") is None


# --- page dispatch: stattracker, auto-bench, one-off lookups ------------------------------------

def test_page_hands_stattracker_ids_to_stattracker(monkeypatch: pytest.MonkeyPatch):
    got = []
    monkeypatch.setattr(stattracker, "page", lambda key, status, html, error="": got.append((key, status, html, error)))
    watch.page("st-1001-3", 200, "<html></html>", "")
    assert got == [("1001-3", 200, "<html></html>", "")]
    assert not watch.PATH.exists()  # not mistaken for a watcher


def test_page_hands_ab_ids_to_auto_bench_and_saves_its_state():
    save_league()
    watch.page(f"ab-{LEAGUE}", 500, "", "boom")
    ab = json.loads(watch.AB_PATH.read_text(encoding="utf-8"))
    assert "Yahoo check failed: boom" in ab["leagues"][LEAGUE]["log"][-1]


def test_unknown_page_id_is_ignored():
    watch._load().append(stored("w", "watching", 1))
    watch.page("nope", 200, fixture_text("watch_players_search.html"))
    assert by_id("w")["state"] == "watching"


def test_one_off_lookup_is_fetched_once_and_answered_from_the_page():
    test_id = watch.test(LEAGUE, "Jayson Tatum", "BOS")
    assert watch.poll()["fetches"] == [{"id": test_id, "url": yp.team_players_url(LEAGUE, "BOS")}]
    assert watch.poll()["fetches"] == []
    watch.page(test_id, 200, fixture_text("watch_players_search.html"))
    assert watch.test_result(test_id) == {"name": "Jayson Tatum", "result": "Yahoo shows Jayson Tatum as O"}
    _clock.advance(watch.FETCH_RETRY_S + 1)
    assert watch.poll()["fetches"] == []  # answered: never asked again


def test_one_off_lineup_lookup_is_answered_without_yahoo(monkeypatch: pytest.MonkeyPatch):
    lineups = watch.parse_bbm_lineups(fixture_text("watch_bbm_lineups.html"))
    monkeypatch.setattr(watch, "bbm_lineups", lambda max_age=60: lineups)
    test_id = watch.test(LEAGUE, "Jaylen Brown", "BOS", trigger="starts")
    assert watch.test_result(test_id)["result"].startswith("BasketballMonster: verified: starting")
    assert watch.poll()["fetches"] == []


def test_one_off_lookup_needs_a_team():
    with pytest.raises(ValueError):
        watch.test(LEAGUE, "Jayson Tatum", "")


def test_poll_includes_stattrackers_pending_downloads():
    stattracker._pending["st-1001-3"] = (0, "https://example.invalid/team")
    assert {"id": "st-1001-3", "url": "https://example.invalid/team"} in watch.poll()["fetches"]


# --- BasketballMonster starting lineups ---------------------------------------------------------

def test_parse_bbm_lineups_verified_needs_every_starter_confirmed():
    lineups = watch.parse_bbm_lineups(fixture_text("watch_bbm_lineups.html"))
    assert set(lineups) == {"NYK", "BOS", "LAL", "PHX", "MIA", "PHI"}  # PHO -> Yahoo's PHX
    assert lineups["NYK"]["verified"] and lineups["PHX"]["verified"]
    assert not lineups["LAL"]["verified"]  # only one cell confirmed: projected
    assert lineups["BOS"]["starters"][0] == "Derrick White" and len(lineups["BOS"]["starters"]) == 5
    assert lineups["NYK"]["game"].startswith("NYK @ BOS 7:00 PM ET")


def test_parse_bbm_lineups_four_starters_is_not_verified():
    html = fixture_text("watch_bbm_lineups.html").replace(
        '<td class="verified"><a href="playerinfo.aspx?i=15">Neemias Queta</a></td>', '<td class="verified"></td>')
    lineups = watch.parse_bbm_lineups(html)
    assert not lineups["BOS"]["verified"] and lineups["NYK"]["verified"]


def test_lineup_status_matches_accents_and_suffixes():
    lineups = watch.parse_bbm_lineups(fixture_text("watch_bbm_lineups.html"))
    assert watch.lineup_status("Kelly Oubre", "PHI", lineups)[0] is True
    starts, text = watch.lineup_status("Luka Doncic", "LAL", lineups)  # BBM spells it "Dončić"
    assert starts is None and text.startswith("projected: starting")
    assert watch.lineup_status("Jayson Tatum", "BOS", lineups)[0] is False
    assert watch.lineup_status("Nikola Jokic", "DEN", lineups)[0] is None


@pytest.fixture
def bbm(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """BasketballMonster's page from the fixture; returns a list counting downloads."""
    lineups = watch.parse_bbm_lineups(fixture_text("watch_bbm_lineups.html"))
    calls: list[int] = []

    def fake(max_age: float = 60) -> dict:
        calls.append(1)
        return lineups

    monkeypatch.setattr(watch, "bbm_lineups", fake)
    return calls


@pytest.mark.parametrize("trigger, name, team, fires", [
    ("starts", "Kelly Oubre", "PHI", True),        # verified, starting (Yahoo drops the "Jr.")
    ("starts", "Jayson Tatum", "BOS", False),      # verified, not starting
    ("not_starting", "Jayson Tatum", "BOS", True),
    ("not_starting", "Jaylen Brown", "BOS", False),
    ("starts", "Luka Doncic", "LAL", False),       # projected only: never fires
    ("not_starting", "Luka Doncic", "LAL", False),
])
def test_lineup_triggers_fire_only_on_a_verified_lineup(bbm: list[int], trigger: str, name: str, team: str,
                                                         fires: bool):
    watch._load().append(stored("w", "watching", 1, trigger=trigger, trigger_name=name, trigger_team=team,
                                slot="ANY"))
    watch._tick()
    w = saved()[0]
    assert w["state"] == ("triggered" if fires else "watching")
    assert "fetch_due" not in w  # never sent to Yahoo
    if team == "LAL":
        assert w["last_status"].startswith("projected:")


def test_lineup_watcher_checks_every_few_minutes_not_every_tick(bbm: list[int]):
    watch._load().append(stored("w", "watching", 1, trigger="starts", trigger_name="Jayson Tatum", every_min=3))
    watch._tick()
    watch._tick()
    assert len(bbm) == 1
    _clock.advance(180)
    watch._tick()
    assert len(bbm) == 2


def test_lineup_watcher_for_a_later_day_waits(bbm: list[int]):
    watch._load().append(stored("w", "watching", 1, trigger="starts", trigger_name="Jaylen Brown",
                                date="2026-11-26", game_start=et(19, day=26).isoformat(),
                                deadline=et(19, day=26).isoformat()))
    watch._tick()
    assert by_id("w")["state"] == "watching" and by_id("w")["last_status"] == "waiting for 2026-11-26"


def test_lineup_page_failure_keeps_watching(monkeypatch: pytest.MonkeyPatch):
    def down(max_age: float = 60) -> dict:
        raise RuntimeError("503")

    monkeypatch.setattr(watch, "bbm_lineups", down)
    watch._load().append(stored("w", "watching", 1, trigger="starts", trigger_name="Jaylen Brown"))
    watch._tick()
    assert by_id("w")["state"] == "watching" and "BasketballMonster check failed: 503" in by_id("w")["log"][-1]


def test_describe():
    assert watch.describe(body()) == "Jayson Tatum is ruled out"
    assert watch.describe(body(trigger="starts")) == "Jayson Tatum is in the verified starting lineup"
    assert watch.describe(body(trigger="not_starting")) == "Jayson Tatum isn't in the verified starting lineup"


# --- ESPN, player teams ------------------------------------------------------------------------

def test_game_start_maps_espn_abbreviations():
    assert watch.game_start("NYK", TODAY) == (et(19), "pre")
    assert watch.game_start("ATL", TODAY) == (et(13), "in")
    assert watch.game_start("DEN", TODAY) == (None, "")
    assert watch.game_start("NYK", "2026-11-26") == (None, "")


def test_espn_feed_is_shared_for_max_age(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.undo()  # the real _get_json, with a fake requests
    monkeypatch.setattr(watch, "_cache", {})
    monkeypatch.setattr(watch, "time", SimpleNamespace(time=_clock.time))
    downloads: list[str] = []
    monkeypatch.setattr(watch, "requests", SimpleNamespace(
        get=lambda url, timeout: downloads.append(url) or SimpleNamespace(json=lambda: {"n": len(downloads)})))
    assert watch._get_json("u", 300) == {"n": 1}
    _clock.advance(299)
    assert watch._get_json("u", 300) == {"n": 1}
    _clock.advance(2)
    assert watch._get_json("u", 300) == {"n": 2}


def test_player_teams_latest_box_score_then_yahoo_rosters():
    con = duckdb.connect(watch.DB_PATH)
    con.execute("CREATE TABLE boxscores (name VARCHAR, team VARCHAR, game_date DATE)")
    con.execute("INSERT INTO boxscores VALUES ('Mikal Bridges', 'BKN', '2026-10-25'), "
                "('Mikal Bridges', 'NYK', '2026-11-20'), ('Josh Hart', 'NYK', '2026-11-20'), "
                "('Derrick White', 'BOS', '2026-11-20')")
    con.close()
    store.save_league({"league_id": LEAGUE, "name": "Test League", "my_team_id": TEAM, "teams": {"1": {"roster": [
        {"name": "Josh Hart", "editorial_team_abbr": "BOS"},       # traded since his last game
        {"name": "Derrick White", "editorial_team_abbr": "XYZ"},   # not a team: ignored
        {"name": "Payton Pritchard", "editorial_team_abbr": "BOS"},
    ]}}})
    assert watch.player_teams() == {"Derrick White": "BOS", "Josh Hart": "BOS", "Mikal Bridges": "NYK",
                                    "Payton Pritchard": "BOS"}


def test_player_teams_without_a_box_score_database():
    assert watch.player_teams() == {}


# --- roster-if-starting auto watchers -------------------------------------------------------------

def ris_wanted(reserved: dict[str, str], bench_if_not: list[str]) -> list[dict]:
    players = [{"player_id": "6044", "name": "Jalen Brunson", "nba_team": "NYK", "status": ""},
               {"player_id": "6021", "name": "Mikal Bridges", "nba_team": "NYK", "status": ""},
               {"player_id": "9999", "name": "Nikola Jokic", "nba_team": "DEN", "status": ""}]
    return services._ris_watchers({"league_id": LEAGUE}, TEAM, TODAY, players, reserved, bench_if_not)


def test_sync_auto_adds_a_starting_and_a_bench_watcher_per_player():
    assert watch.sync_auto(LEAGUE, TODAY, ris_wanted({"6044": "PG"}, ["6044"])) == []
    ws = {w["trigger"]: w for w in watch.watchers()}
    assert set(ws) == {"starts", "not_starting"}
    assert all(w["auto"] == "ris" and w["state"] == "watching" for w in ws.values())
    assert ws["starts"]["slot"] == "PG" and ws["not_starting"]["slot"] == "BN"
    assert ws["starts"]["trigger_name"] == "Jalen Brunson" and ws["starts"]["trigger_team"] == "NYK"


def test_sync_auto_keeps_unchanged_watchers_and_replaces_moved_ones():
    watch.sync_auto(LEAGUE, TODAY, ris_wanted({"6044": "PG"}, ["6044"]))
    ids = {w["trigger"]: w["id"] for w in watch.watchers()}
    watch.sync_auto(LEAGUE, TODAY, ris_wanted({"6044": "PG"}, ["6044"]))
    assert {w["trigger"]: w["id"] for w in watch.watchers()} == ids  # same plan: untouched
    watch.sync_auto(LEAGUE, TODAY, ris_wanted({"6044": "SG"}, ["6044"]))
    now = {w["trigger"]: w for w in watch.watchers()}
    assert now["starts"]["slot"] == "SG" and now["starts"]["id"] != ids["starts"]
    assert now["not_starting"]["id"] == ids["not_starting"]
    assert len(saved()) == 2


def test_sync_auto_keeps_a_moved_watchers_priority():
    watch.sync_auto(LEAGUE, TODAY, ris_wanted({"6044": "PG"}, []))
    watch.add(body(slot=watch.ANY_SLOT, player_id="5843", player_name="Josh Hart"))
    starts = watch._load()[0]
    assert [w["player_id"] for w in sorted(watch.watchers(), key=lambda w: w["priority"])] == ["6044", "5843"]
    watch.sync_auto(LEAGUE, TODAY, ris_wanted({"6044": watch.ANY_SLOT}, []))
    now = sorted(watch.watchers(), key=lambda w: w["priority"])
    assert [(w["player_id"], w["slot"]) for w in now] == [("6044", watch.ANY_SLOT), ("5843", watch.ANY_SLOT)]
    assert now[0]["id"] != starts["id"]


def test_sync_auto_removes_watchers_no_longer_planned_but_leaves_manual_ones():
    watch.add(body(slot="BN", player_id="5843", player_name="Josh Hart"))
    watch.sync_auto(LEAGUE, TODAY, ris_wanted({"6044": "PG"}, ["6044"]))
    watch.sync_auto(LEAGUE, TODAY, [])
    assert [w["player_name"] for w in watch.watchers()] == ["Josh Hart"]


def test_sync_auto_leaves_a_triggered_watcher_alone_and_adds_no_new_one():
    watch.sync_auto(LEAGUE, TODAY, ris_wanted({"6044": "PG"}, []))
    starts = watch._load()[0]
    starts["state"] = "done"
    watch.sync_auto(LEAGUE, TODAY, ris_wanted({"6044": "SG"}, []))
    assert [(w["id"], w["slot"], w["state"]) for w in watch.watchers()] == [(starts["id"], "PG", "done")]


def test_sync_auto_reports_players_it_could_not_watch():
    problems = watch.sync_auto(LEAGUE, TODAY, ris_wanted({"9999": "C"}, ["9999"]))
    assert len(problems) == 2
    assert problems[0].startswith("Nikola Jokic: no starting watcher (") and "has no game" in problems[0]
    assert problems[1].startswith("Nikola Jokic: no bench-if-not-starting watcher (")
    assert watch.watchers() == []


def test_sync_auto_goes_after_a_clashing_manual_watcher():
    watch.add(body(player_id="6021", player_name="Mikal Bridges"))  # Bridges into the empty PG spot
    watch.sync_auto(LEAGUE, TODAY, ris_wanted({"6044": "PG"}, []))
    prio = {w["player_name"]: w["priority"] for w in watch.watchers()}
    assert prio == {"Mikal Bridges": 1, "Jalen Brunson": 2}


def test_ris_bench_watcher_fires_on_a_verified_lineup_without_him(bbm: list[int]):
    """Josh Hart in NYK's verified lineup: his starts watcher fires and the bench one keeps watching."""
    players = [{"player_id": "5843", "name": "Josh Hart", "nba_team": "NYK", "status": ""}]
    watch.sync_auto(LEAGUE, TODAY, services._ris_watchers({"league_id": LEAGUE}, TEAM, TODAY, players,
                                                          {"5843": "SF"}, ["5843"]))
    watch._tick()
    states = {w["trigger"]: w["state"] for w in watch.watchers()}
    assert states == {"starts": "triggered", "not_starting": "watching"}


# --- auto-bench ------------------------------------------------------------------------------------

def test_ab_window_opens_hours_before_the_first_game_still_to_start(watch_state: dict):
    _clock.now = et(12, 59)  # first game still to start: 19:00, so checks from 13:00
    assert watch._ab_window() == (False, "checks start at 13:00 ET")
    _clock.now = et(13)
    assert watch._ab_window() == (True, "")


def test_ab_window_closes_once_the_last_game_started(watch_state: dict):
    watch_state["20261125"] = [event("NY", "BOS", et(19), "in"), event("LAL", "PHX", et(22), "pre")]
    _clock.now = et(21, 59)
    assert watch._ab_window() == (True, "")
    watch_state["20261125"][1]["status"]["type"]["state"] = "in"
    assert watch._ab_window() == (False, "no games left to start today")


def test_ab_tick_asks_for_each_included_leagues_team_page():
    save_league()
    store.save_league({"league_id": "2002", "name": "Other", "my_team_id": "5", "teams": {}})
    watch.set_autobench(True, 3, excluded=["2002"])
    watch._tick()
    fetches = watch.poll()["fetches"]
    assert fetches == [{"id": f"ab-{LEAGUE}", "url": yp.team_url(LEAGUE, TEAM, TODAY)}]
    watch.page(f"ab-{LEAGUE}", 200, fixture_text("watch_team_page.html"))
    _clock.advance(60)
    watch._tick()
    assert watch.poll()["fetches"] == []  # next check every_min (3) after the last
    _clock.advance(120)
    watch._tick()
    assert [f["id"] for f in watch.poll()["fetches"]] == [f"ab-{LEAGUE}"]


def test_ab_tick_does_nothing_outside_the_window_or_when_off():
    save_league()
    watch.set_autobench(False, 3, excluded=[])
    watch._tick()
    assert watch.poll()["fetches"] == []
    watch.set_autobench(True, 3, excluded=[])
    _clock.now = et(10)
    watch._tick()
    assert watch.poll()["fetches"] == []
    assert watch.autobench()["window"] == "checks start at 13:00 ET"


def ab_check(status: str = "GTD") -> dict:
    """One auto-bench check of my team page with Brunson's status set; returns the league's state."""
    html = fixture_text("watch_team_page.html").replace(
        '<span class="ysf-player-status F-injury">GTD</span>',
        f'<span class="ysf-player-status F-injury">{status}</span>' if status else "")
    watch.page(f"ab-{LEAGUE}", 200, html)
    return watch._ab_load()["leagues"][LEAGUE]


def test_auto_bench_benches_a_starter_who_turns_out_between_checks():
    save_league()
    first = ab_check("GTD")
    assert first["state"] == "idle"
    assert "Karl-Anthony Towns" in first["last"]  # already Out when first seen: left alone
    st = ab_check("O")
    assert st["state"] == "triggered" and st["pending"] == ["6044"] and st["date"] == TODAY
    assert "Jalen Brunson (GTD → O)" in st["log"][-1]
    assert watch.crawl.lineups[(LEAGUE, TEAM)]["date"] == TODAY
    run = watch.poll()["lineups"]
    assert run == [{"league_id": LEAGUE, "team_id": TEAM, "date": TODAY,
                    "watch": {"bench_out": True, "only": ["6044"], "il_swap": False}}]
    assert watch._ab_load()["leagues"][LEAGUE]["state"] == "sending"
    assert json.loads(watch.AB_PATH.read_text(encoding="utf-8"))["leagues"][LEAGUE]["state"] == "sending"


def test_auto_bench_healthy_to_out_counts_too():
    save_league()
    ab_check("")
    assert ab_check("INJ")["pending"] == ["6044"]


def test_auto_bench_ignores_a_starter_out_when_first_seen():
    save_league()
    assert ab_check("O")["state"] == "idle"


def test_auto_bench_does_not_bench_twice_on_the_same_day():
    save_league()
    ab_check("")
    watch._ab_league(LEAGUE)["benched"] = {TODAY: ["6044"]}  # benched once, put back in by hand
    st = ab_check("O")
    assert st["state"] == "idle" and "benched once" in st["last"]


def test_auto_bench_compares_with_yesterdays_last_check_but_not_older():
    save_league()
    st = watch._ab_league(LEAGUE)
    st["seen"] = {"date": "2026-11-24", "status": {"6044": ""}}
    assert ab_check("O")["state"] == "triggered"
    st = watch._ab_league(LEAGUE)
    st.update(state="idle", seen={"date": "2026-11-23", "status": {"6044": ""}})
    assert ab_check("O")["state"] == "idle"


def test_auto_bench_with_no_starter_left_to_play_keeps_checking():
    save_league()
    html = (fixture_text("watch_team_page.html").replace("<td>vs BOS</td>", "<td></td>"))
    watch.page(f"ab-{LEAGUE}", 200, html)
    st = watch._ab_league(LEAGUE)
    assert st["state"] == "idle" and "checking until the last tip-off" in st["last"]


def test_auto_bench_page_without_a_lineup_form_is_saved_for_a_look(data_dir: Path):
    save_league()
    watch.page(f"ab-{LEAGUE}", 200, "<html><body>maintenance</body></html>")
    assert watch._ab_league(LEAGUE)["last"] == "no lineup form"
    assert (data_dir / "raw" / f"autobench_{LEAGUE}.html").exists()


def test_auto_bench_waits_for_a_league_a_watcher_is_running_in():
    save_league()
    ab_check("")
    ab_check("O")
    watch._load().append(stored("w", "triggered", 1))
    run = watch.poll()["lineups"]
    assert [r["watch"].get("player_id") for r in run] == ["6044"]  # the watcher's change, not the benching
    assert watch._ab_league(LEAGUE)["state"] == "triggered"


def test_auto_bench_run_result_is_followed_and_remembered():
    save_league()
    ab_check("")
    ab_check("O")
    watch.poll()
    watch.crawl.status = CrawlState(state="done", started_at=_clock.time() + 1)
    watch.crawl.lineup_results = {LEAGUE: {"state": "changed", "message": "Test League: benched Jalen Brunson"}}
    _clock.advance(5)
    watch._tick()
    st = watch._ab_league(LEAGUE)
    assert st["state"] == "idle" and st["benched"] == {TODAY: ["6044"]}


def test_turning_auto_bench_off_cancels_a_pending_benching():
    save_league()
    ab_check("")
    ab_check("O")
    watch.set_autobench(False, 3, excluded=[])
    st = watch._ab_league(LEAGUE)
    assert st["state"] == "idle" and st["fetch_due"] is False
    assert watch.poll()["lineups"] == []


# --- more conditions ("and") ----------------------------------------------------------------

def also(*conds: tuple[str, str, str]) -> list[dict]:
    return [{"trigger_name": n, "trigger_team": t, "trigger": k} for n, t, k in conds]


def test_describe_joins_every_condition_with_and():
    w = body(also=also(("Jaylen Brown", "BOS", "out_or_gtd"), ("Kelly Oubre", "PHI", "starts")))
    assert watch.describe(w) == ("Jayson Tatum is ruled out and Jaylen Brown is ruled out or questionable and "
                                 "Kelly Oubre is in the verified starting lineup")


def test_each_yahoo_condition_gets_its_own_page():
    watch._load().append(stored("w", "watching", 1, also=also(("Joel Embiid", "PHI", "out"))))
    watch._tick()
    assert watch.poll()["fetches"] == [{"id": "w", "url": yp.team_players_url(LEAGUE, "BOS")},
                                       {"id": "w+1", "url": yp.team_players_url(LEAGUE, "PHI")}]
    watch.page("w+1", 200, fixture_text("watch_players_search.html"))
    _clock.advance(watch.FETCH_RETRY_S + 1)
    assert [f["id"] for f in watch.poll()["fetches"]] == ["w"]  # w+1 came back


def test_fires_only_once_every_condition_holds():
    watch._load().append(stored("w", "watching", 1, also=also(("Jaylen Brown", "BOS", "out_or_gtd"))))
    page = fixture_text("watch_players_search.html")  # Tatum O, Brown GTD
    watch.page("w", 200, page)
    w = by_id("w")
    assert w["state"] == "watching" and w["log"][-1].endswith("still waiting for: Jaylen Brown is ruled out or questionable")
    watch.page("w+1", 200, page)
    assert by_id("w")["state"] == "triggered"
    assert by_id("w")["log"][-1].endswith("all 2 conditions hold, moving Jalen Brunson to PG")
    assert by_id("w")["also"][0]["last_status"] == "GTD"


def test_a_condition_that_stops_holding_must_hold_again():
    watch._load().append(stored("w", "watching", 1, also=also(("Jaylen Brown", "BOS", "out"))))
    page = fixture_text("watch_players_search.html")
    watch.page("w", 200, page)  # Tatum O
    watch.page("w", 200, page.replace(">O<", "><"))  # Tatum back to healthy
    assert by_id("w")["met"] is False and "still waiting for: Jayson Tatum is ruled out" in by_id("w")["log"][-1]
    watch.page("w+1", 200, page.replace(">GTD<", ">O<"))  # Brown now out, Tatum isn't
    assert by_id("w")["state"] == "watching"


def test_one_condition_never_met_keeps_it_watching_until_the_deadline():
    watch._load().append(stored("w", "watching", 1, also=also(("Derrick White", "BOS", "out"))))
    page = fixture_text("watch_players_search.html")
    watch.page("w", 200, page)
    watch.page("w+1", 200, page)  # White is healthy
    assert by_id("w")["state"] == "watching"
    _clock.now = et(19, 1)
    watch._tick()
    assert by_id("w")["state"] == "expired"
    assert "Jayson Tatum is ruled out and Derrick White is ruled out didn't happen" in by_id("w")["log"][-1]


def test_lineup_and_yahoo_conditions_together(bbm: list[int]):
    watch._load().append(stored("w", "watching", 1, also=also(("Kelly Oubre", "PHI", "starts"))))
    watch._tick()  # Oubre verified starting; Tatum's page asked for
    w = by_id("w")
    assert w["also"][0]["met"] is True and w["state"] == "watching" and w["fetch_due"]
    assert "fetch_due" not in w["also"][0]
    assert [f["id"] for f in watch.poll()["fetches"]] == ["w"]
    watch.page("w", 200, fixture_text("watch_players_search.html"))
    assert by_id("w")["state"] == "triggered"


def test_two_lineup_conditions_read_the_page_once(bbm: list[int]):
    watch._load().append(stored("w", "watching", 1, trigger="starts", trigger_name="Kelly Oubre", trigger_team="PHI",
                                also=also(("Jayson Tatum", "BOS", "not_starting"))))
    watch._tick()
    assert len(bbm) == 1 and by_id("w")["state"] == "triggered"


def test_a_projected_lineup_leaves_its_condition_as_it_was(bbm: list[int]):
    watch._load().append(stored("w", "watching", 1, trigger="starts", trigger_name="Kelly Oubre", trigger_team="PHI",
                                also=also(("Luka Doncic", "LAL", "starts"))))
    watch._tick()
    w = by_id("w")
    assert w["met"] is True and "met" not in w["also"][0] and w["state"] == "watching"
    assert w["also"][0]["last_status"].startswith("projected:")


def test_check_validates_every_condition():
    res = watch.check(body(also=also(("Joel Embiid", "", "out"), ("Tyrese Maxey", "PHI", "dunks"), ("", "PHI", "out"))))
    assert "Pick Joel Embiid's NBA team" in res["errors"]
    assert "Unknown condition 'dunks'" in res["errors"]
    assert "Name the player of every condition" in res["errors"]
    many = also(*[(f"P{i}", "BOS", "out") for i in range(watch.MAX_CONDITIONS)])
    assert f"At most {watch.MAX_CONDITIONS} conditions" in watch.check(body(also=many))["errors"]


def test_check_warns_about_a_repeated_condition():
    res = watch.check(body(also=also(("Jayson Tatum", "BOS", "out"))))
    assert res["errors"] == [] and any("is there twice" in w for w in res["warnings"])


def test_check_times_every_lineup_condition(watch_state: dict):
    watch_state["20261125"].append(event("DEN", "LAC", et(22, 30)))
    res = watch.check(body(also=also(("Nikola Jokic", "DEN", "starts"))))  # confirmed ~22:00, Brunson plays at 19:00
    assert any(e.startswith("DEN's lineup is confirmed about 30 minutes before its game") for e in res["errors"])


def test_add_keeps_only_the_condition_fields_and_drops_an_empty_list():
    watch.add(body(also=[{"trigger_name": "Joel Embiid", "trigger_team": "PHI", "trigger": "out", "met": True}]))
    watch.add(body(player_id="9", player_name="Someone Else", slot="SG", also=[]))
    first, second = saved()
    assert first["also"] == [{**c, "join": "and"} for c in also(("Joel Embiid", "PHI", "out"))]
    assert "also" not in second


# --- "or" between conditions ("and" binds tighter) and the ⓘ scenarios --------------------------------

def test_groups_split_at_or_and_describe_brackets_them():
    w = body(also=[{"trigger_name": "Jaylen Brown", "trigger_team": "BOS", "trigger": "out"},
                   {"trigger_name": "Joel Embiid", "trigger_team": "PHI", "trigger": "out", "join": "or"}])
    assert [[c["trigger_name"] for c in g] for g in watch.groups(w)] == [["Jayson Tatum", "Jaylen Brown"], ["Joel Embiid"]]
    assert watch.describe(w) == "(Jayson Tatum is ruled out and Jaylen Brown is ruled out) or Joel Embiid is ruled out"


def test_or_fires_on_either_condition():
    watch._load().append(stored("w", "watching", 1, also=[{**also(("Jaylen Brown", "BOS", "out"))[0], "join": "or"}]))
    page = fixture_text("watch_players_search.html")  # Tatum O, Brown GTD
    watch.page("w+1", 200, page)  # Brown GTD: not out
    assert by_id("w")["state"] == "watching"
    watch.page("w", 200, page)  # Tatum O: enough on its own
    assert by_id("w")["state"] == "triggered"
    assert by_id("w")["log"][-1].endswith("Jayson Tatum is ruled out, moving Jalen Brunson to PG")


def test_and_binds_tighter_than_or():
    """Tatum and Brown, or Embiid: Tatum out alone isn't enough."""
    watch._load().append(stored("w", "watching", 1, also=[
        *also(("Jaylen Brown", "BOS", "out")), {**also(("Joel Embiid", "PHI", "out"))[0], "join": "or"}]))
    page = fixture_text("watch_players_search.html")
    watch.page("w", 200, page)  # Tatum O
    assert by_id("w")["state"] == "watching"
    watch.page("w+2", 200, page.replace("Jayson Tatum", "Joel Embiid"))  # Embiid O
    assert by_id("w")["state"] == "triggered"


def test_check_with_or_only_warns_about_a_branch_that_can_never_hold(watch_state: dict):
    watch_state["20261125"].append(event("DEN", "LAC", et(22, 30)))
    late = {**also(("Nikola Jokic", "DEN", "starts"))[0], "join": "or"}
    res = watch.check(body(also=[late]))  # Jokic's lineup comes too late, but Tatum can still trigger it
    assert res["errors"] == []
    assert any(w.startswith("DEN's lineup is confirmed") and "the other \"or\" conditions still can" in w
               for w in res["warnings"])
    res = watch.check(body(trigger="starts", trigger_name="Nikola Jokic", trigger_team="DEN",
                           also=[{**also(("Jamal Murray", "DEN", "starts"))[0], "join": "or"}]))
    assert len(res["errors"]) == 2  # both branches too late: it can't work


def test_check_and_listing_explain_the_scenarios():
    res = watch.check(body(also=[{**also(("Jaylen Brown", "BOS", "out"))[0], "join": "or"}]))
    text = "\n".join(res["scenarios"])
    assert "If Jayson Tatum is ruled out → it moves Jalen Brunson into PG." in text
    assert "If Jaylen Brown is ruled out → it moves Jalen Brunson into PG." in text
    assert "Any one of those is enough" in text and "until 19:00 ET" in text
    watch.add(body(bench_id="7000", bench_name="Luka Doncic", bench_team="LAL"))
    [w] = watch.listing()
    assert any("Luka Doncic goes to the bench" in x for x in w["scenarios"])
    assert any(x.startswith("If nothing holds by 19:00 ET, it ends") for x in w["scenarios"])


def il_check(hart: str, with_il: bool = True) -> dict:
    """An auto-bench check where Josh Hart (BN, IL-eligible) has the given status, and (with_il) Mitchell
    Robinson sits in IL, healthy, with a game."""
    html = fixture_text("watch_team_page.html").replace(
        '<span class="ysf-player-status F-injury">O</span> <span>NYK - SG,SF</span>',
        (f'<span class="ysf-player-status F-injury">{hart}</span> ' if hart else "") + "<span>NYK - SG,SF</span>").replace(
        '<option value="SF">SF</option></select>', '<option value="SF">SF</option><option value="IL">IL</option></select>')
    if with_il:
        html = html.replace("</tbody>", '<tr><td>IL</td><td class="player"><a href="https://sports.yahoo.com/nba/players/'
                            '5700">Mitchell Robinson</a> <span>NYK - C</span></td><td>vs BOS</td><td><select name="5700">'
                            '<option value="IL" selected="selected">IL</option><option value="BN">BN</option>'
                            '<option value="C">C</option></select></td></tr></tbody>')
    watch.page(f"ab-{LEAGUE}", 200, html)
    return watch._ab_load()["leagues"][LEAGUE]


def test_auto_bench_with_the_il_swap_also_acts_on_a_bench_player_turning_out():
    save_league()
    watch.set_il_pick(LEAGUE, True)  # any healthy IL player
    il_check("")
    st = il_check("O")
    assert st["state"] == "triggered" and st["pending"] == ["5843"]
    assert "swapping in a healthy IL player" in st["log"][-1]
    (run,) = watch.poll()["lineups"]
    assert run["watch"] == {"bench_out": True, "only": ["5843"], "il_swap": True}


def test_auto_bench_bench_player_turning_out_is_left_alone_without_the_swap_or_a_healthy_il_player():
    save_league()
    il_check("")
    assert il_check("O")["state"] == "idle"  # IL swap off
    watch.set_il_pick(LEAGUE, True)
    watch._ab_league(LEAGUE)["seen"] = {}
    il_check("", with_il=False)
    assert il_check("O", with_il=False)["state"] == "idle"  # nobody healthy in IL


def test_il_swap_is_set_per_league():
    save_league()
    store.save_league({"league_id": "2002", "name": "Other", "my_team_id": "5", "teams": {}})
    leagues = {lg["league_id"]: lg for lg in watch.set_il_pick(LEAGUE, True)["leagues"]}
    assert leagues[LEAGUE]["il_pick"] == {"player_id": "", "name": ""} and leagues["2002"]["il_pick"] is None
    assert json.loads(watch.AB_PATH.read_text(encoding="utf-8"))["il_pick"] == {LEAGUE: {"player_id": "", "name": ""}}
    watch._ab_league("2002")
    run = lambda lid: watch._il_back(watch._ab_load(), lid)  # noqa: E731
    assert run(LEAGUE) == {} and run("2002") == {}  # any: no player named
    watch.set_il_pick(LEAGUE, False)
    assert watch.autobench()["leagues"][0]["il_pick"] is None


def test_the_old_all_leagues_il_switch_turns_into_any_healthy_player_per_league(data_dir: Path):
    watch.AB_PATH.write_text(json.dumps({"enabled": True, "il_swap": True, "leagues": {"7": {"state": "idle"}}}))
    watch._ab = None
    ab = watch._ab_load()
    assert "il_swap" not in ab and ab["il_pick"] == {"7": {"player_id": "", "name": ""}}
    watch.AB_PATH.write_text(json.dumps({"il_swap": False, "il_pick": {"8": {"player_id": "9", "name": "N"}}, "leagues": {"7": {}}}))
    watch._ab = None
    assert watch._ab_load()["il_pick"] == {"8": {"player_id": "9", "name": "N"}}  # a pick made before: it's on now


def test_auto_bench_il_pick_limits_the_swap_to_that_player():
    save_league()
    watch.set_il_pick(LEAGUE, True, "9999", "Somebody Else")  # not the one in IL: no swap possible, BN player left alone
    il_check("")
    assert il_check("O")["state"] == "idle"
    watch.set_il_pick(LEAGUE, True, "5700", "Mitchell Robinson")
    watch._ab_league(LEAGUE)["seen"] = {}
    il_check("")
    assert il_check("O")["state"] == "triggered"
    (run,) = watch.poll()["lineups"]
    assert run["watch"] == {"bench_out": True, "only": ["5843"], "il_swap": True,
                            "il_back": ["5700"], "il_back_name": "Mitchell Robinson"}
    league = watch.autobench()["leagues"][0]
    assert league["il_pick"] == {"player_id": "5700", "name": "Mitchell Robinson"}
    assert league["il_players"] == [{"player_id": "5700", "name": "Mitchell Robinson", "slot": "IL", "status": ""}]
    watch.set_il_pick(LEAGUE, False)
    assert watch.autobench()["leagues"][0]["il_pick"] is None


def test_il_players_come_from_the_league_roster_before_any_lineup_read():
    store.save_league({"league_id": LEAGUE, "name": "Test League", "my_team_id": TEAM, "teams": {TEAM: {"roster": [
        {"player_id": "1", "name": "In IL", "selected_position": "IL", "status": "O"},
        {"player_id": "2", "name": "Starter", "selected_position": "PG", "status": ""}]}}})
    assert watch._il_players(LEAGUE) == [{"player_id": "1", "name": "In IL", "slot": "IL", "status": "O"}]


# --- permanent watchers (Set lineups): remade every day his team plays ------------------------------

def perm(**kw) -> dict:
    """Brunson (NYK) into any open spot when his teammate Josh Hart is out."""
    return {"player_id": "6044", "player_name": "Jalen Brunson", "nba_team": "NYK", "slot": "ANY",
            "conditions": [{"trigger_name": "Josh Hart", "trigger_team": "NYK", "trigger": "out"}], "every_min": 2, **kw}


def lineup(**kw) -> list[dict]:
    return [{"player_id": "6044", "name": "Jalen Brunson", "nba_team": "NYK", "status": "", "playing": True,
             "locked": False, **kw}]


@pytest.fixture
def teams(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """watch.player_teams() as the box scores / Yahoo rosters would give it (editable per test)."""
    known = {"Josh Hart": "NYK", "Jayson Tatum": "BOS"}
    monkeypatch.setattr(watch, "player_teams", lambda: known)
    return known


def test_permanent_watcher_refuses_a_condition_on_another_teams_player(teams: dict[str, str]):
    """Tatum's Celtics don't play every day the Knicks do: on such a day the watcher couldn't be checked."""
    tatum = {"trigger_name": "Jayson Tatum", "trigger_team": "BOS", "trigger": "out"}
    for conds in ([tatum], [perm()["conditions"][0], tatum]):
        with pytest.raises(ValueError, match="Jayson Tatum plays for BOS.*can't be permanent"):
            watch.add_permanent(LEAGUE, perm(conditions=conds))
    # His team as the stats know it wins over the one picked (he can't be passed off as a Knick).
    with pytest.raises(ValueError, match="can't be permanent"):
        watch.add_permanent(LEAGUE, perm(conditions=[{**tatum, "trigger_team": "NYK"}]))
    assert watch.permanent() == [] and not watch.PERM_PATH.exists()


def test_permanent_watcher_refuses_a_given_spot(teams: dict[str, str]):
    with pytest.raises(ValueError, match="any open spot or to the bench"):
        watch.add_permanent(LEAGUE, perm(slot="PG"))


def test_permanent_watcher_is_made_each_day_he_plays_and_removed_with_it(teams: dict[str, str]):
    [t] = watch.add_permanent(LEAGUE, perm())
    assert watch.sync_permanent(LEAGUE, TEAM, TODAY, lineup(playing=False)) == []
    assert watch.watchers() == []  # no game: nothing to watch
    assert watch.sync_permanent(LEAGUE, TEAM, TODAY, lineup()) == []
    [w] = watch.watchers()
    assert (w["permanent"], w["slot"], w["trigger_name"], w["state"]) == (t["id"], "ANY", "Josh Hart", "watching")
    watch.sync_permanent(LEAGUE, TEAM, TODAY, lineup())
    assert len(watch.watchers()) == 1  # once a day
    watch.remove_permanent(LEAGUE, "6044")
    assert watch.permanent() == [] and watch.watchers() == []


def test_permanent_watcher_skips_a_day_after_a_teammate_is_traded(teams: dict[str, str]):
    watch.add_permanent(LEAGUE, perm())
    teams["Josh Hart"] = "BOS"
    problems = watch.sync_permanent(LEAGUE, TEAM, TODAY, lineup())
    assert problems == ["Jalen Brunson: permanent watcher not set today, Josh Hart isn't on his team (NYK) any more"]
    assert watch.watchers() == []


def test_a_permanent_watchers_scenarios_say_each_day_acts_until_that_days_game(teams: dict[str, str]):
    watch.add_permanent(LEAGUE, perm())
    watch.sync_permanent(LEAGUE, TEAM, TODAY, lineup())
    [w] = watch.listing()
    assert w["scenarios"][0].endswith("Each day's acts until that day's NYK game starts (2026-11-25's, the one below: "
                                      "19:00 ET). The times below are for that day.")
    assert "If Josh Hart is ruled out → it moves Jalen Brunson into any open spot." in w["scenarios"]


# --- editing a watcher (Set lineups' "edit") -------------------------------------------------------

def test_editing_a_watcher_replaces_it_in_its_place_without_clashing_with_itself():
    watch.add(body())  # Brunson into PG if Tatum is out
    watch.add(body(player_id="6021", player_name="Mikal Bridges", slot="ANY"))
    first = watch.watchers()[0]
    edit = body(slot="SG", trigger_name="Jaylen Brown", replaces=first["id"])
    assert watch.check(edit)["conflicts"] == []  # moving Brunson elsewhere doesn't clash with his old watcher
    watch.add(edit)
    ws = sorted(watch.watchers(), key=lambda w: w["priority"])
    assert [(w["player_name"], w["slot"], w["priority"]) for w in ws] == [("Jalen Brunson", "SG", 1), ("Mikal Bridges", "ANY", 2)]
    assert first["id"] not in {w["id"] for w in ws} and "replaces" not in ws[0]
    assert ws[0]["trigger_name"] == "Jaylen Brown" and "edited" in ws[0]["log"][0]


def test_a_watcher_that_already_acted_cant_be_edited():
    watch._load().append(stored("d1", "done", 1))
    with pytest.raises(ValueError, match="can't be edited"):
        watch.add(body(slot="SG", replaces="d1"))
    with pytest.raises(KeyError):
        watch.add(body(replaces="gone"))
    assert [w["id"] for w in watch.watchers()] == ["d1"]


def test_editing_a_permanent_watcher_keeps_its_id_and_remakes_only_a_waiting_day(teams: dict[str, str]):
    [t] = watch.add_permanent(LEAGUE, perm())
    watch.sync_permanent(LEAGUE, TEAM, TODAY, lineup())
    starts = [{"trigger_name": "Josh Hart", "trigger_team": "NYK", "trigger": "not_starting"}]
    [t2] = watch.add_permanent(LEAGUE, perm(conditions=starts, slot="BN"))
    assert t2["id"] == t["id"] and t2["slot"] == "BN"
    assert watch.watchers() == []  # today's, still waiting, went with the old conditions...
    watch.sync_permanent(LEAGUE, TEAM, TODAY, lineup())
    [w] = watch.watchers()  # ...and is made again from the new ones
    assert (w["permanent"], w["slot"], w["trigger"]) == (t["id"], "BN", "not_starting")
    w_saved = watch._load()[0]
    w_saved["state"] = "done"  # it acted today: a change doesn't make a second one today
    watch.add_permanent(LEAGUE, perm())
    watch.sync_permanent(LEAGUE, TEAM, TODAY, lineup())
    assert [x["state"] for x in watch.watchers()] == ["done"]
