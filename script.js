// Exploration stocks are not holdings. Saved positions are loaded from SQLite.
const exploreStocks = [
  { symbol: "AAPL", name: "Apple" },
  { symbol: "MSFT", name: "Microsoft" },
  { symbol: "NVDA", name: "NVIDIA" },
  { symbol: "AMZN", name: "Amazon" },
  { symbol: "GOOGL", name: "Alphabet" }
];
let stocks = [...exploreStocks];

const byId = (id) => document.getElementById(id);
const rangeButtons = document.querySelectorAll("[data-range]");
let selectedIndex = 0;
let selectedRange = "1mo";
let pendingRequest = null;
let requestNumber = 0;
let currentChart = null;

// A native select keeps all company names available without a permanent list.
function renderStockOptions() {
  const select = byId("stock-select");
  select.replaceChildren();
  for (const [label, owned] of [["Portfolio", true], ["Explore", false]]) {
    const matches = stocks.filter((stock) => Boolean(stock.position) === owned);
    if (!matches.length) continue;
    const group = document.createElement("optgroup");
    group.label = label;
    matches.forEach((stock) => {
      const option = document.createElement("option");
      option.value = stock.symbol;
      option.textContent = stock.name + " (" + stock.symbol + ")";
      group.append(option);
    });
    select.append(group);
  }
  select.value = stocks[selectedIndex].symbol;
}

function applyPositions(positions, preferredSymbol) {
  const previousSymbol = stocks[selectedIndex]?.symbol;
  const owned = positions.map((position) => ({
    symbol: position.symbol, name: position.name, position
  }));
  stocks = [...owned, ...exploreStocks.filter((stock) => !owned.some((item) => item.symbol === stock.symbol))];
  selectedIndex = Math.max(0, stocks.findIndex((stock) => stock.symbol === (preferredSymbol || previousSymbol)));
  renderStockOptions();
  updateSelection();
  assistant.updatePositions(positions);
  // Rebuilding the portfolio must also replace any request for the previous selection.
  if (pendingRequest || !currentChart || stocks[selectedIndex].symbol !== currentChart.data.symbol) loadMarketData();
  else commitCompany(stocks[selectedIndex], 1);
}

function selectSymbol(symbol) {
  const index = stocks.findIndex((stock) => stock.symbol === symbol);
  if (index < 0) return;
  selectStock(index);
  byId("stock-select").focus({ preventScroll: true });
}

function updateSelection() {
  const stock = stocks[selectedIndex];
  byId("stock-select").value = stock.symbol;
  rangeButtons.forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.range === selectedRange));
  });
  updateIndicators();
}

function updateIndicators() {
  motion.moveSelection(byId("range-selection"),
    document.querySelector('[data-range][aria-pressed="true"]'));
}

function commitCompany(stock, direction) {
  const changed = byId("stock-symbol").textContent !== stock.symbol;
  byId("company-name").textContent = stock.name;
  byId("company-name").title = stock.name;
  byId("stock-symbol").textContent = stock.symbol;
  assistant.selectStock(stock.symbol);
  byId("stock-position").textContent = String(stocks.findIndex((item) => item.symbol === stock.symbol) + 1).padStart(2, "0") + " / " + String(stocks.length).padStart(2, "0");
  renderPositionSummary(stock.symbol);
  if (changed) motion.revealDetails(direction);
}

function selectStock(index, direction = index >= selectedIndex ? 1 : -1) {
  if (index === selectedIndex && (pendingRequest || currentChart?.data.symbol === stocks[index].symbol)) return;
  selectedIndex = index;
  updateSelection();
  loadMarketData({ direction });
}

function navigateStock(direction) {
  selectStock((selectedIndex + direction + stocks.length) % stocks.length, direction);
}

