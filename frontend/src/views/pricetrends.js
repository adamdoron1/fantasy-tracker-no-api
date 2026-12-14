// Price trends: players' Actual $ day by day since opening night, as an interactive line chart.
// Pick players by name or a whole fantasy / NBA team; hover for every line's value on a day, click the legend
// to hide a line, hover it to bring that line forward.
import { get } from "../api.js";
import { h, load, withFace } from "../dom.js";
import { table } from "../table.js";
import { zStyle } from "./shared.js";

const SVG = "http://www.w3.org/2000/svg";
const HUES = 8; // the validated categorical slots (--team-1..8); slots 9-16 reuse them dashed
const MAX_LINES = HUES * 2;
const HEIGHT = 880;
const MIN_DAYS = 3; // the narrowest zoom
const M = { top: 18, right: 170, bottom: 38, left: 66 };
const RANGES = [["all", "Since opening night"], ["30", "Last 30 days"], ["14", "Last 14 days"]];
const PICKS_KEY = "ftna.trendPicks";
const LOG_KEY = "ftna.trendLog";
const SPAN_KEY = "ftna.trendSpan"; // {start, end}: price only the games between them (empty = the whole season)
// The game log's categories: its column, the z key from /api/game-log, and the cell text.
const LOG_CATS = [
  ["PTS", "p/g", (g) => g.PTS], ["REB", "r/g", (g) => g.REB], ["AST", "a/g", (g) => g.AST],
  ["STL", "s/g", (g) => g.STL], ["BLK", "b/g", (g) => g.BLK], ["3PM", "3/g", (g) => g["3PM"]],
  ["FG", "fg%", (g) => `${g.FGM}/${g.FGA}`], ["FT", "ft%", (g) => `${g.FTM}/${g.FTA}`], ["TO", "to/g", (g) => g.TO],
];

