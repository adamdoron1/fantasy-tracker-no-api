"""Pricing math in ftna.tracker: z-scores, attempt-weighted percentages, punts and dollar values.

Player sets are small enough to check by hand: every counting category of the four "ladder" players
is a multiple of 1, 2, 3, 4, so its (population) z-scores are (x - 2.5) / sqrt(1.25).
"""
import numpy as np
import pandas as pd
import pytest

from ftna.tracker import pricing_adapter
from ftna.tracker.price_manager import (
    get_correlation_weighted_z_scores, get_price, get_punt_weights, get_season_total_z_dfs,
    get_stats_and_z_dfs, get_total_z_dfs,
)
from ftna.tracker.pricing import (
    PricingConfig, calculate_total_z, calculate_z_scores, price_players, price_players_iterative,
    price_players_with_punt, price_players_with_punt_iterative,
)
from ftna.tracker.pricing_adapter import PricingManager

CATS = ["p/g", "3/g", "r/g", "a/g", "s/g", "b/g", "to/g", "fg%", "ft%"]
COUNTING = ["p/g", "3/g", "r/g", "a/g", "s/g", "b/g", "to/g"]
LADDER_Z = np.array([-3, -1, 1, 3]) / 2 / np.sqrt(1.25)  # z of 1, 2, 3, 4


def player(name: str, **stats: float) -> dict:
    """One row in DraftUtils format; unspecified stats are middling."""
    row = {"Name": name, "g": 60, "p/g": 15, "3/g": 1.5, "r/g": 5, "a/g": 3, "s/g": 1, "b/g": 0.5,
           "to/g": 2, "fga/g": 12, "fta/g": 4, "fg%": 0.47, "ft%": 0.78}
    for key, value in stats.items():
        row[key.replace("_g", "/g").replace("_pct", "%").replace("three", "3")] = value
    return row


def ladder() -> pd.DataFrame:
    """A, B, C, D: counting stats 1x..4x; FG% .40/.50/.50/.60 on 10/10/20/20 attempts; FT% the other way."""
    rows = []
    for i, (name, fg, fga, ft, fta) in enumerate(
            [("A", .40, 10, .90, 2), ("B", .50, 10, .80, 4), ("C", .50, 20, .80, 6), ("D", .60, 20, .70, 8)], 1):
        rows.append(player(name, p_g=10 * i, three_g=i, r_g=3 * i, a_g=2 * i, s_g=0.5 * i, b_g=0.25 * i,
                           to_g=i, fga_g=fga, fg_pct=fg, fta_g=fta, ft_pct=ft))
    return pd.DataFrame(rows)


def by_name(df: pd.DataFrame, column: str) -> dict[str, float]:
    return dict(zip(df["Name"], df[column]))


# --- z-scores ------------------------------------------------------------------

def test_counting_z_scores_are_population_standardised_and_turnovers_count_negatively():
    z = get_stats_and_z_dfs(ladder())
    for cat in ["p/g", "3/g", "r/g", "a/g", "s/g", "b/g"]:
        np.testing.assert_allclose(z[cat], LADDER_Z)
    # D commits the most turnovers: the best raw number is the worst z.
    np.testing.assert_allclose(z["to/g"], -LADDER_Z)


def test_percentage_impact_is_attempts_times_distance_from_the_pool_rate():
    z = get_stats_and_z_dfs(ladder())
    # Plain mean FG% is .50: impacts -1, 0, 0, +2 (attempts x difference), then standardised.
    impact = np.array([-1.0, 0.0, 0.0, 2.0])
    np.testing.assert_allclose(z["fg%"], (impact - impact.mean()) / impact.std())
    # B and C shoot the same, so they score the same here.
    assert z["fg%"][1] == pytest.approx(z["fg%"][2])


