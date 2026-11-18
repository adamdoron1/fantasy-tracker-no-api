// The header: the projection weight every tab uses, and whether today's data refreshes were done.
import { get, post } from "./api.js";

const $ = (id) => document.getElementById(id);

// Hover text for the weight box, by where player stats come from.
const TITLES = {
  projections: (s) => `No box scores loaded yet, so player stats come from the preseason projection file (${s.file}); the weight applies once there are box scores.`,
  boxscores: () => "Season averages from the box scores only.",
  blend: () => "Each player's season averages blended with his projection, which counts as this many games of data. "
    + "0 = season stats only. Players on the Player weights tab keep their own. Used by every tab and every league.",
};

let input = null;

// Builds the weight box once; onChange runs after a new weight is saved (to redraw the open tab).
export function setupWeight(onChange) {
  input = document.createElement("input");
  Object.assign(input, { type: "number", min: 0, step: 1, className: "narrow" });
  const label = document.createElement("label");
  label.className = "inline";
  label.append("Projection = ", input, " games");
  $("source").replaceChildren(label);
  let saved = null;
  async function save() {
    const w = Math.max(0, Number(input.value) || 0);
    if (w === saved) return;
    input.disabled = true;
    try {
      await post("/api/settings/stats", { projection_weight_games: w });
      saved = w;
      onChange();
    } finally {
      input.disabled = false;
      showStatsSource();
    }
  }
  input.onchange = save;
  input.onkeydown = (e) => e.key === "Enter" && input.blur();
  showStatsSource().then((w) => { saved = w; });
}

// Shows the saved weight; returns it.
export async function showStatsSource() {
  const s = await get("/api/settings/stats").catch(() => null);
  if (!s || !input) return null;
  input.value = s.projection_weight_games;
  input.title = TITLES[s.source?.kind]?.(s.source) ?? "";
  return s.projection_weight_games;
}

// The last 3am in New York, when the day's games are over and Yahoo has moved to the new day.
function lastCutoff() {
  const now = new Date();
  const [hh, mm, ss] = new Intl.DateTimeFormat("en-GB", {
    timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  }).format(now).split(":").map(Number);
  let since = ((hh - 3) * 3600 + mm * 60 + ss) * 1000 + now.getMilliseconds();
  if (since < 0) since += 24 * 3600 * 1000;
  return now.getTime() - since;
}

const isToday = (iso) => Boolean(iso) && new Date(iso).getTime() >= lastCutoff();

// Red until both "Refresh from Yahoo" (every league) and "Refresh NBA data" ran since the last 3am
// New York time, saying which is left.
export async function showFreshness(leagues) {
  const el = $("freshness");
  const status = await get("/api/data/status").catch(() => null);
  const left = [];
  const staleLeagues = leagues.filter((l) => !isToday(l.fetched_at));
  if (!leagues.length || staleLeagues.length === leagues.length) left.push("Refresh from Yahoo");
  else if (staleLeagues.length) left.push(`Refresh from Yahoo (${staleLeagues.map((l) => l.name).join(", ")})`);
  if (!isToday(status?.refreshed_at)) left.push("Refresh NBA data");
  el.className = `freshness ${left.length ? "stale" : "fresh"}`;
  // The buttons themselves: red until done since 3am, then green.
  const yahooFresh = leagues.length > 0 && !staleLeagues.length;
  const nbaFresh = isToday(status?.refreshed_at);
  for (const [id, fresh] of [["refresh-all", yahooFresh], ["refresh-nba", nbaFresh]]) {
    const b = $(id);
    if (!b) continue;
    b.classList.toggle("is-stale", !fresh);
    b.classList.toggle("is-fresh", fresh);
    b.dataset.baseTitle ??= b.title;
    const note = fresh ? "Up to date: refreshed since 3am New York" : "Not refreshed since 3am New York";
    b.title = b.dataset.baseTitle ? `${b.dataset.baseTitle}\n${note}` : note;
  }
  el.textContent = left.length ? `Not updated since 3am New York: ${left.join(" · ")}` : "Data up to date";
  el.title = `Up to date means refreshed after ${new Date(lastCutoff()).toLocaleString()} (3am New York).\n`
    + `Yahoo: ${leagues.map((l) => `${l.name} ${l.fetched_at ? new Date(l.fetched_at).toLocaleString() : "never"}`).join("; ")}\n`
    + `NBA data: ${status?.refreshed_at ? new Date(status.refreshed_at).toLocaleString() : "unknown"}`;
}
