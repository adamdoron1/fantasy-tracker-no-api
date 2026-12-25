"""Lineup watchers: "if player B is ruled out, move my player A into a slot", done unattended.

Every few minutes until A's game starts, a watcher looks B up on Yahoo (the league's Players
page filtered to B's NBA team, which covers unrostered players too). Yahoo needs the login, so the
Chrome extension does the download: it polls /api/watch/poll every 30 s, fetches the pages asked
for, and posts them to /api/watch/page. Once Yahoo shows B with the chosen status, the next poll
hands the extension a lineup change, run like any other (read the team page, post the form, read
it back) with no confirmation. Whoever is in the slot goes to the bench, or the player named.
The start time of A's game comes from ESPN's scoreboard.

Auto-bench (one switch for every league) reads my team page in each league every few minutes on
game days and sends a starter to the bench when Yahoo changes him to Out (from healthy or
questionable at the previous check) before his game starts. A player already Out when first seen is left alone.

A watcher can have more conditions ("also": [{trigger_name, trigger_team, trigger, join}]), each joined to the
one before by "and" (the default) or "or"; "and" binds tighter, so A and B or C = (A and B) or C. It acts once
the latest checks make one of those "or" groups hold in full ("if X and Y are out, or Z is, move A in"). The
watcher's own trigger fields are its first condition, so one without "also" works as before.

Watchers are saved in data/watchers.json (auto-bench in data/autobench.json), so they survive a backend restart; checks only run
while the backend runs, and the change only goes through while Chrome (with the extension) is open.
"""
import json
import re
import threading
import time
import uuid
from datetime import datetime, timedelta

import duckdb
import requests
from bs4 import BeautifulSoup

from ftna import stattracker, store, yahoo_pages as yp
from ftna.config import DATA_DIR, DB_PATH
from ftna.crawl import ANY_SLOT, ET, INACTIVE_SLOTS, OUT_STATUSES, bench_out_moves, crawl, il_swap_moves
from ftna.tracker.rest_of_season_projector import _normalize_name

PATH = DATA_DIR / "watchers.json"
SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={}"
# ESPN's live abbreviations that Yahoo spells differently.
_ESPN_TO_YAHOO = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}
# Yahoo's status marks per trigger.
TRIGGERS = {
    "out": {"O", "INJ", "SUSP", "NA", "IR", "IR+"},
    "out_or_gtd": {"O", "INJ", "SUSP", "NA", "IR", "IR+", "GTD", "DTD", "Q", "D"},
    "not_out": {"O", "INJ", "SUSP", "NA", "IR", "IR+"},  # holds when his mark is NOT one of these (healthy, GTD, Q, D...)
}
NEGATED = {"not_out"}
STATUS_TEXT = {"out": "is ruled out", "out_or_gtd": "is ruled out or questionable", "not_out": "isn't out"}


def status_met(trigger: str, status: str) -> bool:
    """Whether a Yahoo status condition holds for a player marked `status` ("" = healthy)."""
    return (status in TRIGGERS[trigger]) != (trigger in NEGATED)
# Triggers read from BasketballMonster's starting lineups instead of Yahoo: they fire only once
# the team's lineup there is verified (confirmed by the team, ~30 min before tip-off).
LINEUP_TRIGGERS = {"starts": "is in the verified starting lineup", "not_starting": "isn't in the verified starting lineup"}
BBM_URL = "https://basketballmonster.com/nbalineups.aspx"
# No condition (Set lineups' "any open spot" pick): holds at every check, so the watcher tries to fit its player in
# every every_min minutes (crawl.place_player; no spot = back to watching) until his game starts. Nothing is downloaded.
ALWAYS = "always"
ALWAYS_TEXT = "a spot is open"
_BBM_TO_YAHOO = {"NOR": "NOP", "PHO": "PHX"}
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}
FETCH_RETRY_S = 90  # ask the extension again if a page it was given hasn't come back by then
ACTIVE = ("watching", "triggered", "sending")
FINAL = ("done", "failed", "skipped", "expired")  # ended: shown in the archive, then removed
# "placed": moved its player in and keeps checking its conditions until his game starts (then "done"); if they stop
# holding it benches him again ("undo" set while triggered / sending) and goes back to watching.
PLACED = ("placed", "done")  # its player was moved in
ARCHIVE_H = 24  # hours an ended watcher stays in the archive
TICK_S = 20
MAX_CONDITIONS = 5
CONDITION_KEYS = ("trigger_name", "trigger_team", "trigger")

_lock = threading.Lock()
_watchers: list[dict] | None = None
_cache: dict[str, tuple[float, object]] = {}


def _load() -> list[dict]:
    global _watchers
    if _watchers is None:
        try:
            _watchers = json.loads(PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _watchers = []
        for i, w in enumerate(_watchers):  # saved before priorities existed: in the order added
            w.setdefault("priority", i + 1)
    return _watchers


def _save() -> None:
    PATH.write_text(json.dumps(_watchers, indent=1, ensure_ascii=False), encoding="utf-8")


def _now() -> str:
    return datetime.now(ET).isoformat(timespec="seconds")


def _finish(w: dict, state: str) -> None:
    """The watcher ended (one of FINAL): it moves to the archive, removed ARCHIVE_H hours later."""
    w["state"] = state
    w["ended"] = _now()


def _purge_archive() -> bool:
    """Drop ended watchers older than ARCHIVE_H hours; True if any went."""
    cutoff = datetime.now(ET) - timedelta(hours=ARCHIVE_H)
    for w in _load():
        if w["state"] in FINAL:  # ended before the archive existed: its 24 hours start now
            w.setdefault("ended", _now())
    keep = [w for w in _load() if w["state"] not in FINAL or datetime.fromisoformat(w["ended"]) > cutoff]
    if len(keep) == len(_load()):
        return False
    _load()[:] = keep
    return True


def _log(w: dict, msg: str) -> None:
    w["log"] = (w.get("log") or [])[-30:] + [f"{datetime.now(ET):%H:%M} ET {msg}"]


def _get_json(url: str, max_age: float) -> object:
    """An ESPN feed, reused for max_age seconds (several watchers share one download)."""
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    data = requests.get(url, timeout=15).json()
    _cache[url] = (time.time(), data)
    return data


def yahoo_status(html: str, name: str) -> str | None:
    """B's status mark on a Players search page ("" = healthy), or None if he isn't on it."""
    key = _normalize_name(name)
    for p in yp.parse_roster(html):
        if _normalize_name(p["name"]) == key:
            return p["status"]
    return None


def _name_key(name: str) -> str:
    """Name for matching across sites: no accents, periods or suffixes ("Kelly Oubre Jr." = "Kelly Oubre")."""
    words = _normalize_name(name).replace(",", "").split()
    while len(words) > 2 and words[-1] in _SUFFIXES:
        words.pop()
    return " ".join(words)


def parse_bbm_lineups(html: str) -> dict[str, dict]:
    """BasketballMonster's lineups page: {team (Yahoo's abbreviation): {"verified", "starters", "game"}}.

    Each game is a table.datatable: a header row ("TOR @ PHI 7:00 PM ET in 8.4h ..."), a row with
    the two teams (away, "@ home"), then one row per position with each team's starter. A starter's
    cell has class "verified" once the team has confirmed its lineup; until then it's projected.
    """
    out = {}
    for table in BeautifulSoup(html, "html.parser").select("table.datatable"):
        heads = table.select("thead tr")
        if len(heads) < 2:
            continue
        game = " ".join(heads[0].get_text(" ", strip=True).split())
        # "TOR", "@ PHI", or with the score once played ("PHO 125")
        teams = [(re.findall(r"[A-Z]{2,4}", c.get_text(" ", strip=True)) or [""])[0] for c in heads[1].find_all("th")[1:3]]
        cols = [{"verified": True, "starters": [], "game": game} for _ in teams]
        for tr in table.find_all("tr"):
            cells = tr.find_all("td")
            if len(cells) < 3:
                continue
            for col, td in zip(cols, cells[1:3]):
                link = td.find("a")
                if link:
                    col["starters"].append(link.get_text(strip=True))
                col["verified"] &= "verified" in (td.get("class") or [])
        for team, col in zip(teams, cols):
            col["verified"] &= len(col["starters"]) == 5
            out[_BBM_TO_YAHOO.get(team, team)] = col
    return out


def bbm_lineups(max_age: float = 60) -> dict[str, dict]:
    """Today's lineups from BasketballMonster (public page, no login), shared by every watcher."""
    hit = _cache.get(BBM_URL)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    r = requests.get(BBM_URL, timeout=20, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                     "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"})
    r.raise_for_status()
    (DATA_DIR / "raw" / "bbm_lineups.html").write_text(r.text, encoding="utf-8")
    data = parse_bbm_lineups(r.text)
    _cache[BBM_URL] = (time.time(), data)
    return data


