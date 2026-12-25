"""Rest-of-season projection: the order a team fills its remaining games in."""
import pandas as pd
import pytest

from ftna.tracker.rest_of_season_projector import compute_player_data, project_rest_of_season, punt_z_lookup


def _row(name: str, points: float, three: float, blocks: float) -> dict:
    return {"player_name": name, "games_played": 30, "points": points, "three_ptm": three, "rebounds": 6,
            "assists": 3, "steals": 1, "blocks": blocks, "turnovers": 2, "fga": 12, "fta": 4, "fgm": 6, "ftm": 3,
            "fg_pct": 0.5, "ft_pct": 0.75}


@pytest.fixture
def stats() -> pd.DataFrame:
    return pd.DataFrame([_row("Scorer", 30, 3.5, 0.3), _row("Rim Guard", 9, 0.1, 2.8), _row("Middle", 15, 1.5, 1.0)])


def test_punt_z_leaves_out_the_punted_categories(stats: pd.DataFrame):
    z, _, _ = compute_player_data(stats, pd.DataFrame({"player_name": [], "games_available": []}))
    assert z["scorer"] > z["rim guard"]
    punted = punt_z_lookup(stats, ["p/g", "3/g"])
    assert punted["rim guard"] > punted["scorer"]
    assert punt_z_lookup(stats, []) == pytest.approx(z)


def test_a_punting_team_fills_its_games_with_the_players_its_punt_values(stats: pd.DataFrame):
    games = pd.DataFrame({"player_name": ["Scorer", "Rim Guard", "Middle"], "games_available": [10, 10, 10]})
    z, per_game, left = compute_player_data(stats, games)
    common = dict(team_name="T", roster=["Scorer", "Rim Guard"], current_totals={"games_played": 0}, game_cap=10,
                  stats_lookup=per_game, games_lookup=left)
    assert project_rest_of_season(z_lookup=z, **common).players_used[0] == ("Scorer", 10)
    assert project_rest_of_season(z_lookup=punt_z_lookup(stats, ["p/g", "3/g"]), **common).players_used[0] == ("Rim Guard", 10)
