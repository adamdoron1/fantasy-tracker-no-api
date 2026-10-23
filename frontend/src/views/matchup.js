// This week's head-to-head matchup, projected to the end of the week.
import { get } from "../api.js";
import { h, load, message } from "../dom.js";
import { table } from "../table.js";

let includeToday = null; // null = the backend's default (before 7 pm Eastern)

const PCT = new Set(["FG%", "FT%"]);
const show = (cat, v) => (v == null ? "—" : PCT.has(cat) ? v.toFixed(3).replace(/^0/, "") : Math.round(v * 10) / 10);

export async function render(el, ctx) {
  const { leagueId, league } = ctx;
  if (!league.scoring_type.toLowerCase().includes("head")) {
    el.replaceChildren(h("h2", {}, "Matchup"), message("Matchup projections are for head-to-head leagues; pick your H2H league above."));
    return;
  }
  const q = includeToday === null ? "" : `?include_today=${includeToday}`;
  const data = await load(el, () => get(`/api/league/${leagueId}/matchup${q}`));
  if (!data) return;
  const [me, opp] = data.teams;
  const [won, lost, tied] = data.score;
  const rows = data.categories.map((c) => ({ ...c, cat: c.category }));
  const cell = (c, i, key) => show(c.cat, c[key][i]);
  const lead = (c, i) => (c.leader === i ? "background: var(--cell-on); font-weight: 600" : "");
  const todayBox = h("input", { type: "checkbox", checked: data.include_today,
    onchange: (e) => { includeToday = e.target.checked; render(el, ctx); } });

  // filter(Boolean): optional parts are null, which replaceChildren would print as "null".
  el.replaceChildren(...[
    h("div", { class: "view-head" },
      h("h2", {}, `Week ${data.week}: ${me.name} vs ${opp.name}`),
      h("span", { class: "muted" }, `${data.dates[0]} to ${data.dates[1]}`)),
    h("p", { class: "score" }, h("span", { class: "big" }, `${won}–${lost}${tied ? `–${tied}` : ""}`),
      ` projected (categories won–lost${tied ? "–tied" : ""}), with today's rosters and no more pickups.`),
    data.warnings.length ? h("p", { class: "error small" }, data.warnings.join(" · ")) : null,
    h("div", { class: "controls" },
      h("label", { class: "inline" }, todayBox, "Include today's games"),
      h("span", { class: "muted small" },
        data.days.length ? `Projecting ${data.days.length} day(s): ${data.days[0]} to ${data.days.at(-1)}` : "No days left to project this week")),
    table(rows, [
      { key: "cat", label: "Category" },
      { key: "me_now", label: `${me.name} now`, cls: "num", render: (c) => cell(c, 0, "now") },
      { key: "me_rest", label: "+ rest", cls: "num muted", render: (c) => cell(c, 0, "rest") },
      { key: "me_final", label: "= final", cls: "num", render: (c) => cell(c, 0, "final"), style: (c) => lead(c, 0) },
      { key: "opp_final", label: "final =", cls: "num", render: (c) => cell(c, 1, "final"), style: (c) => lead(c, 1) },
      { key: "opp_rest", label: "rest +", cls: "num muted", render: (c) => cell(c, 1, "rest") },
      { key: "opp_now", label: `now ${opp.name}`, cls: "num", render: (c) => cell(c, 1, "now") },
    ]),
    h("p", { class: "muted small" },
      `Games left with a lineup spot: ${me.name} ${me.games_left}, ${opp.name} ${opp.games_left}` +
      (me.benched_games || opp.benched_games ? ` (benched for lack of a slot: ${me.benched_games} / ${opp.benched_games})` : "") +
      ". Each started player adds his per-game stats (blended as on the NBA data tab); players out or on IL sit; fewer turnovers wins TO."),
    ...[me, opp].filter((t) => t.no_stats.length).map((t) =>
      h("p", { class: "muted small" }, `${t.name}: no stats for ${t.no_stats.join(", ")}, so they add nothing.`)),
  ].filter(Boolean));
}
