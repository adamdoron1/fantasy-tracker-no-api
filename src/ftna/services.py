"""Feature logic: thin wrappers over the tracker's code, returning JSON-ready dicts.

Mirrors the tracker's server/app.py and its notebook panels, with
ScrapedLeague standing in for the Yahoo API.
"""
import copy
import json
import math
import itertools
import re
import threading
import time
import traceback
import warnings
from datetime import datetime, timedelta

import duckdb
import numpy as np
import pandas as pd

from ftna import balance, names, stats_source, stattracker, store, watch
from ftna.config import DATA_DIR, DB_PATH, SCHEDULE_SEASON_YEAR, SEASON_START
from ftna.crawl import ET, crawl
from ftna.scraped_league import AllLeaguesPlayers, _number, league_data
from ftna.stats_source import player_stats, shared
from ftna.tracker.injury_tracker import load_injuries_from_db, refresh_injury_data_from_bbm
from ftna.tracker.league_data import YAHOO_TO_STANDARD, LeagueData
from ftna.tracker.price_manager import get_punt_weights, get_stat_correlation_matrix
from ftna.tracker.pricing import (
    calculate_total_z, calculate_z_scores, merge_prices_with_stats,
)
from ftna.tracker.rest_of_season_projector import (
    calculate_projected_standings,
    compute_player_data,
    compute_replacement_stats,
    project_rest_of_season,
    punt_z_lookup,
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
# Players per team in the z-score pool: z-scores are measured against the top num_teams * ROSTER_SIZE
# players (156 in a 12-team league), as BasketballMonster does.
ROSTER_SIZE = 13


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
    values = roster_values(league_id)
    try:  # as of the standings read, so it matches that read's GP
        pace, pace_error = games_pace(league_id, datetime.fromisoformat(data["fetched_at"]) if data.get("fetched_at") else None), None
    except ValueError as e:
        pace, pace_error = None, str(e)
    for key in ("value", "value_neg", "punt_value", "punt_value_neg"):
        df[key] = [values.get(t, {}).get(key) for t in df["Team"]]
    df["punts"] = [values.get(t, {}).get("punts") for t in df["Team"]]
    return {"teams": records(df), "categories": cats, "my_team": ld.my_team_name, "game_cap": ld.game_cap,
            "points_source": source, "per_game": per_game, "punts": values.get("", {}).get("punts", []),
            "pace": pace, "pace_error": pace_error}


def roster_values(league_id: str) -> dict[str, dict]:
    """{team name: {value, value_neg}}: each roster's Set-lineups prices (services.lineup_prices) summed,
    positive and negative apart; a team whose punts are set (mine on Set lineups, others on the Trade page:
    `set_punts`) also gets punts / punt_value / punt_value_neg under them. Key "" holds {"punts"} (mine). Empty without stats."""
    data = _load_league(league_id) or {}
    teams = data.get("teams", {})
    nteams = len(teams) or 12
    by_team = set_punts(league_id, data)
    try:
        price = cached_lineup_prices(nteams, [])
        punt_price = {tid: cached_lineup_prices(nteams, p) for tid, p in by_team.items() if p}
    except Exception:  # no stats yet
        return {}

    def split(roster: list[dict], prices: dict[str, float]) -> tuple[float, float]:
        found = [prices[k] for k in (_normalize_name(p["name"]) for p in roster) if k in prices]
        return round(sum(v for v in found if v > 0), 1), round(sum(v for v in found if v < 0), 1)

    out: dict[str, dict] = {"": {"punts": by_team.get(data.get("my_team_id"), [])}}
    for tid, t in teams.items():
        roster = t.get("roster", [])
        plus, minus = split(roster, price)
        out[t.get("name", tid)] = {"value": plus, "value_neg": minus}
        if tid in punt_price:
            out[t.get("name", tid)].update(zip(("punt_value", "punt_value_neg"), split(roster, punt_price[tid])),
                                           punts=[_CAT_LABEL[c] for c in by_team[tid]])
    return out


def set_punts(league_id: str, data: dict | None = None) -> dict[str, list[str]]:
    """{team_id: [pricing columns]} for teams whose punts were set by hand: mine = Set lineups' punt (none saved =
    not set), others = the Trade page's (`store.team_punts`; [] = punts nothing). Teams not set are left out."""
    data = data if data is not None else (_load_league(league_id) or {})
    teams = data.get("teams", {})
    out = {tid: [c for c in cats if c in PUNTABLE] for tid, cats in store.load_team_punts().get(league_id, {}).items()
           if tid in teams and tid != data.get("my_team_id")}
    mine = [c for c in store.load_punts().get(league_id, []) if c in PUNTABLE]
    if mine and data.get("my_team_id") in teams:
        out[data["my_team_id"]] = mine
    return out


_trend_cache: dict[tuple, dict] = {}


def price_trends(league_id: str | None, start: str | None = None, end: str | None = None) -> dict:
    """Price trends tab: every player's Actual $ as of each game day since opening night (season stats up
    to and including that day, priced against the league as it stood then; extended below $1), with his
    NBA team and fantasy owner. ``prices`` holds None for days before his first game.
    With ``start`` / ``end``: only the game days between them, each priced on the games from ``start`` to that
    day alone (nothing before it), so the last day matches the Pricing tab's Actual $ for that date range."""
    lg = _load_league(league_id) if league_id else None
    nteams = len((lg or {}).get("teams", {})) or 12
    games = stats_source._all_games()
    days = [d for d in sorted(games["game_date"].unique()) if (not start or d >= start) and (not end or d <= end)]
    if not days:
        raise ValueError(f"No games between {start or 'opening night'} and {end or 'today'}")
    key = (nteams, len(games), days[-1], start, end)
    if key not in _trend_cache:
        if len(_trend_cache) >= 8:  # a few date ranges at most
            _trend_cache.clear()
        teams = watch.player_teams()
        info = {_normalize_name(n): {"name": n, "nba_team": teams.get(n, "")} for n in games["name"].unique()}
        series: dict[str, list[float | None]] = {k: [None] * len(days) for k in info}
        for i, day in enumerate(days):
            try:
                day_prices = season_prices(nteams, span={"kind": "range", "start": start, "end": day})
            except (TypeError, ValueError):  # the first night(s): too few players to price
                continue
            for k, v in day_prices.items():
                if k in series:
                    series[k][i] = round(float(v), 1)
        _trend_cache[key] = {"days": days, "info": info, "series": series}
    cached = _trend_cache[key]
    owners = _owners(league_id) if league_id else {}
    players = [{"key": k, **v, "owner": owners.get(k, ""), "prices": cached["series"][k]}
               for k, v in cached["info"].items()]
    players.sort(key=lambda p: -(p["prices"][-1] if p["prices"] and p["prices"][-1] is not None else -1e9))
    my_team = ((lg or {}).get("teams", {}).get((lg or {}).get("my_team_id"), {}) or {}).get("name", "")
    return {"days": cached["days"], "nteams": nteams, "my_team": my_team, "players": players, "start": start, "end": end}


# Each pricing z column and the box score columns a single game gives it: counting stats directly,
# percentages as (makes, attempts).
_GAME_Z = {"p/g": "PTS", "3/g": "3PM", "r/g": "REB", "a/g": "AST", "s/g": "STL", "b/g": "BLK", "to/g": "TO",
           "fg%": ("FGM", "FGA"), "ft%": ("FTM", "FTA")}
_game_scale_cache: dict[tuple, dict] = {}


_ATTEMPTS = {"fg%": "fga/g", "ft%": "fta/g"}


def _z_line(both: pd.DataFrame, col: str) -> list[float]:
    """The exact line a category's z follows in the stats, fitted from `both` (stats merged with their prices,
    z columns suffixed "_z"): [a, c] for counting stats (z = a * x + c), [a, b, c] for percentages
    (z = a * makes + b * attempts + c). Raises if the z-scores aren't on one line."""
    z = both[f"{col}_z"].to_numpy(float)
    if col in _ATTEMPTS:
        att = both[_ATTEMPTS[col]].to_numpy(float)
        x = np.column_stack([both[col].to_numpy(float) * att, att, np.ones(len(both))])
    else:
        x = np.column_stack([both[col].to_numpy(float), np.ones(len(both))])
    coef, *_ = np.linalg.lstsq(x, z, rcond=None)
    worst = float(np.abs(x @ coef - z).max())
    if worst > 1e-6:
        raise ValueError(f"The {col} z-scores aren't a straight line in the stats (off by {worst:.2g})")
    return [float(c) for c in coef]


def _game_scale(nteams: int) -> dict:
    """How Actual $ turns stats into dollars, as straight lines a single game can go through.

    Every category's z is linear in the stats: (x - mean) / std for counting stats, and for percentages
    ((pct - pool pct) * attempts - mean) / std = a * makes + b * attempts + c. The coefficients are fitted
    from the season's own z-scores (exact: a fit that doesn't reproduce them raises), and the dollars are
    _extended's line through total z. A game's $ is then what a season of games just like it would be worth,
    so a player's game $ average to his Actual $ (below $1 too, on the extended line)."""
    games = stats_source._all_games()
    key = (nteams, len(games), games["game_date"].max() if len(games) else "")
    if key not in _game_scale_cache:
        frame = stats_source.pricing_frame(None, 0, per_player=False)
        prices = shared.pricing_manager.calculate_prices(frame, nteams=nteams, budget=200, use_iterative=True,
                                                         n_sample=nteams * ROSTER_SIZE)
        both = frame.merge(prices, on="Name", suffixes=("", "_z"))
        cats = {col: _z_line(both, col) for col in _GAME_Z}
        pool = prices.nlargest(nteams * ROSTER_SIZE, "Total_Z")
        pool_stats = frame[frame["Name"].isin(pool["Name"])]
        _game_scale_cache[key] = {
            "cats": cats, "line": _price_line(prices), "pool_size": len(pool),
            "converged": bool(prices.attrs.get("converged", True)),
            "corr": pool[list(_GAME_Z)].corr().to_numpy().tolist(),
            "attempts": {c: float(pool_stats[a].mean()) for c, a in _ATTEMPTS.items()}}
    return _game_scale_cache[key]


def game_log(player_key: str, league_id: str | None) -> dict:
    """Price trends tab: one player's games, each with its z per category, mean z (Z: the categories' mean), and $
    (what a season of games like it would be worth, on Actual $'s scale: _game_scale). dollars_per_z is per unit of
    mean z."""
    lg = _load_league(league_id) if league_id else None
    nteams = len((lg or {}).get("teams", {})) or 12
    games = stats_source._all_games()
    mine = games[games["name"].map(_normalize_name) == player_key].sort_values("game_date", ascending=False)
    if mine.empty:
        raise KeyError(f"No box scores for {player_key}")
    scale = _game_scale(nteams)
    slope, intercept = scale["line"]
    rows = []
    for g in mine.to_dict("records"):
        z = {}
        for col, src in _GAME_Z.items():
            c = scale["cats"][col]
            z[col] = c[0] * g[src[0]] + c[1] * g[src[1]] + c[2] if isinstance(src, tuple) else c[0] * g[src] + c[1]
        total = sum(z.values())
        rows.append({"date": g["game_date"], "MIN": round(float(g["min"]), 1),
                     **{k: int(g[k]) for k in ("PTS", "REB", "AST", "STL", "BLK", "3PM", "TO", "FGM", "FGA", "FTM", "FTA")},
                     "z": {k: round(float(v), 2) for k, v in z.items()}, "Z": round(float(total) / len(z), 2),
                     "price": round(float(slope * total + intercept), 1)})
    return {"name": mine["name"].iloc[0], "nteams": nteams, "dollars_per_z": round(float(slope) * len(_GAME_Z), 2),
            "average": round(sum(r["price"] for r in rows) / len(rows), 1), "games": rows}


_CAT_LABEL = {"p/g": "PTS", "3/g": "3PM", "r/g": "REB", "a/g": "AST", "s/g": "STL", "b/g": "BLK", "to/g": "TO",
              "fg%": "FG%", "ft%": "FT%"}


def price_math(league_id: str | None) -> dict:
    """Price math tab: what Actual $ is built from. Per category the pool's mean and std (read back from
    _game_scale's exact lines: z = (x - mean) / std, so the coefficient of x is 1 / std; for percentages
    z = (makes - pool% * attempts - mean) / std), the correlation of the pool's z-scores between categories,
    and the z and $ that one event adds to a game's line (the game log's scale), alone and with what it brings
    along (a made 3 is also 3 points and a made FG). Sums over categories are given as means (mean z: zero_game's Z and
    the events' full_mean_z); dollars_per_z is per unit of one category's z, dollars_per_mean_z per unit of mean z."""
    lg = _load_league(league_id) if league_id else None
    nteams = len((lg or {}).get("teams", {})) or 12
    scale = _game_scale(nteams)
    cats, (slope, intercept) = scale["cats"], scale["line"]
    categories = []
    for col, c in cats.items():
        row = {"key": col, "label": _CAT_LABEL[col], "per_unit_z": c[0]}
        if col in ("fg%", "ft%"):
            row |= {"pool_pct": -c[1] / c[0], "mean": -c[2] / c[0], "std": 1 / c[0],
                    "pool_attempts": scale["attempts"][col]}
        else:
            row |= {"mean": -c[1] / c[0], "std": 1 / abs(c[0])}
        categories.append(row)
    unit = {col: c[0] for col, c in cats.items()}
    made = {p: cats[p][0] + cats[p][1] for p in ("fg%", "ft%")}
    miss = {p: cats[p][1] for p in ("fg%", "ft%")}

    def event(name: str, own: dict[str, float], full: dict[str, float]) -> dict:
        return {"event": name, "own": own, "own_z": sum(own.values()), "full": full, "full_z": sum(full.values()),
                "full_mean_z": sum(full.values()) / len(cats),
                "own_price": slope * sum(own.values()), "full_price": slope * sum(full.values())}

    events = [
        event("Point", {"p/g": unit["p/g"]}, {"p/g": unit["p/g"]}),
        event("3-pointer made", {"3/g": unit["3/g"]},
              {"p/g": 3 * unit["p/g"], "3/g": unit["3/g"], "fg%": made["fg%"]}),
        event("2-pointer made", {"fg%": made["fg%"]}, {"p/g": 2 * unit["p/g"], "fg%": made["fg%"]}),
        event("FG made", {"fg%": made["fg%"]}, {"fg%": made["fg%"]}),
        event("FG missed", {"fg%": miss["fg%"]}, {"fg%": miss["fg%"]}),
        event("FT made", {"ft%": made["ft%"]}, {"p/g": unit["p/g"], "ft%": made["ft%"]}),
        event("FT missed", {"ft%": miss["ft%"]}, {"ft%": miss["ft%"]}),
        *(event(name, {col: unit[col]}, {col: unit[col]})
          for name, col in (("Rebound", "r/g"), ("Assist", "a/g"), ("Steal", "s/g"), ("Block", "b/g"),
                            ("Turnover", "to/g"))),
    ]
    # A game of zeros (0 points, ..., 0/0 FG and FT): each category's z is its line's constant term.
    zero = {col: c[-1] for col, c in cats.items()}
    zero_game = {"z": zero, "Z": sum(zero.values()) / len(zero), "price": slope * sum(zero.values()) + intercept}
    labels = [_CAT_LABEL[c] for c in _GAME_Z]
    return {"nteams": nteams, "zero_game": zero_game, "pool_size": scale["pool_size"], "converged": scale["converged"],
            "dollars_per_z": slope, "dollars_per_mean_z": slope * len(cats), "categories": categories, "events": events,
            "labels": dict(zip(_GAME_Z, labels)), "corr": {"labels": labels, "matrix": scale["corr"]}}


# --- ease: which NBA teams are easiest to put up stats against ---------------------------------

EASE_CATS = [c for c in _GAME_Z if c != "ft%"]  # FT% isn't up to the opponent (as on BasketballMonster)
_EASE_PCT = {"p/g": "PTS", "3/g": "3PM", "r/g": "REB", "a/g": "AST", "s/g": "STL", "b/g": "BLK", "to/g": "TO"}
_BASE_POSITIONS = ("PG", "SG", "SF", "PF", "C")
EASE_POSITIONS = {"PG": {"PG"}, "SG": {"SG"}, "G": {"PG", "SG"}, "SF": {"SF"}, "PF": {"PF"}, "F": {"SF", "PF"}, "C": {"C"}}


def _positions() -> dict[str, set[str]]:
    """Each player's positions (PG/SG/SF/PF/C) by normalized name: Yahoo's eligibility from any saved league's
    rosters, else the projection file's Pos."""
    out = {}
    proj = stats_source._projection_csv()
    for name, pos in zip(proj["Name"], proj["Pos"].fillna("")):
        out[_normalize_name(name)] = {p for p in str(pos).split("/") if p in _BASE_POSITIONS}
    for lg in leagues():
        for team in (_load_league(lg["id"]) or {}).get("teams", {}).values():
            for pl in team.get("roster", []):
                if mine := {p for p in pl.get("eligible_positions") or [] if p in _BASE_POSITIONS}:
                    out[_normalize_name(pl["name"])] = mine
    return out


def _played_filter(games: pd.DataFrame, cond: dict, all_rows: pd.DataFrame) -> pd.Series:
    """Rows of games to keep under one condition {name, played}: games against the condition player's team
    (while he was on it: from the season's start, or his first game after a trade, until he next played for
    another team) only when he played in them (played true) or only when he didn't (false). Others stay."""
    key = _normalize_name(cond["name"])
    his = all_rows[all_rows["norm"] == key].sort_values("game_date")
    if his.empty:
        raise KeyError(f"No box scores for {cond['name']}")
    stints = []  # (team, from, until)
    for team, first in zip(his["team"], his["game_date"]):
        if not stints or stints[-1][0] != team:
            if stints:
                stints[-1][2] = first
            stints.append([team, "" if not stints else first, "9999"])
    on_team = pd.Series(False, index=games.index)
    for team, start, until in stints:
        on_team |= (games["opponent"] == team) & (games["game_date"] >= start) & (games["game_date"] < until)
    played = set(zip(his.loc[his["min"] > 0, "game_date"], his.loc[his["min"] > 0, "team"]))
    he_played = pd.Series([(d, o) in played for d, o in zip(games["game_date"], games["opponent"])], index=games.index)
    return ~on_team | (he_played == bool(cond["played"]))


def ease(league_id: str | None, position: str | None = None, span: dict | None = None, pool_size: int | None = None,
         conditions: list[dict] | None = None, venue: str | None = None, team: str | None = None) -> dict:
    """Ease tab: how much more (or less) the top players put up against each NBA team.

    The pool: the top pool_size players by Actual $ (default the league's teams x 13), only those eligible at
    position if one is given. Per player and opponent: his average z per category in games against that team
    (only games in span, and only those passing every played/didn't-play condition) minus his season average,
    each game on the game log's scale (_game_scale; FT% left out). venue "home" / "away": only games with the
    opponent at home / away (the season mean stays every game). A team's number per category is the plain mean
    over the pool players who faced it, Value the mean of its categories. The % columns: those players' stat
    against the team over their season average, summed over them (so a 20-point scorer weighs more than a 5).
    team: also "detail" for that team: every pool player who faced it (his share of each number) and each of those
    games against his season average (_ease_detail)."""
    lg = _load_league(league_id) if league_id else None
    nteams = len((lg or {}).get("teams", {})) or 12
    pool_size = int(pool_size or nteams * ROSTER_SIZE)
    # One of EASE_POSITIONS, or a player's own "PG/SG" (eligible at any of them).
    wanted = EASE_POSITIONS.get(position or "") or set((position or "").split("/"))
    if position and not wanted <= set(_BASE_POSITIONS):
        raise ValueError(f"Unknown position {position}")
    if venue not in (None, "", "home", "away"):
        raise ValueError(f"Unknown venue {venue}")
    rows = stats_source._all_games().merge(stats_source.matchups(), on=["name", "game_date"], validate="one_to_one")
    rows = rows.assign(norm=rows["name"].map(_normalize_name))
    prices = season_prices(nteams)
    pool = sorted(prices, key=prices.get, reverse=True)[:pool_size]
    unknown = []
    if position:
        pos = _positions()
        unknown = [k for k in pool if k not in pos or not pos[k]]
        pool = [k for k in pool if pos.get(k, set()) & wanted]
    played = rows[(rows["min"] > 0) & rows["norm"].isin(pool)]
    stat_cols = ["PTS", "3PM", "REB", "AST", "STL", "BLK", "TO", "FGM", "FGA"]
    season = played.groupby("norm")[stat_cols].mean()
    start, end = stats_source.span_dates(span or {})
    vs = played
    if start:
        vs = vs[vs["game_date"] >= start]
    if end:
        vs = vs[vs["game_date"] <= end]
    if venue:  # the opponent at home = the pool player away
        vs = vs[vs["home"] == (venue == "away")]
    applied = []
    for cond in conditions or []:
        keep = _played_filter(vs, cond, rows)
        applied.append({"name": cond["name"], "played": bool(cond["played"]), "dropped": int((~keep).sum())})
        vs = vs[keep]
    per = vs.groupby(["norm", "opponent"])[stat_cols].mean()
    counts = vs.groupby("opponent").agg(players=("norm", "nunique"), games=("norm", "size"))
    base = season.loc[per.index.get_level_values("norm")].set_index(per.index)
    diff = per - base
    cats = _game_scale(nteams)["cats"]
    v = pd.DataFrame(_game_v(cats, diff), index=per.index)
    team_v = v.groupby(level="opponent").mean()
    sums = per.groupby(level="opponent").sum()
    base_sums = base.groupby(level="opponent").sum()
    teams = []
    for opp in team_v.index:
        pct = {col: (float(sums.at[opp, src] / base_sums.at[opp, src] - 1) if base_sums.at[opp, src] else None)
               for col, src in _EASE_PCT.items()}
        teams.append({"team": opp, "value": round(float(team_v.loc[opp].mean()), 3),
                      "v": {col: round(float(team_v.at[opp, col]), 3) for col in EASE_CATS},
                      "pct": {k: None if x is None else round(x, 4) for k, x in pct.items()},
                      "players": int(counts.at[opp, "players"]), "games": int(counts.at[opp, "games"])})
    teams.sort(key=lambda t: -t["value"])
    detail = _ease_detail(team, vs, season, cats, v) if team else None
    latest = rows.sort_values("game_date").groupby("norm").last()
    return {"nteams": nteams, "pool_size": pool_size, "position": position or "", "venue": venue or "", "players": len(pool),
            "no_position": [latest.at[k, "name"] if k in latest.index else k for k in unknown],
            "span_dates": [vs["game_date"].min(), vs["game_date"].max()] if len(vs) else [None, None],
            "labels": {c: _CAT_LABEL[c] for c in EASE_CATS}, "pct_labels": {c: _CAT_LABEL[c] for c in _EASE_PCT},
            "conditions": applied, "teams": teams, "detail": detail,
            "names": sorted({f"{n} ({t})" for n, t in zip(latest["name"], latest["team"])})}


def _game_v(cats: dict, diff: pd.DataFrame | pd.Series) -> dict[str, object]:
    """Stats minus his season mean on the game log's z scale, per Ease category (as in ease)."""
    out = {}
    for col in EASE_CATS:
        c, src = cats[col], _GAME_Z[col]
        out[col] = c[0] * diff[src[0]] + c[1] * diff[src[1]] if isinstance(src, tuple) else c[0] * diff[src]
    return out


def _ease_detail(team: str, vs: pd.DataFrame, season: pd.DataFrame, cats: dict, v: pd.DataFrame) -> dict:
    """One team's Ease, broken down: per pool player who faced it, his games against it (each game's stats, his
    season averages, and the difference in z per category; Value = their mean) and his own numbers (the mean of
    his games), which the team's are the plain mean of."""
    games = vs[vs["opponent"] == team].sort_values("game_date", ascending=False)
    if games.empty:
        raise KeyError(f"No games against {team} in this selection")
    stat_cols = list(season.columns)
    players = []
    for norm, g in games.groupby("norm", sort=False):
        usual = season.loc[norm]
        gv = _game_v(cats, g[stat_cols] - usual)
        rows = []
        for i, (_, r) in enumerate(g.iterrows()):
            z = {col: round(float(gv[col].iloc[i]), 3) for col in EASE_CATS}
            rows.append({"date": r["game_date"], "home": bool(r["home"]), "min": round(float(r["min"]), 1),
                         "stats": {k: int(r[k]) for k in stat_cols}, "v": z,
                         "value": round(sum(z.values()) / len(z), 3)})
        mine = {col: round(float(v.at[(norm, team), col]), 3) for col in EASE_CATS}
        players.append({"key": norm, "name": g["name"].iloc[0], "nba_team": g["team"].iloc[0] if "team" in g else "",
                        "games": len(rows), "v": mine, "value": round(sum(mine.values()) / len(mine), 3),
                        "usual": {k: round(float(usual[k]), 2) for k in stat_cols},
                        "vs": {k: round(float(g[k].mean()), 2) for k in stat_cols}, "game_rows": rows})
    players.sort(key=lambda p: -p["value"])
    return {"team": team, "players": players}


_ease_rank_cache: dict[tuple, dict[str, dict]] = {}


def ease_ranks(league_id: str | None, position: str | None = None) -> dict[str, dict]:
    """Every NBA team's full-season Ease rank (1 = easiest, by Value) for the league's pool, or its players eligible
    at position; cached until the box scores change. {team: {rank, of, value}}."""
    games = stats_source._all_games()
    key = (league_id, position or "", len(games), games["game_date"].max() if len(games) else "")
    if key not in _ease_rank_cache:
        teams = ease(league_id, position)["teams"]  # sorted easiest first
        _ease_rank_cache[key] = {t["team"]: {"rank": i + 1, "of": len(teams), "value": t["value"]}
                                 for i, t in enumerate(teams)}
    return _ease_rank_cache[key]


def _opponent_team(opponent: str) -> str:
    """The NBA team in Yahoo's Opp cell ("@LAL", "vs BOS 7:30 pm", "PHI"), "" if none."""
    m = re.match(r"\s*(?:@|vs\.?)?\s*([A-Z]{2,4})\b", opponent or "")
    return m.group(1) if m else ""


def _lineup_ease(players: list[dict], league_id: str) -> dict[str, dict]:
    """Set lineups' Game column: per player with a game, the opponent's Ease rank overall and for his positions."""
    if not stats_source.has_boxscores():
        return {}
    pos = _positions()
    out = {}
    for p in players:
        team = _opponent_team(p.get("opponent", ""))
        if not team:
            continue
        have = pos.get(_normalize_name(names.to_stats_name(p["name"])), set())
        mine = "/".join(x for x in _BASE_POSITIONS if x in have)
        overall = ease_ranks(league_id).get(team)
        by_pos = ease_ranks(league_id, mine).get(team) if mine else None
        out[p["player_id"]] = {"team": team, "all": overall, "pos": mine, "by_pos": by_pos}
    return out


def availability() -> dict:
    """Rare free agents tab: players on a roster in at least one league and free in at least one other, with the
    leagues on each side, his Actual $ and Blend $, ranked by how many leagues roster him."""
    leagues, partial = [], []
    for lg in store.list_leagues():
        data = _load_league(lg["league_id"]) or {}
        name = lg.get("name", lg["league_id"])
        # Who's free is only known when every roster is current: all teams read, on the same refresh day.
        teams = data.get("teams", {}).values()
        n = (data.get("settings") or {}).get("num_teams") or len(teams)
        days = {(t.get("read_at") or "")[:10] for t in teams if t.get("roster")}
        h2h = "head" in data.get("scoring_type", "").lower()
        if sum(bool(t.get("roster")) for t in teams) < n or len(days) > 1 or (h2h and days == {""}):
            partial.append(name)
        else:
            leagues.append((lg["league_id"], name, data))
    players: dict[str, dict] = {}
    for league_id, name, data in leagues:
        for tid, t in data.get("teams", {}).items():
            for p in t.get("roster", []):
                key = _normalize_name(p["name"])
                entry = players.setdefault(key, {"name": p["name"], "nba_team": p.get("editorial_team_abbr", ""),
                                                 "status": p.get("status", ""), "rostered": {}})
                entry["rostered"][league_id] = {"team": t.get("name", tid), "mine": tid == data.get("my_team_id")}
    try:
        actual = cached_lineup_prices(12, [], actual=True)
        blend = cached_lineup_prices(12, [])
    except Exception:  # no stats yet
        actual, blend = {}, {}
    league_names = {league_id: name for league_id, name, _ in leagues}
    out = []
    for key, entry in players.items():
        free = [league_id for league_id in league_names if league_id not in entry["rostered"]]
        if not free:
            continue
        out.append({**entry, "key": key, "free": free, "n_rostered": len(entry["rostered"]),
                    "actual": actual.get(key), "blend": blend.get(key)})
    out.sort(key=lambda r: (-r["n_rostered"], -(r["actual"] if r["actual"] is not None else -1e9)))
    return {"leagues": [{"league_id": i, "name": n} for i, n in league_names.items()], "partial": partial, "players": out}


def team_prices(league_id: str, team: str) -> dict:
    """One team's roster priced, for the Standings tab's breakdown: Actual $ per player (the Set lineups
    scale, extended below $1), and Punt $ (Actual $ under the team's punts) when they're set (`set_punts`)."""
    data = _load_league(league_id) or {}
    teams = data.get("teams", {})
    tid, t = next(((i, x) for i, x in teams.items() if x.get("name") == team), (None, None))
    if t is None:
        raise KeyError(f"No team {team}")
    nteams = len(teams) or 12
    mine = tid == data.get("my_team_id")
    punts = set_punts(league_id, data).get(tid, [])
    actual = cached_lineup_prices(nteams, [], actual=True)
    punt = cached_lineup_prices(nteams, punts, actual=True) if punts else {}
    players = []
    for p in t.get("roster", []):
        key = _normalize_name(p["name"])
        players.append({"name": p["name"], "slot": p.get("selected_position", ""), "team": p.get("editorial_team_abbr", ""),
                        "status": p.get("status", ""), "actual": actual.get(key),
                        **({"punt": punt.get(key)} if punts else {})})
    return {"team": team, "mine": mine, "punts": punts, "players": players}


# Standings category -> pricing column, and Team z's label -> pricing column.
_STANDINGS_TO_PUNT = {"FG%": "fg%", "FT%": "ft%", "3PTM": "3/g", "PTS": "p/g", "REB": "r/g", "AST": "a/g", "ST": "s/g",
                      "BLK": "b/g", "TO": "to/g"}


def punt_fit(league_id: str, gap_sd: float = 0.75, low_z: float = -0.6) -> dict:
    """Trade page's punt fit: every team's punts and the players who don't fit them.

    A team punts a category when it is last per game in the standings, ahead of the next team by at least gap_sd
    standard deviations of the other teams' values (fewest is last; for TO the most), or when its roster's plain mean
    z there (Team z) is low_z or less. A team whose punts were set by hand (`set_punts`) uses those instead. Each player
    is then priced under his team's punts (Actual $ with those categories left out): one whose punt $ isn't above his
    Actual $ doesn't fit. For every other team, my_gainers: my players worth more under its punts (best trade bait). every_team: each team's set punts (None = not set) and the ones found, for the editor."""
    data = _load_league(league_id)
    if data is None:
        raise KeyError(f"League {league_id} hasn't been refreshed from Yahoo yet")
    nteams = len(data.get("teams", {})) or 12
    found: dict[str, dict[str, dict]] = {}  # team -> pricing column -> punt
    try:
        st = standings(league_id, per_game=True)
    except ValueError:  # no GP column: no per-game standings
        st = {"teams": [], "categories": []}
    for cat in st["categories"]:
        vals = {t["Team"]: t[cat] for t in st["teams"] if t[cat] is not None}
        if len(vals) < 3:
            continue
        (last, worst), (_, nxt) = sorted(vals.items(), key=lambda kv: kv[1], reverse=(cat == "TO"))[:2]
        sd = float(np.std([v for t, v in vals.items() if t != last]))
        gap = abs(nxt - worst) / sd if sd else 0.0
        if gap >= gap_sd:
            col = _STANDINGS_TO_PUNT[cat]
            found.setdefault(last, {})[col] = {"cat": col, "label": _CAT_LABEL[col],
                                               "last": {"value": worst, "next": nxt, "gap_sd": round(gap, 2)}}
    tz = team_z(league_id, [])
    for t in tz["teams"]:
        for label, col in Z_CATS:
            z = t["plain_z"].get(label)
            if z is not None and z <= low_z:
                found.setdefault(t["name"], {}).setdefault(col, {"cat": col, "label": _CAT_LABEL[col], "last": None})
    mean_z = {t["name"]: {col: t["plain_z"].get(label) for label, col in Z_CATS} for t in tz["teams"]}
    by_hand = set_punts(league_id, data)
    actual = cached_lineup_prices(nteams, [], actual=True)
    out = []
    for tid, team in data.get("teams", {}).items():
        if tid in by_hand:  # set by hand: replaces what was found
            punts = [{"cat": c, "label": _CAT_LABEL[c], "last": None} for c in by_hand[tid]]
        else:
            punts = list(found.get(team.get("name"), {}).values())
        if not punts:
            continue
        for pt in punts:
            pt["mean_z"] = mean_z.get(team["name"], {}).get(pt["cat"])
        punt = cached_lineup_prices(nteams, [pt["cat"] for pt in punts], actual=True)
        def priced(roster: list[dict]) -> list[dict]:
            rows = []
            for p in roster:
                key = _normalize_name(p["name"])
                if key not in actual or key not in punt:
                    continue
                gain = round(punt[key] - actual[key], 1)
                rows.append({"name": p["name"], "actual": actual[key], "punt": punt[key], "gain": gain, "fits": gain > 0})
            return rows

        mine = tid == data.get("my_team_id")
        players = sorted(priced(team.get("roster", [])), key=lambda r: r["gain"])
        my_roster = data.get("teams", {}).get(data.get("my_team_id"), {}).get("roster", [])
        my_gainers = [] if mine else sorted((r for r in priced(my_roster) if r["fits"]), key=lambda r: -r["gain"])
        out.append({"team": team["name"], "team_id": tid, "mine": mine, "set": tid in by_hand,
                    "punts": punts, "players": players, "my_gainers": my_gainers})
    out.sort(key=lambda t: (not t["mine"], t["team"].lower()))
    every = [{"team_id": tid, "team": t["name"], "mine": tid == data.get("my_team_id"), "set": by_hand.get(tid),
              "found": [c for c in _CAT_LABEL if c in found.get(t["name"], {})]} for tid, t in data.get("teams", {}).items()]
    every.sort(key=lambda t: (not t["mine"], t["team"].lower()))
    return {"gap_sd": gap_sd, "low_z": low_z, "standings": bool(st["teams"]), "teams": out, "every_team": every,
            "categories": [{"cat": c, "label": l} for c, l in _CAT_LABEL.items()]}


def standings_history(league_id: str) -> dict:
    """Every saved daily standings snapshot, as numbers, for the Trends tab."""
    league = store.load_league(league_id) or {}
    history = store.load_standings_history(league_id)
    cats = [c for c in STANDINGS_CATS if any(c in t["stats"] for snap in history.values() for t in snap["teams"].values())]
    names = {tid: t.get("name", tid) for tid, t in league.get("teams", {}).items()}
    teams: dict[str, dict] = {}
    for day, snap in history.items():
        for tid, t in snap["teams"].items():
            team = teams.setdefault(tid, {"team_id": tid, "name": names.get(tid) or t["name"], "days": {}})
            team["days"][day] = {
                "gp": _number(t["stats"]["GP"]) if t["stats"].get("GP") not in (None, "") else None,
                "stats": {c: _number(t["stats"][c]) for c in cats if t["stats"].get(c) not in (None, "", "-")},
                "yahoo_points": {k: float(v) for k, v in t["points"].items() if v is not None},
            }
    # Roto points from the per-game standings, as on the Standings tab's Per game view: counting
    # stats divided by GP and ranked (fewest turnovers best, ties share the average, no games ranks
    # last); FG% and FT% keep Yahoo's points, which rank on exact makes/attempts. A day without
    # games played (filled from Yahoo's standings chart) keeps Yahoo's points for every category.
    for day in history:
        rows = {tid: t["days"][day] for tid, t in teams.items() if day in t["days"]}
        points = {tid: {} for tid in rows}
        no_gp = any(d["gp"] is None for d in rows.values())
        for cat in cats:
            if cat not in COUNTING_CATS or no_gp:
                for tid, d in rows.items():
                    if cat in d["yahoo_points"]:
                        points[tid][cat] = d["yahoo_points"][cat]
                continue
            per_game = pd.Series({tid: d["stats"][cat] / d["gp"] if d["gp"] and cat in d["stats"] else float("nan")
                                  for tid, d in rows.items()})
            ranks = per_game.rank(ascending=(cat != "TO"), method="average", na_option="top")
            for tid, r in ranks.items():
                points[tid][cat] = float(r)
        for tid, d in rows.items():
            d["points"] = {**points[tid], "Total": sum(points[tid].values())}
    my = league.get("my_team_id")
    return {"dates": list(history), "categories": cats, "counting": sorted(COUNTING_CATS),
            "my_team": names.get(my), "teams": sorted(teams.values(), key=lambda t: t["name"].lower()),
            "taken_at": {d: s["at"] for d, s in history.items()},
            "backfilled": [d for d, s in history.items() if s.get("backfill")]}


def _load_league(league_id: str) -> dict | None:
    """A saved league with roster names in the stats' spelling."""
    return names.translate_league(store.load_league(league_id))


def rosters(league_id: str) -> dict:
    data = _load_league(league_id) or {}
    teams = {t.get("name", tid): t.get("roster", []) for tid, t in data.get("teams", {}).items()}
    return {"teams": teams, "my_team": league_data(league_id).my_team_name}


# --- projections, trades, pickups ------------------------------------------

_player_data_cache: dict[str, tuple] = {}
_games_cache: dict[str, pd.DataFrame] = {}  # games remaining per end date; the weight doesn't change it


def clear_caches() -> None:
    """Forget computed lookups after the player stats change (new data or weight)."""
    _player_data_cache.clear()
    _games_cache.clear()
    _lineup_price_cache.clear()
    _trend_cache.clear()
    _game_scale_cache.clear()
    _ease_rank_cache.clear()


def _player_data(end_date: str, num_teams: int, weight: float | None = None) -> tuple:
    """(z, stats, games, replacement) lookups; cached until NBA data is refreshed.

    weight overrides the saved projection weight (see stats_source.player_stats).
    """
    if weight is not None and weight == stats_source.projection_weight():
        weight = None  # same as the saved setting: share its cache entry
    key = f"{end_date}|{num_teams}|{weight}"
    if key not in _player_data_cache:
        stats_df = player_stats(weight)
        if end_date not in _games_cache:
            _games_cache[end_date] = shared.refresh_games_remaining(end_date)
        z, stats, games = compute_player_data(stats_df, _games_cache[end_date])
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


def _punt_z(punts: list[str], weight: float | None = None) -> dict[str, float]:
    """The projection's z lookup for a team punting these categories (`punt_z_lookup`); cached like _player_data."""
    if weight is not None and weight == stats_source.projection_weight():
        weight = None
    key = f"punt|{weight}|{','.join(sorted(punts))}"
    if key not in _player_data_cache:
        _player_data_cache[key] = punt_z_lookup(player_stats(weight), punts)
    return _player_data_cache[key]


def _team_punts(league_id: str) -> dict[str, list[str]]:
    """{team name: punted pricing columns} for the teams whose punts are set (`set_punts`; [] = none)."""
    data = _load_league(league_id) or {}
    return {data["teams"][tid].get("name", tid): cats for tid, cats in set_punts(league_id, data).items() if cats}


def _project(ld: LeagueData, team_rosters: dict[str, list[str]], weight: float | None = None,
             punts: dict[str, list[str]] | None = None) -> list:
    """Each team's rest of season. A team in punts ({team name: punted columns}) fills its games ranking its
    players by z without those categories (`_punt_z`), the others by total z."""
    if ld.game_cap is None:
        raise ValueError("The league's max games played wasn't found on its settings page")
    z, stats, games, replacement = _player_data(ld.end_date, ld.league_info.get("num_teams") or 12, weight)
    out = []
    for team_name, roster in team_rosters.items():
        totals = _current_totals(ld.team_stats_df, team_name)
        if not totals:
            continue
        team_z = _punt_z(punts[team_name], weight) if punts and punts.get(team_name) else z
        out.append(project_rest_of_season(
            team_name=team_name, roster=roster, current_totals=totals, game_cap=ld.game_cap,
            z_lookup=team_z, stats_lookup=stats, games_lookup=games, replacement_stats=replacement,
        ))
    if not out:
        raise ValueError("None of the teams on the standings page match the rosters")
    return out


def _standings_payload(projections: list, punts: dict[str, list[str]] | None = None) -> dict:
    return {
        "punts": {t: [_CAT_LABEL[c] for c in cats] for t, cats in (punts or {}).items()},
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


def projections(league_id: str, weight: float | None = None) -> dict:
    """Rest-of-season projections; weight overrides the saved projection weight."""
    ld = league_data(league_id)
    punts = _team_punts(league_id)
    return {**_standings_payload(_project(ld, ld.rosters, weight, punts), punts), "my_team": ld.my_team_name}


def _before_after(ld: LeagueData, changed: dict[str, list[str]], base: dict[str, list[str]] | None = None,
                  weight: float | None = None) -> dict:
    punts = _team_punts(ld.league_id)
    return {
        "before": _standings_payload(_project(ld, base or ld.rosters, weight, punts), punts),
        "after": _standings_payload(_project(ld, changed, weight, punts), punts),
        "my_team": ld.my_team_name,
    }


def trade(league_id: str, team_a: str, team_b: str, a_gives: list[str], b_gives: list[str],
          rosters: dict[str, list[str]] | None = None, weight: float | None = None) -> dict:
    """Projected standings before and after team_a and team_b swap players.

    rosters, if given, replaces the Yahoo rosters as the starting point (trades already made on
    the page); weight overrides the saved projection weight for this one comparison.
    """
    ld = league_data(league_id)
    base = copy.deepcopy(rosters) if rosters else copy.deepcopy(ld.rosters)
    for team, gives in ((team_a, a_gives), (team_b, b_gives)):
        if team not in base:
            raise ValueError(f"No team named {team!r} in this league")
        missing = [p for p in gives if p not in base[team]]
        if missing:
            raise ValueError(f"{team} doesn't have {', '.join(missing)}")
    changed = copy.deepcopy(base)
    changed[team_a] = [p for p in changed[team_a] if p not in a_gives] + b_gives
    changed[team_b] = [p for p in changed[team_b] if p not in b_gives] + a_gives
    return _before_after(ld, changed, base, weight)


def pickup(league_id: str, team: str, drops: list[str], adds: list[str]) -> dict:
    ld = league_data(league_id)
    changed = copy.deepcopy(ld.rosters)
    changed[team] = [p for p in changed[team] if p not in drops] + adds
    return _before_after(ld, changed)


_ROTO_CATS = ["points", "rebounds", "assists", "steals", "blocks", "three_pointers_made",
              "fg_pct", "ft_pct", "turnovers"]


def _roto_points(totals: dict[str, dict[str, float]], team: str) -> float:
    """A team's total roto points, ranked as calculate_projected_standings ranks them."""
    n = len(totals)
    points = 0.0
    for cat in _ROTO_CATS:
        mine = totals[team][cat]
        if cat == "turnovers":
            better = sum(t[cat] < mine for t in totals.values())
        else:
            better = sum(t[cat] > mine for t in totals.values())
        points += n - better
    return points


def trade_ideas(league_id: str, team: str | None, max_price_gap: float, max_players: int,
                min_player_price: float = 3, limit: int = 40, rosters: dict[str, list[str]] | None = None,
                weight: float | None = None) -> dict:
    """Trades between team and every other team, swapping 1 (or up to max_players) players
    each way at nearly the same price, that raise both teams' projected roto points.

    Prices are the Pricing tab's (no punts, no minimum games); a side's price is the sum of
    its players'. Players priced under min_player_price (waiver-level) aren't traded. Only the two teams' projections change, so each candidate re-projects
    just those two and re-ranks them against everyone else's unchanged totals.

    weight overrides the saved projection weight for both the projections and the prices, and the
    prices use the Player weights tab's per-player weights, as the projections do. rosters are the
    rosters after trades made on the page (None: Yahoo's).
    """
    ld = league_data(league_id)
    team = team or ld.my_team_name
    team_rosters = rosters or ld.rosters
    if team not in team_rosters:
        raise ValueError(f"No team named {team!r} in this league")
    if ld.game_cap is None:
        raise ValueError("The league's max games played wasn't found on its settings page")
    num_teams = ld.league_info.get("num_teams") or 12
    z, stats, games, replacement = _player_data(ld.end_date, num_teams, weight)

    stats_df = stats_source.pricing_frame(None, weight, per_player=True)
    prices_df = shared.pricing_manager.calculate_prices(stats_df, nteams=num_teams, budget=200, use_iterative=True,
                                                       n_sample=num_teams * ROSTER_SIZE)
    price = {_normalize_name(n): float(p) for n, p in zip(prices_df["Name"], prices_df["Price"]) if pd.notna(p)}

    current = {t: _current_totals(ld.team_stats_df, t) for t in team_rosters}
    current = {t: c for t, c in current.items() if c}
    if team not in current:
        raise ValueError(f"{team} isn't on the standings page")

    punts = _team_punts(league_id)
    team_z = {t: _punt_z(punts[t], weight) if punts.get(t) else z for t in current}

    def project(t: str, roster: list[str]) -> dict[str, float]:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # players missing from the stats; the projection notes them
            return project_rest_of_season(
                team_name=t, roster=roster, current_totals=current[t], game_cap=ld.game_cap,
                z_lookup=team_z[t], stats_lookup=stats, games_lookup=games, replacement_stats=replacement,
            ).projected_totals

    base = {t: project(t, team_rosters[t]) for t in current}
    base_points = {t: _roto_points(base, t) for t in current}

    def packages(roster: list[str]) -> list[tuple[tuple[str, ...], float]]:
        priced = [p for p in roster if price.get(_normalize_name(p), -1) >= min_player_price]
        out = []
        for size in range(1, max_players + 1):
            for combo in itertools.combinations(priced, size):
                out.append((combo, sum(price[_normalize_name(p)] for p in combo)))
        return out

    mine = packages(team_rosters[team])
    ideas = []
    for other in current:
        if other == team:
            continue
        theirs = packages(team_rosters[other])
        for give, give_price in mine:
            for get, get_price in theirs:
                if len(give) != len(get) or abs(give_price - get_price) > max_price_gap:
                    continue
                totals = dict(base)
                totals[team] = project(team, [p for p in team_rosters[team] if p not in give] + list(get))
                totals[other] = project(other, [p for p in team_rosters[other] if p not in get] + list(give))
                gain = _roto_points(totals, team) - base_points[team]
                other_gain = _roto_points(totals, other) - base_points[other]
                if gain > 0 and other_gain > 0:
                    ideas.append({
                        "partner": other,
                        "give": [{"name": p, "price": round(price[_normalize_name(p)], 1)} for p in give],
                        "get": [{"name": p, "price": round(price[_normalize_name(p)], 1)} for p in get],
                        "price_gap": round(get_price - give_price, 1),
                        "gain": gain,
                        "partner_gain": other_gain,
                    })
    ideas.sort(key=lambda i: (-i["gain"], -i["partner_gain"], abs(i["price_gap"])))
    return {"team": team, "ideas": ideas[:limit], "found": len(ideas)}


def _z_lookup(stats_df: pd.DataFrame) -> dict[str, float]:
    """Total z-score (summed over the 9 categories) per normalized name, same inputs as compute_player_data.
    Shown as the mean (/ len(Z_CATS)); the sum is kept for planning, where only the order and RESERVE_Z count."""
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
            "name": r.player_name, "games": int(r.games_played), "z": round(z.get(norm, 0.0) / len(Z_CATS), 2),
            "status": injuries.get(norm) or "",
        })
    return sorted(out, key=lambda p: -p["z"])


