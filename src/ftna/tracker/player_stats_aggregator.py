"""
Pure functions for aggregating player stats from game-by-game data.

This module calculates mean stats per player based on configurable aggregation rules,
with all core logic implemented as pure functions for testability and Flask compatibility.
"""
from dataclasses import dataclass
from typing import Optional, List
import pandas as pd
import duckdb

from ftna.tracker.aggregation_rules import (
    AggregationConfig,
    AggregationRule,
    get_rule_for_player
)


@dataclass(frozen=True)
class PlayerAggregatedStats:
    """Immutable container for a player's aggregated statistics.

    Attributes:
        player_name: Full name of the player
        games_played: Number of games included in aggregation
        minutes_per_game: Average minutes per game
        points: Average points per game
        rebounds: Average rebounds per game
        assists: Average assists per game
        steals: Average steals per game
        blocks: Average blocks per game
        turnovers: Average turnovers per game
        fg_pct: Field goal percentage (aggregated correctly, not averaged)
        ft_pct: Free throw percentage (aggregated correctly, not averaged)
        three_ptm: Average three-pointers made per game
        fgm: Average field goals made per game
        fga: Average field goal attempts per game
        ftm: Average free throws made per game
        fta: Average free throw attempts per game
    """
    player_name: str
    games_played: int
    minutes_per_game: float
    points: float
    rebounds: float
    assists: float
    steals: float
    blocks: float
    turnovers: float
    fg_pct: float
    ft_pct: float
    three_ptm: float
    fgm: float
    fga: float
    ftm: float
    fta: float


# ==============================================================================
# Pure Functions - No Side Effects
# ==============================================================================

def parse_minutes_to_float(minutes_str: str) -> float:
    """Convert MM:SS format to float minutes.

    Args:
        minutes_str: String in format "MM:SS" (e.g., "45:15")

    Returns:
        Float minutes (e.g., 45.25)
    """
    try:
        parts = minutes_str.split(':')
        mins = int(parts[0])
        secs = int(parts[1]) if len(parts) > 1 else 0
        return mins + (secs / 60.0)
    except:
        return 0.0


def filter_games_by_rule(
    games_df: pd.DataFrame,
    rule: AggregationRule
) -> pd.DataFrame:
    """Filter games based on aggregation rule criteria.

    Pure function - returns filtered dataframe without mutating input.

    Args:
        games_df: DataFrame with columns: game_date, minutes (MM:SS format)
        rule: Aggregation rule specifying filters

    Returns:
        Filtered DataFrame (may be empty if no games match)
    """
    filtered = games_df.copy()

    # Filter by minimum minutes (convert from MM:SS string to float)
    if rule.min_minutes_per_game > 0:
        filtered['minutes_numeric'] = filtered['minutes'].apply(parse_minutes_to_float)
        filtered = filtered[filtered['minutes_numeric'] >= rule.min_minutes_per_game]
        filtered = filtered.drop(columns=['minutes_numeric'])

    # Filter by start date
    if rule.start_date is not None:
        filtered = filtered[filtered['game_date'] >= rule.start_date]

    # Filter by end date
    if rule.end_date is not None:
        filtered = filtered[filtered['game_date'] <= rule.end_date]

    return filtered


def calculate_percentage_stat(
    made_total: float,
    attempt_total: float
) -> float:
    """Calculate percentage statistic correctly (not by averaging percentages).

    Pure function - no side effects.

    Args:
        made_total: Total makes across all games
        attempt_total: Total attempts across all games

    Returns:
        Percentage as decimal (0.0 to 1.0), or 0.0 if no attempts
    """
    if attempt_total == 0:
        return 0.0
    return made_total / attempt_total


