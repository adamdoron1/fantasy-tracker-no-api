"""
Rest-of-Season Projection System for Fantasy Basketball.

This module projects final season standings for game-capped ROTO leagues by:
1. Computing raw total Z-scores for all players (once)
2. For each team, filling remaining game slots with top players by Z-score
3. Calculating projected final standings

Key formula:
  Projected Total = Current Total + (Top Players x Games Remaining) up to Game Cap
"""
from typing import Dict, List, Set, Tuple, Optional, Any
import unicodedata
import warnings
import pandas as pd
from dataclasses import dataclass

from ftna.tracker.pricing import calculate_z_scores, calculate_total_z


def _normalize_name(name: str) -> str:
    """Strip diacritics, periods, and normalize whitespace for name matching."""
    nfkd = unicodedata.normalize('NFD', name)
    stripped = ''.join(c for c in nfkd if unicodedata.category(c) != 'Mn')
    stripped = stripped.replace('.', '')   # P.J. → PJ, Jr. → Jr
    return ' '.join(stripped.lower().split())  # collapse whitespace


@dataclass
class TeamProjection:
    """Projected season totals for a team."""
    team_name: str
    current_totals: Dict[str, float]
    projected_totals: Dict[str, float]
    games_filled: int
    game_cap: int
    players_used: List[Tuple[str, int]]  # (player_name, games_added)


def extract_league_game_cap(league: Any) -> int:
    """
    Extract total game cap from Yahoo Fantasy league settings.

    Args:
        league: Yahoo Fantasy League object

    Returns:
        Total game cap (max_games_per_position x 10 positions)
    """
    settings = league.settings()
    max_games_per_position = settings.get('max_games_played')

    if max_games_per_position is None:
        raise ValueError("League settings do not specify max_games_played")

    max_games_per_position = int(max_games_per_position)
    total_game_cap = max_games_per_position * 10

    return total_game_cap


def _du_frame(stats_df: pd.DataFrame) -> pd.DataFrame:
    """The per-game stats in DraftUtils' column names, for calculate_z_scores."""
    return pd.DataFrame({
        'Name': stats_df['player_name'],
        'g': stats_df['games_played'],
        'p/g': stats_df['points'],
        '3/g': stats_df['three_ptm'],
        'r/g': stats_df['rebounds'],
        'a/g': stats_df['assists'],
        's/g': stats_df['steals'],
        'b/g': stats_df['blocks'],
        'to/g': stats_df['turnovers'],
        'fga/g': stats_df['fga'],
        'fta/g': stats_df['fta'],
        'fg%': stats_df['fg_pct'],
        'ft%': stats_df['ft_pct'],
    })


def punt_z_lookup(stats_df: pd.DataFrame, punts: List[str]) -> Dict[str, float]:
    """normalized_name -> the sum of his z-scores (the same as compute_player_data's) over the categories not
    punted (DraftUtils columns, e.g. 'p/g'): the order a team punting them fills its games in."""
    z_df = calculate_z_scores(_du_frame(stats_df))
    kept = [c for c in z_df.columns if c != 'Name' and c not in punts]
    return {_normalize_name(n): float(v) for n, v in zip(z_df['Name'].values, z_df[kept].sum(axis=1))}


def compute_player_data(
    stats_df: pd.DataFrame,
    games_remaining_df: pd.DataFrame,
) -> Tuple[Dict[str, float], Dict[str, Dict[str, float]], Dict[str, int]]:
    """
    Pre-compute Z-scores, per-game stats, and games remaining for all players.

    Call this ONCE, then pass the results to project_rest_of_season for each team.
    All lookups are keyed by normalized name (lowercase, no diacritics) so that
    Yahoo roster names match DuckDB boxscore names.

    Args:
        stats_df: Aggregated per-game stats from DuckDB
        games_remaining_df: Injury-adjusted games available per player

    Returns:
        Tuple of (z_lookup, stats_lookup, games_lookup) where:
          z_lookup: normalized_name -> total_z_score
          stats_lookup: normalized_name -> {points, rebounds, ..., fgm, fga, ftm, fta}
          games_lookup: normalized_name -> games_available (int)
    """
    # Compute Z-scores once for all players
    z_df = calculate_z_scores(_du_frame(stats_df))
    total_z_arr = calculate_total_z(z_df)
    z_lookup = {}
    for orig_name, z_val in zip(z_df['Name'].values, total_z_arr):
        z_lookup[_normalize_name(orig_name)] = z_val

    # Build per-game stats lookup
    stat_cols = ['points', 'rebounds', 'assists', 'steals', 'blocks',
                 'turnovers', 'three_ptm', 'fgm', 'fga', 'ftm', 'fta']
    stats_lookup = {}
    for _, row in stats_df.iterrows():
        key = _normalize_name(row['player_name'])
        stats_lookup[key] = {col: float(row.get(col, 0.0)) for col in stat_cols}

    # Build games remaining lookup
    games_lookup = {}
    for _, row in games_remaining_df.iterrows():
        key = _normalize_name(row['player_name'])
        val = row['games_available']
        games_lookup[key] = 0 if pd.isna(val) else int(val)

    return z_lookup, stats_lookup, games_lookup


