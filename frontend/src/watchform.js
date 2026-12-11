// The parts of the watcher form shared by the Watchers tab and Set lineups: the condition rows
// ("When X (team) is …" + "and …") and adding a watcher (checked first; clashes ask which one wins).
import { get, post } from "./api.js";
import { h, message } from "./dom.js";

export const TRIGGERS = [
  ["out", "Out on Yahoo (O, INJ, SUSP, NA)"],
  ["out_or_gtd", "Out or questionable on Yahoo (Q, D, GTD, DTD)"],
  ["not_out", "not out on Yahoo (healthy, Q, D, GTD, DTD)"],
  ["not_starting", "not in the verified starting lineup (BasketballMonster)"],
  ["starts", "in the verified starting lineup (BasketballMonster)"],
];
export const MAX_CONDITIONS = 5;

// Conditions as text: [first, ...more] (each of more joined to the one before by its `join`, "and" binding
// tighter), each written by `one`; groups in brackets when there's an "or".
export function conditionsText(conds, one) {
  const groups = [];
  conds.forEach((c, i) => (i === 0 || c.join === "or" ? groups.push([c]) : groups.at(-1).push(c)));
  return groups.map((g) => (groups.length > 1 && g.length > 1 ? `(${g.map(one).join(" and ")})` : g.map(one).join(" and "))).join(" or ");
}

// The ⓘ: what the watcher does in each case, as the backend explains it (`scenarios`). Toggles `box`.
export function scenarioList(scenarios) {
  return h("ul", { class: "small scenarios" }, scenarios.map((x) => h("li", {}, x)));
}

// ⓘ for a watcher not added yet: body() gives the watcher as it would be added (or null after writing why to box).
export function explainButton(body, box) {
  return h("button", { class: "link", title: "What this watcher would do in each case", onclick: async () => {
    if (box.childNodes.length) return box.replaceChildren();
    const b = body();
    if (!b) return;
    try {
      const c = await post("/api/watchers/check", b);
      box.replaceChildren(h("div", { class: "card" }, h("strong", {}, "What it would do"), scenarioList(c.scenarios),
        c.errors.length ? h("p", { class: "error small" }, `As it stands it can't be added: ${c.errors.join("; ")}.`) : null));
    } catch (e) {
      box.replaceChildren(message(e.message, "error"));
    }
  } }, "ⓘ");
}

const fold = (s) => s.trim().normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

let namesPromise = null;
// Every NBA player's current team, for the name list and filling in the team: {names, teamOf, teams}.
export function playerTeams() {
  namesPromise ??= get("/api/watch/player-teams").catch(() => ({})).then((byName) => {
    const names = Object.keys(byName);
    return {
      names,
      teamOf: Object.fromEntries(names.map((n) => [fold(n), byName[n]])),
      teams: [...new Set(Object.values(byName))].sort(),
    };
  });
  return namesPromise;
}

