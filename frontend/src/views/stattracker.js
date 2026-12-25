// Stats tracker: the selected roto league's live standings. The day's starting point is the standings
// from before its first game; each team's line so far today comes from its Yahoo team page (through the
// extension). Tables: live totals, live per game, and each category's change in roto points since then.
import { get, post } from "../api.js";
import { h } from "../dom.js";
import { fetchNow, onExtensionMessage } from "../extension.js";
import { table } from "../table.js";
import { zStyle } from "./shared.js";

// Games played: whole, or to two decimals while today's games are on (a game counts as the share of it played).
const gpText = (g) => (Number.isInteger(g) ? String(g) : g.toFixed(2));

const AUTO_MS = 60000;
const PCT = new Set(["FG%", "FT%"]);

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

let timer = null;
let waiting = null; // resolves when the extension says its downloads are done

onExtensionMessage((msg) => {
  if (msg.type === "fetched" && waiting) waiting();
});

const hhmm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const signed = (v, digits = 1) => (v > 0 ? `+${+v.toFixed(digits)}` : v < 0 ? `${+v.toFixed(digits)}` : "0");

export async function render(el, ctx) {
  if (timer) clearInterval(timer);
  const leagueId = ctx.leagueId;
  const status = h("span", { class: "muted small" });
  const out = h("div");
  const button = h("button", { onclick: () => update(true) }, "Update now");
  const auto = h("input", { type: "checkbox", checked: getPref("ftna.trackerAuto", "0") === "1", onchange: () => {
    setPref("ftna.trackerAuto", auto.checked ? "1" : "0");
    schedule();
  } });
  let data = null;
  let busy = false;

  // The team pages, through the extension: straight away from this page if it's there, else at its next poll.
  async function download() {
    // Right after the page loads the app may still be waiting for the extension's hello: wait for it.
    const direct = Boolean(ctx.hasExtension?.()) || Boolean(await ctx.extension);
    const { fetches } = await post(`/api/league/${leagueId}/stattracker/refresh`, { direct });
    if (direct && fetches.length) {
      await new Promise((resolve) => {
        const done = setTimeout(resolve, 45000); // an older extension doesn't answer: its poll gets them
        waiting = () => { clearTimeout(done); resolve(); };
        fetchNow(fetches);
      });
      waiting = null;
    }
  }

  async function update(withYahoo) {
    if (busy) return;
    busy = true;
    button.disabled = true;
    status.textContent = withYahoo ? "Downloading from Yahoo…" : "Updating…";
    try {
      if (withYahoo) await download();
      data = await get(`/api/league/${leagueId}/stattracker`);
      // Without the extension on this page, the downloads wait for its 30 s poll: look again shortly.
      if (data.pending) setTimeout(() => root.isConnected && update(false), 10000);
      draw();
    } catch (e) {
      status.textContent = `Update failed: ${e.message}`;
    } finally {
      busy = false;
      button.disabled = false;
    }
  }

  function schedule() {
    if (timer) clearInterval(timer);
    timer = null;
    if (!auto.checked) return;
    timer = setInterval(() => {
      if (!root.isConnected) { // another tab or league is open
        clearInterval(timer);
        timer = null;
        return;
      }
      update(true);
    }, AUTO_MS);
  }

  function value(c, v, perGame) {
    if (v == null) return "—";
    if (PCT.has(c)) return v.toFixed(3).replace(/^0/, "");
    return perGame ? v.toFixed(2) : Math.round(v).toLocaleString();
  }

  // Cells coloured by their roto points: green for the top of the league, red for the bottom.
  const shade = (pts, n) => (pts == null ? "" : zStyle((pts - (n + 1) / 2) / (n / 4)));

  function standingsTable(mode) {
    const n = data.teams.length;
    const perGame = mode === "per_game";
    const rows = data.teams.map((t) => ({ ...t[mode], Team: t.Team, mine: t.mine, today: t.today, played: t.played }));
    rows.sort((a, b) => b.Total - a.Total);
    rows.forEach((r, i) => { r.Rank = i + 1; });
    return table(rows, [
      { key: "Rank", label: "#", fmt: "int", cls: "num" },
      { key: "Team" },
      { key: "Total", label: "Points", cls: "num strong", fmt: "dec1",
        title: "Roto points: n for the best team in a category, 1 for the worst" },
      { key: "GP", cls: "num", title: "Games played; in brackets, today's: each player in an active spot whose line isn't all zeros "
          + "counts as the share of his game played so far (12 of 48 minutes = 0.25; a full game at 48 minutes or once it's over)",
        render: (r) => h("span", { class: "nowrap", title: r.played.join(", ") }, gpText(r.GP),
          r.today.GP ? h("span", { class: "muted small" }, ` (+${gpText(r.today.GP)})`) : "") },
      ...data.categories.map((c) => ({ key: c, cls: "num", style: (r) => shade(r[`pts_${c}`], n),
        render: (r) => h("span", { class: "nowrap" }, value(c, r[c], perGame),
          r[`pts_${c}`] != null ? h("span", { class: "muted small" }, ` ${+r[`pts_${c}`].toFixed(1)}`) : "") })),
    ], { highlight: (r) => r.mine });
  }

  // Each category's per-game roto points now minus at the start of the day (after yesterday's games).
  function changeTable() {
    const rank = (field) => {
      const order = [...data.teams].sort((a, b) => b[field].Total - a[field].Total);
      return Object.fromEntries(order.map((t, i) => [t.team_id, i + 1]));
    };
    const before = rank("start_per_game");
    const now = rank("per_game");
    const rows = data.teams.map((t) => {
      const r = { Team: t.Team, mine: t.mine, Rank: now[t.team_id], moved: before[t.team_id] - now[t.team_id],
        Total: t.per_game.Total - t.start_per_game.Total };
      for (const c of data.categories) r[c] = (t.per_game[`pts_${c}`] ?? 0) - (t.start_per_game[`pts_${c}`] ?? 0);
      return r;
    });
    rows.sort((a, b) => a.Rank - b.Rank);
    const cell = (v) => h("span", { class: v ? "" : "muted" }, signed(v));
    const tint = (v) => (v ? zStyle(Math.max(-1, Math.min(1, v / 2))) : "");
    return table(rows, [
      { key: "Rank", label: "#", cls: "num", title: "Place now; in brackets, places gained or lost today",
        render: (r) => h("span", { class: "nowrap" }, String(r.Rank),
          r.moved ? h("span", { class: "muted small" }, ` (${r.moved > 0 ? "▲" : "▼"}${Math.abs(r.moved)})`) : "") },
      { key: "Team" },
      { key: "Total", label: "Points", cls: "num strong", style: (r) => tint(r.Total), render: (r) => cell(r.Total) },
      ...data.categories.map((c) => ({ key: c, cls: "num", style: (r) => tint(r[c]), render: (r) => cell(r[c]) })),
    ], { highlight: (r) => r.mine });
  }

  // Teams whose start isn't Yahoo's team log as is: Yahoo hadn't counted last night's games when it was read.
  function startNote() {
    const behind = data.teams.filter((t) => t.source !== "log").map((t) => t.Team);
    if (!behind.length) return [];
    return [h("p", { class: "muted small" }, `Yahoo hasn't counted last night's games yet for ${behind.join(", ")}: their start is `
      + "Yahoo's team log (or yesterday's start) plus last night's lines from their team pages. "
      + "The team logs are read again every 10 minutes before the first game.")];
  }

  function draw() {
    if (!data) return;
    const now = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    status.textContent = `Updated ${now}`;
    const parts = [];
    if (data.error) parts.push(h("p", { class: "error small" }, data.error));
    if (data.note) parts.push(h("p", { class: "small" }, data.note));
    const errors = Object.entries(data.errors || {});
    if (errors.length) {
      // ids: "<team>" today's page, "log<team>" its team log, "y<day>_<team>" its page for a past day.
      const label = (id) => {
        const [, kind, tid] = id.match(/^(log|y\d{4}-\d\d-\d\d_)?(.+)$/);
        const name = data.teams?.find((t) => t.team_id === tid)?.Team ?? `Team ${tid}`;
        return kind === "log" ? `${name} (team log)` : kind ? `${name} (last night's page)` : name;
      };
      parts.push(h("p", { class: "error small" }, errors.map(([id, msg]) => `${label(id)}: ${msg}`).join(" · ")));
    }
    if (data.teams) {
      const start = new Date(data.start_at).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
      const read = data.teams_read ? `${data.teams_read}/${data.teams.length} team pages read`
        + (data.fetched ? `, all by ${hhmm(data.fetched)}` : "") : "no team pages read yet";
      parts.push(
        h("p", { class: "muted small" }, `${data.day}: season totals from ${start}, plus today's lines (${read}).`
          + (data.pending ? " Waiting for Yahoo…" : "")),
        ...startNote(),
        h("div", { class: "card" }, h("h3", {}, "Live standings"), standingsTable("totals")),
        h("div", { class: "card" }, h("h3", {}, "Per game"), standingsTable("per_game")),
        h("div", { class: "card" }, h("h3", {}, "Change since yesterday (per game)"),
          h("p", { class: "muted small" }, "Per-game roto points gained or lost in each category since the start of the day; "
            + "# is the place in the per-game table."),
          changeTable()),
      );
    }
    out.replaceChildren(...parts);
  }

  const root = h("div", {},
    h("div", { class: "view-head" }, h("h2", {}, "Stats tracker")),
    h("p", { class: "muted small" }, "Live standings for this league: each team's season totals from its team log, "
      + "read once before today's first game, plus its starting-lineup totals so far today from its Yahoo team page "
      + "(games played: active players whose line isn't all zeros). Small numbers are roto points."),
    h("div", { class: "controls" }, button,
      h("label", { class: "inline", title: "Downloads every team page of this league each minute" }, auto, "Auto update (every minute)"),
      status),
    out);
  el.replaceChildren(root);
  data = await get(`/api/league/${leagueId}/stattracker`).catch(() => null);
  draw();
  if (data?.day) update(true); // a roto league: read today's team pages
  schedule();
}