def compute_replacement_stats(
    z_lookup: Dict[str, float],
    stats_lookup: Dict[str, Dict[str, float]],
    num_teams: int,
) -> Dict[str, float]:
    """
    Compute per-game stats for a replacement-level player.

    The replacement rank is num_teams * 10 (e.g., 120 for a 12-team league).
    We average the per-game stats of ~5 players centered on that rank.

    Args:
        z_lookup: normalized_name -> total_z_score
        stats_lookup: normalized_name -> per-game stats dict
        num_teams: Number of teams in the league

    Returns:
        Dict of mean per-game stats across the 11 stat columns
    """
    stat_cols = ['points', 'rebounds', 'assists', 'steals', 'blocks',
                 'turnovers', 'three_ptm', 'fgm', 'fga', 'ftm', 'fta']

    # Sort all players by total Z descending
    sorted_players = sorted(z_lookup.items(), key=lambda x: x[1], reverse=True)

    replacement_rank = num_teams * 10  # 1-indexed rank
    # Center a window of 5 around replacement_rank (indices are 0-based)
    center_idx = replacement_rank - 1
    start_idx = max(0, center_idx - 2)
    end_idx = min(len(sorted_players), center_idx + 3)  # exclusive

    if start_idx >= len(sorted_players):
        # Fewer players than the target rank — use whatever is available at the end
        start_idx = max(0, len(sorted_players) - 5)
        end_idx = len(sorted_players)

    window_players = sorted_players[start_idx:end_idx]

    if not window_players:
        return {col: 0.0 for col in stat_cols}

    # Average the per-game stats of players in the window
    totals = {col: 0.0 for col in stat_cols}
    count = 0
    for name, _z in window_players:
        stats = stats_lookup.get(name)
        if stats is None:
            continue
        for col in stat_cols:
            totals[col] += stats.get(col, 0.0)
        count += 1

    if count == 0:
        return {col: 0.0 for col in stat_cols}

    return {col: totals[col] / count for col in stat_cols}


