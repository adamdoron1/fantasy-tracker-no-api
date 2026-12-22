"""services: prices (Blend $ / Actual $), team and lineup prices, rare free agents, price trends and friends.

Prices need a real pool: the tracker prices the top 120 on a line and ranks 121-156 at $1 whatever the league
size, so the box scores hold 170 players (seeded random, better players first).
"""

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from ftna import services, stats_source, stattracker, store
from ftna.config import DB_PATH
from ftna.crawl import ET
from ftna.tracker.schedule_planner import _normalize_name

COLUMNS = ["team", "oponent", "home", "player_id", "name", "minutes", "REB", "AST", "STL", "BLK", "TO",
           "PTS", "3PM", "FGA", "FGM", "FTA", "FTM", "game_date"]
NBA = ["BOS", "NYK", "LAL", "DEN", "MIA"]
DAYS = ["2026-10-21", "2026-10-22", "2026-10-23"]
POOL = 170


def pname(i: int) -> str:
    return f"Pool Player {i:03d}"


def pool_rows(days: list[str], players: int = POOL, seed: int = 0) -> list[list]:
    """Box score rows: player i is better the lower i is, with his own shape (shooter, big, ...)."""
    rng = np.random.RandomState(seed)
    rows = []
    for i in range(players):
        q = 1 - i / players
        shape = rng.uniform(0.5, 1.5, size=6)
        fg, ft = rng.uniform(0.4, 0.62), rng.uniform(0.6, 0.92)
        for d in days:
            fga = rng.poisson(4 + 12 * q)
            fta = rng.poisson(1 + 5 * q * shape[0])
            fgm, ftm = rng.binomial(fga, fg), rng.binomial(fta, ft)
            threes = min(fgm, rng.poisson(0.3 + 2.5 * q * shape[1]))
            pts = 2 * fgm + threes + ftm
            rows.append([NBA[i % len(NBA)], "OPP", True, 1000 + i, pname(i), f"{int(14 + 20 * q)}:00",
                         int(rng.poisson(2 + 7 * q * shape[2])), int(rng.poisson(1 + 5 * q * shape[3])),
                         int(rng.poisson(0.4 + 1.2 * q)), int(rng.poisson(0.2 + 1.5 * q * shape[4])),
                         int(rng.poisson(0.8 + 2 * q * shape[5])), int(pts), int(threes), int(fga), int(fgm),
                         int(fta), int(ftm), d])
    return rows


def insert_rows(rows: list[list]) -> None:
    stats_source.ensure_boxscores_table()
    con = duckdb.connect(DB_PATH)
    try:
        con.executemany(f"INSERT INTO boxscores VALUES ({', '.join('?' * len(COLUMNS))})", rows)
    finally:
        con.close()
    stats_source.invalidate()


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> Iterator[None]:
    """Caches cleared; a projection CSV that rates two weak pool players as stars (so Blend $ != Actual $)."""
    csv = data_dir / "stats_projections.csv"
    csv.write_text("Name,Team,Pos,G,m/g,p/g,3/g,r/g,a/g,s/g,b/g,fg%,fga/g,ft%,fta/g,to/g\n"
                   f"{pname(150)},BOS,PG,70,36,30,3,10,8,2,1,0.55,20,0.9,8,2\n"
                   f"{pname(160)},NYK,C,70,36,25,0,14,3,1,3,0.6,16,0.7,6,2\n", encoding="utf-8")
    monkeypatch.setattr(stats_source, "PROJECTIONS_CSV", str(csv))
    monkeypatch.setattr(stats_source, "_player_weights", None)
    stats_source.invalidate()
    services.clear_caches()
    yield
    stats_source.invalidate()
    services.clear_caches()


@pytest.fixture
def pool() -> None:
    insert_rows(pool_rows(DAYS))


def roster_entry(name: str, slot: str = "BN") -> dict:
    return {"name": name, "player_id": str(abs(hash(name)) % 10**6), "selected_position": slot,
            "eligible_positions": ["PG"], "editorial_team_abbr": "BOS", "status": ""}


def save_league(league_id: str, rosters: dict[str, list[str]], my_team: str = "1", num_teams: int | None = None,
                read_at: dict[str, str] | None = None, scoring: str = "Rotisserie") -> None:
    """A league in the saved shape; team ids "1", "2", ... named Team <id>; read_at per team (default one day)."""
    teams = {tid: {"name": f"Team {league_id}-{tid}", "roster": [roster_entry(n) for n in names],
                   "read_at": (read_at or {}).get(tid, "2026-11-20T04:00:00-05:00")}
             for tid, names in rosters.items()}
    store.save_league({"league_id": league_id, "name": f"League {league_id}", "my_team_id": my_team,
                       "teams": teams, "scoring_type": scoring, "warnings": [],
                       "settings": {"num_teams": num_teams or len(teams), "scoring_type": scoring}})


def key(i: int) -> str:
    return _normalize_name(pname(i))


# --- _extended ------------------------------------------------------------------------

def test_extended_puts_everyone_at_or_below_one_dollar_on_the_line_of_those_above():
    z = np.array([5.0, 3.0, 1.0, 0.0, -2.0, -4.0])
    prices = pd.DataFrame({"Name": [f"P{i}" for i in range(6)], "Total_Z": z,
                           "Price": [2 * 5 + 6, 2 * 3 + 6, 2 * 1 + 6, 1.0, 1.0, 0.0]})
    out = services._extended(prices)
    assert out == {"p0": 16.0, "p1": 12.0, "p2": 8.0, "p3": 6.0, "p4": 2.0, "p5": -2.0}


# --- season_prices / lineup_prices ---------------------------------------------------------

def test_season_prices_pool_is_nteams_times_roster_size(pool: None, monkeypatch: pytest.MonkeyPatch):
    seen = []
    real = services.shared.pricing_manager.calculate_prices

    def spy(frame: pd.DataFrame, **kwargs) -> pd.DataFrame:
        seen.append(kwargs)
        return real(frame, **kwargs)

    monkeypatch.setattr(services.shared.pricing_manager, "calculate_prices", spy)
    three = services.season_prices(3)
    assert seen[-1]["n_sample"] == 39 and seen[-1]["nteams"] == 3
    monkeypatch.setattr(services, "ROSTER_SIZE", 5)
    smaller_pool = services.season_prices(3)
    assert seen[-1]["n_sample"] == 15
    assert three != smaller_pool  # the pool the z-scores are measured against moves the prices


def test_season_prices_spend_the_budget_on_the_top_120_and_go_negative_below(pool: None):
    prices = services.season_prices(2)
    values = sorted(prices.values(), reverse=True)
    assert len(values) == POOL
    # Top 120 are on the line: nteams x budget less the 36 one-dollar players (ranks 121-156).
    assert sum(values[:120]) == pytest.approx(2 * 200 - 36, abs=6)
    assert values[119] >= 1 and values[120] <= 1.05
    assert values[-1] < 0  # extended below $1
    assert values == sorted(values, reverse=True)
    assert prices[key(0)] > prices[key(85)] > prices[key(169)]


