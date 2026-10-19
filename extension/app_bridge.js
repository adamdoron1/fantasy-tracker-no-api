// Connects the tracker app page to the extension's worker.
//
// The page talks to this script with window.postMessage ({source: "ftna-app"});
// replies come back the same way with source "ftna-ext".
let port = null;

function connect() {
  port = chrome.runtime.connect({ name: "ftna" });
  port.onMessage.addListener((msg) => window.postMessage({ source: "ftna-ext", ...msg }, location.origin));
  port.onDisconnect.addListener(() => {
    port = null;
  });
}

window.addEventListener("message", (event) => {
  if (event.source !== window || event.data?.source !== "ftna-app") return;
  if (!port) connect();
  port.postMessage(event.data);
});
