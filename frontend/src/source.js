// The header label saying where player stats come from.
import { get } from "./api.js";

const LABELS = {
  projections: (s) => [`Stats: projections (${s.file})`, "No box scores loaded yet, so player stats come from the preseason projection file."],
  boxscores: () => ["Stats: box scores", "Season averages from the box scores only (projection weight 0)."],
  blend: (s) => [`Stats: blend (projection = ${s.weight} games)`,
    "Each player's season averages blended with his projection, which counts as this many games of data."],
};

export async function showStatsSource() {
  const el = document.getElementById("source");
  const src = (await get("/api/data/status").catch(() => null))?.stats_source;
  const [text, title] = src && LABELS[src.kind] ? LABELS[src.kind](src) : ["", ""];
  el.textContent = text;
  el.title = title;
}
