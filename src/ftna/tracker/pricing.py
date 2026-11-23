"""
Pricing logic - Pure functions for price calculations.
Uses DraftUtils price_manager under the hood.
"""
import pandas as pd
import numpy as np
from dataclasses import dataclass
from typing import Optional, List
from ftna.tracker.price_manager import (
    get_stats_and_z_dfs,
    get_price,
    get_stat_correlation_matrix,
    get_correlation_weighted_z_scores
)


# =============================================================================
# Data Types
# =============================================================================

@dataclass(frozen=True)
class PricingConfig:
    """Immutable pricing configuration"""
    nteams: int = 12
    budget: int = 200
    priced_from: int = 156  # Total players to price
    linear_from: int = 120  # Players in linear pricing portion
    min_price: int = 1


# =============================================================================
# Pure Functions
# =============================================================================

def calculate_z_scores(stats_df: pd.DataFrame, sample_subset: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """
    Calculate Z-scores for all players.
    Pure function - wraps DraftUtils get_stats_and_z_dfs.

    Args:
        stats_df: DataFrame in DraftUtils format (Name, g, p/g, r/g, etc.)
        sample_subset: Optional subset of players to use for calculating distribution stats.
                      Z-scores are still calculated for ALL players in stats_df.

    Returns:
        DataFrame with Z-scores per category for all players
    """
    if sample_subset is None:
        return get_stats_and_z_dfs(stats_df)

    # Calculate distribution stats from subset only
    z_df_subset = get_stats_and_z_dfs(sample_subset)

    # Now calculate Z-scores for all players using the subset's distribution
    # We need to manually calculate Z-scores using subset's mean/std
    adative_stats = ['p/g', '3/g', 'r/g', 'a/g', 's/g', 'b/g', 'to/g']
    perc_stat_pairs = [('fga/g', 'fg%'), ('fta/g', 'ft%')]

    z_scores = {'Name': stats_df['Name'].tolist()}

    # Calculate for counting stats
    for stat in adative_stats:
        subset_mean = sample_subset[stat].mean()
        subset_std = sample_subset[stat].std()

        z = (stats_df[stat] - subset_mean) / subset_std

        if stat == 'to/g':
            z = -z

        z_scores[stat] = z.values

    # Percentage stats: impact = attempts x (pct - the pool's pct), where the pool's pct is its makes over
    # its attempts (weighted by attempts, as BasketballMonster does), not the plain mean of the players' pcts.
    for attempts, perc in perc_stat_pairs:
        pool_pct = (sample_subset[perc] * sample_subset[attempts]).sum() / sample_subset[attempts].sum()
        subset_val = (sample_subset[perc] - pool_pct) * sample_subset[attempts]
        val_mean = subset_val.mean()
        val_std = subset_val.std()

        # Calculate value for all players
        all_val = (stats_df[perc] - pool_pct) * stats_df[attempts]
        z = (all_val - val_mean) / val_std

        z_scores[perc] = z.values

    return pd.DataFrame(z_scores)


def calculate_total_z(z_df: pd.DataFrame) -> np.ndarray:
    """
    Sum Z-scores across all categories for each player.
    Pure function.

    Args:
        z_df: DataFrame with Z-score columns

    Returns:
        Array of total Z-scores
    """
    z_cols = [col for col in z_df.columns if col != 'Name']
    return z_df[z_cols].sum(axis=1).values


def calculate_prices(
    z_scores: np.ndarray,
    config: PricingConfig
) -> np.ndarray:
    """
    Calculate prices from Z-scores.
    Pure function - wraps DraftUtils get_price.

    Args:
        z_scores: Array of total Z-scores
        config: Pricing configuration

    Returns:
        Array of prices
    """
    return get_price(
        z_scores,
        priced_from=config.priced_from,
        linear_from=config.linear_from,
        nteams=config.nteams,
        budget=config.budget,
        min_price=config.min_price
    )


def price_players(
    stats_df: pd.DataFrame,
    config: PricingConfig = PricingConfig()
) -> pd.DataFrame:
    """
    Full pricing pipeline: stats → z-scores → prices.
    Pure function.

    Args:
        stats_df: DataFrame in DraftUtils format (already filtered)
                 Must have columns: Name, g, p/g, r/g, a/g, s/g, b/g, to/g, 3p/g, FG%, FT%
        config: Pricing configuration

    Returns:
        DataFrame with Name, Price, Total_Z, and all Z-score columns

    Example:
        ```python
        from ftna.tracker.pricing import price_players, PricingConfig

        # Assume stats_df has required columns
        prices_df = price_players(stats_df, PricingConfig(nteams=12, budget=200))
        ```
    """
    # Calculate Z-scores
    z_df = calculate_z_scores(stats_df)

    # Calculate total Z and prices
    total_z = calculate_total_z(z_df)
    prices = calculate_prices(total_z, config)

    # Build result DataFrame
    result = z_df.copy()
    result['Total_Z'] = total_z
    result['Price'] = prices

    # Sort by price descending
    result = result.sort_values('Price', ascending=False).reset_index(drop=True)

    return result


def price_players_iterative(
    stats_df: pd.DataFrame,
    config: PricingConfig = PricingConfig(),
    n_sample: int = 120,
    max_iterations: int = 10
) -> pd.DataFrame:
    """
    Iterative pricing: calculate Z-scores from top N players only.

    Algorithm:
    1. Start with all players, calculate Z-scores and rank by Total_Z
    2. Take top N players as sample
    3. Recalculate Z-scores for ALL players using only the top N's distribution
    4. Rank all players by new Total_Z
    5. Check if top N players changed
    6. If converged (same top N), stop. Otherwise repeat.

    Pure function.

    Args:
        stats_df: DataFrame in DraftUtils format
        config: Pricing configuration
        n_sample: Number of top players to use for distribution (default: 120)
        max_iterations: Maximum iterations before stopping (default: 10)

    Returns:
        DataFrame with Name, Price, Total_Z, Z-score columns, and metadata:
        - converged: bool (True if top N stabilized)
        - iterations: int (number of iterations run)
    """
    previous_top_n = set()
    final_z_df = None

    for iteration in range(max_iterations):
        # Calculate Z-scores
        if iteration == 0:
            # First iteration: use all players for distribution
            z_df = calculate_z_scores(stats_df)
        else:
            # Subsequent iterations: use top N for distribution
            # Get stats for top N players based on previous Total_Z
            top_n_names = list(previous_top_n)
            sample_stats = stats_df[stats_df['Name'].isin(top_n_names)]

            # Recalculate Z-scores for ALL players using top N distribution
            z_df = calculate_z_scores(stats_df, sample_stats)

        # Calculate total Z
        total_z = calculate_total_z(z_df)

        # Create result with Total_Z
        result = z_df.copy()
        result['Total_Z'] = total_z

        # Sort by Total_Z descending
        result = result.sort_values('Total_Z', ascending=False).reset_index(drop=True)

        # Check convergence: did top N players change?
        current_top_n = set(result.head(n_sample)['Name'])

        if iteration > 0 and current_top_n == previous_top_n:
            # Converged!
            final_z_df = result
            break

        previous_top_n = current_top_n

    # If didn't converge, use last result
    if final_z_df is None:
        final_z_df = result

    # Calculate final prices using the converged Z-scores
    prices = calculate_prices(final_z_df['Total_Z'].values, config)
    final_z_df['Price'] = prices

    # Sort by price descending
    final_z_df = final_z_df.sort_values('Price', ascending=False).reset_index(drop=True)

    # Add metadata
    final_z_df.attrs['converged'] = (final_z_df is not None and iteration < max_iterations - 1)
    final_z_df.attrs['iterations'] = iteration + 1

    return final_z_df


def merge_prices_with_stats(
    stats_df: pd.DataFrame,
    prices_df: pd.DataFrame
) -> pd.DataFrame:
    """
    Merge price data back into stats DataFrame.
    Pure function.

    Args:
        stats_df: Original stats DataFrame
        prices_df: Prices DataFrame with Name, Price, Total_Z columns

    Returns:
        Merged DataFrame with stats and prices
    """
    return stats_df.merge(
        prices_df[['Name', 'Price', 'Total_Z']],
        on='Name',
        how='left'
    )


# =============================================================================
# Punt Pricing Functions
# =============================================================================

def calculate_correlation_matrix(z_df: pd.DataFrame) -> pd.DataFrame:
    """
    Calculate correlation matrix between statistical categories.
    Pure function - wraps DraftUtils get_stat_correlation_matrix.

    Args:
        z_df: DataFrame with Z-scores per category

    Returns:
        Correlation matrix DataFrame (9x9 for the 9 categories)
    """
    return get_stat_correlation_matrix(z_df)


def calculate_punt_weighted_z_scores(
    z_df: pd.DataFrame,
    correlation_matrix: pd.DataFrame,
    punt_categories: List[str],
    max_overweight: float = 0.5
) -> np.ndarray:
    """
    Calculate correlation-weighted Z-scores for punt strategies.

    Pure function - wraps DraftUtils get_correlation_weighted_z_scores.

    When punting categories:
    - Punted categories are excluded from the Z-score sum
    - Non-punted categories that correlate with punted ones get higher weight
    - Weight formula: (1 + avg_correlation * max_overweight) / num_non_punt_cats

    Args:
        z_df: DataFrame with Z-scores per category
        correlation_matrix: 9x9 correlation matrix between stats
        punt_categories: List of categories to punt (e.g., ['to/g', 'fg%'])
        max_overweight: Maximum overweighting factor (0-1), default 0.5

    Returns:
        Array of weighted Z-score sums for each player
    """
    return get_correlation_weighted_z_scores(
        z_df,
        correlation_matrix,
        punt_categories,
        max_overweight
    )


def price_players_with_punt(
    stats_df: pd.DataFrame,
    config: PricingConfig = PricingConfig(),
    punt_categories: Optional[List[str]] = None,
    max_overweight: float = 0.5
) -> pd.DataFrame:
    """
    Price players with punt strategy (simple: exclude punted categories).

    Pure function.

    Args:
        stats_df: DataFrame in DraftUtils format
        config: Pricing configuration
        punt_categories: List of categories to punt (e.g., ['to/g', 'fg%'])
                        If None or empty, equivalent to regular pricing
        max_overweight: Maximum overweighting factor for correlation weighting

    Returns:
        DataFrame with Name, Price, Total_Z, and all Z-score columns
    """
    # Calculate Z-scores
    z_df = calculate_z_scores(stats_df)

    if not punt_categories:
        # No punting - use regular pricing
        total_z = calculate_total_z(z_df)
    else:
        # Calculate correlation matrix
        corr_matrix = calculate_correlation_matrix(z_df)

        # Calculate punt-weighted Z-scores
        total_z = calculate_punt_weighted_z_scores(
            z_df,
            corr_matrix,
            punt_categories,
            max_overweight
        )

    # Calculate prices
    prices = calculate_prices(total_z, config)

    # Build result DataFrame
    result = z_df.copy()
    result['Total_Z'] = total_z
    result['Price'] = prices

    # Sort by price descending
    result = result.sort_values('Price', ascending=False).reset_index(drop=True)

    return result


def price_players_with_punt_iterative(
    stats_df: pd.DataFrame,
    config: PricingConfig = PricingConfig(),
    punt_categories: Optional[List[str]] = None,
    max_overweight: float = 0.5,
    n_sample: int = 120,
    max_iterations: int = 10
) -> pd.DataFrame:
    """
    Iterative pricing with punt strategy.

    Combines iterative pricing (using top N for distribution) with
    punt-weighted Z-scores based on correlation matrix.

    Pure function.

    Args:
        stats_df: DataFrame in DraftUtils format
        config: Pricing configuration
        punt_categories: List of categories to punt
        max_overweight: Maximum overweighting factor for correlation weighting
        n_sample: Number of top players to use for distribution
        max_iterations: Maximum iterations before stopping

    Returns:
        DataFrame with Name, Price, Total_Z, Z-score columns, and metadata
    """
    previous_top_n = set()
    final_z_df = None

    # Calculate correlation matrix once (doesn't change during iterations)
    # We need initial Z-scores to calculate correlation
    initial_z_df = calculate_z_scores(stats_df)
    corr_matrix = calculate_correlation_matrix(initial_z_df)

    use_punt = punt_categories and len(punt_categories) > 0

    for iteration in range(max_iterations):
        # Calculate Z-scores
        if iteration == 0:
            z_df = initial_z_df
        else:
            # Use top N from previous iteration
            top_n_names = list(previous_top_n)
            sample_stats = stats_df[stats_df['Name'].isin(top_n_names)]
            z_df = calculate_z_scores(stats_df, sample_stats)

        # Calculate total Z with or without punting
        if use_punt:
            total_z = calculate_punt_weighted_z_scores(
                z_df,
                corr_matrix,
                punt_categories,
                max_overweight
            )
        else:
            total_z = calculate_total_z(z_df)

        # Create result with Total_Z
        result = z_df.copy()
        result['Total_Z'] = total_z

        # Sort by Total_Z descending
        result = result.sort_values('Total_Z', ascending=False).reset_index(drop=True)

        # Check convergence
        current_top_n = set(result.head(n_sample)['Name'])

        if iteration > 0 and current_top_n == previous_top_n:
            # Converged!
            final_z_df = result
            break

        previous_top_n = current_top_n

    # If didn't converge, use last result
    if final_z_df is None:
        final_z_df = result

    # Calculate final prices
    prices = calculate_prices(final_z_df['Total_Z'].values, config)
    final_z_df['Price'] = prices

    # Sort by price descending
    final_z_df = final_z_df.sort_values('Price', ascending=False).reset_index(drop=True)

    # Add metadata
    final_z_df.attrs['converged'] = (final_z_df is not None and iteration < max_iterations - 1)
    final_z_df.attrs['iterations'] = iteration + 1
    final_z_df.attrs['punt_categories'] = punt_categories or []

    return final_z_df