def lineup_status(name: str, team: str, lineups: dict[str, dict]) -> tuple[bool | None, str]:
    """(whether he starts, or None if the team's lineup isn't verified yet; a description)."""
    t = lineups.get(team)
    if t is None:
        return None, f"{team} isn't on BasketballMonster's lineups page (no game today?)"
    starts = _name_key(name) in {_name_key(n) for n in t["starters"]}
    kind = "verified" if t["verified"] else "projected"
    text = f"{kind}: {'starting' if starts else 'not starting'} ({', '.join(t['starters'])})"
    return (starts if t["verified"] else None), text


def conditions(w: dict) -> list[dict]:
    """The watcher's conditions: its own trigger fields, then "also" (see groups for how they combine)."""
    return [w, *(w.get("also") or [])]


def groups(w: dict) -> list[list[dict]]:
    """The conditions split at each "or": the watcher acts once every condition of one group holds."""
    first, *more = conditions(w)
    out: list[list[dict]] = [[first]]
    for c in more:
        if c.get("join") == "or":
            out.append([c])
        else:
            out[-1].append(c)
    return out


def _clean_also(also: list[dict]) -> list[dict]:
    """Extra conditions as saved: the condition keys and how each joins the one before ("and" / "or")."""
    return [{k: c[k] for k in CONDITION_KEYS} | {"join": "or" if c.get("join") == "or" else "and"} for c in also]


def _fetch_id(w: dict, i: int) -> str:
    """The id a condition's Yahoo page is downloaded under: the watcher's id, "+<i>" for the extra ones."""
    return w["id"] if i == 0 else f"{w['id']}+{i}"


def _describe_one(c: dict) -> str:
    if c["trigger"] == ALWAYS:
        return ALWAYS_TEXT
    return f"{c['trigger_name']} {LINEUP_TRIGGERS.get(c['trigger']) or STATUS_TEXT.get(c['trigger'], 'is ruled out')}"


def _describe_group(g: list[dict], bracket: bool) -> str:
    text = " and ".join(_describe_one(c) for c in g)
    return f"({text})" if bracket and len(g) > 1 else text


def describe(w: dict) -> str:
    gs = groups(w)
    return " or ".join(_describe_group(g, len(gs) > 1) for g in gs)


def _keeps_checking(w: dict) -> bool:
    """A watcher moving a player in keeps its conditions until tip-off (roster-if-starting's have their own bench watcher)."""
    return w["slot"] != "BN" and w.get("auto") != "ris"


def _undo_if_unmet(w: dict, news: str) -> None:
    """A placed watcher whose conditions no longer hold (no group holds in full): bench its player again."""
    if any(all(c.get("met") for c in g) for g in groups(w)):
        return
    w["state"] = "triggered"
    w["undo"] = True
    _log(w, f"{news}; {describe(w)} no longer holds, benching {w['player_name']} again"
            + (f" and putting {w['bench_name']} back" if w.get("bench_name") else ""))


def _react(w: dict, was: bool | None, met: bool, news: str) -> None:
    """A condition was just checked: a watching watcher may act, a placed one may undo."""
    if w["state"] == "watching" and (met or was):
        _fire_if_all_met(w, news)
    elif w["state"] == "placed" and was and not met:
        _undo_if_unmet(w, news)


def _fire_if_all_met(w: dict, news: str) -> None:
    """``news``: what the check that just ran found. The watcher triggers once every condition holds."""
    conds = conditions(w)
    move = f"benching {w['player_name']}" if w["slot"] == "BN" else f"moving {w['player_name']} to {_target(w)}"
    if len(conds) == 1:
        if w.get("met"):
            w["state"] = "triggered"
            _log(w, f"{news}; {move}")
        return
    gs = groups(w)
    held = next((g for g in gs if all(c.get("met") for c in g)), None)
    if held is not None:
        w["state"] = "triggered"
        why = f"all {len(conds)} conditions hold" if len(gs) == 1 else f"{_describe_group(held, False)}"
        _log(w, f"{news}; {why}, {move}")
    elif news:
        waiting = [_describe_group([c for c in g if not c.get("met")], len(gs) > 1) for g in gs]
        _log(w, f"{news}; still waiting for: {' or '.join(waiting)}")


def game_start(nba_team: str, date: str) -> tuple[datetime | None, str]:
    """When the team's game on the date (ET) starts and ESPN's state for it (pre / in / post)."""
    data = _get_json(SCOREBOARD_URL.format(date.replace("-", "")), 300)
    for e in data.get("events", []):
        teams = [_ESPN_TO_YAHOO.get(t["team"]["abbreviation"], t["team"]["abbreviation"])
                 for t in e["competitions"][0]["competitors"]]
        if nba_team in teams:
            start = datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
            return start, e["status"]["type"]["state"]
    return None, ""


def player_teams() -> dict[str, str]:
    """Every NBA player's current team (Yahoo's abbreviation) by name, for filling in B's team:
    the latest box score, overridden by Yahoo's rosters in the saved leagues (newer after trades)."""
    teams: dict[str, str] = {}
    try:
        con = duckdb.connect(DB_PATH, read_only=True)
        try:
            for name, team in con.execute("SELECT name, arg_max(team, game_date) FROM boxscores GROUP BY name").fetchall():
                teams[name] = team
        finally:
            con.close()
    except duckdb.Error:
        pass
    for league in store.list_leagues():
        for team in league.get("teams", {}).values():
            for p in team.get("roster", []):
                if p.get("editorial_team_abbr") in yp.NBA_TEAM_IDS:
                    teams[p["name"]] = p["editorial_team_abbr"]
    return dict(sorted(teams.items()))


# --- the list the Watchers tab edits ---------------------------------------------

def watchers() -> list[dict]:
    with _lock:
        return [dict(w) for w in _load()]


# --- checks when a watcher is added: deadlines and clashes with other watchers ----

OUT_MARKS = TRIGGERS["out"]
VERIFY_BEFORE = timedelta(minutes=30)  # teams confirm starting lineups about this long before tip-off
LIVE = ("watching", "triggered", "sending", "placed", "done")  # watchers whose change can still happen or has happened


def _hm(t: datetime) -> str:
    return f"{t.astimezone(ET):%H:%M} ET"


def _deadline(w: dict) -> datetime:
    """When the watcher can no longer act: its player's game start, or earlier, the benched player's."""
    return datetime.fromisoformat(w.get("deadline") or w["game_start"])


def _target(w: dict) -> str:
    """Where the watcher moves its player, in words."""
    return {"BN": "the bench", ANY_SLOT: "any open spot"}.get(w["slot"], w["slot"])


def _move_text(w: dict) -> str:
    if w["slot"] == "BN":
        return f"bench {w['player_name']}"
    if w["slot"] == ANY_SLOT:
        return f"{w['player_name']} → any open spot"
    return f"{w['player_name']} → {w['slot']}" + (f" (benching {w['bench_name']})" if w.get("bench_name") else " (empty spot)")


