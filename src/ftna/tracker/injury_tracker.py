"""
Pure functions for tracking player injury status.

This module provides data structures and pure functions for managing player
injury information fetched from Basketball Monster and Yahoo Fantasy API.
"""
from typing import Optional, Any
from datetime import datetime
import requests
import duckdb
import pandas as pd
from bs4 import BeautifulSoup
import re
import unicodedata


# ==============================================================================
# Pure Functions - No Side Effects
# ==============================================================================

def parse_bbm_injury_code(injury_code: str) -> tuple[Optional[str], Optional[int]]:
    """Parse Basketball Monster injury code into status and games missed.

    Pure function - no side effects.

    Args:
        injury_code: Code like "INJ 5g", "Q", "D", "P", "X", etc.

    Returns:
        Tuple of (status, games_to_miss) where:
            status: Descriptive status (e.g., "Injured", "Questionable")
            games_to_miss: Number of games expected to miss (None if not specified)

    Examples:
        "INJ 5g" -> ("Injured", 5)
        "Q" -> ("Questionable", None)
        "D" -> ("Day-To-Day", None)
        "P" -> ("Probable", None)
        "X" -> ("Out", None)
        "OUT" -> ("Out", None)
    """
    if not injury_code or injury_code.strip() == '':
        return None, None

    code = injury_code.strip()

    # Extract games from "INJ Xg" format
    if 'INJ' in code.upper():
        match = re.search(r'(\d+)g', code, re.IGNORECASE)
        games = int(match.group(1)) if match else None
        return "Injured", games

    # "SUSP Ng" format - extract suspension games
    if code.upper().startswith('SUSP'):
        match = re.search(r'(\d+)', code)
        games = int(match.group(1)) if match else None
        return "Suspended", games

    # Map single-letter codes
    status_map = {
        'Q': "Questionable",
        'D': "Doubtful",
        'P': "Probable",
        'X': "Out for Season",
        'GTD': "Game-Time Decision",
        'OUT': 'Out'
    }

    return status_map.get(code.upper()), None


def calculate_games_missed_from_code(injury_code: str) -> Optional[int]:
    """
    Calculate projected games to miss from BasketballMonster injury code.

    For "X" status (out for season), returns None - caller must calculate
    team games remaining.

    Pure function - no side effects.

    Args:
        injury_code: BBM injury code (e.g., "INJ 5g", "Q", "D", "X", "O")

    Returns:
        Number of games to miss, or None for season-ending injuries

    Examples:
        "P" -> 0
        "Q" -> 1
        "GTD" -> 0
        "D" -> 1
        "INJ 5g" -> 5
        "X" -> None (out for season)
        "OUT" -> 1
    """
    if not injury_code or injury_code.strip() == '':
        return 0

    code_upper = injury_code.strip().upper()

    # "INJ Ng" format - extract number (most common)
    if "INJ" in code_upper and "G" in code_upper:
        match = re.search(r'(\d+)', code_upper)
        if match:
            return int(match.group(1))
        return 0

    # "SUSP Ng" format - extract suspension game count
    if code_upper.startswith("SUSP"):
        match = re.search(r'(\d+)', code_upper)
        if match:
            return int(match.group(1))
        return 0

    # Map status codes to games missed
    # "X" = out for season: use 200 as sentinel (larger than any team's
    # remaining games, so games_available will be clipped to 0)
    status_mapping = {
        "P": 0,       # Probable
        "Q": 1,       # Questionable
        "GTD": 0,     # Game-Time Decision
        "D": 1,       # Doubtful
        "OUT": 1,       # Out - assume 1 game
        "X": 200,     # Out for season - miss all remaining games
    }

    return status_mapping.get(code_upper, 0)


# ==============================================================================
# I/O Functions - Side Effects Isolated Here
# ==============================================================================

