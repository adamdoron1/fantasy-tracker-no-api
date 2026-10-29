import { get, post } from "../api.js";
import { h, load, message } from "../dom.js";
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
  let trade = null; // the last analyzed trade: {res, teams}
  const names = Object.keys(data.teams).sort();
  const result = h("div");
  const sides = [data.my_team || names[0], names.find((n) => n !== data.my_team) || names[1]];
  const pickers = [];

  function side(i) {
    const box = h("div", { class: "card" });
    const select = h("select", {}, names.map((n) => h("option", { value: n, selected: n === sides[i] }, n)));
    function fill() {
      sides[i] = select.value;
      pickers[i] = checklist(data.teams[select.value].map((p) => p.name));
      box.replaceChildren(h("label", { class: "field" }, i === 0 ? "Team A gives" : "Team B gives", select), pickers[i].el);
    }
    select.onchange = fill;
    fill();
    return box;
  }

  // Before a trade is analyzed: the current projections. After: the post-trade projections, with
  // dashed lines where the two trading teams were.
  function drawChart() {
    const perGame = projectionMode() === "per_game";
    const fmt = fmtProjected(perGame);
    let opts = { value: projectedValue(projections, perGame), fmt, highlight: [data.my_team] };
    let rows = projections.standings;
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
        : "Current projections; analyze a trade to see where it moves the two teams."),
      categoryChart(rows, CATS, opts),
    );
  }

  async function analyze() {
    const [aGives, bGives] = [pickers[0].selected(), pickers[1].selected()];
    if (sides[0] === sides[1]) return result.replaceChildren(message("Pick two different teams.", "error"));
    if (!aGives.length && !bGives.length) return result.replaceChildren(message("Tick the players each side gives.", "error"));
    const res = await load(result, () =>
      post(`/api/league/${leagueId}/trade`, { team_a: sides[0], team_b: sides[1], a_gives: aGives, b_gives: bGives }),
    );
    if (res) {
      trade = { res, teams: [...sides] };
      drawChart();
      result.replaceChildren(
        h("p", { class: "muted small" }, "Projected roto points before and after the trade; category columns show the change."),
        compareTable(res, sides),
      );
    }
  }

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Trade analyzer")),
    h("div", { class: "two-col" }, side(0), side(1)),
    h("button", { onclick: analyze }, "Analyze trade"),
    result,
    chart,
  );
  drawChart();
}