def project_rest_of_season(
    team_name: str,
    roster: List[str],
    current_totals: Dict[str, float],
    game_cap: int,
    z_lookup: Dict[str, float],
    stats_lookup: Dict[str, Dict[str, float]],
    games_lookup: Dict[str, int],
    replacement_stats: Optional[Dict[str, float]] = None,
    benched_players: Optional[Set[str]] = None,
) -> TeamProjection:
    """
    Project final season totals by filling remaining games with top players.

    Args:
        team_name: Name of the team
        roster: List of player names on team
        current_totals: Current season-to-date totals from Yahoo
        game_cap: Maximum games allowed (e.g., 750, 820)
        z_lookup: Pre-computed player_name -> total_z (from compute_player_data)
        stats_lookup: Pre-computed player_name -> per-game stats dict
        games_lookup: Pre-computed player_name -> games_available
        replacement_stats: Optional per-game stats for a replacement-level player.
            If provided, unfilled game slots are filled with these stats.
        benched_players: Optional set of normalized player names to skip (bench).
            Benched players appear in players_used with 0 games.

    Returns:
        TeamProjection with current and projected totals
    """
    benched = benched_players or set()

    # Build ranked list of (display_name, normalized_key, z_score, games_remaining)
    roster_data = []
    for name in roster:
        key = _normalize_name(name)
        z = z_lookup.get(key, -999.0)
        games = games_lookup.get(key, 0)
        if z == -999.0 or key not in games_lookup:
            missing = []
            if z == -999.0:
                missing.append("z-score")
            if key not in games_lookup:
                missing.append("games remaining")
            warnings.warn(
                f"Player '{name}' (normalized: '{key}') not found in "
                f"{', '.join(missing)} lookups — will get z=-999 / 0 games"
            )
        roster_data.append((name, key, z, games))

    # Sort by Z-score descending
    roster_data.sort(key=lambda x: x[2], reverse=True)

    # Start with current totals
    projected = current_totals.copy()
    games_used = int(current_totals.get('games_played', 0))
    games_added_tracker = []

    # Fill remaining games with best players first (skip benched)
    for name, key, _z, games_rem in roster_data:
        if key in benched:
            games_added_tracker.append((name, 0))
            continue
        if games_used >= game_cap:
            break
        if games_rem <= 0:
            continue

        games_to_add = min(games_rem, game_cap - games_used)
        if games_to_add == 0:
            break

        stats = stats_lookup.get(key, {})
        projected['points'] = projected.get('points', 0) + stats.get('points', 0) * games_to_add
        projected['rebounds'] = projected.get('rebounds', 0) + stats.get('rebounds', 0) * games_to_add
        projected['assists'] = projected.get('assists', 0) + stats.get('assists', 0) * games_to_add
        projected['steals'] = projected.get('steals', 0) + stats.get('steals', 0) * games_to_add
        projected['blocks'] = projected.get('blocks', 0) + stats.get('blocks', 0) * games_to_add
        projected['three_pointers_made'] = projected.get('three_pointers_made', 0) + stats.get('three_ptm', 0) * games_to_add
        projected['turnovers'] = projected.get('turnovers', 0) + stats.get('turnovers', 0) * games_to_add

        projected['fgm'] = projected.get('fgm', 0) + stats.get('fgm', 0) * games_to_add
        projected['fga'] = projected.get('fga', 0) + stats.get('fga', 0) * games_to_add
        projected['ftm'] = projected.get('ftm', 0) + stats.get('ftm', 0) * games_to_add
        projected['fta'] = projected.get('fta', 0) + stats.get('fta', 0) * games_to_add

        games_used += games_to_add
        games_added_tracker.append((name, games_to_add))

    # Add roster players that weren't used (0 games) — but not already-tracked benched players
    used_names = {n for n, _ in games_added_tracker}
    for name, _key, _z, _games_rem in roster_data:
        if name not in used_names:
            games_added_tracker.append((name, 0))

    # Fill remaining games with replacement player if available
    if replacement_stats and games_used < game_cap:
        games_to_fill = game_cap - games_used
        projected['points'] = projected.get('points', 0) + replacement_stats.get('points', 0) * games_to_fill
        projected['rebounds'] = projected.get('rebounds', 0) + replacement_stats.get('rebounds', 0) * games_to_fill
        projected['assists'] = projected.get('assists', 0) + replacement_stats.get('assists', 0) * games_to_fill
        projected['steals'] = projected.get('steals', 0) + replacement_stats.get('steals', 0) * games_to_fill
        projected['blocks'] = projected.get('blocks', 0) + replacement_stats.get('blocks', 0) * games_to_fill
        projected['three_pointers_made'] = projected.get('three_pointers_made', 0) + replacement_stats.get('three_ptm', 0) * games_to_fill
        projected['turnovers'] = projected.get('turnovers', 0) + replacement_stats.get('turnovers', 0) * games_to_fill

        projected['fgm'] = projected.get('fgm', 0) + replacement_stats.get('fgm', 0) * games_to_fill
        projected['fga'] = projected.get('fga', 0) + replacement_stats.get('fga', 0) * games_to_fill
        projected['ftm'] = projected.get('ftm', 0) + replacement_stats.get('ftm', 0) * games_to_fill
        projected['fta'] = projected.get('fta', 0) + replacement_stats.get('fta', 0) * games_to_fill

        games_used += games_to_fill
        games_added_tracker.append(('Replacement Player', games_to_fill))

    # Calculate final percentages
    projected['fg_pct'] = (projected.get('fgm', 0) / projected.get('fga', 1)
                          if projected.get('fga', 0) > 0 else 0)
    projected['ft_pct'] = (projected.get('ftm', 0) / projected.get('fta', 1)
                          if projected.get('fta', 0) > 0 else 0)
    projected['games_played'] = games_used

    return TeamProjection(
        team_name=team_name,
        current_totals=current_totals,
        projected_totals=projected,
        games_filled=games_used,
        game_cap=game_cap,
        players_used=games_added_tracker
    )


