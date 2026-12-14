// The selector and chart use only the signed-in account's saved positions.
let stocks = [];

const byId = (id) => document.getElementById(id);
const rangeButtons = document.querySelectorAll("[data-range]");
let selectedIndex = 0;
let selectedRange = "1mo";
let pendingRequest = null;
let requestNumber = 0;
let currentChart = null;

// A native select keeps all company names available without a permanent list.
function renderStockOptions() {
  for (const id of ["stock-select", "research-stock"]) {
    const select = byId(id);
    if (!select) continue;
    select.replaceChildren();
    for (const stock of stocks) {
      const option = document.createElement("option");
      option.value = stock.symbol;
      option.textContent = stock.symbol + " · " + stock.name;
      select.append(option);
    }
    select.value = stocks[selectedIndex]?.symbol || "";
    select.disabled = !stocks.length;
  }
  byId("previous").disabled = byId("next").disabled = stocks.length < 2;
}

function applyPositions(positions, preferredSymbol) {
  const previousSymbol = stocks[selectedIndex]?.symbol;
  stocks = positions;
  selectedIndex = Math.max(0, stocks.findIndex((stock) => stock.symbol === (preferredSymbol || previousSymbol)));
  renderStockOptions();
  byId("empty-portfolio").hidden = stocks.length > 0;
  byId("market-data").hidden = byId("quote-footer").hidden = !stocks.length;
  assistant.updatePositions(positions, stocks[selectedIndex]?.symbol || "");
  holdings.update(positions);
  if (!stocks.length) {
    // Discard a delayed refresh if the last holding was sold or removed.
    requestNumber++;
    pendingRequest?.abort();
    pendingRequest = null;
    clearQuote();
    sales.selectStock("", null);
    byId("stock-symbol").textContent = "";
    byId("stock-position").textContent = "";
    byId("position-summary").hidden = true;
    byId("refresh").disabled = true;
    byId("market-data").setAttribute("aria-busy", "false");
    document.querySelector(".detail-panel").dataset.loading = "false";
    return;
  }
  updateSelection();
  // When the displayed holding disappears, show the next holding as its quote loads.
  if (!stocks.some((stock) => stock.symbol === byId("stock-symbol").textContent)) {
    clearQuote();
    commitCompany(stocks[selectedIndex], null);
  }
  // Rebuilding the portfolio must also replace any request for the previous selection.
  if (pendingRequest || !currentChart || stocks[selectedIndex].symbol !== currentChart.data.symbol) loadMarketData();
  else commitCompany(stocks[selectedIndex]);
}

function selectSymbol(symbol, { view = null, focus = true } = {}) {
  const index = stocks.findIndex((stock) => stock.symbol === symbol);
  if (index < 0) return false;
  if (view) selectWorkspaceView(view);
  selectStock(index);
  if (focus) {
    const workspaceView = document.querySelector(".workspace").dataset.view;
    const select = byId(["research", "chat"].includes(workspaceView) ? "research-stock" : "stock-select");
    if (workspaceView !== "overview") select?.focus({ preventScroll: true });
  }
  return true;
}

function updateSelection() {
  const stock = stocks[selectedIndex];
  byId("stock-select").value = stock.symbol;
  if (byId("research-stock")) byId("research-stock").value = stock.symbol;
  rangeButtons.forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.range === selectedRange));
  });
  byId("compact-range").value = selectedRange;
  updateIndicators();
}

function updateIndicators() {
  motion.moveSelection(byId("range-selection"),
    document.querySelector('[data-range][aria-pressed="true"]'));
}

function commitCompany(stock, quote = currentChart?.data) {
  const changed = byId("stock-symbol").textContent !== stock.symbol;
  byId("company-name").textContent = stock.name;
  byId("company-name").title = stock.name;
  byId("stock-symbol").textContent = stock.symbol;
  byId("stock-position").textContent = String(stocks.findIndex((item) => item.symbol === stock.symbol) + 1).padStart(2, "0") + " / " + String(stocks.length).padStart(2, "0");
  renderPositionSummary(stock.symbol, quote);
  sales.selectStock(stock.symbol, quote);
  if (changed) motion.revealDetails();
}