def _clash(a: dict, b: dict) -> str | None:
    """Why two watchers of the same lineup can't both happen, or None. A chain (one benches the player
    the other moves elsewhere) is fine: whichever runs second finds the spot empty and uses it. "Any open
    spot" watchers never clash over a spot: each run fits its player around the others (place_player).
    A roster-if-starting pair (in if starting, BN if not) never clashes: the latest lineup news wins."""
    if (a.get("auto") == "ris" and b.get("auto") == "ris" and a["player_id"] == b["player_id"]
            and a["trigger"] != b["trigger"]):
        return None
    if a["player_id"] == b["player_id"]:
        if a["slot"] == b["slot"] and (a.get("bench_id") or "") == (b.get("bench_id") or ""):
            return None  # the same change on two conditions: whichever comes first makes it
        return f"both move {a['player_name']}, to different places"
    if a["slot"] not in ("BN", ANY_SLOT) and a["slot"] == b["slot"] and (a.get("bench_id") or "") == (b.get("bench_id") or ""):
        spot = f"{a['bench_name']}'s {a['slot']} spot" if a.get("bench_id") else f"the empty {a['slot']} spot"
        return f"both put a player into {spot}"
    return None


def _group(w: dict) -> list[dict]:
    """The other watchers of the same lineup (league and day) that can still act or already did (not the one
    w replaces, when it's an edit)."""
    return [o for o in _load() if o["id"] not in (w.get("id"), w.get("replaces")) and o["league_id"] == w["league_id"]
            and o["date"] == w["date"] and o["state"] in LIVE]


def _priority(w: dict) -> float:
    return w.get("priority", 0)


def check(w: dict) -> dict:
    """What adding the watcher would mean: {errors (it can't work), warnings, conflicts (other
    watchers it clashes with: [{id, text}]), deadline}. Shown before it's added."""
    errors, warnings = [], []
    conds = conditions(w)
    if len(conds) > MAX_CONDITIONS:
        errors.append(f"At most {MAX_CONDITIONS} conditions")
    for c in w.get("also") or []:
        if c.get("join", "and") not in ("and", "or"):
            errors.append(f"Join conditions with \"and\" or \"or\", not {c['join']!r}")
    seen = set()
    for c in conds:
        if not c.get("trigger_name", "").strip():
            errors.append("Name the player of every condition")
            continue
        if c["trigger"] == ALWAYS and (len(conds) > 1 or w["slot"] != ANY_SLOT):
            errors.append("\"Whenever a spot is open\" is a watcher's only condition, into any open spot")
        elif c["trigger"] not in TRIGGERS and c["trigger"] not in LINEUP_TRIGGERS and c["trigger"] != ALWAYS:
            errors.append(f"Unknown condition {c['trigger']!r}")
        if c.get("trigger_team") not in yp.NBA_TEAM_IDS:
            errors.append(f"Pick {c['trigger_name']}'s NBA team")
        if (c["trigger"] in TRIGGERS and c["trigger"] not in NEGATED and c["trigger_name"].strip().lower() == w["player_name"].strip().lower()
                and w["slot"] != "BN"):
            warnings.append(f"The watched player is {w['player_name']} himself: if he's out, moving him in won't help")
        key = (c["trigger_name"].strip().lower(), c["trigger"])
        if key in seen:
            warnings.append(f"\"{_describe_one(c)}\" is there twice")
        seen.add(key)
    start, state = game_start(w["nba_team"], w["date"])
    deadline = start
    if start is None:
        errors.append(f"{w['player_name']} ({w['nba_team']}) has no game on {w['date']}")
    elif state != "pre":
        errors.append(f"{w['player_name']}'s game on {w['date']} has already started")
    if w.get("player_status") in OUT_MARKS and w["slot"] != "BN":
        warnings.append(f"Yahoo has {w['player_name']} as {w['player_status']}: he's likely not playing")
    if w.get("bench_id") and w["slot"] != "BN" and start is not None:
        if w.get("bench_locked"):
            errors.append(f"{w['bench_name']}'s game has started, so he can't be moved out of {w['slot']}")
        elif w.get("bench_team"):
            b_start, b_state = game_start(w["bench_team"], w["date"])
            if b_start is not None and b_state != "pre":
                errors.append(f"{w['bench_name']}'s game has started, so he can't be moved out of {w['slot']}")
            elif b_start is not None and b_start < start:
                deadline = b_start
                warnings.append(f"{w['bench_name']}'s game ({_hm(b_start)}) starts before {w['player_name']}'s "
                                f"({_hm(start)}); once it starts he's locked in {w['slot']}, so this watcher "
                                f"can only act until {_hm(b_start)}")
    # Why the watcher stops when it does, for the messages below.
    until = (f"{_hm(deadline)}, when {w['bench_name']}'s game starts and locks him in {w['slot']}"
             if deadline is not None and deadline != start else f"{_hm(deadline)}, when {w['player_name']}'s game starts"
             if deadline is not None else "")
    never: dict[int, str] = {}  # id(condition) -> why it can never hold in time
    for c in conds:
        if c.get("trigger") not in LINEUP_TRIGGERS or deadline is None or c.get("trigger_team") not in yp.NBA_TEAM_IDS:
            continue
        t_start, _ = game_start(c["trigger_team"], w["date"])
        if t_start is None:
            never[id(c)] = f"{c['trigger_team']} has no game on {w['date']}"
        elif t_start - VERIFY_BEFORE >= deadline:
            never[id(c)] = (f"{c['trigger_team']}'s lineup is confirmed about 30 minutes before its game "
                            f"({_hm(t_start)}), too late: this watcher can only act until {until}")
        elif t_start - VERIFY_BEFORE > deadline - timedelta(minutes=10):
            warnings.append(f"{c['trigger_team']}'s lineup is usually confirmed around {_hm(t_start - VERIFY_BEFORE)}, "
                            f"close to {until}: it may be too late")
    # With "or", a group that can never hold only matters if every group is like that.
    gs = groups(w)
    dead = [g for g in gs if any(id(c) in never for c in g)]
    for g in dead:
        for c in g:
            if id(c) in never:
                (errors if len(dead) == len(gs) else warnings).append(
                    never[id(c)] + ("" if len(dead) == len(gs) else
                                    f" (so \"{_describe_group(g, False)}\" can't trigger it; the other \"or\" conditions still can)"))
    with _lock:
        clashes = [(o, why) for o in _group(w) if (why := _clash(w, o))]
        conflicts = [{"id": o["id"], "text": f"{describe(o)} → {_move_text(o)}: {why}"
                      + (" (already done)" if o["state"] in PLACED else "")} for o, why in clashes]
        scenarios = _scenarios(w, start, deadline, clashes, False)
    return {"errors": errors, "warnings": warnings, "conflicts": conflicts,
            "deadline": deadline.isoformat() if deadline else None, "scenarios": scenarios}