def test_pool_percentage_is_weighted_by_attempts_when_measured_against_a_pool():
    stats = ladder()
    z = calculate_z_scores(stats, sample_subset=stats)
    # Pool FG% = makes / attempts = (4 + 5 + 10 + 12) / 60, not the plain mean .50.
    pool = 31 / 60
    impact = (stats["fg%"] - pool) * stats["fga/g"]
    assert impact.sum() == pytest.approx(0)  # weighted impacts of the pool balance out
    np.testing.assert_allclose(z["fg%"], (impact - impact.mean()) / impact.std())
    # B and C both shoot .50, below the pool's .517: C does it on twice the attempts, so he hurts more.
    zfg = by_name(z, "fg%")
    assert zfg["C"] < zfg["B"] < 0
    # FT%: pool = (1.8 + 3.2 + 4.8 + 5.6) / 20 = .77, so B and C (.80) are above it, C on more attempts.
    # Impacts: A .26, C .18, B .12, D -.56.
    zft = by_name(z, "ft%")
    assert zft["A"] > zft["C"] > zft["B"] > 0 > zft["D"]


def test_z_scores_against_a_pool_use_only_the_pool_mean_and_spread():
    pool = ladder()
    outsider = pd.DataFrame([player("E", p_g=0, three_g=0, r_g=0, a_g=0, s_g=0, b_g=0, to_g=5)])
    everyone = pd.concat([pool, outsider], ignore_index=True)
    z = calculate_z_scores(everyone, sample_subset=pool)
    # Pool points 10..40: mean 25, sample std sqrt(500/3).
    points = by_name(z, "p/g")
    std = np.sqrt(500 / 3)
    assert points["D"] == pytest.approx(15 / std)
    assert points["E"] == pytest.approx(-25 / std)
    # Adding a player outside the pool doesn't move anyone else's z-scores.
    alone = calculate_z_scores(pool, sample_subset=pool)
    for cat in CATS:
        np.testing.assert_allclose(z[cat][:4], alone[cat])
    # His 5 turnovers (pool mean 2.5) count against him.
    assert by_name(z, "to/g")["E"] == pytest.approx(-2.5 / np.sqrt(5 / 3))


def test_iterative_pricing_measures_z_scores_against_the_top_n_players():
    stars = ladder()
    scrubs = pd.DataFrame([player(f"S{i}", p_g=1 + i, three_g=0.1, r_g=1, a_g=0.5, s_g=0.1, b_g=0.05,
                                  to_g=3, fga_g=4, fg_pct=0.40, fta_g=1, ft_pct=0.60) for i in range(3)])
    stats = pd.concat([stars, scrubs], ignore_index=True)
    n = 4
    result = price_players_iterative(stats, PricingConfig(nteams=1, budget=40, priced_from=4, linear_from=2),
                                     n_sample=n)
    assert result.attrs["converged"]
    pool = result.nlargest(n, "Total_Z")
    assert set(pool["Name"]) == {"A", "B", "C", "D"}
    # Each category is standardised over the pool only: mean 0 and sample std 1 there.
    for cat in CATS:
        assert pool[cat].mean() == pytest.approx(0, abs=1e-9)
        assert pool[cat].std() == pytest.approx(1)
    # Points z of the pool are exactly the ladder's, rescaled to the sample std.
    np.testing.assert_allclose(sorted(pool["p/g"]), LADDER_Z * np.sqrt(3 / 4))
    # Everybody outside the pool is below its average in total.
    assert (result[~result["Name"].isin(pool["Name"])]["Total_Z"] < 0).all()