function selectStock(index) {
  const stock = stocks[index];
  if (!stock) return;
  const alreadyLoadingOrShown = index === selectedIndex && (pendingRequest || currentChart?.data.symbol === stock.symbol);
  selectedIndex = index;
  updateSelection();
  // Research follows the saved selection immediately, even when its quote fails.
  assistant.selectStock(stock.symbol);
  if (alreadyLoadingOrShown) return;
  loadMarketData();
}

function navigateStock(direction) {
  if (stocks.length < 2) return;
  selectStock((selectedIndex + direction + stocks.length) % stocks.length);
}

// Requests are cancelled on every selection change. Late responses cannot replace a newer chart.
async function loadMarketData({ background = false } = {}) {
  if (!stocks.length) return;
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
    if (response.status === 401) accountUI.sessionExpired();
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
    commitCompany(stock, data);
    renderQuote(data, !isRefresh);
    renderChart(data, !isRefresh);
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
      clearQuote();
      commitCompany(stock);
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

function clearQuote() {
  currentChart = null;
  motion.clearChart();
  motion.clearPrice(byId("price"));
  hideTooltip();
  byId("price").textContent = "—";
  byId("currency").textContent = "";
  byId("change").textContent = "—";
  byId("change").className = "change neutral";
  byId("quote-time").textContent = "";
  setChange(byId("range-change"), NaN);
  byId("cost-compare-wrap").hidden = true;
  byId("cost-line").setAttribute("visibility", "hidden");
  byId("cost-label").hidden = true;
  byId("chart-content").hidden = true;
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

function positionMarketValue(quantity, price) {
  if (!/^\d+(?:\.\d+)?$/.test(String(quantity)) || !Number.isFinite(Number(quantity)) || Number(quantity) <= 0 ||
      !Number.isFinite(price) || price < 0) return null;

  // Multiply decimal digits exactly, preserving cents for fractional or large holdings.
  function decimalParts(value) {
    const [coefficient, exponent = "0"] = String(value).toLowerCase().split("e");
    const [whole, fraction = ""] = coefficient.split(".");
    return { digits: BigInt(whole + fraction), places: fraction.length - Number(exponent) };
  }
  const shares = decimalParts(quantity);
  const quote = decimalParts(price);
  const places = shares.places + quote.places;
  const digits = (shares.digits * quote.digits).toString();
  if (places <= 0) return digits + "0".repeat(-places);
  const padded = digits.padStart(places + 1, "0");
  return padded.slice(0, -places) + "." + padded.slice(-places);
}

function renderPositionSummary(symbol, quote = currentChart?.data) {
  const position = portfolio.getPosition(symbol);
  byId("position-summary").hidden = !position;
  if (!position) return;
  byId("holding-quantity").textContent = new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 }).format(position.quantity);
  // The market value uses the quote currency, independently of the purchase currency.
  const value = quote?.symbol === symbol ? positionMarketValue(position.quantity, quote.price) : null;
  byId("holding-value-label").textContent = "Market value" + (value !== null ? " (" + quote.currency + ")" : "");
  byId("holding-value").textContent = value !== null ? formatMoney(value, quote.currency) : "—";
  byId("holding-price-label").textContent = "Average cost (" + position.currency + ")";
  byId("holding-cost-label").textContent = "Invested (" + position.currency + ")";
  byId("holding-price").textContent = formatMoney(position.averagePrice, position.currency);
  byId("holding-cost").textContent = formatMoney(position.costBasis, position.currency);
  // A gain is only meaningful when both amounts share one currency; nothing is converted.
  const gain = byId("holding-gain");
  gain.className = "";
  if (value !== null && quote.currency === position.currency) {
    const amount = Number(value) - Number(position.costBasis);
    const ratio = Number(position.costBasis) ? amount / Number(position.costBasis) : null;
    gain.textContent = formatSigned(amount, position.currency) + (ratio === null ? "" : " (" + formatPercent(ratio) + ")");
    gain.className = amount > 0 ? "is-up" : amount < 0 ? "is-down" : "";
    byId("holding-gain-label").textContent = "Gain / loss (" + position.currency + ")";
  } else {
    gain.textContent = "—";
    byId("holding-gain-label").textContent = value !== null ? "Gain / loss (bought in " + position.currency + ")" : "Gain / loss";
  }
}

