"""Unit tests for the Yahoo page parsers (src/ftna/yahoo_pages.py) on small hand-written pages."""

import json
import re

import pytest
from conftest import fixture_text

from ftna import yahoo_pages as yp
from ftna.config import YAHOO_BASE

TEAM = "yahoo_team.html"  # my team page: Edit column, lineup form, Max Games table
OTHER = "yahoo_team_day_other.html"  # another team's past day: icon cells, short totals row


def _without(html: str, pattern: str) -> str:
    out, n = re.subn(pattern, "", html, flags=re.S)
    assert n, f"fixture no longer contains {pattern!r}"
    return out


# --- URLs ---------------------------------------------------------------------------------------

@pytest.mark.parametrize(("url", "expected"), [
    (yp.home_url(), "/nba"),
    (yp.settings_url("1111"), "/nba/1111/settings"),
    (yp.standings_url("1111"), "/nba/1111/standings?opt_out=1"),
    (yp.standings_chart_url("1111"), "/nba/1111/viewstandingschart"),
    (yp.standings_chart_url("1111", "s", "12"), "/nba/1111/viewstandingschart?mode=s&stat=12&period=S"),
    (yp.team_url("1111", "3"), "/nba/1111/3"),
    (yp.team_url("1111", "3", "2026-11-24"), "/nba/1111/3/team?date=2026-11-24"),
    (yp.teamlog_url("1111", "3"), "/nba/1111/3/teamlog"),
    (yp.matchup_url("2222", 6, "5", "9"), "/nba/2222/matchup?week=6&mid1=5&mid2=9"),
    (yp.lineup_edit_url("/nba/1111/3/editroster"), "/nba/1111/3/editroster"),
])
def test_url_builders(url: str, expected: str) -> None:
    assert url == YAHOO_BASE + expected


def test_lineup_edit_url_keeps_absolute_action() -> None:
    action = "https://basketball.fantasysports.yahoo.com/nba/1111/3/editroster"
    assert yp.lineup_edit_url(action) == action


def test_team_players_url_filters_by_yahoo_team_id() -> None:
    url = yp.team_players_url("1111", "MIA")
    assert url.startswith(f"{YAHOO_BASE}/nba/1111/players?")
    assert "eteam=ET_14&" in url and "status=ALL" in url


# --- login state ------------------------------------------------------------------------------

@pytest.mark.parametrize(("final_url", "expected"), [
    ("https://login.yahoo.com/?done=https%3A%2F%2Fbasketball.fantasysports.yahoo.com", True),
    ("https://basketball.fantasysports.yahoo.com/nba/1111/3", False),
    ("", False),
    (None, False),
])
def test_is_login_page(final_url: str | None, expected: bool) -> None:
    assert yp.is_login_page(final_url) is expected


def test_is_signed_out_spots_sign_in_link() -> None:
    assert yp.is_signed_out('<div><a href="https://login.yahoo.com/">\n  Sign in\n</a></div>')
    assert not yp.is_signed_out(fixture_text(TEAM))  # "Sign Out" link: signed in
    assert not yp.is_signed_out("<p>Sign in to see more</p>")  # not a link label by itself


@pytest.mark.parametrize(("day", "snapshot"), [
    ("2026-11-24", "2026-11-25"),
    ("2026-10-31", "2026-11-01"),
    ("2026-12-31", "2027-01-01"),
])
def test_chart_day_to_snapshot_day_is_the_next_morning(day: str, snapshot: str) -> None:
    assert yp.chart_day_to_snapshot_day(day) == snapshot


# --- home and settings ------------------------------------------------------------------------

def test_parse_home_finds_my_team_in_each_league() -> None:
    leagues = yp.parse_home(fixture_text("yahoo_home.html"))
    assert leagues == [
        # "My Team" / "Standings" links don't rename anything
        {"league_id": "1111", "league_name": "Hoops Club", "team_name": "Dunk Tank", "team_id": "3"},
        # head-to-head card: "League" is a generic label; my team is the first named team link,
        # not this week's opponent (9) linked after it
        {"league_id": "2222", "league_name": "Weekend Warriors", "team_name": "Fast Breakers", "team_id": "5"},
    ]  # 3333 has no team link of mine: left out


