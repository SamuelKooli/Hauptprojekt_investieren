// Sales are immutable records; the server calculates their realized profit exactly.
const sales = (() => {
  const byId = (id) => document.getElementById(id);
  let selectedSymbol = "";
  let selectedQuote = null;
  let candidate = null;
  let submission = null;
  let uncertain = false;
  let saving = false;
  let initialized = false;
  let historyVersion = 0;

  async function request(url, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(url, { credentials: "same-origin", cache: "no-store", ...options, signal: controller.signal });
      if (response.status === 401) accountUI.sessionExpired();
      const data = await response.json();
      if (!response.ok) {
        const error = new Error(data.error || "The sale request could not be completed.");
        error.status = response.status;
        throw error;
      }
      return data;
    } catch (error) {
      if (error.name === "AbortError") throw new Error("The server did not respond. Please retry the same sale.");
      if (error instanceof TypeError || error instanceof SyntaxError) throw new Error("Cannot reach the server. Check your connection before retrying.");
      throw error;
    } finally { clearTimeout(timeout); }
  }

  function today() {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Europe/Zurich", year: "numeric", month: "2-digit", day: "2-digit"
    }).formatToParts(new Date());
    const value = (type) => parts.find((part) => part.type === type).value;
    return value("year") + "-" + value("month") + "-" + value("day");
  }

  function money(value, currency) {
    return new Intl.NumberFormat("en-US", { style: "currency", currency,
      minimumFractionDigits: 2, maximumFractionDigits: Number(value) > 0 && Number(value) < 1 ? 8 : 2 }).format(value);
  }

  function shares(value) {
    return new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 }).format(value);
  }

  function renderFormState() {
    for (const id of ["sale-quantity", "sale-price", "sale-fees", "sale-date"]) byId(id).disabled = saving || uncertain;
    for (const id of ["sale-close", "sale-cancel", "sale-submit"]) byId(id).disabled = saving;
    byId("sale-submit").textContent = saving ? "Recording…" : uncertain ? "Retry same sale" : "Record sale";
    byId("sale-form").setAttribute("aria-busy", String(saving));
  }

  function selectStock(symbol, quote) {
    selectedSymbol = symbol;
    selectedQuote = quote?.symbol === symbol ? quote : null;
    byId("record-sale").hidden = !portfolio.getPosition(symbol);
  }

  function openSale() {
    const position = portfolio.getPosition(selectedSymbol);
    if (!position && !uncertain) return;
    if (!uncertain) {
      candidate = { ...position };
      submission = null;
      byId("sale-form").reset();
      byId("sale-quantity").max = candidate.quantity;
      byId("sale-quantity").value = "";
      byId("sale-date").max = today();
      byId("sale-date").value = today();
      byId("sale-fees").value = "0";
      byId("sale-error").textContent = "";
      const quote = selectedQuote?.symbol === candidate.symbol ? selectedQuote : null;
      const hasQuote = quote && Number.isFinite(quote.price) && quote.price >= 0;
      const sameCurrency = hasQuote && quote.currency === candidate.currency;
      byId("sale-price").value = sameCurrency ? String(quote.price) : "";
      byId("sale-reference").textContent = hasQuote
        ? "Latest quote: " + money(quote.price, quote.currency) + ". " + (sameCurrency
          ? "The suggested price is editable; use your broker’s execution details."
          : "Enter the sale price and fees in " + candidate.currency + " from your broker’s statement.")
        : "Enter your actual sale price and fees in " + candidate.currency + " from your broker’s statement.";
    }
    byId("sale-stock").textContent = candidate.name + " · " + candidate.symbol;
    byId("sale-available").textContent = shares(candidate.quantity) + " shares available.";
    byId("sale-price-label").textContent = "Actual sale price (" + candidate.currency + ")";
    byId("sale-fees-label").textContent = "Sale fees (" + candidate.currency + ")";
    renderFormState();
    byId("sale-dialog").showModal();
    if (!uncertain) byId("sale-quantity").focus();
  }

  function closeSale() {
    if (saving) return;
    byId("sale-dialog").close();
    if (uncertain) {
      byId("sales-status").hidden = false;
      byId("sales-status").textContent = "The previous sale still needs confirmation. Reopen Record sale to retry the same record.";
    } else candidate = null;
  }

  async function loadHistory() {
    const version = ++historyVersion;
    try {
      const data = await request("/api/sales");
      if (version !== historyVersion) return;
      const rows = Array.isArray(data.sales) ? data.sales : [];
      byId("sale-history-count").textContent = rows.length + (rows.length === 1 ? " sale" : " sales");
      byId("sale-history-status").textContent = rows.length > 20
        ? "Showing the latest 20 sales. Earlier records remain saved."
        : rows.length ? "" : "Recorded sales and their realized profit or loss will appear here.";
      byId("sale-history-status").classList.remove("is-error");
      byId("sale-history-table-wrap").hidden = !rows.length;
      const body = byId("sale-history-rows");
      body.replaceChildren();
      for (const sale of rows.slice(0, 20)) {
        const row = document.createElement("tr");
        const date = sale.tradeDate || sale.soldAt || "";
        const values = [date, sale.symbol, shares(sale.quantity), money(sale.netProceeds, sale.currency),
          money(sale.realizedProfit, sale.currency)];
        values.forEach((value, index) => {
          const cell = document.createElement("td");
          cell.textContent = value;
          if (index === 1) cell.title = sale.name || sale.symbol;
          if (index === 4) cell.className = Number(sale.realizedProfit) < 0 ? "is-loss" : Number(sale.realizedProfit) > 0 ? "is-gain" : "";
          row.append(cell);
        });
        body.append(row);
      }
    } catch (error) {
      if (version !== historyVersion) return;
      byId("sale-history-status").textContent = error.message;
      byId("sale-history-status").classList.add("is-error");
    }
  }

  async function finishSale(sale) {
    saving = false;
    uncertain = false;
    submission = null;
    byId("sale-dialog").close();
    candidate = null;
    const label = Number(sale.realizedProfit) < 0 ? "Realized loss" : Number(sale.realizedProfit) > 0 ? "Realized gain" : "Realized P/L";
    const confirmation = "Recorded " + shares(sale.quantity) + " " + sale.symbol + ". " + label + ": " + money(sale.realizedProfit, sale.currency) + ".";
    byId("sales-status").hidden = false;
    byId("sales-status").textContent = confirmation;
    byId("sales-status").classList.remove("is-error");
    try {
      await portfolio.reload(sale.symbol);
    } catch {
      byId("sales-status").textContent = confirmation + " Reload the page to refresh your remaining shares.";
    }
    await loadHistory();
  }

  async function submit(event) {
    event.preventDefault();
    if (saving || !candidate) return;
    if (!uncertain && !byId("sale-form").reportValidity()) return;
    if (!submission) {
      submission = { requestId: crypto.randomUUID(), symbol: candidate.symbol, revision: candidate.revision,
        quantity: byId("sale-quantity").value, price: byId("sale-price").value,
        fees: byId("sale-fees").value, soldAt: byId("sale-date").value };
    }
    saving = true;
    byId("sale-error").textContent = "";
    renderFormState();
    try {
      const data = await request("/api/sales", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(submission) });
      await finishSale(data.sale);
    } catch (error) {
      // A lost response can hide a completed sale. Check the original ID before retrying.
      if (!error.status || error.status >= 500) {
        try {
          const data = await request("/api/sales");
          const saved = data.sales?.find((sale) => sale.requestId === submission.requestId || sale.id === submission.requestId);
          if (saved) return await finishSale(saved);
        } catch { /* The same UUID remains available for an explicit retry. */ }
        uncertain = true;
        byId("sale-error").textContent = error.message + " Retry to check the same sale; it will not be recorded twice.";
      } else {
        uncertain = false;
        submission = null;
        byId("sale-error").textContent = error.message;
        if (error.status === 404 || error.status === 409) {
          // A correction in another tab can change the quantity, cost or execution currency.
          try {
            await portfolio.reload(candidate.symbol);
            if (portfolio.getPosition(candidate.symbol)?.revision !== candidate.revision) {
              byId("sale-dialog").close();
              byId("sales-status").hidden = false;
              byId("sales-status").classList.add("is-error");
              byId("sales-status").textContent = "The holding changed. Review the current position before recording a sale.";
              candidate = null;
            }
          } catch {
            byId("sale-error").textContent = error.message + " Reload the page to see the current holding.";
          }
        }
      }
    } finally {
      saving = false;
      renderFormState();
    }
  }

  function init() {
    if (!initialized) {
      initialized = true;
      byId("record-sale").addEventListener("click", openSale);
      byId("sale-form").addEventListener("submit", submit);
      byId("sale-close").addEventListener("click", closeSale);
      byId("sale-cancel").addEventListener("click", closeSale);
      byId("sale-dialog").addEventListener("cancel", (event) => { event.preventDefault(); closeSale(); });
      byId("sale-history").addEventListener("toggle", () => { if (byId("sale-history").open) loadHistory(); });
    }
    loadHistory();
  }

  return { init, selectStock };
})();
