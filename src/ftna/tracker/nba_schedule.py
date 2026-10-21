"""
Fetch and store NBA team schedules in DuckDB.

This module provides functions to download NBA schedules from the NBA API
and store them in DuckDB for use in games-remaining calculations.
"""
import pandas as pd
import duckdb
from datetime import datetime
from zoneinfo import ZoneInfo
import time
import requests

_EASTERN = ZoneInfo('America/New_York')


def _espn_date_to_eastern(date_str: str) -> str:
    """Convert ESPN UTC timestamp to US Eastern date string (YYYY-MM-DD).

    ESPN returns dates like '2026-02-23T00:30:00Z' in UTC.
    A game at 7:30 PM ET on Feb 22 becomes Feb 23 in UTC — so we must
    convert to Eastern time before extracting the date.
    """
    if not date_str:
        return ''
    try:
        # Handle both 'Z' suffix and '+00:00' offset
        utc_dt = datetime.fromisoformat(date_str.replace('Z', '+00:00'))
        return utc_dt.astimezone(_EASTERN).strftime('%Y-%m-%d')
    except Exception:
        return date_str[:10]  # fallback: use raw prefix


def fetch_nba_schedule(
    season_year: int = 2026,
    db_path: str = "nba_boxscores.duckdb",
    show_progress: bool = True
) -> int:
    """
    Fetch full NBA schedule from ESPN API and store in DuckDB.

    Uses ESPN's schedule API which includes both past and future games.

    Side effects:
        - Makes HTTP requests to ESPN API
        - Writes to database

    Args:
        season_year: Season end year (e.g., 2026 for 2025-26 season)
        db_path: Path to DuckDB database
        show_progress: Show progress messages

    Returns:
        Number of team-game records stored

    Database Schema:
        nba_schedule table with columns:
            - team_abbreviation VARCHAR
            - game_date VARCHAR (YYYY-MM-DD)
            - game_id VARCHAR
            - opponent VARCHAR
            - is_home BOOLEAN
    """
    if show_progress:
        print(f"Fetching NBA schedule for {season_year-1}-{str(season_year)[-2:]} season...")

    try:
        # ESPN team abbreviations mapping
        espn_teams = [
            'ATL', 'BOS', 'BKN', 'CHA', 'CHI', 'CLE', 'DAL', 'DEN', 'DET', 'GSW',
            'HOU', 'IND', 'LAC', 'LAL', 'MEM', 'MIA', 'MIL', 'MIN', 'NO', 'NY',
            'OKC', 'ORL', 'PHI', 'PHX', 'POR', 'SAC', 'SA', 'TOR', 'UTAH', 'WSH'
        ]

        all_schedule_data = []

        if show_progress:
            print(f"  Fetching schedule for {len(espn_teams)} teams...")

        for team_abbr in espn_teams:
            try:
                # ESPN schedule endpoint
                url = f'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team_abbr}/schedule'
                params = {'season': season_year}

                response = requests.get(url, params=params, timeout=10)
                response.raise_for_status()

                data = response.json()

                # Parse events (games)
                events = data.get('events', [])

                for event in events:
                    # Get game date — convert UTC timestamp to US Eastern date
                    game_date = _espn_date_to_eastern(event.get('date', ''))

                    # Get opponent and home/away
                    competitions = event.get('competitions', [])
                    if not competitions:
                        continue

                    comp = competitions[0]
                    competitors = comp.get('competitors', [])

                    # Find our team and opponent
                    our_team = None
                    opponent = None
                    is_home = None

                    for competitor in competitors:
                        team_info = competitor.get('team', {})
                        abbr = team_info.get('abbreviation', '')

                        if abbr == team_abbr:
                            our_team = competitor
                            is_home = competitor.get('homeAway') == 'home'
                        else:
                            opponent = abbr

                    if opponent:
                        all_schedule_data.append({
                            'team_abbreviation': team_abbr,
                            'game_date': game_date,
                            'game_id': event.get('id', ''),
                            'opponent': opponent,
                            'is_home': is_home
                        })

                # Small delay to be nice to ESPN's API
                time.sleep(0.1)

            except Exception as e:
                if show_progress:
                    print(f"    Warning: Failed to fetch {team_abbr}: {e}")
                continue

        schedule_df = pd.DataFrame(all_schedule_data)

        if show_progress:
            print(f"  Found {len(schedule_df)} team-game records")

        # Store in DuckDB
        conn = duckdb.connect(db_path)

        try:
            # Drop existing table and create new one
            conn.execute("DROP TABLE IF EXISTS nba_schedule")
            conn.register("schedule_df_temp", schedule_df)
            conn.execute("""
                CREATE TABLE nba_schedule AS
                SELECT * FROM schedule_df_temp
                ORDER BY team_abbreviation, game_date
            """)
            conn.unregister("schedule_df_temp")

            if show_progress:
                print(f"✅ Stored {len(schedule_df)} team-game records in nba_schedule table")

        finally:
            conn.close()

        return len(schedule_df)

    except Exception as e:
        print(f"❌ Error fetching NBA schedule: {e}")
        raise