// Requests are cancelled on every selection change. Late responses cannot replace a newer chart.
async function loadMarketData({ direction = 1, background = false } = {}) {
  if (pendingRequest) pendingRequest.abort();
  const controller = new AbortController();
  pendingRequest = controller;
  const number = ++requestNumber;
  const stock = stocks[selectedIndex];
  const range = selectedRange;
  const timeout = window.setTimeout(() => controller.abort(), 25000);
  const isRefresh = currentChart?.data.symbol === stock.symbol && currentChart?.data.range === range;
  byId("market-data").setAttribute("aria-busy", "true");
  byId("refresh").disabled = true;
  hideTooltip();
  byId("market-data").classList.remove("is-pending");
  byId("chart-content").dataset.waiting = "false";
  if (currentChart) byId("chart-message").hidden = true;
  byId("chart-content").setAttribute("aria-hidden", String(!isRefresh));
  byId("chart-message").classList.remove("is-error");
  byId("chart-message").querySelector(".loading-indicator").hidden = false;
  byId("chart-message").querySelector("p").textContent = "Loading " + stock.name + " price history…";
  if (!background) motion.refreshIcon();
  if (!currentChart) {
    byId("chart-content").hidden = true;
    byId("chart-message").hidden = false;
  }
  // Fast cached responses should never flash a spinner or clear the chart.
  // During a longer request the previous company label stays with its old data.
  const loadingDelay = window.setTimeout(() => {
    if (number !== requestNumber || background) return;
    document.querySelector(".detail-panel").dataset.loading = "true";
    if (isRefresh) return;
    byId("market-data").classList.add("is-pending");
    byId("chart-content").dataset.waiting = "true";
    byId("chart-message").hidden = false;
  }, 180);
  byId("data-status").textContent = isRefresh ? "Checking for updated prices…" : "Loading " + stock.name + " from Yahoo Finance…";
  byId("data-status").classList.remove("is-stale");

  try {
    if (location.protocol === "file:") {
      throw new Error("Start the Python server and open http://localhost:8000 to load market data.");
    }
    const query = new URLSearchParams({ symbol: stock.symbol, range });
    const response = await fetch("/api/chart?" + query, {
      signal: controller.signal,
      cache: "no-store"
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Market data could not be loaded.");
    if (number !== requestNumber) return;
    if (data.symbol !== stock.symbol || data.range !== range ||
        !Number.isFinite(data.price) || !Array.isArray(data.points) || data.points.length < 2) {
      throw new Error("The data provider returned an incomplete quote or chart.");
    }

    window.clearTimeout(loadingDelay);
    byId("market-data").classList.remove("is-pending");
    byId("chart-content").dataset.waiting = "false";
    commitCompany(stock, direction);
    renderQuote(data, direction);
    renderChart(data);
    byId("chart-message").hidden = true;
    byId("chart-content").hidden = false;
    byId("chart-content").setAttribute("aria-hidden", "false");
    const retrieved = formatDate(data.fetchedAt, data.timezone, { hour: "2-digit", minute: "2-digit" });
    byId("data-status").textContent = data.stale
      ? "Connection unavailable. Showing saved data from " +
        formatDate(data.fetchedAt, data.timezone, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) + "."
      : "Retrieved at " + retrieved + " · " + (data.cached ? "Saved response" : "Updated from Yahoo Finance") +
        " · Checks every minute";
    byId("data-status").classList.toggle("is-stale", data.stale);

  } catch (error) {
    if (number !== requestNumber) return;
    const message = controller.signal.aborted
      ? "The request timed out. Use Refresh data to try again."
      : (error instanceof TypeError || error instanceof SyntaxError
        ? "Cannot reach the market service. Check that the Python server is running, then try Refresh data."
        : error.message);
    if (isRefresh) {
      byId("chart-message").hidden = true;
      byId("data-status").textContent = "Update failed. Showing previously loaded data. " + message;
      byId("data-status").classList.add("is-stale");
    } else {
      currentChart = null;
      motion.clearChart();
      commitCompany(stock, direction);
      motion.clearPrice(byId("price"));
      byId("price").textContent = "—";
      byId("change").textContent = "—";
      byId("change").className = "change neutral";
      byId("quote-time").textContent = "Latest available data · May be delayed";
      byId("chart-content").hidden = true;
      byId("chart-message").hidden = false;
      byId("chart-message").classList.add("is-error");
      byId("chart-message").querySelector(".loading-indicator").hidden = true;
      byId("chart-message").querySelector("p").textContent = message;
      byId("data-status").textContent = "No market data available. Try refreshing.";
    }
  } finally {
    window.clearTimeout(timeout);
    window.clearTimeout(loadingDelay);
    if (number === requestNumber) {
      pendingRequest = null;
      byId("market-data").setAttribute("aria-busy", "false");
      byId("refresh").disabled = false;
      document.querySelector(".detail-panel").dataset.loading = "false";
      byId("market-data").classList.remove("is-pending");
      byId("chart-content").dataset.waiting = "false";
    }
  }
}

function formatDate(timestamp, timeZone, options) {
  return new Intl.DateTimeFormat("en-GB", { ...options, timeZone }).format(new Date(timestamp * 1000));
}

function formatMoney(value, currency) {
  return new Intl.NumberFormat("en-US", {
    style: "currency", currency, minimumFractionDigits: 2,
    maximumFractionDigits: Number(value) > 0 && Number(value) < 1 ? 8 : 2
  }).format(value);
}

function renderPositionSummary(symbol) {
  const position = portfolio.getPosition(symbol);
  byId("position-summary").hidden = !position;
  if (!position) return;
  byId("holding-quantity").textContent = new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 }).format(position.quantity);
  byId("holding-price-label").textContent = "Average cost (" + position.currency + ")";
  byId("holding-cost-label").textContent = "Invested (" + position.currency + ")";
  byId("holding-price").textContent = formatMoney(position.averagePrice, position.currency);
  byId("holding-cost").textContent = formatMoney(position.costBasis, position.currency);
}