def fetch_bbm_injury_data(timeout: int = 10) -> pd.DataFrame:
    """Fetch injury projections for all players (not just the top ones) from Basketball Monster.

    Side effect: Makes HTTP request and scrapes website.

    Args:
        timeout: Request timeout in seconds

    Returns:
        DataFrame with columns: player_name, team_abbrev, injury_code,
                                games_to_miss, injury_status

    Raises:
        requests.RequestException: If request fails
    """
    url = 'https://basketballmonster.com/playerrankings.aspx'
    session = requests.Session()
    session.headers['User-Agent'] = 'Mozilla/5.0'

    # The page lists only top players by default. Switching its "Only Top Players" select to
    # "All Players" is an ASP.NET postback: resend the page's form with that one value changed.
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    form = BeautifulSoup(response.text, 'html.parser').find('form', id='form1')
    if not form:
        raise ValueError("Could not find the player rankings form on Basketball Monster")
    fields = {}
    for inp in form.find_all('input'):
        name = inp.get('name')
        if not name or inp.get('type') in ('submit', 'button', 'image'):
            continue
        if inp.get('type') in ('checkbox', 'radio') and not inp.has_attr('checked'):
            continue
        fields[name] = inp.get('value', '')
    for select in form.find_all('select'):
        option = select.find('option', selected=True) or select.find('option')
        if select.get('name') and option:
            fields[select['name']] = option.get('value', '')
    fields.update({'PlayerFilterControl': 'AllPlayers', '__EVENTTARGET': 'PlayerFilterControl', '__EVENTARGUMENT': ''})

    response = session.post(url, data=fields, timeout=timeout)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, 'html.parser')
    table = soup.find('table', class_='modern-stats-table')

    if not table:
        raise ValueError("Could not find player rankings table on Basketball Monster")

    rows = table.find_all('tr')

    # Parse table
    headers = [th.get_text(strip=True) for th in rows[0].find_all(['th', 'td'])]
    if 'Inj' not in headers or 'Name' not in headers:
        raise ValueError(f"Basketball Monster rankings table has no Inj/Name column: {headers}")

    data = []
    for row in rows[1:]:  # Skip header
        row_data = [col.get_text(strip=True) for col in row.find_all('td')]
        if len(row_data) == len(headers):  # skips repeated header and spacer rows
            data.append(row_data)

    # Create DataFrame
    df = pd.DataFrame(data, columns=headers)

    # Filter to only players with injury projection
    injured = df[df['Inj'].notna() & (df['Inj'] != '') & (df['Inj'] != '0')].copy()

    # Parse injury codes
    injury_parsed = injured['Inj'].apply(parse_bbm_injury_code)
    injured['injury_status'] = injury_parsed.apply(lambda x: x[0])
    injured['games_to_miss'] = injury_parsed.apply(lambda x: x[1])

    # Select and rename columns
    result = injured[['Name', 'Team', 'Inj', 'games_to_miss', 'injury_status']].copy()
    result.columns = ['player_name', 'team_abbrev', 'injury_code', 'games_to_miss', 'injury_status']

    return result


_NAME_SUFFIXES = {'jr', 'sr', 'ii', 'iii', 'iv', 'v'}


def _normalize_name(name: str) -> str:
    """Strip diacritics, periods, suffixes (Jr/III/etc), and normalize whitespace."""
    nfkd = unicodedata.normalize('NFD', name)
    stripped = ''.join(c for c in nfkd if unicodedata.category(c) != 'Mn')
    stripped = stripped.replace('.', '')
    parts = stripped.lower().split()
    # Remove trailing name suffixes like Jr, III, etc.
    while parts and parts[-1] in _NAME_SUFFIXES:
        parts.pop()
    return ' '.join(parts)


# Yahoo status code → (injury_code, injury_status)
_YAHOO_STATUS_MAP = {
    'O':   ('OUT', 'Out'),
    'IR':  ('INJ', 'Injured'),
    'IR+': ('INJ', 'Injured'),
    'Q':   ('Q', 'Questionable'),
    'D':   ('D', 'Doubtful'),
    'DTD': ('GTD', 'Game-Time Decision'),
    'S':   ('SUSP', 'Suspended'),
    'P':   ('P', 'Probable'),
    'INJ': ('INJ', 'Injured'),
}


def fetch_yahoo_injury_data(league_instance: Any) -> pd.DataFrame:
    """Fetch injury statuses from Yahoo Fantasy API for all rostered and free agent players.

    Args:
        league_instance: yahoo_fantasy_api League object

    Returns:
        DataFrame with columns: player_name, team_abbrev, injury_code,
                                games_to_miss, injury_status
    """
    players = league_instance.taken_players()

    # Also include all available players (free agents + waivers).
    # free_agents() requires a position arg; _fetch_players('A') gets all
    # available without filtering by position.
    try:
        available = league_instance._fetch_players('A')
        players.extend(available)
    except Exception:
        pass  # If available players call fails, continue with just taken players

    rows = []
    seen_names = set()
    for player in players:
        status = player.get('status', '')
        if not status or status.strip() == '':
            continue

        name = player.get('name', '')
        if not name:
            continue

        # Deduplicate (player may appear in both taken and available)
        norm = _normalize_name(name)
        if norm in seen_names:
            continue
        seen_names.add(norm)

        status_code = status.strip()

        if status_code in _YAHOO_STATUS_MAP:
            injury_code, injury_status = _YAHOO_STATUS_MAP[status_code]
        else:
            injury_code = status_code
            injury_status = status_code

        games_to_miss = calculate_games_missed_from_code(injury_code)

        rows.append({
            'player_name': name,
            'team_abbrev': player.get('editorial_team_abbr', ''),
            'injury_code': injury_code,
            'games_to_miss': games_to_miss,
            'injury_status': injury_status,
        })

    return pd.DataFrame(rows, columns=['player_name', 'team_abbrev', 'injury_code', 'games_to_miss', 'injury_status'])


