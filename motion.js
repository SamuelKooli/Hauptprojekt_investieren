// Motion lives here so market-data requests stay easy to follow in script.js.
const motion = (() => {
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const byId = (id) => document.getElementById(id);
  const easing = "cubic-bezier(.22, 1, .36, 1)";
  const valueAnimations = new WeakMap();
  let chartFrame = 0;
  let visibleShape = [];
  let targetShape = [];
  let chartAnimating = false;

  function enterPage() {
    if (reduced.matches) return;
    document.querySelectorAll(".site-header, .detail-panel")
      .forEach((element, index) => {
        element.animate([
          { opacity: 0, transform: "translateY(12px)" },
          { opacity: 1, transform: "translateY(0)" }
        ], { duration: 720, delay: index * 75, easing, fill: "backwards" });
      });
  }

  function moveSelection(marker, button) {
    if (!button || button.hidden) {
      marker.classList.remove("is-ready");
      return;
    }
    // CSS transitions can change direction halfway through without jumping.
    if (!marker.classList.contains("is-ready")) marker.style.transition = "none";
    marker.style.width = button.offsetWidth + "px";
    marker.style.height = button.offsetHeight + "px";
    marker.style.transform = `translate(${button.offsetLeft}px, ${button.offsetTop}px)`;
    marker.classList.add("is-ready");
    requestAnimationFrame(() => marker.style.removeProperty("transition"));
  }

  function clearPrice(element) {
    const previous = valueAnimations.get(element);
    previous?.incoming.cancel();
    previous?.outgoing.cancel();
    previous?.ghost.remove();
    valueAnimations.delete(element);
  }

  function replacePrice(element, text, direction = 1) {
    if (element.textContent === text) return;
    const oldStyle = getComputedStyle(element);
    const oldOpacity = oldStyle.opacity;
    const oldTransform = oldStyle.transform;
    const ghost = element.cloneNode(true);
    ghost.removeAttribute("id");
    ghost.setAttribute("aria-hidden", "true");
    ghost.classList.add("price-ghost");
    clearPrice(element);
    element.textContent = text;
    if (reduced.matches) return;

    element.parentElement.append(ghost);
    const incoming = element.animate([
      { opacity: 0, transform: `translateY(${direction * 17}px)`, filter: "blur(3px)" },
      { opacity: 1, transform: "translateY(0)", filter: "blur(0px)" }
    ], { duration: 640, easing });
    const outgoing = ghost.animate([
      { opacity: oldOpacity, transform: oldTransform },
      { opacity: 0, transform: `translateY(${-direction * 12}px)`, filter: "blur(3px)" }
    ], { duration: 360, easing });
    const record = { incoming, outgoing, ghost };
    valueAnimations.set(element, record);
    outgoing.finished.catch(() => {}).then(() => ghost.remove());
  }

  function revealDetails(direction) {
    if (reduced.matches) return;
    document.querySelectorAll(".company-heading, .quote-change").forEach((element, index) => {
      element.getAnimations().forEach((animation) => animation.cancel());
      element.animate([
        { opacity: 0, transform: `translateX(${direction * 9}px)` },
        { opacity: 1, transform: "translateX(0)" }
      ], { duration: 500, delay: index * 50, easing });
    });
  }

  function refreshIcon() {
    const icon = byId("refresh").querySelector("svg");
    if (reduced.matches || icon.getAnimations().some((animation) => animation.playState === "running")) return;
    icon.animate([
      { transform: "rotate(0deg)" }, { transform: "rotate(360deg)" }
    ], { duration: 820, easing });
  }

  function drawShape(points, updateArea = true) {
    const path = points.map((point, index) =>
      `${index === 0 ? "M" : "L"} ${point.x.toFixed(3)} ${point.y.toFixed(3)}`
    ).join(" ");
    byId("chart-line").setAttribute("d", path);
    if (updateArea) byId("chart-area").setAttribute("d", path + " L 900 300 L 0 300 Z");
    const last = points[points.length - 1];
    byId("chart-endpoint").setAttribute("cx", last.x);
    byId("chart-endpoint").setAttribute("cy", last.y);
    visibleShape = points;
  }

  function finishChart() {
    cancelAnimationFrame(chartFrame);
    const area = byId("chart-area");
    const areaOpacity = getComputedStyle(area).opacity;
    area.getAnimations().forEach((animation) => animation.cancel());
    area.style.opacity = "1";
    if (targetShape.length) drawShape(targetShape);
    if (chartAnimating && !reduced.matches && Number(areaOpacity) < 1) {
      area.animate([{ opacity: areaOpacity }, { opacity: 1 }], { duration: 360, easing });
    }
    byId("chart-reveal-rect").setAttribute("width", "908");
    byId("chart-endpoint").style.opacity = "1";
    byId("chart").setAttribute("aria-busy", "false");
    byId("chart-content").dataset.animating = "false";
    chartAnimating = false;
  }

  function clearChart() {
    cancelAnimationFrame(chartFrame);
    visibleShape = [];
    targetShape = [];
    chartAnimating = false;
    byId("chart-line").setAttribute("d", "");
    byId("chart-area").setAttribute("d", "");
    byId("chart-area").getAnimations().forEach((animation) => animation.cancel());
    byId("chart-area").style.opacity = "1";
    byId("chart").setAttribute("aria-busy", "false");
  }

  // Sample only the visual line during a transition. The final path always uses
  // every original observation. Shared x positions preserve both line shapes.
  function heightsAt(shape, positions) {
    let segment = 0;
    return positions.map((x) => {
      while (segment < shape.length - 2 && shape[segment + 1].x < x) segment++;
      const left = shape[segment];
      const right = shape[segment + 1];
      const fraction = Math.max(0, Math.min(1, (x - left.x) / (right.x - left.x)));
      return left.y + (right.y - left.y) * fraction;
    });
  }

  function chart(coordinates) {
    cancelAnimationFrame(chartFrame);
    const firstChart = visibleShape.length === 0;
    const revealStart = Number(byId("chart-reveal-rect").getAttribute("width"));
    const unchanged = revealStart >= 908 && visibleShape.length === coordinates.length && visibleShape.every((point, index) =>
      Math.abs(point.x - coordinates[index].x) < .001 && Math.abs(point.y - coordinates[index].y) < .001);
    targetShape = coordinates;
    if (reduced.matches || unchanged) {
      finishChart();
      return;
    }

    chartAnimating = true;
    byId("chart").setAttribute("aria-busy", "true");
    byId("chart-content").dataset.animating = "true";
    const started = performance.now();
    const duration = firstChart ? 1100 : 880;
    const endpointOpacity = Number(byId("chart-endpoint").style.opacity || 1);
    let positions, from, to;
    if (firstChart) {
      drawShape(coordinates);
      byId("chart-reveal-rect").setAttribute("width", "0");
      byId("chart-endpoint").style.opacity = "0";
    } else {
      // Include every bend in both shapes, so retargeting a running animation
      // starts exactly where the previous frame left off.
      positions = [...new Set([...visibleShape, ...coordinates].map((point) => point.x))].sort((a, b) => a - b);
      from = heightsAt(visibleShape, positions);
      to = heightsAt(coordinates, positions);
      // A stable fill is cheaper to paint than a large changing gradient.
      // Let the line lead the transition, then fade in its final matching area.
      const area = byId("chart-area");
      const opacity = getComputedStyle(area).opacity;
      area.getAnimations().forEach((animation) => animation.cancel());
      area.style.opacity = "0";
      area.animate([{ opacity }, { opacity: 0 }], { duration: 180, easing });
    }

    function frame(now) {
      const progress = Math.min((now - started) / duration, 1);
      const eased = 1 - Math.pow(1 - progress, 4);
      if (firstChart) {
        byId("chart-reveal-rect").setAttribute("width", String(908 * eased));
        byId("chart-endpoint").style.opacity = String(Math.max(0, (progress - .65) / .35));
      } else {
        drawShape(positions.map((x, index) => ({ x, y: from[index] + (to[index] - from[index]) * eased })), false);
        // A selection during the first reveal continues from the visible clip,
        // instead of suddenly exposing the previously hidden part of the line.
        if (revealStart < 908) byId("chart-reveal-rect").setAttribute("width", String(revealStart + (908 - revealStart) * eased));
        if (endpointOpacity < 1) byId("chart-endpoint").style.opacity = String(endpointOpacity + (1 - endpointOpacity) * eased);
      }
      if (progress < 1) chartFrame = requestAnimationFrame(frame);
      else finishChart();
    }
    chartFrame = requestAnimationFrame(frame);

    document.querySelectorAll(".price-axis, .date-axis").forEach((axis) => {
      axis.getAnimations().forEach((animation) => animation.cancel());
      axis.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 650, easing });
    });
  }

  reduced.addEventListener("change", () => {
    if (!reduced.matches) return;
    finishChart();
    document.getAnimations().forEach((animation) => animation.cancel());
    document.querySelectorAll(".price-ghost").forEach((ghost) => ghost.remove());
  });

  return {
    reduced, enterPage, moveSelection, replacePrice, clearPrice, revealDetails, refreshIcon, chart, clearChart,
    isChartAnimating: () => chartAnimating
  };
})();