def test_season_prices_ignore_projection_and_player_weights(pool: None):
    before = services.season_prices(2)
    stats_source.set_player_weight(pname(160), 50)
    stats_source.set_projection_weight(30)
    stats_source.invalidate()
    assert services.season_prices(2) == before


def test_blend_equals_actual_with_projection_zero_and_no_player_weights(pool: None):
    stats_source.set_projection_weight(0)
    stats_source.invalidate()
    assert services.lineup_prices(2) == services.lineup_prices(2, actual=True)


def test_blend_uses_projection_and_player_weights_but_actual_does_not(pool: None):
    actual = services.lineup_prices(2, actual=True)
    blend = services.lineup_prices(2)
    assert blend[key(150)] > actual[key(150)] + 3  # projected as a star, W = 10 over 3 games
    stats_source.set_player_weight(pname(150), 0)  # his own W: season only
    services.clear_caches()
    assert services.lineup_prices(2)[key(150)] < blend[key(150)]
    assert services.lineup_prices(2, actual=True) == actual


def test_pricing_tab_blend_price_matches_actual_for_the_top_120_at_projection_zero(pool: None):
    out = services.pricing(None, None, 2, 200, None, False, projection_weight_games=0)
    top = [p for p in out["players"] if p["Price"] > 1]
    assert len(top) == 120
    for p in top:
        assert p["Season_Price"] == pytest.approx(p["Price"], abs=0.05)
    below = [p for p in out["players"] if p["Price"] <= 1]
    assert any(p["Season_Price"] < 0 for p in below)  # Actual $ keeps going below $1


@pytest.mark.parametrize("punts", [None, ["p/g", "3/g"]])
def test_category_dollars_add_up_to_the_price(pool: None, punts: list[str] | None):
    out = services.pricing(punts, None, 2, 200, None, False, projection_weight_games=0)
    cats = services.PUNTABLE
    for p in out["players"]:
        total = sum(p[f"d_{c}"] for c in cats)
        if p["Price"] > 1:
            assert total == pytest.approx(p["Price"], abs=1e-6)
        else:  # below $1 on the same line as Actual $
            assert total == pytest.approx(p["Season_Price"], abs=0.06)
        for c in punts or []:
            assert p[f"d_{c}"] == 0


def test_actual_prices_follow_the_span(pool: None):
    full = services.season_prices(2)
    last_day = services.season_prices(2, span={"kind": "range", "start": DAYS[-1]})
    assert last_day != full
    out = services.pricing(None, None, 2, 200, None, False, projection_weight_games=0,
                           span={"kind": "range", "start": DAYS[-1]})
    assert out["span_dates"] == (DAYS[-1], DAYS[-1])
    by_key = {_normalize_name(p["Name"]): p["Season_Price"] for p in out["players"]}
    assert by_key[key(0)] == last_day[key(0)]


def test_punt_prices_drop_the_punted_category(pool: None):
    frame = stats_source.pricing_frame(None, 0)
    impact = (frame["fg%"] - frame["fg%"].mean()) * frame["fga/g"]
    best_fg = _normalize_name(frame.loc[impact.idxmax(), "Name"])
    worst_fg = _normalize_name(frame.loc[impact.idxmin(), "Name"])
    plain = services.lineup_prices(2, actual=True)
    punt = services.lineup_prices(2, ["fg%"], actual=True)
    assert punt[best_fg] < plain[best_fg]
    assert punt[worst_fg] > plain[worst_fg]


def test_cached_lineup_prices_keep_until_cleared(pool: None, monkeypatch: pytest.MonkeyPatch):
    calls = []
    monkeypatch.setattr(services, "lineup_prices", lambda n, p, actual=False: calls.append((n, p, actual)) or {})
    services.cached_lineup_prices(2, ["fg%", "to/g"])
    services.cached_lineup_prices(2, ["to/g", "fg%"])  # same punt, other order
    services.cached_lineup_prices(2, ["to/g", "fg%"], actual=True)
    assert len(calls) == 2
    services.clear_caches()
    services.cached_lineup_prices(2, ["fg%", "to/g"])
    assert len(calls) == 3


# --- z pool ---------------------------------------------------------------------------

def test_player_z_measures_against_the_top_nteams_x_13_with_attempt_weighted_percentages(pool: None):
    stats_source.set_projection_weight(0)
    stats_source.invalidate()
    z = services._player_z(2)
    stats = stats_source.player_stats()
    # First pass: everyone; pool: the top 26 by that total.
    first = services.calculate_z_scores(pd.DataFrame({
        "Name": stats["player_name"], "g": stats["games_played"], "p/g": stats["points"],
        "3/g": stats["three_ptm"], "r/g": stats["rebounds"], "a/g": stats["assists"], "s/g": stats["steals"],
        "b/g": stats["blocks"], "to/g": stats["turnovers"], "fga/g": stats["fga"], "fta/g": stats["fta"],
        "fg%": stats["fg_pct"], "ft%": stats["ft_pct"]}))
    pool_rows_ = stats.loc[pd.Series(services.calculate_total_z(first)).nlargest(26).index]
    pool_fg = pool_rows_["fgm"].sum() / pool_rows_["fga"].sum()
    assert pool_fg != pytest.approx(pool_rows_["fg_pct"].mean(), abs=1e-4)  # weighting matters here
    impact = (pool_rows_["fg_pct"] - pool_fg) * pool_rows_["fga"]
    p = stats.set_index("player_name").loc[pname(100)]
    expected_fg = ((p["fg_pct"] - pool_fg) * p["fga"] - impact.mean()) / impact.std()
    assert z.loc[key(100), "fg%"] == pytest.approx(expected_fg)
    expected_pts = (p["points"] - pool_rows_["points"].mean()) / pool_rows_["points"].std()
    assert z.loc[key(100), "p/g"] == pytest.approx(expected_pts)


def test_team_z_is_games_weighted_and_skips_ignored_and_unknown_players(pool: None):
    stats_source.set_projection_weight(0)
    stats_source.invalidate()
    save_league("L1", {"1": [pname(0), pname(50), "Nobody Known"], "2": [pname(100), pname(120)]})
    insert_rows(pool_rows(["2026-10-24"], players=1, seed=1))  # player 0 now has 4 games, everyone else 3
    out = services.team_z("L1", ignore=[pname(120)])
    mine = next(t for t in out["teams"] if t["mine"])
    z = services._player_z(2)
    w0, w50 = 4, 3
    expected = (z.loc[key(0), "p/g"] * w0 + z.loc[key(50), "p/g"] * w50) / (w0 + w50)
    assert mine["mean_z"]["PTS"] == pytest.approx(expected, abs=0.006)
    plain = (round(z.loc[key(0), "p/g"], 2) + round(z.loc[key(50), "p/g"], 2)) / 2  # every player alike
    assert mine["plain_z"]["PTS"] == pytest.approx(plain, abs=0.006)
    assert mine["plain_total"] == pytest.approx(sum(mine["plain_z"].values()) / 9, abs=0.01)
    assert (mine["rated"], mine["roster_size"]) == (2, 3)
    assert next(p for p in mine["players"] if p["name"] == "Nobody Known")["z"] is None
    other = next(t for t in out["teams"] if not t["mine"])
    assert other["rated"] == 1  # player 120 ignored
    assert other["mean_z"]["PTS"] == pytest.approx(round(z.loc[key(100), "p/g"], 2), abs=0.006)
    assert other["plain_z"] == other["mean_z"]  # one player: both means are his z
    assert out["teams"][0]["total"] >= out["teams"][1]["total"]
    with pytest.raises(KeyError):
        services.team_z("nope", [])


