"""Tests for ftna.crawl: the lineup logic (watchers, place_player, auto-bench) and the Crawl download queue."""
from datetime import datetime
from urllib.parse import parse_qsl

import pytest

from ftna import crawl as cr
from ftna import stattracker, store
from ftna import yahoo_pages as yp

LEAGUE = "1001"
MY_TEAM = "3"


# --- helpers -----------------------------------------------------------------------------------------------

def fixed_now(monkeypatch: pytest.MonkeyPatch, when: str) -> None:
    """crawl.datetime.now() returns this New York time."""
    moment = datetime.fromisoformat(when).replace(tzinfo=cr.ET)

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

    monkeypatch.setattr(cr, "datetime", Fixed)


def player(pid: str, slot: str, options: list[str], opponent: str = "@BOS", locked: bool = False,
           status: str = "") -> dict:
    """A player as yahoo_pages.parse_lineup_form returns him."""
    return {"player_id": pid, "name": f"Player {pid}", "slot": slot, "options": [] if locked else options,
            "locked": locked, "opponent": opponent, "nba_team": "LAL", "status": status}


def form(*players: dict, empty: list[str] | None = None) -> dict:
    fields = [["crumb", "x"], ["date", "2026-11-25"]] + [[p["player_id"], p["slot"]] for p in players
                                                          if not p["locked"]]
    return {"action": f"/nba/{LEAGUE}/{MY_TEAM}/editroster", "date": "2026-11-25", "fields": fields,
            "players": list(players), "empty": empty or []}


def lineup_row(pid: str, name: str, slot: str, options: list[str], opp: str = "@BOS", status: str = "",
               locked: bool = False) -> str:
    mark = f'<span class="ysf-player-status">{status}</span>' if status else ""
    select = "" if locked else f'<select name="{pid}">' + "".join(
        f'<option value="{o}"{" selected" if o == slot else ""}>{o}</option>' for o in options) + "</select>"
    return (f'<tr><td>{slot}</td><td><a href="/nba/players/{pid}">{name}</a>{mark} <span>LAL - PG</span></td>'
            f"<td>{opp}</td><td>{select}</td></tr>")


def lineup_page(slots: dict[str, str] | None = None, signed_out: bool = False) -> str:
    """My team page with a lineup form: Al One (PG, game), Bo Two (BN, no game), Cy Three (C, game, Out),
    Di Four (SG, locked) and an empty SF spot. ``slots`` overrides where the unlocked players are."""
    s = {"101": "PG", "102": "BN", "103": "C", **(slots or {})}
    rows = (lineup_row("101", "Al One", s["101"], ["PG", "SG", "BN"])
            + lineup_row("102", "Bo Two", s["102"], ["PG", "SF", "BN"], opp="")
            + lineup_row("103", "Cy Three", s["103"], ["C", "BN"], status="O")
            + lineup_row("104", "Di Four", "SG", [], locked=True)
            + "<tr><td>SF</td><td>(Empty)</td><td></td><td></td></tr>")
    header = '<a href="https://login.yahoo.com/">Sign in</a>' if signed_out else ""
    return (f'<html><body>{header}<form id="roster-edit-form" action="/nba/{LEAGUE}/{MY_TEAM}/editroster" '
            'method="post"><input type="hidden" name="crumb" value="secret">'
            '<input type="hidden" name="date" value="2026-11-25"><table><thead><tr><th>Pos</th><th>Player</th>'
            f"<th>Opp</th><th>Action</th></tr></thead><tbody>{rows}</tbody></table></form></body></html>")


def seed_league(league_id: str = LEAGUE, scoring: str = "Rotisserie", **extra) -> dict:
    league = {"league_id": league_id, "name": "Fake League", "my_team_id": MY_TEAM, "scoring_type": scoring,
              "warnings": [], "teams": {"1": {"name": "Alpha"}, "2": {"name": "Beta"}}, **extra}
    store.save_league(league)
    return league


def running(*jobs: tuple[str, dict]) -> cr.Crawl:
    """A crawl in the running state with these (kind, fields) jobs queued."""
    c = cr.Crawl()
    c.status = cr.CrawlState(state="running")
    for kind, kw in jobs:
        c._add(f"https://example.test/{kind}/{len(c._queue)}", kind, **kw)
    return c


def answer(c: cr.Crawl, job: cr.Job, html: str = "<html></html>", status: int = 200, url: str | None = None,
           error: str = "") -> cr.Job | None:
    return c.submit(job.id, status, url or job.url, html, error)


# --- plays_today / bench_out_moves ---------------------------------------------------------------------------

def test_plays_today_needs_an_opponent_and_a_status_that_isnt_out() -> None:
    assert cr.plays_today(player("1", "PG", ["PG"], opponent="@BOS"))
    assert cr.plays_today(player("1", "PG", ["PG"], status="GTD"))  # questionable still plays
    assert not cr.plays_today(player("1", "PG", ["PG"], opponent=""))
    for out in ("O", "INJ", "SUSP"):
        assert not cr.plays_today(player("1", "PG", ["PG"], status=out))


def test_bench_out_moves_benches_only_unlocked_starters_marked_out_with_a_game() -> None:
    f = form(
        player("1", "PG", ["PG", "BN"], status="O"),             # benched
        player("2", "C", ["C", "BN"], status="INJ"),             # benched
        player("3", "SG", [], status="O", locked=True),          # game started: stays
        player("4", "BN", ["PG", "BN"], status="O"),             # already on the bench
        player("5", "SF", ["SF", "BN"], status="O", opponent=""),  # no game: nothing to lose
        player("6", "PF", ["PF", "BN"], status="GTD"),           # not out
    )
    assert cr.bench_out_moves(f) == {"1": "BN", "2": "BN"}
    assert cr.bench_out_moves(f, only=["2"]) == {"2": "BN"}
    assert cr.bench_out_moves(f, only=[]) == {}


# --- place_player ---------------------------------------------------------------------------------------

def test_place_player_uses_an_empty_spot_without_touching_anyone() -> None:
    f = form(player("me", "BN", ["PG", "BN"]), player("x", "SG", ["SG", "BN"], opponent=""), empty=["PG"])
    assert cr.place_player(f, "me") == {"me": "PG"}


def test_place_player_benches_a_starter_without_a_game_to_make_room() -> None:
    f = form(player("me", "BN", ["PG", "BN"]), player("x", "PG", ["PG", "BN"], opponent=""))
    assert cr.place_player(f, "me") == {"me": "PG", "x": "BN"}


def test_place_player_moves_a_player_with_a_game_rather_than_bench_someone() -> None:
    # Benching z (no game) for Util costs 1 + 3; moving y from C to the empty PF and taking C costs 2.
    f = form(player("me", "BN", ["C", "Util", "BN"]),
             player("y", "C", ["C", "PF", "BN"]),
             player("z", "Util", ["Util", "BN"], opponent=""), empty=["PF"])
    assert cr.place_player(f, "me") == {"me": "C", "y": "PF"}


def test_place_player_never_benches_a_player_with_a_game() -> None:
    f = form(player("me", "BN", ["PG", "BN"]), player("x", "PG", ["PG", "BN"]))
    with pytest.raises(ValueError, match="no spot for Player me"):
        cr.place_player(f, "me")


