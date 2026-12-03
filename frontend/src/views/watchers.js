// Lineup watchers: "when player B is ruled out on Yahoo (and C is ...), move my player A into a slot", unattended.
import { get, post } from "../api.js";
import { detectExtension, startRefresh } from "../extension.js";
import { h, load, message } from "../dom.js";
import { table } from "../table.js";

const STATES = {
  watching: "Watching",
  triggered: "Triggered: waiting for the extension",
  sending: "Sending to Yahoo",
  done: "Done",
  failed: "Failed",
  skipped: "Skipped (a higher-priority watcher won)",
  expired: "Ended: game started",
};
const TRIGGERS = [
  ["out", "Out on Yahoo (O, INJ, SUSP, NA)"],
  ["out_or_gtd", "Out or questionable on Yahoo (Q, D, GTD, DTD)"],
  ["not_starting", "not in the verified starting lineup (BasketballMonster)"],
  ["starts", "in the verified starting lineup (BasketballMonster)"],
];
const WHEN = { out: "is out", out_or_gtd: "is out / questionable", not_starting: "isn't starting (verified)", starts: "is starting (verified)" };
const MAX_CONDITIONS = 5;
const FINAL = new Set(["done", "failed", "skipped", "expired"]); // ended: in the archive, removed 24 h later
const ARCHIVE_H = 24;
// A watcher's conditions: its own trigger fields, then "also" (all must hold).
const conditionsOf = (w) => [w, ...(w.also || [])];
const whenText = (c) => `${c.trigger_name} (${c.trigger_team || "?"}) ${WHEN[c.trigger] || c.trigger}`;

const todayET = () => new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" }).format(new Date());

let timer = null;

