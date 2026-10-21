import numpy as np
import pandas as pd


def get_price(zvals: np.ndarray, priced_from: int, linear_from: int, nteams: int=12, budget: int=200,
              min_price: int=1) -> np.ndarray:

    num_min_price_players = priced_from - linear_from

    total_prices_linear = nteams * budget - num_min_price_players * min_price

    prices_ = np.zeros_like(zvals)

    argsorted = np.argsort(zvals)[::-1]

    sorted_z = zvals[argsorted]

    # When the projection has fewer players than `priced_from`/`linear_from`,
    # treat the missing ranks as -inf (nothing below them). This prices the
    # available players exactly as if the pool were padded up to `priced_from`
    # with min-price ($1) filler players.
    def _z_at(rank: int) -> float:
        return sorted_z[rank] if rank < len(sorted_z) else -np.inf

    priced_from_z = _z_at(priced_from)
    linear_from_z = _z_at(linear_from)

    min_price_cut = (zvals >= priced_from_z) & (zvals < linear_from_z)
    prices_[min_price_cut] = min_price

    linear_portion_cut = zvals >= linear_from_z

    sum_above_replacement = (zvals[linear_portion_cut] - linear_from_z).sum()

    M = sum_above_replacement / (total_prices_linear - linear_from)

    p = (zvals[linear_portion_cut] - linear_from_z) / M + min_price

    prices_[linear_portion_cut] = p

    return prices_


def get_stats_and_z_dfs(stats_table: pd.DataFrame) -> pd.DataFrame:
    adative_stats = ['p/g', '3/g', 'r/g', 'a/g', 's/g', 'b/g', 'to/g']
    perc_stat_pairs = [('fga/g', 'fg%'), ('fta/g', 'ft%')]

    z_scores = {'Name': stats_table['Name'].tolist()}

    for stat in adative_stats:
        try:
            stat_array = np.array(stats_table[stat])
            mn = np.mean(stat_array)
            std = np.std(stat_array)
            z = (stat_array - mn) / std
        except:
            print(stat)
            print(stat_array)
            raise

        if stat == 'to/g':
            z = -z

        z_scores[stat] = z

    for stat_pair in perc_stat_pairs:
        attempts, perc = stat_pair
        attempts_array = np.array(stats_table[attempts])
        perc_array = np.array(stats_table[perc])

        perc_mean = np.mean(perc_array)
        perc_diff = perc_array - perc_mean

        val = perc_diff * attempts_array

        mn = np.mean(val)
        std = np.std(val)
        z = (val - mn) / std

        z_scores[perc] = z

    z_df = pd.DataFrame(z_scores)
    return z_df


def get_total_z_dfs(stats_table: pd.DataFrame, total_games=82) -> pd.DataFrame:
    """
    Calculate total Z-scores by multiplying per-game z-scores by games played.
    
    Args:
        stats_table: DataFrame with player stats including games played ('g' column)
        
    Returns:
        DataFrame with total z-scores (per-game z-score * games played) for each category
    """
    # Get the base per-game z-scores
    z_df = get_stats_and_z_dfs(stats_table)
    
    stat_cols = [col for col in z_df.columns if col != 'Name']
    
    # Create total z-scores dataframe
    total_z_scores = {'Name': z_df['Name'].tolist()}
    
    for stat_col in stat_cols:
        total_z_list = []
        
        for i, player_name in enumerate(z_df['Name']):
            # Get player's per-game z-score in this category
            per_game_z = z_df.iloc[i][stat_col]
            
            # Get num games played from stats_table
            games_played = stats_table.iloc[i]['g']
            games_played = min(games_played, total_games)  # Cap at 82 games
            
            # Calculate total: per-game z-score * games played
            total_z = per_game_z * games_played
            total_z_list.append(total_z)
        
        total_z_scores[stat_col] = total_z_list
    
    total_z_df = pd.DataFrame(total_z_scores)
    return total_z_df


