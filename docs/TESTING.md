# Testing guide (Windows PowerShell)

Every command below is run from the repository root in PowerShell, unless it says `cd frontend`.

## 1. Start Docker
Start **Docker Desktop** and wait until it says it's running, then:

```powershell
docker compose up -d --build
docker compose ps
```
Expected: `db` and `redis` are **healthy**, and `api` and `worker` are **running**.
Postgres is published on host port **5434** (change `POSTGRES_HOST_PORT` in `.env` if needed).

Optional configuration: `Copy-Item .env.example .env`, then edit it. Every value has a working default.

## 2. Migrate
The API container runs migrations on start. To run them by hand:

```powershell
docker compose run --rm api alembic upgrade head
docker compose run --rm api alembic current
```
Expected: `0003 (head)`.

## 3. Generate data
The sample day is already committed in `data/samples/`. To regenerate it (byte-identical for the
same seed) or make another day:

```powershell
docker compose run --rm api python -m app.datagen --out /data/samples --seed 42
docker compose run --rm api python -m app.datagen --out /data/generated --seed 7 --payments 2000
```
Expected output ends with: `planted problems: 17 {...}`.

## 4. Load the data and run the API
The API is already running at <http://localhost:8000> (docs at <http://localhost:8000/docs>).
To load the sample day and reconcile it in one step:

```powershell
docker compose exec api python -m app.demo
```
Expected: four lines of import results, then `run #N: completed, 17 discrepancies`.
Running it again prints `already imported` for each file.

Or do it by hand through the API:

```powershell
foreach ($s in 'provider','merchant','settlement','bank') { curl.exe -s -F "file=@data/samples/$s.csv" "http://localhost:8000/imports/$s" }
$run = Invoke-RestMethod -Method Post -ContentType 'application/json' -Uri http://localhost:8000/reconciliation-runs -Body '{"triggered_by":"me"}'
Invoke-RestMethod "http://localhost:8000/reconciliation-runs/$($run.id)"
```
Expected: the run moves from `queued` to `completed` within a few seconds (the worker does the work).

## 5. Run all backend tests
```powershell
docker compose run --rm api pytest
```
Expected: **about 390 passed** in roughly 1–2 minutes. The tests create and drop a separate
`recon_test` database, so your dev data isn't touched.

Subsets:
```powershell
docker compose run --rm api pytest tests/unit                  # fast, no database
docker compose run --rm api pytest tests/integration           # real Postgres
docker compose run --rm api pytest -m "not integration"        # everything that needs no DB
docker compose run --rm api pytest -k answer_key               # the "exactly the planted problems" tests
```

Lint and format checks (the same ones CI runs):
```powershell
docker compose run --rm api ruff check .
docker compose run --rm api ruff format --check .
```
Expected: `All checks passed!` and `... files already formatted`.

## 6. Run the agent evals
```powershell
docker compose run --rm api pytest -m agent_eval
```
Expected: **35 passed**. They use the offline provider, so no API key or network is needed.
They check that citations exist, no amounts are invented, arithmetic and match-decision
questions are refused, missing data is handled, and misbehaving providers are caught.

## 7. Run the frontend
```powershell
cd frontend
npm install
npm run dev
```
Open <http://localhost:5173>. The dev server proxies `/api` to `http://localhost:8000`.

Frontend checks (the same ones CI runs):
```powershell
cd frontend
npm run lint
npm test
npm run build
```
Expected: no lint output, `13 passed`, and `✓ built in ...`.

## 8. Things to try by hand
- Upload `data/samples/bank.csv` again on the **Upload** page: "already imported, nothing changed".
- Stop the worker (`docker compose stop worker`), start a run from the dashboard, and see it stay
  *queued*; `docker compose start worker` picks it up.
- `docker compose stop db`, then open <http://localhost:8000/health>: HTTP 503.
  Run `docker compose start db` to recover.

## Troubleshooting
| Symptom | Fix |
|---|---|
| `port is already allocated` | Change `POSTGRES_HOST_PORT` / `API_HOST_PORT` in `.env` |
| Tests hang at start | Another `pytest` is still running against `recon_test`; stop it |
| UI shows "request failed (502)" | The API isn't running: `docker compose up -d` |
| `npm` warns about `allow-scripts` for esbuild | Harmless; the build works without the postinstall check |
