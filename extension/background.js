// Downloads Yahoo pages for the tracker backend, and sends lineup changes.
//
// The backend decides which page comes next (or which form to post); this
// worker only fetches it. Every 30 s it also asks the backend whether a lineup
// watcher needs a Yahoo page checked or a lineup changed, so watchers work with
// no app tab open (Chrome has to be running).
// Fetches from here carry the browser's Yahoo cookies thanks to the host
// permission, so no Yahoo tab needs to be open. The app page keeps a port
// open to this worker during a refresh, which also keeps the worker awake.
const API = "http://localhost:8300";
// A refresh downloads up to WORKERS pages at once, each slot pausing FAST_PAUSE_MS (plus up to as much
// again of jitter) between pages. If Yahoo pushes back (rate limit, server errors) the backend marks the
// run slow: from then on one page at a time with SLOW_PAUSE_MS plus up to 1 s. Lineup changes always
// run one page at a time.
const WORKERS = 3;
const FAST_PAUSE_MS = 500;
const SLOW_PAUSE_MS = 1500;

let running = false;

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "ftna") return;
  port.onMessage.addListener((msg) => {
    if (msg.type === "ping") send(port, { type: "hello", running, version: chrome.runtime.getManifest().version });
    else if (msg.type === "refresh") refresh(port, msg.options || {});
    else if (msg.type === "fetch") fetchNow(port, msg.items || []);
  });
});

// Lineup watchers: wake every 30 s (also after Chrome restarts) and ask the backend for work.
chrome.alarms.create("ftna-watch", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "ftna-watch") watchPoll();
});

let polling = false;

async function watchPoll() {
  if (polling) return;
  polling = true;
  try {
    const work = await api("/api/watch/poll");
    for (const f of work.fetches || []) {
      const page = await download({ url: f.url });
      await api("/api/watch/page", { id: f.id, status: page.status, html: page.html, error: page.error || "" });
    }
    if (work.lineups?.length && !running) await refresh(null, { lineups: work.lineups, history: false });
  } catch {
    // backend not running: try again at the next alarm
  } finally {
    polling = false;
  }
}

// Downloads the app page asks for right away (the Stat tracker tab's data), all at once; each goes to
// the backend like a watcher check's page, then the page hears "fetched".
async function fetchNow(port, items) {
  await Promise.allSettled(items.map(async (f) => {
    const page = await download({ url: f.url });
    await api("/api/watch/page", { id: f.id, status: page.status, html: page.html, error: page.error || "" });
  }));
  send(port, { type: "fetched", ids: items.map((f) => f.id) });
}

function send(port, msg) {
  if (!port) return; // a watcher's run: no app tab to tell
  try {
    port.postMessage(msg);
  } catch {
    // app tab was closed; keep crawling
  }
}

async function api(path, body) {
  let r;
  try {
    r = await fetch(`${API}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
  } catch (e) {
    throw new Error(`backend unreachable for ${path} (${e.message})`);
  }
  if (!r.ok) throw new Error(`backend answered ${r.status} for ${path}`);
  return r.json();
}

// A GET, or for a lineup change the form POST Yahoo's "Save Changes" sends.
// Yahoo sometimes redirects through other hosts (login.yahoo.com, guce.yahoo.com)
// to refresh cookies; without a host permission for them fetch fails with
// "Failed to fetch", hence *.yahoo.com in the manifest. If the POST fails anyway,
// the backend reads the team page back to check.
// A network error is reported as status 0 too, so one page can't end the run.
// A failed GET is tried once more, after a pause.
async function download(job) {
  const page = await downloadOnce(job);
  if (page.error && job.method !== "POST") {
    await sleep(3000);
    return downloadOnce(job);
  }
  return page;
}

async function downloadOnce(job) {
  const init = { credentials: "include" };
  if (job.headers && Object.keys(job.headers).length) init.headers = { ...job.headers }; // e.g. the standings chart's Ajax answers
  if (job.method === "POST") {
    init.method = "POST";
    init.headers = { "Content-Type": "application/x-www-form-urlencoded" };
    init.body = job.body;
  }
  try {
    const r = await fetch(job.url, init);
    return { status: r.status, final_url: r.url, html: await r.text() };
  } catch (e) {
    return { status: 0, final_url: job.url, html: "", error: String(e) };
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function refresh(port, options) {
  if (running) {
    send(port, { type: "error", message: "A refresh is already running" });
    return;
  }
  running = true;
  try {
    const first = await api("/api/crawl/start", options);
    let status = first.status;
    const slots = options.lineups || options.lineup ? 1 : WORKERS;
    // One download slot: download, hand the page back, take the next job; when there's none yet but
    // the run goes on (other slots' pages may queue more), ask again shortly.
    async function slot(i, job) {
      for (;;) {
        if (!job) {
          if (status.state !== "running" || (i > 0 && status.slow)) return;
          await sleep(400);
          ({ job, status } = await api("/api/crawl/next"));
          continue;
        }
        send(port, { type: "progress", status, url: job.url });
        const page = await download(job);
        ({ job, status } = await api("/api/crawl/result", { id: job.id, ...page }));
        if (job) await sleep(status.slow ? SLOW_PAUSE_MS + Math.random() * 1000 : FAST_PAUSE_MS * (1 + Math.random()));
      }
    }
    const results = await Promise.allSettled(Array.from({ length: slots }, (_, i) => slot(i, i === 0 ? first.job : null)));
    const failed = results.find((r) => r.status === "rejected");
    if (failed) throw failed.reason;
    send(port, { type: "done", status: (await api("/api/crawl/next")).status });
  } catch (e) {
    await api("/api/crawl/cancel").catch(() => {});
    send(port, { type: "error", message: String(e) });
  } finally {
    running = false;
  }
}
