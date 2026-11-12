// My team's lineup, read from Yahoo and changed on Yahoo through the extension.
import { get } from "../api.js";
import { detectExtension, startRefresh } from "../extension.js";
import { h, load, message } from "../dom.js";
import { table } from "../table.js";
import { renderBalance } from "./balance.js";

export async function render(el, ctx) {
  const balanceBox = h("div");
  const single = h("div");
  el.replaceChildren(balanceBox, h("hr", { class: "sep" }), single);
  renderBalance(balanceBox);
  renderLineup(single, ctx);
}

async function renderLineup(el, { leagueId }) {
  const data = await load(el, () => get(`/api/league/${leagueId}/lineup`));
  if (!data) return;
  const status = h("div");

  async function run(moves) {
    if (!(await detectExtension())) {
      status.replaceChildren(message("The Chrome extension isn't answering; reload it and this page.", "error"));
      return;
    }
    status.replaceChildren(message(moves ? "Sending to Yahoo…" : "Reading from Yahoo…"));
    startRefresh({ lineup: { league_id: leagueId, team_id: data.team_id, moves: moves || {} } });
  }

  const head = h("div", { class: "view-head" }, h("h2", {}, `Edit lineup · ${data.team_name || "my team"}`),
    h("button", { class: "secondary", onclick: () => run(null) }, data.players ? "Reload from Yahoo" : "Load from Yahoo"));

  if (!data.players) {
    el.replaceChildren(head, message("Load your current lineup from Yahoo to change it here."), status);
    return;
  }

  const chosen = new Map(); // player_id -> new slot
  const rows = data.players.map((p) => ({ ...p }));
  const preview = h("div");

  function drawPreview() {
    const changes = [...chosen].filter(([pid, slot]) => rows.find((r) => r.player_id === pid).slot !== slot);
    preview.replaceChildren(
      changes.length
        ? h("p", {}, "Changes: ", changes.map(([pid, slot]) => `${rows.find((r) => r.player_id === pid).name} → ${slot}`).join(", "))
        : message("No changes yet."),
    );
    return changes;
  }

  function apply() {
    const changes = drawPreview();
    if (!changes.length) return;
    const lines = changes.map(([pid, slot]) => {
      const p = rows.find((r) => r.player_id === pid);
      return `  ${p.name}: ${p.slot} → ${slot}`;
    });
    if (!confirm(`Send this lineup change to Yahoo for ${data.date}?\n\n${lines.join("\n")}`)) return;
    run(Object.fromEntries(changes));
  }

  el.replaceChildren(
    head,
    h("p", { class: "muted small" }, `Lineup for ${data.date}, as last read from Yahoo. Locked players' games have started. `
      + "Season $ is what a player has been worth so far, from his season averages only (no projection or player weights): "
      + "linear in total z, with the 120th player at $1 and the top 120 adding up to $2,364 (2,400 minus 36 $1 picks); "
      + "below that it goes under $1 and negative. Players with under 5 games are priced on the same line but don't set it."),
    table(rows, [
      { key: "name", label: "Player", player: true },
      {
        key: "season_price", label: "Season $", cls: "num",
        fmt: (v) => (v < 0 ? `-$${(-v).toFixed(1)}` : `$${v.toFixed(1)}`),
        style: (p) => (p.season_price < 0 ? "color: var(--error)" : ""),
      },
      { key: "slot", label: "Now" },
      {
        key: "new", label: "New slot",
        render: (p) => p.locked
          ? h("span", { class: "muted" }, "locked")
          : h("select", { onchange: (e) => { chosen.set(p.player_id, e.target.value); drawPreview(); } },
              p.options.map((o) => h("option", { value: o, selected: o === p.slot }, o))),
      },
    ]),
    preview,
    h("button", { onclick: apply }, "Apply to Yahoo"),
    status,
  );
  drawPreview();
}
