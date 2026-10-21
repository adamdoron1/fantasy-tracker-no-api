"""
Calculate games remaining per player for fantasy leagues.

This module combines:
1. Team schedule data (Component 2)
2. Injury games missed data (Component 1)
3. Yahoo Fantasy league settings

To calculate games available for each player in a fantasy league.
"""
from typing import Dict, Optional, Tuple, Any
import unicodedata
import pandas as pd
import duckdb

from .nba_schedule import get_all_team_games_remaining, get_team_b2b_remaining
from .aggregation_rules import PlayerGamesRule


def _normalize_name(name: str) -> str:
    """Strip diacritics, periods, and normalize whitespace for name matching."""
    nfkd = unicodedata.normalize('NFD', name)
    stripped = ''.join(c for c in nfkd if unicodedata.category(c) != 'Mn')
    stripped = stripped.replace('.', '')   # P.J. → PJ, Jr. → Jr
    return ' '.join(stripped.lower().split())  # collapse whitespace


def get_league_settings_from_yahoo(
    league: Any  # FantasyLeague or any object with Yahoo API access
) -> Tuple[str, str, Optional[int]]:
    """
    Extract league settings from Yahoo Fantasy API.

    Pure function - reads from Yahoo API but no side effects.

    Args:
        league: FantasyLeague instance with Yahoo API access

    Returns:
        Tuple of (scoring_type, end_date, game_cap)
        - scoring_type: "roto" or "head2head"
        - end_date: League end date in YYYY-MM-DD format
        - game_cap: Total games allowed per team (None if no cap)

    Raises:
        ValueError: If league data cannot be fetched
    """
    try:
        # Get league settings from yfpy
        league_settings = league.league.settings()

        # Extract scoring type
        scoring_type = league_settings.scoring_type.lower()

        # Extract end date
        end_date_obj = league.league.end_date()
        if isinstance(end_date_obj, str):
            end_date = end_date_obj
        else:
            # Convert datetime object to string
            end_date = end_date_obj.strftime('%Y-%m-%d')

        # Extract game cap (sum of position limits)
        game_cap = None
        if hasattr(league_settings, 'roster_positions'):
            # Game cap is sum of all position game limits
            # This varies by league settings
            game_cap = league_settings.max_games_per_season if hasattr(league_settings, 'max_games_per_season') else None

        return scoring_type, end_date, game_cap

    except Exception as e:
        raise ValueError(f"Failed to fetch league settings: {e}")


def get_player_team_mapping(
    league: Optional[Any] = None,
    db_path: str = "nba_boxscores.duckdb"
) -> pd.DataFrame:
    """
    Get mapping of player names to their NBA teams.

    Uses both Yahoo Fantasy rosters and DuckDB player data.

    Pure function - reads data but no side effects.

    Args:
        league: FantasyLeague instance
        db_path: Path to DuckDB database

    Returns:
        DataFrame with columns: player_name, team_abbreviation
    """
    conn = duckdb.connect(db_path, read_only=True)

    try:
        # Get the set of real NBA teams from the schedule table so we can
        # exclude exhibition games (All-Star, Rising Stars, etc.) whose
        # fake team abbreviations (WLD, STP, STR, …) would otherwise be
        # picked as a player's "current team".
        nba_teams = conn.execute(
            "SELECT DISTINCT team_abbreviation FROM nba_schedule"
        ).fetchdf()['team_abbreviation'].tolist()

        # Also accept the boxscore-side equivalents of mapped abbreviations
        # (schedule stores ESPN abbrevs like SA; boxscores store SAS).
        _SCHEDULE_TO_BOXSCORE = {
            'SA': 'SAS', 'NO': 'NOP', 'NY': 'NYK',
            'UTAH': 'UTA', 'WSH': 'WAS',
        }
        valid_teams = set(nba_teams) | set(_SCHEDULE_TO_BOXSCORE.values())

        # Get each player's team from their most recent *regular-season* game
        # (not just the single latest date, which only has ~70 players)
        players_df = conn.execute("""
            SELECT player_name, team_abbreviation
            FROM (
                SELECT
                    name as player_name,
                    team as team_abbreviation,
                    ROW_NUMBER() OVER (PARTITION BY name ORDER BY game_date DESC) as rn
                FROM boxscores
                WHERE team IN (SELECT UNNEST(?::VARCHAR[]))
            )
            WHERE rn = 1
        """, [list(valid_teams)]).fetchdf()

        return players_df

    finally:
        conn.close()


