"""The download queue the extension works through.

The extension asks for a page, downloads it with the user's Yahoo login and
posts the HTML back. Reading one page decides which pages come next: the home
page lists the leagues, a league's settings and standings list its teams, and
so on. Only one crawl runs at a time.
"""
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from ftna import store, yahoo_pages as yp
from ftna.config import SEASON_START

ET = ZoneInfo("America/New_York")


@dataclass
class Job:
    id: int
    url: str
    kind: str  # home | settings | standings | team | lineup
    league_id: str = ""
    team_id: str = ""
    date: str = ""


@dataclass
class CrawlState:
    state: str = "idle"  # idle | running | done | failed
    message: str = ""
    pages_done: int = 0
    pages_total: int = 0
    started_at: float | None = None
    finished_at: float | None = None
    warnings: list[str] = field(default_factory=list)


class Crawl:
    def __init__(self):
        self._lock = threading.Lock()
        self._queue: deque[Job] = deque()
        self._pending: dict[int, Job] = {}
        self._next_id = 1
        self._only_leagues: set[str] = set()
        self._history = True
        self.status = CrawlState()

    def _add(self, url: str, kind: str, **kw) -> None:
        self._queue.append(Job(self._next_id, url, kind, **kw))
        self._next_id += 1
        self.status.pages_total += 1

    def start(self, leagues: list[str] | None, history: bool) -> Job | None:
        with self._lock:
            self._queue.clear()
            self._pending.clear()
            self._only_leagues = set(leagues or [])
            self._history = history
            self.status = CrawlState(state="running", message="Finding your leagues", started_at=time.time())
            self._add(yp.home_url(), "home")
            return self._take()

    def _take(self) -> Job | None:
        if self.status.state != "running":
            return None
        if not self._queue:
            self.status.state = "done"
            self.status.message = f"Refreshed {self.status.pages_done} pages"
            self.status.finished_at = time.time()
            return None
        job = self._queue.popleft()
        self._pending[job.id] = job
        return job

    def submit(self, job_id: int, http_status: int, final_url: str, html: str) -> Job | None:
        """Record a downloaded page and return the next job, if any."""
        with self._lock:
            job = self._pending.pop(job_id, None)
            if job is None or self.status.state != "running":
                return None
            self.status.pages_done += 1
            if yp.is_login_page(final_url):
                self._fail("Yahoo asked for a login. Log in to Yahoo in Chrome, then refresh again.")
                return None
            if http_status != 200:
                self.status.warnings.append(f"{job.url} answered HTTP {http_status}")
            else:
                store.save_raw(_raw_name(job), html)
                try:
                    self._handle(job, html)
                except Exception as e:  # keep going; one bad page shouldn't stop the rest
                    self.status.warnings.append(f"Could not read {job.url}: {e}")
            return self._take()

    def cancel(self, message: str = "Cancelled") -> None:
        with self._lock:
            if self.status.state == "running":
                self._fail(message)

    def _fail(self, message: str) -> None:
        self._queue.clear()
        self.status.state = "failed"
        self.status.message = message
        self.status.finished_at = time.time()

    def _handle(self, job: Job, html: str) -> None:
        if job.kind == "home":
            self._on_home(html)
        elif job.kind == "settings":
            self._on_settings(job, html)
        elif job.kind == "standings":
            self._on_standings(job, html)
        elif job.kind == "team":
            self._on_team(job, html)
        elif job.kind == "lineup":
            store.save_lineup(job.league_id, job.team_id, job.date, yp.parse_roster(html))

    def _on_home(self, html: str) -> None:
        found = yp.parse_home(html)
        if not found:
            self._fail("No NBA leagues found on the Yahoo home page. Check data/raw/home.html.")
            return
        wanted = [lg for lg in found if not self._only_leagues or lg["league_id"] in self._only_leagues]
        self.status.message = f"Reading {len(wanted)} league(s)"
        for lg in wanted:
            league = store.load_league(lg["league_id"]) or {"league_id": lg["league_id"], "teams": {}}
            league.update(
                name=league.get("name") or lg["league_name"] or lg["league_id"],
                my_team_id=lg["team_id"],
                warnings=[],
            )
            if lg["team_name"]:
                league.setdefault("teams", {}).setdefault(lg["team_id"], {}).setdefault("name", lg["team_name"])
            store.save_league(league)
            self._add(yp.settings_url(lg["league_id"]), "settings", league_id=lg["league_id"])

    def _on_settings(self, job: Job, html: str) -> None:
        league = store.load_league(job.league_id)
        settings = yp.interpret_settings(yp.parse_settings(html))
        league["settings"] = settings
        if settings.get("name"):
            league["name"] = settings["name"]
        league["scoring_type"] = settings.get("scoring_type", "")
        for key in ("max_games_played", "roster_positions"):
            if key not in settings:
                league["warnings"].append(f"Settings page: '{key}' not found")
        store.save_league(league)
        if "head" in league["scoring_type"].lower():
            return  # projections and planning assume roto, like the tracker
        # Yahoo numbers a league's teams 1..N, so the team pages can be
        # fetched without first reading the standings.
        num_teams = settings.get("num_teams")
        if not num_teams:
            league["warnings"].append("Settings page: number of teams not found")
            store.save_league(league)
            return
        self._add(yp.standings_url(job.league_id), "standings", league_id=job.league_id)
        for team_id in range(1, num_teams + 1):
            self._add(yp.team_url(job.league_id, str(team_id)), "team", league_id=job.league_id, team_id=str(team_id))

    def _on_standings(self, job: Job, html: str) -> None:
        league = store.load_league(job.league_id)
        parsed = yp.parse_standings(html, job.league_id)
        started = datetime.now(ET).date() >= date.fromisoformat(SEASON_START)
        if not parsed["stats"]:
            if started:  # before the season there's nothing to show yet
                league["warnings"].append("Standings page: no stat totals table found")
        elif "GP" not in parsed["stats"][0]:
            league["warnings"].append("Standings page: no GP column, so games used toward the cap is unknown")
        teams = league.setdefault("teams", {})
        for team_id, name in parsed["teams"].items():
            teams.setdefault(team_id, {})["name"] = name
        league["team_stats"] = parsed["stats"]
        store.save_league(league)

    def _on_team(self, job: Job, html: str) -> None:
        league = store.load_league(job.league_id)
        roster = yp.parse_roster(html)
        if not roster:
            league["warnings"].append(f"Team {job.team_id}: no players found")
        for team_id, name in yp.parse_team_names(html, job.league_id).items():
            league["teams"].setdefault(team_id, {}).setdefault("name", name)
        team = league["teams"].setdefault(job.team_id, {})
        team.setdefault("name", f"Team {job.team_id}")
        team["roster"] = roster
        league["fetched_at"] = datetime.now(ET).isoformat(timespec="seconds")
        store.save_league(league)
        if self._history and job.team_id == league.get("my_team_id"):
            for d in _missing_lineup_dates(job.league_id, job.team_id):
                self._add(yp.team_url(job.league_id, job.team_id, d), "lineup",
                          league_id=job.league_id, team_id=job.team_id, date=d)


def _missing_lineup_dates(league_id: str, team_id: str) -> list[str]:
    """Past days of this season whose lineup hasn't been saved yet."""
    start = date.fromisoformat(SEASON_START)
    yesterday = datetime.now(ET).date() - timedelta(days=1)
    days = (start + timedelta(n) for n in range((yesterday - start).days + 1))
    return [d.isoformat() for d in days if store.load_lineup(league_id, team_id, d.isoformat()) is None]


def _raw_name(job: Job) -> str:
    parts = [job.kind, job.league_id, job.team_id]
    return "_".join(p for p in parts if p)


crawl = Crawl()
