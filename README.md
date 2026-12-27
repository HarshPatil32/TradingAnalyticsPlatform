# Trade Analyzer

A web app that takes a trade history CSV, pairs buys with sells, and reports what the trades actually returned once commissions, slippage, bid-ask spread, and an estimated tax are taken out. It compares that result against buying and holding SPY and QQQ over the same dates, runs statistical significance tests on the per-trade P&L, and flags trading habits (holding losers too long, overtrading, concentration in one symbol) in plain English. The backend is a Flask API deployed on Render; the frontend is a React/Vite single-page app deployed on Vercel.

**Live:** https://trading-and-options-analyzer.vercel.app

## Why I Built This

Most retail traders judge themselves on gross P&L from their broker screen. That number leaves out the costs that don't show up as a line item (slippage, the spread paid on every fill, taxes on short-term gains), and it never answers the question that matters: would you have done better just holding an index fund?

Trade Analyzer is built to answer that honestly from nothing but a CSV export. It doesn't connect to a brokerage, store accounts, or give trade recommendations. It parses what you upload, applies a stated cost model, and tells you whether your results beat the benchmark and whether they're distinguishable from luck.

## Architecture

```mermaid
flowchart TD
    USER["Browser"]
    FE["React + Vite SPA (Vercel)<br/>/  /upload  /report"]
    HB["Heartbeat service<br/>GET /heartbeat every 4 min"]
    API["Flask API (Render)<br/>POST /analyze-trades"]
    RL["Per-IP monthly rate limit<br/>in-memory, 5 analyses / month"]
    SAN["sanitize_csv<br/>binary + formula-injection checks, BOM, delimiter"]
    BROKER["normalize_broker_format<br/>Robinhood export -> standard columns"]
    PARSE["detect_format + parse<br/>detailed (trade list) or summary"]
    VAL["validate_trades<br/>duplicates, unmatched sells, open positions"]
    PNL["calculate_pnl<br/>FIFO BUY->SELL pairing, equity curve"]
    COSTS["transaction_costs<br/>commission, slippage, spread"]
    STATS["statistical_tests<br/>t-test, bootstrap CI, Sharpe, win-rate"]
    FLAGS["Behavioral checks<br/>disposition, overtrading, concentration"]
    BENCH["benchmark.fetch_benchmark<br/>SPY + QQQ via yfinance"]
    REPORT["TradeReport (client)<br/>net return, tax estimate, charts, flags"]

    USER --> FE
    FE --> HB
    HB --> API
    FE -->|multipart CSV upload| API
    API --> RL
    RL -->|over limit: 429| FE
    RL --> SAN --> BROKER --> PARSE
    PARSE --> VAL --> PNL
    PNL --> COSTS
    PNL --> STATS
    PNL --> FLAGS
    COSTS --> FLAGS
    PARSE --> BENCH
    API -->|JSON result| FE
    FE --> REPORT
```

| Component | Responsibility |
|---|---|
| **Frontend** (`frontend/src`) | Upload screen (file picker or pasted CSV, with broker export instructions), report screen, and a heartbeat that pings the backend so Render's free tier doesn't sleep. Result is kept in router state and `sessionStorage` so the report survives a refresh. |
| **Flask API** (`backend/app.py`) | Request handling, CORS, security headers, 5 MB upload cap, per-IP monthly rate limit. Hands the decoded CSV text to `analyze_uploaded_trades`. |
| **CSV analyzer** (`backend/csv_analyzer.py`) | The pipeline: sanitize, normalize broker format, detect format, parse, validate, compute P&L, run behavioral checks, attach costs, significance results, and benchmarks. |
| **Transaction costs** (`backend/transaction_costs.py`) | Commission, slippage, and bid-ask spread calculators applied per trade leg. Also contains tax and full "real cost" calculators (see Design Scope). |
| **Statistical tests** (`backend/statistical_tests.py`) | t-test of mean P&L vs zero, bootstrap confidence interval, Sharpe-ratio significance, win-rate binomial test, and an overall verdict. |
| **Benchmark** (`backend/benchmark.py`) | Pulls adjusted closes for SPY and QQQ from yfinance between the first and last trade date and computes buy-and-hold return. Results are cached in-process. |
| **Report** (`frontend/src/screens/TradeReport.jsx`) | Turns the API response into gross vs after-cost return, a cost breakdown, SPY/QQQ comparison, an equity curve, and behavioral flag cards. |