def _scenarios(w: dict, start: datetime | None, deadline: datetime | None, clashes: list[tuple[dict, str]],
               added: bool) -> list[str]:
    """What the watcher will do in each case, in plain words (the ⓘ button). start: his game's start; deadline: when
    the watcher stops (earlier if the benched player's game is); clashes: [(other watcher, why)]."""
    me = w["player_name"]
    until = _hm(deadline) if deadline else "his game starts"
    out = []
    if w.get("permanent"):
        team = w["nba_team"]
        made = ("Permanent: a watcher like this is made" if w["permanent"] == "new"
                else f"Made from {me}'s permanent watcher (Set lineups): one is made")
        out.append(f"{made} for every day {team} plays, when that day is planned on Set lineups, until you untick it there. "
                   f"Each day's acts until that day's {team} game starts"
                   + (f" ({w['date']}'s, the one below: {until})." if deadline else ".")
                   + " The times below are for that day.")
    elif w.get("auto") == "ris":
        out.append(f"Made by \"roster if starting\" on Set lineups for {me}; the plan keeps it up to date.")
    yahoo = [c for c in conditions(w) if c["trigger"] in TRIGGERS]
    bbm = [c for c in conditions(w) if c["trigger"] in LINEUP_TRIGGERS]
    how = []
    if any(c["trigger"] == ALWAYS for c in conditions(w)):
        how.append(f"reads your lineup on Yahoo every {w.get('every_min') or 2:g} minutes, looking for an open spot")
    if yahoo:
        how.append(f"looks up {', '.join(c['trigger_name'] for c in yahoo)} on Yahoo every {w.get('every_min') or 2:g} minutes "
                   "(an injury status set by Yahoo)")
    if bbm:
        how.append(f"reads BasketballMonster's lineups for {', '.join(c['trigger_name'] for c in bbm)}; only a verified "
                   "lineup counts, which teams confirm about 30 minutes before tip-off")
    out.append(f"Until {until} it {' and '.join(how)}.")
    move = (f"sends {me} to the bench (nothing else moves)" if w["slot"] == "BN"
            else f"moves {me} into {_target(w)}")
    gs = groups(w)
    if len(gs) == 1 and len(gs[0]) == 1:
        out.append(f"If {_describe_one(gs[0][0])} → it {move}.")
    else:
        for g in gs:
            out.append(f"If {_describe_group(g, False)}"
                       + (" (all at their latest checks)" if len(g) > 1 else "") + f" → it {move}.")
        if len(gs) > 1:
            out.append("Any one of those is enough; it acts on the first that holds.")
        if any(len(g) > 1 for g in gs):
            out.append("Conditions joined by \"and\" must hold together: one that stops holding (e.g. back to healthy) "
                       "has to hold again.")
    if w["slot"] not in ("BN", ANY_SLOT):
        if w.get("bench_id"):
            out.append(f"Then {w['bench_name']} goes to the bench, if he's still in {w['slot']} then.")
        else:
            out.append(f"The {w['slot']} spot was empty when it was made; if one still is, he just goes in.")
        out.append(f"If that spot has been filled since, it fits {me} in like \"any open spot\" (below).")
    if w["slot"] != "BN":
        out.append("Any open spot: an empty spot he can play; else it moves players with a game between spots to make "
                   "room, or benches a player without a game that day. Never a player who plays, except one a lower-priority "
                   "watcher put in, when nothing else fits. Fewest changes win.")
        out.append(f"If there's no such spot, nothing is sent: it keeps watching and tries again when its conditions hold "
                   f"at a later check, until {until}.")
        out.append(f"If {me} is already in an active spot by then, nothing is sent"
                   + (" and it keeps watching, in case he's benched later." if w["trigger"] == ALWAYS else "."))
        if _keeps_checking(w):
            out.append(f"Once he's in, it keeps checking until {until}: if none of the above holds any more (e.g. the "
                       "player ruled out is upgraded), it benches him again"
                       + (f", puts {w['bench_name']} back in {w['slot']}" if w.get("bench_name") else "")
                       + ", and watches again (it can move him in again).")
    if start and deadline and deadline != start:
        out.append(f"{w['bench_name']}'s game starts first: once it does he's locked in {w['slot']}, so the watcher stops then.")
    out.append(f"If nothing holds by {until}, it ends and nothing changes (it moves to the archive).")
    for o, why in clashes:
        if not added:
            who = "you choose which one wins when adding it"
        elif _priority(w) < _priority(o):
            who = "this one has the higher priority: it wins, and replaces the other's player if the other ran first"
        else:
            who = "the other has the higher priority: if it ran first, this one is skipped"
        out.append(f"It clashes with \"{describe(o)} → {_move_text(o)}\" ({why}): {who}.")
    out.append("The change needs the backend running and Chrome open with the extension; if it can't be sent before "
               f"{until}, the watcher fails.")
    return out


def listing() -> list[dict]:
    """Every watcher, with its scenarios (the Watchers tab's ⓘ)."""
    with _lock:
        out = []
        for w in _load():
            clashes = [(o, why) for o in _group(w) if (why := _clash(w, o))] if w["state"] in (*ACTIVE, "placed") else []
            said = _scenarios(w, datetime.fromisoformat(w["game_start"]), _deadline(w), clashes, True)
            if w["state"] in FINAL:
                ended = {"done": "made its change", "failed": "failed", "skipped": "was skipped (a higher-priority watcher won)",
                         "expired": "ended without acting (its game started)"}[w["state"]]
                said = [f"It {ended}; its last event: {(w.get('log') or ['none'])[-1]}. What it was set to do:", *said]
            out.append({**w, "scenarios": said})
        return out


def add(w: dict, place: str | None = None) -> dict:
    """w: league_id, team_id, date, player_id, player_name, nba_team, player_status, slot, bench_id,
    bench_name, bench_team, bench_locked, trigger_name, trigger_team, trigger, every_min, and optionally
    also (more conditions: [{trigger_name, trigger_team, trigger, join ("and" / "or")}]).
    place: where it goes among the watchers it clashes with: "first" (it wins) or "last".
    replaces: an edit: the id of a watcher of the same lineup still watching, which this one takes the place of
    (its priority, unless it clashes and place says otherwise)."""
    w = {**w, "also": _clean_also(w.get("also") or [])}
    if not w["also"]:
        del w["also"]
    if not w.get("permanent"):
        w.pop("permanent", None)
    old_id = w.pop("replaces", "") or ""
    if old_id:
        old = next((o for o in watchers() if o["id"] == old_id), None)
        if old is None:
            raise KeyError(f"No watcher {old_id} (it may have been removed)")
        if old["state"] != "watching" or (old["league_id"], old["date"]) != (w["league_id"], w["date"]):
            raise ValueError("That watcher can't be edited any more: it already acted or ended (add a new one)")
        w["replaces"] = old_id  # left out of the clash checks
    result = check(w)
    w.pop("replaces", None)
    if result["errors"]:
        raise ValueError("; ".join(result["errors"]))
    if result["conflicts"] and place not in ("first", "last"):
        raise ValueError("This watcher clashes with others: choose which wins")
    start, _ = game_start(w["nba_team"], w["date"])
    with _lock:
        group = sorted(_group(w), key=_priority)
        clashing = {c["id"] for c in result["conflicts"]}
        if place == "first":
            # just ahead of the first watcher it clashes with
            first = min(_priority(o) for o in group if o["id"] in clashing)
            priority = first - 0.5
        elif old_id and place is None:
            priority = next(_priority(o) for o in _load() if o["id"] == old_id)  # an edit keeps its place
        else:
            priority = max((_priority(o) for o in group), default=0) + 1
        new = {**w, "id": uuid.uuid4().hex[:8], "state": "watching", "created": _now(),
               "game_start": start.isoformat(), "deadline": result["deadline"], "priority": priority,
               "next_check": 0, "log": []}
        _log(new, f"watching until {_hm(_deadline(new))}" + (f" (edited; replaces {old_id})" if old_id else ""))
        _load()[:] = [o for o in _load() if o["id"] != old_id]
        _load().append(new)
        _renumber(new)
        _save()
    return {"watchers": watchers(), "warnings": result["warnings"]}


def _renumber(w: dict) -> None:
    """Priorities 1, 2, 3... within the watcher's lineup (league and day)."""
    for i, o in enumerate(sorted([w, *_group(w)], key=_priority), start=1):
        o["priority"] = i


def reorder(watch_id: str, step: int, among: list[str] | None = None) -> list[dict]:
    """Move a watcher up (step -1, it wins more) or down among its lineup's watchers: past the next one, or with
    among (watcher ids of its lineup, e.g. only those moving a player in), past the next one of those."""
    with _lock:
        w = next((x for x in _load() if x["id"] == watch_id), None)
        if w is None:
            raise KeyError(f"No watcher {watch_id}")
        _renumber(w)
        group = sorted([w, *_group(w)], key=_priority)
        if among is not None:
            group = [o for o in group if o["id"] in among or o is w]
        i = group.index(w)
        j = i + (1 if step > 0 else -1)
        if 0 <= j < len(group):
            group[i]["priority"], group[j]["priority"] = group[j]["priority"], group[i]["priority"]
        _save()
    return watchers()


def remove(watch_id: str) -> list[dict]:
    with _lock:
        _load()[:] = [w for w in _load() if w["id"] != watch_id]
        _save()
    return watchers()


def for_lineup(league_id: str, date: str) -> list[dict]:
    """The lineup's watchers that can still act (watching, triggered or sending)."""
    with _lock:
        return [dict(w) for w in _load() if w["league_id"] == league_id and w["date"] == date and w["state"] in ACTIVE]


