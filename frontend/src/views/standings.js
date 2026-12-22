import { get } from "../api.js";
import { h, load, paceDiff } from "../dom.js";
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
    { key: "Team", title: "Click a team for its roster's prices",
      render: (r) => h("a", { href: "#", class: "team-link", onclick: (e) => { e.preventDefault(); showTeam(r.Team); } }, r.Team) },
    { key: "Total", fmt: "dec1", cls: "num strong" },
    ...(hasValues ? [{ key: "value", label: "Roster $", cls: "num", render: (r) => worth(r.value, r.value_neg) }] : []),
    ...(hasValues && data.teams.some((r) => r.punts) ? [{ key: "punt_value", label: "Punt $", cls: "num",
      title: "The roster under the team's punts (yours from Set lineups, others' as set on the Trade page)",
      render: (r) => (r.punts ? h("span", {}, worth(r.punt_value, r.punt_value_neg), " ",
        h("span", { class: "muted small" }, r.punts.join(", "))) : "") }] : []),
    ...(data.teams[0] && "GP" in data.teams[0] ? [{ key: "GP", fmt: "int", cls: "num nowrap",
      title: data.pace ? `In brackets: games over (green) or under (red) the ${data.pace.desired.toFixed(1)} desired by now `
        + `(${(100 * data.pace.share).toFixed(1)}% of the NBA's games from ${data.pace.start} to ${data.pace.end} x ${data.pace.cap})` : "",
      render: (r) => (data.pace && r.GP != null ? h("span", {}, Math.round(r.GP).toLocaleString(), " ", paceDiff(r.GP - data.pace.desired))
        : r.GP == null ? "—" : Math.round(r.GP).toLocaleString()) }] : []),
    ...cats.map((c) => ({
      key: c,
      label: perGame && !PCT.has(c) ? `${c}/G` : c,
      cls: "num",
      render: (r) => `${value(c, r[c])} (${r[`${c} pts`]})`,
    })),
  ];
  // A team's price breakdown, opened by clicking its name: every rostered player's Actual $.
  const breakdown = h("div");
  async function showTeam(team) {
    const res = await load(breakdown, () => get(`/api/league/${leagueId}/team-prices?team=${encodeURIComponent(team)}`));
    if (!res) return;
    const sum = (key, sign) => res.players.reduce((t, p) => t + (p[key] != null && Math.sign(p[key]) === sign ? p[key] : 0), 0);
    const priceCol = (key, label, title, strong) => ({
      key, label, title, cls: strong ? "num strong" : "num",
      render: (p) => (p[key] == null ? "no stats" : money(p[key])),
      style: (p) => (p[key] < 0 ? "color: var(--error)" : ""),
    });
    const punting = res.punts.length > 0;
    const columns = [
      { key: "name", label: "Player", player: true },
      { key: "slot", label: "Spot" },
      { key: "team", label: "NBA" },
      { key: "status", label: "Status" },
      priceCol("actual", "Actual $", "What he has been worth so far: season stats only, no projection or player weights", !punting),
      ...(punting ? [priceCol("punt", `Punt $ (${res.punts.join(", ")})`, "Actual $ under the team's punt", true)] : []),
    ];
    const total = (key) => h("span", { class: "nowrap" }, money(sum(key, 1)),
      sum(key, -1) ? [" ", h("span", { class: "error" }, `(${money(sum(key, -1))})`)] : "");
    breakdown.replaceChildren(h("div", { class: "card" },
      h("div", { class: "view-head" }, h("h3", {}, `${res.team}: roster prices`),
        h("button", { class: "secondary", onclick: () => breakdown.replaceChildren() }, "Close")),
      table([...res.players].sort((a, b) => (b.actual ?? -1e9) - (a.actual ?? -1e9)), columns, {
        footer: { name: "Total (negatives in brackets)", actual: total("actual"),
          ...(punting ? { punt: total("punt") } : {}) },
      })));
    breakdown.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  const toggle = h("div", { class: "segmented" },
    [["totals", "Totals"], ["per_game", "Per game"]].map(([m, label]) =>
      h("button", { class: m === mode ? "active" : "", onclick: () => { setMode(m); render(el, ctx); } }, label)));
  el.replaceChildren(
    h("div", { class: "view-head" },
      h("h2", {}, perGame ? "Standings per game" : "Standings"),
      toggle,
      h("span", { class: "muted" }, `Read from Yahoo ${league.fetched_at ? new Date(league.fetched_at).toLocaleString() : "—"}`
        + (data.game_cap ? ` · game cap ${data.game_cap}` : "")
        + (data.pace ? ` · desired GP by now ${data.pace.desired.toFixed(1)}` : ""))),
    h("p", { class: "muted small" },
      (perGame ? "Counting stats divided by games played (GP); FG% and FT% unchanged. Roto points in brackets"
        : "Season totals with roto points per category in brackets") + (SOURCE_NOTE[data.points_source] || ".")
      + (hasValues ? " Roster $: the roster's Set lineups prices summed (positive), with the negative ones in brackets"
        + (data.teams.some((r) => r.punts) ? "; Punt $: under the team's punts, where they're set (yours on Set lineups, "
          + "others on the Trade page)." : ".") : "")),
    data.pace_error ? h("p", { class: "error small" }, `No desired games: ${data.pace_error}`) : null,
    table(data.teams, columns, { highlight: (r) => r.Team === data.my_team }),
    breakdown,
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