def test_pool_size_is_teams_times_roster_size():
    from ftna.services import ROSTER_SIZE

    assert ROSTER_SIZE == 13
    rng = np.random.default_rng(7)
    rows = [player(f"P{i}", p_g=rng.uniform(5, 30), three_g=rng.uniform(0, 3), r_g=rng.uniform(1, 12),
                   a_g=rng.uniform(1, 9), s_g=rng.uniform(0.3, 2), b_g=rng.uniform(0.1, 2),
                   to_g=rng.uniform(0.5, 4), fga_g=rng.uniform(4, 20), fg_pct=rng.uniform(0.38, 0.6),
                   fta_g=rng.uniform(1, 8), ft_pct=rng.uniform(0.6, 0.92)) for i in range(40)]
    stats = pd.DataFrame(rows)
    nteams = 2
    result = PricingManager().calculate_prices(stats, nteams=nteams, budget=200, priced_from=26, linear_from=20,
                                               n_sample=nteams * ROSTER_SIZE)
    pool = result.nlargest(nteams * ROSTER_SIZE, "Total_Z")
    for cat in CATS:
        assert pool[cat].mean() == pytest.approx(0, abs=1e-9)


def test_total_z_sums_every_category():
    z = get_stats_and_z_dfs(ladder())
    # Counting cats cancel TO (+6 ladder, -1 ladder) => 5 x ladder, plus the two percentages.
    expected = 5 * LADDER_Z + z["fg%"] + z["ft%"]
    np.testing.assert_allclose(calculate_total_z(z), expected)


def test_season_totals_do_not_reward_a_below_average_player_for_missing_games():
    stats = pd.DataFrame([player("Healthy", p_g=10, g=82), player("Injured", p_g=10, g=41),
                          player("Star", p_g=30, g=82), player("Unknown", p_g=10, g=np.nan)])
    totals = by_name(get_season_total_z_dfs(stats), "p/g")
    assert totals["Injured"] < totals["Healthy"]
    assert totals["Unknown"] == pytest.approx(totals["Healthy"])  # no games given = a full season
    # The per-game-z-times-games frame gets this backwards (documented reason for the season version).
    rated = by_name(get_total_z_dfs(stats.drop(index=3)), "p/g")
    assert rated["Injured"] > rated["Healthy"]


# --- dollar values ---------------------------------------------------------------

def test_prices_hand_checked():
    # 2 teams x $10; 4 players priced, the top 2 above $1. Replacement z = 2 (3rd best):
    # $ per z = (20 - 2 x $1 min-price players - 2) / (3 + 1 + 0) = 4, plus $1.
    z = np.array([5.0, 3.0, 2.0, 1.0, 0.0, -1.0])
    prices = get_price(z, priced_from=4, linear_from=2, nteams=2, budget=10)
    np.testing.assert_allclose(prices[:4], [13, 5, 1, 1])
    assert prices[-1] == 0


def test_top_priced_players_spend_the_whole_league_budget():
    rng = np.random.default_rng(3)
    z = rng.normal(size=50)
    prices = get_price(z, priced_from=26, linear_from=20, nteams=2, budget=200)
    top = np.sort(prices)[::-1][:26]
    assert top.sum() == pytest.approx(400)
    assert top.min() == 1
    # Prices follow the z-score order.
    order = np.argsort(z)[::-1]
    assert (np.diff(prices[order]) <= 1e-9).all()


@pytest.mark.xfail(strict=True, reason="bug: get_price prices priced_from + 1 players; the one ranked "
                                       "priced_from (0-based) also gets min_price, so the total exceeds the budget")
def test_only_priced_from_players_get_a_price():
    z = np.array([5.0, 3.0, 2.0, 1.0, 0.0, -1.0])
    prices = get_price(z, priced_from=4, linear_from=2, nteams=2, budget=10)
    assert (prices > 0).sum() == 4
    assert prices.sum() == pytest.approx(20)


def test_short_pool_is_priced_as_if_padded_with_min_price_players():
    z = np.array([5.0, 3.0, 2.0, 1.0, 0.0, -1.0])
    prices = get_price(z, priced_from=8, linear_from=4, nteams=2, budget=10)
    assert np.isfinite(prices).all()
    # Two missing $1 fillers make up the rest of the $20.
    assert prices.sum() + 2 * 1 == pytest.approx(20)


