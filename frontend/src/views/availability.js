// Rare free agents: players rostered in some of my leagues and free in others, most-rostered first.
import { get } from "../api.js";
import { h, load } from "../dom.js";
import { table } from "../table.js";

const fold = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
const money = (v) => (v == null ? "no stats" : v < 0 ? `-$${(-v).toFixed(1)}` : `$${v.toFixed(1)}`);

function getPref(key, fallback) {
  try {
    return localStorage.getItem(key) ?? fallback;
  } catch {
    return fallback;
  }
}

function setPref(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // private window: the choice just won't be remembered
  }
}

export async function render(el) {
  const data = await load(el, () => get("/api/availability"));
  if (!data) return;
  const names = Object.fromEntries(data.leagues.map((l) => [l.league_id, l.name]));
  const total = data.leagues.length;
  const freeIn = h("select", { onchange: () => { setPref("ftna.freeIn", freeIn.value); draw(); } },
    h("option", { value: "" }, "any of my leagues"),
    data.leagues.map((l) => h("option", { value: l.league_id }, l.name)));
  freeIn.value = names[getPref("ftna.freeIn", "")] ? getPref("ftna.freeIn", "") : "";
  const search = h("input", { type: "search", placeholder: "Search player", oninput: () => draw() });
  const out = h("div");

  function draw() {
    const q = fold(search.value.trim());
    const rows = data.players
      .filter((p) => (!freeIn.value || p.free.includes(freeIn.value)) && fold(p.name).includes(q))
      .map((p, i) => ({ ...p, Rank: i + 1 }));
    out.replaceChildren(
      h("p", { class: "muted small" }, `${rows.length} players.`),
      table(rows, [
        { key: "Rank", label: "#", fmt: "int", cls: "num" },
        { key: "name", label: "Player", player: true },
        { key: "nba_team", label: "NBA" },
        { key: "status", label: "Status", render: (p) => p.status || "" },
        { key: "n_rostered", label: "Rostered", cls: "num strong",
          title: "In how many of the leagues he's on a roster (hover for the teams)",
          render: (p) => h("span", { title: Object.entries(p.rostered).map(([id, r]) => `${names[id]}: ${r.team}${r.mine ? " (mine)" : ""}`).join("\n") },
            `${p.n_rostered} of ${total}`) },
        { key: "actual", label: "Actual $", cls: "num", render: (p) => money(p.actual),
          title: "What he has been worth so far: season stats only (12 teams, no punt)",
          style: (p) => (p.actual < 0 ? "color: var(--error)" : "") },
        { key: "free", label: "Free in", render: (p) => h("span", { class: "league-chips" },
          p.free.map((id) => h("span", { class: `league-chip${id === freeIn.value ? " on" : ""}` }, names[id]))) },
        { key: "mine", label: "On my team in", render: (p) => Object.entries(p.rostered).filter(([, r]) => r.mine)
          .map(([id]) => names[id]).join(", ") },
      ]),
    );
  }

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Rare free agents")),
    h("p", { class: "muted small" }, "Players on a roster in at least one of your leagues and free in at least one other, "
      + "ranked by how many leagues roster them (the more managers want him, the likelier he's worth a look), then by Actual $. "
      + "Rosters as of the last Refresh from Yahoo; waiver status isn't known."),
    ...(data.partial?.length ? [h("p", { class: "warn small" }, `Left out until every roster is read in one refresh: `
      + `${data.partial.join(", ")}. Refresh all leagues from Yahoo to include them.`)] : []),
    h("div", { class: "controls" }, h("label", { class: "inline" }, "Free in ", freeIn), search),
    out,
  );
  draw();
}