const fold = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
const money = (v) => (v == null ? "—" : v < 0 ? `-$${(-v).toFixed(1)}` : `$${v.toFixed(1)}`);
const signed = (v) => (v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "-" : ""}$${Math.abs(v).toFixed(1)}`);
const dayLabel = (d) => new Date(`${d}T12:00:00`).toLocaleDateString([], { month: "short", day: "numeric" });

function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  for (const c of children) el.append(c);
  return el;
}

function getPref(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function setPref(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // private window: the choice just won't be remembered
  }
}

function loadPicks() {
  try {
    const v = JSON.parse(localStorage.getItem(PICKS_KEY) || "null");
    return v && Array.isArray(v.keys) ? v : null;
  } catch {
    return null;
  }
}

function savePicks(picks) {
  try {
    localStorage.setItem(PICKS_KEY, JSON.stringify(picks));
  } catch {
    // private window: the picks just won't be remembered
  }
}

// A step for the labelled dollar lines: $1, 2, 5, 10, 20, 25 or 50, so there are at most ~9 of them.
function niceStep(span) {
  return [1, 2, 5, 10, 20, 25, 50, 100].find((st) => span / st <= 9) || 100;
}

function loadSpan() {
  try {
    const v = JSON.parse(localStorage.getItem(SPAN_KEY) || "null");
    return v && (v.start || v.end) ? v : null;
  } catch {
    return null;
  }
}

function saveSpan(span) {
  try {
    if (span) localStorage.setItem(SPAN_KEY, JSON.stringify(span));
    else localStorage.removeItem(SPAN_KEY);
  } catch { /* private mode: not remembered */ }
}

export async function render(el, ctx) {
  const span = loadSpan();
  const query = new URLSearchParams();
  if (ctx.leagueId) query.set("league_id", ctx.leagueId);
  if (span?.start) query.set("start", span.start);
  if (span?.end) query.set("end", span.end);
  // The date range box: each day priced only on the games from "from" to that day, as on the Pricing tab.
  const fromInput = h("input", { type: "date", value: span?.start || "" });
  const toInput = h("input", { type: "date", value: span?.end || "" });
  const spanBox = h("div", { class: "controls" },
    h("label", { class: "inline", title: "Price every day on the games from this date to that day only: no history before it "
      + "(the last day then matches the Pricing tab's Actual $ with this date range)" }, "Only games from ", fromInput),
    h("label", { class: "inline" }, " to ", toInput),
    h("button", { class: "secondary", onclick: () => {
      saveSpan(fromInput.value || toInput.value ? { start: fromInput.value, end: toInput.value } : null);
      render(el, ctx);
    } }, "Apply"),
    span ? h("button", { class: "secondary", onclick: () => { saveSpan(null); render(el, ctx); } }, "Whole season") : null);
  const data = await load(el, () => get(`/api/price-trends${query.size ? `?${query}` : ""}`));
  if (!data) {
    el.prepend(spanBox); // a bad range: let it be changed
    return;
  }
  const byKey = new Map(data.players.map((p) => [p.key, p]));
  const last = (p) => [...p.prices].reverse().find((v) => v != null) ?? null;

  // The picked players, each keeping its colour slot while picked (colour follows the player, never his rank).
  let picks = loadPicks();
  if (!picks) {
    const mine = data.players.filter((p) => p.owner && p.owner === data.my_team).slice(0, MAX_LINES);
    const start = mine.length ? mine : data.players.slice(0, 5);
    picks = { keys: start.map((p) => p.key), slots: Object.fromEntries(start.map((p, i) => [p.key, i])) };
  }
  picks.keys = picks.keys.filter((k) => byKey.has(k));
  const hidden = new Set();
  // The zoom: the days shown (indices into data.days) and, when zoomed in on dollars too, the dollar range.
  let win = [0, data.days.length - 1];
  let yWin = null;
  let focus = null; // the player brought forward by hovering his line or legend entry

  const note = h("p", { class: "muted small" });
  const chips = h("div", { class: "trend-legend price-legend" });
  const wrap = h("div", { class: "chart-wrap price-chart" });
  const tableBox = h("div", { class: "price-table" });
  const logBox = h("div", { class: "card" });
  let logKey = getPref(LOG_KEY);
  let logShown = null; // the player whose games are drawn (or being fetched)
  let logCache = {}; // {key, log}: the last game log fetched, so redrawing its player list doesn't fetch it again

  function freeSlot() {
    const used = new Set(picks.keys.map((k) => picks.slots[k]));
    for (let i = 0; i < MAX_LINES; i += 1) if (!used.has(i)) return i;
    return null;
  }

  function add(keys) {
    let skipped = 0;
    for (const k of keys) {
      if (picks.keys.includes(k)) continue;
      const slot = freeSlot();
      if (slot == null) { skipped += 1; continue; }
      picks.keys.push(k);
      picks.slots[k] = slot;
      logKey = k; // the game log follows the player just added
    }
    note.textContent = skipped ? `${skipped} not added: the chart shows up to ${MAX_LINES} players at once. Remove some first.` : "";
    changed();
  }

  function remove(k) {
    picks.keys = picks.keys.filter((x) => x !== k);
    delete picks.slots[k];
    hidden.delete(k);
    if (focus === k) focus = null;
    if (logKey === k) logKey = picks.keys[0] ?? null; // his game log goes with him
    note.textContent = "";
    changed();
  }

  function changed() {
    savePicks(picks);
    logShown = null; // redraw the game log too: its player list follows the picks
    draw();
  }

  // --- adding players -------------------------------------------------------------------
  const search = h("input", { type: "search", placeholder: "Add a player…", autocomplete: "off" });
  const suggest = h("div", { class: "suggest", hidden: true });
  function showSuggestions() {
    const q = fold(search.value.trim());
    if (!q) { suggest.hidden = true; return; }
    const found = data.players.filter((p) => fold(p.name).includes(q) && !picks.keys.includes(p.key)).slice(0, 8);
    suggest.replaceChildren(...found.map((p) => h("button", {
      type: "button", class: "suggest-item",
      onmousedown: (e) => { e.preventDefault(); pick(p.key); },
    }, withFace(p.name), h("span", { class: "muted small" }, ` ${p.nba_team}${p.owner ? ` · ${p.owner}` : ""} · ${money(last(p))}`))));
    suggest.hidden = !found.length;
  }
  function pick(key) {
    add([key]);
    search.value = "";
    suggest.hidden = true;
    search.focus();
  }
  search.addEventListener("input", showSuggestions);
  search.addEventListener("blur", () => { suggest.hidden = true; });
  search.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      const first = suggest.querySelector("button");
      if (first) first.dispatchEvent(new MouseEvent("mousedown"));
    } else if (e.key === "Escape") {
      suggest.hidden = true;
    }
  });

  const owners = [...new Set(data.players.map((p) => p.owner).filter(Boolean))]
    .sort((a, b) => (a === data.my_team ? -1 : b === data.my_team ? 1 : a.localeCompare(b)));
  const nbaTeams = [...new Set(data.players.map((p) => p.nba_team).filter(Boolean))].sort();
  const teamPick = h("select", { onchange: () => {
    const [kind, name] = teamPick.value.split("|");
    teamPick.value = "";
    if (!kind) return;
    const members = data.players.filter((p) => (kind === "f" ? p.owner === name : p.nba_team === name) && last(p) != null)
      .sort((a, b) => last(b) - last(a));
    add(members.map((p) => p.key));
  } },
  h("option", { value: "" }, "Add a team's players…"),
  h("optgroup", { label: "Fantasy teams" }, owners.map((o) => h("option", { value: `f|${o}` }, o === data.my_team ? `${o} (mine)` : o))),
  h("optgroup", { label: "NBA teams" }, nbaTeams.map((t) => h("option", { value: `n|${t}` }, t))));

  function presetWindow(v) {
    if (v === "all") return [0, data.days.length - 1];
    const lastDay = new Date(`${data.days.at(-1)}T12:00:00`);
    lastDay.setDate(lastDay.getDate() - Number(v));
    const from = lastDay.toISOString().slice(0, 10);
    return [Math.max(0, data.days.findIndex((d) => d > from)), data.days.length - 1];
  }
  function setWindow(a, b, ys = null) {
    const n = data.days.length;
    const width = Math.min(n - 1, Math.max(MIN_DAYS - 1, b - a));
    a = Math.max(0, Math.min(a, n - 1 - width));
    win = [a, a + width];
    yWin = ys;
    draw();
  }
  const rangeButtons = h("div", { class: "segmented" });
  const zoomLabel = h("span", { class: "muted small" });
  function drawRange() {
    rangeButtons.replaceChildren(...RANGES.map(([v, label]) => {
      const [a, b] = presetWindow(v);
      return h("button", { class: !yWin && a === win[0] && b === win[1] ? "active" : "", onclick: () => setWindow(a, b) },
        v === "all" && span ? "Whole range" : label);
    }));
    zoomLabel.textContent = `${dayLabel(data.days[win[0]])} – ${dayLabel(data.days[win[1]])}${yWin ? `, ${money(yWin[0])} to ${money(yWin[1])}` : ""}`;
  }
  const zoomBy = (f) => {
    const mid = (win[0] + win[1]) / 2;
    const half = ((win[1] - win[0]) * f) / 2;
    setWindow(Math.round(mid - half), Math.round(mid + half));
  };
  const pan = (dir) => {
    const step = Math.max(1, Math.round((win[1] - win[0]) / 3));
    setWindow(win[0] + dir * step, win[1] + dir * step, yWin);
  };
  const zoomButtons = h("div", { class: "segmented" },
    h("button", { title: "Zoom in on the middle of the dates shown", onclick: () => zoomBy(0.5) }, "＋ Zoom in"),
    h("button", { title: "Show twice as many days (and every dollar)", onclick: () => zoomBy(2) }, "－ Zoom out"),
    h("button", { title: "Earlier days", onclick: () => pan(-1) }, "◀"),
    h("button", { title: "Later days", onclick: () => pan(1) }, "▶"),
    h("button", { title: "The whole season", onclick: () => setWindow(0, data.days.length - 1) }, "Reset"));

  // --- the chart ----------------------------------------------------------------------
  const color = (k) => `var(--team-${(picks.slots[k] % HUES) + 1})`;
  const dashed = (k) => picks.slots[k] >= HUES;

  function swatch(k) {
    return h("i", { class: dashed(k) ? "dashed" : "", style: `--c: ${color(k)}` });
  }

  function drawChips() {
    chips.replaceChildren(...picks.keys.map((k) => {
      const p = byKey.get(k);
      const chip = h("span", { class: `chip${hidden.has(k) ? " off" : ""}` },
        h("button", { type: "button", class: "chip-main", title: hidden.has(k) ? "Show this line" : "Hide this line",
          onclick: () => { if (hidden.has(k)) hidden.delete(k); else hidden.add(k); draw(); },
          onmouseenter: () => setFocus(k), onmouseleave: () => setFocus(null),
          onfocus: () => setFocus(k), onblur: () => setFocus(null) },
        swatch(k), withFace(p.name), h("span", { class: "muted" }, ` ${money(last(p))}`)),
        h("button", { type: "button", class: "chip-x", title: `Remove ${p.name}`, "aria-label": `Remove ${p.name}`, onclick: () => remove(k) }, "×"));
      return chip;
    }));
  }

  let svg = null;
  function setFocus(k) {
    focus = k;
    if (!svg) return;
    svg.classList.toggle("focusing", Boolean(k));
    for (const g of svg.querySelectorAll("g.series")) g.classList.toggle("focus", g.dataset.key === k);
  }

  function draw() {
    drawChips();
    drawRange();
    const shown = picks.keys.filter((k) => !hidden.has(k));
    const [i0, i1] = win;
    const days = data.days.slice(i0, i1 + 1);
    const series = shown.map((k) => ({ k, p: byKey.get(k), v: byKey.get(k).prices.slice(i0, i1 + 1) }));
    drawTable(i0, i1);
    const values = series.flatMap((x) => x.v.filter((v) => v != null));
    if (!picks.keys.length) {
      wrap.replaceChildren(h("p", { class: "muted pad" }, "Add players or a team above to see their prices."));
      svg = null;
      return;
    }
    if (!values.length) {
      wrap.replaceChildren(h("p", { class: "muted pad" }, "Every line is hidden: click a name above to show it."));
      svg = null;
      return;
    }
    const W = Math.max(520, wrap.clientWidth || 900);
    const plotW = W - M.left - M.right;
    const plotH = HEIGHT - M.top - M.bottom;
    let lo = yWin ? yWin[0] : Math.min(...values);
    let hi = yWin ? yWin[1] : Math.max(...values);
    const step = niceStep(Math.max(hi - lo, 4));
    if (!yWin) {
      lo = Math.floor((lo - 0.5) / step) * step;
      hi = Math.ceil((hi + 0.5) / step) * step;
    }
    const x = (i) => M.left + (days.length > 1 ? (i / (days.length - 1)) * plotW : plotW / 2);
    const y = (v) => M.top + ((hi - v) / (hi - lo)) * plotH;

    svg = s("svg", { class: "pricechart", viewBox: `0 0 ${W} ${HEIGHT}`, width: W, height: HEIGHT, tabindex: 0,
      role: "img", "aria-label": `Actual $ per day for ${series.map((x2) => x2.p.name).join(", ")}` });
    // Dollar grid: a labelled line every step, a short tick on the axis for every $1 (when they fit).
    const grid = s("g", { class: "grid" });
    if ((hi - lo) / plotH <= 0.5) {
      for (let v = Math.ceil(lo); v <= hi; v += 1) {
        grid.append(s("line", { class: "minor", x1: M.left - 4, x2: M.left, y1: y(v), y2: y(v) }));
      }
    }
    for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) {
      grid.append(s("line", { class: v === 0 ? "zero" : "major", x1: M.left, x2: M.left + plotW, y1: y(v), y2: y(v) }));
      grid.append(s("text", { class: "tick", x: M.left - 10, y: y(v) + 5, "text-anchor": "end" }, money(v).replace(".0", "")));
    }
    const every = Math.max(1, Math.ceil(days.length / Math.max(2, Math.floor(plotW / 100))));
    days.forEach((d, i) => {
      if (i % every === 0 || i === days.length - 1) {
        grid.append(s("text", { class: "tick", x: x(i), y: HEIGHT - 10, "text-anchor": "middle" }, dayLabel(d)));
      }
    });
    svg.append(grid);
    const clipId = `clip-${Math.random().toString(36).slice(2)}`;
    svg.append(s("defs", {}, s("clipPath", { id: clipId },
      s("rect", { x: M.left - 6, y: M.top - 6, width: plotW + 12, height: plotH + 12 }))));
    const plot = s("g", { "clip-path": `url(#${clipId})` });
    svg.append(plot);

    // One line per player: 3px, broken where he has no price yet.
    const ends = [];
    for (const { k, p, v } of series) {
      let path = "";
      let pen = false;
      v.forEach((val, i) => {
        if (val == null) { pen = false; return; }
        path += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(val).toFixed(1)}`;
        pen = true;
      });
      // A point on every day, so single days can be read and compared.
      const points = v.flatMap((val, i) => (val == null ? [] : [s("circle", { class: "pt", cx: x(i).toFixed(1), cy: y(val).toFixed(1), r: 4 })]));
      const g = s("g", { class: "series", "data-key": k, style: `--c: ${color(k)}` },
        s("path", { class: `line${dashed(k) ? " dashed" : ""}`, d: path }), ...points);
      plot.append(g);
      const li = v.findLastIndex((val) => val != null);
      if (li >= 0 && v[li] >= lo && v[li] <= hi) ends.push({ k, name: p.name, y: y(v[li]), x: x(li) });
    }
    // Names at the line ends, pushed apart where lines end close together.
    ends.sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i += 1) ends[i].y = Math.max(ends[i].y, ends[i - 1].y + 18);
    const overflow = ends.length ? ends.at(-1).y - (HEIGHT - M.bottom) : 0;
    if (overflow > 0) for (const e of ends) e.y -= overflow;
    for (const e of ends) {
      svg.append(s("g", { class: "series label", "data-key": e.k, style: `--c: ${color(e.k)}` },
        s("text", { class: "end", x: e.x + 10, y: e.y + 5 }, e.name.length > 18 ? `${e.name.slice(0, 17)}…` : e.name)));
    }

    // Hover layer: a crosshair that snaps to the nearest day, a dot on each line, and one readout for every line.
    const cross = s("line", { class: "cross", y1: M.top, y2: M.top + plotH, visibility: "hidden" });
    const dots = s("g", { class: "dots" });
    const overlay = s("rect", { class: "overlay", x: M.left, y: M.top, width: plotW, height: plotH });
    const band = s("rect", { class: "band", visibility: "hidden" });
    svg.append(cross, dots, band, overlay);
    const tip = h("div", { class: "chart-tip", hidden: true });
    let at = null;
    function show(i, py = M.top) {
      at = i;
      cross.setAttribute("x1", x(i));
      cross.setAttribute("x2", x(i));
      cross.setAttribute("visibility", "visible");
      const rows = series.map((x2) => ({ ...x2, val: x2.v[i], prev: i > 0 ? x2.v[i - 1] : null }))
        .filter((r) => r.val != null).sort((a, b) => b.val - a.val);
      dots.replaceChildren(...rows.map((r) => s("circle", { cx: x(i), cy: y(r.val), r: 6, style: `--c: ${color(r.k)}` })));
      tip.replaceChildren(h("div", { class: "tip-head" }, dayLabel(days[i])),
        ...rows.map((r) => h("div", { class: `tip-row${r.k === focus ? " focus" : ""}` }, swatch(r.k),
          h("strong", {}, money(r.val)),
          h("span", { class: "muted small" }, r.prev != null ? ` ${signed(r.val - r.prev)}` : ""),
          h("span", { class: "tip-name" }, withFace(r.p.name)))));
      tip.hidden = !rows.length;
      const box = wrap.getBoundingClientRect();
      const scale = box.width / W || 1;
      const left = x(i) * scale;
      tip.style.left = `${left + 14 + tip.offsetWidth > box.width ? left - tip.offsetWidth - 14 : left + 14}px`;
      tip.style.top = `${Math.max(0, Math.min(py * scale - 20, box.height - tip.offsetHeight - 8))}px`;
    }
    function hide() {
      at = null;
      cross.setAttribute("visibility", "hidden");
      dots.replaceChildren();
      tip.hidden = true;
    }
    function toChart(evt) {
      const pt = svg.createSVGPoint();
      pt.x = evt.clientX;
      pt.y = evt.clientY;
      return pt.matrixTransform(svg.getScreenCTM().inverse());
    }
    const dayAt = (px) => Math.max(0, Math.min(days.length - 1, Math.round(((px - M.left) / plotW) * (days.length - 1))));
    const valueAt = (py) => hi - ((py - M.top) / plotH) * (hi - lo);
    const clampX = (v) => Math.max(M.left, Math.min(M.left + plotW, v));
    const clampY = (v) => Math.max(M.top, Math.min(M.top + plotH, v));
    // Dragging draws a box to zoom into: mostly sideways = those days (dollars fit the lines), taller = dollars too.
    let drag = null;
    overlay.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      const pt = toChart(e);
      drag = { x: clampX(pt.x), y: clampY(pt.y) };
      try {
        overlay.setPointerCapture(e.pointerId); // keep the drag going outside the chart
      } catch {
        // not a real pointer (e.g. a synthetic event): the drag still works inside the chart
      }
      hide();
    });
    overlay.addEventListener("pointermove", (e) => {
      const pt = toChart(e);
      if (drag) {
        const x2 = clampX(pt.x);
        const y2 = clampY(pt.y);
        const tall = Math.abs(y2 - drag.y) > 24;
        band.setAttribute("x", Math.min(drag.x, x2));
        band.setAttribute("width", Math.abs(x2 - drag.x));
        band.setAttribute("y", tall ? Math.min(drag.y, y2) : M.top);
        band.setAttribute("height", tall ? Math.abs(y2 - drag.y) : plotH);
        band.setAttribute("visibility", "visible");
        return;
      }
      // The crosshair snaps to the nearest day; the line nearest the pointer (within 12px) comes forward.
      const i = dayAt(pt.x);
      const close = series.filter((r) => r.v[i] != null).map((r) => ({ k: r.k, d: Math.abs(y(r.v[i]) - pt.y) }))
        .sort((a, b) => a.d - b.d)[0];
      setFocus(close && close.d <= 12 ? close.k : null);
      show(i, pt.y);
    });
    overlay.addEventListener("pointerup", (e) => {
      if (!drag) return;
      const pt = toChart(e);
      const start = drag;
      drag = null;
      band.setAttribute("visibility", "hidden");
      const x2 = clampX(pt.x);
      const y2 = clampY(pt.y);
      const sideways = Math.abs(x2 - start.x) >= 8;
      const tall = Math.abs(y2 - start.y) > 24;
      if (!sideways && !tall) return; // a click, not a drag
      const ys = tall ? [valueAt(Math.max(start.y, y2)), valueAt(Math.min(start.y, y2))] : null;
      setWindow(sideways ? i0 + dayAt(Math.min(start.x, x2)) : i0, sideways ? i0 + dayAt(Math.max(start.x, x2)) : i1,
        ys && ys[1] - ys[0] >= 1 ? ys : null);
    });
    overlay.addEventListener("pointerleave", () => { if (!drag) { hide(); setFocus(null); } });
    svg.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        const next = at == null ? days.length - 1 : at + (e.key === "ArrowRight" ? 1 : -1);
        show(Math.max(0, Math.min(days.length - 1, next)));
      } else if (e.key === "Escape") {
        hide();
      }
    });
    svg.addEventListener("blur", hide);
    wrap.replaceChildren(svg, tip);
    setFocus(focus);
  }

  // The same numbers as a table: the first day in range, a week before the last, and the last.
  function drawTable(i0, i1) {
    const wk = Math.max(i0, i1 - 7 >= 0 ? data.days.findIndex((d) => {
      const t = new Date(`${data.days[i1]}T12:00:00`);
      t.setDate(t.getDate() - 7);
      return d >= t.toISOString().slice(0, 10);
    }) : i0);
    const rows = picks.keys.map((k) => {
      const p = byKey.get(k);
      const first = p.prices.slice(i0, i1 + 1).find((v) => v != null) ?? null;
      const now = p.prices[i1];
      const week = p.prices[wk];
      return { key: k, Name: p.name, Owner: p.owner, NBA: p.nba_team, first, week, now,
        d_week: now != null && week != null ? now - week : null, d_range: now != null && first != null ? now - first : null };
    });
    const col = (key, label, fmt, title) => ({ key, label, cls: "num", title, render: (r) => fmt(r[key]),
      style: (r) => (r[key] < 0 ? "color: var(--error)" : "") });
    tableBox.replaceChildren(table(rows, [
      { key: "Name", label: "Player", render: (r) => h("span", { class: "nowrap" }, swatch(r.key), withFace(r.Name)) },
      { key: "Owner" },
      { key: "NBA" },
      col("first", "First day", money, "Actual $ on the first day shown (or his first priced day)"),
      col("week", "Week before", money, "Actual $ 7 days before the last day shown"),
      col("now", "Last day", money, "Actual $ on the last day shown (zoom out fully for today's)"),
      col("d_week", "7-day change", signed, "Last day minus a week before it"),
      col("d_range", "Change", signed, "From the first day shown to the last"),
    ], { onRow: (r) => showLog(r.key), highlight: (r) => r.key === logKey }));
    if (!byKey.has(logKey) || (logKey && !picks.keys.includes(logKey) && picks.keys.length)) logKey = picks.keys[0] ?? null;
    if (logKey !== logShown) showLog(logKey);
  }

  // --- one player's games ---------------------------------------------------------------
  // Each game's $: his z-scores in that game priced on Actual $'s line (what a season of games like it would
  // be worth), so his games' $ average to his Actual $.
  async function showLog(key) {
    logKey = key;
    logShown = key;
    if (key) setPref(LOG_KEY, key);
    drawTable(win[0], win[1]);
    if (!key) { logBox.replaceChildren(); return; }
    const p = byKey.get(key);
    if (logCache.key !== key) logBox.replaceChildren(h("h3", {}, `Game log: ${p?.name ?? key}`), h("p", { class: "muted small" }, "Loading…"));
    let log = logCache.key === key ? logCache.log : null;
    try {
      log ??= await get(`/api/game-log?player=${encodeURIComponent(key)}${ctx.leagueId ? `&league_id=${ctx.leagueId}` : ""}`);
      logCache = { key, log };
    } catch (e) {
      if (logShown === key) logBox.replaceChildren(h("h3", {}, `Game log: ${p?.name ?? key}`), h("p", { class: "error small" }, e.message));
      return;
    }
    if (logShown !== key) return; // another player was picked meanwhile
    const options = [...new Set([key, ...picks.keys])].map((k) => h("option", { value: k, selected: k === key }, byKey.get(k)?.name ?? k));
    const choose = h("select", { onchange: () => showLog(choose.value) }, options);
    // FG and FT sort by their z (the cell shows makes/attempts).
    const rows = log.games.map((g) => ({ ...g, Date: g.date, ...Object.fromEntries(LOG_CATS.map(([, z]) => [`z_${z}`, g.z[z]])) }));
    logBox.replaceChildren(
      h("div", { class: "controls" }, h("h3", {}, "Game log"), choose),
      h("p", { class: "muted small" }, `Each game's $ is his z-scores in that game on Actual $'s scale (${log.nteams} teams, `
        + `$${log.dollars_per_z} per unit of mean z): what a season of games just like it would be worth. His ${log.games.length} `
        + `games average ${money(log.average)}, his Actual $. Cells are shaded by the game's z in that category; `
        + "click a player in the table above to see his games."),
      table(rows, [
        { key: "Date", render: (g) => h("span", { class: "nowrap" }, dayLabel(g.date)) },
        { key: "MIN", cls: "num", fmt: "dec1" },
        ...LOG_CATS.map(([label, z, text]) => ({ key: label === "FG" || label === "FT" ? `z_${z}` : label, label, cls: "num",
          title: `Shaded by the game's ${label} z (hover a cell for it)`,
          style: (g) => zStyle(g.z[z] / 2),
          render: (g) => h("span", { class: "nowrap", title: `z ${g.z[z].toFixed(2)}` }, String(text(g))) })),
        { key: "Z", label: "Mean z", cls: "num", fmt: "dec2", style: (g) => zStyle(g.Z), title: "The mean of the game's category z-scores" },
        { key: "price", label: "$", cls: "num strong", render: (g) => money(g.price),
          style: (g) => (g.price < 0 ? "color: var(--error)" : "") },
      ]),
    );
  }

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Price trends")),
    h("p", { class: "muted small" }, "Each player's Actual $ after every game day: his "
      + (span ? `stats from ${span.start ? dayLabel(span.start) : "opening night"} up to that day only (nothing before or after), priced `
        : "season stats up to that day, priced ")
      + `against the league as it stood then (${data.nteams} teams, no punt, below $1 it keeps going negative). `
      + "Hover the chart for every line's value that day (arrow keys work too); click a name to hide its line."),
    h("div", { class: "controls" }, h("div", { class: "suggest-wrap" }, search, suggest), teamPick,
      h("button", { class: "secondary", onclick: () => { picks = { keys: [], slots: {} }; hidden.clear(); note.textContent = ""; changed(); } }, "Clear all"),
      rangeButtons),
    spanBox,
    h("div", { class: "controls" }, zoomButtons, zoomLabel,
      h("span", { class: "muted small" }, "Drag on the chart to zoom into that part (a tall box zooms the dollars too).")),
    note,
    chips,
    wrap,
    tableBox,
    logBox,
  );
  draw();
  // Redraw at the new width when the window is resized (only while this tab is open).
  let width = wrap.clientWidth;
  const ro = new ResizeObserver(() => {
    if (!wrap.isConnected) { ro.disconnect(); return; }
    if (wrap.clientWidth !== width) {
      width = wrap.clientWidth;
      draw();
    }
  });
  ro.observe(wrap);
}
