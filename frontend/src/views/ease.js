// Ease: which NBA teams the top players put up more (or less) against than usual, per category.
// Filters: position, date range, pool size, and "only games where X played / didn't play" (against X's team).
import { post } from "../api.js";
import { h, load, message, withLogo } from "../dom.js";
import { table } from "../table.js";

const POSITIONS = [["", "All positions"], ["PG", "PG"], ["SG", "SG"], ["G", "G (PG or SG)"], ["SF", "SF"], ["PF", "PF"],
  ["F", "F (SF or PF)"], ["C", "C"]];
// Home / away from the listed team's side: "Home" = games in its arena (a player listed "@SAS" on Set lineups).
const VENUES = [["", "Home and away"], ["home", "Home"], ["away", "Away"]];
const SPANS = [["season", "Full season"], ["week", "Past week"], ["2weeks", "Past 2 weeks"], ["month", "Past month"], ["range", "Date range"]];

function getPref(key, fallback) {
  try {
    return localStorage.getItem(key) ?? fallback;
  } catch {
    return fallback;
  }
}

function setPref(key, value) {
  try {
    localStorage.setItem(key, String(value));
  } catch {
    // private window: the value just won't be remembered
  }
}

// Green = easier, red = harder; full colour at the column's largest |value|.
const tint = (v, max) => {
  if (v == null || !max) return "";
  const a = (0.55 * Math.min(Math.abs(v) / max, 1)).toFixed(2);
  return v < 0 ? `background: rgba(220, 70, 70, ${a})` : `background: rgba(40, 170, 90, ${a})`;
};
const signed = (v, d = 2) => (v == null ? "" : (v > 0 ? "+" : "") + v.toFixed(d));
const pct = (v) => (v == null ? "" : `${v > 0 ? "+" : ""}${Math.round(100 * v)}%`);

