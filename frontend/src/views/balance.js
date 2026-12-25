// Setting a day's lineups: balanced across positions in roto leagues, just
// filled with players who have a game in head-to-head ones.
import { get, post } from "../api.js";
import { detectExtension, startRefresh } from "../extension.js";
import { h, load, message, paceDiff } from "../dom.js";
import { table } from "../table.js";
import { conditionEditor, conditionsText, explainButton, playerTeams, submitWatcher } from "../watchform.js";

// Kept across re-renders, which happen whenever a Yahoo run finishes.
let chosenDate = null; // a date picked by hand; null = today (New York), whenever the tab renders
let chosenLeague = null; // a league id, or "" for every league
const notes = {}; // league id -> {text, kind}: outcome of the last do-not-roster change

function savedLeague() {
  try {
    return localStorage.getItem("ftna.balanceLeague") ?? "";
  } catch {
    return "";
  }
}

// The NBA day: New York's date (after midnight in Israel it's still the evening's games there).
function today() {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" }).format(new Date());
}

const pct = (v) => `${(100 * v).toFixed(1)}%`;

// quiet: re-plan in place (after a do-not-roster change) without the "Loading…" placeholder, which
// shrinks the page and scrolls it back to the top.
// The opponent's Ease rank (1 = easiest), green for the easy ones, red for the hard.
function easeBadge(r, who, team) {
  if (!r) return null;
  const t = (r.of + 1 - 2 * r.rank) / (r.of - 1);
  const style = `background: ${t < 0 ? `rgba(220, 70, 70, ${(-0.5 * t).toFixed(2)})` : `rgba(40, 170, 90, ${(0.5 * t).toFixed(2)})`}`;
  return h("span", { class: "ease-badge", style, title: `vs ${team}: ${r.rank} of ${r.of} in ease for ${who === "all" ? "all top players" : who} `
    + `(Value ${r.value > 0 ? "+" : ""}${r.value.toFixed(2)})` }, `${who === "all" ? "" : `${who} `}#${r.rank} (${r.value > 0 ? "+" : ""}${r.value.toFixed(2)})`);
}

export async function renderBalance(el, { quiet = false } = {}) {
  // A picked day that has since ended goes back to today: Yahoo has no lineup form for a past day.
  if (chosenDate && chosenDate < today()) chosenDate = null;
  const day = chosenDate || today();
  chosenLeague = chosenLeague ?? savedLeague();
  const status = h("div");
  const url = `/api/balance?date=${day}`;
  const data = quiet
    ? await get(url).catch((e) => (el.replaceChildren(message(e.message, "error")), null))
    : await load(el, () => get(url));
  if (!data) return;
  const scrollY = window.scrollY;

  async function run(lineups, verb) {
    if (!(await detectExtension())) {
      status.replaceChildren(message("The Chrome extension isn't answering; reload it and this page.", "error"));
      return;
    }
    status.replaceChildren(message(`${verb}…`));
    startRefresh({ lineups });
  }

  if (chosenLeague && !data.leagues.some((l) => l.league_id === chosenLeague)) chosenLeague = "";
  const leagues = data.leagues.filter((l) => !chosenLeague || l.league_id === chosenLeague);
  const planned = leagues.filter((l) => l.read);
  const withMoves = planned.filter((l) => l.moves && Object.keys(l.moves).length);

  function readAll() {
    run(leagues.map((l) => ({ league_id: l.league_id, team_id: l.team_id, date: day })), "Reading lineups from Yahoo");
  }

  function applyAll() {
    const lines = withMoves.map((l) => {
      const byId = Object.fromEntries(l.players.map((p) => [p.player_id, p]));
      const moves = Object.entries(l.moves).map(([pid, slot]) => `    ${byId[pid].name}: ${byId[pid].slot} → ${slot}`);
      return `${l.name}\n${moves.join("\n")}`;
    });
    if (!confirm(`Send these lineups to Yahoo for ${day}?\n\n${lines.join("\n\n")}`)) return;
    run(withMoves.map((l) => ({ league_id: l.league_id, team_id: l.team_id, date: day, moves: l.moves })),
      "Sending lineups to Yahoo");
  }

  const dateInput = h("input", { type: "date", value: day, min: today(), onchange: (e) => { chosenDate = e.target.value || null; renderBalance(el); } });
  const leagueSelect = h("select", {
    onchange: (e) => {
      chosenLeague = e.target.value;
      try {
        localStorage.setItem("ftna.balanceLeague", chosenLeague);
      } catch {
        // private window: the choice just won't be remembered
      }
      renderBalance(el);
    },
  },
  h("option", { value: "", selected: !chosenLeague }, "All leagues"),
  data.leagues.map((l) => h("option", { value: l.league_id, selected: l.league_id === chosenLeague },
    l.h2h ? `${l.name} (H2H)` : l.name)));

  el.replaceChildren(
    h("div", { class: "view-head" }, h("h2", {}, "Set lineups"),
      h("div", { class: "controls" }, leagueSelect, dateInput,
        h("button", { class: "secondary", onclick: readAll }, planned.length ? "Re-read from Yahoo" : "Plan from Yahoo"),
        withMoves.length ? h("button", { onclick: applyAll }, `Apply to Yahoo (${withMoves.length} league${withMoves.length > 1 ? "s" : ""})`) : null)),
    h("p", { class: "muted small" },
      "Puts the players with a game in active slots, the higher Punt $ first when slots run out (Actual $ without a punt); everyone else goes to BN. " +
      "Pick a slot in the Plan column to place a player yourself for that day; the rest is planned around him. " +
      "In roto leagues it chooses slots so Played ÷ Max stays even across positions; head-to-head has nothing to balance. " +
      "Locked and IL players stay put. Nothing is sent until you apply and confirm."),
    status,
    ...(planned.length ? planned.map((l) => leagueCard(l, () => renderBalance(el, { quiet: true })))
      : [message(`Click “Plan from Yahoo” to read ${chosenLeague ? "this team" : "your teams"} for this date.`)]),
  );
  if (quiet) window.scrollTo(0, scrollY);
}