def get_injury_data(
    db_path: str = "nba_boxscores.duckdb"
) -> pd.DataFrame:
    """
    Get current injury data from DuckDB.

    Pure function - reads from database but no side effects.

    Args:
        db_path: Path to DuckDB database

    Returns:
        DataFrame with columns: player_name, team_abbrev, injury_code,
                               injury_status, games_missed
    """
    conn = duckdb.connect(db_path, read_only=True)

    try:
        # Check if table exists
        tables = conn.execute("""
            SELECT table_name
            FROM information_schema.tables
            WHERE table_name = 'player_injuries'
        """).fetchall()

        if not tables:
            # Return empty dataframe with expected columns
            return pd.DataFrame(columns=[
                'player_name', 'team_abbrev', 'injury_code',
                'injury_status', 'games_missed'
            ])

        # Get injury data
        injury_df = conn.execute("""
            SELECT
                player_name,
                team_abbrev,
                injury_code,
                injury_status,
                games_missed
            FROM player_injuries
        """).fetchdf()

        return injury_df

    finally:
        conn.close()


def _apply_games_rule(row: pd.Series, games_rules: Dict[str, PlayerGamesRule]) -> float:
    """Apply per-player load management rule to compute final projected games.

    Args:
        row: DataFrame row with 'player_name', 'games_available', 'b2b_games_remaining'
        games_rules: Dict of normalized player name → PlayerGamesRule

    Returns:
        Adjusted games count (non-negative float)
    """
    norm = _normalize_name(row['player_name'])
    rule = games_rules.get(norm, PlayerGamesRule())
    base = row['games_available']
    b2b = row['b2b_games_remaining']

    after_b2b = (base - b2b) if rule.no_b2b else base
    after_rest = base * (1 - rule.rest_pct) if rule.rest_pct > 0 else base

    if rule.no_b2b or rule.rest_pct > 0:
        return max(0.0, min(after_b2b, after_rest))
    return base