def test_place_player_treats_a_starter_marked_out_as_benchable() -> None:
    f = form(player("me", "BN", ["PG", "BN"]), player("x", "PG", ["PG", "BN"], status="O"))
    assert cr.place_player(f, "me") == {"me": "PG", "x": "BN"}


def test_place_player_leaves_locked_spots_alone() -> None:
    f = form(player("me", "BN", ["PG", "BN"]), player("x", "PG", [], opponent="", locked=True))
    with pytest.raises(ValueError):
        cr.place_player(f, "me")
    f = form(player("me", "BN", ["PG", "SG", "BN"]), player("x", "PG", [], opponent="", locked=True),
             empty=["SG"])
    assert cr.place_player(f, "me") == {"me": "SG"}


def test_place_player_takes_the_preferred_spot_when_costs_tie() -> None:
    f = form(player("me", "BN", ["PG", "SG", "BN"]), empty=["PG", "SG"])
    assert cr.place_player(f, "me", prefer="SG") == {"me": "SG"}
    assert cr.place_player(f, "me", prefer="PG") == {"me": "PG"}


def test_place_player_fewest_changes_beat_the_preferred_spot() -> None:
    # SG is preferred but held by a player with a game who can only play SG: PG (empty) it is.
    f = form(player("me", "BN", ["PG", "SG", "BN"]), player("y", "SG", ["SG", "BN"]), empty=["PG"])
    assert cr.place_player(f, "me", prefer="SG") == {"me": "PG"}


def test_place_player_keeps_protected_players_active_even_without_a_game() -> None:
    f = form(player("me", "BN", ["PG", "SG", "BN"]),
             player("x", "PG", ["PG", "BN"], opponent=""),
             player("z", "SG", ["SG", "BN"], opponent=""))
    assert cr.place_player(f, "me") == {"me": "PG", "x": "BN"}
    assert cr.place_player(f, "me", protected=["x"]) == {"me": "SG", "z": "BN"}


def test_place_player_may_shift_a_protected_player_to_another_active_spot() -> None:
    # Documented: protected players keep an active spot but may move between spots they can play.
    f = form(player("me", "BN", ["SG", "BN"]), player("p", "SG", ["SG", "PG", "BN"], opponent=""),
             empty=["PG"])
    assert cr.place_player(f, "me", protected=["p"]) == {"me": "SG", "p": "PG"}


def test_place_player_keeps_room_for_reserved_players_by_priority() -> None:
    f = form(player("me", "BN", ["PG", "SG", "BN"]),
             player("w1", "BN", ["SG", "BN"]),
             player("w2", "BN", ["PG", "BN"]), empty=["PG", "SG"])
    assert cr.place_player(f, "me") == {"me": "PG"}
    assert cr.place_player(f, "me", reserve=["w2"]) == {"me": "SG"}
    # Only one of them still fits: the first in priority keeps his spot, and nobody else is moved now.
    assert cr.place_player(f, "me", reserve=["w1", "w2"]) == {"me": "PG"}
    assert cr.place_player(f, "me", reserve=["w2", "w1"]) == {"me": "SG"}


def test_place_player_bumps_a_lower_priority_watchers_player_only_when_nothing_else_fits() -> None:
    f = form(player("me", "BN", ["PG", "SG", "BN"]),
             player("lo1", "PG", ["PG", "BN"]), player("lo2", "SG", ["SG", "BN"]))
    with pytest.raises(cr.NoSpot):  # both have a game: never benched without bumpable
        cr.place_player(f, "me")
    # Best priority first: the last (lo2) goes.
    assert cr.place_player(f, "me", bumpable=["lo1", "lo2"]) == {"me": "SG", "lo2": "BN"}
    assert cr.place_player(f, "me", bumpable=["lo2", "lo1"]) == {"me": "PG", "lo1": "BN"}
    # An empty spot or a player without a game goes first.
    f2 = form(*f["players"], empty=["SG"])
    assert cr.place_player(f2, "me", bumpable=["lo1"]) == {"me": "SG"}
    f3 = form(player("me", "BN", ["PG", "SG", "BN"]), player("lo1", "PG", ["PG", "BN"]),
              player("idle", "SG", ["SG", "BN"], opponent=""))
    assert cr.place_player(f3, "me", bumpable=["lo1"]) == {"me": "SG", "idle": "BN"}


def test_place_player_never_bumps_to_keep_room_for_waiting_players() -> None:
    f = form(player("me", "BN", ["PG", "SG", "BN"]), player("lo", "PG", ["PG", "BN"]),
             player("w", "BN", ["SG", "BN"]), empty=["SG"])
    assert cr.place_player(f, "me", bumpable=["lo"], reserve=["w"]) == {"me": "SG"}


# --- watch_moves ----------------------------------------------------------------------------------------

def test_watch_moves_refuses_a_player_no_longer_on_the_roster() -> None:
    with pytest.raises(ValueError, match="isn't on the roster"):
        cr.watch_moves(form(player("a", "PG", ["PG"])), {"player_id": "gone", "slot": "PG"})


def test_watch_moves_is_empty_when_already_there_or_already_active_for_any() -> None:
    f = form(player("me", "PG", ["PG", "SG", "BN"]))
    assert cr.watch_moves(f, {"player_id": "me", "slot": "PG"}) == {}
    assert cr.watch_moves(f, {"player_id": "me", "slot": cr.ANY_SLOT}) == {}


def test_watch_moves_refuses_protected_or_locked_players() -> None:
    f = form(player("me", "BN", ["PG", "BN"]), empty=["PG"])
    with pytest.raises(ValueError, match="higher-priority watcher"):
        cr.watch_moves(f, {"player_id": "me", "slot": "PG", "protected": ["me"]})
    f = form(player("me", "BN", [], locked=True), empty=["PG"])
    with pytest.raises(ValueError, match="game has started"):
        cr.watch_moves(f, {"player_id": "me", "slot": "PG"})


def test_watch_moves_bench_target_benches_the_player() -> None:
    f = form(player("me", "PG", ["PG", "BN"]))
    assert cr.watch_moves(f, {"player_id": "me", "slot": "BN"}) == {"me": "BN"}


def test_watch_moves_undo_benches_him_and_puts_back_the_player_he_replaced() -> None:
    f = form(player("me", "PG", ["PG", "BN"]), player("back", "BN", ["PG", "SG", "BN"]))
    assert cr.watch_moves(f, {"player_id": "me", "slot": "BN", "restore_id": "back"}) == {"me": "BN", "back": "PG"}
    f = form(player("me", "PG", ["PG", "BN"]), player("back", "SG", ["PG", "SG", "BN"]))  # already back in: left alone
    assert cr.watch_moves(f, {"player_id": "me", "slot": "BN", "restore_id": "back"}) == {"me": "BN"}


def test_watch_moves_benches_the_chosen_player_even_if_he_plays() -> None:
    f = form(player("me", "BN", ["PG", "BN"]), player("x", "PG", ["PG", "BN"]))
    assert cr.watch_moves(f, {"player_id": "me", "slot": "PG", "bench_id": "x"}) == {"me": "PG", "x": "BN"}


def test_watch_moves_fills_a_still_empty_spot() -> None:
    f = form(player("me", "BN", ["PG", "BN"]), player("x", "SG", ["SG", "PG", "BN"]), empty=["PG"])
    # x (chosen) moved away to SG since: nobody needs benching.
    assert cr.watch_moves(f, {"player_id": "me", "slot": "PG", "bench_id": "x"}) == {"me": "PG"}


