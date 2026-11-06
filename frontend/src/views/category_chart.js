// Where each team sits in every category: one column per category, a line per team at its value
// scaled from the column's lowest (bottom) to highest (top), labelled with the team and value.
import { h } from "../dom.js";

const SVG = "http://www.w3.org/2000/svg";
const COL_W = 140;
const PLOT_H = 500;
const TOP = 30; // room for the highest labels
const BOTTOM = 34; // category names
const LABEL_GAP = 13; // minimum vertical spacing between labels in a column
const NAME_MAX = 12;

function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  for (const c of children) el.append(c);
  return el;
}

let measurer;
function textWidth(text, bold) {
  measurer ??= document.createElement("canvas").getContext("2d");
  measurer.font = `${bold ? 700 : 400} 11px system-ui, -apple-system, "Segoe UI", sans-serif`;
  return measurer.measureText(text).width;
}

const short = (name) => (name.length > NAME_MAX ? `${name.slice(0, NAME_MAX - 1)}…` : name);

// Labels sit just above their lines; where lines are close, push labels apart, then pull
// back down any pushed past the top.
function placeLabels(items) {
  const sorted = [...items].sort((a, b) => b.lineY - a.lineY);
  let prev = Infinity;
  for (const it of sorted) {
    it.labelY = Math.min(it.lineY - 4, prev - LABEL_GAP);
    prev = it.labelY;
  }
  let floor = TOP - 16;
  for (const it of sorted.reverse()) {
    it.labelY = Math.max(it.labelY, floor);
    floor = it.labelY + LABEL_GAP;
  }
}

// rows: [{Team, ...}]; cats: [[key, label]]; value(row, key) and fmt(key, v) give the shown numbers.
// highlight: teams drawn bold. before(row, key), if given, returns a team's earlier value (or undefined);
// where it differs, a dashed line marks where the team was. points(row, key) gives the roto points
// shown on hover.
export function categoryChart(rows, cats, {
  value, fmt, highlight = [], before, points = (r, key) => r[`${key}_roto`], title = "Projected value per category",
}) {
  const width = cats.length * COL_W;
  const height = TOP + PLOT_H + BOTTOM;
  // Colours follow the team name, not the order, so a team keeps its colour when the ranking changes.
  const teams = rows.map((r) => r.Team).sort();
  const color = Object.fromEntries(teams.map((t, i) => [t, `var(--team-${(i % 12) + 1})`]));
  const strong = new Set(highlight);
  const svg = s("svg", { class: "catchart", width, height, viewBox: `0 0 ${width} ${height}`, role: "img" });
  svg.append(s("title", {}, `${title}, lowest team at the bottom, highest at the top`));

  cats.forEach(([key, label], c) => {
    const x0 = c * COL_W;
    const mid = x0 + COL_W / 2;
    const was = (r) => {
      const v = before?.(r, key);
      return v === undefined || v === null || fmt(key, v) === fmt(key, value(r, key)) ? undefined : v;
    };
    const vals = rows.flatMap((r) => [value(r, key), was(r)]).filter((v) => v !== undefined);
    const lo = Math.min(...vals);
    const hi = Math.max(...vals);
    const y = (v) => TOP + PLOT_H * (hi > lo ? 1 - (v - lo) / (hi - lo) : 0.5);

    svg.append(
      s("line", { class: "axis", x1: mid, x2: mid, y1: TOP, y2: TOP + PLOT_H }),
      s("text", { class: "cat", x: mid, y: TOP + PLOT_H + 22, "text-anchor": "middle" }, label),
    );

    const items = rows.map((r) => ({ row: r, v: value(r, key), lineY: y(value(r, key)) }));
    placeLabels(items);
    const group = (team) => s("g", { class: `team${strong.has(team) ? " mine" : ""}`, "data-team": team });
    // Lines first, then every label over them, so a crowded column's lines never strike through text.
    for (const it of items) {
      const team = it.row.Team;
      const g = group(team);
      if (was(it.row) !== undefined) {
        const y0 = y(was(it.row));
        g.append(s("line", { class: "was", x1: x0 + 14, x2: x0 + COL_W - 14, y1: y0, y2: y0, stroke: color[team] }));
      }
      if (it.lineY - 4 - it.labelY > 1) {
        g.append(s("line", { class: "leader", x1: mid, x2: mid, y1: it.lineY, y2: it.labelY + 2 }));
      }
      g.append(s("line", { class: "mark", x1: x0 + 14, x2: x0 + COL_W - 14, y1: it.lineY, y2: it.lineY, stroke: color[team] }));
      svg.append(g);
    }
    for (const it of items) {
      const team = it.row.Team;
      const g = group(team);
      const text = `${short(team)} ${fmt(key, it.v)}`;
      const prior = was(it.row) === undefined ? "" : `, was ${fmt(key, was(it.row))}`;
      g.append(
        s("title", {}, `${team}\n${label}: ${fmt(key, it.v)}${prior} (${points(it.row, key)} roto pts)`),
        s("rect", { class: "backing", x: x0 + 4, y: it.labelY - 10, width: textWidth(text, strong.has(team)) + 17, height: 12, rx: 2 }),
        s("circle", { cx: x0 + 10, cy: it.labelY - 4, r: 3.5, fill: color[team] }),
        s("text", { x: x0 + 17, y: it.labelY }, text),
        // A wide, invisible hit target so hovering near a line or its label works.
        s("rect", { class: "hit", x: x0, y: Math.min(it.labelY - 11, it.lineY - 4), width: COL_W, height: Math.abs(it.lineY - it.labelY) + 15 }),
      );
      svg.append(g);
    }
  });

  // Hovering a team dims the others across every category.
  svg.addEventListener("pointerover", (e) => {
    const team = e.target.closest("g.team")?.dataset.team;
    svg.classList.toggle("focusing", Boolean(team));
    for (const g of svg.querySelectorAll("g.team")) g.classList.toggle("focus", g.dataset.team === team);
  });
  svg.addEventListener("pointerleave", () => svg.classList.remove("focusing"));

  return h("div", { class: "chart-wrap" }, svg);
}
