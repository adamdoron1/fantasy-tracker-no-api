"""Where per-game player stats come from.

Before any box scores: the preseason projection CSV (DraftUtils format: Name,
Team, G, m/g, p/g, ..., fg%, fga/g, ft%, fta/g). After: each player's season
averages blended with his projection, the projection counting as W games of
data (data/settings.json "projection_weight_games"):

    stat = (projection * W + season average * games played) / (W + games played)

so every player moves toward his own numbers as his sample grows. W = 0 uses
season stats only. Percentages are blended through makes and attempts.
"""
import json
import threading
from pathlib import Path

import duckdb
import pandas as pd

from ftna.config import AGGREGATION_CONFIG_PATH, DATA_DIR, DB_PATH, PROJECTIONS_CSV
from ftna.tracker import games_remaining
from ftna.tracker.schedule_planner import _normalize_name
from ftna.tracker.shared_data import SharedDataStore

shared = SharedDataStore(db_path=DB_PATH, config_path=AGGREGATION_CONFIG_PATH)

_tracker_player_team_mapping = games_remaining.get_player_team_mapping
_has_boxscores: bool | None = None
_has_boxscores_lock = threading.Lock()
_projections: pd.DataFrame | None = None
_projected_stats: pd.DataFrame | None = None
_blended: tuple | None = None  # (season stats frame, weight, per-player weights, blended frame)
_player_weights: dict | None = None

SETTINGS_PATH = DATA_DIR / "settings.json"
# Per-player projection weights for players whose season so far isn't a fair guide (injury,
# role change, tiny sample): {name_key: {"name", "weight", "note"}}. Used in every league.
PLAYER_WEIGHTS_PATH = DATA_DIR / "player_weights.json"
DEFAULT_PROJECTION_WEIGHT = 10.0
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def name_key(name: str) -> str:
    """Lowercase, no accents or periods, no Jr./Sr./II-V suffix."""
    words = _normalize_name(name).replace(",", "").split()
    while len(words) > 2 and words[-1] in _SUFFIXES:
        words.pop()
    return " ".join(words)


def _settings() -> dict:
    return json.loads(SETTINGS_PATH.read_text(encoding="utf-8")) if SETTINGS_PATH.exists() else {}


def projection_weight() -> float:
    """W: how many games of data a player's projection counts as."""
    return float(_settings().get("projection_weight_games", DEFAULT_PROJECTION_WEIGHT))


def set_projection_weight(games: float) -> None:
    if games < 0:
        raise ValueError("The projection weight can't be negative")
    settings = _settings() | {"projection_weight_games": float(games)}
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=1), encoding="utf-8")


def player_weights() -> dict[str, dict]:
    """{name_key: {"name", "weight", "note"}}: per-player overrides of W."""
    global _player_weights
    if _player_weights is None:
        _player_weights = (json.loads(PLAYER_WEIGHTS_PATH.read_text(encoding="utf-8"))
                           if PLAYER_WEIGHTS_PATH.exists() else {})
    return _player_weights


def _save_player_weights(weights: dict[str, dict]) -> None:
    global _player_weights, _blended
    PLAYER_WEIGHTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    PLAYER_WEIGHTS_PATH.write_text(json.dumps(weights, indent=1, ensure_ascii=False), encoding="utf-8")
    _player_weights = weights
    _blended = None


def set_player_weight(name: str, weight: float, note: str = "") -> None:
    if weight < 0:
        raise ValueError("The projection weight can't be negative")
    if not name.strip():
        raise ValueError("No player name")
    _save_player_weights(player_weights() | {name_key(name): {"name": name.strip(), "weight": float(weight),
                                                              "note": note.strip()}})


def remove_player_weight(name: str) -> None:
    _save_player_weights({k: v for k, v in player_weights().items() if k != name_key(name)})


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
    # Requests run on several threads: the answer is stored only once it's known, or a request
    # arriving mid-check would see False and project from the projections alone.
    with _has_boxscores_lock:
        if _has_boxscores is None:
            found = False
            if Path(DB_PATH).exists():
                con = duckdb.connect(DB_PATH, read_only=True)
                try:
                    if con.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'boxscores'").fetchone():
                        found = con.execute("SELECT count(*) FROM boxscores").fetchone()[0] > 0
                finally:
                    con.close()
            _has_boxscores = found
        return _has_boxscores


