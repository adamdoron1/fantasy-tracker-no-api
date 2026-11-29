"""stats_source: the per-game player stats every feature reads (projections, season blend, spans)."""

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd
import pytest

from ftna import stats_source
from ftna.config import DB_PATH

COLUMNS = ["team", "oponent", "home", "player_id", "name", "minutes", "REB", "AST", "STL", "BLK", "TO",
           "PTS", "3PM", "FGA", "FGM", "FTA", "FTM", "game_date"]
PROJ_HEADER = "Name,Team,Pos,G,m/g,p/g,3/g,r/g,a/g,s/g,b/g,fg%,fga/g,ft%,fta/g,to/g"


def game(name: str, date: str, minutes: str = "30:00", team: str = "BOS", **stats: int) -> dict:
    """One box score row; stats not given are 0."""
    row = {c: 0 for c in COLUMNS} | {"team": team, "oponent": "NYK", "home": True,
                                     "player_id": abs(hash(name)) % 10**9, "name": name,
                                     "minutes": minutes, "game_date": date}
    return row | stats


def write_boxscores(rows: list[dict]) -> None:
    stats_source.ensure_boxscores_table()
    con = duckdb.connect(DB_PATH)
    try:
        con.executemany(f"INSERT INTO boxscores VALUES ({', '.join('?' * len(COLUMNS))})",
                        [[r[c] for c in COLUMNS] for r in rows])
    finally:
        con.close()
    stats_source.invalidate()


def write_projections(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join([PROJ_HEADER, *lines]) + "\n", encoding="utf-8")


