# Asset Tracker

A small English-language stock dashboard with local accounts, stock search, a saved portfolio, recorded sales, daily Claude assessments and a critical research chat. Search by company or symbol, choose an exchange, and add up to 30 positions. Each position can have an investment goal. The chart and stock selector show the holdings saved in your account.

## Run locally

You need Python 3.11 or newer. On a new checkout, create an isolated environment and install the Claude client and time-zone data:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The Windows starter uses `.venv` automatically when it exists. Charts and portfolio storage can still run without the AI dependencies or an API key; the research panel explains what is missing.

**On Windows, double-click `Start Asset Tracker.cmd`.** It starts the server on port 8000 and opens **http://localhost:8000** in your default browser. If Asset Tracker is already running with the same code, it just opens the existing server. If the running server is from an older version (for example after `git pull`), the starter stops it and starts the new one, so new pages and routes work without a manual restart. It does this with a random token that the server writes to `data/` at startup; web pages cannot read it. Keep the server window open while using the app; close it or press Ctrl+C to stop. After restarting your computer, run the starter again.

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

## Open it from the GitHub Pages link

The GitHub Pages address only serves a start page; the app itself always runs on your computer. When the local server is running, the page switches to **http://localhost:8000** by itself. Otherwise it waits and checks every few seconds. Chrome may ask once whether the page may access devices on your local network; allow it for the automatic switch. Safari blocks the check, so use the **Open localhost:8000** link there.

**Start button (Windows).** Double-click `Enable Start Button.cmd` once in the project folder. It registers the `assettracker://` link type for your Windows user (`HKCU\Software\Classes\assettracker`, no admin rights). The **Start Asset Tracker** button on the start page then runs `Start Asset Tracker.cmd --from-link` from this folder; the browser asks before it opens the link. The link's contents are ignored, so a web page can at most start your own local server, after your confirmation. Run the script again after moving the folder; `Disable Start Button.cmd` removes the registration. With `--from-link` the starter passes `--open --no-browser` to the server, so it reuses or restarts a server without opening a second tab.

**First-time visitors** see download and setup steps on the same page: download the ZIP from GitHub, install Python 3.11 or newer, then run `Start Asset Tracker.cmd`. Every person runs a separate copy with separate accounts and data.

## Host on your own server

On an always-on server, set `ASSET_TRACKER_PUBLIC_ORIGIN` to the website's actual HTTPS origin and `ASSET_TRACKER_DATA_DIR` to an absolute, persistent directory for its accounts and portfolios. Run `python server.py --hosted` under the server's service manager. Its HTTPS reverse proxy should forward requests to `127.0.0.1:8000` on that machine and preserve the original Host header. Use `--port` to change the internal port. The public URL becomes shareable once DNS and the proxy are configured.

Visitors register directly with Asset Tracker. The hosted installation starts with its own accounts and portfolios. To enable paid Claude research, the server operator can set `ANTHROPIC_API_KEY` in the service environment. The browser key settings are available only on local installations.

## Local accounts

Create an account on the first visit, using a username and password. Usernames contain 3–32 letters, numbers or underscores; passwords contain 8–128 characters. The **first account keeps your existing local portfolio, goals and AI conversations**. Additional accounts start with an empty portfolio. Sign out from the header to switch accounts.

These accounts belong to this local installation. They use no external sign-in API. Passwords are stored as salted scrypt hashes, and a seven-day session is carried in an HttpOnly, SameSite cookie. The browser does not store passwords or session tokens in local storage. Account changes reload the page to clear the previous account's drafts and cached conversations. There is no email or password-reset flow in this version.

The Python server checks the session before allowing market, portfolio, goal, sale or AI requests. `GET /api/auth/session` checks the session; `POST /api/auth/register` and `POST /api/auth/login` accept `username` and `password`; `POST /api/auth/logout` ends the current session. Account passwords are separate from the backend Anthropic API key.

## What each part does

