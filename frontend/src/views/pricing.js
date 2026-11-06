import { get, post } from "../api.js";
import { h, load } from "../dom.js";
import { table } from "../table.js";
import { zStyle } from "./shared.js";

const PUNTABLE = ["p/g", "3/g", "r/g", "a/g", "s/g", "b/g", "to/g", "fg%", "ft%"];
const VIEWS = [["stats", "Stats"], ["z", "z-scores"], ["dollars", "$ per category"]];

function getView() {
  try {
    const v = localStorage.getItem("ftna.pricingView");
    return VIEWS.some(([k]) => k === v) ? v : "stats";
  } catch {
    return "stats";
  }
}

function setView(v) {
  try {
    localStorage.setItem("ftna.pricingView", v);
  } catch {
    // private window: the choice just won't be remembered
  }
}

const signed = (v) => `${v > 0 ? "+" : ""}${v.toFixed(1)}`;

// The nine category columns in the chosen view. Cells are always coloured by the category's z-score;
// punted categories stay uncoloured since they don't count toward the price.
function categoryColumns(view, punted) {
  return PUNTABLE.map((c) => {
    const style = punted.has(c) ? undefined : (r) => zStyle(r[`z_${c}`]);
    if (view === "z") return { key: `z_${c}`, label: `${c} z`, fmt: "dec2", cls: "num", style };
    if (view === "dollars") return { key: `d_${c}`, label: `${c} $`, fmt: signed, cls: "num", style };
    return { key: c, fmt: c.includes("%") ? "pct" : "dec1", cls: "num", style };
  });
}

export async function render(el, { leagueId }) {
  const punts = new Set();
  const minGames = h("input", { type: "number", min: 0, value: 5, class: "narrow" });
  const freeOnly = h("input", { type: "checkbox" });
  // Starts at the saved blend (NBA data tab); changing it here only affects these prices.
  const settings = await get("/api/settings/stats").catch(() => null);
  const weight = h("input", { type: "number", min: 0, step: 1, value: settings?.projection_weight_games ?? 10, class: "narrow" });
  const overweight = h("input", { type: "number", min: 0, step: 0.1, value: 0.5, class: "narrow" });
  const perPlayer = h("input", { type: "checkbox" });
  const out = h("div");
  let view = getView();
  let res = null;
  let punted = new Set(); // the punts res was calculated with

  function draw() {
    if (!res) return;
    const toggle = h("div", { class: "segmented" },
      VIEWS.map(([v, label]) =>
        h("button", { class: v === view ? "active" : "", onclick: () => { view = v; setView(v); draw(); } }, label)));
    const kept = PUNTABLE.filter((c) => !punted.has(c));
    const note = view === "dollars"
      ? `Each category's weighted z × $${res.dollars_per_z} per unit of total z. A player's categories add up to `
        + `his price ${res.base_dollars >= 0 ? "minus" : "plus"} $${Math.abs(res.base_dollars).toFixed(2)}, the same for everyone above $1.`
        + (punted.size ? ` Weights: ${kept.map((c) => `${c} ${(100 * res.weights[c]).toFixed(1)}%`).join(", ")}.` : "")
      : view === "z"
        ? "z-scores per category; turnovers are flipped, so higher is always better."
        : "Per-game stats.";
    out.replaceChildren(
      h("div", { class: "controls" }, toggle, h("span", { class: "muted small" }, note)),
      table(res.players, [
        { key: "Rank", label: "#", fmt: "int", cls: "num" },
        { key: "Name", label: "Player" },
        { key: "Owner" },
        { key: "Price", fmt: "dec1", cls: "num strong" },
        ...(punted.size ? [{
          key: "Price_Change", label: "vs no punt", cls: "num",
          render: (r) => (r.Price_Change == null ? "—" : signed(r.Price_Change)),
        }] : []),
        { key: "Mean_Z", label: "Mean z", fmt: "dec2", cls: "num", style: (r) => zStyle(r.Mean_Z) },
        { key: "g", fmt: "int", cls: "num" },
        ...categoryColumns(view, punted),
      ]),
    );
  }

  async function run() {
    const sent = new Set(punts);
    const data = await load(out, () =>
      post("/api/pricing", {
        punt_categories: [...sent],
        min_games: Number(minGames.value) || null,
        league_id: leagueId,
        free_agents_only: freeOnly.checked,
        projection_weight_games: Math.max(0, Number(weight.value) || 0),
        max_overweight: Math.max(0, Number(overweight.value) || 0),
        per_player_weights: perPlayer.checked,
      }),
    );
    if (!data) return;
    // Rank by price among the players shown, so it stays put when another column is sorted.
    [...data.players].sort((a, b) => b.Price - a.Price).forEach((p, i) => { p.Rank = i + 1; });
    res = data;
    punted = sent;
    draw();
  }

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Pricing")),
    h("div", { class: "controls" },
      h("span", { class: "muted" }, "Punt:"),
      PUNTABLE.map((c) => {
        const box = h("input", { type: "checkbox", onchange: (e) => (e.target.checked ? punts.add(c) : punts.delete(c)) });
        return h("label", { class: "inline" }, box, c);
      }),
      h("label", { class: "inline" }, "Min games ", minGames),
      h("label", { class: "inline" }, freeOnly, "Free agents only"),
      h("label", { class: "inline", title: "How many games each player's projection counts as when blended with his season averages; 0 = season stats only" },
        "Projection counts as ", weight, " games"),
      h("label", { class: "inline", title: "Give the players on the Player weights tab their own projection weight, as projections and trades do" },
        perPlayer, "Use player weights"),
      h("label", {
        class: "inline",
        title: "DraftUtils' correlation weighting, used only under a punt: each kept category is weighted by "
          + "(1 + its average correlation with the punted categories × this value), then the weights are normalised. "
          + "0 = every kept category weighs the same.",
      }, "Correlation weight ", overweight),
      h("button", { onclick: run }, "Calculate"),
    ),
    out,
  );
  run();
}