def pricing(punt_categories: list[str] | None, min_games: int | None, nteams: int, budget: int,
            league_id: str | None, free_agents_only: bool, projection_weight_games: float | None = None,
            max_overweight: float = 0.0, per_player_weights: bool = False, span: dict | None = None,
            team_pct: bool = False, team_pct_team: str | None = None) -> dict:
    """Player prices, with each player's z-score and dollar value per category.

    span (stats_source.span_stats) prices on a part of the season (past week, last N games, a date
    range, only games with enough minutes) instead of the full season; Actual $ uses it too.

    Under a punt, categories are weighted as in DraftUtils: punted ones get no weight, and the others
    are overweighted by how much they correlate with what was punted, scaled by max_overweight.
    A category's dollars are its weighted z times the dollars one unit of total z is worth (the slope
    of price over total z among players above the minimum price), so they can be negative.

    team_pct (needs league_id): FG% / FT% z scaled by one fantasy team's shot volume (team_pct_team, default
    mine) as well (`_team_pct`), giving each player Team_Price and Team_Diff; the normal prices don't change.
    """
    stats_df = stats_source.pricing_frame(min_games, projection_weight_games, per_player_weights, span)
    punts = punt_categories or []
    prices = shared.pricing_manager.calculate_prices(
        stats_df, nteams=nteams, budget=budget, use_iterative=True, punt_categories=punts or None,
        max_overweight=max_overweight, n_sample=nteams * ROSTER_SIZE,
    )
    merged = merge_prices_with_stats(stats_df, prices)
    # Each category's z-score (turnovers already flipped, so higher is always better).
    z_cols = [c for c in prices.columns if c not in ("Name", "Total_Z", "Price")]
    if punts:
        # The weights price_players_with_punt_iterative used: correlations from the first, all-player z-scores.
        corr = get_stat_correlation_matrix(calculate_z_scores(stats_df))
        weights = get_punt_weights(prices[["Name", *z_cols]], corr, punts, max_overweight)
    else:
        weights = {c: 1.0 for c in z_cols}
    above_min = prices["Price"] > 1
    per_z = float(np.polyfit(prices.loc[above_min, "Total_Z"], prices.loc[above_min, "Price"], 1)[0])
    # Prices are linear in total z above the floor: price = per_z x the weighted z sum + one constant (the price
    # floor less what replacement-level z is worth), the same for everyone there.
    weighted = sum(prices[c] * weights.get(c, 0.0) for c in z_cols)
    base_dollars = float((prices.loc[above_min, "Price"] - per_z * weighted[above_min]).median())
    # Each category's dollars: its weighted z x per_z plus its weight's share of the constant, so a player's
    # categories add up to his price (on the line: past $1 down they go on below $1, as `_extended`).
    total_weight = sum(weights.get(c, 0.0) for c in z_cols)
    extra = prices[["Name"]].copy()
    for c in z_cols:
        w = weights.get(c, 0.0)
        extra[f"z_{c}"] = prices[c]
        extra[f"d_{c}"] = (prices[c] * per_z + base_dollars / total_weight) * w
    merged = merged.merge(extra, on="Name", how="left")
    if punts:
        # The same players priced with no punts, so each punt price can show its change.
        base = shared.pricing_manager.calculate_prices(stats_df, nteams=nteams, budget=budget, use_iterative=True,
                                                       n_sample=nteams * ROSTER_SIZE)
        base_price = dict(zip(base["Name"], base["Price"]))
        merged["Price_Change"] = merged["Price"] - merged["Name"].map(base_price)
    # Prices come from the total; show the mean over categories. With punts the total is already a
    # weighted mean over the kept categories (the weights sum to 1).
    merged["Mean_Z"] = merged.pop("Total_Z") / (1 if punts else len(Z_CATS))
    if league_id:
        owners = _owners(league_id)
        merged.insert(1, "Owner", [owners.get(_normalize_name(n), "") for n in merged["Name"]])
        if free_agents_only:
            merged = merged[merged["Owner"] == ""]
    # What each player has been worth so far on season stats alone (Lineup tab's Season $), for comparison.
    season = season_prices(nteams, budget, punts, max_overweight, span, min_games)
    merged["Season_Price"] = [season.get(_normalize_name(n)) for n in merged["Name"]]
    team = None
    if team_pct:
        if not league_id:
            raise ValueError("Per team percentage values need a league")
        team, team_cols = _team_pct(league_id, team_pct_team, stats_df, prices, weights)
        merged = merged.merge(team_cols, on="Name", how="left")
    merged = merged.sort_values("Price", ascending=False)
    return {
        "team_pct": team,
        "players": records(merged), "converged": prices.attrs.get("converged"),
        "weights": {c: round(float(w), 3) for c, w in weights.items()}, "dollars_per_z": round(per_z, 2),
        "base_dollars": round(base_dollars, 2),
        "span_dates": stats_source.span_game_dates(span or {}) if stats_source.has_boxscores() else [None, None],
    }


