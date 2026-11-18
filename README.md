# Fantasy Tracker (no API)

The fantasy-basketball-tracker dashboard as a web app that doesn't need the
Yahoo Fantasy API. A Chrome extension downloads your Yahoo league pages using
your normal Yahoo login, and a Python backend reads them and runs the
pricing, projection, trade and schedule code. That code was copied from
fantasy-basketball-tracker and DraftUtils into `src/ftna/tracker/`, so this
repo stands alone.

```
Vite app ──"refresh"──▶ extension ──page request──▶ Yahoo (your login)
                           │  ▲
                 posts HTML│  │next page to fetch
                           ▼  │
                     Python backend ──▶ data/  ──▶ tracker code ──▶ Vite app
```

One click refreshes every league: the home page, then for each league its
settings, standings and every team page, then your own lineup for each past day
not yet saved (used by the schedule planner). Up to 3 pages download at once, each
download slot pausing 0.5–1 s between pages, so 7 leagues of 12 teams take well under a minute.
If Yahoo pushes back (HTTP 429/999, server errors, failed downloads), the page is asked for again
and the rest of the run goes one page at a time, 1.5–2.5 s apart. Lineup changes always run one
page at a time. **This league** refreshes only
the selected one.

## Setup

Needs `uv`, Node and Chrome.

```bash
uv sync
cd frontend && npm install
```

Load the extension once: `chrome://extensions` → **Developer mode** →
**Load unpacked** → choose the `extension/` folder.

## Windows package (for friends who aren't technical)

```bash
uv run ftna-package   # → dist/FantasyTracker-Windows.zip
```

