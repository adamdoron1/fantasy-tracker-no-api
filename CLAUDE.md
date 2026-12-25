# CLAUDE.md

Fantasy basketball tracker that reads Yahoo league pages through a Chrome
extension (the Yahoo API is closed). See README.md for the flow.

- Python: `uv sync`; `uv run ftna-start` runs backend (port 8300, auto-reload) + Vite (port 5300),
  both on the LAN for the phone; `uv run ftna` is the backend alone. Package in `src/ftna/`.
- Tests: `uv run pytest` (`tests/`). conftest points FTNA_DATA_DIR at an empty temp folder per test, blocks the network
  and resets in-memory state; Yahoo pages in `tests/fixtures/` are hand-made (fake league/team names, never copy
  `data/`). `test_real_pages.py` checks the parsers against the developer's own `data/raw/` and skips without it.
  Known bugs are kept as `xfail(strict=True)` tests: fixing one makes it fail until the marker is removed.
- Frontend: vanilla JS Vite app in `frontend/` (`npm run dev`, proxies `/api` to FTNA_PORT).
  `public/` holds the home-screen manifest and icons. The backend serves the built `frontend/dist` (`main._AppFiles`): `Cache-Control: no-cache` on all but the hashed `assets/`.
- Extension: `extension/` (MV3). The worker fetches Yahoo pages; the backend decides which (`crawl.py`).
  Refreshes use 3 download slots (`/api/crawl/next` for an idle slot; `_take` waits while pages are out and
  none queued); Yahoo pushback sets `status.slow`: one page at a time, long pauses, the page retried once.
- Stats logic lives in `src/ftna/tracker/`, copied from fantasy-basketball-tracker and
  DraftUtils (`price_manager.py`); the repo depends on neither. `scraped_league.py`
  mimics the `yahoo_fantasy_api` League methods that code calls.
- `stats_source.py` gives every feature its per-game player stats: the projection CSV before
  box scores, then season averages blended with projections by W (`data/settings.json`); players in
  `data/player_weights.json` (Player weights tab) get their own W everywhere (on the Pricing tab only with "Use player weights and
  projection" ticked, which also shows Blend $; Actual $ never uses them). It also creates an empty `boxscores` table, since tracker
  queries fail if the table is missing.
- `names.py` translates Yahoo roster names to the stats' spelling (suffixes, "N. Surname")
  wherever rosters are read; Yahoo's spelling is kept as `yahoo_name`.
- Prices: z-scores are measured against the top nteams x `ROSTER_SIZE` (13) players, percentages weighted by attempts
  (matches BasketballMonster's player rankings). "Blend $" = the Pricing tab's price (projection blend); "Actual $"
  (`services.season_prices`) = the same pipeline on season stats only, extended below $1 (`_extended`), so with
  Projection = 0 and no player weights the top 120 are identical.
- Pricing tab Filters panel (collapsible; every filter remembered in localStorage `ftna.pricing*`): stats span
  (full season / past week / 2 weeks / month / last N games / date range) and "only games with X+ minutes" go to
  `/api/pricing` as `span` → `stats_source.span_stats` (box scores are stored per game in DuckDB `boxscores` and
  averaged on the fly). Both Blend $ and Actual $ use it; other tabs always use the full season.
- Pricing "$ per category" (`d_<cat>` in `services.pricing`): (z x $ per z + the category's share of the price line's
  constant `base_dollars`) x its weight, so a player's categories add up to his price (Price column; below $1 to his
  price on the same line, i.e. Actual $ there).
- Pricing "Use per team percentage contribution values" (`ftna.pricingTeamPct`, team picker per league `ftna.pricingTeamPctTeam.<league>`,
  default my team; `team_pct` / `team_pct_team` in `/api/pricing`, `services._team_pct`, ⓘ explains it): FG% / FT% z for one fantasy team's
  volume, impact = attempts x (pct - the pool's pct) x (league mean attempts per GP / the team's), on the pool's own z line (`_z_line`; the
  team's own pct is shown but not used); attempts per GP from its season team log (`stattracker.latest_logs`: the latest day with every team's log; none = error, roto only).
  Adds Team $ (the normal price + slope x the weighted z change; at $1 or less on the extended line) and "vs normal"; other tabs never use it.