def invalidate() -> None:
    global _has_boxscores, _projections, _projected_stats
    global _blended
    _has_boxscores = None
    _projections = None
    _projected_stats = None
    _blended = None
    shared.update_config(shared.aggregation_config)  # drops cached aggregates


def player_stats(weight: float | None = None, per_player: bool = True) -> pd.DataFrame:
    """Per-game stats per player: projections, blended with season averages
    once there are box scores (see the module docstring).

    The same frame is returned until the inputs change, so lookups built on
    it (like the name matcher) can be cached. weight overrides the saved
    projection weight for one call (a tab's what-if) and isn't cached.
    per_player applies the players' own weights (player_weights()) in place
    of W; Pricing turns it off unless asked.
    """
    global _blended
    if not has_boxscores():
        return projected_stats()
    season = shared.get_aggregated_stats()
    overrides = {k: v["weight"] for k, v in player_weights().items()} if per_player else {}
    if (weight is not None and weight != projection_weight()) or not per_player:
        weight = projection_weight() if weight is None else weight
        return season if weight == 0 and not overrides else blend(projected_stats(), season, weight, overrides)
    weight = projection_weight()
    if weight == 0 and not overrides:
        return season
    if _blended is None or _blended[0] is not season or _blended[1] != weight or _blended[2] != overrides:
        _blended = (season, weight, overrides, blend(projected_stats(), season, weight, overrides))
    return _blended[3]


_RATES = ["minutes_per_game", "points", "rebounds", "assists", "steals", "blocks", "turnovers",
          "three_ptm", "fgm", "fga", "ftm", "fta"]


def blend(projected: pd.DataFrame, season: pd.DataFrame, weight: float,
          overrides: dict[str, float] | None = None) -> pd.DataFrame:
    """Each player's per-game rates as (projection * W + season * n) / (W + n).

    overrides gives some players their own W, by name_key.

    n is the player's games played this season; a player missing from the
    projections keeps his season stats, one without games keeps his
    projection. games_played stays the season-long expectation (projected
    games) where there is a projection, since pricing and z-score weights use
    it that way; season_games is the real count.
    """
    proj = projected.assign(_key=projected["player_name"].map(name_key)).drop_duplicates("_key").set_index("_key")
    act = season.assign(_key=season["player_name"].map(name_key)).drop_duplicates("_key").set_index("_key")
    rows = []
    for key in act.index.union(proj.index):
        a = act.loc[key] if key in act.index else None
        p = proj.loc[key] if key in proj.index else None
        n = float(a["games_played"]) if a is not None else 0.0
        if p is None:
            row = a.to_dict()
        elif a is None or n == 0:
            row = p.to_dict()
        else:
            w = (overrides or {}).get(key, weight)
            row = {c: (p[c] * w + a[c] * n) / (w + n) for c in _RATES}
            row["player_name"] = a["player_name"]
            row["games_played"] = p["games_played"]
        row["season_games"] = int(n)
        row["fg_pct"] = row["fgm"] / row["fga"] if row["fga"] else 0.0
        row["ft_pct"] = row["ftm"] / row["fta"] if row["fta"] else 0.0
        rows.append(row)
    return pd.DataFrame(rows)[list(season.columns) + ["season_games"]]


def describe() -> dict:
    if not has_boxscores():
        return {"kind": "projections", "file": Path(PROJECTIONS_CSV).name}
    weight = projection_weight()
    if weight == 0:
        return {"kind": "boxscores", "file": Path(DB_PATH).name, "weight": 0.0}
    return {"kind": "blend", "file": Path(PROJECTIONS_CSV).name, "weight": weight}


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


def pricing_frame(min_games: int | None, weight: float | None = None, per_player: bool = False) -> pd.DataFrame:
    """player_stats() in the shape PricingManager.get_pricing_dataframe returns.

    min_games applies to the games behind each player's numbers: projected
    games where there's a projection, real games for a player without one.
    Players' own projection weights apply only with per_player.
    """
    df = player_stats(weight, per_player)
    if min_games is not None:
        df = df[df["games_played"] >= min_games]
    return pd.DataFrame({
        "Name": df["player_name"], "g": df["games_played"], "mpg": df["minutes_per_game"],
        "p/g": df["points"], "3/g": df["three_ptm"], "r/g": df["rebounds"], "a/g": df["assists"],
        "s/g": df["steals"], "b/g": df["blocks"], "to/g": df["turnovers"],
        "fga/g": df["fga"], "fta/g": df["fta"], "fg%": df["fg_pct"], "ft%": df["ft_pct"],
    })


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