export async function render(el, { leagueId, league }) {
  clearTimeout(timer);
  const loaded = await load(el, () => Promise.all([
    get(`/api/league/${leagueId}/lineup`),
    get("/api/watchers"),
    get("/api/watch/player-teams").catch(() => ({})),
    get("/api/leagues").catch(() => []),
  ]));
  if (!loaded) return;
  const [lineup, list, playerTeams, leagues] = loaded;
  const names = Object.keys(playerTeams);
  const teamOf = Object.fromEntries(names.map((n) => [n.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase(), playerTeams[n]]));
  const NBA_TEAMS = [...new Set(Object.values(playerTeams))].sort();
  const leagueName = Object.fromEntries(leagues.map((l) => [l.id, l.name]));
  const status = h("div");
  const listBox = h("div");
  // Collapsed by default; one element kept across the 15 s redraws so an opened archive stays open.
  const archiveTitle = h("h3", {});
  const archiveBody = h("div");
  const archiveBox = h("details", { class: "watch-archive", hidden: true }, h("summary", {}, archiveTitle), archiveBody);
  const abBox = h("div");

  const intro2 = h("p", { class: "muted small" },
    "Starting-lineup conditions read BasketballMonster's lineups page (no Yahoo needed for the check). They act only "
    + "once that team's lineup there is verified, which teams announce about 30 minutes before tip-off; a projected "
    + "lineup never triggers anything. Pick \"the bench\" as the spot to bench your player instead. A watcher acts only "
    + "until the first of the two games starts (your player's, or the benched player's, who is locked once his starts). "
    + "Watchers of the same lineup that would fill the same spot, or move the same player elsewhere, get a priority: "
    + "the higher one wins and the other is skipped. With \"+ and…\" a watcher gets more conditions: it acts only once "
    + "the latest check of every one of them holds (one that stops holding, e.g. back to healthy, has to hold again).");
  const intro = h("p", { class: "muted small" },
    "A watcher looks a player up on Yahoo every few minutes (the league's Players page for his NBA team, so he "
    + "doesn't have to be on any roster). As soon as Yahoo shows him with the chosen status, it moves your player "
    + "into the spot you chose, benching the player in it (none if it's empty), with no confirmation. If that spot "
    + "has been filled since, or you chose \"any open spot\", it fits him in: an empty spot he can play, moving players "
    + "with a game between spots if that makes room, or benching a player without a game today; never one who plays. "
    + "If there's no such spot yet, nothing is sent: it keeps watching and tries again at its next check, until its game starts. "
    + "Several \"any open spot\" watchers keep room for each other where possible, else the higher priority goes first. "
    + "It stops when your player's game starts. It needs the "
    + "backend running and Chrome open with the extension; the computer must stay awake.");

  // Reads today's lineup from Yahoo; the page redraws when the extension is done.
  async function readYahoo() {
    if (!(await detectExtension())) return status.replaceChildren(message("The Chrome extension isn't answering.", "error"));
    status.replaceChildren(message("Reading your lineup from Yahoo…"));
    startRefresh({ lineup: { league_id: leagueId, team_id: lineup.team_id, moves: {} } });
  }

  // Every starting spot, in Yahoo's position order: who holds it now, or empty.
  const ORDER = ["PG", "SG", "G", "SF", "PF", "F", "C", "Util"];
  const ACTIVE_SLOTS = new Set(ORDER);
  const spots = lineup.players ? [
    ...lineup.players.filter((p) => ORDER.includes(p.slot)).map((p) => ({ slot: p.slot, holder: p })),
    ...(lineup.empty || []).filter((e) => ORDER.includes(e)).map((e) => ({ slot: e, holder: null })),
  ].sort((a, b) => ORDER.indexOf(a.slot) - ORDER.indexOf(b.slot)) : [];
  const spotsFor = (p) => spots.filter((sp) => p?.options.includes(sp.slot) && sp.holder?.player_id !== p.player_id);
  const spotLabel = (sp) => (sp.holder ? `${sp.slot} · ${sp.holder.name} → bench${sp.holder.locked ? " (locked!)" : ""}` : `${sp.slot} · empty`);
  // "Any open spot": the backend fits him in when it runs (crawl.place_player).
  const ANY = { slot: "ANY", holder: null };
  const ANY_LABEL = "any open spot (benches only players without a game)";
  const spotOf = (value) => (value === "BN" ? { slot: "BN", holder: null } : value === "ANY" ? ANY : spots[Number(value)]);
  const target = (w) => (w.slot === "BN" ? "bench" : w.slot === "ANY" ? "any open spot" : w.slot);

  function watcherBody(p, sp, trig) {
    const holder = sp.slot === "BN" || sp.slot === "ANY" ? null : sp.holder;
    return {
      league_id: leagueId, team_id: lineup.team_id, player_id: p.player_id, player_name: p.name, nba_team: p.nba_team,
      player_status: p.status || "", slot: sp.slot,
      bench_id: holder?.player_id || "", bench_name: holder?.name || "", bench_team: holder?.nba_team || "",
      bench_locked: Boolean(holder?.locked), every_min: 2, ...trig,
    };
  }

  // Checked first: problems that make it impossible block it, warnings are shown, and if it clashes
  // with other watchers of this lineup you choose which one wins. Messages go to `out`.
  async function submitWatcher(body, out) {
    const save = async (place) => {
      try {
        const res = await post("/api/watchers", { ...body, place });
        out.replaceChildren(message("Watcher added.", "ok"), ...res.warnings.map((w) => message(`Note: ${w}.`, "warn")));
      } catch (e) {
        out.replaceChildren(message(e.message, "error"));
      }
      drawList();
    };
    let c;
    try {
      c = await post("/api/watchers/check", body);
    } catch (e) {
      out.replaceChildren(message(e.message, "error"));
      return drawList();
    }
    if (c.errors.length) {
      out.replaceChildren(message("Can't add this watcher:", "error"), h("ul", {}, c.errors.map((e) => h("li", { class: "error" }, e))));
      return drawList();
    }
    if (!c.conflicts.length) return save(null);
    out.replaceChildren(h("div", { class: "card" },
      h("p", { class: "warn" }, "This watcher clashes with other watchers of this lineup; if both conditions happen, only one can be done:"),
      h("ul", {}, c.conflicts.map((x) => h("li", {}, x.text))),
      c.warnings.length ? h("ul", {}, c.warnings.map((w) => h("li", { class: "warn" }, w))) : null,
      h("div", { class: "controls" },
        h("button", { onclick: () => save("first") }, "Add it: this one wins"),
        h("button", { class: "secondary", onclick: () => save("last") }, "Add it: the others win"),
        h("button", { class: "secondary", onclick: () => { out.replaceChildren(); drawList(); } }, "Cancel")),
      h("p", { class: "muted small" }, "Whichever wins also replaces the other's player if the other happened first. "
        + "You can change the order later with the arrows in the list.")));
  }

  let form;
  if (!lineup.players) {
    form = h("div", { class: "card emphasis" },
      message("Load your lineup from Yahoo first, to pick the player and slot."),
      h("button", { onclick: readYahoo }, "Load from Yahoo"));
  } else {
    const movable = lineup.players.filter((p) => !p.locked);
    const player = h("select", {}, movable.map((p) => h("option", { value: p.player_id }, `${p.name} (${p.slot})`)));
    const spot = h("select");
    const fillSpots = () => {
      const p = movable.find((x) => x.player_id === player.value);
      spot.replaceChildren(...(p && !ACTIVE_SLOTS.has(p.slot) && spotsFor(p).length ? [h("option", { value: "ANY" }, ANY_LABEL)] : []),
        ...spotsFor(p).map((sp) => h("option", { value: spots.indexOf(sp) }, spotLabel(sp))),
        ...(p && p.slot !== "BN" ? [h("option", { value: "BN" }, "the bench (BN)")] : []));
      if (!spot.options.length) spot.append(h("option", { value: "" }, "no starting spot he can play"));
    };
    player.onchange = fillSpots;
    fillSpots();
    const date = h("input", { type: "date", value: todayET() });
    const every = h("input", { type: "number", min: 1, step: 1, value: 2, class: "narrow" });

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
        else if (el.isConnected) setTimeout(poll, 3000);
      };
      poll();
    }

    // The conditions: "When X is ..." and any number of "and Y is ..." rows (all must hold).
    const conds = [];
    const condBox = h("div");
    const moreButton = h("button", { class: "secondary tiny", title: "The watcher acts only once every condition holds",
      onclick: () => addCondition() }, "+ and…");
    function addCondition() {
      const first = !conds.length;
      const name = h("input", { list: "watch-names", placeholder: "Any NBA player", autocomplete: "off" });
      const team = h("select", {}, h("option", { value: "" }, "his team…"), NBA_TEAMS.map((t) => h("option", { value: t }, t)));
      // Fill in his team from the box scores / Yahoo rosters; it can be changed (e.g. right after a trade).
      name.oninput = () => {
        const t = teamOf[name.value.trim().normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase()];
        if (t) team.value = t;
      };
      const kind = h("select", {}, TRIGGERS.map(([v, l]) => h("option", { value: v }, l)));
      const c = { name, team, kind, out: h("span", { class: "small" }) };
      const remove = first ? null : h("button", { class: "secondary tiny", title: "Remove this condition", onclick: () => {
        conds.splice(conds.indexOf(c), 1);
        c.el.remove();
        moreButton.disabled = false;
      } }, "×");
      c.el = h("div", { class: "controls" }, first ? "When " : "and ", name, " (", team, ") is ", kind,
        h("button", { class: "secondary tiny", onclick: () => testLookup(c), title: "Look him up once, without a watcher" }, "Check now"),
        remove, c.out);
      conds.push(c);
      condBox.append(c.el);
      moreButton.disabled = conds.length >= MAX_CONDITIONS;
    }
    addCondition();

    async function add() {
      const p = movable.find((x) => x.player_id === player.value);
      const sp = spotOf(spot.value);
      if (conds.some((c) => !c.name.value.trim())) return status.replaceChildren(message("Name the player of every condition.", "error"));
      if (spot.value === "" || !sp) return status.replaceChildren(message("Pick the spot to put him in.", "error"));
      const [first, ...more] = conds.map((c) => ({ trigger_name: c.name.value.trim(), trigger_team: c.team.value, trigger: c.kind.value }));
      submitWatcher(watcherBody(p, sp, { date: date.value, ...first, also: more, every_min: Math.max(1, Number(every.value) || 2) }), status);
    }

    form = h("div", { class: "card emphasis" },
      h("h3", {}, `New watcher · ${league?.name || ""}`),
      h("datalist", { id: "watch-names" }, names.map((n) => h("option", { value: n }))),
      condBox,
      h("div", { class: "controls" }, moreButton, h("span", { class: "muted small" }, "add a condition: it acts only once all of them hold")),
      h("div", { class: "controls" }, "move ", player, " into ", spot),
      h("div", { class: "controls" }, "on ", date, h("label", { class: "inline" }, " checking every ", every, " minutes")),
      h("div", { class: "controls" }, h("button", { onclick: add }, "Add watcher")),
      h("p", { class: "muted small" }, `Players and slots as last read from Yahoo for ${lineup.date}`
        + ((lineup.empty || []).length ? `; empty spots then: ${lineup.empty.join(", ")}.` : "."),
        " Changed your lineup since? ", h("button", { class: "secondary tiny", onclick: readYahoo }, "Refresh from Yahoo")));
  }

  // My lineup as last read: every spot in Yahoo's order, who's in it, his game and his Actual $,
  // plus a shortcut watcher per player: if he's verified as starting, put him in the chosen spot.
  const rosterBox = h("div", { class: "card roster" });
  const quickOut = h("div");
  let quickSpot = {}; // player_id -> chosen spot index (or "BN"), kept across redraws
  function drawRoster(watchList) {
    const live = new Set(["watching", "triggered", "sending"]);
    const startsWatcher = (p) => watchList.find((w) => w.league_id === leagueId && w.date === lineup.date
      && w.trigger === "starts" && !w.also?.length && w.player_id === p.player_id && w.trigger_name === p.name
      && (live.has(w.state) || w.state === "done"));
    const quick = (p) => {
      if (p.empty || p.locked) return "";
      const w = startsWatcher(p);
      if (w) {
        return h("label", { class: "nowrap", title: `Watcher: ${w.state}` },
          h("input", { type: "checkbox", checked: true, disabled: !live.has(w.state), onchange: async () => {
            await post(`/api/watchers/${w.id}/remove`);
            drawList();
          } }), ` → ${target(w)}${w.bench_name ? ` (${w.bench_name} out)` : ""}${w.state === "done" ? " ✓" : ""}`);
      }
      if (ACTIVE.has(p.slot)) return ""; // already in an active spot: nothing to move him into
      if (lineup.date !== todayET()) return h("span", { class: "muted", title: "This lineup isn't today's: refresh from Yahoo first" }, "refresh first");
      const options = spotsFor(p);
      if (!options.length || !p.opponent) return h("span", { class: "muted" }, p.opponent ? "no spot" : "no game");
      const sel = h("select", { class: "small", onchange: (e) => { quickSpot[p.player_id] = e.target.value; } },
        h("option", { value: "ANY", selected: (quickSpot[p.player_id] ?? "ANY") === "ANY" }, "any open spot"),
        options.map((sp) => h("option", { value: spots.indexOf(sp), selected: String(spots.indexOf(sp)) === quickSpot[p.player_id] }, spotLabel(sp))));
      const box = h("input", { type: "checkbox", onchange: () => {
        box.disabled = true;
        quickOut.replaceChildren(message(`Checking a watcher for ${p.name}…`));
        submitWatcher(watcherBody(p, spotOf(sel.value), {
          date: lineup.date, trigger_name: p.name, trigger_team: p.nba_team, trigger: "starts",
        }), quickOut);
      } });
      return h("span", { class: "nowrap" }, h("label", { title: "Add a watcher: when he's in his team's verified starting lineup, move him into this spot" }, box, " → "), sel);
    };
    const SLOT_ORDER = [...ORDER, "BN", "IL", "IL+", "NA"];
    const ACTIVE = new Set(ORDER);
    const rows = [
      ...lineup.players,
      ...(lineup.empty || []).map((slot) => ({ slot, name: "", empty: true })),
    ].sort((a, b) => SLOT_ORDER.indexOf(a.slot) - SLOT_ORDER.indexOf(b.slot));
    const playing = (p) => {
      if (p.empty) return h("span", { class: "muted" }, "empty");
      if (p.locked) return "game started";
      if (!p.opponent) return h("span", { class: "muted" }, "no game");
      return ACTIVE.has(p.slot) ? "plays" : h("span", { class: "warn" }, "has a game, not active");
    };
    rosterBox.replaceChildren(
      h("div", { class: "view-head" }, h("h3", {}, `My lineup · ${lineup.date}`),
        h("button", { class: "secondary", onclick: readYahoo }, "Refresh from Yahoo")),
      table(rows, [
        { key: "slot", label: "Spot" },
        { key: "name", label: "Player", player: true, render: (p) => (p.empty ? h("span", { class: "muted" }, "(empty)") : p.name) },
        { key: "opponent", label: "Game", render: (p) => p.opponent || "" },
        { key: "playing", label: "Today", render: playing },
        { key: "status", label: "Status", render: (p) => (p.status ? h("span", { class: "error" }, p.status) : "") },
        {
          key: "season_price", label: "Actual $", cls: "num", title: "What he has been worth so far: season stats only, no projection or player weights. ",
          render: (p) => (p.season_price == null ? "" : p.season_price < 0 ? `-$${(-p.season_price).toFixed(1)}` : `$${p.season_price.toFixed(1)}`),
          style: (p) => (p.season_price < 0 ? "color: var(--error)" : ""),
        },
        { key: "quick", label: "If starts →", render: quick },
      ], { highlight: (p) => ACTIVE.has(p.slot) && !p.empty }),
      h("p", { class: "muted small" }, "If starts →: tick to add a watcher that moves the player into the chosen spot (\"any open spot\" lets it pick) once "
        + "BasketballMonster shows him in his team's verified starting lineup (about 30 minutes before tip-off). "
        + "Untick to remove it. It shows in the watcher list below like any other."),
      quickOut);
  }

  // Auto-bench: one switch for every league; each league can be left out.
  const abOn = h("input", { type: "checkbox" });
  const abEvery = h("input", { type: "number", min: 1, step: 1, class: "narrow" });
  const abStatus = h("span", { class: "small" });
  let abExcluded = [];
  async function saveAb() {
    try {
      drawAb(await post("/api/autobench", { enabled: abOn.checked, every_min: Math.max(1, Number(abEvery.value) || 3),
        excluded: abExcluded }));
    } catch (e) {
      abStatus.textContent = e.message;
    }
  }
  abOn.onchange = abEvery.onchange = saveAb;
  const SWAP_HELP = "Three changes, each sent and checked on Yahoo before the next: 1. the Out player to BN; 2. the Out "
    + "player into the IL spot and the IL player to BN (Yahoo only takes him into IL if the one leaving goes where he may, "
    + "and BN always is); 3. the player who left IL into an active spot he can play (moving players between spots if "
    + "needed, or benching one without a game; never one who plays today). Also when a BN player turns Out. The IL player "
    + "must not be Out and must have a game still to start, or there's no swap.";
  const AB_STATES = { idle: "", triggered: "Waiting for the extension", sending: "Sending to Yahoo" };
  function drawAb(ab) {
    abOn.checked = ab.enabled;
    if (document.activeElement !== abEvery) abEvery.value = ab.every_min;
    abExcluded = ab.leagues.filter((l) => !l.on).map((l) => l.league_id);
    abStatus.textContent = ab.enabled ? (ab.window ? `Not checking now: ${ab.window}.` : "Checking.") : "Off.";
    // The list refreshes every 15 s: not while one of its controls is in use (it would close an open dropdown).
    if (document.activeElement?.tagName === "SELECT" && abBox.contains(document.activeElement)) return;
    const time = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");
    abBox.replaceChildren(table(ab.leagues, [
      { key: "name", label: "League" },
      { key: "on", label: "Included", render: (l) => h("input", {
        type: "checkbox", checked: l.on,
        onchange: (e) => {
          abExcluded = e.target.checked ? abExcluded.filter((x) => x !== l.league_id) : [...abExcluded, l.league_id];
          saveAb();
        },
      }) },
      { key: "il_pick", label: "IL swap", title: SWAP_HELP,
        render: (l) => {
          const pick = l.il_pick;
          const players = l.il_players || [];
          const OFF = "off";
          const sel = h("select", { onchange: async () => {
            sel.blur(); // chosen: the list may refresh again
            const p = players.find((x) => x.player_id === sel.value) || (pick?.player_id === sel.value ? pick : null);
            try {
              drawAb(await post("/api/autobench/il-pick", { league_id: l.league_id, swap: sel.value !== OFF,
                player_id: sel.value === OFF ? "" : sel.value, name: p?.name || "" }));
            } catch (e) {
              abStatus.textContent = e.message;
            }
          } },
          h("option", { value: OFF }, "off: only bench"),
          h("option", { value: "" }, "any healthy IL player"),
          players.map((p) => h("option", { value: p.player_id }, `${p.name} (${p.slot}${p.status ? `, ${p.status}` : ""})`)),
          pick && !players.some((p) => p.player_id === pick.player_id)
            ? h("option", { value: pick.player_id }, `${pick.name} (not in IL now)`) : null);
          sel.value = pick ? pick.player_id : OFF;
          return sel;
        } },
      { key: "state", label: "State", render: (l) => AB_STATES[l.state] ?? l.state ?? "" },
      { key: "checked", label: "Checked", render: (l) => time(l.checked) },
      { key: "last", label: "Yahoo showed" },
      { key: "log", label: "Last event", render: (l) => h("span", { class: "small", title: (l.log || []).join("\n") }, (l.log || []).at(-1) || "") },
    ]));
  }
  const abCard = h("div", { class: "card" },
    h("h3", {}, "Auto-bench Out starters (all leagues)"),
    h("p", { class: "muted small" },
      "Reads your team page in each league every few minutes on game days, from 6 hours before the first game "
      + "until the last one starts. A starter is moved to the bench, with no confirmation, only when his Yahoo status "
      + "changes to Out (O, INJ, SUSP, NA) between two checks and his game hasn't started; one who was already Out "
      + "at the first check is left alone. A player benched this way and put back in by hand isn't benched "
      + "again that day. Nobody is moved in to replace him, unless the league's IL swap is on."),
    h("div", { class: "controls" }, h("label", { class: "inline" }, abOn, " On"),
      h("label", { class: "inline" }, " checking every ", abEvery, " minutes"), abStatus),
    h("p", { class: "muted small" }, "IL swap (per league): when a player turns Out, bench him, then put him in IL in "
      + "place of a player there who isn't Out and has a game still to start (any of them, or the one picked), and roster "
      + "that player. Hover the column title for the details."),
    abBox);

  async function drawList() {
    clearTimeout(timer);
    get("/api/autobench").then(drawAb).catch(() => {});
    const rows = await get("/api/watchers").catch(() => list);
    if (lineup.players) drawRoster(rows);
    const time = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");
    // Grouped by lineup (league and day), newest day first, in priority order within each.
    rows.sort((a, b) => (b.date.localeCompare(a.date) || String(a.league_id).localeCompare(String(b.league_id)) || a.priority - b.priority));
    const current = rows.filter((w) => !FINAL.has(w.state));
    const ended = rows.filter((w) => FINAL.has(w.state)).sort((a, b) => (b.ended || "").localeCompare(a.ended || ""));
    const groupSize = (w) => current.filter((o) => o.league_id === w.league_id && o.date === w.date).length;
    const reorder = async (w, step) => { await post(`/api/watchers/${w.id}/reorder`, { step }); drawList(); };
    const goneIn = (w) => {
      const h_ = Math.max(0, (Date.parse(w.ended) + ARCHIVE_H * 3600e3 - Date.now()) / 3600e3);
      return h_ >= 1 ? `in ${Math.round(h_)} h` : `in ${Math.ceil(h_ * 60)} min`;
    };
    const columns = (archive) => [
      { key: "x", label: "", render: (w) => h("button", { class: "secondary", onclick: async () => { await post(`/api/watchers/${w.id}/remove`); drawList(); } }, "Remove") },
      { key: "league_id", label: "League", render: (w) => leagueName[w.league_id] || w.league_id },
      { key: "date", label: "Day" },
      archive ? { key: "ended", label: "Ended", render: (w) => h("span", { title: `Removed from the archive ${goneIn(w)}` }, `${w.date === todayET() ? "" : `${w.date} `}${time(w.ended)}`) }
        : { key: "priority", label: "Priority", render: (w) => (groupSize(w) < 2 ? "" : h("span", { class: "nowrap", title: "If watchers of the same lineup clash, the lower number wins" },
        `${w.priority} `,
        h("button", { class: "secondary tiny", title: "Higher priority", onclick: () => reorder(w, -1) }, "↑"),
        h("button", { class: "secondary tiny", title: "Lower priority", onclick: () => reorder(w, 1) }, "↓"))) },
      { key: "trigger_name", label: "When", render: (w) => conditionsOf(w).map(whenText).join(" and ") },
      { key: "player_name", label: "Move", render: (w) => (w.slot === "BN" ? `${w.player_name} → bench`
        : w.slot === "ANY" ? `${w.player_name} → any open spot`
          : `${w.player_name} → ${w.slot}${w.bench_name ? ` (bench ${w.bench_name})` : " (empty spot)"}`)
        + (w.auto === "ris" ? " · roster if starting" : "") },
      { key: "state", label: "State", render: (w) => h("span", { class: w.state === "failed" ? "error" : w.state === "done" ? "ok-text" : "" }, STATES[w.state] || w.state) },
      { key: "last_status", label: "Status", render: (w) => (w.also?.length
        ? h("span", {}, conditionsOf(w).map((c) => h("div", { class: c.met ? "ok-text" : "" },
          `${c.met ? "✓ " : ""}${c.trigger_name}: ${c.last_status || "not checked yet"}`)))
        : w.last_status || "") },
      { key: "checked", label: "Checked", render: (w) => time(w.checked) },
      { key: "deadline", label: "Acts until", render: (w) => h("span", {
        title: w.deadline && w.deadline !== w.game_start ? `${w.bench_name}'s game starts first; after it he's locked in ${w.slot}` : `${w.player_name}'s game starts`,
      }, time(w.deadline || w.game_start)) },
      { key: "log", label: "Last event", render: (w) => h("span", { class: "small", title: (w.log || []).join("\n") }, (w.log || []).at(-1) || "") },
    ].filter((c) => !(archive && c.key === "deadline"));
    listBox.replaceChildren(current.length ? table(current, columns(false)) : message(ended.length ? "No active watchers." : "No watchers yet."));
    archiveBox.hidden = !ended.length;
    archiveTitle.textContent = `Archive (${ended.length})`;
    archiveBody.replaceChildren(...(ended.length ? [
      h("p", { class: "muted small" }, `Watchers that finished (done, failed, skipped or their game started), newest first. Each is removed ${ARCHIVE_H} hours after it ended.`),
      table(ended, columns(true)),
    ] : []));
    if (el.isConnected) timer = setTimeout(drawList, 15000);
  }

  el.replaceChildren(h("div", { class: "view-head" }, h("h2", {}, "Lineup watchers")), abCard, intro, intro2,
    h("div", { class: "watch-row" }, form, lineup.players ? rosterBox : null), status,
    h("div", { class: "view-head" }, h("h3", {}, "Watchers (all leagues)"),
      h("div", { class: "controls" },
        h("button", { class: "secondary", title: "Remove the watchers of days before today (New York); today's and later ones stay", onclick: async () => {
          await post("/api/watchers/clear-past");
          drawList();
        } }, "Clear watchers before today"),
        h("button", { class: "secondary", onclick: async () => {
          if (!confirm("Remove every watcher in every league? This can't be undone.")) return;
          await post("/api/watchers/clear");
          drawList();
        } }, "Clear all"))),
    listBox, archiveBox);
  drawList();
}