| File | Purpose |
| --- | --- |
| `index.html` | Page structure, controls and chart container. |
| `styles.css` | Custom light theme, responsive layout and chart styling. Bootstrap supplies a few layout utilities via CDN; the custom styles also cover those layouts if the CDN is unavailable. |
| `script.js` | Portfolio navigation, chart requests, coordinates, hover values and position summary. |
| `motion.js` | Chart transitions, quote transitions, selection markers and entrance animations. |
| `stock-search.js` | Debounced search, temporary lookup cache, result rendering and keyboard selection. |
| `portfolio.js` | Add and edit position forms, removal confirmation and loading the saved portfolio. |
| `accounts.js` | Sign-in and registration forms, session checks and account switching. |
| `sales.js` | Record Sale form, safe retries and the compact sale history. |
| `server.py` | Serves the page, requests Yahoo Finance data and caches it in SQLite. |
| `portfolio.py` | Validates purchase inputs and reads/writes portfolio positions in SQLite. |
| `accounts.py` | Password hashing, expiring sessions and separate account databases. |
| `transactions.py` | Records sales and their exact realized profit in one SQLite transaction. |
| `search_matching.py` | Accent-insensitive matching and bounded typo-correction candidates. |
| `assistant.js` | Analysis/Chat tabs, saved goal editing, job polling and scoped conversations. |
| `ai_service.py` | SQLite assessment/chat storage, daily caching and the background job queue. |
| `ai_provider.py` | Bounded Claude API calls, native conversation history and safe source links. |
| `ai_budget.py` | Shared local spending estimates, reservations and daily/monthly limits. |
| `prompts.py` | The complete English analysis and chat instructions, with a cache version. |
| `Start Asset Tracker.cmd` | Finds Python, starts the local app and opens the default browser. |
| `Enable Start Button.cmd` / `Disable Start Button.cmd` | Register or remove the `assettracker://` link that lets the GitHub Pages start button run the local starter. |
| `launcher.js` | On GitHub Pages, replaces the app with a start page that finds the local server and switches to it. |
| `holdings.js` | Home view table: value, today, last month, gain since purchase and weight of every holding. |

## Where the prices come from

The browser calls our own **`GET /api/chart?symbol=AAPL&range=1mo`** endpoint. The Python server requests Yahoo Finance's public chart endpoint, which returns both the latest available regular-session quote and historical timestamp/price pairs. The chart plots the returned closing prices: five-minute bars for **1D**, daily bars for **1M**, **6M** and **1Y**. Missing observations are omitted; prices are never replaced with generated sample data.

The displayed change compares the latest quote with the previous trading session's close. It is separate from the change across the chart's selected range. Dates use the stock exchange's timezone. The page displays the quote timestamp and checks for data every minute while visible.

For a saved holding, **Market value** is its share quantity multiplied by the latest available quote. It updates with the displayed quote and uses that quote's currency, independently of the purchase currency used by **Average cost** and **Invested**. Decimal digits are multiplied exactly before currency formatting, including fractional shares. A missing quote shows a dash; an older retained quote keeps its original value and the existing saved-data warning. This calculation uses the already loaded market data and requires no additional API request or database field.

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

This feature stores one current position per listing, with up to eight decimal places for shares and purchase price. Repeated additions are rejected. To correct an existing holding, select it in **Portfolio**, choose **Edit**, then update its share count, average buy price or purchase currency. A correction updates the current holding and keeps its investment goal. Changing the currency uses the amount you entered in that currency.

To undo an entry made by mistake, open **Edit** and confirm **Remove position**. Corrections leave past sales and their recorded gains or losses intact. Use **Record sale** when shares were actually sold and you want to track the proceeds.

The browser sends corrections to `PUT /api/positions/{symbol}` and removals to `DELETE /api/positions/{symbol}`. Both use the revision from the opening of the form. SQLite checks it before changing the holding, so a form left open in one tab cannot overwrite a sale or correction from another.

The purchase currency is stored independently from the quote currency. Average cost and invested amount use your purchase currency, with no foreign-exchange conversion or mixed-currency totals. Yahoo prices quoted in British pence or South African cents are converted consistently to GBP or ZAR, including the historical chart.

**Your average buy price** means what you actually paid per share, as shown by your broker. A public market-data API does not know your personal purchases. The automatically fetched current quote is therefore displayed separately and is never silently stored as your historical purchase price.

## Record a sale

Select a held stock and choose **Record sale**. Enter the shares sold, actual execution price, fees and date from your broker. A partial sale reduces the holding; selling all remaining shares removes it from the active portfolio. This records a completed trade in Asset Tracker; it does not place an order with a broker.

Sale prices and fees use the holding's saved purchase currency. A quote in the same currency is offered as an editable suggestion. If the quote uses a different currency, enter the actual proceeds per share in your purchase currency from your broker's statement; no exchange rate is guessed.

