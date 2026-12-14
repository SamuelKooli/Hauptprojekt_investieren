// Home view: every holding in one table, so value, gain and concentration can be
// compared at a glance. Quotes come from the same cached /api/chart endpoint as the chart.
const holdings = (() => {
  const byId = (id) => document.getElementById(id);
  const quotes = new Map();
  const CONCURRENCY = 3;
  let positions = [];
  let generation = 0;
  let onSelect = () => {};

  const percent = new Intl.NumberFormat("en-US", {
    style: "percent", minimumFractionDigits: 1, maximumFractionDigits: 1, signDisplay: "exceptZero"
  });
  const weightFormat = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 0 });

  function money(value, currency, { sign = false, compact = false } = {}) {
    try {
      return new Intl.NumberFormat("en-US", {
        style: "currency", currency, signDisplay: sign ? "exceptZero" : "auto",
        notation: compact ? "compact" : "standard",
        minimumFractionDigits: compact ? 0 : 2,
        maximumFractionDigits: compact ? 1 : (Math.abs(value) > 0 && Math.abs(value) < 1 ? 4 : 2)
      }).format(value);
    } catch {
      return value.toFixed(2) + " " + currency;
    }
  }

  function tone(value) {
    if (!Number.isFinite(value) || value === 0) return "is-flat";
    return value > 0 ? "is-up" : "is-down";
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // One row of derived numbers per holding. Gains need the purchase and quote currency
  // to match: there is no exchange-rate source, so nothing is silently converted.
  function rowFor(position) {
    const entry = quotes.get(position.symbol);
    const data = entry?.data;
    const quantity = Number(position.quantity);
    const row = { position, data, error: entry?.error, loading: !entry };
    if (!data) return row;
    row.currency = data.currency;
    row.value = quantity * data.price;
    row.today = Number.isFinite(data.change) ? quantity * data.change : null;
    row.todayPercent = Number.isFinite(data.changePercent) ? data.changePercent / 100 : null;
    const closes = (data.points || []).map((point) => point.close).filter(Number.isFinite);
    row.closes = closes;
    row.month = closes.length > 1 && closes[0] ? data.price / closes[0] - 1 : null;
    if (position.currency === data.currency) {
      row.cost = Number(position.costBasis);
      row.gain = row.value - row.cost;
      row.gainPercent = row.cost ? row.gain / row.cost : null;
    }
    return row;
  }

  function sparkline(closes, className) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 80 24");
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "spark " + className);
    if (closes.length < 2) return svg;
    const low = Math.min(...closes);
    const high = Math.max(...closes);
    const span = high - low || 1;
    const points = closes.map((close, index) =>
      (index / (closes.length - 1) * 80).toFixed(2) + "," + (22 - (close - low) / span * 20).toFixed(2));
    const line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    line.setAttribute("points", points.join(" "));
    svg.append(line);
    return svg;
  }

  function cell(className, ...children) {
    const td = element("td", className);
    td.append(...children);
    return td;
  }

  function stacked(main, sub, className = "") {
    const wrap = element("div", "stack " + className);
    wrap.append(element("span", "main", main));
    if (sub) wrap.append(element("span", "sub", sub));
    return wrap;
  }

  function renderRow(row, groupValue) {
    const { position, data } = row;
    const tr = element("tr", "holding-row");
    tr.dataset.symbol = position.symbol;

    const name = element("button", "holding-name");
    name.type = "button";
    name.title = "Open " + position.symbol + " chart";
    name.append(element("strong", "", position.symbol), element("span", "", position.name));
    const shares = new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 }).format(position.quantity);
    tr.append(cell("col-name", name, element("span", "holding-shares", shares + " shares")));

    if (!data) {
      const message = row.loading ? "Loading quote…" : (row.error || "No quote available");
      const td = cell("holding-missing", element("span", "", message));
      td.colSpan = 6;
      tr.append(td);
      return tr;
    }

    tr.append(cell("num", stacked(money(data.price, data.currency), data.stale ? "saved quote" : "")));
    tr.append(cell("num " + tone(row.todayPercent), stacked(
      row.todayPercent === null ? "—" : percent.format(row.todayPercent),
      row.today === null ? "" : money(row.today, data.currency, { sign: true }))));

    const trend = element("div", "trend");
    trend.append(sparkline(row.closes, tone(row.month)),
      element("span", "num " + tone(row.month), row.month === null ? "—" : percent.format(row.month)));
    tr.append(cell("col-trend", trend));

    tr.append(cell("num", stacked(money(row.value, data.currency))));

    if (row.gain === undefined) {
      const td = cell("num is-flat", stacked("—", "bought in " + position.currency));
      td.title = "Purchase currency (" + position.currency + ") differs from the quote currency (" +
        data.currency + "). Gain is not converted.";
      tr.append(td);
    } else {
      tr.append(cell("num " + tone(row.gain), stacked(money(row.gain, data.currency, { sign: true }),
        row.gainPercent === null ? "" : percent.format(row.gainPercent))));
    }

    const share = groupValue ? row.value / groupValue : 0;
    const bar = element("div", "weight-bar");
    bar.append(element("span"));
    bar.firstChild.style.width = Math.max(1, share * 100).toFixed(1) + "%";
    const weight = element("div", "weight");
    weight.append(bar, element("span", "num", weightFormat.format(share)));
    tr.append(cell("col-weight", weight));

    tr.addEventListener("click", (event) => {
      if (event.target.closest("button") && event.target.closest("button") !== name) return;
      onSelect(position.symbol);
    });
    return tr;
  }

  // Values in different currencies cannot be added up, so each quote currency gets
  // its own totals. Weights are shares of that currency's total.
  function render() {
    const table = byId("holdings-table");
    const summary = byId("holdings-summary");
    if (!table) return;
    byId("holdings").hidden = !positions.length;
    if (!positions.length) return;

    const rows = positions.map(rowFor);
    const groups = new Map();
    for (const row of rows.filter((item) => item.data)) {
      if (!groups.has(row.currency)) groups.set(row.currency, []);
      groups.get(row.currency).push(row);
    }
    const pending = rows.filter((row) => !row.data);
    const bodies = [];
    const cards = [];
    const multiCurrency = groups.size > 1;
    byId("holdings-weight-head").textContent = multiCurrency ? "Weight in currency" : "Weight";

    for (const [currency, group] of [...groups].sort((a, b) => b[1].length - a[1].length)) {
      group.sort((a, b) => b.value - a.value);
      const value = group.reduce((sum, row) => sum + row.value, 0);
      const today = group.reduce((sum, row) => sum + (row.today || 0), 0);
      const comparable = group.filter((row) => row.gain !== undefined);
      const cost = comparable.reduce((sum, row) => sum + row.cost, 0);
      const gain = comparable.reduce((sum, row) => sum + row.gain, 0);
      const previous = value - today;

      const tbody = element("tbody");
      group.forEach((row) => tbody.append(renderRow(row, value)));
      const total = element("tr", "holding-total");
      const label = element("td", "col-name", multiCurrency ? "Total " + currency : "Total");
      const todayCell = cell("num " + tone(today), stacked(previous ? percent.format(today / previous) : "—",
        money(today, currency, { sign: true })));
      const filler = element("td", "col-trend");
      const valueCell = cell("num", stacked(money(value, currency)));
      const gainCell = comparable.length
        ? cell("num " + tone(gain), stacked(money(gain, currency, { sign: true }), cost ? percent.format(gain / cost) : ""))
        : cell("num is-flat", stacked("—"));
      total.append(label, element("td"), todayCell, filler, valueCell, gainCell, element("td", "col-weight"));
      tbody.append(total);
      bodies.push(tbody);

      cards.push(summaryCard(currency, value, today, previous, gain, cost, comparable.length < group.length));
    }
    if (pending.length) {
      const tbody = element("tbody", "holding-pending");
      pending.forEach((row) => tbody.append(renderRow(row, 0)));
      bodies.push(tbody);
    }
    table.querySelectorAll("tbody").forEach((body) => body.remove());
    table.append(...bodies);
    summary.replaceChildren(...cards);

    const missing = rows.filter((row) => !row.loading && !row.data).length;
    const loading = rows.filter((row) => row.loading).length;
    byId("holdings-note").textContent = loading
      ? "Loading " + loading + " of " + rows.length + " quotes…"
      : (missing ? missing + " quote" + (missing > 1 ? "s" : "") + " unavailable — totals exclude " + (missing > 1 ? "them" : "it") + "." : "");
  }

  function summaryCard(currency, value, today, previous, gain, cost, partialGain) {
    const card = element("dl", "holdings-kpis");
    const add = (label, main, sub, className = "") => {
      const item = element("div", className);
      item.append(element("dt", "", label), element("dd", "", main));
      if (sub) item.lastChild.append(element("small", "", sub));
      card.append(item);
    };
    add("Market value" + (currency ? " · " + currency : ""), money(value, currency));
    add("Today", money(today, currency, { sign: true }), previous ? percent.format(today / previous) : "", tone(today));
    if (cost) {
      add("Gain since purchase", money(gain, currency, { sign: true }),
        percent.format(gain / cost) + (partialGain ? " · excl. other-currency buys" : ""), tone(gain));
    }
    return card;
  }

  async function fetchQuote(symbol, run) {
    try {
      const response = await fetch("/api/chart?" + new URLSearchParams({ symbol, range: "1mo" }), { cache: "no-store" });
      if (response.status === 401) accountUI.sessionExpired();
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Quote unavailable");
      if (!Number.isFinite(data.price)) throw new Error("Incomplete quote");
      if (run === generation) quotes.set(symbol, { data });
    } catch (error) {
      // Keep an older quote on a failed refresh; only show an error when there is none.
      if (run === generation && !quotes.get(symbol)?.data) {
        quotes.set(symbol, { error: error instanceof TypeError ? "Server unreachable" : error.message });
      }
    }
    if (run === generation) render();
  }

  async function refresh() {
    if (!positions.length || location.protocol === "file:") return;
    const run = ++generation;
    const queue = positions.map((position) => position.symbol);
    const worker = async () => {
      while (queue.length && run === generation) await fetchQuote(queue.shift(), run);
    };
    await Promise.all(Array.from({ length: CONCURRENCY }, worker));
  }

  function update(nextPositions) {
    const symbols = new Set(nextPositions.map((position) => position.symbol));
    for (const symbol of [...quotes.keys()]) if (!symbols.has(symbol)) quotes.delete(symbol);
    const needsFetch = nextPositions.some((position) => !quotes.has(position.symbol));
    positions = nextPositions;
    render();
    if (needsFetch) refresh();
  }

  function init({ select }) {
    onSelect = select;
  }

  return { init, update, refresh };
})();