Builds the frontend and zips the app (no `data/`, no frontend sources: the backend serves the
built app at http://localhost:8300, so Windows needs neither Node nor git). Your friend extracts it
and double-clicks **Install Fantasy Tracker**: `windows/install.ps1` checks for Chrome, copies the app
to `%LOCALAPPDATA%\FantasyTracker` (an update keeps its `data/`), installs uv, which downloads its own
Python 3.13 and the packages (`uv sync --frozen`), puts a **Fantasy Tracker** icon on the desktop
(optionally also starting it at log-in, minimized), then opens `chrome://extensions` with the extension
path on the clipboard and step-by-step instructions. The icon runs `windows/start.ps1`: backend on
127.0.0.1 only (no firewall prompt), opens Chrome once it answers. **READ ME FIRST.txt** in the zip has
the steps for them. To update, send a new zip; they run Install again. The app compares the
extension's version with `extension/manifest.json` (`/api/meta`) and says when Chrome's copy needs a
reload, so bump the manifest version whenever `extension/` changes.

## Run

```bash
uv run ftna-start               # backend + app; prints the address for your phone
```

The app is at http://localhost:5300 on this computer. The backend restarts itself
when the code changes. `uv run ftna-start --local-only` keeps it off the network.

**On your iPhone** (same Wi-Fi): open the "On your phone" address it prints,
e.g. `http://192.168.1.9:5300`, in Safari, then Share → **Add to Home Screen**.
It opens full screen like an app. macOS may ask once to allow incoming
connections; allow it. There is no login, so anyone on that Wi-Fi can open the
app: fine at home, worth knowing on a shared network. Refreshing from Yahoo and
changing lineups need the Chrome extension, so they only run in Chrome on the
computer running the app; the phone views and plans.

The pieces can also run separately: `uv run ftna` (backend on port 8300) and
`npm run dev` in `frontend/`, or `npm run build` once and use the backend alone
at http://localhost:8300.

The first time:

1. **NBA data** tab → **Refresh NBA data** (schedule, box scores, injuries).
   Do this daily; the Yahoo pages don't carry per-game stats.

Until the database has any box scores, player stats come from the preseason
projection file (`FTNA_PROJECTIONS_CSV`, DraftUtils format). After that, each
player's season averages are blended with his projection:
(projection × W + season average × games played) ÷ (W + games played), where W
is how many games the projection counts as (10 by default; set it on the NBA
data tab, 0 = season stats only). The header shows which source is in use.
2. Make sure you're logged in to Yahoo in Chrome, then click **Refresh from Yahoo**.

## Lineups

The **Lineup** tab changes lineups on Yahoo through the extension; nothing is
sent until you confirm.

- **Set lineups**: pick a league (or all) and a date; **Plan from Yahoo** reads
  your team, and in a roto league the planner puts the players with a game in active
  slots so that Played ÷ Max (Yahoo's Maximum Games table) stays even across
  positions. When more players have a game than there are slots, the higher
  total z plays; players missing from the stats rank last. Locked and IL
  players stay put; everyone without a game goes to BN. A head-to-head league
  has no game limits, so there it just fills the active slots with players who
  have a game. **Apply to Yahoo** sends one form per league and checks
  Yahoo's reply; a league that fails doesn't stop the others.
- **Do not roster**: tick a player in the preview to keep him on BN in that
  league whether he plays or not (unless he's locked or on IL). The lists are
  saved per league in `data/do_not_roster.json`.
- **Edit lineup**: change single players by hand.

## Head-to-head matchup

The **Matchup** tab (H2H leagues) projects this week's matchup to the end of
the week with today's rosters and no more pickups. A refresh of an H2H league
reads my team page, the matchup page (week dates and both teams' totals so far)
and the opponent's team page. For each remaining day each team's lineup is set
like the H2H lineup planner (players with a game fill their eligible active
slots, higher total z first; players out or on IL sit), every started player
adds his per-game stats, and each category goes to the higher final (fewer
turnovers wins). "Include today's games" is on before 7 pm Eastern, since
Yahoo's totals include today's games once they're played.

## Where things live

| Path | What |
|---|---|
| `src/ftna/yahoo_pages.py` | Yahoo page URLs and the parsers |
| `src/ftna/crawl.py` | the download queue the extension works through |
| `src/ftna/scraped_league.py` | saved pages presented as a `yahoo_fantasy_api` League, so the tracker's code runs unchanged |
| `src/ftna/tracker/` | stats logic copied from fantasy-basketball-tracker and DraftUtils (sources and commits in its `__init__.py`) |
| `projections/` | preseason projections, used until there are box scores |
| `src/ftna/services.py` | standings, projections, trade, pickups, pricing, schedule, lineup balancing |
| `src/ftna/balance.py` | the lineup balancing planner (an exact assignment, via scipy) |
| `src/ftna/matchup.py` | the H2H rest-of-week matchup projection |
| `src/ftna/main.py` | FastAPI endpoints |
| `extension/` | Chrome extension (MV3) |
| `frontend/` | Vite app |
| `data/` | saved leagues, daily lineups, box score DB, and `raw/` — the last copy of each page, for fixing parsers (git-ignored) |

## Settings

Environment variables, defaults in `src/ftna/config.py`:

| Variable | Default |
|---|---|
| `FTNA_SEASON_START` / `FTNA_SEASON_END` | `2026-10-20` / `2027-04-11` (first and last day of ESPN's 2026-27 schedule) |
| `FTNA_PROJECTIONS_CSV` | `projections/adam_2026_10_18.csv`, used until there are box scores |
| `FTNA_SCHEDULE_YEAR` | `2027` (ESPN's name for 2026-27) |
| `FTNA_DB_PATH` | `data/nba_boxscores_2026_27.duckdb` |
| `FTNA_PORT` | `8300`. If you change it, also change `API` in `extension/background.js`. |
| `FTNA_APP_PORT` | `5300`, the app's port with `ftna-start` |
| `FTNA_HOST` | `0.0.0.0` (reachable from your phone); `127.0.0.1` keeps it on this computer |

## Known gaps

- The parsers were written without seeing your logged-in Yahoo pages, so the
  first real refresh may need fixes. Problems show as a yellow banner, and
  the pages are saved in `data/raw/`.
- Games used toward the cap come from a GP column on the standings page. If
  Yahoo doesn't show one, projections assume no games have been used yet.
- The schedule planner shows the plan but doesn't yet support the notebook's
  manual overrides (streamers, benching, editing slot usage).
- Free agents are players in the box score data who aren't on any roster in
  the league; Yahoo's free agent list isn't downloaded.
