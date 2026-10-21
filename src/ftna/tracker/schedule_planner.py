"""
Schedule Planner - pure data logic for day-by-day fantasy schedule planning.

For each day from today to end of season, computes which players to start
in which position slots given per-position game caps.

All functions are pure (read-only I/O) except where noted.
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
import json
import unicodedata
import duckdb
import pandas as pd

# Use US Eastern time for all "today" computations — matches the date
# convention used by the nba_schedule DB and Yahoo Fantasy.
_SCHEDULE_TZ = ZoneInfo('America/New_York')


# ESPN → standard NBA abbreviation mapping (matches games_remaining.py)
_ESPN_TO_STANDARD: Dict[str, str] = {
    'SA': 'SAS',
    'NO': 'NOP',
    'NY': 'NYK',
    'UTAH': 'UTA',
    'WSH': 'WAS',
}

# Position specificity order for slot assignment (most specific first, flex last)
SLOT_ORDER = ['PG', 'SG', 'SF', 'PF', 'C', 'G', 'F', 'Util']

# Injury statuses that mean "definitely don't play today"
# Includes both DuckDB injury-tracker values and Yahoo roster status codes
SERIOUS_INJURY_STATUSES = {'Injured', 'Suspended', 'Out for Season', 'Out', 'O', 'IR', 'S'}

_IL_POSITIONS = {'BN', 'IL', 'IL+', 'INF', 'IR', 'IR+'}


def _normalize_name(name: str) -> str:
    """Strip diacritics, periods, and normalize whitespace for name matching."""
    nfkd = unicodedata.normalize('NFD', name)
    stripped = ''.join(c for c in nfkd if unicodedata.category(c) != 'Mn')
    stripped = stripped.replace('.', '')   # P.J. → PJ, Jr. → Jr
    return ' '.join(stripped.lower().split())  # collapse whitespace


@dataclass
class PlayerDayStatus:
    """Status of a player for a single day."""
    name: str
    has_game: bool
    opponent: Optional[str]        # e.g. "@LAL" or "vs LAL"
    injury_status: Optional[str]   # None = healthy
    eligible_positions: List[str]
    assigned_slot: Optional[str]   # 'PG', 'SG', ..., None
    slot_reason: str               # 'active' | 'cap_full' | 'injured' | 'no_game'


@dataclass
class DayPlan:
    """Complete schedule plan for a single day."""
    date: str                               # YYYY-MM-DD
    players: List[PlayerDayStatus]
    cumulative_slot_usage: Dict[str, int]   # slot -> total games used from season start through this day
    slot_cap: int                           # max_games_per_slot (per physical slot occurrence)
    slot_counts: Dict[str, int]            # number of physical slots per slot type (e.g. Util: 3)


@dataclass
class ScheduleOverrideConfig:
    """Manual overrides for the schedule planner.

    streaming_positions: {date: [slot_or_empty, slot_or_empty]} — legacy field,
        kept for backward compat but no longer read by the algorithm.
    day_overrides: {date: {normalized_player_name: slot_type_or_"BENCH"}}
        Absent player = auto-assign.
    streamer_players: {normalized_player_name: start_date} — players whose roster
        spot is used for streaming from start_date onward. They are excluded from
        the roster and replaced by auto-assigned streaming slots.
    streamer_day_positions: {date: {normalized_streamer_name: slot}} — per-day
        position override for each streamer. Empty string = auto-assign (greedy).
    """
    streaming_positions: Dict[str, List[str]] = field(default_factory=dict)
    day_overrides: Dict[str, Dict[str, str]] = field(default_factory=dict)
    streamer_players: Dict[str, str] = field(default_factory=dict)
    streamer_day_positions: Dict[str, Dict[str, str]] = field(default_factory=dict)
    dropped_players: Dict[str, str] = field(default_factory=dict)  # norm_name → start_date


def schedule_config_to_dict(config: ScheduleOverrideConfig) -> dict:
    """Serialize ScheduleOverrideConfig to a JSON-safe dict."""
    return {
        'streaming_positions': config.streaming_positions,
        'day_overrides': config.day_overrides,
        'streamer_players': config.streamer_players,
        'streamer_day_positions': config.streamer_day_positions,
        'dropped_players': config.dropped_players,
    }


def dict_to_schedule_config(data: dict) -> ScheduleOverrideConfig:
    """Deserialize a dict into ScheduleOverrideConfig."""
    streaming = data.get('streaming_positions', {})
    overrides = data.get('day_overrides', {})
    streamers = data.get('streamer_players', {})
    streamer_day_pos = data.get('streamer_day_positions', {})
    dropped = data.get('dropped_players', {})
    # Ensure streaming values are lists of exactly 2 strings (legacy compat)
    for date_key, slots in list(streaming.items()):
        if not isinstance(slots, list):
            streaming[date_key] = ['', '']
        elif len(slots) < 2:
            streaming[date_key] = (slots + ['', ''])[:2]
        elif len(slots) > 2:
            streaming[date_key] = slots[:2]
    return ScheduleOverrideConfig(
        streaming_positions=streaming,
        day_overrides=overrides,
        streamer_players=streamers,
        streamer_day_positions=streamer_day_pos,
        dropped_players=dropped,
    )


def save_schedule_overrides(config: ScheduleOverrideConfig, file_path: str) -> None:
    """Save schedule overrides to a JSON file."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(schedule_config_to_dict(config), indent=2))