function formatSigned(value, currency) {
  return new Intl.NumberFormat("en-US", { style: "currency", currency, signDisplay: "exceptZero",
    minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value);
}

function formatPercent(ratio) {
  return new Intl.NumberFormat("en-US", { style: "percent", minimumFractionDigits: 1,
    maximumFractionDigits: 1, signDisplay: "exceptZero" }).format(ratio);
}

function setChange(element, ratio) {
  element.className = "change" + (!Number.isFinite(ratio) || ratio === 0 ? " neutral" : ratio < 0 ? " negative" : "");
  element.textContent = Number.isFinite(ratio) ? formatPercent(ratio) : "—";
}

const RANGE_LABELS = { "1d": "since the first trade shown today", "1mo": "over 1 month", "6mo": "over 6 months", "1y": "over 1 year" };

// The two comparisons a holder actually asks: how did the shown period go, and am I above my buy price?
function renderComparisons(data) {
  const first = data.points?.[0]?.close;
  setChange(byId("range-change"), first ? data.price / first - 1 : NaN);
  byId("range-change-label").textContent = RANGE_LABELS[data.range] || "over the shown period";
  const position = portfolio.getPosition(data.symbol);
  const comparable = position && position.currency === data.currency && Number(position.averagePrice) > 0;
  byId("cost-compare-wrap").hidden = !comparable;
  if (comparable) setChange(byId("cost-compare"), data.price / Number(position.averagePrice) - 1);
}

function renderQuote(data, animate) {
  byId("currency").textContent = data.currency;
  motion.replacePrice(byId("price"), formatMoney(data.price, data.currency), { animate });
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
  renderComparisons(data);
  byId("quote-time").textContent = formatDate(data.marketTime, data.timezone, {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZoneName: "short"
  }) + " · May be delayed";
}

function priceScale(prices, currency) {
  let low = prices[0], high = prices[0];
  for (const price of prices) {
    low = Math.min(low, price);
    high = Math.max(high, price);
  }
  const span = high - low;
  const currencyDigits = new Intl.NumberFormat("en-US", { style: "currency", currency }).resolvedOptions().maximumFractionDigits;
  // Flat histories need a visible scale, but low-priced stocks must not inherit
  // a whole-cent margin that would hide their actual movement.
  const padding = span > 0 ? Math.max(span * .08, Math.abs(high) * Number.EPSILON * 8)
    : Math.max(Math.abs(high) * .005, high === 0 ? 10 ** -currencyDigits : 0);
  const bottom = low >= 0 ? Math.max(0, low - padding) : low - padding;
  const top = high + padding;
  const roughStep = (top - bottom) / 4;
  const magnitude = 10 ** Math.floor(Math.log10(roughStep));
  const fraction = roughStep / magnitude;
  const niceFraction = [1, 2, 2.5, 5, 10].reduce((best, candidate) =>
    Math.abs(candidate - fraction) < Math.abs(best - fraction) ? candidate : best);
  const step = Number((niceFraction * magnitude).toPrecision(12));
  const ticks = [];
  const firstTick = Math.ceil(bottom / step);
  for (let index = 0; index < 10; index++) {
    const value = (firstTick + index) * step;
    if (value > top + step * 1e-8) break;
    if (value >= bottom) ticks.push(Math.abs(value) < step * 1e-8 ? 0 : value);
  }
  return { bottom, top, step, ticks };
}

function tickDecimals(step) {
  for (let digits = 0; digits < 18; digits++) {
    if (Math.abs(step - Number(step.toFixed(digits))) < step * 1e-8) return digits;
  }
  return 18;
}

function priceTickFormatter(scale) {
  const largest = Math.max(Math.abs(scale.bottom), Math.abs(scale.top));
  // A shared suffix keeps large values short. Avoid compact rounding when it
  // would turn distinct nearby prices into identical labels such as "1M".
  const units = [[1e12, "T"], [1e9, "B"], [1e6, "M"], [1e3, "K"]];
  const compact = units.find(([value]) => largest >= value && scale.step / value >= .001);
  if (compact) {
    const [unit, suffix] = compact;
    const decimals = tickDecimals(scale.step / unit);
    return (value) => (value / unit).toLocaleString("en-US", {
      minimumFractionDigits: decimals, maximumFractionDigits: decimals
    }) + suffix;
  }
  if (largest > 0 && largest < .0001) {
    const exponent = Math.floor(Math.log10(largest));
    const unit = 10 ** exponent;
    const decimals = tickDecimals(scale.step / unit);
    return (value) => value === 0 ? "0" : (value / unit).toFixed(decimals) + "e" + exponent;
  }
  const decimals = tickDecimals(scale.step);
  return (value) => value.toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
}

// Every returned sample keeps its real timestamp and price; only the axes are rounded.
function renderChart(data, animate = true) {
  const points = data.points;
  const prices = points.map((point) => point.close);
  // Draw the holder's average cost as a reference. Pull it into the scale when it is
  // close to the visible prices; otherwise point to it at the edge instead of
  // flattening the price line.
  const position = portfolio.getPosition(data.symbol);
  const cost = position && position.currency === data.currency ? Number(position.averagePrice) : NaN;
  const low = Math.min(...prices), high = Math.max(...prices);
  const reach = Math.max(high - low, high * .02) * .6;
  const costInScale = Number.isFinite(cost) && cost > 0 && cost >= low - reach && cost <= high + reach;
  const scale = priceScale(costInScale ? [...prices, cost] : prices, data.currency);
  const firstTime = points[0].time;
  const lastTime = points[points.length - 1].time;
  const coordinates = points.map((point) => ({
    x: lastTime === firstTime ? 450 : (point.time - firstTime) / (lastTime - firstTime) * 900,
    y: (scale.top - point.close) / (scale.top - scale.bottom) * 300
  }));
  byId("chart-title").textContent = (stocks[selectedIndex]?.name || data.name || data.symbol) + ": " + points.length +
    " price observations, from " + formatMoney(prices[0], data.currency) + " to " +
    formatMoney(prices[prices.length - 1], data.currency) + ".";
  currentChart = { data, coordinates };
  renderAxes(data, scale);
  renderCostLine(cost, costInScale, scale, data.currency);
  motion.chart(coordinates, { animate });
}

function renderCostLine(cost, inScale, scale, currency) {
  const line = byId("cost-line");
  const label = byId("cost-label");
  if (!Number.isFinite(cost) || cost <= 0) {
    line.setAttribute("visibility", "hidden");
    label.hidden = true;
    return;
  }
  const text = "Your avg cost " + formatMoney(cost, currency);
  label.hidden = false;
  label.classList.toggle("is-edge", !inScale);
  if (inScale) {
    const top = (scale.top - cost) / (scale.top - scale.bottom);
    line.setAttribute("y1", top * 300);
    line.setAttribute("y2", top * 300);
    line.setAttribute("visibility", "visible");
    label.style.top = (top * 100) + "%";
    label.classList.toggle("is-below", top < .12);
    label.textContent = text;
  } else {
    line.setAttribute("visibility", "hidden");
    const below = cost < scale.bottom;
    label.style.top = below ? "100%" : "0%";
    label.classList.toggle("is-below", !below);
    label.textContent = (below ? "↓ " : "↑ ") + text + (below ? " (below chart)" : " (above chart)");
  }
}

function renderAxes(data, scale) {
  const priceAxis = byId("price-axis");
  const dateAxis = byId("date-axis");
  priceAxis.replaceChildren();
  dateAxis.replaceChildren();
  const formatTick = priceTickFormatter(scale);
  const labels = scale.ticks.map(formatTick);
  byId("chart-container").style.setProperty("--price-axis-width", Math.max(5, ...labels.map((text) => text.length + 1)) + "ch");
  const gridLines = [];
  scale.ticks.forEach((value, index) => {
    const top = (scale.top - value) / (scale.top - scale.bottom) * 100;
    const label = document.createElement("span");
    label.textContent = labels[index];
    label.style.top = top + "%";
    priceAxis.append(label);
    gridLines.push("M0 " + (top * 3).toFixed(3) + "H900");
  });
  byId("chart-grid-path").setAttribute("d", gridLines.join(" "));

  const points = data.points;
  const first = points[0].time;
  const last = points[points.length - 1].time;
  const dateLabels = new Map();
  const position = (index) => last === first ? .5 : (points[index].time - first) / (last - first);
  function addDateLabel(fraction, className, minimumGap = 0) {
    const target = first + (last - first) * fraction;
    let nearest = 0;
    points.forEach((point, index) => {
      if (Math.abs(point.time - target) < Math.abs(points[nearest].time - target)) nearest = index;
    });
    if (dateLabels.has(nearest) || [...dateLabels.keys()].some((index) => Math.abs(position(index) - position(nearest)) < minimumGap)) return;
    dateLabels.set(nearest, className);
  }
  // Responsive classes can hide intermediate dates without a resize listener.
  // Pick actual observations by elapsed time and avoid overlapping clustered dates.
  addDateLabel(0, "date-axis-endpoint");
  addDateLabel(1, "date-axis-endpoint");
  addDateLabel(.5, "date-axis-middle", .22);
  addDateLabel(.25, "date-axis-desktop", .16);
  addDateLabel(.75, "date-axis-desktop", .16);
  const firstDay = formatDate(first, data.timezone, { year: "numeric", month: "numeric", day: "numeric" });
  const lastDay = formatDate(last, data.timezone, { year: "numeric", month: "numeric", day: "numeric" });
  const intraday = data.range === "1d" || firstDay === lastDay;
  const crossesYear = formatDate(first, data.timezone, { year: "numeric" }) !== formatDate(last, data.timezone, { year: "numeric" });
  const dateOptions = intraday ? { hour: "2-digit", minute: "2-digit", ...(last - first < 120 ? { second: "2-digit" } : {}) }
    : { day: "numeric", month: "short", ...(crossesYear ? { year: "2-digit" } : {}) };
  for (const [index, className] of [...dateLabels].sort(([left], [right]) => left - right)) {
    const label = document.createElement("span");
    label.className = className;
    label.style.left = (position(index) * 100) + "%";
    label.textContent = formatDate(points[index].time, data.timezone, dateOptions);
    if (dateLabels.size === 1) label.style.transform = "translateX(-50%)";
    dateAxis.append(label);
  }
}

function showTooltip(event) {
  if (!currentChart || pendingRequest) return;
  const bounds = byId("plot").getBoundingClientRect();
  if (!bounds.width || !bounds.height) return;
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
  const edgeSpace = tooltip.offsetWidth / 2 + 4;
  const anchor = point.x / 900 * bounds.width;
  tooltip.style.left = Math.max(edgeSpace, Math.min(bounds.width - edgeSpace, anchor)) + "px";
}

function hideTooltip() {
  byId("chart-cursor").setAttribute("visibility", "hidden");
  byId("chart-tooltip").hidden = true;
}

// Native fullscreen also works on the sign-in screen and follows the browser's Escape key.
function initFullscreen() {
  const button = byId("fullscreen-toggle");
  const status = byId("fullscreen-status");
  if (!document.fullscreenEnabled || typeof document.documentElement.requestFullscreen !== "function" ||
      typeof document.exitFullscreen !== "function") return;
  let pending = false;

  function updateButton() {
    const active = Boolean(document.fullscreenElement);
    const label = active ? "Exit full screen" : "Enter full screen";
    button.hidden = !document.fullscreenEnabled;
    button.disabled = pending;
    button.title = label;
    button.setAttribute("aria-label", label);
    button.setAttribute("aria-pressed", String(active));
    byId("fullscreen-label").textContent = active ? "Exit full screen" : "Full screen";
    byId("fullscreen-icon").setAttribute("d", active
      ? "M3 8h5V3M21 8h-5V3M16 21v-5h5M8 21v-5H3"
      : "M8 3H3v5M16 3h5v5M21 16v5h-5M8 21H3v-5");
  }

  document.addEventListener("fullscreenchange", () => {
    status.hidden = true;
    status.textContent = "";
    updateButton();
  });
  button.addEventListener("click", async () => {
    if (pending) return;
    pending = true;
    status.hidden = true;
    status.textContent = "";
    updateButton();
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await document.documentElement.requestFullscreen();
    } catch {
      status.textContent = "Full screen is unavailable right now. Try again.";
      status.hidden = false;
    } finally {
      pending = false;
      updateButton();
    }
  });
  updateButton();
}

