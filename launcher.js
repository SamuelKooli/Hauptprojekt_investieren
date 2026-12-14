// On GitHub Pages there is no Python server, so the app cannot work there.
// Instead, look for the local server and move to it as soon as it answers.
(() => {
  const LOCAL_URL = "http://localhost:8000/";
  const isPages = location.hostname.endsWith(".github.io") || new URLSearchParams(location.search).has("launcher");
  if (!isPages) return;

  document.documentElement.classList.add("is-launcher");
  let stopped = false;
  let launchRequestedAt = 0;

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
    const waited = launchRequestedAt ? Date.now() - launchRequestedAt : 0;
    status.textContent = !launchRequestedAt
      ? "Asset Tracker is not running on this computer yet. Start it below; this page opens it automatically."
      : waited < 12000
        ? "Starting Asset Tracker… If your browser asks, choose Open."
        : "Still waiting. If no Asset Tracker window opened, run “Enable Start Button.cmd” once in the project folder, or double-click “Start Asset Tracker.cmd”.";
    window.setTimeout(() => check(status), 3000);
  }

  // The repository follows from the Pages address: <owner>.github.io/<repository>/.
  function repositoryUrl() {
    const fallback = "https://github.com/SamuelKooli/Hauptprojekt_investieren";
    if (!location.hostname.endsWith(".github.io")) return fallback;
    const name = location.pathname.split("/").filter(Boolean)[0];
    if (!name || name.includes(".")) return fallback;
    return "https://github.com/" + location.hostname.split(".")[0] + "/" + name;
  }

  document.addEventListener("DOMContentLoaded", () => {
    const repository = repositoryUrl();
    const panel = document.createElement("section");
    panel.id = "launcher";
    panel.className = "launcher";
    panel.innerHTML = `
      <h1>Asset Tracker</h1>
      <p>The app runs on your own computer, not on this website. This page connects to it at <code>localhost:8000</code>.</p>
      <p id="launcher-status" class="launcher-status" role="status">Looking for the local server…</p>

      <h2>Already installed?</h2>
      <div class="launcher-actions">
        <a id="launcher-start" class="primary-button" href="assettracker://start">Start Asset Tracker</a>
        <a class="account-link" href="${LOCAL_URL}">Open localhost:8000</a>
      </div>
      <p>The start button works after running <strong>Enable Start Button.cmd</strong> once in the project folder. Without it, double-click <strong>Start Asset Tracker.cmd</strong>. Keep the server window open; this page switches over by itself.</p>

      <h2>First time here?</h2>
      <p>Each person runs their own copy, with their own accounts and portfolio. Nobody sees anyone else’s data.</p>
      <ol>
        <li>Download the app and unzip it to a folder of your choice.</li>
        <li>Install <a href="https://www.python.org/downloads/" target="_blank" rel="noopener noreferrer">Python 3.11 or newer</a>. On Windows, tick <em>Add python.exe to PATH</em> in the installer.</li>
        <li>In the unzipped folder, double-click <strong>Start Asset Tracker.cmd</strong>. If Windows warns about a downloaded file, choose <em>More info → Run anyway</em>.</li>
        <li>Create an account in the page that opens.</li>
        <li>Optional: double-click <strong>Enable Start Button.cmd</strong>. From then on, the <em>Start Asset Tracker</em> button on this page starts the app for you.</li>
      </ol>
      <div class="launcher-actions">
        <a class="secondary-button" href="${repository}/archive/refs/heads/main.zip">Download Asset Tracker (ZIP)</a>
        <a class="account-link" href="${repository}#readme" target="_blank" rel="noopener noreferrer">Full instructions</a>
      </div>
      <p class="launcher-note">Prices and portfolio work right away. AI research additionally needs <code>pip install -r requirements.txt</code> and your own Claude API key (see the instructions). On Mac or Linux, run <code>python3 server.py --open</code> in the folder instead of the .cmd file.</p>`;
    document.body.prepend(panel);
    const status = panel.querySelector("#launcher-status");
    panel.querySelector("#launcher-start").addEventListener("click", () => {
      // The browser hands assettracker:// to Windows; the page keeps polling for the server.
      launchRequestedAt = Date.now();
      status.textContent = "Starting Asset Tracker… If your browser asks, choose Open.";
    });
    check(status);
  });
  window.addEventListener("pagehide", () => { stopped = true; });
})();
