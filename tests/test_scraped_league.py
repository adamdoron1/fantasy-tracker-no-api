from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from ftna import names, store
from ftna.config import SEASON_END, SEASON_START
from ftna.crawl import ET
from ftna.scraped_league import (
    AllLeaguesPlayers, ScrapedLeague, _made_attempted, _number, league_data, team_stats_df,
)


@pytest.fixture(autouse=True)
def stats(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = pd.DataFrame({"player_name": ["Jaren Jackson", "Nikola Jokic"]})
    monkeypatch.setattr(names, "player_stats", lambda *a, **k: frame)


def _league(**extra) -> dict:
    data = {
        "league_id": "900",
        "name": "Test League",
        "my_team_id": "2",
        "scoring_type": "Rotisserie",
        "settings": {"num_teams": 12, "max_games_played": 82,
                     "roster_positions": {"PG": 1, "C": 2, "Util": 2, "BN": 3, "IL": 1}},
        "teams": {
            "1": {"name": "Alpha Squad", "roster": [
                {"name": "Jaren Jackson Jr.", "player_id": "10", "selected_position": "PF"}]},
            "2": {"name": "Beta Crew", "roster": [
                {"name": "Nikola Jokić", "player_id": "20", "selected_position": "C"},
                {"name": "Some Rookie", "player_id": "21", "selected_position": "BN"}]},
        },
        "team_stats": [{"team_id": "1", "Team": "Alpha Squad", "GP": "185", "FG%": ".488*", "FT%": ".802",
                        "3PTM": "374", "PTS": "3,666", "REB": "1,011", "AST": "802", "ST": "167",
                        "BLK": "140", "TO": "420"}],
    }
    return data | extra


# --- number parsing ---

@pytest.mark.parametrize("raw, value", [
    (".485*", 0.485), ("3,666", 3666.0), ("-", 0.0), ("", 0.0), (12, 12.0), ("-3", -3.0), ("1,234.5", 1234.5),
])
def test_number_reads_yahoo_cells(raw: object, value: float) -> None:
    assert _number(raw) == pytest.approx(value)


@pytest.mark.parametrize("raw, made_att", [
    ("92/193", (92.0, 193.0)), ("1,092/2,193", (1092.0, 2193.0)), ("-/-", (0.0, 0.0)), ("", (0.0, 0.0)),
])
def test_made_attempted_splits_on_slash(raw: str, made_att: tuple[float, float]) -> None:
    assert _made_attempted(raw) == made_att


# --- team_stats_df ---

def test_team_stats_df_from_raw_makes_and_attempts() -> None:
    df = team_stats_df([{"Team": "Alpha", "FG_RAW": "92/200", "FT_RAW": "30/40", "FG%": ".999", "PTS": "1,234"}])
    row = df.iloc[0]
    assert list(df.columns) == ["Team", "FGM", "FGA", "FG%", "FTM", "FTA", "FT%", "PTS"]
    assert (row["FGM"], row["FGA"], row["FTM"], row["FTA"]) == (92, 200, 30, 40)
    assert row["FG%"] == pytest.approx(0.46)  # computed from the raw numbers, not the page's %
    assert row["FT%"] == pytest.approx(0.75)
    assert row["PTS"] == 1234


def test_team_stats_df_with_rates_only() -> None:
    df = team_stats_df(_league()["team_stats"])
    assert list(df.columns) == ["Team", "GP", "FG%", "FT%", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"]
    row = df.iloc[0]
    assert row["FG%"] == pytest.approx(0.488)
    assert row["PTS"] == 3666 and row["REB"] == 1011 and row["GP"] == 185


def test_team_stats_df_zero_attempts_gives_zero_pct() -> None:
    df = team_stats_df([{"Team": "Alpha", "FG_RAW": "0/0", "FT_RAW": "-/-"}])
    assert df.iloc[0]["FG%"] == 0.0 and df.iloc[0]["FT%"] == 0.0


# --- ScrapedLeague ---

def test_settings_mimic_yahoo_api() -> None:
    s = ScrapedLeague(_league()).settings()
    assert s["name"] == "Test League"
    assert s["season"] == SEASON_START[:4]
    assert s["num_teams"] == 12
    assert s["max_games_played"] == 82
    assert s["end_date"] == SEASON_END
    assert s["scoring_type"] == "Rotisserie"
    assert s["roster_positions"][0] == {"position": "PG", "count": 1}
    assert {"position": "C", "count": 2} in s["roster_positions"]


def test_settings_num_teams_falls_back_to_saved_teams() -> None:
    s = ScrapedLeague(_league(settings={})).settings()
    assert s["num_teams"] == 2
    assert s["roster_positions"] == [] and s["max_games_played"] is None


def test_positions_teams_and_team_key() -> None:
    lg = ScrapedLeague(_league())
    assert lg.positions()["C"] == {"count": 2}
    assert lg.teams() == {"900.t.1": {"name": "Alpha Squad"}, "900.t.2": {"name": "Beta Crew"}}
    assert lg.team_key() == "900.t.2"
    assert lg.to_team("900.t.1").team_id == "1"


def test_taken_players_use_stats_spelling() -> None:
    taken = ScrapedLeague(_league()).taken_players()
    assert [p["name"] for p in taken] == ["Jaren Jackson", "Nikola Jokic", "Some Rookie"]
    assert taken[0]["yahoo_name"] == "Jaren Jackson Jr."
    assert ScrapedLeague(_league())._fetch_players("FA") == []


def test_team_roster_current_and_saved_day() -> None:
    lg = ScrapedLeague(_league())
    team = lg.to_team(lg.team_key())
    assert [p["player_id"] for p in team.roster()] == ["20", "21"]
    store.save_lineup("900", "2", "2026-11-01", [{"name": "Nikola Jokić", "player_id": "20", "selected_position": "BN"}])
    saved = team.roster(date(2026, 11, 1))
    assert saved == [{"name": "Nikola Jokic", "yahoo_name": "Nikola Jokić", "player_id": "20", "selected_position": "BN"}]
    assert team.roster("2026-11-01") == saved


def test_team_roster_past_day_without_lineup_raises() -> None:
    team = ScrapedLeague(_league()).to_team("900.t.2")
    yesterday = datetime.now(ET).date() - timedelta(days=1)
    with pytest.raises(LookupError):
        team.roster(yesterday)


def test_team_roster_today_or_later_without_lineup_is_current_roster() -> None:
    team = ScrapedLeague(_league()).to_team("900.t.2")
    today = datetime.now(ET).date()
    assert [p["player_id"] for p in team.roster(today)] == ["20", "21"]
    assert [p["player_id"] for p in team.roster(today + timedelta(days=3))] == ["20", "21"]


def test_unknown_team_has_empty_roster() -> None:
    assert ScrapedLeague(_league()).to_team("900.t.99").roster() == []


def test_all_leagues_players_spans_saved_leagues() -> None:
    store.save_league(_league())
    store.save_league(_league(league_id="901", teams={"1": {"name": "Gamma", "roster": [{"name": "Lone Wolf"}]}}))
    assert len(AllLeaguesPlayers().taken_players()) == 4


# --- league_data ---

def test_league_data_requires_saved_league() -> None:
    with pytest.raises(KeyError):
        league_data("900")


def test_league_data_from_saved_league() -> None:
    store.save_league(_league())
    ld = league_data("900")
    assert ld.league_id == "900"
    assert ld.game_cap == 820
    assert ld.my_team_name == "Beta Crew"
    assert ld.rosters == {"Alpha Squad": ["Jaren Jackson"], "Beta Crew": ["Nikola Jokic", "Some Rookie"]}
    assert ld.league_info == {"name": "Test League", "season": SEASON_START[:4], "num_teams": 12,
                              "league_id": "900", "scoring_type": "Rotisserie"}
    assert ld.team_stats_df.iloc[0]["PTS"] == 3666
    assert isinstance(ld.league_instance, ScrapedLeague)


def test_league_data_without_game_limit() -> None:
    store.save_league(_league(settings={"num_teams": 10}, scoring_type="Head-to-Head - Categories"))
    ld = league_data("900")
    assert ld.game_cap is None
    assert ld.league_info["num_teams"] == 10
