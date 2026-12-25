"""The download queue the extension works through.

The extension asks for a page, downloads it with the user's Yahoo login and
posts the HTML back. Reading one page decides which pages come next: the home
page lists the leagues, a league's settings and standings list its teams, and
so on. Only one crawl runs at a time.
"""
import html
import threading
import time
from collections import deque
from urllib.parse import urlencode
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from ftna import stattracker, store, yahoo_pages as yp
from ftna.config import SEASON_START

ET = ZoneInfo("America/New_York")


@dataclass
class Job:
    id: int
    url: str
    kind: str  # home | settings | standings | team | lineup | matchup | lineup_read | lineup_submit | lineup_verify | chart | day_games | teamlog
    league_id: str = ""
    team_id: str = ""
    date: str = ""
    method: str = "GET"
    body: str = ""  # form-encoded, for POST
    moves: dict[str, str] = field(default_factory=dict)  # lineup jobs: player_id -> slot
    tries: int = 0
    # A watcher's change, worked out from the lineup as read: {player_id, slot, bench_id ("" = whoever is there)}
    watch: dict | None = None
    headers: dict[str, str] = field(default_factory=dict)  # extra request headers (the chart's Ajax answers)
    mode: str = ""  # chart: p (roto points) | s (stat values)
    stat: str = ""  # chart: Yahoo's stat id, T = total points


_SIGNED_OUT = ("Yahoo sent the extension's pages logged out, so lineups can't be changed. Log in to Yahoo "
               "in the Chrome profile the extension is installed in, then try again.")


ANY_SLOT = "ANY"  # a watcher's target meaning "any spot he can play" (see place_player)


def watch_moves(form: dict, watch: dict) -> dict[str, str]:
    """A watcher's moves on the lineup as it is now: its player into the spot chosen.

    The spot is a position plus who held it when the watcher was made (bench_id, "" = it was empty),
    or ANY_SLOT. For a position: if that player still holds it he goes to the bench (he was chosen); if
    it was empty and a spot of that position is still empty, nobody moves out; a player a lower-priority
    watcher put there (may_bench) is benched. Otherwise, and always for ANY_SLOT, place_player finds him a
    spot: an empty one, by moving players with a game between spots, or by benching a player without a
    game today, never one who plays (but bumpable: players lower-priority watchers put in today, benched if
    nothing else fits). Empty if he's already there (or, for ANY_SLOT, already active).
    """
    by_id = {p["player_id"]: p for p in form["players"]}
    me = by_id.get(watch["player_id"])
    if me is None:
        raise ValueError("the player isn't on the roster any more")
    slot = watch["slot"]
    if me["slot"] == slot or (slot == ANY_SLOT and me["slot"] not in INACTIVE_SLOTS):
        return {}
    if me["player_id"] in watch.get("protected", []):
        raise ValueError(f"{me['name']} was put in {me['slot']} by a higher-priority watcher; left there")
    if me["locked"]:
        raise ValueError(f"{me['name']}'s game has started, so he can't be moved")
    if slot == "BN":  # the watcher's action is benching him
        moves = {me["player_id"]: "BN"}
        # Undoing a watcher that moved him in: the player it benched for him goes back into his spot.
        back = by_id.get(watch.get("restore_id") or "")
        if back and back["slot"] == "BN" and not back["locked"] and me["slot"] in (back.get("options") or []):
            moves[back["player_id"]] = me["slot"]
        return moves
    if slot != ANY_SLOT:
        out = by_id.get(watch.get("bench_id") or "")
        # Or a player a lower-priority watcher put in that spot: this watcher wins over it.
        lower = next((by_id[i] for i in watch.get("may_bench", []) if i in by_id and by_id[i]["slot"] == slot
                      and i != me["player_id"]), None)
        bench = None
        if out is not None and out["slot"] == slot and out["player_id"] != me["player_id"]:
            bench = out
        elif slot not in form.get("empty", []) and lower is not None:
            bench = lower
        if bench is not None and not bench["locked"]:
            return {me["player_id"]: slot, bench["player_id"]: "BN"}
        if bench is None and slot in form.get("empty", []):
            return {me["player_id"]: slot}
    return place_player(form, me["player_id"], prefer=None if slot == ANY_SLOT else slot,
                        protected=watch.get("protected", []), reserve=watch.get("reserve", []),
                        bumpable=watch.get("bumpable", []))


INACTIVE_SLOTS = {"BN", "IL", "IL+", "NA"}
OUT_STATUSES = {"O", "INJ", "SUSP", "NA", "IR", "IR+"}


def plays_today(p: dict) -> bool:
    """He has a game on the lineup's day (Yahoo's Opp column) and isn't marked out."""
    return bool(p.get("opponent")) and p.get("status") not in OUT_STATUSES


