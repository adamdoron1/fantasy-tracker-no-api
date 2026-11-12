// Projection tables shared by the projections, trade and pickups views.
import { h, withFace } from "../dom.js";
import { table } from "../table.js";

export const CATS = [
  ["points", "PTS", "int"],
  ["rebounds", "REB", "int"],
  ["assists", "AST", "int"],
  ["steals", "ST", "int"],
  ["blocks", "BLK", "int"],
  ["three_pointers_made", "3PTM", "int"],
  ["fg_pct", "FG%", "pct"],
  ["ft_pct", "FT%", "pct"],
  ["turnovers", "TO", "int"],
];

const isMine = (myTeam) => (row) => row.Team === myTeam;

// Per game or totals, shared by the projections and trade views.
export function projectionMode() {
  try {
    return localStorage.getItem("ftna.projectionsMode") === "totals" ? "totals" : "per_game";
  } catch {
    return "per_game";
  }
}

function setProjectionMode(mode) {
  try {
    localStorage.setItem("ftna.projectionsMode", mode);
  } catch {
    // private window: the choice just won't be remembered
  }
}

export function modeToggle(onChange) {
  const mode = projectionMode();
  return h("div", { class: "segmented" },
    [["per_game", "Per game"], ["totals", "Totals"]].map(([m, label]) =>
      h("button", { class: m === mode ? "active" : "", onclick: () => { setProjectionMode(m); onChange(); } }, label)));
}

// A projected value, divided by the team's projected games when perGame (FG% and FT% stay as they are).
export function projectedValue(payload, perGame) {
  const pct = new Set(CATS.filter(([, , fmt]) => fmt === "pct").map(([key]) => key));
  return (row, key) => {
    const games = payload.team_details[row.Team]?.games_filled;
    return perGame && !pct.has(key) && games ? row[key] / games : row[key];
  };
}

export function fmtProjected(perGame) {
  const fmts = Object.fromEntries(CATS.map(([key, , fmt]) => [key, fmt]));
  return (key, v) => {
    if (v === null || v === undefined) return "";
    if (fmts[key] === "pct") return v.toFixed(3).replace(/^0/, "");
    return perGame ? v.toFixed(2) : Math.round(v).toLocaleString();
  };
}

export function projectedTable(payload, myTeam, onTeam, { perGame = false } = {}) {
  const value = projectedValue(payload, perGame);
  const fmt = fmtProjected(perGame);
  const rows = payload.standings.map((r) => ({
    ...r,
    ...Object.fromEntries(CATS.map(([key]) => [key, value(r, key)])),
    games: payload.team_details[r.Team]?.games_filled,
  }));
  return table(
    rows,
    [
      { key: "Team" },
      { key: "Total_Roto", label: "Roto", fmt: "dec1", cls: "num strong" },
      { key: "games", label: "Games", fmt: "int", cls: "num" },
      ...CATS.map(([key, label, catFmt]) => ({
        key,
        label: perGame && catFmt !== "pct" ? `${label}/G` : label,
        cls: "num",
        render: (r) => `${fmt(key, r[key])} (${r[`${key}_roto`]})`,
      })),
    ],
    { highlight: isMine(myTeam), onRow: onTeam && ((r) => onTeam(r.Team)) },
  );
}

// Before/after roto points per team for a trade or pickup.
export function compareTable(result, focusTeams) {
  const before = Object.fromEntries(result.before.standings.map((r) => [r.Team, r]));
  const rows = result.after.standings.map((a) => {
    const b = before[a.Team] || {};
    const row = { Team: a.Team, before: b.Total_Roto, after: a.Total_Roto, change: a.Total_Roto - b.Total_Roto };
    for (const [key] of CATS) row[key] = a[`${key}_roto`] - (b[`${key}_roto`] ?? 0);
    return row;
  });
  const signed = (v) => (v > 0 ? `+${v.toFixed(1)}` : v < 0 ? v.toFixed(1) : "0");
  return table(
    rows,
    [
      { key: "Team" },
      { key: "before", label: "Before", fmt: "dec1", cls: "num" },
      { key: "after", label: "After", fmt: "dec1", cls: "num strong" },
      { key: "change", label: "Change", fmt: signed, cls: "num" },
      ...CATS.map(([key, label]) => ({ key, label, fmt: signed, cls: "num" })),
    ],
    { highlight: (r) => focusTeams.includes(r.Team) },
  );
}

export function playersUsed(detail) {
  return h(
    "div",
    { class: "card" },
    h("h3", {}, `Games filled ${detail.games_filled} / ${detail.game_cap}`),
    table(detail.players_used, [
      { key: "name", label: "Player", player: true },
      { key: "games_added", label: "Games left", fmt: "int", cls: "num" },
    ]),
  );
}

// A checkbox list of names; returns {el, selected()}.
// label(name), if given, returns the text (or element) shown next to each box.
export function checklist(names, label = (n) => withFace(n)) {
  const boxes = names.map((n) => h("input", { type: "checkbox", value: n }));
  const el = h("div", { class: "checklist" }, names.map((n, i) => h("label", {}, boxes[i], label(n))));
  return { el, selected: () => boxes.filter((b) => b.checked).map((b) => b.value) };
}

// Green for a positive z-score, red for a negative one, stronger up to |z| = 1.
export function zStyle(z) {
  if (z === null || z === undefined) return "";
  const a = (0.4 * Math.min(Math.abs(z), 1)).toFixed(2);
  return z < 0 ? `background: rgba(220, 70, 70, ${a})` : `background: rgba(40, 170, 90, ${a})`;
}