export async function render(el, ctx) {
  const leagueId = ctx.leagueId || null;
  const remember = (key, read) => () => setPref(key, read());
  const position = h("select", { onchange: remember("ftna.easePos", () => position.value) },
    POSITIONS.map(([v, label]) => h("option", { value: v }, label)));
  position.value = getPref("ftna.easePos", "");
  const venue = h("select", { onchange: remember("ftna.easeVenue", () => venue.value) },
    VENUES.map(([v, label]) => h("option", { value: v }, label)));
  venue.value = VENUES.some(([v]) => v === getPref("ftna.easeVenue", "")) ? getPref("ftna.easeVenue", "") : "";
  const venueInfo = h("p", { class: "muted small", hidden: true }, "Home / Away is from the side of the team in the row. "
    + "Home: games in that team's arena (\"vs SAS\" + Home = games in San Antonio; on Set lineups a player listed \"@SAS\"). "
    + "Away: games where that team visits (\"vs SAS\" + Away = the Spurs on the road; on Set lineups \"vs SAS\" or \"SAS\"). "
    + "Each player's season average still uses all his games.");
  const venueInfoButton = h("button", { class: "link", title: "What Home / Away mean", onclick: () => { venueInfo.hidden = !venueInfo.hidden; } }, "ⓘ");
  const spanKind = h("select", { onchange: () => { showRange(); setPref("ftna.easeSpan", spanKind.value); } },
    SPANS.map(([v, label]) => h("option", { value: v }, label)));
  spanKind.value = SPANS.some(([v]) => v === getPref("ftna.easeSpan", "season")) ? getPref("ftna.easeSpan", "season") : "season";
  const start = h("input", { type: "date", value: getPref("ftna.easeStart", ""), onchange: remember("ftna.easeStart", () => start.value) });
  const end = h("input", { type: "date", value: getPref("ftna.easeEnd", ""), onchange: remember("ftna.easeEnd", () => end.value) });
  const rangeBox = h("span", { class: "inline" }, start, " to ", end);
  const showRange = () => { rangeBox.hidden = spanKind.value !== "range"; };
  showRange();
  const poolSize = h("input", { type: "number", min: 10, step: 1, class: "narrow", placeholder: "teams x 13",
    value: getPref("ftna.easePool", ""), onchange: remember("ftna.easePool", () => poolSize.value) });

  // "Only games where X played / didn't play": each row applies to games against X's team.
  let conditions = [];
  try {
    conditions = JSON.parse(getPref("ftna.easeConditions", "[]")) || [];
  } catch {
    conditions = [];
  }
  const condBox = h("span", { class: "inline" });
  const nameList = h("datalist", { id: "ease-names" });
  const saveConditions = () => setPref("ftna.easeConditions", JSON.stringify(conditions));
  function drawConditions() {
    condBox.replaceChildren(...conditions.map((c, i) => {
      const name = h("input", { list: "ease-names", value: c.label || c.name, placeholder: "Player", size: 24,
        onchange: () => {
          c.label = name.value;
          c.name = name.value.replace(/ \([A-Z]+\)$/, "");
          saveConditions();
        } });
      const played = h("select", { onchange: () => { c.played = played.value === "1"; saveConditions(); } },
        h("option", { value: "1" }, "played"), h("option", { value: "0" }, "didn't play"));
      played.value = c.played ? "1" : "0";
      const remove = h("button", { class: "secondary tiny", title: "Remove", onclick: () => {
        conditions.splice(i, 1);
        saveConditions();
        drawConditions();
      } }, "×");
      return h("span", { class: "inline filter-row" }, "only games where ", name, played, remove);
    }));
  }
  drawConditions();
  const addCondition = h("button", { class: "secondary", onclick: () => {
    conditions.push({ name: "", label: "", played: false });
    drawConditions();
  } }, "+ played / didn't play");

  const run = h("button", { onclick: () => refresh() }, "Get ease rankings");
  const out = h("div");

  // Highlighted teams: bold rows, kept across filter changes (and visits) so they're easy to follow.
  const picked = new Set(getPref("ftna.easeHighlight", "").split(",").filter(Boolean));
  const pickLabel = h("span");
  const pickList = h("div", { class: "team-pick-list" });
  const pickBox = h("details", { class: "team-pick" }, h("summary", {}, "Highlight teams: ", pickLabel), pickList);
  let redraw = () => {};
  function drawPicks(teams) {
    pickLabel.textContent = picked.size ? [...picked].sort().join(", ") : "none";
    pickList.replaceChildren(
      h("button", { class: "link", onclick: () => { picked.clear(); savePicks(teams); } }, "Clear"),
      ...[...teams].sort().map((t) => h("label", { class: "inline" },
        h("input", { type: "checkbox", checked: picked.has(t), onchange: (e) => {
          if (e.target.checked) picked.add(t); else picked.delete(t);
          savePicks(teams);
        } }), withLogo(t))));
  }
  function savePicks(teams) {
    setPref("ftna.easeHighlight", [...picked].join(","));
    drawPicks(teams);
    redraw();
  }

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Ease")),
    h("p", { class: "muted small" }, "How easy or hard it is to put up stats against each NBA team. For every player in the pool "
      + "(the top players by Actual $), his average per category in games against a team minus his season average, in z (the game "
      + "log's scale: what a season of such games would move his z); a team's number is the plain mean over the pool players who "
      + "faced it. Green = they do better than usual against that team. Value = the mean of the categories. FT% is left out "
      + "(the defense doesn't change it). The % columns: how much more of it they put up against that team than usual."),
    h("div", { class: "card filters" },
      h("div", { class: "controls" },
        h("label", { class: "inline" }, "Position ", position),
        h("span", { class: "inline" }, venue, venueInfoButton),
        h("label", { class: "inline", title: "Which games against each team count (the season average stays the full season)" }, "Games ", spanKind),
        rangeBox,
        h("label", { class: "inline", title: "How many of the top players by Actual $ (empty = the league's teams x 13)" }, "Top ", poolSize, " players")),
      venueInfo,
      h("div", { class: "controls" }, addCondition, condBox, nameList,
        h("span", { class: "muted small" }, "Each applies to the games against that player's team (while he was on it); other teams' games stay.")),
      h("div", { class: "controls" }, run, pickBox)),
    out);

  async function refresh() {
    const body = {
      league_id: leagueId,
      position: position.value || null,
      span: spanKind.value === "range" ? { kind: "range", start: start.value, end: end.value } : { kind: spanKind.value },
      pool_size: Number(poolSize.value) || null,
      venue: venue.value || null,
      conditions: conditions.filter((c) => c.name).map((c) => ({ name: c.name, played: c.played })),
    };
    const data = await load(out, () => post("/api/ease", body));
    if (!data) return;
    nameList.replaceChildren(...data.names.map((n) => h("option", { value: n })));
    drawPicks(data.teams.map((t) => t.team));
    redraw = () => draw(data);
    draw(data);
  }

  function draw(data) {
    const cats = Object.keys(data.labels);
    const pcts = Object.keys(data.pct_labels);
    const rows = data.teams.map((t) => ({ ...t, ...Object.fromEntries(cats.map((c) => [`v_${c}`, t.v[c]])),
      ...Object.fromEntries(pcts.map((c) => [`p_${c}`, t.pct[c]])) }));
    const maxOf = (key) => Math.max(...rows.map((r) => Math.abs(r[key] ?? 0)));
    const max = Object.fromEntries(["value", ...cats.map((c) => `v_${c}`), ...pcts.map((c) => `p_${c}`)].map((k) => [k, maxOf(k)]));
    const [first, last] = data.span_dates;
    const notes = [
      `${data.players} players (top ${data.pool_size} by Actual $${data.position ? `, eligible at ${data.position}` : ""}), `
        + (data.venue ? `only games with each team ${data.venue === "home" ? "at home" : "away"}, ` : "")
        + (first ? `games ${first} to ${last}.` : "no games in this range."),
      ...data.conditions.map((c) => `${c.name} ${c.played ? "played" : "didn't play"}: ${c.dropped} player-games against his team left out.`),
      ...(data.no_position.length ? [`No known position (left out): ${data.no_position.join(", ")}.`] : []),
    ];
    out.replaceChildren(
      ...notes.map((n) => h("p", { class: "muted small" }, n)),
      rows.length ? table(rows, [
        { key: "team", label: "vs Team", cls: "strong", render: (r) => withLogo(r.team, `vs ${r.team}`) },
        { key: "value", label: "Value", cls: "num strong", render: (r) => signed(r.value), style: (r) => tint(r.value, max.value),
          title: "Mean of the categories' z" },
        ...cats.map((c) => ({ key: `v_${c}`, label: `${data.labels[c]}`, cls: "num", render: (r) => signed(r[`v_${c}`]),
          style: (r) => tint(r[`v_${c}`], max[`v_${c}`]),
          title: c === "to/g" ? "Turnovers count negative: green = fewer turnovers than usual" : "" })),
        ...pcts.map((c, i) => ({ key: `p_${c}`, label: `${data.pct_labels[c]} %`, cls: `num${i === 0 ? " sep" : ""}`,
          render: (r) => pct(r[`p_${c}`]),
          style: (r) => tint(c === "to/g" ? -r[`p_${c}`] : r[`p_${c}`], max[`p_${c}`]),
          title: c === "to/g" ? "More turnovers than usual is red" : "" })),
        { key: "players", label: "Players", cls: "num muted", title: "Pool players who played against them" },
        { key: "games", label: "Games", cls: "num muted", title: "Their games against them" },
      ], { highlight: (r) => picked.has(r.team), rowClass: (r) => (picked.has(r.team) ? "picked" : "") })
        : message("No games against any team."));
  }
  refresh();
}
