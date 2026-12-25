"""Stats tracker tab: one roto league's live standings (totals and per game) and each category's change.

Starting point: each team's season totals from before the day's first tip-off, from its team log
(/teamlog's Totals row: the standings' numbers, with makes and attempts), read before the first game: by
the league refresh when it saves the day's standings (crawl.py), or by the tab's updates.

Yahoo counts the night's games only around 4:30am ET, so a log read after the day turns (3am) may not
have them yet. Each log is checked against last night's line from the team's page (team?date=<yesterday>,
final by then) and the team's games at the start of yesterday (the tracker's own start for yesterday, or
else yesterday's standings snapshot):
- GP = yesterday's start + last night's games: the log has them; it is the start.
- GP = yesterday's start: Yahoo hasn't counted last night yet; the start is the log + last night's line,
  and the log is read again (every LOG_RETRY_S) until Yahoo has them.
- anything else: an error (no estimates). Without a log read today, yesterday's start + last night's line.

On top of it, each team's line for the day from its Yahoo team page (team?date=<day>, live while games
are on; downloaded by the extension): Yahoo's "Starting Lineup Totals" row, and as games played the
players in an active spot whose line isn't all zeros. The day turns at 3am ET, like the snapshots, so
late games count toward the day they started on.
"""

import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from ftna import store, yahoo_pages as yp
from ftna.config import DATA_DIR

SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={}"
ET = ZoneInfo("America/New_York")
FETCH_RETRY_S = 90  # hand a download out again if no answer came back by then
INACTIVE = {"BN", "IL", "IL+", "NA"}
CATEGORIES = ["FG%", "FT%", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"]
LOWER_IS_BETTER = {"TO"}
COUNTS = ["GP", *yp.DAY_LINE[1:]]  # FGM, FGA, FTM, FTA, 3PTM, ... (MIN only tells who played)
LOGS_DIR = DATA_DIR / "stattracker_base"  # <league>.json: {"logs" | "lines" | "starts": {day: {team_id: {"at", "line", ...}}}}
KEEP_DAYS = 7
LOG_RETRY_S = 600  # read the team logs again this often while Yahoo hasn't counted last night's games
CHAIN_DAYS = 5  # how many days back a start is worked out from older ones when a day had no log read in time

_lock = threading.RLock()
_pending: dict[str, tuple[float, str]] = {}  # fetch id -> (when handed out, 0 = waiting for the poll; url)
_live: dict[str, dict] = {}  # league_id -> {"day", "teams": {team_id: today's line}, "errors": {key: message}}
_boards: dict[str, tuple[float, list[dict]]] = {}  # day -> (looked up at, ESPN scoreboard events)
_logs_asked: dict[str, float] = {}  # league_id -> when its team logs were last asked for


# --- downloads (through the extension) ----------------------------------------------

def refresh(league_id: str, direct: bool = False) -> list[dict]:
    """Queue downloads of the league's team pages for today, last night's pages still missing, and (before
    the first game) the team logs today's start still needs. With ``direct`` the app page hands them to the
    extension itself: they're returned and marked as sent; otherwise the extension's next poll picks them up."""
    league = store.load_league(league_id) or {}
    day = _day()
    prev = _prev(day)
    items = {f"st-{league_id}-{tid}": yp.team_url(league_id, tid, day) for tid in league.get("teams") or {}}
    items.update({f"st-{league_id}-y{past}_{tid}": yp.team_url(league_id, tid, past) for past, tid in _lines_wanted(league_id)})
    with _lock:
        logs = wants_teamlogs(league_id)
        have = _load(league_id)["logs"].get(day, {})
        # A log never read today is asked for at once; the rest (waiting for Yahoo) every LOG_RETRY_S.
        if any(t in have for t in logs) and time.time() - _logs_asked.get(league_id, 0) < LOG_RETRY_S:
            logs = [t for t in logs if t not in have]
        if logs:
            _logs_asked[league_id] = time.time()
    items.update({f"st-{league_id}-log{tid}": yp.teamlog_url(league_id, tid) for tid in logs})
    with _lock:
        for fid, url in items.items():
            if fid not in _pending or direct:
                _pending[fid] = (0, url)
        return _take(set(items)) if direct else []


def _take(ids: set[str] | None = None) -> list[dict]:
    out = []
    for fid, (sent, url) in _pending.items():
        if (ids is None or fid in ids) and time.time() - sent > FETCH_RETRY_S:
            _pending[fid] = (time.time(), url)
            out.append({"id": fid, "url": url})
    return out


def poll_fetches() -> list[dict]:
    with _lock:
        return _take()


def page(key: str, http_status: int, html: str, error: str = "") -> None:
    """A downloaded page (from /api/watch/page); key is "<league>-<team id>" (today's team page),
    "<league>-log<team id>" (team log) or "<league>-y<day>_<team id>" (that past day's team page)."""
    league_id, _, what = key.partition("-")
    day = _day()
    with _lock:
        _pending.pop(f"st-{key}", None)
        live = _live.get(league_id)
        if live is None or live["day"] != day:
            live = _live[league_id] = {"day": day, "teams": {}, "errors": {}}
        live["errors"].pop(what, None)
        if http_status != 200 or not html:
            live["errors"][what] = f"Yahoo download failed: {error or f'HTTP {http_status}'}"
            return
        if "</html>" not in html[-5000:].lower():
            live["errors"][what] = "Yahoo stopped sending the page partway; it's asked for again at the next update"
            return
        if yp.is_signed_out(html):
            live["errors"][what] = "Yahoo sent the page logged out: log in to Yahoo in the extension's Chrome profile"
            return
    store.save_raw(f"stattracker_{league_id}_{what}", html)
    if what.startswith("log"):
        try:
            save_teamlog(league_id, what[3:], html)
        except ValueError as e:
            with _lock:
                live["errors"][what] = f"Team log: {e}"
        return
    try:
        line, played = _team_line(html)
        games = _games([p for p in yp.parse_team_day(html)["players"]
                        if p["slot"] not in INACTIVE and any(p["line"].values())])
    except ValueError as e:
        with _lock:
            live["errors"][what] = f"Team page: {e}"
        return
    if what.startswith("y"):
        past, _, tid = what[1:].partition("_")
        if missing := _not_filled_in(html):
            with _lock:
                live["errors"][what] = (f"Yahoo's {past} page doesn't have {', '.join(missing)}'s stats yet although the "
                                        "game is over; it's asked for again at the next update")
            return
        _remember("lines", league_id, past, tid, line)
        return
    with _lock:
        # GP is worked out again from the games' clocks whenever the tables are (tables: _live_gp).
        live["teams"][what] = {"line": line, "played": played, "games": games, "fetched": time.time()}


OUT_MARKS = {"O", "INJ", "SUSP", "NA"}  # a player so marked can have no line in a finished game (he didn't play)


def _not_filled_in(html: str) -> list[str]:
    """A past day's page Yahoo hasn't filled in yet: active players whose game shows a final score but who have no
    line at all ("-", not 0) without being marked out. Yahoo has sent such a page hours after the games, which read
    as 0 games played; their names, else []."""
    return [p["name"] for p in yp.parse_team_day(html)["players"]
            if p["slot"] not in INACTIVE and p["final"] and p["blank"] and p["status"] not in OUT_MARKS]


def _team_line(html: str, shares: dict[str, float] | None = None) -> tuple[dict, list[str]]:
    """A team page's line for its day ({"GP", *DAY_LINE}): Yahoo's totals row (else the active players'
    lines added up), GP = players in an active spot whose line isn't all zeros (also returned, by name).
    shares (today's live page: game_shares): each of them counts as the share of his game played so far
    (12 minutes gone = 0.25, 48 or over = 1), so GP grows with the games instead of a whole game at his first
    second; a game over on Yahoo's page, or a team ESPN doesn't know, counts 1."""
    parsed = yp.parse_team_day(html)
    active = [p for p in parsed["players"] if p["slot"] not in INACTIVE]
    playing = [p for p in active if any(p["line"].values())]
    line = parsed["totals"] or {k: sum(p["line"][k] for p in active) for k in yp.DAY_LINE}
    if shares is None:
        return {**line, "GP": len(playing)}, [p["name"] for p in playing]
    return {**line, "GP": _live_gp(_games(playing), shares)}, [p["name"] for p in playing]


def _games(playing: list[dict]) -> list[list]:
    """[nba_team, over on Yahoo's page] per player with a line today, for _live_gp."""
    return [[p["nba_team"], p["final"]] for p in playing]


def _live_gp(games: list[list], shares: dict[str, float] | None) -> float:
    """Games played today, each player's as the share of his game gone (see _team_line); ESPN down: whole games."""
    return round(sum(1.0 if final or shares is None else shares.get(team, 1.0) for team, final in games), 4)


# --- the starting point -----------------------------------------------------------------

def _day() -> str:
    """The game day (ET), turning at 3am like the standings snapshots."""
    return (datetime.now(ET) - timedelta(hours=3)).date().isoformat()


def _board(day: str, max_age: float = 600) -> list[dict] | None:
    """ESPN's scoreboard events for the day (cached max_age seconds; the last answer, else None, when ESPN fails)."""
    hit = _boards.get(day)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    try:
        events = requests.get(SCOREBOARD_URL.format(day.replace("-", "")), timeout=15).json().get("events", [])
    except (requests.RequestException, ValueError):
        return hit[1] if hit else None
    _boards[day] = (time.time(), events)
    return events


def _first_tip(day: str) -> datetime | None:
    try:
        starts = [datetime.fromisoformat(e["date"].replace("Z", "+00:00")) for e in _board(day) or []]
    except (KeyError, ValueError):
        return None
    return min(starts) if starts else None


def _cup_final(event: dict) -> bool:
    comp = (event.get("competitions") or [{}])[0]
    return (comp.get("type") or {}).get("abbreviation") == "CC" or any(
        "cup championship" in (n.get("headline") or "").lower() for n in comp.get("notes") or [])


def _uncounted(day: str) -> bool:
    """Whether the day's games don't count in Yahoo's season stats: the NBA Cup Championship (played alone on its
    day; Yahoo's team page shows its lines, its team logs leave them out). False when ESPN can't tell."""
    events = _board(day)
    return bool(events) and all(_cup_final(e) for e in events)


_ESPN_TO_YAHOO = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}
GAME_MIN = 48  # a game's regulation minutes: a full game played


