#!/usr/bin/env python3
"""Minimal CRM simulator for local development against Amdari AI Call System (amdari-tobi).

Usage:
  Send a signed lead.created webhook using the CRM contract:
    python scripts/fake_crm.py send \
      --url http://localhost:8000/v1/webhooks/crm \
      --secret "$CRM_INBOUND_SECRET" \
      --lead-id L-8841 \
      --first-name Ada \
      --phone +442079460123 \
      --country GB \
      --path "Data Analytics" \
      --form-name "Job Lab"

  Run a signed call.completed and retry-dispatch receiver:
    python scripts/fake_crm.py receive \
      --port 3001 \
      --secret "$CRM_OUTBOUND_SECRET"
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx


def sign_body(secret: str, timestamp: str, raw_body: bytes) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        timestamp.encode("utf-8") + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()


def cmd_send(args: argparse.Namespace) -> int:
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "event": "lead.created",
        "event_id": args.event_id or f"{args.lead_id}:first",
        "occurred_at": now_iso,
        "lead": {
            "leadId": args.lead_id,
            "firstName": args.first_name,
            "lastName": args.last_name,
            "email": args.email,
            "phone": args.phone,
            "country": args.country.upper(),
            "region": args.region.upper(),
            "src": args.src,
            "formName": args.form_name,
            "path": args.path,
            "timeline": args.timeline,
            "submittedAt": args.submitted_at or now_iso,
            "eligibleAt": args.eligible_at or args.submitted_at or now_iso,
            "held": bool(args.held),
            "noConsent": bool(args.no_consent),
            "consentWording": "" if args.no_consent else "Demo consent wording",
            "consentAt": None if args.no_consent else now_iso,
            "consentSource": "" if args.no_consent else "https://example.com/form",
        },
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ts = str(int(time.time()))
    sig = sign_body(args.secret, ts, raw)
    resp = httpx.post(
        args.url,
        content=raw,
        timeout=10.0,
        headers={
            "Content-Type": "application/json",
            "X-Timestamp": ts,
            "X-Signature": sig,
        },
    )
    print(f"HTTP {resp.status_code}: {resp.text}")
    return 0 if resp.status_code < 400 else 1


def cmd_receive(args: argparse.Namespace) -> int:
    secret = args.secret

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            ts = self.headers.get("X-Timestamp", "")
            sig = self.headers.get("X-Signature", "")
            expected = sign_body(secret, ts, raw)
            if not ts or not sig or not hmac.compare_digest(expected, sig.lower()):
                print(f"[REJECTED 401] path={self.path} invalid signature", flush=True)
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b"invalid signature")
                return
            try:
                ts_int = int(ts)
            except ValueError:
                self.send_response(401)
                self.end_headers()
                return
            if abs(time.time() - ts_int) > 300:
                print(f"[REJECTED 401] path={self.path} stale timestamp", flush=True)
                self.send_response(401)
                self.end_headers()
                return

            print(f"[OK 200] {self.path} {raw.decode('utf-8')}", flush=True)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, format: str, *msg_args: object) -> None:  # noqa: A002
            _ = (format, msg_args)

    server = HTTPServer(("127.0.0.1", args.port), Handler)
    print(
        f"Listening for signed AI call webhooks on http://127.0.0.1:{args.port}",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Fake CRM sender and receiver")
    sub = parser.add_subparsers(dest="command", required=True)

    p_send = sub.add_parser("send", help="Send a signed lead.created webhook")
    p_send.add_argument("--url", default="http://localhost:8000/v1/webhooks/crm")
    p_send.add_argument("--secret", required=True)
    p_send.add_argument("--lead-id", required=True)
    p_send.add_argument("--first-name", required=True)
    p_send.add_argument("--last-name", default="")
    p_send.add_argument("--email", default="")
    p_send.add_argument("--phone", required=True)
    p_send.add_argument("--country", default="GB")
    p_send.add_argument("--region", default="EU")
    p_send.add_argument("--src", default="Job Lab")
    p_send.add_argument("--form-name", default="Job Lab")
    p_send.add_argument("--path", default="Data Analytics")
    p_send.add_argument("--timeline", default="As soon as possible")
    p_send.add_argument("--submitted-at", default=None)
    p_send.add_argument("--eligible-at", default=None)
    p_send.add_argument("--event-id", default=None)
    p_send.add_argument("--held", action="store_true")
    p_send.add_argument("--no-consent", action="store_true")
    p_send.set_defaults(func=cmd_send)

    p_recv = sub.add_parser("receive", help="Receive and verify AI call webhooks")
    p_recv.add_argument("--port", type=int, default=3001)
    p_recv.add_argument("--secret", required=True)
    p_recv.set_defaults(func=cmd_receive)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
