"""FastAPI backend: the crawl endpoints the extension uses, and the feature endpoints the app uses."""
import json
import logging
import os
from dataclasses import asdict

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ftna import advanced, headshots, matchup, names, services, stats_source, stattracker, store, watch
from ftna.config import HOST, PORT, ROOT
from ftna.crawl import Job, crawl
from ftna.tracker.rest_of_season_projector import _normalize_name

log = logging.getLogger("ftna")
stats_source.ensure_boxscores_table()
app = FastAPI(title="Fantasy tracker (no API)")
watch.start()  # lineup watchers check in the background
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(Exception)
async def error_as_json(request: Request, exc: Exception):
    status = 404 if isinstance(exc, KeyError) else 400 if isinstance(exc, ValueError) else 500
    if status == 500:
        log.exception("Error in %s", request.url.path)
    message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
    return JSONResponse({"error": message}, status_code=status)


# --- crawl (used by the extension) -------------------------------------------

class LineupRequest(BaseModel):
    league_id: str
    team_id: str
    date: str | None = None  # YYYY-MM-DD; today if omitted
    moves: dict[str, str] = {}  # player_id -> slot; empty just reads the lineup
    watch: dict | None = None  # a watcher's change, worked out from the lineup as read (crawl.watch_moves)


class BackfillRequest(BaseModel):
    start: str | None = None  # first and last snapshot day (YYYY-MM-DD) to fill; empty = the whole season
    end: str | None = None


class CrawlStart(BaseModel):
    leagues: list[str] | None = None
    history: bool = True
    lineup: LineupRequest | None = None  # one team, from the Lineup tab
    lineups: list[LineupRequest] | None = None  # several, from lineup balancing
    backfill: BackfillRequest | None = None  # rebuild the leagues' Trends history from Yahoo's standings chart


class PageResult(BaseModel):
    id: int
    status: int
    final_url: str
    html: str
    error: str = ""  # the extension's fetch failed (status 0)


def _crawl_reply(job: Job | None) -> dict:
    return {"job": asdict(job) if job else None, "status": asdict(crawl.status)}


@app.post("/api/crawl/start")
def crawl_start(body: CrawlStart):
    lineups = [lu.model_dump() for lu in (body.lineups or ([body.lineup] if body.lineup else []))]
    backfill = body.backfill.model_dump() if body.backfill else None
    return _crawl_reply(crawl.start(body.leagues, body.history, lineups or None, backfill))


@app.post("/api/crawl/next")
def crawl_next():
    """An idle download slot asks for work: a job, or none (wait if the status is still running)."""
    return _crawl_reply(crawl.next())


@app.post("/api/crawl/result")
def crawl_result(body: PageResult):
    return _crawl_reply(crawl.submit(body.id, body.status, body.final_url, body.html, body.error))


class WatchCondition(BaseModel):
    trigger_name: str
    trigger_team: str
    trigger: str = "out"
    join: str = "and"  # with the condition before it: "and" (binds tighter) or "or"


class WatcherBody(BaseModel):
    league_id: str
    team_id: str
    date: str  # YYYY-MM-DD, the game day (ET)
    player_id: str  # my player to move in
    player_name: str
    nba_team: str
    slot: str
    bench_id: str = ""  # who goes to the bench; "" = whoever is in the slot
    bench_name: str = ""
    bench_team: str = ""  # his NBA team: once his game starts he's locked in the spot
    bench_locked: bool = False
    player_status: str = ""  # my player's Yahoo status mark
    place: str | None = None  # among clashing watchers: "first" (this one wins) or "last"
    trigger_name: str  # the player whose status is watched (any NBA player)
    trigger_team: str  # his NBA team (Yahoo's abbreviation): the watcher reads that team's Players page
    trigger: str = "out"  # out | out_or_gtd | not_out (Yahoo status) | starts | not_starting (verified lineup) | always
    also: list[WatchCondition] = []  # more conditions, each joined to the one before by "and" / "or"
    every_min: float = 2
    permanent: str = ""  # made from a permanent watcher (Set lineups): its id; "new" = one being set up (for the ⓘ)
    replaces: str = ""  # an edit: the id of the watcher (still watching) this one replaces


class WatchPage(BaseModel):
    id: str
    status: int
    html: str = ""
    error: str = ""


class WatchTest(BaseModel):
    league_id: str
    name: str
    nba_team: str
    trigger: str = "out"


