// Search owns its requests and keyboard selection. Portfolio saving stays in portfolio.js.
const stockSearch = (() => {
  const byId = (id) => document.getElementById(id);
  const cache = new Map();
  let callbacks;
  let results = [];
  let resultQuery = "";
  let activeIndex = -1;
  let state = "closed";
  let timer = 0;
  let controller = null;
  let requestNumber = 0;
  let restoringFocus = false;

  function updateInput() {
    const hasText = byId("stock-search").value.length > 0;
    byId("search-clear").hidden = !hasText;
    byId("search-shortcut").hidden = hasText;
  }

  function cancelRequest() {
    clearTimeout(timer);
    controller?.abort();
    controller = null;
    requestNumber++;
  }

  function setState(next, message) {
    state = next;
    const loading = next === "loading";
    byId("search-results").dataset.state = next;
    byId("search-results").setAttribute("aria-busy", String(loading));
    byId("search-spinner").hidden = !loading;
    byId("search-status").textContent = message;
    byId("search-status").classList.toggle("is-error", next === "error");
    byId("search-status").classList.toggle("is-silent", next === "results" && callbacks.isReady() && callbacks.getPositions().length < 30);
    byId("search-retry").hidden = next !== "error";
    byId("search-count").hidden = next !== "results";
    byId("search-count").textContent = results.length + (results.length === 1 ? " result" : " results");
    const suggestion = next === "results" ? results[0]?.matchedQuery : null;
    byId("search-suggestion").hidden = !suggestion;
    byId("search-suggestion").textContent = suggestion ? "Similar matches for “" + suggestion + "”" : "";
  }

  function open() {
    const popup = byId("search-results");
    const wasHidden = popup.hidden;
    popup.hidden = false;
    byId("stock-search").setAttribute("aria-expanded", "true");
    if (wasHidden && !motion.reduced.matches) {
      popup.animate([{ opacity: 0, transform: "translateY(-5px)" },
        { opacity: 1, transform: "translateY(0)" }], { duration: 220, easing: "cubic-bezier(.22,1,.36,1)" });
    }
  }

  function close(clear = false) {
    cancelRequest();
    activeIndex = -1;
    byId("stock-search").removeAttribute("aria-activedescendant");
    byId("stock-search").setAttribute("aria-expanded", "false");
    setState("closed", "");
    byId("search-results").hidden = true;
    if (clear) byId("stock-search").value = "";
    updateInput();
  }

  function focusInput() {
    restoringFocus = true;
    byId("stock-search").focus();
    restoringFocus = false;
  }

  function setActive(index, scroll = false) {
    const buttons = [...byId("search-results-list").querySelectorAll("button")];
    activeIndex = buttons[index] && !buttons[index].disabled ? index : -1;
    buttons.forEach((button, position) => button.setAttribute("aria-selected", String(position === activeIndex)));
    const selected = buttons[activeIndex];
    if (!selected) return byId("stock-search").removeAttribute("aria-activedescendant");
    byId("stock-search").setAttribute("aria-activedescendant", selected.id);
    if (scroll) {
      // Scroll the result list only; keyboard navigation must not move the page.
      const list = byId("search-results-list");
      const row = selected.getBoundingClientRect();
      const bounds = list.getBoundingClientRect();
      if (row.top < bounds.top) list.scrollTop -= bounds.top - row.top;
      if (row.bottom > bounds.bottom) list.scrollTop += row.bottom - bounds.bottom;
    }
  }

  function highlight(element, text) {
    const start = text.toLowerCase().indexOf(resultQuery.toLowerCase());
    if (start < 0 || !resultQuery) { element.textContent = text; return; }
    const match = document.createElement("mark");
    match.className = "query-match";
    match.textContent = text.slice(start, start + resultQuery.length);
    element.append(document.createTextNode(text.slice(0, start)), match,
      document.createTextNode(text.slice(start + resultQuery.length)));
  }

  function activate(index) {
    const button = byId("search-results-list").querySelectorAll("button")[index];
    if (!button || button.disabled) return;
    setActive(index);
    const stock = results[index];
    if (callbacks.getPositions().some((position) => position.symbol === stock.symbol)) {
      close(true);
      callbacks.onView(stock.symbol);
    } else callbacks.onAdd(stock);
  }

  function renderResults(animate = false) {
    const previousSymbol = results[activeIndex]?.symbol;
    const list = byId("search-results-list");
    list.replaceChildren();
    const positions = callbacks.getPositions();
    results.forEach((stock, index) => {
      const owned = positions.some((position) => position.symbol === stock.symbol);
      const limited = !owned && positions.length >= 30;
      const row = document.createElement("li");
      row.className = "search-result";
      row.setAttribute("role", "presentation");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "search-result-button";
      button.id = "stock-search-option-" + index;
      button.setAttribute("role", "option");
      button.setAttribute("aria-selected", "false");
      button.tabIndex = -1;
      button.disabled = !callbacks.isReady() || limited;
      button.setAttribute("aria-label", stock.name + ", " + stock.symbol + ", " + stock.exchange +
        (stock.matchedQuery ? ", similar match for " + stock.matchedQuery : "") +
        (owned ? ", view saved position" : limited ? ", portfolio limit reached" : ", add position"));

      const icon = document.createElement("span");
      icon.className = "result-monogram";
      icon.setAttribute("aria-hidden", "true");
      icon.textContent = stock.symbol.slice(0, 2);
      const info = document.createElement("span");
      info.className = "search-result-info";
      const heading = document.createElement("span");
      heading.className = "result-heading";
      const symbol = document.createElement("strong");
      symbol.className = "result-symbol";
      highlight(symbol, stock.symbol);
      const exchange = document.createElement("span");
      exchange.className = "result-exchange";
      exchange.textContent = stock.exchange;
      heading.append(symbol, exchange);
      const name = document.createElement("span");
      name.className = "result-name";
      name.title = stock.name;
      highlight(name, stock.name);
      info.append(heading, name);
      if (stock.matchedQuery) {
        const similar = document.createElement("span");
        similar.className = "result-similar";
        similar.textContent = "Similar match";
        info.append(similar);
      }
      if (owned) {
        const badge = document.createElement("span");
        badge.className = "result-owned";
        badge.textContent = "In portfolio";
        info.append(badge);
      }
      const action = document.createElement("span");
      action.className = "result-action";
      action.textContent = owned ? "View" : limited ? "Full" : "Add";
      button.append(icon, info, action);
      button.addEventListener("click", () => activate(index));
      button.addEventListener("focus", () => setActive(index));
      button.addEventListener("pointermove", () => setActive(index));
      row.append(button);
      list.append(row);
      if (animate && !motion.reduced.matches) {
        row.animate([{ opacity: 0, transform: "translateY(4px)" }, { opacity: 1, transform: "translateY(0)" }],
          { duration: 200, delay: index * 18, fill: "backwards", easing: "cubic-bezier(.22,1,.36,1)" });
      }
    });
    const buttons = [...list.querySelectorAll("button")];
    const previous = results.findIndex((stock) => stock.symbol === previousSymbol);
    setActive(previous >= 0 && !buttons[previous].disabled ? previous : buttons.findIndex((button) => !button.disabled));
  }

  function showResults(matches, query, animate) {
    results = matches;
    resultQuery = query;
    activeIndex = -1;
    renderResults(animate);
    const message = !callbacks.isReady() ? "Your portfolio must load before you can add a stock."
      : callbacks.getPositions().length >= 30 ? "Portfolio limit reached. You can still view saved stocks."
      : results.length + (results.length === 1 ? " stock found." : " stocks found.") +
        (results[0]?.matchedQuery ? " Similar matches for " + results[0].matchedQuery + "." : "");
    setState(results.length ? "results" : "empty", results.length ? message : "No stocks found. Try the company name or its ticker symbol.");
  }

  async function search(force = false) {
    cancelRequest();
    const query = byId("stock-search").value.trim();
    results = [];
    activeIndex = -1;
    byId("stock-search").removeAttribute("aria-activedescendant");
    byId("search-results-list").replaceChildren();
    updateInput();
    open();
    if (!query) {
      results = [];
      byId("search-results-list").replaceChildren();
      setState("idle", "Find a stock by company name or ticker symbol.");
      return;
    }
    const key = query.toLowerCase();
    const cached = cache.get(key);
    if (!force && cached && Date.now() - cached.time < 60000) {
      showResults(cached.results, query, false);
      return;
    }
    const number = requestNumber;
    const request = new AbortController();
    controller = request;
    const timeout = setTimeout(() => request.abort(), 25000);
    setState("loading", "Searching stocks…");
    try {
      const response = await fetch("/api/search?" + new URLSearchParams({ q: query }), { signal: request.signal, cache: "no-store" });
      if (response.status === 401) accountUI.sessionExpired();
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Stock search is unavailable.");
      if (number !== requestNumber) return;
      if (!Array.isArray(data.results)) throw new Error("Search returned an incomplete response.");
      cache.delete(key);
      cache.set(key, { results: data.results, time: Date.now() });
      while (cache.size > 20) cache.delete(cache.keys().next().value);
      showResults(data.results, query, true);
    } catch (error) {
      if (number !== requestNumber) return;
      const message = request.signal.aborted ? "Search timed out. Please try again."
        : error instanceof TypeError || error instanceof SyntaxError ? "Search could not connect. Check your connection and try again." : error.message;
      setState("error", message);
    } finally {
      clearTimeout(timeout);
      if (number === requestNumber) controller = null;
    }
  }

  function scheduleSearch() {
    cancelRequest();
    results = [];
    activeIndex = -1;
    byId("stock-search").removeAttribute("aria-activedescendant");
    byId("search-results-list").replaceChildren();
    updateInput();
    if (!byId("stock-search").value.trim()) return search();
    open();
    const cached = cache.get(byId("stock-search").value.trim().toLowerCase());
    if (cached && Date.now() - cached.time < 60000) return search();
    setState("loading", "Searching stocks…");
    timer = setTimeout(search, 240);
  }

  function handleKeys(event) {
    if (event.isComposing) return;
    const input = byId("stock-search");
    if (event.key === "Escape") {
      event.preventDefault();
      close();
      focusInput();
    } else if (event.key === "Tab" && event.target === input) close();
    else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (byId("search-results").hidden) { search(); return; }
      const buttons = [...byId("search-results-list").querySelectorAll("button")];
      const enabled = buttons.map((button, index) => button.disabled ? -1 : index).filter((index) => index >= 0);
      if (!enabled.length) return;
      const direction = event.key === "ArrowDown" ? 1 : -1;
      const position = enabled.indexOf(activeIndex);
      setActive(enabled[(position + direction + enabled.length) % enabled.length], true);
      focusInput();
    } else if (event.key === "Enter" && event.target !== byId("search-close") && event.target !== byId("search-clear") && event.target !== byId("search-retry")) {
      event.preventDefault();
      if (state === "results") activate(activeIndex);
      else if (!controller) search(true);
    }
  }

  function init(options) {
    callbacks = options;
    const input = byId("stock-search");
    input.addEventListener("input", (event) => { if (!event.isComposing) scheduleSearch(); });
    input.addEventListener("compositionend", scheduleSearch);
    input.addEventListener("focus", () => {
      if (restoringFocus) return;
      // Returning from the purchase dialog keeps the selected search result.
      if (!byId("search-results").hidden && state === "results" && input.value.trim() === resultQuery) return;
      search();
    });
    byId("search-clear").addEventListener("click", () => { input.value = ""; focusInput(); scheduleSearch(); });
    byId("search-close").addEventListener("click", () => { close(); focusInput(); });
    byId("search-retry").addEventListener("click", () => search(true));
    document.querySelector(".stock-search").addEventListener("keydown", handleKeys);
    document.addEventListener("pointerdown", (event) => {
      if (!event.target.closest(".stock-search") && !byId("position-dialog").open) close();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey || document.querySelector("dialog[open]") ||
          event.target.closest("input, textarea, select, [contenteditable]")) return;
      event.preventDefault();
      input.focus();
      input.select();
    });
  }

  function refresh() {
    if (state !== "results") return;
    renderResults();
    const message = !callbacks.isReady() ? "Your portfolio must load before you can add a stock."
      : callbacks.getPositions().length >= 30 ? "Portfolio limit reached. You can still view saved stocks."
      : results.length + (results.length === 1 ? " stock found." : " stocks found.");
    setState("results", message);
  }

  return { init, close, refresh };
})();
