"""Which Yahoo Fantasy pages to download, and how to read them.

The parsers go by links and table headers rather than Yahoo's CSS class
names: a team is any link to /nba/<league>/<team>, a player is any link to a
Yahoo player profile, and a stat column is found by its header text.
"""
import html as html_lib
import json
import re
from datetime import date, timedelta
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from ftna.config import YAHOO_BASE

SLOTS = {"PG", "SG", "G", "SF", "PF", "F", "C", "Util", "BN", "IL", "IL+", "NA"}
_POSITIONS = r"(?:PG|SG|G|SF|PF|F|C)"
_TEAM_POS_RE = re.compile(rf"\b([A-Z]{{2,4}})\s+-\s+({_POSITIONS}(?:,\s*{_POSITIONS})*)\b")
_STATUS_RE = re.compile(r"\b(INJ|O|DTD|GTD|Q|D|P|SUSP|NA|IR\+?)\b")
_PLAYER_LINK_RE = re.compile(r"/nba/players/(\d+)")

# Header text on the standings page -> column name the tracker expects.
STAT_HEADERS = {
    "GP": "GP", "FGM/A": "FG_RAW", "FG%": "FG%", "FTM/A": "FT_RAW", "FT%": "FT%",
    "3PTM": "3PTM", "PTS": "PTS", "REB": "REB", "AST": "AST", "ST": "ST",
    "STL": "ST", "BLK": "BLK", "TO": "TO",
}


def home_url() -> str:
    return f"{YAHOO_BASE}/nba"


def settings_url(league_id: str) -> str:
    return f"{YAHOO_BASE}/nba/{league_id}/settings"


def standings_url(league_id: str) -> str:
    # The default "Live Standings" page fills itself in with JavaScript, so its
    # HTML has no table. opt_out=1 serves the classic page instead. Note that
    # Yahoo remembers the choice: the site shows classic standings until Live
    # Standings is turned back on.
    return f"{YAHOO_BASE}/nba/{league_id}/standings?opt_out=1"


# The standings chart (Standings > Chart View > Interactive): each team's roto points, or with mode=s
# a category's stat value, for every day of the season. The page itself carries the season's total
# points; the page's own script asks for the other charts with an "Ajax-Request: true" header and
# gets {"content": "<the same list as JSON>"} back.
CHART_AJAX_HEADERS = {"Ajax-Request": "true"}


def standings_chart_url(league_id: str, mode: str = "", stat: str = "") -> str:
    base = f"{YAHOO_BASE}/nba/{league_id}/viewstandingschart"
    return f"{base}?mode={mode}&stat={stat}&period=S" if mode else base


_CHART_DATA_RE = re.compile(r'data-default-chart-data="(\[.*?\])"', re.S)
_CHART_STAT_RE = re.compile(r'data-url-param-name="stat" data-url-param-value="(\w+)"[^>]*>([^<]+)<')


def parse_standings_chart(text: str) -> dict:
    """{"stats": {stat id: label} (only from the page), "days": {YYYY-MM-DD: {team name: value}}}.

    A day is Yahoo's date: the standings after that day's games. Raises ValueError if there's no chart.
    """
    stats: dict[str, str] = {}
    content = None
    try:
        reply = json.loads(text)
        content = reply.get("content") if isinstance(reply, dict) else None
        if content is None:
            raise ValueError(f"the chart answer has no data: {text[:200]}")
    except json.JSONDecodeError:
        m = _CHART_DATA_RE.search(text)
        if m is None:
            raise ValueError("no chart data on the page")
        content = html_lib.unescape(m[1])
        stats = {sid: html_lib.unescape(label).strip() for sid, label in _CHART_STAT_RE.findall(text)}
    rows = json.loads(content) if isinstance(content, str) else content
    days: dict[str, dict[str, str]] = {}
    for row in rows or []:
        if "Date" not in row:
            continue  # the first entry says whether days are missing
        mm, dd, yyyy = row["Date"].split("/")
        days[f"{yyyy}-{mm}-{dd}"] = {html_lib.unescape(k): v for k, v in row.items() if k != "Date"}
    return {"stats": stats, "days": days}


def chart_day_to_snapshot_day(day: str) -> str:
    """Yahoo's chart date (standings after that day's games) -> the snapshot day the app files it
    under (the morning after; see store.save_standings_snapshot)."""
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