@app.get("/api/watchers")
def get_watchers():
    return watch.listing()


@app.post("/api/watchers/check")
def check_watcher(body: WatcherBody):
    """Before adding: problems that make it impossible, warnings, and other watchers it clashes with."""
    return watch.check(body.model_dump())


@app.post("/api/watchers")
def add_watcher(body: WatcherBody):
    w = body.model_dump()
    return watch.add(w, w.pop("place"))


class AdvancedBody(BaseModel):
    span: dict | None = None  # the Pricing tab's span (dates only)


@app.post("/api/advanced")
def post_advanced(body: AdvancedBody):
    """Deflections, contested shots, rim contests, potential assists per game (NBA.com), for the Pricing tab."""
    return advanced.advanced_stats(body.span)


class PermanentWatcherBody(BaseModel):
    player_id: str
    player_name: str
    nba_team: str
    slot: str  # ANY or BN
    conditions: list[WatchCondition]
    every_min: float = 2


@app.get("/api/league/{league_id}/permanent-watchers")
def get_permanent_watchers(league_id: str):
    return watch.permanent(league_id)


@app.post("/api/league/{league_id}/permanent-watchers")
def add_permanent_watcher(league_id: str, body: PermanentWatcherBody):
    """A watcher made again every day the player's team plays (Set lineups); its conditions must be about his teammates."""
    return watch.add_permanent(league_id, body.model_dump())


@app.post("/api/league/{league_id}/permanent-watchers/{player_id}/remove")
def remove_permanent_watcher(league_id: str, player_id: str):
    return watch.remove_permanent(league_id, player_id)


class ReorderBody(BaseModel):
    step: int  # -1 up (wins more), 1 down
    among: list[str] | None = None  # only past these watchers of its lineup (Set lineups: those moving a player in)


@app.post("/api/watchers/{watch_id}/reorder")
def reorder_watcher(watch_id: str, body: ReorderBody):
    return watch.reorder(watch_id, body.step, body.among)


@app.post("/api/watchers/{watch_id}/remove")
def remove_watcher(watch_id: str):
    return watch.remove(watch_id)


@app.post("/api/watchers/clear-past")
def clear_past_watchers():
    return watch.clear_past()


@app.post("/api/watchers/clear")
def clear_watchers():
    return watch.clear()


class AutobenchBody(BaseModel):
    enabled: bool
    every_min: float = 3
    excluded: list[str] = []  # league ids left out


@app.get("/api/autobench")
def get_autobench():
    return watch.autobench()


@app.post("/api/autobench")
def set_autobench(body: AutobenchBody):
    return watch.set_autobench(body.enabled, body.every_min, body.excluded)


class IlPickBody(BaseModel):
    league_id: str
    swap: bool  # bench, then swap in an IL player and roster him (3 steps)
    player_id: str = ""  # the IL player to bring back; "" = any healthy one
    name: str = ""


@app.post("/api/autobench/il-pick")
def set_il_pick(body: IlPickBody):
    """A league's auto-bench IL swap: off, or the IL player it brings back."""
    return watch.set_il_pick(body.league_id, body.swap, body.player_id, body.name)


@app.post("/api/watch/poll")
def watch_poll():
    """The extension's 30-second poll: pages to check and lineup changes to make."""
    return watch.poll()


@app.post("/api/watch/page")
def watch_page(body: WatchPage):
    watch.page(body.id, body.status, body.html, body.error)
    return {"ok": True}


class StatTrackerRefresh(BaseModel):
    direct: bool = False  # the app page hands the downloads to the extension itself


@app.post("/api/league/{league_id}/stattracker/refresh")
def stattracker_refresh(league_id: str, body: StatTrackerRefresh):
    """Queue downloads of the league's team pages for today (and its standings if needed)."""
    return {"fetches": stattracker.refresh(league_id, direct=body.direct)}


@app.get("/api/league/{league_id}/stattracker")
def stattracker_tables(league_id: str):
    """The league's live standings: totals, per game and each category's change today."""
    return stattracker.tables(league_id)


@app.post("/api/watch/test")
def watch_test(body: WatchTest):
    return {"id": watch.test(body.league_id, body.name, body.nba_team, body.trigger)}


@app.get("/api/watch/player-teams")
def watch_player_teams():
    return watch.player_teams()


