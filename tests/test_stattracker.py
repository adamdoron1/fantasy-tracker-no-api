"""Stats tracker: downloads, the day's starting point from the team logs, and the live tables."""

import json
from datetime import datetime

import pytest

from ftna import stattracker as st, store
from ftna.stattracker import ET

LEAGUE = "1111"
DAY = "2026-11-25"
PREV = "2026-11-24"
STAT_COLS = ["MIN", "FGM/A", "FG%", "FTM/A", "FT%", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"]


# --- page builders (Yahoo's layout, trimmed) ----------------------------------------------

def _cells(values: list[str], tag: str = "td") -> str:
    return "".join(f"<{tag}>{v}</{tag}>" for v in values)


def _line_cells(mins: str, fg: str, ft: str, tpm: int, pts: int, reb: int, ast: int, st_: int, blk: int, to: int) -> list[str]:
    return [mins, fg, "-", ft, "-", str(tpm), str(pts), str(reb), str(ast), str(st_), str(blk), str(to)]


EMPTY = ["-", "-/-", "-", "-/-", "-", "-", "-", "-", "-", "-", "-", "-"]


def team_page(rows: list[tuple[str, str, list[str]]], totals: list[str] | None) -> str:
    """A team page's daily stats table: rows of (slot, player name, stat cells)."""
    body = [f"<tr>{_cells(['Pos', 'Players', 'Opp', *[c + '*' if '/' in c or c == 'MIN' else c for c in STAT_COLS]], 'th')}</tr>"]
    for i, (slot, name, stats) in enumerate(rows):
        player = f'<a href="https://sports.yahoo.com/nba/players/{1000 + i}">{name}</a>' if name else "(Empty)"
        body.append(f"<tr><td>{slot}</td><td>{player}</td><td>DAL</td>{_cells(stats)}</tr>")
    if totals is not None:
        body.append(f"<tr><td></td><td>Starting Lineup Totals</td><td></td>{_cells(totals)}</tr>")
    return f"<!DOCTYPE html><html><body><table>{''.join(body)}</table></body></html>"


def teamlog_page(gp: int, fg: str, ft: str, tpm: int, pts: int, reb: int, ast: int, st_: int, blk: int, to: int) -> str:
    header = _cells(["", "Name", "GP*", "MIN*", "FGM/A*", "FG%", "FTM/A*", "FT%", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"], "th")
    totals = _cells(["", "Totals", str(gp), "0", fg, ".000", ft, ".000", str(tpm), str(pts), str(reb), str(ast), str(st_), str(blk), str(to)])
    return f"<!DOCTYPE html><html><body><table><thead><tr>{header}</tr></thead><tbody><tr>{totals}</tr></tbody></table></body></html>"


# --- fixtures ----------------------------------------------------------------------------

@pytest.fixture
def league() -> dict:
    lg = {"league_id": LEAGUE, "name": "Test League", "scoring_type": "roto", "my_team_id": "1",
          "teams": {"1": {"name": "Alpha"}, "2": {"name": "Beta"}, "3": {"name": "Gamma"}},
          "team_stats": [{"team_id": "1", "Team": "Alpha", "GP": "1", **{c: "1" for c in st.CATEGORIES}}]}
    store.save_league(lg)
    return lg


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Fixed game day; ``clock["started"]`` says whether its first game has started."""
    state = {"started": False, "now": 1_000_000.0}
    monkeypatch.setattr(st, "_day", lambda: DAY)
    monkeypatch.setattr(st, "_started", lambda day: state["started"])
    monkeypatch.setattr(st.time, "time", lambda: state["now"])
    monkeypatch.setattr(st.requests, "get", lambda url, timeout: _Answer({"events": []}))  # ESPN: no games known
    return state


LOGS = {
    "1": teamlog_page(100, "400/900", "150/200", 120, 1070, 450, 260, 80, 50, 140),
    "2": teamlog_page(90, "380/800", "180/210", 100, 1040, 400, 300, 70, 40, 160),
    "3": teamlog_page(110, "420/1000", "120/160", 90, 1050, 500, 200, 90, 60, 120),
}


def save_all_logs() -> None:
    for tid, html in LOGS.items():
        st.page(f"{LEAGUE}-log{tid}", 200, html)


def night_page(games: int) -> str:
    """A team page for last night with ``games`` players who played 10 points each (2/4 FG, 6/6 FT)."""
    rows = [("PG", f"P{i}", _line_cells("30", "2/4", "6/6", 0, 10, 1, 1, 0, 0, 1)) for i in range(games)]
    return team_page(rows, None)


def save_last_night(games: dict[str, int] | None = None) -> None:
    """Last night's team pages (team?date=PREV); by default nobody played."""
    for tid in "123":
        st.page(f"{LEAGUE}-y{PREV}_{tid}", 200, night_page((games or {}).get(tid, 0)))


def ready() -> None:
    """Today's start: the logs, and no games last night (so the logs are complete)."""
    save_all_logs()
    save_last_night()


def snapshot(gp: dict[str, int], day: str = PREV) -> None:
    """Yesterday morning's standings snapshot with these GP."""
    path = store.HISTORY_DIR / f"{LEAGUE}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({day: {"at": f"{day}T05:00:00-05:00", "teams": {
        tid: {"name": "", "stats": {"GP": str(g)}, "points": {}} for tid, g in gp.items()}}}))


