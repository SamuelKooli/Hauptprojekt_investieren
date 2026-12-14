# Asset Tracker

A small English-language stock dashboard with stock search, a saved portfolio, daily Claude assessments and a critical research chat. Search by company or symbol, choose an exchange, and add up to 30 positions. Each position can have an investment goal. Apple, Microsoft, NVIDIA, Amazon and Alphabet remain available under **Explore**; they are not automatically treated as holdings.

## Run locally

You need Python 3.11 or newer. On a new checkout, create an isolated environment and install the Claude client and time-zone data:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The Windows starter uses `.venv` automatically when it exists. Charts and portfolio storage can still run without the AI dependencies or an API key; the research panel explains what is missing.

**On Windows, double-click `Start Asset Tracker.cmd`.** It starts the server on port 8000 and opens **http://localhost:8000** in your default browser. If Asset Tracker is already running, it just opens the existing server. Keep the server window open while using the app; close it or press Ctrl+C to stop. After restarting your computer, run the starter again.

You can also type **http://localhost:8000** directly into your browser's address bar while the server is running. This address points to your own computer.

To start it manually:

```sh
.\.venv\Scripts\python.exe server.py
```

Open **http://localhost:8000** in your browser. Stop the server with Ctrl+C. Add `--open` to open the browser automatically. If your system uses the Windows Python launcher, try `py server.py` instead. You can choose a different port with `python server.py --port 8080`.

On this project's current Windows machine, Python is installed but its launcher is not registered. Run this from the project folder in PowerShell:

```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" server.py
```

Opening `index.html` directly or using only a static HTML preview will display the layout, but cannot load the Python API.

## What each part does

| File | Purpose |
| --- | --- |
| `index.html` | Page structure, controls and chart container. |
| `styles.css` | Custom light theme, responsive layout and chart styling. Bootstrap supplies a few layout utilities via CDN; the custom styles also cover those layouts if the CDN is unavailable. |
| `script.js` | Saved/exploration stock navigation, chart requests, coordinates, hover values and position summary. |
| `motion.js` | Chart transitions, quote transitions, selection markers and entrance animations. |
| `stock-search.js` | Debounced search, temporary lookup cache, result rendering and keyboard selection. |
| `portfolio.js` | Add Position form, saving holdings and loading the saved portfolio. |
| `server.py` | Serves the page, requests Yahoo Finance data and caches it in SQLite. |
| `portfolio.py` | Validates purchase inputs and reads/writes portfolio positions in SQLite. |
| `search_matching.py` | Accent-insensitive matching and bounded typo-correction candidates. |
| `assistant.js` | Analysis/Chat tabs, saved goal editing, job polling and scoped conversations. |
| `ai_service.py` | SQLite assessment/chat storage, daily caching and the background job queue. |
| `ai_provider.py` | Bounded Claude API calls, native conversation history and safe source links. |
| `ai_budget.py` | Shared local spending estimates, reservations and daily/monthly limits. |
| `prompts.py` | The complete English analysis and chat instructions, with a cache version. |
| `Start Asset Tracker.cmd` | Finds Python, starts the local app and opens the default browser. |

## Where the prices come from

The browser calls our own **`GET /api/chart?symbol=AAPL&range=1mo`** endpoint. The Python server requests Yahoo Finance's public chart endpoint, which returns both the latest available regular-session quote and historical timestamp/price pairs. The chart plots the returned closing prices: five-minute bars for **1D**, daily bars for **1M**, **6M** and **1Y**. Missing observations are omitted; prices are never replaced with generated sample data.

The displayed change compares the latest quote with the previous trading session's close. It is separate from the change across the chart's selected range. Dates use the stock exchange's timezone. The page displays the quote timestamp and checks for data every minute while visible.

