# MedBridge

An AI agent that spots likely drug shortages early and finds a nearby facility that can safely spare stock. A pharmacist approves every step. It also routes unusable stock to the correct disposal path.

> **Prototype. Simulated data only. No patient data. Not for real medical use.** Legality of any real transfer is not confirmed and would need local regulatory review.

## Three modules

1. **Track and forecast.** Batches, expiry, dispensing history and incoming supply feed a days-of-cover forecast per item and facility. Warnings fire when cover drops below the lead time.
2. **Safe exchange.** For a shortage, the engine finds donors within 20 km (straight-line distance) with *Safe-to-Share* stock: not expired, not recalled, not quarantined, not reserved, not controlled or temperature-sensitive, and leaving the donor above its own protected level. The donor pharmacist approves, the requester accepts, then a staff-recorded delivery timeline runs: preparing, ready for pickup, dispatched, arrived, received (or rejected).
3. **Safe disposition.** Expired, recalled, damaged or contaminated items get a rules-based suggested route (rules D1-D8). A person confirms it, the handover to a handler is recorded, and the record closes with a certificate reference. MedBridge routes and records waste; it never treats it.

An **agent** (tool-calling loop) runs the workflow. Without a working model key, or if the model fails, it runs in a deterministic **Rules mode** and says so ("Rules mode - no AI used"). The agent can only create requests and purchase drafts; people approve everything.

A **background worker** (`python -m scripts.run_worker --interval 300`, or `--once`) scans every facility for new shortage or near-expiry situations and runs the agent without a button click. Each situation is hashed, so an unchanged situation is not re-run; a run that created nothing is retried, and the third attempt uses rules mode. At most 5 runs per scan. A Postgres advisory lock lets only one worker copy scan at a time; a second copy skips that scan (tested with two copies at once). The worker acts as the facility's first pharmacist (no separate system identity in this prototype); its runs are marked `trigger=worker`.

### Illness outlook (addendum)
A weekly malaria forecast per facility adjusts demand for mapped items only (artemether-lumefantrine). Method: Poisson regression (scikit-learn `PoissonRegressor`, standardised features, separate model per horizon 1-4 weeks) on simulated case and weather history, evaluated by a 26-week rolling-origin backtest against a recent-average and a seasonal baseline, with no look-ahead. The weather model is used only if it beats both baselines on mean absolute error at horizons 1-2; otherwise the best baseline is used and labelled. The range is the 80th percentile of backtest error. The demand factor is limited to 0.5-2.0, set to 1 if recent cases < 5, and **donors are protected with `max(1, factor)`** so a forecast never makes a donor give away stock it may need. Switch off with `ILLNESS_FORECAST_ENABLED=false`.

Data is **simulated**. The simulation was tuned so the demo shows factors of 1.15-1.40; that tuning is in `backend/app/modules/illness_forecast/data.py`. The simulated scenario is aligned to calendar weeks, so factors can drift in later weeks. No accuracy claim is made; the backtest numbers are shown in the UI as produced.

### Delivery tracking
Transfers carry a `fulfilment_stage` (preparing, ready_for_pickup, arrived) and an insert-only `transfer_events` log. Dispatch requires ready_for_pickup; receive/reject require arrived. Staff can post delay updates (new expected arrival, note) and problem reports (no stock or status change). Past-ETA transfers show "Overdue"; MedBridge never claims anything is lost. The UI polls every 5 seconds and has a refresh button. Updates are **recorded by staff**: no GPS, maps, SMS or email. Free-text notes are never sent to the model.

## Architecture
- `backend/`: FastAPI, SQLAlchemy 2, Postgres 16. Modules under `backend/app/modules/` (`inventory`, `forecasting`, `exchange`, `disposition`, `agent`, `illness_forecast`, `audit`). Row locking on transfers and donor batches; idempotency keys on actions.
- `frontend/`: React 19, Vite, Tailwind 4, React Router, TanStack Query, Recharts. Pages: Overview (needs-attention and simulated-results panels, stock unlikely to be used before expiry), Illness outlook, Shortage rescue (shortages and expiring stock), Transfers, Inventory, Supply planning (stock coverage, incoming procurement, purchase drafts), Disposition, History. A slim header label marks the data as simulated.
- **Thin auth by design:** a demo-user picker, no passwords or tokens, and the server trusts the `X-Demo-User` header. **This is not production authentication.** Anyone who can open a deployed copy can act as any demo user, so a public deployment must be treated as an open demo with simulated data only. Do not enter real data.

## Setup from a clean clone
Requirements: Python 3.14 (3.12+ should work, untested), Node 20+, Docker.

```bash
cd backend
docker compose up -d                      # Postgres on port 5433
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                      # then optionally set LLM_API_KEY and LLM_MODEL
alembic upgrade head                      # create the schema (or let the seed script create it)
python -m scripts.seed --reset            # demo data (drops and recreates tables)
uvicorn app.main:app --port 8000
```