def sync_auto(league_id: str, date: str, wanted: list[dict]) -> list[str]:
    """Keep the lineup's "roster if starting" watchers (auto: "ris") in line with the plan.

    wanted: watcher bodies (as for add): per player, into his spot if verified starting, and to BN if
    verified not starting (one of each, by trigger). A watching
    auto watcher that is no longer wanted, or now has a different spot or benched player, is removed;
    missing ones are added after any watcher they clash with. One that already triggered, ran or ended
    is left alone, and that player gets no new one that day. Returns why some couldn't be added.
    """
    key = lambda w: (w["player_id"], w["trigger"])  # noqa: E731
    want = {key(w): w for w in wanted}
    with _lock:
        mine = [w for w in _load() if w["league_id"] == league_id and w["date"] == date and w.get("auto") == "ris"]
        settled = {key(w) for w in mine if w["state"] != "watching"}
        keep = set()
        for w in mine:
            if w["state"] != "watching":
                continue
            new = want.get(key(w))
            if new and new["slot"] == w["slot"] and (new.get("bench_id") or "") == (w.get("bench_id") or ""):
                keep.add(key(w))
        # A changed one is replaced in place (keeping its priority); one no longer wanted goes.
        changed = {key(w): w["id"] for w in mine if w["state"] == "watching" and key(w) not in keep and key(w) in want}
        stale = [w["id"] for w in mine if w["state"] == "watching" and key(w) not in keep and key(w) not in want]
        if stale:
            _load()[:] = [w for w in _load() if w["id"] not in stale]
            _save()
    problems = []
    for k, w in want.items():
        if k in keep or k in settled:
            continue
        try:
            if k in changed:
                try:
                    add({**w, "auto": "ris", "replaces": changed[k]})
                except ValueError:  # now clashes with another: behind it
                    add({**w, "auto": "ris", "replaces": changed[k]}, place="last")
            else:
                add({**w, "auto": "ris"}, place="last")
        except ValueError as e:
            what = "bench-if-not-starting" if w["slot"] == "BN" else "starting"
            problems.append(f"{w['player_name']}: no {what} watcher ({e})")
    return problems


# --- permanent watchers: one set up on Set lineups, recreated every day his team plays ----------

PERM_PATH = DATA_DIR / "permanent_watchers.json"
PERM_SLOTS = (ANY_SLOT, "BN")  # who holds a given spot changes from day to day: only these make sense every day