def season_prices(num_teams: int = 12, budget: int = 200, punts: list[str] | None = None,
                  max_overweight: float = 0.0, span: dict | None = None,
                  min_games: int | None = None) -> dict[str, float]:
    """What each player has been worth so far: the Pricing tab's prices on season stats only (no
    projection, no player weights, no minimum games), by normalized name. Past the top 120 they stay
    on the same line (_extended), so they go under $1 and negative. With projection weight 0 and no
    player weights, the top 120 match the Pricing tab's prices exactly. With punts, priced under them."""
    frame = stats_source.pricing_frame(min_games, 0, per_player=False, span=span)
    prices = shared.pricing_manager.calculate_prices(
        frame, nteams=num_teams, budget=budget, use_iterative=True, n_sample=num_teams * ROSTER_SIZE,
        punt_categories=punts or None, max_overweight=max_overweight)
    return _extended(prices)


def _extended(prices: pd.DataFrame) -> dict[str, float]:
    """Prices by normalized name, with everyone at $1 or less moved onto the line the players above
    $1 follow (price is linear in total z there), so they go under $1 and negative."""
    above = prices["Price"] > 1
    slope, intercept = _price_line(prices)
    price = np.where(above, prices["Price"], slope * prices["Total_Z"] + intercept)
    return {_normalize_name(n): round(float(v), 1) for n, v in zip(prices["Name"], price)}


