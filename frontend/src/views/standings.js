import { get } from "../api.js";
import { h, load } from "../dom.js";
import { table } from "../table.js";

const FMT = { "FG%": "pct", "FT%": "pct" };

export async function render(el, { leagueId, league }) {
  const data = await load(el, () => get(`/api/league/${leagueId}/standings`));
  if (!data) return;
  if (!data.teams.length) {
    el.replaceChildren(
      h("div", { class: "view-head" }, h("h2", {}, "Standings")),
      h("p", { class: "muted" }, "No season stats yet: the season hasn't started. Rosters are loaded, so Team z, projections, trades and pickups already work."),
      h("ul", {}, data.team_names.map((n) => h("li", { class: n === data.my_team ? "strong" : "" }, n))),
    );
    return;
  }
  const cats = data.categories;
  const columns = [
    { key: "Team" },
    { key: "Total", fmt: "dec1", cls: "num strong" },
    ...(data.teams[0] && "GP" in data.teams[0] ? [{ key: "GP", fmt: "int", cls: "num" }] : []),
    ...cats.map((c) => ({
      key: c,
      cls: "num",
      render: (r) => `${r[c] == null ? "" : FMT[c] ? r[c].toFixed(3).replace(/^0/, "") : Math.round(r[c]).toLocaleString()} (${r[`${c} pts`]})`,
    })),
  ];
  el.replaceChildren(
    h("div", { class: "view-head" },
      h("h2", {}, "Standings"),
      h("span", { class: "muted" }, `Read from Yahoo ${league.fetched_at ? new Date(league.fetched_at).toLocaleString() : "—"}`
        + (data.game_cap ? ` · game cap ${data.game_cap}` : ""))),
    h("p", { class: "muted small" }, "Season totals with roto points per category in brackets" +
      (data.points_source === "yahoo" ? " (Yahoo's own points)." : " (computed here; refresh from Yahoo to use Yahoo's points).")),
    table(data.teams, columns, { highlight: (r) => r.Team === data.my_team }),
  );
}