// The condition rows. `alive()`: whether the page is still shown (the "Check now" lookup polls until then).
// first: optional {trigger_name, trigger_team, trigger} to start with; initial: every condition to start with
// (an edit: [first, ...also]). Returns {el, values()}; values() gives [{trigger_name, trigger_team, trigger}],
// or null if a name is missing.
export function conditionEditor({ leagueId, players, alive, first = null, initial = null, listId = "watch-names" }) {
  const conds = [];
  const box = h("div");
  const more = h("button", { class: "secondary tiny", title: "The watcher acts only once every condition holds",
    onclick: () => addRow() }, "+ and…");

  // Looks the condition's player up once (Yahoo or BasketballMonster, by its kind), without a watcher.
  async function testLookup(c) {
    const name = c.name.value.trim();
    if (!name) return (c.out.textContent = "Name the player first.");
    if (!c.team.value) return (c.out.textContent = "Pick his NBA team.");
    c.out.textContent = ["starts", "not_starting"].includes(c.kind.value)
      ? "Reading BasketballMonster's lineups…" : "Asking the extension to look him up on Yahoo (up to 30 s)…";
    let id;
    try {
      ({ id } = await post("/api/watch/test", { league_id: leagueId, name, nba_team: c.team.value, trigger: c.kind.value }));
    } catch (e) {
      return (c.out.textContent = e.message);
    }
    const poll = async () => {
      const r = await get(`/api/watch/test/${id}`).catch(() => null);
      if (r?.result) c.out.textContent = r.result;
      else if (alive()) setTimeout(poll, 3000);
    };
    poll();
  }

  function addRow(start = null) {
    const isFirst = !conds.length;
    const name = h("input", { list: listId, placeholder: "Any NBA player", autocomplete: "off", value: start?.trigger_name || "" });
    const team = h("select", {}, h("option", { value: "" }, "his team…"), players.teams.map((t) => h("option", { value: t }, t)));
    // Fill in his team from the box scores / Yahoo rosters; it can be changed (e.g. right after a trade).
    name.oninput = () => {
      const t = players.teamOf[fold(name.value)];
      if (t) team.value = t;
    };
    if (start?.trigger_team) {
      if (![...team.options].some((o) => o.value === start.trigger_team)) team.append(h("option", { value: start.trigger_team }, start.trigger_team));
      team.value = start.trigger_team;
    }
    const kind = h("select", {}, TRIGGERS.map(([v, l]) => h("option", { value: v }, l)));
    if (start?.trigger) kind.value = start.trigger;
    // How it joins the condition before it: "and" binds tighter (A and B or C = (A and B) or C).
    const join = isFirst ? null : h("select", { title: "\"and\" binds tighter: A and B or C means (A and B) or C" },
      h("option", { value: "and" }, "and"), h("option", { value: "or" }, "or"));
    if (join && start?.join) join.value = start.join;
    const c = { name, team, kind, join, out: h("span", { class: "small" }) };
    const remove = isFirst ? null : h("button", { class: "secondary tiny", title: "Remove this condition", onclick: () => {
      conds.splice(conds.indexOf(c), 1);
      c.el.remove();
      more.disabled = false;
    } }, "×");
    c.el = h("div", { class: "controls" }, isFirst ? "When " : join, " ", name, " (", team, ") is ", kind,
      h("button", { class: "secondary tiny", onclick: () => testLookup(c), title: "Look him up once, without a watcher" }, "Check now"),
      remove, c.out);
    conds.push(c);
    box.append(c.el);
    more.disabled = conds.length >= MAX_CONDITIONS;
  }
  (initial?.length ? initial : [first]).forEach((c) => addRow(c));

  return {
    el: h("div", {},
      h("datalist", { id: listId }, players.names.map((n) => h("option", { value: n }))),
      box,
      h("div", { class: "controls" }, more, h("span", { class: "muted small" }, "add a condition, joined by \"and\" (both must hold) "
        + "or \"or\" (either is enough); \"and\" binds tighter: A and B or C = (A and B) or C"))),
    values: () => (conds.some((c) => !c.name.value.trim()) ? null
      : conds.map((c) => ({ trigger_name: c.name.value.trim(), trigger_team: c.team.value, trigger: c.kind.value,
        ...(c.join ? { join: c.join.value } : {}) }))),
  };
}

// Checked first: problems that make it impossible block it, warnings are shown, and if it clashes
// with other watchers of this lineup you choose which one wins. Messages go to `out`; done(added) after.
export async function submitWatcher(body, out, done = () => {}) {
  const save = async (place) => {
    try {
      const res = await post("/api/watchers", { ...body, place });
      out.replaceChildren(message("Watcher added.", "ok"), ...res.warnings.map((w) => message(`Note: ${w}.`, "warn")));
      done(true);
    } catch (e) {
      out.replaceChildren(message(e.message, "error"));
      done(false);
    }
  };
  let c;
  try {
    c = await post("/api/watchers/check", body);
  } catch (e) {
    out.replaceChildren(message(e.message, "error"));
    return done(false);
  }
  if (c.errors.length) {
    out.replaceChildren(message("Can't add this watcher:", "error"), h("ul", {}, c.errors.map((e) => h("li", { class: "error" }, e))));
    return done(false);
  }
  if (!c.conflicts.length) return save(null);
  out.replaceChildren(h("div", { class: "card" },
    h("p", { class: "warn" }, "This watcher clashes with other watchers of this lineup; if both conditions happen, only one can be done:"),
    h("ul", {}, c.conflicts.map((x) => h("li", {}, x.text))),
    c.warnings.length ? h("ul", {}, c.warnings.map((w) => h("li", { class: "warn" }, w))) : null,
    h("div", { class: "controls" },
      h("button", { onclick: () => save("first") }, "Add it: this one wins"),
      h("button", { class: "secondary", onclick: () => save("last") }, "Add it: the others win"),
      h("button", { class: "secondary", onclick: () => { out.replaceChildren(); done(false); } }, "Cancel")),
    h("p", { class: "muted small" }, "Whichever wins also replaces the other's player if the other happened first. "
      + "You can change the order later with the arrows in the list.")));
}