def _price_line(prices: pd.DataFrame) -> tuple[float, float]:
    """(slope, intercept) of price over total z among the players above $1 (prices are linear there)."""
    above = prices["Price"] > 1
    slope, intercept = np.polyfit(prices.loc[above, "Total_Z"], prices.loc[above, "Price"], 1)
    return float(slope), float(intercept)


def team_shooting(league_id: str) -> dict:
    """Each fantasy team's season so far from its team log (`stattracker.latest_logs`):
    {day, my_team_id, teams: {team_id: {name, games, "fg%": {pct, att}, "ft%": {pct, att}}}, avg: {"fg%": att, "ft%": att}},
    att = attempts per game played. Raises ValueError without every team's log or with a team that has no games."""
    lg = store.load_league(league_id)
    if not lg or not lg.get("teams"):
        raise KeyError(f"League {league_id} isn't saved yet")
    day, logs = stattracker.latest_logs(league_id, list(lg["teams"]))
    teams = {}
    for tid, line in logs.items():
        name = lg["teams"][tid].get("name", tid)
        if not line.get("GP"):
            raise ValueError(f"{name}'s team log has no games played yet")
        teams[tid] = {"name": name, "games": line["GP"]}
        for col, (made, att) in {"fg%": ("FGM", "FGA"), "ft%": ("FTM", "FTA")}.items():
            if not line.get(att):
                raise ValueError(f"{name}'s team log has no {att}")
            teams[tid][col] = {"pct": line[made] / line[att], "att": line[att] / line["GP"]}
    avg = {col: float(np.mean([t[col]["att"] for t in teams.values()])) for col in _ATTEMPTS}
    return {"day": day, "my_team_id": lg.get("my_team_id"), "teams": teams, "avg": avg}