# --- downloads ---------------------------------------------------------------------------

def test_refresh_before_first_game_queues_team_pages_for_the_day_and_missing_logs(league, clock):
    items = {f["id"]: f["url"] for f in st.refresh(LEAGUE, direct=True)}
    assert set(items) == ({f"st-{LEAGUE}-{t}" for t in "123"} | {f"st-{LEAGUE}-log{t}" for t in "123"}
                          | {f"st-{LEAGUE}-y{PREV}_{t}" for t in "123"})
    assert items[f"st-{LEAGUE}-2"].endswith(f"/nba/{LEAGUE}/2/team?date={DAY}")
    assert items[f"st-{LEAGUE}-y{PREV}_2"].endswith(f"/nba/{LEAGUE}/2/team?date={PREV}")
    assert items[f"st-{LEAGUE}-log2"].endswith(f"/nba/{LEAGUE}/2/teamlog")


def test_refresh_asks_only_for_logs_and_last_nights_pages_not_saved_yet(league, clock):
    st.page(f"{LEAGUE}-log1", 200, LOGS["1"])
    st.page(f"{LEAGUE}-y{PREV}_1", 200, night_page(0))
    ids = {f["id"] for f in st.refresh(LEAGUE, direct=True)}
    assert f"st-{LEAGUE}-log1" not in ids and f"st-{LEAGUE}-y{PREV}_1" not in ids
    assert {f"st-{LEAGUE}-log2", f"st-{LEAGUE}-log3", f"st-{LEAGUE}-y{PREV}_2"} <= ids


def test_refresh_after_first_game_asks_for_no_logs(league, clock):
    clock["started"] = True
    ids = {f["id"] for f in st.refresh(LEAGUE, direct=True)}
    assert ids == {f"st-{LEAGUE}-{t}" for t in "123"} | {f"st-{LEAGUE}-y{PREV}_{t}" for t in "123"}


def test_queued_downloads_go_to_the_poll_and_are_handed_out_again_after_the_retry_time(league, clock):
    assert st.refresh(LEAGUE) == []  # not direct: the extension's poll picks them up
    first = st.poll_fetches()
    assert len(first) == 9
    clock["now"] += st.FETCH_RETRY_S - 1
    assert st.poll_fetches() == []  # out, no answer yet
    clock["now"] += 2
    assert {f["id"] for f in st.poll_fetches()} == {f["id"] for f in first}


def test_direct_refresh_hands_pages_out_again_even_if_the_poll_has_them(league, clock):
    st.refresh(LEAGUE)
    st.poll_fetches()
    assert len(st.refresh(LEAGUE, direct=True)) == 9


def test_answered_download_is_no_longer_pending(league, clock):
    st.refresh(LEAGUE)
    st.page(f"{LEAGUE}-1", 200, team_page([], EMPTY))
    assert f"st-{LEAGUE}-1" not in st._pending


# --- a team page -------------------------------------------------------------------------

def _live_team(tid: str) -> dict:
    return st._live[LEAGUE]["teams"][tid]


