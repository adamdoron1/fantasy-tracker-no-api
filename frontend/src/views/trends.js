// Standings over time: one line chart per category (plus total roto points), a line per team,
// from the daily standings snapshots saved on each Yahoo refresh (roto leagues).
import { get } from "../api.js";
import { h, load } from "../dom.js";

const SVG = "http://www.w3.org/2000/svg";
const W = 640;
const H = 340;
const PAD = { left: 48, right: 120, top: 12, bottom: 28 }; // right: room for the team names
const PCT = new Set(["FG%", "FT%"]);

function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  for (const c of children) el.append(c);
  return el;
}

function pref(key, fallback) {
  try {
    return localStorage.getItem(key) || fallback;
  } catch {
    return fallback;
  }
}

function setPref(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // private window: not remembered
  }
}

const dayMs = (d) => new Date(`${d}T12:00:00Z`).getTime();
const isoDay = (t) => new Date(t).toISOString().slice(0, 10);
const todayET = () => new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" }).format(new Date());
const RANGES = [["all", "All"], ["month", "Last month"], ["week", "Last week"], ["custom", "Dates"]];
const shortDate = (d) => new Date(`${d}T12:00:00Z`).toLocaleDateString([], { month: "short", day: "numeric", timeZone: "UTC" });

// series: [{team, color, mine, picked, points: [[date, value]]}]; picked teams are drawn thick, on top.
// integer: roto points, with a grid line at every point and whole-number labels (as many as fit).
function lineChart(title, series, dates, fmt, { reverse = false, note = "", integer = false } = {}) {
  const values = series.flatMap((x) => x.points.map((p) => p[1]));
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  if (!values.length) lo = hi = 0;
  if (integer) {
    lo = Math.floor(lo);
    hi = Math.ceil(hi);
    if (lo === hi) hi += 1;
  } else {
    if (lo === hi) {
      lo -= 1;
      hi += 1;
    }
    const padY = (hi - lo) * 0.05;
    lo -= padY;
    hi += padY;
  }
  const t0 = dayMs(dates[0]);
  const t1 = dayMs(dates.at(-1));
  const x = (d) => (t0 === t1 ? (PAD.left + W - PAD.right) / 2 : PAD.left + ((dayMs(d) - t0) / (t1 - t0)) * (W - PAD.left - PAD.right));
  // Higher is better at the top, except where lower is better (turnovers as a stat).
  const y = (v) => {
    const f = (v - lo) / (hi - lo);
    return PAD.top + (reverse ? f : 1 - f) * (H - PAD.top - PAD.bottom);
  };
  const svg = s("svg", { class: "trendchart", viewBox: `0 0 ${W} ${H}`, role: "img" });
  svg.append(s("title", {}, title));
  if (integer) {
    // A label every `step` points, so labels stay at least 14 px apart.
    const perPoint = (H - PAD.top - PAD.bottom) / (hi - lo);
    const step = [1, 2, 5, 10, 20].find((k) => k * perPoint >= 14) || 50;
    for (let v = lo; v <= hi; v += 1) {
      svg.append(s("line", { class: v % 5 === 0 ? "grid five" : "grid", x1: PAD.left, x2: W - PAD.right, y1: y(v), y2: y(v) }));
      if (v % step === 0) svg.append(s("text", { class: "tick", x: PAD.left - 6, y: y(v) + 4, "text-anchor": "end" }, String(v)));
    }
  } else {
    for (let i = 0; i <= 4; i += 1) {
      const v = lo + ((hi - lo) * i) / 4;
      svg.append(s("line", { class: "grid", x1: PAD.left, x2: W - PAD.right, y1: y(v), y2: y(v) }),
        s("text", { class: "tick", x: PAD.left - 6, y: y(v) + 4, "text-anchor": "end" }, fmt(v)));
    }
  }
  const labelDays = dates.length <= 6 ? dates : dates.filter((_, i) => i % Math.ceil(dates.length / 6) === 0);
  for (const d of labelDays) svg.append(s("text", { class: "tick", x: x(d), y: H - 8, "text-anchor": "middle" }, shortDate(d)));
  // Each line's team name at its right end, nudged apart so names never overlap (at least GAP apart).
  const GAP = 13;
  const labels = series.filter((sr) => sr.points.length).map((sr) => {
    const [d, v] = sr.points.at(-1);
    return { sr, x: x(d) + 6, y: y(v) + 4 };
  }).sort((a, b) => a.y - b.y);
  for (let i = 1; i < labels.length; i += 1) labels[i].y = Math.max(labels[i].y, labels[i - 1].y + GAP);
  const bottom = H - PAD.bottom + 4;
  if (labels.length && labels.at(-1).y > bottom) {
    labels.at(-1).y = bottom;
    for (let i = labels.length - 2; i >= 0; i -= 1) labels[i].y = Math.min(labels[i].y, labels[i + 1].y - GAP);
  }
  const labelOf = new Map(labels.map((l) => [l.sr, l]));
  const short = (name) => (name.length > 16 ? `${name.slice(0, 15)}…` : name);
  // Picked teams last, so they're drawn on top.
  for (const sr of [...series].sort((a, b) => a.picked - b.picked)) {
    const g = s("g", { class: `team${sr.picked ? " picked" : ""}`, style: `--c: ${sr.color}` });
    g.append(s("title", {}, `${sr.team}\n${sr.points.map(([d, v]) => `${shortDate(d)}: ${fmt(v)}`).join("\n")}`));
    if (sr.points.length > 1) g.append(s("polyline", { points: sr.points.map(([d, v]) => `${x(d)},${y(v)}`).join(" ") }));
    for (const [d, v] of sr.points) g.append(s("circle", { cx: x(d), cy: y(v), r: sr.points.length > 1 ? 2 : 3.5 }));
    const l = labelOf.get(sr);
    if (l) g.append(s("text", { class: "name", x: l.x, y: l.y }, short(sr.team)));
    svg.append(g);
  }
  return h("div", { class: "card trend" }, h("h3", {}, title), note ? h("p", { class: "muted small" }, note) : null, svg);
}

