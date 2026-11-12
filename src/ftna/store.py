"""Scraped league data on disk, under data/.

leagues/<league_id>.json   settings, teams, rosters and stat totals
do_not_roster.json         per league, players the lineup planner always benches
lineups/<league_id>_<team_id>/<date>.json   a team's lineup on a past day
raw/                       the last copy of each downloaded page, for fixing parsers
"""
import json
from pathlib import Path

from ftna.config import DATA_DIR

LEAGUES_DIR = DATA_DIR / "leagues"
LINEUPS_DIR = DATA_DIR / "lineups"
RAW_DIR = DATA_DIR / "raw"


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)


def load_league(league_id: str) -> dict | None:
    path = LEAGUES_DIR / f"{league_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def save_league(league: dict) -> None:
    _write_json(LEAGUES_DIR / f"{league['league_id']}.json", league)


def list_leagues() -> list[dict]:
    if not LEAGUES_DIR.exists():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(LEAGUES_DIR.glob("*.json"))]


def _lineup_path(league_id: str, team_id: str, date: str) -> Path:
    return LINEUPS_DIR / f"{league_id}_{team_id}" / f"{date}.json"


def load_lineup(league_id: str, team_id: str, date: str) -> list[dict] | None:
    path = _lineup_path(league_id, team_id, date)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def save_lineup(league_id: str, team_id: str, date: str, players: list[dict]) -> None:
    _write_json(_lineup_path(league_id, team_id, date), players)


def save_raw(name: str, html: str) -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    (RAW_DIR / f"{name}.html").write_text(html, encoding="utf-8")


DO_NOT_ROSTER_PATH = DATA_DIR / "do_not_roster.json"


def load_do_not_roster() -> dict[str, dict[str, str]]:
    """{league_id: {player_id: name}} of players never to put in an active slot."""
    if not DO_NOT_ROSTER_PATH.exists():
        return {}
    return json.loads(DO_NOT_ROSTER_PATH.read_text(encoding="utf-8"))


def set_do_not_roster(league_id: str, player_id: str, name: str, on: bool) -> dict[str, str]:
    """Add or remove one player; returns the league's list."""
    lists = load_do_not_roster()
    league = lists.setdefault(league_id, {})
    if on:
        league[player_id] = name
    else:
        league.pop(player_id, None)
    if not league:
        del lists[league_id]
    _write_json(DO_NOT_ROSTER_PATH, lists)
    return league
