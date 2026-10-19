import { get } from "../api.js";
import { h, load } from "../dom.js";
import { playersUsed, projectedTable } from "./shared.js";

export async function render(el, { leagueId }) {
  const data = await load(el, () => get(`/api/league/${leagueId}/projections`));
  if (!data) return;
  const detail = h("div");
  const showTeam = (team) => detail.replaceChildren(h("h3", {}, team), playersUsed(data.team_details[team]));
  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Rest-of-season projections")),
    h("p", { class: "muted small" }, "Projected final totals with roto points in brackets. Click a team to see who fills its remaining games."),
    projectedTable(data, data.my_team, showTeam),
    detail,
  );
  if (data.my_team) showTeam(data.my_team);
}