function renderQuote(data, direction) {
  byId("currency").textContent = data.currency;
  motion.replacePrice(byId("price"), formatMoney(data.price, data.currency), direction);
  const hasChange = Number.isFinite(data.change) && Number.isFinite(data.changePercent);
  const change = byId("change");
  change.className = "change";
  if (hasChange) {
    const sign = data.change >= 0 ? "+" : "−";
    change.textContent = sign + Math.abs(data.change).toFixed(2) + " (" +
      sign + Math.abs(data.changePercent).toFixed(2) + "%)";
    change.classList.toggle("negative", data.change < 0);
    change.classList.toggle("neutral", data.change === 0);
  } else {
    change.textContent = "Change unavailable";
    change.classList.add("neutral");
  }
  byId("quote-time").textContent = formatDate(data.marketTime, data.timezone, {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZoneName: "short"
  }) + " · May be delayed";
}

// Plot every returned observation against its real timestamp and price.
// Padding prevents the highest and lowest prices from touching the chart edges.
function renderChart(data) {
  const points = data.points;
  const prices = points.map((point) => point.close);
  const low = Math.min(...prices);
  const high = Math.max(...prices);
  const padding = Math.max((high - low) * 0.12, high * 0.001, 0.01);
  const bottom = low - padding;
  const top = high + padding;
  const firstTime = points[0].time;
  const lastTime = points[points.length - 1].time;
  const coordinates = points.map((point) => ({
    x: (point.time - firstTime) / (lastTime - firstTime) * 900,
    y: (top - point.close) / (top - bottom) * 300
  }));
  byId("chart-content").classList.toggle("is-negative", prices[prices.length - 1] < prices[0]);
  byId("chart-title").textContent = stocks[selectedIndex].name + ": " + points.length +
    " price observations, from " + formatMoney(prices[0], data.currency) + " to " +
    formatMoney(prices[prices.length - 1], data.currency) + ".";
  currentChart = { data, coordinates };
  renderAxes(data, top, bottom);
  motion.chart(coordinates);
}