def get_season_total_z_dfs(stats_table: pd.DataFrame, total_games: int = 82) -> pd.DataFrame:
    """z-scores of season totals, with the games a player misses left empty.

    For a league that drafts once and never replaces anybody, what a player is
    worth is what he accumulates: 60 games of 20 points is 1200 points, and the
    22 games he does not play add nothing to your season.

    Each category is therefore totalled over projected games *first* and
    standardised afterwards. Doing it the other way round -- standardising
    per-game rates and multiplying by games, as ``get_total_z_dfs`` does -- is
    not the same thing and gets the sign wrong at the bottom of the pool: a
    below-average player has negative per-game z, so playing fewer games makes
    his number less negative and he is rewarded for being injured.

    Percentages keep the volume-weighted treatment the per-game frame uses --
    how far a player's rate sits from the pool's, times the attempts he takes --
    with the attempts counted over the season.
    """
    counting = ['p/g', '3/g', 'r/g', 'a/g', 's/g', 'b/g', 'to/g']
    perc_stat_pairs = [('fga/g', 'fg%'), ('fta/g', 'ft%')]

    n = len(stats_table)
    if 'g' in stats_table.columns:
        games = np.minimum(np.asarray(stats_table['g'], dtype=float), total_games)
        # A projection with no games for a player says nothing about him rather
        # than that he plays none; treat it as a full season. An explicit 0 is
        # not the same statement -- it says he is out, and in a totals league
        # that is the whole of his value -- so only the missing ones are filled.
        games = np.where(np.isfinite(games), np.maximum(games, 0.0), float(total_games))
    else:
        games = np.full(n, float(total_games))

    def standardise(values: np.ndarray) -> np.ndarray:
        std = values.std()
        return np.zeros_like(values) if std == 0 else (values - values.mean()) / std

    z_scores = {'Name': stats_table['Name'].tolist()}

    for stat in counting:
        totals = np.asarray(stats_table[stat], dtype=float) * games
        z = standardise(totals)
        if stat == 'to/g':
            z = -z
        z_scores[stat] = z

    for attempts, perc in perc_stat_pairs:
        total_attempts = np.asarray(stats_table[attempts], dtype=float) * games
        perc_array = np.asarray(stats_table[perc], dtype=float)
        z_scores[perc] = standardise((perc_array - perc_array.mean()) * total_attempts)

    return pd.DataFrame(z_scores)


def get_z_dfs_with_replacement(stats_table: pd.DataFrame, replacement_rank=120, total_games=82) -> pd.DataFrame:
    # Get the base z-scores
    z_df = get_stats_and_z_dfs(stats_table)

    stat_cols = [col for col in z_df.columns if col != 'Name']

    relevant_zs = np.array(z_df[stat_cols].sum(axis=1))
    replacement_z = np.sort(relevant_zs)[::-1][replacement_rank] / len(stat_cols)

    # Find replacement_rank value in each category

    # Create adjusted z-scores dataframe
    adjusted_z_scores = {'Name': z_df['Name'].tolist()}

    for stat_col in stat_cols:
        adjusted_z_list = []

        for i, player_name in enumerate(z_df['Name']):
            # Get player's current z-score in this category
            player_z = z_df.iloc[i][stat_col]

            # Get num games played from stats_table
            games_played = stats_table.iloc[i]['g']
            games_played = min(games_played, total_games)  # Cap at 82 games

            # Calculate games-adjusted z-score
            games_remaining = total_games - games_played

            # Weighted average: (actual_production * games_played + replacement_production * games_remaining) / 82
            adjusted_z = (player_z * games_played + replacement_z * games_remaining) / total_games

            adjusted_z_list.append(adjusted_z)

        adjusted_z_scores[stat_col] = adjusted_z_list

    z_df = pd.DataFrame(adjusted_z_scores)
    return z_df