def calculate_player_games_available(
    league: Optional[Any] = None,
    db_path: str = "nba_boxscores.duckdb",
    end_date_override: Optional[str] = None,
    player_games_overrides: Optional[Dict[str, PlayerGamesRule]] = None,
) -> pd.DataFrame:
    """
    Calculate games available for all players in a fantasy league.

    Combines:
    1. Team schedule data (games remaining per team)
    2. Injury data (games missed per player)
    3. League settings (end date)
    4. Per-player load management rules (B2B skips and rest %)

    Formula:
        games_available = team_games_remaining - injury_games_missed
        after_b2b       = games_available - b2b_games_remaining  (if no_b2b)
        after_rest      = games_available * (1 - rest_pct)       (if rest_pct > 0)
        games_final     = min(after_b2b, after_rest)

    Pure function - reads data but no side effects.

    Args:
        league: FantasyLeague instance with Yahoo API access
        db_path: Path to DuckDB database
        end_date_override: Optional override for league end date (YYYY-MM-DD)
        player_games_overrides: Per-player PlayerGamesRule dict (keyed by player name)

    Returns:
        DataFrame with columns:
            - player_name
            - team_abbreviation
            - team_games_remaining
            - b2b_games_remaining
            - injury_games_missed
            - games_available
            - injury_status
            - injury_code

    Raises:
        ValueError: If league is not ROTO format or end_date not provided
    """
    # Get league settings if league object provided
    if league is not None:
        scoring_type, end_date, game_cap = get_league_settings_from_yahoo(league)

        # Skip head-to-head leagues
        if 'head' in scoring_type.lower():
            raise ValueError(f"This calculator is only for ROTO leagues. Found: {scoring_type}")
    else:
        # No league provided - must use override
        if end_date_override is None:
            raise ValueError("Must provide either league object or end_date_override")
        end_date = end_date_override
        scoring_type = "roto (assumed)"
        game_cap = None

    # Use override if provided
    if end_date_override:
        end_date = end_date_override

    print(f"League Settings:")
    print(f"  Scoring Type: {scoring_type}")
    print(f"  End Date: {end_date}")
    print(f"  Game Cap: {game_cap if game_cap else 'None'}")

    # Get team games remaining
    print(f"\nFetching team schedules...")
    team_games_df = get_all_team_games_remaining(end_date, db_path)

    # Normalize schedule abbreviations to match boxscore abbreviations
    _SCHEDULE_TO_BOXSCORE = {
        'SA': 'SAS',
        'NO': 'NOP',
        'NY': 'NYK',
        'UTAH': 'UTA',
        'WSH': 'WAS',
    }
    team_games_df['team_abbreviation'] = team_games_df['team_abbreviation'].replace(_SCHEDULE_TO_BOXSCORE)
    print(f"  ✅ {len(team_games_df)} teams with schedule data")

    # Get player-team mapping
    print(f"\nFetching player rosters...")
    player_team_df = get_player_team_mapping(league, db_path)
    print(f"  ✅ {len(player_team_df)} players with team data")

    # Get injury data
    print(f"\nFetching injury data...")
    injury_df = get_injury_data(db_path)
    print(f"  ✅ {len(injury_df)} injured players")

    # Merge player-team with team games remaining
    result_df = player_team_df.merge(
        team_games_df,
        left_on='team_abbreviation',
        right_on='team_abbreviation',
        how='left'
    )

    # Rename games_remaining to team_games_remaining for clarity
    result_df = result_df.rename(columns={'games_remaining': 'team_games_remaining'})

    # Normalize player names for matching (strip diacritics: Jokić → Jokic)
    result_df['_merge_name'] = result_df['player_name'].apply(_normalize_name)
    injury_merge = injury_df[['player_name', 'injury_code', 'injury_status', 'games_missed']].copy()
    injury_merge['_merge_name'] = injury_merge['player_name'].apply(_normalize_name)
    injury_merge = injury_merge.drop(columns=['player_name'])

    # Merge with injury data (left join - not all players are injured)
    result_df = result_df.merge(
        injury_merge,
        on='_merge_name',
        how='left'
    )
    result_df = result_df.drop(columns=['_merge_name'])

    # Fill NaN injury values with 0 (healthy players)
    result_df['games_missed'] = result_df['games_missed'].fillna(0).astype(int)
    result_df['injury_status'] = result_df['injury_status'].fillna('Healthy')
    result_df['injury_code'] = result_df['injury_code'].fillna('')

    # Calculate base games available (before load management)
    result_df['games_available'] = (
        result_df['team_games_remaining'] - result_df['games_missed']
    ).clip(lower=0)  # Don't go negative

    # Fetch B2B data (always — useful for display and load-management rules)
    print(f"\nFetching back-to-back schedule data...")
    b2b_df = get_team_b2b_remaining(end_date, db_path)
    b2b_df['team_abbreviation'] = b2b_df['team_abbreviation'].replace(_SCHEDULE_TO_BOXSCORE)

    result_df = result_df.merge(
        b2b_df,
        on='team_abbreviation',
        how='left'
    )
    result_df['b2b_games_remaining'] = result_df['b2b_games_remaining'].fillna(0).astype(int)
    print(f"  ✅ B2B data fetched")

    # Apply per-player load management rules (B2B skips and rest %)
    if player_games_overrides:
        games_rules_normalized = {
            _normalize_name(k): v for k, v in player_games_overrides.items()
        }
        result_df['games_available'] = result_df.apply(
            _apply_games_rule, axis=1, games_rules=games_rules_normalized
        )
        result_df['games_available'] = result_df['games_available'].clip(lower=0)
        print(f"  Applied load management rules for {len(player_games_overrides)} player(s)")

    # Rename columns for clarity
    result_df = result_df.rename(columns={
        'games_missed': 'injury_games_missed'
    })

    # Select and order columns
    result_df = result_df[[
        'player_name',
        'team_abbreviation',
        'team_games_remaining',
        'b2b_games_remaining',
        'injury_games_missed',
        'games_available',
        'injury_status',
        'injury_code'
    ]]

    # Sort by games_available descending
    result_df = result_df.sort_values('games_available', ascending=False)

    print(f"\n✅ Calculated games available for {len(result_df)} players")
    print(f"\nSummary:")
    print(f"  Average games available: {result_df['games_available'].mean():.1f}")
    print(f"  Max games available: {result_df['games_available'].max()}")
    print(f"  Players with injuries: {(result_df['injury_games_missed'] > 0).sum()}")

    return result_df


def get_fantasy_relevant_players(
    games_df: pd.DataFrame,
    min_games_available: int = 40
) -> pd.DataFrame:
    """
    Filter to fantasy-relevant players based on games available.

    Pure function - no side effects.

    Args:
        games_df: DataFrame from calculate_player_games_available()
        min_games_available: Minimum games to be considered fantasy-relevant

    Returns:
        Filtered DataFrame with only fantasy-relevant players
    """
    return games_df[games_df['games_available'] >= min_games_available].copy()
