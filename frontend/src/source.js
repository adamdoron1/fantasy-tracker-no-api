// The header label saying where player stats come from.
import { get } from "./api.js";

export async function showStatsSource() {
  const el = document.getElementById("source");
  const src = (await get("/api/data/status").catch(() => null))?.stats_source;
  el.textContent = !src ? "" : src.kind === "projections" ? `Stats: projections (${src.file})` : "Stats: box scores";
  el.title = src?.kind === "projections" ? "No box scores loaded yet, so player stats come from the preseason projection file." : "";
}