def test_parse_settings_reads_rows_and_definition_lists() -> None:
    raw = yp.parse_settings(fixture_text("yahoo_settings.html"))
    assert raw["League Name"] == "Hoops Club"  # first value wins over the later <dt>
    assert raw["Max Games Played"] == "82 per position"  # from the <dl>
    assert "A note spanning the table" not in raw


def test_interpret_settings_picks_what_the_tracker_needs() -> None:
    settings = yp.interpret_settings(yp.parse_settings(fixture_text("yahoo_settings.html")))
    assert settings["name"] == "Hoops Club"
    assert settings["scoring_type"] == "Rotisserie"
    assert settings["num_teams"] == 12
    assert settings["max_games_played"] == 82
    assert settings["roster_positions"] == {"PG": 1, "SG": 1, "G": 1, "SF": 1, "PF": 1, "F": 1, "C": 2,
                                            "Util": 2, "BN": 2, "IL": 1, "IL+": 1}


def test_interpret_settings_leaves_out_missing_settings() -> None:
    raw = {"Max Teams": "no limit", "Something else": "x"}
    assert yp.interpret_settings(raw) == {"raw": raw}


# --- standings --------------------------------------------------------------------------------

def test_parse_standings_reads_teams_points_and_stats() -> None:
    result = yp.parse_standings(fixture_text("yahoo_standings.html"), "1111")
    assert result["teams"] == {"3": "Dunk Tank", "7": "Brick Layers", "12": "Free Throw Merchants"}

    # the points table: "Total" despite its icon glyph, floats, no Rank/Team columns
    assert result["points"]["3"] == {"FG%": 3.0, "FT%": 2.5, "3PTM": 3.0, "PTS": 3.0, "REB": 2.0, "AST": 3.0,
                                     "ST": 1.0, "BLK": 3.0, "TO": 1.0, "Total": 21.5}
    assert result["points"]["12"]["Total"] == 14.0

    # the stats table (with GP and rates); values stay as Yahoo shows them
    assert [row["team_id"] for row in result["stats"]] == ["3", "7", "12"]
    assert result["stats"][0] == {
        "team_id": "3", "Team": "Dunk Tank", "GP": "197", "FG_RAW": "1,301/2,816", "FG%": ".462",
        "FT_RAW": "601/749", "FT%": ".802", "3PTM": "410", "PTS": "3,445", "REB": "1,053", "AST": "864",
        "ST": "223", "BLK": "124", "TO": "489",
    }


def test_parse_standings_aligns_columns_from_the_right() -> None:
    # an extra leading cell (e.g. a movement arrow) doesn't shift the stat columns
    html = fixture_text("yahoo_standings.html").replace("<td>1.</td>", "<td>&#xe010;</td><td>1.</td>")
    result = yp.parse_standings(html, "1111")
    assert result["stats"][0]["GP"] == "197" and result["stats"][0]["TO"] == "489"
    assert result["points"]["3"]["Total"] == 21.5


def test_parse_standings_skips_a_points_table_without_numbers() -> None:
    # before any games, the points look like "-": not taken as points, and that table isn't stats either
    head = "".join(f"<th>{h}</th>" for h in ["Rank", "Team", "FG%", "PTS", "Total"])
    html = (f"<table><thead><tr>{head}</tr></thead><tbody>"
            '<tr><td>1.</td><td><a href="/nba/1111/3">Dunk Tank</a></td><td>-</td><td>-</td><td>-</td></tr>'
            "</tbody></table>")
    result = yp.parse_standings(html, "1111")
    assert result == {"teams": {"3": "Dunk Tank"}, "stats": [], "points": {}}


def test_parse_standings_needs_rates_to_call_a_table_stats() -> None:
    # FG% and PTS headers whose FG% column holds ranks, not rates
    head = "".join(f"<th>{h}</th>" for h in ["Team", "GP", "FG%", "PTS"])
    html = (f"<table><thead><tr>{head}</tr></thead><tbody>"
            '<tr><td><a href="/nba/1111/3">Dunk Tank</a></td><td>10</td><td>3</td><td>250</td></tr>'
            "</tbody></table>")
    assert yp.parse_standings(html, "1111")["stats"] == []