function renderAxes(data, top, bottom) {
  const priceAxis = byId("price-axis");
  const dateAxis = byId("date-axis");
  priceAxis.replaceChildren();
  dateAxis.replaceChildren();
  const decimals = Math.min(6, Math.max(2, Math.ceil(-Math.log10((top - bottom) / 4)) + 1));
  for (let index = 0; index < 5; index++) {
    const label = document.createElement("span");
    label.textContent = (top - (top - bottom) * index / 4).toLocaleString("en-US", {
      minimumFractionDigits: decimals, maximumFractionDigits: decimals
    });
    priceAxis.append(label);
  }

  // Label actual observations so weekends and market closing hours aren't invented.
  for (let index = 0; index < 4; index++) {
    const point = data.points[Math.round(index * (data.points.length - 1) / 3)];
    const first = data.points[0].time;
    const last = data.points[data.points.length - 1].time;
    const label = document.createElement("span");
    label.style.left = ((point.time - first) / (last - first) * 100) + "%";
    label.textContent = formatDate(point.time, data.timezone,
      selectedRange === "1d" ? { hour: "2-digit", minute: "2-digit" } : { day: "numeric", month: "short" });
    dateAxis.append(label);
  }
}

function showTooltip(event) {
  if (!currentChart || motion.isChartAnimating() || pendingRequest) return;
  const bounds = byId("plot").getBoundingClientRect();
  const x = Math.max(0, Math.min(900, (event.clientX - bounds.left) / bounds.width * 900));
  const { data, coordinates } = currentChart;
  let index = 0;
  coordinates.forEach((point, candidate) => {
    if (Math.abs(point.x - x) < Math.abs(coordinates[index].x - x)) index = candidate;
  });
  const point = coordinates[index];
  byId("chart-cursor").setAttribute("visibility", "visible");
  byId("cursor-line").setAttribute("x1", point.x);
  byId("cursor-line").setAttribute("x2", point.x);
  byId("cursor-dot").setAttribute("cx", point.x);
  byId("cursor-dot").setAttribute("cy", point.y);
  byId("tooltip-date").textContent = formatDate(data.points[index].time, data.timezone, {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit"
  });
  byId("tooltip-price").textContent = formatMoney(data.points[index].close, data.currency);
  const tooltip = byId("chart-tooltip");
  tooltip.hidden = false;
  const halfWidth = tooltip.offsetWidth / 2 + 5;
  tooltip.style.left = Math.max(halfWidth, Math.min(bounds.width - halfWidth, point.x / 900 * bounds.width)) + "px";
}

function hideTooltip() {
  byId("chart-cursor").setAttribute("visibility", "hidden");
  byId("chart-tooltip").hidden = true;
}

byId("previous").addEventListener("click", () => navigateStock(-1));
byId("next").addEventListener("click", () => navigateStock(1));
byId("stock-select").addEventListener("change", (event) => selectSymbol(event.target.value));
byId("refresh").addEventListener("click", () => loadMarketData());
rangeButtons.forEach((button) => {
  button.addEventListener("click", () => {
    if (selectedRange === button.dataset.range) return;
    const direction = [...rangeButtons].indexOf(button) > [...rangeButtons].findIndex((item) => item.dataset.range === selectedRange) ? 1 : -1;
    selectedRange = button.dataset.range;
    updateSelection();
    loadMarketData({ direction });
  });
});
byId("plot").addEventListener("pointermove", showTooltip);
byId("plot").addEventListener("pointerdown", showTooltip);
byId("plot").addEventListener("pointerleave", hideTooltip);
byId("plot").addEventListener("pointercancel", hideTooltip);

// Keep typing and native button keyboard controls intact.
document.addEventListener("keydown", (event) => {
  if (byId("position-dialog").open || event.altKey || event.ctrlKey || event.metaKey ||
      event.target.closest("input, textarea, select, [contenteditable], .stock-search, .assistant-panel")) return;
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    navigateStock(event.key === "ArrowLeft" ? -1 : 1);
  }
});

// Refresh while the page is visible; the backend's SQLite cache limits provider calls.
window.setInterval(() => {
  if (!document.hidden && !pendingRequest && location.protocol !== "file:") loadMarketData({ background: true });
}, 60000);

renderStockOptions();
updateSelection();
const indicatorObserver = new ResizeObserver(updateIndicators);
indicatorObserver.observe(document.querySelector(".range-picker"));
motion.enterPage();
assistant.init();
portfolio.init({ onChange: applyPositions, onSelect: selectSymbol }).finally(() => {
  if (!currentChart && !pendingRequest) loadMarketData();
});