// Every view shares the same saved stock selection and keeps its drafts and history.
function selectWorkspaceView(view) {
  if (!["overview", "chart", "position", "research", "chat"].includes(view)) return;
  document.querySelector(".workspace").dataset.view = view;
  document.querySelectorAll(".workspace-switch button[data-view]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.view === view));
  });
  // Move the existing refresh action next to the plot while the chart is open.
  const refresh = byId("refresh");
  if (view === "chart") byId("market-controls").append(refresh);
  else if (refresh.parentElement !== byId("private-header")) byId("private-header").prepend(refresh);
  // Leaving Chat stops its polling without changing the saved conversation scope.
  assistant.selectTab(view === "chat" ? "chat" : "analysis");
  byId("assistant-title").textContent = view === "chat" ? "Chat" : "Research";
  byId("market-panel").scrollTop = 0;
  hideTooltip();
  if (view === "chart") updateIndicators();
}

document.querySelectorAll(".workspace-switch button[data-view]").forEach((button) => {
  button.addEventListener("click", () => selectWorkspaceView(button.dataset.view));
});
document.querySelector(".brand").addEventListener("click", (event) => {
  if (!accountUI.isAuthenticated() || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  selectWorkspaceView("overview");
});

initFullscreen();
byId("previous").addEventListener("click", () => navigateStock(-1));
function openStockSearch() {
  const search = byId("stock-search");
  search.focus();
  search.select();
}

byId("add-stock").addEventListener("click", openStockSearch);
byId("find-first-stock").addEventListener("click", openStockSearch);
byId("next").addEventListener("click", () => navigateStock(1));
byId("stock-select").addEventListener("change", (event) => selectSymbol(event.target.value));
byId("research-stock")?.addEventListener("change", (event) => selectSymbol(event.target.value));
byId("refresh").addEventListener("click", () => {
  loadMarketData();
  if (document.querySelector(".workspace").dataset.view === "overview") holdings.refresh();
});
function selectRange(range) {
  if (!stocks.length || selectedRange === range) return;
  selectedRange = range;
  updateSelection();
  loadMarketData();
}

// A short phone window uses a native picker with the same four ranges.
const compactRange = byId("compact-range");
rangeButtons.forEach((button) => {
  compactRange.add(new Option(button.textContent, button.dataset.range));
  button.addEventListener("click", () => selectRange(button.dataset.range));
});
compactRange.value = selectedRange;
compactRange.addEventListener("change", () => selectRange(compactRange.value));
byId("plot").addEventListener("pointermove", showTooltip);
byId("plot").addEventListener("pointerdown", showTooltip);
byId("plot").addEventListener("pointerleave", hideTooltip);
byId("plot").addEventListener("pointercancel", hideTooltip);

// Keep typing and native button keyboard controls intact.
document.addEventListener("keydown", (event) => {
  if (!["chart", "position"].includes(document.querySelector(".workspace").dataset.view) || stocks.length < 2 || !accountUI.isAuthenticated() || document.querySelector("dialog[open]") || event.altKey || event.ctrlKey || event.metaKey ||
      event.target.closest("input, textarea, select, [contenteditable], .stock-search, .assistant-panel, .workspace-switch")) return;
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    navigateStock(event.key === "ArrowLeft" ? -1 : 1);
  }
});