This Yahoo endpoint currently needs no API key. It is unofficial and has no availability guarantee; quotes may be delayed. See the [yfinance project's explanation of Yahoo's public APIs](https://ranaroussi.github.io/yfinance/). We call the endpoint with Python's standard library rather than installing yfinance.

## Search and add a position

1. Type a company name or ticker into **Search stocks**. After a short typing pause, the browser calls **`GET /api/search?q=Tesla`**. The server queries Yahoo Finance's public search endpoint and returns up to eight stock listings. Company, symbol and exchange help distinguish listings in different countries. See the [provider search documentation from the yfinance project](https://ranaroussi.github.io/yfinance/reference/api/yfinance.Search.html).
2. Select **Add** beside the intended listing. The **Latest market price** is fetched and displayed automatically. Enter your **Shares**, **Your average buy price** and **Purchase currency**, then select **Save position**. The trading currency is suggested when available, and you can change it to the currency you paid in.
3. The browser sends **`POST /api/positions`**. The server verifies the stock against provider data, validates the purchase inputs and saves the position. It then appears under **Portfolio** with its real chart and a summary of your shares, average cost and invested amount.
4. On the next page load, **`GET /api/positions`** restores your holdings from SQLite. A stock already held offers **View** in search results.

Exact ticker matches are listed first, followed by company-name matches and prefixes. Accent differences such as **Nestle / Nestlé** do not affect name ranking. Matches at the same relevance keep Yahoo's order, so listings are not arbitrarily reassigned to a preferred exchange. Each row shows the ticker, company and exchange; the whole row opens Add or View.

Search also tolerates spelling mistakes. It first enables Yahoo's fuzzy search. If those results do not convincingly match, the backend checks a bounded set of adjacent-letter swaps using real provider searches. Short or exact stock symbols retain their normal priority. Approximate results carry an optional `matchedQuery` field, shown as **Similar match** and **Similar matches for …** in the interface. The typed query stays unchanged; adding a position still requires choosing a listing and saving the purchase form.

Correction checks are limited to 12 alternative queries, in batches of at most three concurrent requests, under a shared six-second search budget. The helpers in `search_matching.py` compare accents consistently and recognize a single inserted, deleted, replaced or swapped letter. Returned symbols and company names always come from provider responses.

Press **/** to focus search, **↑ / ↓** to move between results, **Enter** to choose, and **Escape** to close. The clear button resets the query. A small loading indicator, result count and explicit empty/error states describe what is happening. Recent query results are cached in browser memory for one minute (up to 20 queries); they disappear on reload. Saved positions still come from SQLite.

This feature stores one current position per listing, with up to eight decimal places for shares and purchase price. Repeated additions are rejected rather than silently changing an existing purchase. Editing, selling and transaction history are future features.

The purchase currency is stored independently from the quote currency. Average cost and invested amount use your purchase currency, with no foreign-exchange conversion or mixed-currency totals. Yahoo prices quoted in British pence or South African cents are converted consistently to GBP or ZAR, including the historical chart.

**Your average buy price** means what you actually paid per share, as shown by your broker. A public market-data API does not know your personal purchases. The automatically fetched current quote is therefore displayed separately and is never silently stored as your historical purchase price.

## Where SQLite is used

The server creates **`data/market_cache.sqlite3`** as needed. Its tables serve different purposes:

- **`positions`** stores your actual holdings, purchase details, investment goal and goal version. Decimal quantities and prices are stored as text and calculated with Python's `Decimal` to avoid binary rounding errors. One SQLite transaction checks duplicates and the 30-position limit before inserting. Existing databases receive the new goal columns without replacing purchase data.
- **`market_cache`** stores provider responses for each stock and chart range, with their retrieval time. Requests reuse responses for 60 seconds for **1D** or five minutes for longer ranges. The Refresh button rechecks the server and respects these cache times.
- **`ai_analyses`** stores the assessment, sources, model, prompt version, goal version, original input snapshot, market timestamps, usage and job state. Results are reused for the same Zurich calendar day and analysis configuration.
- **`ai_chat_requests`** stores the portfolio conversation and a separate conversation for each saved listing. Each exchange includes its request ID, user message, response, original provider history and context snapshot. Native tool/citation blocks remain private to the server.
- **The AI usage ledger** counts local cost estimates and in-flight reservations across models and server restarts. It stores usage metadata, never API keys or prompts.

If Yahoo is unavailable, the server can return an older saved response. The page explicitly marks it as saved data and shows its retrieval date. Without saved data it shows an error and a retry action. The database is excluded from Git and cannot be downloaded through the local server.

Existing database files are upgraded as needed. No example holdings are inserted. The database is the source of truth for your portfolio, goals and conversations, so keep a copy of it when moving the project to another computer.

## Configure Claude

The integration uses the Anthropic API, including its web-search tool. Create an API key in your Anthropic account and enable API billing/access. In a PowerShell window opened in this project folder, set the key and start the server from that same window:

```powershell
$trackerKey = Read-Host "Anthropic API key" -AsSecureString
$env:ANTHROPIC_API_KEY = [System.Net.NetworkCredential]::new("", $trackerKey).Password
.\.venv\Scripts\python.exe server.py
```

Stop an already running Asset Tracker server before restarting with a new key, then open **http://localhost:8000**. If the server was started in the background, end that project's Python `server.py` process in Task Manager first. The secure prompt keeps the key out of displayed output and PowerShell command history. Environment variables set with `$env:` apply only to that terminal and the processes it starts. To use the double-click starter in future sessions, set `ANTHROPIC_API_KEY` through your Windows user environment-variable settings, then open a new starter process.

Daily assessments use **Claude Haiku 5.5** (`claude-haiku-5-5`); stock and portfolio chats use **Claude Sonnet 5.5** (`claude-sonnet-5-5`). Backend-only overrides are `ANTHROPIC_ANALYSIS_MODEL` and `ANTHROPIC_CHAT_MODEL`. The older `ANTHROPIC_MODEL` setting remains a fallback for chat only. Changing the chat model does not invalidate daily reports. The local budget guard accepts models with a known pricing entry; extend that entry before selecting another model.

The API key is used only for server-to-Anthropic authentication. It is not included in prompts, browser responses, database records or application error messages. Private source, environment and database files cannot be downloaded through this server. A `.env` file is not loaded automatically. Never paste the real key into chat, HTML, JavaScript or tracked source files.

Model tokens and web searches are charged by Anthropic. The application allows at most three web searches per assessment or chat answer, two simultaneous Claude jobs, bounded research continuations and no automatic provider retries. See the [Claude API pricing](https://platform.claude.com/docs/en/about-claude/pricing) and [web-search documentation](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool).

### Check a rejected key

Stop the server with **Ctrl+C**. In the same PowerShell window, run:

```powershell
.\.venv\Scripts\python.exe check_claude.py
```

This checks the two configured models through the metadata API; it does not generate an answer or start portfolio research. The diagnostic prints the HTTP status, a fixed explanation and the API's reason with credentials redacted. It never prints full SDK exceptions, requests or authentication headers. It also reports whether custom endpoint/header settings exist, without showing their values. A successful metadata check confirms credentials and model access, not generation or billing.

- **401**: Anthropic rejected the credential. Copy an active API key from the [Claude Console](https://platform.claude.com/settings/keys), then repeat the secure key entry above. OpenAI and OpenRouter keys do not authenticate with the direct Anthropic API used by this project.
- **403**: The key lacks permission for the requested resource. Check its workspace and model permissions.
- **402**: Check the account's API billing or payment details.
- **400**: Read the redacted provider reason. This can identify low credits, an account restriction, workspace settings or an invalid request; it does not by itself prove a bad key or disabled web search. The metadata check does not use web search.
- **404**: The configured model may be unavailable to this account.

After correcting the setting, start `server.py` again in that same terminal. Use **Retry analysis** for failed reports; reloading alone does not repeat failed paid jobs. Keep the key out of diagnostic messages you share. See [Anthropic's error documentation](https://platform.claude.com/docs/en/api/errors).

## Spending limits

The backend defaults to **1 USD per Zurich calendar day** and **10 USD per calendar month**, shared by reports and chats. Override these locally with `AI_DAILY_BUDGET_USD` and `AI_MONTHLY_BUDGET_USD`, then restart the server. Zero blocks new paid requests; an empty value disables that one period. Invalid settings fail closed.

Before each model request, including a research continuation, SQLite atomically reserves a conservative estimated amount. Other requests count that reservation when checking remaining budget. Reported token/search usage settles completed requests; definitive HTTP rejections such as invalid credentials release that request's reservation, while uncertain timeouts keep theirs counted. Restarting or reloading does not reset usage. Cached reports and conversations remain readable after the limit is reached.

These are **local estimates, not a guaranteed ceiling on Anthropic's invoice**. Haiku estimates deliberately use its higher context pricing, and cache usage is counted conservatively. Research input sizes, interrupted calls and future price changes can differ from an upfront estimate. If a completed call exceeds its reservation, its reported estimate is counted and further calls stop. The panel displays estimated usage including reservations. Update the pricing entries when the provider changes prices.

For the provider-enforced monthly ceiling, open [Anthropic Spend limits](https://platform.claude.com/settings/spend-limits) and set the monthly limit for the API workspace or organization to **10 USD**. This application does not change your account settings. See [Anthropic's limit documentation](https://platform.claude.com/docs/en/api/rate-limits#setting-your-own-spend-limit).

## Daily assessments and chat

On portfolio load, the browser sends **`POST /api/analyses`**. The server queues only missing assessments for saved holdings; Explore stocks are excluded. **`GET /api/analyses`** returns progress and results while work continues. Charts remain usable during research. Cached failures are retried only through **Retry analysis**.

Each assessment uses the company's verified listing, its saved goal, dated Yahoo observations and Claude's cited research. `prompts.py` contains the exact instructions: independent judgment, a clear assessment, goal fit, supporting evidence, the strongest counterargument, concrete risks and observable reasons to change the view. A stock without a goal receives a general assessment. Missing sources or stale market data are identified explicitly.

**Save goal** sends **`PUT /api/positions/{symbol}/goal`** with `investmentGoal` (up to 500 characters). A real change increments its version and queues a new assessment for that stock. An older response cannot become the current goal's assessment. Chat discussions never change goals automatically.

The **Chat** tab supports **This stock** and **Portfolio**. **`GET /api/chat?scope=stock&symbol=AAPL`** or **`GET /api/chat?scope=portfolio`** loads that conversation. **`POST /api/chat`** sends `scope`, optional stock `symbol`, `message` and a UUID `requestId`. Reusing an ID retrieves the same exchange; an explicit retry of a failed exchange also includes `retry: true`. Only one answer per conversation runs at a time.

Replies use current saved goals, timestamped market data, dated assessments and the latest 20 completed exchanges. The full transcript remains stored and visible. Older assessment context is marked outdated when its day, goal or analysis configuration differs. Claude researches fresh facts when needed and does not automatically search for every conceptual follow-up. Portfolio chat does not invent cross-currency totals or allocations.

Chat jobs take priority over waiting daily assessments. Interrupted jobs receive an explicit retry state after restart; existing finished results remain available. Native source links are displayed without treating model text as executable HTML.

## Interface and animation

The light theme uses frosted glass surfaces in pearl, mint and petrol with copper accents. CSS controls translucency, hover feedback and the sliding selection surfaces. Browsers without backdrop filtering get an opaque fallback.

The workspace contains the price chart and a compact research panel with Analysis/Chat tabs. Search stays in the top bar; a native **Stock** dropdown and previous/next buttons switch between holdings and exploration stocks. The chart keeps a useful height and a bounded width. On narrower screens the research panel follows the chart. The conversation scrolls within its own panel, and longer assessments expand on request.

`motion.js` uses the browser's built-in animation tools, with no animation framework. The first chart reveals from left to right. Later charts move between their old and new shapes, continuing from the visible frame if another selection arrives mid-transition. The settled line always contains every original price observation. Hover prices are temporarily disabled during the visual transition.

Quote changes slide between the actual old and new prices. Quick cached requests keep the layout stable; longer requests show a delayed loading indicator. Background refreshes preserve the current view. The operating system's reduced-motion preference switches the interface to immediate updates.

## Checks

Backend checks use Python's built-in unittest module:

```sh
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Tests cover portfolio migration, daily/goal-version caching, partial failures, prioritization, duplicate submissions, scoped chat persistence, native Claude citation history and HTTP validation. Claude responses and market research are mocked; automated tests do not spend API credits.

In the browser, check search/Add, chart ranges, goal Save, Analysis/Chat tabs, conversation reloads, missing-key and retry states, rapid stock/context switches and narrow layouts. End-to-end checks use a temporary database so fixtures never enter the real portfolio. A live Claude response can be verified after configuring your API key.