class NoSpot(ValueError):
    """No active spot the player can play is free (without benching someone who plays today): a watcher
    keeps watching and tries again at its next check."""


def place_player(form: dict, player_id: str, prefer: str | None = None, protected: list[str] | None = None,
                 reserve: list[str] | None = None, bumpable: list[str] | None = None) -> dict[str, str]:
    """Moves that put the player into an active spot he can play, as {player_id: slot}.

    Every unlocked active spot is open to a new arrangement: players with a game today (and those
    protected) must keep an active spot, but may move to another they can play; a player without a game
    today may be benched. Among the arrangements that fit, the fewest changes win (staying put is free,
    a move costs 1, benching a player without a game costs 3), then his preferred position.
    reserve: other players (on BN, waiting for their own watcher) to keep a spot open for, in priority
    order: as many of them as still fit, dropping the last first; nobody is moved for them now.
    bumpable: players lower-priority watchers put in today, best priority first: benched (even with a game) only
    when he fits no other way, the last (lowest priority) first.
    Raises NoSpot if he can't be fitted without benching a player who plays today.
    """
    by_id = {p["player_id"]: p for p in form["players"]}
    me = by_id[player_id]
    # Spots that can be rearranged, as (holder or None, slot): the unlocked active players' and the empty ones.
    spots = [(p["player_id"], p["slot"]) for p in form["players"]
             if p["slot"] not in INACTIVE_SLOTS and not p["locked"]]
    spots += [(None, s) for s in form.get("empty", []) if s not in INACTIVE_SLOTS]
    active = [p for p in form["players"] if p["slot"] not in INACTIVE_SLOTS and not p["locked"]
              and p["player_id"] != player_id]
    bump = set(bumpable or []) - set(protected or [])
    must = [p for p in active if (plays_today(p) and p["player_id"] not in bump) or p["player_id"] in (protected or [])]
    optional = {p["player_id"] for p in active} - {p["player_id"] for p in must}
    waiting = [by_id[i] for i in reserve or [] if i in by_id and i != player_id and by_id[i]["slot"] in INACTIVE_SLOTS
               and not by_id[i]["locked"]]

    def cost(p: dict, spot: tuple[str | None, str], virtual: bool) -> float:
        holder, slot = spot
        if virtual:  # a waiting player: prefer an empty spot, but any he can play will do
            return 0.0 if holder is None else 0.1
        c = 0.0 if holder == p["player_id"] else 1.0
        if p["player_id"] == player_id and prefer and slot != prefer:
            c += 0.25
        if holder in optional:
            c += 3.0  # that spot's player (no game today) goes to the bench
            if holder in bump and plays_today(by_id[holder]):
                # a lower-priority watcher's player with a game: only when nothing else fits, the lowest first
                c += 100.0 + 10.0 * (len(bumpable) - bumpable.index(holder))
        return c

    def solve(people: list[tuple[dict, bool]]) -> list[int] | None:
        """The cheapest spot (index into spots) per person, or None if they don't all fit."""
        memo: dict[tuple[int, int], tuple[float, list[int]] | None] = {}

        def go(i: int, used: int) -> tuple[float, list[int]] | None:
            if i == len(people):
                return 0.0, []
            if (i, used) not in memo:
                best = None
                p, virtual = people[i]
                for k, spot in enumerate(spots):
                    if used >> k & 1 or spot[1] not in (p.get("options") or []):
                        continue
                    rest = go(i + 1, used | 1 << k)
                    if rest is not None and (best is None or cost(p, spot, virtual) + rest[0] < best[0]):
                        best = (cost(p, spot, virtual) + rest[0], [k, *rest[1]])
                memo[(i, used)] = best
            return memo[(i, used)]

        found = go(0, 0)
        return None if found is None else found[1]

    # First without benching a lower-priority watcher's player who has a game (room kept for waiting players only
    # this way); only if he fits no other way may one go.
    bumped = [p for p in active if p["player_id"] in bump and plays_today(p) and p not in must]
    assign = None
    for base, tries in (([(me, False)] + [(p, False) for p in must + bumped], range(len(waiting), -1, -1)),
                        ([(me, False)] + [(p, False) for p in must], [0] if bumped else [])):
        for n in tries:  # keep room for as many waiting players as fit, by priority
            assign = solve(base + [(p, True) for p in waiting[:n]])
            if assign is not None:
                break
        if assign is not None:
            break
    if assign is None:
        eligible = ", ".join(s for s in me.get("options") or [] if s not in INACTIVE_SLOTS)
        raise NoSpot(f"no spot for {me['name']}: every spot he can play ({eligible}) is held by a player "
                         "with a game today or locked")
    moves = {}
    placed = {p["player_id"] for p, _ in base}
    for (p, _), k in zip(base, assign):
        if spots[k][1] != p["slot"] or p["player_id"] == player_id:
            moves[p["player_id"]] = spots[k][1]
        if spots[k][0] in optional and spots[k][0] not in placed:  # his spot was taken (no game, or bumped): to the bench
            moves[spots[k][0]] = "BN"
    return moves