const INACTIVE = ["BN", "IL", "IL+", "NA"];
const PUNTABLE = ["p/g", "3/g", "r/g", "a/g", "s/g", "b/g", "to/g", "fg%", "ft%"];
// A roster's value: the positive prices summed, and in brackets the negative ones summed.
function teamValue(players, key) {
  const values = players.map((p) => p[key]).filter((v) => typeof v === "number");
  const plus = values.filter((v) => v > 0).reduce((a, b) => a + b, 0);
  const minus = values.filter((v) => v < 0).reduce((a, b) => a + b, 0);
  return h("span", {}, money(plus), minus ? [" ", h("span", { style: "color: var(--error)" }, `(${money(minus)})`)] : "");
}

const money = (v) => (v === null || v === undefined ? "" : v < 0 ? `-$${(-v).toFixed(1)}` : `$${v.toFixed(1)}`);

const SLOT_ORDER = ["PG", "SG", "G", "SF", "PF", "F", "C", "Util", "BN", "IL", "IL+", "NA"];
const WHEN = { out: "is out", out_or_gtd: "is out / questionable", not_out: "isn't out", not_starting: "isn't starting", starts: "starts", always: "a spot is open" };

// The players in planned-slot order, plus a row for each watcher's change: the watched player where it would
// put him, right after the player it benches (or at the end of that position if the spot is empty).
function planRows(l) {
  const order = (s) => (SLOT_ORDER.includes(s) ? SLOT_ORDER.indexOf(s) : SLOT_ORDER.length);
  const rows = (l.players || []).map((p) => ({ ...p }))
    .sort((a, b) => order(a.planned) - order(b.planned));
  // An "empty" row for each active spot the plan leaves open, at the end of that spot's players.
  for (const s of l.slots || []) {
    if (!ACTIVE_SLOTS.includes(s.slot)) continue;
    const open = (s.count || 0) - rows.filter((r) => r.planned === s.slot).length;
    for (let i = 0; i < open; i += 1) {
      const at = rows.findLastIndex((r) => order(r.planned) <= order(s.slot));
      rows.splice(at + 1, 0, { empty: true, planned: s.slot, name: "" });
    }
  }
  const byId = Object.fromEntries(rows.filter((p) => !p.empty).map((p) => [p.player_id, p]));
  for (const w of [...(l.watchers || [])].sort((a, b) => a.priority - b.priority)) { // ghosts of a spot in priority order
    const p = byId[w.player_id];
    if (!p) continue;
    if (w.slot === "BN" && p.planned === "BN") continue; // a bench-if-not-starting watcher for a player already on BN
    if (w.slot === "ANY" && !INACTIVE.includes(p.planned)) continue; // "into any open spot" for a player the plan already starts
    const any = w.slot === "ANY"; // "any open spot": shown after the last active spot
    const when = conditionsText([w, ...(w.also || [])], (c) => (c.trigger_name === w.player_name ? WHEN[c.trigger] || c.trigger
      : `${c.trigger_name} ${WHEN[c.trigger] || c.trigger}`));
    p.watched = p.watched ? `${p.watched} / ${when}` : when;
    const ghost = { ...p, ghost: true, watch: w, when, planned: any ? "any open spot" : w.slot, watched: null, benchedIf: null };
    const spot = any ? "Util" : w.slot;
    const holder = w.bench_id && byId[w.bench_id];
    if (holder) holder.benchedIf = holder.benchedIf ? `${holder.benchedIf} / ${p.name} ${when}` : `${p.name} ${when}`;
    let at = holder ? rows.indexOf(holder) : rows.findLastIndex((r) => !r.ghost && order(r.planned) <= order(spot));
    while (rows[at + 1]?.ghost && rows[at + 1].planned === ghost.planned) at += 1; // after earlier ghosts of that spot
    rows.splice(at + 1, 0, ghost);
  }
  return rows;
}