def load_schedule_overrides_or_default(file_path: str) -> ScheduleOverrideConfig:
    """Load schedule overrides from JSON, or return a default empty config."""
    path = Path(file_path)
    if path.exists():
        try:
            data = json.loads(path.read_text())
            return dict_to_schedule_config(data)
        except Exception:
            pass
    return ScheduleOverrideConfig()


# ==============================================================================
# Slot usage snapshot — persist season-to-date slot counts to avoid
# re-querying Yahoo for every historical game date on each compute.
# ==============================================================================

def save_slot_usage_snapshot(
    file_path: str,
    slot_usage: Dict[str, int],
    snapshot_date: str,
    league_key: str,
) -> None:
    """Save a slot usage snapshot to JSON."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        'slot_usage': slot_usage,
        'snapshot_date': snapshot_date,
        'league_key': league_key,
    }, indent=2))


def load_slot_usage_snapshot(
    file_path: str,
    league_key: str,
) -> Optional[Tuple[Dict[str, int], str]]:
    """Load a slot usage snapshot if it exists and matches the league.

    Returns:
        (slot_usage, snapshot_date) or None if no valid snapshot found.
    """
    path = Path(file_path)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        if data.get('league_key') != league_key:
            return None
        usage = {str(k): int(v) for k, v in data['slot_usage'].items()}
        return usage, str(data['snapshot_date'])
    except Exception:
        return None


def filter_stale_players(
    config: ScheduleOverrideConfig,
    current_roster_names: Set[str],
) -> ScheduleOverrideConfig:
    """Remove override entries for players not in the current roster.

    Args:
        config: Current override config
        current_roster_names: Set of normalized player names on roster

    Returns:
        New config with stale entries removed.
    """
    new_overrides: Dict[str, Dict[str, str]] = {}
    for date_key, player_map in config.day_overrides.items():
        filtered = {
            name: slot for name, slot in player_map.items()
            if name in current_roster_names
        }
        if filtered:
            new_overrides[date_key] = filtered
    new_streamers = {
        name: start for name, start in config.streamer_players.items()
        if name in current_roster_names
    }
    new_streamer_day_pos: Dict[str, Dict[str, str]] = {}
    for date_key, player_map in config.streamer_day_positions.items():
        filtered = {
            name: slot for name, slot in player_map.items()
            if name in current_roster_names
        }
        if filtered:
            new_streamer_day_pos[date_key] = filtered
    new_dropped = {
        name: start for name, start in config.dropped_players.items()
        if name in current_roster_names
    }
    return ScheduleOverrideConfig(
        streaming_positions=config.streaming_positions,
        day_overrides=new_overrides,
        streamer_players=new_streamers,
        streamer_day_positions=new_streamer_day_pos,
        dropped_players=new_dropped,
    )


def get_user_roster_with_positions(league_instance) -> List[dict]:
    """Get current user's own roster with eligible positions.

    Calls Yahoo Fantasy API to get today's roster for my team.

    Args:
        league_instance: yahoo_fantasy_api League object

    Returns:
        List of dicts: {name, player_id, eligible_positions: List[str], selected_position}
    """
    team_key = league_instance.team_key()
    today_date = datetime.now(_SCHEDULE_TZ).date()

    # Try with day parameter first, fall back to no-arg version
    try:
        roster = league_instance.to_team(team_key).roster(day=today_date)
    except Exception:
        try:
            roster = league_instance.to_team(team_key).roster()
        except Exception:
            return []

    result = []
    for player in roster:
        if isinstance(player, dict):
            name = player.get('name', '')
            if not name:
                continue
            player_id = player.get('player_id', '')
            eligible = player.get('eligible_positions', [])
            selected = player.get('selected_position', '')
            if isinstance(eligible, str):
                eligible = [eligible]
            result.append({
                'name': name,
                'player_id': player_id,
                'eligible_positions': list(eligible),
                'selected_position': selected,
                'status': player.get('status', ''),
            })
        elif isinstance(player, str):
            # Fallback: just the name, assume Util eligible
            result.append({
                'name': player,
                'player_id': '',
                'eligible_positions': ['Util'],
                'selected_position': '',
            })

    return result


def get_league_position_slots(league_instance) -> Tuple[Dict[str, int], int]:
    """Return per-slot-type counts and per-slot game cap.

    Parses Yahoo league settings to find the number of physical slots per
    position type and the max_games_played cap per physical slot.

    Returns:
        (slot_counts, max_games_per_slot) where:
            slot_counts: {slot_type: count} e.g. {'PG': 1, ..., 'C': 2, 'Util': 3}
            max_games_per_slot: season cap per physical slot (e.g. 82)
        Total season capacity for slot X = slot_counts[X] * max_games_per_slot.
        On any given day, up to slot_counts[X] players can be assigned to slot X.
    """
    settings = league_instance.settings()
    max_games_per_slot = int(settings.get('max_games_played', 82))

    slot_counts: Dict[str, int] = {}

    # --- Method 1: league.positions() (yahoo_fantasy_api native method) ---
    # Returns {'C': {'position_type': 'P', 'count': 2}, 'BN': {'count': 3}, ...}
    # This is the most reliable source — the library parses raw JSON correctly.
    try:
        positions = league_instance.positions()
        if isinstance(positions, dict) and positions:
            for pos_type, pos_info in positions.items():
                if pos_type in _IL_POSITIONS:
                    continue
                count = int(pos_info.get('count', 1))
                if count > 0:
                    slot_counts[pos_type] = count
    except Exception:
        pass

    # --- Method 2: settings() roster_positions list (yfpy-style) ---
    if not slot_counts:
        roster_positions = settings.get('roster_positions', [])
        if isinstance(roster_positions, list) and roster_positions:
            for pos_info in roster_positions:
                if isinstance(pos_info, dict):
                    pos_type = pos_info.get('position', '')
                    count = int(pos_info.get('count', 1))
                    if pos_type and pos_type not in _IL_POSITIONS:
                        slot_counts[pos_type] = slot_counts.get(pos_type, 0) + count

    # --- Fallback: standard Yahoo NBA lineup ---
    if not slot_counts:
        slot_counts = {'PG': 1, 'SG': 1, 'SF': 1, 'PF': 1, 'C': 1, 'G': 1, 'F': 1, 'Util': 1}

    # Sort by SLOT_ORDER (known positions first, custom ones at end)
    def _slot_key(s: str) -> int:
        try:
            return SLOT_ORDER.index(s)
        except ValueError:
            return len(SLOT_ORDER)

    slot_counts = dict(sorted(slot_counts.items(), key=lambda x: _slot_key(x[0])))
    return slot_counts, max_games_per_slot


def infer_slot_counts_from_roster(roster: List[dict]) -> Dict[str, int]:
    """Infer per-slot-type counts from the current lineup assignments.

    Counts how many players are currently assigned to each active slot type.
    This is the most reliable way to determine slot multiplicity (e.g. C×2,
    Util×3) because it reads directly from what Yahoo has assigned rather than
    parsing the settings API, which can return ambiguous structures.

    Args:
        roster: From get_user_roster_with_positions() — must include selected_position

    Returns:
        {slot_type: count} — e.g. {'PG': 1, ..., 'C': 2, 'Util': 2}
        Only active (non-BN/IL) slots are returned.
    """
    counts: Dict[str, int] = {}
    for player in roster:
        pos = player.get('selected_position', '')
        if pos and pos not in _IL_POSITIONS:
            counts[pos] = counts.get(pos, 0) + 1

    def _slot_key(s: str) -> int:
        try:
            return SLOT_ORDER.index(s)
        except ValueError:
            return len(SLOT_ORDER)

    return dict(sorted(counts.items(), key=lambda x: _slot_key(x[0])))


def get_schedule_by_date(
    db_path: str,
    start_date: str,
    end_date: str,
) -> Dict[str, Dict[str, Tuple[str, bool]]]:
    """Query nba_schedule table for game data between start_date and end_date.

    Args:
        db_path: Path to DuckDB database
        start_date: Inclusive start date (YYYY-MM-DD)
        end_date: Inclusive end date (YYYY-MM-DD)

    Returns:
        {date: {team_abbr_standard: (opponent_abbr_standard, is_home)}}
        ESPN abbreviations are normalized (SA→SAS, NO→NOP, etc.)
    """
    conn = duckdb.connect(db_path, read_only=True)
    try:
        df = conn.execute("""
            SELECT team_abbreviation, game_date, opponent,
                   COALESCE(is_home, false) AS is_home
            FROM nba_schedule
            WHERE game_date >= ? AND game_date <= ?
            ORDER BY game_date, team_abbreviation
        """, [start_date, end_date]).fetchdf()
    finally:
        conn.close()

    result: Dict[str, Dict[str, Tuple[str, bool]]] = {}
    for _, row in df.iterrows():
        date = str(row['game_date'])
        team = _ESPN_TO_STANDARD.get(str(row['team_abbreviation']), str(row['team_abbreviation']))
        opp = _ESPN_TO_STANDARD.get(str(row['opponent']), str(row['opponent']))
        is_home = bool(row['is_home'])

        if date not in result:
            result[date] = {}
        result[date][team] = (opp, is_home)

    return result


def get_initial_slot_usage_from_yahoo(
    league_instance,
    db_path: str,
    slot_counts: Dict[str, int],
    max_games_per_slot: int,
    status_callback=None,
    after_date: Optional[str] = None,
    base_usage: Optional[Dict[str, int]] = None,
) -> tuple:
    """Compute actual season-to-date games used per slot from Yahoo lineup history.

    For each date that has boxscore data, fetches the Yahoo lineup via
    lg.to_team(team_key).roster(day=d) and counts how many times each active
    slot was occupied by a player who actually played that day (i.e. appears
    in the boxscores table for that date).

    Args:
        league_instance: Yahoo league object
        db_path: Path to DuckDB database
        slot_counts: {slot_type: count}
        max_games_per_slot: Season cap per physical slot
        status_callback: Optional progress callback
        after_date: If provided, only process game dates strictly after this date.
            Used with base_usage to incrementally update from a snapshot.
        base_usage: Starting cumulative counts (from a snapshot). If None, starts
            from zero.

    Returns:
        (cumulative_usage, last_date_counted) tuple where:
            cumulative_usage: {slot_type: games_used}
            last_date_counted: last date included in the count (YYYY-MM-DD or None)
    """
    today = datetime.now(_SCHEDULE_TZ).strftime('%Y-%m-%d')

    conn = duckdb.connect(db_path, read_only=True)
    try:
        # Dates with actual boxscore data
        # Use <= today so that if today's games are already loaded, they count.
        date_filter = after_date if after_date else '1900-01-01'
        game_dates = [
            str(r[0]) for r in conn.execute("""
                SELECT DISTINCT game_date
                FROM boxscores
                WHERE game_date <= ? AND game_date > ?
                ORDER BY game_date
            """, [today, date_filter]).fetchall()
        ]

        # Build lookup: (normalized_name, date) → True for every player who played
        boxscore_rows = conn.execute("""
            SELECT name, game_date FROM boxscores
            WHERE game_date <= ? AND game_date > ?
        """, [today, date_filter]).fetchall()
    finally:
        conn.close()

    played_set: set = {
        (_normalize_name(str(name)), str(date))
        for name, date in boxscore_rows
    }

    cumulative: Dict[str, int] = {slot: 0 for slot in slot_counts}
    if base_usage:
        for slot, used in base_usage.items():
            if slot in cumulative:
                cumulative[slot] = used

    team_key = league_instance.team_key()
    total = len(game_dates)

    for i, date in enumerate(game_dates):
        if status_callback:
            status_callback(f'Loading lineup history... {i + 1}/{total} ({date})')

        try:
            d = datetime.strptime(date, '%Y-%m-%d').date()
            roster = league_instance.to_team(team_key).roster(day=d)
        except Exception:
            continue

        for player in roster:
            if not isinstance(player, dict):
                continue

            selected_pos = player.get('selected_position', '')
            if not selected_pos or selected_pos in _IL_POSITIONS:
                continue
            if selected_pos not in slot_counts:
                continue

            name = player.get('name', '')
            if (_normalize_name(name), date) in played_set:
                cumulative[selected_pos] += 1

    # Cap at total season capacity per slot type
    for slot in cumulative:
        cumulative[slot] = min(cumulative[slot], slot_counts[slot] * max_games_per_slot)

    # Return cumulative usage and the last date counted, so the planner
    # can start from the next day to avoid double-counting.
    # If we processed delta dates, the last counted is the last delta date
    # or the after_date if no new dates were found.
    if game_dates:
        last_date_counted = game_dates[-1]
    elif after_date:
        last_date_counted = after_date
    else:
        last_date_counted = None
    return cumulative, last_date_counted


def _player_eligible_for_slot(eligible_positions: List[str], slot: str) -> bool:
    """Return True if a player is eligible for the given roster slot."""
    if slot in ('PG', 'SG', 'SF', 'PF', 'C'):
        return slot in eligible_positions
    if slot == 'G':
        return 'PG' in eligible_positions or 'SG' in eligible_positions
    if slot == 'F':
        return 'SF' in eligible_positions or 'PF' in eligible_positions
    if slot == 'Util':
        non_il = {p for p in eligible_positions if p not in _IL_POSITIONS}
        return len(non_il) > 0
    # Unknown slot: try exact match
    return slot in eligible_positions


def _format_opponent(opp: str, is_home: bool) -> str:
    """Format opponent string with home/away prefix."""
    return f"vs {opp}" if is_home else f"@{opp}"


def compute_season_schedule(
    roster: List[dict],
    player_team_map: pd.DataFrame,
    schedule_by_date: Dict[str, Dict[str, Tuple[str, bool]]],
    injuries_df: pd.DataFrame,
    slot_counts: Dict[str, int],
    max_games_per_slot: int,
    end_date: str,
    player_z_scores: Optional[Dict[str, float]] = None,
    initial_slot_usage: Optional[Dict[str, int]] = None,
    override_config: Optional[ScheduleOverrideConfig] = None,
    start_date: Optional[str] = None,
) -> List[DayPlan]:
    """Greedy day-by-day schedule planner from start_date to end_date.

    Algorithm:
      - Initialize cumulative from initial_slot_usage (season-to-date games used)
      - For each date from start_date to end_date:
          1. Find which players have a game today
          2. Mark seriously injured players
          3. Sort active-eligible players descending by Z-score (roster order if unavailable)
          4. For each player with a game and not seriously injured:
             Try slots in specificity order (PG > SG > … > Util):
               - Player must be eligible for slot
               - Slot must have fewer than slot_counts[slot] players assigned today
               - Slot must have remaining season capacity
             Assign or mark cap_full
          5. Update cumulative slot usage
          6. Record DayPlan

    Args:
        roster: List of player dicts from get_user_roster_with_positions()
        player_team_map: DataFrame with player_name, team_abbreviation (standard abbrev)
        schedule_by_date: From get_schedule_by_date() (already normalized)
        injuries_df: From load_injuries_from_db()
        slot_counts: {slot_type: count} from get_league_position_slots()
                     e.g. {'PG': 1, 'SG': 1, ..., 'C': 2, 'Util': 3}
        max_games_per_slot: Season cap per physical slot occurrence
        end_date: Season end date (YYYY-MM-DD), inclusive
        player_z_scores: Optional {normalized_name: float} for priority sorting
        initial_slot_usage: Season-to-date games used per slot (from get_initial_slot_usage).
                            If None, starts from zero.
        start_date: First day to plan (YYYY-MM-DD). Defaults to today.

    Returns:
        List of DayPlan objects, one per day from start_date through end_date (inclusive).
    """
    today = start_date or datetime.now(_SCHEDULE_TZ).strftime('%Y-%m-%d')

    # Build player-team lookup: normalized name → standard team abbreviation
    team_lookup: Dict[str, str] = {}
    for _, row in player_team_map.iterrows():
        norm = _normalize_name(str(row['player_name']))
        team_lookup[norm] = str(row['team_abbreviation'])

    # Build injury lookup: normalized name → injury_status
    injury_lookup: Dict[str, str] = {}
    for _, row in injuries_df.iterrows():
        norm = _normalize_name(str(row['player_name']))
        status = row.get('injury_status', '')
        if status and not pd.isna(status):
            injury_lookup[norm] = str(status)

    # Total season capacity per slot type = count * per-slot cap
    slot_total_cap: Dict[str, int] = {
        slot: count * max_games_per_slot for slot, count in slot_counts.items()
    }

    # Cumulative usage: start from season-to-date state (or zero)
    cumulative: Dict[str, int] = {slot: 0 for slot in slot_counts}
    if initial_slot_usage:
        for slot, used in initial_slot_usage.items():
            if slot in cumulative:
                cumulative[slot] = used

    # Slots in specificity order (filter to only slots present in this league)
    ordered_slots = [s for s in SLOT_ORDER if s in slot_counts]
    # Append any non-standard slots at the end
    for s in slot_counts:
        if s not in ordered_slots:
            ordered_slots.append(s)

    # Sort roster by Z-score descending (highest priority first)
    def _sort_key(p: dict) -> float:
        if player_z_scores:
            norm = _normalize_name(p.get('name', ''))
            return -(player_z_scores.get(norm, 0.0))
        return 0.0

    sorted_roster = sorted(roster, key=_sort_key)

    day_plans: List[DayPlan] = []
    current = datetime.strptime(today, '%Y-%m-%d')
    end = datetime.strptime(end_date, '%Y-%m-%d')

    # Pre-compute streamer set: {normalized_name: start_date}
    streamer_map: Dict[str, str] = {}
    dropped_map: Dict[str, str] = {}
    if override_config:
        streamer_map = override_config.streamer_players
        dropped_map = override_config.dropped_players

    # Build norm→display_name from roster for streamer labels
    norm_to_display_name: Dict[str, str] = {}
    for p in roster:
        name = p.get('name', '')
        if name:
            norm_to_display_name[_normalize_name(name)] = name

    while current <= end:
        date_str = current.strftime('%Y-%m-%d')
        games_today = schedule_by_date.get(date_str, {})

        # Track how many players have been assigned to each slot today.
        # A slot can hold up to slot_counts[slot] players per day.
        slots_used_today: Dict[str, int] = {slot: 0 for slot in slot_counts}
        day_players: List[PlayerDayStatus] = []

        # Determine active streamers and dropped players for this date
        active_streamers: set = {
            name for name, start in streamer_map.items()
            if start <= date_str
        }
        active_dropped: set = {
            name for name, start in dropped_map.items()
            if start <= date_str
        }

        # Collect day overrides for this date
        day_overrides: Dict[str, str] = {}
        if override_config and date_str in override_config.day_overrides:
            day_overrides = override_config.day_overrides[date_str]

        # Set of players handled by manual overrides (skip in auto phase)
        manually_handled: set = set()

        # --- Phase A: Manual overrides ---
        for player in sorted_roster:
            name = player.get('name', '')
            if not name:
                continue
            norm = _normalize_name(name)
            if norm in active_streamers or norm in active_dropped:
                continue  # streamer/dropped players are handled separately
            if norm not in day_overrides:
                continue

            raw_eligible = player.get('eligible_positions', ['Util'])
            active_eligible = [p for p in raw_eligible if p not in _IL_POSITIONS]
            if not active_eligible:
                active_eligible = ['Util']

            yahoo_status = player.get('status', '')
            inj_status = yahoo_status if yahoo_status else injury_lookup.get(norm)
            selected_pos_raw = player.get('selected_position', '')
            if selected_pos_raw in _IL_POSITIONS and selected_pos_raw != 'BN':
                is_seriously_injured = True
                if not inj_status:
                    inj_status = selected_pos_raw
            else:
                is_seriously_injured = inj_status in SERIOUS_INJURY_STATUSES

            player_team = team_lookup.get(norm)
            game_info = games_today.get(player_team) if player_team else None
            has_game = game_info is not None
            opponent_str: Optional[str] = None
            if game_info:
                opp, is_home = game_info
                opponent_str = _format_opponent(opp, is_home)

            override_slot = day_overrides[norm]
            manually_handled.add(norm)

            # IL/IL+ override: keep player on injured list, no slot consumed
            if override_slot in ('IL', 'IL+'):
                day_players.append(PlayerDayStatus(
                    name=name, has_game=has_game, opponent=opponent_str,
                    injury_status=inj_status, eligible_positions=active_eligible,
                    assigned_slot=None, slot_reason='injured',
                ))
                continue

            # Injured players with a real slot override can be activated off IL
            if is_seriously_injured and override_slot not in ('BENCH',):
                # Try to assign the requested slot (activating off IL)
                slot = override_slot
                can_assign = (
                    has_game
                    and slot in slot_counts
                    and _player_eligible_for_slot(active_eligible, slot)
                    and slots_used_today.get(slot, 0) < slot_counts.get(slot, 1)
                    and (slot_total_cap[slot] - cumulative.get(slot, 0)
                         - slots_used_today.get(slot, 0)) > 0
                )
                if can_assign:
                    slots_used_today[slot] = slots_used_today.get(slot, 0) + 1
                    day_players.append(PlayerDayStatus(
                        name=name, has_game=True, opponent=opponent_str,
                        injury_status=inj_status, eligible_positions=active_eligible,
                        assigned_slot=slot, slot_reason='manual',
                    ))
                else:
                    day_players.append(PlayerDayStatus(
                        name=name, has_game=has_game, opponent=opponent_str,
                        injury_status=inj_status, eligible_positions=active_eligible,
                        assigned_slot=None, slot_reason='injured',
                    ))
                continue

            # Seriously injured with no override to activate → stays injured
            if is_seriously_injured:
                day_players.append(PlayerDayStatus(
                    name=name, has_game=has_game, opponent=opponent_str,
                    injury_status=inj_status, eligible_positions=active_eligible,
                    assigned_slot=None, slot_reason='injured',
                ))
                continue

            if not has_game:
                day_players.append(PlayerDayStatus(
                    name=name, has_game=False, opponent=None,
                    injury_status=inj_status, eligible_positions=active_eligible,
                    assigned_slot=None, slot_reason='no_game',
                ))
                continue

            if override_slot == 'BENCH':
                day_players.append(PlayerDayStatus(
                    name=name, has_game=True, opponent=opponent_str,
                    injury_status=inj_status, eligible_positions=active_eligible,
                    assigned_slot=None, slot_reason='manual_bench',
                ))
                continue

            # Try to assign the manually requested slot
            slot = override_slot
            can_assign = (
                slot in slot_counts
                and _player_eligible_for_slot(active_eligible, slot)
                and slots_used_today.get(slot, 0) < slot_counts.get(slot, 1)
                and (slot_total_cap[slot] - cumulative.get(slot, 0)
                     - slots_used_today.get(slot, 0)) > 0
            )
            if can_assign:
                slots_used_today[slot] = slots_used_today.get(slot, 0) + 1
                day_players.append(PlayerDayStatus(
                    name=name, has_game=True, opponent=opponent_str,
                    injury_status=inj_status, eligible_positions=active_eligible,
                    assigned_slot=slot, slot_reason='manual',
                ))
            else:
                # Invalid override — fall through to auto by removing from handled set
                manually_handled.discard(norm)

        # --- Phase B: Auto-assign (unchanged greedy algorithm) ---
        for player in sorted_roster:
            name = player.get('name', '')
            if not name:
                continue
            norm = _normalize_name(name)
            if norm in manually_handled or norm in active_streamers or norm in active_dropped:
                continue

            raw_eligible = player.get('eligible_positions', ['Util'])
            active_eligible = [p for p in raw_eligible if p not in _IL_POSITIONS]
            if not active_eligible:
                active_eligible = ['Util']

            yahoo_status = player.get('status', '')
            inj_status = yahoo_status if yahoo_status else injury_lookup.get(norm)

            selected_pos_raw = player.get('selected_position', '')
            if selected_pos_raw in _IL_POSITIONS and selected_pos_raw != 'BN':
                is_seriously_injured = True
                if not inj_status:
                    inj_status = selected_pos_raw
            else:
                is_seriously_injured = inj_status in SERIOUS_INJURY_STATUSES

            player_team = team_lookup.get(norm)
            game_info = games_today.get(player_team) if player_team else None
            has_game = game_info is not None
            opponent_str: Optional[str] = None
            if game_info:
                opp, is_home = game_info
                opponent_str = _format_opponent(opp, is_home)

            if is_seriously_injured:
                day_players.append(PlayerDayStatus(
                    name=name, has_game=has_game, opponent=opponent_str,
                    injury_status=inj_status, eligible_positions=active_eligible,
                    assigned_slot=None, slot_reason='injured',
                ))
                continue

            if not has_game:
                day_players.append(PlayerDayStatus(
                    name=name, has_game=False, opponent=None,
                    injury_status=inj_status, eligible_positions=active_eligible,
                    assigned_slot=None, slot_reason='no_game',
                ))
                continue

            # Balanced assignment: pick eligible slot with lowest normalized usage
            assigned: Optional[str] = None
            best_norm_usage = float('inf')
            for slot in ordered_slots:
                if slots_used_today.get(slot, 0) >= slot_counts.get(slot, 1):
                    continue
                if not _player_eligible_for_slot(active_eligible, slot):
                    continue
                remaining = slot_total_cap[slot] - cumulative.get(slot, 0) - slots_used_today.get(slot, 0)
                if remaining <= 0:
                    continue
                norm_usage = (cumulative.get(slot, 0) + slots_used_today.get(slot, 0)) / slot_counts.get(slot, 1)
                if norm_usage < best_norm_usage:
                    best_norm_usage = norm_usage
                    assigned = slot
            if assigned:
                slots_used_today[assigned] = slots_used_today.get(assigned, 0) + 1

            day_players.append(PlayerDayStatus(
                name=name, has_game=True, opponent=opponent_str,
                injury_status=inj_status, eligible_positions=active_eligible,
                assigned_slot=assigned,
                slot_reason='active' if assigned else 'cap_full',
            ))

        # --- Phase B2: Streamer-generated streaming slots ---
        # For each active streamer, check for a per-day position override;
        # if set, try that specific slot; otherwise greedy auto-assign.
        # Use the player's actual display name instead of "Streamer #N".
        streamer_day_pos = {}
        if override_config:
            streamer_day_pos = override_config.streamer_day_positions.get(date_str, {})

        for streamer_norm in sorted(active_streamers):
            display_name = norm_to_display_name.get(streamer_norm, streamer_norm)
            specified_slot = streamer_day_pos.get(streamer_norm, '')

            assigned_slot: Optional[str] = None
            if specified_slot and specified_slot in slot_counts:
                # Try to assign the specifically requested slot
                can_assign = (
                    slots_used_today.get(specified_slot, 0) < slot_counts.get(specified_slot, 1)
                    and (slot_total_cap[specified_slot] - cumulative.get(specified_slot, 0)
                         - slots_used_today.get(specified_slot, 0)) > 0
                )
                if can_assign:
                    assigned_slot = specified_slot
                    slots_used_today[specified_slot] = slots_used_today.get(specified_slot, 0) + 1
                # else: cap_full — assigned_slot stays None
            else:
                # Balanced auto-assign: pick slot with lowest normalized usage
                best_norm = float('inf')
                for slot in ordered_slots:
                    if slots_used_today.get(slot, 0) >= slot_counts.get(slot, 1):
                        continue
                    remaining = slot_total_cap[slot] - cumulative.get(slot, 0) - slots_used_today.get(slot, 0)
                    if remaining <= 0:
                        continue
                    norm = (cumulative.get(slot, 0) + slots_used_today.get(slot, 0)) / slot_counts.get(slot, 1)
                    if norm < best_norm:
                        best_norm = norm
                        assigned_slot = slot
                if assigned_slot:
                    slots_used_today[assigned_slot] = slots_used_today.get(assigned_slot, 0) + 1

            day_players.append(PlayerDayStatus(
                name=display_name,
                has_game=True,
                opponent=None,
                injury_status=None,
                eligible_positions=list(slot_counts.keys()),
                assigned_slot=assigned_slot,
                slot_reason='streaming' if assigned_slot else 'cap_full',
            ))

        # Update cumulative slot usage for this day
        for slot, used in slots_used_today.items():
            cumulative[slot] = cumulative.get(slot, 0) + used

        day_plans.append(DayPlan(
            date=date_str,
            players=day_players,
            cumulative_slot_usage=dict(cumulative),
            slot_cap=max_games_per_slot,
            slot_counts=dict(slot_counts),
        ))

        current += timedelta(days=1)

    return day_plans
