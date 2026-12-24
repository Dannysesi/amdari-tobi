# Open Questions & Conflicts

This file tracks missing Amdari facts and differences found between `BUILD_PROMPT.md` and the two reference documents. Do not invent values for items marked `TODO`.

## Conflicts Resolved (`BUILD_PROMPT.md` wins)

1. **Queue / broker architecture:** `docs/Amdari AI Call Rep - FUNCTIONAL REQUIREMENTS DOCUMENT (FRD).txt` (§6.1) specifies Redis + Celery. `BUILD_PROMPT.md` (§2–§3) replaces them with PostgreSQL (`calls` table as queue) plus a plain Python worker loop using `SELECT ... FOR UPDATE SKIP LOCKED`.
2. **Voice provider label:** `docs/Amdari_Call_System.html` shows `Voice (Vapi)`. `BUILD_PROMPT.md` (§3) uses **Retell AI**.
3. **Outcome labels:** FRD FR-015 lists `Requires more information`, `Requested human assistance`, and `Unable to establish interest`. `BUILD_PROMPT.md` (§10) fixes exact labels:
   - First call / callback: `Highly interested`, `Interested`, `Needs more information`, `Undecided`, `Asked for a person`, `Callback requested`, `Not interested`, `No answer`, `Wrong number`
   - Onboarding: `Onboarding explained`, `Needs help`, `No answer`, `Wrong number`
4. **Tuition and registration scope:** FRD §2.3, FR-013, and FR-014 ask the AI to answer tuition/payment arrangement questions and direct leads to payment channels. `BUILD_PROMPT.md` (§1, §11) forbids quoting prices, discounts, or payment plans and directs leads to a free Clarity session.
5. **US/CA calling start time:** `docs/Amdari_Call_System.html` allows starting US/Canada calls at `14:00` Nigerian time (05:00 in Los Angeles in winter). `BUILD_PROMPT.md` (§9) removes `14:00` and enforces both the configured Nigerian-time window and 09:00–20:00 local time across **every** timezone mapped to the phone number.
6. **Inbound call handling:** Both documents exclude full inbound AI conversations. `BUILD_PROMPT.md` (§10) adds a minimal forwarding agent (`agents/inbound.md`) that transfers callers to `CLOUDTALK_FORWARD_NUMBER`.
7. **Incomplete FRD copy:** The reference file in `docs/` is named `Amdari AI Call Rep - FUNCTIONAL REQUIREMENTS DOCUMENT (FRD).txt` (not `docs/FRD.txt`) and stops at `FR-021`.

## Missing Facts Needed From Amdari (Do Not Invent)

- [ ] Approved consent wording for UK (and separately US/Canada before enabling them)
- [ ] Confirmation that lead form saves exact `consent_wording`, `consent_at`, and `consent_source`
- [ ] Approved privacy policy update naming AI calls, recording, Retell, and Twilio
- [ ] Approved programme descriptions, durations (pages disagree on 4 vs 6 months), target audience, inclusions, and start dates (`api/knowledge/programmes.md`)
- [ ] Approved Clarity session schedule and timezone (`api/knowledge/clarity.md`)
- [ ] Approved onboarding steps: WhatsApp group, Activation Summit, onboarding session (`api/knowledge/onboarding.md`)
- [ ] Remaining FRD requirements from FR-022 onwards
- [ ] Exact Apex Google Sheet column headings and access to a copy of the sheet
- [ ] Contact for Amdari's backend developer integrating `/v1/events/payment-confirmed`
- [ ] `CLOUDTALK_FORWARD_NUMBER` for inbound ring-backs
- [ ] Per-minute phone rates (`phone_rates`) for `US` and `CA` (GB `0.0305` and NG `0.2349` provided as starting values)
- [ ] Exact Retell API cost field unit (to confirm against current Retell docs in Phase 3 before billing calculations go live)
- [ ] Confirm whether `Onboarding` calls need a custom `NEXT` message beyond `"Participant Support calls today"` / `"None"`
- [ ] Confirm `ALERT_WEBHOOK_URL` target (Slack, Teams, or internal endpoint)