def _team_pct(league_id: str, team_id: str | None, stats_df: pd.DataFrame, prices: pd.DataFrame,
              weights: dict[str, float]) -> tuple[dict, pd.DataFrame]:
    """FG% / FT% z for one team's shot volume: impact = attempts x (pct - the pool's pct) x (league's mean attempts
    per game / the team's), on the pool's own line (`_z_line`: z = (impact - pool mean) / pool std), so a team
    with average volume gets the normal z (the team's own pct isn't used). Total z changes by the weighted z differences, the
    price by that times the price line's slope (prices at $1 or less are first put on the line: `_extended`).
    Returns (the team's numbers for the page, {Name, team_z_fg%, team_z_ft%, Team_Price, Team_Diff})."""
    shooting = team_shooting(league_id)
    team_id = team_id or shooting["my_team_id"]
    if team_id not in shooting["teams"]:
        raise KeyError(f"No team {team_id} in league {league_id}")
    team = shooting["teams"][team_id]
    both = stats_df.merge(prices, on="Name", suffixes=("", "_z"))
    out = both[["Name"]].copy()
    delta = np.zeros(len(both))
    cats = {}
    for col, att_col in _ATTEMPTS.items():
        a, b, c = _z_line(both, col)  # z = a * pct * att + b * att + c, so the pool's pct is -b / a
        scale = shooting["avg"][col] / team[col]["att"]
        att = both[att_col].to_numpy(float)
        z = a * (both[col].to_numpy(float) + b / a) * att * scale + c
        out[f"team_z_{col}"] = z.round(2)
        delta += weights.get(col, 0.0) * (z - both[f"{col}_z"].to_numpy(float))
        cats[col] = {"pct": round(team[col]["pct"], 4), "att": round(team[col]["att"], 2),
                     "avg_att": round(shooting["avg"][col], 2), "pool_pct": round(-b / a, 4), "scale": round(scale, 3)}
    slope, _ = _price_line(prices)
    extended = _extended(prices)
    diff = slope * delta
    out["Team_Diff"] = diff.round(1)
    out["Team_Price"] = (np.array([extended[_normalize_name(n)] for n in both["Name"]]) + diff).round(1)
    teams = sorted(({"team_id": t, "name": v["name"]} for t, v in shooting["teams"].items()),
                   key=lambda t: t["name"].lower())
    return ({"team_id": team_id, "team": team["name"], "games": team["games"], "day": shooting["day"],
             "mine": team_id == shooting["my_team_id"], "teams": teams, **cats}, out)