```bash
cd frontend
npm install
npm run dev                               # http://localhost:5173 (proxies /api to :8000)
```

Tests (real Postgres, test DB `medbridge_test`):
```bash
cd backend && source .venv/bin/activate && python -m pytest -q
```
Last run: **161 passed**; includes HTTP-level and edge-case tests, a two-worker lock test, incoming-order timing (early, same-day, later, overdue), expiry risk, and the full expiry-rescue flow. Tests never call a real model (an autouse fixture blanks the key).

### Environment variables
`DATABASE_URL`, `TEST_DATABASE_URL`, `LLM_PROVIDER` (gemini), `LLM_MODEL` (e.g. `gemini-3.5-flash-lite`), `LLM_API_KEY` (leave empty for Rules mode), `ILLNESS_FORECAST_ENABLED` (default true). `JWT_SECRET` and `SEED_DEMO_PASSWORD` are placeholders, unused. Never commit `backend/.env`.

## Demo accounts (pick on the sign-in screen)
Ngozi (admin, R), Ada Okafor (pharmacist, R), Bayo (pharmacist, A), Chidi (pharmacist, B), Tunde Lawal (waste officer, R). Facilities are fictional: R = Greenfield Teaching Hospital, A = Harbourview Specialist Hospital, B = Palmgrove General Hospital. Emails use the placeholder domain `@medbridge.example`.

## What is real and what is simulated
| Real | Simulated |
|---|---|
| Rules, allocation, safety checks, locking, idempotency, audit log, forecast maths, backtest, UI, 72 tests | All facilities, users, stock, dispensing, cases, weather, handlers (placeholders) |