def team_url(league_id: str, team_id: str, date: str | None = None) -> str:
    if date:
        return f"{YAHOO_BASE}/nba/{league_id}/{team_id}/team?date={date}"
    return f"{YAHOO_BASE}/nba/{league_id}/{team_id}"


def teamlog_url(league_id: str, team_id: str) -> str:
    """A team's season log: every player's stats for this team (dropped ones too), with totals."""
    return f"{YAHOO_BASE}/nba/{league_id}/{team_id}/teamlog"


# Yahoo's ids for the NBA teams, as its Players page filter ("eteam=ET_14") uses them.
NBA_TEAM_IDS = {
    "ATL": 1, "BOS": 2, "NOP": 3, "CHI": 4, "CLE": 5, "DAL": 6, "DEN": 7, "DET": 8, "GSW": 9, "HOU": 10,
    "IND": 11, "LAC": 12, "LAL": 13, "MIA": 14, "MIL": 15, "MIN": 16, "BKN": 17, "NYK": 18, "ORL": 19,
    "PHI": 20, "PHX": 21, "POR": 22, "SAC": 23, "SAS": 24, "OKC": 25, "UTA": 26, "WAS": 27, "TOR": 28,
    "MEM": 29, "CHA": 30,
}


def team_players_url(league_id: str, nba_team: str) -> str:
    """The league's Players page filtered to one NBA team: all its players, rostered or not, on one
    page, with Yahoo's status mark (O, INJ, GTD, ...) in the same name cell as on a team page.
    (The page ignores a "search" parameter; its search box posts elsewhere.)"""
    # The parameters Yahoo's own filter form sends. No "count": it's the first row of a page (paging),
    # and a team's 15-20 players fit on the first page of 25.
    return (f"{YAHOO_BASE}/nba/{league_id}/players?status=ALL&eteam=ET_{NBA_TEAM_IDS[nba_team]}"
            "&fteam=NONE&pos=P&myteam=0&sort=AR&sdir=1")


def is_login_page(final_url: str) -> bool:
    return "login.yahoo.com" in (final_url or "")


_SIGN_IN_LINK_RE = re.compile(r">\s*Sign in\s*<")


def is_signed_out(html: str) -> bool:
    """Yahoo served the page to a logged-out visitor: its header shows a "Sign in" link.

    League pages are readable logged out, but lineup changes then bounce to the login page.
    """
    return bool(_SIGN_IN_LINK_RE.search(html))


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _text(el: Tag) -> str:
    return " ".join(el.get_text(" ", strip=True).split())


def _path(href: str) -> str:
    return urlparse(href).path.rstrip("/")


# Link texts that name a page rather than a league or team.
_GENERIC_LINK_TEXT = {"my team", "team", "league", "roster", "view", "edit", "stats", "matchups", "standings",
                      "projected stats", "view matchup"}


def _name_text(a: Tag) -> str:
    text = _text(a)
    return "" if text.lower() in _GENERIC_LINK_TEXT or text.isdigit() else text


def parse_home(html: str) -> list[dict]:
    """Leagues on the NBA home page: [{league_id, team_id, league_name, team_name}]."""
    leagues: dict[str, dict] = {}
    for a in _soup(html).find_all("a", href=True):
        path = _path(a["href"])
        text = _name_text(a)
        if m := re.fullmatch(r"/nba/(\d+)/(\d+)", path):
            # A head-to-head league's card also links this week's opponent,
            # after your own team: the first named link is yours.
            entry = leagues.setdefault(m[1], {"league_id": m[1], "league_name": "", "team_name": ""})
            if text and not entry["team_name"]:
                entry["team_name"], entry["team_id"] = text, m[2]
            entry.setdefault("team_id", m[2])
        elif m := re.fullmatch(r"/nba/(\d+)", path):
            entry = leagues.setdefault(m[1], {"league_id": m[1], "league_name": "", "team_name": ""})
            if text and not entry["league_name"]:
                entry["league_name"] = text
    return [lg for lg in leagues.values() if lg.get("team_id")]


