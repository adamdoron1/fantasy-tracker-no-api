// Talks to the Chrome extension through its content script (app_bridge.js).
const listeners = new Set();

window.addEventListener("message", (event) => {
  if (event.source !== window || event.data?.source !== "ftna-ext") return;
  for (const fn of listeners) fn(event.data);
});

const send = (msg) => window.postMessage({ source: "ftna-app", ...msg }, location.origin);

export function onExtensionMessage(fn) {
  listeners.add(fn);
}

// Resolves to the extension's hello ({running, version}) if it answers within 5 s, else false. A sleeping
// extension worker can take a few seconds to wake.
export function detectExtension() {
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      listeners.delete(hello);
      resolve(false);
    }, 5000);
    function hello(msg) {
      if (msg.type !== "hello") return;
      clearTimeout(timer);
      listeners.delete(hello);
      resolve(msg);
    }
    listeners.add(hello);
    send({ type: "ping" });
  });
}

export function startRefresh(options) {
  send({ type: "refresh", options });
}

// Downloads for the Stat tracker tab: [{id, url}]; the extension answers {type: "fetched"} when done.
export function fetchNow(items) {
  send({ type: "fetch", items });
}
