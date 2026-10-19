"""Matching Yahoo's player names to the names in the stats.

Yahoo and the stats sources spell some players differently: "Jaren Jackson
Jr." vs "Jaren Jackson", or "N. Alexander-Walker" vs "Nickeil
Alexander-Walker". Rosters are translated to the stats' spelling as they
enter the app, so every lookup downstream (projections, z-scores, free
agents) finds the player.
"""
from fantasy_basketball_tracker.schedule_planner import _normalize_name

from ftna.stats_source import player_stats

_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def name_key(name: str) -> str:
    """Lowercase, no accents or periods, no Jr./Sr./II-V suffix."""
    words = _normalize_name(name).replace(",", "").split()
    while len(words) > 2 and words[-1] in _SUFFIXES:
        words.pop()
    return " ".join(words)


class _Matcher:
    def __init__(self, stats_names: list[str]):
        self.by_key: dict[str, str] = {}
        for n in stats_names:
            self.by_key.setdefault(name_key(n), n)

    def match(self, name: str) -> str | None:
        key = name_key(name)
        if key in self.by_key:
            return self.by_key[key]
        # "n alexander-walker": a first initial plus the rest of the name.
        first, _, rest = key.partition(" ")
        if len(first) == 1 and rest:
            hits = [n for k, n in self.by_key.items() if k.startswith(first) and k.partition(" ")[2] == rest]
            if len(hits) == 1:
                return hits[0]
        return None


_matcher: _Matcher | None = None
_matcher_source = None


def _current() -> _Matcher:
    """A matcher for the current stats source, rebuilt when it changes."""
    global _matcher, _matcher_source
    stats = player_stats()
    if stats is not _matcher_source:
        _matcher = _Matcher(stats["player_name"].tolist())
        _matcher_source = stats
    return _matcher


def to_stats_name(name: str) -> str:
    """The stats' spelling of a Yahoo name, or the Yahoo name if no player matches."""
    return _current().match(name) or name


def unmatched(names: list[str]) -> list[str]:
    m = _current()
    return sorted(n for n in names if m.match(n) is None)


def translate_roster(players: list[dict]) -> list[dict]:
    """Roster entries with names in the stats' spelling; Yahoo's is kept as yahoo_name."""
    return [{**p, "name": to_stats_name(p["name"]), "yahoo_name": p["name"]} for p in players]


def translate_league(data: dict | None) -> dict | None:
    """A saved league with every roster translated by translate_roster."""
    if data is None:
        return None
    teams = {tid: {**t, "roster": translate_roster(t.get("roster", []))} for tid, t in data.get("teams", {}).items()}
    return {**data, "teams": teams}
