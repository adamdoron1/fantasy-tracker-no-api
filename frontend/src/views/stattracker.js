// Stat tracker: every league's live team stats (totals and per game) with roto points.
// Yahoo's StatTracker data (downloaded by the extension) up to its last finished day, plus ESPN's live box scores.
import { get, post } from "../api.js";
import { h } from "../dom.js";
import { fetchNow, onExtensionMessage } from "../extension.js";
import { table } from "../table.js";
import { zStyle } from "./shared.js";

const AUTO_MS = 30000;
const YAHOO_EVERY_MS = 5 * 60000; // auto update re-downloads Yahoo's part this often (it changes overnight)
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
let lastYahoo = 0;
let waiting = null; // resolves when the extension says its downloads are done

onExtensionMessage((msg) => {
  if (msg.type === "fetched" && waiting) waiting();
});

const hhmm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

export async function render(el, ctx) {
  if (timer) clearInterval(timer);
  let mode = getPref("ftna.trackerMode", "totals") === "per_game" ? "per_game" : "totals";
  const status = h("span", { class: "muted small" });
  const out = h("div");
  const button = h("button", { onclick: () => update(true) }, "Update tables");
  const auto = h("input", { type: "checkbox", checked: getPref("ftna.trackerAuto", "0") === "1", onchange: () => {
    setPref("ftna.trackerAuto", auto.checked ? "1" : "0");
    schedule();
  } });
  const toggle = h("div", { class: "segmented" });
  let data = null;

  function drawToggle() {
    toggle.replaceChildren(...[["totals", "Totals"], ["per_game", "Per game"]].map(([m, label]) =>
      h("button", { class: m === mode ? "active" : "", onclick: () => {
        mode = m;
        setPref("ftna.trackerMode", m);
        drawToggle();
        draw();
      } }, label)));
  }

  // Yahoo's part, through the extension: straight away from this page if it's there, else at its next poll.
  async function downloadYahoo() {
    const direct = Boolean(ctx.hasExtension?.());
    const { fetches } = await post("/api/stattracker/refresh", { direct });
    lastYahoo = Date.now();
    if (direct && fetches.length) {
      await new Promise((resolve) => {
        const done = setTimeout(resolve, 30000); // an older extension doesn't answer: its poll gets them
        waiting = () => { clearTimeout(done); resolve(); };
        fetchNow(fetches);
      });
      waiting = null;
    }
  }

  async function update(withYahoo) {
    button.disabled = true;
    status.textContent = withYahoo ? "Downloading from Yahoo…" : "Updating…";
    try {
      if (withYahoo) await downloadYahoo();
      data = await get("/api/stattracker");
      // Without the extension on this page, the downloads wait for its 30 s poll: look again shortly.
      if (data.leagues.some((l) => l.pending)) setTimeout(() => root.isConnected && update(false), 10000);
      draw();
    } catch (e) {
      status.textContent = `Update failed: ${e.message}`;
    } finally {
      button.disabled = false;
    }
  }

  function schedule() {
    if (timer) clearInterval(timer);
    timer = null;
    if (!auto.checked) return;
    timer = setInterval(() => {
      if (!root.isConnected) { // another tab is open
        clearInterval(timer);
        timer = null;
        return;
      }
      update(Date.now() - lastYahoo > YAHOO_EVERY_MS);
    }, AUTO_MS);
  }

  function value(c, v) {
    if (v == null) return "—";
    if (PCT.has(c)) return v.toFixed(3).replace(/^0/, "");
    return mode === "per_game" ? v.toFixed(2) : Math.round(v).toLocaleString();
  }

  function leagueCard(lg) {
    const head = h("div", {}, h("h3", {}, lg.name));
    if (lg.error) head.append(h("p", { class: "error small" }, lg.error));
    if (!lg.teams) {
      head.append(h("p", { class: "muted small" }, lg.pending ? "Waiting for Yahoo…" : "No data yet: click Update tables."));
      return h("div", { class: "card" }, head);
    }
    const n = lg.teams.length;
    const rows = lg.teams.map((t) => ({ ...t[mode], Team: t.Team, mine: t.mine, added_gp: t.added_gp, live: t.live }));
    rows.sort((a, b) => b.Total - a.Total);
    rows.forEach((r, i) => { r.Rank = i + 1; });
    // Cells coloured by their roto points: green for the top of the league, red for the bottom.
    const shade = (pts) => (pts == null ? "" : zStyle((pts - (n + 1) / 2) / (n / 4)));
    const columns = [
      { key: "Rank", label: "#", fmt: "int", cls: "num" },
      { key: "Team" },
      { key: "Total", label: "Points", cls: "num strong", fmt: "dec1",
        title: "Roto points from these stats: n for the best team in a category, 1 for the worst" },
      { key: "GP", cls: "num", title: "Games played; in brackets, the games added from ESPN's box scores (after Yahoo's last update)",
        render: (r) => h("span", { class: "nowrap" }, String(r.GP), r.added_gp ? h("span", { class: "muted small" }, ` (+${r.added_gp})`) : "") },
      ...lg.categories.map((c) => ({ key: c, cls: "num", style: (r) => shade(r[`pts_${c}`]),
        render: (r) => h("span", { class: "nowrap" }, value(c, r[c]),
          r[`pts_${c}`] != null ? h("span", { class: "muted small" }, ` ${+r[`pts_${c}`].toFixed(1)}`) : "") })),
      { key: "live", label: "Playing now", cls: "small", render: (r) => r.live.join(", ") },
    ];
    const extra = lg.live_days?.length ? ` + ESPN box scores for ${lg.live_days.join(", ")}` : "";
    if (lg.guessed_days?.length) {
      head.append(h("p", { class: "error small" }, `${lg.guessed_days.join(", ")} counted with today's lineups: no Yahoo `
        + "download was made that day, so players moved since may be counted wrong until Yahoo's overnight update."));
    }
    return h("div", { class: "card" }, head,
      h("p", { class: "muted small" }, `Yahoo through ${lg.yahoo_through}${extra}.`
        + (lg.fetched ? ` Yahoo downloaded at ${hhmm(lg.fetched)}.` : "")),
      table(rows, columns, { highlight: (r) => r.mine }));
  }

  function draw() {
    if (!data) return;
    status.textContent = `Updated ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`;
    out.replaceChildren(...data.leagues.map(leagueCard));
  }

  drawToggle();
  const root = h("div", {},
    h("div", { class: "view-head" }, h("h2", {}, "Stats tracker")),
    h("p", { class: "muted small" }, "Live team stats in every roto league: Yahoo's StatTracker numbers up to its last finished day, "
      + "plus today's games (and last night's, until Yahoo's overnight update) from ESPN's live box scores for players in "
      + "an active spot that day (each day's lineups are saved from a download after its last tip-off). Small numbers are roto points."),
    h("div", { class: "controls" }, button,
      h("label", { class: "inline", title: "Box scores every 30 s; Yahoo's part every 5 minutes" }, auto, "Auto update (every 30 s)"),
      toggle, status),
    out);
  el.replaceChildren(root);
  data = await get("/api/stattracker").catch(() => null);
  draw();
  if (!data || data.leagues.every((l) => !l.teams)) update(true);
  schedule();
}