def parse_settings(html: str) -> dict:
    """League settings as {label: value}, from label/value table rows and dt/dd pairs."""
    soup = _soup(html)
    out: dict[str, str] = {}
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        if len(cells) == 2:
            out.setdefault(_text(cells[0]).rstrip(":"), _text(cells[1]))
    for dt in soup.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd:
            out.setdefault(_text(dt).rstrip(":"), _text(dd))
    return out


def interpret_settings(raw: dict[str, str]) -> dict:
    """Pick the settings the tracker needs out of the raw label/value pairs."""
    def find(*needles: str) -> str | None:
        for label, value in raw.items():
            if any(n in label.lower() for n in needles):
                return value
        return None

    out: dict = {"raw": raw}
    if name := find("league name"):
        out["name"] = name
    if scoring := find("scoring type"):
        out["scoring_type"] = scoring
    if teams := find("max teams", "number of teams"):
        if m := re.search(r"\d+", teams):
            out["num_teams"] = int(m[0])
    if max_games := find("max games played"):
        if m := re.search(r"\d+", max_games):
            out["max_games_played"] = int(m[0])
    if positions := find("roster positions"):
        counts: dict[str, int] = {}
        for pos in re.split(r"[,\s]+", positions):
            if pos in SLOTS:
                counts[pos] = counts.get(pos, 0) + 1
        out["roster_positions"] = counts
    return out


def _tables(soup: BeautifulSoup) -> list[tuple[list[str], list[Tag]]]:
    """Each table as (header texts of its last header row, body rows)."""
    out = []
    for table in soup.find_all("table"):
        header_rows = table.select("thead tr") or [tr for tr in table.find_all("tr") if tr.find("th") and not tr.find("td")]
        if not header_rows:
            continue
        headers = [_text(th).rstrip("*").strip() for th in header_rows[-1].find_all(["th", "td"])]
        body = [tr for tr in table.find_all("tr") if tr.find("td")]
        out.append((headers, body))
    return out


def _row_values(headers: list[str], cells: list[Tag]) -> dict[str, str]:
    """Match cells to headers from the right, since leading rank columns vary."""
    return {h: _text(c) for h, c in zip(reversed(headers), reversed(cells))}


def _is_rate(value: str) -> bool:
    try:
        return 0 <= float(value) < 1
    except ValueError:
        return False


def parse_standings(html: str, league_id: str) -> dict:
    """Team names and season stat totals from the standings page.

    Returns {"teams": {team_id: name}, "stats": [{"team_id", "Team", <stat>: value}],
    "points": {team_id: {<category>: points, "Total": points}}}. The stats
    table is the one whose FG% column holds rates (.471); the points table is
    Yahoo's own roto points, with a Total column. Yahoo ranks percentages on
    exact makes and attempts, so its points break ties the rounded rates can't.
    """
    soup = _soup(html)
    team_link = re.compile(rf"/nba/{league_id}/(\d+)$")
    teams: dict[str, str] = {}
    stats: list[dict] = []
    points: dict[str, dict[str, float]] = {}
    for headers, rows in _tables(soup):
        # Header text can carry an icon glyph ("Total \ue004").
        headers = [re.sub(r"[^\x20-\x7e]", "", h).strip() for h in headers]
        table_rows = []
        for tr in rows:
            link = next((a for a in tr.find_all("a", href=True) if team_link.search(_path(a["href"])) and _text(a)), None)
            if not link:
                continue
            team_id = team_link.search(_path(link["href"]))[1]
            teams.setdefault(team_id, _text(link))
            table_rows.append((team_id, _text(link), _row_values(headers, tr.find_all("td"))))
        if not points and "Total" in headers and "PTS" in headers and "GP" not in headers:
            for team_id, _, values in table_rows:
                try:
                    points[team_id] = {h: float(values[h]) for h in values if h in STAT_HEADERS or h == "Total"}
                except ValueError:
                    points = {}  # not a points table after all
                    break
            continue
        if stats or "PTS" not in headers or "FG%" not in headers:
            continue
        if not any(_is_rate(values.get("FG%", "")) for _, _, values in table_rows):
            continue
        for team_id, name, values in table_rows:
            row: dict = {"team_id": team_id, "Team": name}
            for header, column in STAT_HEADERS.items():
                if header in values:
                    row[column] = values[header]
            stats.append(row)
    return {"teams": teams, "stats": stats, "points": points}


