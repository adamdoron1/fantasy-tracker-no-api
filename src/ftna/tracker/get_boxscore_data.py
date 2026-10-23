from nba_api.stats.endpoints import BoxScoreTraditionalV3
import pandas as pd
import numpy as np
from nba_api.stats.endpoints import ScoreboardV2
from datetime import datetime, date, timedelta
from typing import Optional
import duckdb
from tqdm import tqdm
import requests
import time


def get_boxscore_v3(game_id: str, max_retries: int = 3, base_sleep: float = 5.0):
    """
    Returns players_df with the exact columns requested:

    team, oponent, home, player_id, name, minutes,
    REB, AST, STL, BLK, TO, PTS, 3PM, FGA, FGM, FTA, FTM
    """
    last_exception = None
    for attempt in range(1, max_retries + 1):
        try:
            box = BoxScoreTraditionalV3(game_id=game_id, timeout=60)
            break
        except requests.exceptions.ReadTimeout as e:
            last_exception = e
            sleep_for = base_sleep * attempt
            print(f"[WARN] Timeout fetching box score for game {game_id} "
                  f"(attempt {attempt}/{max_retries}), sleeping {sleep_for:.1f}s and retrying...")
            time.sleep(sleep_for)
    else:
        raise last_exception
    data = box.get_dict()["boxScoreTraditional"]

    home_team = data["homeTeam"]
    away_team = data["awayTeam"]

    home_tricode = home_team.get("teamTricode")
    away_tricode = away_team.get("teamTricode")

    def extract_players(team_dict, side: str):
        base_team = {
            "GAME_ID": data.get("gameId"),
            "TEAM_ID": team_dict.get("teamId"),
            "TEAM_TRICODE": team_dict.get("teamTricode"),
            "HOME_AWAY": side,
        }

        players = []
        for p in team_dict.get("players", []):
            base_player = {
                **base_team,
                "PLAYER_ID": p.get("personId"),
                "PLAYER_FIRST_NAME": p.get("firstName") or "",
                "PLAYER_LAST_NAME": p.get("familyName") or "",
                "PLAYER_SLUG": p.get("playerSlug"),
                "PLAYER_POSITION": p.get("position"),
                "PLAYER_JERSEY": p.get("jerseyNum"),
                "PLAYER_COMMENT": p.get("comment"),
            }
            stats = p.get("statistics", {}) or {}
            if stats['minutes'] == '':
                continue
            players.append({**base_player, **stats})

        return players

    # home/away players
    all_players = extract_players(home_team, "HOME") + extract_players(away_team, "AWAY")
    df = pd.DataFrame(all_players)

    # --- Derived fields ---
    df["team"] = df["TEAM_TRICODE"]
    df["home"] = df["HOME_AWAY"].eq("HOME")

    df["oponent"] = np.where(df["home"], away_tricode, home_tricode)

    df["player_id"] = df["PLAYER_ID"]
    df["name"] = (df["PLAYER_FIRST_NAME"].fillna("") + " " +
                  df["PLAYER_LAST_NAME"].fillna("")).str.strip()

    # --- Stat mappings ---
    df["minutes"] = df.get("minutes")
    df["REB"] = df.get("reboundsTotal")
    df["AST"] = df.get("assists")
    df["STL"] = df.get("steals")
    df["BLK"] = df.get("blocks")
    df["TO"]  = df.get("turnovers")
    df["PTS"] = df.get("points")
    df["3PM"] = df.get("threePointersMade")
    df["FGA"] = df.get("fieldGoalsAttempted")
    df["FGM"] = df.get("fieldGoalsMade")          # NEW
    df["FTA"] = df.get("freeThrowsAttempted")
    df["FTM"] = df.get("freeThrowsMade")          # NEW

    # final column order
    cols = [
        "team",
        "oponent",
        "home",
        "player_id",
        "name",
        "minutes",
        "REB",
        "AST",
        "STL",
        "BLK",
        "TO",
        "PTS",
        "3PM",
        "FGA",
        "FGM",
        "FTA",
        "FTM",
    ]

    return df[cols]

def get_game_ids_for_date(game_date: str, max_retries: int = 3, base_sleep: float = 5.0):
    """
    Fetch game IDs for a given date (YYYY-MM-DD) with simple retry logic to handle
    intermittent timeouts / network issues.
    """
    dt = datetime.strptime(game_date, "%Y-%m-%d")
    nba_date = dt.strftime("%m/%d/%Y")

    last_exception = None
    for attempt in range(1, max_retries + 1):
        try:
            # nba_api endpoints support a `timeout` kwarg which is passed to requests
            sb = ScoreboardV2(game_date=nba_date, timeout=60)
            games_df = sb.game_header.get_data_frame()
            return games_df["GAME_ID"].tolist()
        except requests.exceptions.ReadTimeout as e:
            last_exception = e
            sleep_for = base_sleep * attempt
            print(f"[WARN] Timeout fetching scoreboard for {game_date} (attempt {attempt}/{max_retries}), "
                  f"sleeping {sleep_for:.1f}s and retrying...")
            time.sleep(sleep_for)
        except Exception as e:
            # Any other exception: log and break
            print(f"[ERROR] Failed to fetch scoreboard for {game_date}: {e}")
            last_exception = e
            break

    print(f"[ERROR] Giving up on {game_date} after {max_retries} attempts due to: {last_exception}")
    return []


