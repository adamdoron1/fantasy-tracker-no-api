import { get, post } from "../api.js";
import { h, load, message } from "../dom.js";
import { table } from "../table.js";
import { checklist, compareTable } from "./shared.js";

export async function render(el, { leagueId }) {
  const data = await load(el, () => Promise.all([get(`/api/league/${leagueId}/rosters`), get(`/api/league/${leagueId}/free-agents`)]));
  if (!data) return;
  const [rosters, freeAgents] = data;
  const names = Object.keys(rosters.teams).sort();
  let team = rosters.my_team || names[0];
  let drops;
  const adds = [];
  const result = h("div");
  const dropBox = h("div");
  const addList = h("ul", { class: "chips" });

  const teamSelect = h("select", {}, names.map((n) => h("option", { value: n, selected: n === team }, n)));
  function fillDrops() {
    team = teamSelect.value;
    drops = checklist(rosters.teams[team].map((p) => p.name));
    dropBox.replaceChildren(drops.el);
  }
  teamSelect.onchange = fillDrops;
  fillDrops();

  function drawAdds() {
    addList.replaceChildren(
      ...adds.map((name) =>
        h("li", {}, name, h("button", { class: "link", onclick: () => { adds.splice(adds.indexOf(name), 1); drawAdds(); } }, "×")),
      ),
    );
  }
  function add(name) {
    if (name && !adds.includes(name)) adds.push(name);
    drawAdds();
  }

  const input = h("input", { list: "fa-list", placeholder: "Type a free agent…" });
  const datalist = h("datalist", { id: "fa-list" }, freeAgents.map((p) => h("option", { value: p.name })));
  input.onchange = () => {
    add(input.value.trim());
    input.value = "";
  };

  async function analyze() {
    const d = drops.selected();
    if (!d.length && !adds.length) return result.replaceChildren(message("Choose players to drop or add.", "error"));
    const res = await load(result, () => post(`/api/league/${leagueId}/pickup`, { team, drops: d, adds }));
    if (res) result.replaceChildren(compareTable(res, [team]));
  }

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Pickup analyzer")),
    h("div", { class: "two-col" },
      h("div", { class: "card" }, h("label", { class: "field" }, "Team", teamSelect), h("h3", {}, "Drop"), dropBox),
      h("div", { class: "card" }, h("h3", {}, "Add"), input, datalist, addList,
        h("button", { onclick: analyze }, "Analyze pickup"))),
    result,
    h("h3", {}, "Best free agents"),
    h("p", { class: "muted small" }, "Players in the box score data who aren't on any roster in this league, by mean z (the mean of the categories' z-scores). Click a row to add."),
    table(
      freeAgents.slice(0, 100),
      [
        { key: "name", label: "Player", player: true },
        { key: "z", label: "Mean z", fmt: "dec2", cls: "num" },
        { key: "games", label: "GP", fmt: "int", cls: "num" },
        { key: "status", label: "Status" },
      ],
      { onRow: (r) => add(r.name) },
    ),
  );
}