def parse_team_names(html: str, league_id: str) -> dict[str, str]:
    """{team_id: name} from links to /nba/<league>/<team> on any league page,
    such as the team switcher on a team page."""
    names: dict[str, str] = {}
    team_link = re.compile(rf"/nba/{league_id}/(\d+)$")
    for a in _soup(html).find_all("a", href=True):
        m = team_link.search(_path(a["href"]))
        text = _name_text(a)
        if m and text:
            names.setdefault(m[1], text)
    return names


def parse_team_page_name(html: str, league_name: str) -> str | None:
    """A team page's own team, from its title: "<league> - <team> | Fantasy Basketball | ..."."""
    title = _soup(html).title
    head = _text(title).split(" | ")[0] if title else ""
    if league_name and head.startswith(f"{league_name} - "):
        return head[len(league_name) + 3:] or None
    return head.split(" - ", 1)[1] if " - " in head else None


def parse_roster(html: str) -> list[dict]:
    """Players on a team page, shaped like yahoo_fantasy_api's roster() entries."""
    players = []
    seen = set()
    for tr in _soup(html).find_all("tr"):
        link = next((a for a in tr.find_all("a", href=True) if _PLAYER_LINK_RE.search(a["href"]) and _text(a)), None)
        if not link:
            continue
        player_id = _PLAYER_LINK_RE.search(link["href"])[1]
        if player_id in seen:
            continue
        seen.add(player_id)
        name = _text(link)
        cells = tr.find_all("td")
        slot = next((t for t in (_text(c) for c in cells[:3]) if t in SLOTS), "")
        name_cell = link.find_parent("td") or tr
        cell_text = _text(name_cell).replace(name, " ", 1)
        nba_team, eligible = "", []
        if m := _TEAM_POS_RE.search(cell_text):
            nba_team = m[1]
            eligible = [p.strip() for p in m[2].split(",")]
            cell_text = cell_text[m.end():]
        # Yahoo marks the status ("O", "INJ", "DTD") in its own element, ahead
        # of the "LAC - SG,SF" text; the text search is the fallback.
        tag = name_cell.find(class_="ysf-player-status") or name_cell.find(class_="F-injury")
        if tag and _text(tag):
            status = _text(tag)
        else:
            status = m[1] if (m := _STATUS_RE.search(cell_text)) else ""
        players.append({
            "name": name,
            "player_id": player_id,
            "selected_position": slot,
            "eligible_positions": eligible,
            "editorial_team_abbr": nba_team,
            "status": status,
        })
    return players


_INACTIVE_SLOTS = {"BN", "IL", "IL+", "NA"}


def _daily_rows(html: str) -> tuple[list[str], list[tuple[Tag, list[str]]]]:
    """A team page's daily stats table: its header (without the "*" marks) and every other row's
    cells lined up with it. Raises ValueError if the page has no MIN column."""
    def cells_of(tr: Tag) -> list[str]:  # one entry per column: a cell spanning two counts twice
        return [t for c in tr.find_all(["th", "td"]) for t in [_text(c)] * int(c.get("colspan") or 1)]

    for table in _soup(html).find_all("table"):
        for tr in table.find_all("tr"):
            header = [h.rstrip("*") for h in cells_of(tr)]
            if "MIN" not in header or "Pos" not in header:
                continue
            col, pos = header.index("MIN"), header.index("Pos")
            rows = []
            for row in table.find_all("tr"):
                if row is tr:
                    continue
                cells = cells_of(row)
                if len(cells) != len(header):
                    # The columns from MIN on line up from the right (other teams' pages add icon cells
                    # before them, the totals row has fewer), so read them counted from the end.
                    if len(cells) < len(header) - col:
                        continue
                    cells = cells[:pos + 1] + [""] * (col - pos - 1) + cells[len(cells) - (len(header) - col):]
                rows.append((row, cells))
            return header, rows
    raise ValueError("no MIN column on the team page")


def parse_day_games(html: str) -> int:
    """Games a team got credit for on a past day's team page (its daily stats view): players in an
    active slot with minutes. Raises ValueError if the page has no MIN column."""
    header, rows = _daily_rows(html)
    col, pos = header.index("MIN"), header.index("Pos")
    games = 0
    for _, cells in rows:
        if cells[pos] not in SLOTS or cells[pos] in _INACTIVE_SLOTS:
            continue
        m = re.fullmatch(r"\d+(?::\d+)?", cells[col])
        games += bool(m and int(cells[col].split(":")[0]) > 0)
    return games


