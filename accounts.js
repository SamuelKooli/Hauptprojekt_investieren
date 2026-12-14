// Session cookies stay HttpOnly; the browser never stores passwords or session tokens.
const accountUI = (() => {
  const byId = (id) => document.getElementById(id);
  let authenticated = false;
  let registerMode = false;
  let needsSetup = false;
  let busy = false;
  let initialized = false;
  let expiring = false;
  let canManageKey = false;
  let keySaving = false;
  let onAuthenticated = () => {};

  async function request(url, body, timeoutMs = 15000) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(url, {
        credentials: "same-origin", cache: "no-store", signal: controller.signal,
        ...(body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      });
      const data = await response.json();
      if (!response.ok) {
        const error = new Error(data.error || "The account request could not be completed.");
        error.status = response.status;
        throw error;
      }
      return data;
    } catch (error) {
      if (error.name === "AbortError") throw new Error("The server did not respond. Please try again.");
      if (error instanceof TypeError || error instanceof SyntaxError) throw new Error("Cannot reach Asset Tracker. Check that the Python server is running.");
      throw error;
    } finally { clearTimeout(timeout); }
  }

  function showPrivateContent(visible) {
    if (!visible) {
      clearClaudeKey();
      canManageKey = false;
      byId("claude-key-settings").hidden = true;
      document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
    }
    byId("main").hidden = !visible;
    byId("stock-search-shell").hidden = !visible;
    byId("private-header").hidden = !visible;
    byId("auth-screen").hidden = visible;
    document.body.classList.toggle("is-authenticated", visible);
    document.querySelector(".skip-link").href = visible ? "#main" : "#auth-screen";
  }

  function setStatus(message, failed = false) {
    byId("auth-status").textContent = message;
    byId("auth-status").classList.toggle("is-error", failed);
  }

  function renderForm() {
    byId("auth-title").textContent = registerMode ? "Create your account" : "Sign in";
    byId("auth-description").textContent = registerMode && needsSetup
      ? "Your existing local portfolio will be kept in this first account."
      : registerMode ? "Start a separate portfolio with your own goals and history."
      : "Your investments, goals and history in one place.";
    byId("auth-submit").textContent = busy ? "Please wait…" : registerMode ? "Create account" : "Sign in";
    byId("auth-confirm-field").hidden = !registerMode;
    byId("auth-confirm").required = registerMode;
    byId("auth-password").autocomplete = registerMode ? "new-password" : "current-password";
    byId("auth-switch").textContent = registerMode ? "Already have an account? Sign in" : "Create an account";
    for (const id of ["auth-username", "auth-password", "auth-confirm", "auth-submit", "auth-switch"]) byId(id).disabled = busy;
  }

  async function checkSession() {
    setStatus("Checking your session…");
    byId("auth-form").hidden = true;
    byId("auth-switch").hidden = true;
    byId("auth-retry").hidden = true;
    try {
      const data = await request("/api/auth/session");
      if (data.user) {
        authenticated = true;
        byId("account-name").textContent = data.user.username;
        byId("account-logout").title = "Sign out of " + data.user.username;
        showPrivateContent(true);
        loadClaudeSettings();
        await onAuthenticated(data.user);
      } else {
        authenticated = false;
        needsSetup = Boolean(data.needsSetup);
        registerMode = needsSetup;
        showPrivateContent(false);
        renderForm();
        setStatus("");
        byId("auth-form").hidden = false;
        byId("auth-switch").hidden = false;
      }
    } catch (error) {
      setStatus(error.message, true);
      byId("auth-retry").hidden = false;
    }
  }

  async function submit(event) {
    event.preventDefault();
    if (busy || !byId("auth-form").reportValidity()) return;
    if (registerMode && byId("auth-password").value !== byId("auth-confirm").value) {
      setStatus("The passwords do not match.", true);
      byId("auth-confirm").focus();
      return;
    }
    busy = true;
    setStatus("");
    renderForm();
    try {
      await request("/api/auth/" + (registerMode ? "register" : "login"), {
        username: byId("auth-username").value.trim(), password: byId("auth-password").value
      });
      byId("auth-form").reset();
      // Reload clears the previous account's portfolio, drafts and chat caches.
      location.reload();
    } catch (error) {
      setStatus(error.message, true);
      byId("auth-password").value = "";
      byId("auth-confirm").value = "";
      busy = false;
      renderForm();
    }
  }

  async function logout() {
    clearClaudeKey();
    const button = byId("account-logout");
    button.disabled = true;
    try {
      await request("/api/auth/logout", {});
      authenticated = false;
      showPrivateContent(false);
      location.reload();
    } catch (error) {
      if (error.status === 401) return sessionExpired();
      byId("account-status").hidden = false;
      byId("account-status").textContent = error.message;
      button.disabled = false;
    }
  }

  function clearClaudeKey() {
    byId("claude-api-key").value = "";
    byId("claude-api-key").placeholder = "Paste your Anthropic API key";
  }

  async function loadClaudeSettings() {
    try {
      const data = await request("/api/settings/claude");
      if (!authenticated) return;
      canManageKey = data.canManage === true;
      byId("claude-key-settings").hidden = !canManageKey;
    } catch (error) {
      if (error.status === 401) return sessionExpired();
      if (!authenticated) return;
      byId("account-status").hidden = false;
      byId("account-status").textContent = "Claude key settings are unavailable. Reload the page to try again.";
    }
  }

  function setKeySaving(value) {
    keySaving = value;
    byId("claude-key-form").setAttribute("aria-busy", String(value));
    for (const id of ["claude-api-key", "claude-key-close", "claude-key-cancel"]) byId(id).disabled = value;
    byId("claude-key-save").disabled = value || !canManageKey;
    byId("claude-key-save").textContent = value ? "Verifying…" : "Verify and save";
  }

  function openClaudeKey() {
    if (!authenticated || !canManageKey || keySaving) return;
    clearClaudeKey();
    byId("claude-key-status").textContent = "";
    byId("claude-key-status").classList.remove("is-success");
    setKeySaving(false);
    byId("claude-key-dialog").showModal();
    byId("claude-api-key").focus();
  }

  function closeClaudeKey() {
    if (keySaving) return;
    clearClaudeKey();
    byId("claude-key-dialog").close();
  }

  async function saveClaudeKey(event) {
    event.preventDefault();
    if (!authenticated || !canManageKey || keySaving || !byId("claude-key-form").reportValidity()) return;
    const body = { apiKey: byId("claude-api-key").value.trim() };
    // Keep the secret only in this request, never in the form or browser storage.
    clearClaudeKey();
    byId("claude-key-status").classList.remove("is-success");
    if (!body.apiKey) {
      byId("claude-key-status").textContent = "Paste an Anthropic API key before saving.";
      return;
    }
    setKeySaving(true);
    byId("claude-key-status").textContent = "Verifying access with Anthropic…";
    try {
      const data = await request("/api/settings/claude", body, 25000);
      if (data.updated !== true) throw new Error("The update was not confirmed.");
      body.apiKey = "";
      if (!authenticated) return;
      byId("claude-key-status").textContent = "Key verified and updated for this server session. No analysis was started.";
      byId("claude-key-status").classList.add("is-success");
      try {
        // Refresh availability only; paid analysis still needs its normal explicit action.
        await assistant.refreshConfiguration();
      } catch {
        byId("claude-key-status").textContent = "Key updated. Research configuration could not refresh; reload the page to check it.";
      }
    } catch (error) {
      if (error.status === 401) return sessionExpired();
      if (error.status === 403) {
        canManageKey = false;
        byId("claude-key-settings").hidden = true;
      }
      // This endpoint returns sanitized diagnostics, never the submitted key or raw provider errors.
      byId("claude-key-status").textContent = error.message + (!error.status || error.status >= 500
        ? " The update is not confirmed. Paste the key again to retry."
        : "");
    } finally {
      body.apiKey = "";
      clearClaudeKey();
      setKeySaving(false);
    }
  }

  function sessionExpired() {
    if (expiring) return;
    expiring = true;
    authenticated = false;
    showPrivateContent(false);
    location.reload();
  }

  function init(callback) {
    onAuthenticated = callback;
    if (!initialized) {
      initialized = true;
      byId("auth-form").addEventListener("submit", submit);
      byId("auth-switch").addEventListener("click", () => {
        registerMode = !registerMode;
        byId("auth-password").value = "";
        byId("auth-confirm").value = "";
        setStatus("");
        renderForm();
      });
      byId("auth-retry").addEventListener("click", checkSession);
      byId("account-logout").addEventListener("click", logout);
      byId("claude-key-settings").addEventListener("click", openClaudeKey);
      byId("claude-key-close").addEventListener("click", closeClaudeKey);
      byId("claude-key-cancel").addEventListener("click", closeClaudeKey);
      byId("claude-key-form").addEventListener("submit", saveClaudeKey);
      byId("claude-key-dialog").addEventListener("cancel", (event) => {
        event.preventDefault();
        closeClaudeKey();
      });
      byId("claude-key-dialog").addEventListener("close", clearClaudeKey);
      window.addEventListener("pagehide", clearClaudeKey);
    }
    return checkSession();
  }

  return { init, isAuthenticated: () => authenticated, sessionExpired };
})();
