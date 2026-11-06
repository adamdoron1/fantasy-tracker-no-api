// Downloads Yahoo pages for the tracker backend, and sends lineup changes.
//
// The backend decides which page comes next (or which form to post); this
// worker only fetches it.
// Fetches from here carry the browser's Yahoo cookies thanks to the host
// permission, so no Yahoo tab needs to be open. The app page keeps a port
// open to this worker during a refresh, which also keeps the worker awake.
const API = "http://localhost:8300";
const PAUSE_MS = 1500; // between pages, plus up to 1s of jitter

let running = false;

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "ftna") return;
  port.onMessage.addListener((msg) => {
    if (msg.type === "ping") send(port, { type: "hello", running });
    else if (msg.type === "refresh") refresh(port, msg.options || {});
  });
});

function send(port, msg) {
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
    let reply = await api("/api/crawl/start", options);
    while (reply.job) {
      send(port, { type: "progress", status: reply.status, url: reply.job.url });
      const page = await download(reply.job);
      reply = await api("/api/crawl/result", { id: reply.job.id, ...page });
      if (reply.job) await sleep(PAUSE_MS + Math.random() * 1000);
    }
    send(port, { type: "done", status: reply.status });
  } catch (e) {
    await api("/api/crawl/cancel").catch(() => {});
    send(port, { type: "error", message: String(e) });
  } finally {
    running = false;
  }
}