# Daily stats columns -> the line's keys ("FGM/A" fills FGM and FGA).
DAY_LINE = ["MIN", "FGM", "FGA", "FTM", "FTA", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"]
_DAY_COLUMNS = {"MIN": "MIN", "FGM/A": "FG", "FTM/A": "FT", "3PTM": "3PTM", "PTS": "PTS", "REB": "REB",
                "AST": "AST", "ST": "ST", "STL": "ST", "BLK": "BLK", "TO": "TO"}


def _int(text: str) -> int:
    m = re.match(r"-?\d+", text.replace(",", ""))
    return int(m[0]) if m else 0  # "-": no game (yet)


def _day_line(header: list[str], cells: list[str]) -> dict[str, int]:
    line = dict.fromkeys(DAY_LINE, 0)
    for i, h in enumerate(header):
        key = _DAY_COLUMNS.get(h)
        if key in ("FG", "FT"):
            made, _, att = cells[i].partition("/")
            line[f"{key}M"], line[f"{key}A"] = _int(made), _int(att)
        elif key:
            line[key] = _int(cells[i])  # MIN "27:30" counts as 27
    return line


_FINAL_RE = re.compile(r"[WLT],\s*\d+-\d+")  # a finished game's score on a team page ("W, 120-119 @ NOP")


def parse_team_day(html: str) -> dict:
    """A team page's daily stats (team?date=...; live while games are on):
    {"players": [{"name", "player_id", "slot", "nba_team", "line", "final", "blank", "status"}], "totals": line or None}, where a
    line is {key: int for DAY_LINE} and "totals" is Yahoo's "Starting Lineup Totals" row (active spots only).
    final: his game shows a final score ("L, 104-105 @ MIN"); blank: his MIN cell is "-" (no line at all, unlike
    "0"); status: Yahoo's mark ("O", "GTD", ...); nba_team: Yahoo's abbreviation ("MIN - SF"), "" if not found.
    Raises ValueError if the page has no MIN column."""
    header, rows = _daily_rows(html)
    pos, minutes = header.index("Pos"), header.index("MIN")
    players, totals = [], None
    for tr, cells in rows:
        if any(c.startswith("Starting Lineup Totals") for c in cells):
            totals = _day_line(header, cells)
            continue
        link = next((a for a in tr.find_all("a", href=True) if _PLAYER_LINK_RE.search(a["href"]) and _text(a)), None)
        if link is None or cells[pos] not in SLOTS:
            continue  # an empty spot
        game = tr.find(class_="ysf-game-status")
        mark = tr.find(class_="ysf-player-status") or tr.find(class_="F-injury")
        team = _TEAM_POS_RE.search(" ".join(cells))
        players.append({"name": _text(link), "player_id": _PLAYER_LINK_RE.search(link["href"])[1],
                        "slot": cells[pos], "nba_team": team[1] if team else "", "line": _day_line(header, cells),
                        "final": bool(game and _FINAL_RE.match(_text(game))),
                        "blank": cells[minutes] in ("-", ""), "status": _text(mark) if mark else ""})
    return {"players": players, "totals": totals}


def parse_teamlog(html: str) -> dict[str, int]:
    """A team log's Totals row: what the team has added up this season (players since dropped too),
    the same numbers as the standings but with makes and attempts. {"GP", *DAY_LINE} (MIN is 0 there).
    Raises ValueError if the page has no Totals row."""
    for headers, rows in _tables(_soup(html)):
        if "GP" not in headers or "FGM/A" not in headers:
            continue
        for tr in rows:
            values = _row_values(headers, tr.find_all("td"))
            if values.get("Name", "").startswith("Totals"):
                return {"GP": _int(values.get("GP", "")), **_day_line(list(values), list(values.values()))}
    raise ValueError("no Totals row on the team log")


def lineup_edit_url(action: str) -> str:
    return action if action.startswith("http") else f"{YAHOO_BASE}{action}"


def parse_lineup_form(html: str) -> dict | None:
    """The lineup form on a team page, or None if the page has none.

    Returns {"action", "date", "fields": [[name, value], ...] in page order,
    "players": [{player_id, name, slot, options, locked}]}. Each player's
    dropdown is a <select> named by his Yahoo id; a player whose game has
    started has no (or a disabled) dropdown and is marked locked. "fields"
    holds what a browser would submit, so it includes the crumb: keep it on
    the server.
    """
    soup = _soup(html)
    form = soup.find("form", id="roster-edit-form") or soup.find("form", action=re.compile(r"/editroster$"))
    if form is None:
        return None
    fields: list[list[str]] = []
    players: list[dict] = []
    opp_col = {}  # table -> index of its "Opp" column
    for table in form.find_all("table"):
        heads = table.select("thead tr")
        labels = [_text(c) for c in heads[-1].find_all(["th", "td"])] if heads else []
        if "Opp" in labels:
            opp_col[id(table)] = labels.index("Opp")
    for el in form.find_all(["input", "select"]):
        name = el.get("name")
        if not name or el.has_attr("disabled"):
            continue
        if el.name == "input":
            if el.get("type") in ("checkbox", "radio") and not el.has_attr("checked"):
                continue
            fields.append([name, el.get("value", "")])
            continue
        options = [o.get("value", _text(o)) for o in el.find_all("option")]
        chosen = next((o.get("value", _text(o)) for o in el.find_all("option") if o.has_attr("selected")), options[0] if options else "")
        fields.append([name, chosen])
        row = el.find_parent("tr")
        link = row and next((a for a in row.find_all("a", href=True) if _PLAYER_LINK_RE.search(a["href"]) and _text(a)), None)
        players.append({"player_id": name, "name": _text(link) if link else name, "slot": chosen,
                        "options": options, "locked": False, "opponent": _opponent(row, opp_col)})
    editable = {p["player_id"] for p in players}
    roster = parse_roster(html)
    for p in roster:
        if p["player_id"] not in editable:
            row = _player_row(form, p["player_id"])
            players.append({"player_id": p["player_id"], "name": p["name"], "slot": p["selected_position"],
                            "options": [], "locked": True, "opponent": _opponent(row, opp_col)})
    by_id = {p["player_id"]: p for p in roster}
    for p in players:
        info = by_id.get(p["player_id"], {})
        p["nba_team"] = info.get("editorial_team_abbr", "")
        p["status"] = info.get("status", "")
    date = next((v for n, v in fields if n == "date"), "")
    return {"action": form.get("action", ""), "date": date, "fields": fields, "players": players,
            "empty": _empty_slots(form)}


def _empty_slots(form: Tag) -> list[str]:
    """Starting spots with nobody in them: Yahoo shows each as a row with its position and "(Empty)"."""
    out = []
    for tr in form.find_all("tr"):
        cells = [_text(c) for c in tr.find_all("td")]
        if any(c == "(Empty)" for c in cells[:4]):
            slot = next((c for c in cells[:2] if c in SLOTS), "")
            if slot:
                out.append(slot)
    return out


def _player_row(form: Tag, player_id: str) -> Tag | None:
    link = form.find("a", href=re.compile(rf"/nba/players/{player_id}$"))
    return link.find_parent("tr") if link else None


def _opponent(row: Tag | None, opp_col: dict) -> str:
    """Text of the row's Opp cell ("@LAL", "vs BOS 7:30 pm", ...), "" on a day off."""
    if row is None:
        return ""
    table = row.find_parent("table")
    i = opp_col.get(id(table))
    cells = row.find_all("td", recursive=False)
    if i is None or i >= len(cells):
        return ""
    text = _text(cells[i])
    return "" if text in ("", "-", "–") else text


def parse_max_games(html: str) -> dict[str, dict[str, int]]:
    """The "Maximum Games" table on a team page: {slot: {"played", "max"}}.

    Max already counts every slot of a position, e.g. C 164 with two C slots.
    """
    out: dict[str, dict[str, int]] = {}
    for headers, rows in _tables(_soup(html)):
        if not {"Pos", "Played", "Max"} <= set(headers):
            continue
        for tr in rows:
            values = dict(zip(headers, (_text(td) for td in tr.find_all(["th", "td"]))))
            try:
                out[values["Pos"]] = {"played": int(values["Played"]), "max": int(values["Max"])}
            except (KeyError, ValueError):
                continue
        if out:
            break
    return out


def lineup_body(form: dict, moves: dict[str, str]) -> list[list[str]]:
    """The form fields with the given {player_id: slot} moves applied.

    Raises ValueError, before anything is sent, if a move names a player who
    is locked or not on the form, or a slot his dropdown doesn't offer.
    """
    by_id = {p["player_id"]: p for p in form["players"]}
    for pid, slot in moves.items():
        p = by_id.get(pid)
        if p is None:
            raise ValueError(f"Player {pid} isn't on this lineup")
        if p["locked"]:
            raise ValueError(f"{p['name']} is locked (his game has started)")
        if slot not in p["options"]:
            raise ValueError(f"{p['name']} can't go in {slot}; Yahoo offers {', '.join(p['options'])}")
    return [[n, moves.get(n, v)] for n, v in form["fields"]]


# --- head-to-head matchups -----------------------------------------------------

_MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug",
                                       "Sep", "Oct", "Nov", "Dec"], start=1)}
