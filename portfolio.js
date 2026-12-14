// Search and saved positions are separate from chart rendering and animation.
const portfolio = (() => {
  const byId = (id) => document.getElementById(id);
  let positions = [];
  let hooks = {};
  let ready = false;
  let currencyRequest = null;
  let candidate = null;
  let saving = false;

  async function request(url, options = {}, controller = new AbortController()) {
    const timeout = setTimeout(() => controller.abort(), 25000);
    try {
      const response = await fetch(url, { ...options, signal: controller.signal, cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "The request could not be completed.");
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
    byId("portfolio-status").textContent = message;
    byId("portfolio-status").classList.toggle("is-error", failed);
  }

  async function openPosition(stock) {
    candidate = stock;
    byId("position-form").reset();
    byId("position-error").textContent = "";
    byId("position-market-price").textContent = "Loading…";
    byId("position-market-time").textContent = "Fetched automatically";
    byId("position-stock").textContent = stock.name + " · " + stock.symbol + " · " + stock.exchange;
    const dialog = byId("position-dialog");
    dialog.showModal();
    byId("position-quantity").focus();
    if (!motion.reduced.matches) {
      dialog.animate([{ opacity: 0, transform: "translateY(12px) scale(.98)" },
        { opacity: 1, transform: "translateY(0) scale(1)" }], { duration: 340, easing: "cubic-bezier(.22,1,.36,1)" });
    }

    // Use the trading currency as a suggestion, but preserve what the user types.
    currencyRequest?.abort();
    const controller = new AbortController();
    currencyRequest = controller;
    try {
      const quote = await request("/api/chart?" + new URLSearchParams({ symbol: stock.symbol, range: "1mo" }), {}, controller);
      if (dialog.open && candidate === stock) {
        byId("position-market-price").textContent = new Intl.NumberFormat("en-US", {
          style: "currency", currency: quote.currency,
          minimumFractionDigits: 2, maximumFractionDigits: quote.price > 0 && quote.price < 1 ? 8 : 2
        }).format(quote.price);
        byId("position-market-time").textContent = "Fetched automatically · May be delayed";
        if (!byId("position-currency").value) byId("position-currency").value = quote.currency;
      }
    } catch (error) {
      // The purchase currency remains editable when quote lookup is unavailable.
      if (dialog.open && candidate === stock) {
        byId("position-market-price").textContent = "Unavailable";
        byId("position-market-time").textContent = "Enter your own purchase details below.";
      }
    }
  }

  function closePosition() {
    if (saving) return;
    currencyRequest?.abort();
    candidate = null;
    byId("position-dialog").close();
  }

  function setSaving(value) {
    saving = value;
    byId("position-form").setAttribute("aria-busy", String(value));
    ["position-close", "position-cancel", "position-save", "position-quantity", "position-price", "position-currency"]
      .forEach((id) => { byId(id).disabled = value; });
    byId("position-save").textContent = value ? "Saving…" : "Save position";
  }

  async function savePosition(event) {
    event.preventDefault();
    if (saving || !candidate || !byId("position-form").reportValidity()) return;
    const body = {
      symbol: candidate.symbol,
      quantity: byId("position-quantity").value,
      averagePrice: byId("position-price").value,
      currency: byId("position-currency").value.trim().toUpperCase()
    };
    setSaving(true);
    byId("position-error").textContent = "";
    try {
      const data = await request("/api/positions", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
      });
      positions = [...positions.filter((position) => position.symbol !== data.position.symbol), data.position];
      setSaving(false);
      closePosition();
      stockSearch.close(true);
      hooks.onChange(positions, data.position.symbol);
      hooks.onSelect(data.position.symbol);
      setStatus(data.position.symbol + " added to your portfolio.");
    } catch (error) {
      byId("position-error").textContent = errorMessage(error);
    } finally {
      setSaving(false);
    }
  }

  async function init(callbacks) {
    hooks = callbacks;
    document.addEventListener("investment-goal-updated", (event) => {
      const updated = event.detail?.position;
      const existing = positions.find((position) => position.symbol === updated?.symbol);
      // Preserve references held by the chart and never change the selected stock.
      if (existing) Object.assign(existing, updated);
    });
    stockSearch.init({
      getPositions: () => positions,
      isReady: () => ready,
      onAdd: openPosition,
      onView: (symbol) => hooks.onSelect(symbol)
    });
    byId("position-close").addEventListener("click", closePosition);
    byId("position-cancel").addEventListener("click", closePosition);
    byId("position-dialog").addEventListener("cancel", (event) => {
      event.preventDefault();
      closePosition();
    });
    byId("position-currency").addEventListener("input", (event) => {
      event.target.value = event.target.value.toUpperCase();
    });
    byId("position-form").addEventListener("submit", savePosition);
    try {
      const data = await request("/api/positions");
      if (!Array.isArray(data.positions)) throw new Error("The portfolio could not be loaded.");
      positions = data.positions;
      ready = true;
      hooks.onChange(positions, positions[0]?.symbol);
      setStatus(positions.length ? positions.length + (positions.length === 1 ? " position saved." : " positions saved.") : "Search to add your first position.");
    } catch (error) {
      setStatus("Portfolio unavailable. Reload the page to try again.", true);
    }
    stockSearch.refresh();
  }

  return { init, getPosition: (symbol) => positions.find((position) => position.symbol === symbol) };
})();
