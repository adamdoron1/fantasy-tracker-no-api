from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ftna import store

ET = ZoneInfo("America/New_York")


def _league(league_id: str = "900", pts: str = "1,000", total: float = 10.0) -> dict:
    return {
        "league_id": league_id,
        "name": "Test League",
        "team_stats": [
            {"team_id": "1", "Team": "Alpha Squad", "GP": "100", "FG%": ".480", "PTS": pts},
            {"team_id": "2", "Team": "Beta Crew", "GP": "98", "FG%": ".470", "PTS": "900"},
        ],
        "team_points": {"1": {"Total": total, "PTS": 2.0}, "2": {"Total": 8.0, "PTS": 1.0}},
    }


def _et(y: int, mo: int, d: int, h: int, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=ET)


# --- leagues and lineups ---

def test_league_round_trip_and_list_sorted_by_file() -> None:
    assert store.load_league("900") is None
    assert store.list_leagues() == []
    store.save_league({"league_id": "900", "name": "B"})
    store.save_league({"league_id": "100", "name": "A"})
    assert store.load_league("900") == {"league_id": "900", "name": "B"}
    assert [lg["league_id"] for lg in store.list_leagues()] == ["100", "900"]


def test_save_league_overwrites_and_leaves_no_tmp_file(data_dir: Path) -> None:
    store.save_league({"league_id": "900", "name": "Old"})
    store.save_league({"league_id": "900", "name": "New"})
    assert store.load_league("900")["name"] == "New"
    assert not list((data_dir / "leagues").glob("*.tmp"))


def test_lineups_are_kept_per_team_and_day() -> None:
    a = [{"player_id": "1", "selected_position": "PG"}]
    b = [{"player_id": "1", "selected_position": "BN"}]
    store.save_lineup("900", "3", "2026-11-01", a)
    store.save_lineup("900", "3", "2026-11-02", b)
    assert store.load_lineup("900", "3", "2026-11-01") == a
    assert store.load_lineup("900", "3", "2026-11-02") == b
    assert store.load_lineup("900", "4", "2026-11-01") is None


# --- standings snapshots ---

def test_snapshot_shape_drops_team_id_and_name_from_stats() -> None:
    store.save_standings_snapshot(_league(), at=_et(2026, 11, 20, 9))
    snap = store.load_standings_history("900")["2026-11-20"]
    assert snap["at"] == "2026-11-20T09:00:00-05:00"
    assert snap["teams"]["1"] == {"name": "Alpha Squad", "stats": {"GP": "100", "FG%": ".480", "PTS": "1,000"},
                                  "points": {"Total": 10.0, "PTS": 2.0}}
    assert set(snap["teams"]) == {"1", "2"}


def test_snapshot_day_turns_at_3am_new_york() -> None:
    store.save_standings_snapshot(_league(), at=_et(2026, 11, 21, 2, 59))
    store.save_standings_snapshot(_league(), at=_et(2026, 11, 21, 3, 0))
    assert sorted(store.load_standings_history("900")) == ["2026-11-20", "2026-11-21"]


def test_snapshot_converts_other_timezones_to_new_york() -> None:
    # 07:30 UTC = 02:30 ET: still the previous day.
    store.save_standings_snapshot(_league(), at=datetime(2026, 11, 21, 7, 30, tzinfo=ZoneInfo("UTC")))
    assert list(store.load_standings_history("900")) == ["2026-11-20"]


def test_later_morning_read_replaces_earlier_morning_read() -> None:
    store.save_standings_snapshot(_league(pts="1,000"), at=_et(2026, 11, 20, 8))
    store.save_standings_snapshot(_league(pts="1,050"), at=_et(2026, 11, 20, 11, 59))
    snap = store.load_standings_history("900")["2026-11-20"]
    assert snap["teams"]["1"]["stats"]["PTS"] == "1,050"
    assert snap["at"].startswith("2026-11-20T11:59")


def test_afternoon_read_does_not_replace_morning_read() -> None:
    store.save_standings_snapshot(_league(pts="1,000"), at=_et(2026, 11, 20, 9))
    store.save_standings_snapshot(_league(pts="1,200"), at=_et(2026, 11, 20, 12))
    store.save_standings_snapshot(_league(pts="1,300"), at=_et(2026, 11, 21, 1))  # still the 20th
    assert store.load_standings_history("900")["2026-11-20"]["teams"]["1"]["stats"]["PTS"] == "1,000"


def test_afternoon_read_kept_until_a_morning_read_arrives() -> None:
    store.save_standings_snapshot(_league(pts="1,100"), at=_et(2026, 11, 20, 2))  # day 19, after midnight
    store.save_standings_snapshot(_league(pts="1,200"), at=_et(2026, 11, 20, 15))
    store.save_standings_snapshot(_league(pts="1,300"), at=_et(2026, 11, 20, 18))
    assert store.load_standings_history("900")["2026-11-20"]["teams"]["1"]["stats"]["PTS"] == "1,300"
    store.save_standings_snapshot(_league(pts="1,400"), at=_et(2026, 11, 21, 2))  # still the 20th, not morning
    assert store.load_standings_history("900")["2026-11-20"]["teams"]["1"]["stats"]["PTS"] == "1,400"


def test_morning_read_replaces_afternoon_read_of_the_same_day() -> None:
    # An afternoon snapshot on disk (e.g. reads arriving out of order) gives way to a morning one.
    store.save_standings_snapshot(_league(pts="1,200"), at=_et(2026, 11, 20, 15))
    store.save_standings_snapshot(_league(pts="1,000"), at=_et(2026, 11, 20, 10))
    assert store.load_standings_history("900")["2026-11-20"]["teams"]["1"]["stats"]["PTS"] == "1,000"