def test_team_page_uses_the_totals_row_and_counts_active_players_with_a_line(league, clock):
    rows = [
        ("PG", "Played", _line_cells("27", "8/15", "0/0", 2, 18, 2, 1, 1, 1, 1)),
        ("C", "Zero line but minutes", _line_cells("3", "0/0", "0/0", 0, 0, 0, 0, 0, 0, 0)),
        ("SG", "No game", EMPTY),
        ("BN", "Bench scorer", _line_cells("20", "8/16", "3/3", 2, 21, 3, 3, 0, 0, 4)),
        ("IL", "Out", _line_cells("0", "0/0", "0/0", 0, 0, 0, 0, 0, 0, 0)),
        ("F", "", EMPTY),  # an empty spot
    ]
    totals = ["", "8/15", ".533", "0/0", "", "2", "18", "2", "1", "1", "1", "1"]
    st.page(f"{LEAGUE}-1", 200, team_page(rows, totals))
    t = _live_team("1")
    assert t["played"] == ["Played", "Zero line but minutes"]
    assert t["line"]["GP"] == 2
    assert (t["line"]["FGM"], t["line"]["FGA"], t["line"]["PTS"], t["line"]["TO"]) == (8, 15, 18, 1)


def test_team_page_without_a_totals_row_sums_the_active_players(league, clock):
    rows = [("PG", "A", _line_cells("30", "5/10", "2/2", 1, 13, 4, 5, 1, 0, 2)),
            ("SF", "B", _line_cells("25", "3/7", "1/2", 2, 9, 6, 1, 0, 1, 1)),
            ("BN", "C", _line_cells("10", "4/4", "0/0", 0, 8, 1, 0, 0, 0, 0))]
    st.page(f"{LEAGUE}-2", 200, team_page(rows, None))
    line = _live_team("2")["line"]
    assert (line["FGM"], line["FGA"], line["FTM"], line["FTA"], line["PTS"], line["GP"]) == (8, 17, 3, 4, 22, 2)


def test_raw_page_is_saved_for_parser_fixes(league, clock, data_dir):
    st.page(f"{LEAGUE}-3", 200, team_page([], EMPTY))
    assert (data_dir / "raw" / f"stattracker_{LEAGUE}_3.html").exists()


@pytest.mark.parametrize(("status", "html", "error", "message"), [
    (500, "", "", "HTTP 500"),
    (0, "", "Failed to fetch", "Failed to fetch"),
    (200, "<!DOCTYPE html><html><body><table><tr><td>cut", "", "partway"),
    (200, '<html><a href="/login">Sign in</a></html>', "", "logged out"),
])
def test_bad_downloads_are_reported_and_keep_the_last_good_line(league, clock, status, html, error, message):
    good = team_page([("PG", "A", _line_cells("30", "5/10", "2/2", 1, 13, 4, 5, 1, 0, 2))], None)
    st.page(f"{LEAGUE}-1", 200, good)
    st.page(f"{LEAGUE}-1", status, html, error)
    assert message in st._live[LEAGUE]["errors"]["1"]
    assert _live_team("1")["line"]["PTS"] == 13


def test_team_page_without_a_stats_table_is_an_error(league, clock):
    st.page(f"{LEAGUE}-1", 200, "<html><body><p>nothing</p></body></html>")
    assert st._live[LEAGUE]["errors"]["1"].startswith("Team page:")


def test_a_good_download_clears_the_teams_error(league, clock):
    st.page(f"{LEAGUE}-1", 500, "")
    st.page(f"{LEAGUE}-1", 200, team_page([], EMPTY))
    assert "1" not in st._live[LEAGUE]["errors"]


def test_live_lines_start_over_on_a_new_day(league, clock, monkeypatch):
    st.page(f"{LEAGUE}-1", 200, team_page([("PG", "A", _line_cells("30", "5/10", "2/2", 1, 13, 4, 5, 1, 0, 2))], None))
    monkeypatch.setattr(st, "_day", lambda: "2026-11-26")
    st.page(f"{LEAGUE}-2", 200, team_page([], EMPTY))
    assert set(st._live[LEAGUE]["teams"]) == {"2"}


# --- the team logs (starting point) --------------------------------------------------------

def test_team_log_before_the_first_game_is_saved_for_the_day(league, clock, data_dir):
    st.page(f"{LEAGUE}-log2", 200, LOGS["2"])
    saved = st.teamlogs(LEAGUE, DAY)
    assert saved["2"]["line"]["FGA"] == 800 and saved["2"]["line"]["GP"] == 90
    assert DAY in json.loads((data_dir / "stattracker_base" / f"{LEAGUE}.json").read_text())["logs"]


def test_team_log_after_the_first_game_is_not_saved(league, clock):
    clock["started"] = True
    st.page(f"{LEAGUE}-log2", 200, LOGS["2"])
    assert st.teamlogs(LEAGUE, DAY) == {}