# --- per-player projection weights --------------------------------------------

def player_weights() -> dict:
    """The players with their own projection weight, plus every player name for picking one.

    projection_share is how much of a player's per-game numbers come from his projection:
    W / (W + games played this season), with his own W and with the default one.
    """
    default = stats_source.projection_weight()
    played = {}
    if stats_source.has_boxscores():
        season = shared.get_aggregated_stats()
        played = {stats_source.name_key(n): int(g) for n, g in zip(season["player_name"], season["games_played"])}
    share = lambda w, n: 1.0 if w + n == 0 else w / (w + n)
    players = []
    for key, p in sorted(stats_source.player_weights().items(), key=lambda kv: kv[1]["name"]):
        n = played.get(key, 0)
        players.append({**p, "season_games": n, "projection_share": share(p["weight"], n),
                        "default_share": share(default, n)})
    names = sorted(set(player_stats(per_player=False)["player_name"]))
    return {"players": players, "default_weight": default, "names": names}


def set_player_weight(name: str, weight: float, note: str) -> dict:
    stats_source.set_player_weight(name, weight, note)
    clear_caches()
    return player_weights()


def remove_player_weight(name: str) -> dict:
    stats_source.remove_player_weight(name)
    clear_caches()
    return player_weights()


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

_NBA_REFRESHED_PATH = DATA_DIR / "nba_refreshed.json"
NBA_STEPS = ["schedule", "boxscores", "injuries"]