@pytest.fixture(autouse=True)
def fresh_source(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> Iterator[Path]:
    """Caches cleared and a tiny projection CSV (Alpha, Bob Beta Jr., Gamma) in place of the real one."""
    csv = data_dir / "stats_projections.csv"
    write_projections(csv, [
        "Alpha,BOS,PG,70,30,20,2,5,4,1,0.5,0.5,16,0.8,5,2",
        "Bob Beta Jr.,NYK,C,60,25,10,0,10,1,0.5,2,0.6,10,0.6,4,1",
        "Gamma,LAL,SF,50,20,8,1,3,2,1,0.2,0.4,10,0.9,2,1",
    ])
    monkeypatch.setattr(stats_source, "PROJECTIONS_CSV", str(csv))
    monkeypatch.setattr(stats_source, "_player_weights", None)
    stats_source.invalidate()
    yield csv
    stats_source.invalidate()


def row(df: pd.DataFrame, name: str) -> pd.Series:
    return df.set_index("player_name").loc[name]


# --- name keys --------------------------------------------------------------

def test_name_key_drops_accents_periods_and_suffixes_but_keeps_two_words():
    assert stats_source.name_key("Nikola Jokić") == "nikola jokic"
    assert stats_source.name_key("Jaren Jackson Jr.") == "jaren jackson"
    assert stats_source.name_key("Gary Trent, Jr.") == "gary trent"
    assert stats_source.name_key("P.J. Washington III") == "pj washington"
    # A one-word surname that happens to be a suffix isn't cut down below two words.
    assert stats_source.name_key("Jr Smith") == "jr smith"


# --- before box scores --------------------------------------------------------

def test_without_box_scores_stats_come_from_the_projection_csv():
    assert not stats_source.has_boxscores()
    stats = stats_source.player_stats()
    alpha = row(stats, "Alpha")
    assert alpha["games_played"] == 70
    assert alpha["points"] == 20
    assert alpha["fga"] == 16 and alpha["fgm"] == pytest.approx(8.0)  # makes = attempts x pct
    assert alpha["fta"] == 5 and alpha["ftm"] == pytest.approx(4.0)
    assert stats_source.describe()["kind"] == "projections"
    mapping = stats_source.player_team_mapping()
    assert dict(zip(mapping["player_name"], mapping["team_abbreviation"]))["Bob Beta Jr."] == "NYK"


def test_an_empty_boxscores_table_still_means_projections():
    stats_source.ensure_boxscores_table()
    stats_source.ensure_boxscores_table()  # idempotent
    con = duckdb.connect(DB_PATH, read_only=True)
    try:
        cols = [r[0] for r in con.execute("DESCRIBE boxscores").fetchall()]
        count = con.execute("SELECT count(*) FROM boxscores").fetchall()[0][0]
    finally:
        con.close()
    assert cols == COLUMNS
    assert count == 0
    assert not stats_source.has_boxscores()
    assert set(stats_source.player_stats()["player_name"]) == {"Alpha", "Bob Beta Jr.", "Gamma"}


def test_has_boxscores_is_cached_until_invalidated():
    stats_source.ensure_boxscores_table()
    assert not stats_source.has_boxscores()
    con = duckdb.connect(DB_PATH)
    try:
        con.execute(f"INSERT INTO boxscores VALUES ({', '.join('?' * len(COLUMNS))})",
                    [game("Alpha", "2026-10-21")[c] for c in COLUMNS])
    finally:
        con.close()
    assert not stats_source.has_boxscores()  # still the cached answer
    stats_source.invalidate()
    assert stats_source.has_boxscores()


# --- season blend ---------------------------------------------------------------

def _alpha_two_games() -> list[dict]:
    return [game("Alpha", d, minutes="36:00", PTS=30, FGA=20, FGM=12, FTA=10, FTM=9, REB=5)
            for d in ("2026-10-21", "2026-10-23")]


def test_blend_weights_the_projection_as_w_games_with_percentages_through_makes():
    write_boxscores(_alpha_two_games())
    stats = stats_source.player_stats()  # default W = 10
    a = row(stats, "Alpha")
    assert a["points"] == pytest.approx((20 * 10 + 30 * 2) / 12)
    assert a["minutes_per_game"] == pytest.approx((30 * 10 + 36 * 2) / 12)
    # fgm (8*10 + 12*2)/12, fga (16*10 + 20*2)/12: fg% is their ratio, not a blend of the two pcts.
    assert a["fg_pct"] == pytest.approx(104 / 200)
    assert a["ft_pct"] == pytest.approx((4 * 10 + 9 * 2) / (5 * 10 + 10 * 2))
    assert a["games_played"] == 70  # the projected season length
    assert a["season_games"] == 2
    assert stats_source.describe() == {"kind": "blend", "file": "stats_projections.csv", "weight": 10.0}


def test_blend_keeps_projection_only_and_season_only_players_as_they_are():
    write_boxscores(_alpha_two_games() + [game("Rookie", "2026-10-21", PTS=7, FGA=5, FGM=3)])
    stats = stats_source.player_stats()
    rookie = row(stats, "Rookie")
    assert rookie["points"] == 7 and rookie["season_games"] == 1 and rookie["games_played"] == 1
    gamma = row(stats, "Gamma")
    assert gamma["points"] == 8 and gamma["season_games"] == 0 and gamma["games_played"] == 50


def test_projection_weight_comes_from_settings_and_zero_means_season_only(data_dir: Path):
    write_boxscores(_alpha_two_games())
    (data_dir / "settings.json").write_text(json.dumps({"projection_weight_games": 2}), encoding="utf-8")
    assert stats_source.player_stats() is stats_source.player_stats()  # cached frame
    assert row(stats_source.player_stats(), "Alpha")["points"] == pytest.approx((20 * 2 + 30 * 2) / 4)

    stats_source.set_projection_weight(0)
    season = stats_source.player_stats()
    assert set(season["player_name"]) == {"Alpha"}  # no projection rows mixed in
    assert row(season, "Alpha")["points"] == 30
    assert stats_source.describe()["kind"] == "boxscores"
    with pytest.raises(ValueError):
        stats_source.set_projection_weight(-1)


def test_a_one_call_weight_overrides_the_setting_without_changing_it():
    write_boxscores(_alpha_two_games())
    assert row(stats_source.player_stats(weight=0), "Alpha")["points"] == 30
    assert row(stats_source.player_stats(weight=2), "Alpha")["points"] == pytest.approx(25)
    assert stats_source.projection_weight() == 10
    assert row(stats_source.player_stats(), "Alpha")["points"] == pytest.approx(260 / 12)


def test_player_weights_override_w_by_name_key_and_only_with_per_player(data_dir: Path):
    write_boxscores(_alpha_two_games() + [game("Bob Beta", d, PTS=20, REB=6) for d in ("2026-10-21", "2026-10-22")])
    stats_source.set_player_weight("  bob beta jr.  ", 0, note=" back from injury ")
    saved = json.loads((data_dir / "player_weights.json").read_text(encoding="utf-8"))
    assert saved == {"bob beta": {"name": "bob beta jr.", "weight": 0.0, "note": "back from injury"}}

    stats = stats_source.player_stats()
    assert row(stats, "Bob Beta")["points"] == 20  # own W = 0: season only, matched across "Jr."
    assert row(stats, "Alpha")["points"] == pytest.approx(260 / 12)  # everyone else: W = 10
    without = stats_source.player_stats(per_player=False)
    assert row(without, "Bob Beta")["points"] == pytest.approx((10 * 10 + 20 * 2) / 12)

    stats_source.remove_player_weight("Bob Beta Jr.")
    assert stats_source.player_weights() == {}
    assert row(stats_source.player_stats(), "Bob Beta")["points"] == pytest.approx(140 / 12)


def test_player_weight_input_is_validated():
    with pytest.raises(ValueError):
        stats_source.set_player_weight("Alpha", -1)
    with pytest.raises(ValueError):
        stats_source.set_player_weight("   ", 3)


def test_player_weights_apply_even_when_w_is_zero(data_dir: Path):
    write_boxscores(_alpha_two_games())
    stats_source.set_projection_weight(0)
    stats_source.set_player_weight("Alpha", 10)
    assert row(stats_source.player_stats(), "Alpha")["points"] == pytest.approx(260 / 12)


def test_pricing_frame_counts_real_games_and_filters_on_them():
    write_boxscores(_alpha_two_games() + [game("Bob Beta", "2026-10-21", PTS=20)])
    frame = stats_source.pricing_frame(None)
    by_name = frame.set_index("Name")
    assert by_name.loc["Alpha", "g"] == 2  # real games, not the projected 70
    assert by_name.loc["Gamma", "g"] == 0
    assert by_name.loc["Alpha", "fg%"] == pytest.approx(104 / 200)
    assert set(stats_source.pricing_frame(2)["Name"]) == {"Alpha"}
    assert list(frame.columns) == ["Name", "g", "mpg", "p/g", "3/g", "r/g", "a/g", "s/g", "b/g", "to/g",
                                   "fga/g", "fta/g", "fg%", "ft%"]


# --- spans ----------------------------------------------------------------------

def _days_ago(n: int) -> str:
    return (datetime.now(ZoneInfo("America/New_York")).date() - timedelta(days=n)).isoformat()


@pytest.fixture
def span_games() -> None:
    """Delta: four games 3 / 10 / 20 / 40 days ago (10, 20, 30, 40 points; the 10-day one a 5-minute game).
    Echo: one game 3 days ago, no free throws."""
    write_boxscores([
        game("Delta", _days_ago(3), PTS=10, FGA=10, FGM=1, FTA=1, FTM=1),
        game("Delta", _days_ago(10), minutes="5:30", PTS=20, FGA=2, FGM=2, FTA=9, FTM=0),
        game("Delta", _days_ago(20), PTS=30, FGA=10, FGM=5),
        game("Delta", _days_ago(40), PTS=40, FGA=10, FGM=10, STL=4),
        game("Echo", _days_ago(3), minutes="12:00", PTS=6, FGA=4, FGM=3),
    ])


@pytest.mark.parametrize(("kind", "games", "points"), [
    ("week", 1, 10), ("2weeks", 2, 15), ("month", 3, 20), ("season", 4, 25),
])
def test_span_days_keep_recent_games(span_games: None, kind: str, games: int, points: float):
    d = row(stats_source.span_stats({"kind": kind}), "Delta")
    assert d["games_played"] == games
    assert d["points"] == pytest.approx(points)


def test_span_percentages_are_total_makes_over_total_attempts(span_games: None):
    d = row(stats_source.span_stats({"kind": "season"}), "Delta")
    assert d["fg_pct"] == pytest.approx(18 / 32)  # not the mean of .1, 1, .5, 1
    assert d["ft_pct"] == pytest.approx(1 / 10)
    assert d["steals"] == pytest.approx(1.0)
    assert d["minutes_per_game"] == pytest.approx((30 * 3 + 5.5) / 4)
    assert row(stats_source.span_stats({"kind": "season"}), "Echo")["ft_pct"] == 0.0  # no attempts


def test_span_last_n_games_and_min_minutes(span_games: None):
    last2 = row(stats_source.span_stats({"kind": "games", "games": 2}), "Delta")
    assert (last2["games_played"], last2["points"]) == (2, 15)
    # The short game is dropped first, so an older game with enough minutes takes its place.
    last2_long = row(stats_source.span_stats({"kind": "games", "games": 2, "min_minutes": 20}), "Delta")
    assert (last2_long["games_played"], last2_long["points"]) == (2, 20)
    long_only = stats_source.span_stats({"kind": "season", "min_minutes": 20})
    assert "Echo" not in set(long_only["player_name"])  # his only game was 12 minutes
    assert row(long_only, "Delta")["games_played"] == 3


def test_span_date_range_is_inclusive_and_open_ended(span_games: None):
    rng = {"kind": "range", "start": _days_ago(20), "end": _days_ago(10)}
    assert row(stats_source.span_stats(rng), "Delta")["points"] == pytest.approx(25)
    assert "Echo" not in set(stats_source.span_stats(rng)["player_name"])
    up_to = row(stats_source.span_stats({"kind": "range", "end": _days_ago(20)}), "Delta")
    assert (up_to["games_played"], up_to["points"]) == (2, 35)
    assert stats_source.span_game_dates(rng) == (_days_ago(20), _days_ago(10))
    assert stats_source.span_game_dates({"kind": "range", "start": _days_ago(1)}) == (None, None)


def test_is_full_season():
    assert stats_source.is_full_season(None)
    assert stats_source.is_full_season({})
    assert stats_source.is_full_season({"kind": "season"})
    assert not stats_source.is_full_season({"kind": "season", "min_minutes": 10})
    assert not stats_source.is_full_season({"kind": "week"})


def test_player_stats_over_a_span_blends_with_the_span_game_count(span_games: None):
    write_projections(Path(stats_source.PROJECTIONS_CSV), ["Delta,BOS,PG,70,30,40,0,0,0,0,0,0.5,10,0.8,2,0"])
    stats_source.invalidate()
    week = {"kind": "week"}
    assert row(stats_source.player_stats(weight=0, span=week), "Delta")["points"] == 10
    blended = row(stats_source.player_stats(weight=1, span=week), "Delta")
    assert blended["points"] == pytest.approx((40 * 1 + 10 * 1) / 2)
    assert blended["season_games"] == 1
    assert stats_source.pricing_frame(None, 0, span=week).set_index("Name").loc["Delta", "g"] == 1