def test_team_log_without_totals_is_an_error(league, clock):
    st.page(f"{LEAGUE}-log1", 200, "<!DOCTYPE html><html><body><table><tr><th>Name</th></tr></table></body></html>")
    assert st._live[LEAGUE]["errors"]["log1"].startswith("Team log:")
    assert st.teamlogs(LEAGUE, DAY) == {}


def test_logs_saved_on_another_day_dont_count(league, clock, monkeypatch):
    ready()
    assert st.wants_teamlogs(LEAGUE) == []
    monkeypatch.setattr(st, "_day", lambda: "2026-11-26")
    assert st.teamlogs(LEAGUE, "2026-11-26") == {}
    assert sorted(st.wants_teamlogs(LEAGUE)) == ["1", "2", "3"]


def test_no_logs_are_wanted_once_games_started(league, clock):
    clock["started"] = True
    assert st.wants_teamlogs(LEAGUE) == []


def test_save_teamlog_keeps_logs_of_other_teams(league, clock):
    st.save_teamlog(LEAGUE, "1", LOGS["1"])
    st.save_teamlog(LEAGUE, "3", LOGS["3"])
    assert set(st.teamlogs(LEAGUE, DAY)) == {"1", "3"}


# --- day and tip-off -----------------------------------------------------------------------

@pytest.mark.parametrize(("now", "day"), [
    (datetime(2026, 11, 26, 2, 59, tzinfo=ET), "2026-11-25"),  # late games still count toward the day before
    (datetime(2026, 11, 26, 3, 0, tzinfo=ET), "2026-11-26"),
])
def test_day_turns_at_3am_new_york_time(monkeypatch, now, day):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(st, "datetime", Clock)
    assert st._day() == day


class _Answer:
    def __init__(self, data: dict):
        self.data = data

    def json(self) -> dict:
        return self.data


def test_first_tip_is_the_earliest_game_and_is_cached(monkeypatch):
    calls = []

    def fake_get(url, timeout):
        calls.append(url)
        return _Answer({"events": [{"date": "2026-11-26T00:30Z"}, {"date": "2026-11-25T22:00Z"}]})

    monkeypatch.setattr(st.requests, "get", fake_get)
    assert st._first_tip(DAY) == datetime.fromisoformat("2026-11-25T22:00+00:00")
    assert st._first_tip(DAY) == datetime.fromisoformat("2026-11-25T22:00+00:00")
    assert len(calls) == 1 and "dates=20261125" in calls[0]


def test_first_tip_unknown_falls_back_to_noon_new_york(monkeypatch):
    def failing_get(url, timeout):
        raise st.requests.ConnectionError("down")

    monkeypatch.setattr(st.requests, "get", failing_get)
    assert st._first_tip(DAY) is None
    assert st._tip_or_noon(DAY) == datetime(2026, 11, 25, 12, 0, tzinfo=ET)


def test_no_games_on_the_day_means_noon(monkeypatch):
    monkeypatch.setattr(st.requests, "get", lambda url, timeout: _Answer({"events": []}))
    assert st._tip_or_noon(DAY) == datetime(2026, 11, 25, 12, 0, tzinfo=ET)


# --- roto math ---------------------------------------------------------------------------

def test_ranks_give_n_to_the_best_and_ties_share_the_average():
    assert st._ranks({"a": 10, "b": 30, "c": 20, "d": 20}, False) == {"b": 4, "c": 2.5, "d": 2.5, "a": 1}


def test_ranks_lower_is_better_for_turnovers_and_skip_missing_values():
    assert st._ranks({"a": 10, "b": 30, "c": None}, True) == {"a": 2, "b": 1}


def test_values_work_out_percentages_and_per_game():
    counts = {"GP": 4, "FGM": 10, "FGA": 25, "FTM": 9, "FTA": 10, "3PTM": 8, "PTS": 40, "REB": 20, "AST": 12,
              "ST": 4, "BLK": 2, "TO": 6}
    totals = st._values(counts, False)
    per_game = st._values(counts, True)
    assert totals["FG%"] == 0.4 and totals["FT%"] == 0.9 and totals["PTS"] == 40
    assert per_game["PTS"] == 10 and per_game["FG%"] == 0.4 and per_game["GP"] == 4


def test_values_without_games_or_attempts_are_missing():
    counts = dict.fromkeys(st.COUNTS, 0)
    assert st._values(counts, True)["PTS"] is None
    assert st._values(counts, False)["FG%"] is None
    assert st._values(counts, False)["PTS"] == 0


