"""Player headshots and NBA team logos for the app, from NBA.com's image CDN, cached in data/headshots/.

Yahoo's own headshot URLs aren't on the pages the extension downloads (they came from the closed
API), but NBA.com serves every player's photo by his NBA.com id, which the box scores carry
(players without a box score yet come from nba_api's static player list). Each photo is
downloaded once; unknown players get a 404 and the app shows the name alone. Team logos (SVG) the
same way, by the team's NBA.com id from its abbreviation, cached in data/logos/.
"""
import threading

import duckdb
import requests
from nba_api.stats.static import players as static_players
from nba_api.stats.static import teams as static_teams

from ftna import names
from ftna.config import DATA_DIR, DB_PATH
from ftna.stats_source import name_key

DIR = DATA_DIR / "headshots"
URL = "https://cdn.nba.com/headshots/nba/latest/260x190/{}.png"
LOGO_DIR = DATA_DIR / "logos"
LOGO_URL = "https://cdn.nba.com/logos/nba/{}/global/L/logo.svg"

_lock = threading.Lock()
_ids: dict[str, int] | None = None
_ids_rows = -1


def _id_map() -> dict[str, int]:
    """Name key -> NBA.com id; rebuilt when the box scores grow (new players)."""
    global _ids, _ids_rows
    rows: list[tuple[str, int]] = []
    try:
        con = duckdb.connect(DB_PATH, read_only=True)
        try:
            rows = con.execute("SELECT name, any_value(player_id) FROM boxscores "
                               "WHERE player_id IS NOT NULL GROUP BY name").fetchall()
        finally:
            con.close()
    except duckdb.Error:
        pass
    if _ids is None or len(rows) != _ids_rows:
        ids = {name_key(p["full_name"]): p["id"] for p in static_players.get_players()}
        ids.update({name_key(n): int(i) for n, i in rows})  # box scores win: current spelling
        _ids, _ids_rows = ids, len(rows)
    return _ids


def player_id(name: str) -> int | None:
    ids = _id_map()
    for n in (name, names.to_stats_name(name)):
        if name_key(n) in ids:
            return ids[name_key(n)]
    # "N. Alexander-Walker": a first initial plus the rest of the name, if only one player fits.
    first, _, rest = name_key(name).partition(" ")
    if len(first) == 1 and rest:
        hits = {i for k, i in ids.items() if k.startswith(first) and k.partition(" ")[2] == rest}
        if len(hits) == 1:
            return hits.pop()
    return None


def headshot(name: str) -> bytes | None:
    """The player's photo (PNG), downloaded on first use; None if he can't be identified."""
    with _lock:
        pid = player_id(name)
    if pid is None:
        return None
    path = DIR / f"{pid}.png"
    if not path.exists():
        r = requests.get(URL.format(pid), timeout=15)
        r.raise_for_status()
        DIR.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
    return path.read_bytes()


def team_logo(abbr: str) -> bytes | None:
    """An NBA team's logo (SVG) by its abbreviation (BOS, GSW, ...), downloaded on first use; None if unknown."""
    team = next((t for t in static_teams.get_teams() if t["abbreviation"] == abbr.upper()), None)
    if team is None:
        return None
    path = LOGO_DIR / f"{team['abbreviation']}.svg"
    if not path.exists():
        r = requests.get(LOGO_URL.format(team["id"]), timeout=15)
        r.raise_for_status()
        LOGO_DIR.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
    return path.read_bytes()