## How an Upload Is Analyzed

| Step | Behavior | Why |
|---|---|---|
| Rate limit | Each IP gets 5 analyses per UTC calendar month; the 6th returns `429` | Free-tier cap on a free-tier host; client IP is taken from the rightmost `X-Forwarded-For` entry, which Render's proxy sets |
| Content safety | Rejects files that start with binary magic bytes (EXE, ELF, PDF, ZIP, PNG, GZIP, shebang), contain null bytes, or have any non-numeric cell starting with `=`, `+`, `@`, or `-` | Uploaded data is never trusted; formula-injection cells are rejected rather than escaped |
| Normalization | Strips a BOM, normalizes line endings, converts semicolon-delimited files to commas | Real broker exports vary in encoding and delimiter |
| Broker detection | A Robinhood "Account History" export is detected by its header set and converted to the standard columns (Buy/Sell rows only, `M/D/YYYY` -> ISO dates, `$` and commas stripped from prices) | Users shouldn't have to hand-edit their export |
| Format detection | `date, symbol, action, price, shares` -> **detailed**; `initial_capital, final_balance, num_trades, win_rate, start_date, end_date` -> **summary**; otherwise a `400` naming the missing columns | Detailed is checked first so a file matching both is treated as a trade list |
| Row parsing | Strict `YYYY-MM-DD` dates, ticker regex, `BUY`/`SELL` only, positive finite price and shares; the first bad row fails the request with its row number | A clear error on row 14 is more useful than silently dropping rows |
| Validation | Duplicate `(date, symbol, action)` rows and sells with no prior buy become warnings; unmatched buys become "open position" notices | Data-quality problems are surfaced without blocking the report |
| P&L | FIFO match of each SELL to the oldest open BUY of the same symbol; gross return = total P&L / total cost of matched buys | Return is measured on capital actually deployed in closed trades |
| Costs | Commission (default `$0` per leg, overridable), slippage `0.8%` and spread `0.2%` of trade value per leg (every BUY and SELL) | Defaults model a commission-free retail broker, where the hidden costs are fills and spread |
| Benchmarks | SPY and QQQ buy-and-hold return from the first to the last trade date; unavailable data returns `null` instead of failing the analysis | The comparison is over the user's exact window, not a calendar year |
| Small samples | Fewer than 30 closed trades adds an `insufficient_trade_count` warning and the significance verdict becomes `INSUFFICIENT_DATA` | A handful of trades can't support a conclusion either way |

## Key Engineering Decisions

### Explicit cost model instead of trusting the broker number
Each cost is computed per trade leg from the trade's own value, so a $50,000 fill costs more slippage than a $500 one. The rates are named constants (`DEFAULT_SLIPPAGE_PCT`, `DEFAULT_SPREAD_PCT`, `DEFAULT_COMMISSION_PER_TRADE`) with low/medium/high presets in `transaction_costs.py`, and `commission_per_trade` can be passed on the request. The defaults are deliberately conservative for retail: the point is to show how much a "commission-free" trade still costs.

### Tax is estimated on the client, and labeled as an estimate
The backend has a full short-term/long-term capital gains calculator (`calculate_taxes`: 37% under a year held, 20% over), but the `/analyze-trades` response doesn't include it. The report currently applies a flat 30% to gross profit when profit is at least $10 (`computeMetrics` in `tradeReportHelpers.jsx`) to produce the "After Costs & Tax" figure. Moving the holding-period-aware calculation into the API response is the obvious next step; until then the README says what the number actually is.

### FIFO pairing on a per-symbol basis
BUY and SELL rows are matched first-in-first-out per ticker. That's the same lot-matching most brokers default to, it gives every closed trade a holding period (needed for the disposition-effect check), and it makes unmatched rows easy to report precisely: a SELL with no open BUY is a warning, a BUY with no SELL is an open position, and neither is guessed at.

### Significance before praise
A positive return over 8 trades means very little. `run_significance_tests` runs four tests on per-trade P&L and only calls the result `SIGNIFICANT` when both the t-test against zero and the 95% bootstrap confidence interval (10,000 resamples, fixed seed for reproducibility) agree; the Sharpe and win-rate tests are reported as corroborating evidence. Under 30 trades the verdict is `INSUFFICIENT_DATA` regardless of the numbers.

