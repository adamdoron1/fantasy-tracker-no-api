# CLAUDE.md

Fantasy basketball tracker that reads Yahoo league pages through a Chrome
extension (the Yahoo API is closed). See README.md for the flow.

- Python: `uv sync`; `uv run ftna-start` runs backend (port 8300, auto-reload) + Vite (port 5300),
  both on the LAN for the phone; `uv run ftna` is the backend alone. Package in `src/ftna/`.
- Frontend: vanilla JS Vite app in `frontend/` (`npm run dev`, proxies `/api` to FTNA_PORT).
  `public/` holds the home-screen manifest and icons.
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
- Standings: clicking a team name opens its roster's prices (`/api/league/{id}/team-prices`, `services.team_prices`:
  Actual $, and Punt $ = Actual $ under my punt for my team). Pricing Filters: "Teams" picks fantasy teams (and/or Free agent),
  client-side on Owner, remembered per league (`ftna.pricingTeams.<league>`).
- Set lineups shows each player's Actual $ (`lineup_prices(actual=True)`; Standings' Roster $ still uses Blend $) next to z (extended on the same line below the top 120, so it goes negative), and a punt price for the categories ticked per league (`data/punts.json`, `services.lineup_prices`).
- Set lineups "Roster if starting" (`data/roster_if_starting.json`, per league, kept every day): with a game, he's
  planned first (z + `RESERVE_Z`) into an active spot he's eligible for, which is then left empty while he waits on BN;
  each plan (`/api/balance`, today or later) keeps auto watchers (`auto: "ris"`, `watch.sync_auto`, built by
  `services._ris_watchers`): one moves him into that spot once he's in a verified starting lineup, the other benches
  him if the verified lineup doesn't have him (also after he was moved in; then he stays on BN that day).
  Without a game he stays on BN like do-not-roster.
  The table shows each watched player in red where he stays and in green where the watcher would put him.
- Lineup changes: `crawl.py` lineup jobs (read → POST editroster → verify) carry their own moves
  and record a result per league; `balance.py` plans a day's lineup from Max Games + who plays.
- Lineup watchers (`watch.py`, Watchers tab, `data/watchers.json`): the extension polls `/api/watch/poll` every
  30 s (chrome.alarms) to download a Yahoo Players search per check and to run triggered changes, which go
  through the crawl as a lineup job with `watch` (moves worked out from the lineup as read: `crawl.watch_moves`).
  Game start times come from ESPN's scoreboard.
  Safety rules (`watch.check`, run before adding): a watcher acts until the earlier of its player's and the
  benched player's game (`deadline`); watchers of one lineup that clash (`watch._clash`: same spot, or same player
  to different places) get a `priority`; at run time a lower one never moves what a higher one placed (`protected`),
  a higher one may bench what a lower one placed (`may_bench`), and a lower one after a higher one is `skipped`.
  Target spot "ANY" (any open spot), and the fallback when a chosen spot was filled since: `crawl.place_player`, a
  small exact assignment (bitmask DP) over the unlocked active spots: players with a game keep an active spot (may
  move), players without one may be benched, fewest changes win; other pending ANY watchers' players (`reserve`, by
  priority) get room kept where possible. ANY watchers never clash over a spot.
  Starting-lineup triggers (`starts` / `not_starting`) read basketballmonster.com/nbalineups.aspx from the backend
  (`watch.parse_bbm_lineups`; a cell with class "verified" = confirmed lineup) and fire only on a verified one.
  Auto-bench (same tab, `data/autobench.json`, all leagues): the poll also hands out each league's team page;
  starters whose status turns Out between two checks (game not started) go to BN (`crawl.bench_out_moves`).
  A league's day ends only when the page shows no unlocked starter with a game *and* ESPN has no starter's game
  still "pre" (otherwise the page is saved to `data/raw/autobench_<league>.html` and checks go on).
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
- Stats tracker tab (`stattracker.py`, all leagues): Yahoo's StatTracker JSON per league
  (`pub-api.fantasysports.yahoo.com/fantasy/v3/redzone/nba?league_id=`, cookies, so the extension downloads it:
  straight away via the app page's port message `fetch` → "fetched", or via the 30 s poll; ids `st-<league>` go
  through `/api/watch/page`; saved as `data/raw/redzone_<league>.json`). It has every team's players, current spot
  and what each added up to `lastUpdatedDate` (roto leagues only; dropped players at "--"); sums equal
  Yahoo's standings. Days after that come from ESPN box scores (summary per game, live) for players in active spots
  (today: current lineup; an earlier day Yahoo hasn't counted yet: that day's lineups, saved from its last download in
  `data/stattracker_lineups.json`; the poll queues one download per league after the day's last tip-off). Totals / per game with roto points; auto update every 30 s (Yahoo's part every 5 min).
- Player photos: `headshots.py` (`/api/headshot?name=`) maps a name to its NBA.com id (box scores, then nba_api's
  static list) and caches NBA.com's PNG in `data/headshots/`; table columns with `player: true` show it (`dom.withFace`).
- Windows package: `uv run ftna-package` (`package.py`) → `dist/FantasyTracker-Windows.zip`; scripts in `windows/`
  (PowerShell 5.1: keep them ASCII; the packager converts them to CRLF). Bump `extension/manifest.json`'s version when
  `extension/` changes: the app compares it with the extension's hello (`/api/meta`) and asks for a reload.
- Parser fixes: look at `data/raw/*.html` and adjust `yahoo_pages.py`.
- pandas is pinned to 2.x and nba_api to 1.11.4, as in the original tracker.
- DuckDB 2: `register()`/`unregister()` fail while a query result on the same connection is only
  partly read (e.g. after `.fetchone()`); read such results to the end with `.fetchall()`.
