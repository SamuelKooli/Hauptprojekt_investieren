// Motion lives here so market-data requests stay easy to follow in script.js.
const motion = (() => {
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const byId = (id) => document.getElementById(id);
  const valueAnimations = new WeakMap();
  const activeAnimations = new Set();
  let chartAnimation = null;

  function animate(element, frames, options) {
    const animation = element.animate(frames, options);
    activeAnimations.add(animation);
    animation.finished.then(() => activeAnimations.delete(animation), () => activeAnimations.delete(animation));
    return animation;
  }

  function enterPage() {
    if (reduced.matches) return;
    document.querySelectorAll(".detail-panel, .assistant-panel").forEach((element) => {
      animate(element, [{ opacity: .7 }, { opacity: 1 }], { duration: 180, easing: "ease-out" });
    });
  }

  function moveSelection(marker, button) {
    if (!button || !button.getClientRects().length) {
      marker.classList.remove("is-ready");
      return;
    }
    // The small selection marker can move; the controls themselves stay still.
    if (reduced.matches || !marker.classList.contains("is-ready")) marker.style.transition = "none";
    marker.style.width = button.offsetWidth + "px";
    marker.style.height = button.offsetHeight + "px";
    marker.style.transform = `translate(${button.offsetLeft}px, ${button.offsetTop}px)`;
    marker.classList.add("is-ready");
    requestAnimationFrame(() => marker.style.removeProperty("transition"));
  }

  function clearPrice(element) {
    valueAnimations.get(element)?.cancel();
    valueAnimations.delete(element);
  }

  function replacePrice(element, text, { animate: shouldAnimate = true } = {}) {
    const changed = element.textContent !== text;
    clearPrice(element);
    element.textContent = text;
    if (!changed || reduced.matches || !shouldAnimate) return;
    // Replace the value in place, without a moving copy or a blurred price.
    const animation = animate(element, [{ opacity: .6 }, { opacity: 1 }], { duration: 140, easing: "ease-out" });
    valueAnimations.set(element, animation);
  }

  function revealDetails() {
    if (reduced.matches) return;
    const change = document.querySelector(".quote-change");
    change.getAnimations().forEach((animation) => animation.cancel());
    animate(change, [{ opacity: .65 }, { opacity: 1 }], { duration: 140, easing: "ease-out" });
  }

  function refreshIcon() {
    const icon = byId("refresh").querySelector("svg");
    if (reduced.matches || icon.getAnimations().some((animation) => animation.playState === "running")) return;
    animate(icon, [{ transform: "rotate(0deg)" }, { transform: "rotate(360deg)" }], { duration: 480, easing: "ease-out" });
  }

  function cancelChartAnimation() {
    chartAnimation?.cancel();
    chartAnimation = null;
  }

  function clearChart() {
    cancelChartAnimation();
    byId("chart-line").setAttribute("d", "");
    byId("chart-area").setAttribute("d", "");
  }

  function chart(coordinates, { animate: shouldAnimate = true } = {}) {
    cancelChartAnimation();
    if (!coordinates.length) {
      clearChart();
      return;
    }
    const path = coordinates.map((point, index) =>
      `${index === 0 ? "M" : "L"} ${point.x.toFixed(3)} ${point.y.toFixed(3)}`
    ).join(" ");
    const changed = byId("chart-line").getAttribute("d") !== path;

    // Every observation appears at its final position immediately. Unrelated
    // stocks never morph into each other, and hover reads a completed line.
    byId("chart-line").setAttribute("d", path);
    byId("chart-area").setAttribute("d", path + " L 900 300 L 0 300 Z");
    const last = coordinates[coordinates.length - 1];
    byId("chart-endpoint").setAttribute("cx", last.x);
    byId("chart-endpoint").setAttribute("cy", last.y);
    if (!changed || reduced.matches || !shouldAnimate) return;
    chartAnimation = animate(byId("chart-stage"), [{ opacity: .4 }, { opacity: 1 }], {
      duration: 180, easing: "ease-out"
    });
  }

  reduced.addEventListener("change", () => {
    if (!reduced.matches) return;
    cancelChartAnimation();
    activeAnimations.forEach((animation) => animation.cancel());
    activeAnimations.clear();
  });

  return {
    reduced, enterPage, moveSelection, replacePrice, clearPrice, revealDetails, refreshIcon, chart, clearChart
  };
})();
