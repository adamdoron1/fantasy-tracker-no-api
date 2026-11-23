import { get } from "../api.js";
import { h, load } from "../dom.js";
import { table } from "../table.js";
import { categoryChart } from "./category_chart.js";

const PCT = new Set(["FG%", "FT%"]);
const SOURCE_NOTE = {
  yahoo: " (Yahoo's own points).",
  mixed: ": per-game ranks for the counting stats, Yahoo's own points for FG% and FT%.",
  computed: " (computed here; refresh from Yahoo to use Yahoo's points).",
};

function getMode() {
  try {
    return localStorage.getItem("ftna.standingsMode") === "per_game" ? "per_game" : "totals";
  } catch {
    return "totals";
  }
}

function setMode(mode) {
  try {
    localStorage.setItem("ftna.standingsMode", mode);
  } catch {
    // private window: the choice just won't be remembered
  }
}

export async function render(el, ctx) {
  const { leagueId, league } = ctx;
  const mode = getMode();
  const perGame = mode === "per_game";
  const data = await load(el, () => get(`/api/league/${leagueId}/standings${perGame ? "?per_game=true" : ""}`));
  if (!data) return;
  if (!data.teams.length) {
    el.replaceChildren(
      h("div", { class: "view-head" }, h("h2", {}, "Standings")),
      h("p", { class: "muted" }, "No season stats yet: the season hasn't started. Rosters are loaded, so Team z, projections, trades and pickups already work."),
      h("ul", {}, data.team_names.map((n) => h("li", { class: n === data.my_team ? "strong" : "" }, n))),
    );
    return;
  }
  const value = (c, v) => {
    if (v == null) return "—";
    if (PCT.has(c)) return v.toFixed(3).replace(/^0/, "");
    return perGame ? v.toFixed(2) : Math.round(v).toLocaleString();
  };
  const cats = data.categories;
  // Roster value: the Set lineups prices of everyone on the roster, positives summed, negatives in brackets.
  const money = (v) => (v < 0 ? `-$${(-v).toFixed(1)}` : `$${v.toFixed(1)}`);
  const worth = (plus, minus) => (plus == null ? "" : h("span", { class: "nowrap" }, money(plus),
    minus ? [" ", h("span", { class: "error" }, `(${money(minus)})`)] : ""));
  const hasValues = data.teams.some((r) => r.value != null);
  const columns = [
    { key: "Team" },
    { key: "Total", fmt: "dec1", cls: "num strong" },
    ...(hasValues ? [{ key: "value", label: "Roster $", cls: "num", render: (r) => worth(r.value, r.value_neg) }] : []),
    ...(hasValues && data.punts?.length ? [{ key: "punt_value", label: `Punt $ (${data.punts.join(", ")})`, cls: "num",
      render: (r) => worth(r.punt_value, r.punt_value_neg) }] : []),
    ...(data.teams[0] && "GP" in data.teams[0] ? [{ key: "GP", fmt: "int", cls: "num" }] : []),
    ...cats.map((c) => ({
      key: c,
      label: perGame && !PCT.has(c) ? `${c}/G` : c,
      cls: "num",
      render: (r) => `${value(c, r[c])} (${r[`${c} pts`]})`,
    })),
  ];
  const toggle = h("div", { class: "segmented" },
    [["totals", "Totals"], ["per_game", "Per game"]].map(([m, label]) =>
      h("button", { class: m === mode ? "active" : "", onclick: () => { setMode(m); render(el, ctx); } }, label)));
  el.replaceChildren(
    h("div", { class: "view-head" },
      h("h2", {}, perGame ? "Standings per game" : "Standings"),
      toggle,
      h("span", { class: "muted" }, `Read from Yahoo ${league.fetched_at ? new Date(league.fetched_at).toLocaleString() : "—"}`
        + (data.game_cap ? ` · game cap ${data.game_cap}` : ""))),
    h("p", { class: "muted small" },
      (perGame ? "Counting stats divided by games played (GP); FG% and FT% unchanged. Roto points in brackets"
        : "Season totals with roto points per category in brackets") + (SOURCE_NOTE[data.points_source] || ".")
      + (hasValues ? " Roster $: the roster's Set lineups prices summed (positive), with the negative ones in brackets"
        + (data.punts?.length ? "; Punt $ is your team under your punt." : ".") : "")),
    table(data.teams, columns, { highlight: (r) => r.Team === data.my_team }),
    h("h3", {}, "By category"),
    h("p", { class: "muted small" }, "Each column runs from the lowest team (bottom) to the highest (top). Hover a team to pick it out."),
    categoryChart(data.teams, cats.map((c) => [c, perGame && !PCT.has(c) ? `${c}/G` : c]), {
      value: (r, c) => r[c],
      fmt: (c, v) => value(c, v),
      points: (r, c) => r[`${c} pts`],
      highlight: [data.my_team],
      title: perGame ? "Per-game value per category" : "Season total per category",
    }),
  );
}
