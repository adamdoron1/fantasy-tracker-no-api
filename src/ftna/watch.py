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

Watchers are saved in data/watchers.json (auto-bench in data/autobench.json), so they survive a backend restart; checks only run
while the backend runs, and the change only goes through while Chrome (with the extension) is open.
"""
import json
import threading
import time
import uuid
from datetime import datetime, timedelta

import duckdb
import requests

from ftna import store, yahoo_pages as yp
from ftna.config import DATA_DIR, DB_PATH
from ftna.crawl import ET, INACTIVE_SLOTS, OUT_STATUSES, bench_out_moves, crawl
from ftna.tracker.rest_of_season_projector import _normalize_name

PATH = DATA_DIR / "watchers.json"
SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={}"
# ESPN's live abbreviations that Yahoo spells differently.
_ESPN_TO_YAHOO = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}
# Yahoo's status marks per trigger.
TRIGGERS = {
    "out": {"O", "INJ", "SUSP", "NA", "IR", "IR+"},
    "out_or_gtd": {"O", "INJ", "SUSP", "NA", "IR", "IR+", "GTD", "DTD", "Q", "D"},
}
FETCH_RETRY_S = 90  # ask the extension again if a page it was given hasn't come back by then
ACTIVE = ("watching", "triggered", "sending")
TICK_S = 20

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
    return _watchers


def _save() -> None:
    PATH.write_text(json.dumps(_watchers, indent=1, ensure_ascii=False), encoding="utf-8")


def _now() -> str:
    return datetime.now(ET).isoformat(timespec="seconds")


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


def add(w: dict) -> list[dict]:
    """w: league_id, team_id, date, player_id, player_name, nba_team, slot, bench_id, bench_name,
    trigger_name, trigger_team, trigger (out | out_or_gtd), every_min."""
    if w["trigger"] not in TRIGGERS:
        raise ValueError(f"Unknown trigger {w['trigger']!r}")
    if w.get("trigger_team") not in yp.NBA_TEAM_IDS:
        raise ValueError(f"Pick {w['trigger_name']}'s NBA team")
    start, state = game_start(w["nba_team"], w["date"])
    if start is None:
        raise ValueError(f"{w['player_name']} ({w['nba_team']}) has no game on {w['date']}")
    if state != "pre":
        raise ValueError(f"{w['player_name']}'s game on {w['date']} has already started")
    with _lock:
        new = {**w, "id": uuid.uuid4().hex[:8], "state": "watching", "created": _now(),
               "game_start": start.isoformat(), "next_check": 0, "log": []}
        _log(new, f"watching; {w['player_name']}'s game starts {start.astimezone(ET):%H:%M} ET")
        _load().append(new)
        _save()
    return watchers()


def remove(watch_id: str) -> list[dict]:
    with _lock:
        _load()[:] = [w for w in _load() if w["id"] != watch_id]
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
        _ab = {"enabled": False, "every_min": 3, "excluded": [], "leagues": {}, **_ab}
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
                            **{k: st.get(k) for k in ("state", "checked", "last", "log")}})
        return {"enabled": ab["enabled"], "every_min": ab["every_min"], "window": ab.get("window", ""),
                "leagues": leagues}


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
    if not playing:
        st["done_date"] = day
        st["last"] = "all starters' games started"
        _log(st, f"done for {day}: no starter with a game still to start")
        return
    names = {p["player_id"]: p["name"] for p in form["players"]}
    out_now = bench_out_moves(form)
    skip = st["benched"].get(day, [])  # benched once today, then put back in by hand
    out = [i for i in out_now if i in before and before[i] not in OUT_STATUSES and i not in skip]
    already = [names[i] for i in out_now if i not in out]
    st["last"] = (f"turned Out: {', '.join(names[i] for i in out)}" if out
                  else f"{len(playing)} starters to play, none turned Out")
    if already:
        st["last"] += f" (left alone, Out before or benched once: {', '.join(already)})"
    if out and st["state"] == "idle":
        st["state"] = "triggered"
        st["date"] = day
        st["pending"] = list(out)
        _log(st, f"Yahoo changed {', '.join(f'{names[i]} ({before[i] or 'healthy'} → {form_status(form, i)})' for i in out)}; benching")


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
        if (lg["league_id"] not in ab["excluded"] and st["state"] == "idle" and st.get("done_date") != _today()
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
                            "watch": {"bench_out": True, "only": st.get("pending", [])}})
    return fetches, lineups


# --- the loop --------------------------------------------------------------------

# One-off lookups from the Watchers tab's "Check on Yahoo" button: {id: {league_id, name, sent, result}}.
_tests: dict[str, dict] = {}


def test(league_id: str, name: str, nba_team: str) -> str:
    """Queue a one-off Yahoo lookup of a player's status (no watcher, no lineup change); returns its id."""
    if nba_team not in yp.NBA_TEAM_IDS:
        raise ValueError(f"Pick {name}'s NBA team")
    test_id = "test-" + uuid.uuid4().hex[:8]
    with _lock:
        _tests[test_id] = {"league_id": league_id, "name": name, "team": nba_team, "sent": 0, "result": None}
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
        if watch_id.startswith("ab-"):
            _ab_page(watch_id[3:], http_status, html, error)
            _ab_save()
            return
        w = next((x for x in _load() if x["id"] == watch_id), None)
        if w is None:
            return
        w["fetch_sent"] = 0
        w["fetch_due"] = False
        w["checked"] = _now()
        if http_status != 200 or not html:
            _log(w, f"Yahoo check failed: {error or f'HTTP {http_status}'}; trying again")
        elif yp.is_signed_out(html):
            w["last_status"] = "Yahoo logged out"
            _log(w, "Yahoo sent the page logged out: log in to Yahoo in the extension's Chrome profile")
        else:
            (DATA_DIR / "raw" / f"watch_{watch_id}.html").write_text(html, encoding="utf-8")
            status = yahoo_status(html, w["trigger_name"])
            if status is None:
                w["last_status"] = "not found on Yahoo"
                _log(w, f"{w['trigger_name']} isn't among {w['trigger_team']}'s players on Yahoo "
                        f"(see data/raw/watch_{watch_id}.html)")
            else:
                w["last_status"] = status or "healthy"
                if w["state"] == "watching" and status in TRIGGERS[w["trigger"]]:
                    w["state"] = "triggered"
                    _log(w, f"Yahoo shows {w['trigger_name']} as {status}; moving {w['player_name']} to {w['slot']}")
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
    elif result is not None:
        w["state"] = "done" if result["state"] == "changed" else "failed"
        _log(w, result["message"])


