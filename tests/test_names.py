import pandas as pd
import pytest

from ftna import names

STATS_NAMES = [
    "Jaren Jackson", "Nickeil Alexander-Walker", "Nikola Jokic", "PJ Washington",
    "Jalen Williams", "Jaylin Williams", "Robert Williams III", "Luka Doncic",
]


@pytest.fixture(autouse=True)
def stats(monkeypatch: pytest.MonkeyPatch) -> pd.DataFrame:
    frame = pd.DataFrame({"player_name": STATS_NAMES})
    monkeypatch.setattr(names, "player_stats", lambda *a, **k: frame)
    return frame


@pytest.mark.parametrize("yahoo, expected", [
    ("Jaren Jackson Jr.", "Jaren Jackson"),          # suffix dropped
    ("Robert Williams", "Robert Williams III"),      # suffix only in the stats
    ("Nikola Jokić", "Nikola Jokic"),                # accents
    ("Luka Dončić", "Luka Doncic"),
    ("P.J. Washington", "PJ Washington"),            # periods
    ("N. Alexander-Walker", "Nickeil Alexander-Walker"),  # initial + surname
    ("  nikola   JOKIC ", "Nikola Jokic"),           # case and spacing
])
def test_to_stats_name_matches_yahoo_spelling(yahoo: str, expected: str) -> None:
    assert names.to_stats_name(yahoo) == expected


def test_ambiguous_initial_keeps_yahoo_name() -> None:
    assert names.to_stats_name("J. Williams") == "J. Williams"


def test_unknown_player_keeps_yahoo_name() -> None:
    assert names.to_stats_name("Nobody Atall") == "Nobody Atall"


def test_initial_must_match_first_letter() -> None:
    assert names.to_stats_name("K. Alexander-Walker") == "K. Alexander-Walker"


def test_unmatched_lists_only_unknown_names_sorted() -> None:
    assert names.unmatched(["Zed Unknown", "Nikola Jokić", "Abe Unknown", "J. Williams"]) == [
        "Abe Unknown", "J. Williams", "Zed Unknown"]


def test_translate_roster_keeps_yahoo_name_and_other_fields() -> None:
    out = names.translate_roster([{"name": "Jaren Jackson Jr.", "player_id": "7", "selected_position": "PF"}])
    assert out == [{"name": "Jaren Jackson", "yahoo_name": "Jaren Jackson Jr.", "player_id": "7",
                    "selected_position": "PF"}]


def test_translate_league_translates_every_roster_without_mutating_input() -> None:
    data = {"league_id": "900", "teams": {
        "1": {"name": "Alpha", "roster": [{"name": "Nikola Jokić"}]},
        "2": {"name": "Beta"},
    }}
    out = names.translate_league(data)
    assert out["teams"]["1"]["roster"] == [{"name": "Nikola Jokic", "yahoo_name": "Nikola Jokić"}]
    assert out["teams"]["2"] == {"name": "Beta", "roster": []}
    assert data["teams"]["1"]["roster"] == [{"name": "Nikola Jokić"}]
    assert names.translate_league(None) is None


def test_matcher_rebuilt_when_stats_frame_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert names.to_stats_name("Brand New") == "Brand New"
    frame = pd.DataFrame({"player_name": ["Brand New Jr."]})
    monkeypatch.setattr(names, "player_stats", lambda *a, **k: frame)
    assert names.to_stats_name("Brand New") == "Brand New Jr."