def get_team_games_until_date(
    team_abbreviation: str,
    end_date: str,
    db_path: str = "nba_boxscores.duckdb"
) -> int:
    """
    Get number of games remaining for a team until end_date.

    Counts games from today (or latest box score date) until the specified
    end date.

    Pure function - reads from database but no side effects.

    Args:
        team_abbreviation: NBA team abbreviation (e.g., "LAL", "BOS")
        end_date: End date in YYYY-MM-DD format
        db_path: Path to DuckDB database

    Returns:
        Number of games remaining for the team

    Raises:
        ValueError: If team not found or dates invalid
    """
    conn = duckdb.connect(db_path, read_only=True)

    try:
        # Get latest date in boxscores (current date)
        current_date_result = conn.execute(
            "SELECT MAX(game_date) FROM boxscores"
        ).fetchone()

        if current_date_result[0] is None:
            # No boxscores yet, use today's date
            current_date = datetime.now().strftime('%Y-%m-%d')
        else:
            current_date = current_date_result[0]

        # Count games between current_date and end_date
        result = conn.execute("""
            SELECT COUNT(*)
            FROM nba_schedule
            WHERE team_abbreviation = ?
              AND game_date > ?
              AND game_date <= ?
        """, [team_abbreviation, current_date, end_date]).fetchone()

        if result is None:
            return 0

        return result[0]

    finally:
        conn.close()


def get_team_b2b_remaining(
    end_date: str,
    db_path: str = "nba_boxscores.duckdb"
) -> pd.DataFrame:
    """
    Get the number of back-to-back second games remaining per team.

    A B2B second game is one where the team also played the previous calendar day.
    Only counts games strictly after the latest boxscore date up to end_date.

    Pure function - reads from database but no side effects.

    Args:
        end_date: End date in YYYY-MM-DD format
        db_path: Path to DuckDB database

    Returns:
        DataFrame with columns: team_abbreviation, b2b_games_remaining
    """
    conn = duckdb.connect(db_path, read_only=True)

    try:
        # Get latest date in boxscores (treat as "today")
        current_date_result = conn.execute(
            "SELECT MAX(game_date) FROM boxscores"
        ).fetchone()

        if current_date_result[0] is None:
            current_date = datetime.now().strftime('%Y-%m-%d')
        else:
            current_date = current_date_result[0]

        # Include current_date in the CTE window so we can detect B2Bs where
        # a team played on current_date and plays again the next day.
        df = conn.execute("""
            WITH ranked AS (
                SELECT team_abbreviation, game_date,
                       LAG(game_date) OVER (
                           PARTITION BY team_abbreviation
                           ORDER BY game_date
                       ) AS prev_date
                FROM nba_schedule
                WHERE game_date >= ?
                  AND game_date <= ?
            )
            SELECT team_abbreviation, COUNT(*) AS b2b_games_remaining
            FROM ranked
            WHERE game_date > ?
              AND prev_date IS NOT NULL
              AND DATEDIFF('day', prev_date::DATE, game_date::DATE) = 1
            GROUP BY team_abbreviation
        """, [current_date, end_date, current_date]).fetchdf()

        return df

    finally:
        conn.close()


def get_all_team_games_remaining(
    end_date: str,
    db_path: str = "nba_boxscores.duckdb"
) -> pd.DataFrame:
    """
    Get games remaining for all NBA teams until end_date.

    Useful for bulk calculations and analysis.

    Pure function - reads from database but no side effects.

    Args:
        end_date: End date in YYYY-MM-DD format
        db_path: Path to DuckDB database

    Returns:
        DataFrame with columns: team_abbreviation, games_remaining
    """
    conn = duckdb.connect(db_path, read_only=True)

    try:
        # Get latest date in boxscores (current date)
        current_date_result = conn.execute(
            "SELECT MAX(game_date) FROM boxscores"
        ).fetchone()

        if current_date_result[0] is None:
            current_date = datetime.now().strftime('%Y-%m-%d')
        else:
            current_date = current_date_result[0]

        # Get games remaining per team
        df = conn.execute("""
            SELECT
                team_abbreviation,
                COUNT(*) as games_remaining
            FROM nba_schedule
            WHERE game_date > ?
              AND game_date <= ?
            GROUP BY team_abbreviation
            ORDER BY team_abbreviation
        """, [current_date, end_date]).fetchdf()

        return df

    finally:
        conn.close()