def _tick() -> None:
    with _lock:
        changed = False
        for w in _load():
            try:
                if w["state"] == "watching" and datetime.now(ET) >= datetime.fromisoformat(w["game_start"]):
                    w["state"] = "expired"
                    _log(w, f"{w['player_name']}'s game started; {w['trigger_name']} wasn't ruled out, nothing changed")
                    changed = True
                elif w["state"] == "watching" and time.time() >= w.get("next_check", 0):
                    w["next_check"] = time.time() + 60 * float(w.get("every_min") or 2)
                    w["fetch_due"] = True
                    changed = True
                elif w["state"] == "sending":
                    _follow_run(w)
                    changed = True
                elif w["state"] == "triggered" and datetime.now(ET) >= datetime.fromisoformat(w["game_start"]):
                    w["state"] = "failed"
                    _log(w, "the game started before the extension made the change (is Chrome open?)")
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
            if (w["state"] == "watching" and w.get("fetch_due")
                    and time.time() - w.get("fetch_sent", 0) > FETCH_RETRY_S):
                w["fetch_sent"] = time.time()
                fetches.append({"id": w["id"], "url": yp.team_players_url(w["league_id"], w["trigger_team"])})
        due = [w for w in _load() if w["state"] == "triggered"]
        may_send = crawl.status.state != "running"
        # One run per league: the first triggered watcher of each, then auto-bench in the others.
        lineups, seen = [], set()
        for w in due if may_send else []:
            if w["league_id"] in seen:
                continue
            seen.add(w["league_id"])
            w["state"] = "sending"
            w["sent_at"] = time.time()
            _log(w, "the extension is sending the change to Yahoo")
            lineups.append({"league_id": w["league_id"], "team_id": w["team_id"], "date": w["date"],
                            "watch": {"player_id": w["player_id"], "slot": w["slot"], "bench_id": w.get("bench_id") or ""}})
        ab_fetches, ab_lineups = _ab_poll(seen, may_send)
        _save()
        _ab_save()
        return {"fetches": fetches + ab_fetches, "lineups": lineups + ab_lineups}
