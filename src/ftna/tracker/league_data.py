"""The two pieces of the tracker's notebook and Yahoo API modules that this app uses."""
from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass
class LeagueData:
    """Data for a single Yahoo Fantasy league (from yahoo_connection.py)."""
    league_id: str
    league_instance: Any  # here, a ScrapedLeague
    league_info: dict[str, Any] = field(default_factory=dict)
    rosters: dict[str, list[str]] = field(default_factory=dict)
    team_stats_df: pd.DataFrame | None = None
    game_cap: int | None = None
    end_date: str | None = None
    my_team_name: str | None = None


# Yahoo standings column -> projection stat name (from trade_ui.py).
YAHOO_TO_STANDARD = {
    'PTS': 'points',
    'REB': 'rebounds',
    'AST': 'assists',
    'ST': 'steals',
    'BLK': 'blocks',
    '3PTM': 'three_pointers_made',
    'FG%': 'fg_pct',
    'FT%': 'ft_pct',
    'TO': 'turnovers',
}
