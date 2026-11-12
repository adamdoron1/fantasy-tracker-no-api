import { get } from "../api.js";
import { h, load, withFace } from "../dom.js";

const RANGES = [7, 14, 30];

export async function render(el, { leagueId }) {
  const data = await load(el, () => get(`/api/league/${leagueId}/schedule`));
  if (!data) return;
  let days = 14;
  const grid = h("div", { class: "table-wrap" });
  const last = data.days.at(-1);

  const usage = h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Slot"), h("th", { class: "num" }, "Used"), h("th", { class: "num" }, "Planned by end"), h("th", { class: "num" }, "Cap"))),
    h("tbody", {}, Object.entries(data.slot_counts).map(([slot, n]) =>
      h("tr", {},
        h("td", {}, n > 1 ? `${slot} ×${n}` : slot),
        h("td", { class: "num" }, String(data.initial_usage[slot] ?? 0)),
        h("td", { class: "num" }, String(last?.usage[slot] ?? 0)),
        h("td", { class: "num" }, String(n * data.max_games_per_slot))))));

  function drawGrid() {
    const shown = data.days.slice(0, days);
    const players = [...new Set(shown.flatMap((d) => d.players.map((p) => p.name)))];
    const cell = (d, name) => {
      const p = d.players.find((x) => x.name === name);
      if (!p || !p.opponent) return h("td", { class: "cell off" }, "");
      const label = p.slot || (p.reason === "injured" ? "INJ" : p.reason === "cap_full" ? "cap" : "BN");
      return h("td", { class: `cell ${p.slot ? "on" : "bench"}`, title: `${p.opponent}${p.injury ? ` · ${p.injury}` : ""}` }, label);
    };
    grid.replaceChildren(
      h("table", { class: "grid" },
        h("thead", {}, h("tr", {}, h("th", {}, "Player"),
          shown.map((d) => h("th", { class: "num" }, new Date(`${d.date}T12:00`).toLocaleDateString(undefined, { weekday: "short", day: "numeric" }))))),
        h("tbody", {}, players.map((name) => h("tr", {}, h("td", {}, withFace(name)), shown.map((d) => cell(d, name)))))),
    );
  }

  const rangeButtons = h("div", { class: "segmented" }, RANGES.map((n) =>
    h("button", { class: n === days ? "active" : "", onclick: (e) => {
      days = n;
      for (const b of rangeButtons.children) b.classList.toggle("active", b === e.target);
      drawGrid();
    } }, `${n} days`)));

  drawGrid();
  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Schedule planner"),
      h("span", { class: "muted" }, `Planning from ${data.start_date} · cap ${data.max_games_per_slot} per slot`)),
    h("div", { class: "card" }, h("h3", {}, "Games per slot"), usage),
    h("div", { class: "view-head" }, h("h3", {}, "Planned lineup"), rangeButtons),
    h("p", { class: "muted small" }, "Slot each player fills on days they play. Hover a cell for the opponent."),
    grid,
  );
}
