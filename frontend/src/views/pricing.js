import { post } from "../api.js";
import { h, load } from "../dom.js";
import { table } from "../table.js";
import { zStyle } from "./shared.js";

const PUNTABLE = ["p/g", "3/g", "r/g", "a/g", "s/g", "b/g", "to/g", "fg%", "ft%"];
const VIEWS = [["stats", "Stats"], ["z", "z-scores"], ["dollars", "$ per category"]];
const SPANS = [["season", "Full season"], ["week", "Past week"], ["2weeks", "Past 2 weeks"], ["month", "Past month"],
  ["games", "Past N games"], ["range", "Date range"]];

function getView() {
  try {
    const v = localStorage.getItem("ftna.pricingView");
    return VIEWS.some(([k]) => k === v) ? v : "stats";
  } catch {
    return "stats";
  }
}

// Pricing-tab filters, remembered between visits.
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

function setView(v) {
  try {
    localStorage.setItem("ftna.pricingView", v);
  } catch {
    // private window: the choice just won't be remembered
  }
}

// Lowercase without accents, so "doncic" finds Dončić.
const fold = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();

const signed = (v) => `${v > 0 ? "+" : ""}${v.toFixed(1)}`;

// Assists per turnover: shown and filterable, never part of the price. No turnovers counts as 0 (with or without
// assists; those are a few games' bench players), so sorting by it isn't topped by infinities.
const ato = (r) => (r["to/g"] > 0 ? r["a/g"] / r["to/g"] : 0);
const fmtAto = (v) => v.toFixed(2);

// Advanced stats (NBA.com tracking, per game; the "Advanced stats" box): [key, label, what it is]. Never priced.
const ADVANCED = [
  ["deflections", "Deflections", "Times he got a hand on an opponent's pass or dribble (hustle stats)"],
  ["contested", "Contested", "Opponent shots he contested, 2s and 3s (hustle stats)"],
  ["rim_contests", "Rim contests", "Opponent shots at the rim he defended (within 6 feet of the basket)"],
  ["potential_ast", "Potential ast", "Passes that would have been an assist if the shot had gone in"],
];

// What the "Show only players with" rows can test: every category's stat and its z, A/TO, and a few more columns.
const FILTER_FIELDS = [
  ...PUNTABLE.map((c) => [c, c]),
  ...PUNTABLE.map((c) => [`z_${c}`, `${c} z`]),
  ["ato", "a/to"],
  ["Season_Price", "Actual $"], ["Price", "Blend $"], ["Mean_Z", "Mean z"], ["g", "games"], ["mpg", "minutes"],
  ...ADVANCED.map(([k, label]) => [k, label]),
];
const fieldLabel = (f) => FILTER_FIELDS.find(([k]) => k === f)?.[1] ?? f;
// A filter's number as typed; for FG% / FT% stats 45 means .450, like the table shows.
function filterValue(f) {
  const v = Number(f.value);
  if (f.value === "" || f.value == null || !Number.isFinite(v)) return null;
  return (f.field === "fg%" || f.field === "ft%") && Math.abs(v) > 1 ? v / 100 : v;
}
function passes(row, filters) {
  return filters.every((f) => {
    const v = filterValue(f);
    if (v === null) return true; // not filled in yet
    const x = f.field === "ato" ? ato(row) : row[f.field];
    if (x === null || x === undefined) return false;
    return f.op === "below" ? x <= v : x >= v;
  });
}

function getFilters() {
  try {
    const list = JSON.parse(localStorage.getItem("ftna.pricingCatFilters") || "[]");
    return Array.isArray(list) ? list.filter((f) => FILTER_FIELDS.some(([k]) => k === f.field)) : [];
  } catch {
    return [];
  }
}

// The nine category columns in the chosen view. Cells are always coloured by the category's z-score;
// punted categories stay uncoloured since they don't count toward the price.
function categoryColumns(view, punted) {
  return PUNTABLE.map((c) => {
    const style = punted.has(c) ? undefined : (r) => zStyle(r[`z_${c}`]);
    if (view === "z") return { key: `z_${c}`, label: `${c} z`, fmt: "dec2", cls: "num", style };
    if (view === "dollars") return { key: `d_${c}`, label: `${c} $`, fmt: signed, cls: "num", style };
    return { key: c, fmt: c.includes("%") ? "pct" : "dec1", cls: "num", style };
  }).concat([{ key: "ato", label: "a/to", cls: "num", fmt: fmtAto,
    title: "Assists per turnover (not a category: it doesn't count toward the price)" }]);
}

