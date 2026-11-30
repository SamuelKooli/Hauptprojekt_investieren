// Sample stock data keeps this starter page self-contained and predictable.
const stocks = [
  { name: "Apple Inc.", ticker: "NASDAQ · AAPL", price: 213.07, change: 2.46, color: "#b7f36b", points: [72, 66, 75, 58, 64, 46, 55, 39, 48, 30, 42, 19, 26, 13, 23, 8] },
  { name: "NVIDIA Corporation", ticker: "NASDAQ · NVDA", price: 138.85, change: 3.18, color: "#a4ed70", points: [78, 70, 76, 61, 68, 51, 56, 44, 49, 32, 39, 28, 33, 17, 22, 10] },
  { name: "Microsoft Corporation", ticker: "NASDAQ · MSFT", price: 428.76, change: 1.24, color: "#70d9c2", points: [72, 77, 65, 69, 58, 63, 48, 54, 43, 47, 33, 40, 27, 31, 18, 22] },
  { name: "Amazon.com, Inc.", ticker: "NASDAQ · AMZN", price: 201.45, change: -0.82, color: "#f4b65f", points: [22, 30, 26, 42, 35, 48, 40, 56, 49, 62, 54, 69, 63, 78, 68, 84] },
  { name: "Alphabet Inc.", ticker: "NASDAQ · GOOGL", price: 176.82, change: 0.67, color: "#8fb6ff", points: [65, 58, 68, 55, 61, 46, 52, 39, 45, 33, 41, 28, 35, 22, 28, 17] }
];

const byId = (id) => document.getElementById(id);
const line = byId("chart-line");
const area = byId("chart-area");
let currentIndex = 0;
let visiblePoints = [...stocks[0].points];
let animationFrame = 0;

// Turn the sample values into points on the chart's viewBox.
function makePath(values) {
  return values.map((value, index) => {
    const x = (index / (values.length - 1)) * 760;
    const y = 12 + (value / 100) * 205;
    return `${index === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`;
  }).join(" ");
}

// Morph between chart shapes so the line glides to its new values.
function animateChart(nextPoints) {
  cancelAnimationFrame(animationFrame);
  const startPoints = [...visiblePoints];
  const startedAt = performance.now();
  const duration = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 1 : 700;

  function draw(now) {
    const progress = Math.min((now - startedAt) / duration, 1);
    const eased = 1 - Math.pow(1 - progress, 3);
    const framePoints = startPoints.map((point, index) => point + (nextPoints[index] - point) * eased);
    const path = makePath(framePoints);
    const lastY = 12 + (framePoints[framePoints.length - 1] / 100) * 205;

    line.setAttribute("d", path);
    area.setAttribute("d", `${path} L 760 240 L 0 240 Z`);
    byId("chart-point").setAttribute("cy", lastY.toFixed(1));

    if (progress < 1) animationFrame = requestAnimationFrame(draw);
    else visiblePoints = [...nextPoints];
  }

  animationFrame = requestAnimationFrame(draw);
}

// Update all stock details together so the displayed price and graph stay in sync.
function showStock(index) {
  currentIndex = (index + stocks.length) % stocks.length;
  const stock = stocks[currentIndex];
  document.documentElement.style.setProperty("--chart-color", stock.color);
  byId("company-icon").textContent = stock.name.charAt(0);
  byId("company-name").textContent = stock.name;
  byId("ticker").textContent = stock.ticker;
  byId("price").textContent = `$${stock.price.toFixed(2)}`;
  byId("counter").innerHTML = `${String(currentIndex + 1).padStart(2, "0")} <span>/ ${String(stocks.length).padStart(2, "0")}</span>`;
  byId("change").textContent = `${stock.change >= 0 ? "↗" : "↘"}   ${stock.change > 0 ? "+" : ""}${stock.change.toFixed(2)}%`;
  byId("change").classList.toggle("negative", stock.change < 0);
  byId("chart-point").setAttribute("cx", "760");
  animateChart(stock.points);
}

byId("previous").addEventListener("click", () => showStock(currentIndex - 1));
byId("next").addEventListener("click", () => showStock(currentIndex + 1));

// Arrow keys make browsing the sample companies quick and accessible.
document.addEventListener("keydown", (event) => {
  if (event.key === "ArrowLeft") showStock(currentIndex - 1);
  if (event.key === "ArrowRight") showStock(currentIndex + 1);
});

showStock(currentIndex);