def test_snapshot_needs_team_stats_and_team_points() -> None:
    no_points = {**_league(), "team_points": {}}
    no_stats = {**_league(), "team_stats": []}
    store.save_standings_snapshot(no_points, at=_et(2026, 11, 20, 9))
    store.save_standings_snapshot(no_stats, at=_et(2026, 11, 20, 9))
    store.save_standings_snapshot({"league_id": "900"}, at=_et(2026, 11, 20, 9))
    assert store.load_standings_history("900") == {}


def test_real_read_replaces_backfilled_day_even_in_the_afternoon() -> None:
    store.save_backfill("900", {"2026-11-20": {"1": {"name": "Alpha Squad", "stats": {}, "points": {}}}})
    store.save_standings_snapshot(_league(), at=_et(2026, 11, 20, 16))
    snap = store.load_standings_history("900")["2026-11-20"]
    assert "backfill" not in snap
    assert snap["teams"]["1"]["name"] == "Alpha Squad" and snap["at"]


def test_history_file_is_sorted_by_day(data_dir: Path) -> None:
    store.save_standings_snapshot(_league(), at=_et(2026, 11, 22, 9))
    store.save_standings_snapshot(_league(), at=_et(2026, 11, 20, 9))
    store.save_backfill("900", {"2026-11-21": {}})
    raw = (data_dir / "standings_history" / "900.json").read_text(encoding="utf-8")
    assert raw.index("2026-11-20") < raw.index("2026-11-21") < raw.index("2026-11-22")


# --- backfill ---

def test_backfill_never_overwrites_real_snapshot() -> None:
    store.save_standings_snapshot(_league(), at=_et(2026, 11, 20, 9))
    teams = {"1": {"name": "X", "stats": {"PTS": 1}, "points": {"Total": 1}}}
    written = store.save_backfill("900", {"2026-11-19": teams, "2026-11-20": teams})
    assert written == ["2026-11-19"]
    history = store.load_standings_history("900")
    assert history["2026-11-19"] == {"at": "", "backfill": True, "teams": teams}
    assert "backfill" not in history["2026-11-20"]


def test_backfill_replaces_earlier_backfill() -> None:
    store.save_backfill("900", {"2026-11-19": {"1": {"points": {"Total": 1}}}})
    assert store.save_backfill("900", {"2026-11-19": {"1": {"points": {"Total": 2}}}}) == ["2026-11-19"]
    assert store.load_standings_history("900")["2026-11-19"]["teams"]["1"]["points"]["Total"] == 2


def test_backfill_respects_inclusive_start_and_end() -> None:
    days = {d: {} for d in ("2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20", "2026-11-21")}
    written = store.save_backfill("900", days, start="2026-11-18", end="2026-11-20")
    assert written == ["2026-11-18", "2026-11-19", "2026-11-20"]
    assert sorted(store.load_standings_history("900")) == written


def test_backfill_with_nothing_to_write_creates_no_file(data_dir: Path) -> None:
    assert store.save_backfill("900", {"2026-11-01": {}}, start="2026-11-10") == []
    assert not (data_dir / "standings_history" / "900.json").exists()


# --- day games, raw pages ---

def test_day_games_round_trip_sorted(data_dir: Path) -> None:
    assert store.load_day_games("900") == {}
    store.save_day_games("900", {"2026-11-02": {"1": 5}, "2026-11-01": {"1": 4, "2": 6}})
    assert store.load_day_games("900") == {"2026-11-01": {"1": 4, "2": 6}, "2026-11-02": {"1": 5}}
    assert list(store.load_day_games("900")) == ["2026-11-01", "2026-11-02"]


def test_save_raw_writes_html_under_raw(data_dir: Path) -> None:
    store.save_raw("standings_900", "<html>é</html>")
    store.save_raw("standings_900", "<html>new</html>")
    assert (data_dir / "raw" / "standings_900.html").read_text(encoding="utf-8") == "<html>new</html>"


# --- per-league player lists ---

def test_do_not_roster_toggle_per_league() -> None:
    assert store.load_do_not_roster() == {}
    assert store.set_do_not_roster("900", "11", "Player One", True) == {"11": "Player One"}
    store.set_do_not_roster("900", "12", "Player Two", True)
    store.set_do_not_roster("901", "11", "Player One", True)
    assert store.set_do_not_roster("900", "11", "Player One", False) == {"12": "Player Two"}
    assert store.load_do_not_roster() == {"900": {"12": "Player Two"}, "901": {"11": "Player One"}}


def test_do_not_roster_drops_empty_league_and_ignores_unknown_off() -> None:
    store.set_do_not_roster("900", "11", "Player One", True)
    assert store.set_do_not_roster("900", "11", "Player One", False) == {}
    assert store.set_do_not_roster("902", "99", "Nobody", False) == {}
    assert store.load_do_not_roster() == {}


def test_roster_if_starting_toggle_per_league() -> None:
    assert store.load_roster_if_starting() == {}
    store.set_roster_if_starting("900", "11", "Player One", True)
    store.set_roster_if_starting("900", "12", "Player Two", True)
    assert store.set_roster_if_starting("900", "11", "Player One", False) == {"12": "Player Two"}
    store.set_roster_if_starting("900", "12", "Player Two", False)
    assert store.load_roster_if_starting() == {}
    # independent from do-not-roster
    assert store.load_do_not_roster() == {}


def test_punts_set_replace_and_clear() -> None:
    assert store.load_punts() == {}
    assert store.set_punts("900", ["FT%", "TO"]) == ["FT%", "TO"]
    store.set_punts("901", ["PTS"])
    store.set_punts("900", ["BLK"])
    assert store.load_punts() == {"900": ["BLK"], "901": ["PTS"]}
    assert store.set_punts("900", []) == []
    assert store.load_punts() == {"901": ["PTS"]}