def aggregate_player_stats(
    games_df: pd.DataFrame
) -> Optional[PlayerAggregatedStats]:
    """Aggregate stats from filtered games into mean per-game stats.

    Pure function - performs calculation without database access.

    Args:
        games_df: Filtered DataFrame for a single player with columns:
                  name, minutes (MM:SS), PTS, REB, AST, STL, BLK, TO,
                  FGM, FGA, FTM, FTA, 3PM

    Returns:
        PlayerAggregatedStats object, or None if no games in DataFrame
    """
    if len(games_df) == 0:
        return None

    games_played = len(games_df)
    player_name = games_df.iloc[0]['name']

    # Convert minutes from MM:SS to float
    minutes_float = games_df['minutes'].apply(parse_minutes_to_float)

    # Calculate per-game averages for counting stats
    stats = {
        'minutes_per_game': minutes_float.mean(),
        'points': games_df['PTS'].mean(),
        'rebounds': games_df['REB'].mean(),
        'assists': games_df['AST'].mean(),
        'steals': games_df['STL'].mean(),
        'blocks': games_df['BLK'].mean(),
        'turnovers': games_df['TO'].mean(),
        'three_ptm': games_df['3PM'].mean(),
        'fgm': games_df['FGM'].mean(),
        'fga': games_df['FGA'].mean(),
        'ftm': games_df['FTM'].mean(),
        'fta': games_df['FTA'].mean()
    }

    # Calculate percentage stats correctly (total makes / total attempts)
    fg_pct = calculate_percentage_stat(
        made_total=games_df['FGM'].sum(),
        attempt_total=games_df['FGA'].sum()
    )

    ft_pct = calculate_percentage_stat(
        made_total=games_df['FTM'].sum(),
        attempt_total=games_df['FTA'].sum()
    )

    return PlayerAggregatedStats(
        player_name=player_name,
        games_played=games_played,
        fg_pct=fg_pct,
        ft_pct=ft_pct,
        **stats
    )


def aggregate_player_games(
    games_df: pd.DataFrame,
    player_name: str,
    rule: AggregationRule
) -> Optional[PlayerAggregatedStats]:
    """Aggregate stats for a single player using specified rule.

    Pure function - no database access, operates on in-memory DataFrame.

    Args:
        games_df: DataFrame containing all games (will be filtered for player)
        player_name: Name of player to aggregate
        rule: Aggregation rule to apply

    Returns:
        PlayerAggregatedStats or None if no games match the rule
    """
    # Filter for this player
    player_games = games_df[games_df['name'] == player_name]

    # Apply rule filters
    filtered_games = filter_games_by_rule(player_games, rule)

    # Aggregate the filtered games
    return aggregate_player_stats(filtered_games)


def aggregate_all_players(
    games_df: pd.DataFrame,
    config: AggregationConfig
) -> List[PlayerAggregatedStats]:
    """Aggregate stats for all players in the dataset using config rules.

    Pure function - no side effects.

    Args:
        games_df: DataFrame with all game-by-game data
        config: Aggregation configuration (default rule + player overrides)

    Returns:
        List of PlayerAggregatedStats (excludes players with no matching games)
    """
    all_players = games_df['name'].unique()
    results = []

    for player_name in all_players:
        # Get the rule for this player (override or default)
        rule = get_rule_for_player(config, player_name)

        # Aggregate their stats
        stats = aggregate_player_games(games_df, player_name, rule)

        if stats is not None and stats.games_played >= rule.min_games:
            results.append(stats)

    return results