const ACTIVE_SLOTS = ["PG", "SG", "G", "SF", "PF", "F", "C", "Util"];
// An empty spot's row shows only "empty" and its position.
const emptyAware = (columns) => columns.map((c) => ({
  ...c,
  render: (p) => (!p.empty ? (c.render ? c.render(p) : p[c.key] ?? "") : c.key === "name" ? "empty" : c.key === "planned" ? p.planned : ""),
  style: c.style && ((p) => (p.empty ? "" : c.style(p))),
}));
const tipoffText = (iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const conditionText = (cs) => conditionsText(cs, (c) => `${c.trigger_name} (${c.trigger_team}) ${WHEN[c.trigger] || c.trigger}`);
const targetText = (slot) => (slot === "ANY" ? "any open spot" : slot === "BN" ? "the bench" : slot);

// The watcher box of the Watchers tab, for one player of this lineup: "one-time" (this day) or "permanent"
// (made again every day his team plays; its conditions must be about his teammates, the backend checks).
// existing: an edit / a look at a watcher already set: a one-time watcher of the day (replaced on save, while it's
// still watching; otherwise shown only), or his permanent watcher's template (saved over it).
async function watcherForm(l, p, kind, close, saved, existing = null) {
  const players = await playerTeams();
  const permanent = kind === "permanent";
  const readOnly = Boolean(existing && !permanent && existing.state !== "watching");
  const out = h("div");
  const movable = l.players.filter((x) => !x.locked || x.player_id === p.player_id);
  const who = h("select", { disabled: Boolean(existing) },
    movable.map((x) => h("option", { value: x.player_id, selected: x.player_id === p.player_id }, `${x.name} (${x.slot})`)));
  // Every starting spot as last read: who holds it now (he goes to the bench), or empty.
  const spots = [...l.players.filter((x) => ACTIVE_SLOTS.includes(x.slot)).map((x) => ({ slot: x.slot, holder: x })),
    ...(l.empty || []).filter((e) => ACTIVE_SLOTS.includes(e)).map((e) => ({ slot: e, holder: null }))]
    .sort((a, b) => ACTIVE_SLOTS.indexOf(a.slot) - ACTIVE_SLOTS.indexOf(b.slot));
  const spot = h("select");
  const fillSpots = () => {
    const me = movable.find((x) => x.player_id === who.value);
    const mine = permanent ? [] : spots.filter((sp) => me?.options.includes(sp.slot) && sp.holder?.player_id !== me.player_id);
    spot.replaceChildren(
      ...(me && (permanent || !ACTIVE_SLOTS.includes(me.slot)) ? [h("option", { value: "ANY" }, "any open spot (benches only players without a game)")] : []),
      ...mine.map((sp) => h("option", { value: spots.indexOf(sp) },
        sp.holder ? `${sp.slot} · ${sp.holder.name} → bench${sp.holder.locked ? " (locked!)" : ""}` : `${sp.slot} · empty`)),
      ...(me && (permanent || me.slot !== "BN") ? [h("option", { value: "BN" }, "the bench (BN)")] : []));
    if (!spot.options.length) spot.append(h("option", { value: "" }, "no starting spot he can play"));
  };
  who.onchange = fillSpots;
  fillSpots();
  if (existing) {
    // Its spot: ANY / BN, or the same spot with the same player to bench (else that spot with whoever holds it now).
    const at = spots.findIndex((sp) => sp.slot === existing.slot && (sp.holder?.player_id || "") === (existing.bench_id || ""));
    const value = ["ANY", "BN"].includes(existing.slot) ? existing.slot
      : String(at >= 0 ? at : spots.findIndex((sp) => sp.slot === existing.slot));
    if ([...spot.options].some((o) => o.value === value)) spot.value = value;
    else spot.prepend(h("option", { value: "", selected: true }, `${existing.slot}${existing.bench_name ? ` · ${existing.bench_name} → bench` : ""} (not open to him now)`));
  }
  const every = h("input", { type: "number", min: 1, step: 1, value: existing?.every_min || 2, class: "narrow" });
  const initial = !existing ? null : permanent ? existing.conditions
    : [{ trigger_name: existing.trigger_name, trigger_team: existing.trigger_team, trigger: existing.trigger }, ...(existing.also || [])];
  const conds = conditionEditor({ leagueId: l.league_id, players, alive: () => out.isConnected, listId: `watch-names-${l.league_id}`,
    first: permanent ? { trigger_team: p.nba_team } : null, initial });

  // The watcher as it would be added for this day (a permanent one: today's), or null with why in `out`.
  function body() {
    const me = movable.find((x) => x.player_id === who.value);
    const values = conds.values();
    if (!values) return out.replaceChildren(message("Name the player of every condition.", "error")) && null;
    if (!spot.value) return out.replaceChildren(message("Pick the spot to put him in.", "error")) && null;
    const sp = spot.value === "ANY" || spot.value === "BN" ? { slot: spot.value, holder: null } : spots[Number(spot.value)];
    const [first, ...more] = values;
    return {
      league_id: l.league_id, team_id: l.team_id, date: l.date, player_id: me.player_id, player_name: me.name,
      nba_team: me.nba_team, player_status: me.status || "", slot: sp.slot,
      bench_id: sp.holder?.player_id || "", bench_name: sp.holder?.name || "", bench_team: sp.holder?.nba_team || "",
      bench_locked: Boolean(sp.holder?.locked), ...first, also: more, every_min: Math.max(1, Number(every.value) || 2),
      ...(permanent ? { permanent: "new" } : {}),
      ...(existing && !permanent ? { replaces: existing.id } : {}),
    };
  }
  const explainBox = h("div");

  async function add() {
    const b = body();
    if (!b) return;
    const me = movable.find((x) => x.player_id === who.value);
    const values = conds.values();
    const every_min = b.every_min;
    if (permanent) {
      try {
        await post(`/api/league/${l.league_id}/permanent-watchers`, { player_id: me.player_id, player_name: me.name,
          nba_team: me.nba_team, slot: spot.value, conditions: values, every_min });
      } catch (e) {
        return out.replaceChildren(message(`Can't make it permanent: ${e.message}`, "error"));
      }
      return saved(`Permanent watcher ${existing ? "changed" : "saved"} for ${me.name}: when ${conditionText(values)}, `
        + `to ${targetText(spot.value)}, every day his team plays (until you untick it).`);
    }
    submitWatcher(b, out, (ok) => {
      if (ok) saved((existing ? `${me.name}'s watcher changed. ` : "") + [...out.childNodes].map((n) => n.textContent).join(" "));
    });
  }
  const verb = existing ? (readOnly ? "" : "Edit ") : "";
  const title = permanent ? `${verb || ""}Permanent watcher · ${l.name}` : `${verb}One-time watcher · ${l.name} · ${l.date}`;

  return h("div", { class: "card emphasis" },
    h("h3", {}, title),
    readOnly ? h("p", { class: "warn small" }, `This watcher is ${existing.state}: it can't be changed any more (see the Watchers tab for `
      + "what it did). Untick one-time to remove it.") : null,
    permanent ? h("p", { class: "muted small" }, `Made again every day ${p.nba_team} plays, until you untick it. Every condition `
      + `has to be about a ${p.nba_team} player (they play exactly when he does), and it can only move him into any open spot `
      + "or to the bench, since who holds a given spot changes from day to day.") : null,
    conds.el,
    h("div", { class: "controls" }, "move ", who, " into ", spot),
    h("div", { class: "controls" }, h("label", { class: "inline" }, "checking every ", every, " minutes")),
    h("div", { class: "controls" },
      readOnly ? null : h("button", { onclick: add }, permanent ? (existing ? "Save changes" : "Save permanent watcher")
        : existing ? "Save changes" : "Add watcher"),
      h("button", { class: "secondary", onclick: close }, readOnly ? "Close" : "Cancel"), explainButton(body, explainBox)),
    explainBox,
    out);
}

function leagueCard(l, redraw) {
  // The custom watcher box, opened by ticking one of a player's watcher boxes.
  const formBox = h("div");
  let openBox = null;
  function closeForm() {
    if (openBox) openBox.checked = false;
    openBox = null;
    formBox.replaceChildren();
  }
  // box: the checkbox ticked to open it (unticked again on Cancel), or null for an edit.
  async function openForm(p, kind, box, existing = null) {
    closeForm();
    openBox = box;
    formBox.replaceChildren(await watcherForm(l, p, kind, closeForm, (text) => {
      openBox = null;
      notes[l.league_id] = { text, kind: "ok-text" };
      redraw();
    }, existing));
    formBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  // One-time watchers set in the watcher box (an "any open spot" pick from the Plan column is its own).
  const once = (p) => (l.watchers || []).filter((w) => w.player_id === p.player_id && !w.auto && !w.permanent && w.trigger !== "always");
  const anySpot = (p) => (l.watchers || []).some((w) => w.player_id === p.player_id && w.trigger === "always" && w.state === "watching");
  const perm = (p) => (l.permanent || []).find((t) => t.player_id === p.player_id);
  async function untick(p, kind, box) {
    try {
      if (kind === "permanent") {
        await post(`/api/league/${l.league_id}/permanent-watchers/${p.player_id}/remove`);
        notes[l.league_id] = { text: `Permanent watcher for ${p.name} removed.`, kind: "ok-text" };
      } else {
        const ws = once(p);
        if (!confirm(`Remove ${p.name}'s watcher${ws.length > 1 ? "s" : ""} for ${l.date}?\n\n`
          + ws.map((w) => `When ${conditionText([w, ...(w.also || [])])} → ${targetText(w.slot)}`).join("\n"))) {
          box.checked = true;
          return;
        }
        for (const w of ws) await post(`/api/watchers/${w.id}/remove`);
        notes[l.league_id] = { text: `${p.name}'s watcher for ${l.date} removed.`, kind: "ok-text" };
      }
    } catch (e) {
      box.checked = true;
      notes[l.league_id] = { text: `Couldn't remove the watcher: ${e.message}`, kind: "error" };
    }
    redraw();
  }
  // The watchers moving a player in, best priority first: who wins when they compete for the same spots.
  const movingIn = (l.watchers || []).filter((w) => w.slot !== "BN").sort((a, b) => a.priority - b.priority);
  async function reorder(w, step) {
    try {
      await post(`/api/watchers/${w.id}/reorder`, { step, among: movingIn.map((o) => o.id) });
    } catch (e) {
      notes[l.league_id] = { text: `Couldn't change the priority: ${e.message}`, kind: "error" };
    }
    redraw();
  }
  function priorityCell(w) {
    if (!w || w.slot === "BN" || movingIn.length < 2) return "";
    const i = movingIn.indexOf(w);
    const arrow = (step, text, title, off) => h("button", { class: "secondary tiny", title, disabled: off,
      onclick: () => reorder(w, step) }, text);
    return h("span", { class: "nowrap", title: "When these watchers compete for the same spots, the lower number wins: "
      + "spots left over in the plan are kept for them in this order, and one that fits nowhere else benches a lower one's player" },
      `priority ${i + 1} `, arrow(-1, "↑", "Higher priority", i === 0), " ", arrow(1, "↓", "Lower priority", i === movingIn.length - 1));
  }
  function customCell(p) {
    if (p.ghost) return priorityCell(p.watch);
    const ws = once(p);
    const t = perm(p);
    // Why there can't be a one-time watcher now (the box shows, disabled, with this as its tooltip).
    const noOnce = ws.length ? "" : l.date < today() ? `${l.date} is over (New York time)` : p.locked ? "His game has started"
      : !p.playing ? `No game on ${l.date}` : "";
    const box = (kind, checked, title, label, disabled = false) => {
      const el = h("input", { type: "checkbox", checked, disabled, onchange: (e) => (e.target.checked ? openForm(p, kind, e.target) : untick(p, kind, e.target)) });
      return h("label", { class: `nowrap${disabled ? " muted" : ""}`, title }, el, ` ${label}`);
    };
    // See / change a watcher already set: one button per one-time watcher, one for the permanent one.
    const editButton = (kind, w, n) => h("button", { class: "link small", title: "See this watcher and change it",
      onclick: () => openForm(p, kind, null, w) }, kind === "once" && w.state !== "watching" ? `view${n}` : `edit${n}`);
    return h("span", {},
      box("once", ws.length > 0, ws.length ? ws.map((w) => `When ${conditionText([w, ...(w.also || [])])} → ${targetText(w.slot)}`).join("\n")
        + "\nUntick to remove" : noOnce || `A watcher for ${l.date} only`, "one-time", Boolean(noOnce)),
      ...ws.map((w, i) => [" ", editButton("once", w, ws.length > 1 ? ` ${i + 1}` : "")]),
      " ",
      box("permanent", Boolean(t), t ? `Every day ${t.nba_team} plays: when ${conditionText(t.conditions)} → ${targetText(t.slot)}\nUntick to stop it`
        : "A watcher made again every day his team plays (conditions on his teammates only)", "permanent"),
      ...(t ? [" ", editButton("permanent", t, "")] : []));
  }
  // Saves at once and re-plans from the last read; Yahoo isn't contacted.
  async function setDoNotRoster(p, on, box) {
    try {
      await post(`/api/league/${l.league_id}/do-not-roster`, { player_id: p.player_id, name: p.name, on });
    } catch (e) {
      box.checked = !on;
      notes[l.league_id] = { text: `Couldn't save the do-not-roster change for ${p.name}: ${e.message}. ` +
        "If the backend was started before this feature, restart it.", kind: "error" };
      redraw();
      return;
    }
    notes[l.league_id] = {
      text: on ? `Saved: ${p.name} now stays on BN in this league. Plan updated.`
        : `Saved: ${p.name} is back in the plan. Plan updated.`,
      kind: "ok-text",
    };
    redraw();
  }
  // My team's punt in this league: saved at once, then the punt prices are recomputed.
  async function setPunt(c, on, box) {
    const punts = new Set(l.punts || []);
    if (on) punts.add(c);
    else punts.delete(c);
    try {
      await post(`/api/league/${l.league_id}/punts`, { categories: PUNTABLE.filter((x) => punts.has(x)) });
    } catch (e) {
      box.checked = !on;
      notes[l.league_id] = { text: `Couldn't save the punt: ${e.message}`, kind: "error" };
      redraw();
      return;
    }
    notes[l.league_id] = null;
    redraw();
  }
  const puntBox = l.players ? h("p", { class: "small controls" }, "Punt: ",
    PUNTABLE.map((c) => h("label", { class: "nowrap" },
      h("input", { type: "checkbox", checked: (l.punts || []).includes(c), onchange: (e) => setPunt(c, e.target.checked, e.target) }),
      ` ${c} `))) : null;
  const punting = (l.punts || []).length > 0;
  // A slot picked by hand for this day ("" = back to the plan): saved at once, then re-planned around it.
  async function setPin(p, slot, select) {
    try {
      await post(`/api/league/${l.league_id}/lineup-override`, { date: l.date, player_id: p.player_id, slot: slot || null });
    } catch (e) {
      select.value = select.dataset.current;
      notes[l.league_id] = { text: `Couldn't save the slot for ${p.name}: ${e.message}`, kind: "error" };
      redraw();
      return;
    }
    notes[l.league_id] = { text: slot === "ANY" ? `${p.name} goes into any spot that opens on ${l.date} (checked every 3 minutes `
      + "until his game). With other such players, the priority (↑↓ on the green rows) decides who gets it first."
      : slot ? `${p.name} kept in ${slot} on ${l.date}; the others are planned around him.`
        : `${p.name} is planned again.`, kind: "ok-text" };
    redraw();
  }
  function planCell(p) {
    const text = p.benchedIf ? h("span", {}, p.planned, h("span", { class: "cell-note" }, `BN if ${p.benchedIf}`)) : p.planned;
    if (p.ghost || p.locked || !p.options?.length) return text;
    const slots = SLOT_ORDER.filter((s) => p.options.includes(s));
    const any = anySpot(p);
    const current = any ? "ANY" : p.pin || "";
    const select = h("select", { class: "pin-select", title: "Pick his slot for this day yourself (the plan fills the rest around it), "
      + "or \"any open spot\": a watcher puts him in as soon as a spot is free",
    onchange: (e) => setPin(p, e.target.value, e.target) },
    h("option", { value: "", selected: !current }, current ? "auto" : `${p.planned} (auto)`),
    p.playing && l.date >= today() ? h("option", { value: "ANY", selected: any }, "any open spot ⏳") : null,
    slots.map((s) => h("option", { value: s, selected: p.pin === s }, `${s} 📌`)));
    select.dataset.current = current;
    return p.benchedIf ? h("span", {}, select, h("span", { class: "cell-note" }, `BN if ${p.benchedIf}`)) : select;
  }
  const rankedBy = { punt: `Punt $ (${(l.punts || []).join(", ")})`, actual: "Actual $", z: "total z (no prices yet)" }[l.ranked_by];
  // Roster if starting: benched in the plan; a watcher moves him in once he's in a verified starting lineup.
  async function setRosterIfStarting(p, on, box) {
    try {
      await post(`/api/league/${l.league_id}/roster-if-starting`, { player_id: p.player_id, name: p.name, on });
    } catch (e) {
      box.checked = !on;
      notes[l.league_id] = { text: `Couldn't save roster-if-starting for ${p.name}: ${e.message}`, kind: "error" };
      redraw();
      return;
    }
    notes[l.league_id] = {
      text: on ? `Saved: ${p.name} stays on BN unless he's in a verified starting lineup; a watcher moves him in then.`
        : `Saved: ${p.name} is planned like anyone else again.`,
      kind: "ok-text",
    };
    redraw();
  }
  const note = notes[l.league_id];
  const rows = planRows(l);
  const stuck = (l.players || []).filter((p) => p.dnr && !INACTIVE.includes(p.planned));
  const result = l.result && l.result.state !== "read"
    ? h("p", { class: l.result.state === "failed" ? "error" : "ok-text" }, l.result.message) : null;
  const moveCount = Object.keys(l.moves || {}).length;
  // Games played so far (all positions) against the league's desired games by now (roto only).
  const pace = l.pace && l.slots ? { played: l.slots.reduce((t, s) => t + (s.played || 0), 0) } : null;
  const slotRows = (l.slots || []).map((s) => ({
    ...s,
    before: s.max ? s.played / s.max : 0,
    after: s.max ? (s.played + s.today) / s.max : 0,
  }));
  return h("div", { class: "card" },
    h("div", { class: "view-head" }, h("h3", {}, `${l.name}${l.h2h ? " (H2H)" : ""} · ${l.team_name || ""}`),
      h("span", { class: "muted small" }, moveCount ? `${moveCount} move(s)` : "no changes needed")),
    l.warnings.length ? h("p", { class: "error small" }, l.warnings.join(" · ")) : null,
    pace ? h("p", { class: "pace", title: `Desired: ${(100 * l.pace.share).toFixed(1)}% of the NBA's games from ${l.pace.start} `
      + `to ${l.pace.end} are played, x the league's ${l.pace.cap} games. Played: the Maximum Games table's total.` },
      "Games played ", h("strong", {}, String(pace.played)), " ", paceDiff(pace.played - l.pace.desired),
      h("span", { class: "muted" }, ` · desired by now ${l.pace.desired.toFixed(1)} of ${l.pace.cap}`)) : null,
    note ? h("p", { class: `${note.kind} small` }, note.text) : null,
    l.benched && l.benched.length ? h("p", { class: "small" }, `Benched with a game (no slot left): ${l.benched.join(", ")}`) : null,
    stuck.length
      ? h("p", { class: "error small" }, `Do not roster, but locked in an active slot: ${stuck.map((p) => `${p.name} (${p.planned})`).join(", ")}`)
      : null,
    l.idle_active && l.idle_active.length
      ? h("p", { class: "small" }, `No game but planned in an active slot: ${l.idle_active.join(", ")}`)
      : null,
    result,
    l.slots && l.h2h ? table(slotRows, [
      { key: "slot", label: "Pos", render: (s) => (s.count > 1 ? `${s.slot} ×${s.count}` : s.slot) },
      { key: "today", label: "Players with a game", cls: "num", render: (s) => `${s.today} / ${s.count}` },
    ]) : null,
    l.slots && !l.h2h ? table(slotRows, [
      { key: "slot", label: "Pos", render: (s) => (s.count > 1 ? `${s.slot} ×${s.count}` : s.slot) },
      { key: "played", label: "Played", fmt: "int", cls: "num" },
      { key: "max", label: "Max", fmt: "int", cls: "num" },
      { key: "today", label: "Today", cls: "num", render: (s) => (s.today ? `+${s.today}` : "") },
      { key: "before", label: "Used", fmt: pct, cls: "num" },
      { key: "after", label: "After today", fmt: pct, cls: "num strong" },
    ]) : null,
    puntBox,
    rankedBy ? h("p", { class: "small muted" }, `When more players have a game than there are spots, the plan starts the higher ${rankedBy}.`) : null,
    l.watchers?.length ? h("p", { class: "small muted" }, "A player with a watcher shows in ",
      h("span", { class: "error" }, "red"), " where he stays if its condition doesn't happen, and in ",
      h("span", { class: "ok-text" }, "green"), " where it would put him (after the player it benches).") : null,
    l.players ? table(rows, emptyAware([
      {
        key: "dnr", label: "Do not roster",
        render: (p) => (p.ghost ? "" : h("input", { type: "checkbox", checked: p.dnr, title: "Always keep him on BN in this league",
          onchange: (e) => setDoNotRoster(p, e.target.checked, e.target) })),
      },
      {
        key: "ris", label: "Roster if starting",
        render: (p) => (p.ghost ? "" : h("input", { type: "checkbox", checked: p.ris,
          title: "Keep him on BN unless he's in a verified starting lineup (BasketballMonster); then a watcher puts him in. Saved for every day.",
          onchange: (e) => setRosterIfStarting(p, e.target.checked, e.target) })),
      },
      { key: "custom", label: "Custom watcher", render: customCell,
        title: "Tick to open a watcher box for him: one-time (this day) or permanent (every day his team plays, until unticked)" },
      { key: "name", label: "Player", player: true,
        render: (p) => { // the condition on its own line under the name, wrapping instead of widening the table
          const note = p.ghost ? `if ${p.when}` : p.dnr ? "do not roster" : p.watched ? `unless ${p.watched}` : "";
          return note ? h("span", {}, p.name, h("span", { class: "cell-note" }, note)) : p.name;
        } },
      { key: "opponent", label: "Game", render: (p) => h("span", {}, p.opponent || (p.playing ? "yes" : ""),
          // Planned like anyone with a game (Out players sometimes play); the mark is only shown.
          p.out ? h("span", { class: "status-out", title: "Yahoo's status: planned anyway, since he has a game. Bench him with a watcher or by hand." },
            ` ${p.status}`) : null,
          p.tipoff ? h("span", { class: "muted", title: "Tip-off, your time" }, ` ${tipoffText(p.tipoff)}`) : null,
          p.ease ? h("span", { class: "nowrap ease-line" }, easeBadge(p.ease.all, "all", p.ease.team),
            p.ease.pos ? easeBadge(p.ease.by_pos, p.ease.pos, p.ease.team) : null) : null),
        title: "Ease tab's full-season rank of the opponent (1 = easiest to put up stats against, of 30): for all top players, then for his positions" },
      { key: "z", label: "Mean z", cls: "num", title: "The mean of his categories' z-scores", render: (p) => (p.z === null ? "no stats" : p.z.toFixed(2)) },
      { key: "price", label: "Actual $", cls: "num", render: (p) => money(p.price),
        title: "What he has been worth so far: season stats only, no projection or player weights. Past the top 120 it keeps going under $1 and negative.",
        style: (p) => (p.price < 0 ? "color: var(--error)" : "") },
      ...(punting ? [{ key: "punt_price", label: `Punt $ (${l.punts.join(", ")})`, cls: "num strong", render: (p) => money(p.punt_price),
        style: (p) => (p.punt_price < 0 ? "color: var(--error)" : "") }] : []),
      { key: "slot", label: "Now", render: (p) => (p.locked ? `${p.slot} 🔒` : p.slot) },
      { key: "planned", label: "Plan", cls: "strong", style: (p) => (!p.ghost && p.planned !== p.slot ? "background: var(--mine)" : ""),
        title: "Pick a slot to keep him there on this day (📌); auto = the plan decides", render: planCell },
    ]), { cls: "plan-table", rowClass: (p) => (p.empty ? "plan-empty" : p.ghost ? "if-true" : `${ACTIVE_SLOTS.includes(p.planned) ? "plan-active" : ""}${p.watched ? " if-false" : ""}`), footer: l.players ? {
      name: "Team total",
      price: teamValue(l.players, "price"),
      ...(punting ? { punt_price: teamValue(l.players, "punt_price") } : {}),
    } : null }) : null,
    formBox,
  );
}
