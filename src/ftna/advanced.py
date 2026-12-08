"""Advanced (tracking) stats from NBA.com for the Pricing tab: deflections, contested shots, rim contests and
potential assists, per game over the same dates as the prices.

NBA.com's league endpoints take a date range but not "each player's last N games" or a minutes cutoff, so those
spans are refused rather than shown for different games than the prices. Answers are kept for CACHE_S seconds
(the tracking numbers are updated overnight).
"""
import time
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
from nba_api.stats.endpoints import leaguedashptstats, leaguehustlestatsplayer

from ftna import stats_source

CACHE_S = 3 * 3600
TIMEOUT_S = 30
# Our column -> (source, NBA.com's column).
COLUMNS = {
    "deflections": ("hustle", "DEFLECTIONS"),
    "contested": ("hustle", "CONTESTED_SHOTS"),
    "rim_contests": ("defense", "DEF_RIM_FGA"),
    "potential_ast": ("passing", "POTENTIAL_AST"),
}

_cache: dict[tuple, tuple[float, dict]] = {}


def name_key(name: str) -> str:
    """Lowercase without accents, as the Pricing tab matches names ("Dončić" = "doncic")."""
    return "".join(c for c in unicodedata.normalize("NFD", name) if not unicodedata.combining(c)).lower().strip()


def season(today: datetime | None = None) -> str:
    """The NBA season of the day, as NBA.com writes it ("2026-27"); a season starts in October."""
    today = today or datetime.now(ZoneInfo("America/New_York"))
    first = today.year if today.month >= 10 else today.year - 1
    return f"{first}-{str(first + 1)[2:]}"


def _us(day: str | None) -> str:
    """YYYY-MM-DD -> MM/DD/YYYY (NBA.com's date filter); None -> "" (open)."""
    return datetime.strptime(day, "%Y-%m-%d").strftime("%m/%d/%Y") if day else ""


def _frames(season_: str, start: str, end: str) -> dict:
    common = {"season": season_, "date_from_nullable": start, "date_to_nullable": end, "timeout": TIMEOUT_S}
    pt = lambda kind: leaguedashptstats.LeagueDashPtStats(  # noqa: E731
        pt_measure_type=kind, player_or_team="Player", per_mode_simple="PerGame", **common).get_data_frames()[0]
    return {
        "hustle": leaguehustlestatsplayer.LeagueHustleStatsPlayer(per_mode_time="PerGame", **common).get_data_frames()[0],
        "passing": pt("Passing"),
        "defense": pt("Defense"),
    }


def advanced_stats(span: dict | None) -> dict:
    """{players: {name_key: {deflections, contested, rim_contests, potential_ast, games}}, span_dates: [first, last]}.
    Raises ValueError for spans NBA.com can't filter by (last N games, a minutes cutoff)."""
    span = span or {}
    if span.get("kind") == "games":
        raise ValueError("Advanced stats can only follow a date span (NBA.com can't pick each player's last N games)")
    if span.get("min_minutes"):
        raise ValueError("Advanced stats can't leave out short games (NBA.com has no minutes filter): "
                         "set \"Only games with at least\" to 0 to see them")
    start, end = stats_source.span_dates(span)
    key = (season(), start, end)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    frames = _frames(key[0], _us(start), _us(end))
    players: dict[str, dict] = {}
    for col, (source, nba_col) in COLUMNS.items():
        df = frames[source]
        for name, value, games in zip(df["PLAYER_NAME"], df[nba_col], df["G" if source == "hustle" else "GP"]):
            row = players.setdefault(name_key(name), {})
            row[col] = None if pd.isna(value) else round(float(value), 2)
            row["games"] = max(row.get("games", 0), int(games))
    result = {"players": players, "span_dates": [start, end], "season": key[0]}
    _cache[key] = (time.time(), result)
    return result
