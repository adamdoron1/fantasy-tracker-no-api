// Every team's mean z per category, with a list of players to leave out.
import { post } from "../api.js";
import { h, load } from "../dom.js";
import { table } from "../table.js";
import { zStyle } from "./shared.js";

// Cell tint for a z-score: red at -1 or below, green at +1 or above, clear at 0.
const fmtZ = (v) => (v === null || v === undefined ? "—" : v.toFixed(2));

function storageKey(leagueId) {
  return `ftna.ignore.${leagueId}`;
}

function loadIgnored(leagueId) {
  try {
    return JSON.parse(localStorage.getItem(storageKey(leagueId))) || [];
  } catch {
    return [];
  }
}

function saveIgnored(leagueId, names) {
  try {
    localStorage.setItem(storageKey(leagueId), JSON.stringify(names));
  } catch {
    // private window: the list just won't survive a reload
  }
}

// "plain": every counted player alike; "games": weighted by games played. Remembered.
function getMean() {
  try {
    return localStorage.getItem("ftna.teamzMean") === "games" ? "games" : "plain";
  } catch {
    return "plain";
  }
}

function setMean(v) {
  try {
    localStorage.setItem("ftna.teamzMean", v);
  } catch {
    // private window: the choice just won't be remembered
  }
}

export async function render(el, { leagueId }) {
  let ignored = loadIgnored(leagueId);
  let mean = getMean();
  let openTeam = null;

  async function draw() {
    const data = await load(el, () => post(`/api/league/${leagueId}/team-z`, { ignore: ignored }));
    if (!data) return;
    const cats = data.categories;
    const allPlayers = data.teams.flatMap((t) => t.players.map((p) => p.name)).sort();

    function setIgnored(names) {
      ignored = names;
      saveIgnored(leagueId, ignored);
      draw();
    }
    const toggle = (name) => setIgnored(ignored.includes(name) ? ignored.filter((n) => n !== name) : [...ignored, name]);

    const input = h("input", { list: "teamz-players", placeholder: "Player to ignore…" });
    const add = () => {
      const name = allPlayers.find((n) => n.toLowerCase() === input.value.trim().toLowerCase());
      if (name && !ignored.includes(name)) setIgnored([...ignored, name]);
      input.value = "";
    };
    input.onchange = add;

    const ignoreBox = h("div", { class: "card" },
      h("h3", {}, "Ignore players"),
      h("p", { class: "muted small" }, "Ignored players are left out of their team's means, e.g. someone out for the season. Saved per league in this browser."),
      h("div", { class: "controls" },
        input,
        h("datalist", { id: "teamz-players" }, allPlayers.filter((n) => !ignored.includes(n)).map((n) => h("option", { value: n }))),
        h("button", { class: "secondary", onclick: add }, "Ignore"),
        ignored.length ? h("button", { class: "link", onclick: () => setIgnored([]) }, "Clear all") : null),
      h("ul", { class: "chips" },
        ignored.length
          ? ignored.map((n) => h("li", {}, n, h("button", { class: "link", title: "Count again", onclick: () => toggle(n) }, "×")))
          : h("li", { class: "muted plain" }, "Nobody ignored")));

    // One flat key per category so the table can sort by it.
    const flat = (values) => Object.fromEntries(cats.map((c) => [`z_${c}`, values?.[c] ?? null]));
    const zColumns = (dim) => cats.map((c) => ({
      key: `z_${c}`, label: c, fmt: fmtZ, cls: "num",
      style: (r) => (dim?.(r) ? "opacity: 0.4" : zStyle(r[`z_${c}`])),
    }));

    const plainMean = mean === "plain";
    const rows = data.teams.map((t) => ({ ...t, ...flat(plainMean ? t.plain_z : t.mean_z),
      sum: plainMean ? t.plain_total : t.total }));
    rows.sort((a, b) => (b.sum ?? -Infinity) - (a.sum ?? -Infinity));
    const meanToggle = h("div", { class: "segmented" },
      [["plain", "Plain mean"], ["games", "Weighted by games"]].map(([v, label]) =>
        h("button", { class: v === mean ? "active" : "", onclick: () => { mean = v; setMean(v); draw(); } }, label)));
    const teamTable = table(
      rows,
      [
        { key: "name", label: "Team" },
        { key: "sum", label: "Mean z", fmt: fmtZ, cls: "num strong", title: "The mean of the categories' z" },
        ...zColumns(),
        { key: "rated", label: "Counted", cls: "num", render: (t) => `${t.rated} / ${t.roster_size}` },
      ],
      { highlight: (t) => t.mine, onRow: (t) => { openTeam = t.name; drawDetail(); } },
    );

    const detail = h("div");
    function drawDetail() {
      const team = data.teams.find((t) => t.name === openTeam);
      if (!team) return detail.replaceChildren();
      detail.replaceChildren(
        h("h3", {}, team.name),
        table(
          team.players.map((p) => ({ ...p, ...flat(p.z) })),
          [
            {
              key: "ignored", label: "Ignore",
              render: (p) => h("input", { type: "checkbox", checked: p.ignored, onchange: () => toggle(p.name) }),
            },
            { key: "name", label: "Player", player: true, render: (p) => (p.z ? p.name : `${p.name} (no stats)`) },
            { key: "games", label: "Games", fmt: "int", cls: "num" },
            ...zColumns((p) => p.ignored),
          ],
        ),
      );
    }

    el.replaceChildren(
      h("div", { class: "view-head" }, h("h2", {}, "Team z-scores")),
      h("p", { class: "muted small" },
        (plainMean ? "Mean z per category over each roster's players, every player counting the same."
          : `Mean z per category over each roster, weighted by ${data.weights}.`)
        + " TO is flipped so higher is always better. Click a team to see its players."),
      h("div", { class: "controls" }, meanToggle),
      ignoreBox,
      teamTable,
      detail,
    );
    drawDetail();
  }

  draw();
}
