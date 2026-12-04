from pathlib import Path

import duckdb
import pandas as pd
import pytest
import requests

from ftna import headshots, names
from ftna.config import DB_PATH

STATIC = [
    {"id": 101, "full_name": "Nikola Jokić"},
    {"id": 102, "full_name": "Nickeil Alexander-Walker"},
    {"id": 103, "full_name": "Jalen Williams"},
    {"id": 104, "full_name": "Jaylin Williams"},
    {"id": 105, "full_name": "Old Spelling"},
]


class _Resp:
    def __init__(self, content: bytes, status: int = 200):
        self.content = content
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")


@pytest.fixture(autouse=True)
def world(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(headshots, "_ids", None)
    monkeypatch.setattr(headshots, "_ids_rows", -1)
    monkeypatch.setattr(headshots.static_players, "get_players", lambda: STATIC)
    frame = pd.DataFrame({"player_name": ["Jaren Jackson"]})
    monkeypatch.setattr(names, "player_stats", lambda *a, **k: frame)
    calls: list[str] = []

    def fake_get(url: str, timeout: float = 0) -> _Resp:
        calls.append(url)
        return _Resp(b"PNG" + url.encode())
    monkeypatch.setattr(headshots.requests, "get", fake_get)
    return calls


def _boxscores(rows: list[tuple[str, int | None]]) -> None:
    con = duckdb.connect(DB_PATH)
    con.execute("CREATE OR REPLACE TABLE boxscores (name VARCHAR, player_id BIGINT)")
    con.executemany("INSERT INTO boxscores VALUES (?, ?)", rows)
    con.close()


def test_player_id_from_static_list_ignoring_accents_and_case() -> None:
    assert headshots.player_id("Nikola Jokic") == 101
    assert headshots.player_id("NIKOLA JOKIĆ") == 101


def test_player_id_initial_plus_surname_when_unique() -> None:
    assert headshots.player_id("N. Alexander-Walker") == 102
    assert headshots.player_id("J. Williams") is None  # two players fit


def test_unknown_player_has_no_id() -> None:
    assert headshots.player_id("Nobody Atall") is None


def test_player_id_via_stats_spelling(monkeypatch: pytest.MonkeyPatch) -> None:
    # Ambiguous in NBA.com's list, but the stats know only one "J. Williams".
    frame = pd.DataFrame({"player_name": ["Jalen Williams"]})
    monkeypatch.setattr(names, "player_stats", lambda *a, **k: frame)
    assert headshots.player_id("J. Williams") == 103


def test_box_scores_win_over_static_list() -> None:
    _boxscores([("Old Spelling", 999), ("New Rookie", 300), ("No Id Guy", None)])
    assert headshots.player_id("Old Spelling") == 999
    assert headshots.player_id("New Rookie") == 300
    assert headshots.player_id("Nikola Jokić") == 101
    assert headshots.player_id("No Id Guy") is None


def test_id_map_rebuilt_when_box_scores_grow() -> None:
    assert headshots.player_id("New Rookie") is None
    _boxscores([("New Rookie", 300)])
    assert headshots.player_id("New Rookie") == 300


def test_headshot_downloads_once_and_caches_png(data_dir: Path, world: list[str]) -> None:
    first = headshots.headshot("Nikola Jokić")
    assert world == [headshots.URL.format(101)]
    assert (data_dir / "headshots" / "101.png").read_bytes() == first
    assert headshots.headshot("Nikola Jokic") == first
    assert len(world) == 1


def test_headshot_unknown_player_is_none_without_download(world: list[str]) -> None:
    assert headshots.headshot("Nobody Atall") is None
    assert world == []


def test_headshot_http_error_propagates_and_caches_nothing(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(headshots.requests, "get", lambda url, timeout=0: _Resp(b"", 404))
    with pytest.raises(requests.HTTPError):
        headshots.headshot("Nikola Jokić")
    assert not (data_dir / "headshots" / "101.png").exists()


def test_team_logo_downloads_once_by_nba_id_and_caches_svg(data_dir: Path, world: list[str]) -> None:
    first = headshots.team_logo("gsw")
    assert world == [headshots.LOGO_URL.format(1610612744)]
    assert (data_dir / "logos" / "GSW.svg").read_bytes() == first
    assert headshots.team_logo("GSW") == first and len(world) == 1


def test_team_logo_of_an_unknown_team_is_none_without_download(world: list[str]) -> None:
    assert headshots.team_logo("XYZ") is None and world == []