### Reject unsafe input instead of sanitizing it
CSV files often get reopened in Excel or Sheets, where a cell like `=HYPERLINK(...)` executes. Rather than escaping those cells and continuing, the analyzer rejects the file with a message asking for a plain export. Numeric cells (including negatives and scientific notation) are allowed through, so a `-` prefix only fails on non-numeric text.

### Benchmarks degrade instead of failing
yfinance is a third-party dependency that can rate-limit or return nothing for short windows. `fetch_benchmark` returns `null` for SPY or QQQ when data is missing or the period has fewer than two trading days, and the rest of the report still renders. Results are cached per `(ticker, start, end)` for the life of the process.

### Configured CORS with Vercel preview support
`ALLOWED_ORIGINS` takes a comma-separated list. When a production `*.vercel.app` origin is listed, the API also accepts that project's preview-deploy URLs via a generated regex, so preview builds can hit the real backend without opening CORS to every origin. When the variable is unset (local dev), CORS allows all origins.

## Behavioral Flags

Each flag is generated by the backend as a structured warning and rendered as a card under "What Your Trades Are Telling You".

| Flag | Fires when | Example message |
|---|---|---|
| Disposition effect | At least 5 winners and 5 losers, and losers are held on average 1.5x or more as long as winners | "You held losing trades an average of 24 days, but winning trades only 9 days..." |
| Overtrading | At least 20 closed trades, gross P&L positive, and commission + slippage + spread is 20% or more of gross profit | "Costs ... total $412.50, which is 31.2% of gross profit..." |
| Concentration risk | More than 50% of trades (by count) are in one symbol | "62.5% of your trades are in TSLA (10 of 16)..." |
| Low sample | Fewer than 30 closed trades | "Only 8 closed trade(s) found. At least 30 closed trades are needed..." |
| Open positions | Any BUY without a matching SELL (shown as an info card with a collapsible list) | "3 open positions" |

