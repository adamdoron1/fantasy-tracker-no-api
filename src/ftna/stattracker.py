"""Stat tracker tab: live team stats per league, totals and per game.

Yahoo's StatTracker (sports.yahoo.com/nba/gamechannel/?lid=<league>) loads one JSON per league,
pub-api.fantasysports.yahoo.com/fantasy/v3/redzone/nba?league_id=<id>, with the user's Yahoo cookies.
The extension downloads it (straight away through the app page's port, or handed out by the 30-second
poll). It holds every team's players, each one's current lineup spot and what he has added to that
team up to ``lastUpdatedDate`` (the season; roto leagues only, head-to-head ones are left out; players no longer on the
team are listed too, at "--"). The sums match Yahoo's standings exactly.

Games after ``lastUpdatedDate`` (today's, and last night's until Yahoo's overnight update) come from
ESPN's box scores, live: each player in an active spot adds his line. Those days use the current
lineup, as Yahoo's own StatTracker does.
"""

import json
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from ftna import store
from ftna.config import DATA_DIR

REDZONE_URL = "https://pub-api.fantasysports.yahoo.com/fantasy/v3/redzone/nba?league_id={}&format=json"
SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={}"
SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={}"
RAW_DIR = DATA_DIR / "raw"
ET = ZoneInfo("America/New_York")
FETCH_RETRY_S = 90  # hand a download out again if no answer came back by then
INACTIVE = {"BN", "IL", "IL+", "NA", "--", ""}

# Yahoo stat ids in the redzone answer.
GP, FGA, FGM, FTA, FTM, TPM, PTS, REB, AST, ST, BLK, TO = "0", "3", "4", "6", "7", "10", "12", "15", "16", "17", "18", "19"
COUNTS = [GP, FGM, FGA, FTM, FTA, TPM, PTS, REB, AST, ST, BLK, TO]
# The table's categories: (Yahoo id, label); FG% and FT% are worked out from made / attempted.
CATEGORIES = [("5", "FG%"), ("8", "FT%"), (TPM, "3PTM"), (PTS, "PTS"), (REB, "REB"), (AST, "AST"), (ST, "ST"),
              (BLK, "BLK"), (TO, "TO")]
LOWER_IS_BETTER = {"TO"}
_ESPN_TO_YAHOO = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}

_lock = threading.Lock()
_pending: dict[str, float] = {}  # league_id -> when handed out (0 = waiting for the poll)
_latest: dict[str, dict] = {}  # league_id -> {"fetched", "data"} and/or "error"
_cache: dict[str, tuple[float, object]] = {}  # ESPN url -> (fetched at, json)
# Each day's lineups (ET date -> team -> players in active spots), from that day's last download: games of a
# day Yahoo hasn't counted yet (last night's, after midnight) are added with that day's lineup, not today's.
LINEUPS_PATH = DATA_DIR / "stattracker_lineups.json"
KEEP_DAYS = 5
_locked_day = ""  # the day whose after-the-last-tip-off download was already queued


# --- downloads (through the extension) ----------------------------------------------

def refresh(league_ids: list[str] | None = None, direct: bool = False) -> list[dict]:
    """Queue a download of each league's StatTracker data (all leagues by default). With ``direct``
    the app page hands them to the extension itself: they're returned and marked as sent; otherwise
    the extension's next poll picks them up."""
    ids = league_ids or [lg["league_id"] for lg in _roto_leagues()]
    with _lock:
        for league_id in ids:
            if league_id not in _pending or direct:
                _pending[league_id] = 0
        return _take(ids) if direct else []


def _take(ids: list[str] | None = None) -> list[dict]:
    out = []
    for league_id, sent in _pending.items():
        if (ids is None or league_id in ids) and time.time() - sent > FETCH_RETRY_S:
            _pending[league_id] = time.time()
            out.append({"id": f"st-{league_id}", "url": REDZONE_URL.format(league_id)})
    return out


def poll_fetches() -> list[dict]:
    with _lock:
        _queue_after_lock()
        return _take()


def page(league_id: str, http_status: int, text: str, error: str = "") -> None:
    """A downloaded redzone answer (from /api/watch/page)."""
    with _lock:
        _pending.pop(league_id, None)
        entry = dict(_latest.get(league_id) or _from_disk(league_id) or {})
        entry.pop("error", None)
        if http_status != 200 or not text:
            entry["error"] = f"Yahoo download failed: {error or f'HTTP {http_status}'}"
        else:
            try:
                data = json.loads(text)["service"]["leagues"][league_id]
            except (ValueError, KeyError, TypeError):
                entry["error"] = "Yahoo didn't send the StatTracker data (logged out of Yahoo?)"
            else:
                (RAW_DIR / f"redzone_{league_id}.json").write_text(text, encoding="utf-8")
                entry.update(fetched=time.time(), data=data, players=_players(text))
                _save_lineups(league_id, data)
        _latest[league_id] = entry


