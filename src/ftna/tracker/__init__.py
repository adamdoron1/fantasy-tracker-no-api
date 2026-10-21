"""Stats logic copied from other repos so this app stands alone.

From FantasyTracker (fantasy-basketball-tracker) at 9db3f72, 2026-04-03:
aggregation_rules, games_remaining, get_boxscore_data, injury_tracker,
nba_schedule, player_stats_aggregator, pricing, pricing_adapter,
rest_of_season_projector, schedule_planner, shared_data. LeagueData and
YAHOO_TO_STANDARD in league_data.py come from its yahoo_connection.py and
trade_ui.py.

From DraftUtils at 02f25b4, 2026-10-20: price_manager.

Only the imports were changed: pointed at these copies, unused ones removed. They are now this
app's own code; changes in the original repos don't reach them.
"""