The server calculates **realized profit = shares sold × sale price − fees − shares sold × average buy price** using exact decimal arithmetic. It saves the purchase-cost snapshot, gross and net proceeds, fees, currency, dates and realized profit. The average cost of any remaining shares stays unchanged. These records remain in **Sale history** after a full sale or a later repurchase, ready for future statistics. The collapsed history shows the latest 20 records; all records stay in SQLite.

`POST /api/sales` accepts a UUID `requestId`, `symbol`, decimal strings `quantity`, `price` and `fees`, and a `soldAt` date (`YYYY-MM-DD`). Updating the holding and saving the sale happen atomically. Overselling is rejected. Retrying the same request ID returns the original result, so a lost response cannot record the same sale twice. `GET /api/sales` returns the signed-in account's history.

## Where SQLite is used

The server creates these SQLite files as needed:

- **`data/accounts.sqlite3`** stores account IDs, usernames, password hashes and hashed session tokens.
- **`data/users/{account-id}.sqlite3`** stores each account's holdings, goals, sales, assessments and conversations. The server chooses this path from the verified session, never from a browser-supplied account ID.
- **`data/market_cache.sqlite3`** remains the shared market cache and AI spending ledger. When the first account is created, the original database is copied into its private file using SQLite's backup API. The original remains intact. Later accounts start empty, and creating accounts never resets the shared spending limits.

The tables serve different purposes:

- **`positions`** stores your actual holdings, purchase details, investment goal and goal version. Decimal quantities and prices are stored as text and calculated with Python's `Decimal` to avoid binary rounding errors. One SQLite transaction checks duplicates and the 30-position limit before inserting. Existing databases receive the new goal columns without replacing purchase data.
- **`sales`** keeps immutable execution and cost snapshots, including realized profit. Removing a fully sold holding does not delete these records.
- **`market_cache`** stores provider responses for each stock and chart range, with their retrieval time. Requests reuse responses for 60 seconds for **1D** or five minutes for longer ranges. The Refresh button rechecks the server and respects these cache times.
- **`ai_analyses`** stores the assessment, sources, model, prompt version, goal version, original input snapshot, market timestamps, usage and job state. Results are reused for the same Zurich calendar day and analysis configuration.
- **`ai_chat_requests`** stores the portfolio conversation and a separate conversation for each saved listing. Each exchange includes its request ID, user message, response, original provider history and context snapshot. Native tool/citation blocks remain private to the server.
- **The AI usage ledger** counts local cost estimates and in-flight reservations across models and server restarts. It stores usage metadata, never API keys or prompts.

If Yahoo is unavailable, the server can return an older saved response. The page explicitly marks it as saved data and shows its retrieval date. Without saved data it shows an error and a retry action. The database is excluded from Git and cannot be downloaded through the local server.

Existing database files are upgraded as needed. No example holdings are inserted. To back up or move accounts and their history, stop the server and copy the **entire `data` directory**, including `accounts.sqlite3`, the `users` directory and the shared database.

## Configure Claude

Sign in at **http://localhost:8000** with the first account created on this installation. Under **Research**, choose **Claude API key**, enter your Anthropic Console key and select **Verify and save**. The server checks access to the configured report and chat models using the Anthropic metadata API. Once both checks succeed, the running server uses the key for all local accounts. Each account keeps its own portfolio and conversations. Existing daily and monthly spending limits apply.

The masked field clears on submission. The application keeps the accepted key in server memory for this run and writes it to neither SQLite nor browser storage. A failed replacement leaves the current key active. Restarting the server clears the in-memory setting. You can enter the key again, or supply `ANTHROPIC_API_KEY` at startup.

To supply the key through PowerShell instead, use the following commands in the project folder. Enter the key at the hidden prompt after the first command.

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

The backend defaults to **1 USD per Zurich calendar day** and **10 USD per calendar month**, shared by reports, chats and all local accounts. Override these locally with `AI_DAILY_BUDGET_USD` and `AI_MONTHLY_BUDGET_USD`, then restart the server. Zero blocks new paid requests; an empty value disables that one period. Invalid settings fail closed.

Before each model request, including a research continuation, SQLite atomically reserves a conservative estimated amount. Other requests count that reservation when checking remaining budget. Reported token/search usage settles completed requests; definitive HTTP rejections such as invalid credentials release that request's reservation, while uncertain timeouts keep theirs counted. Restarting or reloading does not reset usage. Cached reports and conversations remain readable after the limit is reached.

