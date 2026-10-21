"""
Pure functions for managing player stats aggregation rules.

This module provides immutable dataclasses and pure functions for configuring
how player stats should be aggregated from game-by-game data.
"""
from dataclasses import dataclass, replace, field
from typing import Optional, Dict
import json
from pathlib import Path


@dataclass(frozen=True)
class PlayerGamesRule:
    """Per-player load management configuration.

    Attributes:
        no_b2b: If True, player skips the second game of back-to-back sets
        rest_pct: Fraction of remaining games player is expected to rest (0.0–1.0)
    """
    no_b2b: bool = False
    rest_pct: float = 0.0


@dataclass(frozen=True)
class AggregationRule:
    """Immutable rule for aggregating player stats from game-by-game data.

    Attributes:
        name: Human-readable name for this rule (e.g., "Last 30 Days")
        min_minutes_per_game: Minimum MPG to include a game in aggregation
        min_games: Minimum number of games played to include a player
        start_date: ISO format date (YYYY-MM-DD) to start aggregation from
        end_date: ISO format date (YYYY-MM-DD) to end aggregation at
    """
    name: str
    min_minutes_per_game: int = 0
    min_games: int = 0
    start_date: Optional[str] = None
    end_date: Optional[str] = None


@dataclass(frozen=True)
class AggregationConfig:
    """Immutable configuration for player stats aggregation.

    Attributes:
        default_rule: The rule to use for most players
        player_overrides: Per-player rules (e.g., custom start dates for injuries)
        player_games_overrides: Per-player load management rules (B2B/rest)
    """
    default_rule: AggregationRule
    player_overrides: Dict[str, AggregationRule]
    player_games_overrides: Dict[str, PlayerGamesRule] = field(default_factory=dict)

    def __post_init__(self):
        # Ensure overrides are dicts
        if not isinstance(self.player_overrides, dict):
            raise ValueError("player_overrides must be a dict")
        if not isinstance(self.player_games_overrides, dict):
            raise ValueError("player_games_overrides must be a dict")


# ==============================================================================
# Pure Functions - No Side Effects
# ==============================================================================

def create_default_config() -> AggregationConfig:
    """Create a default aggregation configuration.

    Returns:
        Config with "Full Season" rule and no player overrides
    """
    default_rule = AggregationRule(
        name="Full Season",
        min_minutes_per_game=0,
        start_date=None,
        end_date=None
    )
    return AggregationConfig(
        default_rule=default_rule,
        player_overrides={}
    )


def get_rule_for_player(config: AggregationConfig, player_name: str) -> AggregationRule:
    """Get the aggregation rule for a specific player.

    Pure function - returns the override if it exists, otherwise the default.

    Args:
        config: The aggregation configuration
        player_name: Name of the player

    Returns:
        The aggregation rule to use for this player
    """
    return config.player_overrides.get(player_name, config.default_rule)


def get_games_rule_for_player(config: AggregationConfig, player_name: str) -> PlayerGamesRule:
    """Get the games rule (load management) for a specific player.

    Returns the override if it exists, otherwise a default PlayerGamesRule.
    """
    return config.player_games_overrides.get(player_name, PlayerGamesRule())


def set_player_games_rule(
    config: AggregationConfig,
    player_name: str,
    rule: PlayerGamesRule
) -> AggregationConfig:
    """Set a per-player games rule (load management).

    Pure function - returns a new config without mutating the input.
    """
    new_overrides = {**config.player_games_overrides, player_name: rule}
    return replace(config, player_games_overrides=new_overrides)


def remove_player_games_override(
    config: AggregationConfig,
    player_name: str
) -> AggregationConfig:
    """Remove a player's games rule, reverting to default (no adjustments).

    Pure function - returns a new config without mutating the input.
    """
    if player_name not in config.player_games_overrides:
        return config

    new_overrides = {
        k: v for k, v in config.player_games_overrides.items()
        if k != player_name
    }
    return replace(config, player_games_overrides=new_overrides)


