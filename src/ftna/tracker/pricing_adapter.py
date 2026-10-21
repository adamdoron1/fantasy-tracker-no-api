"""
Pricing adapter - Connects aggregated stats with DraftUtils pricing format.

This module handles the conversion between our aggregated stats format and the
format expected by DraftUtils price_manager.
"""
import pandas as pd
from typing import Optional, List, Callable
from ftna.tracker.player_stats_aggregator import aggregate_from_database
from ftna.tracker.aggregation_rules import AggregationConfig
from ftna.tracker.pricing import (
    price_players,
    price_players_iterative,
    price_players_with_punt,
    price_players_with_punt_iterative,
    merge_prices_with_stats,
    PricingConfig
)


class PricingManager:
    """
    Manages price calculations for fantasy basketball players.

    Converts aggregated stats from DuckDB into DraftUtils format and calculates prices.
    """

    def __init__(self, db_path: str = "nba_boxscores.duckdb"):
        """
        Initialize pricing manager.

        Args:
            db_path: Path to DuckDB database with boxscore data
        """
        self.db_path = db_path

    def get_pricing_dataframe(
        self,
        config: AggregationConfig,
        exclude_players: Optional[List[str]] = None,
        min_games: Optional[int] = None,
        filter_func: Optional[Callable[[pd.DataFrame], pd.DataFrame]] = None
    ) -> pd.DataFrame:
        """
        Get player stats in DraftUtils pricing format with optional filtering.

        Side effect: Reads from database.

        IMPORTANT: Filtering happens BEFORE Z-score calculation. This ensures that
        excluded players (e.g., injured players) don't affect the pricing of remaining players.

        Args:
            config: Aggregation configuration
            exclude_players: List of player names to exclude (e.g., ["Walker Kessler"])
            min_games: Minimum games played to include
            filter_func: Custom filter function that takes DataFrame and returns filtered DataFrame

        Returns:
            DataFrame with columns required by DraftUtils:
            - Name: Player name
            - g: Games played
            - p/g: Points per game
            - r/g: Rebounds per game
            - a/g: Assists per game
            - s/g: Steals per game
            - b/g: Blocks per game
            - to/g: Turnovers per game
            - 3/g: Three-pointers made per game
            - fga/g: Field goal attempts per game
            - fta/g: Free throw attempts per game
            - fg%: Field goal percentage
            - ft%: Free throw percentage
        """
        # Get aggregated stats from database
        df = aggregate_from_database(self.db_path, config)

        # Apply filters BEFORE converting to pricing format
        if exclude_players:
            df = df[~df['player_name'].isin(exclude_players)]

        if min_games is not None:
            df = df[df['games_played'] >= min_games]

        if filter_func is not None:
            df = filter_func(df)

        # Convert to DraftUtils format
        # Note: DraftUtils expects '3/g' not '3p/g'
        # Note: DraftUtils expects lowercase 'fg%' and 'ft%'
        # Note: Stats are already per-game averages from aggregation
        pricing_df = pd.DataFrame({
            'Name': df['player_name'],
            'g': df['games_played'],
            'mpg': df['minutes_per_game'],
            'p/g': df['points'],
            '3/g': df['three_ptm'],  # DraftUtils uses '3/g'
            'r/g': df['rebounds'],
            'a/g': df['assists'],
            's/g': df['steals'],
            'b/g': df['blocks'],
            'to/g': df['turnovers'],
            'fga/g': df['fga'],  # Field goal attempts per game
            'fta/g': df['fta'],  # Free throw attempts per game
            'fg%': df['fg_pct'],  # Lowercase for DraftUtils
            'ft%': df['ft_pct']   # Lowercase for DraftUtils
        })

        return pricing_df

    def calculate_prices(
        self,
        stats_df: pd.DataFrame,
        nteams: int = 12,
        budget: int = 200,
        priced_from: int = 156,
        linear_from: int = 120,
        min_price: int = 1,
        use_iterative: bool = True,
        n_sample: int = 120,
        max_iterations: int = 10,
        punt_categories: Optional[list] = None,
        max_overweight: float = 0.5
    ) -> pd.DataFrame:
        """
        Calculate prices for players.

        Pure function - no side effects.

        Args:
            stats_df: DataFrame in DraftUtils format (from get_pricing_dataframe)
            nteams: Number of teams in league
            budget: Budget per team
            priced_from: Total players to price
            linear_from: Players in linear pricing portion
            min_price: Minimum price
            use_iterative: Use iterative pricing to stabilize Z-scores (recommended: True)
            n_sample: Number of top players for distribution (default: 120)
            max_iterations: Maximum iterations for convergence (default: 10)
            punt_categories: List of categories to punt (e.g., ['to/g', 'fg%'])
            max_overweight: Maximum overweighting factor for correlation weighting (0-1)

        Returns:
            DataFrame with Name, Price, Total_Z, and Z-score columns
        """
        config = PricingConfig(
            nteams=nteams,
            budget=budget,
            priced_from=priced_from,
            linear_from=linear_from,
            min_price=min_price
        )

        use_punt = punt_categories and len(punt_categories) > 0

        if use_iterative:
            if use_punt:
                return price_players_with_punt_iterative(
                    stats_df,
                    config,
                    punt_categories=punt_categories,
                    max_overweight=max_overweight,
                    n_sample=n_sample,
                    max_iterations=max_iterations
                )
            else:
                return price_players_iterative(
                    stats_df,
                    config,
                    n_sample=n_sample,
                    max_iterations=max_iterations
                )
        else:
            if use_punt:
                return price_players_with_punt(
                    stats_df,
                    config,
                    punt_categories=punt_categories,
                    max_overweight=max_overweight
                )
            else:
                return price_players(stats_df, config)

    def get_priced_players(
        self,
        aggregation_config: AggregationConfig,
        pricing_config: Optional[PricingConfig] = None,
        use_iterative: bool = True,
        n_sample: int = 120,
        max_iterations: int = 10
    ) -> pd.DataFrame:
        """
        Complete pipeline: aggregated stats → prices.

        Side effect: Reads from database.

        Args:
            aggregation_config: Configuration for stats aggregation
            pricing_config: Configuration for pricing (uses defaults if None)
            use_iterative: Use iterative pricing to stabilize Z-scores (recommended: True)
            n_sample: Number of top players for distribution (default: 120)
            max_iterations: Maximum iterations for convergence (default: 10)

        Returns:
            DataFrame with stats, Z-scores, and prices
        """
        if pricing_config is None:
            pricing_config = PricingConfig()

        # Get stats in pricing format
        stats_df = self.get_pricing_dataframe(aggregation_config)

        # Calculate prices
        if use_iterative:
            prices_df = price_players_iterative(
                stats_df,
                pricing_config,
                n_sample=n_sample,
                max_iterations=max_iterations
            )
        else:
            prices_df = price_players(stats_df, pricing_config)

        # Merge back with stats
        result = merge_prices_with_stats(stats_df, prices_df)

        return result