# --- team prices, roster values ------------------------------------------------------------

def test_team_prices_give_actual_and_my_punt_price(pool: None):
    save_league("L1", {"1": [pname(0), pname(80), "Nobody Known"], "2": [pname(5)]})
    store.set_punts("L1", ["fg%", "not-a-category"])
    actual = services.lineup_prices(2, actual=True)
    punt = services.lineup_prices(2, ["fg%"], actual=True)

    mine = services.team_prices("L1", "Team L1-1")
    assert mine["mine"] and mine["punts"] == ["fg%"]
    by_name = {p["name"]: p for p in mine["players"]}
    assert by_name[pname(0)]["actual"] == actual[key(0)]
    assert by_name[pname(80)]["punt"] == punt[key(80)]
    assert by_name["Nobody Known"]["actual"] is None

    theirs = services.team_prices("L1", "Team L1-2")
    assert not theirs["mine"] and theirs["punts"] == []
    assert "punt" not in theirs["players"][0]
    assert theirs["players"][0]["actual"] == actual[key(5)]
    store.set_team_punts("L1", "2", ["b/g"])
    theirs = services.team_prices("L1", "Team L1-2")
    assert theirs["punts"] == ["b/g"]
    assert theirs["players"][0]["punt"] == services.lineup_prices(2, ["b/g"], actual=True)[key(5)]
    with pytest.raises(KeyError):
        services.team_prices("L1", "No Such Team")


def save_team_logs(league_id: str, lines: dict[str, tuple[int, int, int, int, int]], day: str = "2026-11-20") -> None:
    """Season team logs as the Stats tracker saves them: {team_id: (GP, FGM, FGA, FTM, FTA)}."""
    logs = {tid: {"at": f"{day}T04:00:00-05:00", "line": {"GP": gp, "FGM": fgm, "FGA": fga, "FTM": ftm, "FTA": fta}}
            for tid, (gp, fgm, fga, ftm, fta) in lines.items()}
    stattracker._write(league_id, {"logs": {day: logs}, "lines": {}, "starts": {}})


def test_team_pct_prices_fg_and_ft_against_one_teams_pct_and_volume(pool: None):
    save_league("L1", {"1": [pname(0)], "2": [pname(5)]})
    run = lambda team=None: services.pricing(None, None, 2, 200, "L1", False, projection_weight_games=0,  # noqa: E731
                                             team_pct=True, team_pct_team=team)
    with pytest.raises(ValueError, match="season log"):
        run()
    normal = services.pricing(None, None, 2, 200, "L1", False, projection_weight_games=0)
    assert normal["team_pct"] is None and "Team_Price" not in normal["players"][0]

    # Team 1 takes half team 2's shots per game: 2/3 of the league's mean, so its impacts are x1.5; team 2's x0.75.
    # Their own percentages (30% and 95%) don't matter: impact is measured against the pool's.
    save_team_logs("L1", {"1": (1000, 300_000, 1_000_000, 300_000, 1_000_000),
                          "2": (1000, 1_900_000, 2_000_000, 1_900_000, 2_000_000)})
    mine, theirs = run(), run("2")
    assert mine["team_pct"]["team_id"] == "1" and mine["team_pct"]["mine"] and not theirs["team_pct"]["mine"]
    assert mine["team_pct"]["fg%"]["scale"] == 1.5 and theirs["team_pct"]["ft%"]["scale"] == 0.75
    assert [t["team_id"] for t in mine["team_pct"]["teams"]] == ["1", "2"]
    for out, scale in ((mine, 1.5), (theirs, 0.75)):
        assert [p["Price"] for p in out["players"]] == [p["Price"] for p in normal["players"]]  # normal prices stay
        for p in out["players"]:
            for c in ("fg%", "ft%"):  # the pool's impacts average 0, so the team's z is the normal z x the scale
                assert p[f"team_z_{c}"] == pytest.approx(scale * p[f"z_{c}"], abs=0.006)
            if p["Price"] > 1:
                assert p["Team_Price"] == pytest.approx(p["Price"] + p["Team_Diff"], abs=0.06)
    with pytest.raises(KeyError):
        run("9")


def test_roster_values_sum_blend_prices_by_sign_and_my_punt(pool: None):
    blend = services.lineup_prices(2)
    by_name = {pname(i): blend[key(i)] for i in range(POOL)}
    neg1, neg2 = sorted(by_name, key=by_name.get)[:2]
    assert by_name[neg1] < 0 and by_name[neg2] < 0
    save_league("L1", {"1": [pname(0), neg1], "2": [pname(1), neg2, pname(2)]})
    store.set_punts("L1", ["to/g"])
    punt = services.lineup_prices(2, ["to/g"])
    values = services.roster_values("L1")
    assert values[""] == {"punts": ["to/g"]}
    assert values["Team L1-1"]["value"] == pytest.approx(by_name[pname(0)], abs=0.05)
    assert values["Team L1-1"]["value_neg"] == pytest.approx(by_name[neg1], abs=0.05)
    assert values["Team L1-1"]["punt_value"] == pytest.approx(punt[key(0)], abs=0.05)
    assert values["Team L1-2"]["value"] == pytest.approx(by_name[pname(1)] + by_name[pname(2)], abs=0.05)
    assert values["Team L1-2"]["value_neg"] == pytest.approx(by_name[neg2], abs=0.05)
    assert "punt_value" not in values["Team L1-2"]
    store.set_team_punts("L1", "2", ["fg%", "b/g"])  # another team's punts set by hand
    punt2 = services.lineup_prices(2, ["fg%", "b/g"])
    values = services.roster_values("L1")
    assert values["Team L1-2"]["punts"] == ["FG%", "BLK"] and values["Team L1-1"]["punts"] == ["TO"]
    assert values["Team L1-2"]["punt_value"] == pytest.approx(
        sum(punt2[k] for k in (key(1), _normalize_name(neg2), key(2)) if punt2[k] > 0), abs=0.05)


# --- rare free agents ------------------------------------------------------------------

