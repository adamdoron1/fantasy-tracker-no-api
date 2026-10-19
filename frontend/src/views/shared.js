// Projection tables shared by the projections, trade and pickups views.
import { h } from "../dom.js";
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

export function projectedTable(payload, myTeam, onTeam) {
  const rows = payload.standings.map((r) => ({
    ...r,
    games: payload.team_details[r.Team]?.games_filled,
  }));
  return table(
    rows,
    [
      { key: "Team" },
      { key: "Total_Roto", label: "Roto", fmt: "dec1", cls: "num strong" },
      { key: "games", label: "Games", fmt: "int", cls: "num" },
      ...CATS.map(([key, label, fmt]) => ({
        key,
        label,
        cls: "num",
        render: (r) => `${fmtValue(r[key], fmt)} (${r[`${key}_roto`]})`,
      })),
    ],
    { highlight: isMine(myTeam), onRow: onTeam && ((r) => onTeam(r.Team)) },
  );
}

function fmtValue(v, fmt) {
  if (v === null || v === undefined) return "";
  return fmt === "pct" ? v.toFixed(3).replace(/^0/, "") : Math.round(v).toLocaleString();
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
      { key: "name", label: "Player" },
      { key: "games_added", label: "Games left", fmt: "int", cls: "num" },
    ]),
  );
}

// A checkbox list of names; returns {el, selected()}.
export function checklist(names) {
  const boxes = names.map((n) => h("input", { type: "checkbox", value: n }));
  const el = h("div", { class: "checklist" }, names.map((n, i) => h("label", {}, boxes[i], n)));
  return { el, selected: () => boxes.filter((b) => b.checked).map((b) => b.value) };
}
