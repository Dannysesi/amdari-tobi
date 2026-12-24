# Runbook — Amdari AI Call System

Plain-English guide for operating the backend (`amdari-tobi`) alongside the Amdari CRM.

## How to pause calls
- In the **Amdari CRM**, open **BI → Call System** and press **Pause calls**.
- Calls already on the line finish cleanly; queued calls wait. The CRM keeps accepting leads.
- Press **Resume calls** once the issue is resolved.

## What automatic pauses mean
- **`no_valid_payment`, `credit_exhausted`, `budget_reached`, `telephony_provider_permission_denied`:** Billing or Twilio/Retell permissions blocked calling. Top up credit or fix permissions in Retell/Twilio before resuming.
- **3 consecutive telephony failures (`dial_failed`, `sip_routing_error`, `telephony_provider_unavailable`, `network_blocked`, `marked_as_spam`, `error_*`):** Likely a Twilio SIP trunk or routing outage. Check Twilio status and recent events in the **Webhooks** tab before resuming.

## How to add a test number (`CALL_MODE=test`)
1. Add the E.164 number (e.g. `+447911123456`) to `TEST_NUMBERS` (comma-separated).
2. Restart both `api` and `worker`.
3. Any number not in `TEST_NUMBERS` is blocked as `"Not a test number"`.

## How to handle stuck or failed dispatches
- **CRM → FastAPI failures:** Shown under **Webhooks → Failed AI dispatches** in the CRM. Temporary failures are retried every minute automatically by the worker via `/api/ai-calls/retry-dispatch`.
- **FastAPI → CRM failures:** Open the call in **Calls** and click **Send again to CRM**.
- **`needs_review` calls:** Stuck in `dialing` without a provider call ID for over 30 minutes. Check Retell's call log before manually deciding whether to follow up as a human. Never auto-redial.

## How to go live
1. Ensure all `TODO:` markers are removed from `api/knowledge/*.md`.
2. Run `api/.venv/bin/python api/scripts/setup_retell.py --mode live`.
3. Confirm lawyer-approved consent wording is live on forms, and keep `US` / `CA` off in `enabled_countries` until approved separately.
4. Set `CALL_MODE=live` on `api` and `worker` and `AI_CALLS_DISPATCH=on` on the CRM (only after confirming existing leads won't be dispatched).
5. Start with `max_lines=1`, monitor the first batch closely, then scale up.

## How to roll back
1. Pause calls in the CRM (or set `AI_CALLS_DISPATCH=off` on the CRM immediately).
2. Redeploy the previous commit/image on Railway for `api` and `worker`.
3. Resume only after verifying `/healthz` returns `ok` and test calls succeed.