def test_parse_standings_ignores_other_leagues_and_pages_without_tables() -> None:
    assert yp.parse_standings(fixture_text("yahoo_standings.html"), "9999") == {"teams": {}, "stats": [], "points": {}}
    assert yp.parse_standings("<html><body>Maintenance</body></html>", "1111") == {"teams": {}, "stats": [], "points": {}}


def test_parse_team_names_skips_generic_and_foreign_links() -> None:
    names = yp.parse_team_names(fixture_text(TEAM), "1111")
    # "My Team" and "12" link texts aren't names; /teamlog isn't a team link; 2222 is another league
    assert names == {"3": "Dunk Tank", "7": "Brick Layers", "12": "Free Throw Merchants"}


@pytest.mark.parametrize(("title", "league", "expected"), [
    ("Hoops Club - Dunk Tank | Fantasy Basketball | Yahoo! Sports", "Hoops Club", "Dunk Tank"),
    ("Hoops - Club - Dunk Tank | Fantasy Basketball", "Hoops - Club", "Dunk Tank"),  # " - " in the league
    ("Hoops Club - Dunk - Tank | Fantasy Basketball", "", "Dunk - Tank"),  # unknown league: first " - "
    ("Hoops Club - Dunk Tank | Fantasy Basketball", "Another League", "Dunk Tank"),
    ("Team Log | Fantasy Basketball | Yahoo! Sports", "Hoops Club", None),
])
def test_parse_team_page_name(title: str, league: str, expected: str | None) -> None:
    assert yp.parse_team_page_name(f"<html><head><title>{title}</title></head></html>", league) == expected


def test_parse_team_page_name_without_title() -> None:
    assert yp.parse_team_page_name("<html><body></body></html>", "Hoops Club") is None


# --- rosters ----------------------------------------------------------------------------------

def test_parse_roster_on_my_team_page() -> None:
    roster = yp.parse_roster(fixture_text(TEAM))
    assert roster == [
        {"name": "Jamal Murray", "player_id": "5638", "selected_position": "PG", "eligible_positions": ["PG", "SG"],
         "editorial_team_abbr": "DEN", "status": ""},  # the "Player Note" link isn't a second player
        {"name": "Desmond Bane", "player_id": "6422", "selected_position": "SG", "eligible_positions": ["SG", "SF"],
         "editorial_team_abbr": "ORL", "status": "GTD"},
        {"name": "Jalen Duren", "player_id": "6703", "selected_position": "C", "eligible_positions": ["C"],
         "editorial_team_abbr": "DET", "status": ""},
        {"name": "Austin Reaves", "player_id": "6606", "selected_position": "BN",
         "eligible_positions": ["PG", "SG", "SF"], "editorial_team_abbr": "LAL", "status": ""},
        {"name": "Stephon Castle", "player_id": "10290", "selected_position": "IL", "eligible_positions": ["PG", "SG"],
         "editorial_team_abbr": "SAS", "status": "O"},
    ]  # the (Empty) G spot is no player


def test_parse_roster_on_another_teams_page() -> None:
    roster = {p["name"]: p for p in yp.parse_roster(fixture_text(OTHER))}
    assert list(roster) == ["Tyrese Maxey", "LaMelo Ball", "Jalen Duren", "Donovan Mitchell", "Kevin Durant",
                            "Kawhi Leonard"]
    assert roster["Tyrese Maxey"]["selected_position"] == "PG"
    assert roster["Tyrese Maxey"]["status"] == "O"
    assert roster["Kawhi Leonard"]["selected_position"] == "IL"
    assert roster["Kevin Durant"]["eligible_positions"] == ["SF", "PF"]


