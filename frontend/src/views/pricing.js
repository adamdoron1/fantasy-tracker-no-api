import { get, post } from "../api.js";
import { h, load } from "../dom.js";
import { table } from "../table.js";

const PUNTABLE = ["p/g", "3/g", "r/g", "a/g", "s/g", "b/g", "to/g", "fg%", "ft%"];
const STAT_COLS = ["g", ...PUNTABLE];

export async function render(el, { leagueId }) {
  const punts = new Set();
  const minGames = h("input", { type: "number", min: 0, value: 5, class: "narrow" });
  const freeOnly = h("input", { type: "checkbox" });
  // Starts at the saved blend (NBA data tab); changing it here only affects these prices.
  const settings = await get("/api/settings/stats").catch(() => null);
  const weight = h("input", { type: "number", min: 0, step: 1, value: settings?.projection_weight_games ?? 10, class: "narrow" });
  const out = h("div");

  async function run() {
    const res = await load(out, () =>
      post("/api/pricing", {
        punt_categories: [...punts],
        min_games: Number(minGames.value) || null,
        league_id: leagueId,
        free_agents_only: freeOnly.checked,
        projection_weight_games: Math.max(0, Number(weight.value) || 0),
      }),
    );
    if (!res) return;
    out.replaceChildren(
      table(res.players, [
        { key: "Name", label: "Player" },
        { key: "Owner" },
        { key: "Price", fmt: "dec1", cls: "num strong" },
        { key: "Mean_Z", label: "Mean z", fmt: "dec2", cls: "num" },
        ...STAT_COLS.map((c) => ({ key: c, fmt: c.includes("%") ? "pct" : c === "g" ? "int" : "dec1", cls: "num" })),
      ]),
    );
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
      h("button", { onclick: run }, "Calculate"),
    ),
    out,
  );
  run();
}