def _roto_leagues() -> list[dict]:
    """The tab covers roto leagues only (head-to-head ones have no season table to track)."""
    return [lg for lg in store.list_leagues() if "head" not in lg.get("scoring_type", "").lower()]


def _active(team: dict) -> list[str]:
    return [str(p["id"]) for p in team.get("players") or [] if p.get("id") and p.get("position") not in INACTIVE]


def _load_lineups() -> dict:
    try:
        return json.loads(LINEUPS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_lineups(league_id: str, data: dict) -> None:
    """Keep this download's lineups as today's (the last download of a day wins)."""
    saved = _load_lineups()
    days = saved.setdefault(league_id, {})
    days[_today()] = {"at": time.time(), "teams": {tid: _active(t) for tid, t in (data.get("teams") or {}).items()}}
    for day in sorted(days)[:-KEEP_DAYS]:
        del days[day]
    LINEUPS_PATH.write_text(json.dumps(saved), encoding="utf-8")


def _queue_after_lock() -> None:
    """Once today's last game has tipped off, lineups can't change any more: download every league once
    then, so tonight's games are counted with tonight's lineups after midnight (even with the tab closed)."""
    global _locked_day
    today = _today()
    if _locked_day == today:
        return
    try:
        board = _espn(SCOREBOARD_URL.format(today.replace("-", "")), 300)
    except (requests.RequestException, ValueError):
        return
    starts = [datetime.fromisoformat(e["date"].replace("Z", "+00:00")) for e in board.get("events", [])]
    if not starts or datetime.now(ET) < max(starts) + timedelta(minutes=5):
        return
    _locked_day = today
    saved = _load_lineups()
    for lg in _roto_leagues():
        snap = saved.get(lg["league_id"], {}).get(today)
        if (snap is None or snap["at"] < max(starts).timestamp()) and lg["league_id"] not in _pending:
            _pending[lg["league_id"]] = 0


def _players(text: str) -> dict[str, dict]:
    return {pid: {"name": p.get("name", ""), "team": p.get("team", "")}
            for pid, p in (json.loads(text)["service"].get("players") or {}).items()}


def _from_disk(league_id: str) -> dict | None:
    """The last download saved, so the tables survive a backend restart."""
    path = RAW_DIR / f"redzone_{league_id}.json"
    try:
        text = path.read_text(encoding="utf-8")
        return {"fetched": path.stat().st_mtime, "data": json.loads(text)["service"]["leagues"][league_id],
                "players": _players(text)}
    except (OSError, ValueError, KeyError, TypeError):
        return None


# --- live box scores (ESPN) -------------------------------------------------------------

def _espn(url: str, max_age: float) -> dict:
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    data = requests.get(url, timeout=15).json()
    _cache[url] = (time.time(), data)
    return data


def _name_key(name: str) -> str:
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    words = [w for w in re.sub(r"[^a-z ]", "", name.replace("-", " ")).split() if w not in ("jr", "sr", "ii", "iii", "iv")]
    return " ".join(words)


def _made_att(text: str) -> tuple[int, int]:
    try:
        made, att = text.split("-")
        return int(made), int(att)
    except ValueError:
        return 0, 0


def _day_lines(day: str) -> tuple[dict[tuple[str, str], dict], dict[str, str]]:
    """Every player's box-score line on a day (ET): {(team, name key): {stat id: value, "live": bool}},
    and each team's game state (pre / in / post)."""
    board = _espn(SCOREBOARD_URL.format(day.replace("-", "")), 30 if day == _today() else 300)
    lines: dict[tuple[str, str], dict] = {}
    states: dict[str, str] = {}
    for event in board.get("events", []):
        state = event["status"]["type"]["state"]
        for c in event["competitions"][0]["competitors"]:
            abbr = c["team"]["abbreviation"]
            states[_ESPN_TO_YAHOO.get(abbr, abbr)] = state
        if state == "pre":
            continue
        summary = _espn(SUMMARY_URL.format(event["id"]), 20 if state == "in" else 24 * 3600)
        for side in summary.get("boxscore", {}).get("players", []):
            abbr = side["team"]["abbreviation"]
            team = _ESPN_TO_YAHOO.get(abbr, abbr)
            for block in side.get("statistics", []):
                labels = block.get("labels") or []
                for a in block.get("athletes", []):
                    if not a.get("stats"):
                        continue  # did not play
                    s = dict(zip(labels, a["stats"]))
                    fgm, fga = _made_att(s.get("FG", ""))
                    tpm, _ = _made_att(s.get("3PT", ""))
                    ftm, fta = _made_att(s.get("FT", ""))
                    num = lambda k: int(s[k]) if str(s.get(k, "")).lstrip("-").isdigit() else 0
                    minutes = num("MIN")
                    line = {GP: 1 if minutes > 0 or fga or fta or num("PTS") else 0, FGM: fgm, FGA: fga, FTM: ftm,
                            FTA: fta, TPM: tpm, PTS: num("PTS"), REB: num("REB"), AST: num("AST"), ST: num("STL"),
                            BLK: num("BLK"), TO: num("TO"), "live": state == "in"}
                    lines[(team, _name_key(a["athlete"]["displayName"]))] = line
    return lines, states


# --- the tables -------------------------------------------------------------------------

def _ranks(values: dict[str, float | None], lower_better: bool) -> dict[str, float]:
    """Roto points: n for the best, 1 for the worst, ties share the average."""
    have = {k: v for k, v in values.items() if v is not None}
    order = sorted(have.values(), reverse=not lower_better)
    n = len(have)
    out = {}
    for k, v in have.items():
        first = order.index(v)
        last = len(order) - 1 - order[::-1].index(v)
        out[k] = n - (first + last) / 2
    return out


def _with_categories(totals: dict[str, float], per_game: bool) -> dict[str, float | None]:
    g = totals.get(GP, 0)
    out: dict[str, float | None] = {"FG%": totals[FGM] / totals[FGA] if totals.get(FGA) else None,
                                    "FT%": totals[FTM] / totals[FTA] if totals.get(FTA) else None}
    for sid, label in CATEGORIES:
        if label not in out:
            v = totals.get(sid, 0)
            out[label] = (v / g if g else None) if per_game else v
    out["GP"] = g
    return out


def _league_table(league_id: str, entry: dict, today: str) -> dict:
    lg = entry["data"]
    players = entry.get("players", {})
    base_day = lg.get("lastUpdatedDate") or today
    first = datetime.strptime(base_day, "%Y-%m-%d") + timedelta(days=1)
    days = []
    while first.strftime("%Y-%m-%d") <= today:
        d = first.strftime("%Y-%m-%d")
        days.append(d)
        first += timedelta(days=1)
    live_days = [(d, *_day_lines(d)) for d in days]
    saved = _load_lineups().get(league_id, {})
    # Who counts on each added day: today's lineup today; an earlier day's from that day's saved lineups.
    guessed = [d for d in days if d != today and d not in saved]
    teams = []
    for tid, t in (lg.get("teams") or {}).items():
        base = {k: 0 for k in COUNTS}
        added = {k: 0 for k in COUNTS}
        playing_now = []
        for p in t.get("players") or []:
            if not p.get("id"):
                continue
            if isinstance(p.get("stats"), dict):
                for k in COUNTS:
                    base[k] += p["stats"].get(k, 0) or 0
            info = players.get(str(p["id"]), {})
            key = (info.get("team", ""), _name_key(info.get("name", "")))
            for d, lines, _ in live_days:
                if d in saved and d != today:
                    if str(p["id"]) not in saved[d]["teams"].get(tid, []):
                        continue
                elif p.get("position") in INACTIVE:
                    continue
                line = lines.get(key)
                if line is None:
                    continue
                for k in COUNTS:
                    added[k] += line[k]
                if line["live"]:
                    playing_now.append(info.get("name", ""))
        totals = {k: base[k] + added[k] for k in COUNTS}
        teams.append({"team_id": tid, "Team": t.get("name", ""), "mine": bool(t.get("isOwned")),
                      "totals": _with_categories(totals, False), "per_game": _with_categories(totals, True),
                      "added_gp": added[GP], "added": _with_categories(added, False), "live": playing_now})
    labels = [label for _, label in CATEGORIES]
    for mode in ("totals", "per_game"):
        points = {r["team_id"]: 0.0 for r in teams}
        for c in labels:
            ranked = _ranks({r["team_id"]: r[mode][c] for r in teams}, c in LOWER_IS_BETTER)
            for r in teams:
                r[mode][f"pts_{c}"] = ranked.get(r["team_id"])
                points[r["team_id"]] += ranked.get(r["team_id"], 0)
        for r in teams:
            r[mode]["Total"] = points[r["team_id"]]
    return {"league_id": league_id, "name": lg.get("name", ""), "yahoo_through": base_day, "live_days": days, "guessed_days": guessed, "categories": labels, "teams": teams}


def tables() -> dict:
    """Every league's live table, from the latest Yahoo download plus ESPN's box scores."""
    today = _today()
    out = []
    with _lock:
        pending = set(_pending)
        entries = {}
        for lg in _roto_leagues():
            league_id = lg["league_id"]
            if league_id not in _latest:
                disk = _from_disk(league_id)
                if disk:
                    _latest[league_id] = disk
            entries[league_id] = (lg, dict(_latest.get(league_id) or {}))
    for league_id, (lg, entry) in entries.items():
        row = {"league_id": league_id, "name": lg.get("name", ""), "fetched": entry.get("fetched"),
               "error": entry.get("error"), "pending": league_id in pending}
        if entry.get("data"):
            try:
                row.update(_league_table(league_id, entry, today))
            except requests.RequestException as e:
                row["error"] = f"ESPN box scores failed: {e}"
        out.append(row)
    return {"today": today, "leagues": out}


def _today() -> str:
    return datetime.now(ET).strftime("%Y-%m-%d")