def test_watch_moves_benches_a_lower_priority_watchers_player() -> None:
    f = form(player("me", "BN", ["PG", "BN"]), player("low", "PG", ["PG", "BN"]))
    watch = {"player_id": "me", "slot": "PG", "bench_id": "", "may_bench": ["low"]}
    assert cr.watch_moves(f, watch) == {"me": "PG", "low": "BN"}
    with pytest.raises(ValueError):  # without may_bench, a player with a game is never benched
        cr.watch_moves(f, {"player_id": "me", "slot": "PG", "bench_id": ""})


def test_watch_moves_falls_back_to_place_player_when_the_chosen_spot_is_locked() -> None:
    f = form(player("me", "BN", ["PG", "SG", "BN"]), player("x", "PG", [], locked=True), empty=["SG"])
    assert cr.watch_moves(f, {"player_id": "me", "slot": "PG", "bench_id": "x"}) == {"me": "SG"}


def test_watch_moves_any_slot_uses_place_player_with_reserve() -> None:
    f = form(player("me", "BN", ["PG", "SG", "BN"]), player("w", "BN", ["PG", "BN"]), empty=["PG", "SG"])
    assert cr.watch_moves(f, {"player_id": "me", "slot": cr.ANY_SLOT, "reserve": ["w"]}) == {"me": "SG"}


# --- Crawl: queue and slots --------------------------------------------------------------------------------

def test_start_refresh_hands_out_the_home_page() -> None:
    c = cr.Crawl()
    job = c.start(None, history=False)
    assert job is not None and job.kind == "home" and job.url == yp.home_url()
    assert c.status.state == "running" and c.status.pages_total == 1
    assert c.next() is None  # the home page is out and decides what comes next


def test_next_hands_out_queued_pages_in_parallel_and_waits_while_pages_are_out() -> None:
    c = running(("lineup", {"league_id": LEAGUE}), ("lineup", {"league_id": LEAGUE}),
                ("lineup", {"league_id": LEAGUE}))
    jobs = [c.next(), c.next(), c.next()]
    assert len({j.id for j in jobs}) == 3
    assert c.next() is None and c.status.state == "running"  # all out, none queued: wait
    assert answer(c, jobs[0], status=404) is None
    assert answer(c, jobs[1], status=404) is None
    assert c.status.state == "running"
    assert answer(c, jobs[2], status=404) is None
    assert c.status.state == "done" and c.status.message == "Refreshed 3 pages"
    assert len(c.status.warnings) == 3 and "answered HTTP 404" in c.status.warnings[0]


def test_pushback_slows_down_and_retries_the_page_once() -> None:
    c = running(("lineup", {"league_id": LEAGUE}), ("lineup", {"league_id": LEAGUE}))
    first, second = c.next(), c.next()
    assert answer(c, first, status=429) is None  # slow: one page at a time, and second is still out
    assert c.status.slow and "slowed down" in c.status.warnings[0]
    assert c.status.pages_done == 0
    again = answer(c, second, status=404)
    assert again is not None and again.id == first.id and again.tries == 1
    assert c.next() is None  # slow: never two out at once
    assert answer(c, again, status=503) is None  # retried only once
    assert c.status.state == "done"
    assert any("HTTP 503" in w for w in c.status.warnings)
    assert sum("slowed down" in w for w in c.status.warnings) == 1


def test_slow_mode_still_hands_out_the_next_page_once_nothing_is_out() -> None:
    c = running(("lineup", {"league_id": LEAGUE}), ("lineup", {"league_id": LEAGUE}))
    c.status.slow = True
    first = c.next()
    assert c.next() is None
    nxt = answer(c, first, status=404)
    assert nxt is not None and nxt.id != first.id


def test_login_redirect_fails_the_run() -> None:
    c = running(("lineup", {"league_id": LEAGUE}), ("lineup", {"league_id": LEAGUE}))
    job = c.next()
    assert answer(c, job, url="https://login.yahoo.com/?done=x") is None
    assert c.status.state == "failed" and "login" in c.status.message
    assert c.next() is None


def test_signed_out_page_only_warns_for_reads_but_fails_a_lineup_change() -> None:
    signed_out = '<html><a href="https://login.yahoo.com">Sign in</a></html>'
    c = running(("lineup", {"league_id": LEAGUE, "team_id": "1", "date": "2026-10-21"}),
                ("lineup", {"league_id": LEAGUE, "team_id": "1", "date": "2026-10-22"}))
    second = answer(c, c.next(), signed_out)
    assert answer(c, second, signed_out) is None
    assert c.status.state == "done"
    assert c.status.warnings == [cr._SIGNED_OUT]  # once
    assert store.load_lineup(LEAGUE, "1", "2026-10-21") == []  # still read

    seed_league()
    c = cr.Crawl()
    job = c.start(None, False, lineups=[{"league_id": LEAGUE, "team_id": MY_TEAM, "moves": {"102": "PG"}}])
    assert answer(c, job, lineup_page(signed_out=True)) is None
    assert c.status.state == "failed" and c.status.message == cr._SIGNED_OUT


def test_submit_ignores_unknown_jobs_and_saves_each_page_raw(data_dir) -> None:
    c = running(("lineup", {"league_id": LEAGUE, "team_id": "2", "date": "2026-10-21"}))
    job = c.next()
    assert c.submit(999, 200, "u", "<html></html>") is None and c.status.pages_done == 0
    answer(c, job, "<html>page</html>")
    assert (data_dir / "raw" / f"lineup_{LEAGUE}_2.html").read_text() == "<html>page</html>"


def test_a_page_that_cannot_be_read_is_a_warning_not_a_failure() -> None:
    c = running(("standings", {"league_id": "missing"}), ("lineup", {"league_id": LEAGUE}))
    nxt = answer(c, c.next())
    assert nxt is not None and nxt.kind == "lineup"
    assert c.status.state == "running" and c.status.warnings[0].startswith("Could not read")


def test_cancel_fails_the_run_and_ignores_pages_still_out() -> None:
    c = running(("lineup", {"league_id": LEAGUE}), ("lineup", {"league_id": LEAGUE}))
    job = c.next()
    c.cancel("Stopped by you")
    assert c.status.state == "failed" and c.status.message == "Stopped by you"
    assert answer(c, job) is None and c.next() is None
    assert c.status.pages_done == 0
    c.cancel("again")  # not running any more: no change
    assert c.status.message == "Stopped by you"


def test_raw_name_joins_the_non_empty_parts() -> None:
    assert cr._raw_name(cr.Job(1, "u", "home")) == "home"
    assert cr._raw_name(cr.Job(1, "u", "team", league_id="5", team_id="2")) == "team_5_2"
    assert cr._raw_name(cr.Job(1, "u", "chart", league_id="5", mode="s", stat="12")) == "chart_5_s12"


# --- Crawl: refresh pages ----------------------------------------------------------------------------------