@app.get("/api/watch/test/{test_id}")
def watch_test_result(test_id: str):
    return watch.test_result(test_id)


@app.post("/api/crawl/cancel")
def crawl_cancel():
    crawl.cancel()
    return _crawl_reply(None)


@app.get("/api/crawl/status")
def crawl_status():
    return asdict(crawl.status)


# --- leagues and features ----------------------------------------------------

@app.get("/api/leagues")
def get_leagues():
    return services.leagues()


@app.get("/api/headshot")
def get_headshot(name: str):
    """A player's photo (NBA.com, cached in data/headshots/); 404 if he can't be identified."""
    png = headshots.headshot(name)
    if png is None:
        return Response(status_code=404)
    return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=2592000"})


@app.get("/api/team-logo")
def get_team_logo(team: str):
    """An NBA team's logo by abbreviation (NBA.com, cached in data/logos/); 404 if unknown."""
    svg = headshots.team_logo(team)
    if svg is None:
        return Response(status_code=404)
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=2592000"})


@app.get("/api/league/{league_id}/standings-history")
def get_standings_history(league_id: str):
    return services.standings_history(league_id)


@app.get("/api/availability")
def get_availability():
    """Players rostered in some leagues and free in others (Rare free agents tab)."""
    return services.availability()


@app.get("/api/price-trends")
def get_price_trends(league_id: str | None = None, start: str | None = None, end: str | None = None):
    """Every player's Actual $ per game day since opening night, or on the games from start to each day (Price trends tab)."""
    return services.price_trends(league_id, start, end)


@app.get("/api/game-log")
def get_game_log(player: str, league_id: str | None = None):
    """One player's games with each game's z and $ (Price trends tab)."""
    return services.game_log(player, league_id)


@app.get("/api/price-math")
def get_price_math(league_id: str | None = None):
    """The pool's mean/std per category, their correlations, and each single event's z and $ (Price math tab)."""
    return services.price_math(league_id)


class EaseCondition(BaseModel):
    name: str
    played: bool


class EaseBody(BaseModel):
    league_id: str | None = None
    position: str | None = None  # PG, SG, G, SF, PF, F, C; none = everyone
    span: dict | None = None  # as /api/pricing's (kind season/week/2weeks/month/range)
    pool_size: int | None = None  # default the league's teams x 13
    conditions: list[EaseCondition] = []
    venue: str | None = None  # "home" / "away": only games with the opponent at home / away
    team: str | None = None  # also that team's breakdown: the players who faced it and each game


@app.post("/api/ease")
def post_ease(body: EaseBody):
    """Ease tab: per NBA team, how much more or less the top players put up against it than usual."""
    return services.ease(body.league_id, body.position, body.span, body.pool_size,
                         [c.model_dump() for c in body.conditions], body.venue, body.team)


@app.get("/api/league/{league_id}/team-prices")
def get_team_prices(league_id: str, team: str):
    """One team's roster with each player's Actual $ / Blend $ (Standings tab: click a team)."""
    return services.team_prices(league_id, team)


@app.get("/api/league/{league_id}/standings")
def get_standings(league_id: str, per_game: bool = False):
    return services.standings(league_id, per_game)


@app.get("/api/league/{league_id}/rosters")
def get_rosters(league_id: str):
    return services.rosters(league_id)


@app.get("/api/league/{league_id}/projections")
def get_projections(league_id: str, weight: float | None = None):
    return services.projections(league_id, None if weight is None else max(0.0, weight))


class TradeBody(BaseModel):
    team_a: str
    team_b: str
    a_gives: list[str] = []
    b_gives: list[str] = []
    rosters: dict[str, list[str]] | None = None  # rosters after trades made on the page; None: Yahoo's
    projection_weight_games: float | None = None  # None: the saved setting


class TradeIdeasBody(BaseModel):
    team: str | None = None  # None: my team
    max_price_gap: float = 5
    max_players: int = 1
    min_player_price: float = 3
    rosters: dict[str, list[str]] | None = None  # rosters after trades made on the page; None: Yahoo's
    projection_weight_games: float | None = None  # None: the saved setting


@app.post("/api/league/{league_id}/trade-ideas")
def post_trade_ideas(league_id: str, body: TradeIdeasBody):
    return services.trade_ideas(league_id, body.team, body.max_price_gap, min(max(body.max_players, 1), 2),
                                body.min_player_price, rosters=body.rosters, weight=body.projection_weight_games)