@pytest.mark.xfail(strict=True, reason="bug: price_manager.get_price:26-37 with no more players than "
                                       "linear_from, linear_from_z is -inf and every price is NaN (inf/inf)")
def test_pool_no_larger_than_linear_from_still_gets_prices():
    z = np.array([5.0, 3.0, 2.0, 1.0])
    prices = get_price(z, priced_from=8, linear_from=6, nteams=2, budget=10)
    assert np.isfinite(prices).all()


def test_price_players_sorts_by_price_and_keeps_z_columns():
    result = price_players(ladder(), PricingConfig(nteams=1, budget=20, priced_from=3, linear_from=2))
    assert list(result["Name"][:2]) == ["D", "C"]
    assert result["Price"].is_monotonic_decreasing
    assert set(CATS) <= set(result.columns)
    assert result["Price"][:3].sum() == pytest.approx(20)


# --- punts -------------------------------------------------------------------------

def _corr(pairs: dict[tuple[str, str], float]) -> pd.DataFrame:
    corr = pd.DataFrame(np.eye(len(CATS)), index=CATS, columns=CATS)
    for (a, b), value in pairs.items():
        corr.loc[a, b] = corr.loc[b, a] = value
    return corr


def test_without_punts_every_category_weighs_the_same():
    z = get_stats_and_z_dfs(ladder())
    weights = get_punt_weights(z, _corr({}), [])
    assert weights == {cat: pytest.approx(1 / 9) for cat in CATS}


def test_punted_category_gets_no_weight_and_correlated_ones_are_overweighted():
    z = get_stats_and_z_dfs(ladder())
    flat = get_punt_weights(z, _corr({("p/g", "to/g"): 0.8}), ["to/g"], max_overweight=0)
    assert "to/g" not in flat
    assert flat == {cat: pytest.approx(1 / 8) for cat in CATS if cat != "to/g"}
    # Points come with turnovers (corr .8): raw weight (1 + .8 x .5) / 8 vs 1 / 8, normalised by 8.4 / 8.
    weights = get_punt_weights(z, _corr({("p/g", "to/g"): 0.8}), ["to/g"], max_overweight=0.5)
    assert weights["p/g"] == pytest.approx(1.4 / 8.4)
    assert weights["r/g"] == pytest.approx(1 / 8.4)
    assert sum(weights.values()) == pytest.approx(1)


def test_punt_weighted_z_is_the_mean_of_the_other_categories():
    z = get_stats_and_z_dfs(ladder())
    weighted = get_correlation_weighted_z_scores(z, _corr({}), ["to/g", "fg%"], max_overweight=0)
    kept = [c for c in CATS if c not in ("to/g", "fg%")]
    np.testing.assert_allclose(weighted, z[kept].mean(axis=1))


def test_punting_turnovers_lifts_the_high_turnover_scorer():
    # Careful and Scorer differ only in points and turnovers; the others vary everything else.
    rest = dict(three_g=1.5, r_g=5, a_g=3, s_g=1, b_g=0.5, fga_g=12, fg_pct=0.47, fta_g=4, ft_pct=0.78)
    stats = pd.DataFrame([
        player("Careful", p_g=12, to_g=0.5, **rest),
        player("Scorer", p_g=28, to_g=4.5, **rest),
        player("Average1", p_g=18, to_g=2.0, three_g=2.5, r_g=7, a_g=2, s_g=1.4, b_g=0.9, fga_g=14,
               fg_pct=0.50, fta_g=3, ft_pct=0.70),
        player("Average2", p_g=16, to_g=2.2, three_g=0.5, r_g=3, a_g=5, s_g=0.6, b_g=0.2, fga_g=10,
               fg_pct=0.44, fta_g=5, ft_pct=0.85),
    ])
    config = PricingConfig(nteams=1, budget=20, priced_from=3, linear_from=2)
    plain = price_players(stats, config)
    punted = price_players_with_punt(stats, config, punt_categories=["to/g"], max_overweight=0)
    # Turnovers cost the scorer, while they're the careful player's only edge.
    assert by_name(plain, "to/g")["Scorer"] < 0 < by_name(plain, "to/g")["Careful"]
    plain_z, punt_z = by_name(plain, "Total_Z"), by_name(punted, "Total_Z")
    assert plain_z["Careful"] > plain_z["Scorer"]
    assert punt_z["Scorer"] > punt_z["Careful"]
    assert by_name(punted, "Price")["Scorer"] > by_name(punted, "Price")["Careful"]
    # Without a punt the punt pricer is the plain one.
    pd.testing.assert_frame_equal(price_players_with_punt(stats, config, []), plain)



