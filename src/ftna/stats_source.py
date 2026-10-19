"""Where per-game player stats come from.

Box scores once the database has any; until then, the preseason projection
CSV (DraftUtils format: Name, Team, G, m/g, p/g, ..., fg%, fga/g, ft%, fta/g).
"""
from pathlib import Path

import duckdb
import pandas as pd
from fantasy_basketball_tracker import games_remaining
from fantasy_basketball_tracker.shared_data import SharedDataStore

from ftna.config import AGGREGATION_CONFIG_PATH, DB_PATH, PROJECTIONS_CSV

shared = SharedDataStore(db_path=DB_PATH, config_path=AGGREGATION_CONFIG_PATH)

_tracker_player_team_mapping = games_remaining.get_player_team_mapping
_has_boxscores: bool | None = None
_projections: pd.DataFrame | None = None
_projected_stats: pd.DataFrame | None = None


# Same columns, in the same order, as the table get_boxscore_data creates on
# its first insert.
_BOXSCORES_SCHEMA = """
    team VARCHAR, oponent VARCHAR, home BOOLEAN, player_id BIGINT, name VARCHAR,
    minutes VARCHAR, REB BIGINT, AST BIGINT, STL BIGINT, BLK BIGINT, "TO" BIGINT,
    PTS BIGINT, "3PM" BIGINT, FGA BIGINT, FGM BIGINT, FTA BIGINT, FTM BIGINT,
    game_date VARCHAR
"""


def ensure_boxscores_table() -> None:
    """Create an empty boxscores table in a new database.

    Several tracker queries read it (games remaining, lineup history) and
    handle it being empty, but not missing.
    """
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(DB_PATH)
    try:
        con.execute(f"CREATE TABLE IF NOT EXISTS boxscores ({_BOXSCORES_SCHEMA})")
    finally:
        con.close()


def has_boxscores() -> bool:
    """Cached; call invalidate() after loading new box scores."""
    global _has_boxscores
    if _has_boxscores is None:
        _has_boxscores = False
        if Path(DB_PATH).exists():
            con = duckdb.connect(DB_PATH, read_only=True)
            try:
                if con.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'boxscores'").fetchone():
                    _has_boxscores = con.execute("SELECT count(*) FROM boxscores").fetchone()[0] > 0
            finally:
                con.close()
    return _has_boxscores


def invalidate() -> None:
    global _has_boxscores, _projections, _projected_stats
    _has_boxscores = None
    _projections = None
    _projected_stats = None
    shared.update_config(shared.aggregation_config)  # drops cached aggregates


def player_stats() -> pd.DataFrame:
    """Per-game stats from box scores, or the preseason projections before there are any."""
    return shared.get_aggregated_stats() if has_boxscores() else projected_stats()


def describe() -> dict:
    if has_boxscores():
        return {"kind": "boxscores", "file": Path(DB_PATH).name}
    return {"kind": "projections", "file": Path(PROJECTIONS_CSV).name}


def _projection_csv() -> pd.DataFrame:
    global _projections
    if _projections is None:
        _projections = pd.read_csv(PROJECTIONS_CSV)
    return _projections


def projected_stats() -> pd.DataFrame:
    """The projection CSV in the shape aggregate_from_database returns."""
    global _projected_stats
    if _projected_stats is None:
        _projected_stats = _projected_frame(_projection_csv())
    return _projected_stats


def _projected_frame(p: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({
        "player_name": p["Name"],
        "games_played": p["G"],
        "minutes_per_game": p["m/g"],
        "points": p["p/g"],
        "rebounds": p["r/g"],
        "assists": p["a/g"],
        "steals": p["s/g"],
        "blocks": p["b/g"],
        "turnovers": p["to/g"],
        "fg_pct": p["fg%"],
        "ft_pct": p["ft%"],
        "three_ptm": p["3/g"],
        "fgm": p["fga/g"] * p["fg%"],
        "fga": p["fga/g"],
        "ftm": p["fta/g"] * p["ft%"],
        "fta": p["fta/g"],
    })


def pricing_frame(min_games: int | None) -> pd.DataFrame:
    """The projection CSV in the shape PricingManager.get_pricing_dataframe returns."""
    p = _projection_csv()
    if min_games is not None:
        p = p[p["G"] >= min_games]
    cols = ["p/g", "3/g", "r/g", "a/g", "s/g", "b/g", "to/g", "fga/g", "fta/g", "fg%", "ft%"]
    return pd.concat([p[["Name"]], p["G"].rename("g"), p["m/g"].rename("mpg"), p[cols]], axis=1)


def player_team_mapping(league=None, db_path: str = DB_PATH) -> pd.DataFrame:
    """player_name -> team_abbreviation, from box scores or else the projection CSV."""
    if has_boxscores():
        return _tracker_player_team_mapping(league, db_path)
    p = _projection_csv()
    return pd.DataFrame({"player_name": p["Name"], "team_abbreviation": p["Team"]})


# The tracker's games-remaining calculation looks players' NBA teams up in
# the box scores, which are empty before the season. Route it through the
# fallback above.
games_remaining.get_player_team_mapping = player_team_mapping