@app.get("/api/league/{league_id}/punt-fit")
def get_punt_fit(league_id: str, gap_sd: float = 0.75, low_z: float = -0.6):
    """Trade page: each team's punts (last per game by a clear gap, or a very low mean z) and players who don't fit them."""
    return services.punt_fit(league_id, gap_sd, low_z)


@app.post("/api/league/{league_id}/trade")
def post_trade(league_id: str, body: TradeBody):
    weight = None if body.projection_weight_games is None else max(0.0, body.projection_weight_games)
    return services.trade(league_id, body.team_a, body.team_b, body.a_gives, body.b_gives, body.rosters, weight)


class PickupBody(BaseModel):
    team: str
    drops: list[str] = []
    adds: list[str] = []


@app.post("/api/league/{league_id}/pickup")
def post_pickup(league_id: str, body: PickupBody):
    return services.pickup(league_id, body.team, body.drops, body.adds)


class TeamZBody(BaseModel):
    ignore: list[str] = []


@app.post("/api/league/{league_id}/team-z")
def post_team_z(league_id: str, body: TeamZBody):
    return services.team_z(league_id, body.ignore)


@app.get("/api/league/{league_id}/free-agents")
def get_free_agents(league_id: str):
    return services.free_agents(league_id)


@app.get("/api/league/{league_id}/lineup")
def get_lineup(league_id: str):
    """My team's lineup as last read from Yahoo (without the form's crumb)."""
    league = store.load_league(league_id)
    if league is None:
        raise KeyError(f"League {league_id} hasn't been refreshed from Yahoo yet")
    team_id = league["my_team_id"]
    form = crawl.lineups.get((league_id, team_id))
    players = form and form["players"]
    if players:
        prices = services.season_prices(len(league.get("teams", {})) or 12)
        players = [{**p, "season_price": prices.get(_normalize_name(names.to_stats_name(p["name"])))} for p in players]
    return {
        "team_id": team_id,
        "team_name": league.get("teams", {}).get(team_id, {}).get("name"),
        "date": form and form["date"],
        "players": players,
        "empty": form and form.get("empty", []),  # starting spots with nobody in them
    }


@app.get("/api/balance")
def get_balance(date: str | None = None):
    """Balanced lineup plans for my team in every roto league read for this date."""
    return services.balance_plans(date)


class DoNotRosterBody(BaseModel):
    player_id: str
    name: str
    on: bool


@app.get("/api/league/{league_id}/do-not-roster")
def get_do_not_roster(league_id: str):
    return store.load_do_not_roster().get(league_id, {})


@app.post("/api/league/{league_id}/do-not-roster")
def post_do_not_roster(league_id: str, body: DoNotRosterBody):
    if body.on:  # the two marks exclude each other
        store.set_roster_if_starting(league_id, body.player_id, body.name, False)
    return store.set_do_not_roster(league_id, body.player_id, body.name, body.on)


@app.post("/api/league/{league_id}/roster-if-starting")
def post_roster_if_starting(league_id: str, body: DoNotRosterBody):
    """Bench him in the plan; a watcher moves him in once he's in a verified starting lineup."""
    if body.on:
        store.set_do_not_roster(league_id, body.player_id, body.name, False)
    return store.set_roster_if_starting(league_id, body.player_id, body.name, body.on)


class LineupOverrideBody(BaseModel):
    date: str
    player_id: str
    slot: str | None = None  # None = back to the plan; "ANY" = into any spot that opens (a watcher)


@app.post("/api/league/{league_id}/lineup-override")
def post_lineup_override(league_id: str, body: LineupOverrideBody):
    """Put a player in a slot of my choosing for that day (Set lineups' plan keeps him there), or into any open spot."""
    return services.set_lineup_override(league_id, body.date, body.player_id, body.slot)


class PuntBody(BaseModel):
    categories: list[str]


@app.post("/api/league/{league_id}/punts")
def post_punts(league_id: str, body: PuntBody):
    """My team's punted categories in this league (Set lineups' punt price)."""
    return store.set_punts(league_id, [c for c in body.categories if c in services.PUNTABLE])


class TeamPuntBody(BaseModel):
    team_id: str
    categories: list[str] | None = None  # None = not set (Punt fit finds them); [] = punts nothing


