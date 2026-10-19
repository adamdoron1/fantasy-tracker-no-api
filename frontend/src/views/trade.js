import { get, post } from "../api.js";
import { h, load, message } from "../dom.js";
import { checklist, compareTable } from "./shared.js";

export async function render(el, { leagueId }) {
  const data = await load(el, () => get(`/api/league/${leagueId}/rosters`));
  if (!data) return;
  const names = Object.keys(data.teams).sort();
  const result = h("div");
  const sides = [data.my_team || names[0], names.find((n) => n !== data.my_team) || names[1]];
  const pickers = [];

  function side(i) {
    const box = h("div", { class: "card" });
    const select = h("select", {}, names.map((n) => h("option", { value: n, selected: n === sides[i] }, n)));
    function fill() {
      sides[i] = select.value;
      pickers[i] = checklist(data.teams[select.value].map((p) => p.name));
      box.replaceChildren(h("label", { class: "field" }, i === 0 ? "Team A gives" : "Team B gives", select), pickers[i].el);
    }
    select.onchange = fill;
    fill();
    return box;
  }

  async function analyze() {
    const [aGives, bGives] = [pickers[0].selected(), pickers[1].selected()];
    if (sides[0] === sides[1]) return result.replaceChildren(message("Pick two different teams.", "error"));
    if (!aGives.length && !bGives.length) return result.replaceChildren(message("Tick the players each side gives.", "error"));
    const res = await load(result, () =>
      post(`/api/league/${leagueId}/trade`, { team_a: sides[0], team_b: sides[1], a_gives: aGives, b_gives: bGives }),
    );
    if (res) {
      result.replaceChildren(
        h("p", { class: "muted small" }, "Projected roto points before and after the trade; category columns show the change."),
        compareTable(res, sides),
      );
    }
  }

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Trade analyzer")),
    h("div", { class: "two-col" }, side(0), side(1)),
    h("button", { onclick: analyze }, "Analyze trade"),
    result,
  );
}
