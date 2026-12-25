import { get } from "../api.js";
import { h, load } from "../dom.js";
import { categoryChart } from "./category_chart.js";
import { CATS, fmtProjected, modeToggle, playersUsed, projectedTable, projectedValue, projectionMode } from "./shared.js";

export async function render(el, ctx) {
  const { leagueId } = ctx;
  const data = await load(el, () => get(`/api/league/${leagueId}/projections`));
  if (!data) return;
  const detail = h("div");
  const showTeam = (team) => detail.replaceChildren(h("h3", {}, team), playersUsed(data.team_details[team]));

  function draw() {
    const perGame = projectionMode() === "per_game";
    el.replaceChildren(
      h("div", { class: "view-head" }, h("h2", {}, "Rest-of-season projections"), modeToggle(draw)),
      h("p", { class: "muted small" },
        (perGame ? "Projected final totals divided by projected games; FG% and FT% unchanged."
          : "Projected final totals.")
        + " Roto points in brackets. Click a team to see who fills its remaining games."),
      Object.keys(data.punts || {}).length ? h("p", { class: "muted small" },
        "Teams with punts set (yours on Set lineups, others on the Trade page) fill their games by z without the punted categories: "
        + Object.entries(data.punts).map(([t, c]) => `${t} (${c.join(", ")})`).join(" · ") + ".") : null,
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
