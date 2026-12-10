import "./style.css";
import { get, post } from "./api.js";
import { setupWeight, showFreshness, showStatsSource } from "./source.js";
import { detectExtension, onExtensionMessage, startRefresh } from "./extension.js";
import * as standings from "./views/standings.js";
import * as teamz from "./views/teamz.js";
import * as projections from "./views/projections.js";
import * as trade from "./views/trade.js";
import * as pickups from "./views/pickups.js";
import * as pricing from "./views/pricing.js";
import * as schedule from "./views/schedule.js";
import * as lineup from "./views/lineup.js";
import * as matchup from "./views/matchup.js";
import * as data from "./views/data.js";
import * as playerWeights from "./views/player_weights.js";
import * as watchers from "./views/watchers.js";
import * as trends from "./views/trends.js";
import * as stattracker from "./views/stattracker.js";
import * as pricetrends from "./views/pricetrends.js";
import * as availability from "./views/availability.js";
import * as pricemath from "./views/pricemath.js";
import * as ease from "./views/ease.js";

// main: the everyday tabs, on the left; the rest sit on the right under "Less interesting features".
const VIEWS = [
  { id: "standings", label: "Standings", view: standings, main: true },
  { id: "trends", label: "Trends", view: trends, main: true },
  { id: "stattracker", label: "Stats tracker", view: stattracker, main: true },
  { id: "pricing", label: "Pricing", view: pricing, main: true },
  { id: "pricetrends", label: "Price trends", view: pricetrends, main: true, global: true },
  { id: "lineup", label: "Lineup", view: lineup, main: true, wide: true },
  { id: "availability", label: "Rare free agents", view: availability, main: true, global: true },
  { id: "watchers", label: "Watchers", view: watchers, main: true },
  { id: "teamz", label: "Team z", view: teamz },
  { id: "ease", label: "Ease", view: ease, global: true },
  { id: "projections", label: "Projections", view: projections },
  { id: "trade", label: "Trade", view: trade },
  { id: "pickups", label: "Pickups", view: pickups },
  { id: "schedule", label: "Schedule", view: schedule },
  { id: "matchup", label: "Matchup", view: matchup },
  { id: "pricemath", label: "Price math", view: pricemath, global: true },
  { id: "weights", label: "Player weights", view: playerWeights, global: true },
  { id: "data", label: "NBA data", view: data, global: true },
];

const $ = (id) => document.getElementById(id);
// The extension only runs in Chrome on the computer running the app, where the page is opened at localhost.
const onThisComputer = ["localhost", "127.0.0.1"].includes(location.hostname);
// Yahoo refreshes need the extension, so their buttons only show there.
if (!onThisComputer) $("refresh-league").hidden = $("refresh-all").hidden = true;
const state = {
  leagues: [],
  leagueId: localStorage.getItem("ftna.league"),
  tab: localStorage.getItem("ftna.tab") || "standings",
  hasExtension: false,
};

function league() {
  return state.leagues.find((l) => l.id === state.leagueId);
}

function notice(text, kind = "warn") {
  const el = $("notice");
  el.hidden = !text;
  el.className = `notice ${kind}`;
  el.textContent = text || "";
}

function drawTabs() {
  const button = (v) => {
    const b = document.createElement("button");
    b.textContent = v.label;
    b.className = v.id === state.tab ? "active" : "";
    b.onclick = () => {
      state.tab = v.id;
      localStorage.setItem("ftna.tab", v.id);
      drawTabs();
      render();
    };
    return b;
  };
  const group = (views, cls) => {
    const g = document.createElement("div");
    g.className = `tab-group ${cls}`;
    g.append(...views.map(button));
    return g;
  };
  const more = document.createElement("div");
  more.className = "tab-more";
  const label = document.createElement("div");
  label.className = "tab-label";
  label.textContent = "Less interesting features";
  more.append(label, group(VIEWS.filter((v) => !v.main), "other"));
  $("tabs").replaceChildren(group(VIEWS.filter((v) => v.main), "main"), more);
}

function render() {
  const entry = VIEWS.find((v) => v.id === state.tab) || VIEWS[0];
  const el = $("view");
  el.replaceChildren();
  el.classList.toggle("wide", Boolean(entry.wide)); // no max width: tables that need the whole screen
  const lg = league();
  if (!entry.global && !lg) {
    el.innerHTML = `<div class="empty"><h2>No leagues yet</h2>
      <p>Click <b>Refresh from Yahoo</b> to read your leagues. You need the Chrome extension
      loaded and to be logged in to Yahoo in Chrome. The README has the setup steps.</p></div>`;
    return;
  }
  if (lg?.warnings?.length && !entry.global) {
    notice(`Some data couldn't be read from Yahoo: ${lg.warnings.join(" · ")}`);
  } else {
    notice("");
  }
  entry.view.render(el, { league: lg, leagueId: state.leagueId, refresh, hasExtension: () => state.hasExtension,
    extension: extensionHello.then(Boolean) });
}

async function loadLeagues() {
  state.leagues = await get("/api/leagues").catch(() => []);
  if (!state.leagues.some((l) => l.id === state.leagueId)) state.leagueId = state.leagues[0]?.id ?? null;
  const select = $("league");
  select.replaceChildren(
    ...state.leagues.map((l) => {
      const o = document.createElement("option");
      o.value = l.id;
      o.textContent = l.scoring_type.toLowerCase().includes("head") ? `${l.name} (H2H)` : l.name;
      o.selected = l.id === state.leagueId;
      return o;
    }),
  );
  select.disabled = !state.leagues.length;
  $("refresh-league").disabled = !state.leagueId;
  showFreshness(state.leagues);
}

