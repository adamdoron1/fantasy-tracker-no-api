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

// Resolves true if the extension answers within a second.
export function detectExtension() {
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      listeners.delete(hello);
      resolve(false);
    }, 1000);
    function hello(msg) {
      if (msg.type !== "hello") return;
      clearTimeout(timer);
      listeners.delete(hello);
      resolve(true);
    }
    listeners.add(hello);
    send({ type: "ping" });
  });
}

export function startRefresh(options) {
  send({ type: "refresh", options });
}
