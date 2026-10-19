import { get, post } from "../api.js";
import { h, message } from "../dom.js";
import { showStatsSource } from "../source.js";

const STEPS = [
  ["schedule", "NBA schedule", "ESPN, a few seconds"],
  ["boxscores", "Box scores", "NBA API; the first load takes a while"],
  ["injuries", "Injuries", "BasketballMonster plus Yahoo statuses from the saved rosters"],
];

let timer = null;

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

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "NBA data")),
    h("p", { class: "muted small" }, "Stats, schedule and injuries come from NBA sources, not Yahoo. Refresh them daily; the views use them for pricing, projections and the planner."),
    h("div", { class: "card" },
      STEPS.map(([, label, note], i) => h("label", { class: "row" }, checks[i], h("b", {}, label), h("span", { class: "muted small" }, note))),
      h("button", { onclick: start }, "Refresh NBA data"),
      stateLine,
      logBox),
  );
  poll();
}