def get_punt_weights(z_df: pd.DataFrame, correlation_matrix: pd.DataFrame,
                     punt_categories: list, max_overweight: float = 0.5) -> dict:
    """Per-category weights used to combine z-scores under a punt.

    Punted categories get no weight at all. Each surviving category is
    overweighted in proportion to how correlated it is with what was punted --
    a category that tends to come with the punted one is a cheaper way to keep
    winning it -- then the weights are normalised to sum to 1.

    Split out of get_correlation_weighted_z_scores so the weights can be
    displayed without reimplementing them; the two can never disagree.

    Returns:
        {category: weight}, covering only the categories that carry weight.
    """
    all_cats = [col for col in z_df.columns if col != 'Name']
    non_punt_cats = [cat for cat in all_cats if cat not in punt_categories]

    if len(punt_categories) == 0:
        # No punting - equal weights
        return {cat: 1 / len(all_cats) for cat in all_cats}

    # Calculate correlation-based weights
    weights = {}
    for non_punt_cat in non_punt_cats:
        # Calculate average correlation with all punted categories
        correlations_with_punts = []
        for punt_cat in punt_categories:
            corr = correlation_matrix.loc[non_punt_cat, punt_cat]
            correlations_with_punts.append(corr)

        # Use average correlation if multiple punt categories
        avg_correlation = np.mean(correlations_with_punts)

        # Calculate weight: (1 + correlation * max_overweight) / num_non_punt_categories
        raw_weight = (1 + avg_correlation * max_overweight) / len(non_punt_cats)
        weights[non_punt_cat] = raw_weight

    # Normalize weights to sum to 1
    total_weight = sum(weights.values())
    return {cat: weight / total_weight for cat, weight in weights.items()}


def get_correlation_weighted_z_scores(z_df: pd.DataFrame, correlation_matrix: pd.DataFrame,
                                      punt_categories: list, max_overweight: float = 0.5) -> np.ndarray:
    """
    Calculate correlation-weighted Z-scores for punting strategies.

    Args:
        z_df: DataFrame with Z-scores
        correlation_matrix: 9x9 correlation matrix between stats
        punt_categories: List of categories to punt
        max_overweight: Maximum overweighting factor (0-1)

    Returns:
        Array of weighted Z-score sums for each player
    """
    weights = get_punt_weights(z_df, correlation_matrix, punt_categories, max_overweight)

    # Calculate weighted Z-scores for each player
    weighted_z_scores = np.zeros(len(z_df))

    for cat, weight in weights.items():
        weighted_z_scores += z_df[cat].values * weight

    return weighted_z_scores


# Example usage function to integrate with your punt tool
def get_punt_weighted_prices(z_df: pd.DataFrame, correlation_matrix: pd.DataFrame,
                             punt_categories: list, max_overweight: float = 0.5,
                             price_from: int = 156, linear_from: int = 120,
                             n_teams: int = 12, budget: int = 200, min_price: int = 1) -> np.ndarray:
    """
    Get prices using correlation-weighted punting strategy.
    """
    weighted_z_scores = get_correlation_weighted_z_scores(z_df, correlation_matrix,
                                                          punt_categories, max_overweight)

    prices = get_price(weighted_z_scores, price_from, linear_from, n_teams, budget, min_price)

    return prices