## Stock plan (upgrade, Levels 1, 2 and 3 built)
A long-range, **advisory** projection on Supply planning, in two layers: (1) expected demand per day, (2) a batch-by-batch stock projection. Both are plain code; the model never calculates or changes them.
- **Demand:** `base_daily x factor(week)`. Weeks 1-4 use the existing illness forecast divided by the mean of the last 4 complete weeks, limited to 0.5-2.0 (set to 1 if recent cases < 5). From week 5 a seasonal pattern is used (mean of the week-of-year and its two neighbours, using data up to the latest complete week only, relative to the same pattern for the last 4 weeks); 104+ weeks of history = seasonal, 52-103 = "limited history", under 52 = factor 1. Items not mapped to an illness use factor 1 ("recent average, not seasonal"). Labelled "less certain" after week 4.
- **Scenarios:** low and high are expected demand x 0.8 and x 1.2. That 20% is a demo assumption, not a confidence interval.
- **Projection:** daily steps: expire (a batch expiring on a day is not usable that day), deliver (usable the same day), consume earliest-expiry-first, record unmet demand. **Unmet demand is lost, not carried forward.** Exact fractions, no rounding inside the simulation. Batches still in date at the horizon end are "not determined within horizon".
- **Order:** smallest whole quantity at the next delivery (on top of confirmed orders, not the planned quantity) that leaves no unmet demand until the following delivery and at least the safety stock at that date, found by binary search after testing an upper bound; otherwise "not feasible". An early gap (stockout before the next delivery) is reported separately with an action date; an order at the next delivery cannot fix it.
- **Data:** `restock_schedules` (one row per facility and item, pharmacist-edited, own facility only) and an optional expiry date on incoming orders (Alembic revision `d203733798a9`, verified on a scratch database: upgrade, downgrade, upgrade, `alembic check`). A scheduled delivery is never confirmed stock. A confirmed order without an expiry date uses an assumed expiry, labelled.
- **API:** `GET /stock-plan/example` (fixed invented example, read-only), `GET /stock-plan/{item_id}`, `PUT /stock-plan/{item_id}/schedule`. Projection endpoints write nothing.
- **Verified:** the fixed example reproduces the plan's table (orders 524 / 630 / 736; unused X 144 / 30 / 0; unused Y 380 / 300 / 136; first stockout 2027-09-01; early surplus 136). 27 new tests (engine, example endpoint, live plan, permissions, cannot-estimate cases). The existing demo numbers are unchanged (R needs 111, A shares 25, B 152, ORS rescue 200).
- **Level 3 (connected):** for an item where the facility has a restock schedule and a projection can be made, (a) expiry warnings (Overview, Inventory, Expiring stock) come from the **expected** scenario, (b) expiry-rescue surplus comes from the **high** scenario (floor of each batch's unused quantity, confirmed deliveries only, minus open requests not yet reserved), and (c) **donor protection** limits search, request creation, donor approval and dispatch: using high demand and confirmed deliveries only, it finds the largest quantity that creates no earlier stockout and no extra unmet demand before the donor's first confirmed delivery (or the horizon end). The final limit is the smaller of this and the existing Safe-to-Share, so the plan can only lower what is shared. At dispatch the reservation is counted once. A donor with a schedule but no usable projection offers no long-range surplus (shortage rules stay as before, labelled). A donor without a schedule keeps the old rules, labelled "long-range donor check not available" and "short-term estimate". Unconfirmed planned deliveries never raise surplus or the donor limit. 10 tests in `test_stock_plan_connect.py`.
- **Not done:** the 52-week long-range backtest of the seasonal pattern was **not run**, so long-range accuracy is untested. Only Hospital R's antimalarial has a seeded schedule, so in the default demo the donors (A, B) have none and behave as before. The plan is shown only for items with a schedule. Real use would need 2-5 years of consistent history, batch data, delivery schedules and pharmacist validation. Simulated results do not prove accuracy or real-world impact.

## Report and inventory search
- **CSV report** (Overview, "Download report (CSV)"; `GET /api/v1/reports/facility.csv`): the signed-in facility only. Sections: shortage warnings, expiry estimates (with their basis), transfers by status, disposal records. It carries the generated time and a "SIMULATED data" line. Offered, sent-and-received, received and used are separate rows; "used" says it is not recorded. No money saved or waste avoided is claimed. Every cell starting with `=`, `+`, `-`, `@`, tab or CR is prefixed with `'` to stop spreadsheet formula injection. Read-only. 6 tests in `test_report.py`.
- **Inventory search and filter:** search by item name or batch number; filter by category and status; shows "n of m batches". Frontend only, no automated frontend test; checked by hand (search), the category and status filters were not exercised.

## Incoming orders
Pharmacists record stock already on order (Supply planning). A confirmed, unreceived order reduces the immediate shortage need only if it is due from today up to, but not including, the projected stockout date (today plus whole days of cover at the forecast rate, using usable available stock). Orders due on or after that date are shown as **Later**, past-due ones as **Overdue**; neither is counted. The same calculation feeds the screens, the agent and transfer creation. Incoming stock is never used for donor protection or Safe-to-Share. Tested for early, same-day, later and overdue orders. **Mark received** (Supply planning) creates the batch and closes the order in one locked transaction, so stock is added exactly once; repeated or simultaneous receive calls are refused (tested, including two threads at once). Received quantity can differ from the ordered quantity.

## Gemini status (tested 30 Nov 2026)
- With a valid key, real tool-calling runs completed through the worker (`gemini-3.5-flash-lite`): the model chose `get_risks`, `find_donors`, `create_request`; the backend validated and executed each; one request per facility was created; a second scan did nothing. Verified by running it, not just by unit tests.
- Observed: the model once invented a `batch_id` on a shortage request. The backend rejected it ("batch not found"), nothing unsafe happened, but the run created nothing. That is why the worker retries and finishes in rules mode, and the tool description now says not to pass `batch_id` for shortages.
- `gemini-2.5-flash` returned 404 (not available to new users); `gemini-3.5-flash` hit the free-tier quota (429) during testing; transient 5xx/429 are retried up to 3 times, then the run finishes in rules mode with the reason shown. Model availability changes, so check `LLM_MODEL`.
- The model sometimes skips `get_illness_outlook`; the numbers are unaffected because `get_risks` already contains the adjusted need.

## Database migrations
Alembic is set up (`backend/alembic`, one initial revision). Verified on a scratch database: `upgrade head`, `downgrade base`, `upgrade head`, `alembic check` (no drift from the models), and the seed script runs on the migrated schema. Use `MIGRATION_DATABASE_URL` to target another database.

## Known gaps (honest status)
- On an expiry-rescue run the AI once also called the read-only `suggest_route` tool and showed "Suggested route quarantine (rule D4)" for a healthy batch. It changes nothing but can confuse.
- The worker runs only while its process is running and is not deployed. The lock is a Postgres advisory lock, so it protects copies sharing one database.
- Gemini runs are non-deterministic: the model may skip steps or make invalid tool calls; the backend rejects those.
- Edge cases still untested: concurrent dispatch races over HTTP and the frontend (no automated tests).
- **No real sign-in.** Sign-in is a demo-user picker with no passwords, and CORS allows any origin. If a public demo is deployed, it is open to anyone who has the link. Real sign-in (hashed passwords, signed tokens, server-side role and facility checks) is not built and must come before any real use.
- The stock plan's long-range backtest was not run; it affects sharing only for items with a restock schedule. Respiratory illness view not built. Deployment status: see the live link, if any, given with the submission; the app is otherwise run locally as described above. The Inventory category and status filters and the CSV download button were not exercised in a browser.
- Distances are straight-line, not road distance.

## More
See `docs/DEMO_SCRIPT.md`.