def nba_refreshed_at() -> str | None:
    """When every NBA data step last succeeded (local time, ISO), for the header's "updated today".

    Before the first such run is recorded, the injury refresh's time stands in for it.
    """
    try:
        return json.loads(_NBA_REFRESHED_PATH.read_text(encoding="utf-8"))["at"]
    except (OSError, ValueError, KeyError):
        pass
    try:
        con = duckdb.connect(DB_PATH, read_only=True)
        try:
            return con.execute("SELECT max(fetched_at) FROM player_injuries").fetchall()[0][0]
        finally:
            con.close()
    except duckdb.Error:
        return None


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
        clear_caches()
        if not failed and set(NBA_STEPS) <= set(steps):
            _NBA_REFRESHED_PATH.write_text(json.dumps({"at": datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")
        self.step = ""
        self.state = "failed" if failed else "done"


data_job = DataJob()


# --- team mean z ------------------------------------------------------------

# (label, z column), in the DraftUtils board's order. z_df flips to/g, so
# higher is better in every category.
Z_CATS = [("PTS", "p/g"), ("AST", "a/g"), ("REB", "r/g"), ("STL", "s/g"), ("BLK", "b/g"),
          ("3PM", "3/g"), ("TO", "to/g"), ("FG%", "fg%"), ("FT%", "ft%")]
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
    """Mean z per category for every team, leaving out ignored players: weighted by games played
    (mean_z, total) and plain, every counted player alike (plain_z, plain_total). total / plain_total: the mean over
    the categories (mean z).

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
        mean, plain = {}, {}
        for label, _ in Z_CATS:
            if counted and sum(weights) > 0:
                mean[label] = round(sum(p["z"][label] * w for p, w in zip(counted, weights)) / sum(weights), 2)
            else:
                mean[label] = None
            plain[label] = round(sum(p["z"][label] for p in counted) / len(counted), 2) if counted else None
        values = [v for v in mean.values() if v is not None]
        plain_values = [v for v in plain.values() if v is not None]
        out.append({
            "name": team.get("name", team_id),
            "mine": team_id == data.get("my_team_id"),
            "mean_z": mean,
            "total": round(sum(values) / len(values), 2) if values else None,
            "plain_z": plain,
            "plain_total": round(sum(plain_values) / len(plain_values), 2) if plain_values else None,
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


def _scoring_day(text: str) -> str:
    """Yahoo's "Tuesday, Oct 20" (no year) as an ISO date in the season: July or later = the season's first year."""
    first = int(SEASON_START[:4])
    md = datetime.strptime(text.split(",", 1)[-1].strip(), "%b %d")
    return md.replace(year=first if md.month >= 7 else first + 1).date().isoformat()


def games_pace(league_id: str, now: datetime | None = None) -> dict | None:
    """A roto league's desired games played by now: the share of the NBA's team-games from the league's first
    scoring day to its last ("Start/End Scoring on") played before the current NBA day (it turns at 3am New York,
    as Yahoo's GP takes the night's games then), times its game cap (Max Games Played x active spots, e.g. 820).
    None for head-to-head; raises ValueError when the settings or the schedule are missing."""
    lg = store.load_league(league_id) or {}
    if "head" in lg.get("scoring_type", "").lower():
        return None
    settings = lg.get("settings", {})
    raw = settings.get("raw", {})
    name = lg.get("name", league_id)
    if not raw.get("Start Scoring on") or not raw.get("End Scoring on") or not settings.get("max_games_played"):
        raise ValueError(f"{name}: its settings have no scoring dates or Max Games Played (refresh the league)")
    start, end = _scoring_day(raw["Start Scoring on"]), _scoring_day(raw["End Scoring on"])
    spots = sum(n for s, n in settings.get("roster_positions", {}).items() if s in balance.ACTIVE)
    cap = int(settings["max_games_played"]) * spots
    day = ((now or datetime.now(ET)).astimezone(ET) - timedelta(hours=3)).date().isoformat()
    con = duckdb.connect(DB_PATH, read_only=True)
    try:
        total, done = con.execute(
            "SELECT count(*), count(*) FILTER (WHERE game_date < ?) FROM nba_schedule WHERE game_date BETWEEN ? AND ?",
            [day, start, end]).fetchone()
    except duckdb.Error as e:
        raise ValueError(f"No NBA schedule to count games from: {e}") from e
    finally:
        con.close()
    if not total:
        raise ValueError(f"{name}: the NBA schedule has no games between {start} and {end}")
    return {"desired": round(cap * done / total, 1), "cap": cap, "share": done / total, "start": start, "end": end,
            "through": day}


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


PUNTABLE = ["p/g", "3/g", "r/g", "a/g", "s/g", "b/g", "to/g", "fg%", "ft%"]


def lineup_prices(nteams: int, punts: list[str] | None = None, min_games: int | None = None,
                  actual: bool = False) -> dict[str, float]:
    """The Pricing tab's prices (its defaults: no minimum games, $200, overweight 0, player weights on),
    by normalized name; with punts, priced under that punt. With ``actual``, Actual $ instead: season
    stats only (no projection or player weights), as Set lineups shows.

    The Pricing tab puts everyone past the top 120 at $1 or $0; here they stay on the same line as
    the top 120 (price linear in total z), so they go under $1 and negative.
    """
    frame = stats_source.pricing_frame(min_games, 0, False) if actual else stats_source.pricing_frame(min_games, None, True)
    prices = shared.pricing_manager.calculate_prices(
        frame, nteams=nteams, budget=200, use_iterative=True, punt_categories=punts or None, max_overweight=0.0,
        n_sample=nteams * ROSTER_SIZE)
    return _extended(prices)


_lineup_price_cache: dict[tuple, dict[str, float]] = {}


def cached_lineup_prices(nteams: int, punts: list[str], actual: bool = False) -> dict[str, float]:
    """lineup_prices, kept until the stats change (clear_caches)."""
    key = (nteams, tuple(sorted(punts)), actual)
    if key not in _lineup_price_cache:
        _lineup_price_cache[key] = lineup_prices(nteams, punts, actual=actual)
    return _lineup_price_cache[key]


RESERVE_Z = 1000.0  # added to a roster-if-starting player's value ($) so the planner gives him an active spot first


def _ris_watchers(lg: dict, team_id: str, date: str, players: list[dict], reserved: dict[str, str],
                  bench_if_not: list[str]) -> list[dict]:
    """Watcher bodies for the roster-if-starting players: if he's in a verified starting lineup, into
    the active spot the plan keeps empty for him (reserved: {player_id: slot}; if it's been filled since,
    the watcher finds him another, see crawl.place_player); and for each of bench_if_not, to BN if his
    team's verified lineup doesn't have him (also after he was moved in: a late scratch)."""
    by_id = {p["player_id"]: p for p in players}
    body = lambda pid, slot, trigger: {  # noqa: E731
        "league_id": lg["league_id"], "team_id": team_id, "date": date, "player_id": pid,
        "player_name": by_id[pid]["name"], "nba_team": by_id[pid]["nba_team"],
        "player_status": by_id[pid]["status"], "slot": slot,
        "bench_id": "", "bench_name": "", "bench_team": "", "bench_locked": False,
        "trigger_name": by_id[pid]["name"], "trigger_team": by_id[pid]["nba_team"], "trigger": trigger,
        "every_min": 2}
    return ([body(pid, slot, "starts") for pid, slot in reserved.items()]
            + [body(pid, "BN", "not_starting") for pid in bench_if_not])


def _held_for_watchers(watchers: list[dict], league_id: str, date: str) -> tuple[set[str], set[str]]:
    """Players a watcher of the day is still waiting to move in (not roster-if-starting's, planned apart): (held, open).
    held: kept on BN by the plan; open: those of them who may also get an active spot kept empty (if one is left over),
    so the watcher can put them in without benching anyone (into any open spot, or into a spot that was empty). One
    whose watcher benches a chosen player just waits on BN: the watcher makes the room."""
    mine = [w for w in watchers if w["league_id"] == league_id and w["date"] == date and w["state"] == "watching"
            and w["slot"] != "BN" and w.get("auto") != "ris"]
    return {w["player_id"] for w in mine}, {w["player_id"] for w in mine if not w.get("bench_id")}


def _watcher_order(watchers: list[dict], league_id: str, date: str) -> dict[str, float]:
    """{player_id: the best (lowest) priority of the day's watchers still waiting to move him in}, ris ones included."""
    order: dict[str, float] = {}
    for w in watchers:
        if (w["league_id"], w["date"], w["state"]) == (league_id, date, "watching") and w["slot"] != "BN":
            order[w["player_id"]] = min(order.get(w["player_id"], math.inf), w.get("priority", 0))
    return order


def _plan_keeping_spots(players: list[dict], candidates: list[str], slot_counts: dict[str, int],
                        max_games: dict | None) -> tuple[dict, list[str]]:
    """The day's plan with an active spot kept for watcher players only where it costs nobody else a start.

    players: as for balance.plan, the watcher players already dnr (kept on BN); candidates: those of them who'd like a
    spot kept, best priority first. The others are planned first; then each candidate in turn gets a spot (planned
    ahead with RESERVE_Z) if every player who was active without him still is. Returns (plan, candidates given one)."""
    plan = balance.plan(players, slot_counts, max_games)
    starters = {pid for pid, s in plan["assign"].items() if s in balance.ACTIVE}
    kept: list[str] = []
    for pid in candidates:
        trial_ids = {*kept, pid}
        trial = balance.plan([{**p, "dnr": False, "value": p.get("value", p["z"]) + RESERVE_Z} if p["player_id"] in trial_ids else p
                              for p in players], slot_counts, max_games)
        if all(trial["assign"][q] in balance.ACTIVE for q in starters) and trial["assign"][pid] in balance.ACTIVE:
            plan, kept = trial, [*kept, pid]
    return plan, kept


def _any_spot_watchers(league_id: str, date: str, player_id: str | None = None) -> list[dict]:
    """The day's "any open spot" picks (Set lineups' Plan column) still waiting to move their player in."""
    return [w for w in watch.for_lineup(league_id, date) if w["trigger"] == watch.ALWAYS and w["state"] == "watching"
            and player_id in (None, w["player_id"])]


def set_lineup_override(league_id: str, date: str, player_id: str, slot: str | None) -> dict[str, str]:
    """Set lineups' Plan column: a slot of my choosing for the day, "ANY" (into any spot that opens, by a watcher
    without conditions that tries every few minutes until his game; its priority among the others on the tab),
    or None (back to the plan). A pick replaces the player's earlier one."""
    for w in _any_spot_watchers(league_id, date, player_id):
        watch.remove(w["id"])
    if slot != watch.ANY_SLOT:
        return store.set_lineup_override(league_id, date, player_id, slot)
    pins = store.set_lineup_override(league_id, date, player_id, None)
    lg = store.load_league(league_id) or {}
    team_id = lg.get("my_team_id")
    read = crawl.day_reads.get((league_id, team_id, date))
    p = next((x for x in (read or {}).get("form", {}).get("players", []) if x["player_id"] == player_id), None)
    if p is None:
        raise KeyError("Read the lineup from Yahoo first: he isn't in the lineup as last read")
    watch.add({"league_id": league_id, "team_id": team_id, "date": date, "player_id": player_id,
               "player_name": p["name"], "nba_team": p["nba_team"], "player_status": p.get("status", ""),
               "slot": watch.ANY_SLOT, "bench_id": "", "bench_name": "", "bench_team": "", "bench_locked": False,
               "trigger_name": p["name"], "trigger_team": p["nba_team"], "trigger": watch.ALWAYS, "every_min": 3},
              place="last")
    return pins


def balance_plans(date: str | None) -> dict:
    """A lineup for my team in every league read for the date: balanced in roto
    leagues, just filled with players who have a game in head-to-head ones.

    A player counts as playing if Yahoo's Opp column shows a game or the NBA
    schedule has one for his team, whatever his Yahoo status (an Out player is planned like
    anyone else; "out" is only shown). Plans are recomputed from the last reads each time.
    """
    date = date or datetime.now(ET).date().isoformat()
    teams_playing = _teams_playing(date)
    stats = player_stats()
    z = _z_lookup(stats) if not stats.empty else {}
    # A player missing from the stats ranks below everyone in them: not being
    # in the projection pool means he isn't expected to be among its best.
    z_unknown = min(z.values()) - 1 if z else 0.0
    do_not_roster = store.load_do_not_roster()
    roster_if_starting = store.load_roster_if_starting()
    today = datetime.now(ET).date().isoformat()
    all_watchers = watch.watchers()
    saved_punts = store.load_punts()
    overrides = store.load_lineup_overrides()
    def prices_for(nteams: int, punts: list[str]) -> dict[str, float]:
        try:
            return cached_lineup_prices(nteams, punts, actual=True)  # Set lineups shows Actual $
        except Exception:  # no stats yet: the plan still works without prices
            return {}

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
        ris = roster_if_starting.get(lg["league_id"], {})
        # Moved in (or being moved in) by a watcher today: planned like anyone else from then on.
        # An "any open spot" pick only once it has: its runs while he's still on BN mostly find no spot.
        moved_in = {w["player_id"] for w in all_watchers if w["league_id"] == lg["league_id"] and w["date"] == date
                    and w["slot"] != "BN" and w["state"] in (("placed", "done") if w.get("trigger") == watch.ALWAYS
                                                             else ("triggered", "sending", "placed", "done"))}
        # Benched by his "not starting" watcher: stays on BN for the day (no spot kept open for him).
        scratched = {w["player_id"] for w in all_watchers if w["league_id"] == lg["league_id"] and w["date"] == date
                     and w["slot"] == "BN" and w.get("auto") == "ris" and w["state"] == "done"}
        moved_in -= scratched
        nteams = len(lg.get("teams", {})) or 12
        punts = [c for c in saved_punts.get(lg["league_id"], []) if c in PUNTABLE]
        price = prices_for(nteams, [])
        punt_price = prices_for(nteams, punts) if punts else {}
        # Who plays when slots run out: Punt $ under my punt, else Actual $ (as shown); no prices: total z.
        ranking = punt_price if punts else price
        value_unknown = min(ranking.values()) - 1 if ranking else 0.0
        pins = overrides.get(lg["league_id"], {}).get(date, {})
        for p in read["form"]["players"]:
            nba = _YAHOO_TO_ESPN.get(p["nba_team"], p["nba_team"])
            key = _normalize_name(names.to_stats_name(p["name"]))
            known = z.get(key)
            pin = pins.get(p["player_id"])
            if pin and (p["locked"] or (pin not in (p.get("options") or []) and pin != p["slot"])):
                entry["warnings"].append(f"{p['name']}: can't keep him in {pin} by hand"
                                         f" ({'his game has started' if p['locked'] else 'not a slot Yahoo offers him'})")
                pin = None
            players.append({
                **p,
                "playing": bool(p["opponent"]) or nba in teams_playing,
                "out": p["status"] in _OUT_STATUSES,
                "z": z_unknown if known is None else known,
                "has_stats": known is not None,
                "dnr": p["player_id"] in do_not_roster.get(lg["league_id"], {}),
                "ris": p["player_id"] in ris,
                **({"value": ranking.get(key, value_unknown)} if ranking else {}),
                "pin": pin,
            })
        # More pins in a slot than it has room for (after the locked and IL players in it): the extra ones are dropped.
        room = {s: n - sum(1 for p in players if p["slot"] == s and (p["locked"] or s in balance.INACTIVE and p["pin"] in (None, s)))
                for s, n in slot_counts.items() if s != "BN"}
        for p in players:
            if not p["pin"] or p["pin"] == "BN" or (p["pin"] in balance.INACTIVE and p["slot"] == p["pin"]):
                continue  # the bench holds anyone; an IL player kept in his IL spot is counted already
            if room.get(p["pin"], 0) <= 0:
                entry["warnings"].append(f"{p['name']}: no room left in {p['pin']} for him; planned instead")
                p["pin"] = None
            else:
                room[p["pin"]] -= 1
        if date >= today:  # first, so the plan below already holds a spot for today's permanent watchers
            entry["warnings"] += watch.sync_permanent(lg["league_id"], team_id, date, players)
        day_watchers = watch.watchers()
        held, held_open = _held_for_watchers(day_watchers, lg["league_id"], date)
        priority = _watcher_order(day_watchers, lg["league_id"], date)
        slots_now = {p["player_id"]: p["slot"] for p in players}
        # Moved in by his watcher, then benched again (a higher-priority watcher needed the room, auto-bench, or by
        # hand): stays on BN for the day like a scratched one.
        moved_out = {pid for pid in moved_in if slots_now.get(pid) == "BN" and not any(
            w["player_id"] == pid and w["state"] in ("triggered", "sending") for w in day_watchers if w["league_id"] == lg["league_id"])}
        moved_in -= moved_out
        scratched |= moved_out
        if not teams_playing and not any(p["opponent"] for p in players):
            entry["warnings"].append("No games found for this date in Yahoo's page or the NBA schedule")
        # Roster-if-starting players (until a watcher moved them in) and a custom watcher's player waiting to be
        # moved in (e.g. "Draymond in if Curry starts") wait on BN. Everyone else is planned first; then, by watcher
        # priority, each waiting player with a game gets an active spot kept empty if one is left over, so his
        # watcher can move him in without benching anyone. One without a game stays on BN, as do-not-roster.
        waiting = {p["player_id"] for p in players if (p["ris"] and p["player_id"] not in moved_in or p["player_id"] in held
                                                      or p["player_id"] in moved_out) and not p["locked"] and not p["pin"]}
        by_id = {p["player_id"]: p for p in players}
        candidates = sorted((p["player_id"] for p in players if p["player_id"] in waiting and p["playing"]
                             and p["player_id"] not in scratched and (p["ris"] or p["player_id"] in held_open)),
                            key=lambda pid: (priority.get(pid, math.inf), -by_id[pid]["z"]))
        try:
            result_plan, kept = _plan_keeping_spots(
                [{**p, "dnr": p["dnr"] or p["player_id"] in waiting} for p in players], candidates, slot_counts, max_games)
        except ValueError as e:
            entry["warnings"].append(f"Couldn't plan: {e}")
            continue
        reserved = {}
        any_spot = {w["player_id"] for w in _any_spot_watchers(lg["league_id"], date)}
        for pid in kept:
            if pid in any_spot:  # an "any open spot" pick with a spot left over just takes it (his watcher then waits)
                continue
            reserved[pid] = result_plan["assign"][pid]
            result_plan["assign"][pid] = "BN"
        for pid in candidates:
            if pid not in reserved and pid not in any_spot:  # an "any open spot" pick waits for a spot to free up anyway
                entry["warnings"].append(f"{by_id[pid]['name']}: no spot kept open for him (the players without a watcher "
                                         "fill the lineup); his watcher still puts him in if a spot opens, or benches a "
                                         "lower-priority watcher's player")
        current = {p["player_id"]: p["slot"] for p in players}
        result_plan["moves"] = {pid: s for pid, s in result_plan["assign"].items() if s != current[pid]}
        entry["moves"] = result_plan["moves"]
        entry["benched"] = result_plan["benched"]
        entry["idle_active"] = result_plan["idle_active"]
        entry["do_not_roster"] = do_not_roster.get(lg["league_id"], {})
        entry["punts"] = punts
        entry["ranked_by"] = ("punt" if punts else "actual") if ranking else "z"
        if date >= today:
            # Bench him if his verified lineup doesn't have him: every roster-if-starting player with a game
            # today, also one already moved in (a late scratch).
            bench_if_not = [p["player_id"] for p in players if p["ris"] and p["playing"] and not p["locked"]]
            # Without a spot kept: into any open spot (or a lower-priority watcher's) if he starts.
            ris_reserved = {pid: reserved.get(pid, watch.ANY_SLOT) for pid in candidates if pid in ris}
            wanted = _ris_watchers(lg, team_id, date, players, ris_reserved, bench_if_not)
            entry["warnings"] += watch.sync_auto(lg["league_id"], date, wanted)
        entry["watchers"] = [{k: w.get(k) for k in ("id", "player_id", "player_name", "slot", "bench_id", "bench_name",
                                                    "trigger", "trigger_name", "trigger_team", "also", "state", "auto",
                                                    "permanent", "every_min", "priority", "game_start")}
                             for w in watch.for_lineup(lg["league_id"], date)]
        entry["permanent"] = watch.permanent(lg["league_id"])
        entry["empty"] = read["form"].get("empty", [])
        if not h2h:
            try:
                entry["pace"] = games_pace(lg["league_id"])
            except ValueError as e:
                entry["warnings"].append(f"No desired games: {e}")
        entry["players"] = []
        lineup_ease = _lineup_ease(players, lg["league_id"])
        tipoff = {}
        try:
            for team in {p["nba_team"] for p in players if p["playing"]}:
                start, _ = watch.game_start(team, date)
                tipoff[team] = start.isoformat() if start else None
        except Exception as e:  # ESPN unreachable: the plan still works, without game times
            entry["warnings"].append(f"No game times (ESPN's scoreboard: {e})")
        for p in players:
            key = _normalize_name(names.to_stats_name(p["name"]))
            entry["players"].append(
                {k: p[k] for k in ("player_id", "name", "slot", "opponent", "playing", "out", "locked", "status", "dnr", "ris",
                                   "nba_team", "pin")}
                | {"options": p.get("options") or [], "z": round(p["z"] / len(Z_CATS), 2) if p["has_stats"] else None, "planned": result_plan["assign"][p["player_id"]],
                   "price": price.get(key), "punt_price": punt_price.get(key) if punts else None,
                   "ease": lineup_ease.get(p["player_id"]), "tipoff": tipoff.get(p["nba_team"]) if p["playing"] else None})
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
