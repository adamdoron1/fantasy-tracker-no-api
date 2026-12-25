"""Scraped league data on disk, under data/.

leagues/<league_id>.json   settings, teams, rosters and stat totals
do_not_roster.json         per league, players the lineup planner always benches
roster_if_starting.json    per league, players the planner benches unless verified starting (an auto watcher moves them in)
punts.json                 per league, the categories my team punts (Set lineups punt price)
team_punts.json            per league, the categories other teams punt, as set on the Trade page
lineup_overrides.json      per league and day, slots picked by hand on Set lineups (the plan keeps them)
lineups/<league_id>_<team_id>/<date>.json   a team's lineup on a past day
standings_history/<league_id>.json  a roto league's standings, one snapshot per day (or rebuilt from
                           Yahoo's standings chart: "backfill": true)
day_games/<league_id>.json  per day, games each team got credit for (Trends fill)
raw/                       the last copy of each downloaded page, for fixing parsers
"""
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ftna.config import DATA_DIR

LEAGUES_DIR = DATA_DIR / "leagues"
LINEUPS_DIR = DATA_DIR / "lineups"
RAW_DIR = DATA_DIR / "raw"
HISTORY_DIR = DATA_DIR / "standings_history"
_ET = ZoneInfo("America/New_York")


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


def load_standings_history(league_id: str) -> dict[str, dict]:
    """{day: {"at", "teams": {team_id: {"name", "stats", "points"}}}}, as read from Yahoo."""
    path = HISTORY_DIR / f"{league_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_standings_snapshot(league: dict, at: datetime | None = None) -> None:
    """Keep the league's standings as read now, one snapshot per day.

    The day turns at 3am New York time, like the app's "data up to date" check. Per day the latest
    read before noon ET wins (standings through the previous night's games); a read after noon,
    which may include that day's games in progress, is kept only if there's no morning one.
    """
    if not league.get("team_stats") or not league.get("team_points"):
        return
    at = (at or datetime.now(_ET)).astimezone(_ET)
    day = (at - timedelta(hours=3)).date().isoformat()
    history = load_standings_history(league["league_id"])
    old = history.get(day)
    morning = lambda t: 3 <= datetime.fromisoformat(t).astimezone(_ET).hour < 12  # noqa: E731
    if old and not old.get("backfill") and morning(old["at"]) and not morning(at.isoformat()):
        return
    history[day] = {"at": at.isoformat(timespec="seconds"), "teams": {
        row["team_id"]: {"name": row.get("Team", ""),
                         "stats": {k: v for k, v in row.items() if k not in ("team_id", "Team")},
                         "points": league["team_points"].get(row["team_id"], {})}
        for row in league["team_stats"]}}
    _write_json(HISTORY_DIR / f"{league['league_id']}.json", dict(sorted(history.items())))


def save_backfill(league_id: str, days: dict[str, dict], start: str | None = None, end: str | None = None) -> list[str]:
    """File standings rebuilt from Yahoo's standings chart ({day: {team_id: {"name", "stats", "points"}}})
    for the days in [start, end] that have no snapshot read from the standings page; earlier backfilled
    days are replaced. Returns the days written."""
    history = load_standings_history(league_id)
    written = []
    for day, teams in days.items():
        if (start and day < start) or (end and day > end):
            continue
        old = history.get(day)
        if old and not old.get("backfill"):
            continue
        history[day] = {"at": "", "backfill": True, "teams": teams}
        written.append(day)
    if written:
        _write_json(HISTORY_DIR / f"{league_id}.json", dict(sorted(history.items())))
    return written


DAY_GAMES_DIR = DATA_DIR / "day_games"


def load_day_games(league_id: str) -> dict[str, dict[str, int]]:
    """{Yahoo date: {team_id: games}}: games each team got credit for that day (past days don't change)."""
    path = DAY_GAMES_DIR / f"{league_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_day_games(league_id: str, games: dict[str, dict[str, int]]) -> None:
    _write_json(DAY_GAMES_DIR / f"{league_id}.json", dict(sorted(games.items())))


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


ROSTER_IF_STARTING_PATH = DATA_DIR / "roster_if_starting.json"


def load_roster_if_starting() -> dict[str, dict[str, str]]:
    """{league_id: {player_id: name}} of players to roster only once verified starting."""
    if not ROSTER_IF_STARTING_PATH.exists():
        return {}
    return json.loads(ROSTER_IF_STARTING_PATH.read_text(encoding="utf-8"))


def set_roster_if_starting(league_id: str, player_id: str, name: str, on: bool) -> dict[str, str]:
    """Add or remove one player; returns the league's list."""
    lists = load_roster_if_starting()
    league = lists.setdefault(league_id, {})
    if on:
        league[player_id] = name
    else:
        league.pop(player_id, None)
    if not league:
        del lists[league_id]
    _write_json(ROSTER_IF_STARTING_PATH, lists)
    return league


PUNTS_PATH = DATA_DIR / "punts.json"


def load_punts() -> dict[str, list[str]]:
    """{league_id: [punted categories]} for my team in each league."""
    if not PUNTS_PATH.exists():
        return {}
    return json.loads(PUNTS_PATH.read_text(encoding="utf-8"))


def set_punts(league_id: str, categories: list[str]) -> list[str]:
    punts = load_punts()
    if categories:
        punts[league_id] = categories
    else:
        punts.pop(league_id, None)
    _write_json(PUNTS_PATH, punts)
    return categories


TEAM_PUNTS_PATH = DATA_DIR / "team_punts.json"


def load_team_punts() -> dict[str, dict[str, list[str]]]:
    """{league_id: {team_id: [punted categories]}} for other teams, as set by hand ([] = punts nothing)."""
    if not TEAM_PUNTS_PATH.exists():
        return {}
    return json.loads(TEAM_PUNTS_PATH.read_text(encoding="utf-8"))


def set_team_punts(league_id: str, team_id: str, categories: list[str] | None) -> list[str] | None:
    """Set a team's punts by hand; None = not set (Punt fit finds them itself)."""
    punts = load_team_punts()
    league = punts.setdefault(league_id, {})
    if categories is None:
        league.pop(team_id, None)
    else:
        league[team_id] = categories
    if not league:
        del punts[league_id]
    _write_json(TEAM_PUNTS_PATH, punts)
    return categories


LINEUP_OVERRIDES_PATH = DATA_DIR / "lineup_overrides.json"


def load_lineup_overrides() -> dict[str, dict[str, dict[str, str]]]:
    """{league_id: {date: {player_id: slot}}}: slots picked by hand on Set lineups, for that day only."""
    if not LINEUP_OVERRIDES_PATH.exists():
        return {}
    return json.loads(LINEUP_OVERRIDES_PATH.read_text(encoding="utf-8"))


def set_lineup_override(league_id: str, date: str, player_id: str, slot: str | None) -> dict[str, str]:
    """Pin a player to a slot for the day (None = back to the plan); returns the day's pins. Past days are dropped."""
    today = datetime.now(_ET).date().isoformat()
    data = {lg: kept for lg, days in load_lineup_overrides().items()
            if (kept := {d: pins for d, pins in days.items() if d >= today})}
    day = data.setdefault(league_id, {}).setdefault(date, {})
    if slot:
        day[player_id] = slot
    else:
        day.pop(player_id, None)
    if not day:
        del data[league_id][date]
    if not data[league_id]:
        del data[league_id]
    _write_json(LINEUP_OVERRIDES_PATH, data)
    return day
