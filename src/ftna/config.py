"""Paths, ports and season dates. Each can be overridden with an environment variable."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("FTNA_DATA_DIR", ROOT / "data"))

# A fresh box score database for the 2026-27 season, separate from the
# tracker's 2025-26 one.
DB_PATH = os.environ.get("FTNA_DB_PATH", str(DATA_DIR / "nba_boxscores_2026_27.duckdb"))
AGGREGATION_CONFIG_PATH = str(DATA_DIR / "aggregation_config.json")

# Per-game projections (DraftUtils format) used until the database has box scores.
PROJECTIONS_CSV = os.environ.get("FTNA_PROJECTIONS_CSV", str(ROOT / "projections" / "adam_2026_10_18.csv"))

# Check these against the published NBA calendar.
SEASON_START = os.environ.get("FTNA_SEASON_START", "2026-10-20")
SEASON_END = os.environ.get("FTNA_SEASON_END", "2027-04-11")
# ESPN names a season by the year it ends in.
SCHEDULE_SEASON_YEAR = int(os.environ.get("FTNA_SCHEDULE_YEAR", "2027"))

YAHOO_BASE = "https://basketball.fantasysports.yahoo.com"
PORT = int(os.environ.get("FTNA_PORT", "8300"))
# 0.0.0.0 makes the app reachable from a phone on the same network; there is
# no login, so anyone on that network can use it. 127.0.0.1 keeps it local.
HOST = os.environ.get("FTNA_HOST", "0.0.0.0")
