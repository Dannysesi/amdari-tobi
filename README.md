# Amdari AI Call System (Backend — `amdari-tobi`)

Backend-only outbound AI calling service (FastAPI, PostgreSQL, worker loop, Retell AI). There is **one frontend**: the **Amdari CRM**, which signs staff in with Amdari Comms SSO and renders the BI screens and lead drawer.

## Architecture

```
Zapier --> Amdari CRM --signed POST /v1/webhooks/crm--> FastAPI --> Postgres
           Amdari CRM <--signed POST /api/webhooks/ai-calls-- Worker --> Retell --> Twilio --> phone
           Browser    --> Amdari CRM /api/ai-calls/* --X-Internal-Api-Key--> FastAPI
```

- **No separate `web/` frontend**, no Google OAuth login, no browser CORS.
- **No Redis/Celery**: the `calls` table is the queue (`SELECT ... FOR UPDATE SKIP LOCKED`).
- **One webhook endpoint** (`POST /v1/webhooks/crm`) handles `lead.created`, `payment.confirmed`, `followup.done`, and `lead.do_not_call`.
- **Worker loop** dials eligible due calls, reconciles stuck calls, delivers `call.completed` for `done` calls, and pings `{CRM_URL}/api/ai-calls/retry-dispatch` once a minute.

## Run locally

```bash
# Start Postgres (or use local Postgres 16/17)
docker compose up -d postgres

# Migrate
cd api
DATABASE_URL="postgresql+psycopg://localhost:5432/amdari_calls" .venv/bin/alembic upgrade head

# API
PYTHONPATH=. .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# Worker (separate terminal)
PYTHONPATH=. .venv/bin/python -m app.worker

# Tests & lint
.venv/bin/ruff check app tests scripts
.venv/bin/pytest -v
```

## Retell setup

```bash
api/.venv/bin/python api/scripts/setup_retell.py --mode test
```

## Expose locally for Retell webhooks

```bash
cloudflared tunnel --url http://127.0.0.1:8000
```

Set `PUBLIC_API_URL` in `.env` to the printed `https://*.trycloudflare.com` URL and re-run `setup_retell.py`.

## Simulate CRM locally

```bash
api/.venv/bin/python api/scripts/fake_crm.py receive --port 3001 --secret "$CRM_OUTBOUND_SECRET"
api/.venv/bin/python api/scripts/fake_crm.py send --secret "$CRM_INBOUND_SECRET" --lead-id L-8841 --first-name Ada --phone +442079460123
```