def bench_out_moves(form: dict, only: list[str] | None = None) -> dict[str, str]:
    """Auto-bench: starters Yahoo marks Out who have a game that hasn't started yet go to BN.
    With ``only``, just those players (the ones seen turning Out)."""
    return {p["player_id"]: "BN" for p in form["players"]
            if p["slot"] not in INACTIVE_SLOTS and not p["locked"] and p.get("opponent")
            and p.get("status") in OUT_STATUSES and (only is None or p["player_id"] in only)}


IL_SLOTS = ("IL", "IL+")


def il_swap_moves(form: dict, only: list[str], back: list[str] | None = None) -> dict[str, str]:
    """Auto-bench's IL swap, step 2: each of ``only`` who is on BN and Out takes the IL spot of a healthy IL
    player with a game today still to start, who goes to BN (every player can go there). Pairs are made in
    roster order, each Out player into an IL spot his dropdown offers. ``back``: only these IL players
    (the one picked for the league); None = any."""
    back_ids = back
    outs = [p for p in form["players"] if p["player_id"] in only and p["slot"] == "BN" and not p["locked"]
            and p.get("status") in OUT_STATUSES]
    moves: dict[str, str] = {}
    for back in form["players"]:
        if back["slot"] not in IL_SLOTS or back["locked"] or not plays_today(back) or "BN" not in back["options"]:
            continue
        if back_ids is not None and back["player_id"] not in back_ids:
            continue
        out = next((p for p in outs if p["player_id"] not in moves and back["slot"] in p["options"]), None)
        if out is not None:
            moves[out["player_id"]] = back["slot"]
            moves[back["player_id"]] = "BN"
    return moves


@dataclass
class CrawlState:
    state: str = "idle"  # idle | running | done | failed
    message: str = ""
    pages_done: int = 0
    pages_total: int = 0
    started_at: float | None = None
    finished_at: float | None = None
    warnings: list[str] = field(default_factory=list)
    # Set when Yahoo pushes back (rate limit, server errors, failed downloads): the extension then
    # goes back to one page at a time with long pauses for the rest of the run.
    slow: bool = False


# Answers that mean "too fast" or a passing failure: the page is asked for again (once) and the run slows down.
_PUSHBACK = {0, 429, 999, 500, 502, 503, 504}


