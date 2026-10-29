"""Feature logic: thin wrappers over the tracker's code, returning JSON-ready dicts.

Mirrors the tracker's server/app.py and its notebook panels, with
ScrapedLeague standing in for the Yahoo API.
"""
import copy
import threading
import time
import traceback
from datetime import datetime, timedelta

import duckdb
import pandas as pd

from ftna import balance, names, stats_source, store
from ftna.config import DB_PATH, SCHEDULE_SEASON_YEAR, SEASON_START
from ftna.crawl import ET, crawl
from ftna.scraped_league import AllLeaguesPlayers, league_data
from ftna.stats_source import player_stats, shared
from ftna.tracker.injury_tracker import load_injuries_from_db, refresh_injury_data_from_bbm
from ftna.tracker.league_data import YAHOO_TO_STANDARD, LeagueData
from ftna.tracker.pricing import calculate_total_z, calculate_z_scores, merge_prices_with_stats
from ftna.tracker.rest_of_season_projector import (
    calculate_projected_standings,
    compute_player_data,
    compute_replacement_stats,
    project_rest_of_season,
)
from ftna.tracker.schedule_planner import (
    SLOT_ORDER,
    _normalize_name,
    compute_season_schedule,
    get_initial_slot_usage_from_yahoo,
    get_league_position_slots,
    get_schedule_by_date,
    get_user_roster_with_positions,
    infer_slot_counts_from_roster,
)