def stats_to_dataframe(stats_list: List[PlayerAggregatedStats]) -> pd.DataFrame:
    """Convert list of player stats to a pandas DataFrame.

    Pure function - no side effects.

    Args:
        stats_list: List of PlayerAggregatedStats objects

    Returns:
        DataFrame with one row per player
    """
    if not stats_list:
        # Return empty DataFrame with correct columns
        return pd.DataFrame(columns=[
            'player_name', 'games_played', 'minutes_per_game',
            'points', 'rebounds', 'assists', 'steals', 'blocks',
            'turnovers', 'fg_pct', 'ft_pct', 'three_ptm',
            'fgm', 'fga', 'ftm', 'fta'
        ])

    data = [
        {
            'player_name': s.player_name,
            'games_played': s.games_played,
            'minutes_per_game': s.minutes_per_game,
            'points': s.points,
            'rebounds': s.rebounds,
            'assists': s.assists,
            'steals': s.steals,
            'blocks': s.blocks,
            'turnovers': s.turnovers,
            'fg_pct': s.fg_pct,
            'ft_pct': s.ft_pct,
            'three_ptm': s.three_ptm,
            'fgm': s.fgm,
            'fga': s.fga,
            'ftm': s.ftm,
            'fta': s.fta
        }
        for s in stats_list
    ]

    return pd.DataFrame(data)


# ==============================================================================
# I/O Functions - Side Effects Isolated Here
# ==============================================================================

def load_boxscores_from_db(db_path: str) -> pd.DataFrame:
    """Load all boxscore data from DuckDB.

    Side effect: Reads from database.

    Args:
        db_path: Path to DuckDB database file

    Returns:
        DataFrame with all game-by-game player stats

    Expected schema:
        - name: str (player name)
        - game_date: str (ISO format YYYY-MM-DD)
        - minutes: str (MM:SS format, e.g., "45:15")
        - PTS, REB, AST, STL, BLK, TO: int (counting stats)
        - FGM, FGA, FTM, FTA, 3PM: int (shooting stats)
    """
    conn = duckdb.connect(db_path, read_only=True)
    try:
        query = """
        SELECT
            name,
            game_date,
            minutes,
            PTS,
            REB,
            AST,
            STL,
            BLK,
            "TO",
            FGM,
            FGA,
            FTM,
            FTA,
            "3PM"
        FROM boxscores
        ORDER BY name, game_date
        """
        df = conn.execute(query).fetchdf()
        return df
    finally:
        conn.close()


def load_player_games(db_path: str, player_name: str) -> pd.DataFrame:
    """Load game-by-game data for a specific player.

    Side effect: Reads from database.

    Args:
        db_path: Path to DuckDB database file
        player_name: Name of the player

    Returns:
        DataFrame with games for this player only
    """
    conn = duckdb.connect(db_path, read_only=True)
    try:
        query = """
        SELECT
            name,
            game_date,
            minutes,
            PTS,
            REB,
            AST,
            STL,
            BLK,
            "TO",
            FGM,
            FGA,
            FTM,
            FTA,
            "3PM"
        FROM boxscores
        WHERE name = ?
        ORDER BY game_date
        """
        df = conn.execute(query, [player_name]).fetchdf()
        return df
    finally:
        conn.close()


# ==============================================================================
# High-Level Orchestration Functions
# ==============================================================================

def aggregate_from_database(
    db_path: str,
    config: AggregationConfig
) -> pd.DataFrame:
    """Load data from database and aggregate all players.

    Orchestration function - combines I/O and pure functions.

    Args:
        db_path: Path to DuckDB database file
        config: Aggregation configuration

    Returns:
        DataFrame with aggregated stats for all players
    """
    # I/O: Load data
    games_df = load_boxscores_from_db(db_path)

    # Pure: Aggregate
    stats_list = aggregate_all_players(games_df, config)

    # Pure: Convert to DataFrame
    return stats_to_dataframe(stats_list)


def aggregate_player_from_database(
    db_path: str,
    player_name: str,
    rule: AggregationRule
) -> Optional[PlayerAggregatedStats]:
    """Load data for one player and aggregate their stats.

    Orchestration function - combines I/O and pure functions.

    Args:
        db_path: Path to DuckDB database file
        player_name: Name of player to aggregate
        rule: Aggregation rule to apply

    Returns:
        PlayerAggregatedStats or None if no games match
    """
    # I/O: Load player games
    games_df = load_player_games(db_path, player_name)

    # Pure: Filter and aggregate
    filtered = filter_games_by_rule(games_df, rule)
    return aggregate_player_stats(filtered)
