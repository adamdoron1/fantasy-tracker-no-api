"""Planning one day's lineup so games are spread evenly across positions.

A head-to-head league has no game limits, so there it only fills the active
slots with players who have a game (max_games=None skips step 3).

Every player goes into one slot (Yahoo requires it), solved as an assignment
problem with costs in strict priority order:

1. A playing player in an active slot counts a game; place as many as possible.
2. When more players play than there are slots, the higher values play (Set lineups: Punt $ under
   my punt, else Actual $; a player without a value: his total z).
3. Each game goes where it raises Played / Max least. Max already counts every
   slot of a position (C 164 with two C slots), so C takes twice PG's games.
4. Players without a game go to the bench. BN takes any number of
   players (Yahoo leaves active slots empty rather than overfill), so all of
   them fit there.
5. Otherwise keep players where they are.

A Yahoo status (Out, injured...) doesn't matter: a player with a game is planned like
anyone else (Out players sometimes play after all); benching him is left to a watcher or by hand.

Locked players (game started), IL players and players pinned to a slot by hand stay put. A player marked "do
not roster" goes to BN whether he plays or not. A position at its Max gets no
more games, since Yahoo stops counting them.
"""
import numpy as np
from scipy.optimize import linear_sum_assignment

ACTIVE = ["PG", "SG", "G", "SF", "PF", "F", "C", "Util"]
INACTIVE = {"BN", "IL", "IL+", "NA"}

_GAME = 1e8        # value of counting a game (beats any difference in value, reserve bonus included)
_Z = 1e4           # per unit of value (dollars or total z), for who plays when slots run out
_BENCH = 1.0       # value of a player without a game sitting on BN
_MOVE = 1e-3       # cost of moving a player for no gain
_FORBIDDEN = 1e12  # slot not offered to this player


def plan(players: list[dict], slot_counts: dict[str, int], max_games: dict[str, dict[str, int]] | None) -> dict:
    """Plan a lineup.

    players: [{player_id, name, slot, options, locked, playing, z, value?, dnr?, pin?}],
        where options are the slots Yahoo offers him, playing means he has a
        game, value (default z) ranks who plays when slots run out, dnr marks a
        player never to put in an active slot, and pin is a slot picked by hand
        (he's put there and stays, like a locked player).
    slot_counts: {slot: count} for every slot type. BN's count is ignored: the
        bench holds whoever isn't in an active or IL slot.
    max_games: {slot: {"played", "max"}} from the Maximum Games table, or None
        in a league without game limits (head-to-head): no balancing then.

    Returns {"assign": {player_id: slot}, "moves": {player_id: slot} (changed
    only), "games": {slot: games added today}, "benched": [names of playing
    players left without an active slot], "idle_active": [names of players
    without a game left in an active slot; expected to stay empty]}.
    """
    current = {p["player_id"]: p["slot"] for p in players}
    players = [{**p, "slot": p["pin"], "locked": True} if p.get("pin") and not p["locked"] else p for p in players]
    fixed = [p for p in players if p["locked"] or p["slot"] in ("IL", "IL+", "NA")]
    # A do-not-roster player can only go to BN, and his game doesn't count.
    free = [p if not p.get("dnr") else {**p, "options": ["BN"], "playing": False}
            for p in players if p not in fixed]

    # Slot instances still open after the fixed players take theirs.
    open_counts = dict(slot_counts)
    open_counts["BN"] = len(players)  # room on the bench for everyone
    played = {s: m["played"] for s, m in (max_games or {}).items()}
    for p in fixed:
        if open_counts.get(p["slot"], 0) > 0:
            open_counts[p["slot"]] -= 1
        if p["slot"] in ACTIVE and p["playing"]:
            played[p["slot"]] = played.get(p["slot"], 0) + 1  # his game today counts already
    instances = [(s, k) for s, n in open_counts.items() for k in range(n)]
    if len(instances) < len(free):
        raise ValueError(f"{len(free)} players to place but only {len(instances)} open slots")

    cost = np.zeros((len(free), len(instances)))
    for i, p in enumerate(free):
        plays = p["playing"]
        for j, (s, k) in enumerate(instances):
            if s not in p["options"]:
                c = _FORBIDDEN
            elif s in ACTIVE and plays:
                m = max_games.get(s) if max_games is not None else None
                if max_games is None:
                    c = -_GAME - _Z * p.get("value", p["z"])  # any active slot counts the game equally
                elif m and played.get(s, 0) + k < m["max"]:
                    # The k-th extra game in s today, valued at the ratio it brings s to.
                    c = -_GAME - _Z * p.get("value", p["z"]) + (played.get(s, 0) + k + 1) / m["max"]
                else:
                    c = 0.0  # position full (or unknown): the game wouldn't count
            elif s == "BN" and not plays:
                c = -_BENCH
            else:
                c = 0.0
            if s != p["slot"]:
                c += _MOVE
            cost[i, j] = c
    rows, cols = linear_sum_assignment(cost)
    if any(cost[i, j] >= _FORBIDDEN for i, j in zip(rows, cols)):
        raise ValueError("No lineup fits every player's eligible slots")

    assign = {p["player_id"]: p["slot"] for p in fixed}
    games: dict[str, int] = {}
    benched = []
    for i, j in zip(rows, cols):
        p, slot = free[i], instances[j][0]
        assign[p["player_id"]] = slot
        if p.get("dnr"):
            continue
        if p["playing"]:
            if cost[i, j] < -_GAME / 2:
                games[slot] = games.get(slot, 0) + 1
            else:
                benched.append(p["name"])
    for p in fixed:
        if p["slot"] in ACTIVE and p["playing"]:
            games[p["slot"]] = games.get(p["slot"], 0) + 1
    idle_active = [p["name"] for p in players
                   if not p.get("dnr") and not (p["playing"]) and assign[p["player_id"]] in ACTIVE]
    moves = {pid: s for pid, s in assign.items() if s != current[pid]}
    return {"assign": assign, "moves": moves, "games": games, "benched": benched, "idle_active": idle_active}