@pytest.mark.parametrize(("cell", "status"), [
    ("PHI - C INJ", "INJ"),  # no status element: the text after the team
    ("DTD", "DTD"),  # no team text at all
    ("PHI - C", ""),
])
def test_parse_roster_status_text_fallback(cell: str, status: str) -> None:
    html = (f'<table><tr><td>C</td><td><a href="https://sports.yahoo.com/nba/players/4612">Joel Embiid</a> {cell}'
            "</td></tr></table>")
    [player] = yp.parse_roster(html)
    assert player["status"] == status


def test_parse_roster_lists_a_player_once() -> None:
    row = '<tr><td>C</td><td><a href="/nba/players/4612">Joel Embiid</a> PHI - C</td></tr>'
    assert len(yp.parse_roster(f"<table>{row}{row}</table>")) == 1


# --- daily stats on team pages ----------------------------------------------------------------

def test_parse_day_games_counts_active_players_with_minutes() -> None:
    # Murray (27:30) and Bane (31) in active spots; Reaves played on BN
    assert yp.parse_day_games(fixture_text(TEAM)) == 2
    # Maxey and Ball ("25:40", in a row with an extra icon cell); Duren 0 minutes, Mitchell "-",
    # Durant on BN
    assert yp.parse_day_games(fixture_text(OTHER)) == 2


def test_daily_parsers_raise_without_min_column() -> None:
    html = fixture_text("yahoo_teamlog.html").replace("MIN*", "TIME")
    with pytest.raises(ValueError):
        yp.parse_day_games(html)
    with pytest.raises(ValueError):
        yp.parse_team_day(html)


def test_parse_team_day_on_my_team_page() -> None:
    day = yp.parse_team_day(fixture_text(TEAM))
    players = {p["name"]: p for p in day["players"]}
    assert list(players) == ["Jamal Murray", "Desmond Bane", "Jalen Duren", "Austin Reaves", "Stephon Castle"]
    assert players["Jamal Murray"] == {
        "name": "Jamal Murray", "player_id": "5638", "slot": "PG", "nba_team": "DEN",
        "line": {"MIN": 27, "FGM": 8, "FGA": 15, "FTM": 4, "FTA": 4, "3PTM": 3, "PTS": 23, "REB": 4, "AST": 7,
                 "ST": 1, "BLK": 0, "TO": 2},  # MIN "27:30" counts 27
        "final": False, "blank": False, "status": "",  # the fixture has no game scores
    }
    assert players["Austin Reaves"]["slot"] == "BN"
    assert set(players["Jalen Duren"]["line"].values()) == {0}  # "-" and "-/-" cells
    assert players["Jalen Duren"]["blank"]
    assert day["totals"] == {"MIN": 0, "FGM": 14, "FGA": 28, "FTM": 6, "FTA": 6, "3PTM": 5, "PTS": 39, "REB": 9,
                             "AST": 10, "ST": 1, "BLK": 1, "TO": 3}


@pytest.mark.parametrize("page", [TEAM, OTHER])
def test_parse_team_day_totals_are_the_active_spots(page: str) -> None:
    day = yp.parse_team_day(fixture_text(page))
    active = [p["line"] for p in day["players"] if p["slot"] not in ("BN", "IL", "IL+", "NA")]
    for key in yp.DAY_LINE[1:]:  # Yahoo leaves the MIN total blank
        assert day["totals"][key] == sum(line[key] for line in active), key


def test_parse_team_day_lines_up_cells_from_the_right() -> None:
    day = yp.parse_team_day(fixture_text(OTHER))
    players = {p["name"]: p for p in day["players"]}
    # LaMelo Ball's row has an extra icon cell before the stats
    assert players["LaMelo Ball"]["slot"] == "SG"
    assert players["LaMelo Ball"]["line"] == {"MIN": 25, "FGM": 8, "FGA": 14, "FTM": 0, "FTA": 0, "3PTM": 6,
                                              "PTS": 22, "REB": 3, "AST": 9, "ST": 2, "BLK": 0, "TO": 4}
    # the totals row has fewer cells than the header
    assert day["totals"]["FGM"] == 16 and day["totals"]["TO"] == 6
    assert "(Empty)" not in players