def test_availability_lists_players_rostered_somewhere_and_free_elsewhere(pool: None):
    a, b, c, d, e = pname(30), pname(2), pname(60), pname(0), pname(1)
    f = pname(169)  # filler, so every team has a roster
    save_league("L1", {"1": [a, b, d], "2": [f]})
    save_league("L2", {"1": [d], "2": [a, c, f]})
    save_league("L3", {"1": [d], "2": [f]})
    save_league("L4", {"1": [e], "2": [c]}, num_teams=3)  # a team's roster wasn't read
    save_league("L5", {"1": [e], "2": [c]}, read_at={"2": "2026-11-19T04:00:00-05:00"})  # read on two days
    save_league("L6", {"1": [e], "2": [c]}, read_at={"1": "", "2": ""}, scoring="Head-to-Head")
    save_league("L7", {"1": [e], "2": []})  # an empty roster counts as not read
    out = services.availability()

    assert [lg["league_id"] for lg in out["leagues"]] == ["L1", "L2", "L3"]
    assert out["partial"] == ["League L4", "League L5", "League L6", "League L7"]
    rows = {r["name"]: r for r in out["players"]}
    assert d not in rows and f not in rows and e not in rows  # rostered everywhere / only in partial leagues
    assert [r["name"] for r in out["players"]] == [a, b, c]  # 2 leagues first, then by Actual $
    assert rows[a]["free"] == ["L3"] and rows[a]["n_rostered"] == 2
    assert rows[a]["rostered"]["L1"] == {"team": "Team L1-1", "mine": True}
    assert rows[a]["rostered"]["L2"] == {"team": "Team L2-2", "mine": False}
    assert rows[b]["free"] == ["L2", "L3"]
    assert rows[b]["actual"] == services.lineup_prices(12, actual=True)[key(2)]
    assert rows[b]["blend"] == services.lineup_prices(12)[key(2)]


def test_availability_without_stats_still_lists_players():
    save_league("L1", {"1": ["Solo Guy"], "2": ["Both Guy"]})
    save_league("L2", {"1": ["Both Guy"], "2": ["Other Guy"]})
    out = services.availability()
    assert {r["name"]: (r["actual"], r["free"]) for r in out["players"]} == {
        "Solo Guy": (None, ["L2"]), "Other Guy": (None, ["L1"])}


# --- price trends -----------------------------------------------------------------------

@pytest.fixture
def trend_games() -> None:
    """Opening night: only 10 players (too few to price); the next two days: the whole pool."""
    first = [r for r in pool_rows(["2026-10-20"], seed=3) if int(r[4][-3:]) < 10]
    insert_rows(first + pool_rows(DAYS[:2]))


def test_price_trends_price_each_day_on_stats_up_to_it(trend_games: None):
    save_league("L1", {"1": [pname(0)], "2": [pname(1), pname(2)]})
    out = services.price_trends("L1")
    assert out["days"] == ["2026-10-20", *DAYS[:2]]
    assert out["nteams"] == 2 and out["my_team"] == "Team L1-1"
    players = {p["key"]: p for p in out["players"]}
    assert len(players) == POOL
    assert all(p["prices"][0] is None for p in players.values())  # opening night couldn't be priced
    day2 = services.season_prices(2, span={"kind": "range", "end": DAYS[0]})
    day3 = services.season_prices(2, span={"kind": "range", "end": DAYS[1]})
    assert players[key(0)]["prices"][1:] == [day2[key(0)], day3[key(0)]]
    assert players[key(150)]["prices"][1:] == [day2[key(150)], day3[key(150)]]
    assert players[key(0)]["owner"] == "Team L1-1" and players[key(1)]["owner"] == "Team L1-2"
    assert players[key(3)]["nba_team"] == "DEN" and players[key(3)]["name"] == pname(3)
    last = [p["prices"][-1] for p in out["players"]]
    assert last == sorted(last, reverse=True)


def test_price_trends_between_two_dates_ignore_the_games_outside(trend_games: None):
    insert_rows(pool_rows([DAYS[2]], seed=7))
    out = services.price_trends(None, DAYS[0], DAYS[1])
    assert out["days"] == DAYS[:2] and (out["start"], out["end"]) == (DAYS[0], DAYS[1])
    players = {p["key"]: p for p in out["players"]}
    # Each day on the games from the start to it only: the last day is the Pricing tab's Actual $ for that range.
    first = services.season_prices(12, span={"kind": "range", "start": DAYS[0], "end": DAYS[0]})
    whole = services.season_prices(12, span={"kind": "range", "start": DAYS[0], "end": DAYS[1]})
    assert players[key(0)]["prices"] == [first[key(0)], whole[key(0)]]
    assert players[key(150)]["prices"][-1] == whole[key(150)]
    assert whole[key(0)] != services.season_prices(12, span={"kind": "range", "end": DAYS[1]})[key(0)]  # opening night left out


def test_price_trends_between_dates_without_games_fail():
    insert_rows(pool_rows(DAYS[:1]))
    with pytest.raises(ValueError, match="No games between"):
        services.price_trends(None, "2030-01-01", "2030-01-05")


def test_price_trends_without_a_league_use_twelve_teams_and_no_owners(trend_games: None):
    out = services.price_trends(None)
    assert out["nteams"] == 12 and out["my_team"] == ""
    assert all(p["owner"] == "" for p in out["players"])


def test_price_trends_are_cached_until_box_scores_change(trend_games: None, monkeypatch: pytest.MonkeyPatch):
    calls = []
    real = services.season_prices
    monkeypatch.setattr(services, "season_prices", lambda *a, **k: calls.append(k["span"]["end"]) or real(*a, **k))
    services.price_trends(None)
    assert len(calls) == 3
    services.price_trends(None)
    assert len(calls) == 3  # served from the cache
    insert_rows(pool_rows([DAYS[2]], seed=7))  # a new game day (insert_rows invalidates stats_source)
    out = services.price_trends(None)
    assert out["days"][-1] == DAYS[2]
    assert len(calls) == 7


# --- game log -------------------------------------------------------------------------

def test_game_log_prices_each_game_and_averages_to_actual_price(pool: None):
    actual = services.season_prices(12)
    for i in (0, 60, 150):  # above $1, near the line's end, far below $1
        log = services.game_log(key(i), None)
        assert log["name"] == pname(i) and log["nteams"] == 12
        assert [g["date"] for g in log["games"]] == DAYS[::-1]  # newest first
        assert log["average"] == pytest.approx(actual[key(i)], abs=0.11)


def test_game_log_z_matches_season_z_for_a_one_game_player(pool: None):
    """A player with one game: that game's z per category is his season z, and its $ is his Actual $."""
    insert_rows([[*row[:4], "Solo Player", *row[5:]] for row in pool_rows([DAYS[0]], players=1, seed=5)])
    frame = stats_source.pricing_frame(None, 0, per_player=False)
    prices = services.shared.pricing_manager.calculate_prices(frame, nteams=12, budget=200, use_iterative=True,
                                                              n_sample=12 * services.ROSTER_SIZE)
    season = prices.set_index("Name").loc["Solo Player"]
    (game,) = services.game_log(_normalize_name("Solo Player"), None)["games"]
    for col, z in game["z"].items():
        assert z == pytest.approx(season[col], abs=0.006)
    assert game["Z"] == pytest.approx(season["Total_Z"] / 9, abs=0.006)
    assert game["price"] == pytest.approx(services.season_prices(12)["solo player"], abs=0.11)