# --- New code for duckdb loading ---
def daterange(start: date, end: date):
    """
    Generator yielding all dates from start to end inclusive.
    """
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def get_last_loaded_date(db_path: str, table_name: str = "boxscores") -> Optional[str]:
    """
    Get the most recent game_date in the boxscores table.

    Returns:
        Date string in 'YYYY-MM-DD' format, or None if table doesn't exist/is empty
    """
    import os

    # Check if database file exists
    if not os.path.exists(db_path):
        return None

    con = duckdb.connect(db_path, read_only=True)
    try:
        # Check if table exists
        table_exists = con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = ?",
            [table_name],
        ).fetchone() is not None

        if not table_exists:
            return None

        # Get max date
        result = con.execute(
            f"SELECT MAX(game_date) as max_date FROM {table_name}"
        ).fetchone()

        if result and result[0]:
            return result[0]  # DuckDB returns date as string in YYYY-MM-DD format
        return None
    finally:
        con.close()


def clear_date_from_table(db_path: str, date_str: str, table_name: str = "boxscores"):
    """
    Delete all records for a specific date (to handle partial loads).

    Args:
        db_path: Path to DuckDB database
        date_str: Date in 'YYYY-MM-DD' format
        table_name: Name of table to clear from
    """
    con = duckdb.connect(db_path)
    try:
        con.execute(
            f"DELETE FROM {table_name} WHERE game_date = ?",
            [date_str]
        )
    finally:
        con.close()


def load_boxscores_to_duckdb(
    start_date: str = None,
    end_date: str = None,
    db_path: str = "nba_boxscores.duckdb",
    table_name: str = "boxscores",
    season_start: str = "2025-10-22",
):
    """
    Incrementally load boxscore data from NBA API into DuckDB.

    If start_date is None, automatically determines where to resume based on
    existing data in the database.

    Args:
        start_date: Optional start date in 'YYYY-MM-DD' format. If None, auto-determined.
        end_date: Optional end date in 'YYYY-MM-DD' format. If None, uses yesterday.
        db_path: Path to the DuckDB database file.
        table_name: Name of the table to create/append to.
        season_start: Fallback start date for brand new database.
    """
    # Determine end date
    if end_date is None:
        yesterday = (datetime.now().date() - timedelta(days=1))
        end_date = yesterday.strftime("%Y-%m-%d")

    # Determine start date
    if start_date is None:
        last_date = get_last_loaded_date(db_path, table_name)
        if last_date:
            # Start from the day after the last loaded date
            last_dt = datetime.strptime(last_date, "%Y-%m-%d").date()
            start_date = (last_dt + timedelta(days=1)).strftime("%Y-%m-%d")
            print(f"📅 Last loaded date: {last_date}, resuming from {start_date}")
        else:
            # No existing data, start from season beginning
            start_date = season_start
            print(f"📅 No existing data, starting from season start: {start_date}")
    else:
        print(f"📅 Using manual start date: {start_date}")

    print(f"📅 Loading boxscores from {start_date} to {end_date}")

    # Parse date strings into date objects
    start = datetime.strptime(start_date, "%Y-%m-%d").date()
    end = datetime.strptime(end_date, "%Y-%m-%d").date()

    # Connect to DuckDB
    con = duckdb.connect(db_path)

    # Determine if the table already exists so we don't try to CREATE it again.
    # Read the result to the end: DuckDB 2 refuses register() below while a
    # query result on this connection is only partly read.
    table_exists = bool(con.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = ?",
        [table_name],
    ).fetchall())

    table_created = table_exists

    try:
        for d in tqdm(daterange(start, end)):
            time.sleep(2)
            date_str = d.strftime("%Y-%m-%d")
            print(f"Processing date {date_str}...")

            try:
                game_ids = get_game_ids_for_date(date_str)
            except Exception as e:
                print(f"[ERROR] Unexpected error getting game IDs for {date_str}: {e}")
                continue

            if not game_ids:
                print(f"No games found or failed to fetch games for {date_str}")
                continue

            for game_id in game_ids:
                print(f"  Fetching box score for game {game_id}")
                try:
                    players_df = get_boxscore_v3(game_id)
                except requests.exceptions.ReadTimeout as e:
                    print(f"[WARN] Timeout fetching box score for game {game_id}: {e}, skipping this game.")
                    continue
                except Exception as e:
                    print(f"[ERROR] Failed to fetch box score for game {game_id}: {e}, skipping this game.")
                    continue

                if players_df is None or players_df.empty:
                    print(f"    No player data for game {game_id}, skipping.")
                    continue

                # Add game date column so we can query by date later
                players_df["game_date"] = date_str

                # Register the dataframe as a temporary view in DuckDB
                con.register("players_df", players_df)

                if not table_created:
                    # Create the table on first insert with the schema inferred from the dataframe
                    con.execute(f"CREATE TABLE {table_name} AS SELECT * FROM players_df")
                    table_created = True
                else:
                    # Use INSERT OR IGNORE to skip duplicates based on (game_date, player_id)
                    # First, delete any existing records for this game_date + player_id combination
                    # to ensure we always have the latest data
                    con.execute(f"""
                        DELETE FROM {table_name}
                        WHERE (game_date, player_id) IN (
                            SELECT game_date, player_id FROM players_df
                        )
                    """)
                    # Now insert the new data
                    con.execute(f"INSERT INTO {table_name} SELECT * FROM players_df")

                con.unregister("players_df")

                time.sleep(1.0)

    finally:
        con.close()

if __name__ == "__main__":
    # Incremental update - automatically resumes from last loaded date
    load_boxscores_to_duckdb(
        # start_date and end_date will be auto-determined
        db_path="nba_boxscores.duckdb",
        table_name="boxscores",
        season_start="2025-10-22",  # Only used for brand new database
    )

    print("\n✅ Boxscore data updated successfully!")