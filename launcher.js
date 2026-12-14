// On GitHub Pages there is no Python server, so the app cannot work there.
// Instead, look for the local server and move to it as soon as it answers.
(() => {
  const LOCAL_URL = "http://localhost:8000/";
  const isPages = location.hostname.endsWith(".github.io") || new URLSearchParams(location.search).has("launcher");
  if (!isPages) return;

  document.documentElement.classList.add("is-launcher");
  let stopped = false;

  async function serverIsRunning() {
    try {
      // "no-cors" only tells us whether something answered; that is all we need here.
      await fetch(LOCAL_URL + "api/health", { mode: "no-cors", cache: "no-store" });
      return true;
    } catch {
      return false;
    }
  }

  async function check(status) {
    if (stopped) return;
    if (await serverIsRunning()) {
      status.textContent = "Local server found. Opening…";
      location.replace(LOCAL_URL);
      return;
    }
    status.textContent = "Waiting for the local server… Start it with “Start Asset Tracker.cmd”. This page opens it automatically.";
    window.setTimeout(() => check(status), 3000);
  }

  document.addEventListener("DOMContentLoaded", () => {
    const panel = document.createElement("section");
    panel.id = "launcher";
    panel.className = "launcher";
    panel.innerHTML = `
      <h1>Asset Tracker</h1>
      <p>The app runs on your own computer. This page connects to it at <code>localhost:8000</code>.</p>
      <p id="launcher-status" class="launcher-status" role="status">Looking for the local server…</p>
      <ol>
        <li>Double-click <strong>Start Asset Tracker.cmd</strong> in the project folder.</li>
        <li>Keep its window open. This page switches over by itself.</li>
      </ol>
      <a class="primary-button" href="${LOCAL_URL}">Open localhost:8000</a>`;
    document.body.prepend(panel);
    check(panel.querySelector("#launcher-status"));
  });
  window.addEventListener("pagehide", () => { stopped = true; });
})();