def get_adaptive_price(zvals: np.ndarray, taken_players_dict: dict, player_names: list, 
                      priced_from: int, linear_from: int, nteams: int=12, budget: int=200,
                      min_price: int=1) -> np.ndarray:
    """
    Calculate adaptive pricing that accounts for already drafted players and spent budget.
    
    Args:
        zvals: Z-score values for all players
        taken_players_dict: Dict mapping player names to prices paid
        player_names: List of player names corresponding to zvals
        priced_from: Total players to price (teams * rounds)
        linear_from: Players in linear pricing portion (teams * rounds)
        nteams: Number of teams
        budget: Budget per team
        min_price: Minimum price per player
    
    Returns:
        Array of adaptive prices accounting for taken players and spent budget
    """
    # Convert to numpy arrays for easier manipulation
    zvals = np.array(zvals)
    player_names = np.array(player_names)
    
    # Create mask for available (not taken) players
    available_mask = np.array([name not in taken_players_dict for name in player_names])
    
    # Filter to only available players for pricing calculations
    available_zvals = zvals[available_mask]
    available_names = player_names[available_mask]
    
    if len(available_zvals) == 0:
        # All players taken, return zeros
        return np.zeros_like(zvals)
    
    # Calculate budget adjustments based on taken players
    total_spent = sum(taken_players_dict.values())
    total_budget = nteams * budget
    remaining_budget = total_budget - total_spent
    
    # Count taken players by price category
    num_taken_min_price = 0
    num_taken_above_min = 0
    
    for player_name, price_paid in taken_players_dict.items():
        if price_paid <= min_price:
            num_taken_min_price += 1
        else:
            num_taken_above_min += 1
    
    # Adjust the pricing parameters based on taken players
    remaining_priced_from = priced_from - len(taken_players_dict)
    remaining_linear_from = linear_from - num_taken_above_min
    
    # Ensure we don't go below zero
    remaining_priced_from = max(0, remaining_priced_from)
    remaining_linear_from = max(0, remaining_linear_from)
    
    # Calculate adjusted pricing for remaining players
    if remaining_priced_from <= 0 or remaining_linear_from <= 0:
        # No more players to price linearly, give everyone min price
        prices = np.full_like(zvals, min_price, dtype=float)
        prices[~available_mask] = 0  # Set taken players to 0
        return prices
    
    # Adjust budget parameters
    num_min_price_players = remaining_priced_from - remaining_linear_from
    total_prices_linear = remaining_budget - num_min_price_players * min_price
    
    # Sort available players by z-score
    available_argsorted = np.argsort(available_zvals)[::-1]
    available_sorted_z = available_zvals[available_argsorted]
    
    # Initialize prices array
    prices = np.zeros_like(zvals, dtype=float)
    
    # Set minimum prices for players ranked beyond linear_from among available players
    if len(available_sorted_z) > remaining_linear_from:
        min_price_threshold = available_sorted_z[remaining_linear_from]
        available_min_price_mask = (available_zvals >= min_price_threshold) & (available_zvals < available_sorted_z[min(remaining_linear_from, len(available_sorted_z)-1)] if remaining_linear_from < len(available_sorted_z) else np.inf)
        
        # Apply min price to original array
        for i, available in enumerate(available_mask):
            if available:
                available_idx = np.sum(available_mask[:i])
                if available_idx < len(available_min_price_mask) and available_min_price_mask[available_idx]:
                    prices[i] = min_price
    
    # Linear pricing for top available players
    if remaining_linear_from > 0 and len(available_sorted_z) >= remaining_linear_from:
        linear_threshold = available_sorted_z[min(remaining_linear_from-1, len(available_sorted_z)-1)]
        available_linear_mask = available_zvals >= linear_threshold
        
        if np.any(available_linear_mask):
            sum_above_replacement = (available_zvals[available_linear_mask] - linear_threshold).sum()
            
            if sum_above_replacement > 0 and total_prices_linear > remaining_linear_from:
                M = sum_above_replacement / (total_prices_linear - remaining_linear_from)
                linear_prices = (available_zvals[available_linear_mask] - linear_threshold) / M + min_price
                
                # Apply linear prices to original array
                for i, available in enumerate(available_mask):
                    if available:
                        available_idx = np.sum(available_mask[:i])
                        if available_idx < len(available_linear_mask) and available_linear_mask[available_idx]:
                            linear_idx = np.sum(available_linear_mask[:available_idx])
                            if linear_idx < len(linear_prices):
                                prices[i] = linear_prices[linear_idx]
    
    return prices


def get_adaptive_punt_weighted_prices(z_df: pd.DataFrame, correlation_matrix: pd.DataFrame,
                                     punt_categories: list, taken_players_dict: dict,
                                     max_overweight: float = 0.5, price_from: int = 156, 
                                     linear_from: int = 120, n_teams: int = 12, 
                                     budget: int = 200, min_price: int = 1) -> np.ndarray:
    """
    Get adaptive prices using correlation-weighted punting strategy that accounts for taken players.
    """
    # Get correlation-weighted z-scores
    weighted_z_scores = get_correlation_weighted_z_scores(z_df, correlation_matrix,
                                                          punt_categories, max_overweight)
    
    # Get player names from z_df
    player_names = z_df['Name'].tolist()
    
    # Use adaptive pricing function
    prices = get_adaptive_price(weighted_z_scores, taken_players_dict, player_names,
                               price_from, linear_from, n_teams, budget, min_price)
    
    return prices


def get_stat_correlation_matrix(z_df: pd.DataFrame) -> pd.DataFrame:
    # Get all stat columns (excluding 'Name')
    stat_cols = [col for col in z_df.columns if col != 'Name']

    # Calculate correlation matrix
    correlation_matrix = z_df[stat_cols].corr()

    return correlation_matrix


if __name__ == '__main__':
    pass