def test_game_log_scale_follows_league_size_and_is_cached(pool: None, monkeypatch: pytest.MonkeyPatch):
    save_league("L1", {"1": [pname(0)], "2": [pname(1)]})
    two = services.game_log(key(0), "L1")
    assert two["nteams"] == 2 and two["average"] == pytest.approx(services.season_prices(2)[key(0)], abs=0.11)
    monkeypatch.setattr(services.shared.pricing_manager, "calculate_prices",
                        lambda *a, **k: pytest.fail("the scale should come from the cache"))
    assert services.game_log(key(5), "L1")["nteams"] == 2


def test_game_log_of_an_unknown_player_raises_key_error(pool: None):
    with pytest.raises(KeyError):
        services.game_log("nobody at all", None)


# --- ease ------------------------------------------------------------------------------------

def ease_rows(opponents: list[str], bump: dict[str, int] | None = None) -> list[list]:
    """The pool's box scores with the opponent of day d = opponents[d]; games against a team in bump score that many
    more points (from free throws, so FG% doesn't move)."""
    rows = pool_rows(DAYS)
    for r in rows:
        r[1] = opponents[DAYS.index(r[-1])]
        extra = (bump or {}).get(r[1], 0)
        r[11], r[16], r[15] = r[11] + extra, r[16] + extra, r[15] + extra  # PTS, FTM, FTA
    return rows


def test_ease_is_each_pool_players_z_against_a_team_minus_his_season_mean_averaged():
    insert_rows(ease_rows(["AAA", "BBB", "CCC"], bump={"AAA": 6}))
    out = services.ease(None)
    assert out["pool_size"] == 156 and out["players"] == 156 and out["span_dates"] == [DAYS[0], DAYS[2]]
    by = {t["team"]: t for t in out["teams"]}
    assert out["teams"][0]["team"] == "AAA" and set(by) == {"AAA", "BBB", "CCC"}
    assert by["AAA"]["players"] == by["AAA"]["games"] == 156 and "ft%" not in by["AAA"]["v"]
    # Straight from the box scores: (his points against AAA - his average) on the game log's line, meaned.
    actual = services.season_prices(12)
    top = set(sorted(actual, key=actual.get, reverse=True)[:156])
    games = stats_source._all_games()
    games = games[games["name"].map(_normalize_name).isin(top)]
    gap = games[games["game_date"] == DAYS[0]].set_index("name")["PTS"] - games.groupby("name")["PTS"].mean()
    c = services._game_scale(12)["cats"]["p/g"][0]
    assert by["AAA"]["v"]["p/g"] == pytest.approx(c * gap.mean(), abs=1e-3)
    assert by["AAA"]["pct"]["p/g"] == pytest.approx(
        games[games["game_date"] == DAYS[0]]["PTS"].sum() / games.groupby("name")["PTS"].mean().sum() - 1, abs=1e-4)
    assert by["AAA"]["value"] == pytest.approx(sum(by["AAA"]["v"].values()) / 8, abs=2e-3)
    # The span picks the games against each team; the season mean stays the full season.
    late = services.ease(None, span={"kind": "range", "start": DAYS[1]})
    assert {t["team"] for t in late["teams"]} == {"BBB", "CCC"}
    assert {t["team"]: t["v"] for t in late["teams"]}["BBB"] == by["BBB"]["v"]
    # Venue: the fixture's players are all at home, so their opponents are all away.
    assert services.ease(None, venue="away")["teams"] == out["teams"]
    assert services.ease(None, venue="home")["teams"] == []
    with pytest.raises(ValueError):
        services.ease(None, venue="neutral")


def test_ease_detail_breaks_a_team_down_into_its_players_and_their_games():
    insert_rows(ease_rows(["AAA", "BBB", "CCC"], bump={"AAA": 6}))
    out = services.ease(None, team="AAA")
    row, d = next(t for t in out["teams"] if t["team"] == "AAA"), out["detail"]
    assert row["team"] == d["team"] == "AAA" and len(d["players"]) == row["players"]
    # The team's numbers are the plain mean of its players', each the mean of his games against it.
    for col in row["v"]:
        assert sum(p["v"][col] for p in d["players"]) / len(d["players"]) == pytest.approx(row["v"][col], abs=2e-3)
    assert [p["value"] for p in d["players"]] == sorted((p["value"] for p in d["players"]), reverse=True)
    p = d["players"][0]
    (g,) = p["game_rows"]
    assert g["date"] == DAYS[0] and g["v"] == p["v"] and g["stats"]["PTS"] == p["vs"]["PTS"]
    c = services._game_scale(12)["cats"]["p/g"][0]
    assert g["v"]["p/g"] == pytest.approx(c * (g["stats"]["PTS"] - p["usual"]["PTS"]), abs=2e-3)
    assert services.ease(None)["detail"] is None
    with pytest.raises(KeyError):
        services.ease(None, team="ZZZ")


def test_ease_position_comes_from_yahoo_rosters_then_the_projection_file(pool: None):
    save_league("L1", {"1": [pname(3)], "2": [pname(4)]})  # Yahoo: PG
    out = services.ease(None, position="G", pool_size=170)
    # PG on Yahoo (3, 4) and in the projection file (150); 160 is a C there; nobody else has a known position.
    assert out["players"] == 3 and len(out["no_position"]) == 170 - 4
    assert services.ease(None, position="C", pool_size=170)["players"] == 1
    with pytest.raises(ValueError):
        services.ease(None, position="QB")


def test_ease_played_condition_keeps_only_games_against_his_team_with_or_without_him():
    star = pname(0)  # plays for BOS; the others all play BOS each day, he sits out day 2
    rows = [r for r in ease_rows(["BOS"] * 3) if not (r[4] == star and r[-1] == DAYS[1])]
    for r in rows:
        if r[0] == "BOS":
            r[1] = "OPP"
    insert_rows(rows)
    full = {t["team"]: t for t in services.ease(None)["teams"]}["BOS"]
    without = services.ease(None, conditions=[{"name": star, "played": False}])
    bos = {t["team"]: t for t in without["teams"]}["BOS"]
    assert bos["games"] == full["games"] // 3 and without["conditions"][0]["dropped"] == full["games"] * 2 // 3
    with_him = {t["team"]: t for t in services.ease(None, conditions=[{"name": star, "played": True}])["teams"]}["BOS"]
    assert with_him["games"] == full["games"] * 2 // 3
    with pytest.raises(KeyError):
        services.ease(None, conditions=[{"name": "Nobody Here", "played": True}])



