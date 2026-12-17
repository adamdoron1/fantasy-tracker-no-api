import pytest

from ftna import balance


def _p(pid: str, slot: str = "BN", options: list[str] | None = None, *, playing: bool = True, z: float = 0.0,
       locked: bool = False, dnr: bool = False) -> dict:
    p = {"player_id": pid, "name": f"Player {pid}", "slot": slot, "options": options or ["Util", "BN"],
         "locked": locked, "playing": playing, "z": z}
    if dnr:
        p["dnr"] = True
    return p


# --- head-to-head (no game limits) ---

def test_playing_players_fill_active_slots_and_idle_ones_sit() -> None:
    players = [_p("1", "BN", ["PG", "Util", "BN"]), _p("2", "PG", ["PG", "Util", "BN"], playing=False),
               _p("3", "BN", ["C", "Util", "BN"])]
    out = balance.plan(players, {"PG": 1, "C": 1, "Util": 1, "BN": 3}, None)
    assert out["assign"]["2"] == "BN"
    assert out["assign"]["1"] in ("PG", "Util") and out["assign"]["3"] in ("C", "Util")
    assert out["benched"] == [] and out["idle_active"] == []
    assert sum(out["games"].values()) == 2
    assert out["moves"]["2"] == "BN"


def test_higher_z_plays_when_slots_run_out() -> None:
    players = [_p("lo", z=-1.0), _p("hi", z=3.0), _p("mid", z=1.0)]
    out = balance.plan(players, {"Util": 2, "BN": 3}, None)
    assert out["assign"] == {"lo": "BN", "hi": "Util", "mid": "Util"}
    assert out["benched"] == ["Player lo"]
    assert out["games"] == {"Util": 2}


def test_out_player_with_a_game_is_planned_like_anyone() -> None:
    # Yahoo's Out mark doesn't count (he may play after all): the higher z starts.
    out = balance.plan([{**_p("1", "BN", z=2.0), "out": True}, _p("2", "Util")], {"Util": 1, "BN": 2}, None)
    assert out["assign"] == {"1": "Util", "2": "BN"}
    assert out["benched"] == ["Player 2"]


def test_players_stay_put_when_nothing_gained() -> None:
    players = [_p("1", "Util"), _p("2", "BN", playing=False)]
    out = balance.plan(players, {"Util": 2, "BN": 2}, None)
    assert out["moves"] == {}
    assert out["assign"] == {"1": "Util", "2": "BN"}


def test_do_not_roster_player_always_benched_and_not_reported() -> None:
    players = [_p("star", "Util", z=5.0, dnr=True), _p("scrub", z=-2.0)]
    out = balance.plan(players, {"Util": 2, "BN": 2}, None)
    assert out["assign"] == {"star": "BN", "scrub": "Util"}
    assert out["benched"] == [] and out["idle_active"] == []
    assert out["games"] == {"Util": 1}


def test_locked_and_il_players_stay_and_take_their_slot() -> None:
    players = [_p("locked", "Util", locked=True, z=-5.0), _p("il", "IL", ["IL", "Util", "BN"], z=9.0, playing=False),
               _p("free", z=5.0)]
    out = balance.plan(players, {"Util": 1, "IL": 1, "BN": 3}, None)
    assert out["assign"] == {"locked": "Util", "il": "IL", "free": "BN"}
    assert out["benched"] == ["Player free"]
    assert out["games"] == {"Util": 1}  # the locked player's game counts


def test_locked_idle_player_in_active_slot_is_reported() -> None:
    out = balance.plan([_p("1", "Util", locked=True, playing=False)], {"Util": 1, "BN": 1}, None)
    assert out["idle_active"] == ["Player 1"]
    assert out["games"] == {}


def test_no_eligible_slot_raises() -> None:
    with pytest.raises(ValueError, match="eligible"):
        balance.plan([_p("1", options=["PG"]), _p("2", options=["PG"])], {"PG": 1, "BN": 0}, None)


# --- roto with Max Games ---

def test_game_goes_where_it_raises_played_over_max_least() -> None:
    players = [_p("1", "BN", ["C", "Util", "BN"])]
    max_games = {"C": {"played": 80, "max": 164}, "Util": {"played": 60, "max": 164}}
    out = balance.plan(players, {"C": 2, "Util": 2, "BN": 1}, max_games)
    assert out["assign"]["1"] == "Util"
    max_games = {"C": {"played": 50, "max": 164}, "Util": {"played": 60, "max": 164}}
    assert balance.plan(players, {"C": 2, "Util": 2, "BN": 1}, max_games)["assign"]["1"] == "C"


def test_position_at_max_gets_no_more_games() -> None:
    players = [_p("1", "BN", ["C", "BN"], z=2.0), _p("2", "BN", ["C", "BN"], z=1.0)]
    out = balance.plan(players, {"C": 2, "BN": 2}, {"C": {"played": 163, "max": 164}})
    assert out["games"] == {"C": 1}
    assert out["assign"]["1"] == "C"
    assert out["benched"] == ["Player 2"]


def test_full_position_falls_back_to_util() -> None:
    players = [_p("1", "C", ["C", "Util", "BN"])]
    max_games = {"C": {"played": 164, "max": 164}, "Util": {"played": 100, "max": 164}}
    out = balance.plan(players, {"C": 1, "Util": 1, "BN": 1}, max_games)
    assert out["moves"] == {"1": "Util"}
    assert out["games"] == {"Util": 1}


def test_locked_game_counts_toward_max() -> None:
    # The locked C fills the last C game, so the free C has nowhere to count.
    players = [_p("lk", "C", ["C", "BN"], locked=True), _p("fr", "BN", ["C", "BN"])]
    out = balance.plan(players, {"C": 2, "BN": 2}, {"C": {"played": 163, "max": 164}})
    assert out["games"] == {"C": 1}
    assert out["benched"] == ["Player fr"]
