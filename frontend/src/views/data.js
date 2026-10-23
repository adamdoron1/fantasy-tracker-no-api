import { get, post } from "../api.js";
import { h, message } from "../dom.js";
import { showStatsSource } from "../source.js";

const STEPS = [
  ["schedule", "NBA schedule", "ESPN, a few seconds"],
  ["boxscores", "Box scores", "NBA API; the first load takes a while"],
  ["injuries", "Injuries", "BasketballMonster plus Yahoo statuses from the saved rosters"],
];

let timer = null;

// Share of a player's numbers that comes from his season stats after n games.
const seasonShare = (n, w) => (w + n ? n / (w + n) : 0);

async function weightCard() {
  const box = h("div", { class: "card" });
  const settings = await get("/api/settings/stats").catch(() => null);
  if (!settings) return box;
  const input = h("input", { type: "number", min: 0, step: 1, value: settings.projection_weight_games, class: "narrow" });
  const example = h("div");
  const status = h("p", { class: "small" });
  function drawExample() {
    const w = Math.max(0, Number(input.value) || 0);
    example.replaceChildren(h("table", { class: "compact" },
      h("thead", {}, h("tr", {}, h("th", {}, "Games played"), [0, 5, 10, 20, 40].map((n) => h("th", { class: "num" }, String(n))))),
      h("tbody", {}, h("tr", {}, h("td", {}, "From season stats"),
        [0, 5, 10, 20, 40].map((n) => h("td", { class: "num" }, `${Math.round(100 * seasonShare(n, w))}%`))))));
  }
  input.oninput = drawExample;
  async function save() {
    try {
      await post("/api/settings/stats", { projection_weight_games: Math.max(0, Number(input.value) || 0) });
      status.className = "small ok-text";
      status.textContent = "Saved. Every tab now uses the new blend.";
      showStatsSource();
    } catch (e) {
      status.className = "small error";
      status.textContent = `Couldn't save: ${e.message}`;
    }
  }
  drawExample();
  box.replaceChildren(
    h("h3", {}, "Projections vs. season stats"),
    h("p", { class: "muted small" },
      "Once there are box scores, each player's stats blend his projection with his season averages: " +
      "(projection × W + season average × games played) ÷ (W + games played). W is how many games the projection " +
      "counts as, so every player moves to his own numbers as his sample grows. 0 = season stats only."),
    h("label", { class: "inline" }, "Projection counts as ", input, " games"),
    h("button", { onclick: save }, "Save"),
    example,
    status,
  );
  return box;
}

export async function render(el) {
  const logBox = h("pre", { class: "log" });
  const stateLine = h("p");
  const checks = STEPS.map(([id]) => h("input", { type: "checkbox", checked: true, value: id }));

  async function poll() {
    const s = await get("/api/data/status").catch((e) => ({ state: "error", log: [e.message] }));
    stateLine.replaceChildren(message(s.state === "running" ? `Running: ${s.step}…` : `Last run: ${s.state}`, s.state === "failed" ? "error" : "muted"));
    logBox.textContent = s.log.join("\n");
    clearTimeout(timer);
    if (s.state === "running" && el.isConnected) timer = setTimeout(poll, 2000);
    else showStatsSource();
  }

  async function start() {
    const steps = checks.filter((c) => c.checked).map((c) => c.value);
    try {
      await post("/api/data/refresh", { steps });
    } catch (e) {
      stateLine.replaceChildren(message(e.message, "error"));
    }
    poll();
  }

  const weightBox = h("div");
  weightCard().then((box) => weightBox.replaceChildren(box));
  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "NBA data")),
    weightBox,
    h("p", { class: "muted small" }, "Stats, schedule and injuries come from NBA sources, not Yahoo. Refresh them daily; the views use them for pricing, projections and the planner."),
    h("div", { class: "card" },
      STEPS.map(([, label, note], i) => h("label", { class: "row" }, checks[i], h("b", {}, label), h("span", { class: "muted small" }, note))),
      h("button", { onclick: start }, "Refresh NBA data"),
      stateLine,
      logBox),
  );
  poll();
}