def test_lineup_ease_ranks_the_opponent_overall_and_for_his_positions(monkeypatch: pytest.MonkeyPatch):
    insert_rows(ease_rows(["AAA", "BBB", "CCC"], bump={"AAA": 6}))
    save_league("L1", {"1": [pname(3)], "2": [pname(4)]})  # Yahoo: PG
    assert [services._opponent_team(o) for o in ("@AAA", "vs BBB 7:30 pm", "CCC", "")] == ["AAA", "BBB", "CCC", ""]
    players = [{"player_id": "1", "name": pname(3), "opponent": "@AAA"}, {"player_id": "2", "name": pname(4), "opponent": "BBB"},
               {"player_id": "3", "name": pname(5), "opponent": "CCC"}, {"player_id": "4", "name": pname(6), "opponent": ""}]
    out = services._lineup_ease(players, "L1")
    assert set(out) == {"1", "2", "3"}  # no game, no rank
    assert out["1"]["all"] == {"rank": 1, "of": 3, "value": services.ease("L1")["teams"][0]["value"]}
    rank = lambda pos, team: [t["team"] for t in services.ease("L1", position=pos)["teams"]].index(team) + 1  # noqa: E731
    assert out["1"]["pos"] == "PG" and out["1"]["by_pos"]["rank"] == rank("PG", "AAA")
    assert out["2"]["by_pos"]["rank"] == rank("PG", "BBB")
    assert out["3"]["pos"] == "" and out["3"]["by_pos"] is None and out["3"]["all"]["rank"] == rank(None, "CCC")
    monkeypatch.setattr(services, "ease", lambda *a, **k: pytest.fail("ranks should come from the cache"))
    assert services._lineup_ease(players, "L1") == out


# --- punt fit -------------------------------------------------------------------------------

def test_punt_fit_finds_low_mean_z_punts_and_players_who_dont_gain(pool: None):
    save_league("L1", {"1": [pname(i) for i in range(0, 26, 2)], "2": [pname(i) for i in range(1, 26, 2)]})
    plain = {t["name"]: t["plain_z"] for t in services.team_z("L1", [])["teams"]}
    label, z = min(plain["Team L1-1"].items(), key=lambda kv: kv[1])
    col = dict(services.Z_CATS)[label]
    out = services.punt_fit("L1", low_z=z)
    assert out["standings"] is False  # the saved league has no standings: only the mean z rule
    (team,) = [t for t in out["teams"] if t["team"] == "Team L1-1"]
    assert team["mine"] and out["teams"][0] is team  # my team first
    assert [(p["cat"], p["last"], p["mean_z"]) for p in team["punts"]] == [(col, None, z)]
    actual = services.cached_lineup_prices(2, [], actual=True)  # priced for the league's size
    punt = services.cached_lineup_prices(2, [col], actual=True)
    for p in team["players"]:
        assert p["gain"] == round(punt[key(int(p["name"][-3:]))] - actual[key(int(p["name"][-3:]))], 1)
        assert p["fits"] == (p["gain"] > 0)
    assert [p["gain"] for p in team["players"]] == sorted(p["gain"] for p in team["players"])


def test_punt_fit_counts_a_team_last_per_game_by_a_clear_gap(pool: None, monkeypatch: pytest.MonkeyPatch):
    save_league("L1", {str(i): [pname(i)] for i in range(1, 6)})
    teams = [{"Team": f"Team L1-{i}", "PTS": 20.0 + i, "TO": 2.0} for i in range(1, 6)]
    teams[0]["PTS"] = 10.0  # far behind: 11 vs next 22 with the others 22-25
    teams[1]["TO"] = 2.1  # most turnovers but hardly apart
    monkeypatch.setattr(services, "standings", lambda *a, **k: {"teams": teams, "categories": ["PTS", "TO"]})
    out = services.punt_fit("L1", low_z=-99)
    assert [(t["team"], [p["cat"] for p in t["punts"]]) for t in out["teams"]] == [("Team L1-1", ["p/g"])]
    assert out["teams"][0]["punts"][0]["last"] == {"value": 10.0, "next": 22.0, "gap_sd": round(12 / np.std([22, 23, 24, 25]), 2)}
    assert services.punt_fit("L1", gap_sd=20, low_z=-99)["teams"] == []


def test_punt_fit_uses_punts_set_by_hand_over_the_rules(pool: None, monkeypatch: pytest.MonkeyPatch):
    save_league("L1", {str(i): [pname(i)] for i in range(1, 6)})
    teams = [{"Team": f"Team L1-{i}", "PTS": 20.0 + i} for i in range(1, 6)]
    teams[1]["PTS"] = 10.0  # team 2 is found punting points
    monkeypatch.setattr(services, "standings", lambda *a, **k: {"teams": teams, "categories": ["PTS"]})
    store.set_team_punts("L1", "2", ["ft%"])  # ...but is set to punt FT% instead
    store.set_team_punts("L1", "3", [])  # punts nothing
    store.set_punts("L1", ["to/g"])  # my team (1): Set lineups' punt
    out = services.punt_fit("L1", low_z=-99)
    got = {t["team"]: ([p["cat"] for p in t["punts"]], t["set"]) for t in out["teams"]}
    assert got == {"Team L1-1": (["to/g"], True), "Team L1-2": (["ft%"], True)}
    every = {t["team_id"]: (t["set"], t["found"]) for t in out["every_team"]}
    assert every["1"] == (["to/g"], []) and every["2"] == (["ft%"], ["p/g"]) and every["3"] == ([], [])
    assert every["4"] == (None, [])
    (two,) = [t for t in out["teams"] if t["team_id"] == "2"]
    actual = services.cached_lineup_prices(5, [], actual=True)
    punt = services.cached_lineup_prices(5, ["ft%"], actual=True)
    assert two["players"][0]["gain"] == round(punt[key(2)] - actual[key(2)], 1)

def test_punt_fit_lists_my_players_who_gain_under_another_teams_punt(pool: None, monkeypatch: pytest.MonkeyPatch):
    save_league("L1", {"1": [pname(i) for i in range(0, 20, 2)], "2": [pname(i) for i in range(1, 20, 2)]})
    monkeypatch.setattr(services, "standings", lambda *a, **k: {"teams": [], "categories": []})
    store.set_team_punts("L1", "2", ["ft%", "fg%"])
    store.set_punts("L1", ["to/g"])
    out = services.punt_fit("L1", low_z=-99)
    teams = {t["team_id"]: t for t in out["teams"]}
    assert teams["1"]["my_gainers"] == []  # my own team: nothing to offer myself
    actual = services.cached_lineup_prices(2, [], actual=True)
    punt = services.cached_lineup_prices(2, ["ft%", "fg%"], actual=True)
    want = sorted(((round(punt[key(i)] - actual[key(i)], 1), pname(i)) for i in range(0, 20, 2)), reverse=True)
    want = [name for gain, name in want if gain > 0]
    got = teams["2"]["my_gainers"]
    assert want and sorted(p["name"] for p in got) == sorted(want) and all(p["fits"] for p in got)
    assert [p["gain"] for p in got] == sorted((p["gain"] for p in got), reverse=True)


# --- roster-if-starting watchers ------------------------------------------------------------

