from datetime import date, datetime

import pandas as pd
import pytest

from ftna import matchup, names, store
from ftna.crawl import ET
from ftna.stats_source import name_key

TODAY = date(2026, 11, 25)  # a Wednesday

_COLS = ["points", "rebounds", "assists", "steals", "blocks", "turnovers", "three_ptm", "fgm", "fga", "ftm", "fta"]
PER_GAME = {
    "Alpha Guard": [20, 5, 5, 1, 0, 3, 2, 8, 16, 2, 2],
    "Beta Big": [30, 10, 2, 1, 2, 2, 0, 12, 20, 6, 8],
    "Beta Bench": [5, 2, 1, 0, 0, 1, 0, 2, 5, 1, 2],
}


def _clock(monkeypatch: pytest.MonkeyPatch, hour: int) -> None:
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(TODAY.year, TODAY.month, TODAY.day, hour, tzinfo=ET).astimezone(tz)
    monkeypatch.setattr(matchup, "datetime", Fixed)


@pytest.fixture(autouse=True)
def world(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = pd.DataFrame([{"player_name": n, **dict(zip(_COLS, v))} for n, v in PER_GAME.items()])
    monkeypatch.setattr(names, "player_stats", lambda *a, **k: frame)
    monkeypatch.setattr(matchup, "player_stats", lambda *a, **k: frame)
    z = {name_key("Alpha Guard"): 2.0, name_key("Beta Big"): 3.0, name_key("Beta Bench"): -1.0}
    monkeypatch.setattr(matchup, "_z_lookup", lambda df: z)
    # Denver plays every day; New Orleans ("NO" at ESPN, "NOP" at Yahoo) only on the 25th.
    monkeypatch.setattr(matchup, "_teams_playing", lambda d: {"DEN", "NO"} if d == "2026-11-25" else {"DEN"})
    _clock(monkeypatch, 10)


def _player(pid: str, name: str, team: str, slot: str, elig: list[str], status: str = "") -> dict:
    return {"player_id": pid, "name": name, "editorial_team_abbr": team, "selected_position": slot,
            "eligible_positions": elig, "status": status}


def _save(**extra) -> None:
    data = {
        "league_id": "700", "scoring_type": "Head-to-Head - Categories", "my_team_id": "1",
        "settings": {"roster_positions": {"PG": 1, "Util": 1, "BN": 3, "IL": 1}},
        "teams": {
            "1": {"name": "Alpha Squad", "roster": [
                _player("1", "Alpha Guard", "DEN", "PG", ["PG"]),
                _player("2", "Mystery Man", "DEN", "BN", ["SF"]),
                _player("3", "Hurt Guy", "DEN", "BN", ["PG"], status="O"),
                _player("4", "Stashed Guy", "DEN", "IL", ["PG", "IL"]),
            ]},
            "2": {"name": "Beta Crew", "roster": [
                _player("5", "Beta Big", "NOP", "Util", ["C"]),
                _player("6", "Beta Bench", "NOP", "BN", ["C"]),
            ]},
        },
        "matchup": {"week": 6, "team_ids": ["1", "2"], "dates": ["2026-11-23", "2026-11-27"], "stats": {
            "1": {"PTS": "100", "REB": "40", "AST": "30", "ST": "5", "BLK": "4", "TO": "10", "3PTM": "12",
                  "FG%": ".400", "FG_RAW": "40/100", "FT%": ".500", "FT_RAW": "10/20"},
            "2": {"PTS": "200", "REB": "50", "AST": "20", "ST": "8", "BLK": "4", "TO": "15", "3PTM": "3",
                  "FG%": ".500", "FT%": ".900"},
        }},
    }
    store.save_league(data | extra)


# --- helpers ---

@pytest.mark.parametrize("hour, expected", [(10, True), (18, True), (19, False), (23, False)])
def test_today_projected_only_before_7pm(monkeypatch: pytest.MonkeyPatch, hour: int, expected: bool) -> None:
    _clock(monkeypatch, hour)
    assert matchup.default_include_today() is expected


def test_week_dates_from_page_or_current_monday_to_sunday() -> None:
    assert matchup._week_dates({"dates": ["2026-11-23", "2026-11-29"]}) == (date(2026, 11, 23), date(2026, 11, 29), True)
    assert matchup._week_dates({"dates": None}) == (date(2026, 11, 23), date(2026, 11, 29), False)


def test_now_totals_reads_raw_makes_attempts_when_present() -> None:
    out = matchup._now_totals({"PTS": "1,024", "FG%": ".450", "FG_RAW": "45/100", "FT%": ".800"})
    assert out["PTS"] == 1024 and out["REB"] == 0
    assert (out["fgm"], out["fga"], out["FG%"]) == (45, 100, 0.45)
    assert "ftm" not in out and out["FT%"] == 0.8


# --- project ---

def test_project_rejects_missing_roto_and_unread_matchup() -> None:
    with pytest.raises(KeyError):
        matchup.project("700")
    _save(scoring_type="Rotisserie")
    with pytest.raises(ValueError, match="head-to-head"):
        matchup.project("700")
    _save(matchup={"team_ids": ["1"]})
    with pytest.raises(ValueError, match="matchup"):
        matchup.project("700")


def test_project_adds_remaining_games_to_week_totals() -> None:
    _save()
    res = matchup.project("700", include_today=True)
    assert res["days"] == ["2026-11-25", "2026-11-26", "2026-11-27"]
    assert res["dates"] == ["2026-11-23", "2026-11-27"] and res["week"] == 6
    t1, t2 = res["teams"]
    # Alpha Guard plays 3 days; Mystery Man plays but has no stats; Hurt Guy (O) and the IL player sit.
    assert t1["games_left"] == 3 and t1["no_stats"] == ["Mystery Man"] and t1["benched_games"] == 0
    # Beta Big plays once (NOP -> NO); Beta Bench is eligible for Util only and loses it on z.
    assert t2["games_left"] == 1 and t2["benched_games"] == 1

    cats = {r["category"]: r for r in res["categories"]}
    assert cats["PTS"]["final"] == [160, 230]
    assert cats["PTS"]["rest"] == [60, 30]
    assert cats["PTS"]["leader"] == 1
    assert cats["FG%"]["final"][0] == pytest.approx(64 / 148)
    # Team 2's page had only a percentage: the rest of the week stands alone.
    assert cats["FG%"]["final"][1] == pytest.approx(12 / 20)
    assert cats["FG%"]["now"] == [0.4, 0.5]
    assert cats["TO"]["final"] == [19, 17] and cats["TO"]["leader"] == 1  # fewer turnovers wins
    assert cats["BLK"]["final"] == [4, 6]
    assert any("FG%" in w and "makes/attempts" in w for w in res["warnings"])
    leaders = [r["leader"] for r in res["categories"]]
    assert res["score"] == [leaders.count(0), leaders.count(1), leaders.count(None)]
    assert sum(res["score"]) == 9


def test_project_tie_counts_as_draw() -> None:
    _save()
    data = store.load_league("700")
    data["matchup"]["stats"]["2"]["ST"] = "7"  # 5 + 3 * 1 = 8 vs 7 + 1 = 8
    store.save_league(data)
    res = matchup.project("700", include_today=True)
    st = next(r for r in res["categories"] if r["category"] == "ST")
    assert st["final"] == [8, 8] and st["leader"] is None
    assert res["score"][2] >= 1


def test_project_after_tipoff_skips_today() -> None:
    _save()
    res = matchup.project("700", include_today=False)
    assert res["days"] == ["2026-11-26", "2026-11-27"]
    assert res["teams"][1]["games_left"] == 0
    assert res["include_today"] is False


def test_project_default_include_today_follows_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    _save()
    _clock(monkeypatch, 20)
    assert matchup.project("700")["days"][0] == "2026-11-26"


def test_project_assumes_current_week_without_dates() -> None:
    _save()
    data = store.load_league("700")
    data["matchup"]["dates"] = None
    store.save_league(data)
    res = matchup.project("700", include_today=True)
    assert res["dates"] == ["2026-11-23", "2026-11-29"]
    assert res["days"][0] == "2026-11-25" and res["days"][-1] == "2026-11-29"
    assert any("assuming" in w for w in res["warnings"])


def test_project_warns_about_team_without_roster() -> None:
    _save()
    data = store.load_league("700")
    data["teams"]["2"]["roster"] = []
    store.save_league(data)
    res = matchup.project("700", include_today=True)
    assert any("team 2" in w for w in res["warnings"])
    assert res["teams"][1]["games_left"] == 0