// Rebuilds missing days from Yahoo's standings chart (Standings > Chart View), through the extension.
function fillCard(leagueId, refresh) {
  let which = pref("ftna.fillWhich", "missing"); // missing | dates
  let start = pref("ftna.fillStart", "");
  let end = pref("ftna.fillEnd", todayET());
  const box = h("div", { class: "card fill" });
  function draw() {
    const dateBox = (value, onPick) => h("input", { type: "date", value, max: todayET(),
      onchange: (e) => onPick(e.target.value) });
    box.replaceChildren(
      h("h3", {}, "Fill days from Yahoo"),
      h("p", { class: "muted small" }, "Yahoo keeps every team's standings for each day of the season in its standings chart. "
        + "This reads it and fills the days that have no snapshot of your own; your own snapshots are never changed, and days "
        + "filled before are filled again. The chart has no games played, so it also reads each team's page for each day "
        + "(one page per team per day, counted once and remembered) to work out GP, making filled days per game like the rest."),
      h("div", { class: "controls" },
        h("span", { class: "segmented" }, [["missing", "All missing days"], ["dates", "Between dates"]].map(([v, label]) => h("button", {
          class: v === which ? "active" : "", onclick: () => { which = v; setPref("ftna.fillWhich", v); draw(); },
        }, label))),
        which === "dates" ? h("span", { class: "nowrap" },
          dateBox(start, (v) => { start = v; setPref("ftna.fillStart", v); }), " to ",
          dateBox(end, (v) => { end = v; setPref("ftna.fillEnd", v); })) : null,
        h("button", { onclick: () => {
          const [a, b] = which === "dates" ? [start, end].sort() : ["", ""];
          if (which === "dates" && (!start || !end)) return alert("Pick both dates first.");
          refresh([leagueId], { backfill: { start: a || null, end: b || null } });
        } }, "Fill from Yahoo")),
    );
  }
  draw();
  return box;
}