export async function render(el, { leagueId }) {
  const punts = new Set(getPref("ftna.pricingPunts", "").split(",").filter((c) => PUNTABLE.includes(c)));
  const num = (input) => Math.max(0, Number(input.value) || 0);
  // Every filter re-runs the prices when changed and is remembered (localStorage) for the next visit.
  const remember = (key, read) => () => { setPref(key, read()); run(); };
  // Min games is back to 0 once on every browser (it used to start at a higher value); changes are remembered after that.
  if (getPref("ftna.pricingMinGamesReset", "") !== "1") {
    setPref("ftna.pricingMinGames", 0);
    setPref("ftna.pricingMinGamesReset", "1");
  }
  const minGames = h("input", { type: "number", min: 0, value: num({ value: getPref("ftna.pricingMinGames", 0) }), class: "narrow",
    onchange: remember("ftna.pricingMinGames", () => num(minGames)) });
  const minMinutes = h("input", { type: "number", min: 0, value: num({ value: getPref("ftna.pricingMinMinutes", 0) }), class: "narrow",
    onchange: remember("ftna.pricingMinMinutes", () => num(minMinutes)) });
  const spanKind = h("select", { onchange: () => { showSpanInputs(); remember("ftna.pricingSpan", () => spanKind.value)(); } },
    SPANS.map(([v, label]) => h("option", { value: v }, label)));
  spanKind.value = SPANS.some(([v]) => v === getPref("ftna.pricingSpan", "season")) ? getPref("ftna.pricingSpan", "season") : "season";
  const lastGames = h("input", { type: "number", min: 1, value: num({ value: getPref("ftna.pricingLastGames", 10) }) || 10, class: "narrow",
    onchange: remember("ftna.pricingLastGames", () => num(lastGames) || 10) });
  const start = h("input", { type: "date", value: getPref("ftna.pricingStart", ""), onchange: remember("ftna.pricingStart", () => start.value) });
  const end = h("input", { type: "date", value: getPref("ftna.pricingEnd", ""), onchange: remember("ftna.pricingEnd", () => end.value) });
  const gamesBox = h("label", { class: "inline" }, "Last ", lastGames, " games");
  const rangeBox = h("span", { class: "inline" }, start, " to ", end);
  function showSpanInputs() {
    gamesBox.hidden = spanKind.value !== "games";
    rangeBox.hidden = spanKind.value !== "range";
  }
  showSpanInputs();
  const freeOnly = h("input", { type: "checkbox", checked: getPref("ftna.pricingFreeOnly", "0") === "1",
    onchange: remember("ftna.pricingFreeOnly", () => (freeOnly.checked ? "1" : "0")) });
  const overweight = h("input", { type: "number", min: 0, step: 0.1, value: Number(getPref("ftna.pricingOverweight", 0)) || 0, class: "narrow",
    onchange: remember("ftna.pricingOverweight", () => num(overweight)) });
  const perPlayer = h("input", { type: "checkbox", checked: getPref("ftna.pricingPlayerWeights", "1") === "1",
    onchange: remember("ftna.pricingPlayerWeights", () => (perPlayer.checked ? "1" : "0")) });
  const advanced = h("input", { type: "checkbox", checked: getPref("ftna.pricingAdvanced", "0") === "1",
    onchange: remember("ftna.pricingAdvanced", () => (advanced.checked ? "1" : "0")) });
  // Per team FG% / FT% values: one team's own percentages and attempts per game instead of the pool's.
  const teamPct = h("input", { type: "checkbox", checked: getPref("ftna.pricingTeamPct", "0") === "1",
    onchange: () => { teamPctPick.hidden = !teamPct.checked; remember("ftna.pricingTeamPct", () => (teamPct.checked ? "1" : "0"))(); } });
  const teamPctKey = `ftna.pricingTeamPctTeam.${leagueId}`;
  const teamPctPick = h("select", { hidden: !teamPct.checked, onchange: remember(teamPctKey, () => teamPctPick.value) });
  // ⓘ next to it: a short explanation with an example, opened and closed in place.
  const teamPctHelp = h("div", { hidden: true }, h("div", { class: "card small" },
    h("strong", {}, "Per team percentage values"),
    h("p", {}, "FG% and FT% count more for a team that takes few shots (each shot moves its % more) and less for one that takes many."),
    h("p", {}, h("code", {}, "impact = his attempts × (his % − league %) × (league avg attempts ÷ team's attempts)")),
    h("p", {}, "The team's attempts per game come from its season so far; its own % isn't used. Other categories don't change."),
    h("p", {}, "Example: a player shooting 88% on 10 FTA a game, league 78%."),
    h("ul", {},
      h("li", {}, "Team with average FTA: 10 × 0.10 × 1.0 = 1.0 (same as normal)"),
      h("li", {}, "Team taking 30% fewer FTA: 10 × 0.10 × 1.43 = 1.43, so worth more"),
      h("li", {}, "Team taking 20% more FTA: 10 × 0.10 × 0.83 = 0.83, so worth less")),
    h("p", {}, "Team $ = his price with these values; vs normal = the difference.")));
  const teamPctInfo = h("button", { type: "button", class: "link", title: "What this does",
    onclick: () => { teamPctHelp.hidden = !teamPctHelp.hidden; } }, "ⓘ");
  function drawTeamPct(info) {
    if (!info) return;
    teamPctPick.replaceChildren(...info.teams.map((t) => h("option", { value: t.team_id }, t.name)));
    teamPctPick.value = info.team_id;
  }
  // Only players of the fantasy teams picked (none picked = everyone), remembered per league.
  const FREE = "Free agent";
  const teamsKey = `ftna.pricingTeams.${leagueId}`;
  const pickedTeams = new Set(getPref(teamsKey, "").split("\n").filter(Boolean));
  const teamsLabel = h("span");
  const teamsList = h("div", { class: "team-pick-list" });
  const teamsPick = h("details", { class: "team-pick" }, h("summary", {}, "Teams: ", teamsLabel), teamsList);
  function drawTeams(owners) {
    teamsLabel.textContent = pickedTeams.size ? [...pickedTeams].join(", ") : "all";
    teamsList.replaceChildren(
      h("button", { class: "link", onclick: () => { pickedTeams.clear(); setPref(teamsKey, ""); drawTeams(owners); describe(); draw(); } },
        "Show all"),
      ...owners.map((o) => h("label", { class: "inline" },
        h("input", { type: "checkbox", checked: pickedTeams.has(o), onchange: (e) => {
          if (e.target.checked) pickedTeams.add(o); else pickedTeams.delete(o);
          setPref(teamsKey, [...pickedTeams].join("\n"));
          teamsLabel.textContent = pickedTeams.size ? [...pickedTeams].join(", ") : "all";
          describe();
          draw();
        } }), o)));
  }
  // "Show only players with": rows of [field] [at least / at most] [value], all must hold; remembered.
  const filters = getFilters();
  const filterRows = h("span", { class: "inline" });
  const saveFilters = () => { setPref("ftna.pricingCatFilters", JSON.stringify(filters)); describe(); draw(); };
  function drawFilters() {
    filterRows.replaceChildren(...filters.map((f, i) => {
      const field = h("select", { onchange: () => { f.field = field.value; saveFilters(); } },
        FILTER_FIELDS.map(([k, label]) => h("option", { value: k }, label)));
      field.value = f.field;
      const op = h("select", { onchange: () => { f.op = op.value; saveFilters(); } },
        h("option", { value: "above" }, "≥"), h("option", { value: "below" }, "≤"));
      op.value = f.op;
      const value = h("input", { type: "number", step: "any", class: "narrow", value: f.value ?? "",
        title: "For FG% / FT% type .45 or 45", oninput: () => { f.value = value.value; saveFilters(); } });
      const remove = h("button", { class: "link", title: "Remove this filter",
        onclick: () => { filters.splice(i, 1); drawFilters(); saveFilters(); } }, "×");
      return h("span", { class: "inline filter-row" }, field, op, value, remove);
    }));
  }
  drawFilters();
  const addFilter = h("button", { onclick: () => {
    filters.push({ field: "p/g", op: "above", value: "" });
    drawFilters();
    saveFilters();
  } }, "+ filter");
  const summary = h("span", { class: "muted small" });
  const search = h("input", { type: "search", placeholder: "Search player", oninput: () => draw() });
  const out = h("div");
  let view = getView();
  let res = null;
  let punted = new Set(); // the punts res was calculated with
  let blended = false; // whether res used the projection and player weights (then Blend $ shows)
  let adv = null; // the advanced stats res was merged with: {matched} or {error}; null = not asked

  function draw() {
    if (!res) return;
    const toggle = h("div", { class: "segmented" },
      VIEWS.map(([v, label]) =>
        h("button", { class: v === view ? "active" : "", onclick: () => { view = v; setView(v); draw(); } }, label)));
    const kept = PUNTABLE.filter((c) => !punted.has(c));
    const note = view === "dollars"
      ? `Each category's (z × $${res.dollars_per_z} per z ${res.base_dollars >= 0 ? "+" : "−"} its share of `
        + `$${Math.abs(res.base_dollars).toFixed(2)}, the price at a z of 0)${punted.size ? " × its weight" : ""}, so a player's categories add up `
        + `to his price (below $1 to where his price would be on the same line, so under $1 and negative).`
        + (punted.size ? ` Weights: ${kept.map((c) => `${c} ${(100 * res.weights[c]).toFixed(1)}%`).join(", ")}.` : "")
      : view === "z"
        ? "z-scores per category; turnovers are flipped, so higher is always better."
        : "Per-game stats.";
    const [first, last] = res.span_dates || [];
    const games = first ? `Stats from games ${first} to ${last}${num(minMinutes) ? ` with ${num(minMinutes)}+ minutes` : ""}. ` : "No games in this span. ";
    const shown = res.players.filter((p) => fold(p.Name).includes(fold(search.value.trim()))
      && (!pickedTeams.size || pickedTeams.has(p.Owner || FREE)) && passes(p, filters));
    const active = filters.filter((f) => filterValue(f) !== null).length;
    const advShown = adv && !adv.error;
    const tp = res.team_pct;
    const pctText = (c) => `${tp[c].att.toFixed(1)} ${c === "fg%" ? "FGA" : "FTA"} per game (league ${tp[c].avg_att.toFixed(1)}: `
      + `${c} impacts ×${tp[c].scale.toFixed(2)})`;
    const teamNote = tp ? h("p", { class: "muted small" }, `Team $ is for ${tp.team}: ${pctText("fg%")}, ${pctText("ft%")}, `
      + `over ${tp.games} games played (team log of ${tp.day}). Each player's FG% / FT% impact is attempts × (his % − the league's %) `
      + `× league attempts ÷ the team's; the team's own % isn't used and the other categories don't change.`) : null;
    // replaceChildren would print a null as the text "null": the lines that aren't there are dropped.
    out.replaceChildren(...[
      h("div", { class: "controls" }, toggle, h("span", { class: "muted small" }, games + note
        + (active ? ` ${shown.length} of ${res.players.length} players pass the filters.` : ""))),
      adv?.error ? h("p", { class: "error small" }, `Advanced stats: ${adv.error}`) : null,
      teamNote,
      advShown ? h("p", { class: "muted small" }, `Advanced stats: NBA.com tracking, per game over the same dates (${adv.season} season); `
        + `found for ${adv.matched} of ${res.players.length} players. They don't count toward any price.`) : null,
      table(shown, [
        { key: "Rank", label: "#", fmt: "int", cls: "num" },
        { key: "Name", label: "Player", player: true },
        { key: "Owner" },
        ...(blended ? [{ key: "Price", label: "Blend $", fmt: "dec1", cls: "num strong",
          title: "Season stats blended with the projection (the Projection = games box at the top) and the Player weights tab. "
            + "Auction price: everyone past the top 120 is $1 or $0." }] : []),
        {
          key: "Season_Price", label: "Actual $", cls: blended ? "num" : "num strong",
          title: "What he has been worth so far: season stats only, no projection or player weights (under the punt ticked). "
            + "Past the top 120 it keeps going under $1 and negative.",
          fmt: (v) => (v < 0 ? `-${(-v).toFixed(1)}` : v.toFixed(1)),
          style: (r) => (r.Season_Price < 0 ? "color: var(--error)" : ""),
        },
        ...(tp ? [{
          key: "Team_Price", label: "Team $", cls: "num",
          title: `${blended ? "Blend $" : "Actual $"} with FG% / FT% valued for ${tp.team} (players at $1 or less continue on the price line, so it can go negative)`,
          fmt: (v) => (v == null ? "—" : v.toFixed(1)),
        }, {
          key: "Team_Diff", label: "vs normal", cls: "num",
          title: `Team $ minus the normal price: what ${tp.team}'s own FG% / FT% and shot volume add or take away`,
          render: (r) => (r.Team_Diff == null ? "—" : signed(r.Team_Diff)),
          style: (r) => (r.Team_Diff > 0 ? "color: var(--ok)" : r.Team_Diff < 0 ? "color: var(--error)" : ""),
        }] : []),
        ...(punted.size ? [{
          key: "Price_Change", label: "vs no punt", cls: "num",
          render: (r) => (r.Price_Change == null ? "—" : signed(r.Price_Change)),
        }] : []),
        { key: "Mean_Z", label: "Mean z", fmt: "dec2", cls: "num", style: (r) => zStyle(r.Mean_Z) },
        { key: "g", fmt: "int", cls: "num" },
        { key: "mpg", label: "min", fmt: "dec1", cls: "num", title: "Minutes per game (over the same games as the stats)" },
        ...categoryColumns(view, punted),
        ...(tp && view === "z" ? ["fg%", "ft%"].map((c) => ({ key: `team_z_${c}`, label: `${c} z team`, fmt: "dec2", cls: "num",
          title: `${c} z for ${tp.team}`, style: (r) => zStyle(r[`team_z_${c}`]) })) : []),
        ...(advShown ? ADVANCED.map(([k, label, title], i) => ({ key: k, label, title, fmt: "dec1", cls: `num${i === 0 ? " sep" : ""}` })) : []),
      ]),
    ].filter(Boolean));
  }

  function span() {
    const s = { kind: spanKind.value, min_minutes: num(minMinutes) };
    if (s.kind === "games") s.games = num(lastGames) || 10;
    if (s.kind === "range") Object.assign(s, { start: start.value || null, end: end.value || null });
    return s;
  }

  // What the collapsed panel shows: the filters that are on.
  function describe() {
    const kind = spanKind.value;
    const parts = [kind === "games" ? `last ${num(lastGames) || 10} games`
      : kind === "range" ? `${start.value || "start"} to ${end.value || "today"}` : SPANS.find(([v]) => v === kind)[1].toLowerCase()];
    if (num(minMinutes)) parts.push(`games with ${num(minMinutes)}+ min`);
    if (num(minGames)) parts.push(`${num(minGames)}+ games`);
    if (punts.size) parts.push(`punt ${[...punts].join(", ")}`);
    if (perPlayer.checked) parts.push("projection + player weights");
    if (freeOnly.checked) parts.push("free agents only");
    if (advanced.checked) parts.push("advanced stats");
    if (teamPct.checked) parts.push(`team % values${teamPctPick.selectedOptions[0] ? `: ${teamPctPick.selectedOptions[0].text}` : ""}`);
    if (pickedTeams.size) parts.push(`teams: ${[...pickedTeams].join(", ")}`);
    for (const f of filters) {
      if (filterValue(f) !== null) parts.push(`${fieldLabel(f.field)} ${f.op === "below" ? "≤" : "≥"} ${f.value}`);
    }
    summary.textContent = parts.join(" · ");
  }

  async function run() {
    describe();
    const sent = new Set(punts);
    // Asked for alongside the prices (NBA.com can take a few seconds); a failure only drops these columns.
    const advAsk = advanced.checked ? post("/api/advanced", { span: span() }).catch((e) => ({ error: e.message })) : null;
    const data = await load(out, () =>
      post("/api/pricing", {
        punt_categories: [...sent],
        min_games: Number(minGames.value) || null,
        league_id: leagueId,
        free_agents_only: freeOnly.checked,
        max_overweight: Math.max(0, Number(overweight.value) || 0),
        per_player_weights: perPlayer.checked,
        span: span(),
        team_pct: teamPct.checked,
        team_pct_team: getPref(teamPctKey, "") || null,
        // Unticked: season stats only, so the z-scores and $ per category match Actual $.
        ...(perPlayer.checked ? {} : { projection_weight_games: 0 }),
      }),
    );
    if (!data) return;
    data.players.forEach((p) => { p.ato = ato(p); });
    adv = null;
    if (advAsk) {
      const a = await advAsk;
      if (a.error) adv = { error: a.error };
      else {
        let matched = 0;
        for (const p of data.players) {
          const row = a.players[fold(p.Name).trim()];
          if (row) matched += 1;
          for (const [k] of ADVANCED) p[k] = row ? row[k] : null;
        }
        adv = { matched, season: a.season };
      }
    }
    // Rank by price among the players shown, so it stays put when another column is sorted.
    const key = perPlayer.checked ? "Price" : "Season_Price";
    [...data.players].sort((a, b) => (b[key] ?? -1e9) - (a[key] ?? -1e9)).forEach((p, i) => { p.Rank = i + 1; });
    res = data;
    drawTeamPct(data.team_pct);
    const owners = [...new Set(data.players.map((p) => p.Owner).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    drawTeams([...owners, FREE]);
    blended = perPlayer.checked;
    punted = sent;
    draw();
  }

  const panel = h("details", { class: "card filters", open: getPref("ftna.pricingFiltersOpen", "1") === "1",
    ontoggle: () => setPref("ftna.pricingFiltersOpen", panel.open ? "1" : "0") },
    h("summary", {}, h("strong", {}, "Filters"), " ", summary),
    h("div", { class: "controls" },
      h("label", { class: "inline", title: "Which games the stats (and so the prices) come from" }, "Stats from ", spanKind),
      gamesBox, rangeBox,
      h("label", { class: "inline", title: "Leave out games in which a player played fewer minutes (0 = every game)" },
        "Only games with at least ", minMinutes, " minutes"),
      h("label", { class: "inline", title: "Leave out players with fewer games (after the filters above)" }, "Min games ", minGames),
    ),
    h("div", { class: "controls" },
      h("span", { class: "muted" }, "Punt:"),
      PUNTABLE.map((c) => {
        const box = h("input", { type: "checkbox", checked: punts.has(c), onchange: (e) => {
          if (e.target.checked) punts.add(c); else punts.delete(c);
          remember("ftna.pricingPunts", () => [...punts].join(","))();
        } });
        return h("label", { class: "inline" }, box, c);
      }),
      h("label", {
        class: "inline",
        title: "DraftUtils' correlation weighting, used only under a punt: each kept category is weighted by "
          + "(1 + its average correlation with the punted categories × this value), then the weights are normalised. "
          + "0 = every kept category weighs the same.",
      }, "Correlation weight ", overweight),
    ),
    h("div", { class: "controls" },
      h("label", { class: "inline", title: "Ticked: also show Blend $, from the stats above blended with the projection (the "
          + "Projection = games box) and the Player weights tab. Unticked: the stats only (Actual $)." },
        perPlayer, "Use player weights and projection"),
      h("label", { class: "inline" }, freeOnly, "Free agents only"),
      h("label", { class: "inline", title: "Also show deflections, contested shots, rim contests and potential assists per game "
        + "(NBA.com tracking, same dates; only for date spans, not last N games or a minutes cutoff). Not priced." },
      advanced, "Advanced stats"),
      h("label", { class: "inline", title: "Also price FG% and FT% for one fantasy team: a player's impact (against the league's "
        + "percentage) is scaled by how many shots that team takes per game compared with the league (from its season team log). "
        + "Adds Team $ and its difference from the normal price." },
      teamPct, "Use per team percentage contribution values"),
      teamPctInfo,
      teamPctPick,
      teamsPick,
    ),
    teamPctHelp,
    h("div", { class: "controls" },
      h("span", { class: "muted", title: "Only players for whom every row holds. They only hide players: "
        + "the prices are still calculated over everyone, and a/to never counts toward a price." }, "Show only players with:"),
      filterRows, addFilter),
  );

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Pricing")),
    panel,
    h("div", { class: "controls" }, h("button", { onclick: run }, "Recalculate"), search),
    out,
  );
  run();
}