The report also shows a significance card (verdict, summary, Sharpe ratio) and a cost card showing how much of the gross return went to costs.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/` | Health check; reports whether expected env vars are present |
| `GET` | `/heartbeat` | Lightweight liveness ping used by the frontend to keep the Render instance awake |
| `GET` | `/config` | Server limits for the client (`max_upload_bytes`) |
| `POST` | `/analyze-trades` | Analyze a trade CSV. Accepts `multipart/form-data` with a `file` field (optional `commission_per_trade`), or JSON `{"csv_data": "...", "commission_per_trade": 0}`. Returns `400` for invalid files, `413` over 5 MB, `429` over the monthly limit |
| `POST` | `/webhookcallback` | Logs a JSON body and acknowledges it |

`/MACD-strategy`, `/spy-investment`, `/get-optimal-stocks`, and `/auto-trade` are still registered from the earlier MACD backtesting version of the project, but their modules now live in `backend/legacy/` and aren't on the import path, so these routes return `500 "Trading modules not available"` both locally and in production. The frontend no longer calls them.

Example request and trimmed response for a detailed CSV:

```bash
curl -F file=@trades.csv http://localhost:5001/analyze-trades
```

```json
{
  "format": "detailed",
  "trades": [
    {"date": "2024-01-15", "symbol": "AAPL", "action": "BUY", "price": 185.5, "shares": 10.0}
  ],
  "pnl": {
    "trade_pnl": [
      {"symbol": "AAPL", "buy_date": "2024-01-15", "sell_date": "2024-02-20",
       "buy_price": 185.5, "sell_price": 195.2, "shares": 10.0,
       "pnl": 97.0, "cumulative_pnl": 97.0}
    ],
    "equity_curve": [{"date": "2024-02-20", "cumulative_pnl": 97.0}],
    "total_pnl": 47.0,
    "total_return_pct": 1.2036,
    "avg_holding_days_winners": 36.0,
    "avg_holding_days_losers": 40.0
  },
  "commissions": {"total_commission_usd": 0.0, "num_trades": 5},
  "slippage": {"total_slippage_usd": 76.456, "slippage_pct_used": 0.008},
  "bid_ask_spread": {"total_spread_usd": 19.114},
  "significance": {"verdict": "INSUFFICIENT_DATA", "trade_count": 2},
  "spy_benchmark": {"start_date": "2024-01-15", "end_date": "2024-05-01", "total_return_pct": 5.6797},
  "qqq_benchmark": {"start_date": "2024-01-15", "end_date": "2024-05-01", "total_return_pct": 3.0664},
  "warnings": [{"type": "insufficient_trade_count", "level": "warning", "message": "Only 2 closed trade(s) found. ..."}],
  "notices": [{"type": "unclosed_position", "level": "info", "symbol": "NVDA", "date": "2024-05-01"}]
}
```

A summary-format CSV returns `format`, `summary` (the parsed totals), and `warnings` only; the report screen is built around the detailed format.

## Testing

| Suite | Command | Current result |
|---|---|---|
| Backend (pytest) | `cd backend && pytest` | 620 passed, 7 skipped, 1 failing |
| Frontend (Vitest + Testing Library) | `cd frontend && npm test` | 94 passed across 8 files |

The 7 skipped tests are the `/spy-investment` integration tests, which skip when the legacy trading modules can't be imported. The failing test, `test_default_commission_is_one_dollar_per_leg`, still expects the old $1-per-leg commission default; the default is now $0.

Backend tests are organized by module:

| Area | Files | Covers |
|---|---|---|
| CSV parsing | `test_parse_detailed.py`, `test_parse_summary.py`, `test_csv_format_detection.py` | Column detection, row validation, error messages, end-to-end `analyze_uploaded_trades` |
| Input safety | `test_csv_security.py` | Binary files, null bytes, formula injection, filename sanitization, upload size |
| P&L and validation | `test_validate_trades_and_pnl.py` | FIFO pairing, duplicates, unmatched sells, open positions, equity curve, holding periods |
| Costs | `test_calculate_real_costs.py` | Commission, slippage, spread, and tax calculators, presets, summary-mode inputs |
| Behavioral checks | `test_overtrading.py`, `test_analysis_modules_edge_cases.py`, `test_validate_trades_and_pnl.py` | Overtrading, disposition effect, concentration risk thresholds and edge cases |
| Statistics | `test_run_significance_tests.py`, `test_detect_overfitting_e2e.py`, `test_import_overfitting_detector.py` | Significance battery and verdicts, overfitting detector scoring |
| Benchmarks | `test_benchmark.py` | yfinance handling (mocked), caching, alpha and verdict text |
| Legacy MACD | `test_macd_monthly_performance.py`, `test_spy_investment_date_range.py` | Monthly performance output of the old MACD backtester; `/spy-investment` route (skipped, see above) |
| API | `test_rate_limiting.py`, `test_security_headers.py`, `test_env_validation.py` | Monthly per-IP limit, security headers on every response, env var reporting, `ALLOWED_ORIGINS` parsing and Vercel preview regex |

Frontend tests cover the upload screen (file type and size validation, warning/notice display, upload and loading state), the report and `computeMetrics`, the benchmark, cost, win-rate, and behavioral-flag components, and the heartbeat service.

## Running the Project

Requires Python 3.11 and Node.js.

```bash
git clone https://github.com/HarshPatil32/TradingAnalyticsPlatform.git
cd TradingAnalyticsPlatform
```

Backend (serves on `http://localhost:5001` by default):

```bash
cd backend
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # optional; all variables have defaults
python app.py
```

Frontend (in a second terminal, serves on `http://localhost:5173`):

```bash
cd frontend
npm ci
cp .env.example .env.local  # points VITE_API_URL at http://localhost:5001
npm run dev
```

If `VITE_API_URL` isn't set, the frontend falls back to the deployed Render backend.

Try the API directly:

```bash
printf 'date,symbol,action,price,shares\n2024-01-15,AAPL,BUY,185.50,10\n2024-02-20,AAPL,SELL,195.20,10\n' > trades.csv
curl -F file=@trades.csv http://localhost:5001/analyze-trades
```

Run the tests:

```bash
cd backend && pytest
cd frontend && npm test
```

Other frontend scripts: `npm run build` (production build to `frontend/dist`), `npm run lint` (ESLint; currently reports `react/prop-types` errors across components).

### Configuration