# --- the tables --------------------------------------------------------------------------

def test_tables_unknown_league():
    assert "Refresh this league" in st.tables("9999")["error"]


def test_tables_head_to_head_league_is_not_covered(league):
    store.save_league({**league, "scoring_type": "head"})
    assert "roto leagues only" in st.tables(LEAGUE)["error"]


def test_tables_fail_loudly_while_logs_are_missing_before_the_first_game(league, clock):
    save_last_night()
    st.page(f"{LEAGUE}-log1", 200, LOGS["1"])
    out = st.tables(LEAGUE)
    assert "teams" not in out
    assert "ready for 1 of 3" in out["error"]
    assert "Beta: no team log read before today's first game" in out["error"] and "Gamma: no team log" in out["error"]
    assert "asked for again" in out["error"]


def test_tables_fail_loudly_while_last_nights_pages_are_missing(league, clock):
    save_all_logs()
    out = st.tables(LEAGUE)
    assert "ready for 0 of 3" in out["error"] and "Alpha: waiting for last night's line" in out["error"]


def test_tables_fail_loudly_when_logs_were_missed_before_the_first_game(league, clock):
    save_last_night()
    clock["started"] = True
    out = st.tables(LEAGUE)
    assert "ready for 0 of 3" in out["error"] and "only be used before the first game" in out["error"]


# --- Yahoo hasn't counted last night's games yet ---------------------------------------------

LOG_GP = {"1": 100, "2": 90, "3": 110}  # the GP in LOGS


def test_last_nights_page_is_saved_as_that_days_line(league, clock):
    st.page(f"{LEAGUE}-y{PREV}_2", 200, night_page(3))
    line = st._load(LEAGUE)["lines"][PREV]["2"]["line"]
    assert (line["GP"], line["PTS"], line["FGA"], line["FTM"]) == (3, 30, 12, 18)
    assert "2" not in st._live.get(LEAGUE, {}).get("teams", {})  # not today's line


def finished_page(rows: list[tuple[str, str, list[str]]]) -> str:
    """Last night's team page with each player's game over (Yahoo's score next to his name); a row's name may
    carry Yahoo's status mark as "Name|O"."""
    html = team_page([(slot, name.split("|")[0], stats) for slot, name, stats in rows], None)
    for _, name, _ in rows:
        player, _, mark = name.partition("|")
        extra = f'<span class="ysf-player-status F-injury">{mark}</span>' if mark else ""
        html = html.replace(f"{player}</a>", f'{player}</a>{extra}<span class="ysf-game-status">L, 104-105 @ MIN</span>')
    return html


def test_last_nights_page_without_stats_for_finished_games_is_asked_for_again(league, clock):
    # Yahoo sent this hours after the games: the scores are up, the players' lines aren't.
    st.page(f"{LEAGUE}-y{PREV}_2", 200, finished_page([("PG", "Ann Able", EMPTY), ("C", "Bo Bell", EMPTY)]))
    assert "2" not in st._load(LEAGUE)["lines"].get(PREV, {})
    assert "Ann Able, Bo Bell" in st._live[LEAGUE]["errors"][f"y{PREV}_2"]
    assert "2" in st.wants_lines(LEAGUE)
    # Filled in later: saved, and the error is gone.
    played = _line_cells("30", "2/4", "6/6", 0, 10, 1, 1, 0, 0, 1)
    st.page(f"{LEAGUE}-y{PREV}_2", 200, finished_page([("PG", "Ann Able", played), ("C", "Bo Bell", played)]))
    assert st._load(LEAGUE)["lines"][PREV]["2"]["line"]["GP"] == 2
    assert f"y{PREV}_2" not in st._live[LEAGUE]["errors"]


def test_last_nights_page_keeps_an_out_player_or_a_benched_one_without_a_line(league, clock):
    played = _line_cells("30", "2/4", "6/6", 0, 10, 1, 1, 0, 0, 1)
    st.page(f"{LEAGUE}-y{PREV}_2", 200, finished_page([("PG", "Ann Able", played), ("C", "Bo Bell|O", EMPTY),
                                                       ("BN", "Cy Cole", EMPTY)]))
    assert st._load(LEAGUE)["lines"][PREV]["2"]["line"]["GP"] == 1