def _lineup_player(pid: str, z: float, dnr: bool = False) -> dict:
    return {"player_id": pid, "name": pid, "slot": "BN", "options": ["Util", "BN"], "locked": False,
            "playing": True, "z": z, "dnr": dnr}


@pytest.mark.parametrize(("utils", "kept"), [(3, []), (4, ["w2"]), (5, ["w2", "w1"])])
def test_watcher_players_only_get_spots_the_others_leave(utils: int, kept: list[str]):
    """Everyone without a watcher plays first; a waiting watcher player gets a spot kept only from what's left, by
    priority (w2 before w1 here although w1 has the higher z)."""
    players = [_lineup_player(f"r{i}", 1.0) for i in range(3)] + [_lineup_player("w1", 9, True), _lineup_player("w2", 5, True)]
    plan, got = services._plan_keeping_spots(players, ["w2", "w1"], {"Util": utils, "BN": 5}, None)
    assert got == kept
    assert all(plan["assign"][f"r{i}"] == "Util" for i in range(3))
    assert {pid for pid in ("w1", "w2") if plan["assign"][pid] == "Util"} == set(kept)


def test_watcher_order_is_each_players_best_priority_of_his_waiting_watchers():
    w = lambda pid, prio, **kw: {"league_id": "L", "date": "d", "player_id": pid, "state": "watching", "slot": "ANY",  # noqa: E731
                                 "priority": prio, **kw}
    watchers = [w("1", 3), w("1", 1, auto="ris", slot="C"), w("2", 2), w("3", 4, slot="BN"), w("4", 5, state="done")]
    assert services._watcher_order(watchers, "L", "d") == {"1": 1, "2": 2}


def test_ris_watchers_move_in_reserved_and_bench_if_not_starting():
    players = [{"player_id": "11", "name": "Al Pha", "nba_team": "BOS", "status": ""},
               {"player_id": "22", "name": "Be Ta", "nba_team": "NYK", "status": "GTD"}]
    out = services._ris_watchers({"league_id": "L1"}, "3", "2026-11-25", players, {"11": "PG"}, ["11", "22"])
    assert [(w["player_id"], w["slot"], w["trigger"]) for w in out] == [
        ("11", "PG", "starts"), ("11", "BN", "not_starting"), ("22", "BN", "not_starting")]
    w = out[2]
    assert w["league_id"] == "L1" and w["team_id"] == "3" and w["date"] == "2026-11-25"
    assert (w["player_name"], w["nba_team"], w["player_status"]) == ("Be Ta", "NYK", "GTD")
    assert (w["trigger_name"], w["trigger_team"]) == ("Be Ta", "NYK")
    assert w["bench_id"] == "" and w["bench_locked"] is False and w["every_min"] == 2
    assert services._ris_watchers({"league_id": "L1"}, "3", "d", players, {}, []) == []


# --- standings history, leagues, records ----------------------------------------------------

def test_standings_history_ranks_counting_stats_per_game_and_keeps_yahoo_points_otherwise():
    store.save_league({"league_id": "L1", "my_team_id": "a", "teams": {
        "a": {"name": "Alpha"}, "b": {"name": "Bravo"}, "c": {"name": "Charlie"}}})

    def team(name: str, gp: str | None, pts: str, to: str, fg_points: float, pts_points: float) -> dict:
        stats = {"FG%": ".470", "PTS": pts, "TO": to} | ({"GP": gp} if gp else {})
        return {"name": name, "stats": stats, "points": {"FG%": fg_points, "PTS": pts_points, "TO": 2.0}}

    history = {
        "2026-11-01": {"at": "2026-11-01T09:00:00-04:00", "teams": {
            "a": team("Alpha", "10", "1,000", "20", 3.0, 1.0),  # 100 pts/g, 2 TO/g
            "b": team("Bravo", "5", "600", "5", 1.0, 1.0),      # 120 pts/g, 1 TO/g
            "c": team("Charlie", "10", "800", "30", 2.0, 1.0)}},  # 80 pts/g, 3 TO/g
        "2026-11-02": {"at": "2026-11-02T09:00:00-04:00", "backfill": True, "teams": {
            "a": team("Alpha", None, "1,100", "22", 3.0, 3.0),
            "b": team("Bravo", None, "700", "6", 1.0, 2.0),
            "c": team("Charlie", None, "900", "33", 2.0, 1.0)}},
    }
    store.HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    (store.HISTORY_DIR / "L1.json").write_text(json.dumps(history), encoding="utf-8")

    out = services.standings_history("L1")
    assert out["categories"] == ["FG%", "PTS", "TO"]
    assert out["my_team"] == "Alpha" and out["backfilled"] == ["2026-11-02"]
    teams = {t["name"]: t for t in out["teams"]}
    day1 = {n: t["days"]["2026-11-01"]["points"] for n, t in teams.items()}
    assert day1["Bravo"] == {"FG%": 1.0, "PTS": 3.0, "TO": 3.0, "Total": 7.0}
    assert day1["Alpha"] == {"FG%": 3.0, "PTS": 2.0, "TO": 2.0, "Total": 7.0}
    assert day1["Charlie"] == {"FG%": 2.0, "PTS": 1.0, "TO": 1.0, "Total": 4.0}
    assert teams["Alpha"]["days"]["2026-11-01"]["stats"]["PTS"] == 1000
    day2 = teams["Alpha"]["days"]["2026-11-02"]
    assert day2["gp"] is None
    assert day2["points"] == {"FG%": 3.0, "PTS": 3.0, "TO": 2.0, "Total": 8.0}  # Yahoo's points, no GP


def test_leagues_summarise_saved_leagues():
    save_league("L1", {"1": [], "2": [], "3": []}, my_team="2")
    [lg] = services.leagues()
    assert (lg["id"], lg["name"], lg["my_team"], lg["my_team_id"], lg["num_teams"]) == (
        "L1", "League L1", "Team L1-2", "2", 3)


def test_records_turn_nan_into_none():
    df = pd.DataFrame({"a": [1.5, float("nan")], "b": ["x", None]})
    assert services.records(df) == [{"a": 1.5, "b": "x"}, {"a": None, "b": None}]


def test_roto_points_rank_turnovers_lowest_best():
    cats = {c: 0.0 for c in services._ROTO_CATS}
    totals = {"A": cats | {"points": 10, "turnovers": 5}, "B": cats | {"points": 20, "turnovers": 9},
              "C": cats | {"points": 20, "turnovers": 1}}
    # 7 tied categories give everyone 3; points: B, C 3 each, A 1; turnovers: C 3, A 2, B 1.
    assert services._roto_points(totals, "A") == 7 * 3 + 1 + 2
    assert services._roto_points(totals, "B") == 7 * 3 + 3 + 1
    assert services._roto_points(totals, "C") == 7 * 3 + 3 + 3


# --- price math -----------------------------------------------------------------------