_RANGE_RE = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})\s*[-–]\s*"
                       r"(?:(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+)?(\d{1,2})\b")


def matchup_url(league_id: str, week: int, mid1: str, mid2: str) -> str:
    return f"{YAHOO_BASE}/nba/{league_id}/matchup?week={week}&mid1={mid1}&mid2={mid2}"


def parse_matchup_link(html: str, league_id: str) -> dict | None:
    """This week's matchup from the "View Matchup" link on my team page:
    {"week", "mid1", "mid2"}, or None in a league without matchups."""
    pat = re.compile(rf"/nba/{league_id}/matchup\?week=(\d+)&(?:amp;)?mid1=(\d+)&(?:amp;)?mid2=(\d+)")
    for a in _soup(html).find_all("a", href=True):
        if m := pat.search(a["href"]):
            return {"week": int(m[1]), "mid1": m[2], "mid2": m[3]}
    return None


def _week_dates(text: str, season_start_year: int) -> tuple[str, str] | None:
    """The first "Oct 20 - 26" / "Oct 27 - Nov 2" range in the text, as ISO dates."""
    m = _RANGE_RE.search(text)
    if not m:
        return None
    m1, d1, m2, d2 = _MONTHS[m[1][:3]], int(m[2]), _MONTHS[(m[3] or m[1])[:3]], int(m[4])
    year = lambda month: season_start_year if month >= 8 else season_start_year + 1  # season runs Oct-Apr
    return f"{year(m1)}-{m1:02d}-{d1:02d}", f"{year(m2)}-{m2:02d}-{d2:02d}"


