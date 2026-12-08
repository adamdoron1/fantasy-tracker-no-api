"""Advanced stats (advanced.py): NBA.com's hustle / tracking tables merged per player for the Pricing tab.
NBA.com is faked; nothing reaches the network."""

from datetime import datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from ftna import advanced


def hustle(*rows: tuple) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["PLAYER_NAME", "G", "DEFLECTIONS", "CONTESTED_SHOTS"])


def passing(*rows: tuple) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["PLAYER_NAME", "GP", "POTENTIAL_AST"])


def defense(*rows: tuple) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["PLAYER_NAME", "GP", "DEF_RIM_FGA"])


@pytest.fixture
def nba(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """The three NBA.com tables (returned: the arguments of each request)."""
    monkeypatch.setattr(advanced, "_cache", {})
    calls: list[dict] = []
    tables = {
        "hustle": hustle(("Luka Dončić", 20, 2.456, 4.0), ("Bench Guy", 3, 1.0, None)),
        "Passing": passing(("Luka Dončić", 21, 15.25)),
        "Defense": defense(("Luka Dončić", 21, 3.1)),
    }

    def endpoint(kind: str):
        def make(**kw):
            calls.append({"kind": kind, **kw})
            return SimpleNamespace(get_data_frames=lambda: [tables[kw.get("pt_measure_type", kind)]])
        return make

    monkeypatch.setattr(advanced.leaguehustlestatsplayer, "LeagueHustleStatsPlayer", endpoint("hustle"))
    monkeypatch.setattr(advanced.leaguedashptstats, "LeagueDashPtStats", endpoint("pt"))
    return calls


def test_merges_the_three_tables_by_name_without_accents(nba: list[dict]):
    res = advanced.advanced_stats({"kind": "season"})
    assert res["players"]["luka doncic"] == {"deflections": 2.46, "contested": 4.0, "rim_contests": 3.1,
                                            "potential_ast": 15.25, "games": 21}
    assert res["players"]["bench guy"] == {"deflections": 1.0, "contested": None, "games": 3}  # NaN -> None
    assert {c["kind"] for c in nba} == {"hustle", "pt"} and len(nba) == 3
    assert all(c["date_from_nullable"] == "" and c["date_to_nullable"] == "" for c in nba)


def test_a_date_range_goes_to_nba_com_and_answers_are_reused(nba: list[dict]):
    span = {"kind": "range", "start": "2026-11-01", "end": "2026-11-30"}
    advanced.advanced_stats(span)
    assert {(c["date_from_nullable"], c["date_to_nullable"]) for c in nba} == {("11/01/2026", "11/30/2026")}
    advanced.advanced_stats(span)
    assert len(nba) == 3  # cached


@pytest.mark.parametrize("span", [{"kind": "games", "games": 10}, {"kind": "season", "min_minutes": 20}])
def test_spans_nba_com_cannot_filter_by_are_refused(nba: list[dict], span: dict):
    with pytest.raises(ValueError, match="Advanced stats"):
        advanced.advanced_stats(span)
    assert nba == []


def test_season_turns_in_october():
    assert advanced.season(datetime(2026, 12, 8)) == "2026-27"
    assert advanced.season(datetime(2027, 4, 1)) == "2026-27"
    assert advanced.season(datetime(2027, 10, 1)) == "2027-28"