def test_price_math_means_and_stds_are_the_pools_own(pool: None):
    out = services.price_math(None)
    frame = stats_source.pricing_frame(None, 0, per_player=False)
    prices = services.shared.pricing_manager.calculate_prices(frame, nteams=12, budget=200, use_iterative=True,
                                                              n_sample=12 * services.ROSTER_SIZE)
    top = prices.nlargest(12 * services.ROSTER_SIZE, "Total_Z")
    pool_stats = frame[frame["Name"].isin(top["Name"])]
    assert out["pool_size"] == 12 * services.ROSTER_SIZE and out["converged"]
    cats = {c["key"]: c for c in out["categories"]}
    for col in ("p/g", "3/g", "r/g", "a/g", "s/g", "b/g", "to/g"):
        assert cats[col]["mean"] == pytest.approx(pool_stats[col].mean())
        assert cats[col]["std"] == pytest.approx(pool_stats[col].std())
    assert cats["to/g"]["per_unit_z"] < 0
    fg_pct = (pool_stats["fg%"] * pool_stats["fga/g"]).sum() / pool_stats["fga/g"].sum()
    impact = (pool_stats["fg%"] - fg_pct) * pool_stats["fga/g"]
    assert cats["fg%"]["pool_pct"] == pytest.approx(fg_pct)
    assert cats["fg%"]["std"] == pytest.approx(impact.std())
    assert cats["fg%"]["pool_attempts"] == pytest.approx(pool_stats["fga/g"].mean())
    corr = top[list(services._GAME_Z)].corr().to_numpy()
    assert out["corr"]["labels"][0] == "PTS"
    assert np.allclose(out["corr"]["matrix"], corr)


def test_price_math_single_events(pool: None):
    out = services.price_math(None)
    cats = {c["key"]: c for c in out["categories"]}
    ev = {e["event"]: e for e in out["events"]}
    fg, ft, pts = cats["fg%"], cats["ft%"], cats["p/g"]["per_unit_z"]
    assert ev["Assist"]["own_z"] == pytest.approx(1 / cats["a/g"]["std"])
    assert ev["Turnover"]["own_z"] == pytest.approx(-1 / cats["to/g"]["std"])
    assert ev["FG made"]["own_z"] == pytest.approx((1 - fg["pool_pct"]) / fg["std"])
    assert ev["FG missed"]["own_z"] == pytest.approx(-fg["pool_pct"] / fg["std"])
    assert ev["FT missed"]["own_z"] == pytest.approx(-ft["pool_pct"] / ft["std"])
    three = ev["3-pointer made"]
    assert three["own_z"] == pytest.approx(cats["3/g"]["per_unit_z"])
    assert three["full_z"] == pytest.approx(3 * pts + cats["3/g"]["per_unit_z"] + ev["FG made"]["own_z"])
    assert ev["FT made"]["full_z"] == pytest.approx(pts + ev["FT made"]["own_z"])
    assert three["full_price"] == pytest.approx(out["dollars_per_z"] * three["full_z"])
    assert three["full_price"] == pytest.approx(out["dollars_per_mean_z"] * three["full_mean_z"])


def test_price_math_follows_league_size(pool: None):
    save_league("L1", {"1": [pname(0)], "2": [pname(1)]})
    out = services.price_math("L1")
    assert out["nteams"] == 2 and out["pool_size"] == 2 * services.ROSTER_SIZE


def test_price_math_game_of_zeros_is_each_categorys_minus_mean_over_std(pool: None):
    out = services.price_math(None)
    cats = {c["key"]: c for c in out["categories"]}
    zero = out["zero_game"]
    for col in ("p/g", "r/g", "a/g", "s/g"):
        assert zero["z"][col] == pytest.approx(-cats[col]["mean"] / cats[col]["std"])
    assert zero["z"]["to/g"] == pytest.approx(cats["to/g"]["mean"] / cats["to/g"]["std"]) and zero["z"]["to/g"] > 0
    assert zero["z"]["fg%"] == pytest.approx(0, abs=1e-9) and zero["z"]["ft%"] == pytest.approx(0, abs=1e-9)
    slope, intercept = services._game_scale(12)["line"]
    assert zero["Z"] == pytest.approx(sum(zero["z"].values()) / 9)
    assert zero["price"] == pytest.approx(slope * 9 * zero["Z"] + intercept)


def test_held_for_watchers_keeps_players_waiting_to_be_moved_in():
    """Draymond in if Curry starts: held on BN with a spot kept open; one benching a chosen player only waits on BN."""
    w = lambda pid, **kw: {"league_id": "L", "date": "d", "player_id": pid, "state": "watching", "slot": "ANY", **kw}  # noqa: E731
    watchers = [w("1"), w("2", slot="PG", bench_id="9"), w("3", slot="SF"),
                w("4", slot="BN"), w("5", auto="ris"), w("6", state="done"), w("7", date="other"), w("8", league_id="M")]
    assert services._held_for_watchers(watchers, "L", "d") == ({"1", "2", "3"}, {"1", "3"})


# --- games_pace -----------------------------------------------------------------------------

def _pace_league(league_id: str, start: str, end: str, scoring: str = "Rotisserie") -> None:
    save_league(league_id, {"1": [pname(1)]}, scoring=scoring)
    lg = store.load_league(league_id)
    lg["settings"] |= {"max_games_played": 75, "roster_positions": {"PG": 1, "C": 1, "Util": 3, "BN": 3, "IL": 2},
                       "raw": {"Start Scoring on": start, "End Scoring on": end}}
    store.save_league(lg)


def test_games_pace_is_the_share_of_nba_games_played_until_the_league_ends_times_its_cap():
    con = duckdb.connect(DB_PATH)
    con.execute("CREATE OR REPLACE TABLE nba_schedule (team_abbreviation VARCHAR, game_date VARCHAR, game_id VARCHAR, "
                "opponent VARCHAR, is_home BOOLEAN)")
    # 2 team-games a day: 3 days in Oct-Jan, and 2 after the league's end that don't count.
    for day in ["2026-10-20", "2026-12-01", "2027-01-05", "2027-03-30", "2027-04-10"]:
        con.execute("INSERT INTO nba_schedule VALUES ('BOS', ?, 'g', 'NYK', true), ('NYK', ?, 'g', 'BOS', false)", [day, day])
    con.close()
    _pace_league("p1", "Tuesday, Oct 20", "Sunday, Mar 28")
    # Dec 19 2am New York is still Dec 18's NBA day: Oct 20 and Dec 1 played, of 3 days to Mar 28.
    pace = services.games_pace("p1", datetime(2026, 12, 19, 2, tzinfo=ET))
    assert (pace["start"], pace["end"], pace["cap"]) == ("2026-10-20", "2027-03-28", 75 * 5)
    assert pace["desired"] == pytest.approx(round(375 * 2 / 3, 1))
    _pace_league("h1", "Week 1", "", scoring="Head-to-Head - Categories")
    assert services.games_pace("h1") is None
    _pace_league("p2", "Tuesday, Oct 20", "")
    with pytest.raises(ValueError, match="scoring dates"):
        services.games_pace("p2")