def _perm_load() -> dict[str, list[dict]]:
    """{league_id: [{id, player_id, player_name, nba_team, slot, conditions, every_min}]}"""
    try:
        return json.loads(PERM_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def permanent(league_id: str | None = None) -> list[dict]:
    lists = _perm_load()
    return [t for lid, ts in lists.items() if league_id in (None, lid) for t in ts]


def _off_team(conds: list[dict], nba_team: str, known: dict[str, str]) -> list[dict]:
    """The conditions about a player of another NBA team (his team as the box scores / Yahoo rosters know it,
    else as given): on a day only one of the two teams plays, such a condition can't be checked in time."""
    return [c for c in conds if (known.get(c["trigger_name"].strip()) or c["trigger_team"]) != nba_team]


def permanent_errors(t: dict) -> list[str]:
    """Why the template can't be a permanent watcher: it has to make sense on every day his team plays, so
    every condition must be about a player of his own NBA team (who plays exactly when he does)."""
    errors = []
    conds = t.get("conditions") or []
    if not conds:
        errors.append("Add at least one condition")
    if len(conds) > MAX_CONDITIONS:
        errors.append(f"At most {MAX_CONDITIONS} conditions")
    if t.get("slot") not in PERM_SLOTS:
        errors.append("A permanent watcher can only move him into any open spot or to the bench "
                      "(who holds a given spot changes every day)")
    for c in conds:
        if not c.get("trigger_name", "").strip():
            errors.append("Name the player of every condition")
        elif c.get("trigger") not in TRIGGERS and c.get("trigger") not in LINEUP_TRIGGERS:
            errors.append(f"Unknown condition {c.get('trigger')!r}")
        elif c.get("trigger_team") not in yp.NBA_TEAM_IDS:
            errors.append(f"Pick {c['trigger_name']}'s NBA team")
    if errors:
        return errors
    known = player_teams()
    for c in _off_team(conds, t["nba_team"], known):
        team = known.get(c["trigger_name"].strip()) or c["trigger_team"]
        errors.append(f"{c['trigger_name']} plays for {team}, not {t['player_name']}'s {t['nba_team']}: on days only one "
                      "of them plays this condition can't be checked, so it can't be permanent (use a one-time watcher)")
    return errors


def add_permanent(league_id: str, t: dict) -> list[dict]:
    """t: player_id, player_name, nba_team, slot (ANY / BN), conditions [{trigger_name, trigger_team, trigger}],
    every_min. One per player per league (a new one replaces his old one). Returns the league's list."""
    t = {k: t[k] for k in ("player_id", "player_name", "nba_team", "slot")} | {
        "conditions": [{k: c[k] for k in CONDITION_KEYS} for c in (t.get("conditions") or [])[:1]]
        + _clean_also((t.get("conditions") or [])[1:]),
        "every_min": max(1.0, float(t.get("every_min") or 2))}
    errors = permanent_errors(t)
    if errors:
        raise ValueError("; ".join(errors))
    # A change keeps the id: the day's watcher that already acted still counts as that day's (none is made again);
    # one still waiting is removed and made again from the new conditions.
    old = next((x["id"] for x in permanent(league_id) if x["player_id"] == t["player_id"]), None)
    remove_permanent(league_id, t["player_id"])
    with _lock:
        lists = _perm_load()
        lists.setdefault(league_id, []).append({"id": old or uuid.uuid4().hex[:8], **t, "created": _now()})
        PERM_PATH.write_text(json.dumps(lists, indent=1, ensure_ascii=False), encoding="utf-8")
    return permanent(league_id)


def remove_permanent(league_id: str, player_id: str) -> list[dict]:
    """Drop his permanent watcher, and its watchers still waiting (one that already acted stays)."""
    with _lock:
        lists = _perm_load()
        gone = {t["id"] for t in lists.get(league_id, []) if t["player_id"] == player_id}
        if gone:
            lists[league_id] = [t for t in lists[league_id] if t["id"] not in gone]
            if not lists[league_id]:
                del lists[league_id]
            PERM_PATH.write_text(json.dumps(lists, indent=1, ensure_ascii=False), encoding="utf-8")
            _load()[:] = [w for w in _load() if not (w.get("permanent") in gone and w["state"] == "watching")]
            _save()
    return permanent(league_id)


def sync_permanent(league_id: str, team_id: str, date: str, players: list[dict]) -> list[str]:
    """The day's watchers from the league's permanent ones. players: the lineup as read (player_id, name,
    nba_team, status, playing, locked). A permanent watcher gets one watcher a day, made once his game is on the
    plan and kept whatever happens to it; none when he has no game, his game started, he left the roster, or a
    condition's player is no longer on his team (a trade: reported). Returns why some weren't made."""
    by_id = {p["player_id"]: p for p in players}
    templates = permanent(league_id)
    known = player_teams() if templates else {}
    with _lock:
        mine = [w for w in _load() if w["league_id"] == league_id and w["date"] == date and w.get("permanent")]
        have = {w["permanent"] for w in mine}
        ids = {t["id"] for t in templates}
        stale = [w["id"] for w in mine if w["state"] == "watching" and w["permanent"] not in ids]
        if stale:
            _load()[:] = [w for w in _load() if w["id"] not in stale]
            _save()
    problems = []
    for t in templates:
        p = by_id.get(t["player_id"])
        if t["id"] in have or p is None or not p.get("playing") or p.get("locked"):
            continue
        conds = t["conditions"]
        if off := _off_team(conds, p["nba_team"], known):
            problems.append(f"{p['name']}: permanent watcher not set today, {', '.join(c['trigger_name'] for c in off)} "
                            f"isn't on his team ({p['nba_team']}) any more")
            continue
        first, *more = conds
        try:
            add({"league_id": league_id, "team_id": team_id, "date": date, "player_id": p["player_id"],
                 "player_name": p["name"], "nba_team": p["nba_team"], "player_status": p.get("status") or "",
                 "slot": t["slot"], "bench_id": "", "bench_name": "", "bench_team": "", "bench_locked": False,
                 **{k: first[k] for k in CONDITION_KEYS}, "also": more, "every_min": t["every_min"], "permanent": t["id"]}, place="last")
        except ValueError as e:
            problems.append(f"{p['name']}: no permanent watcher today ({e})")
    return problems


def clear_past() -> list[dict]:
    """Remove the watchers of days before today (New York); today's and later ones stay."""
    today = datetime.now(ET).date().isoformat()
    with _lock:
        _load()[:] = [w for w in _load() if w["date"] >= today]
        _save()
    return watchers()


def clear() -> list[dict]:
    """Remove every watcher (a change already sent to Yahoo still finishes)."""
    with _lock:
        _load().clear()
        _save()
    return watchers()


# --- auto-bench: my starters ruled Out go to the bench, in every league -----------

AB_PATH = DATA_DIR / "autobench.json"
AB_HOURS_BEFORE = 6  # start checking this long before the day's first game that hasn't started
_ab: dict | None = None


def _ab_load() -> dict:
    global _ab
    if _ab is None:
        try:
            _ab = json.loads(AB_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _ab = {}
        _ab = {"enabled": False, "every_min": 3, "excluded": [], "il_pick": {}, "leagues": {}, **_ab}
        # The IL swap used to be one switch for all leagues; now a league has it when it has an il_pick
        # ({"player_id": "" = any healthy IL player, or one player}).
        if _ab.pop("il_swap", False):
            for league_id in _ab["leagues"]:
                _ab["il_pick"].setdefault(league_id, {"player_id": "", "name": ""})
    return _ab


def _ab_save() -> None:
    AB_PATH.write_text(json.dumps(_ab, indent=1, ensure_ascii=False), encoding="utf-8")


def _today() -> str:
    return datetime.now(ET).strftime("%Y-%m-%d")


def _ab_league(league_id: str) -> dict:
    return _ab_load()["leagues"].setdefault(league_id, {"state": "idle", "next_check": 0, "log": [], "benched": {}})


def _ab_window() -> tuple[bool, str]:
    """Whether checks run now: from AB_HOURS_BEFORE before the day's first game that hasn't started,
    until the last one starts."""
    data = _get_json(SCOREBOARD_URL.format(_today().replace("-", "")), 300)
    starts = [datetime.fromisoformat(e["date"].replace("Z", "+00:00")) for e in data.get("events", [])
              if e["status"]["type"]["state"] == "pre"]
    if not starts:
        return False, "no games left to start today"
    first = min(starts)
    if datetime.now(ET) < first - timedelta(hours=AB_HOURS_BEFORE):
        return False, f"checks start at {(first - timedelta(hours=AB_HOURS_BEFORE)).astimezone(ET):%H:%M} ET"
    return True, ""


def autobench() -> dict:
    """The settings and each league's state, for the Watchers tab."""
    with _lock:
        ab = _ab_load()
        leagues = []
        for lg in store.list_leagues():
            st = ab["leagues"].get(lg["league_id"], {})
            leagues.append({"league_id": lg["league_id"], "name": lg["name"],
                            "on": lg["league_id"] not in ab["excluded"],
                            "il_pick": ab["il_pick"].get(lg["league_id"]), "il_players": _il_players(lg["league_id"]),
                            **{k: st.get(k) for k in ("state", "checked", "last", "log")}})
        return {"enabled": ab["enabled"], "every_min": ab["every_min"], "window": ab.get("window", ""),
                "leagues": leagues}


def _il_players(league_id: str) -> list[dict]:
    """My players in IL/IL+ in the league: from the latest lineup read (auto-bench reads it every few minutes),
    else the league's last refresh."""
    league = store.load_league(league_id) or {}
    form = crawl.lineups.get((league_id, league.get("my_team_id")))
    if form is not None:
        rows = [(p["player_id"], p["name"], p["slot"], p.get("status", "")) for p in form["players"]]
    else:
        roster = (league.get("teams", {}).get(league.get("my_team_id"), {}) or {}).get("roster", [])
        rows = [(p["player_id"], p["name"], p.get("selected_position", ""), p.get("status", "")) for p in roster]
    return [{"player_id": i, "name": n, "slot": s, "status": st} for i, n, s, st in rows if s in ("IL", "IL+")]


def set_il_pick(league_id: str, swap: bool, player_id: str = "", name: str = "") -> dict:
    """The league's IL swap: off, or on with the IL player it brings back ("" = any healthy one)."""
    with _lock:
        picks = _ab_load()["il_pick"]
        if swap:
            picks[league_id] = {"player_id": player_id, "name": name if player_id else ""}
        else:
            picks.pop(league_id, None)
        _ab_save()
    return autobench()


def set_autobench(enabled: bool, every_min: float, excluded: list[str]) -> dict:
    with _lock:
        ab = _ab_load()
        ab.update(enabled=enabled, every_min=max(1.0, every_min), excluded=excluded)
        for league_id, st in ab["leagues"].items():
            st["next_check"] = 0  # check right away with the new settings
            if not enabled or league_id in excluded:
                st["fetch_due"] = False
                if st["state"] == "triggered":
                    st["state"] = "idle"
        _ab_save()
    return autobench()


def _ab_page(league_id: str, http_status: int, html: str, error: str) -> None:
    lg = store.load_league(league_id)
    st = _ab_league(league_id)
    st["fetch_sent"] = 0
    st["fetch_due"] = False
    st["checked"] = _now()
    if lg is None:
        return
    if http_status != 200 or not html:
        _log(st, f"Yahoo check failed: {error or f'HTTP {http_status}'}; trying again")
        return
    if yp.is_signed_out(html):
        st["last"] = "Yahoo logged out"
        _log(st, "Yahoo sent the page logged out: log in to Yahoo in the extension's Chrome profile")
        return
    form = yp.parse_lineup_form(html)
    if form is None:
        (DATA_DIR / "raw" / f"autobench_{league_id}.html").write_text(html, encoding="utf-8")
        st["last"] = "no lineup form"
        _log(st, f"no lineup form on the team page (see data/raw/autobench_{league_id}.html)")
        return
    crawl.lineups[(league_id, lg["my_team_id"])] = form  # the Lineup tab shows the latest read
    day = form["date"]
    # Each player's status at the previous check (this day or the one before): only a change
    # from not Out to Out counts, never a player who was already Out when first seen.
    seen = st.get("seen") or {}
    yesterday = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    before = seen.get("status", {}) if seen.get("date") in (day, yesterday) else {}
    st["seen"] = {"date": day, "status": {p["player_id"]: p.get("status", "") for p in form["players"]}}
    playing = [p for p in form["players"]
               if p["slot"] not in INACTIVE_SLOTS and not p["locked"] and p.get("opponent")]
    turned = lambda i: i in before and before[i] not in OUT_STATUSES  # noqa: E731
    # With the IL swap: a BN player turning Out counts too, when a healthy IL player could take his place today.
    bn_out = []
    pick = _ab_load()["il_pick"].get(league_id)
    if pick is not None and il_swap_moves(form, [p["player_id"] for p in form["players"] if p["slot"] == "BN"],
                                          [pick["player_id"]] if pick["player_id"] else None):
        bn_out = [p["player_id"] for p in form["players"] if p["slot"] == "BN" and not p["locked"]
                  and p.get("status") in OUT_STATUSES and turned(p["player_id"])
                  and p["player_id"] not in st["benched"].get(day, [])]
    if not playing and not bn_out:
        # Never end the day here: the lineup can still change (Set lineups, a watcher, by hand) and put a player
        # with a game in later. Checks go on until the day's last game starts (_ab_window).
        st["last"] = "no starter with a game still to start right now; checking until the last tip-off"
        if st.get("idle_day") != day:
            st["idle_day"] = day
            _log(st, f"{day}: no starter with a game still to start right now; checks go on in case the lineup changes")
        return
    names = {p["player_id"]: p["name"] for p in form["players"]}
    out_now = bench_out_moves(form)
    skip = st["benched"].get(day, [])  # benched once today, then put back in by hand
    out = [i for i in out_now if turned(i) and i not in skip] + bn_out
    already = [names[i] for i in out_now if i not in out]
    st["last"] = (f"turned Out: {', '.join(names[i] for i in out)}" if out
                  else f"{len(playing)} starters to play, none turned Out")
    if already:
        st["last"] += f" (left alone, Out before or benched once: {', '.join(already)})"
    if out and st["state"] == "idle":
        st["state"] = "triggered"
        st["date"] = day
        st["pending"] = list(out)
        _log(st, f"Yahoo changed {', '.join(f'{names[i]} ({before[i] or 'healthy'} → {form_status(form, i)})' for i in out)}; "
                 + ("benching, then swapping in a healthy IL player" if pick is not None else "benching"))


def form_status(form: dict, player_id: str) -> str:
    return next((p.get("status", "") for p in form["players"] if p["player_id"] == player_id), "")


def _ab_tick() -> None:
    ab = _ab_load()
    for league_id, st in ab["leagues"].items():
        if st["state"] == "sending":
            result = _run_outcome(st, league_id)
            if result == "retry":
                st["state"] = "triggered"
            elif result is not None:
                st["state"] = "idle"
                if result["state"] == "changed":  # don't bench them again today if put back in by hand
                    st["benched"] = {st["date"]: st["benched"].get(st["date"], []) + st.get("pending", [])}
                _log(st, result["message"])
    if not ab["enabled"]:
        return
    ok, why = _ab_window()
    ab["window"] = why
    if not ok:
        return
    for lg in store.list_leagues():
        st = _ab_league(lg["league_id"])
        if (lg["league_id"] not in ab["excluded"] and st["state"] == "idle"
                and time.time() >= st.get("next_check", 0)):
            st["next_check"] = time.time() + 60 * float(ab["every_min"])
            st["fetch_due"] = True


def _ab_poll(busy_leagues: set[str], may_send: bool) -> tuple[list[dict], list[dict]]:
    """Auto-bench's part of a poll: team pages to download, and benchings to send (leagues not
    already taken by a watcher in this run)."""
    ab = _ab_load()
    fetches, lineups = [], []
    for lg in store.list_leagues():
        league_id = lg["league_id"]
        st = ab["leagues"].get(league_id)
        if st is None:
            continue
        if st.get("fetch_due") and time.time() - st.get("fetch_sent", 0) > FETCH_RETRY_S:
            st["fetch_sent"] = time.time()
            fetches.append({"id": f"ab-{league_id}", "url": yp.team_url(league_id, lg["my_team_id"], _today())})
        if may_send and st["state"] == "triggered" and league_id not in busy_leagues:
            st["state"] = "sending"
            st["sent_at"] = time.time()
            lineups.append({"league_id": league_id, "team_id": lg["my_team_id"], "date": st["date"],
                            "watch": {"bench_out": True, "only": st.get("pending", []),
                                      "il_swap": league_id in ab["il_pick"], **_il_back(ab, league_id)}})
    return fetches, lineups


def _il_back(ab: dict, league_id: str) -> dict:
    pick = ab["il_pick"].get(league_id)
    return {"il_back": [pick["player_id"]], "il_back_name": pick["name"]} if pick and pick["player_id"] else {}


# --- the loop --------------------------------------------------------------------

# One-off lookups from the Watchers tab's "Check on Yahoo" button: {id: {league_id, name, sent, result}}.
_tests: dict[str, dict] = {}


def test(league_id: str, name: str, nba_team: str, trigger: str = "out") -> str:
    """Queue a one-off lookup of a player's status (no watcher, no lineup change); returns its id.
    Yahoo lookups go through the extension; a starting-lineup one is answered right away."""
    if nba_team not in yp.NBA_TEAM_IDS:
        raise ValueError(f"Pick {name}'s NBA team")
    test_id = "test-" + uuid.uuid4().hex[:8]
    result = None
    if trigger in LINEUP_TRIGGERS:
        result = "BasketballMonster: " + lineup_status(name, nba_team, bbm_lineups(max_age=0))[1]
    with _lock:
        _tests[test_id] = {"league_id": league_id, "name": name, "team": nba_team, "sent": 0, "result": result}
    return test_id


def test_result(test_id: str) -> dict:
    t = _tests.get(test_id)
    if t is None:
        raise KeyError(f"No lookup {test_id}")
    return {"name": t["name"], "result": t["result"]}


def _test_page(t: dict, http_status: int, html: str, error: str) -> None:
    if http_status != 200 or not html:
        t["result"] = f"Yahoo check failed: {error or f'HTTP {http_status}'}"
    elif yp.is_signed_out(html):
        t["result"] = "Yahoo sent the page logged out: log in to Yahoo in the extension's Chrome profile"
    else:
        (DATA_DIR / "raw" / "watch_test.html").write_text(html, encoding="utf-8")
        status = yahoo_status(html, t["name"])
        t["result"] = (f"{t['name']} isn't among {t['team']}'s players on Yahoo (see data/raw/watch_test.html)"
                       if status is None
                       else f"Yahoo shows {t['name']} as {status or 'healthy (no status mark)'}")


def page(watch_id: str, http_status: int, html: str, error: str = "") -> None:
    """The extension's download of a watcher's Players search (called from /api/watch/page)."""
    with _lock:
        if watch_id in _tests:
            _test_page(_tests[watch_id], http_status, html, error)
            return
        if watch_id.startswith("st-"):
            stattracker.page(watch_id[3:], http_status, html, error)
            return
        if watch_id.startswith("ab-"):
            _ab_page(watch_id[3:], http_status, html, error)
            _ab_save()
            return
        base, _, index = watch_id.partition("+")
        w = next((x for x in _load() if x["id"] == base), None)
        conds = conditions(w) if w else []
        i = int(index) if index.isdigit() else 0
        if i >= len(conds):
            return
        c = conds[i]
        c["fetch_sent"] = 0
        c["fetch_due"] = False
        w["checked"] = _now()
        if http_status != 200 or not html:
            _log(w, f"Yahoo check failed: {error or f'HTTP {http_status}'}; trying again")
        elif yp.is_signed_out(html):
            c["last_status"] = "Yahoo logged out"
            _log(w, "Yahoo sent the page logged out: log in to Yahoo in the extension's Chrome profile")
        else:
            (DATA_DIR / "raw" / f"watch_{watch_id}.html").write_text(html, encoding="utf-8")
            status = yahoo_status(html, c["trigger_name"])
            if status is None:
                c["last_status"] = "not found on Yahoo"
                c["met"] = False
                _log(w, f"{c['trigger_name']} isn't among {c['trigger_team']}'s players on Yahoo "
                        f"(see data/raw/watch_{watch_id}.html)")
            else:
                c["last_status"] = status or "healthy"
                was, c["met"] = c.get("met"), status_met(c["trigger"], status)
                _react(w, was, c["met"], f"Yahoo shows {c['trigger_name']} as {status or 'healthy'}")
        _save()


def _run_outcome(item: dict, league_id: str) -> dict | str | None:
    """Where a change handed to the extension stands: None while it's pending, "retry" if it never
    ran or was replaced (ask again), else the league's result {state, message}."""
    started = crawl.status.started_at or 0
    if started < item.get("sent_at", 0) - 1:  # the extension hasn't started this run yet
        return "retry" if time.time() - item.get("sent_at", 0) > 120 else None  # busy, or Chrome closed
    if crawl.status.state == "running":
        return None
    return crawl.lineup_results.get(league_id) or "retry"


def _follow_run(w: dict) -> None:
    """A watcher whose change the extension is running: record the outcome once the run ends."""
    result = _run_outcome(w, w["league_id"])
    if result == "retry":
        w["state"] = "triggered"
    elif result is not None and result["state"] == "no_spot":
        # Nothing was sent: watch again, and once its conditions hold at a later check, try again.
        w["state"] = "watching"
        w["next_check"] = time.time() + 60 * float(w.get("every_min") or 2)
        _log(w, f"{result['message']}; watching again until {_hm(_deadline(w))} in case a spot opens")
    elif result is not None and w.pop("undo", False):
        if result["state"] == "changed":
            # Back to watching: if its conditions hold again before tip-off it moves him in again.
            w["state"] = "watching"
            w["next_check"] = 0
        else:  # still in: tried again at the next check that finds the conditions unmet
            w["state"] = "placed"
        _log(w, result["message"])
    elif result is not None:
        if result["state"] == "changed" and _keeps_checking(w) and datetime.now(ET) < _deadline(w):
            w["state"] = "placed"
            _log(w, f"{result['message']}; its conditions are still checked until {_hm(_deadline(w))}")
        else:
            _finish(w, "done" if result["state"] == "changed" else "failed")
            _log(w, result["message"])


def _check_lineup(w: dict, lineups: dict | Exception) -> None:
    """The watcher's starting-lineup conditions, checked on the BasketballMonster page read for this tick."""
    w["checked"] = _now()
    for c in conditions(w):
        if c["trigger"] not in LINEUP_TRIGGERS:
            continue
        if w["date"] != _today():  # the page only has today's games
            c["last_status"] = f"waiting for {w['date']}"
            continue
        if isinstance(lineups, Exception):
            _log(w, f"BasketballMonster check failed: {lineups}; trying again")
            return
        starts, text = lineup_status(c["trigger_name"], c["trigger_team"], lineups)
        c["last_status"] = text
        if starts is None:  # projected only: what's known stays
            continue
        # A verified lineup that doesn't match keeps it watching until the game starts: it can still change (late scratch).
        was, c["met"] = c.get("met"), starts == (c["trigger"] == "starts")
        _react(w, was, c["met"], f"BasketballMonster's verified lineup: {c['trigger_name']} "
                                 + ("is starting" if starts else "isn't starting"))


def _deadline_reason(w: dict) -> str:
    if w.get("deadline") and w["deadline"] != w["game_start"]:
        return f"{w['bench_name']}'s game started (he's locked in {w['slot']})"
    return f"{w['player_name']}'s game started"


def _tick() -> None:
    due = lambda w: w["state"] in ("watching", "placed") and time.time() >= w.get("next_check", 0)  # noqa: E731
    reads_bbm = lambda w: any(c["trigger"] in LINEUP_TRIGGERS for c in conditions(w))  # noqa: E731
    lineups: dict | Exception = {}
    if any(due(w) and reads_bbm(w) for w in watchers()):  # download outside the lock: other requests wait on it
        try:
            lineups = bbm_lineups()
        except Exception as e:
            lineups = e
    with _lock:
        changed = _purge_archive()
        for w in _load():
            try:
                if w["state"] == "watching" and datetime.now(ET) >= _deadline(w):
                    _finish(w, "expired")
                    _log(w, f"{_deadline_reason(w)}; {describe(w)} didn't happen, nothing changed")
                    changed = True
                elif w["state"] == "placed" and datetime.now(ET) >= _deadline(w):
                    _finish(w, "done")
                    _log(w, f"{_deadline_reason(w)}; {w['player_name']} stays in")
                    changed = True
                elif due(w):
                    w["next_check"] = time.time() + 60 * float(w.get("every_min") or 2)
                    for c in conditions(w):
                        if c["trigger"] == ALWAYS:
                            was, c["met"] = c.get("met"), True
                            c["last_status"] = "looking for an open spot"
                            _react(w, was, True, "looking for an open spot")
                        elif c["trigger"] not in LINEUP_TRIGGERS:
                            c["fetch_due"] = True  # the extension downloads it at its next poll
                    if reads_bbm(w):
                        _check_lineup(w, lineups)
                    changed = True
                elif w["state"] == "sending":
                    _follow_run(w)
                    changed = True
                elif w["state"] == "triggered" and datetime.now(ET) >= _deadline(w):
                    if w.pop("undo", False):  # too late to bench him again: he plays
                        _finish(w, "done")
                        _log(w, f"{_deadline_reason(w)} before he could be benched again; {w['player_name']} stays in")
                        changed = True
                        continue
                    _finish(w, "failed")
                    _log(w, f"{_deadline_reason(w)} before the extension made the change (is Chrome open?)")
                    changed = True
            except Exception as e:  # a feed being down shouldn't stop the other watchers
                _log(w, f"check failed: {e}")
                changed = True
        if changed:
            _save()
        try:
            _ab_tick()
        except Exception as e:
            _ab_load()["window"] = f"check failed: {e}"
        _ab_save()


def _loop() -> None:
    while True:
        _tick()
        time.sleep(TICK_S)


def start() -> None:
    threading.Thread(target=_loop, daemon=True, name="watchers").start()


def poll() -> dict:
    """The extension asks every 30 s: Yahoo pages to download for checks, and lineup changes to make
    now (only when no other Yahoo run is going)."""
    with _lock:
        fetches = []
        for test_id, t in _tests.items():
            if t["result"] is None and time.time() - t["sent"] > FETCH_RETRY_S:
                t["sent"] = time.time()
                fetches.append({"id": test_id, "url": yp.team_players_url(t["league_id"], t["team"])})
        for w in _load():
            if w["state"] not in ("watching", "placed"):
                continue
            for i, c in enumerate(conditions(w)):
                if c.get("fetch_due") and time.time() - c.get("fetch_sent", 0) > FETCH_RETRY_S:
                    c["fetch_sent"] = time.time()
                    fetches.append({"id": _fetch_id(w, i), "url": yp.team_players_url(w["league_id"], c["trigger_team"])})
        due = sorted((w for w in _load() if w["state"] == "triggered"), key=_priority)
        may_send = crawl.status.state != "running"
        # One run per league: its highest-priority triggered watcher, then auto-bench in the others.
        lineups, seen = [], set()
        for w in due if may_send else []:
            if w["league_id"] in seen:
                continue
            group = _group(w)
            if w.get("undo"):  # its conditions stopped holding: bench him, and put back the player he replaced
                seen.add(w["league_id"])
                w["state"] = "sending"
                w["sent_at"] = time.time()
                _log(w, "the extension is benching him again")
                lineups.append({"league_id": w["league_id"], "team_id": w["team_id"], "date": w["date"], "watch": {
                    "player_id": w["player_id"], "slot": "BN", "bench_id": "", "restore_id": w.get("bench_id") or "",
                    "protected": [], "may_bench": [], "bumpable": [], "reserve": []}})
                continue
            # A higher-priority watcher that already made a clashing change wins: skip this one.
            winner = next((o for o in group if o["state"] in PLACED and _priority(o) < _priority(w) and _clash(w, o)), None)
            if winner is not None:
                _finish(w, "skipped")
                _log(w, f"skipped: a higher-priority watcher already did {_move_text(winner)} ({_clash(w, winner)})")
                continue
            seen.add(w["league_id"])
            w["state"] = "sending"
            w["sent_at"] = time.time()
            _log(w, "the extension is sending the change to Yahoo")
            done = [o for o in group if o["state"] in PLACED and o["slot"] != "BN" and o["player_id"] != w["player_id"]]
            # Players still waiting for their own "any open spot" watcher: keep room for them, by priority.
            waiting = [o["player_id"] for o in sorted(group, key=_priority) if o["slot"] == ANY_SLOT
                       and o["state"] in ACTIVE and o["player_id"] != w["player_id"]]
            lineups.append({"league_id": w["league_id"], "team_id": w["team_id"], "date": w["date"], "watch": {
                "player_id": w["player_id"], "slot": w["slot"], "bench_id": w.get("bench_id") or "",
                # players higher-priority watchers put in: never moved by this one
                "protected": [o["player_id"] for o in done if _priority(o) < _priority(w)],
                # players lower-priority watchers put into this spot: this one may bench them
                "may_bench": [o["player_id"] for o in done if _priority(o) > _priority(w) and o["slot"] == w["slot"]],
                # any player a lower-priority watcher put in: benched only if this one's player fits no other way
                "bumpable": [o["player_id"] for o in sorted(done, key=_priority) if _priority(o) > _priority(w)],
                "reserve": list(dict.fromkeys(waiting)),
                # an "any open spot" pick finding him active already (the plan wasn't applied yet): keeps watching
                **({"wait_if_active": True} if w["trigger"] == ALWAYS else {}),
            }})
        ab_fetches, ab_lineups = _ab_poll(seen, may_send)
        _save()
        _ab_save()
        return {"fetches": fetches + ab_fetches + stattracker.poll_fetches(), "lineups": lineups + ab_lineups}