def test_log_with_last_nights_games_is_the_start(league, clock):
    snapshot({t: g - 2 for t, g in LOG_GP.items()})  # yesterday started 2 games lower; 2 played last night
    save_all_logs()
    save_last_night({t: 2 for t in "123"})
    out = st.tables(LEAGUE)
    rows = {r["team_id"]: r for r in out["teams"]}
    assert all(r["source"] == "log" for r in rows.values())
    assert rows["1"]["start"]["GP"] == 100 and rows["1"]["start"]["PTS"] == 1070
    assert st.wants_teamlogs(LEAGUE) == []


def test_log_without_last_nights_games_gets_last_nights_lines_added(league, clock):
    snapshot(LOG_GP)  # Yahoo hasn't moved since yesterday morning
    save_all_logs()
    save_last_night({"1": 2, "2": 0, "3": 1})
    out = st.tables(LEAGUE)
    rows = {r["team_id"]: r for r in out["teams"]}
    assert rows["1"]["source"] == "log+last" and rows["2"]["source"] == "log" and rows["3"]["source"] == "log+last"
    assert rows["1"]["start"]["GP"] == 102 and rows["1"]["start"]["PTS"] == 1090
    assert rows["1"]["start"]["FG%"] == 404 / 908 and rows["1"]["start"]["FT%"] == 162 / 212
    assert rows["3"]["start"]["GP"] == 111
    # Still waiting for Yahoo: those logs are read again before the first game.
    assert sorted(st.wants_teamlogs(LEAGUE)) == ["1", "3"]


def test_updated_log_replaces_log_plus_last_night(league, clock):
    snapshot(LOG_GP)
    save_all_logs()
    save_last_night({"1": 2})
    assert {r["team_id"]: r["source"] for r in st.tables(LEAGUE)["teams"]}["1"] == "log+last"
    st.page(f"{LEAGUE}-log1", 200, teamlog_page(102, "404/908", "162/212", 120, 1090, 452, 262, 80, 50, 142))
    rows = {r["team_id"]: r for r in st.tables(LEAGUE)["teams"]}
    assert rows["1"]["source"] == "log" and rows["1"]["start"]["GP"] == 102
    assert st.wants_teamlogs(LEAGUE) == []


def test_log_that_matches_neither_fails_loudly(league, clock):
    snapshot({**LOG_GP, "2": 85})
    save_all_logs()
    save_last_night({"2": 2})
    out = st.tables(LEAGUE)
    assert "teams" not in out
    assert "Beta: its team log has 90 games, but yesterday started at 85" in out["error"]
    assert "neither 85 nor 87" in out["error"]


def test_without_a_reference_for_yesterday_a_log_cant_be_checked(league, clock):
    save_all_logs()
    save_last_night({"1": 1})
    out = st.tables(LEAGUE)
    assert "Alpha: can't tell whether its team log has last night's games" in out["error"]
    assert "Beta" not in out["error"]  # no games last night: the log is complete either way


def test_the_trackers_own_start_for_yesterday_beats_the_snapshot(league, clock, monkeypatch):
    snapshot({t: 0 for t in "123"})  # a wrong snapshot: the saved start must win
    st._remember("starts", LEAGUE, PREV, "1", {**dict.fromkeys(st.COUNTS, 0), "GP": 98})
    save_all_logs()
    save_last_night({"1": 2})
    starts, problems = st._starts(store.load_league(LEAGUE), DAY)
    assert starts["1"]["source"] == "log" and "1" not in problems


def test_without_a_log_today_the_start_is_yesterdays_start_plus_last_night(league, clock):
    for tid, g in LOG_GP.items():
        st._remember("starts", LEAGUE, PREV, tid, {**dict.fromkeys(st.COUNTS, 0), "GP": g, "PTS": 1000})
    save_last_night({"1": 2})
    clock["started"] = True
    rows = {r["team_id"]: r for r in st.tables(LEAGUE)["teams"]}
    assert rows["1"]["source"] == "chain" and rows["1"]["start"]["GP"] == 102 and rows["1"]["start"]["PTS"] == 1020
    assert rows["2"]["start"]["GP"] == 90


