# Runbook

## Start in Codespaces (preview, synthetic data, no database needed)

Terminal 1, backend:

```bash
cd /workspaces/delite-open-pool/backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # first time only
MONGO_URI=mongomock:// SEED_DEMO=1 DEMO_PIN=<6-digits> \
ADMIN_USERNAME=admin ADMIN_PASSWORD=<10+-characters> SHEET_BRIDGE_WEBAPP_URL= \
.venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

Terminal 2, frontend:

```bash
cd /workspaces/delite-open-pool/frontend
npm install                       # first time only
npm run build && npm run preview
```

Phone: open the **Ports** tab, port **5173**, copy the forwarded address
(`https://$CODESPACE_NAME-5173.app.github.dev`) and open it in the phone browser, signed in to the
same GitHub account. Keep the port **Private**. Only 5173 is needed; it forwards `/api` to the backend.

* Partner: `/` — mobile `0000000001` or `0000000002`, PIN = your `DEMO_PIN`
* Admin: `/admin` — jobs (create, boost, pickup, OTP, return check), payouts, rate card, partners
* Health: `/health`

In-memory mode loses all data when the backend restarts.

## Persistent local database (optional)

```bash
docker run -d --name delite-mongo -p 127.0.0.1:27017:27017 -v delite-mongo:/data/db mongo:8
cd backend && cp .env.example .env    # set MONGO_URI=mongodb://127.0.0.1:27017 and the other values
.venv/bin/python seed.py              # --reset puts demo jobs back to OPEN
.venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

## Tests

```bash
cd /workspaces/delite-open-pool/backend
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q                                   # in-memory, no credentials
TEST_MONGO_URI=mongodb://127.0.0.1:27017 .venv/bin/pytest -q tests/test_concurrency.py
```

Against Atlas `delite_d2c` (type the URI at the prompt so it stays out of shell history):

```bash
read -rs TEST_MONGO_URI && export TEST_MONGO_URI
.venv/bin/pytest -q tests/test_concurrency.py
unset TEST_MONGO_URI
```

Only the concurrency test uses `TEST_MONGO_URI`. It writes `racetest-*` records, deletes them, and
advances the ticket counter by one.

## Deployment checklist

| Variable | Required | Note |
|---|---|---|
| `MONGO_URI` | yes | If unset the app silently uses memory; check `/health` shows `"mode": "mongodb"` |
| `JWT_SECRET` | yes | Long and random |
| `BRIDGE_SECRET` | yes | Same value in the script properties |
| `ADMIN_USERNAME`, `ADMIN_PASSWORD` | yes | Password 10+ characters |
| `SHEET_BRIDGE_WEBAPP_URL` | for sheet sync | Sandbox deployment only |
| `TICKET_START` | yes with a sheet | Above existing `DEL-` numbers |
| `STORE_NAME`, `STORE_ADDRESS`, `STORE_MAPS_URL` | yes | Demo values are shown if unset |
| `ALERT_WEBHOOK_URL` | no | Receives job opened/boosted events |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | no | Unused |

* Upgrading from Loop 1: deploy when no job is claimed. A Loop 1 claim gets a 12-minute pickup deadline
  from startup and is released if the store does not confirm it.

* Run `npm run build`, serve `frontend/dist` over HTTPS and route `/api` and `/health` to the API.
  `/admin` must fall back to `index.html`.
* Put photos on a persistent volume (`backend/uploads`).
* Do not set `SEED_DEMO`.
* Apps Script cannot reach a **private** Codespaces port. To test the webhook end to end, deploy the
  API, or temporarily make port 8000 public with a strong `BRIDGE_SECRET` and only synthetic rows.

## Rollback to manual Col Q

1. In Apps Script, delete the `onOpenPoolEdit` trigger.
2. Stop the API (or remove `SHEET_BRIDGE_WEBAPP_URL` **and** tell partners to stop claiming: with the
   URL removed, claims still succeed but no longer reach the sheet).
3. In `Copy of 4W`, assign the remaining `OPEN` rows by typing the name in Col Q as before.
4. Check Admin → "Not written to the sheet" before stopping, and copy those rows by hand.

No sheet structure or `Code.gs` change needs undoing.