class Crawl:
    def __init__(self):
        self._lock = threading.Lock()
        self._queue: deque[Job] = deque()
        self._pending: dict[int, Job] = {}
        self._next_id = 1
        self._only_leagues: set[str] = set()
        self._history = True
        # Latest lineup form per (league_id, team_id), and every team page read
        # for a lineup per (league_id, team_id, date) with its Maximum Games
        # table. Forms hold the crumb, so they never leave the server whole.
        self.lineups: dict[tuple[str, str], dict] = {}
        self.day_reads: dict[tuple[str, str, str], dict] = {}
        # Outcome per league of the last lineup run: {state, message}.
        self.lineup_results: dict[str, dict] = {}
        # A backfill run per league: {start, end, name, stats, points, values, games (Yahoo date -> team -> n)}.
        self._backfill: dict[str, dict] = {}
        self.status = CrawlState()

    def _add(self, url: str, kind: str, **kw) -> None:
        self._queue.append(Job(self._next_id, url, kind, **kw))
        self._next_id += 1
        self.status.pages_total += 1

    def start(self, leagues: list[str] | None, history: bool, lineups: list[dict] | None = None,
              backfill: dict | None = None) -> Job | None:
        """Start a refresh, or with ``lineups`` a lineup run, or with ``backfill`` ({start, end}: snapshot
        days, either may be empty) a run that rebuilds the standings history of ``leagues`` from
        Yahoo's standings chart (store.save_backfill).

        Each lineup entry is {league_id, team_id, date?, moves?}: read that
        team's page for the date (today if none), and if ``moves``
        ({player_id: slot}) is non-empty, submit them and check Yahoo applied
        them. Each league gets its own result in lineup_results; one failing
        doesn't stop the others.
        """
        with self._lock:
            self._queue.clear()
            self._pending.clear()
            self._only_leagues = set(leagues or [])
            self._history = history
            self.lineup_results = {}
            self._backfill = {}
            if backfill is not None:
                self.status = CrawlState(state="running", message="Reading Yahoo's standings charts",
                                         started_at=time.time())
                for league_id in leagues or []:
                    league = store.load_league(league_id) or {}
                    if "head" in league.get("scoring_type", "").lower():
                        self.status.warnings.append(f"{league.get('name', league_id)}: head-to-head, no roto standings")
                        continue
                    self._backfill[league_id] = {"start": backfill.get("start") or "", "end": backfill.get("end") or "",
                                                 "name": league.get("name", league_id), "stats": {},
                                                 "points": {}, "values": {}, "games": {}}
                    self._add(yp.standings_chart_url(league_id), "chart", league_id=league_id, mode="p", stat="T")
            elif lineups:
                verb = "Changing" if any(lu.get("moves") for lu in lineups) else "Reading"
                self.status = CrawlState(state="running", message=f"{verb} {len(lineups)} lineup(s)",
                                         started_at=time.time())
                for lu in lineups:
                    self._add(yp.team_url(lu["league_id"], lu["team_id"], lu.get("date") or None), "lineup_read",
                              league_id=lu["league_id"], team_id=lu["team_id"], date=lu.get("date") or "",
                              moves=dict(lu.get("moves") or {}), watch=lu.get("watch"))
            else:
                self.status = CrawlState(state="running", message="Finding your leagues", started_at=time.time())
                self._add(yp.home_url(), "home")
            return self._take()

    def _take(self) -> Job | None:
        """The next page to download, or None: the run is over, or (with pages still out, since the
        extension downloads several at once) there's nothing to hand out until one comes back."""
        if self.status.state != "running":
            return None
        if self._pending and (not self._queue or self.status.slow):
            return None  # wait: those pages may queue more, and when slow only one is out at a time
        if not self._queue:
            self.status.state = "done"
            self.status.message = f"Refreshed {self.status.pages_done} pages"
            if self._backfill:
                self.status.message = " · ".join(self._save_backfill(lid, b) for lid, b in self._backfill.items())
            if self.lineup_results:
                results = self.lineup_results.values()
                self.status.message = " · ".join(r["message"] for r in results)
                if any(r["state"] == "failed" for r in results):
                    self.status.state = "failed"
            self.status.finished_at = time.time()
            return None
        job = self._queue.popleft()
        self._pending[job.id] = job
        return job

    def next(self) -> Job | None:
        """For an idle download slot in the extension: the next page, if there is one now."""
        with self._lock:
            return self._take()

    def submit(self, job_id: int, http_status: int, final_url: str, html: str, error: str = "") -> Job | None:
        """Record a downloaded page and return the next job, if any.

        Status 0 means no page: the lineup POST's redirect wasn't followed, or the fetch failed."""
        with self._lock:
            job = self._pending.pop(job_id, None)
            if job is None or self.status.state != "running":
                return None
            self.status.pages_done += 1
            if yp.is_login_page(final_url):
                self._fail("Yahoo asked for a login. Log in to Yahoo in Chrome, then refresh again.")
                return None
            if job.kind == "lineup_submit" and http_status != 200:
                # Yahoo may have saved it anyway (it redirects after saving): read the lineup back
                if error:
                    self.status.warnings.append(f"Sending the lineup: {error}")
                self._add(yp.team_url(job.league_id, job.team_id, job.date or None), "lineup_verify",
                          league_id=job.league_id, team_id=job.team_id, date=job.date, moves=job.moves,
                          watch=job.watch)
            elif http_status in _PUSHBACK and job.method == "GET" and job.tries == 0:
                if not self.status.slow:
                    self.status.slow = True
                    self.status.warnings.append(f"Yahoo answered {error or f'HTTP {http_status}'}: slowed down to one "
                                                "page at a time for the rest of this refresh")
                job.tries += 1
                self._queue.appendleft(job)  # once more, at the slow pace
                self.status.pages_done -= 1
            elif http_status != 200:
                self.status.warnings.append(f"{job.url}: {error or f'answered HTTP {http_status}'}")
            else:
                store.save_raw(_raw_name(job), html)
                if yp.is_signed_out(html):
                    if job.kind.startswith("lineup_"):
                        self._fail(_SIGNED_OUT)
                        return None
                    if _SIGNED_OUT not in self.status.warnings:
                        self.status.warnings.append(_SIGNED_OUT)
                try:
                    self._handle(job, html)
                except Exception as e:
                    if job.kind.startswith("lineup_"):  # a lineup change must never half-succeed quietly
                        self._lineup_result(job, "failed", f"stopped: {e}")
                    else:  # keep going; one bad page shouldn't stop the rest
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
        elif job.kind == "matchup":
            self._on_matchup(job, html)
        elif job.kind == "lineup_read":
            self._on_lineup_read(job, html)
        elif job.kind in ("lineup_submit", "lineup_verify"):
            self._on_lineup_result(job, html)
        elif job.kind == "chart":
            self._on_chart(job, html)
        elif job.kind == "day_games":
            self._backfill[job.league_id]["games"].setdefault(job.date, {})[job.team_id] = yp.parse_day_games(html)
        elif job.kind == "teamlog":
            stattracker.save_teamlog(job.league_id, job.team_id, html)

    def _on_chart(self, job: Job, text: str) -> None:
        b = self._backfill[job.league_id]
        parsed = yp.parse_standings_chart(text)
        if not job.headers:  # the page itself: total points, and the league's categories
            b["stats"] = {sid: yp.STAT_HEADERS.get(label, label) for sid, label in parsed["stats"].items() if sid != "T"}
            b["points"]["Total"] = parsed["days"]
            if not b["stats"]:
                raise ValueError("the chart page lists no categories")
            for sid in b["stats"]:
                for mode in ("p", "s"):
                    self._add(yp.standings_chart_url(job.league_id, mode, sid), "chart", league_id=job.league_id,
                              mode=mode, stat=sid, headers=yp.CHART_AJAX_HEADERS)
            self._queue_day_games(job.league_id, b, sorted(parsed["days"]))
            return
        b["points" if job.mode == "p" else "values"][b["stats"][job.stat]] = parsed["days"]

    def _queue_day_games(self, league_id: str, b: dict, chart_days: list[str]) -> None:
        """Games played isn't in the chart: count it from each team's page for each day needed.

        A snapshot day S holds games through Yahoo date S-1. Counted back from the first real snapshot
        A after the filled days, GP(S) = GP(A) - games on Yahoo dates S .. A-1; with no such snapshot,
        counted up from the first chart day. Yahoo date A is read too when snapshot A+1 exists, to
        check the count against the two real snapshots. Days already counted are kept (store.load_day_games).
        """
        history = store.load_standings_history(league_id)
        real = sorted(d for d, snap in history.items() if not snap.get("backfill")
                      and all(t["stats"].get("GP") not in (None, "") for t in snap["teams"].values()))
        fill = [d for d in map(yp.chart_day_to_snapshot_day, chart_days)
                if (not b["start"] or d >= b["start"]) and (not b["end"] or d <= b["end"])
                and not (history.get(d) and not history[d].get("backfill"))]
        if not fill:
            return
        anchor = next((d for d in real if d > fill[-1]), None)
        day = lambda d, n: (date.fromisoformat(d) + timedelta(days=n)).isoformat()  # noqa: E731
        if anchor:
            first, last = fill[0], day(anchor, -1)
            if day(anchor, 1) in real:
                last = anchor
        else:
            first, last = chart_days[0], day(fill[-1], -1)
        b.update(anchor=anchor, first_counted=first)
        known = store.load_day_games(league_id)
        b["games"] = {d: dict(v) for d, v in known.items()}
        league = store.load_league(league_id) or {}
        team_ids = sorted(league.get("teams", {}), key=int)
        d = first
        while d <= last:
            for tid in team_ids:
                if tid not in known.get(d, {}):
                    self._add(yp.team_url(league_id, tid, d), "day_games", league_id=league_id, team_id=tid, date=d)
            d = day(d, 1)

    def _save_backfill(self, league_id: str, b: dict) -> str:
        """Turn a league's charts into daily snapshots and file them; returns the outcome in a few words."""
        league = store.load_league(league_id) or {}
        ids = {html.unescape(t.get("name", "")): tid for tid, t in league.get("teams", {}).items()}
        if b["games"]:
            store.save_day_games(league_id, b["games"])
        gp = self._backfill_gp(league_id, b)
        if gp is None:
            return f"{b['name']}: nothing filled (see the warning)"
        days: dict[str, dict] = {}
        unknown: set[str] = set()
        for day, totals in b["points"].get("Total", {}).items():
            teams = {}
            for name, total in totals.items():
                tid = ids.get(name)
                if tid is None:
                    unknown.add(name)
                    continue
                stats = {cat: values[day][name] for cat, values in b["values"].items() if name in values.get(day, {})}
                games = gp.get(yp.chart_day_to_snapshot_day(day), {}).get(tid)
                if games is not None:
                    stats = {"GP": str(games), **stats}
                points = {cat: float(p[day][name]) for cat, p in b["points"].items()
                          if cat != "Total" and p.get(day, {}).get(name) not in (None, "")}
                teams[tid] = {"name": name, "stats": stats, "points": {"Total": float(total), **points}}
            if teams:
                days[yp.chart_day_to_snapshot_day(day)] = teams
        if unknown:
            self.status.warnings.append(f"{b['name']}: teams not in the league as last read, left out: "
                                        f"{', '.join(sorted(unknown))} (refresh from Yahoo first)")
        missing = [cat for cat in b["stats"].values() if cat not in b["points"] or cat not in b["values"]]
        if missing:
            self.status.warnings.append(f"{b['name']}: no chart for {', '.join(missing)}")
        written = store.save_backfill(league_id, days, b["start"] or None, b["end"] or None)
        no_gp = sum(1 for d in written if any("GP" not in t["stats"] for t in days[d].values()))
        note = f" ({no_gp} without games played: Yahoo's own points there)" if no_gp else ""
        return f"{b['name']}: filled {len(written)} day(s){note}"

    def _backfill_gp(self, league_id: str, b: dict) -> dict[str, dict[str, int]] | None:
        """{snapshot day: {team_id: GP}} from the counted days (see _queue_day_games); None (with a
        warning) when the count disagrees with the real standings, so nothing wrong gets filled."""
        if "first_counted" not in b:
            return {}
        games, anchor = b["games"], b.get("anchor")
        history = store.load_standings_history(league_id)
        gp: dict[str, dict[str, int]] = {}
        day = lambda d, n: (date.fromisoformat(d) + timedelta(days=n)).isoformat()  # noqa: E731
        if anchor:
            base = {tid: int(float(t["stats"]["GP"].replace(",", ""))) for tid, t in history[anchor]["teams"].items()}
            after = day(anchor, 1)
            if anchor in games and after in history and not history[after].get("backfill"):
                wrong = []
                for tid, n in games[anchor].items():
                    real = int(float(history[after]["teams"].get(tid, {}).get("stats", {}).get("GP", "-1").replace(",", "")))
                    if real - base.get(tid, 0) != n:
                        wrong.append(f"team {tid} counted {n}, standings {real - base.get(tid, 0)}")
                if wrong:
                    self.status.warnings.append(f"{b['name']}: games counted on {anchor} disagree with the standings "
                                                f"({'; '.join(wrong)}), so nothing was filled")
                    return None
            running = dict(base)
            d = anchor
            while d > b["first_counted"]:
                d = day(d, -1)  # Yahoo date d moves snapshot d+1 back to snapshot d
                if d not in games or any(tid not in games[d] for tid in running):
                    break
                running = {tid: n - games[d][tid] for tid, n in running.items()}
                if min(running.values()) < 0:
                    self.status.warnings.append(f"{b['name']}: games played came out negative before {d}, "
                                                "so nothing was filled")
                    return None
                gp[d] = dict(running)
        else:
            running: dict[str, int] = {}
            d = b["first_counted"]
            while d in games:
                running = {tid: running.get(tid, 0) + n for tid, n in games[d].items()}
                gp[day(d, 1)] = dict(running)
                d = day(d, 1)
        return gp

    def _lineup_result(self, job: Job, state: str, message: str) -> None:
        league = store.load_league(job.league_id) or {}
        name = league.get("name", job.league_id)
        self.lineup_results[job.league_id] = {"state": state, "message": f"{name}: {message}"}

    def _on_lineup_read(self, job: Job, html: str) -> None:
        form = yp.parse_lineup_form(html)
        if form is None:
            past = job.date and job.date < datetime.now(ET).date().isoformat()
            self._lineup_result(job, "failed", f"{job.date} is over (New York time): Yahoo only lets a lineup be set for "
                                               "today or later" if past else "no lineup form on the team page (Yahoo only "
                                               "shows one on your own team); see data/raw/lineup_read_*.html")
            return
        self.lineups[(job.league_id, job.team_id)] = form
        self.day_reads[(job.league_id, job.team_id, form["date"])] = {
            "form": form, "max_games": yp.parse_max_games(html),
        }
        if job.watch and job.watch.get("bench_out"):
            job.moves = bench_out_moves(form, job.watch.get("only") or [])
            if not job.moves and job.watch.get("il_swap"):  # nobody to bench (e.g. he was on BN): on to the swap
                self._il_step(job, form)
                return
            if not job.moves:
                self._lineup_result(job, "read", "nobody to bench any more (status changed back, or moved already)")
                return
        elif job.watch:
            try:
                job.moves = watch_moves(form, job.watch)
            except NoSpot as e:
                self._lineup_result(job, "no_spot", f"nothing sent to Yahoo: {e}")
                return
            except ValueError as e:
                self._lineup_result(job, "failed", f"nothing sent to Yahoo: {e}")
                return
            if not job.moves and job.watch.get("wait_if_active"):  # an "any open spot" pick: in for now, keeps watching
                self._lineup_result(job, "no_spot", "nothing sent to Yahoo: he's in an active spot already")
                return
            if not job.moves:
                self._lineup_result(job, "changed", "the player was already in that slot")
                return
        if not job.moves:
            self._lineup_result(job, "read", f"read lineup for {form['date']}")
            return
        self._submit(job, form, job.moves, job.watch)

    def _submit(self, job: Job, form: dict, moves: dict[str, str], watch: dict | None) -> None:
        try:
            body = yp.lineup_body(form, moves)
        except ValueError as e:
            self._lineup_result(job, "failed", _with_notes(watch, f"nothing sent to Yahoo: {e}"))
            return
        self.status.message = "Sending lineups to Yahoo"
        self._add(yp.lineup_edit_url(form["action"]), "lineup_submit", league_id=job.league_id,
                  team_id=job.team_id, date=form["date"], method="POST",
                  body=urlencode([tuple(f) for f in body]), moves=moves, watch=watch)

    def _il_step(self, job: Job, form: dict) -> None:
        """Auto-bench's IL swap, one step at a time on the lineup as Yahoo last showed it (each step is
        sent and checked before the next): after benching (step 1) the Out player swaps with a healthy IL
        player (step 2: Yahoo only takes him into IL if the one leaving goes where he's allowed, and BN
        always is); then each player who left IL goes into an active spot (step 3, like "any open spot")."""
        w = job.watch
        notes = list(w.get("notes", []))
        if w.get("step", "bench") == "bench":
            moves = il_swap_moves(form, w.get("only") or [], w.get("il_back"))
            if not moves:
                notes.append(f"{w['il_back_name']} isn't in IL healthy with a game still to start: no swap" if w.get("il_back")
                             else "no healthy IL player with a game still to start to swap in")
                self._il_finish(job, w, notes)
                return
            nxt = {**w, "step": "swap", "placing": [pid for pid, slot in moves.items() if slot == "BN"]}
        else:
            placing = list(w.get("placing", []))
            moves = {}
            while placing and not moves:
                pid = placing.pop(0)
                try:
                    moves = place_player(form, pid)
                except NoSpot as e:
                    notes.append(f"{e}; he stays on BN")
            if not moves:
                self._il_finish(job, w, notes)
                return
            nxt = {**w, "step": "place", "placing": placing}
        self._submit(job, form, moves, {**nxt, "notes": notes})

    def _il_finish(self, job: Job, w: dict, notes: list[str]) -> None:
        if w.get("changed"):
            self._lineup_result(job, "changed", " · ".join(notes))
        else:
            self._lineup_result(job, "read", " · ".join(["nobody to bench any more", *notes]))

    def _on_lineup_result(self, job: Job, html: str) -> None:
        form = yp.parse_lineup_form(html)
        if form is None:
            if job.kind == "lineup_verify":
                self._lineup_result(job, "failed", _with_notes(job.watch, "sent, but couldn't read the lineup back "
                                                                          "to check it; look at your team on Yahoo"))
            else:  # Yahoo answered with some other page; read the team page to check
                self._add(yp.team_url(job.league_id, job.team_id, job.date or None), "lineup_verify",
                          league_id=job.league_id, team_id=job.team_id, date=job.date, moves=job.moves,
                          watch=job.watch)
            return
        self.lineups[(job.league_id, job.team_id)] = form
        self.day_reads[(job.league_id, job.team_id, form["date"])] = {
            "form": form, "max_games": yp.parse_max_games(html),
        }
        slots = {p["player_id"]: (p["name"], p["slot"]) for p in form["players"]}
        wrong = [f"{slots.get(pid, (pid, '?'))[0]} is in {slots.get(pid, (pid, '?'))[1]}, not {slot}"
                 for pid, slot in job.moves.items() if slots.get(pid, ("", ""))[1] != slot]
        if wrong:
            self._lineup_result(job, "failed", _with_notes(job.watch, "Yahoo didn't apply the change: " + "; ".join(wrong)
                                + " (see data/raw/lineup_*.html)"))
        elif job.watch and job.watch.get("il_swap"):  # auto-bench with the IL swap: on to its next step
            moved = ", ".join(f"{slots[pid][0]} → {slot}" for pid, slot in job.moves.items())
            done = {**job.watch, "changed": True, "notes": [*job.watch.get("notes", []), f"{form['date']}: {moved}"]}
            self._il_step(replace(job, watch=done), form)
        else:
            moved = ", ".join(f"{slots[pid][0]} → {slot}" for pid, slot in job.moves.items())
            self._lineup_result(job, "changed", f"lineup changed for {form['date']}: {moved}")

    def _on_matchup(self, job: Job, html: str) -> None:
        league = store.load_league(job.league_id)
        matchup = league.get("matchup", {})
        parsed = yp.parse_matchup(html, job.league_id, matchup.get("team_ids", []), int(SEASON_START[:4]))
        matchup["dates"] = parsed["dates"]
        matchup["stats"] = parsed["stats"]
        if not parsed["dates"]:
            league["warnings"].append("Matchup page: the week's dates weren't found")
        if len(parsed["stats"]) < 2:
            league["warnings"].append("Matchup page: the two teams' stats weren't found")
        league["matchup"] = matchup
        store.save_league(league)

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
        h2h = "head" in league["scoring_type"].lower()
        for key in ("roster_positions",) if h2h else ("max_games_played", "roster_positions"):
            if key not in settings:
                league["warnings"].append(f"Settings page: '{key}' not found")
        store.save_league(league)
        if h2h:
            # My team page links to this week's matchup: _on_team then queues the matchup page. Every other
            # team's page is read too, so all rosters are current (the Rare free agents tab needs them).
            self._add(yp.team_url(job.league_id, league["my_team_id"]), "team",
                      league_id=job.league_id, team_id=league["my_team_id"])
            for team_id in range(1, (settings.get("num_teams") or 0) + 1):
                if str(team_id) != league["my_team_id"]:
                    self._add(yp.team_url(job.league_id, str(team_id)), "team", league_id=job.league_id, team_id=str(team_id))
            return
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
        league["team_points"] = parsed["points"]
        store.save_league(league)
        store.save_standings_snapshot(league)  # the Trends tab's history
        if "head" not in league.get("scoring_type", "").lower():
            # The Stats tracker's starting point: each team's log, once a day before the first game.
            for team_id in stattracker.wants_teamlogs(job.league_id):
                self._add(yp.teamlog_url(job.league_id, team_id), "teamlog", league_id=job.league_id, team_id=team_id)

    def _on_team(self, job: Job, html: str) -> None:
        league = store.load_league(job.league_id)
        roster = yp.parse_roster(html)
        if not roster:
            league["warnings"].append(f"Team {job.team_id}: no players found")
        for team_id, name in yp.parse_team_names(html, job.league_id).items():
            league["teams"].setdefault(team_id, {}).setdefault("name", name)
        team = league["teams"].setdefault(job.team_id, {})
        if own_name := yp.parse_team_page_name(html, league.get("name", "")):
            team["name"] = own_name
        team.setdefault("name", f"Team {job.team_id}")
        team["roster"] = roster
        team["read_at"] = datetime.now(ET).isoformat(timespec="seconds")
        h2h = "head" in league.get("scoring_type", "").lower()
        if h2h and job.team_id == league.get("my_team_id"):
            link = yp.parse_matchup_link(html, job.league_id)
            if link is None:
                league["warnings"].append("My team page has no matchup link")
            else:
                mine = job.team_id
                opponent = link["mid2"] if link["mid1"] == mine else link["mid1"]
                league["matchup"] = {"week": link["week"], "team_ids": [mine, opponent]}
                store.save_league(league)
                self._add(yp.matchup_url(job.league_id, link["week"], link["mid1"], link["mid2"]), "matchup",
                          league_id=job.league_id)
                if not league.get("settings", {}).get("num_teams"):  # otherwise every team is queued already
                    self._add(yp.team_url(job.league_id, opponent), "team", league_id=job.league_id, team_id=opponent)
        league["fetched_at"] = datetime.now(ET).isoformat(timespec="seconds")
        store.save_league(league)
        if self._history and not h2h and job.team_id == league.get("my_team_id"):
            for d in _missing_lineup_dates(job.league_id, job.team_id):
                self._add(yp.team_url(job.league_id, job.team_id, d), "lineup",
                          league_id=job.league_id, team_id=job.team_id, date=d)


def _with_notes(watch: dict | None, message: str) -> str:
    """A lineup result's message after the steps already made (auto-bench's IL swap)."""
    return " · ".join([*(watch or {}).get("notes", []), message])


def _missing_lineup_dates(league_id: str, team_id: str) -> list[str]:
    """Past days of this season whose lineup hasn't been saved yet."""
    start = date.fromisoformat(SEASON_START)
    yesterday = datetime.now(ET).date() - timedelta(days=1)
    days = (start + timedelta(n) for n in range((yesterday - start).days + 1))
    return [d.isoformat() for d in days if store.load_lineup(league_id, team_id, d.isoformat()) is None]


def _raw_name(job: Job) -> str:
    parts = [job.kind, job.league_id, job.team_id, job.mode + job.stat]
    return "_".join(p for p in parts if p)


crawl = Crawl()
