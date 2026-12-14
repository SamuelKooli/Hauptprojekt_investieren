// Search and saved positions are separate from chart rendering and animation.
const portfolio = (() => {
  const byId = (id) => document.getElementById(id);
  let positions = [];
  let hooks = {};
  let ready = false;
  let currencyRequest = null;
  let candidate = null;
  let saving = false;
  let mode = "add";
  let action = "";
  let removalVisible = false;
  let needsReload = false;
  let reloadVersion = 0;

  async function request(url, options = {}, controller = new AbortController()) {
    const timeout = setTimeout(() => controller.abort(), 25000);
    try {
      const response = await fetch(url, { ...options, signal: controller.signal, cache: "no-store" });
      if (response.status === 401) accountUI.sessionExpired();
      const data = await response.json();
      if (!response.ok) {
        const error = new Error(data.error || "The request could not be completed.");
        error.status = response.status;
        throw error;
      }
      return data;
    } finally {
      clearTimeout(timeout);
    }
  }

  function errorMessage(error) {
    if (error.name === "AbortError") return "The request timed out. Please try again.";
    if (error instanceof TypeError || error instanceof SyntaxError) {
      return "Cannot reach the service. Check the server and your connection, then try again.";
    }
    return error.message;
  }

  function setStatus(message, failed = false) {
    byId("portfolio-status").classList.remove("is-loading");
    byId("portfolio-status").textContent = message;
    byId("portfolio-status").classList.toggle("is-error", failed);
    byId("portfolio-retry").hidden = !failed;
  }

  async function openPosition(stock, editing = false) {
    if (saving) return;
    // Keep the original revision, even if a goal update changes the live position.
    candidate = { ...stock };
    const openedPosition = candidate;
    mode = editing ? "edit" : "add";
    removalVisible = false;
    needsReload = false;
    currencyRequest?.abort();
    byId("position-form").reset();
    byId("position-error").textContent = "";
    byId("position-reload").hidden = true;
    byId("position-title").textContent = editing ? "Edit position" : "Add position";
    byId("position-description").textContent = editing
      ? "Correct your saved shares, average cost or purchase currency. To record a real sale and its profit, use Record sale."
      : "Enter the shares you own and what you paid for them.";
    byId("position-market-reference").hidden = editing;
    byId("position-removal").hidden = !editing;
    if (editing) fillSavedValues(candidate);
    byId("position-market-price").textContent = "Loading…";
    byId("position-market-time").textContent = "Fetched automatically";
    byId("position-stock").textContent = [stock.name, stock.symbol, stock.exchange].filter(Boolean).join(" · ");
    renderControls();
    const dialog = byId("position-dialog");
    dialog.showModal();
    byId("position-quantity").focus();
    if (!motion.reduced.matches) {
      dialog.animate([{ opacity: 0, transform: "translateY(12px) scale(.98)" },
        { opacity: 1, transform: "translateY(0) scale(1)" }], { duration: 340, easing: "cubic-bezier(.22,1,.36,1)" });
    }

    // Corrections use saved values and do not need another market-data request.
    if (editing) return;
    // Use the trading currency as a suggestion, but preserve what the user types.
    const controller = new AbortController();
    currencyRequest = controller;
    try {
      const quote = await request("/api/chart?" + new URLSearchParams({ symbol: stock.symbol, range: "1mo" }), {}, controller);
      if (dialog.open && candidate === openedPosition) {
        byId("position-market-price").textContent = new Intl.NumberFormat("en-US", {
          style: "currency", currency: quote.currency,
          minimumFractionDigits: 2, maximumFractionDigits: quote.price > 0 && quote.price < 1 ? 8 : 2
        }).format(quote.price);
        byId("position-market-time").textContent = "Fetched automatically · May be delayed";
        if (!byId("position-currency").value) byId("position-currency").value = quote.currency;
      }
    } catch (error) {
      // The purchase currency remains editable when quote lookup is unavailable.
      if (dialog.open && candidate === openedPosition) {
        byId("position-market-price").textContent = "Unavailable";
        byId("position-market-time").textContent = "Enter your own purchase details below.";
      }
    }
  }

  function fillSavedValues(position) {
    byId("position-quantity").value = position.quantity;
    byId("position-price").value = position.averagePrice;
    byId("position-currency").value = position.currency;
  }

  function editPosition() {
    const position = positions.find((item) => item.symbol === byId("stock-symbol").textContent);
    if (position) openPosition(position, true);
  }

  function closePosition() {
    if (saving) return;
    currencyRequest?.abort();
    candidate = null;
    byId("position-dialog").close();
  }

  function renderControls() {
    const locked = saving || needsReload || removalVisible;
    byId("position-form").setAttribute("aria-busy", String(saving));
    ["position-quantity", "position-price", "position-currency", "position-save"]
      .forEach((id) => { byId(id).disabled = locked; });
    ["position-close", "position-cancel", "position-remove-cancel", "position-reload"]
      .forEach((id) => { byId(id).disabled = saving; });
    byId("position-remove").disabled = saving || needsReload;
    byId("position-remove-confirm").disabled = saving || needsReload;
    byId("position-remove").hidden = removalVisible;
    byId("position-remove").setAttribute("aria-expanded", String(removalVisible));
    byId("position-remove-confirmation").hidden = !removalVisible;
    byId("position-save").textContent = action === "save" ? "Saving…" : mode === "edit" ? "Save changes" : "Save position";
    byId("position-remove-confirm").textContent = action === "remove" ? "Removing…" : "Remove position";
    byId("position-reload").textContent = action === "reload" ? "Reloading…" : "Reload saved values";
  }

  function setSaving(value, nextAction = "save") {
    saving = value;
    action = value ? nextAction : "";
    renderControls();
  }

  function requireSavedValues(message) {
    needsReload = true;
    removalVisible = false;
    byId("position-error").textContent = message;
    byId("position-reload").hidden = false;
    renderControls();
  }

  function handleCorrectionError(error) {
    if (error.status === 401) return;
    if (error.status === 404 || error.status === 409) {
      requireSavedValues("This saved position changed or was removed. Reload its saved values before making another correction.");
    } else if (!error.status || error.status >= 500) {
      requireSavedValues(errorMessage(error) + " The result is not confirmed. Reload saved values before trying again.");
    } else byId("position-error").textContent = errorMessage(error);
  }

  async function savePosition(event) {
    event.preventDefault();
    if (saving || needsReload || removalVisible || !candidate || !byId("position-form").reportValidity()) return;
    const body = {
      quantity: byId("position-quantity").value,
      averagePrice: byId("position-price").value,
      currency: byId("position-currency").value.trim().toUpperCase()
    };
    const editing = mode === "edit";
    if (editing) body.revision = candidate.revision;
    else body.symbol = candidate.symbol;
    setSaving(true);
    byId("position-error").textContent = "";
    try {
      const data = await request("/api/positions" + (editing ? "/" + encodeURIComponent(candidate.symbol) : ""), {
        method: editing ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
      });
      if (!data.position?.symbol) throw new Error("The server returned an incomplete position.");
      reloadVersion++;
      const alreadySaved = positions.some((position) => position.symbol === data.position.symbol);
      positions = alreadySaved ? positions.map((position) => position.symbol === data.position.symbol ? data.position : position)
        : [...positions, data.position];
      setSaving(false);
      closePosition();
      stockSearch.close(true);
      hooks.onChange(positions, data.position.symbol);
      hooks.onSelect(data.position.symbol, { view: editing ? null : "chart" });
      const message = data.position.symbol + (editing ? " corrected. No sale or profit was recorded." : " added to your portfolio.");
      setStatus(message);
    } catch (error) {
      if (editing) handleCorrectionError(error);
      else byId("position-error").textContent = errorMessage(error);
    } finally {
      setSaving(false);
    }
  }

  function showRemoval(visible) {
    if (saving || needsReload || !candidate || mode !== "edit") return;
    removalVisible = visible;
    byId("position-error").textContent = "";
    byId("position-remove-description").textContent = "Remove " + candidate.symbol
      + " from your portfolio? This removes the holding without recording a sale. Past gains and losses stay in Sale history.";
    renderControls();
    byId(visible ? "position-remove-cancel" : "position-remove").focus();
  }

  async function removePosition() {
    if (saving || needsReload || !removalVisible || !candidate) return;
    const symbol = candidate.symbol;
    setSaving(true, "remove");
    byId("position-error").textContent = "";
    try {
      await request("/api/positions/" + encodeURIComponent(symbol), {
        method: "DELETE", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision: candidate.revision })
      });
      reloadVersion++;
      positions = positions.filter((position) => position.symbol !== symbol);
      setSaving(false);
      closePosition();
      hooks.onChange(positions, positions[0]?.symbol);
      stockSearch.refresh();
      setStatus(symbol + " removed. Sale history is unchanged.");
    } catch (error) {
      handleCorrectionError(error);
    } finally { setSaving(false); }
  }

  async function reloadSavedValues() {
    if (saving || !candidate) return;
    const symbol = candidate.symbol;
    setSaving(true, "reload");
    try {
      await reload(symbol);
      const saved = positions.find((position) => position.symbol === symbol);
      if (!saved) {
        setSaving(false);
        closePosition();
        setStatus(symbol + " is no longer in your saved portfolio.");
        return;
      }
      candidate = { ...saved };
      fillSavedValues(candidate);
      needsReload = false;
      removalVisible = false;
      byId("position-reload").hidden = true;
      byId("position-error").textContent = "Saved values reloaded. Review them before making a correction.";
    } catch (error) {
      byId("position-error").textContent = errorMessage(error) + " Saved values could not be checked. Please try again.";
    } finally { setSaving(false); }
  }

  async function init(callbacks) {
    hooks = callbacks;
    document.addEventListener("investment-goal-updated", (event) => {
      const updated = event.detail?.position;
      const existing = positions.find((position) => position.symbol === updated?.symbol);
      if (!existing) return;
      const directSave = Object.prototype.hasOwnProperty.call(event.detail, "previousRevision");
      if (directSave && existing.revision !== event.detail.previousRevision && existing.revision !== updated.revision) {
        // A late goal response must not overwrite a newer holding correction.
        reload().catch(() => {});
        return;
      }
      const newerGoal = Number(updated.goalVersion) > Number(existing.goalVersion);
      if (newerGoal || (directSave && updated.goalVersion === existing.goalVersion)) {
        existing.investmentGoal = updated.investmentGoal;
        existing.goalVersion = updated.goalVersion;
        if (directSave) existing.revision = updated.revision;
      }
    });
    stockSearch.init({
      getPositions: () => positions,
      isReady: () => ready,
      onAdd: openPosition,
      onView: (symbol) => hooks.onSelect(symbol, { view: "chart" })
    });
    byId("position-close").addEventListener("click", closePosition);
    byId("position-cancel").addEventListener("click", closePosition);
    byId("position-edit").addEventListener("click", editPosition);
    byId("position-remove").addEventListener("click", () => showRemoval(true));
    byId("position-remove-cancel").addEventListener("click", () => showRemoval(false));
    byId("position-remove-confirm").addEventListener("click", removePosition);
    byId("position-reload").addEventListener("click", reloadSavedValues);
    byId("portfolio-retry").addEventListener("click", async () => {
      byId("portfolio-retry").disabled = true;
      try { await reload(undefined, !ready); } catch { /* The error and retry control remain visible. */ }
      finally { byId("portfolio-retry").disabled = false; }
    });
    byId("position-dialog").addEventListener("cancel", (event) => {
      event.preventDefault();
      closePosition();
    });
    byId("position-currency").addEventListener("input", (event) => {
      event.target.value = event.target.value.toUpperCase();
    });
    byId("position-form").addEventListener("submit", savePosition);
    await reload(undefined, true).catch(() => {});
  }

  async function reload(preferredSymbol, firstLoad = false) {
    const version = ++reloadVersion;
    try {
      const data = await request("/api/positions");
      if (version !== reloadVersion) return;
      if (!Array.isArray(data.positions)) throw new Error("The portfolio could not be loaded.");
      positions = data.positions;
      ready = true;
      if (firstLoad || (preferredSymbol && !positions.some((position) => position.symbol === preferredSymbol))) {
        preferredSymbol = positions[0]?.symbol;
      }
      hooks.onChange(positions, preferredSymbol);
      setStatus(positions.length ? positions.length + (positions.length === 1 ? " position saved." : " positions saved.") : "Search to add your first position.");
    } catch (error) {
      if (version === reloadVersion) {
        const message = "Portfolio unavailable. Try Reload portfolio.";
        setStatus(message, true);
        hooks.onLoadError?.(message);
      }
      throw error;
    } finally {
      stockSearch.refresh();
    }
  }

  return { init, reload, getPosition: (symbol) => positions.find((position) => position.symbol === symbol) };
})();
