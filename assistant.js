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

  async function request(url, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(url, { ...options, signal: controller.signal, cache: "no-store" });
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

  function appendResearch(container, blocks) {
    const headings = /^(Assessment|Goal fit|Evidence and counterargument|Main risks|What would change this view|Sources)$/i;
    for (const block of blocks || []) {
      const text = typeof block.text === "string" ? block.text : "";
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
      const sources = document.createElement("div");
      sources.className = "research-sources";
      appendSources(sources, [block]);
      if (sources.childElementCount) container.append(sources);
    }
  }

  function assessmentSummary(blocks) {
    const text = (blocks || []).map((block) => block.text || "").join("\n\n").trim()
      .replace(/^(?:#{1,4}\s*)?(?:\*\*)?Assessment(?:\*\*)?:?\s*/i, "");
    const first = text.split(/\n\s*\n/)[0] || text;
    return first.length > 450 ? first.slice(0, 447).trimEnd() + "…" : first;
  }

  function renderAnalysis() {
    const position = positions.get(selectedSymbol);
    const entry = analyses.get(selectedSymbol);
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
    else if (analysisError) message = analysisError;
    else if (entry?.status === "queued") message = "Your daily assessment is queued.";
    else if (entry?.status === "running") message = "Researching current evidence and your investment goal…";
    else if (entry?.error) message = entry.error;
    else if (entry?.status === "unavailable" || configuration?.configured === false) message = "Your goal can be saved while AI is unavailable.";
    else if (!entry || entry.status === "missing") message = "Checking your daily assessment…";
    if (entry?.outdated && entry.analysis) {
      message += (message ? " " : "") + "Showing a previous assessment; its date or saved goal differs from the current request.";
    }
    if (entry?.analysis?.warnings?.length) message += (message ? " " : "") + entry.analysis.warnings.join(" ");
    status.textContent = message;
    status.classList.toggle("is-error", Boolean(analysisError || entry?.error));
    byId("assessment-retry").hidden = !position || !(analysisError || entry?.status === "error");
    byId("assessment-retry").disabled = entry?.status === "queued" || entry?.status === "running";

    const blocks = entry?.analysis?.blocks || [];
    const key = selectedSymbol + JSON.stringify(blocks);
    byId("assessment-result").hidden = !position || !blocks.length;
    if (key !== analysisContentKey) {
      analysisContentKey = key;
      byId("assessment-summary").textContent = assessmentSummary(blocks);
      byId("assessment-content").replaceChildren();
      byId("assessment-sources").replaceChildren();
      byId("assessment-details").open = false;
      appendResearch(byId("assessment-content"), blocks);
      appendSources(byId("assessment-sources"), blocks, 3);
    }
  }

  function scheduleAnalysisPoll() {
    clearTimeout(analysisTimer);
    const pending = [...analyses.values()].some((entry) => ["queued", "running"].includes(entry.status));
    if (!document.hidden && pending) analysisTimer = setTimeout(() => loadAnalyses(), 1800);
  }

  async function loadAnalyses(body) {
    if (!body && ensuringAnalyses) return;
    clearTimeout(analysisTimer);
    if (body) ensuringAnalyses++;
    const version = ++analysisVersion;
    try {
      const data = await request("/api/analyses", body ? jsonRequest("POST", body) : {});
      if (version !== analysisVersion) return;
      showConfiguration(data.configuration);
      analyses = new Map((data.analyses || []).map((entry) => [entry.symbol, entry]));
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

  async function saveGoal(event) {
    event.preventDefault();
    const symbol = selectedSymbol;
    if (!positions.has(symbol) || savingGoals.has(symbol)) return;
    const goal = byId("investment-goal").value.trim();
    savingGoals.add(symbol);
    goalMessages.delete(symbol);
    renderAnalysis();
    try {
      const data = await request("/api/positions/" + encodeURIComponent(symbol) + "/goal", jsonRequest("PUT", { investmentGoal: goal }));
      positions.set(symbol, data.position);
      const previous = analyses.get(symbol);
      if (previous && previous.goalVersion !== data.position.goalVersion) {
        analyses.set(symbol, { ...previous, status: "missing", outdated: Boolean(previous.analysis) });
      }
      // Keep any newer edit the user typed while the save request was running.
      if ((goalDrafts.get(symbol) || "").trim() === goal) goalDrafts.set(symbol, data.position.investmentGoal || "");
      goalMessages.set(symbol, { text: "Goal saved." });
      document.dispatchEvent(new CustomEvent("investment-goal-updated", { detail: { position: data.position } }));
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
          appendResearch(copy, message.blocks || []);
          if (message.warnings?.length) {
            const warning = document.createElement("p");
            warning.className = "assistant-status";
            warning.textContent = message.warnings.join(" ");
            copy.append(warning);
          }
        }
        article.append(label, copy);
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
    activeTab = tab;
    renderModelLabel();
    for (const name of ["analysis", "chat"]) {
      byId(name + "-tab").setAttribute("aria-selected", String(name === tab));
      byId(name + "-tab").tabIndex = name === tab ? 0 : -1;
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

  function updatePositions(items) {
    positions.clear();
    items.forEach((position) => positions.set(position.symbol, position));
    renderAnalysis();
    renderChat();
    // The server decides which saved holdings need research; Explore stocks are excluded.
    loadAnalyses(items.length ? {} : undefined);
    if (activeTab === "chat") loadChat();
  }

  function init() {
    if (initialized) return;
    initialized = true;
    byId("analysis-tab").addEventListener("click", () => selectTab("analysis"));
    byId("chat-tab").addEventListener("click", () => selectTab("chat"));
    document.querySelector(".assistant-tabs").addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      event.stopPropagation();
      const tab = event.key === "Home" ? "analysis" : event.key === "End" ? "chat" : activeTab === "chat" ? "analysis" : "chat";
      selectTab(tab);
      byId(tab + "-tab").focus({ preventScroll: true });
    });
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

  return { init, updatePositions, selectStock };
})();