// Refresh while the page is visible; the backend's SQLite cache limits provider calls.
window.setInterval(() => {
  if (!accountUI.isAuthenticated() || document.hidden || location.protocol === "file:") return;
  assistant.refreshForNewDay();
  if (!pendingRequest) loadMarketData({ background: true });
  if (document.querySelector(".workspace").dataset.view === "overview") holdings.refresh();
}, 60000);

const indicatorObserver = new ResizeObserver(updateIndicators);
indicatorObserver.observe(document.querySelector(".range-picker"));

// The SVG stretches separately on each axis. Keep the two dots round at any plot size.
const plotObserver = new ResizeObserver(([entry]) => {
  hideTooltip();
  const { width, height } = entry.contentRect;
  if (!width || !height) return;
  const viewBox = byId("chart").viewBox.baseVal;
  for (const id of ["chart-endpoint", "cursor-dot"]) {
    const dot = byId(id);
    dot.setAttribute("rx", 4 * viewBox.width / width);
    dot.setAttribute("ry", 4 * viewBox.height / height);
  }
});
plotObserver.observe(byId("plot"));
motion.enterPage();
accountUI.init(() => {
  holdings.init({ select: (symbol) => selectSymbol(symbol, { view: "chart" }) });
  assistant.init();
  sales.init();
  portfolio.init({ onChange: applyPositions, onSelect: selectSymbol, onLoadError: assistant.setPortfolioError });
});