These are **local estimates, not a guaranteed ceiling on Anthropic's invoice**. Haiku estimates deliberately use its higher context pricing, and cache usage is counted conservatively. Research input sizes, interrupted calls and future price changes can differ from an upfront estimate. If a completed call exceeds its reservation, its reported estimate is counted and further calls stop. The panel displays estimated usage including reservations. Update the pricing entries when the provider changes prices.

For the provider-enforced monthly ceiling, open [Anthropic Spend limits](https://platform.claude.com/settings/spend-limits) and set the monthly limit for the API workspace or organization to **10 USD**. This application does not change your account settings. See [Anthropic's limit documentation](https://platform.claude.com/docs/en/api/rate-limits#setting-your-own-spend-limit).

## Daily assessments and chat

When the portfolio contains holdings, the browser sends **`POST /api/analyses`**. The server queues missing assessments for those holdings. **`GET /api/analyses`** returns progress and results while work continues. Charts remain usable during research. Cached failures are retried only through **Retry analysis**.

Each completed stock assessment in **Research** gives one recommendation and a short reason. **Buy** is green, **Hold** is amber and **Sell** is red. Claude considers the saved goal and cites current research. If the model cannot support an action or returns an invalid answer, the report shows its status. An assessment can also supply a dated, cited company development for the portfolio overview.

**Save goal** sends **`PUT /api/positions/{symbol}/goal`** with `investmentGoal` (up to 500 characters). A real change increments its version and queues a new assessment for that stock. An older response cannot become the current goal's assessment. Chat discussions never change goals automatically.

The **Chat** tab supports **This stock** and **Portfolio**. **`GET /api/chat?scope=stock&symbol=AAPL`** or **`GET /api/chat?scope=portfolio`** loads that conversation. **`POST /api/chat`** sends `scope`, optional stock `symbol`, `message` and a UUID `requestId`. Reusing an ID retrieves the same exchange; an explicit retry of a failed exchange also includes `retry: true`. Only one answer per conversation runs at a time.

Chat uses the same colored labels for explicit recommendations. Factual questions receive direct answers. Replies use current saved goals, timestamped market data, dated assessments and the latest 20 completed exchanges. The full transcript remains stored and visible. Older assessment context is marked outdated when its day, goal or analysis configuration differs. Claude researches fresh facts when needed.

Chat jobs take priority over waiting daily assessments. Interrupted jobs receive an explicit retry state after restart; existing finished results remain available. Native source links are displayed without treating model text as executable HTML.

## Interface and animation

After sign-in, **Home** shows one daily portfolio outlook. A portfolio recommendation appears when every holding has a current assessment and they all agree. **Mixed outlook** means the stock recommendations differ. An incomplete review shows its coverage. Each stock's own recommendation and reasoning are available in **Research**.

The **Latest changes** section shows up to three items from the last seven Zurich calendar dates. It uses saved company developments with dated sources, changes between comparable research recommendations, recorded sales and quote moves of at least 2% from the previous close. Newer dates come first. For the same date, company developments and changed recommendations take priority. Home reads this account's SQLite records and requires no additional model call.

Use the dropdown or arrows to switch holdings. **Add stock** opens the company and ticker search. **Edit** and **Record sale** act on the selected position.

The dashboard fits the browser window. Use the left navigation for **Home**, **Chart**, **Positions**, **Research** and **Chat**. On smaller screens the navigation narrows. Long reports, conversations and sale histories scroll within the active view. Use **Full screen** in the header to hide the browser controls and **Exit full screen** to bring them back.

The chart plots each observation at its timestamp. Grid lines align with rounded price labels. When a selection changes, the full line appears with a brief fade. Hovering or tapping shows the price at the nearest observation. Background refreshes and reduced-motion mode update the chart immediately.

## Checks

Backend checks use Python's built-in unittest module:

```sh
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Tests cover account registration, password/session storage, first-account migration, private data isolation, partial/full sales, retained profit history, concurrent overselling, daily/goal-version caching, partial failures, prioritization, duplicate submissions, scoped chat persistence, native Claude citation history and HTTP validation. Claude responses and market research are mocked; automated tests do not spend API credits.

In the browser, check registration/sign-in, account switching, Home feedback, search/Add, market value after a sale, sale history, chart ranges, saved goals, Research and Chat, conversation reloads, missing-key and retry states, rapid stock switches and narrow layouts. End-to-end checks use a temporary database so fixtures never enter the real portfolio. A live Claude response can be verified after configuring your API key.
