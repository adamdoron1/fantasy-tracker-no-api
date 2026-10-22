"""Scraped Yahoo pages dressed up as yahoo_fantasy_api objects.

The tracker's planning and projection code takes a yahoo_fantasy_api League
and calls a handful of its methods. ScrapedLeague answers the same calls from
the data the extension saved, so that code runs unchanged.
"""
import re
from datetime import date, datetime

import pandas as pd

from ftna import names, store
from ftna.config import SEASON_END, SEASON_START
from ftna.crawl import ET
from ftna.tracker.league_data import LeagueData
from ftna.tracker.rest_of_season_projector import extract_league_game_cap

STAT_COLUMNS = ["Team", "GP", "FGM", "FGA", "FG%", "FTM", "FTA", "FT%",
                "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"]


class ScrapedTeam:
    def __init__(self, league: "ScrapedLeague", team_id: str):
        self.league = league
        self.team_id = team_id

    def roster(self, day: date | str | None = None) -> list[dict]:
        if day is not None:
            d = day.isoformat() if isinstance(day, date) else str(day)
            saved = store.load_lineup(self.league.league_id, self.team_id, d)
            if saved is not None:
                return names.translate_roster(saved)
            if d < datetime.now(ET).date().isoformat():
                raise LookupError(f"No saved lineup for {d}")
        return self.league.data["teams"].get(self.team_id, {}).get("roster", [])


class ScrapedLeague:
    def __init__(self, data: dict):
        self.data = names.translate_league(data)
        self.league_id = data["league_id"]

    def _key(self, team_id: str) -> str:
        return f"{self.league_id}.t.{team_id}"

    def settings(self) -> dict:
        s = self.data.get("settings", {})
        return {
            "name": self.data.get("name", self.league_id),
            "season": SEASON_START[:4],
            "num_teams": s.get("num_teams") or len(self.data.get("teams", {})),
            "scoring_type": self.data.get("scoring_type", ""),
            "max_games_played": s.get("max_games_played"),
            "end_date": SEASON_END,
            "roster_positions": [{"position": p, "count": c} for p, c in s.get("roster_positions", {}).items()],
        }

    def positions(self) -> dict:
        return {p: {"count": c} for p, c in self.data.get("settings", {}).get("roster_positions", {}).items()}

    def teams(self) -> dict:
        return {self._key(tid): {"name": t.get("name", tid)} for tid, t in self.data.get("teams", {}).items()}

    def team_key(self) -> str:
        return self._key(self.data["my_team_id"])

    def to_team(self, team_key: str) -> ScrapedTeam:
        return ScrapedTeam(self, team_key.rsplit(".t.", 1)[-1])

    def taken_players(self) -> list[dict]:
        return [p for t in self.data.get("teams", {}).values() for p in t.get("roster", [])]

    def _fetch_players(self, status: str) -> list[dict]:
        return []  # free agents come from the box score database instead


class AllLeaguesPlayers:
    """Every rostered player across all saved leagues, for the injury refresh."""

    def taken_players(self) -> list[dict]:
        return [p for lg in store.list_leagues() for p in ScrapedLeague(lg).taken_players()]

    def _fetch_players(self, status: str) -> list[dict]:
        return []


def _number(value) -> float:
    """A stat from Yahoo's page. Marks like the "*" in ".485*" and thousands
    commas are dropped; "-" (no games yet) reads as 0."""
    m = re.search(r"-?\d*\.?\d+", str(value).replace(",", ""))
    return float(m[0]) if m else 0.0


def _made_attempted(raw) -> tuple[float, float]:
    made, _, attempted = str(raw).partition("/")
    return _number(made), _number(attempted)


def team_stats_df(rows: list[dict]) -> pd.DataFrame:
    """Standings rows in the shape get_team_stats_from_yahoo returns."""
    out = []
    for r in rows:
        row = {"Team": r["Team"]}
        for col in ("GP", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"):
            if col in r:
                row[col] = _number(r[col])
        for raw, made, att, pct in (("FG_RAW", "FGM", "FGA", "FG%"), ("FT_RAW", "FTM", "FTA", "FT%")):
            if raw in r:
                row[made], row[att] = _made_attempted(r[raw])
                row[pct] = row[made] / row[att] if row[att] else 0.0
            elif pct in r:
                row[pct] = _number(r[pct])
        out.append(row)
    df = pd.DataFrame(out)
    return df[[c for c in STAT_COLUMNS if c in df.columns]]


def league_data(league_id: str) -> LeagueData:
    data = store.load_league(league_id)
    if data is None:
        raise KeyError(f"League {league_id} hasn't been refreshed from Yahoo yet")
    league = ScrapedLeague(data)
    teams = league.data.get("teams", {})
    try:
        game_cap = extract_league_game_cap(league)
    except ValueError:
        game_cap = None
    return LeagueData(
        league_id=league_id,
        league_instance=league,
        league_info={
            "name": data.get("name", league_id),
            "season": SEASON_START[:4],
            "num_teams": league.settings()["num_teams"],
            "league_id": league_id,
            "scoring_type": data.get("scoring_type", ""),
        },
        rosters={t.get("name", tid): [p["name"] for p in t.get("roster", [])] for tid, t in teams.items()},
        team_stats_df=team_stats_df(data.get("team_stats", [])),
        game_cap=game_cap,
        end_date=SEASON_END,
        my_team_name=teams.get(data.get("my_team_id"), {}).get("name"),
    )