def set_player_start_date(
    config: AggregationConfig,
    player_name: str,
    start_date: str
) -> AggregationConfig:
    """Set a custom start date for a player (e.g., after returning from injury).

    Pure function - returns a new config without mutating the input.

    Args:
        config: Current aggregation configuration
        player_name: Name of the player
        start_date: ISO format date (YYYY-MM-DD)

    Returns:
        New config with the player override added/updated
    """
    # Get the current rule for this player (or default)
    current_rule = get_rule_for_player(config, player_name)

    # Create new rule with updated start date
    new_rule = replace(current_rule, start_date=start_date)

    # Create new overrides dict with the update
    new_overrides = {**config.player_overrides, player_name: new_rule}

    # Return new config
    return replace(config, player_overrides=new_overrides)


def remove_player_override(
    config: AggregationConfig,
    player_name: str
) -> AggregationConfig:
    """Remove a player-specific override, reverting them to the default rule.

    Pure function - returns a new config without mutating the input.

    Args:
        config: Current aggregation configuration
        player_name: Name of the player

    Returns:
        New config with the player override removed
    """
    if player_name not in config.player_overrides:
        return config  # No change needed

    # Create new overrides dict without this player
    new_overrides = {
        k: v for k, v in config.player_overrides.items()
        if k != player_name
    }

    return replace(config, player_overrides=new_overrides)


def set_default_rule(
    config: AggregationConfig,
    rule: AggregationRule
) -> AggregationConfig:
    """Update the default aggregation rule.

    Pure function - returns a new config without mutating the input.

    Args:
        config: Current aggregation configuration
        rule: New default rule

    Returns:
        New config with updated default rule
    """
    return replace(config, default_rule=rule)


def config_to_dict(config: AggregationConfig) -> dict:
    """Convert config to a JSON-serializable dictionary.

    Pure function - no side effects.

    Args:
        config: The aggregation configuration

    Returns:
        Dictionary representation suitable for JSON serialization
    """
    return {
        "default_rule": {
            "name": config.default_rule.name,
            "min_minutes_per_game": config.default_rule.min_minutes_per_game,
            "min_games": config.default_rule.min_games,
            "start_date": config.default_rule.start_date,
            "end_date": config.default_rule.end_date
        },
        "player_overrides": {
            player_name: {
                "name": rule.name,
                "min_minutes_per_game": rule.min_minutes_per_game,
                "min_games": rule.min_games,
                "start_date": rule.start_date,
                "end_date": rule.end_date
            }
            for player_name, rule in config.player_overrides.items()
        },
        "player_games_overrides": {
            player_name: {
                "no_b2b": rule.no_b2b,
                "rest_pct": rule.rest_pct
            }
            for player_name, rule in config.player_games_overrides.items()
        }
    }


def dict_to_config(data: dict) -> AggregationConfig:
    """Convert dictionary to config object.

    Pure function - no side effects.

    Args:
        data: Dictionary from config_to_dict or JSON

    Returns:
        AggregationConfig instance
    """
    default_rule = AggregationRule(**data["default_rule"])

    player_overrides = {
        player_name: AggregationRule(**rule_data)
        for player_name, rule_data in data.get("player_overrides", {}).items()
    }

    player_games_overrides = {
        player_name: PlayerGamesRule(**rule_data)
        for player_name, rule_data in data.get("player_games_overrides", {}).items()
    }

    return AggregationConfig(
        default_rule=default_rule,
        player_overrides=player_overrides,
        player_games_overrides=player_games_overrides
    )


# ==============================================================================
# I/O Functions - Side Effects Isolated Here
# ==============================================================================

def save_config(config: AggregationConfig, file_path: str) -> None:
    """Save configuration to JSON file.

    Side effect: Writes to filesystem.

    Args:
        config: The configuration to save
        file_path: Path to JSON file
    """
    data = config_to_dict(config)
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with open(path, 'w') as f:
        json.dump(data, f, indent=2)


def load_config(file_path: str) -> AggregationConfig:
    """Load configuration from JSON file.

    Side effect: Reads from filesystem.

    Args:
        file_path: Path to JSON file

    Returns:
        Loaded configuration

    Raises:
        FileNotFoundError: If config file doesn't exist
    """
    with open(file_path, 'r') as f:
        data = json.load(f)

    return dict_to_config(data)


def load_config_or_default(file_path: str) -> AggregationConfig:
    """Load configuration from file, or create default if file doesn't exist.

    Side effect: Reads from filesystem (but doesn't write).

    Args:
        file_path: Path to JSON file

    Returns:
        Loaded configuration or default if file doesn't exist
    """
    try:
        return load_config(file_path)
    except FileNotFoundError:
        return create_default_config()