def load_injuries_from_db(db_path: str) -> pd.DataFrame:
    """Load injury data from DuckDB.

    Side effect: Reads from database.

    Args:
        db_path: Path to DuckDB database file

    Returns:
        DataFrame with injury data, or empty DataFrame if table doesn't exist
    """
    conn = duckdb.connect(db_path, read_only=True)

    try:
        tables = conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_name = 'player_injuries'"
        ).fetchall()

        if not tables:
            return pd.DataFrame(columns=[
                'player_name', 'team_abbrev', 'injury_code',
                'injury_status', 'games_missed', 'fetched_at'
            ])

        df = conn.execute("""
            SELECT
                player_name,
                team_abbrev,
                injury_code,
                injury_status,
                games_missed,
                fetched_at
            FROM player_injuries
            ORDER BY team_abbrev, player_name
        """).fetchdf()
        return df

    finally:
        conn.close()


def refresh_injury_data_from_bbm(
    db_path: str = "nba_boxscores.duckdb",
    timeout: int = 10,
    league_instance: Any = None,
) -> tuple[int, int]:
    """
    Fetch fresh injury data from Basketball Monster and optionally supplement
    with Yahoo Fantasy API data for players not covered by BBM.

    Side effects:
        - Makes HTTP request to Basketball Monster
        - Optionally calls Yahoo Fantasy API
        - Updates database

    Args:
        db_path: Path to DuckDB database file
        timeout: HTTP request timeout in seconds
        league_instance: Optional yahoo_fantasy_api League object for Yahoo supplement

    Returns:
        Tuple of (bbm_count, yahoo_count) — number of players from each source
    """
    print("Fetching injury data from Basketball Monster...")

    # Fetch BBM injury data. A failure fails the refresh and keeps the previous table: BBM's
    # games-to-miss estimates are what the projections need, and Yahoo alone has none.
    bbm_df = fetch_bbm_injury_data(timeout=timeout)

    bbm_count = len(bbm_df)
    if bbm_count > 0:
        print(f"Found {bbm_count} players with injury status from BBM")
    else:
        print("No injury data found on Basketball Monster")

    # Fetch Yahoo supplement if league provided
    yahoo_count = 0
    yahoo_df = pd.DataFrame(columns=['player_name', 'team_abbrev', 'injury_code', 'games_to_miss', 'injury_status'])

    if league_instance is not None:
        try:
            print("Fetching injury data from Yahoo Fantasy API...")
            yahoo_df = fetch_yahoo_injury_data(league_instance)

            if not yahoo_df.empty and not bbm_df.empty:
                # Only keep Yahoo players NOT already in BBM (match by normalized name)
                bbm_names = set(bbm_df['player_name'].apply(_normalize_name))
                mask = ~yahoo_df['player_name'].apply(_normalize_name).isin(bbm_names)
                yahoo_df = yahoo_df[mask].copy()

            yahoo_count = len(yahoo_df)
            if yahoo_count > 0:
                print(f"Found {yahoo_count} additional injured players from Yahoo")
        except Exception as e:
            print(f"Yahoo injury fetch failed: {e}")

    # Combine BBM + Yahoo
    combined = pd.concat([bbm_df, yahoo_df], ignore_index=True) if not yahoo_df.empty else bbm_df

    if combined.empty:
        print("No injury data from any source")
        return 0, 0

    # Save to database
    conn = duckdb.connect(db_path)

    try:
        # Drop and recreate to ensure clean schema
        conn.execute("DROP TABLE IF EXISTS player_injuries")
        conn.execute("""
            CREATE TABLE player_injuries (
                player_name VARCHAR,
                team_abbrev VARCHAR,
                injury_code VARCHAR,
                injury_status VARCHAR,
                games_missed INTEGER,
                fetched_at VARCHAR
            )
        """)

        # Prepare dataframe for insertion
        df = combined[['player_name', 'team_abbrev', 'injury_code', 'injury_status', 'games_to_miss']].copy()
        df.columns = ['player_name', 'team_abbrev', 'injury_code', 'injury_status', 'games_missed']

        # Fill in missing games_missed using injury code mapping
        df['games_missed'] = df.apply(
            lambda row: row['games_missed'] if pd.notna(row['games_missed'])
                       else calculate_games_missed_from_code(row['injury_code']),
            axis=1
        )

        df['fetched_at'] = datetime.now().isoformat()

        # Insert
        conn.register('injuries_df', df)
        conn.execute("""
            INSERT INTO player_injuries
            SELECT * FROM injuries_df
        """)
        conn.unregister('injuries_df')

        print(f"Saved {len(df)} injury records to database: {db_path}")

    finally:
        conn.close()

    return bbm_count, yahoo_count


# Keep as alias for backwards compatibility
def refresh_injury_data(db_path: str = "nba_boxscores.duckdb", timeout: int = 10, league_instance: Any = None) -> tuple[int, int]:
    """Alias for refresh_injury_data_from_bbm."""
    return refresh_injury_data_from_bbm(db_path, timeout, league_instance=league_instance)