def calculate_projected_standings(
    team_projections: List[TeamProjection],
    categories: Optional[List[str]] = None
) -> pd.DataFrame:
    """
    Calculate final league standings from team projections.

    Ranks teams by projected totals in each category and assigns roto points.

    Args:
        team_projections: List of TeamProjection objects for all teams
        categories: List of categories to rank (default: standard 9-cat)

    Returns:
        DataFrame with projected standings (Team, category totals, roto points)
    """
    if categories is None:
        categories = [
            'points', 'rebounds', 'assists', 'steals', 'blocks',
            'three_pointers_made', 'fg_pct', 'ft_pct', 'turnovers'
        ]

    lower_is_better = ['turnovers']

    proj_data = []
    for proj in team_projections:
        row = {'Team': proj.team_name}
        for cat in categories:
            row[cat] = proj.projected_totals.get(cat, 0)
        proj_data.append(row)

    proj_df = pd.DataFrame(proj_data)
    num_teams = len(proj_df)

    for cat in categories:
        ascending = cat in lower_is_better
        proj_df[f'{cat}_rank'] = proj_df[cat].rank(ascending=ascending, method='min')
        proj_df[f'{cat}_roto'] = num_teams - proj_df[f'{cat}_rank'] + 1

    roto_columns = [f'{cat}_roto' for cat in categories]
    proj_df['Total_Roto'] = proj_df[roto_columns].sum(axis=1)

    proj_df = proj_df.sort_values('Total_Roto', ascending=False).reset_index(drop=True)
    proj_df.index = proj_df.index + 1

    return proj_df


def plot_projected_categories(
    standings_df: pd.DataFrame,
    categories: Optional[List[str]] = None,
    figsize: Tuple[int, int] = (18, 14),
    highlight_teams: Optional[List[str]] = None,
) -> "plt.Figure":
    """
    Plot projected category values for all teams as a 3x3 horizontal bar chart.

    Each subplot shows one category with a bar per team, sorted by value.
    Teams have consistent colors across all subplots.

    Args:
        standings_df: DataFrame from calculate_projected_standings()
        categories: List of category column names (default: standard 9-cat)
        figsize: Figure size
        highlight_teams: Team names to render in black (e.g., the user's teams)

    Returns:
        matplotlib Figure
    """
    import matplotlib.pyplot as plt
    import matplotlib.cm as cm

    if categories is None:
        categories = [
            'points', 'rebounds', 'assists', 'steals', 'blocks',
            'three_pointers_made', 'fg_pct', 'ft_pct', 'turnovers'
        ]

    display_names = {
        'points': 'Points',
        'rebounds': 'Rebounds',
        'assists': 'Assists',
        'steals': 'Steals',
        'blocks': 'Blocks',
        'three_pointers_made': '3-Pointers Made',
        'fg_pct': 'FG%',
        'ft_pct': 'FT%',
        'turnovers': 'Turnovers',
    }

    lower_is_better = {'turnovers'}
    highlight_set = set(highlight_teams) if highlight_teams else set()

    # Assign consistent colors to teams (sorted by Total_Roto for legend order)
    teams = standings_df['Team'].tolist()
    cmap = cm.get_cmap('tab20', len(teams))
    team_colors = {}
    for i, team in enumerate(teams):
        team_colors[team] = 'black' if team in highlight_set else cmap(i)

    fig, axes = plt.subplots(3, 3, figsize=figsize)
    axes = axes.flatten()

    for idx, cat in enumerate(categories):
        ax = axes[idx]

        # Sort: ascending for turnovers (lower=better at top), descending for others
        ascending = cat in lower_is_better
        sorted_df = standings_df.sort_values(cat, ascending=not ascending)

        team_names = sorted_df['Team'].tolist()
        values = sorted_df[cat].tolist()
        colors = [team_colors[t] for t in team_names]

        bars = ax.barh(range(len(team_names)), values, color=colors)
        ax.set_yticks(range(len(team_names)))
        ax.set_yticklabels(team_names, fontsize=8)
        if highlight_set:
            for label in ax.get_yticklabels():
                if label.get_text() in highlight_set:
                    label.set_fontweight('bold')
        ax.set_title(display_names.get(cat, cat), fontsize=11, fontweight='bold')
        ax.invert_yaxis()

        # Scale x-axis to slightly below min / above max
        val_min, val_max = min(values), max(values)
        margin = (val_max - val_min) * 0.15 if val_max > val_min else abs(val_max) * 0.05
        ax.set_xlim(val_min - margin, val_max + margin)

        # Annotate bars with values
        for bar, val in zip(bars, values):
            fmt = f'{val:.3f}' if cat in ('fg_pct', 'ft_pct') else f'{val:,.0f}'
            ax.text(bar.get_width(), bar.get_y() + bar.get_height() / 2,
                    f' {fmt}', va='center', fontsize=7)

    fig.suptitle('Projected Category Values by Team', fontsize=14, fontweight='bold', y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.96])

    return fig
