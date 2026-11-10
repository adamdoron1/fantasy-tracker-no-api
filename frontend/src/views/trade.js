import { get, post } from "../api.js";
import { h, load, message } from "../dom.js";
import { table } from "../table.js";
import { categoryChart } from "./category_chart.js";
import { CATS, checklist, compareTable, fmtProjected, modeToggle, projectedValue, projectionMode } from "./shared.js";

export async function render(el, { leagueId }) {
  const loaded = await load(el, () => Promise.all([
    get(`/api/league/${leagueId}/rosters`),
    get(`/api/league/${leagueId}/projections`),
  ]));
  if (!loaded) return;
  const [data, projections] = loaded;
  const chart = h("div");
  let trade = null; // the last analyzed trade: {res, teams, aGives, bGives, base}
  const names = Object.keys(data.teams).sort();
  const result = h("div");
  const sides = [data.my_team || names[0], names.find((n) => n !== data.my_team) || names[1]];
  const pickers = [];
  const fills = []; // fills[i](team, ticked): set a side's team and tick players
  const refills = []; // redraw both sides' player lists after a trade is made

  // The analyzer's rosters: Yahoo's, then changed by every trade made with "Make this trade".
  const yahoo = Object.fromEntries(names.map((t) => [t, data.teams[t].map((p) => p.name)]));
  const origin = Object.fromEntries(names.flatMap((t) => yahoo[t].map((n) => [n, t])));
  let rosters = structuredClone(yahoo);
  let made = []; // ["A gives x, y to B for z", ...]
  let history = []; // [{rosters, baseline}] before each trade made, for Undo
  let baseline = projections; // what the chart shows with no trade analyzed: projections of `rosters`
  const madeOut = h("div");
  const label = (team) => (n) => (origin[n] && origin[n] !== team
    ? h("span", {}, n, h("span", { class: "muted small" }, ` (from ${origin[n]})`)) : n);


  function side(i) {
    const box = h("div", { class: "card" });
    const select = h("select", {}, names.map((n) => h("option", { value: n, selected: n === sides[i] }, n)));
    function fill() {
      sides[i] = select.value;
      pickers[i] = checklist(rosters[select.value], label(select.value));
      box.replaceChildren(h("label", { class: "field" }, i === 0 ? "Team A gives" : "Team B gives", select), pickers[i].el);
    }
    refills[i] = fill;
    select.onchange = fill;
    fills[i] = (team, ticked) => {
      select.value = team;
      fill();
      for (const b of pickers[i].el.querySelectorAll("input")) b.checked = ticked.includes(b.value);
    };
    fill();
    return box;
  }

  // Before a trade is analyzed: the current projections. After: the post-trade projections, with
  // dashed lines where the two trading teams were.
  function drawChart() {
    const perGame = projectionMode() === "per_game";
    const fmt = fmtProjected(perGame);
    let opts = { value: projectedValue(baseline, perGame), fmt, highlight: [data.my_team] };
    let rows = baseline.standings;
    if (trade) {
      const { res, teams } = trade;
      const was = projectedValue(res.before, perGame);
      const beforeRows = Object.fromEntries(res.before.standings.map((r) => [r.Team, r]));
      rows = res.after.standings;
      opts = {
        value: projectedValue(res.after, perGame),
        fmt,
        highlight: teams,
        before: (r, key) => (teams.includes(r.Team) && beforeRows[r.Team] ? was(beforeRows[r.Team], key) : undefined),
      };
    }
    chart.replaceChildren(
      h("div", { class: "view-head" }, h("h3", {}, trade ? "By category after the trade" : "By category"), modeToggle(drawChart)),
      h("p", { class: "muted small" }, trade
        ? "Each column runs from the lowest team (bottom) to the highest (top). Dashed lines show where the two teams were before the trade."
        : made.length ? "Projections with the trades made here; analyze another to see where it moves the two teams."
          : "Current projections; analyze a trade to see where it moves the two teams."),
      categoryChart(rows, CATS, opts),
    );
  }

  // With no trade analyzed: each team's projected roto points (with the trades made here, if any).
  function showCurrent() {
    const rows = baseline.standings.map((r) => {
      const row = { Team: r.Team, total: r.Total_Roto };
      for (const [key] of CATS) row[key] = r[`${key}_roto`];
      return row;
    });
    result.replaceChildren(
      h("p", { class: "muted small" }, (made.length ? "Projected roto points with the trades made below" : "Current projected roto points")
        + "; analyze a trade to see the change."),
      table(rows, [
        { key: "Team" },
        { key: "total", label: "Roto", fmt: "dec1", cls: "num strong" },
        ...CATS.map(([key, lbl]) => ({ key, label: lbl, fmt: "dec1", cls: "num" })),
      ], { highlight: (r) => r.Team === data.my_team }),
    );
  }

  // Back to no analyzed trade (the analyzer's rosters are unchanged by analyzing).
  function clearTrade() {
    trade = null;
    showCurrent();
    drawChart();
  }

  async function analyze() {
    const [aGives, bGives] = [pickers[0].selected(), pickers[1].selected()];
    if (sides[0] === sides[1]) return result.replaceChildren(message("Pick two different teams.", "error"));
    if (!aGives.length && !bGives.length) return result.replaceChildren(message("Tick the players each side gives.", "error"));
    const res = await load(result, () =>
      post(`/api/league/${leagueId}/trade`, {
        team_a: sides[0], team_b: sides[1], a_gives: aGives, b_gives: bGives,
        rosters: made.length ? rosters : null,
      }),
    );
    if (res) {
      trade = { res, teams: [...sides], aGives, bGives, base: rosters };
      drawChart();
      result.replaceChildren(
        h("p", { class: "muted small" }, "Projected roto points before and after the trade"
          + (made.length ? " (before = with the trades already made below)" : "") + "; category columns show the change."),
        compareTable(res, sides),
        h("div", { class: "controls" },
          h("button", { onclick: makeTrade, title: "Move the players between the two teams' lists; later trades start from there" },
            "Make this trade"),
          h("button", { class: "secondary", onclick: clearTrade, title: "Back to the standings without this trade" }, "Clear")),
      );
    }
  }

  // Applies the last analyzed trade to the analyzer's rosters, so the next one builds on it.
  function makeTrade() {
    const { teams: [a, b], aGives, bGives, base } = trade;
    if (base !== rosters) return; // already made (or rosters changed since)
    history.push({ rosters, baseline });
    rosters = structuredClone(rosters);
    rosters[a] = rosters[a].filter((n) => !aGives.includes(n)).concat(bGives);
    rosters[b] = rosters[b].filter((n) => !bGives.includes(n)).concat(aGives);
    baseline = trade.res.after;
    made.push(`${a} gives ${aGives.join(", ") || "nothing"} to ${b} for ${bGives.join(", ") || "nothing"}`);
    trade = null;
    refills.forEach((f) => f());
    showCurrent();
    drawChart();
    drawMade();
  }

  function undoTrade() {
    ({ rosters, baseline } = history.pop());
    made.pop();
    trade = null;
    refills.forEach((f) => f());
    showCurrent();
    drawChart();
    drawMade();
  }

  function drawMade() {
    madeOut.replaceChildren(...(made.length ? [
      h("div", { class: "card" },
        h("strong", {}, `Trades made here (not on Yahoo): ${made.length}`),
        h("ol", {}, made.map((m) => h("li", {}, m))),
        h("div", { class: "controls" },
          h("button", { class: "secondary", onclick: undoTrade }, "Undo last trade"),
          h("button", { class: "secondary", onclick: () => {
            rosters = structuredClone(yahoo);
            baseline = projections;
            made = [];
            history = [];
            trade = null;
            refills.forEach((f) => f());
            showCurrent();
            drawChart();
            drawMade();
          } }, "Reset to Yahoo rosters"))),
    ] : []));
  }

  // Suggested trades: near-equal prices, both teams gain projected roto points.
  const ideasOut = h("div");
  const ideaTeam = h("select", {}, names.map((n) => h("option", { value: n, selected: n === sides[0] }, n)));
  const gap = h("input", { type: "number", min: 0, step: 1, value: 5, class: "narrow" });
  const minPrice = h("input", { type: "number", min: 0, step: 1, value: 3, class: "narrow" });
  const size = h("select", {}, h("option", { value: 1 }, "1-for-1"), h("option", { value: 2 }, "up to 2-for-2"));

  async function findIdeas() {
    const res = await load(ideasOut, () => post(`/api/league/${leagueId}/trade-ideas`, {
      team: ideaTeam.value,
      max_price_gap: Math.max(0, Number(gap.value) || 0),
      max_players: Number(size.value),
      min_player_price: Math.max(0, Number(minPrice.value) || 0),
      rosters: made.length ? rosters : null,
    }));
    if (!res) return;
    if (!res.ideas.length) return ideasOut.replaceChildren(message("No trade within that price gap helps both teams."));
    const side = (players) => players.map((p) => `${p.name} $${p.price}`).join(", ");
    const signed = (v) => (v > 0 ? `+${v.toFixed(1)}` : v.toFixed(1));
    ideasOut.replaceChildren(
      h("p", { class: "muted small" }, res.found > res.ideas.length
        ? `${res.found} trades help both teams; the best ${res.ideas.length} for ${res.team}.`
        : `${res.found} trades help both teams.`),
      table(res.ideas, [
        { key: "partner", label: "With" },
        { key: "give", label: `${res.team} gives`, render: (r) => side(r.give) },
        { key: "get", label: `${res.team} gets`, render: (r) => side(r.get) },
        { key: "price_gap", label: "Price gap", fmt: signed, cls: "num" },
        { key: "gain", label: "Roto gain", fmt: signed, cls: "num strong" },
        { key: "partner_gain", label: "Partner gain", fmt: signed, cls: "num" },
        { key: "try", label: "", render: (r) => h("button", { class: "secondary", onclick: () => {
          fills[0](res.team, r.give.map((p) => p.name));
          fills[1](r.partner, r.get.map((p) => p.name));
          analyze();
          result.scrollIntoView({ behavior: "smooth" });
        } }, "Analyze") },
      ]),
    );
  }

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Trade ideas")),
    h("p", { class: "muted small" },
      "Trades whose sides are within a price gap (Pricing tab prices, no punts) and that raise both teams' projected roto points. "
      + "They start from the trades made in the analyzer below, if any."),
    h("div", { class: "controls" },
      h("label", { class: "inline" }, "For ", ideaTeam),
      size,
      h("label", { class: "inline" }, "Max price gap $", gap),
      h("label", { class: "inline" }, "Skip players under $", minPrice),
      h("button", { onclick: findIdeas }, "Find trades")),
    ideasOut,
    h("div", { class: "view-head" }, h("h2", {}, "Trade analyzer")),
    madeOut,
    h("div", { class: "two-col" }, side(0), side(1)),
    h("button", { onclick: analyze }, "Analyze trade"),
    result,
    chart,
  );
  showCurrent();
  drawChart();
}
