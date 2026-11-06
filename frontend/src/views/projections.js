import { get } from "../api.js";
import { h, load } from "../dom.js";
import { categoryChart } from "./category_chart.js";
import { CATS, fmtProjected, modeToggle, playersUsed, projectedTable, projectedValue, projectionMode } from "./shared.js";

// The projection weight chosen here; null = the saved setting (NBA data tab). Kept while the app is open.
let chosenWeight = null;

export async function render(el, ctx) {
  const { leagueId } = ctx;
  const query = chosenWeight === null ? "" : `?weight=${chosenWeight}`;
  const [data, settings] = await load(el, () => Promise.all([
    get(`/api/league/${leagueId}/projections${query}`),
    get("/api/settings/stats").catch(() => null),
  ])) || [];
  if (!data) return;
  const weight = h("input", {
    type: "number", min: 0, step: 1, class: "narrow",
    value: chosenWeight ?? settings?.projection_weight_games ?? 10,
  });
  const recalc = () => {
    chosenWeight = Math.max(0, Number(weight.value) || 0);
    render(el, ctx);
  };
  weight.onkeydown = (e) => e.key === "Enter" && recalc();
  const weightControl = h("div", { class: "controls" },
    h("label", { class: "inline", title: "How many games each player's projection counts as when blended with his season averages; 0 = season stats only. Only affects this tab." },
      "Projection counts as ", weight, " games"),
    h("button", { onclick: recalc }, "Recalculate"));
  const detail = h("div");
  const showTeam = (team) => detail.replaceChildren(h("h3", {}, team), playersUsed(data.team_details[team]));

  function draw() {
    const perGame = projectionMode() === "per_game";
    el.replaceChildren(
      h("div", { class: "view-head" }, h("h2", {}, "Rest-of-season projections"), modeToggle(draw)),
      weightControl,
      h("p", { class: "muted small" },
        (perGame ? "Projected final totals divided by projected games; FG% and FT% unchanged."
          : "Projected final totals.")
        + " Roto points in brackets. Click a team to see who fills its remaining games."),
      projectedTable(data, data.my_team, showTeam, { perGame }),
      h("h3", {}, "By category"),
      h("p", { class: "muted small" }, "Each column runs from the lowest team (bottom) to the highest (top). Hover a team to pick it out."),
      categoryChart(data.standings, CATS, {
        value: projectedValue(data, perGame),
        fmt: fmtProjected(perGame),
        highlight: [data.my_team],
      }),
      detail,
    );
  }

  draw();
  if (data.my_team) showTeam(data.my_team);
}