export async function render(el, { leagueId, league, refresh }) {
  const data = await load(el, () => get(`/api/league/${leagueId}/standings-history`));
  if (!data) return;
  const head = h("div", { class: "view-head" }, h("h2", {}, "Trends"));
  const h2h = "scoring_type" in (league || {}) && league.scoring_type.toLowerCase().includes("head");
  if (!data.dates.length) {
    el.replaceChildren(head, h("p", { class: "muted" }, h2h
      ? "Trends follow Yahoo's roto standings, which head-to-head leagues don't have."
      : "No standings saved yet. Each Refresh from Yahoo saves the day's standings; the charts start from the first one. "
        + "Or fill the season so far from Yahoo:"), h2h ? null : fillCard(leagueId, refresh));
    return;
  }
  const backfilled = new Set(data.backfilled || []);
  let mode = pref("ftna.trendsMode", "points"); // points | stats
  let basis = pref("ftna.trendsBasis", "totals"); // totals | per_game
  let range = pref("ftna.trendsRange", "all"); // all | month | week | custom
  let from = pref("ftna.trendsFrom", data.dates[0]);
  let to = pref("ftna.trendsTo", data.dates.at(-1));
  const counting = new Set(data.counting);
  const colors = Object.fromEntries(data.teams.map((t, i) => [t.team_id, `var(--team-${(i % 12) + 1})`]));
  const body = h("div");
  // Teams ticked in the legend are highlighted (thick lines, the rest faded); remembered per league,
  // my team ticked to start with.
  const pickKey = `ftna.trendsPicked.${leagueId}`;
  const myId = data.teams.find((t) => t.name === data.my_team)?.team_id;
  let saved = null;
  try {
    saved = JSON.parse(pref(pickKey, "null"));
  } catch {
    saved = null;
  }
  const picked = new Set(Array.isArray(saved) ? saved : myId ? [myId] : []);
  const controls = h("div", { class: "controls" });

  function seg(options, current, onPick) {
    return h("span", { class: "segmented" }, options.map(([v, label]) => h("button", {
      class: v === current ? "active" : "", onclick: () => onPick(v),
    }, label)));
  }

  function draw() {
    const dateBox = (value, onPick) => h("input", { type: "date", value, min: data.dates[0], max: data.dates.at(-1),
      onchange: (e) => { if (e.target.value) { onPick(e.target.value); draw(); } } });
    controls.replaceChildren(
      seg([["points", "Roto points"], ["stats", "Stat values"]], mode, (v) => { mode = v; setPref("ftna.trendsMode", v); draw(); }),
      mode === "stats" ? seg([["totals", "Season totals"], ["per_game", "Per game"]], basis, (v) => { basis = v; setPref("ftna.trendsBasis", v); draw(); }) : null,
      seg(RANGES, range, (v) => { range = v; setPref("ftna.trendsRange", v); draw(); }),
      range === "custom" ? h("span", { class: "nowrap" },
        dateBox(from, (v) => { from = v; setPref("ftna.trendsFrom", v); }), " to ",
        dateBox(to, (v) => { to = v; setPref("ftna.trendsTo", v); })) : null,
    );
    // The days shown: the last 7 or 30 days up to today, or the chosen dates (inclusive).
    const back = (days) => isoDay(dayMs(todayET()) - days * 86400000);
    const [lo, hi] = range === "week" ? [back(6), "9999"] : range === "month" ? [back(29), "9999"]
      : range === "custom" ? [from <= to ? from : to, from <= to ? to : from] : ["", "9999"];
    const dates = data.dates.filter((d) => d >= lo && d <= hi);
    const legend = h("div", { class: `trend-legend${picked.size ? " some" : ""}` }, data.teams.map((t) => h("label", { class: t.name === data.my_team ? "strong" : "" },
      h("input", { type: "checkbox", checked: picked.has(t.team_id), onchange: (e) => {
        if (e.target.checked) picked.add(t.team_id);
        else picked.delete(t.team_id);
        setPref(pickKey, JSON.stringify([...picked]));
        draw();
      } }),
      h("i", { style: `background: ${colors[t.team_id]}` }), t.name)));
    const series = (pick) => data.teams.map((t) => ({
      team: t.name, color: colors[t.team_id], mine: t.name === data.my_team, picked: picked.has(t.team_id),
      points: dates.filter((d) => t.days[d] && pick(t.days[d]) != null).map((d) => [d, pick(t.days[d])]),
    }));
    // Roto points are whole numbers, or halves when teams tie.
    const pts = (v) => (Number.isInteger(v) ? String(v) : v.toFixed(1));
    const charts = [lineChart("Total roto points (per game)", series((day) => day.points.Total), dates, pts, { integer: true })];
    for (const cat of data.categories) {
      if (mode === "points") {
        charts.push(lineChart(cat, series((day) => day.points[cat]), dates, pts, { integer: true }));
        continue;
      }
      const perGame = basis === "per_game" && counting.has(cat);
      const pick = (day) => {
        const v = day.stats[cat];
        if (v == null) return null;
        return perGame ? (day.gp ? v / day.gp : null) : v;
      };
      const fmt = PCT.has(cat) ? (v) => v.toFixed(3).replace(/^0/, "") : perGame ? (v) => v.toFixed(2) : (v) => Math.round(v).toLocaleString();
      charts.push(lineChart(perGame ? `${cat} per game` : cat, series(pick), dates, fmt,
        { reverse: cat === "TO", note: cat === "TO" ? "Fewer is better: the axis is flipped, so better is still up." : "" }));
    }
    if (!dates.length) {
      body.replaceChildren(legend, h("p", { class: "muted" }, `No saved standings in this range. They run from ${shortDate(data.dates[0])} to ${shortDate(data.dates.at(-1))}.`));
      return;
    }
    const filled = dates.filter((d) => backfilled.has(d));
    const filledNote = filled.length ? h("p", { class: "muted small" }, `${filled.length} day(s) here were filled from Yahoo's standings chart `
      + `(${shortDate(filled[0])}${filled.length > 1 ? ` to ${shortDate(filled.at(-1))}` : ""}), with games played counted from the teams' daily pages.`) : null;
    body.replaceChildren(legend, filledNote || "", h("div", { class: `trend-grid${picked.size ? " some" : ""}` }, charts));
  }

  el.replaceChildren(head,
    h("p", { class: "muted small" }, `Yahoo's standings as saved on each Refresh from Yahoo: one snapshot per day `
      + `(${data.dates.length - backfilled.size} so far${backfilled.size ? `, plus ${backfilled.size} filled from Yahoo` : ""}, since ${shortDate(data.dates[0])}). A day's snapshot is the last refresh before noon New York `
      + "time (standings through the previous night), or the last of the day if none was earlier. Roto points are "
      + "the per-game standings' (as on the Standings tab's Per game view): counting stats divided by games played (GP) "
      + "and ranked, with Yahoo's points for FG% and FT%. Hover a line for its values."),
    controls, body, fillCard(leagueId, refresh));
  draw();
}