- Pricing "Advanced stats" box (`ftna.pricingAdvanced`; `advanced.py`, `POST /api/advanced {span}`): deflections, contested shots
  (NBA.com hustle stats), rim contests (`LeagueDashPtStats` Defense `DEF_RIM_FGA`), potential assists (Passing) per game, with the
  span's dates as NBA.com's DateFrom/DateTo; "last N games" and a minutes cutoff are refused (NBA.com can't filter so). Cached 3 h;
  matched to rows by name without accents; shown and filterable, never priced.
- Punts (Pricing, Punt $, punt fit, Team $...: `pricing.price_players_with_punt_iterative`) never change a player's category z:
  the pool is the unpunted one (top N by the plain total, like BasketballMonster); only the total (punted categories
  out, correlation weights) and so the price follow the punt.
- A player's or team's overall z is shown everywhere as mean z (the mean of the 9 categories' z, never their sum): Pricing,
  Set lineups, Pickups, Team z, the game log, Price math (its $ per unit is per unit of mean z). Internally sums are still used
  where only order matters (planning, pools).
- Team z tab: mean z per category per roster, plain (every player alike, default) or weighted by games (toggle, `ftna.teamzMean`).
- Standings: clicking a team name opens its roster's prices (`/api/league/{id}/team-prices`, `services.team_prices`:
  Actual $, and Punt $ = Actual $ under my punt for my team). Pricing Filters: "Teams" picks fantasy teams (and/or Free agent),
  client-side on Owner, remembered per league (`ftna.pricingTeams.<league>`).
  "Show only players with" rows (client-side, `ftna.pricingCatFilters`): any category's stat or z, a/to, Actual $/Blend $,
  Mean z, games, minutes ≥ / ≤ a value, all must hold; they only hide rows (prices still use everyone). The a/to column
  (assists per turnover, 0 with no turnovers) is display/filter only, never priced.
- Trade page "Punt fit" (`services.punt_fit`, `/api/league/{id}/punt-fit?gap_sd=&low_z=`): a team punts a category when it's
  last per game in the standings by >= gap_sd std of the other teams (TO: most), or its roster's plain mean z there (Team z) is
  <= low_z (H2H / no GP: only this rule). Players priced under the team's punts (`cached_lineup_prices(actual=True)`): no gain = doesn't fit.
  Punts set by hand win over the rules (`services.set_punts`): mine = Set lineups' punt (`punts.json`; none = rules decide), others
  from the Trade page's "Each team's punts" (`data/team_punts.json`, `store.set_team_punts`, `POST /api/league/{id}/team-punts
  {team_id, categories}`: None = rules, [] = punts nothing). They also give Standings' Punt $ column and the team breakdown's Punt $.
- Set lineups shows each player's Actual $ (`lineup_prices(actual=True)`; Standings' Roster $ still uses Blend $) next to z (extended on the same line below the top 120, so it goes negative), and a punt price for the categories ticked per league (`data/punts.json`, `services.lineup_prices`).
  The plan ranks who plays when slots run out by that Punt $ (no punt: Actual $; no prices: total z) via `value` in
  `balance.plan` (`RESERVE_Z` is in dollars too). The Plan column is a slot picker: a pick is kept for that day only
  (`data/lineup_overrides.json`, `store.set_lineup_override`, `POST /api/league/{id}/lineup-override {date, player_id, slot}`;
  `pin` in `balance.plan`: placed and fixed like a locked player, everyone else planned around him; not a slot Yahoo offers,
  locked, or no room left = dropped with a warning). Its "any open spot" choice (`services.set_lineup_override` with "ANY")
  adds a watcher with trigger `always` (`watch.ALWAYS`: its only condition, slot ANY, nothing downloaded; holds at every
  check, so every 3 min it tries `place_player`, `no_spot` = back to watching, until his game; finding him active already,
  `wait_if_active` makes that a `no_spot` too). The plan holds such a player on BN like other watcher players; a spot left
  over (`_plan_keeping_spots`) he simply takes; only `placed`/`done` count as moved in. Several of them follow the green
  rows' watcher priority (↑↓).
  Any new pick removes the player's earlier one.
- Set lineups "Roster if starting" (`data/roster_if_starting.json`, per league, kept every day): with a game, he's
  given an active spot he's eligible for if one is left over (see below), which is then left empty while he waits on BN;
  each plan (`/api/balance`, today or later) keeps auto watchers (`auto: "ris"`, `watch.sync_auto`, built by
  `services._ris_watchers`): one moves him into that spot once he's in a verified starting lineup, the other benches
  him if the verified lineup doesn't have him (also after he was moved in; then he stays on BN that day).
  Without a game he stays on BN like do-not-roster.
  The table shows each watched player in red where he stays and in green where the watcher would put him.
- Set lineups "Custom watcher" column: "one-time" opens the Watchers tab's box (`frontend/src/watchform.js`, shared with
  `views/watchers.js`) with that player in "move", for the plan's day; unticking removes his non-auto watchers that day.
  "permanent" (`watch.add_permanent`, `data/permanent_watchers.json`, one per player per league, `/api/league/{id}/permanent-watchers`)
  is remade every day his team plays by `watch.sync_permanent` in `balance_plans` (watcher field `permanent` = template id, once
  a day, kept whatever happens to it). Refused unless every condition is about a player of his own NBA team (`watch.player_teams()`
  wins over the team picked) and the spot is ANY or BN; a day where a condition's player has since left his team is skipped with a warning.
  "edit" (next to a ticked box; "view" once a one-time one acted) opens the same box filled in: a one-time watcher is saved
  with `replaces` (`watch.add`: only while it's watching; left out of the clash checks, keeps its priority), a permanent one
  over its template (`add_permanent` keeps the id, so a day whose watcher already acted gets no second one).
  The plan holds a player some watcher (not ris) is still waiting to move in on BN (`services._held_for_watchers`), with an active
  spot kept empty as for roster-if-starting unless the watcher benches a chosen player; the day's permanent watchers are made first.
  Kept spots come only from what's left (`services._plan_keeping_spots`): everyone without a watcher is planned first, then each
  waiting player in watcher priority (`_watcher_order`, the Watchers tab's ↑↓) gets a spot if nobody planned loses his; the rest
  wait on BN with a warning (a ris one gets an ANY "starts" watcher; `sync_auto` replaces a changed ris watcher keeping its priority).
  At run time a watcher that fits nowhere else benches a lower-priority watcher's player (`bumpable` → `place_player`, lowest
  priority first; never to keep room for others); one moved in and benched again stays on BN in the plan.
  Set lineups' green rows show those watchers' priority with ↑↓ (`/api/watchers/{id}/reorder` with `among`: past the next
  watcher moving a player in, over bench ones); the Game column shows each player's tip-off (`tipoff`, ESPN, the viewer's time).
  Rows the plan puts in an active spot get a green background (`plan-active`); each active spot it leaves open
  (from `slots` counts) shows as an "empty" row at the end of that position (`planRows`).
  Yahoo's status never keeps a player with a game out of the plan (`balance.plan` has no "out"; Out players sometimes
  play): an Out one is planned like anyone, his mark shown in red next to his game (`.status-out`); benching him is left
  to a watcher or the user, and auto-bench leaves him alone (he was already Out).
  The tab's date follows today (New York) unless one is picked; a picked day that has ended goes back to today (Yahoo has
  no lineup form for a past day: the read then fails with "<date> is over").
  The Lineup tab has no max width (`wide` in main.js VIEWS → `main.wide`); its plan table (`.plan-table`) wraps headers,
  the watcher checkboxes, conditions (`.cell-note` under the name) and ease badges so it fits ~1280px without side scrolling.
- Lineup changes: `crawl.py` lineup jobs (read → POST editroster → verify) carry their own moves
  and record a result per league; `balance.py` plans a day's lineup from Max Games + who plays.
- Lineup watchers (`watch.py`, Watchers tab, `data/watchers.json`): the extension polls `/api/watch/poll` every
  30 s (chrome.alarms) to download a Yahoo Players search per check and to run triggered changes, which go
  through the crawl as a lineup job with `watch` (moves worked out from the lineup as read: `crawl.watch_moves`).
  Game start times come from ESPN's scoreboard. More conditions ("+ and…"): `also: [{trigger_name, trigger_team,
  trigger}]`; the watcher's own trigger fields are condition 0, each condition keeps its own `met`/`last_status`/fetch
  state (Yahoo pages fetched as `<id>+<i>`), and it triggers only when the latest check of every condition holds.
  Safety rules (`watch.check`, run before adding): a watcher acts until the earlier of its player's and the
  benched player's game (`deadline`); watchers of one lineup that clash (`watch._clash`: same spot, or same player
  to different places) get a `priority`; at run time a lower one never moves what a higher one placed (`protected`),
  a higher one may bench what a lower one placed (`may_bench`), and a lower one after a higher one is `skipped`.
  Target spot "ANY" (any open spot), and the fallback when a chosen spot was filled since: `crawl.place_player`, a
  small exact assignment (bitmask DP; `crawl.NoSpot` when nothing fits, recorded as result `no_spot`: the watcher goes
  back to watching and tries again once its conditions hold at a later check, until its deadline) over the unlocked active spots: players with a game keep an active spot (may
  move), players without one may be benched, fewest changes win; other pending ANY watchers' players (`reserve`, by
  priority) get room kept where possible. ANY watchers never clash over a spot.
  "Or": each extra condition has `join` ("and" / "or", default "and"); "and" binds tighter (`watch.groups`: the conditions split at
  each "or"); it triggers once one group holds in full. In `check`, a lineup condition that can never hold in time is an error only
  if every group has one (else a warning). ⓘ: `watch._scenarios` explains each case in words; `/api/watchers` (`watch.listing`)
  and `check` return them as `scenarios` (forms: `watchform.explainButton`).
  Kept conditions: a watcher moving a player in (not BN, not ris) goes to `placed` after its change, still checked until its
  deadline (then `done`; `PLACED` = both count as moved in for priorities); if no group holds any more (`_react` →
  `_undo_if_unmet`) it's triggered with `undo`: the lineup job benches him (`watch_moves` with `restore_id` puts the player he
  replaced back) and it goes back to watching.
  Archive: a watcher that ends (`watch.FINAL`: done/failed/skipped/expired; `_finish` stamps `ended`) shows in the tab's
  Archive table and `_tick` removes it `ARCHIVE_H` (24) hours later (`_purge_archive`; ended ones without a stamp get one then).
  Yahoo status triggers (`watch.TRIGGERS`): `out`, `out_or_gtd`, and `not_out` (in `NEGATED`: holds when his mark is not an
  out one, so healthy / GTD / Q / D; `watch.status_met`).
  Starting-lineup triggers (`starts` / `not_starting`) read basketballmonster.com/nbalineups.aspx from the backend
  (`watch.parse_bbm_lineups`; a cell with class "verified" = confirmed lineup) and fire only on a verified one.
  Auto-bench (same tab, `data/autobench.json`, all leagues): the poll also hands out each league's team page;
  starters whose status turns Out between two checks (game not started) go to BN (`crawl.bench_out_moves`).
  With a league's IL swap on (`il_pick[league]` in autobench.json: `{"player_id": ""}` = any healthy IL player, or one; none = off; `/api/autobench/il-pick`): the same run goes on in steps, each POSTed and verified before
  the next is worked out from Yahoo's confirmed lineup (`Crawl._il_step`, the watch dict carries `step`/`placing`/`notes`):
  1. bench; 2. `crawl.il_swap_moves`: the Out player into the IL/IL+ spot of a player there who isn't Out and has a game
  still to start, who goes to BN (Yahoo only accepts the swap when the one leaving IL goes somewhere he's allowed);
  3. `place_player` for each who left IL (NoSpot: he stays on BN). With the swap on, a BN player turning Out triggers too
  when such a swap is possible. With one player picked the watch dict gets `il_back`/`il_back_name`; the list offered is
  `watch._il_players` (latest lineup read, else the league's roster). The old all-leagues `il_swap` switch is migrated on load.
  Checks never end a league's day early (a lineup set later can put a player with a game in): they run from
  `AB_HOURS_BEFORE` before the first game until the day's last game starts (`_ab_window`).
- Rest-of-season projections (Projections tab, trade / pickup before-after, trade ideas: `services._project`): each team
  fills its games best player first by total z; a team with punts set (`set_punts`: mine from Set lineups, others from the
  Trade page) ranks by z without the punted categories (`rest_of_season_projector.punt_z_lookup`, cached as `_punt_z`).
- Desired games (`services.games_pace`, roto only): game cap (Max Games Played x active spots: 820, FYT Keepers 750) x the
  share of the NBA's team-games (`nba_schedule`) from the league's "Start Scoring on" to "End Scoring on" (settings, no year:
  `_scoring_day`) played before the current NBA day (turns 3am ET). Standings: GP shows (+/- vs desired) green/red, as of the
  standings read (`pace`, `pace_error`); Set lineups: "Games played N (+/-) · desired by now" (played = Maximum Games table total).
- Trends tab: each standings read saves a daily snapshot (`store.save_standings_snapshot`,
  `data/standings_history/<league>.json`; per day the last read before noon ET wins). Roto leagues only.
  "Fill days from Yahoo" (Trends tab) rebuilds missing days from Yahoo's standings chart (`viewstandingschart`:
  the page holds total points per day; `?mode=p|s&stat=<id>&period=S` with header `Ajax-Request: true` answers
  `{content}` per category, points or stat values; no GP): crawl `chart` jobs, `store.save_backfill`
  (`"backfill": true`, never over a real snapshot). Chart date D = snapshot day D+1. GP comes from `day_games` jobs (a
  team's past-day page: active slots with MIN > 0, `yp.parse_day_games`; cached in `data/day_games/`), counted back from
  the first real snapshot after the filled days (`Crawl._backfill_gp`). Days still without GP use Yahoo's points.
- Rare free agents tab (`services.availability`, `/api/availability`, `views/availability.js`, all leagues): players rostered
  in some leagues and free in others, ranked by leagues rostered, then Actual $. A league counts only when every team's
  roster is current (all `num_teams` read on one day, `team.read_at`); H2H refreshes now read every team too.
- Price trends tab (`services.price_trends`, `/api/price-trends`, `views/pricetrends.js`): every player's Actual $ after each
  game day (`season_prices` with span range ending that day; days too early to price stay null), cached until the box
  scores change. SVG line chart: pick players / a fantasy or NBA team's players (max 16: the 8 `--team-N` hues, then
  dashed), a point per day, 880px tall, crosshair + tooltip for all lines, legend click hides, hover highlights; zoom: drag a box
  (sideways = days, taller = dollars too), zoom in/out, ◀ ▶ pan, Reset, presets; picks in localStorage `ftna.trendPicks`.
  "Only games from … to …" (`ftna.trendSpan`, `start`/`end` in the request): only the game days between them, each priced on the
  games from `start` to that day alone, so the last day equals the Pricing tab's Actual $ for that date range.
  Game log under the table (click a player row; `/api/game-log`, `services.game_log`, last pick in `ftna.trendLog`): each game's
  z per category and $ = that game's stats through Actual $'s own lines (`_game_scale`: every category's z is linear in the
  stats, coefficients fitted exactly from the season's z-scores; $ on `_price_line`), so a player's games average to his Actual $.
- Ease tab (`services.ease`, `POST /api/ease`, `views/ease.js`, under "Less interesting features"; like BasketballMonster's
  ease rankings): pool = top N by Actual $ (default league teams x 13), optionally one position (`_positions`: Yahoo eligibility
  from saved rosters, else the projection CSV's Pos). Per pool player and opponent: (his mean stats vs that team - his season mean)
  through `_game_scale`'s lines (no constant; FT% left out); a team's number = plain mean over the players who faced it, Value = mean
  of the categories; % columns = their summed stat vs the team / summed season means - 1. The span and venue (opponent at home / away) pick the games vs each team (the
  season mean stays full season). Conditions {name, played}: games against that player's team (his stints, `_played_filter`) kept
  only when he did / didn't play. Opponents come from `stats_source.matchups()` (team/oponent of each box score row).
  Clicking a team row opens its breakdown (`team` in the body → `detail`, `services._ease_detail`): each pool player who faced it
  with a centred bar (his mean z vs his usual there, Value or one category: `ftna.easeDetailStat`; the team's number is their
  plain mean), and clicking a player opens his games right under his row (`table` option `expand`): the stat, his usual in grey, the cell tinted by the z difference.
  "Highlight teams" (client-side, `ftna.easeHighlight`): picked teams' rows bold, kept across filter changes.
  Set lineups' Game column shows the opponent's full-season Ease rank (1 = easiest of 30) overall and for the player's own
  positions (`services._lineup_ease`, `ease_ranks` cached per league/position until the box scores change; `position` may be "PG/SG").
- Price math tab (`services.price_math`, `/api/price-math`, `views/pricemath.js`, under "Less interesting features"): Actual $'s
  pool (top nteams x 13 by total z) mean and std per category, read back from `_game_scale`'s exact lines (coefficient = 1/std;
  percentages: pool % and impact std), a game of zeros (each line's constant; 0/0 = pool %, so FG%/FT% z = 0), the pool's z correlation matrix, and the z / $ one event adds to a game's line
  (its own category alone, and with what comes along: a made 3 = 3 PTS + 3PM + made FG).
- Stats tracker tab (`stattracker.py`, `/api/league/{id}/stattracker`, the selected roto league): live standings =
  each team's season totals from its team log (`/teamlog` Totals row, `yp.parse_teamlog`: the standings' numbers with
  makes/attempts), read before the first tip-off (by the league refresh after the standings, crawl `teamlog`
  jobs, or the tab's updates; `data/stattracker_base/<league>.json` keeps a week of `logs`, `lines`, `starts` per day).
  Yahoo counts a night's games only ~4:30am ET, so each log is checked (`_starts`) against last night's line (its team
  page `team?date=<yesterday>`, read the next day) and yesterday's start (the tracker's own, else yesterday's standings
  snapshot GP): GP = start + last night → the log is the start; GP = start → log + last night's line (log re-read every
  `LOG_RETRY_S` until Yahoo catches up); no log today → yesterday's start + last night (no start saved for yesterday, e.g. the tab
  unused on a day without games before Christmas' noon tip-off: `_starts` works yesterday's out first, up to `CHAIN_DAYS` back,
  and `_lines_wanted` asks for the older nights' team pages that needs); anything else → an error
  + a past day's team page whose active players have a final score but no line ("-") without an Out mark isn't
  filled in yet (`stattracker._not_filled_in`; Yahoo sent one hours after the games): not saved, asked for again
  + the NBA Cup Championship (ESPN type "CC", alone on its day: `stattracker._uncounted`) isn't in Yahoo's season stats though its
  team pages show it: that night adds nothing to the next start, and on its day the tab adds nothing (a note says why)
  + each team's line today from its team
  page (`team?date=<day>`, `yp.parse_team_day`: Yahoo's "Starting Lineup Totals" row; GP = active-spot players whose line
  isn't all zeros, today each as the share of his game played (`game_shares`: ESPN's clock a minute old at most, minutes gone / 48,
  OT or over = 1; `_live_gp` at each `tables` call; past days' lines stay whole games)). No estimates: without every team's pre-game log the tab shows an error, no table. Pages go through the extension (app page port `fetch`, 3 at a time with
  the crawl's pauses, or the 30 s poll; Yahoo sometimes cuts a page off with HTTP 200: no `</html>` = retried once, then
  reported; ids `st-<league>-<team|log<team>|y<day>_<team>>` via `/api/watch/page`). The day turns at 3am ET. Tables: totals, per
  game, and per-game roto points gained/lost per category since the start of the day. Auto update every minute.
- Player photos: `headshots.py` (`/api/headshot?name=`) maps a name to its NBA.com id (box scores, then nba_api's
  static list) and caches NBA.com's PNG in `data/headshots/`; table columns with `player: true` show it (`dom.withFace`). NBA team logos the same way: `/api/team-logo?team=GSW`
  (`headshots.team_logo`, NBA.com SVG by the nba_api team id, cached in `data/logos/`; `dom.withLogo`, used on the Ease tab).
- Windows package: `uv run ftna-package` (`package.py`) → `dist/FantasyTracker-Windows.zip`; scripts in `windows/`
  (PowerShell 5.1: keep them ASCII; the packager converts them to CRLF). The package listens on the local network (`start.ps1`:
  `FTNA_HOST=0.0.0.0`, prints the LAN addresses for the phone). Bump `extension/manifest.json`'s version when
  `extension/` changes: the app compares it with the extension's hello (`/api/meta`) and asks for a reload.
- Parser fixes: look at `data/raw/*.html` and adjust `yahoo_pages.py`.
- pandas is pinned to 2.x and nba_api to 1.11.4, as in the original tracker.
- DuckDB 2: `register()`/`unregister()` fail while a query result on the same connection is only
  partly read (e.g. after `.fetchone()`); read such results to the end with `.fetchall()`.