def test_starts_are_saved_for_the_next_day(league, clock, monkeypatch):
    snapshot(LOG_GP)
    save_all_logs()
    save_last_night({"1": 2})
    st.tables(LEAGUE)
    assert st._load(LEAGUE)["starts"][DAY]["1"]["line"]["GP"] == 102
    # The next day: no snapshot needed, yesterday's saved start is the reference.
    monkeypatch.setattr(st, "_day", lambda: "2026-11-26")
    st.save_teamlog(LEAGUE, "1", teamlog_page(105, "1/1", "1/1", 1, 1, 1, 1, 1, 1, 1))
    st.page(f"{LEAGUE}-y{DAY}_1", 200, night_page(3))
    starts, _ = st._starts(store.load_league(LEAGUE), "2026-11-26")
    assert starts["1"]["source"] == "log"


def test_refresh_reads_logs_waiting_for_yahoo_again_only_every_ten_minutes(league, clock):
    snapshot(LOG_GP)
    save_all_logs()
    save_last_night({"1": 2})
    st.tables(LEAGUE)
    ids = lambda: {f["id"] for f in st.refresh(LEAGUE, direct=True)}  # noqa: E731
    assert f"st-{LEAGUE}-log1" in ids()
    clock["now"] += st.LOG_RETRY_S - 1
    assert f"st-{LEAGUE}-log1" not in ids()
    clock["now"] += 2
    assert f"st-{LEAGUE}-log1" in ids() and f"st-{LEAGUE}-log2" not in ids()


def test_the_earlier_one_day_file_is_read_as_that_days_logs(league, clock, data_dir):
    (data_dir / "stattracker_base").mkdir(parents=True, exist_ok=True)
    (data_dir / "stattracker_base" / f"{LEAGUE}.json").write_text(json.dumps(
        {"day": DAY, "teams": {"1": {"at": "x", "line": {"GP": 5}}}}))
    assert st.teamlogs(LEAGUE, DAY) == {"1": {"at": "x", "line": {"GP": 5}}}
    assert st._load(LEAGUE)["starts"] == {}


def test_only_the_last_week_is_kept(league, clock):
    for d in range(1, 12):
        st._remember("lines", LEAGUE, f"2026-11-{d:02d}", "1", {"GP": 0})
    assert sorted(st._load(LEAGUE)["lines"]) == [f"2026-11-{d:02d}" for d in range(5, 12)]


def test_tables_start_from_the_logs_when_nobody_played(league, clock):
    ready()
    out = st.tables(LEAGUE)
    rows = {r["team_id"]: r for r in out["teams"]}
    assert out["categories"] == st.CATEGORIES
    assert rows["1"]["mine"] and not rows["2"]["mine"]
    assert rows["2"]["totals"]["FG%"] == 380 / 800
    for r in rows.values():
        assert r["totals"] == r["start"] and r["per_game"] == r["start_per_game"]
        assert r["totals"]["Total"] == sum(r["totals"][f"pts_{c}"] for c in st.CATEGORIES)
    assert out["teams_read"] == 0 and out["fetched"] is None


def test_tables_add_todays_lines_to_the_start(league, clock):
    ready()
    clock["started"] = True
    st.page(f"{LEAGUE}-3", 200, team_page(
        [("PG", "A", _line_cells("30", "20/25", "10/10", 5, 55, 10, 10, 5, 5, 0))],
        ["", "20/25", "", "10/10", "", "5", "55", "10", "10", "5", "5", "0"]))
    rows = {r["team_id"]: r for r in st.tables(LEAGUE)["teams"]}
    gamma = rows["3"]
    assert gamma["today"]["GP"] == 1 and gamma["played"] == ["A"]
    assert gamma["totals"]["GP"] == 111 and gamma["totals"]["PTS"] == 1105
    assert gamma["totals"]["FG%"] == 440 / 1025 and gamma["totals"]["FT%"] == 130 / 170
    assert gamma["per_game"]["PTS"] == 1105 / 111
    # Gamma passes Alpha and Beta in points (1105 vs 1070 / 1040).
    assert gamma["start"]["pts_PTS"] == 2 and gamma["totals"]["pts_PTS"] == 3
    assert rows["2"]["totals"] == rows["2"]["start"]  # no page read: unchanged


def test_tables_report_when_every_team_page_was_read(league, clock):
    ready()
    for tid in "123":
        clock["now"] += 1
        st.page(f"{LEAGUE}-{tid}", 200, team_page([], EMPTY))
    out = st.tables(LEAGUE)
    assert out["teams_read"] == 3 and out["fetched"] == 1_000_001.0
    assert out["start_at"] == min(v["at"] for v in st.teamlogs(LEAGUE, DAY).values())
    assert all(r["source"] == "log" for r in out["teams"])