def parse_matchup(html: str, league_id: str, team_ids: list[str], season_start_year: int) -> dict:
    """A matchup page: {"dates": (start, end) | None, "stats": {team_id: {column: value}}}.

    The stats table is found by its stat headers (FG%, PTS, ...); its rows are
    matched to teams by their team links, or else in page order (mid1, mid2).
    Columns use the standings' names (FG_RAW for "FGM/A", ...).
    """
    soup = _soup(html)
    team_link = re.compile(rf"/nba/{league_id}/(\d+)$")
    stats: dict[str, dict] = {}
    for headers, rows in _tables(soup):
        headers = [re.sub(r"[^\x20-\x7e]", "", h).strip() for h in headers]
        if "PTS" not in headers or ("FG%" not in headers and "FGM/A" not in headers):
            continue
        found = []
        for tr in rows:
            values = _row_values(headers, tr.find_all("td"))
            if not any(h in values for h in ("PTS", "FG%")) or not values.get("PTS", "").replace(",", "").replace(".", "").isdigit():
                continue
            link = next((a for a in tr.find_all("a", href=True) if team_link.search(_path(a["href"]))), None)
            found.append((team_link.search(_path(link["href"]))[1] if link else None, values))
        if len(found) >= 2:
            for i, (team_id, values) in enumerate(found[:2]):
                tid = team_id or team_ids[i]
                stats[tid] = {STAT_HEADERS[h]: v for h, v in values.items() if h in STAT_HEADERS}
            break
    return {"dates": _week_dates(_text(soup), season_start_year), "stats": stats}