Backend (`backend/.env`):

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `5001` | Port the Flask server binds to (Render sets `10000`) |
| `FLASK_DEBUG` | off | Debug mode |
| `ALLOWED_ORIGINS` | `*` when unset | Comma-separated CORS origins; a listed `https://<project>.vercel.app` also allows that project's preview URLs |

Frontend (`frontend/.env.local`):

| Variable | Default | Meaning |
|---|---|---|
| `VITE_API_URL` | `https://mytradingbot-project.onrender.com` | Backend base URL |

Fixed limits in code: 5 MB upload (`_MAX_UPLOAD_BYTES` in `app.py`, mirrored in the frontend), 5 analyses per IP per month (`MONTHLY_ANALYSIS_LIMIT`), 30 closed trades for reliable conclusions (`MIN_CLOSED_TRADES_FOR_CONCLUSIONS`).

## Deployment

| Piece | Where | Config |
|---|---|---|
| Backend | Render web service, `python app.py` on port 10000, Python 3.11.9. Live at `https://mytradingbot-project.onrender.com` (`GET /heartbeat` to check) | `render.yaml` (root, runs `backend/build.sh`); a second `backend/render.yaml` installs from `requirements.txt` |
| Frontend | Vercel, built from `frontend/` on push to `main` | `vercel.json`: build command, SPA rewrite to `index.html`, and security headers including a CSP whose `connect-src` allows only the Render backend |

The API adds `Content-Security-Policy: default-src 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, and HSTS to every response. A `Dockerfile` at the repo root builds the backend on `python:3.11-slim` and runs it on port 10000.

## Project Structure

```
TradingAnalyticsPlatform/
├── backend/
│   ├── app.py                  # Flask app: routes, CORS, security headers, rate limit, upload limits
│   ├── csv_analyzer.py         # Upload pipeline: sanitize, broker normalize, parse, validate, P&L, behavioral checks
│   ├── transaction_costs.py    # Commission, slippage, spread, tax, and combined real-cost calculators
│   ├── statistical_tests.py    # t-test, bootstrap CI, Sharpe and win-rate significance, verdict
│   ├── benchmark.py            # SPY/QQQ returns over the trade window via yfinance, alpha and verdict text
│   ├── overfitting_detector.py # Overfitting score for backtests (not wired into /analyze-trades)
│   ├── legacy/                 # Earlier MACD backtester, optimizer, and stock screener
│   ├── tests/                  # pytest suite
│   ├── build.sh                # Render build script
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── App.jsx             # Routes: / (home), /upload, /report; starts the heartbeat
│   │   ├── config.js           # VITE_API_URL with fallback
│   │   ├── screens/            # CSVUpload, TradeReport, BenchmarkComparison, CostBreakdown,
│   │   │                       # EquityCurve, BehavioralFlags, WinRateCard (+ tests); legacy/MACD.jsx
│   │   └── services/heartbeat.js
│   ├── scripts/                # Local CSP check (verify_csp.mjs, csp_preview_server.py)
│   ├── package.json
│   └── vite.config.js
├── render.yaml
├── vercel.json
└── Dockerfile
```

## Tech Stack

Backend: Python 3.11, Flask 2.3, Flask-CORS, yfinance, NumPy, pandas, SciPy, pytest. Frontend: React 18, Vite 5, React Router 7, Tailwind CSS 3, Recharts, axios, lucide-react, Vitest and Testing Library. Hosting: Render (API), Vercel (SPA).

## Design Scope / Tradeoffs

There is no database, no user accounts, and nothing is persisted: each upload is analyzed in memory and the result lives in the browser's `sessionStorage`. That keeps the app stateless and means trade history is never stored server-side. The cost is that the monthly rate limit is an in-memory dict that resets when the Render instance restarts, which is acceptable for a free tier but not strict enforcement.

Some built and tested pieces aren't connected to the upload flow yet: the holding-period-aware tax calculator and combined `calculate_real_costs` in `transaction_costs.py`, `compare_user_return_to_benchmarks` / `generate_verdict` in `benchmark.py`, and `overfitting_detector.py`. The 100-trade free-tier limit in `parse_detailed` exists but is currently disabled. The "Upgrade to Pro" panel on the report is a placeholder with no billing behind it. Robinhood is the only broker export converted automatically; the upload page shows export steps for IBKR and Schwab, but those files need to be reshaped into the five standard columns.

---

Harsh Patil, 2027
