// Daily research and chat have their own state, separate from the price chart.
const assistant = (() => {
  const byId = (id) => document.getElementById(id);
  const positions = new Map();
  const goalDrafts = new Map();
  const goalMessages = new Map();
  const savingGoals = new Set();
  const chatCache = new Map();
  const chatDrafts = new Map();
  const chatErrors = new Map();
  const chatVersions = new Map();
  const sendingChats = new Set();
  const loadingChats = new Set();
  const unconfirmedMessages = new Map();
  let selectedSymbol = "";
  let activeTab = "analysis";
  let configuration = null;
  let analyses = new Map();
  let analysisVersion = 0;
  let ensuringAnalyses = 0;
  let analysisTimer = null;
  let chatTimer = null;
  let analysisError = "";
  let analysisContentKey = "";
  let goalFieldSymbol = "";
  let loadedChatKey = "";
  let renderedChatKey = "";
  let renderedChatContent = "";
  let initialized = false;
  let positionsLoaded = false;
  let analysesLoaded = false;
  let portfolioFeedback = null;
  let portfolioError = "";
  let overviewContentKey = "";
  let lastDailyCheck = "";

  async function request(url, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(url, { ...options, signal: controller.signal, cache: "no-store" });
      if (response.status === 401) accountUI.sessionExpired();
      const data = await response.json();
      if (!response.ok) {
        const error = new Error(data.error || "The AI service could not complete this request.");
        error.status = response.status;
        throw error;
      }
      return data;
    } catch (error) {
      if (error.name === "AbortError") throw new Error("The service did not respond. Please try again.");
      if (error instanceof TypeError || error instanceof SyntaxError) {
        throw new Error("Cannot reach the AI service. Check the server and your connection.");
      }
      throw error;
    } finally {
      clearTimeout(timeout);
    }
  }

  function jsonRequest(method, body) {
    return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  }

  function showConfiguration(value) {
    if (!value) return;
    configuration = value;
    const notice = byId("assistant-configuration");
    notice.hidden = value.configured;
    notice.textContent = value.configured ? "" : (value.message || "AI is not configured on this server yet.");
    renderModelLabel();
    const budget = value.budget;
    const summary = byId("assistant-budget");
    summary.hidden = !budget;
    if (budget) {
      const money = (amount) => "$" + Number(amount || 0).toFixed(2);
      const period = (label, state) => label + " " + money((state?.spent || 0) + (state?.reserved || 0)) +
        (state?.limit == null ? "" : " / " + money(state.limit));
      summary.textContent = "Est. local usage · " + period("Day", budget.daily) + " · " + period("Month", budget.monthly);
      summary.title = "USD estimates include reserved requests. Anthropic's spend limit controls provider billing.";
    }
  }

  function renderModelLabel() {
    const model = (activeTab === "analysis" ? configuration?.analysisModel : configuration?.chatModel) || configuration?.model;
    const labels = { "claude-haiku-5-5": "Claude Haiku 5.5", "claude-sonnet-5-5": "Claude Sonnet 5.5" };
    byId("assistant-model").textContent = labels[model] || model || (activeTab === "analysis" ? "Claude Haiku 5.5" : "Claude Sonnet 5.5");
    byId("assistant-model").title = model || "";
  }

  function formatTime(value) {
    if (!value) return "";
    const date = new Date(typeof value === "number" ? value * 1000 : value);
    if (Number.isNaN(date.getTime())) return "";
    return new Intl.DateTimeFormat("en-GB", {
      day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Zurich"
    }).format(date) + " · Zurich";
  }

  // AI text is never inserted as HTML. Only validated source URLs become links.
  function appendSources(container, blocks, limit = Infinity) {
    const seen = new Set();
    for (const block of blocks || []) {
      for (const citation of block.citations || []) {
        let url;
        try { url = new URL(citation.url); } catch { continue; }
        if (!["http:", "https:"].includes(url.protocol) || seen.has(url.href)) continue;
        if (seen.size >= limit) return;
        seen.add(url.href);
        const link = document.createElement("a");
        link.href = url.href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.title = citation.title || url.hostname;
        const title = citation.title || url.hostname;
        link.textContent = title.length > 43 ? title.slice(0, 40) + "… ↗" : title + " ↗";
        container.append(link);
      }
    }
  }

  const recommendations = ["Buy", "Hold", "Sell"];

  function recommendationOf(report) {
    return recommendations.includes(report?.recommendation) ? report.recommendation : null;
  }

  function recommendationBadge(action) {
    const badge = document.createElement("span");
    badge.className = "verdict-badge";
    badge.dataset.verdict = action.toLowerCase();
    badge.textContent = action;
    return badge;
  }

  function appendResearch(container, blocks, includeSources = true, recommendation = null) {
    const headings = /^(Assessment|Goal fit|Evidence and counterargument|Main risks|What would change this view|Sources)$/i;
    let opening = recommendation;
    let awaitingReason = false;
    for (const block of blocks || []) {
      let text = typeof block.text === "string" ? block.text : "";
      // The badge already shows the action. Keep the original citations and reasoning.
      if (text.trim() && opening) {
        const label = text.match(/^\s*(?:\*\*)?(Buy|Hold|Sell)(?:\*\*)?\s*(?:[—–:\-]\s*|$)/i);
        if (label && label[1].toLowerCase() === opening.toLowerCase()) {
          text = text.slice(label[0].length);
          awaitingReason = !text.trim();
        }
        opening = null;
      } else if (text.trim() && awaitingReason) {
        text = text.replace(/^\s*[—–:\-]\s*/, "");
        awaitingReason = false;
      }
      for (const paragraph of text.split(/\n\s*\n/).filter((part) => part.trim())) {
        const lines = paragraph.trim().split("\n");
        const heading = lines[0].replace(/^#{1,4}\s*/, "").replace(/^\*\*|\*\*:?$/g, "").replace(/:$/, "");
        if (headings.test(heading)) {
          const title = document.createElement("h4");
          title.textContent = heading;
          container.append(title);
          lines.shift();
        }
        if (lines.join("\n").trim()) {
          const element = document.createElement("p");
          element.textContent = lines.join("\n").trim();
          container.append(element);
        }
      }
      if (includeSources) {
        const sources = document.createElement("div");
        sources.className = "research-sources";
        appendSources(sources, [block]);
        if (sources.childElementCount) container.append(sources);
      }
    }
  }

  function assessmentSummary(blocks) {
    const text = (blocks || []).map((block) => block.text || "").join("\n\n").trim()
      .replace(/^(?:#{1,4}\s*)?(?:\*\*)?Assessment(?:\*\*)?:?\s*/i, "");
    const first = text.split(/\n\s*\n/)[0] || text;
    return first.length > 450 ? first.slice(0, 447).trimEnd() + "…" : first;
  }

  function zurichDay(date = new Date()) {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Europe/Zurich", year: "numeric", month: "2-digit", day: "2-digit"
    }).formatToParts(date);
    const value = (type) => parts.find((part) => part.type === type).value;
    return value("year") + "-" + value("month") + "-" + value("day");
  }

  function reportDate(analysis) {
    let day = analysis?.day;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day || "")) {
      const generated = analysis?.generatedAt;
      if (!generated) return null;
      const date = new Date(typeof generated === "number" ? generated * 1000 : generated);
      if (Number.isNaN(date.getTime())) return null;
      day = zurichDay(date);
    }
    const date = new Date(day + "T12:00:00Z");
    if (Number.isNaN(date.getTime())) return null;
    return { day, label: new Intl.DateTimeFormat("en-GB", {
      timeZone: "Europe/Zurich", day: "numeric", month: "short", year: "numeric"
    }).format(date) };
  }

  function createPortfolioChange(change) {
    const item = document.createElement("li");
    const text = document.createElement("p");
    text.textContent = change.text;
    const meta = document.createElement("div");
    meta.className = "overview-change-meta";
    const symbol = document.createElement("strong");
    symbol.textContent = change.symbol;
    meta.append(symbol);
    const date = reportDate(change);
    if (date) {
      const time = document.createElement("time");
      time.dateTime = date.day;
      time.textContent = date.label;
      meta.append(time);
    }
    const source = document.createElement("span");
    appendSources(source, [{ citations: [{ title: change.sourceLabel, url: change.sourceUrl }] }]);
    if (!source.childElementCount) source.textContent = change.sourceLabel || "";
    if (source.textContent) meta.append(source);
    item.append(text, meta);
    return item;
  }

  function renderOverview() {
    const day = zurichDay();
    const key = JSON.stringify([day, positionsLoaded, positions.size, portfolioError, analysesLoaded, analysisError,
      configuration?.configured, configuration?.message, portfolioFeedback]);
    if (key === overviewContentKey) return;
    overviewContentKey = key;

    let feedback = null;
    let headline = "Loading portfolio…";
    let reason = "";
    if (portfolioError) {
      headline = "Portfolio unavailable";
      reason = portfolioError;
    } else if (positionsLoaded && analysisError) {
      headline = "Feedback unavailable";
      reason = analysisError;
    } else if (positionsLoaded && portfolioFeedback?.day === day
        && (portfolioFeedback.status === "empty") === (positions.size === 0)) {
      feedback = portfolioFeedback;
      headline = feedback.headline;
      reason = feedback.reason;
    } else if (positionsLoaded && !positions.size) {
      headline = "No positions yet";
      reason = "Add a stock to receive daily feedback.";
    } else if (positionsLoaded) {
      if (!analysesLoaded) headline = "Checking today's feedback…";
      else if (portfolioFeedback?.day && portfolioFeedback.day !== day) {
        headline = "Awaiting today's feedback";
        const previous = reportDate(portfolioFeedback);
        if (previous) reason = "The latest portfolio review is dated " + previous.label + ".";
      } else if (!portfolioFeedback) {
        headline = "Server update needed";
        reason = "Restart Asset Tracker and reload this page to see portfolio feedback.";
      } else headline = "Feedback unavailable";
    }

    const recommendation = feedback?.status === "ready" ? recommendationOf(feedback) : null;
    const summary = byId("overview-summary");
    if (recommendation) summary.replaceChildren(recommendationBadge(recommendation));
    else summary.textContent = headline;
    byId("overview-basis").textContent = reason;
    byId("overview-date").textContent = feedback ? reportDate(feedback).label + " · Zurich" : "";
    const showSetup = positionsLoaded && positions.size && configuration?.configured === false
      && (!feedback || ["unavailable", "partial"].includes(feedback.status)) && !portfolioError && !analysisError;
    byId("overview-status").textContent = showSetup ? configuration.message || "The owner can configure Claude under Research." : "";

    const changes = (feedback?.changes || []).filter((change) => change?.text).slice(0, 3);
    const reviewed = ["ready", "partial"].includes(feedback?.status);
    byId("overview-changes").hidden = !changes.length && !reviewed;
    byId("overview-change-list").replaceChildren(...changes.map(createPortfolioChange));
    const empty = byId("overview-no-changes");
    empty.hidden = Boolean(changes.length) || !reviewed;
    empty.textContent = "No material changes found in the past week's available records.";
  }

  function setPortfolioError(message) {
    portfolioError = message;
    renderAnalysis();
  }

  function renderAnalysis() {
    renderOverview();
    const position = positions.get(selectedSymbol);
    const entry = analyses.get(selectedSymbol);
    const report = entry?.analysis;
    const date = reportDate(report);
    const outdated = entry?.outdated || (date && date.day !== zurichDay());
    const current = position && entry?.status === "ready" && date && !outdated && !analysisError && !portfolioError;
    const recommendation = current ? recommendationOf(report) : null;
    byId("assessment-symbol").textContent = selectedSymbol || "Your portfolio";
    byId("investment-goal-form").hidden = !position;
    byId("assessment-time").textContent = formatTime(entry?.analysis?.generatedAt);
    if (position) {
      if (goalFieldSymbol !== selectedSymbol) {
        byId("investment-goal").value = goalDrafts.has(selectedSymbol)
          ? goalDrafts.get(selectedSymbol) : position.investmentGoal || "";
        goalFieldSymbol = selectedSymbol;
      }
      const message = goalMessages.get(selectedSymbol);
      byId("investment-goal-status").textContent = message?.text || "Include your time horizon.";
      byId("investment-goal-status").classList.toggle("is-error", Boolean(message?.error));
      byId("investment-goal-save").disabled = savingGoals.has(selectedSymbol);
      byId("investment-goal-save").textContent = savingGoals.has(selectedSymbol) ? "Saving…" : "Save goal";
    } else goalFieldSymbol = "";

    const status = byId("assessment-status");
    let message = "";
    if (!positions.size) message = "Search for a stock and add a position to begin your research.";
    else if (!position) message = "Daily assessments are available for stocks in your portfolio.";
    else if (portfolioError || analysisError) message = portfolioError || analysisError;
    else if (entry?.status === "queued") message = "Your daily assessment is queued.";
    else if (entry?.status === "running") message = "Researching current evidence and your investment goal…";
    else if (entry?.error) message = entry.error;
    else if (entry?.status === "unavailable" || configuration?.configured === false) message = "Your goal can be saved while AI is unavailable.";
    else if (entry?.status === "missing" && configuration?.configured) message = "Your daily assessment is ready to generate.";
    else if (!entry) message = "Checking your daily assessment…";
    if (outdated && report) {
      message += (message ? " " : "") + "Showing a previous assessment. Its date, saved goal or analysis instructions differ from the current request.";
    } else if (report && !date) {
      message += (message ? " " : "") + "The date of this saved assessment is unavailable.";
    } else if (current && !recommendation) {
      message += (message ? " " : "") + "This earlier report has no Buy, Hold or Sell recommendation.";
    }
    if (entry?.analysis?.warnings?.length) message += (message ? " " : "") + entry.analysis.warnings.join(" ");
    status.textContent = message;
    status.classList.toggle("is-error", Boolean(portfolioError || analysisError || entry?.error));
    const canGenerate = entry?.status === "missing" && configuration?.configured;
    byId("assessment-retry").textContent = canGenerate ? "Generate assessment" : "Retry analysis";
    byId("assessment-retry").hidden = !position || !(analysisError || entry?.status === "error" || canGenerate);
    byId("assessment-retry").disabled = entry?.status === "queued" || entry?.status === "running";

    const blocks = entry?.analysis?.blocks || [];
    const brief = entry?.analysis?.format === "brief";
    const key = selectedSymbol + JSON.stringify([brief, recommendation, blocks]);
    byId("assessment-result").hidden = !position || !blocks.length;
    if (key !== analysisContentKey) {
      analysisContentKey = key;
      byId("assessment-brief").hidden = !brief;
      byId("assessment-summary").hidden = brief;
      byId("assessment-details").hidden = brief;
      byId("assessment-summary").textContent = brief ? "" : assessmentSummary(blocks);
      byId("assessment-brief").replaceChildren();
      byId("assessment-content").replaceChildren();
      byId("assessment-sources").replaceChildren();
      byId("assessment-details").open = false;
      if (brief) {
        const briefCopy = byId("assessment-brief");
        if (recommendation) briefCopy.append(recommendationBadge(recommendation));
        appendResearch(briefCopy, blocks, false, recommendation);
        appendSources(byId("assessment-sources"), blocks);
      } else {
        appendResearch(byId("assessment-content"), blocks);
        appendSources(byId("assessment-sources"), blocks, 3);
      }
    }
  }

  function scheduleAnalysisPoll() {
    clearTimeout(analysisTimer);
    const pending = [...analyses.values()].some((entry) => ["queued", "running"].includes(entry.status));
    if (!document.hidden && pending) analysisTimer = setTimeout(() => loadAnalyses(), 1800);
  }

  async function loadAnalyses(body) {
    if (!body && ensuringAnalyses && positions.size) return;
    clearTimeout(analysisTimer);
    if (body) ensuringAnalyses++;
    if (body || (positionsLoaded && !positions.size)) lastDailyCheck = zurichDay();
    const version = ++analysisVersion;
    try {
      const data = await request("/api/analyses", body ? jsonRequest("POST", body) : {});
      if (version !== analysisVersion) return;
      showConfiguration(data.configuration);
      analyses = new Map((data.analyses || []).map((entry) => [entry.symbol, entry]));
      portfolioFeedback = data.portfolioFeedback || null;
      analysesLoaded = true;
      // Another browser tab may have saved a goal. Preserve any local unsaved draft.
      for (const entry of analyses.values()) {
        const position = positions.get(entry.symbol);
        if (!position || entry.goalVersion <= (position.goalVersion || 0)) continue;
        const draft = goalDrafts.get(entry.symbol);
        const clean = draft === undefined || draft.trim() === (position.investmentGoal || "").trim();
        Object.assign(position, { investmentGoal: entry.goal || "", goalVersion: entry.goalVersion });
        if (clean) {
          goalDrafts.delete(entry.symbol);
          if (goalFieldSymbol === entry.symbol) goalFieldSymbol = "";
        } else goalMessages.set(entry.symbol, { text: "The saved goal changed. Your draft is still unsaved." });
        document.dispatchEvent(new CustomEvent("investment-goal-updated", { detail: { position } }));
      }
      analysisError = "";
    } catch (error) {
      if (version !== analysisVersion) return;
      analysisError = error.message;
    } finally {
      if (body) ensuringAnalyses--;
    }
    renderAnalysis();
    if (activeTab === "chat") renderChat();
    scheduleAnalysisPoll();
  }

  function refreshForNewDay() {
    if (!positionsLoaded || lastDailyCheck === zurichDay()) return;
    if (!positions.size && !portfolioFeedback?.changes?.length) return;
    // Closed portfolios can still have a recent sale. A read refreshes its seven-day window.
    renderAnalysis();
    loadAnalyses(positions.size ? {} : undefined);
  }

  async function saveGoal(event) {
    event.preventDefault();
    const symbol = selectedSymbol;
    if (!positions.has(symbol) || savingGoals.has(symbol)) return;
    const previousRevision = positions.get(symbol).revision;
    const goal = byId("investment-goal").value.trim();
    savingGoals.add(symbol);
    goalMessages.delete(symbol);
    renderAnalysis();
    try {
      const data = await request("/api/positions/" + encodeURIComponent(symbol) + "/goal", jsonRequest("PUT", { investmentGoal: goal }));
      if (positions.get(symbol)?.revision === previousRevision) positions.set(symbol, data.position);
      const previous = analyses.get(symbol);
      portfolioFeedback = null;
      analysesLoaded = false;
      if (previous && previous.goalVersion !== data.position.goalVersion) {
        analyses.set(symbol, { ...previous, status: "missing", outdated: Boolean(previous.analysis) });
      }
      // Keep any newer edit the user typed while the save request was running.
      if ((goalDrafts.get(symbol) || "").trim() === goal) goalDrafts.set(symbol, data.position.investmentGoal || "");
      goalMessages.set(symbol, { text: "Goal saved." });
      document.dispatchEvent(new CustomEvent("investment-goal-updated", {
        detail: { position: data.position, previousRevision }
      }));
      loadAnalyses({});
    } catch (error) {
      goalMessages.set(symbol, { text: error.message, error: true });
    } finally {
      savingGoals.delete(symbol);
      renderAnalysis();
    }
  }

  function chatContext() {
    const scope = byId("chat-context").value;
    return { scope, symbol: scope === "stock" ? selectedSymbol : null,
      key: scope === "stock" ? "stock:" + selectedSymbol : "portfolio" };
  }

  function contextQuery(context) {
    const query = new URLSearchParams({ scope: context.scope });
    if (context.symbol) query.set("symbol", context.symbol);
    return query;
  }

  function canChat(context) {
    return positions.size > 0 && (context.scope === "portfolio" || positions.has(context.symbol));
  }

  function nextChatVersion(key) {
    const version = (chatVersions.get(key) || 0) + 1;
    chatVersions.set(key, version);
    return version;
  }

  function acceptChat(context, data, version) {
    if (chatVersions.get(context.key) !== version) return;
    chatCache.set(context.key, data);
    showConfiguration(data.configuration);
    const submission = unconfirmedMessages.get(context.key);
    if (submission && data.messages?.some((message) => message.id === submission.requestId || message.id === submission.requestId + ":user")) {
      unconfirmedMessages.delete(context.key);
      chatErrors.delete(context.key);
      if (chatDrafts.get(context.key)?.trim() === submission.message) chatDrafts.set(context.key, "");
    }
  }

  function renderChat() {
    const context = chatContext();
    const data = chatCache.get(context.key);
    const valid = canChat(context);
    const available = configuration?.configured === true;
    byId("chat-context-label").textContent = context.scope === "portfolio"
      ? positions.size + (positions.size === 1 ? " saved position" : " saved positions")
      : positions.has(context.symbol) ? context.symbol : "Select a portfolio stock";
    if (loadedChatKey !== context.key) {
      loadedChatKey = context.key;
      byId("chat-input").value = chatDrafts.get(context.key) || "";
    }
    const loading = loadingChats.has(context.key) && !data;
    const pending = Boolean(data?.pendingRequestId) || sendingChats.has(context.key);
    byId("chat-input").disabled = !valid || !available;
    byId("chat-send").disabled = !valid || !available || pending || loading || unconfirmedMessages.has(context.key);
    byId("chat-send").textContent = pending ? "Waiting…" : "Send ↗";

    const messages = data?.messages || [];
    const contentKey = JSON.stringify(messages);
    const log = byId("chat-messages");
    if (renderedChatKey !== context.key || renderedChatContent !== contentKey) {
      const changedThread = renderedChatKey !== context.key;
      const previousScroll = log.scrollTop;
      const nearBottom = log.scrollHeight - log.clientHeight - log.scrollTop < 50;
      renderedChatKey = context.key;
      renderedChatContent = contentKey;
      log.replaceChildren();
      if (!messages.length) {
        const empty = document.createElement("p");
        empty.className = "chat-empty";
        empty.textContent = !positions.size ? "Add a position to start a conversation."
          : !valid ? "Choose a saved stock, or switch to Portfolio."
          : "Ask a question to examine your investment thesis.";
        log.append(empty);
      }
      messages.forEach((message) => {
        const article = document.createElement("article");
        article.className = "chat-message" + (message.role === "user" ? " is-user" : "");
        const label = document.createElement("span");
        label.className = "chat-message-label";
        label.textContent = message.role === "user" ? "You" : "Claude";
        const copy = document.createElement("div");
        copy.className = "research-copy";
        article.append(label);
        if (message.role === "user") {
          const paragraph = document.createElement("p");
          paragraph.textContent = message.text;
          copy.append(paragraph);
        } else if (message.status === "queued" || message.status === "running") {
          copy.textContent = message.status === "queued" ? "Waiting to research your question…" : "Considering the evidence…";
        } else if (message.status === "error") {
          const paragraph = document.createElement("p");
          paragraph.textContent = message.error || "The response could not be completed.";
          const retry = document.createElement("button");
          retry.type = "button";
          retry.className = "assistant-button";
          retry.textContent = "Retry reply";
          retry.disabled = !available || pending;
          retry.addEventListener("click", () => retryReply(context, message.id, messages));
          copy.append(paragraph, retry);
        } else {
          const recommendation = recommendationOf(message);
          if (recommendation) article.append(recommendationBadge(recommendation));
          appendResearch(copy, message.blocks || [], true, recommendation);
          if (message.warnings?.length) {
            const warning = document.createElement("p");
            warning.className = "assistant-status";
            warning.textContent = message.warnings.join(" ");
            copy.append(warning);
          }
        }
        article.append(copy);
        log.append(article);
      });
      // Scroll the transcript only. Reply completion must not move the page.
      if (changedThread || nearBottom) log.scrollTop = log.scrollHeight;
      else log.scrollTop = previousScroll;
    }

    const error = chatErrors.get(context.key);
    const status = byId("chat-status");
    status.textContent = error || (loading ? "Loading conversation…" : pending ? "Your reply will be saved here if you switch stocks." : "");
    status.classList.toggle("is-error", Boolean(error));
    byId("chat-retry-send").hidden = !unconfirmedMessages.has(context.key);
    byId("chat-retry-send").disabled = sendingChats.has(context.key) || !available;
  }

  function scheduleChatPoll() {
    clearTimeout(chatTimer);
    const context = chatContext();
    if (document.hidden || activeTab !== "chat" || !canChat(context)) return;
    if (chatCache.get(context.key)?.pendingRequestId) {
      chatTimer = setTimeout(() => loadChat(), 1800);
    }
  }

  async function loadChat() {
    const context = chatContext();
    if (!canChat(context)) { renderChat(); return; }
    if (sendingChats.has(context.key)) { scheduleChatPoll(); return; }
    loadingChats.add(context.key);
    const version = nextChatVersion(context.key);
    if (chatContext().key === context.key) renderChat();
    try {
      const data = await request("/api/chat?" + contextQuery(context));
      acceptChat(context, data, version);
      if (chatVersions.get(context.key) === version && !unconfirmedMessages.has(context.key)) chatErrors.delete(context.key);
    } catch (error) {
      if (chatVersions.get(context.key) === version) chatErrors.set(context.key, error.message);
    } finally {
      loadingChats.delete(context.key);
    }
    if (chatContext().key === context.key) renderChat();
    scheduleChatPoll();
  }

  async function submitChat(context, submission) {
    if (sendingChats.has(context.key)) return;
    sendingChats.add(context.key);
    chatErrors.delete(context.key);
    let failed = false;
    const version = nextChatVersion(context.key);
    renderChat();
    try {
      const data = await request("/api/chat", jsonRequest("POST", submission));
      acceptChat(context, data, version);
      unconfirmedMessages.delete(context.key);
      if (chatDrafts.get(context.key)?.trim() === submission.message) chatDrafts.set(context.key, "");
      if (chatContext().key === context.key && byId("chat-input").value.trim() === submission.message) byId("chat-input").value = "";
    } catch (error) {
      failed = true;
      chatErrors.set(context.key, error.message);
      if (error.status) unconfirmedMessages.delete(context.key);
      else unconfirmedMessages.set(context.key, submission);
    } finally {
      sendingChats.delete(context.key);
      if (chatContext().key === context.key) renderChat();
      scheduleChatPoll();
      // Check whether a timed-out POST was accepted before offering a same-ID retry.
      if (failed && chatContext().key === context.key) loadChat();
    }
  }

  function sendChat(event) {
    event.preventDefault();
    const context = chatContext();
    const message = byId("chat-input").value.trim();
    if (!message || !canChat(context) || !configuration?.configured || loadingChats.has(context.key) || sendingChats.has(context.key) || unconfirmedMessages.has(context.key) || chatCache.get(context.key)?.pendingRequestId) return;
    const submission = { scope: context.scope, message, requestId: crypto.randomUUID() };
    if (context.symbol) submission.symbol = context.symbol;
    unconfirmedMessages.set(context.key, submission);
    submitChat(context, submission);
  }

  function retryReply(context, requestId, messages) {
    const index = messages.findIndex((message) => message.id === requestId);
    const user = messages.slice(0, index).reverse().find((message) => message.role === "user");
    if (!user) return;
    const submission = { scope: context.scope, message: user.text, requestId, retry: true };
    if (context.symbol) submission.symbol = context.symbol;
    submitChat(context, submission);
  }

  function selectTab(tab) {
    renderOverview();
    if (!["analysis", "chat"].includes(tab) || activeTab === tab) return;
    activeTab = tab;
    renderModelLabel();
    for (const name of ["analysis", "chat"]) {
      byId(name + "-pane").hidden = name !== tab;
    }
    clearTimeout(chatTimer);
    if (tab === "chat") { renderChat(); loadChat(); }
  }

  function selectStock(symbol) {
    if (selectedSymbol === symbol) return;
    selectedSymbol = symbol;
    renderAnalysis();
    if (activeTab === "chat") { renderChat(); loadChat(); }
  }

  function updatePositions(items, symbol) {
    // The portfolio summary must reflect the holdings sent by this refresh.
    portfolioFeedback = null;
    analysesLoaded = false;
    positions.clear();
    items.forEach((position) => positions.set(position.symbol, position));
    positionsLoaded = true;
    portfolioError = "";
    if (symbol !== undefined) selectedSymbol = positions.has(symbol) ? symbol : "";
    else if (!positions.has(selectedSymbol)) selectedSymbol = items[0]?.symbol || "";
    renderAnalysis();
    renderChat();
    // The server queues research only for holdings that need a new assessment.
    loadAnalyses(items.length ? {} : undefined);
    if (activeTab === "chat") loadChat();
  }

  function init() {
    if (initialized) return;
    initialized = true;
    byId("overview-add-stock").addEventListener("click", () => window.openStockSearch());
    byId("investment-goal-form").addEventListener("submit", saveGoal);
    byId("investment-goal").addEventListener("input", (event) => {
      goalDrafts.set(selectedSymbol, event.target.value);
      goalMessages.delete(selectedSymbol);
      byId("investment-goal-status").textContent = "Unsaved goal";
      byId("investment-goal-status").classList.remove("is-error");
    });
    byId("assessment-retry").addEventListener("click", () => loadAnalyses({ symbols: [selectedSymbol], retry: true }));
    byId("chat-context").addEventListener("change", () => { renderChat(); loadChat(); });
    byId("chat-input").addEventListener("input", (event) => chatDrafts.set(chatContext().key, event.target.value));
    byId("chat-form").addEventListener("submit", sendChat);
    byId("chat-retry-send").addEventListener("click", () => {
      const context = chatContext();
      const submission = unconfirmedMessages.get(context.key);
      if (submission) submitChat(context, submission);
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) { clearTimeout(analysisTimer); clearTimeout(chatTimer); return; }
      loadAnalyses(positions.size ? {} : undefined);
      if (activeTab === "chat") loadChat();
    });
    loadAnalyses();
  }

  return { init, updatePositions, selectStock, selectTab, setPortfolioError, refreshForNewDay,
    refreshConfiguration: () => loadAnalyses() };
})();