def test_home_and_settings_queue_standings_and_every_team(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(yp, "parse_home", lambda html: [
        {"league_id": LEAGUE, "team_id": MY_TEAM, "league_name": "Fake League", "team_name": "Mine"},
        {"league_id": "2002", "team_id": "1", "league_name": "Other", "team_name": "Mine too"}])
    monkeypatch.setattr(yp, "parse_settings", lambda html: {})
    monkeypatch.setattr(yp, "interpret_settings", lambda raw: {"name": "Fake League", "scoring_type": "Rotisserie",
                                                               "num_teams": 3, "max_games_played": 82,
                                                               "roster_positions": {"PG": 1}})
    c = cr.Crawl()
    settings = answer(c, c.start([LEAGUE], history=False))  # only the league asked for
    assert settings.kind == "settings" and settings.league_id == LEAGUE
    assert store.load_league("2002") is None
    assert store.load_league(LEAGUE)["teams"][MY_TEAM]["name"] == "Mine"
    standings = answer(c, settings)
    assert standings.kind == "standings" and standings.url == yp.standings_url(LEAGUE)
    teams = [c.next() for _ in range(3)]
    assert [(j.kind, j.team_id) for j in teams] == [("team", "1"), ("team", "2"), ("team", "3")]
    assert store.load_league(LEAGUE)["warnings"] == []


def test_head_to_head_settings_read_my_team_first_then_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_league(my_team_id="2")
    monkeypatch.setattr(yp, "parse_settings", lambda html: {})
    monkeypatch.setattr(yp, "interpret_settings", lambda raw: {"scoring_type": "Head-to-Head", "num_teams": 3,
                                                               "roster_positions": {}})
    c = running(("settings", {"league_id": LEAGUE}))
    first = answer(c, c.next())
    assert (first.kind, first.team_id) == ("team", "2")
    assert [c.next().team_id for _ in range(2)] == ["1", "3"]
    assert store.load_league(LEAGUE)["warnings"] == []  # max games isn't needed in head-to-head


def fake_standings(monkeypatch: pytest.MonkeyPatch, stats: list[dict] | None = None) -> None:
    rows = [{"team_id": "1", "Team": "Alpha", "GP": "10", "PTS": "500"},
            {"team_id": "2", "Team": "Beta", "GP": "9", "PTS": "480"}] if stats is None else stats
    monkeypatch.setattr(yp, "parse_standings", lambda html, lid: {
        "teams": {"1": "Alpha", "2": "Beta", "4": "Delta"}, "stats": rows,
        "points": {r["team_id"]: {"PTS": 2.0, "Total": 2.0} for r in rows}})


def test_roto_standings_save_a_snapshot_and_queue_missing_team_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_league()
    fake_standings(monkeypatch)
    monkeypatch.setattr(stattracker, "_started", lambda day: False)
    monkeypatch.setattr(stattracker, "_uncounted", lambda day: False)  # no ESPN here
    c = running(("standings", {"league_id": LEAGUE}))
    logs = [answer(c, c.next())] + [c.next() for _ in range(2)]
    assert [(j.kind, j.team_id, j.url) for j in logs] == [
        ("teamlog", t, yp.teamlog_url(LEAGUE, t)) for t in ("1", "2", "4")]
    league = store.load_league(LEAGUE)
    assert league["teams"]["4"]["name"] == "Delta" and league["team_points"]["1"]["Total"] == 2.0
    history = store.load_standings_history(LEAGUE)
    (snap,) = history.values()
    assert snap["teams"]["1"]["stats"] == {"GP": "10", "PTS": "500"}


def test_no_team_logs_once_games_started_or_in_head_to_head(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_standings(monkeypatch)
    monkeypatch.setattr(stattracker, "_started", lambda day: True)
    seed_league()
    c = running(("standings", {"league_id": LEAGUE}))
    assert answer(c, c.next()) is None and c.status.state == "done"

    monkeypatch.setattr(stattracker, "_started", lambda day: False)
    seed_league(scoring="Head-to-Head")
    c = running(("standings", {"league_id": LEAGUE}))
    assert answer(c, c.next()) is None and c.status.state == "done"


def test_standings_warnings_depend_on_the_season_having_started(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stattracker, "_started", lambda day: True)
    fake_standings(monkeypatch, stats=[])
    fixed_now(monkeypatch, "2026-10-01T10:00")
    seed_league()
    answer(c := running(("standings", {"league_id": LEAGUE})), c.next())
    assert store.load_league(LEAGUE)["warnings"] == []  # nothing to show before the season

    fixed_now(monkeypatch, "2026-11-01T10:00")
    answer(c := running(("standings", {"league_id": LEAGUE})), c.next())
    assert store.load_league(LEAGUE)["warnings"] == ["Standings page: no stat totals table found"]

    seed_league()
    fake_standings(monkeypatch, stats=[{"team_id": "1", "Team": "Alpha", "PTS": "5"}])
    answer(c := running(("standings", {"league_id": LEAGUE})), c.next())
    assert "no GP column" in store.load_league(LEAGUE)["warnings"][0]


TEAMLOG = ("<table><thead><tr><th>Name</th><th>GP</th><th>FGM/A</th><th>FTM/A</th><th>3PTM</th><th>PTS</th>"
           "<th>REB</th><th>AST</th><th>ST</th><th>BLK</th><th>TO</th></tr></thead><tbody>"
           "<tr><td>Totals</td><td>20</td><td>100/200</td><td>40/50</td><td>15</td><td>255</td><td>90</td>"
           "<td>60</td><td>12</td><td>8</td><td>30</td></tr></tbody></table>")


def test_teamlog_page_is_kept_as_the_stats_trackers_starting_point(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stattracker, "_started", lambda day: False)
    c = running(("teamlog", {"league_id": LEAGUE, "team_id": "2"}))
    answer(c, c.next(), TEAMLOG)
    saved = stattracker.teamlogs(LEAGUE, stattracker._day())
    assert saved["2"]["line"]["GP"] == 20 and saved["2"]["line"]["FGA"] == 200
    assert c.status.warnings == []


def test_teamlog_without_totals_is_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stattracker, "_started", lambda day: False)
    c = running(("teamlog", {"league_id": LEAGUE, "team_id": "2"}))
    answer(c, c.next(), "<html></html>")
    assert "no Totals row" in c.status.warnings[0]


def team_page(title: str, matchup: str = "") -> str:
    return (f"<html><head><title>{title} | Fantasy Basketball | Yahoo</title></head><body>"
            f'<a href="/nba/{LEAGUE}/7">Seventh Team</a>{matchup}<table>'
            '<tr><td>PG</td><td><a href="/nba/players/101">Al One</a> <span>LAL - PG,SG</span></td></tr>'
            '<tr><td>BN</td><td><a href="/nba/players/102">Bo Two</a> <span class="ysf-player-status">O</span>'
            " <span>BOS - C</span></td></tr></table></body></html>")


def test_team_page_saves_the_roster_and_when_it_was_read(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed_now(monkeypatch, "2026-11-25T09:30")
    seed_league()
    c = running(("team", {"league_id": LEAGUE, "team_id": "2"}))
    c._history = False
    assert answer(c, c.next(), team_page("Fake League - Beta Renamed")) is None
    league = store.load_league(LEAGUE)
    team = league["teams"]["2"]
    assert team["name"] == "Beta Renamed"
    assert team["read_at"] == "2026-11-25T09:30:00-05:00" == league["fetched_at"]
    assert [(p["player_id"], p["selected_position"], p["status"]) for p in team["roster"]] == [
        ("101", "PG", ""), ("102", "BN", "O")]
    assert league["teams"]["7"]["name"] == "Seventh Team"


def test_empty_team_page_warns() -> None:
    seed_league()
    c = running(("team", {"league_id": LEAGUE, "team_id": "2"}))
    answer(c, c.next(), "<html><title>x</title></html>")
    league = store.load_league(LEAGUE)
    assert league["warnings"] == ["Team 2: no players found"] and league["teams"]["2"]["roster"] == []


def test_head_to_head_my_team_page_queues_the_matchup_and_opponent(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_league(scoring="Head-to-Head", settings={})
    link = f'<a href="/nba/{LEAGUE}/matchup?week=5&amp;mid1=7&amp;mid2={MY_TEAM}">View Matchup</a>'
    c = running(("team", {"league_id": LEAGUE, "team_id": MY_TEAM}))
    matchup = answer(c, c.next(), team_page("Fake League - Mine", link))
    assert matchup.kind == "matchup" and matchup.url == yp.matchup_url(LEAGUE, 5, "7", MY_TEAM)
    opponent = c.next()
    assert (opponent.kind, opponent.team_id) == ("team", "7")
    assert store.load_league(LEAGUE)["matchup"] == {"week": 5, "team_ids": [MY_TEAM, "7"]}
    assert c.next() is None  # no past lineups in head-to-head

    seed_league(scoring="Head-to-Head", settings={"num_teams": 8})  # every team queued already
    c = running(("team", {"league_id": LEAGUE, "team_id": MY_TEAM}))
    assert answer(c, c.next(), team_page("Fake League - Mine", link)).kind == "matchup"
    assert c.next() is None

    seed_league(scoring="Head-to-Head")
    c = running(("team", {"league_id": LEAGUE, "team_id": MY_TEAM}))
    answer(c, c.next(), team_page("Fake League - Mine"))
    assert "My team page has no matchup link" in store.load_league(LEAGUE)["warnings"]


def test_roto_my_team_page_queues_the_missing_past_lineups(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed_now(monkeypatch, "2026-10-23T10:00")
    seed_league()
    store.save_lineup(LEAGUE, MY_TEAM, "2026-10-21", [])
    c = running(("team", {"league_id": LEAGUE, "team_id": MY_TEAM}))
    first = answer(c, c.next(), team_page("Fake League - Mine"))
    jobs = [first, c.next()]
    assert [(j.kind, j.date) for j in jobs] == [("lineup", "2026-10-20"), ("lineup", "2026-10-22")]
    assert jobs[0].url == yp.team_url(LEAGUE, MY_TEAM, "2026-10-20")
    assert c.next() is None

    c = running(("team", {"league_id": LEAGUE, "team_id": "1"}))  # another team: no history
    assert answer(c, c.next(), team_page("Fake League - Alpha")) is None


def test_missing_lineup_dates_runs_from_season_start_to_yesterday(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed_now(monkeypatch, "2026-10-19T10:00")
    assert cr._missing_lineup_dates(LEAGUE, MY_TEAM) == []  # before the season
    fixed_now(monkeypatch, "2026-10-24T01:00")
    store.save_lineup(LEAGUE, MY_TEAM, "2026-10-22", [])
    assert cr._missing_lineup_dates(LEAGUE, MY_TEAM) == ["2026-10-20", "2026-10-21", "2026-10-23"]


# --- Crawl: lineup runs ------------------------------------------------------------------------------------

def start_lineup(c: cr.Crawl, **entry) -> cr.Job:
    seed_league()
    job = c.start(None, False, lineups=[{"league_id": LEAGUE, "team_id": MY_TEAM, **entry}])
    assert job.kind == "lineup_read" and job.url == yp.team_url(LEAGUE, MY_TEAM)
    return job


def test_lineup_run_reads_submits_and_confirms_the_change() -> None:
    c = cr.Crawl()
    read = start_lineup(c, moves={"102": "SF"})
    assert c.status.message == "Changing 1 lineup(s)"
    post = answer(c, read, lineup_page())
    assert post.kind == "lineup_submit" and post.method == "POST"
    assert post.url == yp.lineup_edit_url(f"/nba/{LEAGUE}/{MY_TEAM}/editroster")
    body = dict(parse_qsl(post.body))
    assert body == {"crumb": "secret", "date": "2026-11-25", "101": "PG", "102": "SF", "103": "C"}
    assert c.lineups[(LEAGUE, MY_TEAM)]["date"] == "2026-11-25"
    assert (LEAGUE, MY_TEAM, "2026-11-25") in c.day_reads
    assert answer(c, post, lineup_page({"102": "SF"})) is None
    assert c.status.state == "done"
    assert c.lineup_results[LEAGUE] == {"state": "changed",
                                        "message": "Fake League: lineup changed for 2026-11-25: Bo Two → SF"}
    assert c.status.message == c.lineup_results[LEAGUE]["message"]


def test_lineup_change_yahoo_did_not_apply_fails_the_run() -> None:
    c = cr.Crawl()
    post = answer(c, start_lineup(c, moves={"102": "SF"}), lineup_page())
    answer(c, post, lineup_page())
    assert c.status.state == "failed"
    assert "Yahoo didn't apply the change: Bo Two is in BN, not SF" in c.lineup_results[LEAGUE]["message"]


def test_lineup_post_without_a_page_is_checked_by_reading_the_team_back() -> None:
    c = cr.Crawl()
    post = answer(c, start_lineup(c, moves={"102": "SF"}), lineup_page())
    verify = answer(c, post, "", status=0, error="redirect not followed")
    assert verify.kind == "lineup_verify" and verify.method == "GET" and verify.date == "2026-11-25"
    assert verify.moves == {"102": "SF"}
    assert "Sending the lineup: redirect not followed" in c.status.warnings
    answer(c, verify, lineup_page({"102": "SF"}))
    assert c.lineup_results[LEAGUE]["state"] == "changed" and c.status.state == "done"


def test_lineup_submit_answered_with_another_page_is_verified_and_verify_without_form_fails() -> None:
    c = cr.Crawl()
    post = answer(c, start_lineup(c, moves={"102": "SF"}), lineup_page())
    verify = answer(c, post, "<html>ok</html>")
    assert verify.kind == "lineup_verify"
    answer(c, verify, "<html>still no form</html>")
    assert c.status.state == "failed" and "couldn't read the lineup back" in c.status.message


def test_lineup_read_only_and_problems_before_sending() -> None:
    c = cr.Crawl()
    assert answer(c, start_lineup(c), lineup_page()) is None
    assert c.lineup_results[LEAGUE] == {"state": "read", "message": "Fake League: read lineup for 2026-11-25"}
    assert c.status.state == "done"

    c = cr.Crawl()
    assert answer(c, start_lineup(c, moves={"104": "BN"}), lineup_page()) is None  # locked
    assert c.status.state == "failed" and "nothing sent to Yahoo" in c.status.message

    c = cr.Crawl()
    assert answer(c, start_lineup(c, moves={"102": "BN"}), "<html>not my team</html>") is None
    assert c.status.state == "failed" and "no lineup form" in c.status.message


def test_lineup_parser_crash_records_a_failed_result(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(html: str) -> dict:
        raise RuntimeError("parser broke")

    monkeypatch.setattr(yp, "parse_lineup_form", boom)
    c = cr.Crawl()
    answer(c, start_lineup(c, moves={"102": "SF"}), lineup_page())
    assert c.lineup_results[LEAGUE] == {"state": "failed", "message": "Fake League: stopped: parser broke"}
    assert c.status.state == "failed"


def test_watcher_with_no_spot_records_no_spot_not_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def full(form: dict, player_id: str, **kw) -> dict:
        raise cr.NoSpot("no spot for Bo Two: every spot he can play (PG, SF) is held by a player with a game today")

    monkeypatch.setattr(cr, "place_player", full)
    c = cr.Crawl()
    assert answer(c, start_lineup(c, watch={"player_id": "102", "slot": "ANY"}), lineup_page()) is None
    assert c.lineup_results[LEAGUE]["state"] == "no_spot"
    assert "nothing sent to Yahoo: no spot for Bo Two" in c.lineup_results[LEAGUE]["message"]
    assert c.status.state == "done"  # not an error: the watcher tries again


def test_place_player_raises_no_spot_which_is_a_value_error() -> None:
    assert issubclass(cr.NoSpot, ValueError)


def test_watcher_lineup_job_works_out_its_moves_from_the_lineup_read() -> None:
    c = cr.Crawl()
    post = answer(c, start_lineup(c, watch={"player_id": "102", "slot": "SF", "bench_id": ""}), lineup_page())
    assert post.moves == {"102": "SF"}

    c = cr.Crawl()
    assert answer(c, start_lineup(c, watch={"player_id": "101", "slot": "PG"}), lineup_page()) is None
    assert c.lineup_results[LEAGUE]["state"] == "changed"
    assert "already in that slot" in c.lineup_results[LEAGUE]["message"]

    c = cr.Crawl()
    assert answer(c, start_lineup(c, watch={"player_id": "999", "slot": "PG"}), lineup_page()) is None
    assert c.status.state == "failed" and "isn't on the roster" in c.status.message


def test_auto_bench_job_benches_only_the_players_seen_turning_out() -> None:
    c = cr.Crawl()
    post = answer(c, start_lineup(c, watch={"bench_out": True, "only": ["103"]}), lineup_page())
    assert post.moves == {"103": "BN"} and dict(parse_qsl(post.body))["103"] == "BN"

    c = cr.Crawl()
    assert answer(c, start_lineup(c, watch={"bench_out": True, "only": ["101"]}), lineup_page()) is None
    assert c.lineup_results[LEAGUE]["state"] == "read" and "nobody to bench" in c.status.message


def test_lineup_run_over_two_leagues_reports_each_and_fails_if_one_failed() -> None:
    seed_league()
    seed_league("2002")
    c = cr.Crawl()
    first = c.start(None, False, lineups=[{"league_id": LEAGUE, "team_id": MY_TEAM},
                                          {"league_id": "2002", "team_id": MY_TEAM, "date": "2099-11-26"}])
    second = c.next()
    assert second.url == yp.team_url("2002", MY_TEAM, "2099-11-26") and second.date == "2099-11-26"
    answer(c, first, lineup_page())
    answer(c, second, "<html></html>")
    assert c.status.state == "failed"
    assert c.status.message.startswith("Fake League: read lineup") and " · Fake League: no lineup form" in c.status.message


# --- Crawl: Trends backfill --------------------------------------------------------------------------------

def seed_snapshot(league_id: str, day: str, gp: dict[str, str]) -> None:
    league = {"league_id": league_id,
              "team_stats": [{"team_id": t, "Team": f"T{t}", "GP": n, "PTS": "1"} for t, n in gp.items()],
              "team_points": {t: {"Total": 1.0} for t in gp}}
    store.save_standings_snapshot(league, at=datetime.fromisoformat(f"{day}T09:00").replace(tzinfo=cr.ET))


def test_backfill_run_fills_days_from_the_charts_with_games_counted_back(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_league(teams={"1": {"name": "Alpha"}, "2": {"name": "Beta &amp; Co"}})
    seed_league("2002", scoring="Head-to-Head")
    seed_snapshot(LEAGUE, "2026-10-24", {"1": "10", "2": "9"})
    names = ("Alpha", "Beta & Co")
    days = ("2026-10-21", "2026-10-22", "2026-10-23")
    charts = {
        "PAGE": {"stats": {"T": "Total", "12": "PTS"},
                 "days": {d: dict(zip(names, (str(10 + i), str(8 + i)))) for i, d in enumerate(days)}},
        "p12": {"stats": {}, "days": {d: dict(zip(names, ("2", "1"))) for d in days}},
        "s12": {"stats": {}, "days": {d: dict(zip(names, (str(100 + i), str(90 + i)))) for i, d in enumerate(days)}},
    }
    games = {("2026-10-22", "1"): 1, ("2026-10-22", "2"): 3, ("2026-10-23", "1"): 2, ("2026-10-23", "2"): 1}
    monkeypatch.setattr(yp, "parse_standings_chart", lambda text: charts[text])
    monkeypatch.setattr(yp, "parse_day_games", lambda text: games[tuple(text.split(":"))])

    c = cr.Crawl()
    job = c.start([LEAGUE, "2002"], False, backfill={"start": "", "end": ""})
    assert c.status.warnings == ["Fake League: head-to-head, no roto standings"]
    assert job.kind == "chart" and job.url == yp.standings_chart_url(LEAGUE) and job.headers == {}
    seen = []
    while job is not None:
        seen.append((job.kind, job.mode + job.stat if job.kind == "chart" else f"{job.date}:{job.team_id}"))
        text = "PAGE" if job.kind == "chart" and not job.headers else seen[-1][1]
        job = answer(c, job, text) or c.next()
    assert seen == [("chart", "pT"), ("chart", "p12"), ("chart", "s12"),
                    ("day_games", "2026-10-22:1"), ("day_games", "2026-10-22:2"),
                    ("day_games", "2026-10-23:1"), ("day_games", "2026-10-23:2")]
    assert c.status.state == "done" and c.status.message == "Fake League: filled 2 day(s)"
    history = store.load_standings_history(LEAGUE)
    assert history["2026-10-24"].get("backfill") is None  # the real snapshot stays
    d22, d23 = history["2026-10-22"], history["2026-10-23"]
    assert d22["backfill"] and d23["backfill"]
    assert d22["teams"]["1"] == {"name": "Alpha", "stats": {"GP": "7", "PTS": "100"},
                                 "points": {"Total": 10.0, "PTS": 2.0}}
    assert d22["teams"]["2"]["stats"] == {"GP": "5", "PTS": "90"}
    assert d23["teams"]["1"]["stats"]["GP"] == "8" and d23["teams"]["2"]["stats"]["GP"] == "8"
    assert store.load_day_games(LEAGUE) == {"2026-10-22": {"1": 1, "2": 3}, "2026-10-23": {"1": 2, "2": 1}}


def test_backfill_day_games_already_counted_are_not_read_again() -> None:
    seed_league()
    store.save_day_games(LEAGUE, {"2026-10-22": {"1": 1, "2": 1}})
    c = running()
    b = {"start": "", "end": "", "name": "Fake League", "stats": {}, "points": {}, "values": {}, "games": {}}
    c._queue_day_games(LEAGUE, b, ["2026-10-21", "2026-10-22", "2026-10-23"])
    # No real snapshot: counted up from the first chart day, through the day before the last filled one.
    assert [(j.date, j.team_id) for j in c._queue] == [("2026-10-21", "1"), ("2026-10-21", "2"),
                                                       ("2026-10-23", "1"), ("2026-10-23", "2")]
    assert b["anchor"] is None and b["first_counted"] == "2026-10-21"
    assert b["games"] == {"2026-10-22": {"1": 1, "2": 1}}


def test_backfill_respects_start_and_end_and_reads_the_anchor_day_to_check_it() -> None:
    seed_league()
    seed_snapshot(LEAGUE, "2026-10-24", {"1": "10", "2": "9"})
    seed_snapshot(LEAGUE, "2026-10-25", {"1": "12", "2": "10"})
    c = running()
    b = {"start": "2026-10-23", "end": "", "name": "Fake League", "stats": {}, "points": {}, "values": {},
         "games": {}}
    c._queue_day_games(LEAGUE, b, ["2026-10-20", "2026-10-21", "2026-10-22"])
    assert b["anchor"] == "2026-10-24" and b["first_counted"] == "2026-10-23"
    assert sorted({j.date for j in c._queue}) == ["2026-10-23", "2026-10-24"]


def test_backfill_gp_counts_back_from_the_anchor() -> None:
    seed_snapshot(LEAGUE, "2026-10-24", {"1": "10", "2": "1,009"})
    b = {"name": "Fake League", "anchor": "2026-10-24", "first_counted": "2026-10-22",
         "games": {"2026-10-23": {"1": 2, "2": 1}, "2026-10-22": {"1": 1, "2": 3}}}
    assert cr.Crawl()._backfill_gp(LEAGUE, b) == {"2026-10-23": {"1": 8, "2": 1008},
                                                  "2026-10-22": {"1": 7, "2": 1005}}


def test_backfill_gp_stops_at_a_day_not_counted_for_every_team() -> None:
    seed_snapshot(LEAGUE, "2026-10-24", {"1": "10", "2": "9"})
    b = {"name": "Fake League", "anchor": "2026-10-24", "first_counted": "2026-10-21",
         "games": {"2026-10-23": {"1": 2, "2": 1}, "2026-10-22": {"1": 1}}}
    assert cr.Crawl()._backfill_gp(LEAGUE, b) == {"2026-10-23": {"1": 8, "2": 8}}


def test_backfill_gp_refuses_a_count_that_disagrees_with_the_standings() -> None:
    seed_snapshot(LEAGUE, "2026-10-24", {"1": "10", "2": "9"})
    seed_snapshot(LEAGUE, "2026-10-25", {"1": "12", "2": "10"})
    c = cr.Crawl()
    b = {"name": "Fake League", "anchor": "2026-10-24", "first_counted": "2026-10-23",
         "games": {"2026-10-24": {"1": 3, "2": 1}, "2026-10-23": {"1": 1, "2": 1}}}
    assert c._backfill_gp(LEAGUE, b) is None
    assert "team 1 counted 3, standings 2" in c.status.warnings[0]
    b["games"]["2026-10-24"]["1"] = 2
    assert c._backfill_gp(LEAGUE, b) == {"2026-10-23": {"1": 9, "2": 8}}


def test_backfill_gp_refuses_negative_games() -> None:
    seed_snapshot(LEAGUE, "2026-10-24", {"1": "1", "2": "9"})
    c = cr.Crawl()
    b = {"name": "Fake League", "anchor": "2026-10-24", "first_counted": "2026-10-23",
         "games": {"2026-10-23": {"1": 2, "2": 1}}}
    assert c._backfill_gp(LEAGUE, b) is None and "negative" in c.status.warnings[0]


def test_backfill_gp_without_an_anchor_counts_up_from_the_first_day() -> None:
    b = {"name": "Fake League", "first_counted": "2026-10-20",
         "games": {"2026-10-20": {"1": 1, "2": 2}, "2026-10-21": {"1": 3, "2": 0}}}
    assert cr.Crawl()._backfill_gp(LEAGUE, b) == {"2026-10-21": {"1": 1, "2": 2}, "2026-10-22": {"1": 4, "2": 2}}
    assert cr.Crawl()._backfill_gp(LEAGUE, {"games": {}}) == {}  # nothing counted


def test_save_backfill_leaves_out_unknown_teams_and_reports_missing_charts_and_gp() -> None:
    seed_league()
    c = cr.Crawl()
    b = {"name": "Fake League", "start": "", "end": "", "games": {}, "stats": {"12": "PTS", "15": "REB"},
         "points": {"Total": {"2026-10-21": {"Alpha": "10", "Stranger": "3"}},
                    "PTS": {"2026-10-21": {"Alpha": "2"}}},
         "values": {"PTS": {"2026-10-21": {"Alpha": "100"}}}}
    assert c._save_backfill(LEAGUE, b) == "Fake League: filled 1 day(s) (1 without games played: Yahoo's own points there)"
    assert any("Stranger" in w for w in c.status.warnings)
    assert any("no chart for REB" in w for w in c.status.warnings)
    teams = store.load_standings_history(LEAGUE)["2026-10-22"]["teams"]
    assert list(teams) == ["1"] and teams["1"]["stats"] == {"PTS": "100"}


def test_backfill_page_without_categories_is_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_league()
    monkeypatch.setattr(yp, "parse_standings_chart", lambda text: {"stats": {"T": "Total"}, "days": {}})
    c = cr.Crawl()
    job = c.start([LEAGUE], False, backfill={"start": "2026-10-22", "end": ""})
    assert answer(c, job, "page") is None
    assert c.status.state == "done" and "lists no categories" in c.status.warnings[0]
    assert c.status.message == "Fake League: filled 0 day(s)"


# --- auto-bench's IL swap -----------------------------------------------------------------------------------

def test_il_swap_moves_pairs_out_bench_players_with_healthy_il_players_who_play() -> None:
    f = form(
        player("1", "BN", ["PG", "BN", "IL"], status="O"),          # Out on BN: goes to IL
        player("2", "BN", ["C", "BN", "IL", "IL+"], status="INJ"),  # Out on BN: goes to IL+
        player("3", "BN", ["SF", "BN"], status="O"),                # not IL-eligible: no swap
        player("10", "IL", ["SG", "BN", "IL"]),                     # healthy, game: comes out
        player("11", "IL+", ["C", "BN", "IL+"], status="GTD"),      # questionable still plays: comes out
        player("12", "IL", ["PF", "BN", "IL"], status="O"),         # still Out: stays
        player("13", "IL", ["PF", "BN", "IL"], opponent=""),        # no game today: stays
    )
    assert cr.il_swap_moves(f, ["1", "2", "3"]) == {"1": "IL", "10": "BN", "2": "IL+", "11": "BN"}
    assert cr.il_swap_moves(f, ["2"]) == {"2": "IL", "10": "BN"}
    assert cr.il_swap_moves(f, []) == {}


def il_page(rows: list[tuple[str, str, str, list[str], str, str]], empty: list[str] = ()) -> str:
    """A lineup page from (id, name, slot, options, opponent, status) rows plus empty spots."""
    body = "".join(lineup_row(pid, name, slot, opts, opp=opp, status=status) for pid, name, slot, opts, opp, status in rows)
    body += "".join(f"<tr><td>{s}</td><td>(Empty)</td><td></td><td></td></tr>" for s in empty)
    return (f'<html><body><form id="roster-edit-form" action="/nba/{LEAGUE}/{MY_TEAM}/editroster" method="post">'
            '<input type="hidden" name="crumb" value="secret"><input type="hidden" name="date" value="2026-11-25">'
            "<table><thead><tr><th>Pos</th><th>Player</th><th>Opp</th><th>Action</th></tr></thead>"
            f"<tbody>{body}</tbody></table></form></body></html>")


def swap_page(al: str, ed: str, empty: list[str] = (), al_status: str = "O") -> str:
    """Al One (Out, game) and Ed Five (healthy, game) where given; Bo Two (no game) on BN throughout."""
    return il_page([("101", "Al One", al, ["PG", "SG", "BN", "IL"], "@BOS", al_status),
                    ("102", "Bo Two", "BN", ["PG", "SF", "BN"], "", ""),
                    ("105", "Ed Five", ed, ["PG", "SG", "BN", "IL"], "MIA", "")], empty)


def test_il_swap_runs_three_steps_each_sent_and_checked_before_the_next() -> None:
    c = cr.Crawl()
    read = start_lineup(c, watch={"bench_out": True, "only": ["101"], "il_swap": True})
    step1 = answer(c, read, swap_page("PG", "IL"))
    assert step1.kind == "lineup_submit" and step1.moves == {"101": "BN"}
    step2 = answer(c, step1, swap_page("BN", "IL", empty=["PG"]))
    assert step2.kind == "lineup_submit" and step2.moves == {"101": "IL", "105": "BN"}
    assert dict(parse_qsl(step2.body)) == {"crumb": "secret", "date": "2026-11-25", "101": "IL", "102": "BN", "105": "BN"}
    step3 = answer(c, step2, swap_page("IL", "BN", empty=["PG"]))
    assert step3.kind == "lineup_submit" and step3.moves == {"105": "PG"}
    assert answer(c, step3, swap_page("IL", "PG")) is None
    result = c.lineup_results[LEAGUE]
    assert result["state"] == "changed" and c.status.state == "done"
    assert result["message"] == ("Fake League: 2026-11-25: Al One → BN · 2026-11-25: Al One → IL, Ed Five → BN"
                                 " · 2026-11-25: Ed Five → PG")


def test_il_swap_without_a_healthy_il_player_just_benches() -> None:
    c = cr.Crawl()
    read = start_lineup(c, watch={"bench_out": True, "only": ["101"], "il_swap": True})
    no_game = lambda al: il_page([("101", "Al One", al, ["PG", "BN", "IL"], "@BOS", "O"),  # noqa: E731
                                  ("105", "Ed Five", "IL", ["PG", "BN", "IL"], "", "")])
    step1 = answer(c, read, no_game("PG"))
    assert answer(c, step1, no_game("BN")) is None
    assert c.lineup_results[LEAGUE]["state"] == "changed"
    assert c.lineup_results[LEAGUE]["message"].endswith(
        "Al One → BN · no healthy IL player with a game still to start to swap in")


def test_il_swap_for_an_out_player_already_on_the_bench_starts_with_the_swap() -> None:
    c = cr.Crawl()
    read = start_lineup(c, watch={"bench_out": True, "only": ["101"], "il_swap": True})
    step2 = answer(c, read, swap_page("BN", "IL", empty=["PG"]))
    assert step2.moves == {"101": "IL", "105": "BN"}


def test_il_swap_with_no_spot_for_the_player_leaving_il_leaves_him_on_the_bench() -> None:
    c = cr.Crawl()
    read = start_lineup(c, watch={"bench_out": True, "only": ["101"], "il_swap": True})
    step2 = answer(c, read, swap_page("BN", "IL"))  # no empty spot, nobody without a game in one
    assert answer(c, step2, swap_page("IL", "BN")) is None
    result = c.lineup_results[LEAGUE]
    assert result["state"] == "changed" and "no spot for Ed Five" in result["message"]
    assert result["message"].endswith("he stays on BN")


def test_il_swap_step_yahoo_did_not_apply_fails_with_the_steps_made_so_far() -> None:
    c = cr.Crawl()
    read = start_lineup(c, watch={"bench_out": True, "only": ["101"], "il_swap": True})
    step1 = answer(c, read, swap_page("PG", "IL"))
    step2 = answer(c, step1, swap_page("BN", "IL", empty=["PG"]))
    assert answer(c, step2, swap_page("BN", "IL", empty=["PG"])) is None  # Yahoo refused the swap
    result = c.lineup_results[LEAGUE]
    assert result["state"] == "failed" and c.status.state == "failed"
    assert result["message"].startswith("Fake League: 2026-11-25: Al One → BN · Yahoo didn't apply the change: Al One is in BN, not IL")


def test_auto_bench_without_the_il_swap_stops_after_benching() -> None:
    c = cr.Crawl()
    read = start_lineup(c, watch={"bench_out": True, "only": ["101"]})
    step1 = answer(c, read, swap_page("PG", "IL"))
    assert answer(c, step1, swap_page("BN", "IL", empty=["PG"])) is None
    assert c.lineup_results[LEAGUE] == {"state": "changed", "message": "Fake League: lineup changed for 2026-11-25: Al One → BN"}


def test_il_swap_moves_with_a_picked_player_brings_back_only_him() -> None:
    f = form(
        player("1", "BN", ["PG", "BN", "IL"], status="O"),
        player("10", "IL", ["SG", "BN", "IL"]),
        player("11", "IL", ["C", "BN", "IL"]),
    )
    assert cr.il_swap_moves(f, ["1"], ["11"]) == {"1": "IL", "11": "BN"}
    assert cr.il_swap_moves(f, ["1"], ["99"]) == {}  # not in IL (any more)
    assert cr.il_swap_moves(f, ["1"], None) == {"1": "IL", "10": "BN"}


def test_il_swap_with_a_picked_player_not_available_just_benches_and_says_why() -> None:
    c = cr.Crawl()
    read = start_lineup(c, watch={"bench_out": True, "only": ["101"], "il_swap": True,
                                  "il_back": ["777"], "il_back_name": "Zed Seven"})
    step1 = answer(c, read, swap_page("PG", "IL"))  # Ed Five is healthy in IL, but he isn't the one picked
    assert answer(c, step1, swap_page("BN", "IL", empty=["PG"])) is None
    assert c.lineup_results[LEAGUE]["message"].endswith(
        "Al One → BN · Zed Seven isn't in IL healthy with a game still to start: no swap")


def test_il_swap_with_the_picked_player_swaps_him() -> None:
    c = cr.Crawl()
    read = start_lineup(c, watch={"bench_out": True, "only": ["101"], "il_swap": True,
                                  "il_back": ["105"], "il_back_name": "Ed Five"})
    step2 = answer(c, read, swap_page("BN", "IL", empty=["PG"]))
    assert step2.moves == {"101": "IL", "105": "BN"}


def test_lineup_read_of_a_past_day_says_the_day_is_over() -> None:
    # Yahoo has no lineup form for a day that has ended (e.g. the Lineup tab left open overnight).
    seed_league()
    c = cr.Crawl()
    job = c.start(None, False, lineups=[{"league_id": LEAGUE, "team_id": MY_TEAM, "date": "2020-01-01"}])
    answer(c, job, "<html></html>")
    assert "2020-01-01 is over" in c.lineup_results[LEAGUE]["message"]