STANDINGS_CATS = ["FG%", "FT%", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"]


def records(df: pd.DataFrame) -> list[dict]:
    """DataFrame rows as dicts, NaN -> None."""
    return df.astype(object).where(df.notna(), None).to_dict(orient="records")


# --- leagues and standings ---------------------------------------------------

def leagues() -> list[dict]:
    out = []
    for lg in store.list_leagues():
        teams = lg.get("teams", {})
        out.append({
            "id": lg["league_id"],
            "name": lg.get("name", lg["league_id"]),
            "scoring_type": lg.get("scoring_type", ""),
            "my_team": teams.get(lg.get("my_team_id"), {}).get("name"),
            "my_team_id": lg.get("my_team_id"),
            "num_teams": len(teams),
            "fetched_at": lg.get("fetched_at"),
            "warnings": lg.get("warnings", []),
        })
    return out


COUNTING_CATS = {"3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"}  # divided by GP per game


def standings(league_id: str, per_game: bool = False) -> dict:
    """Season standings with roto points per category.

    Totals use Yahoo's own roto points when the standings page had them: they
    rank percentages on exact makes/attempts, which the rounded rates here
    can't. Per game divides the counting stats by GP and re-ranks them;
    FG% and FT% are the same either way and keep Yahoo's points.
    """
    ld = league_data(league_id)
    if ld.team_stats_df.empty:
        return {"teams": [], "categories": [], "my_team": ld.my_team_name, "game_cap": ld.game_cap,
                "team_names": sorted(ld.rosters), "per_game": per_game}
    df = ld.team_stats_df.copy()
    cats = [c for c in STANDINGS_CATS if c in df.columns]
    data = store.load_league(league_id) or {}
    yahoo_points = {r["Team"]: data.get("team_points", {}).get(r["team_id"])
                    for r in data.get("team_stats", [])}
    has_yahoo = bool(cats) and all(yahoo_points.get(t) for t in df["Team"])
    if per_game:
        if "GP" not in df.columns:
            raise ValueError("Yahoo's standings page has no GP column, so per-game standings aren't available")
        gp = df["GP"].where(df["GP"] > 0)  # no games yet: no per-game value
        for cat in cats:
            if cat in COUNTING_CATS:
                df[cat] = df[cat] / gp
    for cat in cats:
        if has_yahoo and (not per_game or cat not in COUNTING_CATS):
            df[f"{cat} pts"] = [yahoo_points[t].get(cat) for t in df["Team"]]
        else:
            # The best team in a category gets as many points as there are
            # teams, the worst 1 (fewest turnovers is best); ties share the
            # average, as on Yahoo; a team with no value ranks last.
            df[f"{cat} pts"] = df[cat].rank(ascending=(cat != "TO"), method="average", na_option="top")
    if cats:
        df["Total"] = df[[f"{c} pts" for c in cats]].sum(axis=1)
        df = df.sort_values("Total", ascending=False)
    source = ("mixed" if per_game else "yahoo") if has_yahoo else "computed"
    return {"teams": records(df), "categories": cats, "my_team": ld.my_team_name, "game_cap": ld.game_cap,
            "points_source": source, "per_game": per_game}


def _load_league(league_id: str) -> dict | None:
    """A saved league with roster names in the stats' spelling."""
    return names.translate_league(store.load_league(league_id))


def rosters(league_id: str) -> dict:
    data = _load_league(league_id) or {}
    teams = {t.get("name", tid): t.get("roster", []) for tid, t in data.get("teams", {}).items()}
    return {"teams": teams, "my_team": league_data(league_id).my_team_name}


# --- projections, trades, pickups ------------------------------------------

_player_data_cache: dict[str, tuple] = {}


def clear_caches() -> None:
    """Forget computed lookups after the player stats change (new data or weight)."""
    _player_data_cache.clear()


def _player_data(end_date: str, num_teams: int) -> tuple:
    """(z, stats, games, replacement) lookups; cached until NBA data is refreshed."""
    key = f"{end_date}|{num_teams}"
    if key not in _player_data_cache:
        stats_df = player_stats()
        games_df = shared.refresh_games_remaining(end_date)
        z, stats, games = compute_player_data(stats_df, games_df)
        _player_data_cache[key] = (z, stats, games, compute_replacement_stats(z, stats, num_teams))
    return _player_data_cache[key]


def _current_totals(team_stats: pd.DataFrame, team_name: str) -> dict:
    if team_stats.empty:
        # Before the season: every team starts from zero.
        zeros = {std: 0.0 for std in YAHOO_TO_STANDARD.values()}
        return {**zeros, "games_played": 0, "fgm": 0.0, "fga": 0.0, "ftm": 0.0, "fta": 0.0}
    row = team_stats[team_stats["Team"] == team_name]
    if row.empty:
        return {}
    row = row.iloc[0]
    totals = {std: float(row[col]) for col, std in YAHOO_TO_STANDARD.items() if col in row.index}
    if "GP" in row.index:
        totals["games_played"] = int(row["GP"])
    for col in ("FGM", "FGA", "FTM", "FTA"):
        if col in row.index:
            totals[col.lower()] = float(row[col])
    return totals


def _project(ld: LeagueData, team_rosters: dict[str, list[str]]) -> list:
    if ld.game_cap is None:
        raise ValueError("The league's max games played wasn't found on its settings page")
    z, stats, games, replacement = _player_data(ld.end_date, ld.league_info.get("num_teams") or 12)
    out = []
    for team_name, roster in team_rosters.items():
        totals = _current_totals(ld.team_stats_df, team_name)
        if not totals:
            continue
        out.append(project_rest_of_season(
            team_name=team_name, roster=roster, current_totals=totals, game_cap=ld.game_cap,
            z_lookup=z, stats_lookup=stats, games_lookup=games, replacement_stats=replacement,
        ))
    if not out:
        raise ValueError("None of the teams on the standings page match the rosters")
    return out


def _standings_payload(projections: list) -> dict:
    return {
        "standings": records(calculate_projected_standings(projections)),
        "team_details": {
            p.team_name: {
                "games_filled": p.games_filled,
                "game_cap": p.game_cap,
                "players_used": [{"name": n, "games_added": g} for n, g in p.players_used],
            }
            for p in projections
        },
    }


def projections(league_id: str) -> dict:
    ld = league_data(league_id)
    return {**_standings_payload(_project(ld, ld.rosters)), "my_team": ld.my_team_name}


def _before_after(ld: LeagueData, changed: dict[str, list[str]]) -> dict:
    return {
        "before": _standings_payload(_project(ld, ld.rosters)),
        "after": _standings_payload(_project(ld, changed)),
        "my_team": ld.my_team_name,
    }


def trade(league_id: str, team_a: str, team_b: str, a_gives: list[str], b_gives: list[str]) -> dict:
    ld = league_data(league_id)
    changed = copy.deepcopy(ld.rosters)
    changed[team_a] = [p for p in changed[team_a] if p not in a_gives] + b_gives
    changed[team_b] = [p for p in changed[team_b] if p not in b_gives] + a_gives
    return _before_after(ld, changed)


def pickup(league_id: str, team: str, drops: list[str], adds: list[str]) -> dict:
    ld = league_data(league_id)
    changed = copy.deepcopy(ld.rosters)
    changed[team] = [p for p in changed[team] if p not in drops] + adds
    return _before_after(ld, changed)


def _z_lookup(stats_df: pd.DataFrame) -> dict[str, float]:
    """Total z-score per normalized name, same inputs as compute_player_data."""
    du = pd.DataFrame({
        "Name": stats_df["player_name"], "g": stats_df["games_played"],
        "p/g": stats_df["points"], "3/g": stats_df["three_ptm"], "r/g": stats_df["rebounds"],
        "a/g": stats_df["assists"], "s/g": stats_df["steals"], "b/g": stats_df["blocks"],
        "to/g": stats_df["turnovers"], "fga/g": stats_df["fga"], "fta/g": stats_df["fta"],
        "fg%": stats_df["fg_pct"], "ft%": stats_df["ft_pct"],
    })
    z_df = calculate_z_scores(du)
    return {_normalize_name(n): float(z) for n, z in zip(z_df["Name"], calculate_total_z(z_df))}


def _owners(league_id: str) -> dict[str, str]:
    """Normalized player name -> fantasy team name."""
    data = _load_league(league_id) or {}
    return {
        _normalize_name(p["name"]): t.get("name", tid)
        for tid, t in data.get("teams", {}).items() for p in t.get("roster", [])
    }


def free_agents(league_id: str) -> list[dict]:
    stats_df = player_stats()
    owners = _owners(league_id)
    z = _z_lookup(stats_df)
    injuries = {_normalize_name(r.player_name): r.injury_status for r in load_injuries_from_db(DB_PATH).itertuples()}
    out = []
    for r in stats_df.itertuples():
        norm = _normalize_name(r.player_name)
        if norm in owners:
            continue
        out.append({
            "name": r.player_name, "games": int(r.games_played), "z": round(z.get(norm, 0.0), 2),
            "status": injuries.get(norm) or "",
        })
    return sorted(out, key=lambda p: -p["z"])


def pricing(punt_categories: list[str] | None, min_games: int | None, nteams: int, budget: int,
            league_id: str | None, free_agents_only: bool, projection_weight_games: float | None = None) -> dict:
    stats_df = stats_source.pricing_frame(min_games, projection_weight_games)
    prices = shared.pricing_manager.calculate_prices(
        stats_df, nteams=nteams, budget=budget, use_iterative=True, punt_categories=punt_categories or None,
    )
    merged = merge_prices_with_stats(stats_df, prices)
    # Prices come from the total; show the mean over categories. With punts the total is already a
    # weighted mean over the kept categories (each weight is divided by their count).
    merged["Mean_Z"] = merged.pop("Total_Z") / (1 if punt_categories else len(Z_CATS))
    if league_id:
        owners = _owners(league_id)
        merged.insert(1, "Owner", [owners.get(_normalize_name(n), "") for n in merged["Name"]])
        if free_agents_only:
            merged = merged[merged["Owner"] == ""]
    merged = merged.sort_values("Price", ascending=False)
    return {"players": records(merged), "converged": prices.attrs.get("converged")}


# --- schedule planner --------------------------------------------------------

def schedule(league_id: str) -> dict:
    """Day-by-day lineup plan for my team, following the tracker's planner panel.

    Season-to-date slot usage comes from the saved daily lineups, so it is
    recomputed each time instead of kept in a snapshot.
    """
    ld = league_data(league_id)
    league = ld.league_instance
    roster = get_user_roster_with_positions(league)
    if not roster:
        raise ValueError("My team's roster is empty; refresh from Yahoo first")

    yahoo_slots, max_games = get_league_position_slots(league)
    roster_slots = infer_slot_counts_from_roster(roster)
    slots = sorted(set(yahoo_slots) | set(roster_slots),
                   key=lambda s: SLOT_ORDER.index(s) if s in SLOT_ORDER else len(SLOT_ORDER))
    slot_counts = {
        s: max(yahoo_slots.get(s, 0), roster_slots.get(s, 0))
        for s in slots
        if max(yahoo_slots.get(s, 0), roster_slots.get(s, 0)) > 0
    }
    if stats_source.has_boxscores():
        usage, last_counted = get_initial_slot_usage_from_yahoo(
            league_instance=league, db_path=DB_PATH, slot_counts=slot_counts, max_games_per_slot=max_games,
        )
    else:
        usage, last_counted = {slot: 0 for slot in slot_counts}, None
    today = datetime.now(ET).date()
    start = (datetime.fromisoformat(last_counted).date() + timedelta(days=1)) if last_counted else today
    start_s = max(start, datetime.fromisoformat(SEASON_START).date()).isoformat()
    stats_df = player_stats()
    plans = compute_season_schedule(
        roster=roster,
        player_team_map=stats_source.player_team_mapping(None, DB_PATH),
        schedule_by_date=get_schedule_by_date(DB_PATH, start_s, ld.end_date),
        injuries_df=load_injuries_from_db(DB_PATH),
        slot_counts=slot_counts,
        max_games_per_slot=max_games,
        end_date=ld.end_date,
        player_z_scores=_z_lookup(stats_df) if not stats_df.empty else None,
        initial_slot_usage=usage,
        start_date=start_s,
    )
    return {
        "slot_counts": slot_counts,
        "max_games_per_slot": max_games,
        "initial_usage": usage,
        "start_date": start_s,
        "days": [
            {
                "date": d.date,
                "usage": d.cumulative_slot_usage,
                "players": [
                    {"name": p.name, "opponent": p.opponent, "injury": p.injury_status,
                     "slot": p.assigned_slot, "reason": p.slot_reason}
                    for p in d.players
                ],
            }
            for d in plans
        ],
    }


# --- NBA data refresh (box scores, schedule, injuries) ----------------------

class DataJob:
    """Runs the slow NBA data refreshes in a background thread."""

    def __init__(self):
        self.state = "idle"
        self.step = ""
        self.log: list[str] = []
        self._thread: threading.Thread | None = None

    def start(self, steps: list[str]) -> None:
        if self._thread and self._thread.is_alive():
            raise RuntimeError("A data refresh is already running")
        self.state, self.log = "running", []
        self._thread = threading.Thread(target=self._run, args=(steps,), daemon=True)
        self._thread.start()

    def _say(self, msg: str) -> None:
        self.log.append(f"{time.strftime('%H:%M:%S')} {msg}")

    def _run(self, steps: list[str]) -> None:
        from ftna.tracker.get_boxscore_data import load_boxscores_to_duckdb
        from ftna.tracker.nba_schedule import fetch_nba_schedule

        actions = {
            "schedule": lambda: f"{fetch_nba_schedule(season_year=SCHEDULE_SEASON_YEAR, db_path=DB_PATH)} team-games",
            "boxscores": lambda: load_boxscores_to_duckdb(db_path=DB_PATH, season_start=SEASON_START) or "done",
            "injuries": lambda: "{} BBM + {} Yahoo".format(
                *refresh_injury_data_from_bbm(DB_PATH, timeout=30, league_instance=AllLeaguesPlayers())),
        }
        failed = False
        for step in steps:
            self.step = step
            self._say(f"{step}: started")
            try:
                self._say(f"{step}: {actions[step]()}")
            except Exception as e:
                failed = True
                self._say(f"{step}: failed: {e}")
                traceback.print_exc()
        stats_source.invalidate()
        _player_data_cache.clear()
        self.step = ""
        self.state = "failed" if failed else "done"


data_job = DataJob()


# --- team mean z ------------------------------------------------------------

# (label, z column), in the DraftUtils board's order. z_df flips to/g, so
# higher is better in every category.
Z_CATS = [("PTS", "p/g"), ("AST", "a/g"), ("REB", "r/g"), ("STL", "s/g"), ("BLK", "b/g"),
          ("3PM", "3/g"), ("TO", "to/g"), ("FG%", "fg%"), ("FT%", "ft%")]
ROSTER_SIZE = 13  # players per team used to size the z-score comparison pool


def _player_z(num_teams: int) -> pd.DataFrame:
    """Per-category z per player against the pool of rosterable players.

    The mean and spread come from the top num_teams * ROSTER_SIZE players by
    total z, not from everyone in the box scores, whose hundreds of bench
    players would make every regular look like a star.
    """
    stats = player_stats()
    du = pd.DataFrame({
        "Name": stats["player_name"], "g": stats["games_played"],
        "p/g": stats["points"], "3/g": stats["three_ptm"], "r/g": stats["rebounds"],
        "a/g": stats["assists"], "s/g": stats["steals"], "b/g": stats["blocks"],
        "to/g": stats["turnovers"], "fga/g": stats["fga"], "fta/g": stats["fta"],
        "fg%": stats["fg_pct"], "ft%": stats["ft_pct"],
    }).reset_index(drop=True)
    first = calculate_z_scores(du)
    pool = du.loc[pd.Series(calculate_total_z(first)).nlargest(num_teams * ROSTER_SIZE).index]
    z = calculate_z_scores(du, sample_subset=pool)
    z["games"] = du["g"].to_numpy()
    z["norm"] = z["Name"].map(_normalize_name)
    return z.drop_duplicates("norm").set_index("norm")


def team_z(league_id: str, ignore: list[str]) -> dict:
    """Games-weighted mean z per category for every team, leaving out ignored players.

    Players without stats are skipped rather than counted as zero, which would
    drag every category toward the league mean.
    """
    data = _load_league(league_id)
    if data is None:
        raise KeyError(f"League {league_id} hasn't been refreshed from Yahoo yet")
    teams = data.get("teams", {})
    z = _player_z(len(teams) or 12)
    ignored = {_normalize_name(n) for n in ignore}
    out = []
    for team_id, team in teams.items():
        players = []
        for p in team.get("roster", []):
            norm = _normalize_name(p["name"])
            row = z.loc[norm] if norm in z.index else None
            players.append({
                "name": p["name"],
                "ignored": norm in ignored,
                "games": None if row is None else float(row["games"]),
                "z": None if row is None else {label: round(float(row[col]), 2) for label, col in Z_CATS},
            })
        counted = [p for p in players if p["z"] and not p["ignored"]]
        weights = [max(p["games"] or 0.0, 0.0) for p in counted]
        mean = {}
        for label, _ in Z_CATS:
            if counted and sum(weights) > 0:
                mean[label] = round(sum(p["z"][label] * w for p, w in zip(counted, weights)) / sum(weights), 2)
            else:
                mean[label] = None
        values = [v for v in mean.values() if v is not None]
        out.append({
            "name": team.get("name", team_id),
            "mine": team_id == data.get("my_team_id"),
            "mean_z": mean,
            "total": round(sum(values), 2) if values else None,
            "rated": len(counted),
            "roster_size": len(players),
            "players": players,
        })
    out.sort(key=lambda t: float("-inf") if t["total"] is None else t["total"], reverse=True)
    return {
        "categories": [label for label, _ in Z_CATS],
        "teams": out,
        "weights": ("box score games played" if stats_source.describe()["kind"] == "boxscores"
                    else "projected games"),
    }


# --- lineup balancing --------------------------------------------------------

# Yahoo's NBA team abbreviations that ESPN's schedule spells differently.
_YAHOO_TO_ESPN = {"NOP": "NO", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "WAS": "WSH"}
_OUT_STATUSES = {"O", "INJ", "SUSP", "NA", "IR", "IR+"}


def _teams_playing(date: str) -> set[str]:
    """ESPN abbreviations of NBA teams with a game on the date, from the local schedule."""
    con = duckdb.connect(DB_PATH, read_only=True)
    try:
        rows = con.execute("SELECT team_abbreviation FROM nba_schedule WHERE game_date = ?", [date]).fetchall()
    except duckdb.Error:
        return set()
    finally:
        con.close()
    return {r[0] for r in rows}


def balance_plans(date: str | None) -> dict:
    """A lineup for my team in every league read for the date: balanced in roto
    leagues, just filled with players who have a game in head-to-head ones.

    A player counts as playing if Yahoo's Opp column shows a game or the NBA
    schedule has one for his team; he counts as out with a Yahoo status of
    O, INJ, SUSP or NA. Plans are recomputed from the last reads each time.
    """
    date = date or datetime.now(ET).date().isoformat()
    teams_playing = _teams_playing(date)
    stats = player_stats()
    z = _z_lookup(stats) if not stats.empty else {}
    # A player missing from the stats ranks below everyone in them: not being
    # in the projection pool means he isn't expected to be among its best.
    z_unknown = min(z.values()) - 1 if z else 0.0
    do_not_roster = store.load_do_not_roster()
    leagues_out = []
    for lg in store.list_leagues():
        h2h = "head" in lg.get("scoring_type", "").lower()
        team_id = lg.get("my_team_id")
        read = crawl.day_reads.get((lg["league_id"], team_id, date))
        result = crawl.lineup_results.get(lg["league_id"])
        entry = {"league_id": lg["league_id"], "name": lg.get("name"), "team_id": team_id,
                 "team_name": lg.get("teams", {}).get(team_id, {}).get("name"), "date": date,
                 "read": read is not None, "warnings": [], "result": result, "h2h": h2h}
        leagues_out.append(entry)
        if read is None:
            continue
        settings = lg.get("settings", {})
        slot_counts = dict(settings.get("roster_positions", {}))
        max_games = None if h2h else read["max_games"]
        if not h2h and not max_games:
            per_slot = settings.get("max_games_played") or 82
            max_games = {s: {"played": 0, "max": n * per_slot} for s, n in slot_counts.items() if s in balance.ACTIVE}
            entry["warnings"].append("Maximum Games table not found; assuming no games used yet")
        players = []
        for p in read["form"]["players"]:
            nba = _YAHOO_TO_ESPN.get(p["nba_team"], p["nba_team"])
            known = z.get(_normalize_name(names.to_stats_name(p["name"])))
            players.append({
                **p,
                "playing": bool(p["opponent"]) or nba in teams_playing,
                "out": p["status"] in _OUT_STATUSES,
                "z": z_unknown if known is None else known,
                "has_stats": known is not None,
                "dnr": p["player_id"] in do_not_roster.get(lg["league_id"], {}),
            })
        if not teams_playing and not any(p["opponent"] for p in players):
            entry["warnings"].append("No games found for this date in Yahoo's page or the NBA schedule")
        try:
            result_plan = balance.plan(players, slot_counts, max_games)
        except ValueError as e:
            entry["warnings"].append(f"Couldn't plan: {e}")
            continue
        entry["moves"] = result_plan["moves"]
        entry["benched"] = result_plan["benched"]
        entry["idle_active"] = result_plan["idle_active"]
        entry["do_not_roster"] = do_not_roster.get(lg["league_id"], {})
        entry["players"] = [
            {k: p[k] for k in ("player_id", "name", "slot", "opponent", "playing", "out", "locked", "status", "dnr")}
            | {"z": round(p["z"], 2) if p["has_stats"] else None, "planned": result_plan["assign"][p["player_id"]]}
            for p in players
        ]
        if h2h:
            entry["slots"] = [
                {"slot": s, "count": n, "played": None, "max": None, "today": result_plan["games"].get(s, 0)}
                for s, n in slot_counts.items() if s in balance.ACTIVE
            ]
        else:
            entry["slots"] = [
                {"slot": s, "count": slot_counts.get(s, 0), "played": m["played"], "max": m["max"],
                 "today": result_plan["games"].get(s, 0)}
                for s, m in max_games.items()
            ]
    return {"date": date, "leagues": leagues_out}
