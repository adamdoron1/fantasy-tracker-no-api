// Players whose season so far isn't a fair guide, each with his own projection weight.
// Used in every league for projections, trades, matchups and lineups; Pricing only on request.
import { get, post } from "../api.js";
import { h, load, message } from "../dom.js";
import { table } from "../table.js";

const pct = (v) => `${Math.round(100 * v)}%`;

export async function render(el) {
  const data = await load(el, () => get("/api/player-weights"));
  if (!data) return;
  const status = h("div");

  async function save(call) {
    try {
      await call();
      render(el);
    } catch (e) {
      status.replaceChildren(message(e.message, "error"));
    }
  }

  const listId = "player-weight-names";
  const name = h("input", { list: listId, placeholder: "Player", autocomplete: "off" });
  const weight = h("input", { type: "number", min: 0, step: 1, value: 40, class: "narrow" });
  const note = h("input", { placeholder: "Why (optional)" });
  const add = () => {
    if (!name.value.trim()) return status.replaceChildren(message("Choose a player.", "error"));
    save(() => post("/api/player-weights", { name: name.value, weight: Math.max(0, Number(weight.value) || 0), note: note.value }));
  };

  const rows = data.players.map((p) => {
    const w = h("input", { type: "number", min: 0, step: 1, value: p.weight, class: "narrow" });
    const n = h("input", { value: p.note || "" });
    const update = () => save(() => post("/api/player-weights", { name: p.name, weight: Math.max(0, Number(w.value) || 0), note: n.value }));
    w.onkeydown = n.onkeydown = (e) => e.key === "Enter" && update();
    return { ...p, w, n, update };
  });

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Player weights")),
    h("p", { class: "muted small" },
      `A player's per-game numbers blend his projection with his season so far, the projection counting as W games `
      + `(now ${data.default_weight}, set on the NBA data tab). Here you give a player whose season isn't a fair guide `
      + `(injury, role change, a hot or cold start) his own W: higher trusts the projection more, 0 uses only his season. `
      + `It applies in every league to projections, trades, matchups and lineups, overriding those tabs' W boxes for this `
      + `player. Pricing ignores it unless you tick "Use player weights" there.`),
    h("div", { class: "controls" },
      name, h("datalist", { id: listId }, data.names.map((n) => h("option", { value: n }))),
      h("label", { class: "inline" }, "Projection counts as ", weight, " games"),
      note,
      h("button", { onclick: add }, "Add")),
    status,
    rows.length
      ? table(rows, [
        { key: "name", label: "Player", player: true },
        { key: "season_games", label: "GP", fmt: "int", cls: "num" },
        { key: "weight", label: "Own W", render: (r) => r.w },
        { key: "projection_share", label: "From projection", fmt: pct, cls: "num strong" },
        { key: "default_share", label: "With default W", fmt: pct, cls: "num" },
        { key: "note", label: "Why", render: (r) => r.n },
        { key: "actions", label: "", render: (r) => h("span", {},
          h("button", { class: "secondary", onclick: r.update }, "Save"), " ",
          h("button", { class: "secondary", onclick: () => save(() => post("/api/player-weights/remove", { name: r.name })) }, "Remove")) },
      ])
      : message("No players yet. Add one above."),
  );
}