def _game_share(event: dict) -> float:
    """How much of a game is played: 0 before tip-off, minutes of game clock gone / 48 while on (overtime = 1), 1 once over."""
    status = event.get("status") or {}
    state = (status.get("type") or {}).get("state")
    if state == "post":
        return 1.0
    if state != "in":
        return 0.0
    period = int(status.get("period") or 1)
    if period > 4:
        return 1.0
    left = float(status.get("clock") or 0) / 60  # minutes left in the quarter
    return min(1.0, max(0.0, ((period - 1) * 12 + 12 - left) / GAME_MIN))


def game_shares(day: str) -> dict[str, float] | None:
    """{Yahoo team abbreviation: share of its game played} for the day's games (ESPN, a minute old at most),
    None when ESPN can't be reached."""
    events = _board(day, max_age=60)
    if events is None:
        return None
    out = {}
    for e in events:
        for c in (e.get("competitions") or [{}])[0].get("competitors") or []:
            abbr = (c.get("team") or {}).get("abbreviation", "")
            out[_ESPN_TO_YAHOO.get(abbr, abbr)] = _game_share(e)
    return out


def _tip_or_noon(day: str) -> datetime:
    return _first_tip(day) or datetime.fromisoformat(f"{day}T12:00").replace(tzinfo=ET)


def _started(day: str) -> bool:
    return datetime.now(ET) >= _tip_or_noon(day)


def _prev(day: str) -> str:
    return (datetime.fromisoformat(day) - timedelta(days=1)).date().isoformat()


def _logs_path(league_id: str) -> Path:
    return LOGS_DIR / f"{league_id}.json"


