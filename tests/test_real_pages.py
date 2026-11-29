"""The parsers over the developer's own Yahoo downloads (data/raw, gitignored).

Skipped where the folder or the matching pages are missing. These check invariants, not values.
"""

import re
from pathlib import Path

import pytest
from conftest import REAL_RAW

from ftna import yahoo_pages as yp

INACTIVE = {"BN", "IL", "IL+", "NA"}


def _pages(pattern: str) -> list[Path]:
    return sorted(REAL_RAW.glob(pattern)) if REAL_RAW.is_dir() else []


def _params(pattern: str) -> list:
    files = _pages(pattern)
    if not files:
        return [pytest.param(None, marks=pytest.mark.skip(reason=f"no {pattern} in {REAL_RAW}"))]
    return [pytest.param(f, id=f.name) for f in files]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _complete(html: str) -> bool:
    """Yahoo sometimes cuts a page off: a whole page ends in </html> (and a comment)."""
    return "</html>" in html[-3000:]


def _league(path: Path) -> str:
    return re.match(r"[a-z_]+?_(\d+)", path.stem)[1]


@pytest.mark.parametrize("path", _params("standings_*.html"))
def test_standings_have_stats_and_points_for_every_team(path: Path) -> None:
    result = yp.parse_standings(_read(path), _league(path))
    teams = set(result["teams"])
    assert len(teams) >= 2
    assert {row["team_id"] for row in result["stats"]} == teams
    assert set(result["points"]) == teams
    for row in result["stats"]:
        assert 0 <= float(row["FG%"].rstrip("*")) <= 1  # "*": a stat note on tied rates
    for points in result["points"].values():
        assert points["Total"] == pytest.approx(sum(v for k, v in points.items() if k != "Total"))


@pytest.mark.parametrize("path", _params("team_*.html"))
def test_team_pages_have_a_roster(path: Path) -> None:
    html = _read(path)
    roster = yp.parse_roster(html)
    assert roster, "no players"
    assert len({p["player_id"] for p in roster}) == len(roster)
    for p in roster:
        assert p["selected_position"] in yp.SLOTS, p
        assert set(p["eligible_positions"]) <= yp.SLOTS, p


def _daily_pages() -> list:
    params = _params("team_*.html") + _params("day_games_*.html")
    return [p for p in params if p.values[0] is not None] or params[:1]


@pytest.mark.parametrize("path", _daily_pages())
def test_team_day_totals_are_the_sum_of_active_spots(path: Path) -> None:
    html = _read(path)
    if not _complete(html):
        pytest.skip("page cut off")
    day = yp.parse_team_day(html)
    assert day["totals"] is not None
    active = [p["line"] for p in day["players"] if p["slot"] not in INACTIVE]
    for key in yp.DAY_LINE[1:]:  # Yahoo leaves the MIN total blank
        assert day["totals"][key] == sum(line[key] for line in active), key
    assert yp.parse_day_games(html) <= len(active)


@pytest.mark.parametrize("path", _params("day_games_*.html"))
def test_day_games_pages_parse(path: Path) -> None:
    html = _read(path)
    games = yp.parse_day_games(html)
    assert 0 <= games <= sum(p["slot"] not in INACTIVE for p in yp.parse_team_day(html)["players"])


@pytest.mark.parametrize("path", _params("stattracker_*_log*.html"))
def test_teamlog_totals_are_consistent(path: Path) -> None:
    html = _read(path)
    if not _complete(html):
        pytest.skip("page cut off")
    totals = yp.parse_teamlog(html)
    assert all(v >= 0 for v in totals.values()), totals
    assert totals["FGM"] <= totals["FGA"] and totals["FTM"] <= totals["FTA"], totals
    assert totals["3PTM"] <= totals["FGM"], totals


@pytest.mark.parametrize("path", _params("chart_*.html"))
def test_standings_chart_pages(path: Path) -> None:
    html = _read(path)
    if 'data-default-chart-data="[' not in html:  # no chart for this stat (e.g. "null" for GP)
        with pytest.raises(ValueError):
            yp.parse_standings_chart(html)
        return
    chart = yp.parse_standings_chart(html)
    assert chart["days"]
    for day, teams in chart["days"].items():
        assert yp.chart_day_to_snapshot_day(day) > day
        assert teams
        assert all(v == "-" or float(v) >= 0 for v in teams.values()), teams  # "-": no value that day


@pytest.mark.parametrize("path", _params("lineup_*.html") + _params("team_*.html"))
def test_lineup_forms_are_consistent(path: Path) -> None:
    html = _read(path)
    form = yp.parse_lineup_form(html)
    if form is None:
        pytest.skip("no lineup form on this page")
    assert form["action"].endswith("/editroster")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", form["date"])
    ids = [p["player_id"] for p in form["players"]]
    assert len(ids) == len(set(ids))
    for p in form["players"]:
        assert p["locked"] or p["slot"] in p["options"], p
    assert yp.lineup_body(form, {}) == form["fields"]
    assert set(form["empty"]) <= yp.SLOTS


@pytest.mark.parametrize("path", _params("team_*.html"))
def test_max_games_table(path: Path) -> None:
    max_games = yp.parse_max_games(_read(path))
    for slot, counts in max_games.items():
        assert slot in yp.SLOTS
        assert counts["played"] >= 0 and counts["max"] > 0


@pytest.mark.parametrize("path", _params("home.html"))
def test_home_page_lists_leagues(path: Path) -> None:
    leagues = yp.parse_home(_read(path))
    assert leagues
    for lg in leagues:
        assert lg["league_id"].isdigit() and lg["team_id"].isdigit() and lg["team_name"]


@pytest.mark.parametrize("path", _params("settings_*.html"))
def test_settings_pages(path: Path) -> None:
    settings = yp.interpret_settings(yp.parse_settings(_read(path)))
    assert settings.get("name")
    assert settings.get("num_teams", 0) >= 2
    assert sum(settings["roster_positions"].values()) >= 10


@pytest.mark.parametrize("path", _params("matchup_*.html"))
def test_matchup_pages(path: Path) -> None:
    result = yp.parse_matchup(_read(path), _league(path), ["1", "2"], 2026)
    assert len(result["stats"]) == 2
    for stats in result["stats"].values():
        assert "PTS" in stats