$("league").onchange = (e) => {
  state.leagueId = e.target.value;
  localStorage.setItem("ftna.league", state.leagueId);
  render();
};

// extra: more crawl options, e.g. {backfill: {start, end}} from the Trends tab.
function refresh(leagues, extra = {}) {
  if (!state.hasExtension) {
    notice(onThisComputer
      ? "The Chrome extension isn't answering. Load the extension/ folder at chrome://extensions, then reload this page."
      : "Refreshing from Yahoo runs in Chrome on the computer running the app (open it there at localhost).", "error");
    return;
  }
  $("refresh-all").disabled = $("refresh-league").disabled = true;
  showCrawl({ pages_done: 0, pages_total: 1, message: "Starting…" });
  startRefresh({ leagues, history: true, ...extra });
}

$("refresh-all").onclick = () => refresh(null);

// NBA data (schedule, box scores, injuries) refreshes on the backend; poll it into the progress bar.
const NBA_STEPS = ["schedule", "boxscores", "injuries"];

async function pollNba() {
  const s = await get("/api/data/status").catch((e) => ({ state: "failed", log: [e.message] }));
  if (s.state === "running") {
    $("crawl").hidden = false;
    $("crawl-fill").style.width = `${(100 * NBA_STEPS.indexOf(s.step)) / NBA_STEPS.length}%`;
    $("crawl-text").textContent = `NBA data: ${s.step || "starting"}…`;
    setTimeout(pollNba, 2000);
    return;
  }
  $("crawl").hidden = true;
  $("refresh-nba").disabled = false;
  const failures = s.log.filter((line) => line.includes("failed"));
  if (failures.length) notice(`NBA data refresh: ${failures.join(" · ")}`, "error");
  else notice(`NBA data refreshed: ${s.log.filter((l) => !l.endsWith("started")).map((l) => l.slice(9)).join(" · ")}`, "ok");
  showStatsSource();
  showFreshness(state.leagues);
  render();
}

$("refresh-nba").onclick = async () => {
  $("refresh-nba").disabled = true;
  try {
    await post("/api/data/refresh", { steps: NBA_STEPS });
    if (state.tab === "data") render(); // its log follows the new run
  } catch (e) {
    // already running (maybe started elsewhere): follow that run instead
    if (!e.message.includes("already running")) {
      $("refresh-nba").disabled = false;
      notice(e.message, "error");
      return;
    }
  }
  pollNba();
};
$("refresh-league").onclick = () => refresh([state.leagueId]);

function showCrawl(status) {
  $("crawl").hidden = false;
  const pct = status.pages_total ? (100 * status.pages_done) / status.pages_total : 0;
  $("crawl-fill").style.width = `${pct}%`;
  $("crawl-text").textContent = `${status.message} — ${status.pages_done}/${status.pages_total} pages`;
}

onExtensionMessage(async (msg) => {
  if (msg.type === "progress") showCrawl(msg.status);
  if (msg.type === "done" || msg.type === "error") {
    $("refresh-all").disabled = $("refresh-league").disabled = false;
    $("crawl").hidden = true;
    await loadLeagues();
    render();
    const status = msg.status || {};
    if (msg.type === "error") notice(`Refresh failed: ${msg.message}`, "error");
    else if (status.state === "failed") notice(status.message, "error");
    else if (status.warnings?.length) notice(`${status.message}. ${status.warnings.join(" · ")}`);
    else notice(status.message, "ok");
  }
});

// Ask for the extension before the first render: a tab that downloads at once (Stats tracker) waits for the answer
// (ctx.extension) instead of deciding there's no extension and leaving its pages to the extension's 30 s poll.
const extensionHello = detectExtension();
// A late answer (its worker took long to wake) still counts for the rest of this page.
onExtensionMessage((msg) => {
  if (msg.type === "hello") state.hasExtension = true;
});
drawTabs();
setupWeight(() => render()); // the projection weight is one saved setting: redraw the open tab with it
await loadLeagues();
setInterval(() => showFreshness(state.leagues), 5 * 60 * 1000); // turns red again after midnight
render();
// A refresh started before this page loaded: show its progress.
if ((await get("/api/data/status").catch(() => null))?.state === "running") {
  $("refresh-nba").disabled = true;
  pollNba();
}
const hello = await extensionHello;
state.hasExtension ||= Boolean(hello);
if (!state.hasExtension) {
  notice(onThisComputer
    ? "Chrome extension not detected. Load the extension/ folder at chrome://extensions to refresh from Yahoo."
    : "Refreshing from Yahoo and changing lineups run in Chrome on the computer running the app; here you can view and plan.");
} else {
  // An app update can bring a new extension, which Chrome only picks up when it's reloaded.
  const want = (await get("/api/meta").catch(() => null))?.extension_version;
  if (want && hello.version !== want) {
    notice(`The Chrome extension is out of date (${hello.version || "older"}; this app needs ${want}). In Chrome, open `
      + "chrome://extensions, click the round reload arrow on “Fantasy tracker – Yahoo reader”, then reload this page.");
  }
}
