"""Projecting the rest of this week's head-to-head matchup, with today's rosters.

For each remaining day, each team's lineup is set the way the H2H lineup
planner does it: players with a game fill the active slots they're eligible
for, higher total z first; players out (O, INJ, SUSP, NA) or on IL sit. Every
started player adds his per-game stats (blended as on the NBA data tab).
Those add to the week's totals so far from Yahoo's matchup page, and each
category goes to the higher total (fewer turnovers wins).
"""
from datetime import date, datetime, timedelta

from ftna import balance, names, store
from ftna.crawl import ET
from ftna.scraped_league import _made_attempted, _number
from ftna.services import _OUT_STATUSES, _YAHOO_TO_ESPN, _teams_playing, _z_lookup, player_stats
from ftna.stats_source import name_key
from ftna.tracker.schedule_planner import _player_eligible_for_slot

CATEGORIES = ["FG%", "FT%", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"]
# Matchup column -> per-game stat in player_stats()
_COUNTING = {"3PTM": "three_ptm", "PTS": "points", "REB": "rebounds", "AST": "assists",
             "ST": "steals", "BLK": "blocks", "TO": "turnovers"}
_SHOOTING = {"FG%": ("FG_RAW", "fgm", "fga"), "FT%": ("FT_RAW", "ftm", "fta")}
_INACTIVE_SLOTS = {"IL", "IL+", "NA"}


def default_include_today() -> bool:
    """Yahoo's week totals pick up today's games once they're played, so today
    is projected only before the usual 7 pm Eastern tip-off."""
    return datetime.now(ET).hour < 19


def _week_dates(matchup: dict) -> tuple[date, date, bool]:
    """(start, end, found_on_page). Without dates on the page, assume the
    Monday-to-Sunday week containing today."""
    if matchup.get("dates"):
        start, end = matchup["dates"]
        return date.fromisoformat(start), date.fromisoformat(end), True
    today = datetime.now(ET).date()
    monday = today - timedelta(days=today.weekday())
    return monday, monday + timedelta(days=6), False


def _now_totals(stats: dict) -> dict:
    """The matchup page's week-to-date numbers: counting stats, plus makes and
    attempts when the page shows them (else only the percentage)."""
    out = {}
    for cat in _COUNTING:
        out[cat] = _number(stats.get(cat, 0))
    for cat, (raw, made, att) in _SHOOTING.items():
        if raw in stats:
            out[made], out[att] = _made_attempted(stats[raw])
        out[cat] = _number(stats.get(cat, 0))
    return out


def project(league_id: str, include_today: bool | None = None) -> dict:
    data = store.load_league(league_id)
    if data is None:
        raise KeyError(f"League {league_id} hasn't been refreshed from Yahoo yet")
    if "head" not in data.get("scoring_type", "").lower():
        raise ValueError("Matchup projections are for head-to-head leagues")
    matchup = data.get("matchup")
    if not matchup or len(matchup.get("team_ids", [])) != 2:
        raise ValueError("This week's matchup hasn't been read yet; refresh this league from Yahoo")
    include_today = default_include_today() if include_today is None else include_today
    warnings = list(data.get("warnings", []))

    start, end, found = _week_dates(matchup)
    if not found:
        warnings.append(f"Week dates not on the matchup page; assuming {start} to {end}")
    today = datetime.now(ET).date()
    first = max(start, today if include_today else today + timedelta(days=1))
    days = [first + timedelta(n) for n in range((end - first).days + 1)]

    stats = player_stats()
    z = _z_lookup(stats) if not stats.empty else {}
    z_unknown = min(z.values()) - 1 if z else 0.0
    per_game = {name_key(r["player_name"]): r for r in stats.to_dict("records")}
    slot_counts = {s: n for s, n in data.get("settings", {}).get("roster_positions", {}).items() if s in balance.ACTIVE}
    slot_counts["BN"] = 0  # the planner gives the bench room for everyone

    teams = []
    for team_id in matchup["team_ids"]:
        team = names.translate_league(data)["teams"].get(team_id, {})
        roster = team.get("roster", [])
        if not roster:
            warnings.append(f"No roster saved for team {team_id}; refresh this league from Yahoo")
        rest = {cat: 0.0 for cat in _COUNTING} | {"fgm": 0.0, "fga": 0.0, "ftm": 0.0, "fta": 0.0}
        games = benched = 0
        no_stats: set[str] = set()
        for d in days:
            playing_teams = _teams_playing(d.isoformat())
            players = []
            for p in roster:
                if p.get("selected_position") in _INACTIVE_SLOTS or p.get("status") in _OUT_STATUSES:
                    continue
                key = name_key(p["name"])
                options = [s for s in slot_counts if s != "BN" and _player_eligible_for_slot(p.get("eligible_positions", []), s)]
                players.append({
                    "player_id": p["player_id"], "name": p["name"], "slot": "BN", "options": options + ["BN"],
                    "locked": False, "out": False, "z": z.get(key, z_unknown),
                    "playing": _YAHOO_TO_ESPN.get(p.get("editorial_team_abbr", ""), p.get("editorial_team_abbr", "")) in playing_teams,
                })
            if not players:
                continue
            day_plan = balance.plan(players, slot_counts, None)
            benched += len(day_plan["benched"])
            for p in players:
                if not p["playing"] or day_plan["assign"][p["player_id"]] not in balance.ACTIVE:
                    continue
                row = per_game.get(name_key(p["name"]))
                if row is None:
                    no_stats.add(p["name"])
                    continue
                games += 1
                for cat, col in _COUNTING.items():
                    rest[cat] += row[col]
                for col in ("fgm", "fga", "ftm", "fta"):
                    rest[col] += row[col]
        now = _now_totals(matchup.get("stats", {}).get(team_id, {}))
        final = {cat: now[cat] + rest[cat] for cat in _COUNTING}
        for cat, (_, made, att) in _SHOOTING.items():
            if att in now:
                final[cat] = (now[made] + rest[made]) / (now[att] + rest[att]) if now[att] + rest[att] else 0.0
            else:  # the page showed only the percentage: the rest of the week stands alone
                final[cat] = rest[made] / rest[att] if rest[att] else now[cat]
                warnings.append(f"{cat}: the matchup page had no makes/attempts, so the projection uses the remaining games only")
        rest_pct = {cat: (rest[m] / rest[a] if rest[a] else None) for cat, (_, m, a) in _SHOOTING.items()}
        teams.append({"team_id": team_id, "name": team.get("name", team_id), "now": now, "rest": rest | rest_pct,
                      "final": final, "games_left": games, "benched_games": benched, "no_stats": sorted(no_stats)})

    rows, score = [], [0, 0, 0]
    for cat in CATEGORIES:
        a, b = teams[0]["final"][cat], teams[1]["final"][cat]
        leader = None if a == b else (0 if (a < b if cat == "TO" else a > b) else 1)
        score[2 if leader is None else leader] += 1
        rows.append({"category": cat, "now": [t["now"][cat] for t in teams], "rest": [t["rest"][cat] for t in teams],
                     "final": [a, b], "leader": leader})
    return {
        "week": matchup.get("week"), "dates": [start.isoformat(), end.isoformat()], "include_today": include_today,
        "days": [d.isoformat() for d in days], "teams": [{k: v for k, v in t.items() if k not in ("now", "rest", "final")} for t in teams],
        "categories": rows, "score": score, "warnings": sorted(set(warnings)),
    }