def test_tables_show_pending_downloads_and_errors(league, clock):
    ready()
    st.refresh(LEAGUE)
    st.page(f"{LEAGUE}-2", 500, "")
    out = st.tables(LEAGUE)
    assert out["pending"] is True
    assert "HTTP 500" in out["errors"]["2"]


def test_tables_use_the_leagues_shown_categories(league, clock):
    ready()
    store.save_league({**league, "team_stats": [{"team_id": "1", "GP": "1", "PTS": "1", "REB": "1", "TO": "1"}]})
    out = st.tables(LEAGUE)
    assert out["categories"] == ["PTS", "REB", "TO"]
    assert all(r["totals"]["Total"] == sum(r["totals"][f"pts_{c}"] for c in ["PTS", "REB", "TO"]) for r in out["teams"])


CUP_FINAL = {"events": [{"date": "2026-11-25T01:30Z", "competitions": [{"type": {"abbreviation": "CC"},
                                                                       "notes": [{"headline": "NBA Cup Championship"}]}]}]}


def test_a_cup_final_night_adds_nothing_to_the_start(league, clock, monkeypatch):
    # Yahoo's team page shows the Cup final's line, but its team logs leave it out.
    monkeypatch.setattr(st.requests, "get", lambda url, timeout: _Answer(CUP_FINAL if "dates=20261124" in url else {"events": []}))
    snapshot(LOG_GP)
    save_all_logs()
    save_last_night({"1": 1})
    rows = {r["team_id"]: r for r in st.tables(LEAGUE)["teams"]}
    assert rows["1"]["source"] == "log" and rows["1"]["start"]["GP"] == 100


def test_the_cup_final_day_itself_counts_nothing(league, clock, monkeypatch):
    monkeypatch.setattr(st.requests, "get", lambda url, timeout: _Answer(CUP_FINAL if "dates=20261125" in url else {"events": []}))
    snapshot(LOG_GP)
    save_all_logs()
    save_last_night({})
    st.page(f"{LEAGUE}-1", 200, night_page(1))
    out = st.tables(LEAGUE)
    assert "NBA Cup Championship" in out["note"]
    assert {r["team_id"]: r["today"]["GP"] for r in out["teams"]}["1"] == 0


def test_without_a_log_today_or_a_start_yesterday_the_chain_goes_back_a_day(league, clock):
    # Christmas: nothing read on the day before (no games then) and today's early tip-off passed before any log was.
    # Yesterday had a log; the day before it a saved start: yesterday's start is worked out first, then today's.
    before = "2026-11-23"
    for tid, g in LOG_GP.items():
        st._remember("starts", LEAGUE, before, tid, {**dict.fromkeys(st.COUNTS, 0), "GP": g - 2})
        st._remember("logs", LEAGUE, PREV, tid, {**dict.fromkeys(st.COUNTS, 0), "GP": g, "PTS": 1000})
    save_last_night()  # nobody played yesterday
    clock["started"] = True
    assert sorted({day for day, _ in st._lines_wanted(LEAGUE)}) == [before]  # the night before yesterday's log
    assert "yesterday's start couldn't be worked out either" in st.tables(LEAGUE)["error"]
    for tid in "123":
        st.page(f"{LEAGUE}-y{before}_{tid}", 200, night_page(2))
    rows = {r["team_id"]: r for r in st.tables(LEAGUE)["teams"]}
    assert rows["1"]["source"] == "chain" and rows["1"]["start"]["GP"] == 100 and rows["1"]["start"]["PTS"] == 1000
    assert st._load(LEAGUE)["starts"][PREV]["1"]["source"] == "log"


def test_a_game_on_counts_as_the_share_of_it_played():
    event = lambda state, period=1, clock=720.0: {"status": {"type": {"state": state}, "period": period, "clock": clock}}  # noqa: E731
    assert st._game_share(event("pre")) == 0
    assert st._game_share(event("in", 1, 0)) == 0.25  # 12 of 48 minutes
    assert st._game_share(event("in", 3, 360)) == 0.625
    assert st._game_share(event("in", 5, 200)) == 1  # overtime: a full game already
    assert st._game_share(event("post", 4, 0)) == 1
    # Over on Yahoo's page = 1; a team ESPN doesn't list = 1; ESPN down = whole games.
    assert st._live_gp([["GSW", False], ["LAL", True], ["BOS", False]], {"GSW": 0.25, "LAL": 0.9}) == 2.25
    assert st._live_gp([["GSW", False]], None) == 1