def test_parse_team_day_without_totals_row() -> None:
    html = _without(fixture_text(TEAM), r"<tr><td></td><td></td><td>Starting Lineup Totals</td>.*?</tr>")
    day = yp.parse_team_day(html)
    assert day["totals"] is None
    assert len(day["players"]) == 5


# --- team log ---------------------------------------------------------------------------------

def test_parse_teamlog_reads_totals_row() -> None:
    assert yp.parse_teamlog(fixture_text("yahoo_teamlog.html")) == {
        "GP": 17, "MIN": 0, "FGM": 100, "FGA": 210, "FTM": 40, "FTA": 50, "3PTM": 30, "PTS": 1270, "REB": 300,
        "AST": 200, "ST": 50, "BLK": 20, "TO": 80,
    }


def test_parse_teamlog_without_totals_raises() -> None:
    html = _without(fixture_text("yahoo_teamlog.html"), r"<tr><td></td><td>Totals</td>.*?</tr>")
    with pytest.raises(ValueError):
        yp.parse_teamlog(html)
    with pytest.raises(ValueError):
        yp.parse_teamlog("<html><body></body></html>")


# --- standings chart --------------------------------------------------------------------------

def test_parse_standings_chart_page() -> None:
    chart = yp.parse_standings_chart(fixture_text("yahoo_chart.html"))
    assert chart["stats"] == {"5": "FG%", "12": "PTS", "19": "TO"}
    assert chart["days"] == {
        "2026-10-31": {"Dunk Tank": "21.5", "Bricks & Mortar": "18"},
        "2026-11-01": {"Dunk Tank": "22", "Bricks & Mortar": "17.5"},
    }


@pytest.mark.parametrize("as_string", [True, False])
def test_parse_standings_chart_ajax_answer(as_string: bool) -> None:
    rows = [{"missing_data_dates": True}, {"Date": "11/02/2026", "Tom &amp; Jerry": "0.471", "Dunk Tank": "0.455"}]
    text = json.dumps({"content": json.dumps(rows) if as_string else rows})
    assert yp.parse_standings_chart(text) == {
        "stats": {}, "days": {"2026-11-02": {"Tom & Jerry": "0.471", "Dunk Tank": "0.455"}},
    }


@pytest.mark.parametrize("text", [
    json.dumps({"error": "not allowed"}),
    json.dumps({"content": None}),
    json.dumps([{"Date": "11/02/2026"}]),
    "<html><body>No chart here</body></html>",
])
def test_parse_standings_chart_without_data_raises(text: str) -> None:
    with pytest.raises(ValueError):
        yp.parse_standings_chart(text)


# --- lineup form ------------------------------------------------------------------------------

def test_parse_lineup_form_fields() -> None:
    form = yp.parse_lineup_form(fixture_text(TEAM))
    assert form["action"] == "/nba/1111/3/editroster"
    assert form["date"] == "2026-11-24"
    # page order; no unchecked checkbox/radio, no disabled select (Duren), no nameless input
    assert form["fields"] == [["date", "2026-11-24"], ["crumb", "fake.crumb"], ["stat1", "S"], ["5638", "PG"],
                              ["0_G", "G"], ["6606", "BN"], ["10290", "IL"]]
    assert form["empty"] == ["G"]


def test_parse_lineup_form_players() -> None:
    players = {p["player_id"]: p for p in yp.parse_lineup_form(fixture_text(TEAM))["players"]}
    assert players["5638"] == {"player_id": "5638", "name": "Jamal Murray", "slot": "PG",
                               "options": ["PG", "G", "Util", "BN"], "locked": False, "opponent": "@LAL",
                               "nba_team": "DEN", "status": ""}
    assert players["10290"]["opponent"] == ""  # no game
    assert players["10290"]["status"] == "O"
    # no dropdown (game started) and a disabled dropdown: locked, slot from the roster
    assert players["6422"] == {"player_id": "6422", "name": "Desmond Bane", "slot": "SG", "options": [],
                               "locked": True, "opponent": "vs BOS", "nba_team": "ORL", "status": "GTD"}
    assert players["6703"]["locked"] and players["6703"]["slot"] == "C"
    assert players["6703"]["opponent"] == ""  # "-"
    assert set(players) == {"5638", "6422", "6703", "6606", "10290"}