def test_punt_keeps_the_unpunted_z_scores_and_changes_only_the_total():
    # The pool (top N) is picked by the plain total, as BasketballMonster does: a punt that would let the
    # big men into it doesn't move anyone's z-scores, FT% included.
    stats = pd.concat([ladder(), pd.DataFrame([
        player(f"Big{i}", p_g=4, three_g=0, r_g=12 + i, b_g=2.5, a_g=1, fga_g=6, fg_pct=0.62, fta_g=3, ft_pct=0.55)
        for i in range(3)])], ignore_index=True)
    config = PricingConfig(nteams=1, budget=40, priced_from=5, linear_from=3)
    plain = price_players_iterative(stats, config, n_sample=4)
    punted = price_players_with_punt_iterative(stats, config, punt_categories=["p/g", "3/g"], max_overweight=0,
                                               n_sample=4)
    for cat in CATS:
        assert by_name(punted, cat) == pytest.approx(by_name(plain, cat))
    kept = [c for c in CATS if c not in ("p/g", "3/g")]
    totals = by_name(punted, "Total_Z")
    for name, row in plain.set_index("Name").iterrows():
        assert totals[name] == pytest.approx(row[kept].mean())
    assert by_name(punted, "Price") != by_name(plain, "Price")

# --- adapter -------------------------------------------------------------------------

def test_pricing_dataframe_renames_aggregates_and_filters_before_pricing(monkeypatch: pytest.MonkeyPatch):
    aggregated = pd.DataFrame({
        "player_name": ["A", "B", "C"], "games_played": [10, 2, 8], "minutes_per_game": [30, 12, 25],
        "points": [20, 5, 15], "three_ptm": [2, 0, 1], "rebounds": [5, 2, 7], "assists": [4, 1, 3],
        "steals": [1, 0, 1], "blocks": [1, 0, 2], "turnovers": [2, 1, 2], "fga": [15, 4, 11],
        "fta": [5, 1, 3], "fg_pct": [.48, .40, .55], "ft_pct": [.80, .70, .65],
    })
    monkeypatch.setattr(pricing_adapter, "aggregate_from_database", lambda db, config: aggregated)
    df = PricingManager("x.duckdb").get_pricing_dataframe(config=None, exclude_players=["C"], min_games=5)
    assert list(df["Name"]) == ["A"]
    row = df.iloc[0]
    assert (row["g"], row["p/g"], row["3/g"], row["to/g"], row["fga/g"], row["fg%"], row["ft%"]) == (
        10, 20, 2, 2, 15, .48, .80)


def test_manager_records_punts_and_prices_the_budget():
    stats = ladder()
    result = PricingManager().calculate_prices(stats, nteams=1, budget=20, priced_from=3, linear_from=2,
                                               n_sample=4, punt_categories=["fg%"])
    assert result.attrs["punt_categories"] == ["fg%"]
    assert result["Price"][:3].sum() == pytest.approx(20)
    direct = PricingManager().calculate_prices(stats, nteams=1, budget=20, priced_from=3, linear_from=2,
                                               use_iterative=False)
    pd.testing.assert_frame_equal(direct, price_players(stats, PricingConfig(1, 20, 3, 2)))