@app.post("/api/league/{league_id}/team-punts")
def post_team_punts(league_id: str, body: TeamPuntBody):
    """A team's punts set by hand (Trade page): used for its Punt $ and Punt fit. My team's are Set lineups' punt."""
    league = store.load_league(league_id) or {}
    if body.team_id not in league.get("teams", {}):
        raise KeyError(f"No team {body.team_id} in this league")
    bad = [c for c in body.categories or [] if c not in services.PUNTABLE]
    if bad:
        raise ValueError(f"Not a category: {', '.join(bad)}")
    if body.team_id == league.get("my_team_id"):
        return store.set_punts(league_id, body.categories or [])
    return store.set_team_punts(league_id, body.team_id, body.categories)


@app.get("/api/league/{league_id}/matchup")
def get_matchup(league_id: str, include_today: bool | None = None):
    """This week's H2H matchup projected to the end of the week, current rosters only."""
    return matchup.project(league_id, include_today)


@app.get("/api/league/{league_id}/schedule")
def get_schedule(league_id: str):
    return services.schedule(league_id)


class PricingBody(BaseModel):
    punt_categories: list[str] = []
    min_games: int | None = None
    nteams: int = 12
    budget: int = 200
    league_id: str | None = None
    free_agents_only: bool = False
    projection_weight_games: float | None = None  # None: the saved setting
    max_overweight: float = 0.0  # DraftUtils' correlation weighting under a punt; 0 = equal weights
    per_player_weights: bool = False  # apply the Player weights tab's overrides
    span: dict | None = None  # which games the stats come from: stats_source.span_stats
    team_pct: bool = False  # also price FG% / FT% for one fantasy team (services._team_pct)
    team_pct_team: str | None = None  # that team's id; None = mine


@app.post("/api/pricing")
def post_pricing(body: PricingBody):
    return services.pricing(body.punt_categories, body.min_games, body.nteams, body.budget,
                            body.league_id, body.free_agents_only, body.projection_weight_games,
                            max(0.0, body.max_overweight), body.per_player_weights, body.span,
                            body.team_pct, body.team_pct_team)


# --- NBA data ----------------------------------------------------------------

class StatsSettings(BaseModel):
    projection_weight_games: float


class PlayerWeightBody(BaseModel):
    name: str
    weight: float = 0
    note: str = ""


@app.get("/api/player-weights")
def get_player_weights():
    return services.player_weights()


@app.post("/api/player-weights")
def post_player_weight(body: PlayerWeightBody):
    return services.set_player_weight(body.name, body.weight, body.note)


@app.post("/api/player-weights/remove")
def post_remove_player_weight(body: PlayerWeightBody):
    return services.remove_player_weight(body.name)


@app.get("/api/settings/stats")
def get_stats_settings():
    return {"projection_weight_games": stats_source.projection_weight(), "source": stats_source.describe()}


@app.post("/api/settings/stats")
def post_stats_settings(body: StatsSettings):
    stats_source.set_projection_weight(body.projection_weight_games)
    services.clear_caches()
    return get_stats_settings()


class DataRefresh(BaseModel):
    steps: list[str] = ["schedule", "boxscores", "injuries"]


@app.post("/api/data/refresh")
def data_refresh(body: DataRefresh):
    services.data_job.start(body.steps)
    return data_status()


@app.get("/api/data/status")
def data_status():
    job = services.data_job
    return {"state": job.state, "step": job.step, "log": job.log[-50:], "stats_source": stats_source.describe(),
            "refreshed_at": services.nba_refreshed_at()}


@app.get("/api/meta")
def meta():
    """The extension version this app was shipped with: the page tells you to reload an older one."""
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    return {"extension_version": manifest["version"]}


class _AppFiles(StaticFiles):
    """The built frontend. Everything but Vite's hashed `assets/` is revalidated on each load, so after a pull
    and rebuild the browser never keeps an old index.html that points at deleted scripts."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if not path.startswith("assets/"):
            response.headers["Cache-Control"] = "no-cache"
        return response


dist = ROOT / "frontend" / "dist"
if dist.exists():
    app.mount("/", _AppFiles(directory=dist, html=True), name="app")


def run():
    # FTNA_ACCESS_LOG=0 (the Windows start script): no line per request in the window.
    uvicorn.run("ftna.main:app", host=HOST, port=PORT, access_log=os.environ.get("FTNA_ACCESS_LOG", "1") != "0")


if __name__ == "__main__":
    run()
