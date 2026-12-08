// Price math: what Actual $ is built from. The pool's mean and std per category, how the categories' z-scores
// correlate, and the z and $ one assist, 3, missed free throw, ... adds to a game's line.
import { get } from "../api.js";
import { h, load } from "../dom.js";
import { table } from "../table.js";
import { zStyle } from "./shared.js";

const num = (v, d = 2) => (v == null ? "" : v.toFixed(d));
const signed = (v, d = 2) => (v > 0 ? "+" : "") + v.toFixed(d);
const money = (v) => `${v < 0 ? "-" : "+"}$${Math.abs(v).toFixed(2)}`;
const pct = (v) => `${(100 * v).toFixed(1)}%`;

export async function render(el, ctx) {
  const data = await load(el, () => get(`/api/price-math${ctx.leagueId ? `?league_id=${ctx.leagueId}` : ""}`));
  if (!data) return;
  const L = data.labels;
  const perZ = data.dollars_per_mean_z;

  const cats = table(data.categories, [
    { key: "label", label: "Category", cls: "strong" },
    { key: "mean", label: "Mean", cls: "num", title: "The pool's average per game (percentages: makes above the pool % per game)",
      render: (c) => (c.pool_pct == null ? num(c.mean) : num(c.mean, 3)) },
    { key: "std", label: "Std", cls: "num", title: "The pool's standard deviation per game: one std = 1 z",
      render: (c) => num(c.std, 3) },
    { key: "pool_pct", label: "Pool %", cls: "num", title: "The pool's makes over its attempts (weighted by attempts)",
      render: (c) => (c.pool_pct == null ? "" : pct(c.pool_pct)) },
    { key: "pool_attempts", label: "Attempts/game", cls: "num", title: "The pool's average attempts per game",
      render: (c) => num(c.pool_attempts, 1) },
    { key: "per_unit_z", label: "z of one", cls: "num",
      title: "z one more of it adds to a game's line (1 / std; for FG% and FT%: one make above the pool %)",
      render: (c) => signed(c.per_unit_z, 3) },
  ]);

  const breakdown = (parts) => Object.entries(parts).map(([k, z]) => `${L[k]} ${signed(z)}`).join(", ");
  const events = table(data.events, [
    { key: "event", label: "Event", cls: "strong" },
    { key: "own_z", label: "Mean z (its category)", cls: "num", render: (e) => signed(e.own_z / 9, 3), style: (e) => zStyle(e.own_z),
      title: "Only the category it belongs to (a 3 without its points and its made FG)" },
    { key: "own_price", label: "$", cls: "num", render: (e) => money(e.own_price) },
    { key: "full_mean_z", label: "Mean z (all it adds)", cls: "num", render: (e) => signed(e.full_mean_z, 3), style: (e) => zStyle(9 * e.full_mean_z),
      title: "With what comes along: a made 3 is also 3 points and a made FG; a made FT is also a point" },
    { key: "full_price", label: "$", cls: "num strong", render: (e) => money(e.full_price) },
    { key: "full", label: "Made of", render: (e) => breakdown(e.full) },
  ]);

  const labels = data.corr.labels;
  const corr = h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, ""), labels.map((l) => h("th", { class: "num" }, l)))),
    h("tbody", {}, data.corr.matrix.map((row, i) => h("tr", {}, h("th", {}, labels[i]),
      row.map((v, j) => h("td", { class: "num", style: i === j ? "" : zStyle(v) }, i === j ? "" : v.toFixed(2))))))));

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Price math")),
    h("p", { class: "muted small" }, `How Actual $ is calculated (season stats only, no projection, no punt, ${data.nteams} teams). `
      + `Each category's z = (per-game stat - mean) / std, where the mean and std are the pool's: the top ${data.pool_size} players `
      + `(${data.nteams} teams x 13) by mean z (the mean of the categories' z), found by repeating until the pool stops changing. Turnovers count negative. `
      + `FG% and FT% use impact = (player % - pool %) x attempts per game, i.e. makes above the pool's %. `
      + `Prices are linear in mean z: $${perZ.toFixed(2)} per unit of mean z.`),
    ...(data.converged ? [] : [h("p", { class: "warn small" }, "The pool didn't settle within 10 rounds; "
      + "the correlations below are over the last round's top players, a few may differ from the pool the means come from.")]),
    h("div", { class: "card" }, h("h3", {}, "Mean and std per category"), cats),
    h("div", { class: "card" }, h("h3", {}, "A game of zeros"),
      h("p", { class: "muted small" }, "0 points, 0 rebounds, ..., 0 turnovers, 0/0 from the field and 0/0 from the line, "
        + "on the game log's scale (what a season of such games would be worth). Each category is just (0 - mean) / std; "
        + "0/0 shooting is exactly the pool's %, so FG% and FT% are 0. No turnovers is the one thing it does well."),
      table([{ label: "z", ...data.zero_game.z, Z: data.zero_game.Z, price: data.zero_game.price }], [
        { key: "label", label: "" },
        ...Object.keys(data.zero_game.z).map((k) => ({ key: k, label: L[k], cls: "num",
          render: (r) => signed(r[k]), style: (r) => zStyle(r[k]) })),
        { key: "Z", label: "Mean z", cls: "num strong", render: (r) => signed(r.Z) },
        { key: "price", label: "$", cls: "num strong", render: (r) => money(r.price),
          title: "Mean z on Actual $'s line: $ per mean z x mean z + the line's intercept" },
      ])),
    h("div", { class: "card" }, h("h3", {}, "What a single event is worth"),
      h("p", { class: "muted small" }, "The mean z and $ one event adds to a game's line (one category's z is 1/9 of a unit of mean z; the game log's scale: a game's $ is what a "
        + "season of games like it would be worth). Over a season it's spread over his games: one more assist in one of 60 games "
        + "moves his season by 1/60 of it. A made FG/FT counts against the pool %, so a make is worth (1 - pool %) and a miss "
        + "-pool % makes above it, divided by the std."),
      events),
    h("div", { class: "card" }, h("h3", {}, "Correlation between categories"),
      h("p", { class: "muted small" }, `Over the pool's z-scores (TO is z, so higher = fewer turnovers). Green: they come together; `
        + "red: one comes at the other's cost."),
      corr),
  );
}