def test_parse_lineup_form_found_by_action() -> None:
    html = fixture_text(TEAM).replace('id="roster-edit-form" ', "")
    assert yp.parse_lineup_form(html)["action"] == "/nba/1111/3/editroster"


def test_parse_lineup_form_none_without_form() -> None:
    assert yp.parse_lineup_form(fixture_text(OTHER)) is None


def test_lineup_body_applies_moves_in_place() -> None:
    form = yp.parse_lineup_form(fixture_text(TEAM))
    body = yp.lineup_body(form, {"6606": "Util", "5638": "BN"})
    assert body == [["date", "2026-11-24"], ["crumb", "fake.crumb"], ["stat1", "S"], ["5638", "BN"],
                    ["0_G", "G"], ["6606", "Util"], ["10290", "IL"]]
    assert yp.lineup_body(form, {}) == form["fields"]


@pytest.mark.parametrize(("moves", "message"), [
    ({"9999": "BN"}, "isn't on this lineup"),
    ({"6422": "BN"}, "locked"),
    ({"10290": "PG"}, "can't go in PG"),
])
def test_lineup_body_rejects_impossible_moves(moves: dict[str, str], message: str) -> None:
    form = yp.parse_lineup_form(fixture_text(TEAM))
    with pytest.raises(ValueError, match=message):
        yp.lineup_body(form, moves)


def test_parse_max_games() -> None:
    # "Projected" like "76 (+1)" is ignored; the "Total" row with "-" is skipped
    assert yp.parse_max_games(fixture_text(TEAM)) == {
        "PG": {"played": 13, "max": 75}, "C": {"played": 30, "max": 164}, "Util": {"played": 56, "max": 225},
    }
    assert yp.parse_max_games(fixture_text(OTHER)) == {}


# --- head-to-head matchups --------------------------------------------------------------------

def test_parse_matchup_link() -> None:
    assert yp.parse_matchup_link(fixture_text(TEAM), "1111") == {"week": 6, "mid1": "3", "mid2": "7"}
    assert yp.parse_matchup_link('<a href="/nba/1111/matchup?week=12&mid1=3&mid2=10">x</a>', "1111") == {
        "week": 12, "mid1": "3", "mid2": "10"}
    assert yp.parse_matchup_link(fixture_text(TEAM), "2222") is None


def test_parse_matchup_reads_dates_and_team_stats() -> None:
    result = yp.parse_matchup(fixture_text("yahoo_matchup.html"), "2222", ["5", "9"], 2026)
    assert result["dates"] == ("2026-12-29", "2027-01-04")  # the week crosses New Year
    assert set(result["stats"]) == {"5", "9"}  # by team link, though 9 is listed first
    assert result["stats"]["5"] == {"FG_RAW": "92/193", "FG%": ".477", "FT_RAW": "32/36", "FT%": ".889",
                                    "3PTM": "28", "PTS": "1,244", "REB": "57", "AST": "37", "ST": "10",
                                    "BLK": "8", "TO": "25"}
    assert result["stats"]["9"]["PTS"] == "167"


def test_parse_matchup_without_team_links_uses_given_order() -> None:
    html = re.sub(r"</?a[^>]*>", "", fixture_text("yahoo_matchup.html"))
    stats = yp.parse_matchup(html, "2222", ["5", "9"], 2026)["stats"]
    assert stats["5"]["PTS"] == "167" and stats["9"]["PTS"] == "1,244"


def test_parse_matchup_without_dates_or_table() -> None:
    html = "<html><body><h2>Week 1: Oct 20 - 26</h2></body></html>"
    assert yp.parse_matchup(html, "2222", ["5", "9"], 2026) == {"dates": ("2026-10-20", "2026-10-26"), "stats": {}}
    assert yp.parse_matchup("<p>Week 6</p>", "2222", ["5", "9"], 2026)["dates"] is None
