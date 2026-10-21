"""
Shared data store for the Fantasy Basketball Dashboard.

Holds all league-independent shared state: database path, aggregation config,
cached aggregated stats, pricing data, and games remaining.
"""
from typing import Optional, List
import pandas as pd

from ftna.tracker.aggregation_rules import (
    AggregationConfig,
    load_config_or_default,
)
from ftna.tracker.player_stats_aggregator import aggregate_from_database
from ftna.tracker.pricing_adapter import PricingManager
from ftna.tracker.games_remaining import calculate_player_games_available


class SharedDataStore:
    """Holds all league-independent shared data.

    This is the single source of truth for shared data that all panels reference.
    Data is loaded lazily and cached until explicitly refreshed.
    """

    def __init__(self, db_path: str, config_path: str = "aggregation_config.json"):
        self.db_path = db_path
        self.config_path = config_path
        self.aggregation_config: AggregationConfig = load_config_or_default(config_path)
        self.pricing_manager = PricingManager(db_path)

        # Cached computed data (populated on demand)
        self.aggregated_stats_df: Optional[pd.DataFrame] = None
        self.pricing_df: Optional[pd.DataFrame] = None
        self.games_remaining_df: Optional[pd.DataFrame] = None

    def update_config(self, config: AggregationConfig):
        """Update aggregation config and invalidate dependent caches."""
        self.aggregation_config = config
        self.aggregated_stats_df = None
        self.pricing_df = None

    def refresh_aggregation(self) -> pd.DataFrame:
        """Re-aggregate stats from database using current config."""
        self.aggregated_stats_df = aggregate_from_database(
            self.db_path, self.aggregation_config
        )
        return self.aggregated_stats_df

    def refresh_pricing(
        self,
        exclude_players: Optional[List[str]] = None,
        min_games: Optional[int] = None,
        **kwargs,
    ) -> pd.DataFrame:
        """Re-calculate pricing from aggregated stats."""
        if self.aggregated_stats_df is None:
            self.refresh_aggregation()

        df = self.pricing_manager.get_pricing_dataframe(
            self.aggregation_config,
            exclude_players=exclude_players,
            min_games=min_games,
        )

        self.pricing_df = self.pricing_manager.calculate_prices(
            df, use_iterative=True, **kwargs
        )
        return self.pricing_df

    def refresh_games_remaining(self, end_date: str) -> pd.DataFrame:
        """Re-calculate games remaining for all players."""
        self.games_remaining_df = calculate_player_games_available(
            league=None,
            db_path=self.db_path,
            end_date_override=end_date,
            player_games_overrides=self.aggregation_config.player_games_overrides,
        )
        return self.games_remaining_df

    def get_aggregated_stats(self) -> pd.DataFrame:
        """Get aggregated stats, computing if not cached."""
        if self.aggregated_stats_df is None:
            self.refresh_aggregation()
        return self.aggregated_stats_df
