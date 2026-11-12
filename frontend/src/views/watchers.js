// Lineup watchers: "when player B is ruled out on Yahoo, move my player A into a slot", unattended.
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
  expired: "Ended: game started",
};
const TRIGGERS = [
  ["out", "Out on Yahoo (O, INJ, SUSP, NA)"],
  ["out_or_gtd", "Out or questionable on Yahoo (Q, D, GTD, DTD)"],
  ["not_starting", "not in the verified starting lineup (BasketballMonster)"],
  ["starts", "in the verified starting lineup (BasketballMonster)"],
];
const WHEN = { out: "is out", out_or_gtd: "is out / questionable", not_starting: "isn't starting (verified)", starts: "is starting (verified)" };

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
  const abBox = h("div");

  const intro2 = h("p", { class: "muted small" },
    "Starting-lineup conditions read BasketballMonster's lineups page (no Yahoo needed for the check). They act only "
    + "once that team's lineup there is verified, which teams announce about 30 minutes before tip-off; a projected "
    + "lineup never triggers anything. Pick \"the bench\" as the spot to bench your player instead.");
  const intro = h("p", { class: "muted small" },
    "A watcher looks a player up on Yahoo every few minutes (the league's Players page for his NBA team, so he "
    + "doesn't have to be on any roster). As soon as Yahoo shows him with the chosen status, it moves your player "
    + "into the spot you chose, benching the player in it (none if it's empty), with no confirmation. If the "
    + "lineup has changed by then, it uses an empty spot of that position, or does nothing rather than bench "
    + "someone else. It stops when your player's game starts. It needs the "
    + "backend running and Chrome open with the extension; the Mac must stay awake.");

  let form;
  if (!lineup.players) {
    form = h("div", { class: "card" },
      message("Load your lineup from Yahoo first, to pick the player and slot."),
      h("button", {
        onclick: async () => {
          if (!(await detectExtension())) return status.replaceChildren(message("The Chrome extension isn't answering.", "error"));
          status.replaceChildren(message("Reading from Yahoo…"));
          startRefresh({ lineup: { league_id: leagueId, team_id: lineup.team_id, moves: {} } });
        },
      }, "Load from Yahoo"));
  } else {
    const movable = lineup.players.filter((p) => !p.locked);
    const player = h("select", {}, movable.map((p) => h("option", { value: p.player_id }, `${p.name} (${p.slot})`)));
    // Every starting spot, in Yahoo's position order: who holds it now, or empty.
    const ORDER = ["PG", "SG", "G", "SF", "PF", "F", "C", "Util"];
    const spots = [
      ...lineup.players.filter((p) => ORDER.includes(p.slot)).map((p) => ({ slot: p.slot, holder: p })),
      ...(lineup.empty || []).filter((e) => ORDER.includes(e)).map((e) => ({ slot: e, holder: null })),
    ].sort((a, b) => ORDER.indexOf(a.slot) - ORDER.indexOf(b.slot));
    const spot = h("select");
    const fillSpots = () => {
      const p = movable.find((x) => x.player_id === player.value);
      const ok = spots.filter((sp) => p?.options.includes(sp.slot) && sp.holder?.player_id !== p.player_id);
      spot.replaceChildren(...ok.map((sp) => h("option", { value: spots.indexOf(sp) },
        sp.holder ? `${sp.slot} · ${sp.holder.name} → bench${sp.holder.locked ? " (locked!)" : ""}` : `${sp.slot} · empty`)),
        ...(p && p.slot !== "BN" ? [h("option", { value: "BN" }, "the bench (BN)")] : []));
      if (!spot.options.length) spot.append(h("option", { value: "" }, "no starting spot he can play"));
    };
    player.onchange = fillSpots;
    fillSpots();
    const trigger = h("input", { list: "watch-names", placeholder: "Any NBA player", autocomplete: "off" });
    const triggerTeam = h("select", {}, h("option", { value: "" }, "his team…"), NBA_TEAMS.map((t) => h("option", { value: t }, t)));
    // Fill in his team from the box scores / Yahoo rosters; it can be changed (e.g. right after a trade).
    trigger.oninput = () => {
      const t = teamOf[trigger.value.trim().normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase()];
      if (t) triggerTeam.value = t;
    };
    const kind = h("select", {}, TRIGGERS.map(([v, l]) => h("option", { value: v }, l)));
    const date = h("input", { type: "date", value: todayET() });
    const every = h("input", { type: "number", min: 1, step: 1, value: 2, class: "narrow" });
    const testOut = h("span", { class: "small" });

    async function testLookup() {
      if (!trigger.value.trim()) return;
      if (!triggerTeam.value) return (testOut.textContent = "Pick his NBA team.");
      testOut.textContent = ["starts", "not_starting"].includes(kind.value)
        ? "Reading BasketballMonster's lineups…" : "Asking the extension to look him up on Yahoo (up to 30 s)…";
      let id;
      try {
        ({ id } = await post("/api/watch/test", { league_id: leagueId, name: trigger.value.trim(), nba_team: triggerTeam.value, trigger: kind.value }));
      } catch (e) {
        return (testOut.textContent = e.message);
      }
      const poll = async () => {
        const r = await get(`/api/watch/test/${id}`).catch(() => null);
        if (r?.result) testOut.textContent = r.result;
        else if (el.isConnected) setTimeout(poll, 3000);
      };
      poll();
    }

    async function add() {
      const p = movable.find((x) => x.player_id === player.value);
      const sp = spot.value === "BN" ? { slot: "BN", holder: null } : spots[Number(spot.value)];
      if (!trigger.value.trim()) return status.replaceChildren(message("Name the player to watch.", "error"));
      if (spot.value === "" || !sp) return status.replaceChildren(message("Pick the spot to put him in.", "error"));
      if (sp.slot === "BN") sp.holder = null;
      try {
        await post("/api/watchers", {
          league_id: leagueId, team_id: lineup.team_id, date: date.value,
          player_id: p.player_id, player_name: p.name, nba_team: p.nba_team, slot: sp.slot,
          bench_id: sp.holder?.player_id || "", bench_name: sp.holder?.name || "",
          trigger_name: trigger.value.trim(), trigger_team: triggerTeam.value, trigger: kind.value, every_min: Math.max(1, Number(every.value) || 2),
        });
        status.replaceChildren(message("Watcher added.", "ok"));
        drawList();
      } catch (e) {
        status.replaceChildren(message(e.message, "error"));
      }
    }

    form = h("div", { class: "card" },
      h("h3", {}, `New watcher · ${league?.name || ""}`),
      h("div", { class: "controls" }, "When ", trigger, h("datalist", { id: "watch-names" }, names.map((n) => h("option", { value: n }))),
        " (", triggerTeam, ") is ", kind),
      h("div", { class: "controls" }, "move ", player, " into ", spot),
      h("div", { class: "controls" }, "on ", date, h("label", { class: "inline" }, " checking every ", every, " minutes")),
      h("div", { class: "controls" },
        h("button", { onclick: add }, "Add watcher"),
        h("button", { class: "secondary", onclick: testLookup, title: "Look the player up once (Yahoo or BasketballMonster, by the condition), without a watcher" }, "Check him now"),
        testOut),
      h("p", { class: "muted small" }, `Players and slots as last read from Yahoo for ${lineup.date}`
        + ((lineup.empty || []).length ? `; empty spots then: ${lineup.empty.join(", ")}.` : ".")));
  }

  // Auto-bench: one switch for every league; each league can be left out.
  const abOn = h("input", { type: "checkbox" });
  const abEvery = h("input", { type: "number", min: 1, step: 1, class: "narrow" });
  const abStatus = h("span", { class: "small" });
  let abExcluded = [];
  async function saveAb() {
    try {
      drawAb(await post("/api/autobench", { enabled: abOn.checked, every_min: Math.max(1, Number(abEvery.value) || 3), excluded: abExcluded }));
    } catch (e) {
      abStatus.textContent = e.message;
    }
  }
  abOn.onchange = abEvery.onchange = saveAb;
  const AB_STATES = { idle: "", triggered: "Waiting for the extension", sending: "Sending to Yahoo" };
  function drawAb(ab) {
    abOn.checked = ab.enabled;
    if (document.activeElement !== abEvery) abEvery.value = ab.every_min;
    abExcluded = ab.leagues.filter((l) => !l.on).map((l) => l.league_id);
    abStatus.textContent = ab.enabled ? (ab.window ? `Not checking now: ${ab.window}.` : "Checking.") : "Off.";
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
      + "again that day. Nobody is moved in to replace him."),
    h("div", { class: "controls" }, h("label", { class: "inline" }, abOn, " On"),
      h("label", { class: "inline" }, " checking every ", abEvery, " minutes"), abStatus),
    abBox);

  async function drawList() {
    clearTimeout(timer);
    get("/api/autobench").then(drawAb).catch(() => {});
    const rows = await get("/api/watchers").catch(() => list);
    const time = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");
    listBox.replaceChildren(rows.length ? table(rows.slice().reverse(), [
      { key: "league_id", label: "League", render: (w) => leagueName[w.league_id] || w.league_id },
      { key: "date", label: "Day" },
      { key: "trigger_name", label: "When", render: (w) => `${w.trigger_name} (${w.trigger_team || "?"}) ${WHEN[w.trigger] || w.trigger}` },
      { key: "player_name", label: "Move", render: (w) => (w.slot === "BN" ? `${w.player_name} → bench`
        : `${w.player_name} → ${w.slot}${w.bench_name ? ` (bench ${w.bench_name})` : " (empty spot)"}`) },
      { key: "state", label: "State", render: (w) => h("span", { class: w.state === "failed" ? "error" : w.state === "done" ? "ok-text" : "" }, STATES[w.state] || w.state) },
      { key: "last_status", label: "Status" },
      { key: "checked", label: "Checked", render: (w) => time(w.checked) },
      { key: "game_start", label: "Game", render: (w) => time(w.game_start) },
      { key: "log", label: "Last event", render: (w) => h("span", { class: "small", title: (w.log || []).join("\n") }, (w.log || []).at(-1) || "") },
      { key: "x", label: "", render: (w) => h("button", { class: "secondary", onclick: async () => { await post(`/api/watchers/${w.id}/remove`); drawList(); } }, "Remove") },
    ]) : message("No watchers yet."));
    if (el.isConnected) timer = setTimeout(drawList, 15000);
  }

  el.replaceChildren(h("div", { class: "view-head" }, h("h2", {}, "Lineup watchers")), abCard, intro, intro2, form, status, h("h3", {}, "Watchers (all leagues)"), listBox);
  drawList();
}