def _load(league_id: str) -> dict[str, dict]:
    """{"logs": team logs read before a day's first game, "lines": a day's final line per team (its team
    page, read the next day), "starts": each day's starting point}, each {day: {team_id: {"at", "line", ...}}}."""
    try:
        saved = json.loads(_logs_path(league_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if "day" in saved:  # the earlier one-day file: just that day's logs
        saved = {"logs": {saved["day"]: saved.get("teams", {})}}
    return {k: saved.get(k, {}) for k in ("logs", "lines", "starts")}


def _remember(kind: str, league_id: str, day: str, team_id: str, line: dict, **extra) -> None:
    with _lock:
        saved = _load(league_id)
        saved[kind].setdefault(day, {})[team_id] = {"at": datetime.now(ET).isoformat(timespec="seconds"),
                                                     "line": line, **extra}
        _write(league_id, saved)


def _write(league_id: str, saved: dict[str, dict]) -> None:
    keep = sorted({d for part in saved.values() for d in part})[-KEEP_DAYS:]
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    _logs_path(league_id).write_text(json.dumps({k: {d: v for d, v in part.items() if d in keep}
                                                 for k, part in saved.items()}), encoding="utf-8")


def teamlogs(league_id: str, day: str) -> dict[str, dict]:
    """{team_id: {"at", "line"}}: the team logs read on the day before its first game."""
    return _load(league_id)["logs"].get(day, {})


def latest_logs(league_id: str, team_ids: list[str]) -> tuple[str, dict[str, dict]]:
    """(day, {team_id: season totals line}) from the latest day that has every one of team_ids' team logs.
    Raises ValueError when no saved day has them all."""
    for day, logs in sorted(_load(league_id)["logs"].items(), reverse=True):
        if all(t in logs for t in team_ids):
            return day, {t: logs[t]["line"] for t in team_ids}
    raise ValueError("No saved day has every team's season log yet (read before the day's first game by "
                     "Refresh from Yahoo or the Stats tracker tab; roto leagues only)")


def wants_teamlogs(league_id: str) -> list[str]:
    """Before the day's first game: the teams whose start doesn't come from a team log with last night's
    games in it yet (else [])."""
    day = _day()
    if _started(day):
        return []
    league = store.load_league(league_id) or {}
    starts, _ = _starts(league, day) if league else ({}, [])
    return [tid for tid in league.get("teams") or {} if (starts.get(tid) or {}).get("source") != "log"]


def wants_lines(league_id: str) -> list[str]:
    """The teams whose final line for yesterday (their team page) isn't saved yet."""
    prev = _prev(_day())
    return [tid for day, tid in _lines_wanted(league_id) if day == prev]


def _lines_wanted(league_id: str) -> list[tuple[str, str]]:
    """(day, team_id) of the past days' final lines today's start still needs: last night's, and, for a team with
    no log read today and no start saved for yesterday, the ones before it that its chain of starts goes back
    through (_starts), up to the first day with a log or a saved start (at most CHAIN_DAYS back)."""
    saved = _load(league_id)
    oldest = min((d for part in saved.values() for d in part), default="9999")  # none saved: only last night's
    out = []
    for tid in (store.load_league(league_id) or {}).get("teams") or {}:
        day = _day()
        for _ in range(CHAIN_DAYS + 1):
            prev = _prev(day)
            if tid not in saved["lines"].get(prev, {}):
                out.append((prev, tid))
            if tid in saved["logs"].get(day, {}) or tid in saved["starts"].get(prev, {}) or prev <= oldest:  # nothing older saved
                break
            day = prev
    return out


def save_teamlog(league_id: str, team_id: str, html: str) -> None:
    """Keep a team log's totals for the day, if no game has started yet (after that they already hold
    some of the day). Raises ValueError if the page has no Totals row."""
    line = yp.parse_teamlog(html)
    day = _day()
    if not _started(day):
        _remember("logs", league_id, day, team_id, line)


def _plus(a: dict, b: dict) -> dict:
    return {k: a.get(k, 0) + b.get(k, 0) for k in COUNTS}


def _snapshot_gp(league_id: str, day: str) -> dict[str, int]:
    """Each team's GP in the day's standings snapshot (a morning read: the games before that day)."""
    snap = store.load_standings_history(league_id).get(day) or {}
    if snap.get("backfill"):
        return {}
    out = {}
    for tid, t in (snap.get("teams") or {}).items():
        gp = str(t.get("stats", {}).get("GP", "")).replace(",", "")
        if gp.isdigit():
            out[tid] = int(gp)
    return out


def _starts(league: dict, day: str, depth: int = 0) -> tuple[dict[str, dict], dict[str, str]]:
    """Each team's start for the day: ({team_id: {"at", "line", "source"}}, {team_id: why it has none}).
    source "log": the day's team log; "log+last": the log, which Yahoo hadn't updated yet, + last night's
    line; "chain": yesterday's start + last night's line (no log read today). Saved as the day's starts.
    Yesterday's start, if it wasn't saved (the tab wasn't used then), is worked out the same way first, going
    back up to CHAIN_DAYS days (e.g. Christmas: an early tip-off after a day without games)."""
    league_id = league["league_id"]
    prev = _prev(day)
    earlier: dict[str, str] = {}  # team_id -> why yesterday's start couldn't be worked out
    with _lock:
        saved = _load(league_id)
        oldest = min((d for part in saved.values() for d in part), default="9999")  # none saved: nothing to go back to
        if depth < CHAIN_DAYS and prev > oldest and any(
                tid not in saved["logs"].get(day, {}) and tid not in saved["starts"].get(prev, {})
                for tid in league.get("teams") or {}):
            _, earlier = _starts(league, prev, depth + 1)  # saves yesterday's starts it can work out
        saved = _load(league_id)
        logs, lasts = saved["logs"].get(day, {}), saved["lines"].get(prev, {})
        if _uncounted(prev):  # last night's games don't count: nothing to add, nothing to wait for
            lasts = {tid: {"at": f"{day}T03:00:00-05:00", "line": dict.fromkeys(COUNTS, 0)} for tid in league.get("teams") or {}}
        before = {tid: s["line"]["GP"] for tid, s in saved["starts"].get(prev, {}).items()}
        snap = _snapshot_gp(league_id, prev)
        starts, problems = {}, {}
        for tid in league.get("teams") or {}:
            log, last = logs.get(tid), lasts.get(tid)
            ref = before.get(tid, snap.get(tid))
            if last is None:
                problems[tid] = "waiting for last night's line from its team page"
            elif log is None:
                if tid in saved["starts"].get(prev, {}):
                    starts[tid] = {"at": last["at"], "line": _plus(saved["starts"][prev][tid]["line"], last["line"]),
                                   "source": "chain"}
                else:
                    problems[tid] = "no team log read before today's first game" + (
                        f", and yesterday's start couldn't be worked out either ({earlier[tid]})" if tid in earlier else "")
            else:
                gp, night = log["line"]["GP"], last["line"]["GP"]
                if night == 0 or (ref is not None and gp == ref + night):
                    starts[tid] = {**log, "source": "log"}
                elif gp == ref:
                    starts[tid] = {**log, "line": _plus(log["line"], last["line"]), "source": "log+last"}
                elif ref is None:
                    problems[tid] = ("can't tell whether its team log has last night's games: no start for yesterday "
                                     "and no standings snapshot from yesterday morning")
                else:
                    problems[tid] = (f"its team log has {gp} games, but yesterday started at {ref} and last night's "
                                     f"page has {night}: neither {ref} nor {ref + night}")
        if starts and saved["starts"].get(day) != starts:
            saved["starts"][day] = starts
            _write(league_id, saved)
    return starts, problems


# --- the tables -------------------------------------------------------------------------

def _values(counts: dict[str, float], per_game: bool) -> dict[str, float | None]:
    g = counts["GP"]
    out: dict[str, float | None] = {"GP": g,
                                    "FG%": counts["FGM"] / counts["FGA"] if counts["FGA"] else None,
                                    "FT%": counts["FTM"] / counts["FTA"] if counts["FTA"] else None}
    for c in CATEGORIES[2:]:
        out[c] = (counts[c] / g if g else None) if per_game else counts[c]
    return out


def _ranks(values: dict[str, float | None], lower_better: bool) -> dict[str, float]:
    """Roto points: n for the best, 1 for the worst, ties share the average."""
    have = {k: (-v if lower_better else v) for k, v in values.items() if v is not None}
    order = sorted(have.values(), reverse=True)
    n = len(order)
    out = {}
    for k, v in have.items():
        first = order.index(v)
        last = n - 1 - order[::-1].index(v)
        out[k] = n - (first + last) / 2
    return out


def _score(rows: list[dict], field: str, categories: list[str]) -> None:
    """Adds pts_<category> and Total to each row's ``field`` table."""
    for r in rows:
        r[field]["Total"] = 0.0
    for c in categories:
        ranked = _ranks({r["team_id"]: r[field][c] for r in rows}, c in LOWER_IS_BETTER)
        for r in rows:
            pts = ranked.get(r["team_id"])
            r[field][f"pts_{c}"] = pts
            r[field]["Total"] += pts or 0


def tables(league_id: str) -> dict:
    """The league's live standings: start-of-day totals plus each team's line so far today."""
    league = store.load_league(league_id)
    if league is None:
        return {"error": "Refresh this league from Yahoo first."}
    if "head" in league.get("scoring_type", "").lower():
        return {"error": "The stats tracker covers roto leagues only."}
    day = _day()
    with _lock:
        live = _live.get(league_id) if _live.get(league_id, {}).get("day") == day else None
        live = {"teams": dict(live["teams"]), "errors": dict(live["errors"])} if live else {"teams": {}, "errors": {}}
        pending = any(fid.startswith(f"st-{league_id}-") for fid in _pending)
    out = {"league_id": league_id, "name": league.get("name", ""), "day": day, "pending": pending,
           "errors": live["errors"]}
    teams = league.get("teams") or {}
    name = lambda tid: teams[tid].get("name") or f"Team {tid}"  # noqa: E731
    starts, problems = _starts(league, day)
    uncounted = _uncounted(day)
    if uncounted:
        out["note"] = ("Today's game is the NBA Cup Championship, which doesn't count in Yahoo's season stats: "
                       "nobody gains or loses anything today.")
    if problems or not teams:
        n = len(teams)
        out["error"] = (f"Today's starting point is ready for {n - len(problems)} of {n} teams. "
                        + "; ".join(f"{name(tid)}: {why}" for tid, why in problems.items()) + ". "
                        + ("The pages are asked for again with each update." if not _started(day)
                           else "A team log can only be used before the first game starts."))
        return out
    base = {tid: {"name": name(tid), "counts": {k: float(starts[tid]["line"].get(k, 0)) for k in COUNTS},
                  "at": starts[tid]["at"], "source": starts[tid]["source"]} for tid in teams}
    shown = (league.get("team_stats") or [{}])[0]
    categories = [c for c in CATEGORIES if c in shown] or CATEGORIES
    my_team = league.get("my_team_id")
    shares = game_shares(day) if any("games" in t for t in live["teams"].values()) else None
    rows = []
    for tid, t in base.items():
        start = t["counts"]
        today = None if uncounted else live["teams"].get(tid)
        line = today["line"] if today else dict.fromkeys(COUNTS, 0)
        if today and "games" in today:  # a game counts as the share of it played so far
            line = {**line, "GP": _live_gp(today["games"], shares)}
        now = {k: start[k] + line.get(k, 0) for k in COUNTS}
        rows.append({"team_id": tid, "Team": t["name"], "mine": tid == my_team, "source": t["source"],
                     "start": _values(start, False), "start_per_game": _values(start, True),
                     "totals": _values(now, False), "per_game": _values(now, True),
                     "today": {k: line.get(k, 0) for k in COUNTS}, "played": today["played"] if today else [],
                     "fetched": today["fetched"] if today else None})
    for field in ("start", "start_per_game", "totals", "per_game"):
        _score(rows, field, categories)
    teams_fetched = [r["fetched"] for r in rows if r["fetched"]]
    out.update(start_at=min(t["at"] for t in base.values()), categories=categories, teams=rows, teams_read=len(teams_fetched),
               fetched=min(teams_fetched) if len(teams_fetched) == len(rows) else None)
    return out
